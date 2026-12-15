#!/usr/bin/env python3
"""Benchmark native VOSR with local checkpoint files and report one JSON object."""

from __future__ import annotations

import argparse
import json
import math
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path

from localsr.core.rocm_env import configure_rocm_env
from localsr.core.vosr_sr import (
    DEFAULT_VAE_TILE,
    GIB,
    MODEL_ID,
    VAE_TILE,
    Plan,
    choose_plan,
    configure_device,
)


def measure(args: argparse.Namespace) -> dict:
    import numpy as np
    import psutil
    import torch
    from PIL import Image
    from torchvision.transforms.functional import to_tensor

    from localsr.core.kandinsky_sr import memory_reading
    from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
    from localsr.image_models.vosr.engine import load_bundle

    with Image.open(args.image) as original:
        photo = to_tensor(original.convert("RGB"))
    device = torch.device(args.device)
    dtype, math_sdpa = configure_device(device)
    if args.precision is not None:
        dtype = getattr(torch, args.precision)
    vae_tile = int(args.vae_tile)
    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats(device)
        free, _ = memory_reading(str(device))
        if args.budget_gib is not None and free is not None:
            free = min(free, int(args.budget_gib * GIB))
        plan = choose_plan(
            str(device),
            free,
            psutil.virtual_memory().available,
            vae_tile=vae_tile,
            output_shape=(photo.shape[-2] * args.scale, photo.shape[-1] * args.scale),
        )
    elif device.type in ("mps", "cpu"):
        if device.type == "mps" and args.budget_gib is not None:
            torch.mps.set_per_process_memory_fraction(
                min(1.0, args.budget_gib * GIB / torch.mps.recommended_max_memory())
            )
        plan = Plan("resident", vae_tile, 0)
    else:
        raise ValueError("Choose a CUDA, ROCm, MPS or CPU benchmark device.")

    def sync() -> None:
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        elif device.type == "mps":
            torch.mps.synchronize()

    measuring = threading.Event()
    peak_mps = 0

    def sample_mps() -> None:
        nonlocal peak_mps
        while not measuring.is_set():
            peak_mps = max(peak_mps, torch.mps.driver_allocated_memory())
            measuring.wait(0.01)

    sampler = threading.Thread(target=sample_mps, daemon=True) if device.type == "mps" else None
    if sampler is not None:
        sampler.start()
    try:
        paths = {f.role: args.bundle / f.filename for f in PHOTO_CATALOG_BY_ID[MODEL_ID].files}
        begin = time.perf_counter()
        pipeline = load_bundle(
            paths,
            device,
            dtype,
            vae_tile=plan.vae_tile,
            offload=plan.offload,
            stream_blocks=plan.stream_blocks,
            math_sdpa=math_sdpa,
        )
        sync()
        load_seconds = time.perf_counter() - begin
        begin = time.perf_counter()
        pixels, grid = pipeline.run(photo, args.scale)
        sync()
        seconds = time.perf_counter() - begin
    finally:
        measuring.set()
        if sampler is not None:
            sampler.join()

    output = pixels.mul(255).round().byte().permute(1, 2, 0).numpy()
    if args.output:
        Image.fromarray(output).save(args.output)
    psnr = None
    if args.reference:
        with Image.open(args.reference) as reference:
            comparable = np.asarray(reference.convert("RGB"), dtype=np.float32)
        if comparable.shape != output.shape:
            raise ValueError(f"The reference must have the output shape {output.shape}.")
        mse = float(np.square((output - comparable) / 255.0).mean())
        psnr = -10.0 * math.log10(mse) if mse else "inf"
    if sys.platform == "win32":
        rss = psutil.Process().memory_info().peak_wset
    else:
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform != "darwin":
            rss *= 1024
    peak_vram = None
    vram_basis = None
    if device.type == "cuda":
        peak_vram = torch.cuda.max_memory_allocated(device)
        vram_basis = "allocator peak"
    elif device.type == "mps":
        peak_vram = peak_mps
        vram_basis = "sampled driver allocation"
    return {
        "device": str(device),
        "factor": args.scale,
        "precision": str(dtype).removeprefix("torch."),
        "plan": asdict(plan) | {"offload": plan.offload, "stream_blocks": plan.stream_blocks},
        "load_seconds": load_seconds,
        "seconds": seconds,
        "tiles": grid.count,
        "seconds_per_tile": seconds / grid.count,
        "peak_ram_bytes": rss,
        "peak_vram_bytes": peak_vram,
        "vram_basis": vram_basis,
        "psnr_db": psnr,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bundle", type=Path, required=True, help="Local directory with all weights."
    )
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--scale", type=int, choices=(2, 4), default=4)
    parser.add_argument(
        "--vae-tile",
        type=int,
        choices=(0, VAE_TILE),
        default=DEFAULT_VAE_TILE,
        help="VAE tile edge in output pixels. Use 0 for a whole-image VAE pass.",
    )
    parser.add_argument("--budget-gib", type=float)
    parser.add_argument("--precision", choices=("bfloat16", "float16", "float32"))
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    configure_rocm_env()
    try:
        result = measure(args)
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"error": str(error), "device": args.device}))
        raise SystemExit(1) from error
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
