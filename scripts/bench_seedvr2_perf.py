#!/usr/bin/env python3
"""End-to-end SeedVR2 inference profiler and benchmark harness.

Supports both synthetic real-shape random weights (zero disk downloads, exact
weight-parity comparison across variants) and real checkpoint directories
(for AMD/NVIDIA hardware validation with PSNR against baseline).
"""

from __future__ import annotations

import argparse
import contextlib
import gc
import hashlib
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import torch
from PIL import Image, ImageOps

os.environ.setdefault("SEEDVR2_OPTIMIZATIONS_LOGGED", "1")

import localsr  # noqa: E402
from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID  # noqa: E402
from localsr.core.video_memory import SeedMemoryPlan  # noqa: E402
from localsr.video_models.seedvr2 import engine as seedvr2_engine  # noqa: E402

MODEL_FILENAMES = {
    "seedvr2_3b": "seedvr2_ema_3b_fp16.safetensors",
    "seedvr2_3b_fp8": "seedvr2_ema_3b_fp8_e4m3fn.safetensors",
    "seedvr2_3b_q4": "seedvr2_ema_3b-Q4_K_M.gguf",
    # Comfy-Org/SeedVR2's INT8 ConvRot repack of the earlier 3B weights.
    # The benchmark uses an original-host checkpoint in a dedicated bundle.
    "seedvr2_3b_int8": "seedvr2_3b_old_int8_convrot.safetensors",
    "seedvr2_7b_q4": "seedvr2_ema_7b-Q4_K_M.gguf",
    "seedvr2_7b_sharp_q4": "seedvr2_ema_7b_sharp-Q4_K_M.gguf",
    "seedvr2_1_4b": "seedvr2_distill_6L_1.4B_sharp_fp16.safetensors",
}

ALL_VARIANTS = [
    "baseline",
    "default_opt",
    "dit_7b_cache_fix",
    "dit_structural",
    "fused_rmsnorm",
    "gguf_fast_dequant",
    "gguf_direct_dtype",
    "color_fix_scatter",
    "vae_mps_conv2d",
    "mlx_dit_bf16",
    "keep_resident",
    "no_blockswap",
    "vae_tile_256",
    "vae_tile_512",
    "miopen_fast",
    "sdpa_flash",
    "sdpa_efficient",
    "sdpa_math",
    "compile_dit",
    "compile_vae",
    "compile_gguf_dequant",
    "fp32_compute",
    "fp16_gemm_fp32",
    "fp16_vae_only",
    "fp16_gemm_fp16_vae",
    "rocm_all_safe",
    "int8_mm_off",
    "int8_mm",
    "direct_fp16_vae",
    "stream_vae",
]

MPS_ONLY_VARIANTS = {"vae_mps_conv2d", "mlx_dit_bf16"}
CUDA_ONLY_VARIANTS = {
    "keep_resident",
    "no_blockswap",
    "vae_tile_256",
    "vae_tile_512",
    "miopen_fast",
    "sdpa_flash",
    "sdpa_efficient",
    "sdpa_math",
    "compile_dit",
    "compile_vae",
    "compile_gguf_dequant",
    "fp32_compute",
    "fp16_gemm_fp32",
    "fp16_vae_only",
    "fp16_gemm_fp16_vae",
    "rocm_all_safe",
    "int8_mm_off",
    "int8_mm",
}


def _sync_device(device: str) -> None:
    if device.startswith("cuda") and torch.cuda.is_available():
        torch.cuda.synchronize(device)
    elif device == "mps" and torch.backends.mps.is_available():
        torch.mps.synchronize()


def _device_memory_gib(device: str) -> tuple[float, float]:
    """Return (peak_allocated_gib, peak_reserved_gib) for the active device."""
    if device.startswith("cuda") and torch.cuda.is_available():
        alloc = torch.cuda.max_memory_allocated(device) / (1024**3)
        resv = torch.cuda.max_memory_reserved(device) / (1024**3)
        return alloc, resv
    if device == "mps" and torch.backends.mps.is_available():
        alloc = torch.mps.current_allocated_memory() / (1024**3)
        resv = torch.mps.driver_allocated_memory() / (1024**3)
        return alloc, resv
    return 0.0, 0.0


def _process_max_rss_gib() -> float:
    if sys.platform == "win32":
        return 0.0
    import resource

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports ru_maxrss in bytes; Linux reports kilobytes.
    if sys.platform == "darwin":
        return rss / (1024**3)
    return rss / (1024**2)


def _random_q4_k_bytes(rng: np.random.Generator, rows: int, cols: int) -> np.ndarray:
    import gguf

    block, type_size = gguf.GGML_QUANT_SIZES[gguf.GGMLQuantizationType.Q4_K]
    n_blocks = cols // block
    blocks = rng.integers(0, 256, size=(rows, n_blocks, type_size), dtype=np.uint8)
    # Zero-mean Xavier-scale finite scales: E[q]=7.5 so dmin=7.5*d centers weights near 0.
    d = rng.uniform(3e-5, 8e-5, size=(rows, n_blocks, 1)).astype(np.float16)
    dmin = (d.astype(np.float32) * 7.5).astype(np.float16)
    d_dmin = np.concatenate([d, dmin], axis=-1)
    blocks[:, :, :4] = d_dmin.view(np.uint8)
    return blocks.reshape(rows, -1)


