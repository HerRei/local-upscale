#!/usr/bin/env python3
"""Measure LocalSR's tiled photo and frame-by-frame SR with seeded or local checkpoints."""

from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import json
import math
import os
import sys

if sys.platform != "win32":
    import resource
import tempfile
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch

import av
import numpy as np
import torch
from PIL import Image
from safetensors.torch import save_file
from spandrel.architectures.Compact import Compact
from spandrel.architectures.DAT import DAT
from spandrel.architectures.ESRGAN import ESRGAN
from spandrel.architectures.HAT import HAT
from spandrel.architectures.PLKSR import RealPLKSR
from spandrel.architectures.SPAN import SPAN
from spandrel.architectures.SwinIR import SwinIR

import localsr
from localsr.core import fast_cnn, inference, video_chain, video_io, video_pipeline
from localsr.core.image_io import ImageManager
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import ModelAdapter
from localsr.core.model_catalog import MODEL_CATALOG
from localsr.core.mps_quantise import DISABLE_ENV
from localsr.core.output_writer import OutputWriter
from localsr.image_models.pulse.arch import PULSE

SRC = Path(__file__).resolve().parents[1] / "src"
assert Path(localsr.__file__).resolve().is_relative_to(SRC), localsr.__file__

SIZES = {
    "1mp": (1152, 864),
    "12mp": (4000, 3000),
    "24mp": (6000, 4000),
    "720p": (1280, 720),
    "1080p": (1920, 1080),
}
MODELS = {
    "span": "span_photo_x4",
    "pulse-s": "localsr_quick_x4_v1",
    "pulse-m": "localsr_best_x4_v1",
    "pulse-anime": "localsr_anime_x4_v1",
    "pulse-illustration": "localsr_illustration_x4_v1",
    "plksr": "realplksr_nomoswebphoto_x4",
    "plksr-dysample": "realplksr_hfa2k_anime_x4",
    "compact": None,
    "rrdb": "realesrgan_x4plus",
    "rrdb-x2": "realesrgan_x2plus",
    "rrdb-anime": "realesrgan_x4plus_anime_6b",
    "hat-s": "hat_s_x4",
    "hat-l": "hat_l_x4_imagenet",
    "dat2": "bhi_dat2_real_x4",
    "swinir": "swinir_m_real_x4_gan",
}
VARIANTS = (
    "baseline",
    "channels_last",
    "fp16",
    "cuda_tile_queue",
    "compile",
    "cuda_graph",
    "tile_smaller",
    "tile_larger",
    "no_prefetch",
    "rgb_view",
    "metal_quant",
    "fast_cnn",
    "min_halo",
    "app",
    "pulse_shuffle",
    "window_masks",
    "ort_basic",
    "ort_extended",
    "ort_binding",
)


def random_model(name):
    if name.startswith("pulse"):
        return PULSE(dim=96, n_blocks=12) if name == "pulse-m" else PULSE(dim=64)
    if name == "span":
        model = SPAN(num_in_ch=3, num_out_ch=3)
        # SPAN normalizes at 255 levels. Keep the seeded random raw output within its guard.
        with torch.no_grad():
            model.upsampler[0].weight.mul_(0.005)
        return model
    if name.startswith("plksr"):
        return RealPLKSR(dysample=name == "plksr-dysample")
    if name == "compact":
        return Compact(num_conv=32)
    if name.startswith("rrdb"):
        return ESRGAN(
            in_nc=12 if name == "rrdb-x2" else 3,
            shuffle_factor=2 if name == "rrdb-x2" else None,
            num_blocks=6 if name == "rrdb-anime" else 23,
        )
    if name.startswith("hat"):
        small = name == "hat-s"
        return HAT(
            embed_dim=144 if small else 180,
            depths=(6,) * (6 if small else 12),
            num_heads=(6,) * (6 if small else 12),
            window_size=16,
            compress_ratio=24 if small else 3,
            squeeze_factor=24 if small else 30,
            mlp_ratio=2,
            upscale=4,
        )
    if name == "dat2":
        return DAT(
            depth=[6] * 6,
            num_heads=[6] * 6,
            split_size=[8, 32],
            expansion_factor=2,
            upscale=4,
        )
    return SwinIR(
        embed_dim=180,
        depths=[6] * 6,
        num_heads=[6] * 6,
        window_size=8,
        mlp_ratio=2,
        upscale=4,
        upsampler="nearest+conv",
    )


