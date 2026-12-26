"""The engine's PyTorch thread count, from the other work on the CPUs (Linux, Windows, macOS)."""

import subprocess
import sys
from collections import namedtuple
from types import SimpleNamespace

import pytest

from localsr.core import cpu_threads
from localsr.core.cpu_threads import CpuThreads, CpuTimes, other_load, parse_cpu_times, threads_for

STAT = """cpu  900 0 300 5000 10 0 0 0 0 0
cpu0 100 0 50 1000 5 0 0 0 0 0
cpu1 200 10 40 900 5 3 2 1 0 0
cpu2 400 0 100 800 0 0 0 0 0 0
intr 12345 0 0
ctxt 999
"""
SELF_STAT = "4242 (python (worker)) R 1 4242 4242 0 -1 4194304 10 0 0 0 70 30 0 0 20 0 24 0"


def test_parse_cpu_times_counts_the_usable_cpus_and_this_process():
    times = parse_cpu_times({0, 1}, STAT, SELF_STAT, when=12.5)

    # cpu0: 100 + 50; cpu1: 200 + 10 + 40 + 3 + 2 + 1. Idle and iowait do not count.
    assert times == CpuTimes(when=12.5, busy=150 + 256, own=70 + 30)


@pytest.mark.parametrize(
    ("others", "threads"),
    [
        (0.0, 24),
        (0.15, 24),  # noise
        (0.5, 23),
        (1.0, 23),
        (1.3, 22),
        (4.0, 20),
        (8.0, 16),
        (30.0, 6),  # never fewer than a quarter
    ],
)
def test_threads_for_gives_up_one_thread_per_busy_cpu(others, threads):
    assert threads_for(24, others) == threads


def test_threads_for_keeps_at_least_one_thread():
    assert threads_for(2, 5.0) == 1
    assert threads_for(1, 0.0) == 1


def test_other_work_that_fits_on_cores_beyond_the_default_costs_no_thread():
    # A 4-thread default on 24 cores (a CPU quota in a container): ten CPUs of other work
    # run on the twenty cores the engine does not use.
    assert threads_for(4, 10.0, spare=20) == 4
    assert threads_for(4, 22.0, spare=20) == 2
    # A Mac with eight performance and two efficiency cores, PyTorch on eight.
    assert threads_for(8, 2.0, spare=2) == 8
    assert threads_for(8, 3.0, spare=2) == 7


@pytest.mark.parametrize(
    ("default", "usable", "physical", "spare"),
    [
        (4, 24, 24, 20),  # a CPU quota of four on a 24-core machine
        (8, 10, 10, 2),  # M1 Pro: PyTorch on the eight performance cores of ten
        (8, 16, 8, 0),  # eight cores with two hardware threads each: no free core
        (24, 24, 24, 0),  # PyTorch on every core
        (8, 4, 8, 0),  # the process may run on fewer CPUs than PyTorch's default
        (8, 10, None, 0),  # the core count is unknown
    ],
)
def test_spare_cores_are_the_usable_cores_beyond_the_default(default, usable, physical, spare):
    assert cpu_threads.spare_cores(default, usable, physical) == spare


def test_other_load_leaves_out_this_process():
    before = CpuTimes(when=10.0, busy=1000, own=400)
    # Two seconds at 100 ticks per second: 1 400 busy ticks, 1 000 of them this process's.
    after = CpuTimes(when=12.0, busy=2400, own=1400)

    assert other_load(before, after, 100) == pytest.approx(2.0)
    assert other_load(before, CpuTimes(when=10.2, busy=1100, own=450), 100) is None


class FakeTorch:
    def __init__(self, threads):
        self.threads = threads
        self.calls = []

    def get_num_threads(self):
        return self.threads

    def set_num_threads(self, count):
        self.calls.append(count)
        self.threads = count


class Machine:
    """CPU times that advance by hand: ``others`` CPUs of other work per second."""

    def __init__(self):
        self.now = 0.0
        self.busy = 0
        self.own = 0

    def run(self, seconds, others, own=0.0):
        self.now += seconds
        self.busy += round((others + own) * 100 * seconds)
        self.own += round(own * 100 * seconds)

    def read(self):
        return CpuTimes(self.now, self.busy, self.own)

    def clock(self):
        return self.now


def governor(torch_module, machine):
    return CpuThreads(torch_module, machine.read, 100, clock=machine.clock)


def test_an_idle_computer_keeps_pytorchs_default():
    torch_module, machine = FakeTorch(24), Machine()
    threads = governor(torch_module, machine)

    machine.run(2.0, others=0.1, own=24.0)
    assert threads.refresh() == 24
    assert torch_module.calls == []


