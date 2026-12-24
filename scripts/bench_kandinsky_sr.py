#!/usr/bin/env python3
"""Compare installed ImageSR bundles and decoders with one image per process."""

import argparse
import json
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from localsr.core import kandinsky_sr
from localsr.core.model_catalog import KANDINSKY_TAEF1, ModelStore
from localsr.image_models.kandinsky_sr.engine import load_bundle, load_mlx_bundle, load_taef1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", choices=("4b", "flash"), required=True)
    parser.add_argument("--decoder", choices=("flux", "taef1"), required=True)
    parser.add_argument("--scale", type=int, choices=(1, 2, 4), required=True)
    parser.add_argument("--backend", choices=("mlx", "mps", "cuda", "cpu"), required=True)
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--long-edge", type=int, default=1024)
    parser.add_argument("--creativity", type=int, default=4)
    args = parser.parse_args()
    store = ModelStore(args.model_dir)
    flash = args.model == "flash"
    model = kandinsky_sr.photo_model(
        "kandinsky_imagesr_2_flash_q8" if flash else "kandinsky_imagesr_2_q8"
    )
    assert model is not None
    if not store.is_bundle_installed(model):
        raise RuntimeError(f"Missing or invalid model bundle: {store.bundle_dir_for(model)}")
    transformer, vae = kandinsky_sr.bundle_files(model, store.bundle_dir_for(model))
    device = torch.device("mps" if args.backend == "mlx" else args.backend)
    compute, vae_dtype = (
        (torch.float32, torch.float32)
        if args.backend == "cpu"
        else (torch.bfloat16, torch.bfloat16)
    )
    if device.type == "cuda":
        from localsr.core.rocm_env import configure_rocm_env_for_device

        configure_rocm_env_for_device(
            device.type, device.index, torch_module=torch, model=model.model_id
        )
    image = Image.open(args.image).convert("RGB")
    size = tuple(round(n * args.long_edge / max(image.size)) for n in image.size)
    output_shape = (size[1] * args.scale, size[0] * args.scale)
    # What the engine's planner charges this job (Flash grows with the result), to compare with
    # the measured peak below.
    planned_need = kandinsky_sr.bundle_peak_bytes(model, device.type, compute_dtype="bf16")
    if flash:
        planned_need = kandinsky_sr._flash_resident_need(model, device.type, compute, output_shape)
    start = time.monotonic()
    if args.backend == "mlx":
        from localsr.image_models.kandinsky_sr.lowmem import LowMemoryPlan

        pipeline = load_mlx_bundle(
            transformer,
            vae,
            device=device,
            compute_dtype=compute,
            vae_dtype=vae_dtype,
            fallback_plan=LowMemoryPlan(),
            flash=flash,
            status=lambda msg: print(msg, flush=True),
        )
    else:
        plan = None
        if device.type == "cuda":
            budget, reason = kandinsky_sr.memory_reading(str(device))
            sdpa_kind = kandinsky_sr._resolve_cuda_sdpa_kind(device.type, str(device), compute)
            try:
                choice = kandinsky_sr.choose_memory_plan(
                    model,
                    str(device),
                    budget,
                    reason,
                    compute_dtype=compute,
                    sdpa_kind=sdpa_kind,
                    output_shape=output_shape,
                )
            except kandinsky_sr.KandinskyRefused as refusal:
                print(
                    json.dumps(
                        {
                            "model": args.model,
                            "scale": args.scale,
                            "input_size": size,
                            "refused": str(refusal),
                            "planned_need_bytes": planned_need,
                        }
                    ),
                    flush=True,
                )
                raise SystemExit(3) from refusal
            plan = choice.plan
            print(choice.sentence(model), flush=True)
        elif device.type == "mps" and not flash:
            # Use the existing Mac plan with mapped, streamed 4B blocks. This keeps the
            # benchmark usable where a ConvRot cache cannot fit on the system disk.
            from localsr.image_models.kandinsky_sr.lowmem import LowMemoryPlan

            plan = LowMemoryPlan(
                stream_blocks=True,
                attention_chunk=1024,
                direct_q8=True,
                mapped=True,
            )
        pipeline = load_bundle(
            transformer,
            vae,
            quantized=True,
            device=device,
            compute_dtype=compute,
            vae_dtype=vae_dtype,
            flash=flash,
            plan=plan,
        )
    if args.decoder == "taef1":
        if not store.is_installed(KANDINSKY_TAEF1):
            raise RuntimeError("Missing or invalid TAEF1 weights")
        pipeline.use_fast_autoencoder(
            load_taef1(store.path_for(KANDINSKY_TAEF1), device, vae_dtype), encode=False
        )
    image = image.resize(size, Image.Resampling.LANCZOS)
    tensor = torch.from_numpy(np.array(image)).permute(2, 0, 1).float() / 255
    target = np.zeros((3, size[1] * args.scale, size[0] * args.scale), dtype=np.uint8)
    loaded = time.monotonic()
    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats()
    _, steps = kandinsky_sr.run_into(
        pipeline,
        tensor,
        args.scale,
        args.creativity,
        target,
        on_tile_started=lambda index, total: print(f"Step {index + 1}/{total}", flush=True),
    )
    if device.type == "cuda":
        torch.cuda.synchronize()
    if device.type == "mps":
        torch.mps.synchronize()
    end = time.monotonic()
    Image.fromarray(target.transpose(1, 2, 0)).save(args.output)
    print(
        json.dumps(
            {
                "model": args.model,
                "decoder": args.decoder,
                "backend": args.backend,
                "uses_mlx": pipeline.uses_mlx,
                "scale": args.scale,
                "input_size": size,
                "steps": steps,
                "load_seconds": loaded - start,
                "inference_seconds": end - loaded,
                "peak_cuda_bytes": (
                    torch.cuda.max_memory_allocated() if device.type == "cuda" else None
                ),
                "peak_cuda_reserved_bytes": (
                    torch.cuda.max_memory_reserved() if device.type == "cuda" else None
                ),
                "mps_driver_bytes_after": (
                    torch.mps.driver_allocated_memory() if device.type == "mps" else None
                ),
                "planned_need_bytes": planned_need,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