def _synthesize_random_state(
    checkpoint_path: str,
    target_device: torch.device,
    debug: Any,
    *,
    weight_seed: int = 1234,
) -> dict[str, torch.Tensor]:
    from omegaconf import OmegaConf

    from localsr.video_models.seedvr2.vendor.common.config import create_object, load_config
    from localsr.video_models.seedvr2.vendor.core.model_loader import GGUFTensor
    from localsr.video_models.seedvr2.vendor.utils import model_registry  # noqa: F401

    filename = os.path.basename(checkpoint_path)
    is_vae = "vae" in filename.lower()
    is_gguf = filename.endswith(".gguf")
    is_fp8 = "fp8" in filename.lower()

    if is_vae:
        cfg = load_config(os.path.join(seedvr2_engine.PACKAGE_DIR, "configs_3b", "main.yaml"))
        vae_cfg = load_config(
            os.path.join(
                seedvr2_engine.PACKAGE_DIR,
                "src/models/video_vae_v3/s8_c16_t4_inflation_sd3.yaml",
            )
        )
        cfg.vae.model = OmegaConf.merge(cfg.vae.model, vae_cfg)
        with torch.device("meta"):
            meta_model = create_object(cfg.vae.model)
    else:
        if "1.4b" in filename.lower():
            folder = "configs_1_4b"
        elif "7b" in filename.lower():
            folder = "configs_7b"
        else:
            folder = "configs_3b"
        cfg = load_config(os.path.join(seedvr2_engine.PACKAGE_DIR, folder, "main.yaml"))
        with torch.device("meta"):
            meta_model = create_object(cfg.dit.model)

    gen = torch.Generator(device="cpu").manual_seed(weight_seed + (1 if is_vae else 0))
    rng = np.random.default_rng(weight_seed + (1 if is_vae else 0))
    gguf_mod = None
    if is_gguf:
        import gguf as gguf_mod

    state: dict[str, torch.Tensor] = {}
    # Collect Linear weight names for Q4_K quantization when building GGUF.
    linear_weight_names: set[str] = set()
    if is_gguf:
        for mod_name, mod in meta_model.named_modules():
            if isinstance(mod, torch.nn.Linear):
                linear_weight_names.add(f"{mod_name}.weight" if mod_name else "weight")

    for name, param in meta_model.named_parameters():
        shape = param.shape
        if is_gguf and name in linear_weight_names and param.ndim == 2 and shape[1] % 256 == 0:
            q4 = _random_q4_k_bytes(rng, shape[0], shape[1])
            raw = torch.from_numpy(q4).to(target_device)
            state[name] = GGUFTensor(
                raw,
                tensor_type=gguf_mod.GGMLQuantizationType.Q4_K,
                tensor_shape=shape,
                debug=debug,
            )
            continue

        if "norm" in name and name.endswith(".weight"):
            t = torch.ones(shape, dtype=torch.float32)
        elif name.endswith(".bias") or "shift" in name:
            t = torch.zeros(shape, dtype=torch.float32)
        elif "scale" in name:
            t = torch.ones(shape, dtype=torch.float32)
        else:
            t = torch.randn(shape, generator=gen, dtype=torch.float32) * 0.02

        if is_fp8 and not is_vae and param.ndim >= 2:
            t = t.to(torch.float8_e4m3fn)
        else:
            t = t.to(torch.float16)
        state[name] = t.to(target_device)

    for name, buf in meta_model.named_buffers():
        # Skip non-persistent buffers (e.g., rotary_embedding_torch cached_freqs/dummy).
        parent = meta_model
        parts = name.split(".")
        for part in parts[:-1]:
            parent = getattr(parent, part)
        if parts[-1] in getattr(parent, "_non_persistent_buffers_set", ()):
            continue
        if name.endswith(".freqs"):
            # Recreate valid RoPE inverse frequencies (1D tensor).
            dim = buf.numel() * 2
            freqs = 1.0 / (10000.0 ** (torch.arange(0, dim, 2, dtype=torch.float32) / dim))
            state[name] = freqs.to(target_device)
        else:
            state[name] = torch.zeros(buf.shape, dtype=torch.float16, device=target_device)

    del meta_model
    return state


@contextlib.contextmanager
def _random_bundle_context(model_name: str, weight_seed: int = 1234):
    """Create a zero-byte bundle dir and intercept weight loading with seeded random tensors."""
    from localsr.video_models.seedvr2.vendor.core import model_loader

    dit_filename = MODEL_FILENAMES[model_name]
    original_loader = model_loader.load_quantized_state_dict

    with tempfile.TemporaryDirectory(prefix="seedvr2_rand_bundle_") as tmpdir:
        bundle = Path(tmpdir)
        (bundle / seedvr2_engine.VAE_FILENAME).write_bytes(b"")
        (bundle / dit_filename).write_bytes(b"")
        sentinel_paths = {
            os.path.realpath(str(bundle / seedvr2_engine.VAE_FILENAME)),
            os.path.realpath(str(bundle / dit_filename)),
        }

        def patched_loader(checkpoint_path, device=None, debug=None):
            target_dev = torch.device("cpu") if device is None else device
            if os.path.realpath(checkpoint_path) in sentinel_paths:
                return _synthesize_random_state(
                    checkpoint_path, target_dev, debug, weight_seed=weight_seed
                )
            return original_loader(checkpoint_path, target_dev, debug)

        model_loader.load_quantized_state_dict = patched_loader
        try:
            yield bundle, dit_filename
        finally:
            model_loader.load_quantized_state_dict = original_loader


def _make_synthetic_frames(frames: int, width: int, height: int, seed: int = 7) -> list[np.ndarray]:
    """Generate deterministic textured RGB uint8 frames with gentle motion."""
    rng = np.random.default_rng(seed)
    base = rng.integers(32, 224, size=(height, width, 3), dtype=np.uint8)
    # Add smooth spatial gradient so color transfer / wavelet blur exercise non-degenerate CDFs.
    gx = np.linspace(0, 64, width, dtype=np.uint8)[None, :, None]
    gy = np.linspace(0, 64, height, dtype=np.uint8)[:, None, None]
    base = ((base.astype(np.int16) + gx + gy) % 256).astype(np.uint8)
    result = []
    for idx in range(frames):
        shifted = np.roll(base, shift=idx * 2, axis=1)
        result.append(np.ascontiguousarray(shifted))
    return result


def _output_sha256(frames: list[np.ndarray]) -> str:
    h = hashlib.sha256()
    for f in frames:
        h.update(np.ascontiguousarray(f).tobytes())
    return h.hexdigest()


def _mean_ssim(reference: list[np.ndarray], actual: list[np.ndarray]) -> float:
    import cv2

    def blur(image):
        return cv2.GaussianBlur(image, (11, 11), 1.5)

    scores = []
    for ref, out in zip(reference, actual, strict=True):
        x, y = ref.astype(np.float32) / 255, out.astype(np.float32) / 255
        mx, my = blur(x), blur(y)
        vx, vy = blur(x * x) - mx * mx, blur(y * y) - my * my
        covariance = blur(x * y) - mx * my
        ssim = ((2 * mx * my + 0.0001) * (2 * covariance + 0.0009)) / (
            (mx * mx + my * my + 0.0001) * (vx + vy + 0.0009)
        )
        scores.append(float(ssim.mean()))
    return float(np.mean(scores))


