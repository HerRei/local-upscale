#!/usr/bin/env python3
"""Real KVSR gfx906 A/B: native versus banded Conv3d, with the same spatial decode tile.

Run each variant in a fresh process. The explicit tile bypasses the conservative planner
for measurement only; decode_window still has its production OOM and invalid-output guards.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import numpy as np
import torch
from bench_kandinsky_vsr import benchmark_bundle_paths, read_frames

from localsr.video_models.kandinsky_vsr import pipeline as kp


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--dtype", choices=("bf16", "fp16"), default="bf16")
    parser.add_argument("--tile", type=int, choices=(14, 20), default=20)
    parser.add_argument("--cap-gib", type=float)
    parser.add_argument("--variant", choices=("native", "banded"), required=True)
    args = parser.parse_args()

    device = torch.device(args.device)
    if not kp.is_rocm_gfx906(device.type, device.index, torch_module=torch):
        raise SystemExit("This workspace benchmark requires a ROCm gfx906 GPU.")
    os.environ["LOCALSR_KVSR_GFX906_BANDED_DECODE"] = "1" if args.variant == "banded" else "0"
    if args.cap_gib:
        _, total = torch.cuda.mem_get_info(device)
        torch.cuda.set_per_process_memory_fraction(min(1.0, args.cap_gib * 2**30 / total), device)
    files = benchmark_bundle_paths(args.weights)
    frames = np.stack(read_frames(args.input, 17, 0, (384, 256)))
    dtype = torch.bfloat16 if args.dtype == "bf16" else torch.float16
    models = kp.KVSRModels(
        transformer=None,
        vae=None,
        device=device,
        dtype=dtype,
        staged=True,
        host_cache=True,
        vae_segment=4,
        decode_tile=args.tile,
        transformer_path=files["transformer"],
        vae_path=files["vae"],
        upscaler_path=files["latent_upscaler"],
    )

    tiles_seen = []
    decode_seconds = 0.0
    decode_reserved = 0
    finite = True
    original_tiled = kp.decode_tiled
    original_window = kp.decode_window

    def record_tiled(vae, latents, segment, piece):
        nonlocal finite
        tiles_seen.append(piece)
        assert not torch.backends.cudnn.enabled
        output = original_tiled(vae, latents, segment, piece)
        finite = finite and bool(torch.isfinite(output).all())
        return output

    def record_window(*args, **kwargs):
        nonlocal decode_seconds, decode_reserved
        torch.cuda.synchronize(device)
        torch.cuda.reset_peak_memory_stats(device)
        now = time.perf_counter()
        result = original_window(*args, **kwargs)
        torch.cuda.synchronize(device)
        decode_seconds += time.perf_counter() - now
        decode_reserved = max(decode_reserved, torch.cuda.max_memory_reserved(device))
        return result

    kp.decode_tiled = record_tiled
    kp.decode_window = record_window
    start = time.perf_counter()
    try:
        output = kp.run_window(models, frames, 2, padded_frames=17, noise=kp.seeded_noise(42, 0))
        torch.cuda.synchronize(device)
        elapsed = time.perf_counter() - start
    finally:
        kp.decode_tiled = original_tiled
        kp.decode_window = original_window
        models.release()
    metrics = {
        "torch": torch.__version__,
        "variant": args.variant,
        "dtype": args.dtype,
        "requested_tile": args.tile,
        "tiles_seen": tiles_seen,
        "cap_gib": args.cap_gib,
        "finite": finite,
        "out_shape": list(output.shape),
        "black_fraction": float(np.mean(np.all(output == 0, axis=-1))),
        "decode_seconds": decode_seconds,
        "elapsed_seconds": elapsed,
        "decode_reserved_gib": decode_reserved / 2**30,
    }
    if args.reference:
        with np.load(args.reference) as ref:
            delta = output.astype(np.float32) - ref["output"]
        mse = np.mean(delta**2, axis=(1, 2, 3))
        metrics["psnr_db"] = float(10 * np.log10(255**2 / max(float(mse.mean()), 1e-12)))
        metrics["min_frame_psnr_db"] = float(np.min(10 * np.log10(255**2 / np.maximum(mse, 1e-12))))
    np.savez_compressed(args.output, output=output)
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
