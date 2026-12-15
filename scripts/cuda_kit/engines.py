"""Thin adapters over LocalSR inference entry points for isolated CUDA trials."""

from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

import numpy as np
import torch
from PIL import Image

from localsr.core import model_catalog

from .plan import Case, Trial
from .weights import edit_entry, files_for


class Unavailable(RuntimeError):
    """The environment cannot run the requested configuration."""


DTYPES = {
    "fp32": torch.float32,
    "tf32": torch.float32,
    "fp16": torch.float16,
    "bf16": torch.bfloat16,
}


def dtype(options: dict, default: str = "fp32") -> torch.dtype:
    return DTYPES[options.get("precision", "auto").replace("auto", default)]


def clip(shape: tuple[int, int, int]) -> list[np.ndarray]:
    """Deterministic naturalistic test plate with a moving edge and fine texture."""
    w, h, n = shape
    rng = np.random.default_rng(153)
    noise = rng.integers(0, 256, size=(max(2, h // 16), max(2, w // 16), 3), dtype=np.uint8)
    background = np.array(Image.fromarray(noise).resize((w, h), Image.Resampling.BICUBIC))
    fine = rng.integers(-12, 13, size=(h, w, 1), dtype=np.int16)
    background = (background.astype(np.int16) + fine).clip(0, 255).astype(np.uint8)
    return [np.roll(background, frame * 3, axis=1) for frame in range(n)]


def image_tensor(image: np.ndarray) -> torch.Tensor:
    return torch.from_numpy(image).permute(2, 0, 1).float().div_(255.0)


def compile_model(call, options, *, model_key: str | None = None, cache: Path | None = None):
    mode = options.get("compile", "eager")
    if mode in {"eager", "regional"}:
        return call
    if model_key is not None and cache is not None:
        from localsr.core.triton_compile import safe_compile_module

        outcome = safe_compile_module(
            call,
            lambda fn: fn,
            model_key=model_key,
            device_key="cuda",
            cache_root=cache / "compile",
            mode=mode,
        )
        if not outcome.compiled:
            raise Unavailable(
                f"Compile fallback after {outcome.compile_seconds:.2f}s: {outcome.reason}"
            )
        return outcome.module
    return torch.compile(call, mode=mode, dynamic=False)


def _compile_regional_blocks(blocks) -> int:
    count = 0
    for idx, block in enumerate(blocks):
        if hasattr(block, "compile"):
            block.compile(mode="default", dynamic=False)
        else:
            blocks[idx] = torch.compile(block, mode="default", dynamic=False)
        count += 1
    return count


def _apply_torchao_fp8(module, device: torch.device) -> None:
    if torch.cuda.get_device_capability(device) < (8, 9):
        raise Unavailable("torchao FP8 dynamic quantization requires Ada sm_89 or newer")
    try:
        from torchao.quantization import (  # type: ignore[import-not-found]
            Float8DynamicActivationFloat8WeightConfig,
            quantize_,
        )
    except ImportError as error:
        raise Unavailable("torchao is not installed") from error
    quantize_(module, Float8DynamicActivationFloat8WeightConfig())


def graph_model(call):
    """Capture one fixed input allocation and reuse it while its shape stays fixed."""
    static = graph = output = None

    def replay(image):
        nonlocal static, graph, output
        if static is not None and (
            image.shape != static.shape or image.stride() != static.stride()
        ):
            return call(image)
        if graph is None:
            static = image.clone(memory_format=torch.preserve_format)
            original = torch.cuda.current_stream(image.device)
            warm_stream = torch.cuda.Stream(device=image.device)
            warm_stream.wait_stream(original)
            with torch.cuda.stream(warm_stream):
                for _ in range(3):
                    call(static)
            original.wait_stream(warm_stream)
            graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(graph):
                output = call(static)
        static.copy_(image)
        graph.replay()
        return output

    return replay


class StageClock:
    """Progress boundaries use host wall time, with no injected device fence."""

    def __init__(self):
        self.stages = {}
        self.stage = "before_stage"
        self.started = time.perf_counter()

    def mark(self, name, *_):
        if name != self.stage:
            now = time.perf_counter()
            self.stages[self.stage] = self.stages.get(self.stage, 0.0) + now - self.started
            self.stage, self.started = name, now


def _temporal(case, options, bundle, device, frames):
    scale = options.get("scale", 2)
    if case.engine == "seedvr2":
        from localsr.video_models.seedvr2 import engine as seed

        original = seed.prepare_runner
        setup = seed.setup_generation_context
        resident = options.get("resident", False)
        tile = options.get("tile")
        compile_mode = options.get("compile", "eager")

        def context(*args, **kwargs):
            if resident:
                kwargs.update(
                    dit_offload_device=None, vae_offload_device=None, tensor_offload_device=None
                )
            result = setup(*args, **kwargs)
            if options.get("precision", "auto") != "auto":
                result["compute_dtype"] = dtype(options)
            return result

        def prepare(*args, **kwargs):
            if resident:
                kwargs["block_swap_config"] = None
            if tile is not None:
                for phase in ("encode", "decode"):
                    kwargs[f"{phase}_tile_size"] = (tile, tile)
                    kwargs[f"{phase}_tile_overlap"] = (tile // 8, tile // 8)
            if compile_mode not in {"eager", "regional"}:
                kwargs["torch_compile_args_dit"] = {
                    "backend": "inductor",
                    "mode": compile_mode,
                    "fullgraph": False,
                    "dynamic": False,
                    "dynamo_cache_size_limit": 64,
                    "dynamo_recompile_limit": 128,
                }
            runner = original(*args, **kwargs)
            dit = getattr(runner, "dit", None)
            if dit is not None:
                if options.get("seed_tuning") == "torchao_fp8":
                    _apply_torchao_fp8(dit, device)
                if compile_mode == "regional" and hasattr(dit, "blocks"):
                    _compile_regional_blocks(dit.blocks)
            return runner

        with (
            patch.object(seed, "prepare_runner", prepare),
            patch.object(seed, "setup_generation_context", context),
        ):
            engine = seed.SeedVR2Engine(str(bundle), str(device), "auto", model_id=case.model)
        window = options.get("batch", engine.max_temporal_window)
    elif case.engine == "flashvsr":
        from localsr.video_models.flashvsr.engine import FlashVSREngine

        if "sparse" in options:
            os.environ["FLASHVSR_ATTENTION"] = options["sparse"]
        engine = FlashVSREngine(str(bundle), str(device), cuda_dtype=dtype(options, "bf16"))
        if "flash_tuning" in options:
            from scripts.bench_flashvsr_perf import _configure_variant

            _configure_variant(options["flash_tuning"], engine.pipeline, device)
        compile_mode = options.get("compile", "eager")
        if compile_mode == "regional" and getattr(engine.pipeline, "dit", None) is not None:
            _compile_regional_blocks(engine.pipeline.dit.blocks)
        elif compile_mode != "eager" and getattr(engine.pipeline, "dit", None) is not None:
            engine.pipeline.dit = torch.compile(
                engine.pipeline.dit, mode=compile_mode, dynamic=False
            )
        tile = options.get("tile")
        if tile:
            engine._tile_size_override = (tile, tile)
        if options.get("memory_mib"):
            engine._budget_bytes_override = options["memory_mib"] * 1024**2
        window = engine.max_temporal_window
    else:
        from localsr.video_models.kandinsky_vsr import engine as kvsr
        from localsr.video_models.kandinsky_vsr.plans import RESIDENT, choose_plan

        free, _ = kvsr.free_memory(device)
        if options.get("memory_mib"):
            free = min(free, options["memory_mib"] * 1024**2)
        plan, _ = choose_plan(free, "cuda", scale)
        if options.get("resident"):
            plan = RESIDENT
        if plan and ("block" in options or "batch" in options):
            window = options.get("batch", plan.window)
            plan = replace(
                plan,
                attention_chunk=options.get("block", plan.attention_chunk),
                window=window,
                overlap=min(plan.overlap, (window - 1) // 2),
            )
        engine = kvsr.KandinskyVSREngine(
            str(bundle),
            str(device),
            options.get("precision", "auto"),
            model_id=case.model,
            plan=plan,
            free_bytes=free,
            model_scale=scale,
        )
        compile_mode = options.get("compile", "eager")
        transformer = getattr(getattr(engine, "models", None), "transformer", None)
        if compile_mode == "regional" and transformer is not None:
            for attr in ("pre_blocks", "mid_blocks", "post_blocks"):
                blocks = getattr(transformer, attr, None)
                if blocks is not None:
                    _compile_regional_blocks(blocks)
        elif compile_mode != "eager" and transformer is not None:
            engine.models.transformer = torch.compile(transformer, mode=compile_mode, dynamic=False)
        window = case.shape[2]

    def run(clock):
        if case.engine == "kvsr":
            engine._tail.clear()
        output = []
        # The same frame count is always processed. Seed's batch variant changes
        # its internal batching; Flash observes the shipped temporal limit.
        step = window if case.engine == "flashvsr" else len(frames)
        for start in range(0, len(frames), step):
            output.extend(
                engine.process_frames(
                    frames[start : start + step],
                    resolution=min(case.shape[:2]) * scale,
                    batch_size=window,
                    seed=153,
                    progress_callback=clock.mark,
                )
            )
        return output

    def observed():
        if case.engine == "seedvr2":
            return {"compute_dtype": str(engine.ctx.get("compute_dtype")), "batch": window}
        if case.engine == "flashvsr":
            return {
                "compute_dtype": str(engine.pipeline.torch_dtype),
                "sparse": os.environ.get("FLASHVSR_ATTENTION", "gather"),
            }
        return {
            "compute_dtype": str(engine.dtype),
            "plan": engine.plan.name,
            "window": engine.plan.window,
            "step_downs": engine.step_downs,
        }

    run.observed = observed
    return run


def _generative(case, options, bundle, device, image, temp):
    from localsr.core import kandinsky_sr, vosr_sr
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter
    from localsr.image_models.kandinsky_sr import DEFAULT_CREATIVITY

    engine = InferenceEngine(ModelAdapter())
    model = model_catalog.PHOTO_CATALOG_BY_ID.get(case.model)
    tensor = image_tensor(image)
    if case.engine == "imagesr":
        args = options.get("precision", "auto")
        admission = kandinsky_sr.admit(model, str(device), args)
        memory = options.get("memory_mib")
        pipeline = kandinsky_sr.load(
            engine,
            model,
            bundle,
            admission,
            memory_budget=memory * 1024**2 if memory else None,
        )
        apply_memory_cap(device, options)
        if "tile" in options:
            pipeline.tile_size = options["tile"]
        compile_mode = options.get("compile", "eager")
        if compile_mode == "regional" and hasattr(
            pipeline.transformer, "visual_transformer_blocks"
        ):
            _compile_regional_blocks(pipeline.transformer.visual_transformer_blocks)
        elif compile_mode != "eager":
            pipeline.transformer = torch.compile(
                pipeline.transformer, mode=compile_mode, dynamic=False
            )

        def run(clock):
            w, h, _ = case.shape
            result = np.empty((3, h * 2, w * 2), dtype=np.uint8)
            clock.mark("tiles")
            kandinsky_sr.run_into(pipeline, tensor, 2, DEFAULT_CREATIVITY, result)
            return result

    elif case.engine == "vosr":
        w, h, _ = case.shape
        memory = options.get("memory_mib")
        read_memory = kandinsky_sr.memory_reading

        def bounded_read(device_name, **kwargs):
            free, reason = read_memory(device_name, **kwargs)
            if memory is not None and free is not None:
                return min(free, memory * 1024**2), f"the {memory} MiB trial cap"
            return free, reason

        with patch.object(kandinsky_sr, "memory_reading", bounded_read):
            pipeline = vosr_sr.load(
                engine,
                model,
                bundle,
                str(device),
                h * 2,
                w * 2,
                vae_tile=options.get("tile", vosr_sr.DEFAULT_VAE_TILE),
            )
        apply_memory_cap(device, options)

        def run(clock):
            pixels, _ = pipeline.run(tensor, 2, on_step=clock.mark)
            return pixels.numpy()

    else:
        from localsr.image_models.kandinsky_i2i.engine import run_two_phase_edit

        entry = edit_entry(case.model)
        by_role = {
            file.role: str(bundle / file.filename) for file in files_for(case.engine, case.model)
        }
        shards = [
            path for role, path in sorted(by_role.items()) if role.startswith("text_encoder_")
        ]
        files = by_role | {"text_encoder_shards": shards}
        source, destination = temp / "source.png", temp / "edit.png"
        Image.fromarray(image).save(source)
        w, h, _ = case.shape

        def run(clock):
            clock.mark("edit")
            result = run_two_phase_edit(
                image_path=source,
                output_path=destination,
                device=str(device),
                files=files,
                prompt="Preserve the composition and brighten the image slightly.",
                steps=options.get("steps", entry.get("steps", 28)),
                cfg_scale=float(entry.get("cfg_scale", 3.5)),
                seed=153,
                width=w,
                height=h,
                stream_dit_blocks=options.get("stream_weights", False),
                use_flash_attention={"auto": None, "math": False, "flash": True}[
                    options.get("attention", "auto")
                ],
            )
            clock.stages.update(
                {key: value for key, value in result.items() if key.endswith("_seconds")}
            )
            with Image.open(destination) as restored:
                return np.asarray(restored.convert("RGB"))

    return run


def _image_engine(case, options, bundle, device, frames):
    from localsr.core.inference import GPU_QUEUE_CUDA_SWITCH, InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    checkpoint = str(bundle / files_for(case.engine, case.model)[0].filename)
    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    info = adapter.inspect(checkpoint)
    precision = options.get("precision", "auto")
    safe = not options.get("queue_tiles")
    if not safe:
        os.environ[GPU_QUEUE_CUDA_SWITCH] = "1"
    _, compute = engine.load_model(checkpoint, str(device), precision, info, safe_memory=safe)
    if precision == "fp16" and compute != torch.float16:
        raise Unavailable(f"{info.architecture} does not support FP16")
    apply_memory_cap(device, options)
    halo = next(
        x.recommended_halo for x in model_catalog.all_catalog_models() if x.model_id == case.model
    )
    descriptor = engine.active_model
    if options.get("channels_last"):
        descriptor.model.to(memory_format=torch.channels_last)
    if (
        options.get("compile", "eager") != "eager"
        or options.get("graph")
        or options.get("channels_last")
    ):
        if not hasattr(descriptor, "_call_fn"):
            if options.get("compile", "eager") != "eager":
                descriptor.model = compile_model(descriptor.model, options)
        else:
            original = descriptor._call_fn

            def model_forward(image):
                if options.get("channels_last"):
                    image = image.contiguous(memory_format=torch.channels_last)
                return original(descriptor.model, image)

            forward = compile_model(model_forward, options)
            if options.get("graph"):
                if info.architecture.lower() in {"span", "nafnet"} or not safe:
                    raise Unavailable(
                        "This tile route requires per-call hooks or multiple live outputs"
                    )
                forward = graph_model(forward)
            descriptor._call_fn = lambda _module, image: forward(image)

    if case.engine == "faces":
        from localsr.core.faces.model import torch_restorer

        crops = np.stack(frames).astype(np.float32) / 255.0
        restore = torch_restorer(descriptor, device, compute, batch=options.get("batch", 4))

        def run(clock):
            clock.mark("aligned_face_inference")
            return restore(crops)
    else:
        source = [image_tensor(frame) for frame in frames]
        cancel = Event()

        def run(clock):
            clock.mark("tiled_inference")
            return [
                engine.process_frame(
                    image,
                    info,
                    options.get("tile", 128),
                    halo,
                    cancel,
                    lambda *_: None,
                    safe_memory=safe,
                )
                for image in source
            ]

    run.observed = lambda: {"compute_dtype": str(compute), "safe_memory": safe}
    return run


def _rife(case, options, bundle, device, frames):
    from localsr.video_models.rife.engine import RifeSynthesizer, _load_state

    checkpoint = bundle / files_for(case.engine, case.model)[0].filename
    rife = RifeSynthesizer(checkpoint, str(device))
    if options.get("precision", "auto") != "auto":
        compute = dtype(options)
        rife.model.to(dtype=compute)
        if rife.half and compute == torch.float32:
            trained = _load_state(checkpoint)
            # Reload the source weights so this is genuine FP32, not widened FP16.
            rife.model.load_state_dict({name: trained[name] for name in rife.model.state_dict()})
        rife.half = compute == torch.float16
    if options.get("channels_last"):
        rife.model.to(memory_format=torch.channels_last)
    rife.model = compile_model(rife.model, options)

    def run(clock):
        clock.mark("interpolation")
        return [
            out
            for a, b in zip(frames, frames[1:], strict=False)
            for out in rife.synthesize(a, b, [0.5])
        ]

    return run


def apply_memory_cap(device, options):
    cap = options.get("memory_mib")
    if cap is not None:
        free, total = torch.cuda.mem_get_info(device)
        held = torch.cuda.memory_reserved(device)
        torch.cuda.set_per_process_memory_fraction(min(free + held, cap * 1024**2) / total, device)


def build(case: Case, trial: Trial, bundle: Path, device: torch.device, temp: Path, cache: Path):
    options = trial.options
    if case.engine in {"gemm", "sdpa", "copy", "gguf"}:
        from .probes import build_probe

        return build_probe(case, options, device)
    frames = clip(case.shape)
    if case.engine in {"seedvr2", "flashvsr", "kvsr"}:
        return _temporal(case, options, bundle, device, frames)
    if case.engine in {"imagesr", "i2i", "vosr"}:
        return _generative(case, options, bundle, device, frames[0], temp)
    if case.engine == "rife":
        return _rife(case, options, bundle, device, frames)
    if case.engine in {"ort", "video-io"}:
        from .routes import onnx, video

        if case.engine == "ort":
            return onnx(case, options, bundle, device, frames[0], temp, cache)
        return video(case, options, bundle, device, frames, temp)
    return _image_engine(case, options, bundle, device, frames)
