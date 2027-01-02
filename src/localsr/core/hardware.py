import ctypes
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

import torch

from . import gpu_fallback, rocm_env
from .coreml_runtime import coreml_available
from .cuda_policy import fp16_is_fast
from .edition import (
    LEGACY_APPLE_SILICON_MACOS_REASON,
    is_intel_mac_edition,
    is_legacy_apple_silicon_macos,
)

logger = logging.getLogger(__name__)


def cpu_supports_avx2() -> bool:
    """Whether the CPU supports AVX2 (required by PyTorch FBGEMM channels_last on x86)."""
    if platform.machine().lower() not in {"x86_64", "amd64", "i386", "i686"}:
        return False
    get_cap = getattr(getattr(torch.backends, "cpu", None), "get_cpu_capability", None)
    if callable(get_cap):
        try:
            cap = str(get_cap()).upper()
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
            cap = ""
        if "AVX2" in cap or "AVX512" in cap:
            return True
        if cap in {"DEFAULT", "AVX", "SSE4_2", "NONE"}:
            return False
    if sys.platform.startswith("linux"):
        try:
            cpuinfo = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").lower()
            for line in cpuinfo.splitlines():
                if line.startswith("flags"):
                    return "avx2" in line.split()
        except OSError:
            return False
    if sys.platform == "darwin":
        for sysctl_key in ("machdep.cpu.leaf7_features", "machdep.cpu.features"):
            try:
                out = subprocess.check_output(
                    ["/usr/sbin/sysctl", "-n", sysctl_key],
                    stdin=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=2,
                )
                if "AVX2" in out.upper().split():
                    return True
            except (OSError, subprocess.SubprocessError):
                continue
    return False


def cpu_memory_format() -> torch.memory_format:
    """NCHW on every CPU: it matches InferenceEngine's production tensor layout, and pre-AVX2
    x86 CPUs lack FBGEMM support and crash in channels_last (PULSE)."""
    return torch.contiguous_format


# OpenVINO's name for a GPU ends in "(iGPU)" or "(dGPU)"; the DirectML adapter name of the
# same GPU does not.
_OPENVINO_KIND = re.compile(r"\s*\((?:iGPU|dGPU)\)\s*$")
_ROUTE_SUFFIX = re.compile(
    r"\s*\((?:DirectML|OpenVINO|QNN|NPU|Intel XPU(?:,\s*(?:integrated|discrete))?)\)\s*$"
)
_TRADEMARKS = re.compile(r"\((?:R|TM|C)\)|[®™©]")


def display_name(name: str) -> str:
    """An adapter name as people know it, without trademark marks or OpenVINO's (iGPU) tag.

    The engine's messages use it, so they name a GPU as the Hardware menu does
    (cleanDeviceName in desktop/src/lib/hardwareRoutes.ts)."""
    return " ".join(_TRADEMARKS.sub("", _OPENVINO_KIND.sub("", name)).split())


def clean_device_name(name: str) -> str:
    """Adapter or NPU name without route suffixes, OpenVINO kind tags, or trademark marks."""
    return " ".join(
        _TRADEMARKS.sub("", _OPENVINO_KIND.sub("", _ROUTE_SUFFIX.sub("", name))).split()
    )


class _VmStatistics64(ctypes.Structure):
    """``vm_statistics64`` from <mach/vm_statistics.h>, what vm_stat prints."""

    _fields_ = [
        ("free_count", ctypes.c_uint32),
        ("active_count", ctypes.c_uint32),
        ("inactive_count", ctypes.c_uint32),
        ("wire_count", ctypes.c_uint32),
        ("zero_fill_count", ctypes.c_uint64),
        ("reactivations", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64),
        ("pageouts", ctypes.c_uint64),
        ("faults", ctypes.c_uint64),
        ("cow_faults", ctypes.c_uint64),
        ("lookups", ctypes.c_uint64),
        ("hits", ctypes.c_uint64),
        ("purges", ctypes.c_uint64),
        ("purgeable_count", ctypes.c_uint32),
        ("speculative_count", ctypes.c_uint32),
        ("decompressions", ctypes.c_uint64),
        ("compressions", ctypes.c_uint64),
        ("swapins", ctypes.c_uint64),
        ("swapouts", ctypes.c_uint64),
        ("compressor_page_count", ctypes.c_uint32),
        ("throttled_count", ctypes.c_uint32),
        ("external_page_count", ctypes.c_uint32),
        ("internal_page_count", ctypes.c_uint32),
        ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
    ]


class _SwapUsage(ctypes.Structure):
    """``struct xsw_usage`` from <sys/sysctl.h>, what ``sysctl vm.swapusage`` prints."""

    _fields_ = [
        ("total", ctypes.c_uint64),
        ("available", ctypes.c_uint64),
        ("used", ctypes.c_uint64),
        ("page_size", ctypes.c_uint32),
        ("encrypted", ctypes.c_int),
    ]


_HOST_VM_INFO64 = 4
_MACOS_KERNEL: dict[str, Any] = {}


