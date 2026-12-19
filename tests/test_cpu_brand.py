"""The CPU's brand name (benchmark v4's CPU board and leaderboard groups name every CPU).

Windows reads the registry, Linux /proc/cpuinfo (ARM by its core part numbers), a Mac sysctl.
The engine and the leaderboard server clean the name the same way: no trademark marks, no
nominal clock, no "N-Core Processor" or "with Radeon Graphics" tail, single spaces."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from leaderboard_support.helpers import lb

from localsr.core import hardware

ROOT = Path(__file__).resolve().parents[1]
# Shared with the app's test (desktop/src/lib/benchmarkScore.test.ts).
CASES = json.loads((ROOT / "desktop/src/lib/cpu-names.fixture.json").read_text("utf-8"))["cases"]


@pytest.mark.parametrize(("raw", "clean"), CASES)
def test_cpu_names_are_cleaned_like_the_server_does(raw, clean):
    assert hardware.clean_cpu_name(raw) == clean
    assert lb.clean_cpu_name(raw) == clean
    # Cleaning a clean name changes nothing.
    assert hardware.clean_cpu_name(clean) == clean
    assert len(clean) <= 80 and clean == clean.strip() and "  " not in clean


X86_CPUINFO = """processor\t: 0
vendor_id\t: AuthenticAMD
model name\t: AMD Ryzen 9 7950X 16-Core Processor
flags\t\t: fpu avx2

processor\t: 1
vendor_id\t: AuthenticAMD
model name\t: AMD Ryzen 9 7950X 16-Core Processor
"""

ARM64_CPUINFO = """processor\t: 0
BogoMIPS\t: 108.00
CPU implementer\t: 0x41
CPU part\t: 0xd05

processor\t: 4
BogoMIPS\t: 108.00
CPU implementer\t: 0x41
CPU part\t: 0xd0b
"""

ARMV7_CPUINFO = """processor\t: 0
model name\t: ARMv7 Processor rev 4 (v7l)
CPU implementer\t: 0x41
CPU part\t: 0xc07

Hardware\t: BCM2835
"""


def test_linux_reads_the_model_name():
    assert hardware.linux_cpu_brand(X86_CPUINFO) == "AMD Ryzen 9 7950X 16-Core Processor"


def test_linux_arm_names_its_cores_by_part_number_big_cores_first():
    assert hardware.linux_cpu_brand(ARM64_CPUINFO) == "ARM Cortex-A76 + Cortex-A55"


def test_linux_arm_without_a_known_part_falls_back_to_the_soc():
    assert hardware.linux_cpu_brand(ARMV7_CPUINFO) == "BCM2835"
    assert hardware.linux_cpu_brand("processor\t: 0\n") is None


def test_windows_reads_the_processor_name_string(monkeypatch):
    opened = []

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def open_key(root, path):
        opened.append((root, path))
        return Key()

    fake = SimpleNamespace(
        HKEY_LOCAL_MACHINE="HKLM",
        OpenKey=open_key,
        QueryValueEx=lambda _key, name: (
            ("Intel(R) Core(TM) i5-8250U CPU @ 1.60GHz", 1)
            if name == "ProcessorNameString"
            else (None, 0)
        ),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    hardware.cpu_brand.cache_clear()
    try:
        assert hardware.cpu_brand() == "Intel Core i5-8250U"
        assert opened == [("HKLM", r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")]
    finally:
        hardware.cpu_brand.cache_clear()


def test_an_intel_mac_reads_sysctl(monkeypatch):
    calls = []

    def check_output(args, **_kwargs):
        calls.append(args)
        return "Intel(R) Core(TM) i9-9880H CPU @ 2.30GHz\n"

    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.subprocess, "check_output", check_output)
    hardware.cpu_brand.cache_clear()
    try:
        assert hardware.cpu_brand() == "Intel Core i9-9880H"
        assert calls == [["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"]]
    finally:
        hardware.cpu_brand.cache_clear()


def test_an_unreadable_brand_leaves_the_cpu_unnamed(monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("no sysctl")

    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.subprocess, "check_output", fail)
    hardware.cpu_brand.cache_clear()
    try:
        assert hardware.cpu_brand() is None
    finally:
        hardware.cpu_brand.cache_clear()


def test_the_capability_report_names_the_cpu(monkeypatch):
    gib = 1024**3
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * gib, 8 * gib))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda _total, _available: {})
    monkeypatch.setattr(hardware, "mps_usable", lambda: False)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        hardware.torch, "xpu", SimpleNamespace(is_available=lambda: False), raising=False
    )
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_detect_openvino", lambda *_args: None)
    monkeypatch.setattr(hardware, "_npu_hint", lambda: None)
    monkeypatch.setattr(hardware, "cpu_brand", lambda: "AMD Ryzen 9 7950X")
    cpu = next(d for d in hardware.get_capability_report()["devices"] if d["id"] == "cpu")
    # "CPU" stays the device's label in the app; the brand rides along like the Apple chip.
    assert cpu["name"] == "CPU"
    assert cpu["chip"] == "AMD Ryzen 9 7950X"