def test_other_work_takes_threads_away_and_gives_them_back():
    torch_module, machine = FakeTorch(24), Machine()
    threads = governor(torch_module, machine)

    machine.run(2.0, others=5.0, own=19.0)
    assert threads.refresh() == 19
    # Within REFRESH_SECONDS nothing is read again.
    machine.run(1.0, others=0.0, own=19.0)
    assert threads.refresh() == 19
    machine.run(cpu_threads.REFRESH_SECONDS, others=0.0, own=24.0)
    assert threads.refresh() == 24
    assert torch_module.calls == [19, 24]


def test_a_first_look_too_soon_after_the_start_waits_for_a_longer_stretch():
    torch_module, machine = FakeTorch(24), Machine()
    threads = governor(torch_module, machine)

    machine.run(0.1, others=12.0)
    assert threads.refresh() == 24
    machine.run(1.0, others=12.0)
    assert threads.refresh() == 12


def test_a_thread_count_set_by_other_code_is_left_alone():
    torch_module, machine = FakeTorch(24), Machine()
    threads = governor(torch_module, machine)
    torch_module.threads = 7  # a benchmark measuring 7 threads

    machine.run(2.0, others=6.0)
    assert threads.refresh() == 7
    assert torch_module.calls == []


def test_a_thread_still_on_an_earlier_choice_is_updated():
    torch_module, machine = FakeTorch(24), Machine()
    threads = governor(torch_module, machine)
    machine.run(2.0, others=4.0)
    threads.refresh()  # 20
    machine.run(cpu_threads.REFRESH_SECONDS, others=8.0)

    assert threads.refresh() == 16
    assert torch_module.calls == [20, 16]


def test_unreadable_cpu_times_keep_the_default():
    torch_module = FakeTorch(24)
    threads = CpuThreads(torch_module, lambda: None, 100, clock=lambda: 100.0)

    assert threads.refresh() == 24
    assert torch_module.calls == []


@pytest.mark.parametrize("name", cpu_threads.USER_SETTINGS)
def test_a_users_thread_setting_turns_it_off(name):
    assert cpu_threads.for_engine({name: "4"}) is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_reads_this_computers_cpu_times():
    import os

    times = cpu_threads.read_cpu_times(os.sched_getaffinity(0))

    assert times is not None and times.busy > 0 and times.own >= 0


# psutil's per-CPU fields on macOS and on Windows.
MacCpu = namedtuple("MacCpu", "user nice system idle")
WindowsCpu = namedtuple("WindowsCpu", "user system idle interrupt dpc")
ProcessTimes = namedtuple("ProcessTimes", "user system children_user children_system")


def test_psutil_times_count_the_usable_cpus_and_this_process():
    own = ProcessTimes(3.0, 1.5, 9.0, 9.0)
    mac = [MacCpu(10.0, 1.0, 4.0, 50.0), MacCpu(20.0, 0.0, 5.0, 40.0)]
    # Interrupt and DPC time are a part of Windows' kernel (system) time: not added again.
    windows = [WindowsCpu(10.0, 4.0, 50.0, 2.0, 1.0), WindowsCpu(20.0, 5.0, 40.0, 3.0, 3.0)]

    assert cpu_threads.times_from_psutil(mac, own, None, when=3.0) == CpuTimes(3.0, 40.0, 4.5)
    assert cpu_threads.times_from_psutil(windows, own, {1}, when=3.0) == CpuTimes(3.0, 25.0, 4.5)


class FakePsutil:
    """psutil with CPU times that advance by hand, in seconds."""

    Error = OSError

    def __init__(self, affinity=None, physical=4):
        self.per_cpu = [WindowsCpu(0.0, 0.0, 0.0, 0.0, 0.0) for _ in range(4)]
        self.own = ProcessTimes(0.0, 0.0, 0.0, 0.0)
        self.affinity = affinity
        self.physical = physical

    def cpu_count(self, logical=True):
        return len(self.per_cpu) if logical else self.physical

    def cpu_times(self, percpu=False):
        assert percpu
        return list(self.per_cpu)

    def Process(self):  # noqa: N802 - psutil's name
        fake = self

        class Process:
            def cpu_times(self):
                return fake.own

            def cpu_affinity(self):
                if fake.affinity is None:
                    raise AttributeError("cpu_affinity")
                return fake.affinity

        return Process()

    def keep_busy(self, cpu, seconds):
        times = self.per_cpu[cpu]
        self.per_cpu[cpu] = times._replace(user=times.user + seconds)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_windows_and_macos_get_the_governor_through_psutil(monkeypatch, platform):
    import torch

    fake = FakePsutil(affinity=[0, 1, 2] if platform == "win32" else None)
    fake_torch = FakeTorch(8)
    monkeypatch.setitem(sys.modules, "psutil", fake)
    monkeypatch.setattr(torch, "get_num_threads", fake_torch.get_num_threads)
    monkeypatch.setattr(torch, "set_num_threads", fake_torch.set_num_threads)
    clock = [100.0]
    monkeypatch.setattr(cpu_threads.time, "monotonic", lambda: clock[0])

    threads = cpu_threads.for_engine({}, platform=platform)
    assert isinstance(threads, CpuThreads)

    # Two seconds with CPUs 0, 1 and 3 kept busy by other work. On Windows the process
    # may not run on CPU 3, so that one does not count there.
    clock[0] += 2.0
    for cpu in (0, 1, 3):
        fake.keep_busy(cpu, 2.0)

    assert threads.refresh() == (6 if platform == "win32" else 5)
    assert fake_torch.calls == [threads.chosen]