def _macos_kernel() -> Any:
    """libSystem with the host port, looked up once: each mach_host_self() call adds a
    reference to the port, so it is not asked for every reading."""
    if "library" not in _MACOS_KERNEL:
        library = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        library.mach_host_self.restype = ctypes.c_uint32
        library.host_statistics64.argtypes = [
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        library.host_page_size.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_size_t)]
        library.sysctlbyname.argtypes = [
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        _MACOS_KERNEL["host"] = library.mach_host_self()
        _MACOS_KERNEL["library"] = library
    return _MACOS_KERNEL["library"]


def _macos_vm_counters() -> tuple[_VmStatistics64, int] | None:
    """The kernel's page counters and page size, as vm_stat reads them; None if unreadable."""
    try:
        library = _macos_kernel()
        host = _MACOS_KERNEL["host"]
        counters = _VmStatistics64()
        count = ctypes.c_uint32(ctypes.sizeof(counters) // 4)
        if library.host_statistics64(host, _HOST_VM_INFO64, ctypes.byref(counters), count):
            return None
        page_size = ctypes.c_size_t()
        if library.host_page_size(host, ctypes.byref(page_size)) or not page_size.value:
            return None
        return counters, int(page_size.value)
    except (OSError, AttributeError, ValueError):
        return None


def _macos_sysctl(name: str, value: ctypes.Structure | ctypes.c_int | ctypes.c_uint64) -> bool:
    try:
        size = ctypes.c_size_t(ctypes.sizeof(value))
        failed = _macos_kernel().sysctlbyname(
            name.encode(), ctypes.byref(value), ctypes.byref(size), None, 0
        )
        return not failed and size.value == ctypes.sizeof(value)
    except (OSError, AttributeError, ValueError):
        return False


def _macos_reclaimable(counters: _VmStatistics64, page_size: int) -> int:
    """vm_stat's free + inactive + speculative + purgeable pages: its "free" leaves the
    speculative pages out, so free + speculative is the kernel's free count."""
    pages = counters.free_count + counters.inactive_count + counters.purgeable_count
    return int(pages) * page_size


# What a large job (Recover, SeedVR2, Edit) may count on taking from a Mac's unified memory.
# The reclaimable pages above leave out the memory macOS frees on demand by compressing other
# apps' memory and swapping compressed pages ("Compressed" and "Swap Used" in Activity
# Monitor): on the 16 GB M1 Pro with a browser and mail open they read 4.6-5.4 GiB, which
# refused Recover's smallest pass, and Metal's recommendedMaxWorkingSetSize (11.8 GiB) does
# not see other apps at all. Lane 441's 0.5 MP passes needed ~0.75 GiB beyond the reclaimable
# pages and swap grew 0.57-0.83 GiB; lane 447's 4 MP run grew it 1.8 GiB on a busier Mac.
# So the extra counts up to half of the apps' anonymous memory (compression stores ~2.2 pages
# per page here) and no more than the room left below the swap ceiling (3/8 of physical RAM:
# 3 GiB on 8 GB, 6 GiB on 16 GB matching mac-mem-guard's danger line, 12 GiB on 32 GB, and
# 24 GiB on 64 GB+), with swap still fitting on the startup disk above MACOS_DISK_RESERVE,
# and nothing while the kernel's memory pressure is above normal. This is a start condition:
# Recover also stops between passes past the ceiling (seedvr2_photo).
MACOS_SWAP_CEILING = 6 * 1024**3
MACOS_SWAP_CEILING_MIN = 2 * 1024**3
MACOS_SWAP_CEILING_MAX = 24 * 1024**3
MACOS_DISK_RESERVE = 10 * 1024**3
_MACOS_PRESSURE_NORMAL = 1  # kern.memorystatus_vm_pressure_level: 1 normal, 2 warn, 4 critical


def macos_swap_ceiling(total_ram: int | None = None) -> int:
    """Swap ceiling (bytes) scaled with physical RAM (3/8 of RAM, 6 GiB on 16 GB Macs)."""
    if total_ram is None or total_ram <= 0:
        return MACOS_SWAP_CEILING
    scaled = (int(total_ram) * 3) // 8
    return min(MACOS_SWAP_CEILING_MAX, max(MACOS_SWAP_CEILING_MIN, scaled))


def _macos_total_ram() -> int | None:
    if sys.platform != "darwin":
        return None
    memsize = ctypes.c_uint64()
    if _macos_sysctl("hw.memsize", memsize) and memsize.value > 0:
        return int(memsize.value)
    sysconf = getattr(os, "sysconf", None)
    if sysconf is not None:
        try:
            total = int(sysconf("SC_PAGE_SIZE")) * int(sysconf("SC_PHYS_PAGES"))
            if total > 0:
                return total
        except (OSError, ValueError):
            pass
    return None


def macos_vm_pressure_level() -> int | None:
    """Kernel VM pressure level (1 normal, 2 warn, 4 critical); None off macOS or unreadable."""
    if sys.platform != "darwin":
        return None
    level = ctypes.c_int()
    return int(level.value) if _macos_sysctl("kern.memorystatus_vm_pressure_level", level) else None


def macos_obtainable(
    *,
    reclaimable: int,
    app_bytes: int,
    swap_used: int,
    pressure_level: int,
    disk_free: int,
    total_ram: int | None = None,
) -> int:
    """Reclaimable pages plus what compression and swap can free below the swap ceiling."""
    if pressure_level != _MACOS_PRESSURE_NORMAL:
        return reclaimable
    ceiling = macos_swap_ceiling(total_ram)
    room = min(ceiling - swap_used, disk_free - MACOS_DISK_RESERVE)
    return reclaimable + max(0, min(app_bytes // 2, room))


def macos_swap_used() -> int | None:
    """Swap in use now (bytes); None off macOS or if unreadable."""
    if sys.platform != "darwin":
        return None
    swap = _SwapUsage()
    return int(swap.used) if _macos_sysctl("vm.swapusage", swap) else None


def macos_obtainable_memory(total_ram: int | None = None) -> int | None:
    """``macos_obtainable`` from the kernel's counters now; None off macOS or if unreadable."""
    if sys.platform != "darwin":
        return None
    read = _macos_vm_counters()
    if read is None:
        return None
    counters, page_size = read
    reclaimable = _macos_reclaimable(counters, page_size)
    swap_used = macos_swap_used()
    level = macos_vm_pressure_level()
    if swap_used is None or level is None:
        return reclaimable
    try:
        disk_free = shutil.disk_usage("/").free
    except OSError:
        return reclaimable
    resolved_total = _macos_total_ram() if total_ram is None else int(total_ram)
    app_pages = max(0, int(counters.internal_page_count) - int(counters.purgeable_count))
    return macos_obtainable(
        reclaimable=reclaimable,
        app_bytes=app_pages * page_size,
        swap_used=swap_used,
        pressure_level=level,
        disk_free=int(disk_free),
        total_ram=resolved_total,
    )


def _system_memory() -> tuple[int, int]:
    if sys.platform == "win32" or (not hasattr(os, "sysconf") and hasattr(ctypes, "windll")):

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("memory_load", ctypes.c_ulong),
                ("total_physical", ctypes.c_ulonglong),
                ("available_physical", ctypes.c_ulonglong),
                ("total_page_file", ctypes.c_ulonglong),
                ("available_page_file", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("available_virtual", ctypes.c_ulonglong),
                ("available_extended_virtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return status.total_physical, status.available_physical

    sysconf = getattr(os, "sysconf", None)
    if sysconf is not None:
        page_size = sysconf("SC_PAGE_SIZE")
        total = page_size * sysconf("SC_PHYS_PAGES")
    else:
        page_size = 0
        total = 0

    if sys.platform == "darwin":
        read = _macos_vm_counters()
        if read is not None:
            return total, _macos_reclaimable(*read)
        try:
            output = subprocess.check_output(
                ["vm_stat"], stdin=subprocess.DEVNULL, text=True, timeout=2
            )
            page_match = re.search(r"page size of (\d+) bytes", output)
            vm_page_size = int(page_match.group(1)) if page_match else page_size
            values = {
                key.lower(): int(value)
                for key, value in re.findall(r"Pages ([\w ]+):\s+(\d+)\.", output)
            }
            reclaimable_pages = sum(
                values.get(key, 0) for key in ("free", "inactive", "speculative", "purgeable")
            )
            return total, reclaimable_pages * vm_page_size
        except (OSError, subprocess.SubprocessError, ValueError):
            return total, int(total * 0.25)

    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        values = {}
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition(":")
            if value:
                values[key] = int(value.strip().split()[0]) * 1024
        return values.get("MemTotal", total), values.get("MemAvailable", int(total * 0.25))

    if sysconf is not None:
        try:
            available = page_size * sysconf("SC_AVPHYS_PAGES")
        except (OSError, ValueError):
            available = int(total * 0.25)
    else:
        available = int(total * 0.25)
    return total, available


OPENVINO_INTEGRATED_MAX_TILE = 128


def _recommended_tiles(free_memory: int) -> list[int]:
    gib = free_memory / (1024**3)
    if gib < 2:
        return [64]
    if gib < 4:
        return [64, 128]
    if gib < 8:
        return [64, 128, 192]
    if gib < 12:
        return [64, 128, 192, 256]
    return [64, 128, 192, 256, 320, 384, 512]


def _xpu_memory(free: int, total: int, available_ram: int, *, integrated: bool) -> tuple[int, int]:
    """Derive ``(total, free)`` bytes for an Intel XPU device.

    On integrated Intel GPUs (e.g. Arrow Lake-S), Level Zero's ``mem_get_info``
    reports the shared RAM ceiling as ``total`` (~28 GiB) but only its current
    pool free space as ``free`` (~1.4 GiB), collapsing tile sizing to ``[64]``.
    Use half of available system RAM (capped by ``total`` when reported) as a
    floor, matching unified-memory / OpenVINO iGPU budgeting.
    """
    total_bytes = int(total)
    free_bytes = int(free)
    if integrated:
        shared_free = max(free_bytes, available_ram // 2)
        free_bytes = min(total_bytes, shared_free) if total_bytes > 0 else shared_free
    return total_bytes, free_bytes


def mps_usable() -> bool:
    """Whether PyTorch's Apple Metal backend is built into this binary and usable here."""
    if is_intel_mac_edition() or is_legacy_apple_silicon_macos():
        return False
    mps = getattr(torch.backends, "mps", None)
    if mps is None:
        return False
    is_built = getattr(mps, "is_built", None)
    is_available = getattr(mps, "is_available", None)
    return bool(callable(is_built) and is_built() and callable(is_available) and is_available())


def _mps_memory(total_ram: int, available_ram: int) -> tuple[int, int]:
    if not mps_usable():
        recommended = int(total_ram * 0.75)
        return recommended, max(0, min(recommended, int(available_ram * 0.85)))
    recommended_max_memory = getattr(torch.mps, "recommended_max_memory", None)
    driver_allocated_memory = getattr(torch.mps, "driver_allocated_memory", None)
    recommended = (
        int(recommended_max_memory())
        if recommended_max_memory is not None
        else int(total_ram * 0.75)
    )
    allocated = int(driver_allocated_memory()) if driver_allocated_memory is not None else 0
    free = max(0, min(recommended - allocated, int(available_ram * 0.85)))
    return recommended, free


def _pressure_level(pressure_percent: float) -> str:
    if pressure_percent >= 90:
        return "high"
    if pressure_percent >= 75:
        return "moderate"
    return "low"


def _parse_macos_pressure(output: str) -> float | None:
    match = re.search(r"System-wide memory free percentage:\s*(\d+(?:\.\d+)?)%", output)
    if not match:
        return None
    return max(0.0, min(100.0, 100.0 - float(match.group(1))))


def _parse_macos_swap(output: str) -> tuple[int, int]:
    match = re.search(
        r"total\s*=\s*([\d.]+)([KMG])\s+used\s*=\s*([\d.]+)([KMG])",
        output,
        re.IGNORECASE,
    )
    if not match:
        return 0, 0
    multipliers = {"K": 1024, "M": 1024**2, "G": 1024**3}
    total = int(float(match.group(1)) * multipliers[match.group(2).upper()])
    used = int(float(match.group(3)) * multipliers[match.group(4).upper()])
    return total, used


def _system_pressure_snapshot(total_ram: int, available_ram: int) -> dict:
    pressure_percent = (
        max(0.0, min(100.0, (1.0 - available_ram / total_ram) * 100.0)) if total_ram > 0 else 0.0
    )
    compressed_memory = 0
    swap_total = 0
    swap_used = 0

    if sys.platform == "darwin":
        # memory_pressure -Q prints the kernel's memorystatus level as "free percentage".
        free_level = ctypes.c_int()
        if _macos_sysctl("kern.memorystatus_level", free_level):
            pressure_percent = max(0.0, min(100.0, 100.0 - float(free_level.value)))
        else:
            try:
                pressure_output = subprocess.check_output(
                    ["memory_pressure", "-Q"], stdin=subprocess.DEVNULL, text=True, timeout=2
                )
                measured = _parse_macos_pressure(pressure_output)
                if measured is not None:
                    pressure_percent = measured
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
        read = _macos_vm_counters()
        if read is not None:
            counters, page_size = read
            compressed_memory = int(counters.compressor_page_count) * page_size
        else:
            try:
                vm_output = subprocess.check_output(
                    ["vm_stat"], stdin=subprocess.DEVNULL, text=True, timeout=2
                )
                page_match = re.search(r"page size of (\d+) bytes", vm_output)
                page_size = int(page_match.group(1)) if page_match else 4096
                compressed_match = re.search(r"Pages occupied by compressor:\s+(\d+)\.", vm_output)
                if compressed_match:
                    compressed_memory = int(compressed_match.group(1)) * page_size
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
        swap = _SwapUsage()
        if _macos_sysctl("vm.swapusage", swap):
            swap_total, swap_used = int(swap.total), int(swap.used)
        else:
            try:
                swap_output = subprocess.check_output(
                    ["sysctl", "vm.swapusage"], stdin=subprocess.DEVNULL, text=True, timeout=2
                )
                swap_total, swap_used = _parse_macos_swap(swap_output)
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
    elif sys.platform.startswith("linux"):
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            try:
                values = {}
                for line in meminfo.read_text(encoding="utf-8").splitlines():
                    key, _, value = line.partition(":")
                    if value:
                        values[key] = int(value.strip().split()[0]) * 1024
                compressed_memory = values.get("Zswap", 0)
                swap_total = values.get("SwapTotal", 0)
                swap_used = max(0, swap_total - values.get("SwapFree", 0))
            except (OSError, ValueError):
                pass

    return {
        "system_memory_pressure_percent": round(pressure_percent, 1),
        "system_memory_pressure_level": _pressure_level(pressure_percent),
        "system_compressed_memory": int(compressed_memory),
        "system_swap_total": int(swap_total),
        "system_swap_used": int(swap_used),
    }


def cuda_memory_info(device: Any = 0) -> tuple[int, int]:
    """Return ``(free_bytes, total_bytes)`` for a CUDA/ROCm device.

    Integrated APUs report their small BIOS UMA carve-out from ``mem_get_info``; when
    ``is_integrated`` is true, report system RAM as total and ``max(free, available // 2)``
    as free.
    """
    free, total = torch.cuda.mem_get_info(device)
    free_bytes, total_bytes = int(free), int(total)
    try:
        props = torch.cuda.get_device_properties(device)
    except Exception:  # noqa: BLE001
        return free_bytes, total_bytes
    if bool(getattr(props, "is_integrated", False)):
        total_ram, available_ram = _system_memory()
        return max(free_bytes, available_ram // 2), int(total_ram)
    return free_bytes, total_bytes


def get_memory_snapshot(device_id: str) -> dict:
    """Return live memory values for the active device without loading a model."""
    total_ram, available_ram = _system_memory()
    device_total = total_ram
    device_free = available_ram
    device_allocated = 0
    mps_tensor_allocated = 0
    mps_driver_allocated = 0
    mps_recommended_max = 0

    if device_id == "mps" and mps_usable():
        device_total, device_free = _mps_memory(total_ram, available_ram)
        current_allocated = getattr(torch.mps, "current_allocated_memory", None)
        driver_allocated = getattr(torch.mps, "driver_allocated_memory", None)
        recommended_max = getattr(torch.mps, "recommended_max_memory", None)
        mps_tensor_allocated = int(current_allocated()) if callable(current_allocated) else 0
        mps_driver_allocated = int(driver_allocated()) if callable(driver_allocated) else 0
        mps_recommended_max = int(recommended_max()) if callable(recommended_max) else device_total
        device_allocated = mps_driver_allocated
    elif device_id.startswith("cuda") and torch.cuda.is_available():
        _, _, raw_index = device_id.partition(":")
        index = int(raw_index or 0)
        free, total = cuda_memory_info(index)
        device_total, device_free = int(total), int(free)
        device_allocated = max(0, device_total - device_free)
    elif device_id.startswith("xpu") and hasattr(torch, "xpu") and torch.xpu.is_available():
        _, _, raw_index = device_id.partition(":")
        index = int(raw_index or 0)
        free, total = torch.xpu.mem_get_info(index)
        props_fn = getattr(torch.xpu, "get_device_properties", None)
        integrated = (
            bool(getattr(props_fn(index), "is_integrated_gpu", False))
            if callable(props_fn)
            else False
        )
        device_total, device_free = _xpu_memory(
            int(free), int(total), available_ram, integrated=integrated
        )
        device_allocated = max(0, device_total - device_free)

    snapshot = {
        "device_total_memory": int(device_total),
        "device_free_memory": int(device_free),
        "device_allocated_memory": int(device_allocated),
        "system_ram_total": int(total_ram),
        "system_ram_available": int(available_ram),
        "mps_tensor_allocated_memory": int(mps_tensor_allocated),
        "mps_driver_allocated_memory": int(mps_driver_allocated),
        "mps_recommended_max_memory": int(mps_recommended_max),
    }
    snapshot.update(_system_pressure_snapshot(total_ram, available_ram))
    return snapshot


def with_current_memory(report: dict) -> dict:
    """``report`` with only its memory readings taken again.

    The GPU drivers are not asked, so this is safe beside a running job."""
    total_ram, available_ram = _system_memory()
    return {
        **report,
        "system_ram_total": total_ram,
        "system_ram_available": available_ram,
        **_system_pressure_snapshot(total_ram, available_ram),
    }


def _cuda_arch_list() -> list[str] | None:
    """The architectures this torch build has code for, or None when it cannot say."""
    getter = getattr(torch.cuda, "get_arch_list", None)
    if not callable(getter):
        return None
    try:
        architectures = [str(entry) for entry in getter()]
    except Exception:  # noqa: BLE001 - an unreadable list means "unknown", not "unsupported"
        return None
    return architectures or None


def _cuda_arch_supported(capability: tuple[int, int], architectures: list[str]) -> bool:
    """Whether a card of this compute capability can run code built for ``architectures``.

    ``sm_XY`` machine code runs on a card of the same major version with at least that
    minor version; ``compute_XY`` PTX is compiled at run time for any card of at least XY."""
    for entry in architectures:
        kind, _, number = entry.partition("_")
        digits = number.rstrip("af")  # sm_90a, sm_100f: architecture-specific suffixes
        if not digits.isdigit() or len(digits) < 2:
            continue
        built = (int(digits[:-1]), int(digits[-1]))
        if kind == "sm" and built[0] == capability[0] and built <= capability:
            return True
        if kind == "compute" and built <= capability:
            return True
    return False


def _apple_chip_name() -> str | None:
    """Return the Apple Silicon chip brand string (e.g. ``Apple M1 Pro``) on macOS."""
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        ).strip()
        return out or None
    except (OSError, subprocess.SubprocessError):
        return None


# ---- the CPU's brand name (benchmark v4's CPU board, leaderboard groups)
# The leaderboard server cleans names the same way (packaging/hosting/leaderboard,
# clean_cpu_name; cases in desktop/src/lib/cpu-names.fixture.json). Change both together.
_CPU_NAME_NOISE = (
    re.compile(r"\((?:R|TM|C)\)|[®™©]", re.IGNORECASE),  # trademark marks
    re.compile(r"@\s*[\d.]+\s*[GM]Hz.*$", re.IGNORECASE),  # nominal clock
    re.compile(r"\b\d+-Core Processor\b", re.IGNORECASE),  # AMD's core count
    re.compile(r"\s(?:with|w/)\s+Radeon\b.*$", re.IGNORECASE),  # AMD's integrated GPU
    re.compile(r"\b(?:CPU|Processor)\b", re.IGNORECASE),
    re.compile(r'[<>"\\]'),
)
CPU_NAME_MAX = 80
# ARM cores by implementer and part number (as lscpu names them), for Linux on ARM, where
# /proc/cpuinfo has no model name.
_ARM_PARTS = {
    0x41: {
        0xD03: "Cortex-A53",
        0xD04: "Cortex-A35",
        0xD05: "Cortex-A55",
        0xD07: "Cortex-A57",
        0xD08: "Cortex-A72",
        0xD09: "Cortex-A73",
        0xD0A: "Cortex-A75",
        0xD0B: "Cortex-A76",
        0xD0C: "Neoverse-N1",
        0xD0D: "Cortex-A77",
        0xD40: "Neoverse-V1",
        0xD41: "Cortex-A78",
        0xD44: "Cortex-X1",
        0xD46: "Cortex-A510",
        0xD47: "Cortex-A710",
        0xD48: "Cortex-X2",
        0xD49: "Neoverse-N2",
        0xD4D: "Cortex-A715",
        0xD4E: "Cortex-X3",
        0xD4F: "Neoverse-V2",
        0xD80: "Cortex-A520",
        0xD81: "Cortex-A720",
        0xD82: "Cortex-X4",
        0xD84: "Neoverse-V3",
        0xD8E: "Neoverse-N3",
    },
    0x51: {0x001: "Oryon"},
    0xC0: {0xAC3: "Ampere-1", 0xAC4: "Ampere-1a"},
}
_ARM_VENDORS = {0x41: "ARM", 0x51: "Qualcomm", 0xC0: "Ampere"}


def clean_cpu_name(raw: str) -> str:
    """A processor brand string as people know it: "Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz"
    becomes "Intel Core i7-8700K". Empty when nothing but noise is left ("CPU")."""
    name = raw
    for pattern in _CPU_NAME_NOISE:
        name = pattern.sub(" ", name)
    words = name.split()
    out = ""
    for word in words:
        longer = f"{out} {word}" if out else word
        if len(longer) > CPU_NAME_MAX:
            break
        out = longer
    return out.strip(" -")


def linux_cpu_brand(cpuinfo: str) -> str | None:
    """The brand in /proc/cpuinfo: the model name, else the ARM cores by part number (big
    cores first), else the SoC ("Hardware")."""
    fields: dict[str, list[str]] = {}
    for line in cpuinfo.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields.setdefault(key.strip().lower(), []).append(value.strip())
    model = next(iter(fields.get("model name", [])), "")
    if model and not re.match(r"ARMv\d", model):
        return model
    cores = []
    for implementer, part in zip(
        fields.get("cpu implementer", []), fields.get("cpu part", []), strict=False
    ):
        try:
            vendor, number = int(implementer, 16), int(part, 16)
        except ValueError:
            cores = []
            break
        name = _ARM_PARTS.get(vendor, {}).get(number)
        if name is None:
            cores = []
            break
        cores.append((vendor, name))
    if cores:
        # Linux lists the little cores first.
        distinct = list(dict.fromkeys(reversed(cores)))
        vendor = _ARM_VENDORS[distinct[0][0]]
        return f"{vendor} " + " + ".join(name for _, name in distinct)
    hardware_name = next(iter(fields.get("hardware", [])), "")
    return hardware_name or model or None


def _raw_cpu_brand() -> str | None:
    if sys.platform == "darwin":
        out = subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        return out.strip() or None
    if sys.platform == "win32":
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        ) as key:
            value, _kind = winreg.QueryValueEx(key, "ProcessorNameString")
        return str(value).strip() or None
    if sys.platform.startswith("linux"):
        return linux_cpu_brand(Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace"))
    return None


@lru_cache(maxsize=1)
def cpu_brand() -> str | None:
    """The processor's cleaned brand name ("AMD Ryzen 9 7950X"), or None when unreadable."""
    try:
        raw = _raw_cpu_brand()
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return clean_cpu_name(raw) or None if raw else None


# ROCm cards the last capability report left out, with why (rocm_device_unsupported_reason).
_ROCM_SKIPPED: list[dict[str, str]] = []


def get_capability_report() -> dict:
    total_ram, available_ram = _system_memory()
    devices = []
    _ROCM_SKIPPED.clear()

    if mps_usable():
        recommended, free = _mps_memory(total_ram, available_ram)
        mps_device: dict[str, Any] = {
            "id": "mps",
            "type": "mps",
            "name": "Apple GPU (Metal)",
            "total_memory": recommended,
            "free_memory": free,
            "supports_fp16": True,
            "recommended_tile_sizes": _recommended_tiles(free),
            "is_integrated": True,
            # Supported models also run through Core ML on the Neural Engine.
            "neural_engine": coreml_available(),
        }
        chip = _apple_chip_name()
        if chip:
            mps_device["chip"] = chip
        devices.append(mps_device)

    # Windows XPU and ROCm editions report native route losses alongside Automatic's choice.
    route_losses: list[gpu_fallback.RouteLoss] = []
    # The Windows ROCm edition has kernels for a few AMD targets only (core/windows_rocm.py).
    windows_rocm = sys.platform == "win32" and bool(getattr(torch.version, "hip", None))
    if windows_rocm:
        count = 0
        try:
            if not torch.cuda.is_available():
                route_losses.append(gpu_fallback.start_failure("rocm", "HIP did not start"))
            else:
                count = torch.cuda.device_count()
                if count == 0:
                    route_losses.append(
                        gpu_fallback.start_failure("rocm", "torch.cuda found no HIP device")
                    )
        except Exception as error:
            route_losses.append(gpu_fallback.start_failure("rocm", error))
    else:
        count = torch.cuda.device_count() if torch.cuda.is_available() else 0
    if count:
        is_rocm = bool(getattr(torch.version, "hip", None))
        backend_type = "rocm" if is_rocm else "cuda"
        backend_name = "ROCm" if is_rocm else "CUDA"
        arch_list = _cuda_arch_list()
        rocblas_dir = (
            rocm_env.active_rocblas_library_dir() if is_rocm and not windows_rocm else None
        )
        cuda_arch_list = None if is_rocm else arch_list
        for index in range(count):
            properties = None
            try:
                if windows_rocm:
                    from .rocm_env import normalize_rocm_arch
                    from .windows_rocm import arch_supported

                    properties = torch.cuda.get_device_properties(index)
                    raw_arch = str(getattr(properties, "gcnArchName", "") or "")
                    if not arch_supported(raw_arch):
                        # Checked before any memory query: HIP has no kernels for this card.
                        logger.info(
                            "Skipping %s (%s): no ROCm kernels in this engine",
                            properties.name,
                            raw_arch,
                        )
                        route_losses.append(
                            gpu_fallback.RouteLoss(
                                "rocm",
                                "unsupported",
                                f"cuda:{index}",
                                str(properties.name),
                                f"no ROCm kernels for {normalize_rocm_arch(raw_arch) or raw_arch}",
                            )
                        )
                        continue
                elif is_rocm:
                    # Asked before any memory query: a card the build has no code for may fail
                    # there already, and one rocBLAS has no GEMM library for aborts the engine
                    # at the first matrix product (PA-01, PA-02).
                    properties = torch.cuda.get_device_properties(index)
                    arch = rocm_env.normalize_rocm_arch(getattr(properties, "gcnArchName", ""))
                    reason = rocm_env.rocm_device_unsupported_reason(arch, arch_list, rocblas_dir)
                    if reason is not None:
                        logger.info(
                            "Skipping %s (%s): no %s code for it in this engine",
                            properties.name,
                            arch,
                            "rocBLAS GEMM" if reason == "rocblas" else "GPU",
                        )
                        _ROCM_SKIPPED.append({"arch": arch or "", "reason": reason})
                        continue
                with torch.cuda.device(index):
                    properties = torch.cuda.get_device_properties(index)
                    free, total = cuda_memory_info(index)
                major, minor = properties.major, properties.minor
                if cuda_arch_list is not None and not _cuda_arch_supported(
                    (major, minor), cuda_arch_list
                ):
                    # This build has no code for the card (the CUDA 13 engine starts at 7.5),
                    # so a job on it would fail. Skipping it keeps `cuda:0` and the first-run
                    # and automatic choices on a card that works; the ids keep torch's indices.
                    logger.info(
                        "Skipping %s (compute capability %d.%d): not in %s",
                        properties.name,
                        major,
                        minor,
                        cuda_arch_list,
                    )
                    continue
                integrated = bool(getattr(properties, "is_integrated", False))
                raw_name = _resolve_rocm_device_name(properties) if is_rocm else properties.name
            except Exception as error:
                if not windows_rocm:
                    raise
                prop_name = (
                    str(getattr(properties, "name", "") or "").strip()
                    if properties is not None
                    else ""
                )
                known_name = prop_name or gpu_fallback.adapter_name("rocm")
                route_losses.append(
                    gpu_fallback.RouteLoss(
                        "rocm",
                        "init_failed",
                        f"cuda:{index}",
                        known_name,
                        gpu_fallback.first_line(error),
                    )
                )
                continue
            devices.append(
                {
                    "id": f"cuda:{index}",
                    "type": backend_type,
                    "name": f"{raw_name} ({backend_name})",
                    "total_memory": int(total),
                    "free_memory": int(free),
                    # ROCm reports gfx arches as 9.x/10.x/11.x/12.x, all with fast FP16.
                    "supports_fp16": (major, minor) >= (5, 3)
                    if is_rocm
                    else fp16_is_fast((major, minor)),
                    "recommended_tile_sizes": _recommended_tiles(int(free)),
                    "is_integrated": integrated,
                }
            )

    if gpu_fallback.applies() and _xpu_build():
        # Windows XPU edition: each GPU must run a probe kernel.
        devices.extend(_checked_xpu_devices(route_losses, available_ram))
    elif hasattr(torch, "xpu") and torch.xpu.is_available():
        for index in range(torch.xpu.device_count()):
            devices.append(_xpu_device(index, available_ram))

    if sys.platform == "win32":
        _detect_directml(devices, total_ram, available_ram)
        _detect_qnn(devices, total_ram, available_ram)
    if sys.platform in {"win32", "linux"}:
        _detect_openvino(devices, available_ram)

    _add_speed_mode_effects(devices)

    cpu_budget = max(512 * 1024 * 1024, int(available_ram * 0.65))
    cpu_device: dict[str, Any] = {
        "id": "cpu",
        "type": "cpu",
        "name": "CPU",
        "total_memory": total_ram,
        "free_memory": available_ram,
        "supports_fp16": False,
        "recommended_tile_sizes": _recommended_tiles(cpu_budget),
        "is_integrated": False,
        "speed_modes": {"faster": False, "finest": False},
    }
    # The app calls it "CPU"; the brand names it on the benchmark's CPU board and groups.
    brand = cpu_brand()
    if brand:
        cpu_device["chip"] = brand
    devices.append(cpu_device)

    from .media_bridge import media_capabilities

    has_npu = any(device["type"] == "npu" for device in devices)
    report = {
        "system_ram_total": total_ram,
        "system_ram_available": available_ram,
        "devices": devices,
        "media": media_capabilities(),
        "gpu_suggestion": _gpu_suggestion(devices),
        "npu_hint": _npu_hint() if sys.platform in {"win32", "linux"} else None,
        "npu_architectures": _npu_architectures() if has_npu else None,
        "device_choice": _device_choice(devices),
    }
    report.update(_system_pressure_snapshot(total_ram, available_ram))
    fallback = gpu_fallback.fallback_notice(
        route_losses, devices, device_choice=report["device_choice"]
    )
    if fallback is None and is_legacy_apple_silicon_macos():
        fallback = {
            "route": "mps",
            "route_name": "Apple GPU (Metal)",
            "reason": "legacy_macos",
            "device_name": _apple_chip_name() or "Apple GPU",
            "fallback_device_id": "cpu",
            "fallback_name": "CPU",
            "detail": LEGACY_APPLE_SILICON_MACOS_REASON,
        }
    if fallback is not None:
        report["gpu_fallback"] = fallback
    return report


def _xpu_build() -> bool:
    """Whether this engine's PyTorch is the Intel XPU build (not a CPU build's torch.xpu)."""
    return "+xpu" in str(torch.__version__) or bool(getattr(torch.version, "xpu", None))


def _xpu_device(index: int, available_ram: int = 0) -> dict[str, Any]:
    free, total = torch.xpu.mem_get_info(index)
    properties = torch.xpu.get_device_properties(index)
    integrated = bool(getattr(properties, "is_integrated_gpu", False))
    total_bytes, free_bytes = _xpu_memory(
        int(free), int(total), available_ram, integrated=integrated
    )
    kind = "integrated" if integrated else "discrete"
    return {
        "id": f"xpu:{index}",
        "type": "xpu",
        "name": f"{properties.name} (Intel XPU, {kind})",
        "total_memory": total_bytes,
        "free_memory": free_bytes,
        "supports_fp16": bool(getattr(properties, "has_fp16", False)),
        "recommended_tile_sizes": _recommended_tiles(free_bytes),
        "is_integrated": integrated,
    }


def _checked_xpu_devices(
    losses: list[gpu_fallback.RouteLoss], available_ram: int = 0
) -> list[dict]:
    """The XPU devices that run a kernel; the rest go to ``losses`` with the reason."""
    try:
        count = torch.xpu.device_count() if torch.xpu.is_available() else 0
    except Exception as error:  # noqa: BLE001 - Level Zero or SYCL failed to start
        losses.append(gpu_fallback.start_failure("xpu", error))
        return []
    if count == 0:
        losses.append(gpu_fallback.start_failure("xpu", "torch.xpu found no device"))
        return []
    usable, lost = gpu_fallback.checked_devices(
        "xpu",
        range(count),
        lambda index: _xpu_device(index, available_ram),
        lambda device_id: gpu_fallback.kernel_probe(torch, device_id),
        fingerprint=device_driver_fingerprint,
    )
    losses.extend(lost)
    return usable


def _add_speed_mode_effects(devices: list[dict]) -> None:
    """Tell each device whether Faster and Finest change anything there (Run settings ›
    Speed is fixed where neither does)."""
    from .inference import speed_mode_effects

    for device in devices:
        kind = device["type"]
        index = None
        if kind in {"cuda", "rocm"}:
            try:
                index = int(str(device["id"]).partition(":")[2])
            except ValueError:
                index = None
        try:
            device["speed_modes"] = speed_mode_effects(
                kind, index, neural_engine=bool(device.get("neural_engine"))
            )
        except Exception:  # noqa: BLE001 - the report must list the device anyway
            logger.debug("Could not tell what the speeds change on %s", device["id"], exc_info=True)


_GPU_TYPES = {"mps", "cuda", "rocm", "xpu", "directml", "openvino"}
_LINUX_VENDORS = {"0x10de": "CUDA", "0x1002": "ROCm", "0x8086": "intel-driver"}
_DRM_ROOT = Path("/sys/class/drm")
_PCI_DEVICES_ROOT = Path("/sys/bus/pci/devices")
_AMDGPU_IDS = Path("/usr/share/libdrm/amdgpu.ids")
_OS_RELEASE = Path("/etc/os-release")
_GENERIC_ROCM_NAME = "AMD Radeon Graphics"
_PCI_BDF_RE = re.compile(r"^(?:([0-9a-f]{4}):)?([0-9a-f]{2}):([0-9a-f]{2})\.([0-7])$")


def _pci_device_dir(properties: Any) -> Path | None:
    """Sysfs PCI directory for ``properties`` (handles int or BDF-string ``pci_bus_id``)."""
    raw_bus = getattr(properties, "pci_bus_id", None)
    if raw_bus is None:
        return None
    if isinstance(raw_bus, str):
        match = _PCI_BDF_RE.fullmatch(raw_bus.strip().lower())
        if match is None:
            return None
        domain, bus, dev, func = match.groups()
        candidate = _PCI_DEVICES_ROOT / f"{domain or '0000'}:{bus}:{dev}.{func}"
        return candidate if candidate.is_dir() else None
    if isinstance(raw_bus, int):
        domain = int(getattr(properties, "pci_domain_id", 0) or 0)
        dev = int(getattr(properties, "pci_device_id", 0) or 0)
        prefix = f"{domain:04x}:{raw_bus:02x}:{dev:02x}"
        primary = _PCI_DEVICES_ROOT / f"{prefix}.0"
        if primary.is_dir():
            return primary
        try:
            for match_path in sorted(_PCI_DEVICES_ROOT.glob(f"{prefix}.*")):
                if match_path.is_dir():
                    return match_path
        except OSError:
            return None
    return None


def _lookup_amdgpu_id(device_id: int, revision_id: int) -> str | None:
    """Resolve ``(device_id, revision_id)`` against libdrm's ``amdgpu.ids`` table."""
    try:
        lines = _AMDGPU_IDS.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "," not in line:
            continue
        parts = line.split(",", 2)
        if len(parts) != 3:
            continue
        try:
            entry_dev = int(parts[0].strip(), 16)
            entry_rev = int(parts[1].strip(), 16)
        except ValueError:
            continue
        if entry_dev == device_id and entry_rev == revision_id:
            name = parts[2].strip()
            if name:
                return name
    return None


def _resolve_rocm_device_name(properties: Any) -> str:
    """When ROCm torch reports the generic 'AMD Radeon Graphics' (its bundled libdrm only
    checks /opt/amdgpu), look up the card's PCI device/revision in /usr/share/libdrm/amdgpu.ids."""
    name = str(getattr(properties, "name", "") or "")
    if name.strip() != _GENERIC_ROCM_NAME or not sys.platform.startswith("linux"):
        return name
    try:
        pci_dir = _pci_device_dir(properties)
        if pci_dir is None:
            return name
        vendor_path = pci_dir / "vendor"
        if vendor_path.is_file():
            vendor = vendor_path.read_text(encoding="utf-8").strip().lower()
            if vendor != "0x1002":
                return name
        device_hex = (pci_dir / "device").read_text(encoding="utf-8").strip()
        revision_hex = (pci_dir / "revision").read_text(encoding="utf-8").strip()
        resolved = _lookup_amdgpu_id(int(device_hex, 16), int(revision_hex, 16))
        return resolved or name
    except (OSError, ValueError):
        return name


def _linux_distro() -> str | None:
    """Identify the Linux distribution family from ``/etc/os-release``."""
    try:
        lines = _OS_RELEASE.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    fields: dict[str, str] = {}
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        fields[key.strip()] = value.strip().strip('"').strip("'").lower()
    distro_id = fields.get("ID", "")
    id_like = set(fields.get("ID_LIKE", "").split())
    if distro_id == "fedora" or "fedora" in id_like:
        return "fedora"
    return distro_id or None


# ROCm reaches an AMD GPU through this device; a user outside the render group cannot open it.
_KFD = Path("/dev/kfd")


def _edition_gpu_download() -> str | None:
    """The GPU download this engine is itself: "ROCm" or "CUDA", or None for a CPU one."""
    version = getattr(torch, "version", None)
    if getattr(version, "hip", None):
        return "ROCm"
    if getattr(version, "cuda", None):
        return "CUDA"
    return None


def _not_this_edition(suggestion: dict) -> dict:
    """R1-01: the download a GPU needs may be the one running. It then names what keeps the
    GPU away (``unusable``) instead of offering itself: no access to /dev/kfd, or the driver."""
    if suggestion["download"] != _edition_gpu_download():
        return suggestion
    reachable = _KFD.exists() and os.access(_KFD, os.R_OK | os.W_OK)
    kfd = suggestion["download"] == "ROCm" and not reachable
    return {**suggestion, "unusable": "kfd" if kfd else "driver"}


_KFD_SYSFS_ROOT = Path("/sys/class/kfd")


def _unsupported_rocm_arch() -> str | None:
    """The architecture of an AMD GPU no LocalSR ROCm engine runs on, or None.

    This ROCm engine names the cards it left out (``_ROCM_SKIPPED``). Any other edition reads
    the KFD topology (no torch needed) and answers only when every AMD GPU there is outside
    ``rocm_env.ROCM_ENGINE_ARCHES``; an unreadable topology means unknown."""
    if _edition_gpu_download() == "ROCm":
        return next((card["arch"] for card in _ROCM_SKIPPED if card["arch"]), None)
    arches = rocm_env.kfd_visible_rocm_arches(kfd_root=_KFD_SYSFS_ROOT)
    if not arches or any(rocm_env.rocm_engine_supports_arch(arch) for arch in arches):
        return None
    return arches[0]


def _gpu_suggestion(devices: list[dict]) -> dict | None:
    """A GPU this edition cannot use, and the download (or driver) that would use it."""
    if any(
        device["type"] in _GPU_TYPES or str(device.get("id", "")).startswith("qnn:")
        for device in devices
    ):
        return None
    try:
        if sys.platform == "win32":
            from .windows_adapters import directml_adapters

            for adapter in directml_adapters(probe=False):
                vendor_id = adapter.get("vendor_id")
                if vendor_id not in {0x10DE, 0x1002, 0x8086}:
                    continue
                download = "CUDA" if vendor_id == 0x10DE else "DirectML"
                return _not_this_edition({"name": adapter["name"], "download": download})
        elif sys.platform == "linux":
            found: dict[str, Path] = {}
            for vendor_file in sorted(_DRM_ROOT.glob("card[0-9]*/device/vendor")):
                download = _LINUX_VENDORS.get(
                    vendor_file.read_text(encoding="utf-8").strip().lower()
                )
                if download is not None:
                    found.setdefault(download, vendor_file.parent)
            for download in ("CUDA", "ROCm"):
                if download in found:
                    suggestion = {"name": _linux_gpu_name(found[download]), "download": download}
                    arch = _unsupported_rocm_arch() if download == "ROCm" else None
                    if arch is not None:
                        # PA-02: ROCm has no code for the card, so no ROCm download helps.
                        return {**suggestion, "unusable": "arch", "arch": arch}
                    return _not_this_edition(suggestion)
            # Intel's compute driver helps only an edition that ships OpenVINO, and only
            # when it is missing.
            if "intel-driver" in found:
                from .openvino_devices import intel_gpu_runtime_installed, plugin_registered

                if plugin_registered() and not intel_gpu_runtime_installed():
                    return {
                        "name": _linux_gpu_name(found["intel-driver"]),
                        "download": "intel-driver",
                    }
    except Exception:  # noqa: BLE001 - a hint must never break the capability report
        logger.debug("GPU suggestion failed", exc_info=True)
    return None


def _linux_gpu_name(device: Path) -> str:
    vendor = device.joinpath("vendor").read_text(encoding="utf-8").strip().lower()
    return {"0x10de": "an NVIDIA GPU", "0x1002": "an AMD GPU", "0x8086": "Intel graphics"}[vendor]


def _npu_hint() -> dict | None:
    """An Intel NPU this machine has but cannot use yet, and what it is missing."""
    try:
        from .openvino_devices import npu_compiler_present, npu_devices

        for device in npu_devices():
            if not npu_compiler_present(device):
                hint: dict[str, Any] = {"name": device["name"], "missing": "compiler"}
                if sys.platform.startswith("linux"):
                    distro = _linux_distro()
                    if distro is not None:
                        hint["distro"] = distro
                return hint
    except Exception:  # noqa: BLE001 - a hint must never break the capability report
        logger.debug("NPU hint failed", exc_info=True)
    return None


def _detect_qnn(devices: list[dict], total_ram: int, available_ram: int) -> None:
    """Snapdragon Hexagon NPU through ONNX Runtime's QNN execution provider."""
    try:
        from .qnn_devices import npu_devices

        found = npu_devices()
    except Exception:  # noqa: BLE001 - discovery must never hide the other devices
        logger.debug("QNN discovery failed", exc_info=True)
        return
    for device in found:
        devices.append(
            {
                "id": f"qnn:{device['key']}",
                "type": "npu",
                "name": f"{device['name']} (QNN)",
                "total_memory": total_ram,
                "free_memory": available_ram // 2,
                "supports_fp16": False,
                "recommended_tile_sizes": _recommended_tiles(available_ram // 2),
                "is_integrated": True,
            }
        )


_NPU_ARCHITECTURE_ORDER = ("SPAN", "PULSE", "ESRGAN", "FBCNN", "NAFNet", "WinkyNet")


def _npu_architectures() -> list[str]:
    from .onnx_runtime import NPU_ARCHITECTURES

    ordered = [arch for arch in _NPU_ARCHITECTURE_ORDER if arch in NPU_ARCHITECTURES]
    extras = sorted(NPU_ARCHITECTURES - set(_NPU_ARCHITECTURE_ORDER))
    return ordered + extras


def _read_verdicts() -> dict:
    try:
        from .gpu_guard import gate_cache_directory

        value = json.loads((gate_cache_directory() / "verdicts.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _matching_device_verdicts(device: dict, verdicts: dict):
    """Yield accepted timings for this device and its current XPU environment."""
    if device["type"] not in {"directml", "openvino", "npu"} and not (
        device["type"] == "xpu" and device.get("is_integrated")
    ):
        return
    dev_id = device["id"]
    dev_label = display_name(device["name"])
    dev_raw = device["name"]
    is_directml = device["type"] == "directml"
    raw_identity = device.get("identity") if is_directml else None
    dev_identity = (
        raw_identity.strip() if isinstance(raw_identity, str) and raw_identity.strip() else None
    )
    is_xpu = device["type"] == "xpu"
    if is_xpu:
        from .gpu_guard import current_app_version

        driver = device.get("driver")
        if not isinstance(driver, str) or not driver:
            driver = _xpu_driver_version(dev_id)
        runtime = str(getattr(torch.version, "xpu", "") or "")
        app = current_app_version()
    for key, entry in verdicts.items():
        if not isinstance(entry, dict) or entry.get("accepted") is not True:
            continue
        entry_id = entry.get("device_id")
        entry_label = entry.get("device")
        raw_entry_identity = entry.get("device_identity")
        entry_identity = (
            raw_entry_identity.strip()
            if isinstance(raw_entry_identity, str) and raw_entry_identity.strip()
            else None
        )
        if is_directml:
            if dev_identity is not None:
                if entry_identity != dev_identity:
                    continue
            else:
                if entry_identity is not None:
                    continue
                if entry_id:
                    if entry_id != dev_id:
                        continue
                elif entry_label not in {dev_label, dev_raw}:
                    continue
                if (
                    isinstance(entry_label, str)
                    and entry_label
                    and entry_label not in {dev_label, dev_raw}
                    and clean_device_name(entry_label) != clean_device_name(dev_raw)
                ):
                    continue
        elif entry_id:
            if entry_id != dev_id:
                continue
        elif entry_label not in {dev_label, dev_raw}:
            if not is_xpu or not isinstance(entry_label, str) or not entry_label:
                continue
        if is_xpu:
            if (
                isinstance(entry_label, str)
                and entry_label
                and entry_label not in {dev_label, dev_raw, dev_id}
                and clean_device_name(entry_label) != clean_device_name(dev_raw)
            ):
                continue
            entry_app = entry.get("app_version")
            entry_xpu = entry.get("xpu_runtime")
            entry_driver = entry.get("driver")
            if isinstance(key, str) and key.startswith("xpu-speed|"):
                parts = key.split("|")
                if len(parts) >= 7:
                    if not entry_app:
                        entry_app = parts[4]
                    if entry_xpu is None:
                        entry_xpu = parts[3]
                    if entry_driver is None:
                        entry_driver = parts[2]
            if isinstance(entry_app, str) and entry_app and entry_app != app:
                continue
            if entry_xpu is not None and str(entry_xpu) != runtime:
                continue
            entry_driver_str = str(entry_driver) if entry_driver is not None else ""
            if driver:
                if entry_driver is not None and entry_driver_str != driver:
                    continue
            elif entry_driver_str:
                continue
        gpu_ms = entry.get("gpu_ms")
        cpu_ms = entry.get("cpu_ms")
        if isinstance(gpu_ms, bool) or isinstance(cpu_ms, bool):
            continue
        if isinstance(gpu_ms, (int, float)) and isinstance(cpu_ms, (int, float)) and cpu_ms > 0:
            yield entry


def _device_timings(device: dict, verdicts: dict) -> list[tuple[float, float]]:
    return [
        (float(entry["gpu_ms"]), float(entry["cpu_ms"]))
        for entry in _matching_device_verdicts(device, verdicts)
    ]


def _device_slower_than_cpu(device: dict, verdicts: dict) -> bool:
    entries = list(_matching_device_verdicts(device, verdicts))
    return bool(entries) and all(
        entry["slower_than_cpu"]
        if isinstance(entry.get("slower_than_cpu"), bool)
        else entry["gpu_ms"] > entry["cpu_ms"]
        for entry in entries
    )


def _device_rank(device: dict) -> tuple[int, int, int]:
    kind = device["type"]
    if kind in {"mps", "cuda", "rocm", "xpu"}:
        tier = 3
    elif kind in {"directml", "openvino"}:
        tier = 2
    else:
        tier = 1
    return (tier, 0 if device.get("is_integrated") else 1, int(device.get("total_memory") or 0))


def _device_display_label(name: str) -> str:
    """Device name for running text: clean name plus its route tag if present."""
    route_match = _ROUTE_SUFFIX.search(name)
    base = clean_device_name(name)
    if route_match:
        return f"{base} {route_match.group(0).strip()}"
    return base


def _read_linux_module_version(module: str) -> str | None:
    if not sys.platform.startswith("linux"):
        return None
    try:
        value = Path(f"/sys/module/{module}/version").read_text(encoding="utf-8").strip()
        return value or None
    except OSError:
        return None


@lru_cache(maxsize=1)
def _nvidia_driver_version() -> str | None:
    """The NVIDIA driver release from NVML (Windows has no module version file)."""
    try:
        nvml = ctypes.CDLL("nvml.dll" if sys.platform == "win32" else "libnvidia-ml.so.1")
        if nvml.nvmlInit_v2() != 0:
            return None
        try:
            value = ctypes.create_string_buffer(96)
            if nvml.nvmlSystemGetDriverVersion(value, len(value)) == 0:
                return value.value.decode("ascii") or None
        finally:
            nvml.nvmlShutdown()
    except (OSError, AttributeError, UnicodeError):
        pass
    return None


def _xpu_driver_version(device_id: str) -> str | None:
    try:
        index = int(device_id.split(":", 1)[1]) if ":" in device_id else 0
        version = torch.xpu.get_device_properties(index).driver_version
    except Exception:  # noqa: BLE001 - no XPU runtime, or an older one without the field
        return None
    return str(version).strip() or None


def device_driver_fingerprint(device: dict) -> str | None:
    """Best-effort driver/runtime version fingerprint for stale-crash detection."""
    explicit = device.get("driver")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    dev_id = str(device.get("id") or "")
    kind = str(device.get("type") or "")
    if dev_id.startswith(("directml:", "openvino:", "qnn:")):
        try:
            from .inference import _onnx_route

            route = _onnx_route(dev_id)
            if route is not None and route.identity:
                return route.identity
        except Exception:  # noqa: BLE001
            pass
    if kind == "mps":
        return platform.mac_ver()[0] or None
    if kind == "rocm":
        # The in-kernel amdgpu has no module version: the kernel release names its driver.
        if sys.platform == "win32":
            from .windows_rocm import amd_driver_version

            driver = amd_driver_version()
        else:
            driver = _read_linux_module_version("amdgpu") or (
                f"kernel:{platform.release()}" if sys.platform.startswith("linux") else None
            )
        hip = getattr(torch.version, "hip", None)
        parts = [p for p in (driver, f"hip:{hip}" if hip else None) if p]
        return "|".join(parts) or None
    if kind == "cuda":
        driver = _read_linux_module_version("nvidia") or _nvidia_driver_version()
        cuda = getattr(torch.version, "cuda", None)
        parts = [p for p in (driver, f"cuda:{cuda}" if cuda else None) if p]
        return "|".join(parts) or None
    if kind == "xpu":
        xpu_ver = getattr(torch.version, "xpu", None)
        driver = _xpu_driver_version(dev_id)
        parts = [p for p in (driver, f"xpu:{xpu_ver}" if xpu_ver else None) if p]
        return "|".join(parts) or None
    return None


def device_persistent_identity(
    device_or_id: dict | str, devices: list[dict] | tuple[dict, ...] | None = None
) -> str | None:
    """Persistent DirectML adapter identity for a device dict or ``directml:N`` id, or None."""
    if isinstance(device_or_id, dict):
        ident = device_or_id.get("identity")
        if isinstance(ident, str) and ident.strip():
            return ident.strip()
        dev_id = str(device_or_id.get("id") or "")
    else:
        dev_id = str(device_or_id or "")
    if not dev_id.startswith("directml:"):
        return None
    if devices:
        for entry in devices:
            if isinstance(entry, dict) and entry.get("id") == dev_id:
                ident = entry.get("identity")
                if isinstance(ident, str) and ident.strip():
                    return ident.strip()
    try:
        from .inference import _onnx_route

        route = _onnx_route(dev_id)
    except (ImportError, OSError, RuntimeError, ValueError):
        return None
    return route.adapter_identity or None


def _device_onnx_crash_key(device: dict) -> str | None:
    dev_id = str(device.get("id") or "")
    if not dev_id.startswith(("directml:", "openvino:", "qnn:")):
        return None
    try:
        from .gpu_guard import crash_target_id, current_app_version
        from .inference import _onnx_route

        route = _onnx_route(dev_id)
        if route is None:
            return None
        ident = route.adapter_identity or device_persistent_identity(device)
        target = crash_target_id(route.device, ident)
        return "|".join((route.identity, target, route.provider, current_app_version()))
    except Exception:  # noqa: BLE001
        return None


def select_automatic_device(
    devices: list[dict],
    *,
    family: str | None = None,
    verdicts: dict | None = None,
    crash_notes=None,
) -> dict:
    """Automatic device choice (optionally for a model family), skipping crashed devices."""
    if len(devices) <= 1:
        only_id = devices[0]["id"] if devices else "cpu"
        return {"device_id": only_id, "code": "only_device"}
    non_cpu = [device for device in devices if device["type"] != "cpu"]
    if not non_cpu:
        return {"device_id": "cpu", "code": "only_device"}

    from .gpu_guard import CrashNotes, gate_cache_directory

    notes = crash_notes if crash_notes is not None else CrashNotes(gate_cache_directory())
    drivers: dict[str, str] = {}
    drivers_by_identity: dict[str, str] = {}
    crash_keys: dict[str, str | None] = {}
    crash_keys_by_identity: dict[str, str | None] = {}
    identities: dict[str, str | None] = {}
    for device in devices:
        dev_id = device["id"]
        ident = (
            device.get("identity")
            if device.get("type") == "directml" and isinstance(device.get("identity"), str)
            else None
        )
        ident = ident.strip() if ident and ident.strip() else None
        identities[dev_id] = ident
        fp = device_driver_fingerprint(device)
        if fp:
            drivers[dev_id] = fp
            if ident:
                drivers_by_identity[ident] = fp
        ck = _device_onnx_crash_key(device)
        crash_keys[dev_id] = ck
        if ident:
            crash_keys_by_identity[ident] = ck
    notes.prune_stale(
        driver_by_device=drivers,
        crash_key_by_device=crash_keys,
        driver_by_identity=drivers_by_identity,
        crash_key_by_identity=crash_keys_by_identity,
        has_identified_directml=bool(identities and any(identities.values())),
    )

    resolved_verdicts = _read_verdicts() if verdicts is None else verdicts
    crashed_records: dict[str, dict] = {}
    for device in non_cpu:
        dev_id = device["id"]
        rec = notes.active_crash(
            dev_id,
            family=family,
            driver=drivers.get(dev_id),
            crash_key=crash_keys.get(dev_id),
            device_identity=identities.get(dev_id),
            prune_stale=True,
        )
        if rec is not None:
            crashed_records[dev_id] = rec

    non_slower_all = [
        device for device in non_cpu if not _device_slower_than_cpu(device, resolved_verdicts)
    ]
    preferred_without_crashes = max(non_slower_all, key=_device_rank) if non_slower_all else None

    healthy = [device for device in non_cpu if device["id"] not in crashed_records]
    usable = [
        device for device in healthy if not _device_slower_than_cpu(device, resolved_verdicts)
    ]

    # A GPU measured slower than the CPU leaves a timed CPU. A GPU nobody timed must not
    # replace it (an unmeasured iGPU after a slower dGPU): measure first or use the CPU.
    # Another route to the same chip (OpenVINO slower, DirectML not yet timed) stays eligible.
    slower_names = {
        clean_device_name(device["name"])
        for device in non_cpu
        if _device_slower_than_cpu(device, resolved_verdicts)
    }
    if slower_names:
        usable = [
            device
            for device in usable
            if _device_timings(device, resolved_verdicts)
            or clean_device_name(device["name"]) in slower_names
            # Discrete GPUs and Apple GPUs are never timed in verdicts.json: a slower iGPU leaves them eligible.
            or device["type"] in {"cuda", "rocm", "mps"}
            or (device["type"] == "xpu" and not device.get("is_integrated"))
        ]

    if usable:
        best = max(usable, key=_device_rank)
        result: dict[str, Any] = {"device_id": best["id"], "code": "picked"}
    elif healthy:
        slow_healthy = [
            device for device in healthy if _device_slower_than_cpu(device, resolved_verdicts)
        ]
        slower = max(slow_healthy or healthy, key=_device_rank)
        result = {
            "device_id": "cpu",
            "code": "cpu_faster",
            "slower_name": clean_device_name(slower["name"]),
        }
    else:
        result = {"device_id": "cpu", "code": "picked"}

    if (
        preferred_without_crashes is not None
        and preferred_without_crashes["id"] in crashed_records
        and result["device_id"] != preferred_without_crashes["id"]
    ):
        skipped_id = preferred_without_crashes["id"]
        result["skipped_device_id"] = skipped_id
        result["skipped_name"] = _device_display_label(preferred_without_crashes["name"])
        recorded = crashed_records[skipped_id].get("recorded")
        if isinstance(recorded, str) and recorded:
            result["skipped_recorded"] = recorded
    return result


def resolve_device_for_family(
    devices: list[dict],
    *,
    requested_device: str,
    automatic: bool,
    family: str | None = None,
    crash_notes=None,
) -> dict:
    """Resolve the device for a job: manual choices stay untouched; Auto skips crashed ones."""
    if not automatic or len(devices) <= 1:
        return {"device_id": requested_device}
    return select_automatic_device(devices, family=family, crash_notes=crash_notes)


def _device_choice(devices: list[dict]) -> dict:
    """Automatic default device choice and why it landed where it did."""
    from .gpu_guard import CrashNotes, gate_cache_directory

    notes = CrashNotes(gate_cache_directory())
    verdicts = _read_verdicts()
    choice = select_automatic_device(devices, family=None, verdicts=verdicts, crash_notes=notes)
    if len(devices) <= 1:
        return choice

    families: set[str] = set()
    for device in devices:
        if device["type"] == "cpu":
            continue
        fp = device_driver_fingerprint(device)
        ident = (
            device.get("identity").strip()
            if device.get("type") == "directml"
            and isinstance(device.get("identity"), str)
            and device.get("identity").strip()
            else None
        )
        families.update(
            notes.active_family_crashes(
                device["id"],
                driver=fp,
                crash_key=_device_onnx_crash_key(device),
                device_identity=ident,
                prune_stale=True,
            ).keys()
        )
    if families:
        family_skips: dict[str, dict[str, str]] = {}
        for fam in sorted(families):
            fam_choice = select_automatic_device(
                devices, family=fam, verdicts=verdicts, crash_notes=notes
            )
            if fam_choice.get("skipped_device_id"):
                entry: dict[str, str] = {
                    "device_id": fam_choice["device_id"],
                    "skipped_device_id": fam_choice["skipped_device_id"],
                    "skipped_name": fam_choice["skipped_name"],
                }
                if fam_choice.get("skipped_recorded"):
                    entry["skipped_recorded"] = fam_choice["skipped_recorded"]
                family_skips[fam] = entry
        if family_skips:
            choice["family_skips"] = family_skips
    return choice


def _detect_openvino(devices: list[dict], available_ram: int) -> None:
    """Intel GPUs and NPUs through ONNX Runtime's OpenVINO plugin, where the build ships it."""
    try:
        from .openvino_devices import gpu_devices, npu_compiler_present, npu_devices

        found = gpu_devices()
        npus = [device for device in npu_devices() if npu_compiler_present(device)]
    except Exception:  # noqa: BLE001 - discovery must never hide the other devices
        logger.debug("OpenVINO discovery failed", exc_info=True)
        return
    for device in npus:
        # The NPU works in the computer's own memory and computes in FP16 whatever the
        # Precision setting says; LocalSR checks its result against the CPU.
        devices.append(
            {
                "id": f"openvino:{device['key']}",
                "type": "npu",
                "name": f"{device['name']} (NPU)",
                "total_memory": available_ram,
                "free_memory": available_ram // 2,
                "supports_fp16": False,
                "recommended_tile_sizes": _recommended_tiles(available_ram // 2),
                "is_integrated": True,
            }
        )
    for device in found:
        integrated = device["integrated"]
        budget = available_ram // 2
        if not integrated and device["total_memory"]:
            budget = min(budget, device["total_memory"])
        recommended = _recommended_tiles(budget)
        if integrated:
            # Integrated Intel GPUs on Linux i915 hit kernel fence timeouts on
            # 256+ px OpenVINO tiles (Arrow Lake-S 8086:7d67 hung at 256 px and
            # passed cleanly at 128 px).
            recommended = [
                size for size in recommended if size <= OPENVINO_INTEGRATED_MAX_TILE
            ] or [64]
        devices.append(
            {
                "id": f"openvino:{device['key']}",
                "type": "openvino",
                "name": f"{device['name']} (OpenVINO)",
                "total_memory": device["total_memory"] or budget,
                "free_memory": budget,
                # The route runs FP32 so its results match the CPU's.
                "supports_fp16": False,
                "recommended_tile_sizes": recommended,
                "is_integrated": integrated,
            }
        )


def _detect_directml(devices: list[dict], total_ram: int, available_ram: int) -> None:
    # Packaging smoke tests can run in a Windows VM with no passed-through D3D12
    # adapter. Some torch-directml builds block indefinitely while probing that
    # configuration, so allow the smoke harness to exercise the worker protocol
    # without pretending that CI has DirectML hardware. Normal application runs
    # never set this variable and retain full device discovery.
    if os.environ.get("LOCALSR_SKIP_DIRECTML_PROBE") == "1":
        return
    try:
        from .onnx_runtime import directml_available

        if directml_available():
            from .windows_adapters import adapter_identities, directml_adapters

            adapters = directml_adapters()
            for adapter, identity in zip(adapters, adapter_identities(adapters), strict=True):
                dedicated = adapter["dedicated_memory"]
                # D3D12 says whether the adapter shares memory with the CPU; the old
                # guess (little dedicated memory) is the fallback when it cannot tell.
                uma = adapter.get("uma")
                integrated = uma if uma is not None else dedicated < 512 * 1024**2
                budget = (
                    min(available_ram // 2, dedicated) if not integrated else available_ram // 2
                )
                # What Windows grants this process on the adapter right now, with headroom.
                # An integrated GPU may also use the non-local (shared) segment.
                if adapter.get("budget") is not None:
                    granted = adapter["budget"] - (adapter.get("usage") or 0)
                    if integrated and adapter.get("shared_budget") is not None:
                        granted += adapter["shared_budget"] - (adapter.get("shared_usage") or 0)
                    # No floor: a near-exhausted grant must not be reported as more.
                    budget = min(budget, max(0, int(granted * 0.85)))
                devices.append(
                    {
                        "id": f"directml:{adapter['index']}",
                        "type": "directml",
                        "name": f"{adapter['name']} (DirectML)",
                        "total_memory": total_ram if integrated else dedicated,
                        "free_memory": budget,
                        "supports_fp16": False,
                        "recommended_tile_sizes": _recommended_tiles(budget),
                        "is_integrated": integrated,
                        **({"identity": identity} if identity else {}),
                    }
                )
            return
        import torch_directml

        if torch_directml.is_available():
            for index in range(torch_directml.device_count()):
                # DirectML includes Intel integrated GPUs as well as discrete
                # adapters. Use its own enumeration/name pair so users can pick
                # the intended GPU on hybrid laptops without changing its ID.
                name = f"DirectML Device {index}"
                try:
                    adapter_name = torch_directml.device_name(index).split("\x00", 1)[0].strip()
                    if adapter_name:
                        name = f"{adapter_name} (DirectML)"
                except (AttributeError, OSError, RuntimeError, ValueError):
                    logger.warning("Could not read the name of DirectML adapter %s", index)
                devices.append(
                    {
                        "id": f"directml:{index}",
                        "type": "directml",
                        "name": name,
                        "total_memory": total_ram,
                        "free_memory": available_ram,
                        "supports_fp16": True,
                        "recommended_tile_sizes": _recommended_tiles(int(available_ram * 0.5)),
                        "is_integrated": True,
                    }
                )
    except ImportError:
        pass
    except (OSError, RuntimeError):
        # A missing DLL or driver must not prevent the worker from starting and
        # offering CPU processing. Explicit DirectML jobs still fail with their
        # backend error rather than silently switching their inference to CPU.
        logger.warning("DirectML discovery failed; CPU processing remains available", exc_info=True)
