"""Detect system sleep during video GPU work and recover once after wake.

When a laptop lid closes or the computer sleeps while a GPU chunk/frame is in
flight, OS drivers invalidate active GPU command buffers or device contexts:
- macOS Metal / MLX / MPS: kIOGPUCommandBufferCallbackErrorImpactingInteractivity
  ("Impacting Interactivity") or MTLCommandBuffer execution failure.
- Windows DirectML: DXGI_ERROR_DEVICE_REMOVED (0x887A0005) / RESET / HUNG.
- Windows / Linux CUDA, Linux ROCm, Intel XPU: lost GPU context or device.
- CPU jobs survive OS sleep/resume transparently and are never retried here.

Sleep is detected by comparing two monotonic clocks around each chunk/frame:
one that advances during sleep and one that pauses during sleep.
- macOS: CLOCK_MONOTONIC_RAW (mach_continuous_time) vs CLOCK_UPTIME_RAW
  (mach_absolute_time); see clock_gettime(3).
- Linux: CLOCK_BOOTTIME vs CLOCK_MONOTONIC; see clock_gettime(2)/(3).
- Windows: QueryInterruptTime (fallback GetTickCount64) vs
  QueryUnbiasedInterruptTime; see Microsoft realtimeapiset.h documentation.
"""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .memory_errors import DeviceOutOfMemoryError, Refusal, is_out_of_memory
from .onnx_runtime import GpuDeviceLost, _is_device_lost

logger = logging.getLogger(__name__)

# A continuous-minus-awake drift above this threshold means the OS slept during
# the measured span rather than merely running a slow chunk while awake.
SLEEP_GAP_THRESHOLD_SECONDS = 3.0

_GPU_ERROR_FRAGMENTS = (
    # macOS Metal / MLX / MPS / Core ML
    "kiogpucommandbuffer",
    "impacting interactivity",
    "command buffer",
    "[metal]",
    "metal error",
    "metal:",
    "mtldevice",
    "mtlcompute",
    "iogpu",
    "mps backend",
    "mps error",
    "mpsgraph",
    "coreml",
    "mlmodel",
    # Windows DirectML / DXGI / D3D12
    "directml",
    "dmlexecutionprovider",
    "d3d12",
    "dxgi",
    # NVIDIA CUDA (Windows & Linux)
    "cuda error",
    "cudaerror",
    "cudnn",
    "cublas",
    "curand",
    "cusolver",
    "cufft",
    "nvrtc",
    "cuda runtime",
    "cuda driver",
    "accelerator error",
    # AMD ROCm / HIP / HSA (Linux)
    "hip error",
    "hiperror",
    "hsa_status",
    "rocm",
    "miopen",
    "rocblas",
    "hipblas",
    "amdgpu",
    # Intel XPU / SYCL / Level Zero / OpenVINO
    "ur_result_error",
    "ze_result_error",
    "device_lost",
    "device lost",
    "sycl",
    "level zero",
    "level_zero",
    "xpu error",
    "xpu:",
    "cl_out_of_resources",
    "cl_invalid_",
    "openvino",
    "oneapi",
    # Generic GPU/device invalidation
    "gpu error",
    "gpu reset",
    "gpu hung",
    "gpu fault",
    "gpu timeout",
    "device unavailable",
    "context lost",
    "context is destroyed",
)


class SleepRecoveryError(RuntimeError):
    """Raised when a sleep-caused GPU failure could not recover on its single retry."""

    def __init__(self, message: str, *, partial_output_path: str | None = None) -> None:
        super().__init__(message)
        self.partial_output_path = partial_output_path


def sleep_failure_message(
    *, saved_path: str | os.PathLike | None, platform_name: str | None = None
) -> str:
    """Plain user-facing message (no error codes) when sleep retry fails. The app shows no
    file for a failed job, so a saved part is named here (it sits beside the output)."""
    subject = "The Mac" if (platform_name or sys.platform) == "darwin" else "The computer"
    base = (
        f"{subject} went to sleep while this video was processing "
        "(for example, the lid was closed)."
    )
    if saved_path:
        return f"{base} The finished part is saved in the output folder as {Path(saved_path).name}."
    return base


def sleep_continued_message(*, platform_name: str | None = None) -> str:
    """Single-line log message emitted when sleep recovery succeeds."""
    subject = "The Mac" if (platform_name or sys.platform) == "darwin" else "The computer"
    return f"{subject} went to sleep during processing; rebuilt the GPU state and continued."


