"""oneDNN must stay off AMX on CPUs that advertise AMX without a tile palette.

GitHub's hosted Windows runners on Xeon Platinum 8573C (Azure Hyper-V) advertise AMX in
CPUID leaf 7 and XCR0 but report no palette in leaf 0x1D; oneDNN's AMX kernels then stop
every bfloat16 CPU matmul with 0xc000001d. See actions/runner-images#14483.
"""

import importlib
import platform
import sys

import pytest

from localsr.core import cpu_amx_guard as guard


def _fake_cpu(leaves, xcr0):
    def cpuid(leaf, subleaf=0):
        return leaves.get((leaf, subleaf), (0, 0, 0, 0))

    return lambda: (cpuid, xcr0)


# The register values the 8573C runner reports (actions/runner-images#14483).
EMR_RUNNER = {
    (0, 0): (0x20, 0, 0, 0),
    (1, 0): (0, 0, 0xFEFA3203, 0),
    (7, 0): (0, 0xF1BF2FB9, 0x1A415FE6, 0x23D14010),
    (0x1D, 0): (0, 0, 0, 0),
}
EMR_RUNNER_XCR0 = 0x600E7
# The same CPU with AMX working: palette 1 in leaf 0x1D.
REAL_AMX = {**EMR_RUNNER, (0x1D, 0): (1, 0, 0, 0)}
# i7-8550U (the Windows test laptop), read with read_cpu(): no AMX bit.
KABY_LAKE_R = {
    (0, 0): (0x16, 0x756E6547, 0x6C65746E, 0x49656E69),
    (1, 0): (0x806EA, 0x07100800, 0xFFFAF38F, 0xBFEBFBFF),
    (7, 0): (0, 0x009C67A9, 0, 0xBC000400),
}


@pytest.fixture
def no_cap(monkeypatch):
    # setenv first, so teardown also removes a cap that apply() sets during the test.
    for name in (guard.CAP_ENV, guard.LEGACY_CAP_ENV):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def test_amx_without_a_palette_caps_onednn_at_avx512_bf16(no_cap):
    import os

    assert guard.apply(_fake_cpu(EMR_RUNNER, EMR_RUNNER_XCR0)) == "AVX512_CORE_BF16"
    assert os.environ[guard.CAP_ENV] == "AVX512_CORE_BF16"


def test_a_cpu_too_old_for_leaf_1d_counts_as_without_a_palette(no_cap):
    old_max_leaf = {**EMR_RUNNER, (0, 0): (0x1C, 0, 0, 0)}
    assert guard.apply(_fake_cpu(old_max_leaf, EMR_RUNNER_XCR0)) == "AVX512_CORE_BF16"


@pytest.mark.parametrize(
    ("leaves", "xcr0"),
    [
        pytest.param(REAL_AMX, EMR_RUNNER_XCR0, id="working AMX keeps its kernels"),
        pytest.param(EMR_RUNNER, 0xE7, id="AMX state off in XCR0 is oneDNN's own fallback"),
        pytest.param(KABY_LAKE_R, 0x1F, id="no AMX at all"),
    ],
)
def test_other_cpus_are_left_alone(no_cap, leaves, xcr0):
    import os

    assert guard.apply(_fake_cpu(leaves, xcr0)) is None
    assert guard.CAP_ENV not in os.environ


@pytest.mark.parametrize("name", [guard.CAP_ENV, guard.LEGACY_CAP_ENV])
def test_a_cap_the_user_set_wins(no_cap, monkeypatch, name):
    import os

    monkeypatch.setenv(name, "AVX2")
    assert guard.apply(_fake_cpu(EMR_RUNNER, EMR_RUNNER_XCR0)) is None
    assert os.environ[name] == "AVX2"


def test_a_cpu_that_cant_be_read_changes_nothing(no_cap):
    import os

    def unreadable():
        raise OSError("VirtualAlloc failed")

    assert guard.apply(unreadable) is None
    assert guard.apply(lambda: None) is None
    assert guard.CAP_ENV not in os.environ


def test_importing_localsr_applies_the_cap_before_any_model_code(no_cap, monkeypatch):
    import os

    import localsr

    monkeypatch.setattr(guard, "read_cpu", _fake_cpu(EMR_RUNNER, EMR_RUNNER_XCR0))
    importlib.reload(localsr)
    assert os.environ.get(guard.CAP_ENV) == "AVX512_CORE_BF16"


@pytest.mark.skipif(
    sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"},
    reason="CPUID is read only on x86-64 Windows",
)
def test_cpuid_reads_this_cpu():
    cpu = guard.read_cpu()
    assert cpu is not None
    cpuid, xcr0 = cpu
    max_leaf, ebx, ecx, edx = cpuid(0, 0)
    vendor = b"".join(r.to_bytes(4, "little") for r in (ebx, edx, ecx))
    assert max_leaf >= 7
    assert vendor in {b"GenuineIntel", b"AuthenticAMD"}
    # x87, SSE and AVX state: every CPU and Windows build torch 2.15 runs on enables them.
    assert xcr0 & 0b111 == 0b111


@pytest.mark.parametrize(
    ("system", "machine"), [("linux", "x86_64"), ("darwin", "x86_64"), ("win32", "ARM64")]
)
def test_cpuid_is_read_only_on_x86_64_windows(monkeypatch, system, machine):
    monkeypatch.setattr(guard.sys, "platform", system)
    monkeypatch.setattr(guard.platform, "machine", lambda: machine)
    assert guard.read_cpu() is None
