"""How many threads PyTorch uses for the engine's CPU work.

PyTorch starts one OpenMP thread per physical core and splits every operation into
equal shares, one per thread; the operation ends when the last share does. When some
other thread also wants to run (another program, or a job on another worker), the
kernel shares a core between it and one of the engine's threads, and every operation
then waits for that thread's share. On eight free cores, one busy loop made a photo
upscale on eight threads take 2.2 times as long, and on seven threads 1.09 times. With
nothing else running, a thread on every core is the fastest. Hybrid Intel CPUs show it
most, since Linux moves other work to the performance cores first.

So between tiles the engine looks at how busy the CPUs it may use were since it last
looked, apart from its own process, and keeps one thread fewer than PyTorch's default
for each CPU's worth of other work, never fewer than a quarter of the default. With
nothing else running it keeps the default. Cores beyond PyTorch's default take other
work first: the efficiency cores of a Mac (PyTorch runs on the performance cores), or
the rest of the machine when a CPU quota sets the default lower (on the test gate's
24 cores with a quota of four, the earlier rule dropped to one thread for other
containers' work and an upscale took 1.3 to 1.4 times as long). Hardware threads of a
core PyTorch runs on are not free cores. A thread count chosen elsewhere is left
alone: one the user set (``OMP_NUM_THREADS``, ``MKL_NUM_THREADS``), and any count other
code set that is neither the default nor one this chose (the CPU benchmark's sweep).
Benchmark v4 switches it off for its scored part, whose thread count is frozen.

Linux reads ``/proc``; Windows and macOS read the same counts through psutil (on Windows
only the CPUs the process may run on). On a Mac PyTorch's default is the number of
performance cores. Low priority there puts the engine in background QoS, which runs it
on the efficiency cores only, so while it is on the engine keeps at most one thread per
efficiency core.
"""

from __future__ import annotations

import logging
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Set by the user, these choose the thread count themselves.
USER_SETTINGS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS")
# How often a running job looks at the load again; one look takes about 0.1 ms.
REFRESH_SECONDS = 4.0
# A shorter stretch says too little about the load.
MIN_SECONDS = 0.5
# Less than this much of a CPU is noise, not a reason to give up a thread.
NOISE = 0.2


@dataclass(frozen=True)
class CpuTimes:
    """CPU time so far, in clock ticks (Linux) or seconds (psutil): ``busy`` on the usable
    CPUs from every process, ``own`` from this process, read at ``when`` (monotonic
    seconds)."""

    when: float
    busy: float
    own: float


def parse_cpu_times(cpus: Collection[int], stat: str, self_stat: str, when: float) -> CpuTimes:
    """A :class:`CpuTimes` from the text of ``/proc/stat`` and ``/proc/self/stat``."""
    busy = 0
    for line in stat.splitlines():
        name, _, values = line.partition(" ")
        if not name.startswith("cpu") or not name[3:].isdigit() or int(name[3:]) not in cpus:
            continue
        # user nice system idle iowait irq softirq steal: everything but idle and iowait.
        fields = [int(value) for value in values.split()[:8]]
        busy += sum(fields) - sum(fields[3:5])
    # After the command name: state is field 3, utime 14 and stime 15.
    fields = self_stat.rpartition(")")[2].split()
    return CpuTimes(when, busy, int(fields[11]) + int(fields[12]))


def read_cpu_times(cpus: Collection[int]) -> CpuTimes | None:
    try:
        with (
            open("/proc/stat", encoding="utf-8", errors="replace") as stat,
            open("/proc/self/stat", encoding="utf-8", errors="replace") as self_stat,
        ):
            return parse_cpu_times(cpus, stat.read(), self_stat.read(), time.monotonic())
    except (OSError, ValueError, IndexError):
        return None


