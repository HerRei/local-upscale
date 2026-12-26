#!/usr/bin/env python3
"""Benchmark Kandinsky I2I headlessly with random stage fixtures or an explicit local bundle."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from PIL import Image

import localsr
from localsr.core import image_edit
from localsr.core.edit_memory import plan_edit, read_edit_memory
from localsr.image_models.kandinsky_i2i import engine, text_encoders

ROOT = Path(__file__).resolve().parents[1]
VARIANTS = (
    "baseline",
    "shared_vision",
    "patch_linear",
    "flash_on",
    "flash_off",
    "batched_cfg_off",
    "magcache",
)


def synchronize(device):
    if device.type == "mps":
        torch.mps.synchronize()
    elif device.type == "cuda":
        torch.cuda.synchronize(device)


class Timing:
    def __init__(self, device):
        self.device = device
        self.seconds = {}

    @contextlib.contextmanager
    def stage(self, name):
        synchronize(self.device)
        started = time.perf_counter()
        yield
        synchronize(self.device)
        self.seconds[name] = self.seconds.get(name, 0.0) + time.perf_counter() - started

    def wrap(self, name, fn):
        def wrapped(*args, **kwargs):
            with self.stage(name):
                return fn(*args, **kwargs)

        return wrapped


def psnr(actual, expected, value_range=255.0):
    error = float(np.mean(np.square(actual.astype(np.float64) - expected)))
    return None if error == 0.0 else float(10 * np.log10(value_range**2 / error))


def ssim_rgb(actual, expected, value_range=255.0):
    """Lightweight global-window SSIM for RGB uint8 or float arrays (no extra dependencies)."""
    a = actual.astype(np.float64)
    b = expected.astype(np.float64)
    if a.shape != b.shape or a.ndim < 2:
        return None
    c1 = (0.01 * value_range) ** 2
    c2 = (0.03 * value_range) ** 2
    # Compute 8x8 non-overlapping block SSIM averaged across channels for fast spatial sensitivity.
    if a.ndim == 2:
        a = a[..., None]
        b = b[..., None]
    h, w, ch = a.shape[:3]
    bh, bw = max(1, h // 8), max(1, w // 8)
    a_c = a[: bh * 8, : bw * 8, :ch].reshape(bh, 8, bw, 8, ch).transpose(0, 2, 4, 1, 3)
    b_c = b[: bh * 8, : bw * 8, :ch].reshape(bh, 8, bw, 8, ch).transpose(0, 2, 4, 1, 3)
    mu_a = a_c.mean(axis=(-1, -2))
    mu_b = b_c.mean(axis=(-1, -2))
    var_a = ((a_c - mu_a[..., None, None]) ** 2).mean(axis=(-1, -2))
    var_b = ((b_c - mu_b[..., None, None]) ** 2).mean(axis=(-1, -2))
    cov = ((a_c - mu_a[..., None, None]) * (b_c - mu_b[..., None, None])).mean(axis=(-1, -2))
    num = (2.0 * mu_a * mu_b + c1) * (2.0 * cov + c2)
    den = (mu_a**2 + mu_b**2 + c1) * (var_a + var_b + c2)
    return float(np.mean(num / den))


def footprint():
    if sys.platform == "win32":
        return None
    import resource

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def randomize(module, device, dtype, seed):
    """Materialize a meta model one tensor at a time with deterministic finite parameters."""
    generator = torch.Generator().manual_seed(seed)
    for name, parameter in module.named_parameters():
        shape = parameter.shape
        value = torch.empty(shape, dtype=torch.float32)
        if parameter.ndim > 1:
            fan_in = int(np.prod(shape[1:]))
            value.normal_(0, 0.5 / fan_in**0.5, generator=generator)
        elif name.endswith(".weight"):
            value.normal_(1, 0.01, generator=generator)
        else:
            value.normal_(0, 0.01, generator=generator)
        owner_name, _, leaf = name.rpartition(".")
        owner = module.get_submodule(owner_name) if owner_name else module
        target_dtype = torch.float32 if engine.dit_keeps_fp32(name) else dtype
        setattr(
            owner, leaf, torch.nn.Parameter(value.to(device, target_dtype), requires_grad=False)
        )
    return module.eval()


def vision_fixture(image, device, dtype):
    cfg = text_encoders.Qwen2_5_VLConfig()
    pixels, grid = text_encoders.preprocess_qwen_image(image)
    with torch.device("meta"):
        tower = text_encoders._QwenVisionTower(cfg)
    return randomize(tower, device, dtype, 42), pixels.to(device, dtype), grid.to(device)


def dit_fixture(size, device, dtype):
    from localsr.image_models.kandinsky_i2i.pread_loader import replace_linear_with_q8

    cfg = dict(engine.DIT_CONFIG, num_visual_blocks=2)
    with torch.device("meta"):
        model = engine.Kandinsky5Transformer3DModel(**cfg)
    randomize(model, device, dtype, 42)
    names = [
        name for name, _ in model.named_parameters() if engine.should_quantize_dit_linear(name)
    ]
    for name in names:
        replace_linear_with_q8(
            model, name, model.get_parameter(name), device=device, compute_dtype=dtype
        )
    model.time_embeddings.freqs = engine.get_freqs(cfg["model_dim"] // 2).to(device)
    model.text_rope_embeddings = engine.Kandinsky5RoPE1D(sum(cfg["axes_dims"])).to(device)
    model.visual_rope_embeddings = engine.Kandinsky5RoPE3D(tuple(cfg["axes_dims"])).to(device)
    side = size // 8
    num_tokens = (size // 56) ** 2 + 10
    generator = torch.Generator().manual_seed(17)

    def random(shape):
        return torch.randn(shape, generator=generator, dtype=torch.float32).to(device, dtype)

    return model, {
        "hidden_states": random((1, 1, side, side, 33)),
        "encoder_hidden_states": random((1, num_tokens, 3584)),
        "pooled_projections": random((1, 768)),
        "timestep": torch.tensor([0.5], dtype=dtype, device=device),
        "visual_rope_pos": [
            torch.arange(length, device=device) for length in (1, side // 2, side // 2)
        ],
        "text_rope_pos": torch.arange(num_tokens, device=device),
    }


class DispatchCounts:
    """Profile dispatcher-visible operator calls, including scalar readbacks."""

    def __init__(self, enabled):
        self.enabled = enabled
        self.counts = Counter()

    @contextlib.contextmanager
    def record(self):
        if not self.enabled:
            yield
            return
        from torch.utils._python_dispatch import TorchDispatchMode

        class CountMode(TorchDispatchMode):
            def __torch_dispatch__(mode, func, types, args=(), kwargs=None):
                self.counts[str(func)] += 1
                return func(*args, **(kwargs or {}))

        def readback(name):
            original = getattr(torch.Tensor, name)

            def counted(tensor, *args, **kwargs):
                if tensor.device.type != "cpu":
                    self.counts[f"{tensor.device.type}_to_host:{name}"] += 1
                return original(tensor, *args, **kwargs)

            return counted

        with CountMode(), contextlib.ExitStack() as stack:
            for name in ("tolist", "item", "cpu"):
                stack.enter_context(patch.object(torch.Tensor, name, readback(name)))
            yield


def random_vision(tower, pixels, grid, timing, variant, profile):
    dispatch = DispatchCounts(profile)
    with contextlib.ExitStack() as stack:
        if variant == "patch_linear":
            proj = tower.patch_embed.proj

            def linear_patch(pixels):
                return torch.nn.functional.linear(
                    pixels.reshape(-1, proj.weight[0].numel()).to(proj.weight.dtype),
                    proj.weight.flatten(1),
                )

            stack.enter_context(patch.object(tower.patch_embed, "forward", linear_patch))
        if profile:
            for name in ("patch_embed", "merger"):
                module = getattr(tower, name)
                stack.enter_context(
                    patch.object(module, "forward", timing.wrap(name, module.forward))
                )
            for block in tower.blocks:
                stack.enter_context(
                    patch.object(block, "forward", timing.wrap("vision_blocks", block.forward))
                )
        with timing.stage("vision_pair"), dispatch.record():
            positive = tower(pixels, grid)
            negative = positive if variant == "shared_vision" else tower(pixels, grid)
    return torch.stack((positive, negative)).float().cpu().numpy(), dict(dispatch.counts)


def random_dit(model, inputs, timing, variant, profile):
    from localsr.image_models.kandinsky_i2i.pread_loader import Q8Linear

    dispatch = DispatchCounts(profile)
    with contextlib.ExitStack() as stack:
        if profile:
            dequantize = Q8Linear.dequantize

            def timed_dequant(layer):
                with timing.stage("q8_dequant"):
                    return dequantize(layer)

            stack.enter_context(patch.object(Q8Linear, "dequantize", timed_dequant))
        use_flash = {"flash_on": True, "flash_off": False}.get(variant, None)
        stack.enter_context(
            engine.sdpa_attention_context(timing.device, use_flash_attention=use_flash)
        )
        with timing.stage("dit_forward"), dispatch.record():
            values = model(**inputs).sample
    return values.float().cpu().numpy(), dict(dispatch.counts)


def vae_fixture(image, device, dtype):
    with torch.device("meta"):
        model = engine.AutoencoderKL(**engine.VAE_CONFIG)
    return randomize(model, device, dtype, 42), engine._preprocess_vae_image(
        image, image.width, image.height
    ).to(device, dtype)


def random_vae(model, pixels, timing, variant, profile):
    dispatch = DispatchCounts(profile)
    use_flash = {"flash_on": True, "flash_off": False}.get(variant, None)
    with (
        engine.sdpa_attention_context(timing.device, use_flash_attention=use_flash),
        dispatch.record(),
    ):
        with timing.stage("vae_encode"):
            encoded = model.encode(pixels).latent_dist.mean
        with timing.stage("vae_decode"):
            decoded = model.decode(encoded).sample
    return decoded.float().cpu().numpy(), dict(dispatch.counts)


def real_edit(args, model, image_path, output, timing, variant):
    device = timing.device
    memory = read_edit_memory(str(device))
    plan = plan_edit(model, memory, args.size, allow_over_minimum=args.allow_over_minimum)
    files = {f["role"]: Path(args.weights) / f["filename"] for f in model["files"]}
    dimensions = image_edit.edit_dimensions(args.size, args.size, plan.max_dimension)
    if dimensions != (args.size, args.size):
        with Image.open(image_path) as source:
            prepared = source.resize(dimensions, Image.Resampling.LANCZOS)
        image_path = image_path.with_name("admitted-input.png")
        prepared.save(image_path)
    with contextlib.ExitStack() as stack:
        for name in ("load_flux_vae", "load_kandinsky_dit", "encode_prompts_phase1"):
            stack.enter_context(
                patch.object(engine, name, timing.wrap(name, getattr(engine, name)))
            )
        for name in ("encode", "decode"):
            stack.enter_context(
                patch.object(
                    engine.AutoencoderKL,
                    name,
                    timing.wrap("vae_" + name, getattr(engine.AutoencoderKL, name)),
                )
            )
        attention = {"flash_on": True, "flash_off": False}.get(variant, plan.use_flash_attention)
        if variant == "batched_cfg_off":
            stack.enter_context(patch.dict(os.environ, {"LOCALSR_KANDINSKY_BATCHED_CFG": "0"}))
        elif variant == "magcache":
            # Opt-in MagCache trial for 28-step Kandinsky DiT: reuse previous velocity on
            # low-change middle steps (warmup 6, tail 2, max 1 consecutive skip, rel-L1 <= 0.12).
            orig_predict = engine._predict_velocity
            state = {"step": 0, "prev_lat": None, "prev_vel": None, "skipped": 0, "consec": 0}
            total_steps = args.steps or model["default_steps"]

            def magcache_predict(*p_args, **p_kwargs):
                idx = state["step"]
                state["step"] += 1
                lat = p_args[1] if len(p_args) > 1 else p_kwargs["latents"]
                if (
                    6 <= idx < total_steps - 2
                    and state["prev_vel"] is not None
                    and state["prev_lat"] is not None
                    and state["consec"] < 1
                ):
                    denom = state["prev_lat"].float().abs().mean().clamp(min=1e-6)
                    rel = (lat.float() - state["prev_lat"].float()).abs().mean() / denom
                    if float(rel.item()) <= 0.12:
                        state["skipped"] += 1
                        state["consec"] += 1
                        return state["prev_vel"]
                vel = orig_predict(*p_args, **p_kwargs)
                state["prev_lat"] = lat.detach().clone()
                state["prev_vel"] = vel.detach().clone()
                state["consec"] = 0
                return vel

            stack.enter_context(patch.object(engine, "_predict_velocity", magcache_predict))
        sampling_started = None

        def log_stage(line):
            nonlocal sampling_started
            if line == "sampling started:":
                synchronize(device)
                sampling_started = time.perf_counter()
            elif line == "sampling completed" and sampling_started is not None:
                synchronize(device)
                timing.seconds["sampling"] = time.perf_counter() - sampling_started

        result = engine.run_two_phase_edit(
            image_path=image_path,
            output_path=output,
            prompt=args.prompt,
            files=image_edit._kandinsky_worker_files(files),
            device=str(device),
            steps=args.steps or model["default_steps"],
            cfg_scale=model["cfg_scale"],
            width=dimensions[0],
            height=dimensions[1],
            stream_text_encoder=plan.stream_text_encoder,
            stream_dit_blocks=plan.stream_dit_blocks,
            vae_tiling=plan.vae_tiling,
            use_flash_attention=attention,
            on_log=log_stage,
        )
    with Image.open(output) as edited:
        return np.asarray(edited).copy(), result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=(*VARIANTS, "all"), default="baseline")
    parser.add_argument(
        "--weights", default="random", help="random or an explicit bundle directory"
    )
    parser.add_argument("--device", default="mps")
    parser.add_argument("--size", type=int, default=512)
    parser.add_argument("--steps", type=int)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--prompt", default="Make it a snowy winter evening.")
    parser.add_argument("--input", type=Path)
    parser.add_argument(
        "--against", type=Path, help="Compare with a previous real-weight RGB output"
    )
    parser.add_argument(
        "--save-image", type=Path, help="Save the first RGB result of a single real-weight variant"
    )
    parser.add_argument(
        "--profile", action="store_true", help="Add synchronized per-op instrumentation"
    )
    parser.add_argument("--random-stage", choices=("vision", "dit", "vae"), default="vision")
    parser.add_argument("--allow-over-minimum", action="store_true")
    args = parser.parse_args()
    if not Path(localsr.__file__).resolve().is_relative_to(ROOT / "src"):
        parser.error(f"Set PYTHONPATH={ROOT / 'src'} to use this worktree")
    print(f"localsr.__file__ = {localsr.__file__}", file=sys.stderr, flush=True)
    if args.runs < 1 or args.size < 64 or args.size % 16:
        parser.error("--runs must be positive and --size a multiple of 16 at least 64")
    if args.steps is not None and args.steps < 1:
        parser.error("--steps must be positive")
    random = args.weights == "random"
    random_stages = {
        "vision": (vision_fixture, random_vision, "Qwen2.5-VL vision CFG pair"),
        "dit": (dit_fixture, random_dit, "Kandinsky DiT, 2 text and 2 visual blocks"),
        "vae": (vae_fixture, random_vae, "FLUX.1 AutoencoderKL"),
    }
    available = (
        ("baseline", "shared_vision", "patch_linear")
        if random and args.random_stage == "vision"
        else ("baseline", "flash_on", "flash_off")
        if random
        else ("baseline", "flash_on", "flash_off", "batched_cfg_off", "magcache")
    )
    variants = available if args.variant == "all" else (args.variant,)
    if any(variant not in available for variant in variants):
        parser.error(f"Variants for these weights: {', '.join(available)}")
    if (args.against or args.save_image) and (random or len(variants) != 1):
        parser.error("--against and --save-image require one real-weight variant")
    device = torch.device(args.device)
    dtype = engine._choose_compute_dtype(device)
    if device.type == "cpu":
        torch.set_num_threads(min(8, os.cpu_count() or 1))
    model = next(
        m for m in image_edit.edit_catalog() if m["model_id"] == "kandinsky_5_i2i_lite_int8"
    )

    with (
        tempfile.TemporaryDirectory(prefix="localsr-kandinsky-bench-") as tmp,
        torch.inference_mode(),
    ):
        input_path = Path(tmp) / "input.png"
        output = Path(tmp) / "output.png"
        if args.input:
            with Image.open(args.input) as source:
                image = source.convert("RGB").resize((args.size, args.size))
        else:
            rng = np.random.default_rng(42)
            image = Image.fromarray(rng.integers(0, 256, (args.size, args.size, 3), dtype=np.uint8))
        image.save(input_path)
        make_fixture, execute, stage_name = random_stages[args.random_stage]
        fixture = None
        if random:
            fixture = make_fixture(
                args.size if args.random_stage == "dit" else image, device, dtype
            )
        baseline = None
        if args.against:
            with Image.open(args.against) as previous:
                baseline = np.asarray(previous.convert("RGB")).copy()
        for run in range(1, args.runs + 1):
            # Reverse candidate order on alternate rounds after establishing the reference.
            order = variants if run % 2 else variants[::-1]
            for variant in order:
                timing = Timing(device)
                if device.type == "cuda":
                    torch.cuda.reset_peak_memory_stats(device)
                with timing.stage("total"):
                    if fixture is not None:
                        pixels, details = execute(*fixture, timing, variant, args.profile)
                    else:
                        pixels, details = real_edit(
                            args, model, input_path, output, timing, variant
                        )
                if variant == "baseline" and baseline is None:
                    baseline = pixels.copy()
                if args.save_image and run == 1:
                    Image.fromarray(pixels).save(args.save_image)
                peak_device = (
                    torch.cuda.max_memory_allocated(device) if device.type == "cuda" else None
                )
                print(
                    json.dumps(
                        {
                            "variant": variant,
                            "run": run,
                            "device": str(device),
                            "size": args.size,
                            "weights": "random" if random else "local",
                            "scope": stage_name if random else "Kandinsky I2I",
                            "localsr": localsr.__file__,
                            "seconds_by_stage": timing.seconds,
                            "max_process_rss_bytes": footprint(),
                            "peak_device_allocated_bytes": peak_device,
                            "output_hash": hashlib.sha256(pixels.tobytes()).hexdigest(),
                            "psnr_vs_baseline": psnr(pixels, baseline, 1.0 if random else 255.0)
                            if baseline is not None
                            else None,
                            "ssim_vs_baseline": ssim_rgb(pixels, baseline, 255.0)
                            if (baseline is not None and not random)
                            else None,
                            "max_abs_vs_baseline": float(
                                np.max(np.abs(pixels.astype(np.float64) - baseline))
                            )
                            if baseline is not None
                            else None,
                            "details": details,
                        }
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
