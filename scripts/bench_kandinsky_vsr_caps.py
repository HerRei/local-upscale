#!/usr/bin/env python3
"""Measure Kandinsky VSR's memory plans on a capped allocator and emit one JSON line."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from bench_kandinsky_vsr import (
    GIB,
    PeakSampler,
    benchmark_bundle_paths,
    process_peak_bytes,
    psnr,
    read_frames,
    synthetic_frames,
)

import localsr
from localsr.core.memory_errors import is_out_of_memory
from localsr.core.video_engines import TemporalEngineUnavailable
from localsr.video_models.kandinsky_vsr import engine as ve
from localsr.video_models.kandinsky_vsr import pipeline as vp
from localsr.video_models.kandinsky_vsr import plans
from localsr.video_models.kandinsky_vsr.windows import plan_windows

ROOT = Path(__file__).resolve().parents[1]


def randomize(model, device, dtype, seed, *, quantize=False, prefix=None):
    """Fill the production loader's meta model one tensor at a time."""
    generator = torch.Generator().manual_seed(seed)
    for name, layer in list(model.named_modules()):
        if prefix is not None and name.partition(".")[0] not in prefix:
            continue
        if quantize and isinstance(layer, torch.nn.Linear) and layer.in_features % vp.Q8_BLOCK == 0:
            owner, _, child = name.rpartition(".")
            compute = torch.float32 if vp.keeps_fp32(name) else dtype
            q8 = vp.Q8Linear(layer.in_features, layer.out_features, compute)
            q8.direct = True
            shape = (layer.out_features, layer.in_features)
            q8.qweight = torch.randint(-127, 128, shape, dtype=torch.int8, generator=generator)
            scales = torch.empty((shape[0], shape[1] // vp.Q8_BLOCK), dtype=torch.float16)
            q8.scales = scales.uniform_(0, 1 / (127 * math.sqrt(shape[1])), generator=generator)
            q8.bias = layer.bias
            setattr(model.get_submodule(owner), child, q8)
            layer = q8
        for key, tensor in (
            *layer.named_parameters(recurse=False),
            *layer.named_buffers(recurse=False),
        ):
            if tensor.device.type != "meta":
                assert not tensor.is_floating_point() or isinstance(layer, vp.Q8Linear)
                layer._buffers[key] = tensor.to(device)
                continue
            stored = torch.float32 if quantize and vp.keeps_fp32(f"{name}.{key}") else dtype
            data = torch.empty(tensor.shape, dtype=stored)
            if tensor.ndim > 1 and key == "weight" and tensor.shape[1] > 1:
                bound = 1 / math.sqrt(math.prod(tensor.shape[1:]))
                data.uniform_(-bound, bound, generator=generator)
            elif key in {"gamma", "weight"}:
                data.fill_(1)
            else:
                data.zero_()
            vp._assign(layer, key, data.to(device))
    return model.requires_grad_(False).eval()


def random_dit(_path, device, dtype, *, tile, **_kwargs):
    from diffusers.models.transformers.transformer_kandinsky6_sr import Kandinsky6SRRoPE3D

    model = vp._empty_transformer()
    model.visual_rope_embeddings = torch.nn.Identity()
    randomize(model, device, dtype, 131, quantize=True)
    model.visual_rope_embeddings = Kandinsky6SRRoPE3D(model.config.axes_dims).to(device)
    if tile:
        model.register_to_config(tile_sizes=((tile, tile),))
    return model


def random_vae(_path, device, dtype, *, parts=vp.VAE_PARTS, **_kwargs):
    return randomize(vp._empty_vae(), device, dtype, 132, prefix=parts)


def random_upscaler(_path, scale, device, dtype, **_kwargs):
    return randomize(vp._empty_upscaler(scale), device, dtype, 132 + scale)


@contextmanager
def weight_loaders(args):
    if args.weights != "random":
        files = benchmark_bundle_paths(Path(args.weights))
        for path in files.values():
            if not path.is_file():
                raise FileNotFoundError(f"Model weights are missing: {path}")
        yield files
        return
    files = {role: Path(role) for role in ve.ROLES}
    with ExitStack() as stack:
        for name, loader in (
            ("load_gguf_transformer", partial(random_dit, tile=args.random_tile)),
            ("load_vae", random_vae),
            ("load_latent_upscaler", random_upscaler),
        ):
            stack.enter_context(patch.object(vp, name, loader))
            if hasattr(ve, name):
                stack.enter_context(patch.object(ve, name, loader))
        yield files


def digest(frames):
    output = hashlib.sha256()
    for frame in frames:
        output.update(frame)
    return output.hexdigest()


def _cuda_index(device: torch.device) -> int:
    return torch.cuda.current_device() if device.index is None else device.index


def cap_device(device, cap_gib):
    physical_free = None
    if device.type == "cuda":
        index = _cuda_index(device)
        free, total = torch.cuda.mem_get_info(index)
        fraction = min(1.0, cap_gib * GIB / total) if cap_gib else 1.0
        torch.cuda.set_per_process_memory_fraction(fraction, index)
        physical_free = int(free)
        budget = min(physical_free, int(total * fraction))
    elif device.type == "mps":
        recommended = int(torch.mps.recommended_max_memory())
        budget = int(cap_gib * GIB) if cap_gib else plans.MAC_METAL_CAP_BYTES
        torch.mps.set_per_process_memory_fraction(min(2.0, budget / recommended))
    else:
        budget = None
    return budget, physical_free


def load_engine(args, plan, files, device, budget):
    if device.type == "cuda":
        host_budget = int(args.host_free_gib * GIB) if args.host_free_gib is not None else None
        return ve.KandinskyVSREngine(
            "", str(device), args.precision, files=files, plan=plan,
            model_scale=args.scale, free_bytes=budget, host_free_bytes=host_budget,
        )  # fmt: skip
    dtype = ve.compute_dtype(device, args.precision)
    if device.type == "mps" and plan.window > plans.MAC_MAX_WINDOW:
        plan = replace(plan, window=plans.MAC_MAX_WINDOW)
    if plan.staged:
        # MPS side checks use the production stages with the requested discrete plan
        # and a hard Metal cap. Installed device admission is benchmarked on CUDA/ROCm.
        models = vp.KVSRModels(
            None, None, device, dtype, staged=True,
            upscaler_path=files["latent_upscaler"],
            transformer_path=files["transformer"], vae_path=files["vae"],
        )  # fmt: skip
    else:
        models = vp.KVSRModels(
            vp.load_gguf_transformer(files["transformer"], device, dtype),
            vp.load_vae(files["vae"], device, dtype),
            device, dtype,
            upscaler_path=files["latent_upscaler"],
        )  # fmt: skip
    return ve.KandinskyVSREngine.from_models(models, plan)


def measure(args, files, frames, device, plan, budget, result):
    engine = None
    sampler = PeakSampler(device)
    try:
        with sampler:
            started = time.perf_counter()
            engine = load_engine(args, plan, files, device, budget)
            if args.random_tile:
                engine.models.tile_sizes = ((args.random_tile, args.random_tile),)
            result["plan"] = engine.plan.name
            result["dtype"] = str(engine.dtype)
            estimate_kind = "cuda" if engine.plan.stream_blocks else engine.kind
            estimate = plans.plan_need_bytes(engine.plan, estimate_kind, args.scale)
            host_estimate = plans.plan_host_need_bytes(engine.plan, estimate_kind, args.scale)
            result["predicted_backend"] = estimate_kind
            result["predicted_need_gib"] = round(estimate / GIB, 3)
            result["predicted_host_need_gib"] = round(host_estimate / GIB, 3)
            load_seconds = time.perf_counter() - started
            clip_started = time.perf_counter()
            outputs = engine.process_frames(
                frames, resolution=round(min(frames[0].shape[:2]) * args.scale), seed=args.seed
            )
            if device.type == "cuda":
                torch.cuda.synchronize(device)
            elif device.type == "mps":
                torch.mps.synchronize()
            seconds = time.perf_counter() - clip_started
            windows = plan_windows(len(frames), engine.plan.window, engine.plan.overlap)
            h, w = frames[0].shape[:2]
            ih, iw, *_ = vp.output_geometry(h, w, args.scale)
            grid = vp.plan_tile_grid(
                ih, iw, plans.upscaler_scale(args.scale), engine.models.tile_sizes
            )
            step_downs = engine.step_downs
            if engine.plan.name != result["plan"]:
                result["status"] = "stepped-down"
            result.update(
                final_plan=engine.plan.name,
                plan_steps=step_downs,
                windows=len(windows),
                window_frames=engine.plan.window,
                decode_tile=engine.plan.decode_piece,
                tiles_per_window=len(grid.tiles),
                load_seconds=round(load_seconds, 3),
                seconds=round(seconds, 3),
                seconds_per_window=round(seconds / len(windows), 3),
                seconds_per_tile=round(seconds / (len(grid.tiles) * len(windows)), 3),
                output_sha256=digest(outputs),
            )
    finally:
        result.update(sampler.result())
        result["peak_host_rss_gib"] = round(process_peak_bytes() / GIB, 3)
        if engine is not None:
            engine.close()
        vp.release_cached(device)
    return outputs


def inputs(args):
    width, height = args.size
    if args.input is not None:
        return read_frames(args.input, args.frames, 0, (width, height))
    return synthetic_frames(args.frames, width, height)


def reference_outputs(args, files, frames, device, signature):
    if args.reference:
        with np.load(args.reference, allow_pickle=False) as data:
            if str(data["signature"]) != signature:
                raise ValueError(
                    "The resident reference used different inputs, scale, seed or precision."
                )
            return data["frames"], str(data["device"]), str(data["dtype"])
    # The comparison is a separate uncapped pass, after the measured allocator is reset.
    if device.type == "cuda":
        torch.cuda.set_per_process_memory_fraction(1.0, _cuda_index(device))
    comparison = {}
    outputs = measure(args, files, frames, device, plans.RESIDENT, None, comparison)
    if comparison.get("status") == "stepped-down":
        raise TemporalEngineUnavailable("The uncapped GPU could not finish the resident reference.")
    return outputs, str(device), str(ve.compute_dtype(device, args.precision))


def dimensions(value):
    try:
        width, height = map(int, value.split("x"))
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use WIDTHxHEIGHT.") from error
    if min(width, height) < 2:
        raise argparse.ArgumentTypeError("Both dimensions must be at least 2.")
    return width, height


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cap-gib", type=float, help="GiB allowed to the PyTorch allocator.")
    parser.add_argument(
        "--host-free-gib",
        type=float,
        help="Optional synthetic available host RAM in GiB for admission checks.",
    )
    parser.add_argument(
        "--device", default="cuda", help="cuda[:index], mps, or cpu for a reference"
    )
    parser.add_argument("--plan", default="auto", help="auto or a plan name from plans.py")
    parser.add_argument(
        "--weights",
        required=True,
        help="random, a LocalSR bundle, or the publisher’s snapshot directory",
    )
    parser.add_argument("--input", type=Path, help="Optional source video or directory of images")
    parser.add_argument("--size", type=dimensions, default=(320, 180), help="Source WIDTHxHEIGHT")
    parser.add_argument("--scale", type=float, choices=(2, 2.25, 4), default=2)
    parser.add_argument("--frames", type=int, default=33)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--precision", choices=("bf16", "fp16"), default="bf16")
    parser.add_argument(
        "--random-tile", type=int, help="Override trained tile size for random side checks"
    )
    parser.add_argument("--jsonl", type=Path, help="Append the JSON line to this file as well")
    ref = parser.add_mutually_exclusive_group()
    ref.add_argument("--reference", type=Path, help="Use a precomputed resident reference")
    ref.add_argument(
        "--write-reference", type=Path, help="Run uncapped resident and save RGB frames"
    )
    args = parser.parse_args()
    if args.frames < 1 or (args.cap_gib is not None and not (0 < args.cap_gib < math.inf)):
        parser.error("Supply a positive frame count and, if used, a finite positive cap.")
    if args.random_tile is not None and (
        args.weights != "random" or args.random_tile < 128 or args.random_tile % 128
    ):
        parser.error("A random tile must be a positive multiple of 128 with random weights.")
    if args.write_reference and (args.cap_gib or args.plan not in {"auto", "resident"}):
        parser.error("A resident reference requires an uncapped resident run.")
    if args.device == "cpu" and not args.write_reference:
        parser.error("CPU is available for generating the uncapped resident reference.")
    if (args.reference or args.write_reference) and args.weights == "random":
        parser.error("References require real weights.")

    source = Path(localsr.__file__).resolve()
    expected = Path(os.environ["PYTHONPATH"]).resolve()
    assert expected == ROOT / "src" and source.is_relative_to(expected), source
    print(f"localsr.__file__ = {source}", file=sys.stderr, flush=True)

    device = torch.device("cpu") if args.device == "cpu" else ve.resolve_device(args.device)
    kind = "mps" if device.type == "mps" else "cuda"
    names = {p.name: p for p in plans.NAMED_PLANS["cuda" if args.weights == "random" else kind]}
    plan = plans.RESIDENT if args.write_reference else names.get(args.plan)
    if plan is None and args.plan != "auto":
        parser.error(f"Unknown plan {args.plan!r}. Choose auto or one of {', '.join(names)}.")
    budget, free = cap_device(device, args.cap_gib)
    if plan is None and device.type == "mps":
        plan = plans.choose_plan(budget, kind, args.scale)[0]
        if plan is None:
            parser.error(
                "The MPS cap cannot fit an automatic Apple plan. Choose a random side-check plan."
            )
    result = {
        "cap_gib": args.cap_gib,
        "physical_free_gib": round(free / GIB, 3) if free is not None else None,
        "device": str(device),
        "torch_hip": torch.version.hip,
        "requested_plan": args.plan,
        "plan": plan.name if plan else None,
        "weights": "random" if args.weights == "random" else "real",
        "localsr_file": str(source),
        "scale": args.scale,
        "source_size": args.size,
        "frames": args.frames,
        "peak_allocated_gib": None,
        "peak_reserved_gib": None,
        "seconds_per_tile": None,
        "seconds_per_window": None,
        "output_sha256": None,
        "psnr_vs_resident_db": None,
        "status": "ok",
    }
    try:
        frames = inputs(args)
        signature = json.dumps([digest(frames), args.scale, args.seed, args.precision])
        with weight_loaders(args) as files:
            outputs = measure(args, files, frames, device, plan, budget, result)
            if args.write_reference:
                if result["status"] != "ok":
                    raise TemporalEngineUnavailable(
                        "The GPU changed plans before the resident reference finished."
                    )
                with args.write_reference.open("wb") as handle:
                    np.savez(
                        handle, frames=np.stack(outputs), signature=signature, device=str(device),
                        dtype=str(ve.compute_dtype(device, args.precision)),
                    )  # fmt: skip
            elif args.weights != "random":
                ref_frames, ref_device, ref_dtype = reference_outputs(
                    args, files, frames, device, signature
                )
                result.update(
                    psnr_vs_resident_db=psnr(outputs, ref_frames),
                    reference_device=ref_device,
                    reference_dtype=ref_dtype,
                )
    except TemporalEngineUnavailable as error:
        cause = error.__cause__
        status = "reference-unavailable" if result["output_sha256"] else "refused"
        if cause is not None and is_out_of_memory(cause):
            status = "reference-unavailable" if result["output_sha256"] else "oom"
            result["allocator_error"] = str(cause)
        result.update(status=status, error=str(error))
    except (OSError, ValueError) as error:
        result.update(status="error", error=str(error))
    except RuntimeError as error:
        if not is_out_of_memory(error):
            raise
        result.update(status="oom", error=str(error))
    line = json.dumps(result, sort_keys=True)
    if args.jsonl:
        with args.jsonl.open("a", encoding="utf-8") as handle:
            print(line, file=handle)
    print(line)
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