def times_from_psutil(per_cpu, own, cpus: Collection[int] | None, when: float) -> CpuTimes:
    """A :class:`CpuTimes` in seconds from ``psutil.cpu_times(percpu=True)`` and
    ``psutil.Process().cpu_times()``; ``cpus`` None counts every CPU.

    Busy is user, system and (macOS) nice time. Windows reports interrupt and DPC time
    as a part of its kernel time, which psutil gives as ``system``, so they are not added.
    """
    busy = 0.0
    for index, times in enumerate(per_cpu):
        if cpus is None or index in cpus:
            busy += times.user + times.system + getattr(times, "nice", 0.0)
    return CpuTimes(when, busy, own.user + own.system)


def psutil_reader(psutil_module, cpus: Collection[int] | None) -> Callable[[], CpuTimes | None]:
    """Reads :class:`CpuTimes` through psutil (Windows and macOS)."""
    process = psutil_module.Process()

    def read() -> CpuTimes | None:
        try:
            per_cpu = psutil_module.cpu_times(percpu=True)
            own = process.cpu_times()
        except (psutil_module.Error, OSError, AttributeError):
            return None
        return times_from_psutil(per_cpu, own, cpus, time.monotonic())

    return read


def other_load(before: CpuTimes, after: CpuTimes, ticks_per_second: float) -> float | None:
    """How many of the usable CPUs other work kept busy between two readings, on
    average; None when the readings are too close together to tell."""
    seconds = after.when - before.when
    if seconds < MIN_SECONDS:
        return None
    ticks = (after.busy - before.busy) - (after.own - before.own)
    return max(0.0, ticks / ticks_per_second / seconds)


