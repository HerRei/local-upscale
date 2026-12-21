"""How many threads PyTorch uses for the engine's CPU work on Linux.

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
nothing else running it keeps the default. A thread count chosen elsewhere is left
alone: one the user set (``OMP_NUM_THREADS``, ``MKL_NUM_THREADS``), and any count other
code set that is neither the default nor one this chose (the CPU benchmark's sweep).
Benchmark v4 switches it off for its scored part, whose thread count is frozen.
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
    """Clock ticks so far: ``busy`` on the usable CPUs from every process, ``own`` from
    this process, read at ``when`` (monotonic seconds)."""

    when: float
    busy: int
    own: int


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


def other_load(before: CpuTimes, after: CpuTimes, ticks_per_second: float) -> float | None:
    """How many of the usable CPUs other work kept busy between two readings, on
    average; None when the readings are too close together to tell."""
    seconds = after.when - before.when
    if seconds < MIN_SECONDS:
        return None
    ticks = (after.busy - before.busy) - (after.own - before.own)
    return max(0.0, ticks / ticks_per_second / seconds)


def threads_for(default: int, others: float) -> int:
    """One thread fewer than ``default`` per CPU of other work, at least a quarter."""
    return max(max(1, default // 4), default - max(0, math.ceil(others - NOISE)))


class CpuThreads:
    """Keeps PyTorch's thread count in step with the other work on the CPUs."""

    def __init__(
        self,
        torch_module,
        read: Callable[[], CpuTimes | None],
        ticks_per_second: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._torch = torch_module
        self._read = read
        self._ticks = ticks_per_second
        self._clock = clock
        self._lock = threading.Lock()
        self.default = torch_module.get_num_threads()
        self.chosen = self.default
        # Every count this chose: a thread that still runs an earlier one is ours to update.
        self._ours = {self.default}
        self._last = read()
        self._due = clock()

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
                        chosen = threads_for(self.default, others)
                        if chosen != self.chosen:
                            logger.debug(
                                "CPU threads %d -> %d (other work: %.1f CPUs)",
                                self.chosen,
                                chosen,
                                others,
                            )
                        self.chosen = chosen
                        self._ours.add(chosen)
                        self._due = now + REFRESH_SECONDS
            chosen = self.chosen
        if current != chosen:
            self._torch.set_num_threads(chosen)
        return chosen


def for_engine(environment: Mapping[str, str] = os.environ) -> CpuThreads | None:
    """The engine's :class:`CpuThreads`; None when the user chose the thread count."""
    if any(environment.get(name) for name in USER_SETTINGS):
        return None
    if sys.platform.startswith("linux"):
        import torch

        cpus = frozenset(os.sched_getaffinity(0))
        return CpuThreads(torch, lambda: read_cpu_times(cpus), os.sysconf("SC_CLK_TCK"))
    return None
