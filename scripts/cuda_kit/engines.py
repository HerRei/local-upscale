"""Thin adapters over LocalSR inference entry points for isolated CUDA trials."""

from __future__ import annotations

import io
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

ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_GT_PHOTO = ROOT / "tests/fixtures/faces/group_small_faces.jpg"
_DEFAULT_GT_FACES = ROOT / "tests/fixtures/faces/two_faces_colour.jpg"


class Unavailable(RuntimeError):
    """The environment cannot run the requested configuration."""


class VariantNotAppliedError(RuntimeError):
    """A variant option requested by the manifest had no runtime effect."""


DTYPES = {
    "fp32": torch.float32,
    "tf32": torch.float32,
    "fp16": torch.float16,
    "bf16": torch.bfloat16,
}


def dtype(options: dict, default: str = "fp32") -> torch.dtype:
    return DTYPES[options.get("precision", "auto").replace("auto", default)]


def clip(shape: tuple[int, int, int]) -> list[np.ndarray]:
    """Deterministic naturalistic fallback plate when no photo fixture is present."""
    w, h, n = shape
    rng = np.random.default_rng(153)
    noise = rng.integers(0, 256, size=(max(2, h // 16), max(2, w // 16), 3), dtype=np.uint8)
    background = np.array(Image.fromarray(noise).resize((w, h), Image.Resampling.BICUBIC))
    fine = rng.integers(-4, 5, size=(h, w, 1), dtype=np.int16)
    background = (background.astype(np.int16) + fine).clip(0, 255).astype(np.uint8)
    return [np.roll(background, frame * 3, axis=1) for frame in range(n)]


def _model_scale(case: Case, options: dict) -> int:
    if case.engine in {"restoration", "faces", "i2i"}:
        return 1
    if case.engine == "rife":
        return 1
    if case.engine == "kvsr":
        return int(options.get("scale", 2))
    if case.engine in {"seedvr2", "imagesr", "vosr"}:
        return 2
    if case.engine == "flashvsr":
        return 4
    if case.model:
        for entry in model_catalog.all_catalog_models():
            if entry.model_id == case.model:
                return max(1, int(getattr(entry, "scale", 4) or 4))
    return 4


def _load_real_photo(path: Path | None, *, prefer_faces: bool = False) -> Image.Image | None:
    candidates = [path] if path is not None else []
    if prefer_faces:
        candidates.extend((_DEFAULT_GT_FACES, _DEFAULT_GT_PHOTO))
    else:
        candidates.extend((_DEFAULT_GT_PHOTO, _DEFAULT_GT_FACES))
    for candidate in candidates:
        if candidate is not None and candidate.is_file():
            with Image.open(candidate) as im:
                return im.convert("RGB")
    return None


def _load_real_video_frames(path: Path, count: int, width: int, height: int) -> list[np.ndarray]:
    from localsr.core.video_io import decode_timed_frames

    frames: list[np.ndarray] = []
    for frame in decode_timed_frames(str(path)):
        im = Image.fromarray(frame.rgb)
        if im.size != (width, height):
            im = im.resize((width, height), Image.Resampling.BICUBIC)
        frames.append(np.asarray(im, dtype=np.uint8))
        if len(frames) >= count:
            break
    if not frames:
        raise ValueError(f"Ground-truth video {path} yielded no frames")
    while len(frames) < count:
        frames.append(frames[-1].copy())
    return frames


def _panning_crops(photo: Image.Image, width: int, height: int, count: int) -> list[np.ndarray]:
    """Extract deterministic smooth panning crops of size (width, height) from a real photo."""
    step = 2
    need_w = width + max(0, count - 1) * step
    need_h = height
    src_w, src_h = photo.size
    if src_w < need_w or src_h < need_h:
        scale = max(need_w / src_w, need_h / src_h)
        photo = photo.resize(
            (max(need_w, int(round(src_w * scale))), max(need_h, int(round(src_h * scale)))),
            Image.Resampling.LANCZOS,
        )
        src_w, src_h = photo.size
    top = max(0, (src_h - height) // 2)
    left0 = max(0, (src_w - need_w) // 2)
    crops = []
    for idx in range(count):
        left = min(src_w - width, left0 + idx * step)
        crops.append(
            np.asarray(photo.crop((left, top, left + width, top + height)), dtype=np.uint8)
        )
    return crops


def _degrade_for_case(
    case: Case, gt_frames: list[np.ndarray], scale: int
) -> tuple[list[np.ndarray], list[np.ndarray] | None]:
    w, h, _n = case.shape
    if case.engine == "i2i":
        return [frame.copy() for frame in gt_frames], None
    if case.engine == "restoration":
        model_id = (case.model or "").lower()
        degraded = []
        rng = np.random.default_rng(153)
        for frame in gt_frames:
            if "deblur" in model_id or "gopro" in model_id:
                # Realistic 7-pixel horizontal motion blur on a real natural photograph.
                arr = frame.astype(np.float32)
                blurred = np.zeros_like(arr)
                radius = 3
                for dx in range(-radius, radius + 1):
                    blurred += np.roll(arr, dx, axis=1)
                blurred /= 2 * radius + 1
                degraded.append(np.clip(np.round(blurred), 0, 255).astype(np.uint8))
            elif "fbcnn" in model_id or "jpeg" in model_id:
                buf = io.BytesIO()
                Image.fromarray(frame).save(buf, format="JPEG", quality=35)
                buf.seek(0)
                with Image.open(buf) as decoded:
                    degraded.append(np.asarray(decoded.convert("RGB"), dtype=np.uint8))
            else:
                noise = rng.normal(0.0, 10.0, size=frame.shape)
                noisy = np.clip(np.round(frame.astype(np.float32) + noise), 0, 255).astype(np.uint8)
                degraded.append(noisy)
        return degraded, gt_frames
    if case.engine == "faces":
        degraded = []
        for frame in gt_frames:
            down = Image.fromarray(frame).resize(
                (max(16, w // 2), max(16, h // 2)), Image.Resampling.BICUBIC
            )
            up = down.resize((w, h), Image.Resampling.BICUBIC)
            degraded.append(np.asarray(up, dtype=np.uint8))
        return degraded, gt_frames
    if scale > 1:
        inputs = [
            np.asarray(
                Image.fromarray(frame).resize((w, h), Image.Resampling.BICUBIC), dtype=np.uint8
            )
            for frame in gt_frames
        ]
        return inputs, gt_frames
    return [frame.copy() for frame in gt_frames], gt_frames


def media_pair(
    case: Case,
    options: dict,
    *,
    gt_image: Path | None = None,
    gt_video: Path | None = None,
) -> tuple[list[np.ndarray], list[np.ndarray] | None]:
    """Build deterministic (input_frames, ground_truth_frames) from real media when available."""
    w, h, n = case.shape
    scale = _model_scale(case, options)
    if case.engine == "rife":
        total = max(2, 2 * n - 1)
        if gt_video is not None and gt_video.is_file():
            seq = _load_real_video_frames(gt_video, total, w, h)
        else:
            photo = _load_real_photo(gt_image)
            seq = _panning_crops(photo, w, h, total) if photo is not None else clip((w, h, total))
        return seq[0::2][:n], seq[1::2][: max(0, n - 1)]

    gt_w, gt_h = w * scale, h * scale
    if gt_video is not None and gt_video.is_file() and n > 1:
        gt_frames = _load_real_video_frames(gt_video, n, gt_w, gt_h)
    else:
        photo = _load_real_photo(gt_image, prefer_faces=case.engine == "faces")
        if photo is not None:
            gt_frames = _panning_crops(photo, gt_w, gt_h, n)
        else:
            gt_frames = clip((gt_w, gt_h, n))
    return _degrade_for_case(case, gt_frames, scale)


def image_tensor(image: np.ndarray) -> torch.Tensor:
    return torch.from_numpy(image).permute(2, 0, 1).float().div_(255.0)


def compile_model(
    call,
    options,
    *,
    model_key: str | None = None,
    cache: Path | None = None,
    applied: dict | None = None,
):
    mode = options.get("compile", "eager")
    if mode in {"eager", "regional"}:
        return call
    if model_key is not None and cache is not None:
        from localsr.core.triton_runtime import safe_compile_module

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
        if applied is not None:
            applied["compiled_modules"] = applied.get("compiled_modules", 0) + 1
        return outcome.module
    compiled = torch.compile(call, mode=mode, dynamic=False)
    if applied is not None:
        applied["compiled_modules"] = applied.get("compiled_modules", 0) + 1
    return compiled


def _compile_regional_blocks(blocks, *, wrap_forward: bool = False) -> int:
    count = 0
    for idx, block in enumerate(blocks):
        if wrap_forward:
            block.forward = torch.compile(block.forward, mode="default", dynamic=False)
        elif hasattr(block, "compile"):
            block.compile(mode="default", dynamic=False)
        else:
            blocks[idx] = torch.compile(block, mode="default", dynamic=False)
        count += 1
    return count


def _count_quantized_linears(module: torch.nn.Module) -> int:
    count = 0
    for sub in module.modules():
        if isinstance(sub, torch.nn.Linear):
            weight = getattr(sub, "weight", None)
            if weight is not None and type(weight.data) is not torch.Tensor:
                count += 1
    return count


_FP8_DTYPES = (torch.float8_e4m3fn, torch.float8_e5m2)


def _upcast_fp8_linear_params(
    module: torch.nn.Module,
    dtype: torch.dtype = torch.bfloat16,
) -> int:
    """Upcast plain FP8 Linear weights and biases to ``dtype`` for torchao calibration."""
    upcast = 0
    for sub in module.modules():
        if not isinstance(sub, torch.nn.Linear):
            continue
        changed = False
        if sub.weight is not None and sub.weight.dtype in _FP8_DTYPES:
            sub.weight.data = sub.weight.data.to(dtype)
            changed = True
        if sub.bias is not None and sub.bias.dtype in _FP8_DTYPES:
            sub.bias.data = sub.bias.data.to(dtype)
            changed = True
        if changed:
            upcast += 1
    return upcast


def _apply_torchao_fp8(module: torch.nn.Module, device: torch.device) -> int:
    if torch.cuda.get_device_capability(device) < (8, 9):
        raise Unavailable("torchao FP8 dynamic quantization requires Ada sm_89 or newer")
    try:
        from torchao.quantization import (  # type: ignore[import-not-found]
            Float8DynamicActivationFloat8WeightConfig,
            quantize_,
        )
    except ImportError as error:
        raise Unavailable("torchao is not installed") from error
    # FP8-storage checkpoints store weights (and biases) as plain float8_e4m3fn tensors;
    # upcast both weight and bias on nn.Linear to bf16 so torchao can calibrate weights
    # and _scaled_mm receives a bf16 bias (CUDA rejects float8 bias tensors).
    _upcast_fp8_linear_params(module, torch.bfloat16)

    def _filter_fn(mod: torch.nn.Module, _fqn: str) -> bool:
        return (
            isinstance(mod, torch.nn.Linear)
            and mod.in_features % 16 == 0
            and mod.out_features % 16 == 0
        )

    quantize_(module, Float8DynamicActivationFloat8WeightConfig(), filter_fn=_filter_fn)
    return _count_quantized_linears(module)


def graph_model(call, *, applied: dict | None = None):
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
            if applied is not None:
                applied["cuda_graph_captured"] = True
        static.copy_(image)
        graph.replay()
        return output

    return replay


def verify_variant_applied(
    case: Case,
    trial: Trial,
    baseline_options: dict,
    applied_details: dict,
    observed: dict,
) -> dict:
    """Verify every requested option that differs from baseline actually took effect.

    Raises VariantNotAppliedError if a variant was a silent no-op so it becomes an
    error row in JSONL rather than a misleading timing measurement.
    """
    changed_keys = sorted(
        {
            key
            for key in (*baseline_options.keys(), *trial.options.keys())
            if baseline_options.get(key) != trial.options.get(key)
        }
    )
    if trial.name in {"baseline", "baseline-anchor"} or not changed_keys:
        return {"effective": True, "changed_keys": changed_keys, "details": dict(applied_details)}

    missing: list[str] = []
    opts = trial.options
    for key in changed_keys:
        val = opts.get(key)
        if key == "compile" and val not in (None, "eager"):
            if not (
                applied_details.get("compiled_blocks", 0) > 0
                or applied_details.get("compiled_modules", 0) > 0
            ):
                missing.append(f"compile={val} compiled 0 blocks/modules")
        elif key == "compile_cache" and val in ("cold", "warm"):
            before = int(applied_details.get("compile_cache_files_before", -1))
            if val == "cold" and before != 0:
                missing.append(
                    f"compile_cache=cold expected empty cache before run, found {before} files"
                )
            elif val == "warm" and before <= 0:
                missing.append(
                    "compile_cache=warm found 0 pre-populated cache files from prior cold run"
                )
        elif key == "seed_tuning" and val == "torchao_fp8":
            if applied_details.get("torchao_fp8_linears", 0) <= 0:
                missing.append("seed_tuning=torchao_fp8 quantized 0 nn.Linear layers")
        elif key == "seed_tuning" and val is not None:
            if not applied_details.get("seed_tuning_applied"):
                missing.append(f"seed_tuning={val} was not active")
        elif key == "attention" and val not in (None, "auto"):
            if not applied_details.get("attention_context_applied"):
                missing.append(f"attention={val} context never entered")
            elif val in {"sage", "sage3"} and applied_details.get("sage_calls", 0) <= 0:
                missing.append(f"attention={val} intercepted 0 SDPA calls")
        elif key == "sparse" and val is not None:
            if applied_details.get("active_sparse") != val:
                missing.append(
                    f"sparse={val} expected, active={applied_details.get('active_sparse')!r}"
                )
        elif key == "flash_tuning" and val is not None:
            if applied_details.get("flash_tuning_applied") != val:
                missing.append(f"flash_tuning={val} was not applied")
            if str(val).startswith("compile") and not (
                applied_details.get("compiled_blocks", 0) > 0
                or applied_details.get("compiled_modules", 0) > 0
            ):
                missing.append(f"flash_tuning={val} compiled 0 modules")
        elif key == "channels_last" and val is True:
            if not applied_details.get("channels_last_applied"):
                missing.append("channels_last=True was not applied")
        elif key == "graph" and val is True:
            if not applied_details.get("cuda_graph_captured"):
                missing.append("graph=True never captured a CUDA graph")
        elif key == "precision" and val not in (None, "auto"):
            expected_dt = {
                "fp16": "torch.float16",
                "bf16": "torch.bfloat16",
                "fp32": "torch.float32",
            }.get(str(val))
            obs_dt = observed.get("compute_dtype")
            if val == "tf32":
                if not observed.get("matmul_allow_tf32"):
                    missing.append("precision=tf32 did not enable matmul TF32")
            elif expected_dt and obs_dt and obs_dt != expected_dt:
                missing.append(f"precision={val} expected {expected_dt}, got {obs_dt}")
        elif key == "memory_mib" and val is not None:
            if not applied_details.get("memory_cap_applied"):
                missing.append(f"memory_mib={val} cap was not applied")
        elif key == "tile" and val is not None:
            if applied_details.get("tile_applied") != val:
                missing.append(f"tile={val} was not applied")
        elif key == "batch" and val is not None:
            if applied_details.get("batch_applied") != val:
                missing.append(f"batch={val} was not applied")
        elif key == "resident" and val is True:
            if not applied_details.get("resident_applied"):
                missing.append("resident=True was not applied")
        elif key == "stream_weights" and val is True:
            if not applied_details.get("stream_weights_applied"):
                missing.append("stream_weights=True was not applied")
        elif key == "queue_tiles" and val is True:
            if not applied_details.get("queue_tiles_applied"):
                missing.append("queue_tiles=True was not applied")
        elif key == "pipeline" and val is True:
            if not applied_details.get("pipeline_applied"):
                missing.append("pipeline=True was not applied")
        elif key == "provider" and val is not None:
            if applied_details.get("provider_applied") != val:
                missing.append(f"provider={val} was not applied")
        elif key == "codec" and val is not None:
            if applied_details.get("codec_applied") != val:
                missing.append(f"codec={val} was not applied")
        elif key == "vectorized" and val is not None:
            if applied_details.get("vectorized_applied") != val:
                missing.append(
                    f"vectorized={val} expected, active={applied_details.get('vectorized_applied')!r}"
                )

    if missing:
        raise VariantNotAppliedError(
            f"Variant {case.name}/{trial.name} had no effect: {'; '.join(missing)}"
        )
    return {"effective": True, "changed_keys": changed_keys, "details": dict(applied_details)}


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
    applied: dict = {}
    if case.engine == "seedvr2":
        from localsr.video_models.seedvr2 import engine as seed
        from localsr.video_models.seedvr2.vendor.core import model_configuration as seed_cfg

        original = seed.prepare_runner
        setup = seed.setup_generation_context
        orig_apply_cfg = seed_cfg.apply_model_specific_config
        resident = options.get("resident", False)
        tile = options.get("tile")
        compile_mode = options.get("compile", "eager")
        block_swap_active = not resident

        if resident:
            applied["resident_applied"] = True
        if tile is not None:
            applied["tile_applied"] = tile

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
            return original(*args, **kwargs)

        def patched_apply_cfg(model, runner, config, is_dit, debug=None):
            if is_dit and model is not None:
                dit_model = getattr(model, "dit_model", model)
                if options.get("seed_tuning") == "torchao_fp8" and not applied.get("_torchao_done"):
                    applied["torchao_fp8_linears"] = _apply_torchao_fp8(dit_model, device)
                    applied["_torchao_done"] = True
                if (
                    compile_mode == "regional"
                    and hasattr(dit_model, "blocks")
                    and not applied.get("_regional_done")
                ):
                    # Compile each block BEFORE BlockSwap wraps block.forward so
                    # self.to(main_device/offload_device) stays outside Dynamo.
                    applied["compiled_blocks"] = _compile_regional_blocks(
                        dit_model.blocks, wrap_forward=block_swap_active
                    )
                    applied["_regional_done"] = True
            configured = orig_apply_cfg(model, runner, config, is_dit, debug)
            if is_dit and compile_mode not in {"eager", "regional"}:
                applied["compiled_modules"] = 1 if hasattr(configured, "_orig_mod") else 0
            return configured

        with (
            patch.object(seed, "prepare_runner", prepare),
            patch.object(seed, "setup_generation_context", context),
        ):
            engine = seed.SeedVR2Engine(str(bundle), str(device), "auto", model_id=case.model)
        window = options.get("batch", engine.max_temporal_window)
        if "batch" in options:
            applied["batch_applied"] = window
        # Keep apply_model_specific_config patched during run() because DiT weights
        # materialize lazily on the first upscale_all_batches call.
        seed_cfg.apply_model_specific_config = patched_apply_cfg
    elif case.engine == "flashvsr":
        from localsr.video_models.flashvsr.engine import FlashVSREngine
        from localsr.video_models.flashvsr.torch_flashvsr.rocm_attention import (
            active_flashvsr_attention_backend,
        )

        if "sparse" in options:
            os.environ["FLASHVSR_ATTENTION"] = options["sparse"]
        else:
            os.environ.pop("FLASHVSR_ATTENTION", None)
        engine = FlashVSREngine(str(bundle), str(device), cuda_dtype=dtype(options, "bf16"))
        active_sparse, _ = active_flashvsr_attention_backend(
            torch.device(device), engine.pipeline.torch_dtype
        )
        applied["active_sparse"] = active_sparse
        if "flash_tuning" in options:
            from scripts.bench_flashvsr_perf import _configure_variant

            tuning_name = options["flash_tuning"]
            _configure_variant(tuning_name, engine.pipeline, device)
            applied["flash_tuning_applied"] = tuning_name
            if tuning_name == "compile_dit" and getattr(engine.pipeline, "dit", None) is not None:
                applied["compiled_blocks"] = sum(
                    1 for b in engine.pipeline.dit.blocks if hasattr(b, "_orig_mod")
                )
            elif (
                tuning_name == "compile_tcd"
                and getattr(engine.pipeline, "TCDecoder", None) is not None
            ):
                applied["compiled_blocks"] = sum(
                    1 for b in engine.pipeline.TCDecoder.decoder if hasattr(b, "_orig_mod")
                )
        compile_mode = options.get("compile", "eager")
        if compile_mode == "regional" and getattr(engine.pipeline, "dit", None) is not None:
            applied["compiled_blocks"] = _compile_regional_blocks(engine.pipeline.dit.blocks)
        elif compile_mode != "eager" and getattr(engine.pipeline, "dit", None) is not None:
            engine.pipeline.dit = torch.compile(
                engine.pipeline.dit, mode=compile_mode, dynamic=False
            )
            applied["compiled_modules"] = 1
        tile = options.get("tile")
        if tile:
            engine._tile_size_override = (tile, tile)
            applied["tile_applied"] = tile
        if options.get("memory_mib"):
            engine._budget_bytes_override = options["memory_mib"] * 1024**2
            applied["memory_cap_applied"] = True
        window = engine.max_temporal_window
    else:
        from localsr.video_models.kandinsky_vsr import engine as kvsr
        from localsr.video_models.kandinsky_vsr.plans import RESIDENT, choose_plan

        free, _ = kvsr.free_memory(device)
        if options.get("memory_mib"):
            free = min(free, options["memory_mib"] * 1024**2)
            applied["memory_cap_applied"] = True
        plan, _ = choose_plan(free, "cuda", scale)
        if options.get("resident"):
            plan = RESIDENT
            applied["resident_applied"] = True
        if plan and ("block" in options or "batch" in options):
            window = options.get("batch", plan.window)
            plan = replace(
                plan,
                attention_chunk=options.get("block", plan.attention_chunk),
                window=window,
                overlap=min(plan.overlap, (window - 1) // 2),
            )
            if "batch" in options:
                applied["batch_applied"] = window
            if "block" in options:
                applied["block_applied"] = plan.attention_chunk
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
            total_blocks = 0
            for attr in ("pre_blocks", "mid_blocks", "post_blocks"):
                blocks = getattr(transformer, attr, None)
                if blocks is not None:
                    total_blocks += _compile_regional_blocks(blocks)
            applied["compiled_blocks"] = total_blocks
        elif compile_mode != "eager" and transformer is not None:
            engine.models.transformer = torch.compile(transformer, mode=compile_mode, dynamic=False)
            applied["compiled_modules"] = 1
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
                "sparse": applied.get("active_sparse", "gather"),
            }
        return {
            "compute_dtype": str(engine.dtype),
            "plan": engine.plan.name,
            "window": engine.plan.window,
            "step_downs": engine.step_downs,
        }

    run.observed = observed
    run.applied = lambda: {k: v for k, v in applied.items() if not k.startswith("_")}
    return run


def _generative(case, options, bundle, device, image, temp):
    from localsr.core import kandinsky_sr, vosr_sr
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter
    from localsr.image_models.kandinsky_sr import DEFAULT_CREATIVITY

    engine = InferenceEngine(ModelAdapter())
    model = model_catalog.PHOTO_CATALOG_BY_ID.get(case.model)
    tensor = image_tensor(image)
    applied: dict = {}
    if case.engine == "imagesr":
        # The kit applies and verifies compile variants explicitly below; disable app
        # auto-compile so eager baselines stay eager even with a warm Inductor cache.
        os.environ["LOCALSR_KANDINSKY_IMAGESR_COMPILE"] = "eager"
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
        if memory is not None:
            applied["memory_cap_applied"] = True
        apply_memory_cap(device, options)
        if "tile" in options:
            pipeline.tile_size = options["tile"]
            applied["tile_applied"] = options["tile"]
        compile_mode = options.get("compile", "eager")
        if compile_mode == "regional" and hasattr(
            pipeline.transformer, "visual_transformer_blocks"
        ):
            applied["compiled_blocks"] = _compile_regional_blocks(
                pipeline.transformer.visual_transformer_blocks
            )
        elif compile_mode != "eager":
            pipeline.transformer = torch.compile(
                pipeline.transformer, mode=compile_mode, dynamic=False
            )
            applied["compiled_modules"] = 1

        def run(clock):
            w, h, _ = case.shape
            result = np.empty((3, h * 2, w * 2), dtype=np.uint8)
            clock.mark("tiles")
            kandinsky_sr.run_into(pipeline, tensor, 2, DEFAULT_CREATIVITY, result)
            return result

        run.observed = lambda: {
            "compute_dtype": str(pipeline.compute_dtype),
            "low_memory": str(pipeline.low_memory or "resident"),
        }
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
        if memory is not None:
            applied["memory_cap_applied"] = True
        if "tile" in options:
            applied["tile_applied"] = options["tile"]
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
        if options.get("stream_weights"):
            applied["stream_weights_applied"] = True
        if options.get("memory_mib") is not None:
            applied["memory_cap_applied"] = True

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

    run.applied = lambda: dict(applied)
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
    applied: dict = {}
    if not safe:
        os.environ[GPU_QUEUE_CUDA_SWITCH] = "1"
        applied["queue_tiles_applied"] = True
    _, compute = engine.load_model(checkpoint, str(device), precision, info, safe_memory=safe)
    if precision == "fp16" and compute != torch.float16:
        raise Unavailable(f"{info.architecture} does not support FP16")
    if options.get("memory_mib") is not None:
        applied["memory_cap_applied"] = True
    apply_memory_cap(device, options)
    halo = next(
        x.recommended_halo for x in model_catalog.all_catalog_models() if x.model_id == case.model
    )
    descriptor = engine.active_model
    if options.get("channels_last"):
        descriptor.model.to(memory_format=torch.channels_last)
        applied["channels_last_applied"] = True
    if (
        options.get("compile", "eager") != "eager"
        or options.get("graph")
        or options.get("channels_last")
    ):
        if not hasattr(descriptor, "_call_fn"):
            if options.get("compile", "eager") != "eager":
                descriptor.model = compile_model(descriptor.model, options, applied=applied)
        else:
            original = descriptor._call_fn

            def model_forward(image):
                if options.get("channels_last"):
                    image = image.contiguous(memory_format=torch.channels_last)
                return original(descriptor.model, image)

            forward = compile_model(model_forward, options, applied=applied)
            if options.get("graph"):
                if info.architecture.lower() in {"span", "nafnet"} or not safe:
                    raise Unavailable(
                        "This tile route requires per-call hooks or multiple live outputs"
                    )
                forward = graph_model(forward, applied=applied)
            descriptor._call_fn = lambda _module, image: forward(image)

    if case.engine == "faces":
        from localsr.core.faces.model import torch_restorer

        crops = np.stack(frames).astype(np.float32) / 255.0
        batch = options.get("batch", 4)
        applied["batch_applied"] = batch
        restore = torch_restorer(descriptor, device, compute, batch=batch)

        def run(clock):
            clock.mark("aligned_face_inference")
            return restore(crops)
    else:
        source = [image_tensor(frame) for frame in frames]
        cancel = Event()
        tile_sz = options.get("tile", 128)
        applied["tile_applied"] = tile_sz

        def run(clock):
            clock.mark("tiled_inference")
            return [
                engine.process_frame(
                    image,
                    info,
                    tile_sz,
                    halo,
                    cancel,
                    lambda *_: None,
                    safe_memory=safe,
                )
                for image in source
            ]

    run.observed = lambda: {"compute_dtype": str(compute), "safe_memory": safe}
    run.applied = lambda: dict(applied)
    return run


def _rife(case, options, bundle, device, frames):
    from localsr.video_models.rife.engine import (
        RIFE_COMPILE_ENV,
        RIFE_VECTORIZED_ENV,
        RifeSynthesizer,
        _load_state,
        compile_ifnet_regional,
    )

    os.environ[RIFE_COMPILE_ENV] = "eager"
    applied: dict = {}
    if "vectorized" in options:
        vec = bool(options["vectorized"])
        os.environ[RIFE_VECTORIZED_ENV] = "1" if vec else "0"
        applied["vectorized_applied"] = vec
    else:
        os.environ.pop(RIFE_VECTORIZED_ENV, None)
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
        applied["channels_last_applied"] = True
    compile_mode = options.get("compile", "eager")
    if compile_mode == "regional":
        applied["compiled_blocks"] = compile_ifnet_regional(rife.model, mode="default")
    else:
        rife.model = compile_model(rife.model, options, applied=applied)

    def run(clock):
        clock.mark("interpolation")
        return [
            out
            for a, b in zip(frames, frames[1:], strict=False)
            for out in rife.synthesize(a, b, [0.5])
        ]

    run.observed = lambda: {
        "compute_dtype": "torch.float16" if rife.half else "torch.float32",
        "vectorized": bool(rife._vectorized) if rife._vectorized is not None else False,
    }
    run.applied = lambda: dict(applied)
    return run


def apply_memory_cap(device, options) -> bool:
    cap = options.get("memory_mib")
    if cap is not None:
        free, total = torch.cuda.mem_get_info(device)
        held = torch.cuda.memory_reserved(device)
        torch.cuda.set_per_process_memory_fraction(min(free + held, cap * 1024**2) / total, device)
        return True
    return False


def build(
    case: Case,
    trial: Trial,
    bundle: Path,
    device: torch.device,
    temp: Path,
    cache: Path,
    *,
    gt_image: Path | None = None,
    gt_video: Path | None = None,
):
    options = trial.options
    if case.engine in {"gemm", "sdpa", "copy", "gguf"}:
        from .probes import build_probe

        runner = build_probe(case, options, device)
        runner.ground_truth = None
        return runner
    frames, gt_frames = media_pair(case, options, gt_image=gt_image, gt_video=gt_video)
    if case.engine in {"seedvr2", "flashvsr", "kvsr"}:
        runner = _temporal(case, options, bundle, device, frames)
    elif case.engine in {"imagesr", "i2i", "vosr"}:
        runner = _generative(case, options, bundle, device, frames[0], temp)
    elif case.engine == "rife":
        runner = _rife(case, options, bundle, device, frames)
    elif case.engine in {"ort", "video-io"}:
        from .routes import onnx, video

        if case.engine == "ort":
            runner = onnx(case, options, bundle, device, frames[0], temp, cache)
        else:
            runner = video(case, options, bundle, device, frames, temp)
    else:
        runner = _image_engine(case, options, bundle, device, frames)
    runner.ground_truth = gt_frames
    return runner
