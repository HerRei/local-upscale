#!/usr/bin/env python3
"""Benchmark shared kernels on RC2 model paths (JSONL + paired 95% CIs)."""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import math
import os
import statistics
import sys
import tempfile
import time
from collections import Counter
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

import torch
from torch.nn import functional as F
from torch.utils._python_dispatch import TorchDispatchMode

import localsr

# Two-sided 95% Student-t critical values by degrees of freedom (df = n - 1).
_T_CRIT_95: dict[int, float] = {
    1: 12.706,
    2: 4.303,
    3: 3.182,
    4: 2.776,
    5: 2.571,
    6: 2.447,
    7: 2.365,
    8: 2.306,
    9: 2.262,
    10: 2.228,
    11: 2.201,
    12: 2.179,
    14: 2.145,
    19: 2.093,
    29: 2.045,
}


def _t_crit_95(df: int) -> float:
    if df <= 0:
        return float("inf")
    if df in _T_CRIT_95:
        return _T_CRIT_95[df]
    if df > 29:
        return 1.96
    lower = max(k for k in _T_CRIT_95 if k < df)
    return _T_CRIT_95[lower]


def paired_ci95(base_vals: list[float], cand_vals: list[float]) -> dict[str, float | bool | None]:
    """Paired 95% confidence interval for ``cand - base`` across interleaved samples."""
    n = min(len(base_vals), len(cand_vals))
    if n < 2:
        return {
            "n": n,
            "diff_mean_s": None,
            "diff_ci95_low_s": None,
            "diff_ci95_high_s": None,
            "pct_change_mean": None,
            "excludes_zero": False,
        }
    diffs = [cand_vals[i] - base_vals[i] for i in range(n)]
    mean_d = statistics.fmean(diffs)
    mean_b = statistics.fmean(base_vals[:n])
    sd = statistics.stdev(diffs)
    half = _t_crit_95(n - 1) * sd / math.sqrt(n)
    lo, hi = mean_d - half, mean_d + half
    return {
        "n": n,
        "diff_mean_s": mean_d,
        "diff_ci95_low_s": lo,
        "diff_ci95_high_s": hi,
        "pct_change_mean": (100.0 * mean_d / mean_b) if mean_b else None,
        "excludes_zero": (lo > 0.0) or (hi < 0.0),
    }


def sync(device: torch.device) -> None:
    if device.type == "mps":
        torch.mps.synchronize()
    elif device.type == "cuda":
        torch.cuda.synchronize(device)


class OpProfile(TorchDispatchMode):
    """Diagnostic synchronized operator timing, outside the end-to-end samples."""

    def __init__(self, device):
        self.device = device
        self.calls = Counter()
        self.seconds = Counter()

    def __torch_dispatch__(self, func, types, args=(), kwargs=None):
        sync(self.device)
        start = time.perf_counter()
        result = func(*args, **(kwargs or {}))
        sync(self.device)
        key = str(func)
        if key.startswith(("aten._to_copy", "aten.to.")) and isinstance(result, torch.Tensor):
            key += f" {args[0].device.type}->{result.device.type}"
        self.calls[key] += 1
        self.seconds[key] += time.perf_counter() - start
        return result


def init_random(module, *, dtype, device, seed):
    """Populate the real parameter shapes one tensor at a time to bound host copies."""
    generator = torch.Generator().manual_seed(seed)
    for name, param in module.named_parameters():
        value = torch.empty(param.shape, dtype=dtype)
        if name.endswith("bias") or name.endswith("shift_table"):
            value.zero_()
        elif "gamma" in name or (param.ndim == 1 and name.endswith("weight")):
            value.fill_(1)
        elif param.ndim >= 2:
            limit = 1 / math.sqrt(math.prod(param.shape[1:]))
            value.uniform_(-limit, limit, generator=generator)
        else:
            value.zero_()
        parent, _, field = name.rpartition(".")
        setattr(
            module.get_submodule(parent),
            field,
            torch.nn.Parameter(value.to(device), requires_grad=False),
        )
    return module.eval()


def timed_method(stack, module, name, stage, device, stages):
    method = getattr(module, name)

    @functools.wraps(method)
    def timed(*args, **kwargs):
        sync(device)
        start = time.perf_counter()
        result = method(*args, **kwargs)
        sync(device)
        stages[stage] += time.perf_counter() - start
        return result

    stack.enter_context(patch.object(module, name, timed))