def _win32_clock_pair(
    kernel32: Any | None = None,
) -> tuple[Callable[[], float], Callable[[], float]]:
    if kernel32 is None:
        if sys.platform != "win32":
            return time.monotonic, time.monotonic
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    query_unbiased = getattr(kernel32, "QueryUnbiasedInterruptTime", None)
    if query_unbiased is None:
        return time.monotonic, time.monotonic

    query_interrupt = getattr(kernel32, "QueryInterruptTime", None)
    get_tick_count64 = getattr(kernel32, "GetTickCount64", None)

    if isinstance(kernel32, ctypes.CDLL):
        query_unbiased.argtypes = (ctypes.POINTER(ctypes.c_uint64),)
        query_unbiased.restype = ctypes.c_int
        if query_interrupt is not None:
            query_interrupt.argtypes = (ctypes.POINTER(ctypes.c_uint64),)
            query_interrupt.restype = None
        elif get_tick_count64 is not None:
            get_tick_count64.argtypes = ()
            get_tick_count64.restype = ctypes.c_uint64

    if query_interrupt is not None:

        def read_continuous() -> float:
            value = ctypes.c_uint64(0)
            query_interrupt(ctypes.byref(value))
            return float(value.value) * 1e-7

    elif get_tick_count64 is not None:

        def read_continuous() -> float:
            return float(get_tick_count64()) / 1000.0

    else:
        return time.monotonic, time.monotonic

    def read_awake() -> float:
        value = ctypes.c_uint64(0)
        ok = query_unbiased(ctypes.byref(value))
        if not ok:
            raise OSError("QueryUnbiasedInterruptTime failed")
        return float(value.value) * 1e-7

    return read_continuous, read_awake


def make_os_clock_pair(
    platform_name: str | None = None,
    *,
    clock_gettime: Callable[[int], float] | None = None,
    clock_ids: Mapping[str, int] | None = None,
    kernel32: Any | None = None,
) -> tuple[Callable[[], float], Callable[[], float]]:
    """Return ``(continuous_clock, awake_clock)`` in seconds for the given OS."""
    target = platform_name or sys.platform
    getter = clock_gettime or getattr(time, "clock_gettime", None)

    def lookup_clock(name: str) -> int | None:
        if clock_ids is not None:
            return clock_ids.get(name)
        return getattr(time, name, None)

    if target == "darwin":
        cont_id = lookup_clock("CLOCK_MONOTONIC_RAW")
        if cont_id is None:
            cont_id = lookup_clock("CLOCK_MONOTONIC")
        awake_id = lookup_clock("CLOCK_UPTIME_RAW")
        if getter is not None and cont_id is not None and awake_id is not None:
            return (lambda cid=cont_id: float(getter(cid))), (
                lambda cid=awake_id: float(getter(cid))
            )
        return time.monotonic, time.monotonic

    if target.startswith("linux"):
        cont_id = lookup_clock("CLOCK_BOOTTIME")
        awake_id = lookup_clock("CLOCK_MONOTONIC")
        if getter is not None and cont_id is not None and awake_id is not None:
            return (lambda cid=cont_id: float(getter(cid))), (
                lambda cid=awake_id: float(getter(cid))
            )
        return time.monotonic, time.monotonic

    if target == "win32":
        return _win32_clock_pair(kernel32=kernel32)

    return time.monotonic, time.monotonic


@dataclass(frozen=True)
class SleepSpan:
    """Snapshot taken before a chunk/frame to test whether the OS slept before it ended."""

    start_continuous: float
    start_awake: float
    detector: SleepDetector

    def gap_seconds(self) -> float:
        end_continuous, end_awake = self.detector.sample()
        return max(0.0, (end_continuous - self.start_continuous) - (end_awake - self.start_awake))

    def slept(self, threshold_seconds: float | None = None) -> bool:
        limit = (
            self.detector.threshold_seconds
            if threshold_seconds is None
            else float(threshold_seconds)
        )
        return self.gap_seconds() >= limit


