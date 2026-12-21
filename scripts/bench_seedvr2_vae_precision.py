#!/usr/bin/env python3
"""SeedVR2 VAE precision and speed check with real weights.

Encodes and decodes one real clip through the production tiled VAE path
(``VideoDiffusionInfer.vae_encode``/``vae_decode``) once per precision mode and
reports per-stage time, the largest activation of every VAE layer, non-finite
values, and PSNR of the decoded clip against an FP32 reference and against the
shipped mode. Decoding always starts from the FP32 reference latent, so the
decode numbers isolate decoder precision.

Modes:
  fp32       FP32 weights and activations (reference).
  bf16       BF16 weights and activations (MPS and BF16 CUDA/ROCm default).
  fp16       FP16 weights and activations (MPS candidate; ROCm/CUDA check).
  autocast   FP32 weights with CUDA FP16 autocast (Turing default).

Example (Mac):
  PYTHONPATH=src python scripts/bench_seedvr2_vae_precision.py --device mps \\
      --bundle ~/.cache/lsr-verify/seedvr2_3b_q4 --image photo.jpg --size 1920x1080 \\
      --frames 5 --modes fp32,bf16,fp16 --repeats 3 --out vae.jsonl
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageOps
from safetensors.torch import load_file

os.environ.setdefault("SEEDVR2_OPTIMIZATIONS_LOGGED", "1")

import localsr  # noqa: E402
from localsr.video_models.seedvr2 import engine as seedvr2_engine  # noqa: E402

FP16_MAX = float(torch.finfo(torch.float16).max)
MODE_DTYPES = {
    "fp32": torch.float32,
    "bf16": torch.bfloat16,
    "fp16": torch.float16,
    "autocast": torch.float32,
    "autocast_stream": torch.float32,
    "bf16_stream": torch.bfloat16,
    "fp16_stream": torch.float16,
}


def _sync(device: str) -> None:
    if device.startswith("cuda"):
        torch.cuda.synchronize(device)
    elif device == "mps":
        torch.mps.synchronize()


def _empty_cache(device: str) -> None:
    gc.collect()
    if device.startswith("cuda"):
        torch.cuda.empty_cache()
    elif device == "mps":
        torch.mps.empty_cache()


def pan_clip(paths: list[Path], frames: int, width: int, height: int) -> np.ndarray:
    """A horizontal pan across real photos: ``frames`` crops 1/64 width apart."""
    step = max(1, width // 64)
    clip = []
    for index in range(frames):
        with Image.open(paths[index * len(paths) // frames]) as image:
            canvas = ImageOps.fit(
                image.convert("RGB"), (width + step * frames, height), Image.Resampling.LANCZOS
            )
        left = index * step
        clip.append(np.asarray(canvas.crop((left, 0, left + width, height))))
    return np.stack(clip)


def psnr(a: torch.Tensor, b: torch.Tensor) -> float:
    """PSNR in dB of two [-1, 1] clips after 8-bit quantization."""
    qa = ((a.float().clamp(-1, 1) + 1) * 127.5).round()
    qb = ((b.float().clamp(-1, 1) + 1) * 127.5).round()
    mse = float(((qa - qb) ** 2).mean())
    return math.inf if mse == 0 else 10 * math.log10(255.0**2 / mse)


class LayerStats:
    """Largest |output| and non-finite count of every leaf VAE module."""

    def __init__(self, model: torch.nn.Module) -> None:
        self.peak: dict[str, float] = {}
        self.nonfinite: dict[str, int] = {}
        self.dtypes: dict[str, set[str]] = {}
        self.handles = [
            module.register_forward_hook(self._hook(name))
            for name, module in model.named_modules()
            if not list(module.children())
        ]

    def _hook(self, name):
        def record(_module, _inputs, output):
            if not isinstance(output, torch.Tensor) or not output.is_floating_point():
                return
            self.dtypes.setdefault(name, set()).add(str(output.dtype))
            finite = torch.isfinite(output)
            bad = int((~finite).sum())
            peak = float(torch.where(finite, output, 0).abs().amax()) if output.numel() else 0.0
            self.peak[name] = max(self.peak.get(name, 0.0), peak)
            if bad:
                self.nonfinite[name] = self.nonfinite.get(name, 0) + bad

        return record

    def close(self) -> dict:
        for handle in self.handles:
            handle.remove()
        top = sorted(self.peak.items(), key=lambda item: -item[1])[:8]
        peak = top[0][1] if top else 0.0
        return {
            "layers": len(self.peak),
            "max_abs": peak,
            "fp16_headroom": FP16_MAX / peak if peak else None,
            "top_layers": [[name, round(value, 3)] for name, value in top],
            "nonfinite_layers": self.nonfinite,
            "layer_dtypes": {name: sorted(dtypes) for name, dtypes in self.dtypes.items()},
        }


def set_mode(runner, device: str, mode: str, checkpoint: Path) -> None:
    dtype = MODE_DTYPES[mode]
    runner.vae.to(dtype)
    # Reload the original checkpoint so a BF16 run cannot round the FP16 weights
    # of the following mode.
    runner.vae.load_state_dict(load_file(str(checkpoint)), strict=True)
    runner.config.vae.dtype = str(dtype).split(".")[-1]
    runner._vae_fp16_autocast = mode.startswith("autocast")
    runner._vae_direct_fp16 = False
    runner.vae._localsr_stream_decode = mode.endswith("_stream")
    if mode.startswith("autocast") and not device.startswith("cuda"):
        raise ValueError("autocast mode needs a CUDA or ROCm device")


def timed(device: str, fn):
    _sync(device)
    start = time.perf_counter()
    result = fn()
    _sync(device)
    return result, time.perf_counter() - start


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--bundle", type=Path, required=True, help="Folder with the VAE and a DiT")
    parser.add_argument("--model", default="seedvr2_3b_q4")
    parser.add_argument("--device", default="mps")
    parser.add_argument("--image", type=Path, action="append", required=True)
    parser.add_argument("--size", default="1280x720")
    parser.add_argument("--frames", type=int, default=5, help="4n+1 frames")
    parser.add_argument("--tile", type=int, default=0, help="0 = the engine's plan")
    parser.add_argument("--modes", default="fp32,bf16,fp16")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--no-layer-stats", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    worktree_src = Path(__file__).resolve().parents[1] / "src"
    assert Path(localsr.__file__).resolve().is_relative_to(worktree_src), localsr.__file__

    width, height = (int(v) for v in args.size.lower().split("x"))
    modes = [mode.strip() for mode in args.modes.split(",") if mode.strip()]
    clip = pan_clip(args.image, args.frames, width, height)
    engine = seedvr2_engine.SeedVR2Engine(
        str(args.bundle),
        args.device,
        "fp16",
        model_id=args.model,
        # No output size: the DiT never loads, so skip the whole-job memory gate.
        total_frames=args.frames,
    )
    runner, ctx = engine.runner, engine.ctx
    if args.tile:
        overlap = args.tile // 8
        runner.encode_tile_size = runner.decode_tile_size = (args.tile, args.tile)
        runner.encode_tile_overlap = runner.decode_tile_overlap = (overlap, overlap)
    from localsr.video_models.seedvr2.vendor.core.model_loader import materialize_model

    checkpoint = Path(runner._vae_checkpoint)
    runner.config.vae.use_sample = False
    materialize_model(runner, "vae", ctx["vae_device"], runner.config, engine.debug)
    runner.vae.to(args.device)
    sample = torch.from_numpy(clip).to(args.device).float().div(127.5).sub(1)
    sample = sample.permute(3, 0, 1, 2).contiguous()  # C, T, H, W

    reference_latent = reference_decode = shipped_decode = None
    shipped_reconstruction = None
    precision_reconstructions = {}
    precision_decodes = {}
    shipped = "autocast" if ctx.get("vae_fp16_autocast") else str(ctx["compute_dtype"])
    shipped = {"torch.bfloat16": "bf16", "torch.float32": "fp32"}.get(shipped, shipped)
    # Put the actual shipped Torch mode ahead of candidates so every comparison
    # has a reference, including Turing whose default is autocast.
    order = list(dict.fromkeys(["fp32", shipped, *modes]))
    for mode in order:
        set_mode(runner, args.device, mode, checkpoint)
        dtype = MODE_DTYPES[mode]
        runner.vae_fp32_retries = 0
        if args.device.startswith("cuda"):
            torch.cuda.reset_peak_memory_stats(args.device)
        encode_s, decode_s = [], []
        latent = decoded = None
        stats = {}
        for repeat in range(max(1, args.repeats) + (0 if args.no_layer_stats else 1)):
            collect = not args.no_layer_stats and repeat == 0
            layer_stats = LayerStats(runner.vae) if collect else None
            with torch.inference_mode():
                latent, seconds_e = timed(
                    args.device, lambda dtype=dtype: runner.vae_encode([sample.to(dtype)])[0]
                )
                source = reference_latent if reference_latent is not None else latent
                decoded, seconds_d = timed(
                    args.device,
                    lambda source=source, dtype=dtype: runner.vae_decode([source.to(dtype)])[0],
                )
            if collect:
                stats = layer_stats.close()
            else:
                encode_s.append(seconds_e)
                decode_s.append(seconds_d)
            _empty_cache(args.device)
        with torch.inference_mode():
            reconstruction = runner.vae_decode([latent.to(dtype)])[0].float().cpu()
        latent, decoded = latent.float().cpu(), decoded.float().cpu()
        if mode == "fp32":
            reference_latent, reference_decode = latent.to(args.device), decoded
        if mode == shipped:
            shipped_decode = decoded
            shipped_reconstruction = reconstruction
        record = {
            "mode": mode,
            "device": args.device,
            "size": f"{width}x{height}",
            "frames": args.frames,
            "tile": runner.decode_tile_size[0],
            "encode_s": round(statistics.median(encode_s), 3) if encode_s else None,
            "decode_s": round(statistics.median(decode_s), 3) if decode_s else None,
            "encode_runs_s": [round(v, 3) for v in encode_s],
            "decode_runs_s": [round(v, 3) for v in decode_s],
            "latent_nonfinite": int((~torch.isfinite(latent)).sum()),
            "decode_nonfinite": int((~torch.isfinite(decoded)).sum()),
            "reconstruction_nonfinite": int((~torch.isfinite(reconstruction)).sum()),
            "fp32_retries": runner.vae_fp32_retries,
            "latent_rel_err_vs_fp32": round(
                float((latent - reference_latent.cpu()).norm() / reference_latent.cpu().norm()), 6
            ),
            "decode_psnr_vs_fp32": round(psnr(decoded, reference_decode), 3),
            "layer_stats": stats,
            "torch_version": torch.__version__,
        }
        if shipped_decode is not None and mode != shipped:
            record[f"decode_psnr_vs_{shipped}"] = round(psnr(decoded, shipped_decode), 3)
            record[f"reconstruction_psnr_vs_{shipped}"] = round(
                psnr(reconstruction, shipped_reconstruction), 3
            )
        base_mode = mode.removesuffix("_stream")
        if mode == base_mode:
            precision_decodes[mode] = ((decoded.clamp(-1, 1) + 1) * 127.5).round().to(torch.uint8)
            precision_reconstructions[mode] = (
                ((reconstruction.clamp(-1, 1) + 1) * 127.5).round().to(torch.uint8)
            )
        elif base_mode in precision_decodes:
            record["decode_identical_to_unstreamed"] = bool(
                torch.equal(
                    ((decoded.clamp(-1, 1) + 1) * 127.5).round().to(torch.uint8),
                    precision_decodes[base_mode],
                )
            )
            record["reconstruction_identical_to_unstreamed"] = bool(
                torch.equal(
                    ((reconstruction.clamp(-1, 1) + 1) * 127.5).round().to(torch.uint8),
                    precision_reconstructions[base_mode],
                )
            )
        if args.device.startswith("cuda"):
            record["peak_allocated_gib"] = round(
                torch.cuda.max_memory_allocated(args.device) / 2**30, 3
            )
            record["peak_reserved_gib"] = round(
                torch.cuda.max_memory_reserved(args.device) / 2**30, 3
            )
        line = json.dumps(record)
        print(line, flush=True)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    engine.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