def _compute_psnr(frames_a: list[np.ndarray], frames_b: list[np.ndarray]) -> tuple[float, float]:
    mse_sum = 0.0
    count = 0
    max_abs = 0.0
    for a, b in zip(frames_a, frames_b, strict=True):
        diff = a.astype(np.float64) - b.astype(np.float64)
        mse_sum += float(np.sum(diff * diff))
        count += diff.size
        m = float(np.max(np.abs(diff)))
        if m > max_abs:
            max_abs = m
    mse = mse_sum / max(1, count)
    psnr = float("inf") if mse == 0.0 else 10.0 * math.log10((255.0 * 255.0) / mse)
    return psnr, max_abs


@contextlib.contextmanager
def _instrument_pipeline(engine_obj: seedvr2_engine.SeedVR2Engine, device: str, profile_dit: bool):
    """Wrap key pipeline stages to record synchronized wall time per stage."""
    timings: dict[str, float] = {
        "model_move_s": 0.0,
        "phase1_encode_s": 0.0,
        "phase2_dit_s": 0.0,
        "phase3_decode_s": 0.0,
        "phase4_postprocess_s": 0.0,
        "phase_cache_release_s": 0.0,
        "color_fix_s": 0.0,
        "text_embed_load_s": 0.0,
    }
    dit_breakdown: dict[str, float] = {}
    vae_probe: dict[str, Any] = {"dit_nonfinite": 0}
    cleanups: list[Any] = []

    def _wrap_attr(obj: Any, attr: str, key: str):
        orig = getattr(obj, attr)

        def wrapped(*args, **kwargs):
            _sync_device(device)
            t0 = time.perf_counter()
            out = orig(*args, **kwargs)
            _sync_device(device)
            timings[key] += time.perf_counter() - t0
            return out

        setattr(obj, attr, wrapped)
        cleanups.append((obj, attr, orig))

    _wrap_attr(seedvr2_engine, "encode_all_batches", "phase1_encode_s")
    _wrap_attr(seedvr2_engine, "upscale_all_batches", "phase2_dit_s")
    original_upscale = seedvr2_engine.upscale_all_batches

    def check_dit(*args, **kwargs):
        ctx = original_upscale(*args, **kwargs)
        vae_probe["dit_nonfinite"] += sum(
            int((~torch.isfinite(latent)).sum().item())
            for latent in ctx["all_upscaled_latents"]
            if latent is not None
        )
        return ctx

    seedvr2_engine.upscale_all_batches = check_dit
    cleanups.append((seedvr2_engine, "upscale_all_batches", original_upscale))
    _wrap_attr(seedvr2_engine, "decode_all_batches", "phase3_decode_s")
    _wrap_attr(seedvr2_engine, "postprocess_all_batches", "phase4_postprocess_s")
    _wrap_attr(seedvr2_engine, "load_text_embeddings", "text_embed_load_s")
    _wrap_attr(engine_obj, "_release_phase_cache", "phase_cache_release_s")

    from localsr.video_models.seedvr2.vendor.core import generation_phases
    from localsr.video_models.seedvr2.vendor.optimization import memory_manager

    _wrap_attr(generation_phases, "manage_model_device", "model_move_s")
    _wrap_attr(memory_manager, "manage_model_device", "model_move_s")
    _wrap_attr(generation_phases, "lab_color_transfer", "color_fix_s")

    def _watch_vae(stage: str, part: str):
        runner = engine_obj.runner
        attr = f"vae_{stage}"
        run_stage = getattr(runner, attr)
        vae_probe[f"{stage}_calls"] = 0
        vae_probe[f"{stage}_nonfinite"] = 0
        vae_probe[f"{stage}_fp32_retries"] = 0

        def wrapped(items):
            first_call = stage not in vae_probe
            first_conv = []
            hook = None
            if first_call:
                root = getattr(runner.vae, part, runner.vae)
                conv = next(
                    (
                        m
                        for m in root.modules()
                        if isinstance(m, (torch.nn.Conv3d, torch.nn.Conv2d))
                    ),
                    None,
                )
                if conv is not None:

                    def record_conv(layer, inputs, output):
                        if not first_conv:
                            first_conv.extend(
                                (type(layer).__name__, str(inputs[0].dtype), str(output.dtype))
                            )

                    hook = conv.register_forward_hook(record_conv)
            before = runner.vae_fp32_retries
            try:
                output = run_stage(items)
            finally:
                if hook is not None:
                    hook.remove()
            vae_probe[f"{stage}_calls"] += 1
            vae_probe[f"{stage}_fp32_retries"] += runner.vae_fp32_retries - before
            if not all(torch.isfinite(item).all().item() for item in output):
                vae_probe[f"{stage}_nonfinite"] += 1
            if first_call:
                vae_probe[stage] = {
                    "param_dtype": str(next(runner.vae.parameters()).dtype),
                    "input_dtype": str(items[0].dtype),
                    "first_conv_type_in_out": first_conv,
                    "output_dtype": str(output[0].dtype),
                }
            return output

        setattr(runner, attr, wrapped)
        cleanups.append((runner, attr, run_stage))

    # The round-five CUDA traces capture VAE runtime dtypes and non-finite clips.
    if device.startswith("cuda") or device == "mps":
        _watch_vae("encode", "encoder")
        _watch_vae("decode", "decoder")

    if profile_dit:
        from localsr.video_models.seedvr2.vendor.models.dit_3b import (
            attention as dit3_attn,
        )
        from localsr.video_models.seedvr2.vendor.models.dit_3b import (
            modulation as dit3_mod,
        )
        from localsr.video_models.seedvr2.vendor.models.dit_3b import (
            normalization as dit3_norm,
        )
        from localsr.video_models.seedvr2.vendor.models.dit_3b import (
            rope as dit3_rope,
        )
        from localsr.video_models.seedvr2.vendor.optimization import gguf_ops

        def _wrap_dit_fn(obj: Any, attr: str, key: str):
            dit_breakdown[key] = 0.0
            orig = getattr(obj, attr)

            def wrapped(*args, **kwargs):
                _sync_device(device)
                t0 = time.perf_counter()
                out = orig(*args, **kwargs)
                _sync_device(device)
                dit_breakdown[key] += time.perf_counter() - t0
                return out

            setattr(obj, attr, wrapped)
            cleanups.append((obj, attr, orig))

        _wrap_dit_fn(dit3_attn.FlashAttentionVarlen, "forward", "dit_attention_s")
        _wrap_dit_fn(dit3_rope.NaMMRotaryEmbedding3d, "forward", "dit_rope_s")
        _wrap_dit_fn(dit3_norm.CustomRMSNorm, "forward", "dit_rmsnorm_s")
        _wrap_dit_fn(dit3_mod.AdaSingle, "forward", "dit_adasingle_s")
        _wrap_dit_fn(
            gguf_ops._GGUFQuantizedBase, "get_dequantized_weight_for_compute", "dit_gguf_dequant_s"
        )
        _wrap_dit_fn(gguf_ops.GGUFQuantizedLinear, "forward", "dit_gguf_linear_total_s")

    try:
        yield timings, dit_breakdown, vae_probe
    finally:
        for obj, attr, orig in reversed(cleanups):
            setattr(obj, attr, orig)


