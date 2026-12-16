#!/usr/bin/env python3
"""Unified AMD ROCm / NVIDIA CUDA / MPS / CPU performance benchmark harness for
Kandinsky VSR 2.0, VOSR 2.0, and RIFE 4.26 (Lane 150).

Supports both seeded synthetic weights (``--weights random``) and real checkpoints
(``--weights <bundle_dir>``), emitting one JSONL line per variant with:
  variant, model, device, dtype, seconds_total, stages_s,
  peak_allocated_gib, peak_reserved_gib, output_hash,
  psnr_vs_baseline, max_abs_diff_vs_baseline.

Examples:
  PYTHONPATH=src .venv/bin/python scripts/bench_kvsr_rife_perf.py \
      --model kvsr --variant baseline --weights /path/to/kvsr_bundle --device cuda:0 \
      --baseline-npz out/kvsr_base.npz --out out/kvsr.jsonl
  PYTHONPATH=src .venv/bin/python scripts/bench_kvsr_rife_perf.py \
      --model vosr --variant all --weights /path/to/vosr_bundle --device cuda:0 \
      --baseline-npz out/vosr_base.npz --out out/vosr.jsonl
  PYTHONPATH=src .venv/bin/python scripts/bench_kvsr_rife_perf.py \
      --model rife --variant all --weights /path/to/flownet.pkl --device cuda:0 \
      --baseline-npz out/rife_base.npz --out out/rife.jsonl
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
import statistics
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402
import torch  # noqa: E402
import torch.nn as nn  # noqa: E402

import localsr  # noqa: E402

assert Path(localsr.__file__).resolve().is_relative_to(ROOT / "src"), localsr.__file__

GIB = 2**30

KVSR_VARIANTS = (
    "baseline",
    "film_commute",
    "attn_chunk_1024",
    "attn_chunk_2048",
    "attn_chunk_4096",
    "flex_attn",
    "compile_dit",
    "compile_vae",
    "miopen_fast",
    "sdpa_flash",
    "sdpa_efficient",
    "sdpa_math",
    "fp16",
    "rocm_all_safe",
)

VOSR_VARIANTS = (
    "baseline",
    "structural",
    "vae_bf16",
    "vae_channels_last",
    "vae_sdpa_auto",
    "compile_dit",
    "compile_vae",
    "miopen_fast",
    "sdpa_flash",
    "sdpa_efficient",
    "sdpa_math",
    "fp16",
    "rocm_all_safe",
)

RIFE_VARIANTS = (
    "baseline",
    "batched_ifnet",
    "fp16",
    "batched_fp16",
    "channels_last",
    "compile_rife",
    "compile_fp16",
    "miopen_fast",
)


def _sync(device: torch.device) -> None:
    if device.type == "cuda":
        torch.cuda.synchronize(device)
    elif device.type == "mps":
        torch.mps.synchronize()


def _reset_peak(device: torch.device) -> None:
    gc.collect()
    if device.type == "cuda":
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats(device)
    elif device.type == "mps":
        torch.mps.synchronize()
        torch.mps.empty_cache()


def _peak_mem(device: torch.device) -> tuple[float, float]:
    if device.type == "cuda":
        return (
            round(torch.cuda.max_memory_allocated(device) / GIB, 3),
            round(torch.cuda.max_memory_reserved(device) / GIB, 3),
        )
    if device.type == "mps":
        return (
            round(torch.mps.current_allocated_memory() / GIB, 3),
            round(torch.mps.driver_allocated_memory() / GIB, 3),
        )
    return 0.0, 0.0


def _output_hash(arr: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()[:16]


def _compare_baseline(
    arr: np.ndarray, baseline_npz: Path | None, *, save: bool
) -> tuple[float | str | None, int | None]:
    if baseline_npz is None:
        return None, None
    if save:
        baseline_npz.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(baseline_npz, out=arr)
        return "Infinity", 0
    if not baseline_npz.is_file():
        return None, None
    ref = np.load(baseline_npz)["out"]
    if ref.shape != arr.shape:
        return None, None
    diff = np.abs(arr.astype(np.int32) - ref.astype(np.int32))
    max_diff = int(diff.max())
    mse = float(np.mean(diff.astype(np.float64) ** 2))
    psnr: float | str = "Infinity" if mse == 0.0 else round(10.0 * math.log10(255.0**2 / mse), 2)
    return psnr, max_diff


def _sdpa_ctx(device: torch.device, variant: str):
    if device.type != "cuda":
        return nullcontext()
    from torch.nn.attention import SDPBackend, sdpa_kernel

    if variant == "sdpa_flash":
        return sdpa_kernel(SDPBackend.FLASH_ATTENTION)
    if variant == "sdpa_efficient":
        return sdpa_kernel(SDPBackend.EFFICIENT_ATTENTION)
    if variant == "sdpa_math":
        return sdpa_kernel(SDPBackend.MATH)
    return nullcontext()


def _seed_random(
    module: nn.Module, device: torch.device, dtype: torch.dtype, seed: int = 42
) -> nn.Module:
    g = torch.Generator("cpu").manual_seed(seed)
    for name, param in list(module.named_parameters()):
        owner_name, _, attr = name.rpartition(".")
        owner = module.get_submodule(owner_name) if owner_name else module
        shape = tuple(param.shape)
        if param.ndim >= 2:
            fan_in = max(1, param[0].numel())
            t = torch.randn(shape, generator=g, dtype=torch.float32) * (0.5 / math.sqrt(fan_in))
        elif "bias" in attr:
            t = torch.zeros(shape, dtype=torch.float32)
        else:
            t = torch.ones(shape, dtype=torch.float32)
        owner._parameters[attr] = nn.Parameter(
            t.to(device=device, dtype=dtype), requires_grad=False
        )
    for name, buf in list(module.named_buffers()):
        if buf is None or buf.device.type != "meta":
            continue
        owner_name, _, attr = name.rpartition(".")
        owner = module.get_submodule(owner_name) if owner_name else module
        owner._buffers[attr] = torch.zeros(tuple(buf.shape), device=device, dtype=dtype)
    return module.requires_grad_(False).eval()


def _synthetic_frames(count: int, width: int, height: int) -> list[np.ndarray]:
    yy, xx = np.mgrid[0:height, 0:width]
    frames = []
    for idx in range(count):
        r = ((np.sin((xx + 3 * idx) / 7.0) + 1) * 127).astype(np.uint8)
        g = ((np.cos((yy - 2 * idx) / 5.0) + 1) * 127).astype(np.uint8)
        b = (((xx + yy + 5 * idx) // 16 % 2) * 200).astype(np.uint8)
        frames.append(np.ascontiguousarray(np.stack([r, g, b], axis=-1)))
    return frames


# ---------------------------------------------------------------------------
# RIFE 4.26 runner
# ---------------------------------------------------------------------------
def run_rife_variant(args: argparse.Namespace, variant: str) -> dict[str, Any]:
    from localsr.video_models.rife.engine import (
        _MODULO,
        _SCALE_LIST,
        RifeSynthesizer,
        flow_scale_for,
    )
    from localsr.video_models.rife.ifnet import IFNet

    device = torch.device(args.device)
    if variant in ("miopen_fast",):
        os.environ["MIOPEN_FIND_MODE"] = "FAST"
        torch.backends.cudnn.benchmark = True

    use_fp16 = variant in ("fp16", "batched_fp16", "compile_fp16")
    dtype = torch.float16 if (use_fp16 and device.type != "cpu") else torch.float32
    os.environ["LOCALSR_RIFE_MLX"] = "0"
    os.environ["LOCALSR_RIFE_BATCHED_IFNET"] = (
        "0" if variant in ("baseline", "fp16", "miopen_fast") else "1"
    )

    if args.weights == "random":
        model = _seed_random(IFNet(), device, dtype, seed=42)
    else:
        ckpt = Path(args.weights)
        if ckpt.is_dir():
            ckpt = ckpt / "flownet.pkl"
        synth_tmp = RifeSynthesizer(ckpt, "cpu")
        model = synth_tmp.model.to(device=device, dtype=dtype).eval()

    if variant == "channels_last" and device.type == "cuda":
        model = model.to(memory_format=torch.channels_last)
    if variant in ("compile_rife", "compile_fp16") and device.type == "cuda":
        model = torch.compile(model, mode="reduce-overhead")

    w, h = (int(v) for v in args.size.lower().split("x"))
    frames_in = _synthetic_frames(2, w, h)
    timesteps = [0.5] if args.multi == 2 else [0.25, 0.5, 0.75]
    scale = flow_scale_for(h, w)
    multiple = max(_MODULO, int(_MODULO / scale))
    ph, pw = math.ceil(h / multiple) * multiple, math.ceil(w / multiple) * multiple
    scales = [level / scale for level in _SCALE_LIST]

    def prep(rgb: np.ndarray) -> torch.Tensor:
        t = (
            torch.from_numpy(np.ascontiguousarray(rgb))
            .to(device)
            .permute(2, 0, 1)
            .unsqueeze(0)
            .to(dtype)
            / 255.0
        )
        if (ph, pw) != (h, w):
            t = torch.nn.functional.pad(t, (0, pw - w, 0, ph - h))
        if variant == "channels_last" and device.type == "cuda":
            t = t.to(memory_format=torch.channels_last)
        return t

    _reset_peak(device)
    times = []
    out_arr = None
    with torch.inference_mode():
        for r in range(args.repeats + 1):
            _sync(device)
            t0 = time.perf_counter()
            i0, i1 = prep(frames_in[0]), prep(frames_in[1])
            f0 = model.encode(i0) if len(timesteps) > 1 else None
            f1 = model.encode(i1) if len(timesteps) > 1 else None
            outs = []
            for step in timesteps:
                merged = model(i0, i1, float(step), scales, f0, f1)
                pix = merged.clamp_(0, 1).mul_(255).round_()[0, :, :h, :w].byte()
                outs.append(np.ascontiguousarray(pix.permute(1, 2, 0).cpu().numpy()))
            _sync(device)
            dt = time.perf_counter() - t0
            if r > 0:
                times.append(dt)
            out_arr = np.stack(outs)

    alloc_gib, res_gib = _peak_mem(device)
    med = statistics.median(times)
    assert out_arr is not None
    psnr, max_diff = _compare_baseline(out_arr, args.baseline_npz, save=(variant == "baseline"))
    return {
        "model": "rife_4_26",
        "variant": variant,
        "device": str(device),
        "dtype": str(dtype).removeprefix("torch."),
        "size": [w, h],
        "multi": args.multi,
        "seconds_total": round(med, 5),
        "stages_s": {"synthesize": round(med, 5)},
        "runs_s": [round(t, 5) for t in times],
        "peak_allocated_gib": alloc_gib,
        "peak_reserved_gib": res_gib,
        "output_hash": _output_hash(out_arr),
        "psnr_vs_baseline": psnr,
        "max_abs_diff_vs_baseline": max_diff,
    }


# ---------------------------------------------------------------------------
# VOSR 2.0 runner
# ---------------------------------------------------------------------------
def run_vosr_variant(args: argparse.Namespace, variant: str) -> dict[str, Any]:
    from contextlib import contextmanager

    from localsr.image_models.vosr.dino import DinoVisionTransformer
    from localsr.image_models.vosr.dit import LightningDiT
    from localsr.image_models.vosr.engine import Vosr, load_bundle
    from localsr.image_models.vosr.vae import QwenVAE

    device = torch.device(args.device)
    os.environ["LOCALSR_VOSR_MLX"] = "0"
    if variant in ("miopen_fast", "rocm_all_safe"):
        os.environ["MIOPEN_FIND_MODE"] = "FAST"
        torch.backends.cudnn.benchmark = True

    compute_dtype = (
        torch.float16
        if variant == "fp16"
        else (torch.float32 if device.type == "cpu" else torch.bfloat16)
    )
    vae_dtype = (
        torch.bfloat16 if (variant == "vae_bf16" and device.type != "cpu") else torch.float32
    )

    if args.weights == "random":
        # Full shapes on GPU; tiny shapes if explicitly running CPU smoke
        if device.type == "cpu" and args.tiny_cpu:
            with torch.device("meta"):
                dit = LightningDiT(
                    dim=32, heads=4, depth=2, vision_dim=32, channels=4, train_side=2
                )
                enc = DinoVisionTransformer(img_size=28, embed_dim=32, depth=2, num_heads=4)
                vae = QwenVAE(base=8, channels=4, blocks=1)
            vae = _seed_random(vae, device, vae_dtype, 1)
            enc = _seed_random(enc, device, compute_dtype, 2)
            dit = _seed_random(dit, device, compute_dtype, 3)
            pipe = Vosr(
                dit,
                enc,
                vae,
                device,
                compute_dtype,
                vae_tile=32,
                vision_size=28,
                mean=(0.0,) * 4,
                std=(1.0,) * 4,
            )
        else:
            with torch.device("meta"):
                dit, enc, vae = LightningDiT(), DinoVisionTransformer(), QwenVAE()
            vae = _seed_random(vae, device, vae_dtype, 1)
            enc = _seed_random(enc, device, compute_dtype, 2)
            dit = _seed_random(dit, device, compute_dtype, 3)
            pipe = Vosr(dit, enc, vae, device, compute_dtype, vae_tile=512)
    else:
        from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
        from localsr.core.vosr_sr import MODEL_ID

        bdir = Path(args.weights)
        paths = {f.role: bdir / f.filename for f in PHOTO_CATALOG_BY_ID[MODEL_ID].files}
        pipe = load_bundle(
            paths, device, compute_dtype, vae_tile=512, offload=False, math_sdpa=False
        )
        if vae_dtype != torch.float32:
            pipe.vae = pipe.vae.to(dtype=vae_dtype)

    if variant == "vae_channels_last" and device.type == "cuda":
        pipe.vae = pipe.vae.to(memory_format=torch.channels_last)
    if variant in ("compile_dit", "rocm_all_safe") and device.type == "cuda":
        pipe.dit = torch.compile(pipe.dit)
    if variant == "compile_vae" and device.type == "cuda":
        pipe.vae = torch.compile(pipe.vae)

    w, h = (int(v) for v in args.size.lower().split("x"))
    g = torch.Generator("cpu").manual_seed(7)
    image = torch.rand(3, h, w, generator=g, dtype=torch.float32)

    _reset_peak(device)
    totals = []
    stage_runs: dict[str, list[float]] = {}
    out_arr = None
    with _sdpa_ctx(device, variant):
        for r in range(args.repeats + 1):
            cur: dict[str, float] = {}

            @contextmanager
            def prof(name: str, _cur: dict[str, float] = cur):
                _sync(device)
                ts0 = time.perf_counter()
                yield
                _sync(device)
                _cur[name] = _cur.get(name, 0.0) + (time.perf_counter() - ts0)

            _sync(device)
            t0 = time.perf_counter()
            pixels, _ = pipe.run(image, args.scale, profile=prof)
            _sync(device)
            dt = time.perf_counter() - t0
            if r > 0:
                totals.append(dt)
                for k, v in cur.items():
                    stage_runs.setdefault(k, []).append(v)
            out_arr = pixels.mul(255).round().byte().permute(1, 2, 0).numpy()

    alloc_gib, res_gib = _peak_mem(device)
    med = statistics.median(totals)
    assert out_arr is not None
    psnr, max_diff = _compare_baseline(out_arr, args.baseline_npz, save=(variant == "baseline"))
    return {
        "model": "vosr_2_0",
        "variant": variant,
        "device": str(device),
        "dtype": f"dit:{str(compute_dtype).removeprefix('torch.')}/vae:{str(vae_dtype).removeprefix('torch.')}",
        "size": [w, h],
        "scale": args.scale,
        "seconds_total": round(med, 4),
        "stages_s": {k: round(statistics.median(v), 4) for k, v in stage_runs.items()},
        "runs_s": [round(t, 4) for t in totals],
        "peak_allocated_gib": alloc_gib,
        "peak_reserved_gib": res_gib,
        "output_hash": _output_hash(out_arr),
        "psnr_vs_baseline": psnr,
        "max_abs_diff_vs_baseline": max_diff,
    }


# ---------------------------------------------------------------------------
# KVSR 2.0 runner
# ---------------------------------------------------------------------------
def run_kvsr_variant(args: argparse.Namespace, variant: str) -> dict[str, Any]:
    from localsr.video_models.kandinsky_vsr import pipeline as kp

    device = torch.device(args.device)
    os.environ["LOCALSR_KVSR_MLX"] = "0"
    os.environ["LOCALSR_KVSR_MLX_VAE"] = "0"
    if variant in ("miopen_fast", "rocm_all_safe"):
        os.environ["MIOPEN_FIND_MODE"] = "FAST"
        torch.backends.cudnn.benchmark = True

    dtype = (
        torch.float16
        if variant == "fp16"
        else (torch.float32 if device.type == "cpu" else torch.bfloat16)
    )
    os.environ["LOCALSR_KVSR_FILM_COMMUTE"] = "0" if variant == "baseline" else "1"
    os.environ["LOCALSR_KVSR_SKIP_DENSE_SYNC"] = "0" if variant == "baseline" else "1"

    w, h = (int(v) for v in args.size.lower().split("x"))
    frames = np.stack(_synthetic_frames(args.frames, w, h))

    if args.weights == "random":
        from diffusers.models.autoencoders.autoencoder_kandinsky6_sr import Kandinsky6SRVAE
        from diffusers.models.latent_upscaler.latent_upscaler_kandinsky6_sr import (
            Kandinsky6SRLatentUpscalerBank,
        )
        from diffusers.models.transformers.transformer_kandinsky6_sr import (
            Kandinsky6SRTransformer3DModel,
        )

        if device.type == "cpu" and args.tiny_cpu:
            torch.manual_seed(0)
            transformer = (
                Kandinsky6SRTransformer3DModel(
                    in_visual_dim=4,
                    out_visual_dim=40,
                    time_dim=32,
                    model_dim=64,
                    ff_dim=128,
                    num_visual_blocks=2,
                    axes_dims=(8, 12, 12),
                    tile_sizes=((256, 256), (256, 384), (384, 256)),
                )
                .to(device, dtype)
                .eval()
            )
            vae = (
                Kandinsky6SRVAE(
                    latent_channels=4,
                    encoder_block_out_channels=(4, 8, 8, 8, 8),
                    decoder_block_out_channels=(4, 8, 8, 8, 8),
                    layers_per_block=1,
                )
                .to(device, dtype)
                .eval()
            )
            bank = (
                Kandinsky6SRLatentUpscalerBank(
                    in_channels=4,
                    stage_channels=(16, 8, 8),
                    num_pre_blocks=1,
                    num_mid_blocks=1,
                    num_post_blocks=1,
                    num_x2_adapter_blocks=1,
                )
                .to(device, dtype)
                .eval()
            )
            models = kp.KVSRModels(transformer=transformer, vae=vae, device=device, dtype=dtype)
            models.upscalers = {2: bank._models[0], 4: bank._models[1]}
        else:
            transformer = _seed_random(kp._empty_transformer(), device, dtype, 42)
            vae = _seed_random(kp._empty_vae(), device, dtype, 43)
            up = _seed_random(kp._empty_upscaler(2), device, dtype, 44)
            models = kp.KVSRModels(
                transformer=transformer, vae=vae, device=device, dtype=dtype, offload=True
            )
            models.upscalers = {2: up}
    else:
        from localsr.video_models.kandinsky_vsr.engine import bundle_paths

        bdir = Path(args.weights)
        if (bdir / "vae").is_dir():
            files = {
                "transformer": bdir / "Kandinsky-6.0-VSR-2.0-distilled2steps-Q8_0.gguf",
                "vae": bdir / "vae/diffusion_pytorch_model.safetensors",
                "latent_upscaler": bdir / "latent_upscaler/diffusion_pytorch_model.safetensors",
            }
        else:
            files = bundle_paths(bdir, "kandinsky_vsr_2_q8")
        models = kp.KVSRModels(
            transformer=None,
            vae=None,
            device=device,
            dtype=dtype,
            staged=True,
            host_cache=(device.type == "cuda"),
            vae_segment=4,
            decode_tile=20,
            transformer_path=files["transformer"],
            vae_path=files["vae"],
            upscaler_path=files["latent_upscaler"],
        )

    chunk_map = {"attn_chunk_1024": 1024, "attn_chunk_2048": 2048, "attn_chunk_4096": 4096}
    models.attention_chunk = chunk_map.get(variant, 1024)
    if models.transformer is not None:
        if variant == "flex_attn" and device.type == "cuda":
            from diffusers.models.transformers.transformer_kandinsky6_sr import (
                Kandinsky6SRAttention,
                Kandinsky6SRAttnProcessor,
            )

            for mod in models.transformer.modules():
                if isinstance(mod, Kandinsky6SRAttention):
                    mod.set_processor(Kandinsky6SRAttnProcessor())
            models.transformer = torch.compile(models.transformer)
        else:
            kp.use_sdpa_attention(models.transformer, models.attention_chunk)
            if variant in ("compile_dit", "rocm_all_safe") and device.type == "cuda":
                models.transformer = torch.compile(models.transformer)
    if models.vae is not None and variant == "compile_vae" and device.type == "cuda":
        models.vae = torch.compile(models.vae)

    _reset_peak(device)
    totals = []
    stage_runs: dict[str, list[float]] = {}
    out_arr = None
    with _sdpa_ctx(device, variant):
        for r in range(args.repeats + 1):
            cur: dict[str, float] = {}
            last = {"stage": None, "at": time.perf_counter()}

            def report(
                stage: str,
                _done: int,
                _total: int,
                _cur: dict[str, float] = cur,
                _last: dict[str, Any] = last,
            ):
                _sync(device)
                now = time.perf_counter()
                if _last["stage"] is not None:
                    _cur[_last["stage"]] = _cur.get(_last["stage"], 0.0) + (now - _last["at"])
                _last.update(stage=stage, at=now)

            _sync(device)
            t0 = time.perf_counter()
            out_arr = kp.run_window(
                models,
                frames,
                args.scale,
                padded_frames=args.frames,
                noise=kp.seeded_noise(42, 0),
                report=report,
            )
            _sync(device)
            report("done", 0, 0)
            dt = time.perf_counter() - t0
            if r > 0:
                totals.append(dt)
                for k, v in cur.items():
                    stage_runs.setdefault(k, []).append(v)

    alloc_gib, res_gib = _peak_mem(device)
    med = statistics.median(totals)
    assert out_arr is not None
    psnr, max_diff = _compare_baseline(out_arr, args.baseline_npz, save=(variant == "baseline"))
    return {
        "model": "kvsr_2_0",
        "variant": variant,
        "device": str(device),
        "dtype": str(dtype).removeprefix("torch."),
        "size": [w, h],
        "frames": args.frames,
        "scale": args.scale,
        "seconds_total": round(med, 4),
        "stages_s": {k: round(statistics.median(v), 4) for k, v in stage_runs.items()},
        "runs_s": [round(t, 4) for t in totals],
        "peak_allocated_gib": alloc_gib,
        "peak_reserved_gib": res_gib,
        "output_hash": _output_hash(out_arr),
        "psnr_vs_baseline": psnr,
        "max_abs_diff_vs_baseline": max_diff,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--model", required=True, choices=("kvsr", "vosr", "rife"))
    parser.add_argument("--variant", default="baseline")
    parser.add_argument(
        "--weights", default="random", help="'random' or path to real bundle/checkpoint."
    )
    parser.add_argument("--device", default="cuda:0" if torch.cuda.is_available() else "cpu")
    parser.add_argument(
        "--size", help="Input WxH (defaults: kvsr 256x384, vosr 512x512, rife 1280x720)."
    )
    parser.add_argument("--frames", type=int, default=17, help="KVSR frame count (1+4k).")
    parser.add_argument("--scale", type=float, default=2.0, help="KVSR/VOSR scale factor.")
    parser.add_argument("--multi", type=int, default=2, choices=(2, 4), help="RIFE multiplier.")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--tiny-cpu", action="store_true", help="Use tiny shapes for fast CPU smoke test."
    )
    parser.add_argument("--baseline-npz", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    defaults = {"kvsr": "256x384", "vosr": "512x512", "rife": "1280x720"}
    if not args.size:
        args.size = defaults[args.model]
    if args.model == "vosr":
        args.scale = int(args.scale)

    all_map = {"kvsr": KVSR_VARIANTS, "vosr": VOSR_VARIANTS, "rife": RIFE_VARIANTS}
    runner_map = {"kvsr": run_kvsr_variant, "vosr": run_vosr_variant, "rife": run_rife_variant}
    variants = list(all_map[args.model]) if args.variant == "all" else [args.variant]

    for v in variants:
        try:
            row = runner_map[args.model](args, v)
        except Exception as exc:
            row = {"model": args.model, "variant": v, "device": args.device, "error": str(exc)}
        line = json.dumps(row, allow_nan=False)
        print(line, flush=True)
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