def _input_generator():
    return torch.Generator().manual_seed(42)


# ---------------------------------------------------------------------------
# Model setups and runners
# ---------------------------------------------------------------------------


def setup_vosr(args, device, dtype):
    from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
    from localsr.core.vosr_sr import configure_device
    from localsr.image_models.vosr.dino import DinoVisionTransformer
    from localsr.image_models.vosr.dit import LightningDiT, Rotary
    from localsr.image_models.vosr.engine import Vosr, load_bundle
    from localsr.image_models.vosr.vae import QwenVAE

    _, math_sdpa = configure_device(device)
    if args.weights == "random":
        with torch.device("meta"):
            dit, encoder, vae = LightningDiT(), DinoVisionTransformer(), QwenVAE()
        init_random(dit, dtype=dtype, device="cpu", seed=31)
        init_random(encoder, dtype=dtype, device="cpu", seed=32)
        init_random(vae, dtype=torch.float32, device="cpu", seed=33)
        dit.feat_rope = Rotary(dit.train_side, dit.half_head)
        model = Vosr(
            dit,
            encoder,
            vae,
            device,
            dtype,
            vae_tile=args.vae_tile,
            offload=True,
            math_sdpa=math_sdpa,
        )
    else:
        files = {
            file.role: Path(args.weights) / file.filename
            for file in PHOTO_CATALOG_BY_ID["vosr_2"].files
        }
        model = load_bundle(
            files, device, dtype, vae_tile=args.vae_tile, offload=True, math_sdpa=math_sdpa
        )
    pixels = torch.rand((3, args.size // 2, args.size // 2), generator=_input_generator())
    return model, pixels


def run_vosr(model, pixels, device, stages):
    with ExitStack() as stack:
        timed_method(stack, model.vae, "encode", "vae_encode", device, stages)
        timed_method(stack, model.vae, "decode", "vae_decode", device, stages)
        timed_method(stack, model, "_vision_features", "vision", device, stages)
        timed_method(stack, model.dit, "forward", "dit", device, stages)
        return model.run(pixels, 2)[0]


def setup_kvae(args, device, dtype):
    from diffusers.models.autoencoders.autoencoder_kandinsky6_sr import Kandinsky6SRVAE

    from localsr.core.rocm_env import configure_rocm_env_for_device
    from localsr.video_models.kandinsky_vsr.pipeline import load_vae

    configure_rocm_env_for_device(device.type, device.index, torch_module=torch)
    if args.weights == "random":
        with torch.device("meta"):
            vae = Kandinsky6SRVAE()
        init_random(vae, dtype=dtype, device=device, seed=34)
    else:
        vae = load_vae(Path(args.weights) / args.vae_file, device, dtype)
    video = torch.randn((1, 3, args.frames, args.size, args.size), generator=_input_generator())
    return vae, video.to(device)


def run_kvae(vae, video, device, stages, *, use_taps=None, use_norms=False, channels_last_3d=False):
    from localsr.video_models.kandinsky_vsr.pipeline import (
        conv3d_by_taps,
        decode_latents,
        encode_latents,
        fused_kvae_norms,
        lean_decoder,
    )

    force_taps = bool(use_taps)
    run_taps = (device.type == "mps") if use_taps is None else force_taps
    inp = video
    if channels_last_3d:
        vae.to(memory_format=torch.channels_last_3d)
        inp = video.to(memory_format=torch.channels_last_3d)
    try:
        sync(device)
        start = time.perf_counter()
        with ExitStack() as stack:
            if use_norms:
                stack.enter_context(fused_kvae_norms(vae.encoder, device))
            if run_taps:
                stack.enter_context(conv3d_by_taps(vae.encoder, device, force=force_taps))
            latent = encode_latents(vae, inp, segment=4)
            sync(device)
        stages["vae_encode"] = time.perf_counter() - start

        start = time.perf_counter()
        with ExitStack() as stack:
            stack.enter_context(lean_decoder(vae.decoder))
            if use_norms:
                stack.enter_context(fused_kvae_norms(vae.decoder, device))
            if run_taps:
                stack.enter_context(conv3d_by_taps(vae.decoder, device, force=force_taps))
            output = decode_latents(vae, latent, segment=4)
            sync(device)
        stages["vae_decode"] = time.perf_counter() - start
        return output
    finally:
        if channels_last_3d:
            vae.to(memory_format=torch.contiguous_format)


def setup_fluxvae(args, device, dtype):
    from diffusers import AutoencoderKL

    from localsr.core.rocm_env import configure_rocm_env_for_device
    from localsr.image_models.kandinsky_sr.engine import (
        VAE_CONFIG,
        chunk_vae_attention,
        fuse_vae_group_norm_silu,
        load_vae,
    )

    configure_rocm_env_for_device(device.type, device.index, torch_module=torch)
    if args.weights == "random":
        with torch.device("meta"):
            vae = AutoencoderKL(**VAE_CONFIG)
        init_random(vae, dtype=dtype, device=device, seed=35)
        chunk_vae_attention(vae)
        fuse_vae_group_norm_silu(vae)
    else:
        vae = load_vae(Path(args.weights) / "flux1_schnell_vae.safetensors", device, dtype)
    sample = torch.rand((1, 3, args.size, args.size), generator=_input_generator())
    return vae, sample.to(device, dtype).mul_(2).sub_(1)


def run_fluxvae(model, pixels, device, stages):
    start = time.perf_counter()
    latent = model.encode(pixels).latent_dist.mode()
    sync(device)
    stages["vae_encode"] = time.perf_counter() - start
    start = time.perf_counter()
    output = model.decode(latent).sample.clamp(-1, 1)
    sync(device)
    stages["vae_decode"] = time.perf_counter() - start
    return output


def setup_seedvr2vae(args, device, dtype):
    from omegaconf import OmegaConf

    from localsr.core.rocm_env import configure_rocm_env_for_device
    from localsr.video_models.seedvr2 import engine as seedvr2_engine
    from localsr.video_models.seedvr2.vendor.common.config import create_object, load_config
    from localsr.video_models.seedvr2.vendor.utils import model_registry  # noqa: F401

    configure_rocm_env_for_device(device.type, device.index, torch_module=torch)
    cfg = load_config(os.path.join(seedvr2_engine.PACKAGE_DIR, "configs_3b", "main.yaml"))
    vae_cfg = load_config(
        os.path.join(
            seedvr2_engine.PACKAGE_DIR,
            "src/models/video_vae_v3/s8_c16_t4_inflation_sd3.yaml",
        )
    )
    cfg.vae.model = OmegaConf.merge(cfg.vae.model, vae_cfg)
    with torch.device("meta"):
        vae = create_object(cfg.vae.model)
    if args.weights == "random":
        init_random(vae, dtype=dtype, device=device, seed=36)
    else:
        from safetensors.torch import load_file

        sd = load_file(str(Path(args.weights) / seedvr2_engine.VAE_FILENAME), device="cpu")
        vae.load_state_dict(sd, strict=False, assign=True)
        vae.to(device=device, dtype=dtype)
    vae.requires_grad_(False).eval()
    vae.set_causal_slicing(split_size=None, memory_device=None)
    vae.set_memory_limit(conv_max_mem=None, norm_max_mem=None)
    frames = args.frames
    if (frames - 1) % 4 != 0:
        frames = 5
    video = torch.rand((1, 3, frames, args.size, args.size), generator=_input_generator())
    return vae, video.to(device, dtype).mul_(2).sub_(1)


def run_seedvr2vae(vae, video, device, stages, *, channels_last_3d=False):
    inp = video
    if channels_last_3d:
        vae.to(memory_format=torch.channels_last_3d)
        inp = video.to(memory_format=torch.channels_last_3d)
    try:
        start = time.perf_counter()
        latent = vae.encode(inp).latent
        sync(device)
        stages["vae_encode"] = time.perf_counter() - start
        start = time.perf_counter()
        output = vae.decode(latent).sample.clamp(-1, 1)
        sync(device)
        stages["vae_decode"] = time.perf_counter() - start
        return output
    finally:
        if channels_last_3d:
            vae.to(memory_format=torch.contiguous_format)


def setup_tcdecoder(args, device, dtype):
    from localsr.core.rocm_env import configure_rocm_env_for_device
    from localsr.video_models.flashvsr.torch_flashvsr.tcdecoder import build_tcdecoder

    configure_rocm_env_for_device(device.type, device.index, torch_module=torch)
    tcd = build_tcdecoder(
        new_channels=(512, 256, 128, 128),
        device=device,
        dtype=dtype,
        new_latent_channels=16,
    )
    tcd.requires_grad_(False).eval()
    t_lat = max(2, (args.frames + 3) // 4)
    h_lat = max(8, args.size // 8)
    w_lat = max(8, (args.width or args.size) // 8)
    latents = torch.randn((1, t_lat, 16, h_lat, w_lat), generator=_input_generator())
    return tcd, latents.to(device, dtype)


def run_tcdecoder(tcd, latents, device, stages, *, force_fp16=False, channels_last=False):
    orig_dtype = latents.dtype
    inp = latents
    if force_fp16 and orig_dtype != torch.float16:
        tcd.to(dtype=torch.float16)
        inp = latents.to(torch.float16)
    if channels_last:
        tcd.to(memory_format=torch.channels_last)
    try:
        tcd.clean_mem()
        start = time.perf_counter()
        out = tcd.decode_video(inp, parallel=True)
        sync(device)
        stages["tcdecoder"] = time.perf_counter() - start
        return out
    finally:
        if channels_last:
            tcd.to(memory_format=torch.contiguous_format)
        if force_fp16 and orig_dtype != torch.float16:
            tcd.to(dtype=orig_dtype)


def setup_group(args, device, dtype):
    from torch.nn import GroupNorm

    if args.weights != "random":
        raise ValueError("Use --model vosr|fluxvae|seedvr2vae for real-weight pipeline PSNR.")
    channels, frames = args.channels, args.frames
    model = GroupNorm(32, channels, eps=1e-6, device=device, dtype=dtype)
    generator = _input_generator()
    model.weight.copy_((torch.rand(channels, generator=generator) + 0.5).to(device))
    model.bias.copy_((torch.rand(channels, generator=generator) * 0.1).to(device))
    if args.ndim == 5:
        pixels = torch.randn(1, channels, frames, args.size, args.size, generator=generator)
    else:
        pixels = torch.randn(frames, channels, args.size, args.size, generator=generator)
    return model.eval(), pixels.to(device, dtype)


def run_group(model, pixels, device, stages):
    start = time.perf_counter()
    if pixels.ndim == 5:
        from einops import rearrange

        t = pixels.size(2)
        y = rearrange(pixels, "b c t h w -> (b t) c h w")
        y = F.group_norm(y, model.num_groups, model.weight, model.bias, model.eps)
        output = F.silu(rearrange(y, "(b t) c h w -> b c t h w", t=t))
    else:
        output = F.silu(model(pixels))
    sync(device)
    stages["group_norm_silu"] = time.perf_counter() - start
    return output


def setup_rms(args, device, dtype):
    from localsr.image_models.vosr.vae import RMSNorm2D

    if args.weights != "random":
        raise ValueError("Use --model vosr for real-weight pipeline PSNR.")
    if dtype != torch.float32:
        raise ValueError("The VOSR VAE uses --dtype float32.")
    norm = RMSNorm2D(args.channels).to(device).eval()
    generator = _input_generator()
    norm.gamma.copy_((torch.rand(norm.gamma.shape, generator=generator) + 0.5).to(device))
    x = torch.randn(1, args.channels, args.size, args.size, generator=generator)
    return norm, x.to(device)


def run_rms(model, pixels, device, stages):
    start = time.perf_counter()
    output = model.silu(pixels)
    sync(device)
    stages["rms_norm_silu"] = time.perf_counter() - start
    return output


def setup_rmsnorm(args, device, dtype):
    from localsr.image_models.vosr.dit import RMSNorm

    norm = RMSNorm(args.channels).to(device=device, dtype=dtype).eval()
    generator = _input_generator()
    norm.weight.copy_((torch.rand(args.channels, generator=generator) + 0.5).to(device, dtype))
    x = torch.randn(1, args.size * 4, args.channels, generator=generator).to(device, dtype)
    return norm, x


def run_rmsnorm(model, x, device, stages):
    start = time.perf_counter()
    out = model(x)
    sync(device)
    stages["rmsnorm"] = time.perf_counter() - start
    return out


# ---------------------------------------------------------------------------
# Variant dispatch
# ---------------------------------------------------------------------------


@contextmanager
def variant_scope(variant, model_name, model):
    with ExitStack() as stack:
        env_updates = {
            "LOCALSR_DISABLE_METAL_RMS_SILU": "0" if variant in ("metal-rms", "metal-all") else "1",
            "LOCALSR_DISABLE_METAL_GROUP_SILU": "0"
            if variant in ("metal-group", "metal-all")
            else "1",
            "LOCALSR_ENABLE_SEEDVR2_METAL_GROUP": "1"
            if variant in ("metal-group", "metal-all")
            else "0",
            "LOCALSR_ENABLE_FUSED_KVAE_NORMS": "1"
            if variant in ("metal-rms", "metal-all", "triton-rms")
            else "0",
            "LOCALSR_DISABLE_TAPS_COPY_OPT": "0"
            if variant in ("metal-taps", "metal-all", "conv2d-taps", "conv2d-taps+triton-group")
            else "1",
            "LOCALSR_ENABLE_TRITON_KERNELS": "1" if "triton" in variant else "0",
        }
        stack.enter_context(patch.dict(os.environ, env_updates))
        count = Counter()

        if model_name in ("vosr", "rms") and variant in ("metal-rms", "triton-rms"):
            if variant == "triton-rms":
                from bench_kernel_lab_triton import triton_rms_silu as kernel

                target_patch = "localsr.image_models.vosr.vae.triton_rms_silu"
            else:
                from localsr.core.metal_kernels import metal_rms_silu as kernel

                target_patch = "localsr.image_models.vosr.vae.metal_rms_silu"

            def counted(*args, **kwargs):
                res = kernel(*args, **kwargs)
                count["fused_calls" if res is not None else "fallback_calls"] += 1
                return res

            stack.enter_context(patch(target_patch, counted))

        if model_name == "seedvr2vae":
            from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules import (
                causal_inflation_lib as cil,
            )

            force_conv2d = variant in ("conv2d-taps", "conv2d-taps+triton-group")
            stack.enter_context(patch.object(cil, "CONV3D_AS_CONV2D_FORCE", force_conv2d))

        yield count


def make_operation(variant, model_name, run):
    if model_name == "group":
        if variant == "triton-group":
            from bench_kernel_lab_triton import triton_group_silu

            def op(model, pixels, device, stages):
                start = time.perf_counter()
                out = triton_group_silu(
                    pixels, model.weight, model.bias, model.num_groups, model.eps
                )
                assert out is not None, "triton_group_silu returned None"
                sync(device)
                stages["group_norm_silu"] = time.perf_counter() - start
                return out

            return op
        if variant == "metal-group":
            from localsr.core.metal_kernels import metal_group_silu

            def op(model, pixels, device, stages):
                start = time.perf_counter()
                out = metal_group_silu(
                    pixels, model.weight, model.bias, model.num_groups, model.eps
                )
                assert out is not None, "metal_group_silu returned None"
                sync(device)
                stages["group_norm_silu"] = time.perf_counter() - start
                return out

            return op

    if model_name == "rmsnorm":
        if variant == "torch-rmsnorm":

            def op(model, x, device, stages):
                start = time.perf_counter()
                out = F.rms_norm(x, (x.shape[-1],), model.weight, 1e-6)
                sync(device)
                stages["rmsnorm"] = time.perf_counter() - start
                return out

            return op
        if variant == "triton-rmsnorm":
            from bench_kernel_lab_triton import triton_rmsnorm_lastdim

            def op(model, x, device, stages):
                start = time.perf_counter()
                out = triton_rmsnorm_lastdim(x, model.weight, 1e-6)
                assert out is not None, "triton_rmsnorm_lastdim returned None"
                sync(device)
                stages["rmsnorm"] = time.perf_counter() - start
                return out

            return op

    if model_name == "kvae":
        use_norms = variant in ("metal-rms", "metal-all", "triton-rms")
        use_taps = True if variant == "conv2d-taps" else None
        cl3d = variant == "channels-last-3d"
        return lambda m, p, d, s: run_kvae(
            m, p, d, s, use_taps=use_taps, use_norms=use_norms, channels_last_3d=cl3d
        )

    if model_name == "seedvr2vae":
        cl3d = variant == "channels-last-3d"
        return lambda m, p, d, s: run_seedvr2vae(m, p, d, s, channels_last_3d=cl3d)

    if model_name == "tcdecoder":
        return lambda m, p, d, s: run_tcdecoder(
            m, p, d, s, force_fp16=(variant == "fp16"), channels_last=(variant == "channels-last")
        )

    return run


def storage_stats(device):
    import resource

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    result = {"process_peak_rss_bytes": rss if sys.platform == "darwin" else rss * 1024}
    if device.type == "cuda":
        result["device_peak_allocated_bytes"] = torch.cuda.max_memory_allocated(device)
        result["device_peak_reserved_bytes"] = torch.cuda.max_memory_reserved(device)
    elif device.type == "mps":
        result["mps_driver_bytes_after"] = torch.mps.driver_allocated_memory()
    return result


def measure(args, model, pixels, run, device, variant, baseline, sample):
    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats(device)
    stages = Counter()
    sync(device)
    start = time.perf_counter()
    output = run(model, pixels, device, stages)
    sync(device)
    stages["end_to_end"] = time.perf_counter() - start
    values = output.float().cpu().contiguous()
    assert values.isfinite().all().item(), f"{variant} produced non-finite values"
    psnr = max_error = None
    if baseline is not None:
        error = values - baseline
        mse = error.square().mean().item()
        peak = 1 if args.model in ("vosr", "tcdecoder") else 2
        if args.model in ("vosr", "kvae", "fluxvae", "seedvr2vae", "tcdecoder"):
            psnr = 10 * math.log10(peak**2 / mse) if mse else "inf"
        max_error = error.abs().max().item()
    print(
        json.dumps(
            {
                "model": args.model,
                "variant": variant,
                "sample": sample,
                "device": str(device),
                "weights": args.weights,
                "seconds": stages,
                "memory": storage_stats(device),
                "output_hash": hashlib.sha256(values.numpy().tobytes()).hexdigest(),
                "psnr_vs_baseline_db": psnr,
                "max_abs_error": max_error,
            }
        ),
        flush=True,
    )
    return values, stages


_AVAILABLE_VARIANTS: dict[tuple[str, str], tuple[str, ...]] = {
    ("vosr", "mps"): ("metal-rms",),
    ("rms", "mps"): ("metal-rms",),
    ("fluxvae", "mps"): ("metal-group",),
    ("group", "mps"): ("metal-group",),
    ("seedvr2vae", "mps"): ("metal-group",),
    ("kvae", "mps"): ("metal-rms", "metal-taps", "metal-all"),
    ("rmsnorm", "mps"): ("torch-rmsnorm",),
    ("vosr", "cuda"): ("triton-rms",),
    ("rms", "cuda"): ("triton-rms",),
    ("fluxvae", "cuda"): ("triton-group",),
    ("group", "cuda"): ("triton-group",),
    ("seedvr2vae", "cuda"): (
        "triton-group",
        "conv2d-taps",
        "channels-last-3d",
        "conv2d-taps+triton-group",
    ),
    ("kvae", "cuda"): ("triton-rms", "conv2d-taps", "channels-last-3d"),
    ("tcdecoder", "cuda"): ("fp16", "channels-last"),
    ("rmsnorm", "cuda"): ("torch-rmsnorm", "triton-rmsnorm"),
}


@torch.inference_mode()
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--variant",
        choices=[
            "baseline",
            "metal-rms",
            "metal-group",
            "metal-taps",
            "metal-all",
            "triton-rms",
            "triton-group",
            "triton-rmsnorm",
            "torch-rmsnorm",
            "conv2d-taps",
            "channels-last-3d",
            "conv2d-taps+triton-group",
            "fp16",
            "channels-last",
            "all",
        ],
        default="baseline",
    )
    parser.add_argument(
        "--weights", default="random", help="random or an existing bundle directory"
    )
    parser.add_argument(
        "--model",
        choices=["vosr", "kvae", "fluxvae", "seedvr2vae", "tcdecoder", "group", "rms", "rmsnorm"],
        default="vosr",
    )
    parser.add_argument("--device", default="mps")
    parser.add_argument("--dtype", choices=["float16", "bfloat16", "float32"], default="float16")
    parser.add_argument("--size", type=int, default=256, help="Height / square edge")
    parser.add_argument("--width", type=int, default=0, help="Optional width (for tcdecoder)")
    parser.add_argument("--vae-tile", type=int, default=512)
    parser.add_argument("--channels", type=int, default=128)
    parser.add_argument("--frames", type=int, default=5)
    parser.add_argument("--ndim", type=int, choices=[4, 5], default=4)
    parser.add_argument("--vae-file", default="kandinsky_vsr_2_kvae_bf16.safetensors")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--profile-ops", action="store_true")
    parser.add_argument(
        "--miopen-isolated-db",
        action="store_true",
        help="Use a temporary MIOPEN_USER_DB_PATH so tuning does not pollute the shared DB",
    )
    args = parser.parse_args()

    expected = Path(__file__).resolve().parents[1] / "src"
    assert Path(localsr.__file__).resolve().is_relative_to(expected), localsr.__file__
    print(f"localsr={localsr.__file__} torch={torch.__version__}", file=sys.stderr, flush=True)
    torch.set_num_threads(4)

    with ExitStack() as outer_stack:
        if args.miopen_isolated_db:
            tmp_db = outer_stack.enter_context(tempfile.TemporaryDirectory(prefix="lsr_miopen_db_"))
            outer_stack.enter_context(patch.dict(os.environ, {"MIOPEN_USER_DB_PATH": tmp_db}))

        device = torch.device(args.device)
        dtype = getattr(torch, args.dtype)
        setup, run = {
            "vosr": (setup_vosr, run_vosr),
            "kvae": (setup_kvae, run_kvae),
            "fluxvae": (setup_fluxvae, run_fluxvae),
            "seedvr2vae": (setup_seedvr2vae, run_seedvr2vae),
            "tcdecoder": (setup_tcdecoder, run_tcdecoder),
            "group": (setup_group, run_group),
            "rms": (setup_rms, run_rms),
            "rmsnorm": (setup_rmsnorm, run_rmsnorm),
        }[args.model]
        model, pixels = setup(args, device, dtype)

        avail = _AVAILABLE_VARIANTS.get((args.model, device.type), ())
        variants = ["baseline"]
        if args.variant == "all":
            variants.extend(avail)
        elif args.variant != "baseline":
            if args.variant not in avail:
                parser.error(
                    f"{args.variant} cannot run on {args.model} with {device.type}; "
                    f"allowed: {avail}"
                )
            variants = ["baseline", args.variant]
        if args.repeats < 1:
            parser.error("--repeats must be positive")

        baseline = None
        for variant in variants:
            with variant_scope(variant, args.model, model) as counts:
                operation = make_operation(variant, args.model, run)
                started = time.perf_counter()
                output = operation(model, pixels, device, Counter())
                sync(device)
                print(
                    json.dumps(
                        {
                            "variant": variant,
                            "first_use_seconds": time.perf_counter() - started,
                            **counts,
                        }
                    ),
                    flush=True,
                )
                if args.model in ("vosr", "rms") and variant in ("metal-rms", "triton-rms"):
                    assert counts["fused_calls"], f"{variant} fell back at every call site"
                if variant == "baseline":
                    baseline = output.float().cpu().contiguous()
                elif args.model in ("group", "rms", "rmsnorm"):
                    tol = (0.02, 0.04) if dtype == torch.bfloat16 else (0.004, 0.004)
                    if dtype == torch.float32:
                        tol = (2e-5, 2e-6)
                    torch.testing.assert_close(
                        output.float().cpu(), baseline, rtol=tol[0], atol=tol[1]
                    )
                del output

        samples = {variant: [] for variant in variants}
        for sample in range(args.repeats):
            order = variants if sample % 2 == 0 else list(reversed(variants))
            for variant in order:
                with variant_scope(variant, args.model, model):
                    operation = make_operation(variant, args.model, run)
                    _, stages = measure(
                        args, model, pixels, operation, device, variant, baseline, sample
                    )
                    samples[variant].append(stages)

        for variant, rows in samples.items():
            medians = {key: statistics.median(s[key] for s in rows) for key in rows[0]}
            summary: dict = {"model": args.model, "variant": variant, "median_seconds": medians}
            if variant != "baseline" and "baseline" in samples:
                summary["paired_ci95_vs_baseline"] = {
                    key: paired_ci95(
                        [s[key] for s in samples["baseline"]],
                        [s[key] for s in rows],
                    )
                    for key in rows[0]
                    if key in samples["baseline"][0]
                }
            print(json.dumps(summary), flush=True)

        if args.profile_ops:
            with variant_scope("baseline", args.model, model), OpProfile(device) as profile:
                make_operation("baseline", args.model, run)(model, pixels, device, Counter())
            print(json.dumps({"op_seconds": profile.seconds, "op_calls": profile.calls}))


if __name__ == "__main__":
    main()