def threads_for(default: int, others: float, spare: int = 0) -> int:
    """One thread fewer than ``default`` per CPU of other work beyond the ``spare`` cores
    PyTorch does not use, at least a quarter."""
    return max(max(1, default // 4), default - max(0, math.ceil(others - spare - NOISE)))


def spare_cores(default: int, usable: int, physical: int | None) -> int:
    """The cores this process may use beyond PyTorch's ``default``: other work runs there
    without taking a core from the engine. Counted in physical cores, so a second hardware
    thread of an engine core is not one; 0 when the core count is unknown."""
    if not physical:
        return 0
    return max(0, min(usable, physical) - default)


def _physical_cores(psutil_module) -> int | None:
    try:
        return psutil_module.cpu_count(logical=False)
    except (AttributeError, OSError, ValueError):
        return None


def _no_ceiling() -> int | None:
    return None


class CpuThreads:
    """Keeps PyTorch's thread count in step with the other work on the CPUs."""

    def __init__(
        self,
        torch_module,
        read: Callable[[], CpuTimes | None],
        ticks_per_second: float,
        clock: Callable[[], float] | None = None,
        ceiling: Callable[[], int | None] | None = None,
        spare: int = 0,
    ) -> None:
        self._torch = torch_module
        self._read = read
        self._ticks = ticks_per_second
        self._clock = time.monotonic if clock is None else clock
        # The most threads the CPUs this process may run on right now can take, or None.
        self._ceiling = ceiling or _no_ceiling
        self._lock = threading.Lock()
        self.default = torch_module.get_num_threads()
        # Cores beyond the default that other work can use without taking one from the engine.
        self.spare = spare
        self.chosen = self.default
        # The count from the other work alone, before the ceiling.
        self._choice = self.default
        self._others = 0.0
        # Every count this chose: a thread that still runs an earlier one is ours to update.
        self._ours = {self.default}
        self._last = read()
        self._due = self._clock()

    def refresh(self) -> int:
        """Call on the thread that runs the CPU work, before a tile. Returns the thread
        count that thread now has."""
        current = self._torch.get_num_threads()
        if current not in self._ours:
            return current
        now = self._clock()
        with self._lock:
            if now >= self._due:
                reading = self._read()
                if reading is not None:
                    others = (
                        None if self._last is None else other_load(self._last, reading, self._ticks)
                    )
                    if others is not None or self._last is None:
                        self._last = reading
                    if others is not None:
                        self._choice = threads_for(self.default, others, self.spare)
                        self._others = others
                        self._due = now + REFRESH_SECONDS
                limit = self._ceiling()
                chosen = self._choice if not limit or limit <= 0 else min(self._choice, limit)
                if chosen != self.chosen:
                    logger.debug(
                        "CPU threads %d -> %d (other work: %.1f CPUs, at most %s)",
                        self.chosen,
                        chosen,
                        self._others,
                        limit,
                    )
                self.chosen = chosen
                self._ours.add(chosen)
            chosen = self.chosen
        if current != chosen:
            self._torch.set_num_threads(chosen)
        return chosen


_PRIO_DARWIN_PROCESS = 4


def _darwin_sysctl_int(name: str) -> int | None:
    import ctypes

    try:
        libc = ctypes.CDLL("libc.dylib")
        value = ctypes.c_int64(0)
        size = ctypes.c_size_t(ctypes.sizeof(value))
        if libc.sysctlbyname(name.encode(), ctypes.byref(value), ctypes.byref(size), None, 0):
            return None
    except (OSError, AttributeError):
        return None
    return int(value.value) if value.value > 0 else None


def _darwin_in_background() -> bool:
    """Whether this process runs in background QoS (low priority, set by the app or by
    the worker itself through ``setpriority(PRIO_DARWIN_PROCESS)``)."""
    import ctypes

    try:
        libc = ctypes.CDLL("libc.dylib")
        libc.getpriority.restype = ctypes.c_int
        libc.getpriority.argtypes = [ctypes.c_int, ctypes.c_uint]
        return libc.getpriority(_PRIO_DARWIN_PROCESS, 0) > 0
    except (OSError, AttributeError):
        return False


def background_ceiling(
    efficiency_cores: int | None, in_background: Callable[[], bool]
) -> Callable[[], int | None]:
    """At most one thread per efficiency core while the process runs in background QoS,
    which macOS keeps on those cores; no limit on a Mac without them."""

    def ceiling() -> int | None:
        return efficiency_cores if efficiency_cores and in_background() else None

    return ceiling


def for_engine(
    environment: Mapping[str, str] = os.environ, platform: str = sys.platform
) -> CpuThreads | None:
    """The engine's :class:`CpuThreads`; None when the user chose the thread count or the
    CPU times cannot be read."""
    if any(environment.get(name) for name in USER_SETTINGS):
        return None
    if platform.startswith("linux"):
        import torch

        cpus = frozenset(os.sched_getaffinity(0))
        try:
            import psutil
        except ImportError:
            physical = None
        else:
            physical = _physical_cores(psutil)
        spare = spare_cores(torch.get_num_threads(), len(cpus), physical)
        if hasattr(os, "sysconf"):  # Unix only; this branch runs on Linux alone
            ticks = os.sysconf("SC_CLK_TCK")
            return CpuThreads(torch, lambda: read_cpu_times(cpus), ticks, spare=spare)
        return None
    if platform not in {"win32", "darwin"}:
        return None
    try:
        import psutil
        import torch
    except ImportError:
        return None
    try:
        usable = psutil.Process().cpu_affinity() if platform == "win32" else None
    except (psutil.Error, OSError, AttributeError):
        usable = None
    cpus = frozenset(usable) if usable else None
    efficiency_cores = None
    if platform == "darwin" and (_darwin_sysctl_int("hw.nperflevels") or 0) >= 2:
        efficiency_cores = _darwin_sysctl_int("hw.perflevel1.physicalcpu")
    ceiling = background_ceiling(efficiency_cores, _darwin_in_background)
    try:
        usable_count = len(cpus) if cpus else psutil.cpu_count(logical=True) or 0
    except (AttributeError, OSError):
        usable_count = 0
    spare = spare_cores(torch.get_num_threads(), usable_count, _physical_cores(psutil))
    return CpuThreads(torch, psutil_reader(psutil, cpus), 1.0, ceiling=ceiling, spare=spare)