def test_the_governor_counts_cores_beyond_pytorchs_default_as_free(monkeypatch):
    import torch

    # Two of four cores busy with other work while PyTorch runs on two: nothing to give up.
    fake = FakePsutil(physical=4)
    fake_torch = FakeTorch(2)
    monkeypatch.setitem(sys.modules, "psutil", fake)
    monkeypatch.setattr(torch, "get_num_threads", fake_torch.get_num_threads)
    monkeypatch.setattr(torch, "set_num_threads", fake_torch.set_num_threads)
    clock = [100.0]
    monkeypatch.setattr(cpu_threads.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cpu_threads, "_darwin_sysctl_int", lambda _name: None)

    threads = cpu_threads.for_engine({}, platform="darwin")
    clock[0] += 2.0
    for cpu in (2, 3):
        fake.keep_busy(cpu, 2.0)

    assert threads.refresh() == 2
    assert fake_torch.calls == []


def test_linux_counts_the_free_cores_too(monkeypatch):
    import psutil
    import torch

    monkeypatch.setattr(torch, "get_num_threads", lambda: 4)
    monkeypatch.setattr(
        cpu_threads.os, "sched_getaffinity", lambda _pid: set(range(24)), raising=False
    )
    monkeypatch.setattr(cpu_threads.os, "sysconf", lambda _name: 100, raising=False)
    monkeypatch.setattr(psutil, "cpu_count", lambda logical=True: 24 if logical else 24)

    threads = cpu_threads.for_engine({}, platform="linux")

    assert threads.spare == 20


def test_other_platforms_get_no_governor():
    assert cpu_threads.for_engine({}, platform="freebsd14") is None


def test_the_engine_uses_the_governor_on_every_platform(monkeypatch):
    from localsr.core import inference

    governor = object()
    monkeypatch.setattr(inference.cpu_threads, "for_engine", lambda: governor)
    for platform in ("win32", "darwin", "linux"):
        monkeypatch.setattr(sys, "platform", platform)
        assert inference.InferenceEngine(SimpleNamespace())._cpu_threads is governor


def test_background_qos_keeps_one_thread_per_efficiency_core():
    torch_module, machine = FakeTorch(8), Machine()
    background = [False]
    ceiling = cpu_threads.background_ceiling(2, lambda: background[0])
    threads = CpuThreads(torch_module, machine.read, 100, clock=machine.clock, ceiling=ceiling)

    machine.run(2.0, others=0.0, own=8.0)
    assert threads.refresh() == 8
    background[0] = True  # Low priority on: macOS runs the engine on the efficiency cores.
    machine.run(cpu_threads.REFRESH_SECONDS, others=0.0, own=2.0)
    assert threads.refresh() == 2
    background[0] = False
    machine.run(cpu_threads.REFRESH_SECONDS, others=1.0, own=2.0)
    assert threads.refresh() == 7
    assert torch_module.calls == [2, 7]


def test_a_mac_without_efficiency_cores_has_no_ceiling():
    assert cpu_threads.background_ceiling(None, lambda: True)() is None
    assert cpu_threads.background_ceiling(4, lambda: False)() is None
    assert cpu_threads.background_ceiling(4, lambda: True)() == 4


@pytest.mark.skipif(sys.platform not in {"win32", "darwin"}, reason="psutil route")
def test_reads_this_computers_cpu_times_through_psutil():
    import psutil

    threads = cpu_threads.for_engine({})
    times = cpu_threads.psutil_reader(psutil, None)()

    assert isinstance(threads, CpuThreads)
    assert times is not None and times.busy > 0 and times.own > 0


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS background QoS")
def test_reads_whether_this_process_runs_in_background_qos():
    probe = "from localsr.core import cpu_threads; print(cpu_threads._darwin_in_background())"
    normal = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
    low = subprocess.run(
        ["/usr/sbin/taskpolicy", "-b", sys.executable, "-c", probe],
        capture_output=True,
        text=True,
    )

    assert (normal.stdout.strip(), low.stdout.strip()) == ("False", "True")