def _run_video_io_timing(
    frames: list[np.ndarray],
    out_frames: list[np.ndarray],
    width: int,
    height: int,
) -> tuple[float, float]:
    """Time real PyAV decode_timed_frames and encode_video on temporary MP4 clips."""
    from fractions import Fraction

    from localsr.core.video_io import TimedVideoFrame, decode_timed_frames, encode_video

    with tempfile.TemporaryDirectory(prefix="seedvr2_io_bench_") as tmpdir:
        in_mp4 = str(Path(tmpdir) / "in.mp4")
        out_mp4 = str(Path(tmpdir) / "out.mp4")
        in_timed = [
            TimedVideoFrame(
                index=i,
                rgb=f,
                timestamp=Fraction(i, 24),
                duration=Fraction(1, 24),
                time_base=Fraction(1, 24),
            )
            for i, f in enumerate(frames)
        ]
        encode_video(iter(in_timed), in_mp4, fps=24.0, width=width, height=height)

        t0 = time.perf_counter()
        decoded = list(decode_timed_frames(in_mp4))
        decode_s = time.perf_counter() - t0
        assert len(decoded) == len(frames)

        out_h, out_w = out_frames[0].shape[:2]
        out_timed = [
            TimedVideoFrame(
                index=i,
                rgb=f,
                timestamp=Fraction(i, 24),
                duration=Fraction(1, 24),
                time_base=Fraction(1, 24),
            )
            for i, f in enumerate(out_frames)
        ]
        t0 = time.perf_counter()
        encode_video(iter(out_timed), out_mp4, fps=24.0, width=out_w, height=out_h)
        encode_s = time.perf_counter() - t0
        return decode_s, encode_s