class SleepDetector:
    """Measure continuous vs awake time around a chunk to detect OS sleep."""

    def __init__(
        self,
        *,
        continuous_clock: Callable[[], float] | None = None,
        awake_clock: Callable[[], float] | None = None,
        threshold_seconds: float = SLEEP_GAP_THRESHOLD_SECONDS,
        platform_name: str | None = None,
    ) -> None:
        self.platform_name = platform_name or sys.platform
        self.threshold_seconds = float(threshold_seconds)
        if continuous_clock is None or awake_clock is None:
            default_cont, default_awake = make_os_clock_pair(self.platform_name)
            self._continuous = continuous_clock or default_cont
            self._awake = awake_clock or default_awake
        else:
            self._continuous = continuous_clock
            self._awake = awake_clock

    def sample(self) -> tuple[float, float]:
        try:
            return float(self._continuous()), float(self._awake())
        except OSError:
            now = time.monotonic()
            return now, now

    def start(self) -> SleepSpan:
        continuous, awake = self.sample()
        return SleepSpan(start_continuous=continuous, start_awake=awake, detector=self)


_DEFAULT_DETECTOR = SleepDetector()


def get_sleep_detector() -> SleepDetector:
    """Return the process-wide sleep detector (monkeypatchable in tests)."""
    return _DEFAULT_DETECTOR


def is_cpu_device(device_str: str, resolved_device: object | None = None) -> bool:
    """True when the job runs on CPU (which continues transparently across sleep)."""
    raw = str(device_str or "").strip().lower()
    prefix = raw.split(":", 1)[0]
    if prefix == "cpu":
        return True
    if prefix in {"directml", "openvino", "qnn", "mps", "cuda", "rocm", "xpu"}:
        return False
    if resolved_device is not None:
        resolved = str(resolved_device).strip().lower().split(":", 1)[0]
        if resolved == "cpu":
            return True
    return prefix == ""


def _iter_chain(error: BaseException):
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        yield current
        seen.add(id(current))
        current = current.__cause__ or current.__context__


def is_sleep_gpu_error(
    error: BaseException,
    device_str: str,
    *,
    resolved_device: object | None = None,
) -> bool:
    """Whether ``error`` is a GPU/device error eligible for a single sleep retry.

    Excludes CPU runs, cancellations, validation/IO errors, and out-of-memory
    failures (which have their own memory-pressure handling and must not retry).
    """
    if is_cpu_device(device_str, resolved_device=resolved_device):
        return False
    if isinstance(
        error,
        (
            InterruptedError,
            KeyboardInterrupt,
            SystemExit,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            AssertionError,
            IndexError,
            OSError,
            MemoryError,
            DeviceOutOfMemoryError,
            Refusal,
            SleepRecoveryError,
        ),
    ):
        return False
    from .video_engines import TemporalEngineUnavailable

    if isinstance(error, TemporalEngineUnavailable):
        return False
    for link in _iter_chain(error):
        if is_out_of_memory(link):
            return False
    for link in _iter_chain(error):
        if isinstance(link, GpuDeviceLost) or _is_device_lost(link):
            return True
        text = str(link).lower()
        if any(fragment in text for fragment in _GPU_ERROR_FRAGMENTS):
            return True
    return False


def reset_gpu_after_sleep(
    device_str: str,
    *,
    backend: str | None = None,
    model_kind: str = "",
) -> None:
    """Best-effort teardown of invalidated GPU caches and streams after OS wake."""
    gc.collect()
    kind = (backend or str(device_str or "").split(":", 1)[0]).lower()

    if kind == "mps":
        from .edition import is_legacy_apple_silicon_macos

        if is_legacy_apple_silicon_macos():
            return
    if kind == "mps" and (model_kind == "flashvsr" or "mlx.core" in sys.modules):
        try:
            import mlx.core as mx

            mx.clear_cache()
            if hasattr(mx, "new_stream") and hasattr(mx, "set_default_stream"):
                mx.set_default_stream(mx.new_stream(mx.gpu))
        except Exception:  # noqa: BLE001
            logger.debug("Could not reset MLX stream/cache after sleep", exc_info=True)

    try:
        import torch

        from .hardware import mps_usable

        if kind == "mps" and mps_usable():
            torch.mps.empty_cache()
        elif kind in {"cuda", "rocm"} and torch.cuda.is_available():
            torch.cuda.empty_cache()
        elif kind == "xpu" and hasattr(torch, "xpu") and torch.xpu.is_available():
            torch.xpu.empty_cache()
    except Exception:  # noqa: BLE001
        logger.debug("Could not clear PyTorch %s cache after sleep", kind, exc_info=True)


__all__ = [
    "SLEEP_GAP_THRESHOLD_SECONDS",
    "SleepDetector",
    "SleepRecoveryError",
    "SleepSpan",
    "get_sleep_detector",
    "is_cpu_device",
    "is_sleep_gpu_error",
    "make_os_clock_pair",
    "reset_gpu_after_sleep",
    "sleep_continued_message",
    "sleep_failure_message",
]
