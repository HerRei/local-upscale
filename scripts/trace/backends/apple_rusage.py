"""Apple proc_pid_rusage(RUSAGE_INFO_V6), task_info(TASK_EVENTS_INFO), and ANECompilerService."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from typing import Any

_KEYS = (
    "ri_instructions",
    "ri_cycles",
    "ri_pinstructions",
    "ri_pcycles",
    "ri_energy_nj",
    "ri_penergy_nj",
    "ri_user_time",
    "ri_system_time",
    "ri_user_ptime",
    "ri_system_ptime",
    "ri_diskio_bytesread",
    "ri_diskio_byteswritten",
    "ri_neural_footprint",
    "ri_lifetime_max_neural_footprint",
    "ri_phys_footprint",
    "ri_lifetime_max_phys_footprint",
    "ri_pageins",
)
_EVENTS = (
    "vm_faults",
    "vm_pageins",
    "vm_cow_faults",
    "mach_msgs_sent",
    "mach_msgs_received",
    "syscalls_mach",
    "syscalls_unix",
    "context_switches",
)


class _RUsageV6(ctypes.Structure):
    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_proc_start_abstime", ctypes.c_uint64),
        ("ri_proc_exit_abstime", ctypes.c_uint64),
        ("ri_child_user_time", ctypes.c_uint64),
        ("ri_child_system_time", ctypes.c_uint64),
        ("ri_child_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_child_interrupt_wkups", ctypes.c_uint64),
        ("ri_child_pageins", ctypes.c_uint64),
        ("ri_child_elapsed_abstime", ctypes.c_uint64),
        ("ri_diskio_bytesread", ctypes.c_uint64),
        ("ri_diskio_byteswritten", ctypes.c_uint64),
        ("ri_cpu_time_qos_default", ctypes.c_uint64),
        ("ri_cpu_time_qos_maintenance", ctypes.c_uint64),
        ("ri_cpu_time_qos_background", ctypes.c_uint64),
        ("ri_cpu_time_qos_utility", ctypes.c_uint64),
        ("ri_cpu_time_qos_legacy", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_initiated", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_interactive", ctypes.c_uint64),
        ("ri_billed_system_time", ctypes.c_uint64),
        ("ri_serviced_system_time", ctypes.c_uint64),
        ("ri_logical_writes", ctypes.c_uint64),
        ("ri_lifetime_max_phys_footprint", ctypes.c_uint64),
        ("ri_instructions", ctypes.c_uint64),
        ("ri_cycles", ctypes.c_uint64),
        ("ri_billed_energy", ctypes.c_uint64),
        ("ri_serviced_energy", ctypes.c_uint64),
        ("ri_interval_max_phys_footprint", ctypes.c_uint64),
        ("ri_runnable_time", ctypes.c_uint64),
        ("ri_flags", ctypes.c_uint64),
        ("ri_user_ptime", ctypes.c_uint64),
        ("ri_system_ptime", ctypes.c_uint64),
        ("ri_pinstructions", ctypes.c_uint64),
        ("ri_pcycles", ctypes.c_uint64),
        ("ri_energy_nj", ctypes.c_uint64),
        ("ri_penergy_nj", ctypes.c_uint64),
        ("ri_secure_time_in_system", ctypes.c_uint64),
        ("ri_secure_ptime_in_system", ctypes.c_uint64),
        ("ri_neural_footprint", ctypes.c_uint64),
        ("ri_lifetime_max_neural_footprint", ctypes.c_uint64),
        ("ri_interval_max_neural_footprint", ctypes.c_uint64),
        ("ri_reserved", ctypes.c_uint64 * 9),
    ]


_LIBPROC: Any = None
_LIBSYS: Any = None


def _ensure_libs() -> tuple[Any, Any]:
    global _LIBPROC, _LIBSYS
    if sys.platform != "darwin":
        raise RuntimeError("apple_rusage requires macOS")
    if _LIBPROC is None:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        libproc.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        _LIBPROC = libproc
    if _LIBSYS is None:
        libsys = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        libsys.mach_task_self.restype = ctypes.c_uint32
        libsys.task_info.argtypes = [
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        _LIBSYS = libsys
    return _LIBPROC, _LIBSYS


def _task_events() -> dict[str, int]:
    _, libsys = _ensure_libs()
    buf = (ctypes.c_int32 * 8)()
    count = ctypes.c_uint32(8)
    if libsys.task_info(libsys.mach_task_self(), 2, buf, ctypes.byref(count)) != 0:
        return {}
    return dict(zip(_EVENTS, (int(x) & 0xFFFFFFFF for x in buf), strict=True))


def snapshot(pid: int | None = None) -> dict[str, int]:
    """Capture RUSAGE_INFO_V6 and TASK_EVENTS_INFO counters for ``pid`` (default self)."""
    if sys.platform != "darwin":
        return {}
    libproc, _ = _ensure_libs()
    info = _RUsageV6()
    target = pid or os.getpid()
    if libproc.proc_pid_rusage(target, 6, ctypes.byref(info)) != 0:
        raise OSError(ctypes.get_errno(), "proc_pid_rusage failed")
    out: dict[str, int] = {k: int(getattr(info, k)) for k in _KEYS}
    if target == os.getpid():
        import resource

        ru = resource.getrusage(resource.RUSAGE_SELF)
        out.update(
            ru_minflt=ru.ru_minflt,
            ru_majflt=ru.ru_majflt,
            ru_nvcsw=ru.ru_nvcsw,
            ru_nivcsw=ru.ru_nivcsw,
        )
        out.update(_task_events())
    return out


def delta(before: dict[str, int], after: dict[str, int]) -> dict[str, Any]:
    """Compute human-readable IPC, energy, fault, and memory deltas between two snapshots."""
    if not before or not after:
        return {}
    d: dict[str, Any] = {
        k: after[k] - before[k]
        for k in _KEYS
        if k in before and k in after and not k.startswith(("ri_neural", "ri_lifetime", "ri_phys"))
    }
    for k in ("ru_minflt", "ru_majflt", "ru_nvcsw", "ru_nivcsw", *_EVENTS):
        if k in before and k in after:
            d[k] = (after[k] - before[k]) & 0xFFFFFFFF if k in _EVENTS else after[k] - before[k]
    cycles = d.get("ri_cycles", 0)
    pcycles = d.get("ri_pcycles", 0)
    ecycles = cycles - pcycles
    d["user_s"] = round(d.get("ri_user_time", 0) * 125 / 3 / 1e9, 4)
    d["system_s"] = round(d.get("ri_system_time", 0) * 125 / 3 / 1e9, 4)
    d["cpu_energy_j"] = round(d.get("ri_energy_nj", 0) / 1e9, 4)
    d["p_energy_j"] = round(d.get("ri_penergy_nj", 0) / 1e9, 4)
    d["ipc"] = round(d["ri_instructions"] / cycles, 3) if cycles else None
    d["p_cycle_share"] = round(pcycles / cycles, 3) if cycles else None
    d["ipc_p"] = round(d["ri_pinstructions"] / pcycles, 3) if pcycles else None
    d["ipc_e"] = (
        round((d["ri_instructions"] - d["ri_pinstructions"]) / ecycles, 3) if ecycles > 0 else None
    )
    d["max_phys_footprint_mb"] = round(after.get("ri_lifetime_max_phys_footprint", 0) / 2**20, 1)
    d["neural_footprint_mb"] = round(after.get("ri_lifetime_max_neural_footprint", 0) / 2**20, 1)
    return d


def ane_compiler_cpu_seconds() -> float:
    """Return cumulative CPU seconds of ANECompilerService processes."""
    if sys.platform != "darwin":
        return 0.0
    res = subprocess.run(["ps", "-Ao", "time,comm"], capture_output=True, text=True, check=False)
    total = 0.0
    for line in res.stdout.splitlines()[1:]:
        if "ANECompilerService" in line:
            token = line.split()[0]
            parts = token.replace("-", ":").split(":")
            sec = 0.0
            for part in parts:
                try:
                    sec = sec * 60.0 + float(part)
                except ValueError:
                    sec = 0.0
            total += sec
    return round(total, 2)