@contextlib.contextmanager
def _variant_context(variant: str, device: str):
    """Apply exactly one optimization candidate (or baseline/combined) and restore on exit."""
    from localsr.video_models.seedvr2.vendor.models.dit_3b import (
        attention as dit3_attn,
    )
    from localsr.video_models.seedvr2.vendor.models.dit_3b import (
        modulation as dit3_mod,
    )
    from localsr.video_models.seedvr2.vendor.models.dit_3b import (
        normalization as dit3_norm,
    )
    from localsr.video_models.seedvr2.vendor.models.dit_3b import (
        rope as dit3_rope,
    )
    from localsr.video_models.seedvr2.vendor.models.dit_3b.nablocks.attention import (
        mmattn as dit3_mmattn,
    )
    from localsr.video_models.seedvr2.vendor.models.dit_7b import (
        modulation as dit7_mod,
    )
    from localsr.video_models.seedvr2.vendor.models.dit_7b import (
        nadit as dit7_nadit,
    )
    from localsr.video_models.seedvr2.vendor.models.dit_7b import (
        rope as dit7_rope,
    )
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules import (
        causal_inflation_lib as vae_conv_lib,
    )
    from localsr.video_models.seedvr2.vendor.optimization import gguf_dequant, gguf_ops
    from localsr.video_models.seedvr2.vendor.utils import color_fix

    saved: dict[tuple[Any, str], Any] = {}

    def _set(obj: Any, attr: str, value: Any) -> None:
        key = (obj, attr)
        if key not in saved:
            saved[key] = getattr(obj, attr)
        setattr(obj, attr, value)

    saved_env: dict[str, str | None] = {}

    def _setenv(name: str, value: str) -> None:
        saved_env.setdefault(name, os.environ.get(name))
        os.environ[name] = value

    orig_cudnn_bench = torch.backends.cudnn.benchmark
    orig_flash = torch.backends.cuda.flash_sdp_enabled() if device.startswith("cuda") else None
    orig_mem = (
        torch.backends.cuda.mem_efficient_sdp_enabled() if device.startswith("cuda") else None
    )
    orig_math = torch.backends.cuda.math_sdp_enabled() if device.startswith("cuda") else None

    overrides: dict[str, Any] = {
        "use_mlx_dit": None,
        "use_mlx_vae": None,
        "keep_resident": False,
        "no_blockswap": False,
        "vae_tile": None,
        "compile_dit": False,
        "compile_vae": False,
        "fp32_compute": False,
        "fp16_vae_autocast": False,
        "fp16_gemm": False,
    }

    rc2 = variant in {"default_opt", "int8_mm", "int8_mm_off", "direct_fp16_vae", "stream_vae"}
    try:
        if not rc2:
            # Reset every opt-in toggle to exact RC2 baseline first.
            _set(vae_conv_lib, "MPS_CONV3D_AS_CONV2D", False)
            _set(color_fix, "FAST_COLOR_FIX", False)
            _set(dit3_mod, "FAST_ADA_BROADCAST", False)
            _set(dit7_mod, "FAST_ADA_BROADCAST", False)
            _set(dit3_rope, "FAST_ROPE_CACHE", False)
            _set(dit7_rope, "FAST_ROPE_CACHE", False)
            _set(dit3_mmattn, "FAST_TEXT_REPEAT", False)
            _set(dit3_attn, "FAST_BATCHED_VARLEN_SDPA", False)
            _set(dit3_norm, "FAST_FUSED_RMSNORM", False)
            _set(gguf_dequant, "FAST_GGUF_DEQUANT", False)
            _set(gguf_ops, "FAST_GGUF_DIRECT_DTYPE", False)
            overrides["use_mlx_dit"] = False
            overrides["use_mlx_vae"] = False

            # Simulate upstream dit_7b disable_cache=True bug unless testing the fix.
            if variant not in ("dit_7b_cache_fix", "rocm_all_safe"):
                orig_7b_fwd = dit7_nadit.NaDiT.forward

                def _rc2_7b_fwd(self, vid, txt, vid_shape, txt_shape, timestep, disable_cache=True):
                    return orig_7b_fwd(
                        self, vid, txt, vid_shape, txt_shape, timestep, disable_cache=True
                    )

                _set(dit7_nadit.NaDiT, "forward", _rc2_7b_fwd)

        if variant in ("dit_structural", "rocm_all_safe"):
            _set(dit3_mod, "FAST_ADA_BROADCAST", True)
            _set(dit7_mod, "FAST_ADA_BROADCAST", True)
            _set(dit3_rope, "FAST_ROPE_CACHE", True)
            _set(dit7_rope, "FAST_ROPE_CACHE", True)
            _set(dit3_mmattn, "FAST_TEXT_REPEAT", True)
            _set(dit3_attn, "FAST_BATCHED_VARLEN_SDPA", True)
        if variant in ("fused_rmsnorm", "rocm_all_safe"):
            _set(dit3_norm, "FAST_FUSED_RMSNORM", True)
        if variant in ("gguf_fast_dequant", "gguf_direct_dtype", "rocm_all_safe"):
            _set(gguf_dequant, "FAST_GGUF_DEQUANT", True)
        if variant == "gguf_direct_dtype":
            _set(gguf_ops, "FAST_GGUF_DIRECT_DTYPE", True)
        if variant in ("color_fix_scatter", "rocm_all_safe"):
            _set(color_fix, "FAST_COLOR_FIX", True)
        if variant == "vae_mps_conv2d":
            _set(vae_conv_lib, "MPS_CONV3D_AS_CONV2D", True)
        if variant == "mlx_dit_bf16":
            overrides["use_mlx_dit"] = True
        if variant in ("keep_resident", "rocm_all_safe"):
            overrides["keep_resident"] = True
        if variant in ("no_blockswap", "rocm_all_safe"):
            overrides["no_blockswap"] = True
        if variant in ("vae_tile_256", "rocm_all_safe"):
            overrides["vae_tile"] = 256
        if variant == "vae_tile_512":
            overrides["vae_tile"] = 512
        if variant in ("miopen_fast", "rocm_all_safe"):
            torch.backends.cudnn.benchmark = True
        if variant in ("int8_mm_off", "int8_mm"):
            _setenv("LSR_SEEDVR2_INT8_MM", "1" if variant == "int8_mm" else "0")
        if variant == "direct_fp16_vae":
            _setenv("LSR_SEEDVR2_VAE_FP16", "1")
        if variant == "stream_vae":
            _setenv("LSR_SEEDVR2_VAE_STREAM", "1")
        if variant in {"sdpa_flash", "sdpa_efficient", "sdpa_math"} and device.startswith("cuda"):
            # Some shapes and dtypes (including T4's fp32 fallback) lack a
            # fused kernel. Keep math available for those calls.
            nvidia = torch.version.hip is None
            capability = torch.cuda.get_device_capability(device) if nvidia else (0, 0)
            torch.backends.cuda.enable_flash_sdp(
                variant == "sdpa_flash"
                and capability >= (8, 0)
                and torch.backends.cuda.is_flash_attention_available()
            )
            torch.backends.cuda.enable_mem_efficient_sdp(
                variant == "sdpa_efficient" and capability >= (7, 0)
            )
            torch.backends.cuda.enable_math_sdp(True)
        if variant == "compile_dit":
            overrides["compile_dit"] = True
        if variant == "compile_vae":
            overrides["compile_vae"] = True
        if variant == "compile_gguf_dequant":
            _set(gguf_dequant, "FAST_GGUF_DEQUANT", True)
            compiled_q4 = torch.compile(gguf_dequant.dequantize_blocks_Q4_K, mode="default")
            new_map = gguf_dequant.dequantize_functions.copy()
            import gguf as _gguf

            new_map[_gguf.GGMLQuantizationType.Q4_K] = compiled_q4
            _set(gguf_dequant, "dequantize_functions", new_map)
        if variant in {"fp32_compute", "fp16_gemm_fp32", "fp16_gemm_fp16_vae"}:
            overrides["fp32_compute"] = True
        if variant in {"fp16_gemm_fp32", "fp16_gemm_fp16_vae"}:
            if (
                not device.startswith("cuda")
                or torch.version.hip is not None
                or torch.cuda.get_device_capability(device) < (7, 0)
            ):
                raise ValueError("FP16 GEMM with FP32 output needs NVIDIA Tensor Cores.")
            overrides["fp16_gemm"] = True
        if variant in {"fp16_vae_only", "fp16_gemm_fp16_vae"}:
            if not device.startswith("cuda"):
                raise ValueError("FP16 VAE autocast requires a CUDA or ROCm device.")
            overrides["fp16_vae_autocast"] = True

        # Intercept setup_generation_context / prepare_runner for engine-level knobs.
        orig_setup = seedvr2_engine.setup_generation_context
        orig_prepare = seedvr2_engine.prepare_runner

        def wrapped_setup(*a, **kw):
            ctx = orig_setup(*a, **kw)
            if overrides["fp32_compute"]:
                ctx["compute_dtype"] = torch.float32
            return ctx

        def wrapped_plan(device, low_memory, **_kwargs):
            if not device.startswith("cuda"):
                return SeedMemoryPlan(False, 5, 128, 0, False)
            swap = low_memory and not (overrides["no_blockswap"] or overrides["keep_resident"])
            return SeedMemoryPlan(
                low_memory,
                5 if low_memory else 9,
                128 if low_memory else 512,
                32 if swap else 0,
                low_memory and not overrides["keep_resident"],
                overrides["keep_resident"],
            )

        def wrapped_prepare(*a, **kw):
            if not rc2:
                kw["ctx"]["dit_fp16_gemm"] = overrides["fp16_gemm"]
                kw["ctx"]["vae_fp16_autocast"] = overrides["fp16_vae_autocast"]
            if overrides["keep_resident"]:
                kw["ctx"]["vae_offload_device"] = None
            if not rc2:
                ts = int(overrides["vae_tile"] or kw["encode_tile_size"][0])
                ov = ts // 8
                kw["encode_tile_size"] = (ts, ts)
                kw["encode_tile_overlap"] = (ov, ov)
                kw["decode_tile_size"] = (ts, ts)
                kw["decode_tile_overlap"] = (ov, ov)
            if overrides["compile_dit"]:
                kw["torch_compile_args_dit"] = {
                    "backend": "inductor",
                    "mode": "default",
                    "fullgraph": False,
                    "dynamic": False,
                    "dynamo_cache_size_limit": 64,
                    "dynamo_recompile_limit": 128,
                }
            if overrides["compile_vae"]:
                kw["torch_compile_args_vae"] = {
                    "backend": "inductor",
                    "mode": "default",
                    "fullgraph": False,
                    "dynamic": False,
                    "dynamo_cache_size_limit": 64,
                    "dynamo_recompile_limit": 128,
                }
            return orig_prepare(*a, **kw)

        if not rc2:
            _set(seedvr2_engine, "seed_memory_plan", wrapped_plan)
        _set(seedvr2_engine, "setup_generation_context", wrapped_setup)
        _set(seedvr2_engine, "prepare_runner", wrapped_prepare)

        yield overrides
    finally:
        for (obj, attr), old_val in reversed(list(saved.items())):
            setattr(obj, attr, old_val)
        for name, old_env in saved_env.items():
            if old_env is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old_env
        torch.backends.cudnn.benchmark = orig_cudnn_bench
        if device.startswith("cuda") and orig_flash is not None:
            torch.backends.cuda.enable_flash_sdp(orig_flash)
            torch.backends.cuda.enable_mem_efficient_sdp(orig_mem)
            torch.backends.cuda.enable_math_sdp(orig_math)