def checkpoint(args, root, entry):
    if args.weights != "random":
        # The upstream general-v3 Compact model is loaded as a custom checkpoint.
        filename = entry.filename if entry is not None else "realesr-general-x4v3.safetensors"
        path = Path(args.weights) / filename
        if not path.is_file():
            raise FileNotFoundError(path)
        return path

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(148)
        model = random_model(args.model)
    parameters = {
        key: value.detach().contiguous().clone() for key, value in model.state_dict().items()
    }
    path = root / f"{args.model}.safetensors"
    save_file(parameters, str(path))
    return path


def synchronize(device):
    if device.type == "mps":
        torch.mps.synchronize()
    elif device.type == "cuda":
        torch.cuda.synchronize(device)


class StageTimes:
    def __init__(self):
        self.seconds = defaultdict(float)
        self.calls = defaultdict(int)
        self.lock = threading.Lock()

    @contextlib.contextmanager
    def measure(self, stage):
        start = time.perf_counter()
        try:
            yield
        finally:
            elapsed = time.perf_counter() - start
            with self.lock:
                self.seconds[stage] += elapsed
                self.calls[stage] += 1

    def wrap(self, stack, owner, name, stage, device=None):
        original = getattr(owner, name)

        @functools.wraps(original)
        def timed(*args, **kwargs):
            if device is not None:
                synchronize(device)
            with self.measure(stage):
                result = original(*args, **kwargs)
                if device is not None:
                    synchronize(device)
            return result

        stack.enter_context(patch.object(owner, name, timed))


def probe_stages(stack, times, engine, device):
    times.wrap(stack, engine, "process_frame", "frame_process")
    times.wrap(stack, engine, "_tile_input", "tile_input")
    times.wrap(stack, engine, "_launch_tile", "tile_launch", device)
    times.wrap(stack, inference._LaunchedTile, "pixels", "readback_checks_and_round", device)
    times.wrap(stack, OutputWriter, "write_tile", "tile_write")
    times.wrap(stack, video_chain, "rgb_to_tensor", "frame_normalize")
    times.wrap(stack, video_io, "_frame_rgb", "decode_colour")
    times.wrap(stack, video_chain, "_resize_and_anchor_frame", "frame_output")
    for owner, name, stage in (
        (video_pipeline, "decode_timed_frames", "decode_and_colour"),
        (video_pipeline, "encode_video", "encode_wrapper"),
    ):
        original = getattr(owner, name)
        if name == "decode_timed_frames":
            stack.enter_context(patch.object(owner, name, timed_decode(original, times, stage)))
        else:
            stack.enter_context(patch.object(owner, name, timed_encode(original, times, stage)))


def timed_items(items, times, stage):
    items = iter(items)
    try:
        while True:
            try:
                with times.measure(stage):
                    item = next(items)
            except StopIteration:
                return
            yield item
    finally:
        close = getattr(items, "close", None)
        if close is not None:
            close()


def timed_decode(original, times, stage):
    def decode(*args, **kwargs):
        return timed_items(original(*args, **kwargs), times, stage)

    return decode


def timed_encode(original, times, stage):
    def encode(frames, *args, **kwargs):
        with times.measure(stage):
            return original(timed_items(frames, times, "encode_wait_for_frames"), *args, **kwargs)

    return encode


