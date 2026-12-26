"""CUDA EP, TensorRT EP and system FFmpeg trials, using installed runtimes."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event

import numpy as np
import torch

from .engines import Unavailable, image_tensor
from .weights import files_for


def _tensorrt_provider_options(
    provider_options: dict[str, str],
    engine_cache: Path,
    *,
    fp16: bool,
) -> dict[str, str]:
    """Build ORT TensorRT EP options using the 'True'/'False' strings ORT 1.32 requires."""
    return provider_options | {
        "trt_engine_cache_enable": "True",
        "trt_engine_cache_path": str(engine_cache),
        "trt_timing_cache_enable": "True",
        "trt_timing_cache_path": str(engine_cache),
        "trt_fp16_enable": "True" if fp16 else "False",
    }


def onnx(case, options, bundle, device, image, temp, cache):
    from localsr.core.model_adapter import ModelAdapter
    from localsr.core.onnx_runtime import _RawImage

    path = str(bundle / files_for(case.engine, case.model)[0].filename)
    adapter = ModelAdapter()
    info = adapter.inspect(path)
    route = options.get("provider", "torch")
    cpu_tensor = image_tensor(image).unsqueeze(0).contiguous()
    if route == "torch":
        if info.architecture == "SPAN":
            model, _ = adapter.load(path, torch.device("cpu"), torch.float32)
            # Compare the exact fused FP32 inference weights exported to ORT,
            # avoiding CUDA's per-forward Conv3XC reparameterization.
            model = _RawImage(model).to(device).eval()
        else:
            model, _ = adapter.load(path, device, torch.float32)

        def run(clock):
            clock.mark("torch_cuda")
            return model(cpu_tensor.to(device)).float().clamp(0, 1).cpu().numpy()

        run.applied = lambda: {"provider_applied": route}
        return run

    try:
        import onnxruntime as ort
    except ImportError as error:
        raise Unavailable("ONNX Runtime is absent") from error
    ort.disable_telemetry_events()
    is_trt = route.startswith("trt")
    primary = "TensorrtExecutionProvider" if is_trt else "CUDAExecutionProvider"
    available = ort.get_available_providers()
    if primary not in available or "CUDAExecutionProvider" not in available:
        raise Unavailable(
            f"{primary} needs compatible installed GPU libraries. Available: {available}"
        )
    try:
        import onnx as onnx_checker
    except ImportError as error:
        raise Unavailable("The existing ONNX exporter package is absent") from error
    except AttributeError as error:
        if "float4_e2m1fn" in str(error) or "ml_dtypes" in str(error):
            raise Unavailable(
                f"ONNX could not import the required ml-dtypes types ({error}); "
                "use scripts/cuda_kit/requirements-ort.txt for the pinned notebook stack."
            ) from error
        raise

    model, _ = adapter.load(path, torch.device("cpu"), torch.float32)
    graph = temp / "model.onnx"
    with torch.inference_mode(False), torch.no_grad():
        torch.onnx.export(
            _RawImage(model),
            (cpu_tensor.detach().clone(),),
            str(graph),
            input_names=["image"],
            output_names=["restored"],
            opset_version=20,
            dynamo=False,
            external_data=False,
        )
    onnx_checker.checker.check_model(str(graph))
    stream = torch.cuda.current_stream(device)
    provider_options = {"device_id": str(device.index or 0)}
    if info.architecture == "SPAN":
        provider_options["use_tf32"] = "0"
    bound = route != "cuda"
    if bound:
        provider_options["user_compute_stream"] = str(stream.cuda_stream)
    providers = [("CUDAExecutionProvider", provider_options), "CPUExecutionProvider"]
    if is_trt:
        signature = hashlib.sha256(graph.read_bytes())
        properties = torch.cuda.get_device_properties(device)
        versions = []
        for distribution in ("tensorrt", "tensorrt-cu12", "tensorrt-cu13"):
            try:
                versions.append(importlib.metadata.version(distribution))
            except importlib.metadata.PackageNotFoundError:
                continue
        signature.update(
            f"{route}:{ort.__version__}:{torch.version.cuda}:{properties}:{versions}".encode()
        )
        engine_cache = cache / "tensorrt" / signature.hexdigest()
        engine_cache.mkdir(parents=True, exist_ok=True)
        providers.insert(
            0,
            (
                primary,
                _tensorrt_provider_options(
                    provider_options,
                    engine_cache,
                    fp16=route == "trt-fp16",
                ),
            ),
        )
    config = ort.SessionOptions()
    config.enable_profiling = True
    config.profile_file_prefix = str(temp / "ort")
    session = ort.InferenceSession(str(graph), sess_options=config, providers=providers)
    session.disable_fallback()
    if session.get_providers()[0] != primary:
        hint = ""
        if is_trt:
            trt_vers = []
            for dist in ("tensorrt", "tensorrt-cu13", "tensorrt-cu12"):
                try:
                    trt_vers.append(importlib.metadata.version(dist))
                except importlib.metadata.PackageNotFoundError:
                    continue
            if any(ver.startswith("11.") for ver in trt_vers):
                hint = (
                    f" (TensorRT {trt_vers} ships libnvinfer.so.11, but ONNX Runtime "
                    f"{ort.__version__} requires libnvinfer.so.10; pin tensorrt-cu13<11)"
                )
        raise Unavailable(
            f"ONNX Runtime selected {session.get_providers()} instead of {primary}{hint}"
        )

    if bound:
        image_device = torch.empty_like(cpu_tensor, device=device)
        height, width = cpu_tensor.shape[-2:]
        result_device = torch.empty(
            (1, info.out_channels, height * info.scale, width * info.scale),
            device=device,
            dtype=torch.float32,
        )
        binding = session.io_binding()
        for name, tensor, bind in (
            ("image", image_device, binding.bind_input),
            ("restored", result_device, binding.bind_output),
        ):
            bind(
                name, "cuda", device.index or 0, np.float32, tuple(tensor.shape), tensor.data_ptr()
            )

    def run(clock):
        clock.mark("ort_input")
        if not bound:
            return session.run(None, {"image": cpu_tensor.numpy()})[0].clip(0, 1)
        image_device.copy_(cpu_tensor)
        clock.mark("ort_execution")
        session.run_with_iobinding(binding)
        clock.mark("ort_output")
        return result_device.clamp(0, 1).cpu().numpy()

    # ORT can silently partition everything onto another provider. Verify a
    # warm-up actually ran model nodes on the provider before recording results.
    from .engines import StageClock

    run(StageClock())
    ort_profile = Path(session.end_profiling())
    events = json.loads(ort_profile.read_text(encoding="utf-8"))
    if not any(event.get("args", {}).get("provider") == primary for event in events):
        raise Unavailable(f"ONNX Runtime assigned no executing model nodes to {primary}")
    run.applied = lambda: {"provider_applied": route}
    return run


def _ffmpeg(executable, args, *, input_data=None):
    return subprocess.run(
        [executable, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args],
        input=input_data,
        capture_output=True,
        check=True,
    ).stdout


def video(case, options, bundle, device, frames, temp):
    from localsr.core.inference import GPU_QUEUE_CUDA_SWITCH, InferenceEngine
    from localsr.core.model_adapter import ModelAdapter
    from localsr.core.video_io import decode_timed_frames

    executable = shutil.which("ffmpeg")
    if not executable:
        raise Unavailable("FFmpeg was absent from PATH")
    index = str(device.index or 0)
    width, height, count = case.shape
    source, destination = temp / "source.mp4", temp / "output.mp4"
    _ffmpeg(
        executable,
        [
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{width}x{height}",
            "-r",
            "24",
            "-i",
            "pipe:0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(source),
        ],
        input_data=b"".join(frame.tobytes() for frame in frames),
    )

    source_codec = options.get("codec", "software")
    use_torchcodec = source_codec == "torchcodec"
    use_pynv = source_codec == "pynvvideocodec"
    nvdec, nvenc = "nvdec" in source_codec, "nvenc" in source_codec
    if use_torchcodec:
        try:
            from torchcodec.decoders import VideoDecoder  # type: ignore[import-not-found]
        except ImportError as error:
            raise Unavailable("torchcodec is not installed") from error
    if use_pynv:
        try:
            import PyNvVideoCodec as nvc  # type: ignore[import-not-found]
        except ImportError as error:
            raise Unavailable("PyNvVideoCodec is not installed") from error
    if nvdec:
        hwaccels = _ffmpeg(executable, ["-hwaccels"]).decode()
        if not re.search(r"^cuda$", hwaccels, re.MULTILINE):
            raise Unavailable("FFmpeg does not list CUDA hardware acceleration")
    encoder = ["-c:v", "h264_nvenc", "-gpu", index, "-preset", "p4", "-cq", "18", "-b:v", "0"]
    if not nvenc:
        encoder = ["-c:v", "libx264", "-preset", "medium", "-crf", "18"]
    elif "h264_nvenc" not in _ffmpeg(executable, ["-encoders"]).decode():
        raise Unavailable("FFmpeg does not list h264_nvenc")
    path = str(bundle / files_for(case.engine, case.model)[0].filename)
    model = model_catalog_entry(case.model)
    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    info = adapter.inspect(path)
    safe = not options.get("queue_tiles")
    if not safe:
        os.environ[GPU_QUEUE_CUDA_SWITCH] = "1"
    engine.load_model(path, str(device), "auto", info, safe_memory=safe)
    cancel = Event()
    factor = info.scale

    def restore(frame):
        return engine.process_frame(
            image_tensor(frame),
            info,
            options.get("tile", 128),
            model.recommended_halo,
            cancel,
            lambda *_: None,
            safe_memory=safe,
        ).transpose(1, 2, 0)

    def encode_args():
        return [
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{width * factor}x{height * factor}",
            "-r",
            "24",
            "-i",
            "pipe:0",
            *encoder,
            "-pix_fmt",
            "yuv420p",
            str(destination),
        ]

    def read_source():
        if use_torchcodec:
            decoder = VideoDecoder(str(source), device=str(device))
            for idx in range(len(decoder)):
                frame_chw = decoder[idx]
                yield frame_chw.permute(1, 2, 0).contiguous().cpu().numpy()
            return
        if use_pynv:
            decoder = nvc.SimpleDecoder(
                str(source),
                gpu_id=device.index or 0,
                output_color_type=nvc.OutputColorType.RGB,
            )
            for idx in range(len(decoder)):
                frame_gpu = torch.from_dlpack(decoder[idx])
                yield frame_gpu.contiguous().cpu().numpy()
            return
        if not nvdec:
            with closing(decode_timed_frames(str(source))) as decoded:
                yield from (frame.rgb for frame in decoded)
            return
        command = [
            executable,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-hwaccel",
            "cuda",
            "-hwaccel_device",
            index,
            "-i",
            str(source),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        with (
            (temp / "decode-error.log").open("w+b") as errors,
            subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=errors,
            ) as proc,
        ):
            try:
                while data := proc.stdout.read(width * height * 3):
                    yield np.frombuffer(data, np.uint8).reshape(height, width, 3).copy()
                if proc.wait():
                    errors.seek(0)
                    raise Unavailable(errors.read().decode(errors="replace").strip())
            finally:
                if proc.poll() is None:
                    proc.kill()

    def pipeline(clock):
        command = [
            executable,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            *encode_args(),
        ]
        with (
            (temp / "encode-error.log").open("w+b") as errors,
            subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors) as proc,
            closing(read_source()) as decoded,
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="cuda-kit-decode") as pool,
        ):
            try:
                pending = pool.submit(next, decoded, None)
                for _ in range(count):
                    clock.mark("decode_wait")
                    frame = pending.result()
                    if frame is None:
                        raise ValueError("FFmpeg ended before the benchmark clip was decoded")
                    pending = pool.submit(next, decoded, None)
                    clock.mark("frame_upscale")
                    restored = restore(frame)
                    clock.mark("encode_submit")
                    proc.stdin.write(restored.tobytes())
                if pending.result() is not None:
                    raise ValueError("Decoded more frames than the benchmark clip contains")
                clock.mark("encode_drain")
                proc.stdin.close()
                if proc.wait():
                    errors.seek(0)
                    raise Unavailable(errors.read().decode(errors="replace").strip())
            finally:
                if proc.poll() is None:
                    proc.kill()

    def run(clock):
        try:
            if options.get("pipeline"):
                pipeline(clock)
            else:
                clock.mark("decode")
                decoded = list(read_source())
                if len(decoded) != count:
                    raise RuntimeError(f"Expected {count} decoded frames, got {len(decoded)}")
                clock.mark("frame_upscale")
                restored = [restore(frame) for frame in decoded]
                clock.mark("encode")
                _ffmpeg(
                    executable, encode_args(), input_data=b"".join(f.tobytes() for f in restored)
                )
        except subprocess.CalledProcessError as error:
            raise Unavailable(error.stderr.decode(errors="replace").strip()) from error
        return lambda: [frame.rgb for frame in decode_timed_frames(str(destination))]

    run.applied = lambda: {
        "codec_applied": source_codec,
        "tile_applied": options.get("tile", 128),
        "queue_tiles_applied": bool(options.get("queue_tiles")),
        "pipeline_applied": bool(options.get("pipeline")),
    }
    return run


def model_catalog_entry(model_id):
    from localsr.core.model_catalog import all_catalog_models

    return next(item for item in all_catalog_models() if item.model_id == model_id)