def run_once(args: argparse.Namespace, variant: str) -> tuple[dict[str, Any], list[np.ndarray]]:
    width, height = (int(v) for v in args.size.lower().split("x"))
    resolution = args.resolution
    device = args.device
    if device == "auto":
        if torch.cuda.is_available():
            device = "cuda:0"
        elif torch.backends.mps.is_available():
            device = "mps"
        else:
            device = "cpu"

    if args.cap_gib and device.startswith("cuda") and torch.cuda.is_available():
        _, total = torch.cuda.mem_get_info(device)
        frac = min(1.0, (args.cap_gib * (1024**3)) / float(total))
        torch.cuda.set_per_process_memory_fraction(frac, torch.device(device).index or 0)

    if device.startswith("cuda") and torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats(device)

    references = getattr(args, "reference_images", None)
    if references is None:
        frames = _make_synthetic_frames(args.frames, width, height, seed=7)
    else:
        frames = [
            np.asarray(image.resize((width, height), Image.Resampling.LANCZOS)).copy()
            for image in references
        ]

    model_id = args.model if args.model in VIDEO_CATALOG_BY_ID else ""
    use_random = args.weights == "random"
    bundle_ctx = (
        _random_bundle_context(args.model, weight_seed=args.weight_seed)
        if use_random
        else contextlib.nullcontext((Path(args.weights), MODEL_FILENAMES[args.model]))
    )

    with (
        _variant_context(variant, device) as overrides,
        bundle_ctx as (bundle_dir, _dit_filename),
        contextlib.ExitStack() as cleanup,
    ):
        if args.cap_gib and device.startswith("cuda"):
            original_read_memory = seedvr2_engine.read_memory

            def capped_memory(selected):
                memory = original_read_memory(selected)
                memory["device_free_memory"] = min(
                    memory.get("device_free_memory", 0), int(args.cap_gib * 2**30)
                )
                return memory

            cleanup.enter_context(patch.object(seedvr2_engine, "read_memory", capped_memory))
        t_init0 = time.perf_counter()
        eng = seedvr2_engine.SeedVR2Engine(
            str(bundle_dir),
            device,
            "fp16",
            debug=args.debug,
            low_memory=args.low_memory,
            model_id=model_id,
            total_frames=args.frames,
            output_size=(
                round(width * resolution / min(width, height)),
                round(height * resolution / min(width, height)),
            ),
        )
        cleanup.callback(eng.close)
        checkpoint_name = eng.dit_model
        if args.model == "seedvr2_3b_int8" and checkpoint_name != MODEL_FILENAMES[args.model]:
            raise ValueError("Use a dedicated INT8 benchmark bundle with the old 3B ConvRot file.")
        if overrides["use_mlx_vae"] is not None:
            eng._mlx_vae_enabled = bool(overrides["use_mlx_vae"])
            eng.ctx["use_mlx_vae"] = bool(overrides["use_mlx_vae"])
        if overrides["use_mlx_dit"] is not None:
            eng._mlx_dit_enabled = bool(overrides["use_mlx_dit"])
            eng.ctx["use_mlx_dit"] = bool(overrides["use_mlx_dit"])
        _sync_device(device)
        init_s = time.perf_counter() - t_init0

        window = args.batch_size if args.batch_size > 0 else eng.max_temporal_window
        overlap = args.overlap

        out_frames: list[np.ndarray] = []
        chunk_count = 0
        prep_s = 0.0
        peak_alloc = 0.0
        peak_resv = 0.0

        with _instrument_pipeline(eng, device, args.profile_dit) as (
            timings,
            dit_breakdown,
            vae_probe,
        ):
            t_run0 = time.perf_counter()
            if args.stream_chunks:
                # Mirror WorkerServer._run_temporal_video_job_frames streaming chunks.
                idx = 0
                prev_tail: list[np.ndarray] = []
                recent: list[np.ndarray] = []
                while idx < len(frames):
                    step = window - len(prev_tail) if prev_tail else window
                    chunk = frames[idx : idx + step]
                    idx += len(chunk)
                    context = (
                        recent[-min(len(recent), window - len(chunk)) :]
                        if len(chunk) < step and recent
                        else prev_tail
                    )
                    t_p0 = time.perf_counter()
                    prepared = [eng.prepare_frame(f, resolution) for f in (context + chunk)]
                    prep_s += time.perf_counter() - t_p0
                    res = eng.process_frames(
                        prepared,
                        resolution=resolution,
                        batch_size=window,
                        temporal_overlap=len(context),
                        seed=42,
                        tile_callback=(lambda *a: None) if args.simulate_preview_cb else None,
                    )
                    out_frames.extend(res[len(context) :])
                    prev_tail = (context + chunk)[-overlap:] if overlap > 0 else []
                    recent = (recent + chunk)[-(window - 1) :] if window > 1 else []
                    chunk_count += 1
                    a, r = _device_memory_gib(device)
                    peak_alloc = max(peak_alloc, a)
                    peak_resv = max(peak_resv, r)
            else:
                t_p0 = time.perf_counter()
                prepared = [eng.prepare_frame(f, resolution) for f in frames]
                prep_s += time.perf_counter() - t_p0
                out_frames = eng.process_frames(
                    prepared,
                    resolution=resolution,
                    batch_size=window,
                    temporal_overlap=overlap,
                    seed=42,
                    tile_callback=(lambda *a: None) if args.simulate_preview_cb else None,
                )
                chunk_count = 1
                a, r = _device_memory_gib(device)
                peak_alloc = max(peak_alloc, a)
                peak_resv = max(peak_resv, r)

            _sync_device(device)
            process_total_s = time.perf_counter() - t_run0

        video_decode_s = 0.0
        video_encode_s = 0.0
        if args.with_video_io:
            video_decode_s, video_encode_s = _run_video_io_timing(frames, out_frames, width, height)

        from localsr.video_models.seedvr2.int8_convrot import _int8_mm_probe

        int8_mm_probed = (
            _int8_mm_probe.get(str(torch.device(device)), False) if variant == "int8_mm" else False
        )
        direct_fp16_vae = bool(eng.ctx.get("vae_direct_fp16"))
        del eng
        gc.collect()
        if device == "mps" and torch.backends.mps.is_available():
            torch.mps.empty_cache()
        elif device.startswith("cuda") and torch.cuda.is_available():
            torch.cuda.empty_cache()

    e2e_s = process_total_s + video_decode_s + video_encode_s
    n_frames = len(frames)
    stages_s = {
        "init_s": round(init_s, 4),
        "video_decode_s": round(video_decode_s, 4),
        "frame_prep_s": round(prep_s, 4),
        "phase1_encode_s": round(timings["phase1_encode_s"], 4),
        "phase2_dit_s": round(timings["phase2_dit_s"], 4),
        "phase3_decode_s": round(timings["phase3_decode_s"], 4),
        "phase4_postprocess_s": round(timings["phase4_postprocess_s"], 4),
        "color_fix_s": round(timings["color_fix_s"], 4),
        "model_move_s": round(timings["model_move_s"], 4),
        "phase_cache_release_s": round(timings["phase_cache_release_s"], 4),
        "text_embed_load_s": round(timings["text_embed_load_s"], 4),
        "video_encode_s": round(video_encode_s, 4),
        "process_total_s": round(process_total_s, 4),
        "e2e_total_s": round(e2e_s, 4),
    }
    stages_spf = {k.replace("_s", "_spf"): round(v / n_frames, 4) for k, v in stages_s.items()}

    record: dict[str, Any] = {
        "variant": variant,
        "model": args.model,
        "checkpoint": checkpoint_name,
        "device": device,
        "weights": "random" if use_random else str(args.weights),
        "frames": n_frames,
        "input_size": f"{width}x{height}",
        "output_size": f"{out_frames[0].shape[1]}x{out_frames[0].shape[0]}",
        "resolution": resolution,
        "batch_size": window,
        "chunks": chunk_count,
        "stream_chunks": args.stream_chunks,
        "low_memory": args.low_memory,
        "seconds_total": round(e2e_s, 4),
        "seconds_per_frame": round(e2e_s / n_frames, 4),
        "stages_s": stages_s,
        "stages_spf": stages_spf,
        "peak_allocated_gib": round(peak_alloc, 3),
        "peak_reserved_gib": round(peak_resv, 3),
        "peak_rss_gib": round(_process_max_rss_gib(), 3),
        "output_hash": _output_sha256(out_frames),
        "int8_mm_probed": int8_mm_probed,
        "direct_fp16_vae": direct_fp16_vae,
        "psnr_vs_baseline": None,
        "max_abs_diff_vs_baseline": None,
        "localsr_file": localsr.__file__,
        "torch_version": torch.__version__,
    }
    if vae_probe:
        record["vae_probe"] = vae_probe
    if dit_breakdown:
        record["dit_breakdown_s"] = {k: round(v, 4) for k, v in dit_breakdown.items()}
    return record, out_frames


