from __future__ import annotations

import base64
import contextlib
import gc
import importlib
import importlib.util
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Set MPS memory limits before torch is imported
os.environ.setdefault("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "0.62")
os.environ.setdefault("PYTORCH_MPS_LOW_WATERMARK_RATIO", "0.52")

from localsr import __version__
from localsr.core.disk_space import failure_fields, require_video_room
from localsr.core.edit_memory import CPU_FALLBACK_FEATURE, EDIT_USER_LORAS_FEATURE
from localsr.core.edition import (
    LEGACY_APPLE_SILICON_MACOS_REASON,
    is_legacy_apple_silicon_macos,
    missing_features,
)
from localsr.core.eta import RemainingTime
from localsr.core.image_formats import FITS_FEATURE, is_video_input
from localsr.core.model_catalog import (
    AUDIO_CATALOG_BY_ID,
    CATALOG_BY_FILENAME,
    CATALOG_BY_ID,
    DEFAULT_AUDIO_MODEL_ID,
    DEFAULT_INTERPOLATION_MODEL_ID,
    INTERPOLATION_CATALOG_BY_ID,
    LIVE_ENGINE_KIND,
    PHOTO_CATALOG_BY_ID,
    VIDEO_CATALOG_BY_ID,
    VIDEO_MODEL_CATALOG,
    ModelAvailability,
    ModelStore,
    coming_soon_error_message,
    coming_soon_model,
    resolve_standin_checkpoint,
)
from localsr.core.output_writer import cleanup_stale_work_files, default_work_directory
from localsr.core.pipeline import resolve_image_pipeline
from localsr.core.preparation import (
    PreparationTimeout,
    abandoned_work_running,
    bounded_preparation,
)
from localsr.core.rocm_env import (
    MIOPEN_GEMM_ENV,
    configure_rocm_env,
    model_allows_gfx906_gemm,
    target_device_is_gfx906,
)
from localsr.core.speed_modes import BALANCED, speed_mode_of
from localsr.core.speed_modes import FEATURE as SPEED_MODES_FEATURE
from localsr.core.target_size import FEATURE as TARGET_SIZE_FEATURE
from localsr.core.triton_runtime import configure_triton_cache
from localsr.protocol.messages import (
    MIN_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
    BenchmarkCancelled,
    BenchmarkCompleted,
    BenchmarkFailed,
    BenchmarkModelSpeed,
    BenchmarkPreview,
    BenchmarkProgress,
    BenchmarkStageCompleted,
    BenchmarkStageProgress,
    BenchmarkStageStarted,
    BenchmarkStarted,
    BenchmarkTile,
    CapabilitiesInfo,
    DiagnosisFailed,
    DustFindFailed,
    EditMemoryPreview,
    EngineInfo,
    EngineStatus,
    FindStampsFailed,
    JobCancelled,
    JobCompleted,
    JobFailed,
    JobStarted,
    LivePreviewFrame,
    LivePreviewWarning,
    LogMessage,
    MediaInfo,
    MediaProbeFailed,
    MediaProbeProgress,
    ModelPrepareProgress,
    ModelSpeeds,
    PatchCancelled,
    PatchFailed,
    PhotoPlan,
    PlanPreviewInfo,
    ProtocolError,
    RegionFailed,
    ScanCheckInfo,
    SequenceProxyFailed,
    SpeedProbeDone,
    SpeedProbeItem,
    TextDetectFailed,
    TileUpdate,
    VideoFrameCompleted,
    VideoFrameStarted,
    VideoJobCompleted,
    VideoStageProgress,
    VideoTileProgress,
    WarningMessage,
    WorkerReady,
    timing_now_ns,
)
from localsr.worker.prepare import LIGHT_REQUESTS, RESERVE_BYTES, ModelPreparer, request_key
from localsr.worker.request_validation import (
    InvalidRequest,
    usable_job_id,
    validate_benchmark_request,
    validate_diagnose_request,
    validate_dust_find_request,
    validate_edit_job,
    validate_find_stamps_request,
    validate_image_job,
    validate_model_speeds_request,
    validate_patch_request,
    validate_photo_plan_request,
    validate_prepare_request,
    validate_probe,
    validate_region_request,
    validate_scan_check_request,
    validate_sequence_proxy_request,
    validate_speed_probe_request,
    validate_text_detect_request,
    validate_video_job,
)
from localsr.worker.result_preview import ResultPreviewService


def _flush_cuda_cache_if_loaded() -> None:
    """Release reserved-but-unused CUDA/ROCm allocator blocks between jobs in one worker."""
    torch = sys.modules.get("torch")
    if torch is None:
        return
    try:
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except RuntimeError:
        pass


# Internal marker set on isolated child workers spawned when a gfx906 worker switches
# between GEMM-allowlisted and GEMM-disabled models (MIOpen caches MIOPEN_DEBUG_CONV_GEMM
# per process). Explicit user settings before startup always take precedence.
_GFX906_GEMM_ISOLATED_ENV = "LOCALSR_ROCM_GEMM_ISOLATED"
_USER_SET_MIOPEN_GEMM = MIOPEN_GEMM_ENV in os.environ and not os.environ.get(
    _GFX906_GEMM_ISOLATED_ENV
)
_GFX906_MODEL_REQUESTS = frozenset(
    {
        "job_request",
        "image_batch_request",
        "video_job_request",
        "edit_job_request",
        "patch_request",
        "prepare_request",
        "benchmark_request",
        "speed_probe_request",
    }
)
_GFX906_STEP_MODEL_HINTS: dict[str, str] = {
    "remove_background": "birefnet",
    "faces": "localsr_faces_x1",
    "colour": "ddcolor",
    "lowlight": "cidnet",
    "dereflect": "dereflect",
    "repair": "repair",
    "remove": "remove",
    "text": "text",
}
_ISOLATED_TERMINAL_TYPES = frozenset(
    {
        "job_completed",
        "video_job_completed",
        "job_cancelled",
        "job_failed",
        "patch_completed",
        "patch_cancelled",
        "patch_failed",
        "benchmark_completed",
        "benchmark_cancelled",
        "benchmark_failed",
        "speed_probe_done",
    }
)

# Configure ROCm AOTriton/MIOpen defaults and persistent Linux Triton/Inductor caches
# before torch or MIOpen load. On gfx906, MIOPEN_DEBUG_CONV_GEMM is decided per model
# when the first GPU request arrives so allowlisted models (FlashVSR, SeedVR2)
# keep GEMM enabled without paying the 6-8.5x slowdown.
configure_rocm_env(set_miopen_gemm=False)
configure_triton_cache()

if TYPE_CHECKING:
    import numpy as np

    from localsr.core.live_preview import PreviewPacket

# Loaded on first use so worker startup avoids importing numpy/PIL/torch/spandrel/av.
# Kept at module scope so tests can monkeypatch them directly.
LatestPreviewEncoder: Any = None
run_video_job: Any = None
with_current_memory: Any = None


def _probe_error_message(error: Exception, media_path: str) -> str:
    """Plain probe failure sentence using only the file name, never a full path."""
    name = Path(media_path).name or media_path
    is_av = type(error).__module__.startswith("av")
    if isinstance(error, FileNotFoundError) or (
        is_av and media_path and not Path(media_path).exists()
    ):
        return f"{name} could not be found."
    if isinstance(error, PermissionError):
        return f"LocalSR does not have permission to read {name}."
    if is_av:
        return f"{name} is damaged or is not a video format LocalSR can read."
    message = str(error)
    if media_path:
        for variant in {media_path, str(Path(media_path))}:
            if variant and variant != name:
                message = message.replace(variant, name)
    return message


def detach_request_stream():
    """Return a private stream for host requests and leave NUL as the process's stdin.

    On Windows a synchronous read pending on the stdin pipe blocks every other use of the
    same pipe until a request arrives: a child that inherits it, and GetFileType or isatty
    on it from any thread (CPython #78961). Libraries imported on first use do both, so
    nothing but the reader may hold the pipe.
    """
    if sys.platform != "win32" or sys.stdin is None:
        return sys.stdin
    import ctypes
    import msvcrt

    private = os.dup(sys.stdin.fileno())
    with open(os.devnull, "rb") as null:
        os.dup2(null.fileno(), 0)
    std_input_handle = -10
    if not ctypes.windll.kernel32.SetStdHandle(std_input_handle, msvcrt.get_osfhandle(0)):
        raise ctypes.WinError()
    return open(private, encoding="utf-8", errors="replace")


def _latest_preview_encoder():
    global LatestPreviewEncoder
    if LatestPreviewEncoder is None:
        from localsr.core.live_preview import LatestPreviewEncoder as encoder_cls

        LatestPreviewEncoder = encoder_cls
    return LatestPreviewEncoder


def _run_video_job_fn():
    global run_video_job
    if run_video_job is None:
        from localsr.core.video_pipeline import run_video_job as runner

        run_video_job = runner
    return run_video_job


def _memory_snapshot(device: str) -> dict:
    from localsr.core.hardware import get_memory_snapshot

    return get_memory_snapshot(device)


def _with_current_memory_fn():
    global with_current_memory
    if with_current_memory is None:
        from localsr.core.hardware import with_current_memory as fn

        with_current_memory = fn
    return with_current_memory


# Prevent interleaved JSON Lines from concurrent worker threads.
print_lock = threading.Lock()


def send_message(msg):
    with print_lock:
        sys.stdout.write(msg.to_json() + "\n")
        sys.stdout.flush()


def _encode_chw_jpeg(image, max_dimension: int, quality: int = 78, alpha=None) -> str:
    """A bounded preview as Base64: a JPEG, or a PNG when ``alpha`` (height x width, 8-bit)
    has a transparent pixel, so the viewer can show it."""
    import numpy as np
    from PIL import Image

    from localsr.core.live_preview import encode_picture

    if hasattr(image, "detach"):
        array = image.detach().to("cpu").clamp(0, 1).mul(255).byte().numpy()
    else:
        array = image
    if array.ndim != 3:
        raise ValueError("Preview data must use channel-height-width layout.")
    if array.shape[0] == 1:
        array = array.repeat(3, axis=0)
    if array.shape[0] < 3:
        raise ValueError("Preview data must contain at least one or three channels.")
    rgb = array[:3].transpose(1, 2, 0)
    preview = Image.fromarray(rgb)
    if alpha is not None:
        preview.putalpha(Image.fromarray(np.ascontiguousarray(alpha, dtype=np.uint8)))
    maximum = max(64, min(2048, int(max_dimension)))
    preview.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
    return encode_picture(preview, quality)


def _video_engines() -> list[str]:
    from localsr.core.video_engines import (
        flashvsr_runtime_issue,
        kandinsky_vsr_runtime_issue,
        live_runtime_issue,
        seedvr2_runtime_issue,
    )

    engines = ["spandrel_image"]
    if seedvr2_runtime_issue() is None:
        engines.append("seedvr2")
    if flashvsr_runtime_issue() is None:
        engines.append("flashvsr")
    if kandinsky_vsr_runtime_issue() is None:
        engines.append("kandinsky_vsr")
    if live_runtime_issue() is None:
        engines.append(LIVE_ENGINE_KIND)
    return engines


# The longest a scan check may take, well inside the host's 90 s wait (scan_check.rs).
SCAN_CHECK_SECONDS = 60.0
# The video step that runs on the finished frames, after the main model (core/sdr_to_hdr.py).
SDR_TO_HDR_STEP = "sdr_to_hdr"
# The most photos one batch request carries; the desktop sends at most this many.
MAX_BATCH_PHOTOS = 64
# Reading a model bundle (several GB for SeedVR2) is local disk work that cannot be
# interrupted; the limits only catch a drive that stopped answering.
BUNDLE_CHECK_SECONDS = 600.0
BUNDLE_LOAD_SECONDS = 900.0


def _engine_features(video_engines: list[str] | None = None) -> list[str]:
    from localsr.core.steps import (
        DEV_STEP_FEATURES,
        LIMITS,
        REQUIRED_STEP_FEATURES,
        STEP_AREAS_FEATURE,
        dev_steps_enabled,
    )

    features = [
        "image",
        LIMITS.multi_fix_feature,
        LIMITS.stage_params_feature,
        "checkpoint_sha256_consent",
        "image_batch_v1",
        "image_batch_pipelined",
        "video_frame",
        "hardware_video_decode_labs",
        "camera_raw",
        "cancellation",
        "progressive_preview",
        "benchmark_v1",
        "image_16bit",
        # output_format "dng": a Linear DNG in the camera colours of a RAW photo (16-bit).
        "image_dng",
        # FITS 2D/3D astro photos: read, display auto-stretch, and 32-bit float FITS output.
        FITS_FEATURE,
        "edit_placement",
        "edit_memory_preview",
        "edit_expert",
        # `speed` and `lightning_lora_path` on an edit_job_request.
        "edit_lightning",
        # `mask_path` on an edit_job_request: edit a window around the mask and keep the rest as is.
        "edit_mask",
        # `reference_paths` on an edit_job_request: extra reference images passed as -r after the photo.
        "edit_references",
        # `expand` and `expand_lora_path` on an edit_job_request (Labs): make a photo larger and
        # fill the new area. Listed always; the host offers it only when the user turned it on.
        "edit_expand",
        # `user_loras` on an edit_job_request: user-selected .safetensors LoRA adapters.
        EDIT_USER_LORAS_FEATURE,
        # An edit_job_request on device "cpu" runs a catalog `cpu_fallback` bundle (FLUX.2 klein
        # 4B) on the CPU backend: the editor of a computer with no GPU that can edit.
        CPU_FALLBACK_FEATURE,
        "precision_auto",
        "automatic_device",
        # stage_picture_max_dimension on a photo job and the stage_result message.
        "stage_results",
        # `strength` on the blur, JPEG and noise fixes: a mix of the fix with its input.
        "fix_strength",
        # A `mask_path` on every step that takes one: the area of the photo it works on.
        STEP_AREAS_FEATURE,
        # `target_size` (exact pixels or a print size) and `output_ppi` on a photo job.
        TARGET_SIZE_FEATURE,
        # `speed_mode` (Faster or Finest) on a photo or video job (core/speed_modes.py).
        SPEED_MODES_FEATURE,
    ]
    if sys.platform != "darwin":
        features.append("hardware_video_encode_labs")
    for feature in REQUIRED_STEP_FEATURES + (DEV_STEP_FEATURES if dev_steps_enabled() else ()):
        if feature not in features:
            features.append(feature)
    # Reflections runs WindowSeat in the engine's own editing runtime, built with LocalSR's patch.
    from localsr.core.dereflect import FEATURE, feature_available

    if feature_available():
        features.append(FEATURE)
    # A repair stage may name the catalog's inpainting model (MI-GAN) for its wide marks.
    from localsr.core.repair import has_onnxruntime

    if has_onnxruntime():
        features.append("image_repair_model")
        # Remove objects' GAN fill uses the same model.
        from localsr.core.remove_objects import GAN_FEATURE

        features.append(GAN_FEATURE)
        features.append("text_detect")
        features.append("remove_find")
    else:
        # Text recovery finds its lines, and RAW denoise runs TreeNet, with ONNX models on the CPU.
        features = [
            feature for feature in features if feature not in ("image_text", "image_raw_denoise")
        ]
    from localsr.core.remove_generative import feature_available as generative_fill_available
    from localsr.core.remove_objects import GENERATIVE_FEATURE

    if generative_fill_available():
        features.append(GENERATIVE_FEATURE)
    features.append("compare_regions")
    # prepare_request: load the next photo job's model while the engine is idle.
    features.append("model_prepare")
    # Post-download one-time MLX/Core ML preparation (install_prepare) and extended
    # prepare-on-select for generative photo and video engines.
    features.append("model_install_prepare")
    features.append("model_prepare_extended")
    # A photo job sends result_picture_ready before its job_completed, and a preview_request
    # with its job_id answers with the finished picture (worker/image_job.py).
    features.append("result_picture_ready")
    # Suggestions' photo check, when the engine carries the module that reads a photo.
    from localsr.worker.diagnosis import FEATURE as DIAGNOSIS_FEATURE
    from localsr.worker.diagnosis import feature_available as diagnosis_available

    if diagnosis_available():
        features.append(DIAGNOSIS_FEATURE)
    features.append("preview_regions")
    features.append("patch_preview")
    features.append("patch_remove")
    features.append("patch_external_ffmpeg")
    features.append("model_speeds")
    features.append("photo_plan_preview")
    # `speed_probe_request`: times installed models, downloads nothing.
    features.append("speed_probe_v1")
    # `benchmark_request` with workload "v4": the frozen score on synthetic weights (nothing
    # downloaded) and, with `estimate_all`, the unscored architecture sweep.
    features.append("benchmark_v4")
    features.append("image_winkynet")
    features.append("dust_find")
    features.append("video_slow_motion")
    # 10-bit SDR export, and image sequences written or read by a video job.
    from localsr.core.media_features import (
        AV1_FILM_GRAIN_FEATURE,
        HIGH_DEPTH_SDR_FEATURE,
        SEQUENCE_INPUT_FEATURE,
        SEQUENCE_OUTPUT_FEATURE,
    )

    features.extend(
        [
            HIGH_DEPTH_SDR_FEATURE,
            AV1_FILM_GRAIN_FEATURE,
            SEQUENCE_OUTPUT_FEATURE,
            SEQUENCE_INPUT_FEATURE,
            "sequence_proxy",
        ]
    )
    # Film and detect on the Deinterlace step, and scan_check_request: FFmpeg's fieldmatch,
    # decimate and idet, in media runtimes built since 0.7.0.
    from localsr.core.media_features import inverse_telecine_available

    if inverse_telecine_available():
        features.append("video_inverse_telecine")
    from localsr.core.kandinsky_sr import FEATURE as KANDINSKY_FEATURE
    from localsr.core.kandinsky_sr import FLASH_FEATURE as KANDINSKY_FLASH_FEATURE
    from localsr.core.kandinsky_sr import runtime_issue as kandinsky_issue

    if kandinsky_issue() is None:
        # Flash (Labs) runs on the same runtime; the host hides it while its Labs switch is off.
        features.extend([KANDINSKY_FEATURE, KANDINSKY_FLASH_FEATURE])
    import localsr.core.steppe_sr as steppe_sr
    import localsr.core.vosr_sr as vosr_sr

    if vosr_sr.runtime_issue() is None:
        features.append(vosr_sr.FEATURE)
    if steppe_sr.runtime_issue() is None:
        features.append(steppe_sr.FEATURE)
    engines = _video_engines() if video_engines is None else video_engines
    if "seedvr2" in engines:
        features.append("video_seedvr2")
        # Recover: SeedVR2 on a single photo (core/seedvr2_photo.FEATURE). The host shows it
        # only while its switch in Settings > Labs is on. Named here, not imported: the
        # handshake loads no numpy.
        features.append("image_seedvr2_recover")
    if "flashvsr" in engines:
        features.append("video_flashvsr")
    if "kandinsky_vsr" in engines:
        features.append("video_kandinsky_vsr")
    if _reads_tflite():
        features.extend(["face_detection", "face_aware"])
    missing = missing_features()
    if missing:
        features = [feature for feature in features if feature not in missing]
    return features


# The OpenCV distributions whose version says whether OpenCV reads TFLite networks.
OPENCV_DISTRIBUTIONS = (
    "opencv-python-headless",
    "opencv-python",
    "opencv-contrib-python-headless",
    "opencv-contrib-python",
)


def _reads_tflite() -> bool:
    """Whether OpenCV reads the face detector's networks, TFLite files (4.9 and later):
    from the installed distribution's version, without loading OpenCV (0.2 s), which the
    frozen engine carries the metadata of (packaging/tauri_worker.spec). An OpenCV installed
    another way is loaded and asked."""
    if importlib.util.find_spec("cv2") is None:
        return False
    from importlib.metadata import PackageNotFoundError, version

    for name in OPENCV_DISTRIBUTIONS:
        try:
            numbers = [int(part) for part in version(name).split(".")[:2]]
        except (PackageNotFoundError, ValueError):
            continue
        return tuple(numbers) >= (4, 9)
    try:
        cv2 = importlib.import_module("cv2")
    except (ImportError, OSError):
        return False
    return hasattr(getattr(cv2, "dnn", None), "readNetFromTFLite")


def _handshake_lists() -> tuple[list[str], list[str]]:
    """The features and video engines the engine_info lists."""
    engines = _video_engines()
    return _engine_features(engines), engines


def _converts_to_hdr(raw_stages) -> bool:
    """Whether a video request's stages hold SDR to HDR, named by ``step`` or by ``kind``."""
    from localsr.core.steps import STEPS, resolve_step

    if not isinstance(raw_stages, list):
        return False
    for stage in raw_stages:
        if not isinstance(stage, dict):
            continue
        try:
            step = resolve_step(
                str(stage.get("kind") or ""),
                fix=stage.get("fix"),
                step_id=stage.get("step"),
                steps=STEPS,
            )
        except ValueError:
            continue
        if step.id == SDR_TO_HDR_STEP:
            return True
    return False


def _is_temporal_video_oom(error: BaseException) -> bool:
    from localsr.core.memory_errors import is_device_out_of_memory

    return "out of memory" in str(error).lower() or is_device_out_of_memory(error)


DEVICE_LOST_EXIT_CODE = 75


def _accepts(data: object, validate) -> bool:
    """Check a job request before anything is stored or loaded for it.

    A refusal ends the job with job_failed when the request carries a text job id; one that
    does not leaves nothing to address, so it is logged.
    """
    try:
        validate(data)
    except InvalidRequest as error:
        job_id = usable_job_id(data)
        if job_id:
            send_message(JobFailed(job_id=job_id, error_message=str(error)))
        else:
            send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
        return False
    return True


def _release_engine_under_pressure(engine) -> None:
    """Release loaded models and prepared backend caches when memory is needed elsewhere."""
    if engine is None:
        return
    release_pressure = getattr(engine, "release_under_memory_pressure", None)
    if callable(release_pressure):
        release_pressure()
        return
    release = getattr(engine, "release_model", None)
    if callable(release):
        release()


def _release_recover_cache(engine) -> None:
    """Release any cached SeedVR2 Recover runner held in ``engine``."""
    if engine is None:
        return
    release_recover = getattr(engine, "release_recover_cache", None)
    if callable(release_recover):
        release_recover()


# Models stay loaded between jobs so the next one starts at once; after this long
# without any request they go back to the system.
IDLE_RELEASE_SECONDS = 600.0
# Heavy generative/video models prepared in memory release sooner when idle (default 3 min).
try:
    HEAVY_IDLE_RELEASE_SECONDS = float(os.environ.get("LOCALSR_HEAVY_IDLE_RELEASE_SECONDS", "180"))
except ValueError:
    HEAVY_IDLE_RELEASE_SECONDS = 180.0
_HEAVY_BACKEND_PREFIXES = ("kandinsky-", "vosr-", "steppe-", "seedvr2", "flashvsr", "rife")
# How long an exiting engine waits for a prepare to stop: it stops within a step (reading a
# model's weights is the longest, about a second for a large one).
PREPARE_EXIT_SECONDS = 3.0
# Requests that start a job: the preview patch's Low light analyses give their memory back first.
JOB_REQUESTS = frozenset(
    {
        "job_request",
        "image_batch_request",
        "edit_job_request",
        "video_job_request",
        "benchmark_request",
        "speed_probe_request",
    }
)


def _trim_glibc_heap() -> None:
    """Give freed heap back to the OS once a job has ended (Linux with glibc only).

    The host tells glibc not to return memory while a job runs (see the allocator settings
    in the desktop worker launch); this is where it is returned instead. Any other libc,
    or a missing symbol, does nothing."""
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes

        trim = ctypes.CDLL("libc.so.6").malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
    except (OSError, AttributeError):
        return


def _release_adapter(adapter, *, clear_metadata: bool = False) -> None:
    if adapter is None:
        return
    release = getattr(adapter, "release", None)
    if callable(release):
        if clear_metadata:
            try:
                release(clear_metadata=True)
                return
            except TypeError:
                pass
        release()


# CUDA and HIP errors that poison the process's GPU context, or that every later GPU call in
# the same engine meets too, so the engine must restart like after a lost device.
_STICKY_GPU_ERROR_FRAGMENTS = (
    "illegal memory access",
    "illegal address",
    "unspecified launch failure",
    "device-side assert",
    "misaligned address",
    "an illegal instruction was encountered",
    "launch timed out and was terminated",
    "hardware stack error",
    "uncorrectable ecc error",
    "cudaerrorillegaladdress",
    "cudaerrorlaunchfailure",
    "cudaerrorassert",
    "cudaerrorlaunchtimeout",
    "cuda_error_illegal_address",
    "cuda_error_launch_failed",
    "hiperrorillegaladdress",
    "hiperrorlaunchfailure",
    # A GPU the engine has no kernels for (an AMD architecture its ROCm build leaves out):
    # every later kernel launch fails the same way.
    "invalid device function",
    "invaliddevicefunction",
    # Level Zero / SYCL / OpenCL kernel or module build failures leave Intel's
    # libze_intel_gpu.so runtime poisoned so the next job in the same worker can segfault.
    "bf conversion instruction not supported",
    "backend compiler failed build",
    "ze_result_error_module_build_failure",
    "pi_error_build_program_failure",
    "ur_result_error_program_build_failure",
    "cl_build_program_failure",
    "native api failed",
)


def _sticky_gpu_error(error: BaseException) -> bool:
    message = str(error).lower()
    return any(fragment in message for fragment in _STICKY_GPU_ERROR_FRAGMENTS)


def _device_lost(error: BaseException) -> bool:
    """Whether a job failed because the GPU was lost or its context is now unusable."""
    from localsr.core.onnx_runtime import GpuDeviceLost, _is_device_lost

    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if (
            isinstance(current, GpuDeviceLost)
            or _is_device_lost(current)
            or _sticky_gpu_error(current)
        ):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _note_device_lost(error: BaseException, device: object) -> bool:
    """Whether the job's failure needs a new engine (``_device_lost``). On the Windows Intel
    XPU and AMD ROCm editions a native runtime failure also marks the job's GPU as crashed
    and restarts the engine, so Automatic moves the work to DirectML on the same GPU
    (core/gpu_fallback.py)."""
    from localsr.core.gpu_fallback import note_job_failure

    recorded = note_job_failure(device, error, _sticky_gpu_error)
    return _device_lost(error) or recorded


def _video_scratch_directory(data: dict[str, Any]) -> str | None:
    return (
        data.get("temporary_directory")
        or data.get("output_temporary_directory")
        or data.get("scratch_directory")
    )


class WorkerServer:
    def _verify_benchmark_model(self, model_id, data):
        model = CATALOG_BY_ID[model_id]
        supplied = Path(str(data.get("model_path") or ""))
        try:
            supplied = supplied.resolve(strict=True)
            expected = self.model_store.path_for(model).resolve(strict=True)
        except OSError as error:
            raise FileNotFoundError(
                "Download and verify the Quick model before benchmarking."
            ) from error
        if supplied != expected or not self.model_store.is_installed(model):
            raise ValueError("The benchmark checkpoint failed its trusted catalog verification.")
        return model, expected

    def _create_video_preview_encoders(self, job_id, data):
        encoder_cls = _latest_preview_encoder()
        preview_encoder = encoder_cls(
            lambda packet: self._emit_live_preview(packet),
            lambda message: send_message(LivePreviewWarning(job_id=job_id, message=message)),
            enabled=bool(data.get("preview_enabled", True)),
            max_fps=float(data.get("preview_max_fps", 2.0)),
            max_dimension=int(data.get("preview_max_dimension", 1280)),
        )
        source_encoder = encoder_cls(
            self._emit_live_preview,
            enabled=bool(data.get("preview_enabled", True)),
            max_dimension=1280,
        )
        return preview_encoder, source_encoder

    def __init__(self, requests=None):
        cleanup_stale_work_files()
        self.message_queue = queue.Queue()
        self.cancel_event = threading.Event()
        # Set once stdin closed or a shutdown was requested; job activation never clears it.
        self.shutdown_event = threading.Event()
        self._capabilities_answered = threading.Event()
        self.state_lock = threading.Lock()
        self._lazy_lock = threading.Lock()
        self._warmup_started = False
        # Where host requests arrive; None reads sys.stdin.
        self._requests: Any = requests
        self.running = True
        self.active_job_id = None
        self.active_batch_job_ids: set[str] = set()
        self.pending_cancel_job_ids: set[str] = set()
        self.pending_cancel_keep_partial: dict[str, bool] = {}
        # Stops for the whole queue that came before their batch started.
        self.pending_cancel_whole_batch: set[str] = set()
        # While the lanes run, a stop for one of their photos stops them all: that photo ends,
        # and the others go back to run on their own.
        self._lanes_running = False
        # The photos the lanes handed back that have not started on their own yet.
        self._batch_waiting: set[str] = set()
        # Keeping the finished part is always an explicit choice; any other stop discards.
        self.active_cancel_keep_partial = False
        self._model_adapter: Any = None
        self.model_store = ModelStore()
        self._engine: Any = None
        self._idle_since: float | None = None
        self._idle_released = False
        self.approved_model_cache: dict[str, str] = {}
        self.result_previews = ResultPreviewService(send_message)
        self.preparer = ModelPreparer(self._prepare_model, send_message, _memory_snapshot)
        from localsr.worker.compare_regions import RegionService

        self.compare_regions = RegionService(send_message)
        from localsr.worker.dust_find import DustSearches
        from localsr.worker.sequence_proxy import SequenceProxyService
        from localsr.worker.stamps_find import StampSearches
        from localsr.worker.text_find import TextSearches

        self.dust_searches = DustSearches(send_message, self.shutdown_event)
        self.text_searches = TextSearches(send_message, self.shutdown_event)
        self.stamp_searches = StampSearches(send_message, self.shutdown_event)
        self.sequence_proxies = SequenceProxyService(send_message, self.shutdown_event)
        from localsr.worker.diagnosis import DiagnosisService

        # Suggestions' photo check: its own thread, so a check never waits behind a job.
        self.diagnosis = DiagnosisService(send_message)
        # Built with the first preview patch: a worker that never previews keeps nothing.
        self.patch_cache: Any = None
        # Set when a job lost its GPU device: only a new process gets a working one.
        self.restart_after_job = False
        # The last device report, so a refresh during a job needs no new look at the drivers.
        self.last_capabilities: dict | None = None
        self._batch_save_pipeline = None
        self._batch_has_more = False
        self._early_batch_announced: set[str] = set()
        # Probes that come while a job runs, and the thread that answers them (EQ E-2).
        self._probe_queue: queue.Queue | None = None
        # Locked MIOpen GEMM mode on gfx906 ("allow" = unset, "disable" = "0", None = unlocked).
        self._gfx906_gemm_mode: str | None = None

    @property
    def model_adapter(self):
        if self._model_adapter is None:
            with self._lazy_lock:
                if self._model_adapter is None:
                    from localsr.core.model_adapter import ModelAdapter

                    self._model_adapter = ModelAdapter()
        return self._model_adapter

    @model_adapter.setter
    def model_adapter(self, value) -> None:
        with self._lazy_lock:
            self._model_adapter = value

    @property
    def engine(self):
        if self._engine is None:
            adapter = self.model_adapter
            with self._lazy_lock:
                if self._engine is None:
                    from localsr.core.inference import InferenceEngine

                    self._engine = InferenceEngine(adapter)
        return self._engine

    @engine.setter
    def engine(self, value) -> None:
        with self._lazy_lock:
            self._engine = value

    def _start_warmup(self) -> None:
        """Warm Spandrel's architecture registry and Torch off the ready path."""
        with self._lazy_lock:
            if self._warmup_started or self.shutdown_event.is_set():
                return
            self._warmup_started = True

        def warm() -> None:
            # Wait for the initial capabilities_request to finish (or shutdown, or a
            # bounded fallback if a client never sends capabilities_request) so Spandrel's
            # import lock never stalls the UI's startup capability report.
            deadline = time.monotonic() + 2.0
            while not self._capabilities_answered.is_set():
                if self.shutdown_event.is_set():
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if self.shutdown_event.wait(min(0.05, remaining)):
                    return
            if self.shutdown_event.is_set():
                return
            try:
                _ = self.engine
            except Exception:  # noqa: BLE001 - first real job will surface any load error
                pass

        threading.Thread(target=warm, name="model-warmup", daemon=True).start()

    def _warm_model_kernel(
        self,
        model: Any,
        device: Any,
        precision: Any,
        info: Any,
        *,
        status: Callable[[str], None] | None = None,
    ) -> None:
        """Warm the hottest Metal/MPSGraph/CUDA kernels on a tiny aligned input during prepare."""
        if os.environ.get("LOCALSR_PREPARE_WARM_KERNELS", "1").strip() == "0":
            return
        if model is None:
            return
        # Core ML / ONNX descriptors warm inside load_program / session init.
        if callable(getattr(model, "load_program", None)) or hasattr(model, "fixed_input_shape"):
            return
        try:
            import torch

            in_ch = int(getattr(info, "in_channels", getattr(model, "input_channels", 3)) or 3)
            min_side = int(getattr(info, "size_requirements_min", 16) or 16)
            mult = max(1, int(getattr(info, "size_requirements_mult", 16) or 16))
            side = max(16, min_side)
            side = ((side + mult - 1) // mult) * mult
            if side > 128:
                return
            if status is not None:
                status("Warming up")
            tiny = torch.zeros(1, in_ch, side, side, device=device, dtype=precision)
            with torch.inference_mode():
                _ = model(tiny)
            dev_type = getattr(device, "type", "")
            if dev_type == "mps" and torch.backends.mps.is_available():
                torch.mps.synchronize()
            elif dev_type == "cuda" and torch.cuda.is_available():
                torch.cuda.synchronize()
            del tiny
        except Exception:  # noqa: BLE001 - a real job handles any runtime error itself
            pass

    def _emit_prepare_progress(
        self,
        data: dict,
        phase: str,
        progress: float,
        message: str = "",
    ) -> None:
        model_id = str(data.get("model_id") or "")
        if not model_id:
            return
        send_message(
            ModelPrepareProgress(
                model_id=model_id,
                phase=phase,
                progress=float(progress),
                message=message,
                device=str(data.get("device", "")),
                precision=str(data.get("precision", "auto")),
                neural_engine=bool(data.get("neural_engine", True)),
                install_prepare=bool(data.get("install_prepare", False)),
            )
        )

    def _verify_prepare_photo_bundle(
        self, photo_model, data: dict, stop: threading.Event, status
    ) -> Path:
        import localsr.core.kandinsky_sr as kandinsky_sr

        raw_bundle_dir = str(data.get("bundle_dir") or "")
        raw_model_path = str(data.get("model_path") or "")
        supplied = raw_bundle_dir or raw_model_path
        if not supplied:
            raise FileNotFoundError(
                f"{kandinsky_sr.shown_name(photo_model)} is not installed. "
                "Download it in the model library."
            )
        if raw_bundle_dir and raw_model_path:
            try:
                if Path(raw_bundle_dir).resolve(strict=True) != Path(raw_model_path).resolve(
                    strict=True
                ):
                    raise ValueError(
                        f"The {kandinsky_sr.shown_name(photo_model)} path does not match "
                        "the trusted catalog."
                    )
            except OSError as error:
                raise FileNotFoundError(
                    f"{kandinsky_sr.shown_name(photo_model)} is not installed. "
                    "Download it in the model library."
                ) from error
        return kandinsky_sr.verify_bundle(
            photo_model,
            supplied,
            cancel_event=stop,
            status=status,
            store=self.model_store,
        )

    def _prepare_install_once(self, data: dict, stop: threading.Event) -> None:
        """One-time post-download preparation (MLX cache conversion or Core ML compile)."""
        model_kind = str(data.get("model_kind") or "spandrel_image")
        model_id = str(data.get("model_id") or "")
        self._emit_prepare_progress(data, "preparing", 5.0, "Preparing for this Mac, once")

        def _on_status(msg: str) -> None:
            self.preparer.report_status(msg)
            pct = 50.0
            if "%" in msg:
                for token in msg.replace("%", " ").split():
                    if token.isdigit():
                        pct = max(5.0, min(98.0, float(token)))
                        break
            self._emit_prepare_progress(data, "preparing", pct, "Preparing for this Mac, once")

        try:
            if stop.is_set():
                self._emit_prepare_progress(data, "skipped", 0.0, "Stopped")
                return
            if is_legacy_apple_silicon_macos():
                self._emit_prepare_progress(data, "skipped", 100.0, "")
                return
            if model_kind == "kandinsky_sr":
                import localsr.core.kandinsky_sr as kandinsky_sr

                photo_model = kandinsky_sr.photo_model(model_id)
                if photo_model is None:
                    raise ValueError("The Kandinsky ImageSR model is not in the trusted catalog.")
                if not photo_model.quantized:
                    self._emit_prepare_progress(data, "skipped", 100.0, "")
                    return
                verified_dir = self._verify_prepare_photo_bundle(
                    photo_model, data, stop, _on_status
                )
                if stop.is_set():
                    self._emit_prepare_progress(data, "skipped", 0.0, "Stopped")
                    return
                from localsr.image_models.kandinsky_sr.flash import FlashConfig
                from localsr.image_models.kandinsky_sr.mlx_cache import prepare as mlx_prepare
                from localsr.image_models.kandinsky_sr.transformer import TransformerConfig

                transformer_path, _ = kandinsky_sr.bundle_files(photo_model, verified_dir)
                mlx_prepare(
                    transformer_path,
                    config=FlashConfig()
                    if kandinsky_sr.is_flash(photo_model)
                    else TransformerConfig(),
                    status=_on_status,
                    cancel_event=stop,
                )
                self._emit_prepare_progress(data, "ready", 100.0, "")
                return
            if model_kind == "flashvsr":
                verified_dir = self._verify_temporal_bundle(
                    data,
                    expected_engine_kind="flashvsr",
                    cancel_event=stop,
                    status=_on_status,
                    log_check=False,
                )
                if stop.is_set():
                    self._emit_prepare_progress(data, "skipped", 0.0, "Stopped")
                    return
                catalog_entry = VIDEO_CATALOG_BY_ID.get(model_id)
                if catalog_entry is not None and "mps" in catalog_entry.unsupported_backends:
                    self._emit_prepare_progress(data, "skipped", 100.0, "")
                    return
                from localsr.video_models.flashvsr.mlx_cache import prepare_bundle

                prepare_bundle(verified_dir, status=_on_status, cancel_event=stop)
                self._emit_prepare_progress(data, "ready", 100.0, "")
                return
            if model_kind != "spandrel_image":
                self._emit_prepare_progress(data, "skipped", 100.0, "")
                return

            # Single-file Core ML eligible checkpoint (CNN or Faces)
            path = str(data["model_path"])
            adapter = self.model_adapter
            engine = self.engine
            try:
                engine.neural_engine_enabled = True
                engine.status_callback = _on_status
                adapter.status_callback = _on_status
                info = adapter.inspect(path)
                engine.load_model(path, data["device"], data["precision"], info, safe_memory=False)
                if stop.is_set():
                    self._emit_prepare_progress(data, "skipped", 0.0, "Stopped")
                    return
                tile_size = 512 if model_id == "localsr_faces_x1" else int(data["tile_size"])
                halo = 0 if model_id == "localsr_faces_x1" else int(data["halo"])
                engine.prepare_tiles(tile_size, halo, path)
                entry = engine.loaded_entry(path)
                model = entry[0] if entry is not None else None
                load_program = getattr(model, "load_program", None)
                if callable(load_program):
                    model.set_cancel_event(stop)
                    try:
                        with self._prepare_compile_step():
                            load_program()
                    finally:
                        model.set_cancel_event(None)
                self._emit_prepare_progress(data, "ready", 100.0, "")
            finally:
                engine.status_callback = None
                adapter.status_callback = None
                # Do not hold weights in RAM after an install-time compile.
                engine.release_model(path)
                adapter.release()
                engine.take_notes()
        except InterruptedError:
            self._emit_prepare_progress(data, "skipped", 0.0, "Stopped")
            raise
        except Exception as error:  # noqa: BLE001
            self._emit_prepare_progress(data, "failed", 0.0, str(error))
            raise

    def _prepare_model(self, data: dict, stop: threading.Event) -> None:
        """Load the model a photo/video job with these settings loads, then its Neural Engine
        program or tiny kernel warm-up (a prepare_request; see worker/prepare.py)."""
        if stop.is_set():
            return
        if data.get("install_prepare"):
            self._prepare_install_once(data, stop)
            return
        if is_legacy_apple_silicon_macos() and (
            str(data.get("device") or "").split(":", 1)[0] == "mps"
            or str(data.get("model_kind") or "spandrel_image")
            in {"kandinsky_sr", "flashvsr", "seedvr2", "kandinsky_vsr"}
        ):
            return
        model_kind = str(data.get("model_kind") or "spandrel_image")
        _release_recover_cache(self._engine)
        if model_kind == "kandinsky_sr":
            self._prepare_kandinsky_sr(data, stop)
            return
        if model_kind == "vosr":
            self._prepare_vosr(data, stop)
            return
        if model_kind == "steppe":
            self._prepare_steppe(data, stop)
            return
        if model_kind == "rife":
            self._prepare_rife(data, stop)
            return
        if model_kind in ("seedvr2", "flashvsr"):
            self._prepare_temporal_video(data, model_kind, stop)
            return
        if model_kind != "spandrel_image":
            return

        adapter = self.model_adapter
        approved = adapter.approved_checkpoint
        digest = data.get("approved_checkpoint_sha256")
        adapter.approved_checkpoint = (data["model_path"], digest) if digest else None
        engine = self.engine
        path = data["model_path"]
        try:
            self._check_approved_checkpoint(data)
            engine.neural_engine_enabled = bool(data["neural_engine"])
            engine.status_callback = self.preparer.report_status
            adapter.status_callback = self.preparer.report_status
            self.preparer.report_status("Loading model")
            info = adapter.inspect(path)
            loaded_pair = engine.load_model(
                path, data["device"], data["precision"], info, safe_memory=False
            )
            if stop.is_set():
                return
            engine.prepare_tiles(int(data["tile_size"]), int(data["halo"]), path)
            entry = engine.loaded_entry(path)
            model = entry[0] if entry is not None else None
            load_program = getattr(model, "load_program", None)
            if callable(load_program):
                self.preparer.report_status("Preparing for this Mac (once)")
                # The prepare's stop ends the compile's wait, as a job's Stop ends its own.
                model.set_cancel_event(stop)
                try:
                    with self._prepare_compile_step():
                        load_program()
                finally:
                    model.set_cancel_event(None)
            elif not stop.is_set() and (isinstance(loaded_pair, tuple) and len(loaded_pair) == 2):
                device, precision = loaded_pair
                self._warm_model_kernel(
                    model, device, precision, info, status=self.preparer.report_status
                )
            if not stop.is_set():
                self._emit_prepare_progress(data, "ready", 100.0, "")
        finally:
            engine.status_callback = None
            adapter.status_callback = None
            adapter.release()
            adapter.approved_checkpoint = approved
            engine.take_notes()

    def _prepare_kandinsky_sr(self, data: dict, stop: threading.Event) -> None:
        import localsr.core.kandinsky_sr as kandinsky_sr

        model_id = str(data.get("model_id") or "")
        photo_model = kandinsky_sr.photo_model(model_id)
        if photo_model is None:
            raise ValueError("The Kandinsky ImageSR model is not in the trusted catalog.")
        device = str(data["device"])
        precision = str(data.get("precision") or "auto")
        admission = kandinsky_sr.admit(photo_model, device, precision)
        # Obey lane 131/141/144 plans: only prewarm in memory when resident or MLX fits cleanly.
        budget, reason = kandinsky_sr.memory_reading(str(admission.device))
        sdpa_kind = kandinsky_sr._resolve_cuda_sdpa_kind(
            admission.device.type, str(admission.device), admission.compute_dtype
        )
        choice = kandinsky_sr.choose_memory_plan(
            photo_model,
            str(admission.device),
            budget,
            reason,
            compute_dtype=admission.compute_dtype,
            sdpa_kind=sdpa_kind,
        )
        if not choice.plan.is_resident and not (
            admission.dtype_name == "bfloat16"
            and kandinsky_sr._use_mlx(photo_model, str(admission.device), budget)
        ):
            return
        verified_dir = self._verify_prepare_photo_bundle(
            photo_model, data, stop, self.preparer.report_status
        )
        if stop.is_set():
            return
        self.preparer.report_status("Loading model")
        kandinsky_sr.load(
            self.engine,
            photo_model,
            verified_dir,
            admission,
            cancel_event=stop,
            status=self.preparer.report_status,
        )
        if not stop.is_set():
            self._emit_prepare_progress(data, "ready", 100.0, "")

    def _prepare_vosr(self, data: dict, stop: threading.Event) -> None:
        import psutil

        import localsr.core.kandinsky_sr as kandinsky_sr
        import localsr.core.vosr_sr as vosr_sr

        model_id = str(data.get("model_id") or vosr_sr.MODEL_ID)
        photo_model = vosr_sr.photo_model(model_id)
        if photo_model is None:
            raise ValueError("The VOSR model is not in the trusted catalog.")
        device = str(data["device"])
        budget, _ = kandinsky_sr.memory_reading(device)
        vm = psutil.virtual_memory()
        plan = vosr_sr.choose_plan(device, budget, vm.available, total_ram=vm.total)
        # Only prewarm VOSR when resident fits with reserve headroom (never offload on select).
        if plan.offload or (budget is not None and budget < plan.need_bytes + RESERVE_BYTES):
            return
        verified_dir = self._verify_prepare_photo_bundle(
            photo_model, data, stop, self.preparer.report_status
        )
        if stop.is_set():
            return
        self.preparer.report_status("Loading model")
        vosr_sr.load(
            self.engine,
            photo_model,
            verified_dir,
            device,
            1024,
            1024,
            cancel_event=stop,
            status=self.preparer.report_status,
        )
        if not stop.is_set():
            self._emit_prepare_progress(data, "ready", 100.0, "")

    def _prepare_steppe(self, data: dict, stop: threading.Event) -> None:
        import psutil

        import localsr.core.kandinsky_sr as kandinsky_sr
        import localsr.core.steppe_sr as steppe_sr

        model_id = str(data.get("model_id") or "")
        photo_model = steppe_sr.photo_model(model_id)
        if photo_model is None:
            raise ValueError("The Steppe 2.1 model is not in the trusted catalog.")
        device = str(data["device"])
        budget, _ = kandinsky_sr.memory_reading(device)
        vm = psutil.virtual_memory()
        plan = steppe_sr.choose_plan(
            device, budget, vm.available, model_id=photo_model.model_id, total_ram=vm.total
        )
        # Only prewarm Steppe when a resident/compact plan fits with reserve headroom.
        if plan.offload or (budget is not None and budget < plan.need_bytes + RESERVE_BYTES):
            return
        verified_dir = self._verify_prepare_photo_bundle(
            photo_model, data, stop, self.preparer.report_status
        )
        if stop.is_set():
            return
        self.preparer.report_status("Loading model")
        steppe_sr.load(
            self.engine,
            photo_model,
            verified_dir,
            device,
            1024,
            1024,
            cancel_event=stop,
            status=self.preparer.report_status,
        )
        if not stop.is_set():
            self._emit_prepare_progress(data, "ready", 100.0, "")

    def _prepare_rife(self, data: dict, stop: threading.Event) -> None:
        import torch

        from localsr.video_models.rife.engine import RifeSynthesizer, torch_device_for

        raw_bundle_dir = data.get("bundle_dir")
        _model, ckpt = self._verify_interpolation_bundle(
            model_id=str(data.get("model_id") or DEFAULT_INTERPOLATION_MODEL_ID),
            bundle_dir=str(raw_bundle_dir) if raw_bundle_dir else None,
            checkpoint_path=str(data["model_path"]),
            cancel_event=stop,
            status=self.preparer.report_status,
        )
        if stop.is_set():
            return
        key = str(ckpt)
        device = str(data["device"])
        target_dev = torch_device_for(device)
        cached = self.engine.loaded_entry(key)
        if (
            cached is not None
            and isinstance(cached[0], RifeSynthesizer)
            and cached[1] == target_dev
        ):
            self._emit_prepare_progress(data, "ready", 100.0, "")
            return
        self.preparer.report_status("Loading model")
        synth = RifeSynthesizer(ckpt, device)
        if stop.is_set():
            return
        if os.environ.get("LOCALSR_PREPARE_WARM_KERNELS", "1").strip() != "0":
            import numpy as np

            self.preparer.report_status("Warming up")
            tiny = np.zeros((64, 64, 3), dtype=np.uint8)
            synth.synthesize(tiny, tiny, [0.5])
        self.engine.keep_loaded(
            key,
            synth,
            synth.device,
            torch.float16 if synth.half else torch.float32,
            "rife",
        )
        if not stop.is_set():
            self._emit_prepare_progress(data, "ready", 100.0, "")

    def _prepare_temporal_video(self, data: dict, model_kind: str, stop: threading.Event) -> None:
        """Prepare SeedVR2/FlashVSR only when generous free memory fits lane 136/137/145 plans."""
        import psutil

        device = str(data["device"])
        vm = psutil.virtual_memory()
        # Require >= 8 GiB free RAM + RESERVE_BYTES before loading multi-GB temporal bundles early.
        if vm.available < 8 * 1024**3 + RESERVE_BYTES:
            return
        if model_kind == "flashvsr":
            import localsr.video_models.flashvsr.mlx_cache as mlx_cache

            catalog_entry = VIDEO_CATALOG_BY_ID.get(str(data.get("model_id") or ""))
            if catalog_entry is not None and "mps" in catalog_entry.unsupported_backends:
                return
            if device.startswith("mps") and mlx_cache.cache_enabled():
                verified_dir = self._verify_temporal_bundle(
                    data,
                    expected_engine_kind="flashvsr",
                    cancel_event=stop,
                    status=self.preparer.report_status,
                    log_check=False,
                )
                if stop.is_set():
                    return
                if not mlx_cache.is_cache_valid(verified_dir):
                    self.preparer.report_status("Preparing for this Mac (once)")
                    mlx_cache.prepare_bundle(
                        verified_dir, status=self.preparer.report_status, cancel_event=stop
                    )
                if not stop.is_set():
                    self._emit_prepare_progress(data, "ready", 100.0, "")
            return
        # SeedVR2: keep prepare-on-select strictly bounded by lane 136/145 plan.
        if model_kind == "seedvr2" and not stop.is_set():
            self._verify_temporal_bundle(
                data,
                expected_engine_kind="seedvr2",
                cancel_event=stop,
                status=self.preparer.report_status,
                log_check=False,
            )
            if not stop.is_set():
                self._emit_prepare_progress(data, "ready", 100.0, "")

    def _check_approved_checkpoint(self, data: dict) -> None:
        digest = data.get("approved_checkpoint_sha256")
        if not digest:
            return
        path = data["model_path"]
        # A cached descriptor must not skip the per-job digest check. If a new
        # digest was approved at the same path, discard the old descriptor too.
        self.model_adapter._checkpoint_trust(path)
        if self.approved_model_cache.get(path) != digest:
            self.engine.release_model(path)
            self.approved_model_cache[path] = digest

    def _answer_capabilities_during_job(self) -> bool:
        """Answer a hardware refresh while a job runs; the main loop is busy until it ends.

        The reply carries the earlier device list with fresh memory readings."""
        with self.state_lock:
            busy = self.active_job_id is not None
        report = self.last_capabilities
        if not busy or report is None:
            return False
        refresh_memory = _with_current_memory_fn()

        # The readings can take a moment on macOS; the reader must stay free for a cancel.
        threading.Thread(
            target=lambda: send_message(CapabilitiesInfo(**refresh_memory(report))),
            name="capabilities-refresh",
            daemon=True,
        ).start()
        return True

    def _answer_media_probe(self, data: object) -> None:
        """Probe a photo, video or frame folder and send its preview, or why it failed."""
        if not isinstance(data, dict):
            data = {}
        media_path = data.get("media_path")
        media_path = media_path if isinstance(media_path, str) else ""
        try:
            validate_probe(data)
        except InvalidRequest as error:
            send_message(MediaProbeFailed(media_path=media_path, error_message=str(error)))
            return
        maximum = int(data.get("max_dimension", 1600))

        def report_probe(stage, path=media_path):
            send_message(MediaProbeProgress(media_path=path, stage=stage))

        try:
            if (
                data.get("image_sequence")
                or Path(media_path).is_dir()
                or is_video_input(media_path)
            ):
                from localsr.core.media_bridge import load_media_bridge
                from localsr.core.video_io import probe_video_preview

                probe, preview = probe_video_preview(
                    media_path,
                    maximum,
                    report_probe,
                    load_media_bridge(data.get("external_ffmpeg")),
                    image_sequence=bool(data.get("image_sequence")),
                    sequence_fps=data.get("sequence_fps"),
                )
                preview_base64 = base64.b64encode(preview).decode("ascii")
                send_message(
                    MediaInfo(
                        media_path=media_path,
                        media_kind="video",
                        width=int(probe.width),
                        height=int(probe.height),
                        frame_count=int(probe.frame_count),
                        fps=float(probe.fps),
                        duration_seconds=float(probe.duration_seconds),
                        jpeg_base64=preview_base64,
                        hdr_format=probe.hdr_format,
                        audio_warning=probe.audio_warning,
                        has_audio=bool(probe.has_audio),
                        field_order=probe.field_order,
                    )
                )
            else:
                from localsr.core.image_io import probe_image_preview

                report_probe("decoding_image")
                probed = probe_image_preview(
                    media_path,
                    maximum,
                    expected_source_file_identity=data.get("expected_source_file_identity"),
                    fits_stretch=str(data.get("fits_stretch") or "auto"),
                )
                pixels = probed["pixels"]
                report_probe("preparing_preview")
                send_message(
                    MediaInfo(
                        media_path=media_path,
                        media_kind="image",
                        width=int(probed["width"]),
                        height=int(probed["height"]),
                        frame_count=int(probed["frame_count"]),
                        jpeg_base64=_encode_chw_jpeg(
                            pixels.transpose(2, 0, 1), maximum, quality=82, alpha=probed["alpha"]
                        ),
                        source_format=probed.get("source_format"),
                        bits=probed.get("bits"),
                        fits=probed.get("fits"),
                    )
                )
                del pixels
                gc.collect()
        except Exception as error:  # noqa: BLE001
            send_message(
                MediaProbeFailed(
                    media_path=media_path,
                    error_message=_probe_error_message(error, media_path),
                    reason=str(getattr(error, "reason", "") or ""),
                )
            )

    def _probe_during_job(self, data: object) -> bool:
        """Answer a media probe while a job runs, on a thread of its own: the main loop is busy
        until the job ends, and a photo or reference added meanwhile shows at once (EQ E-2).
        Probes during a job are answered one after another, in the order they came; an idle
        worker probes on its main loop as before."""
        with self.state_lock:
            if self.active_job_id is None and not self.active_batch_job_ids:
                return False
            if self._probe_queue is None:
                self._probe_queue = queue.Queue()
                threading.Thread(
                    target=self._probe_service, name="media-probe", daemon=True
                ).start()
            self._probe_queue.put(data)
        return True

    def _probe_service(self) -> None:
        probes = self._probe_queue
        while probes is not None:
            data = probes.get()
            try:
                self._answer_media_probe(data)
            except Exception as error:  # noqa: BLE001 - the thread must outlive one bad probe
                send_message(LogMessage(level="error", message=f"Media probe failed: {error}"))

    def _request_cancel(
        self, requested_job_id: str, keep_partial: bool = False, whole_batch: bool = False
    ) -> None:
        """Remember cancellation even if the matching job is still queued.

        A stop names one photo; ``whole_batch`` (Cancel for the whole queue) stops every photo
        of its batch. A photo whose processing is finished is saved whatever the stop."""
        if not requested_job_id:
            return
        with self.state_lock:
            self.pending_cancel_job_ids.add(requested_job_id)
            self.pending_cancel_keep_partial[requested_job_id] = keep_partial
            if whole_batch and requested_job_id not in self.active_batch_job_ids:
                self.pending_cancel_whole_batch.add(requested_job_id)
            if requested_job_id in self.active_batch_job_ids and whole_batch:
                # Every photo of the batch, also those that later run on their own, stops.
                self.pending_cancel_job_ids |= self.active_batch_job_ids
                for member_id in self.active_batch_job_ids:
                    self.pending_cancel_keep_partial[member_id] = keep_partial
                self.active_cancel_keep_partial = keep_partial
                self.cancel_event.set()
            elif requested_job_id in self._batch_waiting:
                # A photo still waiting for its turn ends now; the batch skips it.
                self._batch_waiting.discard(requested_job_id)
                send_message(JobCancelled(job_id=requested_job_id))
            elif requested_job_id == self.active_job_id:
                self.active_cancel_keep_partial = keep_partial
                self.cancel_event.set()
            elif requested_job_id in self.active_batch_job_ids and self._lanes_running:
                # The lanes share one stop: they stop, the photos not asked for go back.
                self.cancel_event.set()

    def _keep_partial_for_job(self, job_id: str) -> bool:
        with self.state_lock:
            if self.shutdown_event.is_set():
                return False
            if job_id in self.pending_cancel_job_ids:
                return self.pending_cancel_keep_partial.get(job_id, False)
            if job_id == self.active_job_id:
                return self.active_cancel_keep_partial
            return False

    def _batch_member_stopped(self, job_id: str) -> bool:
        """Whether this photo of the running batch was asked to stop; a shutdown stops all."""
        with self.state_lock:
            return self.shutdown_event.is_set() or job_id in self.pending_cancel_job_ids

    def _activate_job(self, job_id: str) -> None:
        with self.state_lock:
            cancelled = job_id in self.pending_cancel_job_ids
            self.active_job_id = job_id
            if self.shutdown_event.is_set():
                self.active_cancel_keep_partial = False
                self.cancel_event.set()
            elif cancelled:
                self.active_cancel_keep_partial = self.pending_cancel_keep_partial.get(
                    job_id, False
                )
                self.cancel_event.set()
            else:
                self.active_cancel_keep_partial = False
                self.cancel_event.clear()

    def _clear_cancel_unless_shutting_down(self) -> None:
        if not self.shutdown_event.is_set():
            self.cancel_event.clear()

    def _deactivate_job(self, job_id: str) -> None:
        with self.state_lock:
            self.active_job_id = None
            self.pending_cancel_job_ids.discard(job_id)
            self.pending_cancel_keep_partial.pop(job_id, None)
            self.pending_cancel_whole_batch.discard(job_id)
            self.active_cancel_keep_partial = False
            self._clear_cancel_unless_shutting_down()
        _trim_glibc_heap()

    def _activate_batch_member(self, job_id: str) -> bool:
        """Focus a photo the lanes handed back. False when it was cancelled while it waited.

        A stop for an earlier photo ends with it: a photo saving in the background is saved
        whatever the stop, and this one runs unless it was asked to stop too."""
        with self.state_lock:
            if job_id not in self._batch_waiting:
                return False
            self._batch_waiting.discard(job_id)
            self.active_job_id = job_id
            if self.shutdown_event.is_set():
                self.active_cancel_keep_partial = False
                self.cancel_event.set()
            elif job_id in self.pending_cancel_job_ids:
                self.active_cancel_keep_partial = self.pending_cancel_keep_partial.get(
                    job_id, False
                )
                self.cancel_event.set()
            else:
                self.active_cancel_keep_partial = False
                self.cancel_event.clear()
            return True

    def _activate_batch(self, job_ids: list[str]) -> set[str]:
        """Start a batch; returns its photos that were asked to stop before it started."""
        with self.state_lock:
            self.active_batch_job_ids = set(job_ids)
            self._batch_waiting = set()
            self.active_cancel_keep_partial = False
            whole = self.active_batch_job_ids & self.pending_cancel_whole_batch
            if whole:
                keep = self.pending_cancel_keep_partial.get(next(iter(whole)), False)
                for member_id in self.active_batch_job_ids:
                    self.pending_cancel_keep_partial[member_id] = keep
                self.pending_cancel_job_ids |= self.active_batch_job_ids
            if self.shutdown_event.is_set():
                self.cancel_event.set()
                return set(job_ids)
            self.cancel_event.clear()
            return self.active_batch_job_ids & self.pending_cancel_job_ids

    def _deactivate_batch(self, job_ids: list[str]) -> None:
        with self.state_lock:
            self.active_job_id = None
            self.active_batch_job_ids = set()
            self._lanes_running = False
            self._batch_waiting = set()
            self.pending_cancel_job_ids.difference_update(job_ids)
            self.pending_cancel_whole_batch.difference_update(job_ids)
            for job_id in job_ids:
                self.pending_cancel_keep_partial.pop(job_id, None)
            self.active_cancel_keep_partial = False
            self._clear_cancel_unless_shutting_down()
        _trim_glibc_heap()

    def reader_thread_func(self):
        requests = self._requests if self._requests is not None else sys.stdin
        try:
            # Requests are UTF-8 whatever the console's code page, and a byte that is not
            # UTF-8 must not end the reader.
            reconfigure = getattr(requests, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="replace")
            for line in requests:
                try:
                    self._read_line(line)
                # One bad line, whatever it raises (RecursionError and a
                # 5000-digit number included), is reported and then dropped.
                except Exception as error:  # noqa: BLE001
                    send_message(
                        LogMessage(
                            level="error",
                            message=f"Protocol error: a request line was refused ({error}).",
                        )
                    )
        finally:
            # On sys.stdin EOF (pipe closed), push shutdown_request so main loop exits cleanly
            self.preparer.stop(close=True)
            self.shutdown_event.set()
            self.cancel_event.set()
            self.message_queue.put({"type": "shutdown_request"})

    def _read_line(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as error:
            send_message(LogMessage(level="error", message=f"JSON parse error in worker: {error}"))
            return

        if not isinstance(msg, dict):
            send_message(LogMessage(level="error", message="Worker request must be an object."))
            return

        request_type = msg.get("type")
        data = msg.get("data", {})
        if request_type == "region_request":
            try:
                validate_region_request(data)
            except InvalidRequest as error:
                # Answer with the request's own identity so the host's crop does not wait
                # for a reply; one without a usable identity has nothing to address.
                if (
                    isinstance(data, dict)
                    and all(
                        isinstance(data.get(k), str) for k in ("image_path", "slot", "target_id")
                    )
                    and all(
                        isinstance(data.get(k), int) and not isinstance(data.get(k), bool)
                        for k in ("generation", "request_id")
                    )
                ):
                    send_message(
                        RegionFailed(
                            image_path=data["image_path"],
                            slot=data["slot"],
                            generation=data["generation"],
                            target_id=data["target_id"],
                            request_id=data["request_id"],
                            error_message=str(error),
                        )
                    )
                else:
                    send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
                return
            self.compare_regions.submit(data)
            return
        if request_type == "dust_find_request":
            self._answer_dust_find(data)
            return
        if request_type == "text_detect_request":
            self._answer_text_detect(data)
            return
        if request_type == "find_stamps_request":
            self._answer_find_stamps(data)
            return
        if request_type == "sequence_proxy_request":
            self._answer_sequence_proxy(data)
            return
        if (
            request_type == "cancel_request"
            and isinstance(data, dict)
            and (
                self.dust_searches.cancel(str(data.get("job_id") or ""))
                or (
                    hasattr(self, "text_searches")
                    and self.text_searches.cancel(str(data.get("job_id") or ""))
                )
                or (
                    hasattr(self, "stamp_searches")
                    and self.stamp_searches.cancel(str(data.get("job_id") or ""))
                )
                or (
                    hasattr(self, "sequence_proxies")
                    and self.sequence_proxies.cancel(str(data.get("job_id") or ""))
                )
            )
        ):
            return
        if request_type == "region_clear":
            self.compare_regions.clear()
            return
        if request_type == "diagnose_request":
            self._submit_diagnosis(data)
            return
        if request_type == "edit_memory_preview_request" and isinstance(data, dict):
            with self.state_lock:
                active = self.active_job_id is not None
            if active:
                send_message(
                    EditMemoryPreview(
                        str(data.get("request_id", "")), str(data.get("device", "")), [], busy=True
                    )
                )
                return
        if request_type == "preview_request":
            self.result_previews.submit(data)
            return
        if request_type == "patch_request":
            self._drop_queued_patches(data)
        if request_type == "capabilities_request" and self._answer_capabilities_during_job():
            return
        if request_type == "photo_plan_request" and self._answer_photo_plan_during_job(data):
            return
        if request_type == "media_probe_request" and self._probe_during_job(data):
            return
        if request_type == "set_low_priority":
            if isinstance(data, dict) and isinstance(data.get("low_priority"), bool):
                from localsr.core.child_processes import set_low_priority

                set_low_priority(data["low_priority"])
            return
        if request_type == "shutdown_request":
            with self.state_lock:
                self.active_cancel_keep_partial = False
            # The main loop may be waiting for a prepare (a job for its model): end it now
            # and close the preparer before queueing shutdown_request.
            self.preparer.stop(close=True)
            self.shutdown_event.set()
            self.cancel_event.set()
        elif request_type == "cancel_request":
            # A Stop may be for the job that waits for a prepare; the job would load the
            # model itself, so a prepare is never worth keeping over a Stop.
            self.preparer.stop()
            requested_job_id = data.get("job_id") if isinstance(data, dict) else None
            keep_partial = data.get("keep_partial") if isinstance(data, dict) else None
            whole_batch = data.get("whole_batch") if isinstance(data, dict) else None
            self._request_cancel(
                requested_job_id if isinstance(requested_job_id, str) else "",
                keep_partial=keep_partial if isinstance(keep_partial, bool) else False,
                whole_batch=whole_batch is True,
            )
        self.message_queue.put(msg)

    def _submit_diagnosis(self, data: object) -> None:
        """Hand a photo check to its service; a request the schema refuses is answered with
        `diagnosis_failed` when it carries an identity the host can match, else logged."""
        try:
            validate_diagnose_request(data)
        except InvalidRequest as error:
            if (
                isinstance(data, dict)
                and isinstance(data.get("request_id"), str)
                and data["request_id"]
                and isinstance(data.get("generation"), int)
                and not isinstance(data.get("generation"), bool)
            ):
                send_message(
                    DiagnosisFailed(
                        request_id=data["request_id"],
                        generation=data["generation"],
                        media_path=str(data.get("media_path") or ""),
                        reason="invalid",
                        error_message=str(error),
                    )
                )
            else:
                send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
            return
        self.diagnosis.submit(data)

    def _drop_queued_patches(self, data: object) -> None:
        """A newer patch for a slot replaces one still waiting for the worker."""
        slot = data.get("slot") if isinstance(data, dict) else None
        if not isinstance(slot, str):
            return
        dropped: list[str] = []
        with self.message_queue.mutex:
            kept = []
            for queued in self.message_queue.queue:
                queued_data = queued.get("data") if isinstance(queued, dict) else None
                if (
                    isinstance(queued, dict)
                    and queued.get("type") == "patch_request"
                    and isinstance(queued_data, dict)
                    and queued_data.get("slot") == slot
                ):
                    if isinstance(queued_data.get("patch_id"), str):
                        dropped.append(queued_data["patch_id"])
                else:
                    kept.append(queued)
            if len(kept) != len(self.message_queue.queue):
                self.message_queue.queue.clear()
                self.message_queue.queue.extend(kept)
        for patch_id in dropped:
            send_message(PatchCancelled(patch_id=patch_id))

    def _answer_model_speeds(self, data: Any) -> None:
        """The speed table's entries for one request, for the library's times. A bad request
        or a missing table answers with no speeds."""
        request_id = data.get("request_id") if isinstance(data, dict) else None
        request_id = request_id if isinstance(request_id, int) and request_id > 0 else 0
        speeds: list[dict[str, object]] = []
        try:
            validate_model_speeds_request(data)
        except InvalidRequest as error:
            send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
        else:
            from localsr.worker.model_speeds import model_speeds

            speeds = model_speeds(f"{data['device']}|{data['precision']}|{data['neural_engine']}")
        if request_id:
            send_message(ModelSpeeds(request_id=request_id, speeds=speeds))

    def _answer_photo_plan_during_job(self, data: Any) -> bool:
        """While a job owns the device, ignore the temporary dip and answer without touching
        PyTorch/CUDA/MPS from the reader thread."""
        with self.state_lock:
            if self.active_job_id is None:
                return False
        self._answer_photo_plan(data, busy_job=True)
        return True

    def _answer_photo_plan(self, data: Any, *, busy_job: bool = False) -> None:
        """Weight-free photo bundle admission preview using the same planners load uses."""
        request_id = data.get("request_id") if isinstance(data, dict) else None
        request_id = request_id if isinstance(request_id, int) and request_id > 0 else 0
        device = data.get("device") if isinstance(data, dict) else None
        device_str = device if isinstance(device, str) else ""
        models: list[dict[str, object]] = []
        try:
            validate_photo_plan_request(data)
        except InvalidRequest as error:
            send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
        else:
            from localsr.core.kandinsky_sr import preview_photo_plans

            width = int(data.get("output_width") or 4096)
            height = int(data.get("output_height") or 4096)
            models = preview_photo_plans(
                data["device"],
                precision=data["precision"],
                output_shape=(height, width),
                engine=None if busy_job else self._engine,
                busy_job=busy_job,
            )
        if request_id:
            send_message(
                PhotoPlan(
                    request_id=request_id,
                    device=device_str,
                    busy=busy_job,
                    models=models,
                )
            )

    def _answer_plan_preview(self, data: Any) -> None:
        """Weight-free candidate admission and preset preview using current memory readings."""
        if not isinstance(data, dict):
            return
        raw_id = data.get("request_id")
        request_id = int(raw_id) if isinstance(raw_id, int) and raw_id > 0 else 0
        device_id = str(data.get("device_id") or "cpu")
        low_memory = bool(data.get("video_low_memory", True))
        target_res_raw = data.get("target_resolution")
        target_resolution = (
            int(target_res_raw) if isinstance(target_res_raw, int) and target_res_raw > 0 else 1080
        )
        from localsr.core.hardware import _system_memory
        from localsr.core.video_memory import (
            choose_video_bundle_from_preview,
            preview_video_bundle,
            read_memory,
        )

        total_ram, free_ram = _system_memory()
        if isinstance(data.get("total_ram_bytes"), int) and data["total_ram_bytes"] > 0:
            total_ram = data["total_ram_bytes"]
        seedvr2_free_ram = free_ram
        if isinstance(data.get("free_ram_bytes"), int) and data["free_ram_bytes"] > 0:
            free_ram = seedvr2_free_ram = data["free_ram_bytes"]
        elif device_id.startswith("mps"):
            from localsr.core.hardware import macos_obtainable_memory

            # SeedVR2's engine gate reads what macOS can free (hardware.macos_obtainable).
            obtainable = macos_obtainable_memory()
            if obtainable is not None:
                seedvr2_free_ram = obtainable
        total_gpu = int(data.get("total_gpu_bytes") or 0)
        free_gpu = int(data.get("free_gpu_bytes") or 0)
        if total_gpu <= 0 and device_id.startswith("cuda"):
            reading = read_memory(device_id)
            total_gpu = int(reading.get("device_total_memory") or 0)
            free_gpu = int(reading.get("device_free_memory") or 0)
        engines = _video_engines()
        installed = data.get("installed_files")
        installed_files = installed if isinstance(installed, list) else []
        device_type = data.get("device_type") if isinstance(data.get("device_type"), str) else None
        previews = [
            preview_video_bundle(
                model,
                device_id=device_id,
                video_engines=engines,
                device_type=device_type,
                total_gpu_bytes=total_gpu,
                free_gpu_bytes=free_gpu,
                total_ram_bytes=total_ram,
                free_ram_bytes=seedvr2_free_ram if model.engine_kind == "seedvr2" else free_ram,
                low_memory=low_memory,
                target_resolution=target_resolution,
                installed_files=installed_files,
            )
            for model in VIDEO_MODEL_CATALOG
            if model.availability == ModelAvailability.AVAILABLE
        ]
        quick_pick = choose_video_bundle_from_preview(
            previews,
            "quick",
            device_id=device_id,
            total_gpu_bytes=total_gpu,
            total_ram_bytes=total_ram,
        )
        best_pick = choose_video_bundle_from_preview(
            previews,
            "best",
            device_id=device_id,
            total_gpu_bytes=total_gpu,
            total_ram_bytes=total_ram,
        )
        send_message(
            PlanPreviewInfo(
                request_id=request_id,
                device_id=device_id,
                candidates=[entry.to_dict() for entry in previews],
                recommended_quick_id=quick_pick.model_id if quick_pick else None,
                recommended_best_id=best_pick.model_id if best_pick else None,
            )
        )

    def _answer_scan_check(self, data: Any) -> None:
        """The scan check of one video (core/video_normalization.check_scan). A video the
        runtime cannot decode is converted for its first frames only, without sound, and
        the whole check stops after SCAN_CHECK_SECONDS, inside the host's wait."""
        request_id = data.get("request_id") if isinstance(data, dict) else None
        request_id = request_id if isinstance(request_id, int) and request_id > 0 else 0
        media_path = data.get("media_path") if isinstance(data, dict) else None
        media_path = media_path if isinstance(media_path, str) else ""
        try:
            validate_scan_check_request(data)
        except InvalidRequest as error:
            send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
            if request_id:
                send_message(ScanCheckInfo(request_id, media_path, "unknown", reason=str(error)))
            return
        import localsr.core.media_bridge as media_bridge
        import localsr.core.video_io as video_io
        from localsr.core.external_ffmpeg import plan_source
        from localsr.core.video_normalization import SCAN_CHECK_FRAMES

        deadline = threading.Event()
        timer = threading.Timer(SCAN_CHECK_SECONDS, deadline.set)
        timer.daemon = True
        timer.start()
        try:
            if plan_source(media_path, "mkv").video_decodable:
                found = video_io.check_video_scan(media_path, deadline)
            else:
                bridge = media_bridge.load_media_bridge(data.get("external_ffmpeg"))
                with media_bridge.first_frame_source(
                    media_path,
                    ffmpeg=bridge,
                    frames=SCAN_CHECK_FRAMES,
                    cancel_event=deadline,
                ) as first_frames:
                    found = video_io.check_video_scan(first_frames, deadline)
        except Exception as error:  # noqa: BLE001 - every failure is answered
            reason = "timed out" if deadline.is_set() else str(error)
            send_message(ScanCheckInfo(request_id, media_path, "unknown", reason=reason))
            return
        finally:
            timer.cancel()
        send_message(ScanCheckInfo(request_id, media_path, **found.as_dict()))

    def _answer_dust_find(self, data: Any) -> None:
        """Look for the dust and scratches of one photo (engine feature dust_find) and answer
        with where they are; the mask is written where the request says. Runs on the reader
        thread, which only checks the request: the search runs on its own thread, so it never
        holds up another request and a `cancel_request` can stop it."""
        request_id = data.get("request_id") if isinstance(data, dict) else None
        request_id = request_id if isinstance(request_id, int) and request_id > 0 else 0
        try:
            validate_dust_find_request(data)
        except InvalidRequest as error:
            if request_id:
                send_message(DustFindFailed(request_id=request_id, error_message=str(error)))
            else:
                send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
            return
        self.dust_searches.start(data)

    def _answer_text_detect(self, data: Any) -> None:
        """Find the lines of text of one photo (engine feature text_detect) and answer with
        their corners, top to bottom. Runs on its own thread beside the main loop."""
        request_id = data.get("request_id") if isinstance(data, dict) else None
        request_id = (
            request_id
            if isinstance(request_id, int) and not isinstance(request_id, bool) and request_id > 0
            else 0
        )
        try:
            validate_text_detect_request(data)
        except InvalidRequest as error:
            if request_id:
                send_message(TextDetectFailed(request_id=request_id, error_message=str(error)))
            else:
                send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
            return
        self.text_searches.start(data)

    def _answer_find_stamps(self, data: Any) -> None:
        """Find date stamps and text lines on one photo (engine feature remove_find) off the main
        loop."""
        request_id = data.get("request_id") if isinstance(data, dict) else None
        request_id = (
            request_id
            if isinstance(request_id, int) and not isinstance(request_id, bool) and request_id > 0
            else 0
        )
        try:
            validate_find_stamps_request(data)
        except InvalidRequest as error:
            if request_id:
                send_message(FindStampsFailed(request_id=request_id, error_message=str(error)))
            else:
                send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
            return
        self.stamp_searches.start(data)

    def _answer_sequence_proxy(self, data: Any) -> None:
        """Build a low-res MP4 playback proxy for an image sequence off the main loop."""
        request_id = data.get("request_id") if isinstance(data, dict) else None
        request_id = (
            request_id
            if isinstance(request_id, int) and not isinstance(request_id, bool) and request_id > 0
            else 0
        )
        media_path = data.get("media_path") if isinstance(data, dict) else ""
        media_path = media_path if isinstance(media_path, str) else ""
        try:
            validate_sequence_proxy_request(data)
        except InvalidRequest as error:
            if request_id:
                send_message(
                    SequenceProxyFailed(
                        request_id=request_id,
                        media_path=media_path,
                        error_message=str(error),
                        cancelled=False,
                    )
                )
            else:
                send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
            return
        self.sequence_proxies.start(data)

    def _run_patch(self, data: dict) -> None:
        """One preview patch, run like a job: after the one before it, stopped by its own id."""
        patch_id = data.get("patch_id")
        patch_id = patch_id if isinstance(patch_id, str) and patch_id else ""
        try:
            validate_patch_request(data)
        except InvalidRequest as error:
            if patch_id:
                send_message(PatchFailed(patch_id=patch_id, error_message=str(error)))
            else:
                send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
            return
        if self.active_job_id is not None:
            send_message(
                PatchFailed(
                    patch_id=patch_id,
                    error_message="A job is already running.",
                    error_code="errors.worker.jobAlreadyRunning",
                )
            )
            return
        from localsr.worker.patch_preview import PatchCache, PatchRunner

        if self.patch_cache is None:
            self.patch_cache = PatchCache()
        self._activate_job(patch_id)
        try:
            PatchRunner(
                engine=self.engine,
                model_adapter=self.model_adapter,
                cancel_event=self.cancel_event,
                emit=send_message,
                cache=self.patch_cache,
                verify_temporal_bundle=self._verify_preview_bundle,
            ).run(patch_id, data)
        except InterruptedError:
            send_message(PatchCancelled(patch_id=patch_id))
        except Exception as error:  # noqa: BLE001 - a patch never ends the worker
            traceback.print_exc(file=sys.stderr)
            send_message(PatchFailed(patch_id=patch_id, error_message=str(error)))
        finally:
            self._deactivate_job(patch_id)
            self.model_adapter.release()

    def _model_token_for_path(self, model_path: Any) -> str | None:
        if not isinstance(model_path, str) or not model_path.strip():
            return None
        filename = os.path.basename(model_path)
        catalog_entry = CATALOG_BY_FILENAME.get(filename)
        if catalog_entry is not None:
            return catalog_entry.architecture or catalog_entry.model_id
        if os.path.isfile(model_path):
            inspect_fn = getattr(self.model_adapter, "inspect", None)
            if callable(inspect_fn):
                try:
                    info = inspect_fn(model_path)
                except (OSError, ValueError, RuntimeError, KeyError, ImportError):
                    return filename
                if getattr(info, "architecture", None):
                    return str(info.architecture)
        return filename

    def _models_from_image_data(self, item: dict[str, Any]) -> list[str]:
        models: list[str] = []
        stages = item.get("stages")
        has_stage_list = isinstance(stages, list) and len(stages) > 0
        if has_stage_list:
            for stage in stages:
                if not isinstance(stage, dict):
                    continue
                if stage.get("enabled") is False:
                    continue
                model_id = stage.get("model_id")
                model_path = stage.get("model_path")
                step_id = str(stage.get("step") or stage.get("step_id") or "").strip().lower()
                if isinstance(model_id, str) and model_id.strip():
                    models.append(model_id)
                elif isinstance(model_path, str) and model_path.strip():
                    token = self._model_token_for_path(model_path)
                    if token:
                        models.append(token)
                elif step_id in _GFX906_STEP_MODEL_HINTS:
                    models.append(_GFX906_STEP_MODEL_HINTS[step_id])
        if not has_stage_list or item.get("model_path"):
            token = self._model_token_for_path(item.get("model_path"))
            if token:
                models.append(token)
        return models

    def _gfx906_models_for_request(
        self, req_type: str, data: dict[str, Any]
    ) -> tuple[str | None, list[str]]:
        if req_type == "video_job_request":
            device = str(data.get("device") or "")
            model_kind = str(data.get("model_kind") or "spandrel_image").strip().lower()
            if model_kind in {"flashvsr", "seedvr2"}:
                return device, [model_kind]
            if model_kind != "spandrel_image":
                return device, [model_kind]
            models = self._models_from_image_data(data)
            if str(data.get("interpolation") or "off") != "off":
                models.append("rife")
            return device, models
        if req_type == "prepare_request":
            device = str(data.get("device") or "")
            model_kind = str(data.get("model_kind") or "").strip().lower()
            if model_kind in {"flashvsr", "seedvr2"}:
                return device, [model_kind]
            return device, self._models_from_image_data(data)
        if req_type == "job_request":
            return str(data.get("device") or ""), self._models_from_image_data(data)
        if req_type == "image_batch_request":
            jobs = data.get("jobs")
            if not isinstance(jobs, list) or not jobs:
                return None, []
            first_device = str(jobs[0].get("device") or "") if isinstance(jobs[0], dict) else ""
            models: list[str] = []
            for job in jobs:
                if isinstance(job, dict):
                    models.extend(self._models_from_image_data(job))
            return first_device, models
        if req_type == "patch_request":
            device = str(data.get("device") or "")
            model_kind = str(data.get("model_kind") or "").strip().lower()
            if model_kind in {"flashvsr", "seedvr2"}:
                return device, [model_kind]
            return device, self._models_from_image_data(data)
        if req_type == "edit_job_request":
            return str(data.get("device") or ""), [str(data.get("model_id") or "edit")]
        if req_type == "benchmark_request":
            device = str(data.get("device") or "")
            models = self._models_from_image_data(data)
            raw_models = data.get("models")
            if isinstance(raw_models, list):
                for entry in raw_models:
                    if isinstance(entry, dict):
                        token = entry.get("model_id") or self._model_token_for_path(
                            entry.get("model_path")
                        )
                        if token:
                            models.append(str(token))
                    elif isinstance(entry, str) and entry.strip():
                        models.append(entry)
            return device, models
        if req_type == "speed_probe_request":
            items = data.get("items")
            if not isinstance(items, list) or not items:
                return None, []
            first_device = str(items[0].get("device") or "") if isinstance(items[0], dict) else ""
            models = []
            for item in items:
                if isinstance(item, dict):
                    token = item.get("model_id") or self._model_token_for_path(
                        item.get("model_path")
                    )
                    if token:
                        models.append(str(token))
            return first_device, models
        return None, []

    def _gfx906_device_for_request(self, req_type: str, data: dict[str, Any]) -> str | None:
        if req_type == "image_batch_request":
            jobs = data.get("jobs")
            if isinstance(jobs, list) and jobs and isinstance(jobs[0], dict):
                return str(jobs[0].get("device") or "")
            return None
        if req_type == "speed_probe_request":
            items = data.get("items")
            if isinstance(items, list) and items and isinstance(items[0], dict):
                return str(items[0].get("device") or "")
            return None
        return str(data.get("device") or "")

    def _desired_gfx906_gemm_mode(self, msg: dict[str, Any]) -> str | None:
        if _USER_SET_MIOPEN_GEMM or os.environ.get(_GFX906_GEMM_ISOLATED_ENV) == "1":
            return None
        req_type = msg.get("type")
        data = msg.get("data")
        if req_type not in _GFX906_MODEL_REQUESTS or not isinstance(data, dict):
            return None
        if not target_device_is_gfx906(self._gfx906_device_for_request(str(req_type), data)):
            return None
        _device, models = self._gfx906_models_for_request(str(req_type), data)
        if models and all(model_allows_gfx906_gemm(m) for m in models):
            return "allow"
        return "disable"

    def _prepare_gfx906_gemm_for_request(self, msg: dict[str, Any]) -> bool:
        """Align process ``MIOPEN_DEBUG_CONV_GEMM`` with the request's models on gfx906.

        MIOpen caches ``MIOPEN_DEBUG_CONV_GEMM`` once per process. The first gfx906 model
        request sets (or leaves unset) the variable before MIOpen initializes and locks this
        worker to that mode. Subsequent requests with a different mode run in a fresh child
        worker process spawned with the required environment. Returns True when the request
        was handled (or skipped for an incompatible idle prepare).
        """
        desired = self._desired_gfx906_gemm_mode(msg)
        if desired is None:
            return False
        if self._gfx906_gemm_mode is None:
            if desired == "disable":
                os.environ[MIOPEN_GEMM_ENV] = "0"
            else:
                os.environ.pop(MIOPEN_GEMM_ENV, None)
            self._gfx906_gemm_mode = desired
            return False
        if self._gfx906_gemm_mode == desired:
            return False
        if msg.get("type") == "prepare_request":
            return True
        self.preparer.finish()
        self._release_lowlight_analyses()
        _release_adapter(self._model_adapter)
        _release_engine_under_pressure(self._engine)
        gc.collect()
        _flush_cuda_cache_if_loaded()
        self._run_isolated_gfx906_request(msg, desired)
        return True

    def _run_isolated_gfx906_request(self, msg: dict[str, Any], desired: str) -> None:
        """Run one request in a short-lived child worker with the required gfx906 GEMM env."""
        from localsr.core.child_processes import stop as stop_child
        from localsr.core.child_processes import track as track_child

        req_type = str(msg.get("type") or "")
        data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
        is_batch = req_type == "image_batch_request"
        expected_ids: list[str] = []
        if is_batch and isinstance(data.get("jobs"), list):
            seen_expected: set[str] = set()
            for item in data["jobs"]:
                if isinstance(item, dict):
                    item_id = str(item.get("job_id") or "")
                    if item_id and item_id not in seen_expected:
                        seen_expected.add(item_id)
                        expected_ids.append(item_id)
        else:
            raw_id = data.get("patch_id") if req_type == "patch_request" else data.get("job_id")
            if not raw_id:
                raw_id = data.get("job_id") or data.get("patch_id") or ""
            item_id = str(raw_id or "")
            if item_id:
                expected_ids.append(item_id)
        job_id = expected_ids[0] if expected_ids else ""
        outstanding_ids: list[str] = list(expected_ids)
        completed_ids: set[str] = set()
        unkeyed_terminal_seen = False

        cmd = [sys.executable]
        if not getattr(sys, "frozen", False):
            cmd += ["-m", "localsr.worker.server"]
        child_env = dict(os.environ)
        child_env[_GFX906_GEMM_ISOLATED_ENV] = "1"
        if desired == "disable":
            child_env[MIOPEN_GEMM_ENV] = "0"
        else:
            child_env.pop(MIOPEN_GEMM_ENV, None)

        send_message(
            LogMessage(
                level="info",
                message=(
                    f"Starting isolated gfx906 worker for {req_type} "
                    f"(MIOPEN_DEBUG_CONV_GEMM={'0' if desired == 'disable' else 'unset'})."
                ),
            )
        )
        if is_batch:
            self._early_batch_announced.clear()
            if expected_ids:
                self._activate_batch(expected_ids)
                with self.state_lock:
                    self.active_job_id = expected_ids[0]
        elif job_id:
            self._activate_job(job_id)

        proc: subprocess.Popen[str] | None = None
        done_event = threading.Event()
        request_sent_event = threading.Event()
        stdin_lock = threading.Lock()
        stdin_closed = False
        stderr_lines: list[str] = []
        stderr_thread: threading.Thread | None = None
        cancel_thread: threading.Thread | None = None
        launch_error: OSError | None = None
        comm_error: Exception | None = None

        def _write_stdin(payload: dict[str, Any]) -> None:
            with stdin_lock:
                if stdin_closed or proc is None or proc.stdin is None:
                    raise BrokenPipeError("Isolated gfx906 worker stdin is closed.")
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()

        def _close_stdin(*, send_shutdown: bool) -> None:
            nonlocal stdin_closed
            with stdin_lock:
                if stdin_closed or proc is None or proc.stdin is None:
                    return
                stdin_closed = True
                try:
                    if send_shutdown:
                        proc.stdin.write(
                            json.dumps({"type": "shutdown_request", "data": {}}) + "\n"
                        )
                        proc.stdin.flush()
                except (OSError, ValueError):
                    pass
                try:
                    proc.stdin.close()
                except (OSError, ValueError):
                    pass

        def _drain_stderr() -> None:
            assert proc is not None and proc.stderr is not None
            try:
                for line in proc.stderr:
                    stderr_lines.append(line.rstrip())
                    if len(stderr_lines) > 40:
                        del stderr_lines[:-40]
            except (OSError, ValueError):
                pass

        def _watch_cancel() -> None:
            forwarded_cancels: set[str] = set()
            while True:
                if self.shutdown_event.is_set():
                    try:
                        if proc is not None and proc.poll() is None:
                            proc.terminate()
                    except OSError:
                        pass
                    return
                if request_sent_event.is_set():
                    to_forward: list[dict[str, Any]] = []
                    with self.state_lock:
                        if is_batch:
                            pending_batch = [
                                cid
                                for cid in expected_ids
                                if cid in self.pending_cancel_job_ids
                                and cid not in forwarded_cancels
                            ]
                            for cid in pending_batch:
                                forwarded_cancels.add(cid)
                                cancel_data: dict[str, Any] = {"job_id": cid}
                                if self.pending_cancel_keep_partial.get(cid, False):
                                    cancel_data["keep_partial"] = True
                                if cid in self.pending_cancel_whole_batch:
                                    cancel_data["whole_batch"] = True
                                to_forward.append({"type": "cancel_request", "data": cancel_data})
                            if (
                                not pending_batch
                                and self.cancel_event.is_set()
                                and job_id
                                and job_id not in forwarded_cancels
                            ):
                                forwarded_cancels.add(job_id)
                                cancel_data = {"job_id": job_id, "whole_batch": True}
                                if self.active_cancel_keep_partial:
                                    cancel_data["keep_partial"] = True
                                to_forward.append({"type": "cancel_request", "data": cancel_data})
                        elif (
                            job_id
                            and job_id not in forwarded_cancels
                            and (
                                self.cancel_event.is_set() or job_id in self.pending_cancel_job_ids
                            )
                        ):
                            forwarded_cancels.add(job_id)
                            cancel_data = {"job_id": job_id}
                            keep_partial = self.pending_cancel_keep_partial.get(
                                job_id, self.active_cancel_keep_partial
                            )
                            if keep_partial:
                                cancel_data["keep_partial"] = True
                            to_forward.append({"type": "cancel_request", "data": cancel_data})
                    for cancel_msg in to_forward:
                        try:
                            _write_stdin(cancel_msg)
                        except (OSError, ValueError):
                            return
                if done_event.wait(0.05):
                    return

        try:
            try:
                proc = track_child(
                    subprocess.Popen(
                        cmd,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        env=child_env,
                        bufsize=1,
                    )
                )
            except OSError as error:
                launch_error = error
            else:
                stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
                cancel_thread = threading.Thread(target=_watch_cancel, daemon=True)
                stderr_thread.start()
                cancel_thread.start()

                assert proc.stdout is not None and proc.stdin is not None
                try:
                    for raw_line in proc.stdout:
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            parsed = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(parsed, dict):
                            continue
                        msg_type = parsed.get("type")
                        if msg_type == "worker_ready":
                            if not request_sent_event.is_set():
                                _write_stdin(msg)
                                request_sent_event.set()
                            continue
                        if msg_type == "result_picture_ready":
                            continue
                        if msg_type in _ISOLATED_TERMINAL_TYPES:
                            msg_data = parsed.get("data")
                            terminal_id = ""
                            if isinstance(msg_data, dict):
                                raw_tid = (
                                    msg_data.get("patch_id")
                                    if str(msg_type).startswith("patch_")
                                    else msg_data.get("job_id")
                                )
                                if isinstance(raw_tid, str):
                                    terminal_id = raw_tid
                            if expected_ids:
                                if terminal_id and terminal_id in completed_ids:
                                    continue
                                with print_lock:
                                    sys.stdout.write(line + "\n")
                                    sys.stdout.flush()
                                if terminal_id and terminal_id in outstanding_ids:
                                    outstanding_ids.remove(terminal_id)
                                    completed_ids.add(terminal_id)
                                    if not outstanding_ids:
                                        break
                            else:
                                if unkeyed_terminal_seen:
                                    continue
                                with print_lock:
                                    sys.stdout.write(line + "\n")
                                    sys.stdout.flush()
                                unkeyed_terminal_seen = True
                                break
                            continue
                        with print_lock:
                            sys.stdout.write(line + "\n")
                            sys.stdout.flush()
                except (OSError, ValueError) as error:
                    comm_error = error
        finally:
            done_event.set()
            if proc is not None:
                all_done = (not outstanding_ids) if expected_ids else unkeyed_terminal_seen
                clean_shutdown = (
                    all_done and comm_error is None and not self.shutdown_event.is_set()
                )
                _close_stdin(send_shutdown=clean_shutdown)
                try:
                    if comm_error is not None or self.shutdown_event.is_set():
                        if proc.poll() is None:
                            stop_child(proc, grace=5.0)
                        else:
                            proc.wait(timeout=5.0)
                    else:
                        wait_timeout = 15.0 if clean_shutdown else 2.0
                        try:
                            proc.wait(timeout=wait_timeout)
                        except subprocess.TimeoutExpired:
                            stop_child(proc, grace=5.0)
                except OSError:
                    pass
            if stderr_thread is not None:
                stderr_thread.join(timeout=2.0)
            if cancel_thread is not None:
                cancel_thread.join(timeout=2.0)
            if proc is not None:
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except (OSError, ValueError):
                            pass
            if is_batch:
                self._early_batch_announced.clear()
                if expected_ids:
                    self._deactivate_batch(expected_ids)
            elif job_id:
                self._deactivate_job(job_id)

        missing_ids = (
            list(outstanding_ids) if expected_ids else ([] if unkeyed_terminal_seen else [""])
        )
        if missing_ids:
            if launch_error is not None:
                detail = f"Isolated gfx906 worker failed to start ({launch_error})."
            else:
                parts: list[str] = []
                if comm_error is not None:
                    parts.append(str(comm_error))
                if stderr_lines:
                    parts.append(" | ".join(stderr_lines[-5:]))
                if not parts:
                    code = proc.returncode if proc is not None else None
                    parts.append(f"exit code {code}")
                detail = f"Isolated gfx906 worker exited before finishing ({'; '.join(parts)})."
            for missing_id in missing_ids:
                if req_type == "patch_request" and missing_id:
                    send_message(PatchFailed(patch_id=missing_id, error_message=detail))
                elif req_type == "benchmark_request" and missing_id:
                    send_message(BenchmarkFailed(job_id=missing_id, error_message=detail))
                elif req_type == "speed_probe_request" and missing_id:
                    send_message(SpeedProbeDone(job_id=missing_id, items=0, error_message=detail))
                elif missing_id:
                    send_message(JobFailed(job_id=missing_id, error_message=detail))
                else:
                    send_message(LogMessage(level="error", message=detail))

    def _restart_if_required(self) -> None:
        """After a lost device, exit as soon as the failure is reported. Freeing the sessions
        of a lost device can hang, and the desktop app restarts a worker that exits."""
        if not self.restart_after_job:
            return
        send_message(
            LogMessage(
                level="error",
                message="The GPU device was lost; restarting the engine to recover it.",
            )
        )
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(DEVICE_LOST_EXIT_CODE)

    def _release_lowlight_analyses(self) -> None:
        """Drop Low light's analyses of whole photos (about 110 MB each at 12 MP), Reflections'
        tiles and the decoded photo (72 MB at 24 MP) that the preview patches kept: a job or the
        idle release wants the memory."""
        if self.patch_cache is not None:
            self.patch_cache.release_temporal()
            self.patch_cache.lowlight.clear()
            self.patch_cache.dereflect.clear()
            self.patch_cache.remove_fills.clear()
            self.patch_cache.source = None

    def _release_patch_colour(self) -> None:
        """Drop the Colour model the preview patches kept loaded and Low light's analyses of
        whole photos; nothing is loaded for a worker that never ran a Colour patch, and then the
        engine is not even built."""
        self._release_lowlight_analyses()
        if self.patch_cache is None or self.patch_cache.colour_model is None:
            return
        from localsr.worker.patch_preview import release_resident_colour

        release_resident_colour(self.engine, self.patch_cache)
        gc.collect()

    def _note_activity(self) -> None:
        self._idle_since = None
        self._idle_released = False

    def _has_heavy_loaded_model(self) -> bool:
        engine = self._engine
        if engine is None:
            return False
        backends = getattr(engine, "_loaded_backend_ids", None)
        if not isinstance(backends, dict):
            return False
        return any(
            isinstance(backend, str) and backend.startswith(_HEAVY_BACKEND_PREFIXES)
            for backend in backends.values()
        )

    def _release_when_idle(self, now: float) -> None:
        if self._idle_released:
            return
        heavy = self._has_heavy_loaded_model()
        if heavy:
            try:
                snap = _memory_snapshot("cpu")
            except Exception:  # noqa: BLE001
                snap = {}
            if snap.get("system_memory_pressure_level", "low") != "low":
                self._do_idle_release()
                return
        if self._idle_since is None:
            self._idle_since = now
            return
        limit = HEAVY_IDLE_RELEASE_SECONDS if heavy else IDLE_RELEASE_SECONDS
        if now - self._idle_since < limit:
            return
        self._do_idle_release()

    def _do_idle_release(self) -> None:
        self._idle_released = True
        self.preparer.finish()
        self._release_lowlight_analyses()
        _release_adapter(self._model_adapter)
        _release_engine_under_pressure(self._engine)
        gc.collect()
        torch = sys.modules.get("torch")
        if torch is not None:
            from localsr.core.hardware import mps_usable

            if mps_usable():
                torch.mps.empty_cache()
            elif torch.cuda.is_available():
                torch.cuda.empty_cache()
        send_message(
            ModelPrepareProgress(
                model_id="",
                phase="skipped",
                progress=0.0,
                message="released",
                install_prepare=False,
            )
        )

    def run(self):
        reader_thread = threading.Thread(target=self.reader_thread_func, daemon=True)
        reader_thread.start()
        # The MLX check runs a child process (0.1 s, longer for a frozen engine); it starts
        # now, so it runs while the host answers worker_ready, not after its handshake.
        from localsr.core.video_engines import start_mlx_check

        start_mlx_check()

        send_message(WorkerReady())
        send_message(LogMessage(level="info", message="Worker started and ready."))
        # Start media probes after WorkerReady so they overlap handshake + Torch import
        # without delaying readiness.
        from localsr.core.media_bridge import start_media_probe

        start_media_probe()

        while self.running:
            try:
                msg = self.message_queue.get(timeout=1.0)
                self._note_activity()
                req_type = msg.get("type")
                data = msg.get("data", {})

                if req_type == "shutdown_request":
                    self.shutdown_event.set()
                    self._capabilities_answered.set()
                    self.running = False
                    break
                announced_job = False
                if req_type == "job_request" and isinstance(data, dict):
                    announced_job = self._finish_prepare_for_job(data)
                elif req_type == "image_batch_request" and isinstance(data, dict):
                    self._finish_prepare_for_batch(data)
                elif req_type == "video_job_request" and isinstance(data, dict):
                    if not _accepts(data, validate_video_job):
                        continue
                    if self.active_job_id is not None:
                        send_message(
                            JobFailed(
                                job_id=data["job_id"],
                                error_message="A job is already running.",
                                error_code="errors.worker.jobAlreadyRunning",
                            )
                        )
                        continue
                    if self._prepare_gfx906_gemm_for_request(msg):
                        continue
                    self._run_video_request(data)
                    continue
                elif req_type not in LIGHT_REQUESTS:
                    # The engine's models are this request's alone from here on.
                    self.preparer.finish(self._prepared_for(data))

                if not isinstance(data, dict):
                    send_message(
                        LogMessage(
                            level="error",
                            message=f"Protocol error: the {req_type} request has no data object.",
                        )
                    )
                    continue

                if req_type in JOB_REQUESTS:
                    self._release_lowlight_analyses()

                if req_type in _GFX906_MODEL_REQUESTS and self._prepare_gfx906_gemm_for_request(
                    msg
                ):
                    continue

                if req_type == "handshake_request":
                    timing_clock_received_ns = timing_now_ns()
                    requested_version = int(data.get("protocol_version", 0))
                    if not MIN_PROTOCOL_VERSION <= requested_version <= PROTOCOL_VERSION:
                        send_message(
                            ProtocolError(
                                code="unsupported_protocol",
                                message=(
                                    f"Protocol {requested_version} is not supported; "
                                    f"this engine accepts {MIN_PROTOCOL_VERSION} through "
                                    f"{PROTOCOL_VERSION}."
                                ),
                            )
                        )
                        continue
                    features, video_engines = _handshake_lists()
                    send_message(
                        EngineInfo(
                            protocol_version=PROTOCOL_VERSION,
                            minimum_protocol_version=MIN_PROTOCOL_VERSION,
                            engine_id="localsr.pytorch-spandrel",
                            engine_version=__version__,
                            features=features,
                            model_formats=[".safetensors", ".pth", ".pt", ".ckpt"],
                            video_engines=video_engines,
                            timing_clock_received_ns=timing_clock_received_ns,
                            timing_clock_sent_ns=timing_now_ns(),
                        )
                    )
                    self._start_warmup()

                elif req_type == "capabilities_request":
                    from localsr.core.hardware import get_capability_report

                    report = get_capability_report()
                    self.last_capabilities = report
                    self.engine.available_devices = list(report.get("devices") or [])
                    send_message(CapabilitiesInfo(**report))
                    self._capabilities_answered.set()

                elif req_type == "clear_device_crash_request":
                    from localsr.core.gpu_guard import CrashNotes, gate_cache_directory
                    from localsr.core.hardware import (
                        device_persistent_identity,
                        get_capability_report,
                    )

                    device_id = str(data.get("device_id") or "").strip()
                    family = data.get("family")
                    family_str = (
                        str(family).strip() if isinstance(family, str) and family.strip() else None
                    )
                    if device_id:
                        dev_identity = device_persistent_identity(
                            device_id, self.engine.available_devices
                        )
                        CrashNotes(gate_cache_directory()).clear_device(
                            device_id,
                            family=family_str,
                            all_families=family_str is None,
                            device_identity=dev_identity,
                        )
                        cleared_ids = {device_id}
                        if dev_identity:
                            cleared_ids.update(
                                str(entry.get("id"))
                                for entry in self.engine.available_devices
                                if isinstance(entry, dict) and entry.get("identity") == dev_identity
                            )
                        self.engine._announced_auto_skips = {
                            entry
                            for entry in self.engine._announced_auto_skips
                            if entry[0] not in cleared_ids
                        }
                    report = get_capability_report()
                    self.last_capabilities = report
                    self.engine.available_devices = list(report.get("devices") or [])
                    send_message(CapabilitiesInfo(**report))
                    self._capabilities_answered.set()

                elif req_type == "preview_request":
                    self.result_previews.submit(data)

                elif req_type == "edit_memory_preview_request":
                    from localsr.core.image_edit import preview_edits

                    request_id = str(data.get("request_id", ""))
                    device = str(data.get("device", ""))
                    try:
                        results = preview_edits(
                            device,
                            data["candidates"],
                            runtime_path=str(data.get("runtime_path") or ""),
                        )
                    except (OSError, ValueError, TypeError, KeyError) as error:
                        send_message(
                            LogMessage(
                                level="warning", message=f"Could not check edit memory: {error}"
                            )
                        )
                        results = []
                    send_message(EditMemoryPreview(request_id, device, results))

                elif req_type == "model_speeds_request":
                    self._answer_model_speeds(data)

                elif req_type == "photo_plan_request":
                    self._answer_photo_plan(data)

                elif req_type == "patch_request":
                    self._run_patch(data)

                elif req_type == "scan_check_request":
                    self._answer_scan_check(data)

                elif req_type == "plan_preview_request":
                    self._answer_plan_preview(data)

                elif req_type == "patch_release":
                    # The preview patch was switched off: its Colour model goes back.
                    self._release_patch_colour()

                elif req_type == "media_probe_request":
                    self._answer_media_probe(data)

                elif req_type == "cancel_request":
                    # The reader has already signalled an active or queued job.
                    # Once this ordered message reaches the main loop with no
                    # matching active job, its pending marker can be discarded.
                    requested_job_id = str(data.get("job_id") or "")
                    with self.state_lock:
                        if requested_job_id != self.active_job_id:
                            self.pending_cancel_job_ids.discard(requested_job_id)
                            self.pending_cancel_keep_partial.pop(requested_job_id, None)
                            self.pending_cancel_whole_batch.discard(requested_job_id)
                    _release_recover_cache(self._engine)

                elif req_type == "image_batch_request":
                    self._run_image_batch(data.get("jobs"))

                elif req_type == "prepare_request":
                    if not _accepts(data, validate_prepare_request):
                        continue
                    with self.state_lock:
                        busy = self.active_job_id is not None or self.shutdown_event.is_set()
                    if not busy:
                        self.preparer.start(data)

                elif req_type == "job_request":
                    if not announced_job:
                        if not _accepts(data, validate_image_job):
                            continue
                        if self.active_job_id is not None:
                            send_message(
                                JobFailed(
                                    job_id=data["job_id"],
                                    error_message="A job is already running.",
                                    error_code="errors.worker.jobAlreadyRunning",
                                )
                            )
                            continue
                    self._run_image_job(data, announced=announced_job)

                elif req_type == "edit_job_request":
                    if not _accepts(data, validate_edit_job):
                        continue
                    job_id = str(data.get("job_id") or "")
                    self._activate_job(job_id)
                    from localsr.core.image_edit import EditPlanChanged, run_edit_job

                    try:
                        # Restoration caches and native Qwen weights must never coexist.
                        _release_adapter(self._model_adapter, clear_metadata=True)
                        _release_engine_under_pressure(self._engine)
                        gc.collect()
                        import torch

                        from localsr.core.hardware import mps_usable

                        if torch.cuda.is_available():
                            torch.cuda.empty_cache()
                        elif mps_usable():
                            torch.mps.empty_cache()
                        send_message(JobStarted(job_id=job_id))
                        data = self._resolve_automatic_request_device(data)
                        run_edit_job(data, self.cancel_event, send_message)
                    except EditPlanChanged as error:
                        send_message(
                            JobFailed(
                                job_id=job_id, error_message=str(error), edit_plan_changed=True
                            )
                        )
                    except InterruptedError:
                        send_message(JobCancelled(job_id=job_id))
                    except Exception as error:  # Process boundary keeps the queue alive.
                        traceback.print_exc(file=sys.stderr)
                        send_message(
                            JobFailed(
                                job_id=job_id,
                                **failure_fields(error, data.get("output_path"), edit_request=data),
                            )
                        )
                    finally:
                        self._deactivate_job(job_id)
                        _flush_cuda_cache_if_loaded()

                elif req_type == "benchmark_request":
                    try:
                        validate_benchmark_request(data)
                    except InvalidRequest as error:
                        benchmark_id = usable_job_id(data)
                        if benchmark_id:
                            send_message(
                                BenchmarkFailed(job_id=benchmark_id, error_message=str(error))
                            )
                        else:
                            send_message(
                                LogMessage(level="error", message=f"Protocol error: {error}")
                            )
                        continue
                    if self.active_job_id is not None:
                        send_message(
                            BenchmarkFailed(
                                job_id=str(data.get("job_id") or ""),
                                error_message="The inference worker is already busy.",
                                error_code="errors.worker.busy",
                            )
                        )
                        continue

                    job_id = str(data.get("job_id") or "")
                    self._activate_job(job_id)
                    try:
                        self._run_benchmark(job_id, data)
                    except InterruptedError:
                        send_message(BenchmarkCancelled(job_id=job_id))
                    except Exception as error:  # noqa: BLE001
                        traceback.print_exc(file=sys.stderr)
                        self.restart_after_job = _note_device_lost(
                            error, self._active_execution_device(data.get("device"))
                        )
                        send_message(
                            BenchmarkFailed(
                                job_id=job_id,
                                error_message=str(error),
                                restart_required=self.restart_after_job,
                            )
                        )
                        self._restart_if_required()
                    finally:
                        self._deactivate_job(job_id)
                        _release_adapter(self.model_adapter)
                        _release_engine_under_pressure(self.engine)
                        _flush_cuda_cache_if_loaded()

                elif req_type == "speed_probe_request":
                    self._handle_speed_probe(data)

            except queue.Empty:
                self._release_when_idle(time.monotonic())
                continue
            except KeyboardInterrupt:
                break
            # Keep the long-lived worker responsive after an unexpected request.
            except Exception as e:  # noqa: BLE001
                send_message(LogMessage(level="error", message=f"Worker loop error: {e}"))

        # A prepare stops within a step; one still running then is in native code (main()).
        self.preparer.finish(timeout=PREPARE_EXIT_SECONDS)
        _release_recover_cache(self._engine)
        self.result_previews.close()
        self.compare_regions.close()
        self.diagnosis.close()

    def _prepare_compile_step(self):
        """The prepare's Core ML step, which a photo for its model does not wait for."""
        step = getattr(self.preparer, "compile_step", None)
        return step() if callable(step) else contextlib.nullcontext()

    def _photo_skips_compile(self, key: tuple | None) -> None:
        skip = getattr(self.preparer, "photo_skips_compile", None)
        if callable(skip):
            skip(key)

    def _finish_prepare_for_job(self, data: dict) -> bool:
        key = self._prepared_for(data)
        wait_for = getattr(self.preparer, "wait_for", None)
        if self.active_job_id is not None or not callable(wait_for):
            self.preparer.finish(key)
            return False
        try:
            validate_image_job(data)
        except InvalidRequest:
            self.preparer.finish(key)
            return False
        job_id = str(data["job_id"])
        announced = False

        def on_wait() -> None:
            nonlocal announced
            self._activate_job(job_id)
            send_message(JobStarted(job_id=job_id))
            announced = True

        with wait_for(
            key,
            on_wait,
            lambda message: send_message(EngineStatus(job_id=job_id, message=message)),
        ):
            self._photo_skips_compile(key)
            self.preparer.finish(key)
        return announced

    def _finish_prepare_for_batch(self, data: dict) -> None:
        self._early_batch_announced.clear()
        key = self._prepared_for(data)
        jobs = data.get("jobs")
        wait_for = getattr(self.preparer, "wait_for", None)
        if (
            not isinstance(jobs, list)
            or not 2 <= len(jobs) <= MAX_BATCH_PHOTOS
            or not callable(wait_for)
        ):
            self.preparer.finish(key)
            return
        ids: list[str] = []
        for job in jobs:
            job_id = usable_job_id(job) if isinstance(job, dict) else ""
            if not job_id:
                self.preparer.finish(key)
                return
            try:
                validate_image_job(job)
            except InvalidRequest:
                self.preparer.finish(key)
                return
            ids.append(job_id)
        if len(set(ids)) != len(ids):
            self.preparer.finish(key)
            return
        first_id = ids[0]

        def on_wait() -> None:
            self._activate_batch(ids)
            send_message(JobStarted(job_id=first_id))
            self._early_batch_announced.add(first_id)

        with wait_for(
            key,
            on_wait,
            lambda message: send_message(EngineStatus(job_id=first_id, message=message)),
        ):
            self._photo_skips_compile(key)
            self.preparer.finish(key)

    def _run_video_request(self, data: dict) -> None:
        """One validated video job: preparation handoff, activation, checkpoint policy and
        unconditional deactivation with one terminal result."""
        job_id = str(data["job_id"])
        adapter = None
        previous_checkpoint_policy = False
        previous_approved_checkpoint = None
        try:
            announced_video = self._finish_prepare_for_video(data, validated=True)
            if not announced_video:
                self._activate_job(job_id)
                send_message(JobStarted(job_id=job_id))
            self._release_lowlight_analyses()
            candidate = self.model_adapter
            previous_checkpoint_policy = getattr(candidate, "allow_unverified_checkpoints", False)
            previous_approved_checkpoint = getattr(candidate, "approved_checkpoint", None)
            adapter = candidate
            digest = data.get("approved_checkpoint_sha256")
            adapter.approved_checkpoint = (data["model_path"], digest) if digest else None
            requested_checkpoint_policy = data.get("allow_unverified_checkpoint")
            adapter.allow_unverified_checkpoints = (
                previous_checkpoint_policy
                if requested_checkpoint_policy is None
                else bool(requested_checkpoint_policy)
            )
            self._check_approved_checkpoint(data)
            engine = self.engine
            engine.speed_mode = speed_mode_of(data)
            try:
                data = self._resolve_automatic_request_device(data)
                self._run_video_job(job_id, data)
            finally:
                engine.speed_mode = BALANCED
        except InterruptedError:
            send_message(JobCancelled(job_id=job_id))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            self.restart_after_job = _note_device_lost(
                e, self._active_execution_device(data.get("device"))
            )
            if self._engine is not None:
                _release_engine_under_pressure(self._engine)
            send_message(
                JobFailed(
                    job_id=job_id,
                    restart_required=self.restart_after_job,
                    **failure_fields(e, data.get("output_video_path"), video_request=data),
                )
            )
            self._restart_if_required()
        finally:
            self._deactivate_job(job_id)
            if adapter is not None:
                adapter.release()
                adapter.allow_unverified_checkpoints = previous_checkpoint_policy
                adapter.approved_checkpoint = previous_approved_checkpoint
            # Exception frames and per-frame tensors have been released;
            # return their cached allocations to other applications too.
            try:
                import torch

                from localsr.core.hardware import mps_usable

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                elif mps_usable():
                    torch.mps.empty_cache()
            except RuntimeError:
                pass

    def _finish_prepare_for_video(self, data: dict, *, validated: bool = False) -> bool:
        if not validated:
            try:
                validate_video_job(data)
            except InvalidRequest:
                return False
        key = self._prepared_for(data)
        wait_for = getattr(self.preparer, "wait_for", None)
        if self.active_job_id is not None or not callable(wait_for):
            self.preparer.finish(key)
            return False
        job_id = usable_job_id(data) or ""
        if not job_id:
            self.preparer.finish(key)
            return False
        announced = False

        def on_wait() -> None:
            nonlocal announced
            self._activate_job(job_id)
            send_message(JobStarted(job_id=job_id))
            announced = True

        with wait_for(
            key,
            on_wait,
            lambda message: send_message(EngineStatus(job_id=job_id, message=message)),
        ):
            self.preparer.finish(key)
        return announced

    def _prepared_for(self, data: Any) -> tuple | None:
        """The prepare a request may wait for (``request_key``): none for a job asked to stop
        before it started, or while the engine shuts down."""
        jobs = data.get("jobs") if isinstance(data, dict) else None
        job = jobs[0] if isinstance(jobs, list) and jobs else data
        job_id = job.get("job_id") if isinstance(job, dict) else None
        with self.state_lock:
            if self.shutdown_event.is_set() or (
                isinstance(job_id, str) and job_id in self.pending_cancel_job_ids
            ):
                return None
        return request_key(data)

    def _handle_speed_probe(self, data: Any) -> None:
        """One speed probe, in the job slot: refused while the worker is busy, never a download."""
        job_id = usable_job_id(data) or ""
        try:
            validate_speed_probe_request(data)
        except InvalidRequest as error:
            if job_id:
                send_message(SpeedProbeDone(job_id=job_id, items=0, error_message=str(error)))
            else:
                send_message(LogMessage(level="error", message=f"Protocol error: {error}"))
            return
        if self.active_job_id is not None:
            send_message(
                SpeedProbeDone(
                    job_id=job_id, items=0, error_message="The inference worker is already busy."
                )
            )
            return
        self._activate_job(job_id)
        try:
            WorkerServer._run_speed_probe(self, job_id, data)
        except Exception as error:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            self.restart_after_job = _note_device_lost(
                error, self._active_execution_device(data.get("device"))
            )
            send_message(
                SpeedProbeDone(
                    job_id=job_id,
                    items=getattr(error, "items_sent", 0),
                    error_message=str(error),
                    restart_required=self.restart_after_job,
                )
            )
            self._restart_if_required()
        finally:
            self._deactivate_job(job_id)
            _release_adapter(self.model_adapter)
            _release_engine_under_pressure(self.engine)

    def _resolve_probe_item(self, item) -> str:
        """The place of a catalog model's file (or bundle) for a probe item, after checking it
        is the library's own copy. A model that is not there is a FileNotFoundError."""
        import localsr.core.kandinsky_sr as kandinsky_sr
        from localsr.core.speed_probe import NotTimed

        if item.kind == "kandinsky":
            photo = kandinsky_sr.photo_model(item.model_id)
            if photo is None:
                raise NotTimed("This is not a Kandinsky model of the library.")
            try:
                return str(
                    kandinsky_sr.verify_bundle(
                        photo, item.bundle, cancel_event=self.cancel_event, store=self.model_store
                    )
                )
            except ValueError as error:
                raise NotTimed(str(error)) from error
        model = CATALOG_BY_ID.get(item.model_id)
        if model is None:
            raise NotTimed("Only models of the library are timed.")
        try:
            supplied = Path(item.path).resolve(strict=True)
            expected = self.model_store.path_for(model).resolve(strict=True)
        except OSError as error:
            raise FileNotFoundError(item.path) from error
        if supplied != expected:
            raise NotTimed("The file is not the library's copy of this model.")
        if not self.model_store.is_installed(model):
            raise NotTimed("The file failed its check against the library. Download it again.")
        return str(expected)

    def _run_speed_probe(self, job_id: str, data: dict) -> None:
        import localsr.core.speed_probe as speed_probe

        items = [speed_probe.ProbeItem.from_request(entry) for entry in data["items"]]
        sent, cancelled = speed_probe.run_speed_probe(
            items,
            job_id,
            engine=self.engine,
            model_adapter=self.model_adapter,
            resolve=lambda item: WorkerServer._resolve_probe_item(self, item),
            kandinsky=speed_probe.EngineKandinsky(
                self.engine, self.cancel_event, self.engine.status_callback
            ),
            cancel_event=self.cancel_event,
            send_item=lambda row: send_message(SpeedProbeItem(**row)),
            fatal=_device_lost,
        )
        send_message(SpeedProbeDone(job_id=job_id, items=sent, cancelled=cancelled))

    def _run_benchmark(self, job_id: str, data: dict) -> None:
        """Authenticate and execute the fixed, production-path benchmark."""
        from localsr.core.benchmark import (
            MEASURED_FRAME_COUNT,
            WARMUP_COUNT,
            WORKLOAD_MODEL_ID,
            WORKLOAD_VERSION,
            run_benchmark,
        )

        # Benchmark scores describe the PyTorch device path; a first-use Core
        # ML conversion inside the warm-up would also distort them.
        self.engine.neural_engine_enabled = False
        self.engine.status_callback = None
        workload = str(data.get("workload") or "v1")
        if workload == "v4":
            WorkerServer._run_benchmark_v4(self, job_id, data)
            return
        if workload == "v2":
            WorkerServer._run_benchmark_v2(self, job_id, data)
            return
        if workload == "v3":
            WorkerServer._run_benchmark_v3(self, job_id, data)
            return

        requested_model_id = str(data.get("model_id") or "")
        if requested_model_id != WORKLOAD_MODEL_ID:
            raise ValueError(
                f"{WORKLOAD_VERSION} requires the trusted {WORKLOAD_MODEL_ID} checkpoint."
            )
        model, expected = WorkerServer._verify_benchmark_model(self, WORKLOAD_MODEL_ID, data)

        send_message(
            BenchmarkStarted(
                job_id=job_id,
                workload_version=WORKLOAD_VERSION,
                warmup_count=WARMUP_COUNT,
                measured_frame_count=MEASURED_FRAME_COUNT,
            )
        )
        info = self.model_adapter.inspect(str(expected))

        def progress(completed: int, total: int) -> None:
            send_message(
                BenchmarkProgress(
                    job_id=job_id,
                    completed_frames=completed,
                    total_frames=total,
                    percentage=min(99.0, completed / max(1, total) * 100.0),
                )
            )

        result = run_benchmark(
            engine=self.engine,
            model_info=info,
            model_path=str(expected),
            model_name=model.name,
            device=str(data.get("device") or "cpu"),
            cancel_event=self.cancel_event,
            progress_callback=progress,
        )
        send_message(BenchmarkCompleted(job_id=job_id, result=result.to_dict()))

    def _run_benchmark_v2(self, job_id: str, data: dict) -> None:
        """Run the fixed v2 scenes on exactly the requested device."""
        from localsr.core.benchmark_v2 import (
            SCENES as V2_SCENES,
        )
        from localsr.core.benchmark_v2 import (
            WORKLOAD_MODEL_ID as V2_MODEL_ID,
        )
        from localsr.core.benchmark_v2 import (
            WORKLOAD_VERSION as V2_WORKLOAD_VERSION,
        )
        from localsr.core.benchmark_v2 import (
            StageUpdate,
            aggregate_v2,
            run_device_phase,
        )
        from localsr.core.hardware import get_capability_report

        requested_model_id = str(data.get("model_id") or "")
        if requested_model_id != V2_MODEL_ID:
            raise ValueError(
                f"{V2_WORKLOAD_VERSION} requires the trusted {V2_MODEL_ID} checkpoint."
            )
        _, expected = WorkerServer._verify_benchmark_model(self, V2_MODEL_ID, data)

        devices = get_capability_report()["devices"]
        requested_device = str(data.get("device") or "cpu")
        ordered = [device for device in devices if device["id"] == requested_device]
        if not ordered:
            raise ValueError(f"Benchmark device {requested_device!r} is unavailable.")
        stages_per_device = len(V2_SCENES) + 2
        total_phases = len(ordered) * stages_per_device
        send_message(
            BenchmarkStarted(
                job_id=job_id,
                workload_version=V2_WORKLOAD_VERSION,
                warmup_count=0,
                measured_frame_count=total_phases,
            )
        )
        info = self.model_adapter.inspect(str(expected))

        started_at = time.monotonic()
        device_results: list[dict] = []
        max_pct = [0.0]
        for device_index, device in enumerate(ordered):
            if self.cancel_event.is_set():
                raise InterruptedError("benchmark cancelled")
            device_id = str(device["id"])

            def stage_progress(
                update: StageUpdate,
                *,
                current_device_index: int = device_index,
                current_device_id: str = device_id,
            ) -> None:
                stage_index = current_device_index * stages_per_device + update.stage_index
                raw_pct = (stage_index + update.fraction) / max(1, total_phases) * 100.0
                percentage = max(max_pct[0], min(99.0, raw_pct))
                max_pct[0] = percentage
                # Older hosts read this aggregate event; current hosts read the v2 envelope below.
                send_message(
                    BenchmarkProgress(
                        job_id=job_id,
                        completed_frames=stage_index,
                        total_frames=total_phases,
                        percentage=percentage,
                        stage=update.stage,
                    )
                )
                common = {
                    "job_id": job_id,
                    "device": current_device_id,
                    "stage": update.stage,
                    "stage_index": stage_index + 1,
                    "stage_count": total_phases,
                    "percentage": percentage,
                }
                if update.event == "started":
                    send_message(BenchmarkStageStarted(**common))
                elif update.event == "progress":
                    send_message(
                        BenchmarkStageProgress(
                            **common,
                            completed_units=update.completed_units,
                            total_units=update.total_units,
                        )
                    )
                else:
                    send_message(BenchmarkStageCompleted(**common))

            def render_tile(scene, phase, tile, pixels, done, count, width, height, size):
                # Only the untimed per-scene warm-up supplies this callback.
                # Each square contains that tile's real model output.
                send_message(
                    BenchmarkTile(
                        job_id=job_id,
                        device=requested_device,
                        scene_id=scene.scene_id,
                        phase=phase,
                        completed_tiles=done,
                        total_tiles=count,
                        output_x=tile.out_x if tile else 0,
                        output_y=tile.out_y if tile else 0,
                        output_width=tile.out_w if tile else 0,
                        output_height=tile.out_h if tile else 0,
                        image_width=width,
                        image_height=height,
                        active_tile_size=size,
                        jpeg_base64=_encode_chw_jpeg(pixels, 192) if pixels is not None else "",
                    )
                )

            phase = run_device_phase(
                engine=self.engine,
                model_info=info,
                model_path=str(expected),
                device_id=device_id,
                device_name=str(device.get("name") or device_id),
                device_type=str(device.get("type") or device_id),
                scenes=V2_SCENES,
                cancel_event=self.cancel_event,
                progress_callback=stage_progress,
                preview_callback=lambda render: send_message(
                    BenchmarkPreview(job_id=job_id, render=render)
                ),
                tile_callback=render_tile,
            )
            device_results.append(phase.to_dict())

        result = aggregate_v2(device_results, time.monotonic() - started_at)
        send_message(BenchmarkCompleted(job_id=job_id, result=result.to_dict()))

    def _run_benchmark_v4(self, job_id: str, data: dict) -> None:
        """Run localsr-benchmark-v4 (synthetic workloads, nothing to download) on every device,
        then, when asked (``estimate_all``), the unscored architecture sweep."""
        import localsr.core.benchmark_v4 as benchmark_v4
        import localsr.core.benchmark_v4_spec as spec
        from localsr.core.hardware import get_capability_report

        capabilities = get_capability_report()
        devices = benchmark_v4.enumerate_benchmark_devices(capabilities)
        sweep = None
        extra_stages = 0
        if data.get("estimate_all"):
            import localsr.core.benchmark_sweep as benchmark_sweep

            sweep, extra_stages = benchmark_sweep.after_score(
                devices,
                model_speed_callback=lambda measurement: send_message(
                    BenchmarkModelSpeed(job_id=job_id, measurement=measurement)
                ),
                work_directory=default_work_directory(),
            )
        send_message(
            BenchmarkStarted(
                job_id=job_id,
                workload_version=spec.VERSION,
                warmup_count=0,
                measured_frame_count=benchmark_v4.stage_total(devices) + extra_stages,
            )
        )
        max_pct = [0.0]

        def stage_progress(update) -> None:
            raw_pct = (update.stage_index + update.fraction) / max(1, update.stage_count) * 100.0
            percentage = max(max_pct[0], min(99.0, raw_pct))
            max_pct[0] = percentage
            send_message(
                BenchmarkProgress(
                    job_id=job_id,
                    completed_frames=update.stage_index,
                    total_frames=update.stage_count,
                    percentage=percentage,
                    stage=update.stage,
                )
            )
            device_part = update.stage.split(":", 2)[1] if ":" in update.stage else "all"
            common = {
                "job_id": job_id,
                "device": device_part,
                "stage": update.stage,
                "stage_index": update.stage_index + 1,
                "stage_count": update.stage_count,
                "percentage": percentage,
            }
            if update.event == "started":
                send_message(BenchmarkStageStarted(**common))
            elif update.event == "progress":
                send_message(
                    BenchmarkStageProgress(
                        **common,
                        completed_units=update.completed_units,
                        total_units=update.total_units,
                    )
                )
            else:
                send_message(BenchmarkStageCompleted(**common))

        def render_tile(
            label, device_entry, scene, scale, phase, tile, pixels, done, count, width, height, size
        ):
            send_message(
                BenchmarkTile(
                    job_id=job_id,
                    device=device_entry["id"],
                    scene_id=scene.scene_id,
                    phase=phase,
                    completed_tiles=done,
                    total_tiles=count,
                    output_x=tile.out_x if tile else 0,
                    output_y=tile.out_y if tile else 0,
                    output_width=tile.out_w if tile else 0,
                    output_height=tile.out_h if tile else 0,
                    image_width=width,
                    image_height=height,
                    active_tile_size=size,
                    jpeg_base64=_encode_chw_jpeg(pixels, 192) if pixels is not None else "",
                    model_name=label,
                    scale=scale,
                )
            )

        result = benchmark_v4.run_benchmark_v4(
            engine=self.engine,
            model_adapter=self.model_adapter,
            cancel_event=self.cancel_event,
            capabilities=capabilities,
            progress_callback=stage_progress,
            preview_callback=lambda render: send_message(
                BenchmarkPreview(job_id=job_id, render=render)
            ),
            tile_callback=render_tile,
            extra_stages=extra_stages,
            after_score=sweep,
        )
        send_message(BenchmarkCompleted(job_id=job_id, result=result))

    def _run_benchmark_v3(self, job_id: str, data: dict) -> None:
        """Run localsr-benchmark-v3.1 across all devices on downloaded preset models."""
        from localsr.core.benchmark_v3 import (
            V3_SCENES,
            enumerate_benchmark_devices,
            resolve_benchmark_preset_models,
            run_benchmark_v3,
        )
        from localsr.core.benchmark_v3 import (
            WORKLOAD_VERSION as V3_WORKLOAD_VERSION,
        )
        from localsr.core.hardware import get_capability_report

        available, missing = resolve_benchmark_preset_models(store=self.model_store)
        if not available:
            names = ", ".join(item["model_name"] for item in missing)
            raise FileNotFoundError(
                f"Download at least one preset model before benchmarking ({names})."
            )
        # Verify any host-supplied paths match the trusted ModelStore locations.
        supplied_by_id = {
            str(entry.get("model_id") or ""): str(entry.get("model_path") or "")
            for entry in (data.get("models") or [])
            if isinstance(entry, dict)
        }
        for entry in available:
            model = entry["model"]
            supplied = supplied_by_id.get(model.model_id)
            if supplied:
                WorkerServer._verify_benchmark_model(self, model.model_id, {"model_path": supplied})

        capabilities = get_capability_report()
        devices = enumerate_benchmark_devices(capabilities)
        total_phases = len(available) * len(devices) * (len(V3_SCENES) + 2) + 1
        send_message(
            BenchmarkStarted(
                job_id=job_id,
                workload_version=V3_WORKLOAD_VERSION,
                warmup_count=0,
                measured_frame_count=total_phases,
            )
        )
        max_pct = [0.0]

        def stage_progress(update) -> None:
            raw_pct = (update.stage_index + update.fraction) / max(1, update.stage_count) * 100.0
            percentage = max(max_pct[0], min(99.0, raw_pct))
            max_pct[0] = percentage
            send_message(
                BenchmarkProgress(
                    job_id=job_id,
                    completed_frames=update.stage_index,
                    total_frames=update.stage_count,
                    percentage=percentage,
                    stage=update.stage,
                )
            )
            device_part = update.stage.split(":", 2)[1] if ":" in update.stage else "all"
            common = {
                "job_id": job_id,
                "device": device_part,
                "stage": update.stage,
                "stage_index": update.stage_index + 1,
                "stage_count": update.stage_count,
                "percentage": percentage,
            }
            if update.event == "started":
                send_message(BenchmarkStageStarted(**common))
            elif update.event == "progress":
                send_message(
                    BenchmarkStageProgress(
                        **common,
                        completed_units=update.completed_units,
                        total_units=update.total_units,
                    )
                )
            else:
                send_message(BenchmarkStageCompleted(**common))

        def render_tile(
            model_entry,
            device_entry,
            scene,
            scale,
            phase,
            tile,
            pixels,
            done,
            count,
            width,
            height,
            size,
        ):
            send_message(
                BenchmarkTile(
                    job_id=job_id,
                    device=device_entry["id"],
                    scene_id=scene.scene_id,
                    phase=phase,
                    completed_tiles=done,
                    total_tiles=count,
                    output_x=tile.out_x if tile else 0,
                    output_y=tile.out_y if tile else 0,
                    output_width=tile.out_w if tile else 0,
                    output_height=tile.out_h if tile else 0,
                    image_width=width,
                    image_height=height,
                    active_tile_size=size,
                    jpeg_base64=_encode_chw_jpeg(pixels, 192) if pixels is not None else "",
                    model_name=model_entry["model"].name,
                    scale=scale,
                )
            )

        result = run_benchmark_v3(
            engine=self.engine,
            model_adapter=self.model_adapter,
            cancel_event=self.cancel_event,
            store=self.model_store,
            capabilities=capabilities,
            include_model_speeds=not data.get("skip_model_speeds", False),
            include_kandinsky=bool(data.get("include_kandinsky", False)),
            speed_precision=str(data.get("precision") or "auto"),
            speed_tile=int(data.get("tile") or 256),
            progress_callback=stage_progress,
            model_speed_callback=lambda measurement: send_message(
                BenchmarkModelSpeed(job_id=job_id, measurement=measurement)
            ),
            preview_callback=lambda render: send_message(
                BenchmarkPreview(job_id=job_id, render=render)
            ),
            tile_callback=render_tile,
        )
        send_message(BenchmarkCompleted(job_id=job_id, result=result.to_dict()))

    def _run_image_job(self, data, announced: bool = False, *, in_batch: bool = False) -> None:
        """One image job: its own activation, checkpoint policy and failure boundary.

        ``announced`` is set for a photo whose job_started a batch already sent."""
        job_id = data["job_id"]
        previous_checkpoint_policy = getattr(
            self.model_adapter, "allow_unverified_checkpoints", False
        )
        previous_approved_checkpoint = getattr(self.model_adapter, "approved_checkpoint", None)
        digest = data.get("approved_checkpoint_sha256")
        self.model_adapter.approved_checkpoint = (data["model_path"], digest) if digest else None
        requested_checkpoint_policy = data.get("allow_unverified_checkpoint")
        self.model_adapter.allow_unverified_checkpoints = (
            previous_checkpoint_policy
            if requested_checkpoint_policy is None
            else bool(requested_checkpoint_policy)
        )

        try:
            if in_batch:
                if not self._activate_batch_member(job_id):
                    _release_recover_cache(self._engine)
                    return  # Cancelled while it waited; the desktop was told then.
            else:
                self._activate_job(job_id)
            if not announced and not (in_batch and self.cancel_event.is_set()):
                send_message(JobStarted(job_id=job_id))
            if not self.cancel_event.is_set():
                self._check_approved_checkpoint(data)
            data = self._resolve_automatic_request_device(data)
            self._run_job(job_id, data)
        # The process boundary must turn any inference/I/O failure
        # into a job_failed message instead of killing the worker.
        except Exception as e:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            self.restart_after_job = _note_device_lost(
                e, self._active_execution_device(data.get("device"))
            )
            send_message(
                JobFailed(
                    job_id=job_id,
                    restart_required=self.restart_after_job,
                    **failure_fields(e, data.get("output_path")),
                )
            )
            if not in_batch:
                self._restart_if_required()
        finally:
            if not in_batch:
                self._deactivate_job(job_id)
                self._refresh_device_choice_if_changed()
            self.model_adapter.release()
            self.model_adapter.allow_unverified_checkpoints = previous_checkpoint_policy
            self.model_adapter.approved_checkpoint = previous_approved_checkpoint
            _flush_cuda_cache_if_loaded()

    def _active_execution_device(self, requested: object) -> object:
        """Resolved execution device for crash reporting when Automatic rerouted a job."""
        engine = getattr(self, "_engine", None)
        if engine is not None:
            backend = getattr(engine, "active_backend_id", None)
            if isinstance(backend, str) and backend:
                return backend.split("+", 1)[0]
        return requested

    def _resolve_automatic_request_device(
        self, data: dict[str, Any], *, family: str | None = None
    ) -> dict[str, Any]:
        """Re-resolve ``data['device']`` for queued Automatic jobs after a GPU crash,
        and normalize stale Apple Silicon ``mps`` requests to ``cpu`` on macOS < 15."""
        if not isinstance(data, dict):
            return data
        requested = data.get("device")
        if isinstance(requested, str) and requested.split(":", 1)[0] == "mps":
            if is_legacy_apple_silicon_macos():
                return {**data, "device": "cpu"}
        if not data.get("automatic_device"):
            return data
        if not isinstance(requested, str) or not requested:
            return data
        devices: list[dict] = []
        engine = getattr(self, "_engine", None)
        if engine is not None and getattr(engine, "available_devices", None):
            devices = list(engine.available_devices)
        elif isinstance(getattr(self, "last_capabilities", None), dict):
            raw = self.last_capabilities.get("devices")
            if isinstance(raw, list):
                devices = list(raw)
        if len(devices) <= 1:
            return data
        import localsr.core.hardware as hardware

        choice = hardware.resolve_device_for_family(
            devices,
            requested_device=requested,
            automatic=True,
            family=family,
        )
        picked = choice.get("device_id")
        if isinstance(picked, str) and picked and picked != requested:
            return {**data, "device": picked}
        return data

    def _refresh_device_choice_if_changed(self) -> None:
        """Re-publish capabilities when a job changed the automatic device choice (crash or clear)."""
        if not self.last_capabilities:
            return
        devices = self.last_capabilities.get("devices")
        if not isinstance(devices, list) or not devices:
            return
        try:
            from localsr.core.hardware import _device_choice

            updated = _device_choice(devices)
        except Exception:  # noqa: BLE001
            return
        if updated != self.last_capabilities.get("device_choice"):
            self.last_capabilities = {**self.last_capabilities, "device_choice": updated}
            send_message(CapabilitiesInfo(**self.last_capabilities))

    def _run_image_batch(self, jobs) -> None:
        """Photos of one recipe: lanes first, then each photo they hand back on its own.

        Every photo gets exactly one terminal message, as if it were its own job.
        """
        from localsr.worker.image_batch import ImageBatchRunner

        jobs = jobs if isinstance(jobs, list) else []
        named = [job for job in jobs if isinstance(job, dict)]
        ids = [job_id for job in named if (job_id := usable_job_id(job))]
        known = set(ids)
        if len(ids) != len(jobs) or len(known) != len(ids):
            ids = []
        if not 2 <= len(ids) <= MAX_BATCH_PHOTOS:
            for job_id in known:
                send_message(
                    JobFailed(
                        job_id=job_id,
                        error_message="The photo batch request is invalid.",
                        error_code="errors.worker.invalidPhotoBatch",
                    )
                )
            return
        for job in named:
            try:
                validate_image_job(job)
            except InvalidRequest as error:
                # The photos share one recipe, so one refusal ends every photo.
                for job_id in ids:
                    send_message(JobFailed(job_id=job_id, error_message=str(error)))
                return
        terminal: set[str] = set()
        started: set[str] = set(self._early_batch_announced)
        self._early_batch_announced.clear()

        def emit(message) -> None:
            if isinstance(message, (JobCompleted, JobFailed, JobCancelled)):
                terminal.add(message.job_id)
            elif isinstance(message, JobStarted):
                started.add(message.job_id)
            send_message(message)

        stopped = self._activate_batch(ids)
        for job_id in ids:
            if job_id in stopped:
                emit(JobCancelled(job_id=job_id))
        remaining = [job for job in jobs if str(job["job_id"]) not in stopped]
        previous_checkpoint_policy = self.model_adapter.allow_unverified_checkpoints
        previous_approved_checkpoint = getattr(self.model_adapter, "approved_checkpoint", None)
        digest = jobs[0].get("approved_checkpoint_sha256")
        self.model_adapter.approved_checkpoint = (jobs[0]["model_path"], digest) if digest else None
        requested_checkpoint_policy = jobs[0].get("allow_unverified_checkpoint")
        if requested_checkpoint_policy is not None:
            self.model_adapter.allow_unverified_checkpoints = bool(requested_checkpoint_policy)
        try:
            with self.state_lock:
                self._lanes_running = True
            self._check_approved_checkpoint(jobs[0])
            returned = (
                ImageBatchRunner(
                    engine=self.engine,
                    model_adapter=self.model_adapter,
                    cancel_event=self.cancel_event,
                    emit=emit,
                    emit_preview=self._emit_live_preview,
                    preview_factory=_latest_preview_encoder(),
                    keep_partial=self._keep_partial_for_job,
                    stopped=self._batch_member_stopped,
                    announced=started,
                ).run(remaining)
                if remaining
                else []
            )
        except Exception as error:  # noqa: BLE001 - the process boundary, as for one job
            traceback.print_exc(file=sys.stderr)
            self.restart_after_job = _note_device_lost(
                error, self._active_execution_device(jobs[0].get("device"))
            )
            for job in remaining:
                job_id = str(job["job_id"])
                if job_id in started and job_id not in terminal:
                    send_message(
                        JobFailed(
                            job_id=job_id,
                            restart_required=self.restart_after_job,
                            **failure_fields(error, job.get("output_path")),
                        )
                    )
            # A photo that never started runs on its own, as it would have in the
            # queue; after a lost device the desktop sends it to the next engine.
            returned = [
                job
                for job in remaining
                if str(job["job_id"]) not in started | terminal and not self.restart_after_job
            ]
        finally:
            self.model_adapter.release()
            self.model_adapter.allow_unverified_checkpoints = previous_checkpoint_policy
            self.model_adapter.approved_checkpoint = previous_approved_checkpoint
        with self.state_lock:
            # From here a stop for one photo stops only that one.
            self._lanes_running = False
            self._batch_waiting = {str(job["job_id"]) for job in returned}
        try:
            self._restart_if_required()
            from localsr.worker.image_job import SavePipeline

            pipeline = SavePipeline()
            self._batch_save_pipeline = pipeline
            try:
                for index, data in enumerate(returned):
                    if self.restart_after_job:
                        break
                    self._batch_has_more = index + 1 < len(returned)
                    self._run_image_job(
                        data,
                        announced=str(data["job_id"]) in started,
                        in_batch=True,
                    )
            finally:
                self._batch_has_more = False
                pipeline.close()
                self._batch_save_pipeline = None
            self._restart_if_required()
        finally:
            self._deactivate_batch(ids)

    def _warn_standin_stages(self, stages: object) -> None:
        if not isinstance(stages, list):
            return
        for stage in stages:
            if not isinstance(stage, dict):
                continue
            model_id = str(stage.get("model_id") or "")
            if not model_id:
                continue
            upcoming = coming_soon_model(model_id)
            if upcoming is None:
                continue
            standin = resolve_standin_checkpoint(model_id)
            if standin is not None:
                send_message(
                    LogMessage(
                        level="warning",
                        message=(
                            f"Developer stand-in active: using unpinned local checkpoint {standin} "
                            f"for coming-soon model {upcoming.name}."
                        ),
                    )
                )

    def _run_job(self, job_id, data):
        from localsr.worker.image_job import ImageJobRunner

        self._warn_standin_stages(data.get("stages"))
        engine = self.engine
        engine.speed_mode = speed_mode_of(data)
        try:
            ImageJobRunner(
                engine=engine,
                model_adapter=self.model_adapter,
                cancel_event=self.cancel_event,
                emit=send_message,
                emit_preview=self._emit_live_preview,
                preview_factory=_latest_preview_encoder(),
                keep_partial=lambda: self._keep_partial_for_job(job_id),
                save_pipeline=self._batch_save_pipeline,
                overlap_save=self._batch_has_more,
                result_previews=self.result_previews,
            ).run(job_id, data)
        finally:
            # A later prepare, patch, benchmark or probe runs Balanced, as before speeds.
            engine.speed_mode = BALANCED

    @staticmethod
    def _emit_live_preview(packet: PreviewPacket) -> None:
        send_message(
            LivePreviewFrame(
                job_id=packet.job_id,
                sequence=packet.sequence,
                preview_kind=packet.preview_kind,
                jpeg_base64=packet.jpeg_base64,
                output_x=packet.output_x,
                output_y=packet.output_y,
                output_width=packet.output_width,
                output_height=packet.output_height,
                image_width=packet.image_width,
                image_height=packet.image_height,
                frame_index=packet.frame_index,
                active_tile_size=packet.active_tile_size,
                stage_index=packet.stage_index,
                regions=bool(packet.regions),
            )
        )

    def _run_temporal_video_job(self, job_id, data, engine_factory):
        from localsr.core.video_memory import VideoMemoryMonitor, temporal_engine_name

        with VideoMemoryMonitor(
            job_id,
            str(data.get("device", "cpu")),
            bool(data.get("video_low_memory", True)),
            send_message,
            engine_name=temporal_engine_name(data.get("model_kind")),
        ) as memory:
            try:
                from localsr.core.image_sequence import open_sequence
                from localsr.core.media_bridge import (
                    decodable_source,
                    load_media_bridge,
                    validate_export,
                )
                from localsr.core.media_codecs import validate_output

                external = load_media_bridge(data.get("external_ffmpeg"))
                container = str(data.get("container", "mp4"))
                validate_output(str(data.get("video_codec", "av1")), container)
                validate_export(external, str(data.get("video_codec", "av1")), container)
                source = str(data["video_path"])
                original_source = source
                if data.get("image_sequence") or Path(source).is_dir():
                    source = open_sequence(source, data.get("sequence_fps"))
                with decodable_source(
                    source,
                    ffmpeg=external,
                    temporary_directory=_video_scratch_directory(data),
                    cancel_event=self.cancel_event,
                    output_container=container,
                    on_convert=lambda: send_message(
                        VideoStageProgress(job_id=job_id, stage="external_decode")
                    ),
                    decode_audio=bool(data.get("audio_denoise")) and data.get("fps") is None,
                    stream_video=True,
                ) as (frame_source, audio_source):
                    return WorkerServer._run_temporal_video_job_impl(
                        self,
                        job_id,
                        {
                            **data,
                            "video_path": frame_source,
                            "audio_path": audio_source,
                            "_original_video_path": (
                                original_source if isinstance(source, str) else None
                            ),
                            "_external_ffmpeg": external,
                            "image_sequence": not isinstance(source, str),
                        },
                        engine_factory,
                        memory,
                    )
            except RuntimeError as error:
                if _is_temporal_video_oom(error):
                    raise RuntimeError(memory.oom_message()) from error
                raise

    def _run_temporal_video_job_impl(self, job_id, data, engine_factory, memory):
        """Stream bounded chunks through a temporal engine, supplying context from the
        previous chunk. Process the first chunk to determine dimensions for the encoder."""
        import time as _time

        from localsr.core.media_codecs import EXTERNAL_OUTPUT_CODECS
        from localsr.core.video_io import (
            probe_video,
            selected_frame_count,
        )

        video_path = data["video_path"]
        output_path = data["output_video_path"]
        probe = probe_video(video_path)
        if data.get("fps") is not None:
            if not math.isfinite(float(data["fps"])) or float(data["fps"]) <= 0:
                raise ValueError("Video FPS override must be a finite positive number.")
            send_message(
                LogMessage(
                    level="warning",
                    message="FPS override changes playback speed; source audio and subtitles are omitted.",
                )
            )
        fps = data.get("fps") or probe.fps or 25.0
        total_frames = selected_frame_count(
            probe.frame_count, data.get("start_frame"), data.get("end_frame")
        )
        window = max(1, int(data.get("temporal_window") or 9))
        overlap = max(0, min(int(data.get("temporal_overlap", 2)), window - 1))
        resolution = int(data.get("target_resolution") or 0)
        if resolution <= 0:
            resolution = min(probe.width, probe.height)
        bundle_dir = data.get("bundle_dir") or ""
        # The engine's output side is the target resolution, in the source's proportions.
        grown = resolution / max(1, min(probe.width, probe.height))
        require_video_room(
            data,
            round(probe.width * grown),
            round(probe.height * grown),
            total_frames,
            master=data.get("video_codec") in EXTERNAL_OUTPUT_CODECS,
        )

        started_at = _time.monotonic()
        state = {"done": 0, "remaining": 0.0}
        export_notes: list[str] = []
        from localsr.core.video_io import VIDEO_ALPHA_NOTE, source_has_alpha

        if source_has_alpha(video_path, image_sequence=bool(data.get("image_sequence"))):
            export_notes.append(VIDEO_ALPHA_NOTE)
        # Whole chunks are the unit of work. The first one carries the model's loading and
        # warm-up, so the speed comes from the chunks after it; one measured chunk is
        # enough because a chunk is many frames.
        remaining_time = (
            RemainingTime(float(total_frames), min_intervals=1) if total_frames > 0 else None
        )

        def report(stage: str, completed: int = 0, total: int = 0) -> None:
            memory.phase(stage)
            send_message(
                VideoStageProgress(
                    job_id=job_id,
                    stage=stage,
                    completed=completed,
                    total=total,
                    frame_index=state["done"],
                    total_frames=int(total_frames),
                    elapsed_seconds=_time.monotonic() - started_at,
                    frames_processed=state["done"],
                    estimated_remaining_seconds=state["remaining"],
                )
            )

        from localsr.core.audio_denoise import cleaned_audio_source

        raw_audio_source = (
            data.get("audio_path")
            if data.get("image_sequence")
            else (data.get("audio_path") or video_path)
        )
        clean_audio = (
            bool(data.get("audio_denoise")) and data.get("fps") is None and probe.has_audio
        )
        audio_denoiser = WorkerServer._audio_denoiser(self, job_id, data) if clean_audio else None
        with cleaned_audio_source(
            raw_audio_source,
            enabled=clean_audio,
            bundle_dir=data.get("audio_denoise_bundle_dir"),
            denoiser=audio_denoiser,
            temporary_directory=_video_scratch_directory(data),
            output_video_path=output_path,
            cancel_event=self.cancel_event,
            stage_cb=lambda stage, *counts: report(stage, *counts),
            progress_cb=lambda done, total, elapsed, rem: (
                memory.phase("audio_denoise"),
                send_message(
                    VideoStageProgress(
                        job_id=job_id,
                        stage="audio_denoise",
                        completed=int(done),
                        total=int(total),
                        frame_index=0,
                        total_frames=0,
                        elapsed_seconds=float(elapsed),
                        frames_processed=0,
                        estimated_remaining_seconds=float(rem or 0.0),
                    )
                ),
            ),
            started_at=started_at,
        ) as (effective_audio_source, reencode_audio):
            audio_denoiser = None  # release ONNX sessions before loading SeedVR2
            report("loading_model")
            return WorkerServer._run_temporal_video_job_frames(
                self,
                job_id,
                data,
                engine_factory,
                memory,
                video_path=video_path,
                output_path=output_path,
                probe=probe,
                fps=fps,
                total_frames=total_frames,
                window=window,
                overlap=overlap,
                resolution=resolution,
                bundle_dir=bundle_dir,
                started_at=started_at,
                state=state,
                export_notes=export_notes,
                remaining_time=remaining_time,
                report=report,
                effective_audio_source=effective_audio_source,
                raw_audio_source=raw_audio_source,
                reencode_audio=reencode_audio,
            )

    def _run_temporal_video_job_frames(
        self,
        job_id,
        data,
        engine_factory,
        memory,
        *,
        video_path,
        output_path,
        probe,
        fps,
        total_frames,
        window,
        overlap,
        resolution,
        bundle_dir,
        started_at,
        state,
        export_notes,
        remaining_time,
        report,
        effective_audio_source,
        raw_audio_source,
        reencode_audio,
    ):
        import time as _time

        from localsr.core.sleep_recovery import (
            SleepRecoveryError,
            get_sleep_detector,
            is_sleep_gpu_error,
            reset_gpu_after_sleep,
            sleep_continued_message,
            sleep_failure_message,
        )
        from localsr.core.sleep_recovery import (
            logger as sleep_logger,
        )
        from localsr.core.video_io import decode_timed_frames, encode_video

        device_str = str(data.get("device", "cpu"))
        model_kind = str(data.get("model_kind", ""))
        sleep_detector = get_sleep_detector()
        sleep_failed: dict[str, BaseException | None] = {"cause": None}

        engine_options = {}
        if model_kind == "kandinsky_vsr":
            from localsr.video_models.kandinsky_vsr.engine import output_size, resolution_scale_for

            target_width, target_height = output_size(probe.width, probe.height, resolution)
            engine_options["model_scale"] = resolution_scale_for(
                probe.width, probe.height, target_width, target_height
            )
        target_width = max(
            2, int(probe.width * resolution / min(probe.width, probe.height)) // 2 * 2
        )
        target_height = max(
            2, int(probe.height * resolution / min(probe.width, probe.height)) // 2 * 2
        )
        memory.configure(target_width, target_height, min(window, memory.latest.clip_frames))
        if model_kind == "seedvr2":
            engine_options["output_size"] = (target_width, target_height)
            if device_str.startswith("cuda"):
                engine_options["total_frames"] = total_frames
        scratch_dir = _video_scratch_directory(data)

        def build_engine():
            built = WorkerServer._prepare_bundle(
                self,
                job_id,
                "Loading the video model",
                BUNDLE_LOAD_SECONDS,
                "bundle-load",
                lambda: engine_factory(
                    bundle_dir,
                    device_str,
                    str(data.get("precision", "fp32")),
                    **engine_options,
                ),
            )
            if model_kind == "seedvr2" and hasattr(built, "memory_plan"):
                memory.use_seed_plan(built.memory_plan)
            if scratch_dir is not None and hasattr(built, "temporary_directory"):
                built.temporary_directory = scratch_dir
            if hasattr(built, "log_callback") and built.log_callback is None:
                built.log_callback = lambda message: send_message(
                    LogMessage(level="warning", message=message)
                )
            return built

        engine = build_engine()
        engine_window = max(1, int(getattr(engine, "max_temporal_window", window)))
        if bool(getattr(engine, "adaptive_temporal_window", False)):
            window = engine_window
        else:
            window = min(window, engine_window)
        overlap = min(overlap, window - 1)
        overlap = min(overlap, max(0, int(getattr(engine, "max_temporal_overlap", overlap))))
        # An engine that blends the frames a chunk shares with the previous one (Kandinsky
        # VSR) returns them too; each chunk's last frames wait for that blend.
        blends_context = bool(getattr(engine, "blends_context", False))
        blends = blends_context and overlap > 0
        backfill_tail = not blends_context

        def sync_memory_window() -> None:
            if engine is not None:
                memory.configure(
                    memory.latest.output_width,
                    memory.latest.output_height,
                    min(window, getattr(engine, "temporal_window", window)),
                )

        sync_memory_window()

        def rebuild_engine() -> None:
            nonlocal engine
            saved_tail = list(getattr(engine, "_tail", ())) if engine is not None else []
            vae_retries = 0
            if model_kind == "seedvr2" and device_str.startswith("cuda"):
                vae_retries = getattr(getattr(engine, "runner", None), "vae_fp32_retries", 0)
            backend_kind = getattr(engine, "_backend", None)
            if engine is not None:
                for method_name in ("close", "release"):
                    closer = getattr(engine, method_name, None)
                    if callable(closer):
                        try:
                            closer()
                        except Exception:  # noqa: BLE001
                            pass
                        break
            engine = None
            reset_gpu_after_sleep(device_str, backend=backend_kind, model_kind=model_kind)
            engine = build_engine()
            if vae_retries:
                engine.runner.vae_fp32_retries = vae_retries
            if saved_tail and hasattr(engine, "_tail"):
                engine._tail = saved_tail

        decode_iter = decode_timed_frames(
            video_path,
            data.get("start_frame"),
            data.get("end_frame"),
            self.cancel_event,
            hdr_mode=str(data.get("hdr_mode", "reject")),
        )
        preview_encoder, source_encoder = WorkerServer._create_video_preview_encoders(
            self, job_id, data
        )

        def read_chunk(count: int) -> list:
            frames = []
            expected = min(count, total_frames - state["done"]) if total_frames > 0 else count
            if expected > 0:
                report("reading_frames", 0, expected)
            for _ in range(count):
                try:
                    frame = next(decode_iter)
                except StopIteration:
                    break
                # SeedVR2's explicit smaller output is prepared before a whole
                # clip is buffered, so a 4K input does not occupy 4K GPU memory.
                if hasattr(engine, "prepare_frame"):
                    frame = frame.with_pixels(engine.prepare_frame(frame.rgb, resolution))
                frames.append(frame)
                report("reading_frames", len(frames), expected)
            if not frames and state["done"]:
                report("saving")
            return frames

        def process_chunk(chunk: list, context: list) -> list:
            if self.cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            send_message(
                VideoFrameStarted(
                    job_id=job_id,
                    frame_index=state["done"],
                    total_frames=int(total_frames),
                )
            )
            source_encoder.submit(
                job_id=job_id,
                preview_kind="source_video",
                frame_index=state["done"],
                pixels=chunk[0].rgb,
                force=True,
            )

            def run_frames():
                return engine.process_frames(
                    [frame.rgb for frame in context + chunk],
                    resolution=resolution,
                    batch_size=window,
                    temporal_overlap=len(context),
                    seed=42,
                    cancel_event=self.cancel_event,
                    progress_callback=report,
                    tile_callback=temporal_tile
                    if bool(data.get("preview_enabled", True))
                    else None,
                )

            sleep_span = sleep_detector.start()
            try:
                try:
                    result = run_frames()
                except Exception as error:  # noqa: BLE001
                    if (
                        self.cancel_event.is_set()
                        or not is_sleep_gpu_error(
                            error,
                            device_str,
                            resolved_device=getattr(engine, "device", None),
                        )
                        or not sleep_span.slept()
                    ):
                        raise
                    try:
                        rebuild_engine()
                        if self.cancel_event.is_set():
                            raise InterruptedError("video job cancelled")
                        result = run_frames()
                    except InterruptedError:
                        raise
                    except Exception as retry_error:  # noqa: BLE001
                        if self.cancel_event.is_set():
                            raise InterruptedError("video job cancelled") from retry_error
                        sleep_failed["cause"] = retry_error
                        raise InterruptedError("video job sleep interrupted") from retry_error
                    continued = sleep_continued_message(platform_name=sleep_detector.platform_name)
                    sleep_logger.info("%s", continued)
                    send_message(LogMessage(level="info", message=continued))
            finally:
                if blends:
                    sync_memory_window()
            if self.cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            if len(result) != len(context) + len(chunk):
                raise ValueError(
                    f"Temporal engine returned {len(result)} frames for "
                    f"{len(context) + len(chunk)} input frames."
                )
            sources = context + chunk if blends else chunk
            result = [
                frame.with_pixels(rgb)
                for frame, rgb in zip(sources, result[len(result) - len(sources) :], strict=True)
            ]
            state["done"] += len(chunk)
            now = _time.monotonic()
            elapsed = now - started_at
            remaining = 0.0
            if remaining_time is not None:
                remaining_time.update(now, float(state["done"]))
                remaining = remaining_time.remaining() or 0.0
            state["remaining"] = float(remaining)
            send_message(
                VideoFrameCompleted(
                    job_id=job_id,
                    frame_index=state["done"] - 1,
                    total_frames=int(total_frames),
                    frames_processed=state["done"],
                    elapsed_seconds=float(elapsed),
                    estimated_remaining_seconds=float(remaining),
                    jpeg_base64="",
                )
            )
            return result

        def temporal_tile(stage, phase, done, total, x, y, width, height, image_w, image_h):
            send_message(
                TileUpdate(
                    job_id=job_id,
                    frame_index=state["done"],
                    processing_stage=stage,
                    phase=phase,
                    completed_tiles=done,
                    total_tiles=total,
                    output_x=x,
                    output_y=y,
                    output_width=width,
                    output_height=height,
                    image_width=image_w,
                    image_height=image_h,
                    active_tile_size=max(width, height),
                )
            )

        published = False
        written_path = None
        try:
            first_chunk = read_chunk(window)
            if not first_chunk:
                raise ValueError("No frames could be decoded from the video.")
            first_out = process_chunk(first_chunk, [])
            if not first_out:
                raise ValueError("The temporal engine produced no video frames.")
            out_height, out_width = first_out[0].rgb.shape[:2]

            def all_frames():
                emitted = 0
                previous_tail = first_chunk[-overlap:] if overlap > 0 else []
                recent_sources = (
                    first_chunk[-(window - 1) :] if backfill_tail and window > 1 else []
                )
                first_chunk.clear()
                held = take_tail(first_out, len(previous_tail)) if blends else []
                # The frames of a finished window always go to the encoder: on Discard
                # it stops reading them, on Keep they belong to the finished part. A
                # stop takes effect between windows.
                for frame in first_out:
                    preview_encoder.submit(
                        job_id=job_id,
                        preview_kind="video",
                        pixels=frame.rgb,
                        force=bool(total_frames > 0 and emitted + 1 >= total_frames),
                        output_width=int(frame.rgb.shape[1]),
                        output_height=int(frame.rgb.shape[0]),
                        image_width=int(frame.rgb.shape[1]),
                        image_height=int(frame.rgb.shape[0]),
                        frame_index=emitted,
                    )
                    emitted += 1
                    yield frame
                first_out.clear()
                while True:
                    try:
                        if self.cancel_event.is_set():
                            raise InterruptedError()
                        needed = window - len(previous_tail)
                        chunk = read_chunk(needed)
                        if not chunk:
                            recent_sources.clear()
                            output = held
                        else:
                            if backfill_tail and len(chunk) < needed and recent_sources:
                                # Backfill a short final window with earlier source frames so the
                                # engine runs a full temporal window without exceeding its plan.
                                context_len = min(len(recent_sources), window - len(chunk))
                                context = recent_sources[-context_len:]
                            else:
                                context = list(previous_tail)
                            if backfill_tail and window > 1:
                                if len(chunk) < needed:
                                    recent_sources.clear()
                                else:
                                    recent_sources = (recent_sources + chunk)[-(window - 1) :]
                            output = process_chunk(chunk, context)
                            previous_tail = (context + chunk)[-overlap:] if overlap > 0 else []
                            if blends:
                                held = take_tail(output, len(previous_tail))
                    except InterruptedError:
                        # These frames belong to the previous finished chunk. The encoder
                        # decides whether to keep that chunk when the stop is requested.
                        yield from held
                        raise
                    for frame in output:
                        preview_encoder.submit(
                            job_id=job_id,
                            preview_kind="video",
                            pixels=frame.rgb,
                            force=bool(total_frames > 0 and emitted + 1 >= total_frames),
                            output_width=int(frame.rgb.shape[1]),
                            output_height=int(frame.rgb.shape[0]),
                            image_width=int(frame.rgb.shape[1]),
                            image_height=int(frame.rgb.shape[0]),
                            frame_index=emitted,
                        )
                        emitted += 1
                        yield frame
                    output.clear()
                    if not chunk:
                        return

            def take_tail(frames, count):
                start = len(frames) - count
                tail = frames[start:]
                del frames[start:]
                return tail

            video_codec = str(data.get("video_codec", "av1"))
            encoder_threads = (
                int(engine.encoder_threads_for(video_codec, int(out_width), int(out_height)))
                if hasattr(engine, "encoder_threads_for")
                else 0
            )
            from localsr.core.video_io import resolve_job_subtitles

            def warn_fn(message: str) -> None:
                send_message(LogMessage(level="warning", message=message))

            resolved_subtitle_source = resolve_job_subtitles(
                data.get("_original_video_path")
                or (video_path.path if hasattr(video_path, "path") else video_path),
                effective_audio_source,
                raw_audio_source,
                keep_streams=data.get("fps") is None,
                reencode_audio=reencode_audio,
                external_ffmpeg=data.get("_external_ffmpeg"),
                container=str(data.get("container", "mp4")),
                note_callback=export_notes.append,
                warning_callback=warn_fn,
            )
            written_path = encode_video(
                all_frames(),
                output_path,
                fps=float(fps),
                container_format=str(data.get("container", "mp4")),
                video_codec=video_codec,
                automatic_codec=bool(data.get("_automatic_codec", False)),
                note_callback=export_notes.append,
                crf=int(data.get("crf", 18)),
                width=int(out_width),
                height=int(out_height),
                encoder_threads=encoder_threads,
                audio_source=effective_audio_source if data.get("fps") is None else None,
                subtitle_source=resolved_subtitle_source,
                reencode_audio=reencode_audio,
                external_ffmpeg=data.get("_external_ffmpeg"),
                stage_callback=lambda stage: report(stage),
                preserve_timing=data.get("fps") is None,
                cancel_event=self.cancel_event,
                warning_callback=warn_fn,
                sdr_bt709=bool(probe.hdr_format and data.get("hdr_mode") == "tone_map"),
                temporary_directory=_video_scratch_directory(data),
                keep_partial=lambda: (
                    sleep_failed["cause"] is not None or self._keep_partial_for_job(job_id)
                ),
            )
            published = True
        except InterruptedError:
            if sleep_failed["cause"] is None:
                # Report cancellation only after the decoder, encoder and model
                # cleanup below. The host must not start the next job too early.
                self.cancel_event.set()
        except RuntimeError as error:
            if _is_temporal_video_oom(error):
                memory.capture_oom()
            raise
        finally:
            decode_iter.close()
            preview_encoder.close()
            source_encoder.close()
            if engine is not None and hasattr(engine, "step_down_note"):
                if note := engine.step_down_note():
                    export_notes.append(note)
            if engine is not None and hasattr(engine, "close"):
                try:
                    engine.close()
                except Exception:  # noqa: BLE001
                    pass
            engine = None  # noqa: F841 — releases the models
            try:
                import torch

                from localsr.core.hardware import mps_usable

                if mps_usable():
                    torch.mps.empty_cache()
                elif torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass

        if sleep_failed["cause"] is not None:
            partial_saved = bool(written_path) and Path(str(written_path)).is_file()
            raise SleepRecoveryError(
                sleep_failure_message(
                    saved_path=str(written_path) if partial_saved else None,
                    platform_name=sleep_detector.platform_name,
                ),
                partial_output_path=str(written_path) if partial_saved else None,
            ) from sleep_failed["cause"]

        # A cancel that arrives after the file was published does not undo it.
        if self.cancel_event.is_set() and not published:
            send_message(JobCancelled(job_id=job_id))
            return

        memory.sample()
        elapsed = _time.monotonic() - started_at
        from localsr.core.video_io import is_partial_output

        partial = is_partial_output(written_path, output_path)
        kept_seconds = 0.0
        kept_frames = 0
        final_path = str(written_path) if partial else output_path
        output_duration_seconds = 0.0
        if final_path and Path(final_path).is_file():
            from localsr.core.video_io import count_video_frames, written_seconds

            output_duration_seconds = written_seconds(final_path)
            if partial:
                kept_seconds = output_duration_seconds
                kept_frames = count_video_frames(final_path)
        send_message(
            VideoJobCompleted(
                job_id=job_id,
                output_path=final_path,
                partial=partial,
                kept_seconds=kept_seconds,
                kept_frames=kept_frames,
                output_duration_seconds=output_duration_seconds,
                frames_processed=state["done"],
                elapsed_seconds=float(elapsed),
                inference_seconds=float(elapsed),
                notes=" ".join(dict.fromkeys(export_notes)),
            )
        )

    def _prepare_bundle(
        self,
        job_id,
        name,
        limit,
        slot,
        work,
        *,
        cancel_event=None,
        status=None,
    ):
        """Run a bundle's hash check or load within its limit, cancellable, saying what it does.

        The work cannot be stopped: at the limit or on a cancel it is left to finish on its
        own thread and the job ends, so the worker stays responsive."""
        status_cb = (
            status
            if status is not None
            else (lambda message: send_message(EngineStatus(job_id=job_id, message=message)))
        )
        try:
            return bounded_preparation(
                name,
                limit,
                work,
                fallback="the job stops",
                slot=slot,
                cancel_event=self.cancel_event if cancel_event is None else cancel_event,
                status=status_cb,
            )
        except PreparationTimeout as error:
            raise RuntimeError(
                f"{error}. LocalSR stopped the job; check that the drive holding the models "
                "is connected, then try again."
            ) from error

    def _verify_temporal_bundle(
        self,
        data,
        job_id="",
        *,
        expected_engine_kind: str | None = None,
        cancel_event=None,
        status=None,
        log_check: bool = True,
    ) -> Path:
        """Authenticate a catalog video bundle off the desktop UI thread."""
        model_id = str(
            (
                data.get("model_id")
                if expected_engine_kind is not None
                else data.get("video_model_id")
            )
            or ""
        )
        if upcoming := coming_soon_model(model_id):
            if resolve_standin_checkpoint(model_id) is None:
                raise ValueError(coming_soon_error_message(upcoming))
        model = VIDEO_CATALOG_BY_ID.get(model_id)
        if model is None:
            raise ValueError("The temporal video model is not in the trusted catalog.")
        if (
            expected_engine_kind is not None
            and getattr(model, "engine_kind", None) != expected_engine_kind
        ):
            raise ValueError("The temporal video model does not match the requested engine.")

        raw_bundle = str(data.get("bundle_dir") or "")
        raw_model_path = (
            str(data.get("model_path") or "") if expected_engine_kind is not None else ""
        )
        supplied_raw = raw_bundle or raw_model_path
        if not supplied_raw:
            raise FileNotFoundError("The temporal video model bundle is unavailable.")
        try:
            supplied = Path(supplied_raw).resolve(strict=True)
            expected = self.model_store.bundle_dir_for(model).resolve(strict=True)
        except OSError as error:
            raise FileNotFoundError("The temporal video model bundle is unavailable.") from error
        if supplied != expected:
            raise ValueError("The temporal video model path does not match the trusted catalog.")
        if raw_bundle and raw_model_path:
            try:
                resolved_model_path = Path(raw_model_path).resolve(strict=True)
            except OSError as error:
                raise FileNotFoundError(
                    "The temporal video model bundle is unavailable."
                ) from error
            if resolved_model_path != expected:
                raise ValueError(
                    "The temporal video model path does not match the trusted catalog."
                )

        if log_check:
            send_message(
                LogMessage(level="info", message="Verifying the temporal model bundle integrity...")
            )
        if not self._prepare_bundle(
            job_id,
            "Checking the video model files",
            BUNDLE_CHECK_SECONDS,
            "bundle-check",
            lambda: self.model_store.is_bundle_installed(model),
            cancel_event=cancel_event,
            status=status,
        ):
            raise ValueError(
                f"{model.name} failed its catalog SHA-256 check. "
                "LocalSR refused to load it; remove the bundle and download it again."
            )
        return expected

    def _verify_preview_bundle(self, model_id: str, engine_kind: str, bundle_dir: str) -> Path:
        """The preview square loads the bundle a video job loads: the same path and SHA-256
        checks first, with the same stamp cache, so a second look does not read it again."""
        return self._verify_temporal_bundle(
            {"model_id": model_id, "model_path": bundle_dir},
            expected_engine_kind=engine_kind,
            status=lambda _message: None,
            log_check=False,
        )

    def _verify_interpolation_bundle(
        self,
        *,
        model_id: str,
        bundle_dir: str | None = None,
        checkpoint_path: str | None = None,
        job_id: str = "",
        cancel_event=None,
        status=None,
        emit_stage: bool = False,
    ) -> tuple[Any, Path]:
        """Authenticate a catalog frame-interpolation bundle's path, file, and SHA-256."""
        resolved_model_id = str(model_id or DEFAULT_INTERPOLATION_MODEL_ID)
        if upcoming := coming_soon_model(resolved_model_id):
            if resolve_standin_checkpoint(resolved_model_id) is None:
                raise ValueError(coming_soon_error_message(upcoming))
        model = INTERPOLATION_CATALOG_BY_ID.get(resolved_model_id)
        if model is None or getattr(model, "engine_kind", None) != "rife":
            raise ValueError("The frame interpolation model is not in the trusted catalog.")
        if len(model.files) != 1:
            raise ValueError("The frame interpolation model catalog entry is invalid.")
        (checkpoint,) = model.files
        ckpt_path = self.model_store.bundle_file_path(model, checkpoint)
        try:
            expected_dir = self.model_store.bundle_dir_for(model).resolve(strict=True)
        except OSError as error:
            raise FileNotFoundError(
                f"{model.name} is not downloaded. Download it, or turn frame interpolation off."
            ) from error
        if bundle_dir is None and checkpoint_path is None:
            raise ValueError("The frame interpolation model path does not match the catalog.")
        if bundle_dir is not None:
            if not bundle_dir:
                raise FileNotFoundError(
                    f"{model.name} is not downloaded. Download it, or turn frame interpolation off."
                )
            try:
                supplied_dir = Path(bundle_dir).resolve(strict=True)
            except OSError as error:
                raise FileNotFoundError(
                    f"{model.name} is not downloaded. Download it, or turn frame interpolation off."
                ) from error
            if supplied_dir != expected_dir:
                raise ValueError("The frame interpolation model path does not match the catalog.")
        if checkpoint_path is not None:
            if not checkpoint_path:
                raise FileNotFoundError(
                    f"{model.name} is not downloaded. Download it, or turn frame interpolation off."
                )
            try:
                supplied_ckpt = Path(checkpoint_path).resolve(strict=True)
                expected_ckpt = ckpt_path.resolve(strict=True)
            except OSError as error:
                raise FileNotFoundError(
                    f"{model.name} is not downloaded. Download it, or turn frame interpolation off."
                ) from error
            if not expected_ckpt.is_file() or supplied_ckpt != expected_ckpt:
                raise ValueError("The frame interpolation model path does not match the catalog.")
        if emit_stage:
            send_message(VideoStageProgress(job_id=job_id, stage="loading_interpolation"))
        if not self._prepare_bundle(
            job_id,
            "Checking the frame interpolation model",
            BUNDLE_CHECK_SECONDS,
            "bundle-check",
            lambda: self.model_store.is_bundle_installed(model),
            cancel_event=cancel_event,
            status=status,
        ):
            raise ValueError(
                f"{model.name} failed its catalog SHA-256 check. "
                "LocalSR refused to load it; remove it and download it again."
            )
        return model, ckpt_path

    def _interpolation_synthesizer(self, job_id, data):
        """Verify the catalog RIFE bundle, then load it for this job's device."""
        _model, ckpt_path = self._verify_interpolation_bundle(
            model_id=str(data.get("interpolation_model_id") or DEFAULT_INTERPOLATION_MODEL_ID),
            bundle_dir=str(data.get("interpolation_bundle_dir") or ""),
            job_id=job_id,
            emit_stage=True,
        )
        from localsr.video_models.rife.engine import RifeSynthesizer, torch_device_for

        target_dev = torch_device_for(str(data["device"]))
        cached = self.engine.loaded_entry(str(ckpt_path))
        if (
            cached is not None
            and isinstance(cached[0], RifeSynthesizer)
            and cached[1] == target_dev
        ):
            synth = cached[0]
            synth.status_callback = lambda message: send_message(
                EngineStatus(job_id=job_id, message=message)
            )
            synth.note_callback = lambda message: self.engine.add_note(message)
            return synth
        synth = self._prepare_bundle(
            job_id,
            "Loading the frame interpolation model",
            BUNDLE_LOAD_SECONDS,
            "bundle-load",
            lambda: RifeSynthesizer(
                ckpt_path,
                str(data["device"]),
                status_callback=lambda message: send_message(
                    EngineStatus(job_id=job_id, message=message)
                ),
                # A route change mid-job belongs on the finished result too.
                note_callback=lambda message: self.engine.add_note(message),
            ),
        )
        if isinstance(synth, RifeSynthesizer) and hasattr(synth, "device"):
            import torch

            self.engine.keep_loaded(
                str(ckpt_path),
                synth,
                synth.device,
                torch.float16 if getattr(synth, "half", False) else torch.float32,
                "rife",
            )
        return synth

    def _audio_denoiser(self, job_id, data):
        """Verify the catalog audio cleanup bundle, then load its ONNX session."""
        model_id = str(data.get("audio_denoise_model_id") or DEFAULT_AUDIO_MODEL_ID)
        if upcoming := coming_soon_model(model_id):
            if resolve_standin_checkpoint(model_id) is None:
                raise ValueError(coming_soon_error_message(upcoming))
        model = AUDIO_CATALOG_BY_ID.get(model_id)
        if model is None:
            raise ValueError("The audio cleanup model is not in the trusted catalog.")
        supplied = Path(str(data.get("audio_denoise_bundle_dir") or ""))
        try:
            supplied = supplied.resolve(strict=True)
            expected = self.model_store.bundle_dir_for(model).resolve(strict=True)
        except OSError as error:
            raise FileNotFoundError(
                f"{model.name} is not downloaded. Download it, or turn Clean up audio off."
            ) from error
        if supplied != expected:
            raise ValueError("The audio cleanup model path does not match the catalog.")
        send_message(VideoStageProgress(job_id=job_id, stage="loading_audio_denoise"))
        if not self._prepare_bundle(
            job_id,
            "Checking the audio cleanup model",
            BUNDLE_CHECK_SECONDS,
            "bundle-check",
            lambda: self.model_store.is_bundle_installed(model),
        ):
            raise ValueError(
                f"{model.name} failed its catalog SHA-256 check. "
                "LocalSR refused to load it; remove the bundle and download it again."
            )
        from localsr.core.audio_denoise import load_denoiser

        bundle_dir = self.model_store.bundle_dir_for(model)
        filenames = [file.filename for file in model.files]
        return self._prepare_bundle(
            job_id,
            "Loading the audio cleanup model",
            BUNDLE_LOAD_SECONDS,
            "bundle-load",
            lambda: load_denoiser(model.engine_kind, bundle_dir, filenames=filenames),
        )

    def _resolve_video_noise_fallback(self):
        """Return SCUNet (scunet_color_real_psnr) if installed locally, for NAFNet clip fallback."""
        from localsr.core.video_pipeline import VideoFixStage

        scunet = CATALOG_BY_ID.get("scunet_color_real_psnr")
        if scunet is None or not self.model_store.is_installed(scunet):
            return None
        scunet_path = str(self.model_store.path_for(scunet))
        try:
            scunet_info = self.model_adapter.inspect(scunet_path)
        except InterruptedError:
            raise
        except Exception:  # noqa: BLE001 - unreadable fallback checkpoint -> skip noise stage
            return None
        return VideoFixStage(
            model_path=scunet_path,
            model_info=scunet_info,
            model_id=scunet.model_id,
            halo=scunet.recommended_halo,
            fix="noise",
            time_factor=scunet.time_factor,
            step_id="noise",
        )

    def _run_video_job(self, job_id, data):
        # Temporal engines route before the Spandrel inspect: their bundles
        # are not single-image checkpoints. An engine this build cannot
        # serve fails the job with a status-bar-ready message instead of a
        # stack trace, and frame-by-frame stays available.
        from localsr.core.video_engines import (
            flashvsr_runtime_issue,
            kandinsky_vsr_runtime_issue,
            resolve_video_engine,
            seedvr2_runtime_issue,
        )

        converts_to_hdr = _converts_to_hdr(data.get("stages"))
        if data.get("video_codec") == "auto":
            from localsr.core.media_bridge import automatic_video_codec, load_media_bridge
            from localsr.core.video_pipeline import export_hdr_mode

            bridge = load_media_bridge(data.get("external_ffmpeg"))
            codec = automatic_video_codec(
                bridge,
                str(data.get("container", "mp4")),
                # SDR to HDR on an SDR source writes HDR, so Automatic picks an HDR export.
                export_hdr_mode(
                    str(data.get("video_path", "")),
                    bridge,
                    str(data.get("hdr_mode", "reject")),
                    converts_to_hdr,
                ),
                int(data.get("video_bit_depth", 8)),
            )
            data = {**data, "video_codec": codec, "_automatic_codec": True}
            send_message(LogMessage(level="info", message=f"Automatic video format: {codec}"))
        model_kind = str(data.get("model_kind", "spandrel_image"))
        video_model_id = str(data.get("video_model_id") or "")
        if upcoming_video := coming_soon_model(video_model_id):
            standin = resolve_standin_checkpoint(video_model_id)
            if standin is None:
                raise ValueError(coming_soon_error_message(upcoming_video))
            send_message(
                LogMessage(
                    level="warning",
                    message=(
                        f"Developer stand-in active: using unpinned local checkpoint {standin} "
                        f"for coming-soon model {upcoming_video.name}."
                    ),
                )
            )
            if resolve_video_engine(model_kind) is None:
                raise ValueError(
                    f"{upcoming_video.name} does not have a temporal video engine in this build yet."
                )
        interpolating = str(data.get("interpolation") or "off") != "off"
        if data.get("slow_motion") and str(data.get("interpolation") or "off") not in {"x2", "x4"}:
            raise ValueError("Slow motion needs 2× or 4× added frames.")
        if interpolating and model_kind != "spandrel_image":
            raise ValueError(
                "Frame interpolation works with the frame-by-frame engine in this version. "
                "Choose Per frame or turn interpolation off."
            )
        if model_kind == LIVE_ENGINE_KIND:
            # Live ×2 (Labs) streams decode, the Neural Engine and the encoder side by side.
            from localsr.worker.live_job import run_live_video_job

            if converts_to_hdr:
                raise ValueError("SDR to HDR works with the frame-by-frame engine in this version.")
            _release_engine_under_pressure(self._engine)
            run_live_video_job(self, job_id, data)
            return
        if model_kind == "seedvr2":
            raw_device = str(data.get("device", ""))
            backend = raw_device.split(":", 1)[0]
            if backend in {"directml", "xpu", "openvino", "qnn"}:
                raise ValueError(
                    "SeedVR2 does not support this GPU backend. Choose frame-by-frame video "
                    "for Intel/DirectML, or a compatible CUDA, ROCm or Metal engine for SeedVR2."
                )
            if issue := seedvr2_runtime_issue():
                raise ValueError(issue)
            if backend == "cpu":
                raise ValueError(
                    "SeedVR2 cannot run on the CPU. Choose an Apple, NVIDIA CUDA or AMD ROCm GPU; "
                    "Per frame works on this computer."
                )
            if backend not in {"mps", "cuda", "auto"}:
                raise ValueError(
                    "SeedVR2 runs on Apple, NVIDIA CUDA and AMD ROCm graphics only. "
                    "Per frame works on this computer."
                )
            catalog_video = VIDEO_CATALOG_BY_ID.get(video_model_id)
            if backend == "mps" and (
                (catalog_video is not None and "mps" in catalog_video.unsupported_backends)
                or "fp8" in video_model_id.lower()
            ):
                raise ValueError(
                    "SeedVR2 FP8 needs an NVIDIA CUDA or AMD ROCm GPU and cannot run on an Apple GPU. "
                    "Choose SeedVR2 3B Q4, SeedVR2 3B Full detail, or Per frame instead."
                )
        if model_kind == "flashvsr":
            if is_legacy_apple_silicon_macos():
                raise ValueError(LEGACY_APPLE_SILICON_MACOS_REASON)
            raw_device = str(data.get("device", ""))
            backend = raw_device.split(":", 1)[0]
            if backend == "cuda":
                import re

                if not re.fullmatch(r"cuda(?::\d+)?", raw_device):
                    raise ValueError(
                        f"Invalid FlashVSR CUDA/ROCm device: {raw_device!r}. "
                        "Choose frame-by-frame video for CPU or other backends."
                    )
            elif backend not in {"mps", "auto"}:
                raise ValueError(
                    "FlashVSR runs on Apple Silicon GPU (mps), NVIDIA CUDA, or AMD ROCm GPU only. "
                    "Choose frame-by-frame video for CPU or other backends."
                )
        if model_kind == "flashvsr" and (issue := flashvsr_runtime_issue()):
            raise ValueError(issue)
        if model_kind == "kandinsky_vsr":
            if is_legacy_apple_silicon_macos():
                raise ValueError(LEGACY_APPLE_SILICON_MACOS_REASON)
            if str(data.get("device", "")).split(":", 1)[0] not in {"mps", "cuda", "auto"}:
                raise ValueError(
                    "Kandinsky VSR 2.0 runs on Apple, NVIDIA CUDA and AMD ROCm graphics only. "
                    "Choose one of those devices, or a frame-by-frame model."
                )
            if issue := kandinsky_vsr_runtime_issue():
                raise ValueError(issue)
        engine_factory = resolve_video_engine(model_kind)
        if engine_factory is not None:
            if (
                data.get("video_bit_depth") == 10
                or data.get("video_codec") == "prores_hq"
                or data.get("container") == "sequence"
            ):
                raise ValueError("High-bit-depth export requires the frame-by-frame video engine.")
            if converts_to_hdr:
                raise ValueError("SDR to HDR works with the frame-by-frame engine in this version.")
            if data.get("hdr_mode") == "preserve":
                raise ValueError("HDR preservation requires the frame-by-frame HAT engine (Labs).")
            send_message(VideoStageProgress(job_id=job_id, stage="verifying_model"))
            self._verify_temporal_bundle(data, job_id)
            if model_kind == "seedvr2":
                from functools import partial

                engine_factory = partial(
                    engine_factory,
                    low_memory=bool(data.get("video_low_memory", True)),
                    model_id=str(data.get("video_model_id") or ""),
                )
            elif model_kind == "kandinsky_vsr":
                from functools import partial

                engine_factory = partial(
                    engine_factory,
                    model_id=video_model_id,
                    cancel_event=self.cancel_event,
                )
            elif model_kind == "flashvsr":
                from functools import partial

                engine_factory = partial(
                    engine_factory, model_id=str(data.get("video_model_id") or "")
                )
            _release_engine_under_pressure(self._engine)
            self._run_temporal_video_job(job_id, data, engine_factory)
            return

        from localsr.core.media_bridge import load_media_bridge
        from localsr.core.sharpen_steps import SHARPENING_STEPS
        from localsr.core.steps import PHASES, STEPS_BY_ID, is_model_step_stage
        from localsr.core.video_chain import VIDEO_STEP_HANDLERS
        from localsr.core.video_pipeline import VideoFixStage, VideoJobConfig

        synthesizer = self._interpolation_synthesizer(job_id, data) if interpolating else None
        clean_audio = (
            bool(data.get("audio_denoise", False))
            and data.get("fps") is None
            and not data.get("slow_motion", False)
        )
        audio_denoiser = self._audio_denoiser(job_id, data) if clean_audio else None
        send_message(LogMessage(level="info", message="Inspecting model for video job..."))
        self.engine.neural_engine_enabled = bool(data.get("neural_engine", True))
        self.engine.status_callback = lambda message: send_message(
            EngineStatus(job_id=job_id, message=message)
        )
        # The checkpoint read and a backend's preparation report and can be cancelled like
        # an image job's; notes of earlier work are not this video's.
        self.model_adapter.status_callback = self.engine.status_callback
        self.model_adapter.cancel_event = self.cancel_event
        self.engine.take_notes()
        self._warn_standin_stages(data.get("stages"))
        pipeline = resolve_image_pipeline(
            raw_stages=data.get("stages"),
            model_path=str(data["model_path"]),
            output_scale=data.get("output_scale"),
            media="video",
        )
        from localsr.core.kandinsky_sr import shown_name

        for stage in pipeline.stages:
            if (bundle := PHOTO_CATALOG_BY_ID.get(stage.model_id)) is not None:
                raise ValueError(f"{shown_name(bundle)} runs on photos only.")
            if stage.mask_path:
                raise ValueError(f"Video stage {stage.step_id!r} does not support masks.")
            if stage.step_id != "faces" and is_model_step_stage(STEPS_BY_ID[stage.step_id]):
                raise ValueError(
                    f"Video stage {stage.step_id!r} brings its own model, which only photos "
                    "run in this version."
                )
        # The steps that run after the main model; a job without a main model lists them with
        # its other stages. Dehalo and Natural sharpen run on every frame at its final size and
        # Film grain on every frame the job writes (VideoJobConfig.postprocess_stages); Faces
        # runs on every frame with the face model (VideoJobConfig.faces); SDR to HDR runs on the
        # finished frames (VideoJobConfig.sdr_to_hdr). Every other step after the main model is
        # a photo step.
        after_main = [
            stage
            for stage in pipeline.stages
            if PHASES.index(STEPS_BY_ID[stage.step_id].phase) > PHASES.index("face")
        ]
        for stage in after_main:
            if (
                stage.step_id not in SHARPENING_STEPS
                and stage.step_id not in VIDEO_STEP_HANDLERS
                and stage.step_id not in (SDR_TO_HDR_STEP, "faces", "deflicker")
            ):
                raise ValueError(
                    f"Video stage {stage.step_id!r} cannot run after the main model in this "
                    "version."
                )
        sdr_to_hdr = next((stage for stage in after_main if stage.step_id == SDR_TO_HDR_STEP), None)
        faces_stage = next((stage for stage in after_main if stage.step_id == "faces"), None)
        deflicker_stage = next(
            (stage for stage in after_main if stage.step_id == "deflicker"), None
        )
        face_model_path = None if pipeline.primary is None else data.get("face_model_path")
        release_except = getattr(self.engine, "release_models_except", None)
        if callable(release_except):
            release_except(
                {stage.model_path for stage in pipeline.stages if stage.model_path}
                | ({face_model_path} if face_model_path else set())
            )
        preprocess_stages: list[VideoFixStage] = []
        for stage in pipeline.preprocess_stages:
            if any(stage is later for later in after_main):
                continue
            if stage.model_path:
                stage_info = self.model_adapter.inspect(stage.model_path)
                if int(getattr(stage_info, "scale", 0)) != 1:
                    raise ValueError(
                        "A preprocessing restoration checkpoint must have native scale 1×."
                    )
                if (
                    int(getattr(stage_info, "in_channels", 3)) != 3
                    or int(getattr(stage_info, "out_channels", 3)) != 3
                ):
                    raise ValueError("A fix must preserve the working frame channels.")
            else:
                stage_info = None
            catalog_model = CATALOG_BY_ID.get(stage.model_id)
            preprocess_stages.append(
                VideoFixStage(
                    model_path=stage.model_path,
                    model_info=stage_info,
                    model_id=stage.model_id,
                    halo=catalog_model.recommended_halo if catalog_model else 0,
                    fix=stage.fix,
                    time_factor=catalog_model.time_factor if catalog_model else 1.0,
                    step_id=stage.step_id,
                    params=dict(stage.params),
                )
            )
        if pipeline.primary is None:
            info = None
            primary_time_factor = 0.0
            model_path = ""
        else:
            model_path = str(data["model_path"])
            try:
                info = self.model_adapter.inspect(model_path)
            except InterruptedError:
                raise
            except Exception as error:
                from localsr.core.model_adapter import (
                    Refusal,
                    UnreadableCheckpointError,
                    is_out_of_memory,
                    missing_checkpoint_message,
                    unreadable_checkpoint_message,
                )

                if (
                    pipeline.primary.model_id == "__custom__"
                    and not isinstance(error, Refusal)
                    and not is_out_of_memory(error)
                ):
                    message = (
                        missing_checkpoint_message(model_path)
                        if isinstance(error, FileNotFoundError)
                        else unreadable_checkpoint_message(model_path)
                    )
                    raise UnreadableCheckpointError(message) from error
                raise
            if data.get("output_scale") == 1 and int(getattr(info, "scale", 1)) > 1:
                face_model_path = None
                primary_time_factor = 0.0
            else:
                primary_catalog = CATALOG_BY_ID.get(pipeline.primary.model_id)
                primary_time_factor = primary_catalog.time_factor if primary_catalog else 1.0

        face_info = None
        if face_model_path:
            try:
                face_info = self.model_adapter.inspect(face_model_path)
            except InterruptedError:
                raise
            except Exception as error:  # noqa: BLE001
                send_message(
                    WarningMessage(
                        message=f"Could not inspect face model, falling back to general only: {error}"
                    )
                )
                face_model_path = None

        faces_config = None
        if faces_stage is not None:
            faces_info = self.model_adapter.inspect(faces_stage.model_path)
            if (
                int(getattr(faces_info, "scale", 0)) != 1
                or int(getattr(faces_info, "in_channels", 3)) != 3
                or int(getattr(faces_info, "out_channels", 3)) != 3
            ):
                raise ValueError(
                    "The Faces model must keep the size and the three colour channels."
                )
            from localsr.core.face_detection import small_face_model_path
            from localsr.core.video_pipeline import VideoFacesConfig

            small_face_path = small_face_model_path(
                store=None, cancel_event=self.cancel_event, allow_download=True
            )
            small_face_info = (
                self.model_adapter.inspect(str(small_face_path))
                if small_face_path is not None
                else None
            )
            faces_config = VideoFacesConfig(
                model_path=faces_stage.model_path,
                model_info=faces_info,
                strength=float(faces_stage.params.get("strength", 1.0)),
                small_model_path=str(small_face_path) if small_face_path is not None else None,
                small_model_info=small_face_info,
            )

        config = VideoJobConfig(
            video_path=data["video_path"],
            model_path=model_path,
            output_video_path=data["output_video_path"],
            model_info=info,
            device_str=data["device"],
            precision_str=data["precision"],
            tile_size=int(data["tile_size"]),
            halo=int(data["halo"]),
            safe_memory=bool(data.get("safe_memory", True)),
            temporary_directory=_video_scratch_directory(data),
            container=str(data.get("container", "mp4")),
            video_codec=str(data.get("video_codec", "av1")),
            automatic_codec=bool(data.get("_automatic_codec", False)),
            video_bit_depth=int(data.get("video_bit_depth", 8)),
            av1_film_grain=bool(data.get("av1_film_grain", False)),
            image_sequence=bool(data.get("image_sequence")),
            sequence_fps=data.get("sequence_fps"),
            crf=int(data.get("crf", 18)),
            start_frame=data.get("start_frame"),
            end_frame=data.get("end_frame"),
            fps_override=data.get("fps"),
            face_model_path=face_model_path,
            face_model_info=face_info,
            face_fidelity=float(data.get("face_fidelity", 0.7)),
            deflicker=bool(data.get("deflicker", False)) or deflicker_stage is not None,
            deflicker_window=int(
                deflicker_stage.params.get("deflicker_window", data.get("deflicker_window", 3))
                if deflicker_stage is not None
                else data.get("deflicker_window", 3)
            ),
            output_scale=data.get("output_scale"),
            hdr_mode=str(data.get("hdr_mode", "reject")),
            external_ffmpeg=load_media_bridge(data.get("external_ffmpeg")),
            interpolation=str(data.get("interpolation") or "off"),
            interpolation_order=str(data.get("interpolation_order") or "after_upscale"),
            slow_motion=bool(data.get("slow_motion", False)),
            preprocess_stages=tuple(preprocess_stages),
            postprocess_stages=tuple(
                VideoFixStage(
                    model_path="",
                    model_info=None,
                    step_id=stage.step_id,
                    params=dict(stage.params),
                )
                for stage in after_main
                if stage is not sdr_to_hdr
                and stage is not faces_stage
                and stage is not deflicker_stage
            ),
            faces=faces_config,
            primary_time_factor=primary_time_factor,
            primary_strength=(
                float(pipeline.primary.params.get("strength", 1.0))
                if pipeline.primary is not None
                else 1.0
            ),
            audio_denoise=clean_audio,
            audio_denoise_bundle_dir=data.get("audio_denoise_bundle_dir"),
            audio_denoiser=audio_denoiser,
            sdr_to_hdr=dict(sdr_to_hdr.params) if sdr_to_hdr is not None else None,
            primary_model_id=pipeline.primary.model_id if pipeline.primary is not None else "",
            primary_fix=pipeline.primary.fix if pipeline.primary is not None else None,
            noise_fallback=self._resolve_video_noise_fallback,
        )

        preview_encoder, source_encoder = WorkerServer._create_video_preview_encoders(
            self, job_id, data
        )

        from localsr.core.hdr import tone_map_to_sdr
        from localsr.core.video_io import VIDEO_ALPHA_NOTE, probe_video, rgb8, source_has_alpha

        if source_has_alpha(config.video_path, image_sequence=config.image_sequence):
            self.engine.add_note(VIDEO_ALPHA_NOTE)

        hdr_format = (
            probe_video(
                config.video_path,
                config.external_ffmpeg,
                config.temporary_directory,
                image_sequence=config.image_sequence,
                sequence_fps=config.sequence_fps,
            ).hdr_format
            if config.hdr_mode == "preserve"
            else ""
        )
        hdr_transfer = 18 if hdr_format == "HLG" else 16
        current_frame = -1

        from localsr.core.live_preview import video_proxy_stride

        def display_pixels(pixels):
            # Bound the display proxy before copying or tone mapping a 16K HDR
            # output. The export continues to use the original float array.
            stride = video_proxy_stride(*pixels.shape[:2])
            proxy = pixels[::stride, ::stride]
            return tone_map_to_sdr(proxy, hdr_transfer, 9) if hdr_format else rgb8(proxy)

        def tile_preview(phase, tile, pixels, done, count, width, height, size):
            geometry = dict(
                output_x=tile.out_x if tile else 0,
                output_y=tile.out_y if tile else 0,
                output_width=tile.out_w if tile else 0,
                output_height=tile.out_h if tile else 0,
                image_width=width,
                image_height=height,
            )
            send_message(
                TileUpdate(
                    job_id=job_id,
                    frame_index=current_frame,
                    phase=phase,
                    completed_tiles=done,
                    total_tiles=count,
                    active_tile_size=size,
                    **geometry,
                )
            )
            if pixels is not None:
                preview_encoder.submit(
                    job_id=job_id,
                    frame_index=current_frame,
                    preview_kind="tile",
                    pixels=display_pixels(pixels.transpose(1, 2, 0)),
                    force=done >= count,
                    active_tile_size=size,
                    **geometry,
                )

        # The chain anchors an HDR tile only when the preview will take it (~2 a second).
        tile_preview.wants_pixels = lambda final: preview_encoder.accepts(force=final)

        def tile_progress(frame, total_frames, done, count, elapsed, remaining, size):
            send_message(
                VideoTileProgress(
                    job_id,
                    frame,
                    total_frames,
                    done,
                    count,
                    elapsed,
                    remaining,
                    size,
                )
            )

        def frame_started(frame_index: int, total_frames: int) -> None:
            nonlocal current_frame
            current_frame = frame_index
            preview_encoder.clear()
            send_message(
                VideoFrameStarted(
                    job_id=job_id,
                    frame_index=int(frame_index),
                    total_frames=int(total_frames),
                )
            )

        def enhanced_frame(frame_index: int, total_frames: int, pixels: np.ndarray) -> None:
            preview_encoder.submit(
                job_id=job_id,
                preview_kind="video",
                frame_index=frame_index,
                pixels=display_pixels(pixels),
                force=bool(total_frames > 0 and frame_index + 1 >= total_frames),
                output_width=int(pixels.shape[1]),
                output_height=int(pixels.shape[0]),
                image_width=int(pixels.shape[1]),
                image_height=int(pixels.shape[0]),
            )

        def source_frame(frame_index: int, total_frames: int, pixels: np.ndarray) -> None:
            source_encoder.submit(
                job_id=job_id,
                preview_kind="source_video",
                frame_index=frame_index,
                pixels=display_pixels(pixels),
                force=True,
            )

        def progress_cb(
            frames_done: int, total_frames: int, elapsed: float, remaining: float | None
        ) -> None:
            send_message(
                VideoFrameCompleted(
                    job_id=job_id,
                    frame_index=max(0, int(frames_done) - 1),
                    total_frames=int(total_frames),
                    frames_processed=int(frames_done),
                    elapsed_seconds=float(elapsed),
                    estimated_remaining_seconds=float(remaining or 0.0),
                    jpeg_base64="",
                )
            )

        send_message(LogMessage(level="info", message="Starting video inference..."))
        self.engine.automatic_device = bool(data.get("automatic_device", False))
        self.engine.cpu_on_mismatch = True
        from localsr.core.media_route import collected_routes, route_line

        with collected_routes() as routes:
            try:
                result = _run_video_job_fn()(
                    config=config,
                    engine=self.engine,
                    cancel_event=self.cancel_event,
                    frame_started_cb=frame_started,
                    source_frame_cb=source_frame if source_encoder.enabled else None,
                    enhanced_frame_cb=enhanced_frame,
                    progress_cb=progress_cb,
                    tile_callback=tile_preview if bool(data.get("preview_enabled", True)) else None,
                    tile_progress_cb=tile_progress,
                    warning_callback=lambda message: send_message(
                        LogMessage(level="warning", message=message)
                    ),
                    stage_cb=lambda stage, completed=0, total=0: send_message(
                        VideoStageProgress(
                            job_id=job_id, stage=stage, completed=completed, total=total
                        )
                    ),
                    audio_progress_cb=lambda done, total, elapsed, remaining: send_message(
                        VideoStageProgress(
                            job_id=job_id,
                            stage="audio_denoise",
                            completed=int(done),
                            total=int(total),
                            frame_index=0,
                            total_frames=0,
                            elapsed_seconds=float(elapsed),
                            frames_processed=0,
                            estimated_remaining_seconds=float(remaining or 0.0),
                        )
                    ),
                    synthesizer=synthesizer,
                    keep_partial=lambda: self._keep_partial_for_job(job_id),
                )
                actual_devices = (
                    self.engine.automatic_actual_devices if data.get("automatic_device") else []
                )
            except InterruptedError:
                preview_encoder.close()
                source_encoder.close()
                send_message(JobCancelled(job_id=job_id))
                return
            finally:
                self.engine.automatic_device = False
                self.engine.cpu_on_mismatch = False
                preview_encoder.close()
                source_encoder.close()
                # One line per job names the decoder and encoder that ran, also for a job that
                # failed or was cancelled (lane 464: the logs did not say which path ran).
                if line := route_line(routes):
                    send_message(LogMessage(level="info", message=line))

        # run_video_job returns only after the output was published, so a cancel
        # that arrived during its cleanup does not undo the saved file.
        send_message(
            VideoJobCompleted(
                job_id=job_id,
                output_path=result.output_path,
                partial=result.partial,
                kept_seconds=result.kept_seconds,
                kept_frames=result.kept_frames,
                output_duration_seconds=getattr(result, "output_duration_seconds", 0.0),
                frames_processed=result.frames_processed,
                elapsed_seconds=result.elapsed_seconds,
                inference_seconds=result.inference_seconds,
                notes=" ".join(self.engine.take_notes()),
                actual_devices=actual_devices,
            )
        )
        self._refresh_device_choice_if_changed()


# Every module the server imports inside a function, so the worker starts without them
# (tests/test_worker_startup.py keeps this list complete). A packaged worker that lacks one
# would only fail at the first job that needs it; `--import-check` imports them all now.
DEFERRED_IMPORTS = (
    "PIL",
    "localsr.core.audio_denoise",
    "localsr.core.backend_validation",
    "localsr.core.benchmark",
    "localsr.core.benchmark_v2",
    "localsr.core.benchmark_sweep",
    "localsr.core.benchmark_v3",
    "localsr.core.benchmark_v4",
    "localsr.core.benchmark_v4_spec",
    "localsr.core.child_processes",
    "localsr.core.dereflect",
    "localsr.core.external_ffmpeg",
    "localsr.core.face_detection",
    "localsr.core.gpu_fallback",
    "localsr.core.gpu_guard",
    "localsr.core.hardware",
    "localsr.core.hdr",
    "localsr.core.image_edit",
    "localsr.core.image_io",
    "localsr.core.image_sequence",
    "localsr.core.inference",
    "localsr.core.kandinsky_sr",
    "localsr.core.live_preview",
    "localsr.core.media_bridge",
    "localsr.core.media_codecs",
    "localsr.core.media_features",
    "localsr.core.media_route",
    "localsr.core.memory_errors",
    "localsr.core.model_adapter",
    "localsr.core.onnx_runtime",
    "localsr.core.remove_generative",
    "localsr.core.remove_objects",
    "localsr.core.repair",
    "localsr.core.sharpen_steps",
    "localsr.core.sleep_recovery",
    "localsr.core.speed_probe",
    "localsr.core.steppe_sr",
    "localsr.core.steps",
    "localsr.core.video_chain",
    "localsr.core.video_engines",
    "localsr.core.video_io",
    "localsr.core.video_memory",
    "localsr.core.vosr_sr",
    "localsr.core.video_normalization",
    "localsr.core.video_pipeline",
    "localsr.image_models.kandinsky_sr.flash",
    "localsr.image_models.kandinsky_sr.transformer",
    "localsr.video_models.flashvsr.mlx_cache",
    "localsr.video_models.kandinsky_vsr.engine",
    "localsr.video_models.rife.engine",
    "localsr.worker.compare_regions",
    "localsr.worker.dust_find",
    "localsr.worker.diagnosis",
    "localsr.worker.image_batch",
    "localsr.worker.image_job",
    "localsr.worker.live_job",
    "localsr.worker.model_speeds",
    "localsr.worker.patch_preview",
    "localsr.worker.sequence_proxy",
    "localsr.worker.stamps_find",
    "localsr.worker.text_find",
    "numpy",
    "psutil",
    "torch",
)


# Model code a job imports on its first use, outside this file: Kandinsky ImageSR's engine,
# VOSR's engine and the Diffusers, gguf and safetensors modules they load bundles with. A
# packaged worker without them would fail only when the model first runs.
def _torch25_model_imports_supported() -> bool:
    """Check with stdlib metadata only so importing server.py keeps numpy/torch deferred."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        torch_version = tuple(int(part) for part in version("torch").split(".")[:2])
    except (PackageNotFoundError, ValueError):
        return False
    return torch_version >= (2, 5)


def _model_imports() -> tuple[str, ...]:
    if not _torch25_model_imports_supported():
        return (
            "gguf",
            "localsr.core.diagnosis",
            "localsr.core.diagnosis_measures",
            "safetensors",
        )
    return (
        "diffusers.models.autoencoders.autoencoder_kl",
        "diffusers.models.autoencoders.autoencoder_tiny",
        "gguf",
        "localsr.core.diagnosis",
        "localsr.core.diagnosis_measures",
        "localsr.image_models.kandinsky_sr",
        "localsr.image_models.steppe.engine",
        "localsr.image_models.vosr.engine",
        "safetensors",
    )


MODEL_IMPORTS = _model_imports()

# Modules a release build leaves out on purpose. The server imports them only behind their switch
# and tolerates their absence, so import_check must not ask for them.
OPTIONAL_IMPORTS = (
    "localsr.devdiag",
    "localsr.image_models.kandinsky_sr.mlx_cache",
)


def import_check(modules: tuple[str, ...] = DEFERRED_IMPORTS + MODEL_IMPORTS) -> int:
    """Import every deferred module; print what failed as JSON and return 1 if any did."""
    required = tuple(name for name in modules if name not in OPTIONAL_IMPORTS)
    failed: dict[str, str] = {}
    for name in required:
        try:
            importlib.import_module(name)
        except Exception as error:  # noqa: BLE001 - every missing module is reported, not the first
            failed[name] = f"{type(error).__name__}: {error}"
    print(json.dumps({"checked": len(required), "failed": failed}, sort_keys=True))
    return 1 if failed else 0


def main():
    if sys.argv[1:2] == ["--import-check"]:
        raise SystemExit(import_check())
    if len(sys.argv) > 1 and sys.argv[1] == "--backend-probe":
        import argparse

        from localsr.core.backend_validation import probe

        parser = argparse.ArgumentParser()
        parser.add_argument("--backend-probe", required=True)
        parser.add_argument("--output", type=Path, required=True)
        args = parser.parse_args()
        result = probe(args.backend_probe)
        args.output.write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return
    if os.environ.get("LOCALSR_DEVDIAG") == "1":
        try:
            import localsr.devdiag as devdiag

            devdiag.init_sink()
            devdiag.record("startup", "engine", {"version": __version__})
        except ImportError:
            pass
    server = WorkerServer(requests=detach_request_stream())
    server.run()
    if os.environ.get("LOCALSR_DEVDIAG") == "1":
        try:
            import localsr.devdiag as devdiag

            devdiag.record("shutdown", "engine", {"recorded": devdiag.snapshot()["recorded"]})
            devdiag.close_sink()
        except ImportError:
            pass
    if abandoned_work_running() or server.preparer.alive():
        # A thread stuck in native code (an ONNX export, a driver compile, a model being
        # prepared) cannot be stopped, and Python aborts when it finalizes around one.
        # Everything has been closed by now.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)


if __name__ == "__main__":
    main()
