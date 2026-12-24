"""The Windows AMD ROCm edition: which GPUs its HIP runtime serves, and DirectML otherwise.

The edition (windows-x86_64-rocm) ships AMD's ROCm 10.2.0 PyTorch build for Windows with
device kernels for the targets in ``WINDOWS_ROCM_ARCHES`` (requirements/backend-rocm-windows.in
installs exactly those), plus the DirectML edition's ONNX Runtime. HIP enumerates every AMD
GPU the driver knows, kernels or not, and a job on a card without them fails inside HIP. So a
card outside that list is left to DirectML on the same GPU, which also takes over when HIP
cannot start at all. A HIP error that poisons the engine's GPU context is recorded as a crash
of that device (``record_hip_crash``); Automatic then uses DirectML from the next start on.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from .rocm_env import normalize_rocm_arch

logger = logging.getLogger(__name__)

# The device packages the edition installs (amd-torch-device-*, rocm-sdk-device-*): AMD's
# ROCm 10.2.0 compatibility matrix lists these Radeon targets for Windows 11.
WINDOWS_ROCM_ARCHES: tuple[str, ...] = (
    "gfx1030",
    "gfx1100",
    "gfx1101",
    "gfx1102",
    "gfx1200",
    "gfx1201",
)
_AMD_VENDOR_ID = 0x1002
# The libraries torch/_rocm_init.py preloads through rocm_sdk (ROCm 10.2 Torch for Windows).
_TORCH_PRELOADS = (
    "amd_comgr",
    "amdhip64",
    "hiprtc",
    "hipblas",
    "hipfft",
    "hiprand",
    "hipsparse",
    "hipsolver",
    "hipblaslt",
    "miopen",
    "hipdnn",
    "rocm-openblas",
)
# HIP's errors for a kernel the card has no code object for.
_MISSING_KERNEL_FRAGMENTS = (
    "invalid device function",
    "no kernel image is available",
    "hiperrorinvalidimage",
    "hiperrornobinaryforgpu",
)


def is_windows_rocm(torch_module: Any = None, platform: str | None = None) -> bool:
    """Whether this engine is the Windows ROCm edition (a HIP Torch on Windows)."""
    if (platform or sys.platform) != "win32":
        return False
    if torch_module is None:
        import torch as torch_module
    return bool(getattr(getattr(torch_module, "version", None), "hip", None))


def arch_supported(raw_arch: str | None) -> bool:
    """Whether the edition ships kernels for a HIP ``gcnArchName`` (``gfx1100``, ...)."""
    return normalize_rocm_arch(raw_arch) in WINDOWS_ROCM_ARCHES


def amd_adapter_name() -> str | None:
    """The first AMD graphics adapter Windows lists, without starting a Direct3D device."""
    try:
        from .windows_adapters import directml_adapters

        for adapter in directml_adapters(probe=False):
            if adapter.get("vendor_id") == _AMD_VENDOR_ID and adapter.get("name"):
                return str(adapter["name"])
    except (OSError, RuntimeError):
        logger.debug("Could not list the graphics adapters", exc_info=True)
    return None


@lru_cache(maxsize=1)
def amd_driver_version() -> str | None:
    """The user-mode driver version of the first AMD adapter, so that a driver update clears
    a recorded HIP crash (gpu_guard compares it with the record's)."""
    try:
        from .windows_adapters import directml_adapters

        for adapter in directml_adapters(probe=False):
            if adapter.get("vendor_id") == _AMD_VENDOR_ID and adapter.get("driver_version"):
                return f"amd:{adapter['driver_version']}"
    except (OSError, RuntimeError):
        logger.debug("Could not read the AMD driver version", exc_info=True)
    return None


def fallback_notice(devices: list[dict], skipped: list[dict], hip_started: bool) -> dict | None:
    """What the app says when ROCm cannot serve the AMD GPU, and what runs instead.

    ``skipped`` holds the HIP devices left out for their architecture. Without them, a HIP
    runtime that did not start on a machine with an AMD adapter is the other reason. The
    notice names the route that takes over: DirectML when the engine found it, else the CPU.
    """
    if skipped:
        notice = {"name": skipped[0]["name"], "reason": "arch", "arch": skipped[0]["arch"]}
    elif not hip_started:
        name = amd_adapter_name()
        if name is None:
            return None
        notice = {"name": name, "reason": "init"}
    else:
        return None
    if any(device["type"] in {"cuda", "rocm"} for device in devices):
        # Another AMD GPU runs ROCm; the skipped one stays reachable through DirectML.
        notice["uses"] = "rocm"
    elif any(device["type"] == "directml" for device in devices):
        notice["uses"] = "directml"
    else:
        notice["uses"] = "cpu"
    return notice


def hip_failure(error: BaseException, sticky: Callable[[BaseException], bool]) -> bool:
    """Whether a job failed in HIP itself on Windows: an error that poisons the GPU context
    (``sticky``, the engine's list) or a kernel missing for the card, anywhere in the chain."""
    if sys.platform != "win32":
        return False
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        message = str(current).lower()
        if sticky(current) or any(fragment in message for fragment in _MISSING_KERNEL_FRAGMENTS):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def record_hip_crash(device_id: str, error: BaseException) -> str | None:
    """Record a HIP context error of ``device_id`` as a crash of that device.

    Automatic skips a device with a crash record (hardware.select_automatic_device), so the
    next engine runs on DirectML; an update of LocalSR or of the driver clears the record, and
    so does Try again. Returns the record key, or None when nothing was recorded.
    """
    if not device_id.startswith("cuda:") or not is_windows_rocm():
        return None
    from . import gpu_guard
    from .hardware import device_driver_fingerprint

    device = {"id": device_id, "type": "rocm"}
    name = None
    try:
        import torch

        name = torch.cuda.get_device_name(int(device_id.split(":", 1)[1]))
    except Exception:  # noqa: BLE001 - a poisoned context may refuse even this call
        logger.debug("Could not read the name of %s", device_id, exc_info=True)
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    key = notes.record_device_crash(
        device_id,
        "engine",
        device_name=f"{name} (ROCm)" if name else None,
        driver=device_driver_fingerprint(device) or "",
    )
    logger.warning("Recorded a HIP crash of %s: %s", device_id, error)
    return key


def runtime_check(torch_module: Any = None, onnxruntime_module: Any = None) -> list[str]:
    """Problems with the packaged runtimes of the edition; an empty list when both load.

    HIP Torch must load its ROCm libraries (rocm_sdk resolves every one torch preloads) and
    carry kernel packs for each target in ``WINDOWS_ROCM_ARCHES``; ONNX Runtime must offer
    DirectML, the fallback. A machine without an AMD GPU passes: nothing here runs a kernel.
    """
    problems: list[str] = []
    if torch_module is None:
        import torch as torch_module
    hip = getattr(torch_module.version, "hip", None)
    if not hip:
        problems.append(f"Torch {torch_module.__version__} is not a ROCm build")
    try:
        import rocm_sdk

        libraries = rocm_sdk.find_libraries(*_TORCH_PRELOADS)
        missing = [str(path) for path in libraries if not Path(path).is_file()]
        if missing:
            problems.append("ROCm libraries are missing: " + ", ".join(missing))
    except (ImportError, OSError, RuntimeError) as error:
        problems.append(f"The ROCm libraries cannot be found: {error}")
    torch_root = Path(torch_module.__file__).parent
    for arch in WINDOWS_ROCM_ARCHES:
        if not (torch_root / ".kpack" / f"torch_{arch}.kpack").is_file():
            problems.append(f"No Torch kernels for {arch}")
    if onnxruntime_module is None:
        try:
            import onnxruntime as onnxruntime_module
        except ImportError as error:
            problems.append(f"ONNX Runtime does not load: {error}")
    if onnxruntime_module is not None:
        providers = onnxruntime_module.get_available_providers()
        if "DmlExecutionProvider" not in providers:
            problems.append("ONNX Runtime has no DirectML provider: " + ", ".join(providers))
    return problems


def check_main() -> int:
    """``localsr-worker --check-windows-rocm``: the Windows CI check of the frozen engine."""
    import torch

    problems = runtime_check(torch)
    # A CPU parallel loop runs through the engine's OpenMP runtime (LLVM's libomp, which the
    # build puts in place of Microsoft's), so a broken swap shows here and not in a user's job.
    values = torch.arange(1 << 20, dtype=torch.float32).sin()
    threads = torch.get_num_threads()
    parallel = float(values.sum())
    torch.set_num_threads(1)
    single = float(values.sum())
    torch.set_num_threads(threads)
    if abs(parallel - single) > 1e-3 * max(1.0, abs(single)):
        problems.append(f"CPU threads disagree: {parallel} with {threads} threads, {single} with 1")
    print(f"Torch {torch.__version__}, HIP {getattr(torch.version, 'hip', None)}")
    print(f"OpenMP: {threads} threads, {torch.__config__.parallel_info().splitlines()[0]}")
    print("ROCm kernels for:", ", ".join(WINDOWS_ROCM_ARCHES))
    for problem in problems:
        print("Problem:", problem)
    return 1 if problems else 0