def main() -> int:
    parser = argparse.ArgumentParser(description="SeedVR2 performance profiler and benchmark.")
    parser.add_argument("--variant", default="baseline", help="baseline|<name>|all")
    parser.add_argument("--weights", default="random", help="random|<bundle_dir>")
    parser.add_argument("--model", default="seedvr2_3b_q4", choices=sorted(MODEL_FILENAMES))
    parser.add_argument("--device", default="auto")
    parser.add_argument("--frames", type=int, default=17)
    parser.add_argument("--size", default="960x540", help="Input WxH, e.g. 960x540 or 1280x720")
    parser.add_argument("--resolution", type=int, default=720, help="Target shortest edge")
    parser.add_argument("--batch-size", type=int, default=0, help="0 = engine.max_temporal_window")
    parser.add_argument("--overlap", type=int, default=0)
    parser.add_argument("--stream-chunks", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--low-memory", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--cap-gib", type=float, default=0.0)
    parser.add_argument("--weight-seed", type=int, default=1234)
    parser.add_argument("--with-video-io", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--profile-dit", action="store_true")
    parser.add_argument("--simulate-preview-cb", action="store_true")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--repeats", type=int, default=1, help="Timed repeats per variant (median)")
    parser.add_argument(
        "--baseline-npz",
        default="",
        help="Optional .npz file to save baseline output frames or compare another variant against",
    )
    parser.add_argument("--out", default="", help="Optional JSONL output file")
    parser.add_argument(
        "--reference-frames",
        type=Path,
        help="Directory of f*.png high-resolution frames to downsample for ground-truth evaluation",
    )
    parser.add_argument("--crop-dir", type=Path, help="Save center crops of reference and output")
    args = parser.parse_args()
    if args.model == "seedvr2_3b_int8" and args.weights == "random":
        parser.error("seedvr2_3b_int8 needs the real INT8 ConvRot checkpoint: --weights <bundle>")

    worktree_src = str(Path(__file__).resolve().parents[1] / "src")
    assert Path(localsr.__file__).resolve().is_relative_to(Path(worktree_src).resolve()), (
        f"localsr imported from {localsr.__file__}, expected under {worktree_src}"
    )

    args.reference_images = None
    if args.reference_frames is not None:
        width, height = (int(v) for v in args.size.lower().split("x"))
        w_out, h_out = [
            max(2, int(v * args.resolution / min(width, height)) // 2 * 2) for v in (width, height)
        ]
        files = sorted(args.reference_frames.glob("f*.png"))[: args.frames]
        if len(files) != args.frames:
            parser.error(f"Expected {args.frames} f*.png frames in {args.reference_frames}")
        args.reference_images = []
        for path in files:
            with Image.open(path) as frame:
                args.reference_images.append(
                    ImageOps.fit(frame.convert("RGB"), (w_out, h_out), Image.Resampling.LANCZOS)
                )

    resolved_device = args.device
    if resolved_device == "auto":
        if torch.cuda.is_available():
            resolved_device = "cuda:0"
        elif torch.backends.mps.is_available():
            resolved_device = "mps"
        else:
            resolved_device = "cpu"

    if args.variant == "all":
        variants = []
        for v in ALL_VARIANTS:
            if v in ("int8_mm_off", "int8_mm") and args.model != "seedvr2_3b_int8":
                continue
            if resolved_device == "mps" and v in CUDA_ONLY_VARIANTS:
                continue
            if resolved_device.startswith("cuda") and v in MPS_ONLY_VARIANTS:
                continue
            if resolved_device == "cpu" and (v in MPS_ONLY_VARIANTS or v in CUDA_ONLY_VARIANTS):
                continue
            variants.append(v)
    else:
        variants = [v.strip() for v in args.variant.split(",") if v.strip()]

    unknown = set(variants).difference(ALL_VARIANTS)
    if unknown or not variants:
        parser.error(f"Unknown benchmark variants: {', '.join(sorted(unknown))}")

    baseline_frames: list[np.ndarray] | None = None
    if args.baseline_npz and Path(args.baseline_npz).is_file() and "baseline" not in variants:
        loaded = np.load(args.baseline_npz)
        baseline_frames = [loaded[f"f{i}"] for i in range(len(loaded.files))]

    import statistics

    failed = False
    for variant in variants:
        try:
            run_recs: list[dict[str, Any]] = []
            out_frames: list[np.ndarray] = []
            for _ in range(max(1, args.repeats)):
                rec_i, out_frames = run_once(args, variant)
                run_recs.append(rec_i)
            rec = dict(run_recs[0])
            if "vae_probe" in rec:
                rec["dit_nonfinite_total"] = sum(r["vae_probe"]["dit_nonfinite"] for r in run_recs)
                for suffix in ("nonfinite", "fp32_retries"):
                    rec[f"vae_{suffix}_total"] = sum(
                        r["vae_probe"].get(f"{stage}_{suffix}", 0)
                        for r in run_recs
                        for stage in ("encode", "decode")
                    )
            rec["repeats"] = len(run_recs)
            rec["runs_total_s"] = [r["seconds_total"] for r in run_recs]
            rec["output_hashes"] = [r.get("output_hash") for r in run_recs]
            if len(run_recs) > 1:
                rec["seconds_total"] = round(
                    statistics.median(r["seconds_total"] for r in run_recs), 4
                )
                rec["seconds_per_frame"] = round(rec["seconds_total"] / rec["frames"], 4)
                rec["stages_s"] = {
                    k: round(statistics.median(r["stages_s"][k] for r in run_recs), 4)
                    for k in rec["stages_s"]
                }
                rec["stages_spf"] = {
                    k.replace("_s", "_spf"): round(v / rec["frames"], 4)
                    for k, v in rec["stages_s"].items()
                }
                rec["peak_allocated_gib"] = max(r["peak_allocated_gib"] for r in run_recs)
                rec["peak_reserved_gib"] = max(r["peak_reserved_gib"] for r in run_recs)

            if variant == "baseline" or variant == os.environ.get("BENCH_REF_VARIANT"):
                baseline_frames = out_frames
                if args.baseline_npz:
                    np.savez(args.baseline_npz, **{f"f{i}": f for i, f in enumerate(out_frames)})
            elif baseline_frames is not None:
                psnr, max_diff = _compute_psnr(baseline_frames, out_frames)
                rec["psnr_vs_baseline"] = None if math.isinf(psnr) else round(psnr, 3)
                rec["max_abs_diff_vs_baseline"] = round(max_diff, 4)
                frame_psnr = min(
                    _compute_psnr([a], [b])[0]
                    for a, b in zip(baseline_frames, out_frames, strict=True)
                )
                rec["min_frame_psnr_vs_baseline"] = (
                    None if math.isinf(frame_psnr) else round(frame_psnr, 3)
                )
                # Adjacent-frame differences expose flicker hidden by clip-average PSNR.
                temporal_mse = [
                    float(
                        np.mean(((b1.astype(np.float32) - b0) - (a1.astype(np.float32) - a0)) ** 2)
                    )
                    for a0, a1, b0, b1 in zip(
                        baseline_frames[:-1],
                        baseline_frames[1:],
                        out_frames[:-1],
                        out_frames[1:],
                        strict=True,
                    )
                ]
                rec["temporal_delta_rmse_vs_baseline"] = (
                    round(math.sqrt(statistics.mean(temporal_mse)), 4) if temporal_mse else 0.0
                )
            if args.reference_images is not None:
                reference = [
                    np.asarray(
                        image.resize((output.shape[1], output.shape[0]), Image.Resampling.LANCZOS)
                    )
                    for image, output in zip(args.reference_images, out_frames, strict=True)
                ]
                psnr, max_diff = _compute_psnr(reference, out_frames)
                rec["psnr_vs_ground_truth"] = None if math.isinf(psnr) else round(psnr, 3)
                rec["ssim_vs_ground_truth"] = round(_mean_ssim(reference, out_frames), 5)
                rec["max_abs_diff_vs_ground_truth"] = round(max_diff, 4)
                if args.crop_dir is not None:
                    args.crop_dir.mkdir(parents=True, exist_ok=True)
                    middle = len(out_frames) // 2
                    h, w = reference[middle].shape[:2]
                    dx, dy = min(128, w // 2), min(96, h // 2)
                    box = (w // 2 - dx, h // 2 - dy, w // 2 + dx, h // 2 + dy)
                    Image.fromarray(reference[middle]).crop(box).save(
                        args.crop_dir / "reference.png"
                    )
                    Image.fromarray(out_frames[middle]).crop(box).save(
                        args.crop_dir / f"{variant}.png"
                    )
        except Exception as exc:
            failed = True
            rec = {
                "variant": variant,
                "model": args.model,
                "device": resolved_device,
                "error": f"{type(exc).__name__}: {exc}",
            }

        line = json.dumps(rec, sort_keys=False)
        print(line, flush=True)
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
