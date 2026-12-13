"""The engine's PyTorch thread count on Linux, from the other work on the CPUs."""

import sys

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