def make_clip(path, width, height, count):
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libvpx-vp9", rate=24)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        stream.options = {"deadline": "realtime", "cpu-used": "8", "crf": "20", "b": "0"}
        y, x = np.ogrid[:height, :width]
        for i in range(count):
            rgb = np.empty((height, width, 3), np.uint8)
            rgb[..., 0] = ((x - 23 * i) // 8 * 17 + y // 19) % 256
            rgb[..., 1] = (2 * y + x // 9 + 11 * i) % 256
            rgb[..., 2] = ((x // 3) ^ (y // 2 - 12 * i)) % 256
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def capture_cuda_forward(module, device):
    """Capture one static shape and use eager at any differently shaped edge."""
    eager = module.forward
    graph = static_input = static_output = None

    def forward(image):
        nonlocal graph, static_input, static_output
        if graph is None:
            static_input = image.clone()
            warmup = torch.cuda.Stream(device=device)
            warmup.wait_stream(torch.cuda.current_stream(device))
            with torch.cuda.stream(warmup):
                for _ in range(3):
                    eager(static_input)
            torch.cuda.current_stream(device).wait_stream(warmup)
            graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(graph, stream=warmup):
                static_output = eager(static_input)
        if image.shape != static_input.shape:
            return eager(image)
        static_input.copy_(image)
        graph.replay()
        return static_output

    return forward


def configure_ort(stack, variant):
    import onnxruntime as ort

    from localsr.core import onnx_runtime

    if variant in {"ort_basic", "ort_extended"}:
        original = onnx_runtime._session_options

        def session_options(architecture, optimization):
            options = original(architecture, optimization)
            options.graph_optimization_level = (
                ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
                if variant == "ort_basic"
                else ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED
            )
            return options

        stack.enter_context(patch.object(onnx_runtime, "_session_options", session_options))
    elif variant == "ort_binding":
        original = ort.InferenceSession.run

        def run(session, output_names, input_feed, run_options=None):
            if (
                "DmlExecutionProvider" not in session.get_providers()
                or output_names != ["restored"]
                or set(input_feed) != {"image"}
            ):
                return original(session, output_names, input_feed, run_options)
            binding = session.io_binding()
            binding.bind_cpu_input("image", input_feed["image"])
            binding.bind_output("restored", "cpu")
            session.run_with_iobinding(binding, run_options)
            return binding.copy_outputs_to_cpu()

        stack.enter_context(patch.object(ort.InferenceSession, "run", run))


def share_window_masks(stack, module, device):
    """Generate each distinct shifted-window mask once per tile, on the consumer's device."""
    masks = {}
    forward = module.forward

    def with_masks(*args, **kwargs):
        try:
            return forward(*args, **kwargs)
        finally:
            masks.clear()

    def install(part, layout):
        calculate = part.calculate_mask

        def shared(*args, **kwargs):
            key = (layout, args, tuple(kwargs.items()))
            if key not in masks:
                mask = calculate(*args, **kwargs)
                masks[key] = (
                    tuple(piece.to(device) for piece in mask)
                    if isinstance(mask, tuple)
                    else mask.to(device)
                )
            return masks[key]

        stack.enter_context(patch.object(part, "calculate_mask", shared))

    for part in module.modules():
        if type(part).__name__ == "SwinTransformerBlock":
            install(part, (part.window_size, part.shift_size))
        elif type(part).__name__ == "Adaptive_Spatial_Attention":
            install(part, (tuple(part.split_size), tuple(part.shift_size)))
    stack.enter_context(patch.object(module, "forward", with_masks))


def configure_variant(stack, variant, model, device):
    if variant == "channels_last":
        module = model.model
        module.to(memory_format=torch.channels_last)
        stack.enter_context(
            module.register_forward_pre_hook(
                lambda _module, args: (args[0].contiguous(memory_format=torch.channels_last),)
            )
        )
    elif variant == "compile":
        module = model.model
        stack.enter_context(patch.object(module, "forward", torch.compile(module.forward)))
    elif variant == "cuda_graph":
        module = model.model
        stack.enter_context(patch.object(module, "forward", capture_cuda_forward(module, device)))
    elif variant == "pulse_shuffle":
        module = model.model

        def merged_shuffle(image):
            f = torch.nn.functional
            stem = module.stem(image)
            head = module.head[0](stem + module.body(stem))
            base = f.conv2d(
                f.pad(image, (2, 2, 2, 2), mode="replicate"), module.base.weight, groups=3
            )
            return f.pixel_shuffle(base + head, module.scale)

        stack.enter_context(patch.object(module, "forward", merged_shuffle))
    elif variant == "window_masks":
        share_window_masks(stack, model.model, device)
    elif variant == "no_prefetch":
        stack.enter_context(patch.object(video_pipeline, "_prefetch", lambda items, _depth: items))


class OutputCheck:
    """Hash every output pixel, and compare against baseline a strip at a time."""

    def __init__(self, baseline_path, variant, has_baseline):
        self.digest = hashlib.sha256()
        self.error = 0
        self.samples = 0
        self.maximum = 0
        mode = "wb" if variant == "baseline" else "rb"
        self.file = baseline_path.open(mode) if has_baseline else None
        self.write = mode == "wb"

    def add(self, pixels):
        for start in range(0, len(pixels), 32):
            values = np.ascontiguousarray(pixels[start : start + 32])
            self.digest.update(values)
            self.samples += values.size
            if self.file is None:
                continue
            if self.write:
                self.file.write(values)
            else:
                prior = np.frombuffer(self.file.read(values.size), np.uint8).reshape(values.shape)
                difference = values.astype(np.int16) - prior.astype(np.int16)
                self.maximum = max(self.maximum, int(np.abs(difference).max()))
                flat = difference.ravel()
                self.error += int(np.einsum("i,i->", flat, flat, dtype=np.int64))

    def finish(self):
        if self.file is not None:
            self.file.close()
        psnr = None
        if self.file is not None:
            psnr = 10 * math.log10(255**2 * self.samples / self.error) if self.error else "inf"
        return {
            "output_hash": self.digest.hexdigest(),
            "psnr_vs_baseline_db": psnr,
            "max_abs_difference": self.maximum if psnr is not None else None,
        }


def coreml_plan(root, unit):
    import coremltools as ct
    from coremltools.models.compute_plan import MLComputePlan

    def visit(plan, block, placement):
        for operation in block.operations:
            if operation.operator_name != "const":
                usage = plan.get_compute_device_usage_for_mlprogram_operation(operation)
                preferred = type(usage.preferred_compute_device).__name__ if usage else "unknown"
                placement[(preferred, operation.operator_name)] += 1
            for nested in operation.blocks:
                visit(plan, nested, placement)

    for model_path in sorted((root / "coreml").rglob("*.mlmodelc")):
        plan = MLComputePlan.load_from_path(str(model_path), ct.ComputeUnit[unit])
        placement = Counter()
        for function in plan.model_structure.program.functions.values():
            visit(plan, function.block, placement)
        print(
            json.dumps(
                {
                    "coreml_program": model_path.parent.name,
                    "planned_unit": unit,
                    "preferred_devices_by_operation": [
                        {"device": device, "operation": op, "count": count}
                        for (device, op), count in sorted(placement.items())
                    ],
                }
            ),
            flush=True,
        )


def work(args, variant, root, path, entry, video_path, tensor, save_baseline):
    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    status = []
    engine.status_callback = status.append
    engine.neural_engine_enabled = args.coreml != "off"
    inspected = time.perf_counter()
    info = adapter.inspect(str(path))
    inspect_seconds = time.perf_counter() - inspected
    width, height = SIZES[args.size] if args.shape is None else args.shape
    halo = args.halo if args.halo is not None else (entry.recommended_halo if entry else 32)
    tile = args.tile
    if variant == "tile_smaller":
        tile = max(1, tile // 2)
    elif variant == "tile_larger":
        tile += (tile + 1) // 2
    precision = "fp16" if variant == "fp16" else args.precision
    cancelled = threading.Event()
    times = StageTimes()
    try:
        with contextlib.ExitStack() as stack:
            fast_cnn_disabled = "0" if variant in {"fast_cnn", "app"} else "1"
            min_halo_disabled = "0" if variant in {"min_halo", "app"} else "1"
            env_overrides = {
                fast_cnn.DISABLE_ENV: fast_cnn_disabled,
                "LOCALSR_DISABLE_MIN_HALO": min_halo_disabled,
            }
            if args.device == "mps":
                env_overrides[DISABLE_ENV] = "0" if variant in {"metal_quant", "app"} else "1"
            if variant == "cuda_tile_queue":
                env_overrides[inference.GPU_QUEUE_CUDA_SWITCH] = "1"
            stack.enter_context(patch.dict(os.environ, env_overrides))
            if args.coreml in {"ane", "gpu", "gpu-fp32"}:
                from localsr.core import coreml_runtime

                unit = (
                    coreml_runtime.NEURAL_ENGINE
                    if args.coreml == "ane"
                    else coreml_runtime.CORE_ML_GPU
                )
                stack.enter_context(
                    patch.object(
                        coreml_runtime, "COREML_UNITS_OVERRIDE", {info.architecture: (unit,)}
                    )
                )
            if args.coreml == "gpu-fp32":
                import coremltools as ct

                convert = ct.convert

                def float32_program(*arguments, **options):
                    options["compute_precision"] = ct.precision.FLOAT32
                    return convert(*arguments, **options)

                stack.enter_context(patch.object(ct, "convert", float32_program))
            if variant.startswith("ort_"):
                configure_ort(stack, variant)
            with times.measure("load"):
                device, dtype = engine.load_model(
                    str(path), args.device, precision, info, safe_memory=args.safe_memory
                )
                synchronize(device)
                model = engine.active_model
                configure_variant(stack, variant, model, device)
            if args.mode == "video" and variant not in {"rgb_view", "app"}:
                stack.enter_context(
                    patch.object(
                        video_chain, "_native_scale_sdr_rgb", video_chain.uint8_chw_to_rgb_hwc
                    )
                )
            if args.stages:
                probe_stages(stack, times, engine, device)
            load_seconds = times.seconds["load"]
            cold_seconds = None
            for run in range(-args.warmup, args.runs):
                times.seconds.clear()
                times.calls.clear()
                if device.type == "cuda":
                    torch.cuda.reset_peak_memory_stats(device)
                baseline = root / "baseline.u8"
                compare = save_baseline and run >= 0 and (variant != "baseline" or run == 0)
                output = OutputCheck(baseline, variant, compare)
                if args.mode == "photo":
                    with times.measure("end_to_end"):
                        if args.photo_png:
                            manager = ImageManager()
                            with times.measure("photo_decode_and_normalize"):
                                photo = manager.load(str(root / "input.png"))
                        else:
                            photo = {"tensor": tensor}
                        writer = engine.process_image(
                            photo,
                            info,
                            str(path),
                            args.device,
                            precision,
                            tile,
                            halo,
                            cancelled,
                            lambda *_args: None,
                            safe_memory=args.safe_memory,
                            temporary_directory=str(root),
                        )
                        if args.photo_png:
                            png = root / "output.png"
                            try:
                                with times.measure("photo_encode"):
                                    manager.save(
                                        writer,
                                        str(png),
                                        "PNG",
                                        scale=info.scale,
                                        temporary_directory=str(root),
                                    )
                            except BaseException:
                                writer.cleanup()
                                raise
                            png.unlink()
                    with writer:
                        output.add(writer.get_array().transpose(1, 2, 0))
                else:
                    destination = root / "output.mkv"
                    config = video_pipeline.VideoJobConfig(
                        str(video_path),
                        str(path),
                        str(destination),
                        info,
                        args.device,
                        precision,
                        tile,
                        halo,
                        args.safe_memory,
                        container="mkv",
                        video_codec=args.codec,
                        temporary_directory=str(root),
                        keep_partial=False,
                    )
                    with times.measure("end_to_end"):
                        result = video_pipeline.run_video_job(config, engine, cancelled)
                    if result.frames_processed != args.frames:
                        raise RuntimeError(
                            f"Unexpected number of video frames: {result.frames_processed}"
                        )
                    times.seconds["inference"] = result.inference_seconds
                    for frame in video_io.decode_timed_frames(str(destination)):
                        output.add(frame.rgb)
                    destination.unlink()
                if cold_seconds is None:
                    cold_seconds = times.seconds["end_to_end"]
                digest = output.finish()
                if run < 0:
                    continue
                memory: dict[str, int] = {}
                if sys.platform != "win32":
                    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    if sys.platform != "darwin":
                        rss *= 1024
                    memory["process_high_water_rss_bytes"] = rss
                if device.type == "mps":
                    memory["mps_driver_bytes_after"] = torch.mps.driver_allocated_memory()
                elif device.type == "cuda":
                    memory["peak_gpu_allocated_bytes"] = torch.cuda.max_memory_allocated(device)
                    memory["peak_gpu_reserved_bytes"] = torch.cuda.max_memory_reserved(device)
                print(
                    json.dumps(
                        {
                            "variant": variant,
                            "model": args.model,
                            "architecture": info.architecture,
                            "weights": args.weights,
                            "device": str(device),
                            "precision": str(dtype),
                            "size": [width, height],
                            "tile": tile,
                            "halo": halo,
                            "run": run,
                            "seconds": {
                                **times.seconds,
                                "inspect_checkpoint": inspect_seconds,
                                "load": load_seconds,
                                "first_job": cold_seconds,
                            },
                            "calls": dict(times.calls),
                            "memory": memory,
                            "notes": engine.take_notes(),
                            "backend_status": list(dict.fromkeys(status)),
                            "coreml": args.coreml,
                            "torch_threads": torch.get_num_threads(),
                            **digest,
                        },
                        allow_nan=False,
                    ),
                    flush=True,
                )
    finally:
        engine.release_all()
    if args.coreml_plan:
        if args.coreml == "auto":
            coreml_plan(root, "CPU_AND_NE")
            coreml_plan(root, "CPU_AND_GPU")
        else:
            coreml_plan(root, "CPU_AND_NE" if args.coreml == "ane" else "CPU_AND_GPU")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=MODELS, default="pulse-s")
    parser.add_argument("--device", default="mps")
    parser.add_argument(
        "--coreml", choices=("off", "auto", "ane", "gpu", "gpu-fp32"), default="off"
    )
    parser.add_argument(
        "--coreml-plan", action="store_true", help="Report planned device placement."
    )
    parser.add_argument(
        "--photo-png", action="store_true", help="Include PNG file decode and encode."
    )
    parser.add_argument("--mode", choices=("photo", "video"), default="photo")
    parser.add_argument("--size", choices=SIZES, default="1mp")
    parser.add_argument("--shape", type=int, nargs=2, metavar=("WIDTH", "HEIGHT"))
    parser.add_argument("--weights", default="random", metavar="random|DIRECTORY")
    parser.add_argument("--variant", choices=(*VARIANTS, "all"), default="baseline")
    parser.add_argument("--precision", choices=("auto", "fp16", "fp32"), default="auto")
    parser.add_argument("--tile", type=int, default=256)
    parser.add_argument("--halo", type=int)
    parser.add_argument("--frames", type=int, default=3)
    parser.add_argument("--codec", default="vp9")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--threads", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--safe-memory", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--stages", action="store_true")
    args = parser.parse_args()
    if min(args.runs, args.frames, args.tile, args.threads) < 1 or args.warmup < 0:
        parser.error("Runs, frames, tile size and threads must be positive. Warmup may be zero.")
    if args.shape is not None and min(args.shape) < 1:
        parser.error("Width and height must be positive.")
    if args.coreml != "off" and args.device != "mps":
        parser.error("Core ML variants require the MPS reference device.")
    if args.coreml_plan and args.coreml == "off":
        parser.error("A compute plan requires a Core ML route.")
    if args.photo_png and args.mode != "photo":
        parser.error("PNG input and output apply only to photo mode.")
    available = {"baseline", "tile_smaller", "tile_larger", "min_halo"}
    if args.coreml == "off" and args.device.split(":")[0] in {"cpu", "mps", "cuda"}:
        available.update(("channels_last", "fast_cnn", "app"))
        if args.model.startswith("pulse"):
            available.add("pulse_shuffle")
        if args.model in {"dat2", "swinir"}:
            available.add("window_masks")
    if args.coreml == "off" and args.device.split(":")[0] in {"mps", "cuda"}:
        available.add("fp16")
    if args.device.startswith("cuda"):
        available.update(("compile", "cuda_graph"))
        if not args.safe_memory:
            available.add("cuda_tile_queue")
    if args.device.startswith("directml:"):
        from localsr.core.onnx_runtime import directml_available

        if not directml_available():
            parser.error("ONNX Runtime DirectML is unavailable.")
        available.update(("ort_basic", "ort_extended", "ort_binding"))
    if args.device == "mps":
        available.update(("metal_quant", "app"))
    if args.mode == "video":
        available.update(("no_prefetch", "rgb_view", "app"))
    variants = (
        [variant for variant in VARIANTS if variant in available]
        if args.variant == "all"
        else (["baseline", args.variant] if args.variant != "baseline" else ["baseline"])
    )
    if not set(variants) <= available:
        parser.error("This variant does not apply to the requested path.")
    print(
        f"localsr={localsr.__file__} torch={torch.__version__} av={av.__version__}", file=sys.stderr
    )
    torch.set_num_threads(args.threads)
    if args.stages:
        torch.set_warn_always(True)
    entry = next((item for item in MODEL_CATALOG if item.model_id == MODELS[args.model]), None)
    with tempfile.TemporaryDirectory(prefix="localsr-bench-cnn-") as directory:
        root = Path(directory)
        os.environ["LOCALSR_COREML_CACHE"] = str(root / "coreml")
        os.environ["LOCALSR_ONNX_GATE_CACHE"] = str(root / "onnx-gate")
        os.environ["LOCALSR_WORK_DIR"] = str(root)
        path = checkpoint(args, root, entry)
        width, height = SIZES[args.size] if args.shape is None else args.shape
        video_path = root / "input.mkv"
        tensor = None
        if args.mode == "video":
            make_clip(video_path, width, height, args.frames)
        else:
            rgb = np.random.default_rng(148).integers(0, 256, (height, width, 3), dtype=np.uint8)
            if args.photo_png:
                Image.fromarray(rgb).save(root / "input.png")
            else:
                tensor = video_chain.rgb_to_tensor(rgb)
        for variant in variants:
            work(args, variant, root, path, entry, video_path, tensor, len(variants) > 1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
