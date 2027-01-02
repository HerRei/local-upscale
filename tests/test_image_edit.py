from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from localsr.core import image_edit
from localsr.core.edit_memory import (
    GIB,
    EditMemory,
    EditPlan,
    check_edit_pressure,
    is_kandinsky_i2i,
    plan_edit,
    reserve_for,
)
from localsr.protocol.messages import EditJobRequest
from localsr.worker import edit_guard


def model(quant="Q2_K", family="qwen-image-edit-2511"):
    return next(
        m for m in image_edit.edit_catalog() if m["family"] == family and m["quantization"] == quant
    )


MAC_TIERS = (16, 24, 32, 36, 48, 64)
GPU_TIERS = (4, 6, 8, 12, 16, 20, 24, 32)


@pytest.mark.parametrize("selected", image_edit.edit_catalog(), ids=lambda m: m["model_id"])
def test_mac_profiles_admit_at_their_tier_and_refuse_below_it(selected):
    capacity = selected["min_unified_memory_gb"]
    memory = EditMemory(capacity * GIB, int(capacity * 0.70 * GIB), unified=True)
    plan = plan_edit(selected, memory)
    assert plan.required_ram + plan.reserve_ram <= memory.free_ram
    assert plan.reserve_ram >= 2 * GIB
    assert plan.gpu_budget <= memory.total_ram * 0.60
    assert plan.process_limit >= plan.required_ram
    assert plan.max_dimension == 512
    smaller = [tier for tier in MAC_TIERS if tier < capacity]
    if smaller:
        requirement = (
            f"{capacity} GB of unified memory"
            if is_kandinsky_i2i(selected)
            else f"{capacity} GB of memory on this Mac"
        )
        with pytest.raises(MemoryError, match=requirement):
            plan_edit(selected, EditMemory(smaller[-1] * GIB, smaller[-1] * GIB, unified=True))


@pytest.mark.parametrize("capacity,limit", [(24, 512), (36, 768), (48, 1024), (64, 1024)])
def test_mac_edit_size_grows_with_unified_memory(capacity, limit):
    memory = EditMemory(capacity * GIB, int(capacity * 0.85 * GIB), unified=True)
    assert plan_edit(model("Q2_K"), memory, 1024).max_dimension == limit


def test_mac_tiers_are_sensible_for_the_bigger_models():
    tiers = {m["model_id"]: m["min_unified_memory_gb"] for m in image_edit.edit_catalog()}
    assert tiers["qwen_edit_2511_q8_0"] <= 48, "a 48 GB Mac holds the 26 GiB Q8 bundle"
    assert tiers["qwen_edit_2511_q4_k_m"] <= 32, "common 32 GB Macs get a Q4 editor"
    assert tiers["flux2_klein_4b_q8_0"] == 16
    assert tiers["mage_flow_edit_turbo_q6_k"] == 16
    # Measured on a 16 GB M1 Pro at 512 px: 7.31 GiB at 40 steps, 9.00 GiB with Lightning.
    assert tiers["qwen_edit_2511_q2_k"] == 16, "the measured 2-bit Qwen editor fits 16 GB Macs"
    assert tiers["qwen_edit_2511_q3_k_s"] == 24, "the unmeasured 3-bit editor keeps its estimate"


@pytest.mark.parametrize(
    "selected",
    # A CPU-only bundle uses no VRAM (test_mage_beside_a_dedicated_gpu_...).
    [m for m in image_edit.edit_catalog() if not m.get("cpu_only")],
    ids=lambda m: m["model_id"],
)
def test_gpu_profiles_allow_driver_overhead_and_keep_vram_reserve(selected):
    capacity = selected["min_vram_gb"]
    memory = EditMemory(
        64 * GIB, 60 * GIB, gpu_total=capacity * GIB - 32 * 1024**2, gpu_free=(capacity - 1) * GIB
    )
    plan = plan_edit(selected, memory, 1024)
    if is_kandinsky_i2i(selected):
        # The plan envelope already includes headroom. The catalog still publishes
        # the resident tier while the loader admits streaming by driver free memory.
        assert plan.gpu_budget == memory.gpu_free
        assert plan.kandinsky_memory_plan == "resident"
        assert plan.max_dimension == 1024
        smaller = replace(memory, gpu_total=8 * GIB, gpu_free=int(7.2 * GIB))
        streamed = plan_edit(selected, smaller, 1024)
        assert streamed.kandinsky_memory_plan == "stream_banded"
        assert streamed.gpu_budget == smaller.gpu_free
        assert streamed.max_dimension == plan.max_dimension
        return
    gpu_reserve = max(1 * GIB, int(memory.gpu_total * 0.08))
    min_budget = 4 * GIB if capacity >= 8 else int(memory.gpu_total * 0.50)
    assert min_budget <= plan.gpu_budget <= memory.gpu_free - gpu_reserve
    assert plan.max_dimension in (512, 768, 1024)
    smaller = [tier for tier in GPU_TIERS if tier < capacity]
    if smaller:
        with pytest.raises(MemoryError, match=f"Needs {capacity} GB GPU"):
            plan_edit(
                selected,
                EditMemory(
                    64 * GIB, 60 * GIB, gpu_total=smaller[-1] * GIB, gpu_free=smaller[-1] * GIB
                ),
            )


def test_advertised_total_ram_does_not_authorize_loading_on_a_busy_mac(monkeypatch):
    memory = EditMemory(26 * GIB, 9 * GIB, unified=True)
    monkeypatch.setattr(
        image_edit, "check_runtime", lambda _: pytest.fail("Runtime must not start")
    )
    request = {"model_id": model()["model_id"], "prompt": "Change the background.", "device": "mps"}
    with pytest.raises(MemoryError, match="GB is free now"):
        image_edit.run_edit_job(
            request, threading.Event(), lambda _: None, sampler=lambda _: memory
        )


# Measured on the 16 GB M1 Pro (2026-10-08) with other apps open: psutil reported
# 5.5 GiB available while macOS reported 71% free; the FLUX.2 klein 4B Q4_0 edit at
# 512 px ran in 128 s with a 2.6 GiB footprint, no pressure and no swap, and the
# free level bottomed out at 40% (psutil: 3.2 GiB).
BUSY_16GB_MAC = EditMemory(
    16 * GIB,
    int(5.5 * GIB),
    int(0.34 * GIB),
    unified=True,
    pressure="low",
    obtainable_ram=16 * GIB * 71 // 100,
)


def test_busy_16gb_mac_admits_flux_klein_when_macos_reports_it_free():
    plan = plan_edit(model("Q4_0", "flux2-klein-4b"), BUSY_16GB_MAC)
    assert plan.reserve_ram == 2 * GIB
    assert plan.gpu_budget == plan.required_ram
    # Without the macOS free level, psutil's figure alone stays conservative.
    with pytest.raises(MemoryError, match="GB is free now"):
        plan_edit(model("Q4_0", "flux2-klein-4b"), replace(BUSY_16GB_MAC, obtainable_ram=None))


def test_measured_flux_klein_run_does_not_trip_the_supervisor():
    plan = plan_edit(model("Q4_0", "flux2-klein-4b"), BUSY_16GB_MAC)
    lowest = replace(
        BUSY_16GB_MAC, available_ram=int(3.16 * GIB), obtainable_ram=16 * GIB * 40 // 100
    )
    check_edit_pressure(lowest, plan, BUSY_16GB_MAC.swap_used, int(2.57 * GIB))


def test_host_memory_reads_the_macos_free_level(monkeypatch):
    from localsr.core import edit_memory, hardware

    monkeypatch.setattr(hardware, "macos_vm_pressure_level", lambda: 2)
    monkeypatch.setattr(hardware, "macos_obtainable_memory", lambda: 7 * GIB)
    memory = edit_memory.read_host_memory(unified=True)
    assert memory.pressure == "warning"
    assert memory.obtainable_ram == 7 * GIB == memory.free_ram

    monkeypatch.setattr(hardware, "macos_vm_pressure_level", lambda: None)
    monkeypatch.setattr(hardware, "macos_obtainable_memory", lambda: None)
    memory = edit_memory.read_host_memory(unified=True)
    assert memory.pressure == "unknown"
    assert memory.obtainable_ram is None and memory.free_ram == memory.available_ram


@pytest.mark.parametrize("ram_gb,expected_ceiling_gb", [(8, 3), (16, 6), (32, 12), (64, 24)])
def test_unified_edit_memory_shares_hardware_obtainable_and_scaled_swap_ceiling(
    monkeypatch, ram_gb, expected_ceiling_gb
):
    from types import SimpleNamespace

    import psutil

    from localsr.core import edit_memory, hardware

    total = ram_gb * GIB
    reclaimable = total // 4
    app_bytes = total // 2
    swap_used = 2 * GIB
    expected = hardware.macos_obtainable(
        reclaimable=reclaimable,
        app_bytes=app_bytes,
        swap_used=swap_used,
        pressure_level=1,
        disk_free=80 * GIB,
        total_ram=total,
    )
    assert hardware.macos_swap_ceiling(total) == expected_ceiling_gb * GIB
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(total=total, available=reclaimable),
    )
    monkeypatch.setattr(psutil, "swap_memory", lambda: SimpleNamespace(used=swap_used))
    monkeypatch.setattr(hardware, "macos_vm_pressure_level", lambda: 1)
    monkeypatch.setattr(hardware, "macos_obtainable_memory", lambda: expected)
    memory = edit_memory.read_host_memory(unified=True)
    assert memory.pressure == "low"
    assert memory.free_ram == expected > reclaimable


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sysctl")
def test_sysctl_reads_the_real_free_level():
    from localsr.core import hardware

    assert hardware.macos_vm_pressure_level() in {1, 2, 4}
    obtainable = hardware.macos_obtainable_memory()
    assert obtainable is not None and obtainable > 0


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS footprint")
def test_supervisor_measures_the_macos_footprint(tmp_path):
    """Reads a small child that holds a known 192 MiB of private memory plus 96 MiB of mapped
    file pages (counted in RSS, not in the footprint), and compares the supervisor's reading
    with the OS's own ``footprint`` taken at the same moment. The test process itself is far
    too big and busy to measure twice: its footprint moves between the two readings."""
    import psutil

    private = 192 * 1024**2
    mapped_file = tmp_path / "mapped.bin"
    mapped_file.write_bytes(b"\x07" * (96 * 1024**2))
    program = (
        "import mmap, sys, time\n"
        f"held = bytearray(b'\\x01') * {private}\n"
        f"handle = open({str(mapped_file)!r}, 'rb')\n"
        "view = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)\n"
        "total = sum(view[offset] for offset in range(0, len(view), 4096))\n"
        "print('holding', total, flush=True)\n"
        "time.sleep(120)\n"
    )
    child = subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().startswith("holding")
        process = psutil.Process(child.pid)
        actual = edit_guard.process_memory(process)
        report = subprocess.check_output(
            ["/usr/bin/footprint", "--noCategories", "-f", "bytes", str(child.pid)], text=True
        )
        match = re.search(r"^\s*phys_footprint:\s*(\d+) B", report, re.MULTILINE)
        assert match is not None
        reference = int(match.group(1))
        # The private memory is counted, and a few MiB of interpreter drift is the only slack.
        assert reference >= private
        assert abs(actual - reference) <= 8 * 1024**2, (actual, reference)
        # The mapped file pages (RSS only) are not part of the reading.
        assert actual < private + 80 * 1024**2, (actual, process.memory_info().rss)
    finally:
        child.kill()
        child.wait()


@pytest.mark.parametrize(
    "memory",
    [
        EditMemory(24 * GIB, 23 * GIB, unified=True, pressure="critical"),
        EditMemory(64 * GIB, 60 * GIB, gpu_total=16 * GIB, gpu_free=3 * GIB),
    ],
)
def test_pressure_or_busy_gpu_refuses_loading(memory):
    with pytest.raises(MemoryError):
        plan_edit(model(), memory)


MAC_PLAN = EditPlan(16 * GIB, 2 * GIB, 10 * GIB, 512, 16 * GIB)
MAC_RUNNING = EditMemory(16 * GIB, 4 * GIB, 0, unified=True, pressure="low", obtainable_ram=6 * GIB)


@pytest.mark.parametrize(
    "change,used,warning_seconds,critical_samples,reason",
    [
        ({"pressure": "critical"}, 0, 1.0, 2, "critical memory pressure"),
        ({"swap_used": int(8.5 * GIB)}, 0, 0.0, 0, "swapped 8.5 GiB to disk, more than half"),
        (
            {"swap_used": 3 * GIB, "disk_free": 6_000_000_000, "disk_reserve": 8_000_000_000},
            0,
            0.0,
            0,
            "only 6.0 GB of disk space was free",
        ),
        ({"pressure": "warning", "swap_used": int(2.5 * GIB)}, 0, 90.0, 0, "stayed high for 90 s"),
        ({}, 17 * GIB, 0.0, 0, "more than its 16.0 GiB limit"),
    ],
)
def test_mac_supervisor_stops_only_when_the_system_is_in_trouble(
    change, used, warning_seconds, critical_samples, reason
):
    with pytest.raises(MemoryError, match=reason):
        check_edit_pressure(
            replace(MAC_RUNNING, **change),
            MAC_PLAN,
            0,
            used,
            warning_seconds=warning_seconds,
            critical_samples=critical_samples,
        )


@pytest.mark.parametrize(
    "change,warning_seconds,critical_samples",
    [
        # Compression and some swap are how a unified-memory Mac makes room.
        ({"pressure": "warning"}, 120.0, 0),
        ({"swap_used": GIB}, 0.0, 0),
        # The owner's 16 GB Mac: a model load pushed 2.2 GiB of other apps to swap.
        ({"pressure": "warning", "swap_used": int(2.2 * GIB)}, 40.0, 0),
        ({"pressure": "warning", "swap_used": 3 * GIB}, 89.0, 0),
        ({"swap_used": 3 * GIB, "disk_free": 9_000_000_000, "disk_reserve": 8_000_000_000}, 0.0, 0),
        ({"pressure": "critical"}, 0.0, 1),
        ({"obtainable_ram": GIB // 2, "available_ram": GIB // 4}, 0.0, 0),
    ],
)
def test_mac_supervisor_lets_macos_compress_and_swap_a_little(
    change, warning_seconds, critical_samples
):
    check_edit_pressure(
        replace(MAC_RUNNING, **change),
        MAC_PLAN,
        0,
        4 * GIB,
        warning_seconds=warning_seconds,
        critical_samples=critical_samples,
    )


def test_mac_swap_bound_is_half_of_memory_but_at_least_4_gib():
    big = EditMemory(64 * GIB, 8 * GIB, 0, unified=True, pressure="low", obtainable_ram=8 * GIB)
    plan = EditPlan(16 * GIB, 2 * GIB, 10 * GIB, 512, 16 * GIB)
    check_edit_pressure(replace(big, swap_used=31 * GIB), plan, 0, 0)
    with pytest.raises(MemoryError, match="swapped 33.0 GiB"):
        check_edit_pressure(replace(big, swap_used=33 * GIB), plan, 0, 0)
    small = EditMemory(4 * GIB, GIB, 0, unified=True, pressure="low", obtainable_ram=GIB)
    check_edit_pressure(replace(small, swap_used=3 * GIB), plan, 0, 0)
    with pytest.raises(MemoryError, match="swapped 5.0 GiB"):
        check_edit_pressure(replace(small, swap_used=5 * GIB), plan, 0, 0)


def test_sustained_warning_counts_swap_growth_inside_the_warning_period():
    warm = replace(MAC_RUNNING, pressure="warning", swap_used=3 * GIB)
    # Swap grew a lot before the warning began and only 0.5 GiB since: not thrashing.
    check_edit_pressure(warm, MAC_PLAN, 0, 0, warning_seconds=200.0, warning_swap=int(2.5 * GIB))


def test_host_memory_reads_system_disk_room(monkeypatch):
    from localsr.core import disk_space, edit_memory

    volume = disk_space.Volume(1, 5_000_000_000, 100_000_000_000, True)
    monkeypatch.setattr(disk_space, "volume_of", lambda folder: volume)
    memory = edit_memory.read_host_memory(unified=True)
    assert memory.disk_free == 5_000_000_000
    assert memory.disk_reserve == disk_space.reserve_for(volume)
    assert edit_memory.read_host_memory(unified=False).disk_free == 0


@pytest.mark.parametrize(
    "change",
    [{"available_ram": 2 * GIB}, {"pressure": "warning"}],
)
def test_gpu_host_supervisor_keeps_its_reserve(change):
    initial = EditMemory(64 * GIB, 60 * GIB, gpu_total=16 * GIB, gpu_free=12 * GIB)
    plan = EditPlan(16 * GIB, 4 * GIB, 10 * GIB, 512, 16 * GIB)
    with pytest.raises(MemoryError, match="protect system memory"):
        check_edit_pressure(replace(initial, **change), plan, 0, 0)


# Two stops on a Linux PC (Fedora 44, 8 GB zram at swappiness 60, 16 GB RX 9060 XT,
# Qwen Image Edit 2511 Q4_K_M at 512 px, sd-cli RSS 17.7 GiB, mostly mapped weights):
# "the system swapped 0.5 GiB" while 18 GiB and more was still available, after a cold
# page cache and beside an app using 9-10 GB. The same edit then finished in 27 s.
GPU_HOST = EditMemory(64 * GIB, 18 * GIB, 0, gpu_total=16 * GIB, gpu_free=12 * GIB)
GPU_PLAN = EditPlan(16 * GIB, reserve_for(64 * GIB), 10 * GIB, 512, 22 * GIB)


@pytest.mark.parametrize(
    "change",
    [
        {"swap_used": int(0.6 * GIB), "compressed_swap": int(0.6 * GIB)},
        {"swap_used": int(0.6 * GIB)},
        {"swap_used": 3 * GIB},
    ],
    ids=["zram", "disk", "disk-3-gib"],
)
def test_gpu_host_lets_the_system_swap_cold_pages_while_memory_is_available(change):
    check_edit_pressure(replace(GPU_HOST, **change), GPU_PLAN, 0, int(17.7 * GIB))


@pytest.mark.parametrize(
    "change,tight_swap",
    [
        # Within two reserves of the stop line, but the swap that grew is compressed RAM.
        ({"available_ram": 10 * GIB, "swap_used": 3 * GIB, "compressed_swap": 3 * GIB}, 0),
        # Only 0.4 GiB went to disk since memory became tight.
        ({"available_ram": 10 * GIB, "swap_used": 3 * GIB}, int(2.6 * GIB)),
        # Not tight: the swap that grew earlier does not count.
        ({"available_ram": 13 * GIB, "swap_used": 3 * GIB}, None),
    ],
)
def test_gpu_host_counts_only_disk_swap_while_memory_is_tight(change, tight_swap):
    check_edit_pressure(replace(GPU_HOST, **change), GPU_PLAN, 0, 0, tight_swap=tight_swap)


def test_gpu_host_stops_when_it_swaps_to_disk_with_little_memory_available():
    memory = replace(GPU_HOST, available_ram=10 * GIB, swap_used=int(1.5 * GIB))
    with pytest.raises(
        MemoryError,
        match=r"swapped 1\.0 GiB to disk while only 10\.0 GiB of memory was available",
    ):
        check_edit_pressure(memory, GPU_PLAN, 0, 0, tight_swap=GIB // 2)


@pytest.mark.parametrize(
    "stall,seconds,stops",
    [(35.0, 12.0, True), (35.0, 4.0, False), (15.0, 60.0, False), (None, 60.0, False)],
)
def test_gpu_host_stops_when_linux_reports_a_sustained_memory_stall(stall, seconds, stops):
    memory = replace(GPU_HOST, memory_stall=stall)
    if not stops:
        check_edit_pressure(memory, GPU_PLAN, 0, 0, stall_seconds=seconds)
        return
    with pytest.raises(MemoryError, match="waited for memory 35% of the time for 12 s"):
        check_edit_pressure(memory, GPU_PLAN, 0, 0, stall_seconds=seconds)


def test_windows_host_stops_on_low_available_memory_and_page_file_growth_only_when_tight():
    # psutil on Windows: available is free and standby RAM, swap is page file use; Windows
    # reports neither zram nor PSI.
    windows = EditMemory(32 * GIB, 20 * GIB, int(1.2 * GIB), gpu_total=16 * GIB, gpu_free=12 * GIB)
    plan = EditPlan(8 * GIB, reserve_for(32 * GIB), 10 * GIB, 512, 16 * GIB)
    with pytest.raises(MemoryError, match=r"only 3\.0 GiB of memory was left"):
        check_edit_pressure(replace(windows, available_ram=3 * GIB), plan, int(1.2 * GIB), 0)
    check_edit_pressure(replace(windows, swap_used=3 * GIB), plan, int(1.2 * GIB), 0)
    with pytest.raises(MemoryError, match=r"swapped 1\.0 GiB to disk while only 6\.0 GiB"):
        check_edit_pressure(
            replace(windows, available_ram=6 * GIB, swap_used=int(2.2 * GIB)),
            plan,
            int(1.2 * GIB),
            0,
            tight_swap=int(1.2 * GIB),
        )


PROC_SWAPS = (
    "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
    "/dev/zram0                              partition\t8388604\t\t614400\t\t100\n"
    "/var/swap\\040file                       file\t\t4194300\t\t2048\t\t-2\n"
)
PROC_PRESSURE = (
    "some avg10=3.10 avg60=1.00 avg300=0.20 total=123456\n"
    "full avg10=1.25 avg60=0.50 avg300=0.10 total=45678\n"
)


def test_linux_snapshot_reads_zram_swap_and_the_memory_stall(monkeypatch, tmp_path):
    from localsr.core import edit_memory

    swaps, pressure = tmp_path / "swaps", tmp_path / "memory"
    swaps.write_text(PROC_SWAPS)
    pressure.write_text(PROC_PRESSURE)
    monkeypatch.setattr(edit_memory, "PROC_SWAPS", swaps)
    monkeypatch.setattr(edit_memory, "PROC_MEMORY_PRESSURE", pressure)
    monkeypatch.setattr(edit_memory.sys, "platform", "linux")
    memory = edit_memory.read_host_memory(unified=False)
    assert memory.compressed_swap == 614400 * 1024
    assert memory.memory_stall == 1.25
    # Kernels without PSI (or booted with psi=0) have no pressure file.
    swaps.unlink()
    pressure.unlink()
    memory = edit_memory.read_host_memory(unified=False)
    assert memory.compressed_swap == 0 and memory.memory_stall is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc")
def test_linux_snapshot_reads_the_real_kernel_files():
    from localsr.core import edit_memory

    memory = edit_memory.read_host_memory(unified=False)
    assert 0 <= memory.compressed_swap
    assert memory.memory_stall is None or 0.0 <= memory.memory_stall <= 100.0


def test_mac_admission_accepts_warning_pressure_but_not_critical():
    plan_edit(model("Q4_0", "flux2-klein-4b"), replace(BUSY_16GB_MAC, pressure="warning"))
    with pytest.raises(MemoryError, match="pressure"):
        plan_edit(model("Q4_0", "flux2-klein-4b"), replace(BUSY_16GB_MAC, pressure="critical"))


def test_bundle_verification_is_streamed_and_rejects_corruption(tmp_path):
    import hashlib

    content = b"small fixture, not model weights"
    (tmp_path / "test.gguf").write_bytes(content)
    bundle = {
        "files": [
            {
                "role": "diffusion",
                "filename": "test.gguf",
                "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        ]
    }
    assert (
        image_edit.verify_bundle(bundle, tmp_path, threading.Event())["diffusion"].name
        == "test.gguf"
    )
    bundle["files"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="checksum failed"):
        image_edit.verify_bundle(bundle, tmp_path, threading.Event())
    event = threading.Event()
    event.set()
    with pytest.raises(InterruptedError):
        image_edit.verify_bundle(bundle, tmp_path, event)


def _forget_verified_files():
    from localsr.core import model_catalog

    with model_catalog._VERIFIED_HASHES_LOCK:
        model_catalog._VERIFIED_FILE_HASHES.clear()


@pytest.fixture
def bundle_files(tmp_path, monkeypatch):
    """A one-file bundle that counts reads, with a clock far enough ahead for caching to apply."""
    import hashlib
    import time

    _forget_verified_files()
    real_ns = time.time_ns
    monkeypatch.setattr(image_edit.time, "time_ns", lambda: real_ns() + 3600 * 10**9)
    reads = []
    real_open = Path.open

    def counting_open(self, *args, **kwargs):
        if self.suffix == ".gguf" and args[:1] == ("rb",):
            reads.append(self)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counting_open)

    def write(content: bytes, sha256: str | None = None):
        (tmp_path / "test.gguf").write_bytes(content)
        return {
            "files": [
                {
                    "role": "diffusion",
                    "filename": "test.gguf",
                    "size_bytes": len(content),
                    "sha256": sha256 or hashlib.sha256(content).hexdigest(),
                }
            ]
        }

    yield write, reads
    _forget_verified_files()


def test_second_bundle_verification_does_not_reread_unchanged_files(bundle_files, tmp_path):
    write, reads = bundle_files
    bundle = write(b"model bytes")
    first, second = [], []
    image_edit.verify_bundle(bundle, tmp_path, threading.Event(), first.append)
    assert len(reads) == 1
    paths = image_edit.verify_bundle(bundle, tmp_path, threading.Event(), second.append)
    assert len(reads) == 1
    assert paths["diffusion"].name == "test.gguf"
    assert first[-1] == second[-1] == 1.0
    event = threading.Event()
    event.set()
    with pytest.raises(InterruptedError):
        image_edit.verify_bundle(bundle, tmp_path, event)


def test_concurrent_bundle_verification_hashes_a_file_once(bundle_files, tmp_path, monkeypatch):
    """Two threads verifying one file read it once, and both get the same verdict."""
    from localsr.core import model_catalog

    write, reads = bundle_files
    bundle = write(b"model bytes")
    started = threading.Event()
    release = threading.Event()
    real_sha256 = model_catalog.file_sha256

    def slow_sha256(path, *args, **kwargs):
        started.set()
        assert release.wait(10)
        return real_sha256(path, *args, **kwargs)

    monkeypatch.setattr(model_catalog, "file_sha256", slow_sha256)
    results, errors = [], []

    def verify():
        try:
            results.append(image_edit.verify_bundle(bundle, tmp_path, threading.Event()))
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    first = threading.Thread(target=verify)
    first.start()
    assert started.wait(10)
    second = threading.Thread(target=verify)
    second.start()
    second.join(0.5)
    assert second.is_alive(), "the second caller should wait for the first hash"
    release.set()
    first.join(10)
    second.join(10)
    assert not errors and len(results) == 2
    assert results[0] == results[1]
    assert len(reads) == 1


def test_a_waiting_verification_can_be_cancelled(bundle_files, tmp_path, monkeypatch):
    from localsr.core import model_catalog

    write, _reads = bundle_files
    bundle = write(b"model bytes")
    started, release = threading.Event(), threading.Event()
    real_sha256 = model_catalog.file_sha256

    def slow_sha256(path, *args, **kwargs):
        started.set()
        assert release.wait(10)
        return real_sha256(path, *args, **kwargs)

    monkeypatch.setattr(model_catalog, "file_sha256", slow_sha256)
    holder = threading.Thread(
        target=image_edit.verify_bundle, args=(bundle, tmp_path, threading.Event())
    )
    holder.start()
    assert started.wait(10)
    cancel = threading.Event()
    outcome = []

    def waiting():
        try:
            image_edit.verify_bundle(bundle, tmp_path, cancel)
        except InterruptedError as error:
            outcome.append(error)

    waiter = threading.Thread(target=waiting)
    waiter.start()
    cancel.set()
    waiter.join(5)
    assert not waiter.is_alive() and outcome
    release.set()
    holder.join(10)


def test_changed_mtime_or_size_hashes_again(bundle_files, tmp_path):
    import os

    write, reads = bundle_files
    bundle = write(b"model bytes")
    image_edit.verify_bundle(bundle, tmp_path, threading.Event())
    stat = (tmp_path / "test.gguf").stat()
    os.utime(tmp_path / "test.gguf", ns=(stat.st_atime_ns, stat.st_mtime_ns - 5 * 10**9))
    image_edit.verify_bundle(bundle, tmp_path, threading.Event())
    assert len(reads) == 2
    image_edit.verify_bundle(bundle, tmp_path, threading.Event())
    assert len(reads) == 2
    bundle = write(b"longer model bytes")
    image_edit.verify_bundle(bundle, tmp_path, threading.Event())
    assert len(reads) == 3


def test_failed_bundle_verification_is_not_cached(bundle_files, tmp_path):
    write, reads = bundle_files
    bundle = write(b"model bytes", sha256="0" * 64)
    for attempt in (1, 2):
        with pytest.raises(ValueError, match="checksum failed"):
            image_edit.verify_bundle(bundle, tmp_path, threading.Event())
        assert len(reads) == attempt
    # A cached pass must not hide a different expected checksum either.
    bundle = write(b"model bytes")
    image_edit.verify_bundle(bundle, tmp_path, threading.Event())
    bundle["files"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="checksum failed"):
        image_edit.verify_bundle(bundle, tmp_path, threading.Event())
    # A size mismatch still fails before any read.
    reads.clear()
    bundle["files"][0]["size_bytes"] += 1
    with pytest.raises(FileNotFoundError):
        image_edit.verify_bundle(bundle, tmp_path, threading.Event())
    assert not reads


@pytest.mark.parametrize(
    "family, quant,gpu,backend",
    [
        ("qwen-image-edit-2511", "Q2_K", "mps", "MPS"),
        ("qwen-image-edit-2511", "Q4_K_M", "cuda:0", "CUDA"),
        ("qwen-image-edit-2511", "Q2_K", "cuda:1", "VULKAN"),
        ("flux2-klein-4b", "Q4_0", "mps", "MPS"),
        ("mage-flow-edit-turbo", "Q6_K", "mps", "MPS"),
        ("mage-flow-edit-turbo", "Q6_K", "cuda:0", "CUDA"),
    ],
)
def test_native_command_preserves_quantization_and_model_specific_configuration(
    family, quant, gpu, backend
):
    selected = model(quant, family)
    files = {file["role"]: Path("/model files") / file["filename"] for file in selected["files"]}
    prompt = "Change the sign to '$5' $(echo untouched)."
    plan = EditPlan(16 * GIB, 4 * GIB, 6 * GIB, 512, 16 * GIB)
    command = image_edit.build_edit_command(
        "/runtime/sd-cli",
        selected,
        files,
        "reference.png",
        "output.png",
        prompt,
        plan,
        gpu,
        40,
        42,
        (512, 384),
        backend=backend,
    )
    assert command[command.index("-p") + 1] == prompt
    assert "--type" not in command  # Never expand a GGUF bundle into float weights.
    assert "--disable-prefetch" in command and "--mmap" in command
    assert command[command.index("--max-vram") + 1] == "6.00"
    if family == "mage-flow-edit-turbo":
        assert command[command.index("--backend") + 1] == "cpu"
        expected_threads = image_edit.cpu_edit_threads()
        if expected_threads is None:
            assert "--threads" not in command
        else:
            assert command[command.index("--threads") + 1] == str(expected_threads)
    else:
        assert command[command.index("--backend") + 1].startswith(
            {"MPS": "diffusion=MTL0", "CUDA": "diffusion=CUDA0", "VULKAN": "diffusion=Vulkan1"}[
                backend
            ]
        )
        assert "--threads" not in command
    if family == "flux2-klein-4b":
        # Distilled: guidance 1, no vision projector, no model arguments.
        assert "--model-args" not in command and "--llm_vision" not in command
        assert command[command.index("--cfg-scale") + 1] == "1"
        assert selected["default_steps"] == 4
    elif family == "mage-flow-edit-turbo":
        # Distilled 4-step editor with Qwen3-VL vision conditioning and automatic preset.
        assert "--llm_vision" in command and "--model-args" not in command
        assert command[command.index("--cfg-scale") + 1] == "1"
        assert selected["default_steps"] == 4
    else:
        assert "--llm_vision" in command
        assert command[command.index("--model-args") + 1] == (
            "qwen_image_zero_cond_t=true"
            if family.endswith("2511")
            else "qwen_image_2_1_prefix_cache=false"
        )


def test_dimensions_are_aligned_bounded_and_never_upscale_a_reference():
    assert image_edit.edit_dimensions(4000, 3000, 512) == (512, 384)
    assert image_edit.edit_dimensions(320, 96, 1024) == (320, 96)


def test_vulkan_mapping_uses_card_identity_not_torch_index():
    listing = "Vulkan0\tIntel Arc A770\nVulkan1\tNVIDIA GeForce RTX 4080\nCPU\tCPU\n"
    assert image_edit.match_vulkan_device(listing, "NVIDIA GeForce RTX 4080") == "Vulkan1"
    assert (
        image_edit.match_vulkan_device(
            "Vulkan0\tAMD Radeon RX 9060 XT (RADV GFX1200)\n", "AMD Radeon RX 9060 XT"
        )
        == "Vulkan0"
    )


@pytest.mark.parametrize(
    "listing",
    [
        "Vulkan0\tIntel Arc A770\n",
        "Vulkan0\tNVIDIA GeForce RTX 4080 SUPER\n",
        "Vulkan0\tNVIDIA GeForce RTX 4080\nVulkan1\tNVIDIA GeForce RTX 4080\n",
    ],
)
def test_vulkan_mapping_refuses_wrong_or_ambiguous_gpu(listing):
    with pytest.raises(ValueError, match="uniquely identify"):
        image_edit.match_vulkan_device(listing, "NVIDIA GeForce RTX 4080")


@pytest.mark.parametrize(
    ("listing", "selected"),
    [
        # Issue #131: a Radeon 780M laptop, named generically on one side.
        ("Vulkan0\tAMD Radeon 780M (RADV PHOENIX)\n", "AMD Radeon Graphics"),
        ("Vulkan0\tAMD Radeon Graphics (RADV GFX1103_R1)\n", "AMD Radeon 780M"),
        # Mesa's software renderer is not a second GPU.
        (
            "Vulkan0\tAMD Radeon 780M (RADV PHOENIX)\nVulkan1\tllvmpipe (LLVM 17.0.6, 256 bits)\n",
            "AMD Radeon Graphics",
        ),
    ],
)
def test_vulkan_mapping_takes_the_only_gpu_when_one_name_is_generic(listing, selected):
    assert image_edit.match_vulkan_device(listing, selected) == "Vulkan0"


def test_vulkan_mapping_follows_gpus_narrowed_with_ggml_vk_visible_devices():
    listing = "Vulkan0\tAMD Radeon RX 7600 (RADV NAVI33)\n"
    with pytest.raises(ValueError, match="uniquely identify"):
        image_edit.match_vulkan_device(listing, "AMD Radeon RX 7900 XTX")
    assert (
        image_edit.match_vulkan_device(listing, "AMD Radeon RX 7900 XTX", visible_devices_set=True)
        == "Vulkan0"
    )


@pytest.mark.parametrize(
    "listing",
    [
        # Another vendor is never taken for a generic name.
        "Vulkan0\tIntel(R) Iris(R) Xe Graphics (TGL GT2)\n",
        # Two AMD GPUs: the generic name does not say which.
        "Vulkan0\tAMD Radeon 780M (RADV PHOENIX)\nVulkan1\tAMD Radeon RX 7600 (RADV NAVI33)\n",
    ],
)
def test_vulkan_mapping_still_refuses_a_gpu_it_cannot_tell_apart(listing):
    with pytest.raises(ValueError, match="Vulkan lists: 0: ") as error:
        image_edit.match_vulkan_device(listing, "AMD Radeon Graphics")
    assert "GGML_VK_VISIBLE_DEVICES" in str(error.value)


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel", "no_image"])
def test_edit_job_lifecycle_with_tiny_files_and_no_model_runtime(monkeypatch, tmp_path, outcome):
    from PIL import Image

    request = {
        "job_id": "fixture-edit",
        "model_id": model()["model_id"],
        "prompt": "Change the background.",
        "device": "mps",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(tmp_path / "source.png"),
        "output_path": str(tmp_path / "output.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    (tmp_path / "scratch").mkdir()
    Image.new("RGB", (128, 96)).save(request["image_path"])
    original = Path(request["image_path"]).read_bytes()
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in model()["files"]},
    )
    cancel = threading.Event()
    children = []

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            spec = json.loads(Path(command[-1]).read_text())
            native = spec["command"]
            if outcome == "success":
                Image.new("RGB", (128, 96), "red").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"fixture log\n")
            self.returncode = 1 if outcome == "failure" else 130 if outcome == "cancel" else 0
            children.append(self)

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    messages = []
    memory = EditMemory(26 * GIB, 25 * GIB, unified=True)
    if outcome == "success":
        image_edit.run_edit_job(request, cancel, messages.append, sampler=lambda _: memory)
        assert Path(request["output_path"]).is_file()
        assert json.loads(messages[-1].to_json())["type"] == "job_completed"
    else:
        error = InterruptedError if outcome == "cancel" else RuntimeError
        with pytest.raises(error):
            image_edit.run_edit_job(request, cancel, messages.append, sampler=lambda _: memory)
        assert not Path(request["output_path"]).exists()
    assert Path(request["image_path"]).read_bytes() == original
    assert not list((tmp_path / "scratch").iterdir())
    assert all(child.stdin.closed and child.stdout.closed for child in children)


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX publication path")
def test_a_beside_edit_is_saved_where_a_file_gets_its_number_once_it_has_data(
    monkeypatch, tmp_path
):
    from PIL import Image

    from tests.test_output_publish import _beside_folder, _identity, _number_files_like_fat

    folder, scratch = _beside_folder(tmp_path.resolve())
    source = folder / "IMG_0001.JPG"
    Image.new("RGB", (128, 96)).save(source, format="JPEG")
    original = source.read_bytes()
    result = folder / "IMG_0001_localsr_edit_0e3c6f0e.png"
    request = {
        "job_id": "beside-edit",
        "model_id": model()["model_id"],
        "prompt": "Change the background.",
        "device": "mps",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(source),
        "output_path": str(result),
        "scratch_directory": str(scratch),
        "output_temporary_directory": str(scratch),
        "expected_output_dir_identity": _identity(folder),
        "expected_scratch_dir_identity": _identity(scratch),
    }
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in model()["files"]},
    )

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            Image.new("RGB", (128, 96), "red").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    memory = EditMemory(26 * GIB, 25 * GIB, unified=True)
    _number_files_like_fat(monkeypatch)
    image_edit.run_edit_job(request, threading.Event(), lambda _: None, sampler=lambda _: memory)
    monkeypatch.undo()
    with Image.open(result) as written:
        assert written.size == (128, 96)
    assert source.read_bytes() == original
    assert sorted(path.name for path in folder.iterdir()) == sorted(
        [source.name, result.name, scratch.name]
    )
    assert not list(scratch.iterdir())


def test_an_edit_that_does_not_fit_is_refused_before_anything_is_written(monkeypatch, tmp_path):
    import shutil

    from PIL import Image

    from localsr.core import disk_space

    monkeypatch.delenv("LOCALSR_DISK_RESERVE_BYTES")

    request = {
        "job_id": "fixture-edit",
        "model_id": model()["model_id"],
        "prompt": "Change the background.",
        "device": "mps",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(tmp_path / "source.png"),
        "output_path": str(tmp_path / "output.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    (tmp_path / "scratch").mkdir()
    Image.new("RGB", (128, 96)).save(request["image_path"])
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in model()["files"]},
    )
    monkeypatch.setattr(
        disk_space,
        "disk_usage",
        lambda _path: shutil._ntuple_diskusage(100 * 10**9, 99 * 10**9, 10**9),
    )
    monkeypatch.setattr(
        image_edit.subprocess, "Popen", lambda *a, **k: pytest.fail("the editor must not start")
    )
    memory = EditMemory(26 * GIB, 25 * GIB, unified=True)
    with pytest.raises(disk_space.DiskFullError, match="Not enough free disk space"):
        image_edit.run_edit_job(
            request, threading.Event(), lambda _: None, sampler=lambda _: memory
        )
    assert not list((tmp_path / "scratch").iterdir())
    assert not Path(request["output_path"]).exists()


def test_a_cancel_during_verification_stops_the_edit_before_it_is_published(monkeypatch, tmp_path):
    from PIL import Image

    request = {
        "job_id": "fixture-edit",
        "model_id": model()["model_id"],
        "prompt": "Change the background.",
        "device": "mps",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(tmp_path / "source.png"),
        "output_path": str(tmp_path / "output.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    (tmp_path / "scratch").mkdir()
    Image.new("RGB", (128, 96)).save(request["image_path"])
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in model()["files"]},
    )
    cancel = threading.Event()

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            Image.new("RGB", (128, 96), "red").save(native[native.index("-o") + 1])
            self.stdin, self.stdout, self.returncode = io.BytesIO(), io.BytesIO(b""), 0

        def poll(self):
            return self.returncode

    from PIL import PngImagePlugin

    real_verify = PngImagePlugin.PngImageFile.verify

    def verify_then_cancel(image):
        real_verify(image)
        cancel.set()

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    monkeypatch.setattr(PngImagePlugin.PngImageFile, "verify", verify_then_cancel)
    memory = EditMemory(26 * GIB, 25 * GIB, unified=True)
    with pytest.raises(InterruptedError):
        image_edit.run_edit_job(request, cancel, lambda _: None, sampler=lambda _: memory)
    assert not Path(request["output_path"]).exists()


@pytest.mark.parametrize("outcome", ["success", "cancel", "failure"])
def test_worker_releases_restoration_caches_before_edit_and_clears_active_job(monkeypatch, outcome):
    from types import SimpleNamespace

    from localsr.worker import server as worker

    server = worker.WorkerServer()
    events = []
    server.model_adapter = SimpleNamespace(release=lambda: events.append("adapter released"))
    server.engine = SimpleNamespace(release_model=lambda: events.append("engine released"))
    monkeypatch.setattr(server, "reader_thread_func", lambda: None)
    monkeypatch.setattr(
        worker, "send_message", lambda message: events.append(json.loads(message.to_json())["type"])
    )

    def edit(data, cancel, emit):
        assert events.index("adapter released") < events.index("job_started")
        assert events.index("engine released") < events.index("job_started")
        assert server.active_job_id == "fixture-edit"
        if outcome == "cancel":
            raise InterruptedError("cancelled")
        if outcome == "failure":
            raise ValueError("fixture failure")

    monkeypatch.setattr(image_edit, "run_edit_job", edit)
    request = {**_sample_edit_request(), "job_id": "fixture-edit"}
    server.message_queue.put({"type": "edit_job_request", "data": request})
    server.message_queue.put({"type": "shutdown_request"})
    try:
        server.run()
        assert server.active_job_id is None
        if outcome != "success":
            assert ("job_cancelled" if outcome == "cancel" else "job_failed") in events
    finally:
        server.result_previews.close()


def _sample_edit_request() -> dict:
    # The request the Rust host serialises (tests/fixtures/job_request_samples.json).
    samples = json.loads(
        (Path(__file__).parent / "fixtures" / "job_request_samples.json").read_text("utf-8")
    )
    return dict(samples["edit_catalog_model"]["data"])


@pytest.mark.parametrize(
    "change,named",
    [
        ({"steps": "40"}, "steps"),
        ({"max_dimension": 2048}, "max_dimension"),
        ({"surprise": 1}, "surprise"),
        ({"speed": "lightning"}, "lightning_lora_path"),
        ({"prompt": ""}, "prompt"),
    ],
)
def test_worker_refuses_an_edit_request_the_schema_forbids_before_any_work(
    monkeypatch, change, named
):
    from types import SimpleNamespace

    from localsr.worker import server as worker

    server = worker.WorkerServer()
    sent = []
    server.model_adapter = SimpleNamespace(release=lambda: pytest.fail("nothing is released"))
    server.engine = SimpleNamespace(release_model=lambda: pytest.fail("nothing is released"))
    monkeypatch.setattr(server, "reader_thread_func", lambda: None)
    monkeypatch.setattr(
        worker, "send_message", lambda message: sent.append(json.loads(message.to_json()))
    )
    monkeypatch.setattr(
        image_edit, "run_edit_job", lambda *args: pytest.fail("a refused request must not run")
    )
    server.message_queue.put(
        {"type": "edit_job_request", "data": {**_sample_edit_request(), **change}}
    )
    server.message_queue.put({"type": "shutdown_request"})
    try:
        server.run()
    finally:
        server.result_previews.close()
    failed = [m for m in sent if m["type"] == "job_failed"]
    assert len(failed) == 1
    assert failed[0]["data"]["job_id"] == "sample-edit-catalog"
    assert named in failed[0]["data"]["error_message"]
    assert "job_started" not in [m["type"] for m in sent]
    assert server.active_job_id is None


def test_edit_refuses_an_output_name_the_file_system_cannot_hold_before_any_work(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        image_edit, "check_runtime", lambda _: pytest.fail("Runtime must not start")
    )
    request = {
        "job_id": "long-name",
        "model_id": model()["model_id"],
        "prompt": "Change the background.",
        "device": "mps",
        "output_path": str(tmp_path / ("y" * 252 + ".png")),
    }
    with pytest.raises(ValueError, match="allows at most"):
        image_edit.run_edit_job(
            request,
            threading.Event(),
            lambda _message: None,
            sampler=lambda _: EditMemory(64 * GIB, 60 * GIB, unified=True),
        )


def test_catalog_offers_open_defaults_and_gates_flux3_behind_explicit_license_acceptance():
    catalog = image_edit.edit_catalog()
    open_bundles = [m for m in catalog if not m["terms_acceptance_required"]]
    gated_bundles = [m for m in catalog if m["terms_acceptance_required"]]
    assert {m["license_name"] for m in open_bundles} == {
        "Apache-2.0",
        "MIT",
        "MIT AND Apache-2.0",
    }
    assert [m["model_id"] for m in gated_bundles] == [
        "flux3_image_klein_q4_k_m",
        "flux3_image_klein_q8_0",
    ]
    for m in gated_bundles:
        assert m["license_name"] == "FLUX Kommunity License v1.0"
        assert m["commercial_use_allowed"] is False
        assert m["default_steps"] == 16
        assert m["cfg_scale"] == 1.0
        assert all("HerRei/localsr-models" not in f["download_url"] for f in m["files"])


def test_bundle_with_restricted_license_needs_explicit_acceptance(monkeypatch):
    selected = {**model(), "terms_acceptance_required": True}
    monkeypatch.setattr(image_edit, "edit_catalog", lambda: [selected])
    with pytest.raises(ValueError, match="license"):
        image_edit.validate_request({"model_id": selected["model_id"], "prompt": "Edit this."})
    assert (
        image_edit.validate_request(
            {"model_id": selected["model_id"], "prompt": "Edit this.", "accepted_terms": True}
        )
        == selected
    )


def test_protocol_has_a_distinct_edit_request():
    request = EditJobRequest(
        "job",
        "input.png",
        "output.png",
        model()["model_id"],
        "bundle",
        "sd-cli",
        "Replace the background.",
        "mps",
    )
    payload = json.loads(request.to_json())
    assert payload["type"] == "edit_job_request"
    assert payload["data"]["max_dimension"] == 512


def guard_arguments(folder, spec):
    payload = json.dumps(spec).encode("utf-8")
    path = folder / "guard.json"
    path.write_bytes(payload)
    return [hashlib.sha256(payload).hexdigest(), str(path)]


def test_guard_runs_nothing_when_its_plan_differs_from_the_digest(monkeypatch, tmp_path):
    monkeypatch.setattr(edit_guard, "read_host_memory", lambda _: EditMemory(64 * GIB, 60 * GIB))
    started = []
    monkeypatch.setattr(edit_guard.subprocess, "Popen", lambda *a, **k: started.append(a))
    spec = {
        "command": [sys.executable, "-c", "pass"],
        "plan": {
            "required_ram": GIB,
            "reserve_ram": 4 * GIB,
            "gpu_budget": 4 * GIB,
            "max_dimension": 512,
            "process_limit": GIB,
        },
        "unified": False,
        "swap_used": 0,
    }
    digest, path = guard_arguments(tmp_path, spec)
    changed = dict(spec, command=[sys.executable, "-c", "print('other')"])
    Path(path).write_text(json.dumps(changed))
    assert edit_guard.main([digest, path]) == 2
    assert started == []


def test_guard_terminates_native_child_when_pressure_rises(monkeypatch, tmp_path):
    blocker = threading.Event()
    monkeypatch.setattr(
        sys,
        "stdin",
        type(
            "Input",
            (),
            {"buffer": type("Buffer", (), {"read": lambda self, _: blocker.wait(10)})()},
        )(),
    )
    initial = EditMemory(64 * GIB, 60 * GIB)
    samples = iter([initial, replace(initial, available_ram=GIB)])
    monkeypatch.setattr(edit_guard, "read_host_memory", lambda _: next(samples))
    children = []
    real_popen = subprocess.Popen

    def spawn(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(edit_guard.subprocess, "Popen", spawn)
    spec = {
        "command": [sys.executable, "-c", "import time; time.sleep(20)"],
        "plan": {
            "required_ram": GIB,
            "reserve_ram": 4 * GIB,
            "gpu_budget": 4 * GIB,
            "max_dimension": 512,
            "process_limit": GIB,
        },
        "unified": False,
        "swap_used": 0,
    }
    arguments = guard_arguments(tmp_path, spec)
    try:
        assert edit_guard.main(arguments) == 75
        assert children and children[0].poll() is not None
    finally:
        blocker.set()


def test_guard_treats_worker_pipe_eof_as_cancellation(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stdin", type("Input", (), {"buffer": io.BytesIO()})())
    monkeypatch.setattr(edit_guard, "read_host_memory", lambda _: EditMemory(64 * GIB, 60 * GIB))
    spec = {
        "command": [sys.executable, "-c", "import time; time.sleep(20)"],
        "plan": {
            "required_ram": GIB,
            "reserve_ram": 4 * GIB,
            "gpu_budget": 4 * GIB,
            "max_dimension": 512,
            "process_limit": GIB,
        },
        "unified": False,
        "swap_used": 0,
    }
    arguments = guard_arguments(tmp_path, spec)
    assert edit_guard.main(arguments) == 130


def _process_alive(pid: int) -> bool:
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        import psutil

        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_a_terminated_guard_takes_its_native_child_with_it(tmp_path):
    """The worker terminates the guard when it does not exit within 3 s of a cancel. A guard
    that dies on SIGTERM without running its cleanup leaves sd-cli running, orphaned."""
    import os
    import signal
    import time

    pid_file = tmp_path / "sd-cli.pid"
    fake = tmp_path / "fake_sd_cli.py"
    fake.write_text(
        "import os, pathlib, sys, time\n"
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        "time.sleep(300)\n",
        encoding="utf-8",
    )
    spec = {
        "command": [sys.executable, str(fake), str(pid_file)],
        "plan": {
            "required_ram": 1,
            "reserve_ram": 1,
            "gpu_budget": GIB,
            "max_dimension": 512,
            "process_limit": 1 << 60,
        },
        "unified": False,
        "swap_used": 0,
    }
    arguments = guard_arguments(tmp_path, spec)
    root = Path(__file__).resolve().parents[1]
    guard = subprocess.Popen(
        [sys.executable, "-m", "localsr.worker", "--edit-guard", *arguments],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env={**os.environ, "PYTHONPATH": str(root / "src")},
    )
    child_pid = None
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not (
            pid_file.exists() and pid_file.read_text().strip()
        ):
            assert guard.poll() is None, guard.stdout.read().decode(errors="replace")
            time.sleep(0.05)
        child_pid = int(pid_file.read_text())
        guard.send_signal(signal.SIGTERM)
        guard.wait(timeout=10)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _process_alive(child_pid):
            time.sleep(0.05)
        assert not _process_alive(child_pid), "sd-cli outlived its terminated guard"
    finally:
        if child_pid is not None and _process_alive(child_pid):
            os.kill(child_pid, signal.SIGKILL)
        if guard.poll() is None:
            guard.kill()
        guard.stdout.close()
        guard.stdin.close()


def run_guard(monkeypatch, tmp_path, samples, child_seconds):
    """The guard's exit code for a child that sleeps, with ``samples`` as the snapshots.

    The first sample is the check before the child starts; the last one repeats.
    """
    blocker = threading.Event()
    monkeypatch.setattr(
        sys,
        "stdin",
        type(
            "Input",
            (),
            {"buffer": type("Buffer", (), {"read": lambda self, _: blocker.wait(30)})()},
        )(),
    )
    feed, last = iter(samples), [samples[0]]

    def sample(_unified):
        last[0] = next(feed, last[0])
        return last[0]

    monkeypatch.setattr(edit_guard, "read_host_memory", sample)
    spec = {
        "command": [sys.executable, "-c", f"import time; time.sleep({child_seconds})"],
        "plan": {
            "required_ram": GIB,
            "reserve_ram": GPU_PLAN.reserve_ram,
            "gpu_budget": 4 * GIB,
            "max_dimension": 512,
            "process_limit": 2 * GIB,
        },
        "unified": False,
        "swap_used": 0,
    }
    arguments = guard_arguments(tmp_path, spec)
    try:
        return edit_guard.main(arguments)
    finally:
        blocker.set()


@pytest.mark.parametrize("compressed", [True, False], ids=["zram", "disk"])
def test_guard_lets_an_edit_finish_while_cold_pages_go_to_swap(monkeypatch, tmp_path, compressed):
    swapped = int(0.6 * GIB)
    grown = replace(GPU_HOST, swap_used=swapped)
    if compressed:
        grown = replace(grown, compressed_swap=swapped)
    assert run_guard(monkeypatch, tmp_path, [GPU_HOST, grown], 1.5) == 0


def test_guard_ignores_swap_that_grew_before_memory_became_tight(monkeypatch, tmp_path):
    early = replace(GPU_HOST, swap_used=GIB)
    tight = replace(early, available_ram=10 * GIB)
    assert run_guard(monkeypatch, tmp_path, [GPU_HOST, early, tight], 1.5) == 0


def test_guard_stops_when_the_system_swaps_to_disk_while_memory_is_tight(monkeypatch, tmp_path):
    tight = replace(GPU_HOST, available_ram=10 * GIB)
    swapping = replace(tight, swap_used=GIB)
    assert run_guard(monkeypatch, tmp_path, [GPU_HOST, tight, swapping], 20) == 75


def test_guard_stops_on_a_sustained_memory_stall_but_not_on_one_spike(monkeypatch, tmp_path):
    from localsr.core import edit_memory

    monkeypatch.setattr(edit_memory, "MEMORY_STALL_SECONDS", 0.5)
    stalled = replace(GPU_HOST, memory_stall=40.0)
    calm = replace(GPU_HOST, memory_stall=0.5)
    assert run_guard(monkeypatch, tmp_path, [GPU_HOST, stalled, calm], 1.5) == 0
    assert run_guard(monkeypatch, tmp_path, [GPU_HOST, stalled], 20) == 75


# The phase markers of a real FLUX.2 klein 4B run (sd-cli 3f8527a, 512 px).
FLUX_LOG = """[INFO   ] diffusion_engine.cpp:732  - loading diffusion model from 'flux-2-klein-4b-Q4_0.gguf'
  |###############################################   | 100/108 - 552.20MB/s
[INFO   ] model_loader.cpp:1383 - loading tensors completed, taking 0.41s
  |========>                                         | 1/6 - 3.90s/it
[INFO   ] image.cpp:398  - encode_first_stage completed, taking 21.16s
  |##################################################| 298/298 - 0.00MB/s
[INFO   ] model_loader.cpp:1383 - loading tensors completed, taking 0.21s
[INFO   ] image.cpp:529  - get_learned_condition completed, taking 21.99s
[INFO   ] image.cpp:866  - generating image: 1/1 - seed 42
  |##################################################| 149/149 - 0.07MB/s
  |============>                                     | 1/4 - 13.32s/it
  |=========================>                        | 2/4 - 7.40s/it
  |==================================================| 4/4 - 7.40s/it
[INFO   ] image.cpp:899  - sampling completed, taking 35.53s
[INFO   ] image.cpp:554  - decoding 1 latents
  |========>                                         | 1/6 - 8.53s/it
  |==================================================| 6/6 - 7.88s/it
[INFO   ] image.cpp:624  - decode_first_stage completed, taking 48.45s
[INFO   ] main.cpp:497  - save result image 0 to 'result.png'"""


def test_edit_progress_follows_the_runtime_log_and_never_stands_still():
    now = [0.0]
    tracker = image_edit.EditProgress(4, clock=lambda: now[0])
    seen = []

    def look():
        seen.append(tracker.snapshot())
        return seen[-1]

    tracker.checked(0.5)
    assert look()[1] == "Checking the model files"
    tracker.enter(1)
    assert look()[1] == "Loading the model"
    for line in FLUX_LOG.splitlines():
        before = look()[0]
        now[0] += 10  # time passes inside every phase
        assert look()[0] >= before, "the bar never moves backwards"
        tracker.feed(line)
    labels = [label for _, label in seen]
    for expected in (
        "Reading the photo",
        "Reading your instruction",
        "Editing · step 2 of 4",
        "Finishing the image · part 1 of 6",
        "Saving",
    ):
        assert expected in labels
    assert tracker.completed_steps == 4
    assert not any("149" in label or "298" in label for label in labels)
    # Phases without a counter still creep forward while time passes.
    stuck = image_edit.EditProgress(4, clock=lambda: now[0])
    stuck.enter(2)
    first = stuck.snapshot()[0]
    now[0] += 20
    assert stuck.snapshot()[0] > first
    assert all(percentage <= 99 for percentage, _ in seen)


def test_custom_edit_memory_estimate_uses_real_file_sizes(tmp_path):
    from localsr.core.edit_memory import (
        estimate_edit_memory,
        minimum_unified_memory_gb,
        minimum_vram_gb,
    )

    diff = tmp_path / "diff.gguf"
    te = tmp_path / "te.gguf"
    vis = tmp_path / "mmproj.gguf"
    vae = tmp_path / "vae.safetensors"
    for path, size in (
        (diff, 12 * GIB),
        (te, 4 * GIB),
        (vis, 1 * GIB),
        (vae, 256 * 1024**2),
    ):
        with path.open("wb") as handle:
            handle.truncate(size)

    model_cfg = image_edit.validate_request(
        {
            "model_id": "__custom__",
            "family": "qwen-image-2.1",
            "custom_files": {
                "diffusion": str(diff),
                "text_encoder": str(te),
                "vision": str(vis),
                "vae": str(vae),
            },
            "prompt": "Change the sky.",
        }
    )
    assert model_cfg["name"] == "Your edit model"
    assert model_cfg["cfg_scale"] == 6.0
    assert model_cfg["default_steps"] == 40
    expected_mac = int((12 * GIB + 256 * 1024**2 + int(1.5 * GIB)) * 1.1)
    assert estimate_edit_memory(model_cfg, True, 512) == expected_mac
    assert minimum_unified_memory_gb(model_cfg) == 32
    assert minimum_vram_gb(model_cfg) == 16

    # Guard refuses when Mac RAM is below the real custom requirement, and admits when it fits.
    with pytest.raises(MemoryError, match="32 GB of memory on this Mac"):
        plan_edit(model_cfg, EditMemory(16 * GIB, 14 * GIB, unified=True))
    plan = plan_edit(model_cfg, EditMemory(32 * GIB, 24 * GIB, unified=True))
    assert plan.required_ram == expected_mac

    # FLUX.2 klein custom works without a vision projector and uses 4 steps / CFG 1.
    with diff.open("wb") as handle:
        handle.truncate(2 * GIB)
    klein_cfg = image_edit.validate_request(
        {
            "model_id": "__custom__",
            "family": "flux2-klein",
            "custom_files": {
                "diffusion": str(diff),
                "text_encoder": str(te),
                "vae": str(vae),
            },
            "prompt": "Warm lighting.",
        }
    )
    assert [entry["role"] for entry in klein_cfg["files"]] == ["diffusion", "text_encoder", "vae"]
    assert klein_cfg["default_steps"] == 4 and klein_cfg["cfg_scale"] == 1.0
    assert minimum_unified_memory_gb(klein_cfg) == 16
    assert minimum_vram_gb(klein_cfg) == 4


def test_custom_edit_command_and_lifecycle_keep_files_in_place_and_omit_filenames(
    monkeypatch, tmp_path
):
    from PIL import Image

    diff = tmp_path / "secret-qwen21.gguf"
    te = tmp_path / "secret-te.gguf"
    vis = tmp_path / "secret-mmproj.gguf"
    vae = tmp_path / "secret-vae.safetensors"
    for path in (diff, te, vis, vae):
        path.write_bytes(b"weights")

    request = {
        "job_id": "custom-edit-job",
        "model_id": "__custom__",
        "family": "qwen-image-2.1",
        "custom_files": {
            "diffusion": str(diff),
            "text_encoder": str(te),
            "vision": str(vis),
            "vae": str(vae),
        },
        "prompt": "Make it winter.",
        "device": "mps",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": "",
        "image_path": str(tmp_path / "source.png"),
        "output_path": str(tmp_path / "output.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    (tmp_path / "scratch").mkdir()
    Image.new("RGB", (128, 96)).save(request["image_path"])
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")

    captured = []

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            captured.append(native)
            Image.new("RGB", (128, 96), "blue").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    messages = []
    memory = EditMemory(32 * GIB, 28 * GIB, unified=True)
    image_edit.run_edit_job(request, threading.Event(), messages.append, sampler=lambda _: memory)
    assert Path(request["output_path"]).is_file()
    native = captured[0]
    assert native[native.index("--diffusion-model") + 1] == str(diff)
    assert native[native.index("--llm_vision") + 1] == str(vis)
    assert native[native.index("--cfg-scale") + 1] == "6"
    assert native[native.index("--steps") + 1] == "40"
    assert native[native.index("--model-args") + 1] == "qwen_image_2_1_prefix_cache=false"
    started = json.loads(messages[0].to_json())
    assert started["data"]["model_id"] == "Your edit model"
    assert "secret-" not in json.dumps([json.loads(m.to_json()) for m in messages])


def test_selected_runtime_requires_current_cli_controls(tmp_path, monkeypatch):
    runtime = tmp_path / "sd-cli"
    runtime.touch()
    monkeypatch.setattr(
        image_edit,
        "probe_runtime",
        lambda path, option: subprocess.CompletedProcess([str(path), option], 0, "old runtime", ""),
    )
    with pytest.raises(ValueError, match="too old"):
        image_edit.check_runtime(str(runtime))
    monkeypatch.setattr(
        image_edit,
        "probe_runtime",
        lambda path, option: subprocess.CompletedProcess(
            [str(path), option], 0, " ".join(image_edit.REQUIRED_FLAGS), ""
        ),
    )
    assert image_edit.check_runtime(str(runtime)) == runtime.resolve()


def test_runtime_probe_runs_once_per_runtime_and_timeouts_are_explained(tmp_path, monkeypatch):
    # Issue #160: a cold Windows start of the CUDA sd-cli outlived the old 10 s probe.
    assert image_edit.PROBE_TIMEOUTS["--help"] >= 60
    assert image_edit.PROBE_TIMEOUTS["--list-devices"] >= 90
    monkeypatch.setattr(image_edit, "_CHECKED_RUNTIMES", set())
    runtime = tmp_path / "sd-cli"
    runtime.write_bytes(b"runtime")

    def slow(path, option):
        raise subprocess.TimeoutExpired([str(path), option], image_edit.PROBE_TIMEOUTS[option])

    monkeypatch.setattr(image_edit, "probe_runtime", slow)
    with pytest.raises(ValueError, match="did not answer in time"):
        image_edit.check_runtime(str(runtime))

    calls = []

    def ok(path, option):
        calls.append(option)
        return subprocess.CompletedProcess(
            [str(path), option], 0, " ".join(image_edit.REQUIRED_FLAGS), ""
        )

    monkeypatch.setattr(image_edit, "probe_runtime", ok)
    assert image_edit.check_runtime(str(runtime)) == runtime.resolve()
    assert image_edit.check_runtime(str(runtime)) == runtime.resolve()
    assert calls == ["--help"]
    # A replaced runtime is probed again.
    runtime.write_bytes(b"runtime, newer build")
    image_edit.check_runtime(str(runtime))
    assert calls == ["--help", "--help"]


@pytest.mark.parametrize(
    "model_id,gpu_gb,max_dim,expected",
    [
        ("flux2_klein_4b_q4_0", 8, 512, ("gpu", "gpu", False)),
        ("flux2_klein_4b_q4_0", 12, 768, ("gpu", "gpu", False)),
        ("flux2_klein_4b_q4_0", 24, 1024, ("gpu", "gpu", False)),
        ("flux2_klein_4b_q8_0", 8, 512, ("cpu", "gpu", True)),
        ("flux2_klein_4b_q8_0", 12, 512, ("gpu", "gpu", False)),
        ("flux2_klein_4b_q8_0", 12, 768, ("gpu", "gpu", False)),
        ("flux2_klein_4b_q8_0", 24, 1024, ("gpu", "gpu", False)),
        ("qwen_edit_2511_q2_k", 8, 512, ("cpu", "cpu", True)),
        ("qwen_edit_2511_q2_k", 12, 768, ("cpu", "gpu", True)),
        ("qwen_edit_2511_q2_k", 24, 1024, ("gpu", "gpu", False)),
        ("qwen_edit_2511_q3_k_s", 12, 768, ("cpu", "gpu", True)),
        ("qwen_edit_2511_q3_k_s", 24, 1024, ("gpu", "gpu", False)),
        ("qwen_edit_2511_q4_k_m", 24, 512, ("gpu", "gpu", False)),
        ("qwen_edit_2511_q4_k_m", 24, 1024, ("cpu", "gpu", True)),
        ("qwen_edit_2511_q5_k_m", 24, 512, ("gpu", "gpu", False)),
        ("qwen_edit_2511_q8_0", 24, 512, ("cpu", "gpu", True)),
    ],
)
def test_plan_edit_places_parts_by_discrete_gpu_memory(model_id, gpu_gb, max_dim, expected):
    selected = next(m for m in image_edit.edit_catalog() if m["model_id"] == model_id)
    memory = EditMemory(64 * GIB, 60 * GIB, gpu_total=gpu_gb * GIB, gpu_free=gpu_gb * GIB)
    plan = plan_edit(selected, memory, max_dim)
    assert (plan.text_encoder, plan.vae, plan.offload) == expected


@pytest.mark.parametrize(
    "model_id,ram_gb,expected",
    [
        ("flux2_klein_4b_q4_0", 16, ("gpu", "gpu", True)),
        ("flux2_klein_4b_q8_0", 16, ("gpu", "gpu", True)),
        ("flux3_image_klein_q4_k_m", 16, ("gpu", "gpu", True)),
        ("mage_flow_edit_turbo_q6_k", 16, ("cpu", "cpu", True)),
        ("qwen_edit_2511_q2_k", 24, ("cpu", "cpu", True)),
        ("qwen_edit_2511_q4_k_m", 32, ("cpu", "cpu", True)),
        ("qwen_edit_2511_q8_0", 48, ("cpu", "cpu", True)),
    ],
)
def test_plan_edit_keeps_unified_memory_on_cpu_for_every_family(
    monkeypatch, model_id, ram_gb, expected
):
    monkeypatch.delenv("LOCALSR_EDIT_UNIFIED_STAGED_GPU", raising=False)
    selected = next(m for m in image_edit.edit_catalog() if m["model_id"] == model_id)
    memory = EditMemory(ram_gb * GIB, int(ram_gb * 0.85 * GIB), unified=True)
    plan = plan_edit(selected, memory, 1024)
    assert (plan.text_encoder, plan.vae, plan.offload) == expected


def test_build_edit_command_exact_arguments_for_unified_and_discrete_placements(monkeypatch):
    monkeypatch.delenv("LOCALSR_EDIT_VAE_TILE_OVERLAP", raising=False)
    monkeypatch.setenv("LOCALSR_EDIT_CPU_THREADS", "0")

    def run_cmd(selected, plan, device, backend="", rocm=False, gpu_override=None):
        files = {entry["role"]: Path("/models") / entry["filename"] for entry in selected["files"]}
        return image_edit.build_edit_command(
            str(Path("/runtime/sd-cli")),
            selected,
            files,
            "ref.png",
            "out.png",
            "Add snow",
            plan,
            device,
            selected["default_steps"],
            42,
            (512, 384),
            rocm=rocm,
            backend=backend,
            gpu_override=gpu_override,
        )

    # Unified memory commands remain byte-identical to today across all families.
    qwen = model("Q2_K", "qwen-image-edit-2511")
    qwen_mac = plan_edit(qwen, EditMemory(24 * GIB, 20 * GIB, unified=True))
    assert run_cmd(qwen, qwen_mac, "mps") == [
        str(Path("/runtime/sd-cli")),
        "--diffusion-model",
        str(Path("/models/qwen-image-edit-2511-Q2_K.gguf")),
        "--llm",
        str(Path("/models/Qwen2.5-VL-7B-Instruct.Q2_K.gguf")),
        "--llm_vision",
        str(Path("/models/Qwen2.5-VL-7B-Instruct.mmproj-Q8_0.gguf")),
        "--vae",
        str(Path("/models/qwen_image_vae.safetensors")),
        "-r",
        "ref.png",
        "-o",
        "out.png",
        "-p",
        "Add snow",
        "--steps",
        "40",
        "--seed",
        "42",
        "-W",
        "512",
        "-H",
        "384",
        "--sampling-method",
        "euler",
        "--offload-to-cpu",
        "--mmap",
        "--disable-prefetch",
        "--fa",
        "--vae-tiling",
        "--vae-tile-size",
        "256",
        "--vae-tile-overlap",
        "0.25",
        "--conditioning-cache-size",
        "0",
        "--backend",
        "diffusion=MTL0,te=cpu,vae=cpu",
        "--max-vram",
        f"{qwen_mac.gpu_budget / GIB:.2f}",
        "--cfg-scale",
        "2.5",
        "--conv-direct",
        "off",
        "--flow-shift",
        "3",
        "--model-args",
        "qwen_image_zero_cond_t=true",
    ]

    mage = model("Q6_K", "mage-flow-edit-turbo")
    mage_mac = plan_edit(mage, EditMemory(16 * GIB, 14 * GIB, unified=True))
    assert run_cmd(mage, mage_mac, "mps") == [
        str(Path("/runtime/sd-cli")),
        "--diffusion-model",
        str(Path("/models/mage-flow-edit-turbo-Q6_K.gguf")),
        "--llm",
        str(Path("/models/Qwen3VL-4B-Instruct-Q4_K_M.gguf")),
        "--llm_vision",
        str(Path("/models/mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf")),
        "--vae",
        str(Path("/models/mage_flow_vae_bf16.safetensors")),
        "-r",
        "ref.png",
        "-o",
        "out.png",
        "-p",
        "Add snow",
        "--steps",
        "4",
        "--seed",
        "42",
        "-W",
        "512",
        "-H",
        "384",
        "--sampling-method",
        "euler",
        "--offload-to-cpu",
        "--mmap",
        "--disable-prefetch",
        "--fa",
        "--vae-tiling",
        "--vae-tile-size",
        "256",
        "--vae-tile-overlap",
        "0.25",
        "--conditioning-cache-size",
        "0",
        "--backend",
        "cpu",
        "--max-vram",
        f"{mage_mac.gpu_budget / GIB:.2f}",
        "--cfg-scale",
        "1",
        "--conv-direct",
        "off",
    ]

    # Discrete GPU: all fit -> no --offload-to-cpu, te=CUDA0, vae=CUDA0.
    flux_q4 = model("Q4_0", "flux2-klein-4b")
    flux_24 = plan_edit(
        flux_q4, EditMemory(64 * GIB, 60 * GIB, gpu_total=24 * GIB, gpu_free=24 * GIB)
    )
    assert run_cmd(flux_q4, flux_24, "cuda:0", backend="CUDA") == [
        str(Path("/runtime/sd-cli")),
        "--diffusion-model",
        str(Path("/models/flux-2-klein-4b-Q4_0.gguf")),
        "--llm",
        str(Path("/models/Qwen3-4B-Q4_K_M.gguf")),
        "--vae",
        str(Path("/models/flux2-vae.safetensors")),
        "-r",
        "ref.png",
        "-o",
        "out.png",
        "-p",
        "Add snow",
        "--steps",
        "4",
        "--seed",
        "42",
        "-W",
        "512",
        "-H",
        "384",
        "--sampling-method",
        "euler",
        "--mmap",
        "--disable-prefetch",
        "--fa",
        "--vae-tiling",
        "--vae-tile-size",
        "256",
        "--vae-tile-overlap",
        "0.25",
        "--conditioning-cache-size",
        "0",
        "--backend",
        "diffusion=CUDA0,te=CUDA0,vae=CUDA0",
        "--max-vram",
        f"{flux_24.gpu_budget / GIB:.2f}",
        "--cfg-scale",
        "1",
        "--conv-direct",
        "off",
    ]

    # Discrete GPU: VAE fits, TE does not -> keep --offload-to-cpu, te=cpu, vae=CUDA0.
    qwen_12 = plan_edit(qwen, EditMemory(64 * GIB, 60 * GIB, gpu_total=12 * GIB, gpu_free=12 * GIB))
    cmd_12 = run_cmd(qwen, qwen_12, "cuda:0", backend="CUDA")
    assert "--offload-to-cpu" in cmd_12
    assert cmd_12[cmd_12.index("--backend") + 1] == "diffusion=CUDA0,te=cpu,vae=CUDA0"

    # Discrete GPU: neither fits -> keep --offload-to-cpu, te=cpu, vae=cpu.
    qwen_8 = plan_edit(qwen, EditMemory(64 * GIB, 60 * GIB, gpu_total=8 * GIB, gpu_free=8 * GIB))
    cmd_8 = run_cmd(qwen, qwen_8, "cuda:0", backend="CUDA")
    assert "--offload-to-cpu" in cmd_8
    assert cmd_8[cmd_8.index("--backend") + 1] == "diffusion=CUDA0,te=cpu,vae=cpu"

    # Vulkan & ROCm follow the selected GPU identifier for placed components.
    cmd_vk = run_cmd(flux_q4, flux_24, "cuda:1", backend="VULKAN")
    assert cmd_vk[cmd_vk.index("--backend") + 1] == "diffusion=Vulkan1,te=Vulkan1,vae=Vulkan1"
    cmd_rocm = run_cmd(flux_q4, flux_24, "cuda:0", rocm=True)
    assert cmd_rocm[cmd_rocm.index("--backend") + 1] == "diffusion=ROCm0,te=ROCm0,vae=ROCm0"


def test_plan_edit_placement_overrides_and_refusals():
    flux_q4 = model("Q4_0", "flux2-klein-4b")
    gpu_24 = EditMemory(64 * GIB, 60 * GIB, gpu_total=24 * GIB, gpu_free=24 * GIB)

    p_te_cpu = plan_edit(flux_q4, gpu_24, text_encoder="cpu")
    assert (p_te_cpu.text_encoder, p_te_cpu.vae, p_te_cpu.offload) == ("cpu", "gpu", True)

    p_vae_cpu = plan_edit(flux_q4, gpu_24, vae="cpu")
    assert (p_vae_cpu.text_encoder, p_vae_cpu.vae, p_vae_cpu.offload) == ("gpu", "cpu", True)

    p_both_cpu = plan_edit(flux_q4, gpu_24, text_encoder="cpu", vae="cpu")
    assert (p_both_cpu.text_encoder, p_both_cpu.vae, p_both_cpu.offload) == ("cpu", "cpu", True)

    # A part forced onto the GPU only has to fit its own phase: with offload the runtime loads
    # each part for its phase (#194), so these run with every weight staged in RAM.
    qwen_q2 = model("Q2_K", "qwen-image-edit-2511")
    gpu_8 = EditMemory(64 * GIB, 60 * GIB, gpu_total=8 * GIB, gpu_free=8 * GIB)
    staged_vae = plan_edit(qwen_q2, gpu_8, vae="gpu")
    assert (staged_vae.vae, staged_vae.offload) == ("gpu", True)
    gpu_12 = EditMemory(64 * GIB, 60 * GIB, gpu_total=12 * GIB, gpu_free=12 * GIB)
    staged_te = plan_edit(qwen_q2, gpu_12, text_encoder="gpu", vae="gpu")
    assert (staged_te.text_encoder, staged_te.vae, staged_te.offload) == ("gpu", "gpu", True)
    # A part that does not fit even on its own still refuses clearly: 2.81 + 0.79 GiB of text
    # encoder and 1 GiB of working buffers against a 1 GiB limit.
    with pytest.raises(MemoryError, match="text encoder"):
        plan_edit(qwen_q2, gpu_12, 512, text_encoder="gpu", vram_limit_mb=1024)

    # Mage-Flow runs on the CPU (blank output on Metal): a GPU placement is not used.
    mage = model("Q6_K", "mage-flow-edit-turbo")
    mac_16 = EditMemory(16 * GIB, 14 * GIB, unified=True)
    forced = plan_edit(mage, mac_16, text_encoder="gpu", vae="gpu")
    assert (forced.text_encoder, forced.vae, forced.offload) == ("cpu", "cpu", True)

    # Forced GPU on unified memory that exceeds working set refuses.
    flux_q8 = model("Q8_0", "flux2-klein-4b")
    with pytest.raises(MemoryError, match="text encoder"):
        plan_edit(flux_q8, mac_16, text_encoder="gpu", vae="gpu")

    # Invalid override values fail validation.
    with pytest.raises(ValueError, match="edit_text_encoder"):
        image_edit.validate_request(
            {"model_id": flux_q4["model_id"], "prompt": "Edit.", "edit_text_encoder": "tpu"}
        )
    with pytest.raises(ValueError, match="edit_vae"):
        image_edit.validate_request(
            {"model_id": flux_q4["model_id"], "prompt": "Edit.", "edit_vae": "tpu"}
        )


def test_discrete_gpu_host_admission_accounts_for_gpu_placement():
    # A machine with 8 GiB system RAM (6 GiB free, 4 GiB reserve = 2 GiB headroom)
    # and a 24 GiB GPU can run Qwen Q4_K_M when TE and VAE run on the GPU.
    qwen_q4 = model("Q4_K_M", "qwen-image-edit-2511")
    tight_host_24g_gpu = EditMemory(8 * GIB, 6 * GIB, gpu_total=24 * GIB, gpu_free=24 * GIB)
    plan = plan_edit(qwen_q4, tight_host_24g_gpu, 512)
    assert (plan.text_encoder, plan.vae, plan.offload) == ("gpu", "gpu", False)
    assert plan.required_ram <= 2 * GIB
    # If forced to CPU, the 5.15 GiB text encoder exceeds the 2 GiB host headroom.
    with pytest.raises(MemoryError, match="GB is free now"):
        plan_edit(qwen_q4, tight_host_24g_gpu, 512, text_encoder="cpu")


def test_run_edit_job_refuses_forced_gpu_before_run_and_emits_placement_notes(
    monkeypatch, tmp_path
):
    from PIL import Image

    image_path = tmp_path / "source.png"
    Image.new("RGB", (128, 96)).save(image_path)
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in model()["files"]},
    )
    monkeypatch.setattr(image_edit, "resolve_edit_gpu", lambda _r, _d, _b: "CUDA0")

    # Refusal happens before starting the runtime or writing output.
    monkeypatch.setattr(
        image_edit.subprocess,
        "Popen",
        lambda *a, **k: pytest.fail("the editor must not start on refused placement"),
    )
    bad_req = {
        "job_id": "refuse-forced-gpu",
        "model_id": "qwen_edit_2511_q2_k",
        "prompt": "Brighten",
        "device": "cuda:0",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(image_path),
        "output_path": str(tmp_path / "refused.png"),
        "edit_vae": "gpu",
        # The VAE (0.24 GiB) and 1 GiB of working buffers do not fit a 1 GiB limit.
        "edit_vram_limit_mb": 1024,
    }
    mem_8g = EditMemory(64 * GIB, 60 * GIB, gpu_total=8 * GIB, gpu_free=8 * GIB)
    with pytest.raises(MemoryError, match="VAE"):
        image_edit.run_edit_job(
            bad_req, threading.Event(), lambda _: None, sampler=lambda _: mem_8g
        )

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            Image.new("RGB", (128, 96), "green").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    (tmp_path / "scratch").mkdir()

    for idx, (mem, expected_note) in enumerate(
        [
            (
                EditMemory(64 * GIB, 60 * GIB, gpu_total=24 * GIB, gpu_free=24 * GIB),
                "Text encoder and VAE ran on the GPU.",
            ),
            (
                EditMemory(64 * GIB, 60 * GIB, gpu_total=12 * GIB, gpu_free=12 * GIB),
                "VAE ran on the GPU; text encoder ran on the CPU.",
            ),
            (
                EditMemory(64 * GIB, 60 * GIB, gpu_total=8 * GIB, gpu_free=8 * GIB),
                "Text encoder and VAE ran on the CPU.",
            ),
        ]
    ):
        messages = []
        req = {
            "job_id": f"ok-{idx}",
            "model_id": "qwen_edit_2511_q2_k",
            "prompt": "Brighten",
            "device": "cuda:0",
            "runtime_path": str(tmp_path / "sd-cli"),
            "bundle_dir": str(tmp_path),
            "image_path": str(image_path),
            "output_path": str(tmp_path / f"out-{idx}.png"),
            "scratch_directory": str(tmp_path / "scratch"),
        }
        image_edit.run_edit_job(
            req, threading.Event(), messages.append, sampler=lambda _d, m=mem: m
        )
        completed = json.loads(messages[-1].to_json())
        assert completed["type"] == "job_completed"
        assert completed["data"]["notes"] == expected_note


def test_engine_features_advertise_edit_placement():
    from localsr.worker.server import _engine_features

    features = _engine_features()
    assert "edit_placement" in features
    assert "edit_expert" in features


def test_12gb_card_runs_flux_klein_q4_at_1024_all_on_gpu():
    flux_q4 = model("Q4_0", "flux2-klein-4b")
    memory = EditMemory(64 * GIB, 60 * GIB, gpu_total=12 * GIB, gpu_free=int(10.66 * GIB))
    plan = plan_edit(flux_q4, memory, 1024)
    assert plan.gpu_budget == int(10.66 * GIB) - 1 * GIB
    assert plan.max_dimension == 1024
    assert (plan.text_encoder, plan.vae, plan.offload) == ("gpu", "gpu", False)


@pytest.mark.parametrize(
    "model_id,gpu_free_gib,requested,expected_dim,expected_place",
    [
        ("flux2_klein_4b_q4_0", 8.0, 1024, 1024, ("cpu", "gpu", True)),
        ("flux2_klein_4b_q4_0", 7.0, 1024, 768, ("cpu", "gpu", True)),
        ("flux2_klein_4b_q4_0", 5.5, 1024, 512, ("cpu", "gpu", True)),
        ("flux2_klein_4b_q4_0", 8.0, 768, 768, ("cpu", "gpu", True)),
        ("flux2_klein_4b_q8_0", 8.0, 1024, 768, ("cpu", "gpu", True)),
        ("flux2_klein_4b_q8_0", 7.0, 1024, 512, ("cpu", "gpu", True)),
        ("qwen_edit_2511_q2_k", 8.0, 1024, 512, ("cpu", "cpu", True)),
    ],
)
def test_8gb_card_picks_largest_size_that_fits(
    model_id, gpu_free_gib, requested, expected_dim, expected_place
):
    selected = next(m for m in image_edit.edit_catalog() if m["model_id"] == model_id)
    memory = EditMemory(64 * GIB, 60 * GIB, gpu_total=8 * GIB, gpu_free=int(gpu_free_gib * GIB))
    plan = plan_edit(selected, memory, requested)
    assert plan.max_dimension == expected_dim
    assert (plan.text_encoder, plan.vae, plan.offload) == expected_place


def test_discrete_gpu_size_fit_also_respects_host_ram():
    flux_q4 = model("Q4_0", "flux2-klein-4b")
    # 8 GiB system RAM (6 GiB free, 4 GiB reserve = 2 GiB headroom) cannot hold 1024 px
    # activations (4.0 GiB * 1.1 = 4.4 GiB) or 768 px (2.25 * 1.1 = 2.475 GiB), so it fits 512 px.
    tight_host = EditMemory(8 * GIB, 6 * GIB, gpu_total=24 * GIB, gpu_free=24 * GIB)
    plan = plan_edit(flux_q4, tight_host, 1024)
    assert plan.max_dimension == 512
    assert (plan.text_encoder, plan.vae, plan.offload) == ("gpu", "gpu", False)


def test_vram_limit_override_used_bounds_checked_and_ignored_on_unified(caplog):
    flux_q4 = model("Q4_0", "flux2-klein-4b")
    gpu_12 = EditMemory(64 * GIB, 60 * GIB, gpu_total=12 * GIB, gpu_free=int(10.66 * GIB))

    # Override replaces rule 1 budget: 6144 MiB (6 GiB) fits 768 px, not 1024 px.
    plan = plan_edit(flux_q4, gpu_12, 1024, vram_limit_mb=6144)
    assert plan.gpu_budget == 6144 * 1024**2
    assert plan.max_dimension == 768
    assert (plan.text_encoder, plan.vae, plan.offload) == ("cpu", "gpu", True)

    # 7680 MiB (7.5 GiB) allows 1024 px with offload; requesting 768 px fits completely on GPU.
    plan_75 = plan_edit(flux_q4, gpu_12, 1024, vram_limit_mb=7680)
    assert plan_75.gpu_budget == 7680 * 1024**2
    assert plan_75.max_dimension == 1024
    assert (plan_75.text_encoder, plan_75.vae, plan_75.offload) == ("cpu", "gpu", True)
    plan_75_768 = plan_edit(flux_q4, gpu_12, 768, vram_limit_mb=7680)
    assert plan_75_768.max_dimension == 768
    assert (plan_75_768.text_encoder, plan_75_768.vae, plan_75_768.offload) == ("gpu", "gpu", False)

    # #194: FLUX.2 klein 4B Q8_0 at 1024 px with the text encoder on a 12 GB card. Summed, the
    # parts need 12.3 GiB; staged, the text encoder needs 3.99 GiB + 4 GiB working, so it stays
    # at 1024 px with offload (the reporter measured a 7.3 GB peak, 11 s instead of 20 s).
    flux_q8 = model("Q8_0", "flux2-klein-4b")
    assert plan_edit(flux_q8, gpu_12, 1024).max_dimension == 1024
    te_gpu_flux_q8 = plan_edit(flux_q8, gpu_12, 1024, text_encoder="gpu")
    assert te_gpu_flux_q8.max_dimension == 1024
    assert (te_gpu_flux_q8.text_encoder, te_gpu_flux_q8.vae) == ("gpu", "gpu")
    assert te_gpu_flux_q8.offload

    # 0 keeps automatic rule 1.
    auto_plan = plan_edit(flux_q4, gpu_12, 1024, vram_limit_mb=0)
    assert auto_plan.max_dimension == 1024

    # Out-of-bounds values fail validation.
    for bad in (-1, 512, 1023, 12 * 1024 + 1, True):
        with pytest.raises(ValueError, match="edit_vram_limit_mb"):
            plan_edit(flux_q4, gpu_12, 1024, vram_limit_mb=bad)

    # Unified memory ignores vram_limit_mb with a log note and keeps the exact Mac plan.
    mac_24 = EditMemory(24 * GIB, 20 * GIB, unified=True)
    expected = plan_edit(flux_q4, mac_24, 1024)
    with caplog.at_level("INFO"):
        overridden = plan_edit(flux_q4, mac_24, 1024, vram_limit_mb=4096)
    assert overridden == expected
    assert "edit_vram_limit_mb" in caplog.text


def test_allow_any_size_keeps_requested_size_and_unified_plans_stay_identical():
    flux_q8 = model("Q8_0", "flux2-klein-4b")
    gpu_8 = EditMemory(64 * GIB, 60 * GIB, gpu_total=8 * GIB, gpu_free=8 * GIB)
    assert plan_edit(flux_q8, gpu_8, 1024).max_dimension == 768
    forced = plan_edit(flux_q8, gpu_8, 1024, allow_any_size=True)
    assert forced.max_dimension == 1024
    assert (forced.text_encoder, forced.vae, forced.offload) == ("cpu", "cpu", True)

    # Unified memory plans remain byte-identical across Mac tiers.
    qwen_q2 = model("Q2_K", "qwen-image-edit-2511")
    mac_24 = EditMemory(24 * GIB, 20 * GIB, unified=True)
    mac_plan = plan_edit(qwen_q2, mac_24, 1024)
    # Q2_K's estimate is its measured 40-step peak (7.31 GiB at 512 px) plus 2%.
    measured = int(int(7.31 * GIB) * 1.02)
    assert mac_plan == EditPlan(
        required_ram=measured,
        reserve_ram=int(24 * GIB * 0.10),
        gpu_budget=min(measured, int(24 * GIB * 0.60), 20 * GIB - int(24 * GIB * 0.10)),
        max_dimension=512,
        process_limit=int(
            (7_468_022_368 + 3_015_939_072 + 853_119_712 + 253_806_246) * 1.1 + int(1.5 * GIB)
        ),
        text_encoder="cpu",
        vae="cpu",
        offload=True,
    )


EDIT_OUT_OF_MEMORY = (
    "Not enough memory for this size. Choose a smaller size or let LocalSR "
    "place the models automatically."
)


def fail_edit(monkeypatch, tmp_path, returncode, output):
    """The error a CUDA edit raises when its guard exits with ``returncode`` after
    ``output``, and the job's ``error_message`` for it."""
    from PIL import Image

    from localsr.core.disk_space import failure_fields
    from localsr.core.memory_errors import DeviceOutOfMemoryError

    image_path = tmp_path / "source.png"
    Image.new("RGB", (128, 96)).save(image_path)
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in model()["files"]},
    )
    monkeypatch.setattr(image_edit, "resolve_edit_gpu", lambda _r, _d, _b: "CUDA0")
    (tmp_path / "scratch").mkdir()

    class OomProcess:
        def __init__(self, command, **_kwargs):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(output)
            self.returncode = returncode

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", OomProcess)
    req = {
        "job_id": "oom-edit",
        "model_id": "flux2_klein_4b_q4_0",
        "prompt": "Brighten",
        "device": "cuda:0",
        "max_dimension": 1024,
        "edit_allow_any_size": True,
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(image_path),
        "output_path": str(tmp_path / "out.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    mem_8g = EditMemory(64 * GIB, 60 * GIB, gpu_total=8 * GIB, gpu_free=8 * GIB)
    with pytest.raises(DeviceOutOfMemoryError) as caught:
        image_edit.run_edit_job(req, threading.Event(), lambda _: None, sampler=lambda _: mem_8g)
    fields = failure_fields(caught.value, req["output_path"], edit_request=req)
    assert set(fields) == {"error_message"}
    return caught.value, fields["error_message"]


SUPERVISOR_LOW_MEMORY = "Editing stopped to protect system memory: only 1.0 GiB of memory was left."


@pytest.mark.parametrize(
    "returncode,output,expected",
    [
        (1, b"ggml_vulkan: Error OutOfDeviceMemory\n", EDIT_OUT_OF_MEMORY),
        (1, b"CUDA error: out of memory\n", EDIT_OUT_OF_MEMORY),
        (75, SUPERVISOR_LOW_MEMORY.encode() + b"\n", SUPERVISOR_LOW_MEMORY),
        # The guard's own admission check: this size no longer fits.
        (
            75,
            b"Available memory changed before loading. Close apps and retry.\n",
            EDIT_OUT_OF_MEMORY,
        ),
    ],
)
def test_run_edit_job_surfaces_oom_from_sd_cli_and_supervisor(
    monkeypatch, tmp_path, returncode, output, expected
):
    error, message = fail_edit(monkeypatch, tmp_path, returncode, output)
    assert str(error) == expected
    assert message == expected


def supervisor_stop(memory, plan=GPU_PLAN, used=0, **signals):
    with pytest.raises(MemoryError) as caught:
        check_edit_pressure(memory, plan, 0, used, **signals)
    return str(caught.value)


@pytest.mark.parametrize(
    "stop,says",
    [
        (
            lambda: supervisor_stop(replace(GPU_HOST, available_ram=3 * GIB)),
            "only 3.0 GiB of memory",
        ),
        (
            lambda: supervisor_stop(
                replace(GPU_HOST, available_ram=10 * GIB, swap_used=int(1.5 * GIB)),
                tight_swap=GIB // 2,
            ),
            "swapped 1.0 GiB to disk while only 10.0 GiB of memory was available",
        ),
        (
            lambda: supervisor_stop(replace(GPU_HOST, memory_stall=35.0), stall_seconds=12.0),
            "waited for memory 35% of the time for 12 s",
        ),
        (
            lambda: supervisor_stop(GPU_HOST, used=23 * GIB),
            "the editor used 23.0 GiB, more than its 22.0 GiB limit. Choose a smaller size",
        ),
        (
            lambda: supervisor_stop(
                replace(MAC_RUNNING, pressure="critical"), MAC_PLAN, critical_samples=2
            ),
            "macOS reported critical memory pressure",
        ),
        (
            lambda: supervisor_stop(
                replace(
                    MAC_RUNNING, swap_used=3 * GIB, disk_free=6 * 10**9, disk_reserve=8 * 10**9
                ),
                MAC_PLAN,
            ),
            "Free up disk space",
        ),
    ],
    ids=["low-memory", "disk-swap", "memory-stall", "process-limit", "mac-critical", "mac-disk"],
)
def test_each_supervisor_stop_tells_the_user_what_happened(monkeypatch, tmp_path, stop, says):
    from localsr.core.memory_errors import DeviceOutOfMemoryError

    line = stop()
    error, message = fail_edit(monkeypatch, tmp_path, 75, f"sd-cli log\n{line}\n".encode())
    assert isinstance(error, DeviceOutOfMemoryError)
    assert message == line
    assert says in message
    assert "for this size" not in message


def test_run_edit_job_emits_log_note_when_vram_limit_ignored_on_unified(monkeypatch, tmp_path):
    from PIL import Image

    image_path = tmp_path / "source.png"
    Image.new("RGB", (128, 96)).save(image_path)
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in model()["files"]},
    )
    (tmp_path / "scratch").mkdir()

    class OkProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            Image.new("RGB", (128, 96), "green").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", OkProcess)
    messages = []
    req = {
        "job_id": "mac-ignore-vram",
        "model_id": "flux2_klein_4b_q4_0",
        "prompt": "Brighten",
        "device": "mps",
        "edit_vram_limit_mb": 4096,
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(image_path),
        "output_path": str(tmp_path / "out.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    mac_16 = EditMemory(16 * GIB, 14 * GIB, unified=True)
    image_edit.run_edit_job(req, threading.Event(), messages.append, sampler=lambda _: mac_16)
    logs = [
        json.loads(m.to_json())["data"]["message"]
        for m in messages
        if json.loads(m.to_json())["type"] == "log"
    ]
    assert any("edit_vram_limit_mb" in line for line in logs)


def test_allow_any_size_does_not_lift_the_mac_limits():
    # An oversized edit in unified memory would swap the whole Mac, so the limits hold.
    qwen_q2 = model("Q2_K", "qwen-image-edit-2511")
    mac_24 = EditMemory(24 * GIB, 20 * GIB, unified=True)
    assert plan_edit(qwen_q2, mac_24, 1024, allow_any_size=True) == plan_edit(qwen_q2, mac_24, 1024)
    assert plan_edit(qwen_q2, mac_24, 1024, allow_any_size=True).max_dimension == 512


def test_4gb_and_6gb_cards_admit_small_models_with_cpu_encoders_and_offload():
    flux2_q4 = model("Q4_0", "flux2-klein-4b")
    flux2_q8 = model("Q8_0", "flux2-klein-4b")
    flux3_q4 = model("Q4_K_M", "flux-3-image-klein")

    assert flux2_q4["min_vram_gb"] == 4
    assert flux3_q4["min_vram_gb"] == 4
    assert flux2_q8["min_vram_gb"] == 6

    gpu_4 = EditMemory(32 * GIB, 24 * GIB, gpu_total=4 * GIB, gpu_free=int(3.5 * GIB))
    for selected in (flux2_q4, flux3_q4):
        plan = plan_edit(selected, gpu_4, 1024)
        assert plan.text_encoder == "cpu"
        assert plan.vae == "cpu"
        assert plan.offload is True
        assert plan.max_dimension == 512
        assert plan.gpu_budget == int(3.5 * GIB) - 1 * GIB

    # Busy 4 GB card still refuses when too little VRAM is free.
    busy_4 = EditMemory(32 * GIB, 24 * GIB, gpu_total=4 * GIB, gpu_free=2 * GIB)
    with pytest.raises(MemoryError, match="GB free GPU memory"):
        plan_edit(flux2_q4, busy_4, 512)

    # 6 GB card admits FLUX.2 klein Q8_0 (text encoder on CPU, offload on, 512 px) and Q4_0.
    gpu_6 = EditMemory(32 * GIB, 24 * GIB, gpu_total=6 * GIB, gpu_free=5 * GIB)
    plan_q8 = plan_edit(flux2_q8, gpu_6, 1024)
    assert (plan_q8.text_encoder, plan_q8.vae, plan_q8.offload) == ("cpu", "cpu", True)
    assert plan_q8.max_dimension == 512
    plan_q4 = plan_edit(flux2_q4, gpu_6, 1024)
    assert plan_q4.text_encoder == "cpu"
    assert plan_q4.offload is True
    assert plan_q4.max_dimension == 512


def test_8gb_12gb_16gb_plans_stay_unchanged():
    qwen_q2 = model("Q2_K", "qwen-image-edit-2511")
    qwen_q3 = model("Q3_K_S", "qwen-image-edit-2511")
    qwen_q4 = model("Q4_K_M", "qwen-image-edit-2511")
    flux2_q4 = model("Q4_0", "flux2-klein-4b")
    flux2_q8 = model("Q8_0", "flux2-klein-4b")

    gpu_8 = EditMemory(64 * GIB, 60 * GIB, gpu_total=8 * GIB, gpu_free=8 * GIB)
    assert plan_edit(qwen_q2, gpu_8, 1024) == EditPlan(
        required_ram=int((3_015_939_072 + 853_119_712) * 1.1),
        reserve_ram=int(64 * GIB * 0.10),
        gpu_budget=7 * GIB,
        max_dimension=512,
        process_limit=int((7_468_022_368 + 3_015_939_072 + 853_119_712 + 253_806_246) * 1.1 + GIB),
        text_encoder="cpu",
        vae="cpu",
        offload=True,
    )
    assert plan_edit(flux2_q4, gpu_8, 1024).max_dimension == 1024
    assert plan_edit(flux2_q8, gpu_8, 1024).max_dimension == 768
    # Busy 8 GB card keeps the 4 GiB budget floor.
    with pytest.raises(MemoryError, match="GB free GPU memory"):
        plan_edit(flux2_q4, EditMemory(64 * GIB, 60 * GIB, gpu_total=8 * GIB, gpu_free=4 * GIB))

    gpu_12 = EditMemory(64 * GIB, 60 * GIB, gpu_total=12 * GIB, gpu_free=int(10.66 * GIB))
    plan_12 = plan_edit(qwen_q3, gpu_12, 1024)
    assert (plan_12.max_dimension, plan_12.text_encoder, plan_12.vae) == (512, "cpu", "cpu")
    plan_12_full = plan_edit(
        qwen_q3, EditMemory(64 * GIB, 60 * GIB, gpu_total=12 * GIB, gpu_free=12 * GIB), 1024
    )
    assert (plan_12_full.max_dimension, plan_12_full.text_encoder, plan_12_full.vae) == (
        512,
        "cpu",
        "gpu",
    )
    assert plan_edit(flux2_q4, gpu_12, 1024).offload is False

    gpu_16 = EditMemory(64 * GIB, 60 * GIB, gpu_total=16 * GIB, gpu_free=15 * GIB)
    plan_16 = plan_edit(qwen_q4, gpu_16, 1024)
    assert (plan_16.max_dimension, plan_16.text_encoder, plan_16.vae, plan_16.offload) == (
        512,
        "cpu",
        "gpu",
        True,
    )


def test_allow_over_minimum_plans_cpu_offload_512_and_keeps_oom_errors(
    monkeypatch, tmp_path, caplog
):
    qwen_q2 = model("Q2_K", "qwen-image-edit-2511")
    flux2_q8 = model("Q8_0", "flux2-klein-4b")
    gpu_4 = EditMemory(32 * GIB, 24 * GIB, gpu_total=4 * GIB, gpu_free=int(3.5 * GIB))
    gpu_6 = EditMemory(32 * GIB, 24 * GIB, gpu_total=6 * GIB, gpu_free=5 * GIB)

    # Refused by default when model minimum exceeds the card.
    with pytest.raises(MemoryError, match="GB GPU"):
        plan_edit(flux2_q8, gpu_4, 1024)
    with pytest.raises(MemoryError, match="GB GPU"):
        plan_edit(qwen_q2, gpu_4, 1024)
    with pytest.raises(MemoryError, match="GB GPU"):
        plan_edit(qwen_q2, gpu_6, 1024)

    # Planned with CPU encoders, offload on, and smallest edit size when enabled.
    for selected, mem in ((flux2_q8, gpu_4), (qwen_q2, gpu_4), (qwen_q2, gpu_6)):
        plan = plan_edit(
            selected,
            mem,
            1024,
            text_encoder="gpu",
            vae="gpu",
            allow_any_size=True,
            allow_over_minimum=True,
        )
        assert (plan.text_encoder, plan.vae, plan.offload, plan.max_dimension) == (
            "cpu",
            "cpu",
            True,
            512,
        )

    # Unified memory ignores allow_over_minimum and still enforces Mac tiers.
    mac_24 = EditMemory(24 * GIB, 20 * GIB, unified=True)
    with caplog.at_level("INFO"):
        with pytest.raises(MemoryError, match="GB of memory on this Mac"):
            plan_edit(model("Q8_0", "qwen-image-edit-2511"), mac_24, 512, allow_over_minimum=True)
    assert "edit_allow_over_minimum" in caplog.text

    # Over-minimum on a 4 GB card still refuses when system RAM cannot hold the offloaded diffusion.
    qwen_q4 = model("Q4_K_M", "qwen-image-edit-2511")
    gpu_4_16g = EditMemory(16 * GIB, 11 * GIB, gpu_total=4 * GIB, gpu_free=int(3.5 * GIB))
    with pytest.raises(MemoryError, match="GB is free now"):
        plan_edit(qwen_q4, gpu_4_16g, 512, allow_over_minimum=True)

    # Request validation checks edit_allow_over_minimum boolean and forwards it to planning.
    bad_req = {
        "model_id": qwen_q2["model_id"],
        "prompt": "Brighten",
        "device": "cuda:0",
        "edit_allow_over_minimum": "yes",
    }
    with pytest.raises(ValueError, match="edit_allow_over_minimum"):
        image_edit.validate_request(bad_req)

    # Out-of-memory failure during an over-minimum run still surfaces the clear OOM message.
    from PIL import Image

    from localsr.core.memory_errors import DeviceOutOfMemoryError

    image_path = tmp_path / "source.png"
    Image.new("RGB", (128, 96)).save(image_path)
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in qwen_q2["files"]},
    )
    monkeypatch.setattr(image_edit, "resolve_edit_gpu", lambda _r, _d, _b: "CUDA0")
    (tmp_path / "scratch").mkdir()

    class OomProcess:
        def __init__(self, command, **_kwargs):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"CUDA error: out of memory\n")
            self.returncode = 1

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", OomProcess)
    req = {
        "job_id": "oom-over-min",
        "model_id": qwen_q2["model_id"],
        "prompt": "Brighten",
        "device": "cuda:0",
        "max_dimension": 1024,
        "edit_allow_over_minimum": True,
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(image_path),
        "output_path": str(tmp_path / "out.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    with pytest.raises(DeviceOutOfMemoryError, match="Not enough memory"):
        image_edit.run_edit_job(req, threading.Event(), lambda _: None, sampler=lambda _: gpu_4)


def test_a_runtime_crash_gives_one_plain_line_and_keeps_the_runtime_output_in_the_log(
    monkeypatch, tmp_path
):
    """sd-cli's last lines name model files and folders: they belong in the log, the status
    line says what stopped and what to do."""
    output = b"".join(
        f"[ERROR] ggml.c:{line}: failed in /Users/someone/models/qwen.gguf\n".encode()
        for line in range(14)
    )

    class CrashedProcess:
        def __init__(self, command, **_kwargs):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(output)
            self.returncode = 3

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", CrashedProcess)
    logged: list[str] = []
    with pytest.raises(RuntimeError) as caught:
        image_edit.run_guarded(
            ["sd-cli"],
            GPU_PLAN,
            GPU_HOST,
            tmp_path,
            threading.Event(),
            on_line=lambda _line: None,
            on_wait=lambda: None,
            what="Removing reflections",
            log=logged.append,
        )
    message = str(caught.value)
    assert message == (
        "Removing reflections stopped unexpectedly (exit 3). Try again; if it keeps "
        "happening, use Help > Report a problem."
    )
    assert "\n" not in message and "/Users/" not in message
    assert len(logged) == 1 and "exit 3" in logged[0]
    assert "ggml.c:13: failed in /Users/someone/models/qwen.gguf" in logged[0]


# ------------------------------------------------- Mage-Flow runs on the CPU on every GPU


def test_the_catalog_says_which_models_run_on_the_cpu():
    """Mage-Flow's diffusion transformer gave blank output on Metal and a collage of noise on
    an RX 9060 XT (Vulkan); CUDA and ROCm are unverified. The catalog carries the rule, for
    LocalSR's bundle and for own files of that family."""
    from localsr.core.edit_memory import runs_on_cpu

    assert [m["model_id"] for m in image_edit.edit_catalog() if runs_on_cpu(m)] == [
        "mage_flow_edit_turbo_q6_k"
    ]
    assert image_edit.CUSTOM_EDIT_FAMILIES["mage-flow-edit-turbo"]["cpu_only"] is True


@pytest.mark.parametrize(
    "device,backend,rocm",
    [("mps", "", False), ("cuda:0", "", False), ("cuda:0", "", True), ("cuda:1", "VULKAN", False)],
)
def test_mage_runs_on_the_cpu_backend_on_every_gpu_backend(device, backend, rocm):
    mage = model("Q6_K", "mage-flow-edit-turbo")
    files = {entry["role"]: Path("/models") / entry["filename"] for entry in mage["files"]}
    plan = EditPlan(16 * GIB, 4 * GIB, 6 * GIB, 512, 16 * GIB, "cpu", "cpu", True)
    command = image_edit.build_edit_command(
        "/runtime/sd-cli",
        mage,
        files,
        "ref.png",
        "out.png",
        "Add snow",
        plan,
        device,
        4,
        42,
        (512, 384),
        rocm=rocm,
        backend=backend,
        gpu_override="Vulkan1" if backend else None,
    )
    assert command[command.index("--backend") + 1] == "cpu"
    assert image_edit.placement_note(mage, plan, device) == (
        "Diffusion model, text encoder, and VAE ran on the CPU."
    )


def test_mage_beside_a_dedicated_gpu_is_admitted_on_system_memory_not_vram():
    from localsr.core.edit_memory import estimate_edit_memory

    mage = model("Q6_K", "mage-flow-edit-turbo")
    # A 4 GB card would be refused for any GPU edit; the CPU run needs none of it.
    roomy = EditMemory(64 * GIB, 60 * GIB, gpu_total=4 * GIB, gpu_free=3 * GIB)
    plan = plan_edit(mage, roomy, 1024, text_encoder="gpu", vae="gpu")
    assert (plan.text_encoder, plan.vae) == ("cpu", "cpu")
    assert plan.max_dimension == 1024
    # The transformer lives in system memory too, as on a Mac.
    assert plan.required_ram == estimate_edit_memory(mage, True, 1024)
    assert plan.reserve_ram == reserve_for(64 * GIB)
    assert plan.process_limit >= plan.required_ram
    # Less free memory picks a smaller size, then refuses with what it needs.
    needed_512 = estimate_edit_memory(mage, True, 512)
    tight = EditMemory(
        32 * GIB, needed_512 + reserve_for(32 * GIB) + GIB, gpu_total=16 * GIB, gpu_free=16 * GIB
    )
    assert plan_edit(mage, tight, 1024).max_dimension == 512
    with pytest.raises(MemoryError, match="GB is free now"):
        plan_edit(mage, EditMemory(16 * GIB, 6 * GIB, gpu_total=16 * GIB, gpu_free=16 * GIB), 512)


def test_a_mage_edit_on_a_vulkan_pc_runs_on_the_cpu_without_picking_a_gpu(monkeypatch, tmp_path):
    from PIL import Image

    mage = model("Q6_K", "mage-flow-edit-turbo")
    request = {
        "job_id": "mage-edit",
        "model_id": mage["model_id"],
        "prompt": "Add snow.",
        "device": "cuda:0",
        "edit_text_encoder": "gpu",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(tmp_path / "source.png"),
        "output_path": str(tmp_path / "output.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    (tmp_path / "scratch").mkdir()
    (tmp_path / "runtime.json").write_text('{"backend": "VULKAN"}')
    Image.new("RGB", (128, 96)).save(request["image_path"])
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in mage["files"]},
    )
    monkeypatch.setattr(
        image_edit, "resolve_edit_gpu", lambda *_: pytest.fail("a CPU edit picks no GPU")
    )
    captured = []

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            captured.append(native)
            Image.new("RGB", (128, 96), "blue").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    messages = []
    # 2 GB of VRAM free would be too little for a GPU edit of this bundle at any size.
    memory = EditMemory(64 * GIB, 56 * GIB, gpu_total=8 * GIB, gpu_free=2 * GIB)
    image_edit.run_edit_job(request, threading.Event(), messages.append, sampler=lambda _: memory)
    native = captured[0]
    assert native[native.index("--backend") + 1] == "cpu"
    completed = json.loads(messages[-1].to_json())
    assert completed["type"] == "job_completed"
    assert completed["data"]["notes"].startswith("Diffusion model, text encoder, and VAE ran on")


def _run_stub_edit(
    monkeypatch,
    tmp_path: Path,
    source_pixels: np.ndarray,
    mask_pixels: np.ndarray | None,
    *,
    max_dimension: int = 512,
    custom: bool = False,
) -> tuple[Path, list[list[str]]]:
    from PIL import Image

    src_path = tmp_path / "source.png"
    out_path = tmp_path / "output.png"
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    Image.fromarray(source_pixels, mode="RGB").save(src_path)

    mask_path: Path | None = None
    if mask_pixels is not None:
        mask_path = tmp_path / "mask.png"
        Image.fromarray(mask_pixels, mode="L").save(mask_path)

    selected = model()
    if custom:
        custom_files = {}
        for role in ("diffusion", "text_encoder", "vae"):
            path = tmp_path / f"custom-{role}.gguf"
            path.write_bytes(b"x" * 1024)
            custom_files[role] = str(path)
        request = {
            "job_id": "masked-custom-edit",
            "model_id": image_edit.CUSTOM_EDIT_MODEL_ID,
            "family": "flux2-klein",
            "custom_files": custom_files,
            "prompt": "Change the painted part.",
            "device": "mps",
            "max_dimension": max_dimension,
            "runtime_path": str(tmp_path / "sd-cli"),
            "bundle_dir": "",
            "image_path": str(src_path),
            "output_path": str(out_path),
            "scratch_directory": str(scratch),
        }
    else:
        request = {
            "job_id": "masked-edit",
            "model_id": selected["model_id"],
            "prompt": "Change the painted part.",
            "device": "mps",
            "max_dimension": max_dimension,
            "runtime_path": str(tmp_path / "sd-cli"),
            "bundle_dir": str(tmp_path),
            "image_path": str(src_path),
            "output_path": str(out_path),
            "scratch_directory": str(scratch),
        }
    if mask_path is not None:
        request["mask_path"] = str(mask_path)

    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in selected["files"]},
    )
    captured: list[list[str]] = []

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            captured.append(native)
            w = int(native[native.index("-W") + 1])
            h = int(native[native.index("-H") + 1])
            Image.new("RGB", (w, h), (220, 40, 80)).save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    memory = EditMemory(64 * GIB, 56 * GIB, unified=True)
    image_edit.run_edit_job(request, threading.Event(), lambda _: None, sampler=lambda _: memory)
    return out_path, captured


@pytest.mark.parametrize("custom", [False, True], ids=["catalog", "custom"])
def test_a_masked_edit_keeps_photo_size_and_exact_original_pixels_outside_the_mask(
    monkeypatch, tmp_path, custom
):
    from PIL import Image

    height, width = 900, 1200
    rng = np.random.default_rng(7)
    source = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
    mask = np.zeros((height, width), dtype=np.uint8)
    mask[320:480, 420:620] = 255
    # Soft band around the solid centre.
    mask[310:320, 420:620] = 128

    out_path, captured = _run_stub_edit(monkeypatch, tmp_path, source, mask, custom=custom)
    with Image.open(out_path) as out_img:
        assert out_img.size == (width, height)
        out_arr = np.asarray(out_img)

    # Every unpainted pixel equals the source byte for byte.
    outside = mask == 0
    assert np.array_equal(out_arr[outside], source[outside])
    # Solid painted centre got the model's fill (220, 40, 80).
    inside = mask == 255
    assert np.array_equal(out_arr[inside], np.broadcast_to((220, 40, 80), out_arr[inside].shape))
    # Soft edge sits strictly between original and fill on at least some pixels.
    assert not np.array_equal(out_arr[315, 500], source[315, 500])
    # The window edited at 512 px rather than shrinking the whole 1200 x 900 photo to 512 x 384.
    native = captured[0]
    w_sent = int(native[native.index("-W") + 1])
    h_sent = int(native[native.index("-H") + 1])
    assert max(w_sent, h_sent) <= 512


def test_a_masked_edit_at_the_photo_border_keeps_border_pixels_edited_and_outside_exact(
    monkeypatch, tmp_path
):
    from PIL import Image

    height, width = 800, 1000
    rng = np.random.default_rng(13)
    source = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
    mask = np.zeros((height, width), dtype=np.uint8)
    # Touch top, left, and bottom-right corner borders.
    mask[0:120, 0:200] = 255
    mask[700:800, 850:1000] = 255

    out_path, _ = _run_stub_edit(monkeypatch, tmp_path, source, mask)
    with Image.open(out_path) as out_img:
        assert out_img.size == (width, height)
        out_arr = np.asarray(out_img)

    outside = mask == 0
    assert np.array_equal(out_arr[outside], source[outside])
    assert tuple(out_arr[0, 0]) == (220, 40, 80)
    assert tuple(out_arr[799, 999]) == (220, 40, 80)


def test_an_empty_mask_behaves_like_no_mask(monkeypatch, tmp_path):
    from PIL import Image

    height, width = 900, 1200
    source = np.full((height, width, 3), 64, dtype=np.uint8)
    empty_mask = np.zeros((height, width), dtype=np.uint8)

    out_path, _ = _run_stub_edit(monkeypatch, tmp_path, source, empty_mask, max_dimension=512)
    with Image.open(out_path) as out_img:
        assert out_img.size == image_edit.edit_dimensions(width, height, 512)


def test_engine_features_advertise_edit_mask():
    from localsr.worker.server import _engine_features

    assert "edit_mask" in _engine_features([])


def test_validate_edit_job_checks_mask_path(tmp_path):
    from localsr.worker.request_validation import InvalidRequest, validate_edit_job

    base = _sample_edit_request()
    mask = tmp_path / "mask.png"
    mask.write_bytes(b"png")
    validate_edit_job({**base, "mask_path": str(mask)})
    validate_edit_job({**base, "mask_path": None})

    for bad in ("", "   ", "/bad\0path.png"):
        with pytest.raises(InvalidRequest):
            validate_edit_job({**base, "mask_path": bad})


def test_edit_catalog_max_references():
    raw = image_edit._catalog_entries()
    for entry in raw:
        family = entry["family"]
        if family == "qwen-image-edit-2511":
            assert entry["max_references"] == 2
        elif family == "flux2-klein-4b":
            assert entry["max_references"] == 3
        else:
            assert entry.get("max_references", 0) == 0
    assert (
        image_edit.model_max_references(
            {"model_id": image_edit.CUSTOM_EDIT_MODEL_ID, "max_references": 2}
        )
        == 0
    )


def test_engine_features_advertise_edit_references():
    from localsr.worker.server import _engine_features

    assert "edit_references" in _engine_features([])


def test_validate_edit_job_checks_reference_paths(tmp_path):
    from localsr.worker.request_validation import InvalidRequest, validate_edit_job

    base = _sample_edit_request()
    ref1 = tmp_path / "ref1.png"
    ref1.write_bytes(b"png")
    validate_edit_job({**base, "reference_paths": [str(ref1)]})
    validate_edit_job({**base, "reference_paths": None})

    for bad in ("not-a-list", [""], ["/bad\0ref.png"]):
        with pytest.raises(InvalidRequest):
            validate_edit_job({**base, "reference_paths": bad})


def test_stub_runtime_receives_photo_then_references_in_order(monkeypatch, tmp_path):
    from PIL import Image

    src_path = tmp_path / "photo.png"
    ref1_path = tmp_path / "ref1.jpg"
    ref2_path = tmp_path / "ref2.png"
    out_path = tmp_path / "out.png"
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    Image.new("RGB", (800, 600), (10, 20, 30)).save(src_path)
    # Give ref1 EXIF orientation 6 (90 CW -> 1200x600 becomes 600x1200) and distinct color.
    ref1_img = Image.new("RGB", (1200, 600), (40, 200, 60))
    exif = ref1_img.getexif()
    exif[274] = 6
    ref1_img.save(ref1_path, exif=exif)
    Image.new("RGB", (1024, 512), (200, 80, 40)).save(ref2_path)

    selected = model("Q2_K", "qwen-image-edit-2511")
    request = {
        "job_id": "refs-in-order",
        "model_id": selected["model_id"],
        "prompt": "Put the jacket from image 2 and colors from image 3 on the photo.",
        "device": "mps",
        "max_dimension": 512,
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(src_path),
        "reference_paths": [str(ref1_path), str(ref2_path)],
        "output_path": str(out_path),
        "scratch_directory": str(scratch),
    }

    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in selected["files"]},
    )
    captured_cmds: list[list[str]] = []
    captured_ref_details: list[tuple[str, tuple[int, int], tuple[int, int, int]]] = []

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            captured_cmds.append(native)
            for idx, token in enumerate(native):
                if token == "-r":
                    path = Path(native[idx + 1])
                    with Image.open(path) as img:
                        captured_ref_details.append((path.name, img.size, img.getpixel((0, 0))))
            w = int(native[native.index("-W") + 1])
            h = int(native[native.index("-H") + 1])
            Image.new("RGB", (w, h), (100, 110, 120)).save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    memory = EditMemory(64 * GIB, 56 * GIB, unified=True)
    image_edit.run_edit_job(request, threading.Event(), lambda _: None, sampler=lambda _: memory)

    native = captured_cmds[0]
    assert "--increase-ref-index" not in native
    r_paths = [native[i + 1] for i, tok in enumerate(native) if tok == "-r"]
    assert len(r_paths) == 3
    assert [name for name, _, _ in captured_ref_details] == [
        "reference.png",
        "ref_2.png",
        "ref_3.png",
    ]
    # Photo 800x600 -> 512x384; rotated ref1 600x1200 -> 256x512; ref2 1024x512 -> 512x256.
    assert captured_ref_details[0][1] == image_edit.edit_dimensions(800, 600, 512)
    assert captured_ref_details[1][1] == image_edit.edit_dimensions(600, 1200, 512)
    assert captured_ref_details[2][1] == image_edit.edit_dimensions(1024, 512, 512)
    assert captured_ref_details[0][2] == (10, 20, 30)
    assert captured_ref_details[2][2] == (200, 80, 40)


def test_masked_edit_passes_window_as_image_1_and_whole_references(monkeypatch, tmp_path):
    from PIL import Image

    src_path = tmp_path / "photo.png"
    mask_path = tmp_path / "mask.png"
    ref_path = tmp_path / "ref.png"
    out_path = tmp_path / "out.png"
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    # Photo: left half red, right half blue; mask only covers left corner so window is red.
    source = np.zeros((1000, 1600, 3), dtype=np.uint8)
    source[:, :800] = (200, 10, 10)
    source[:, 800:] = (10, 10, 200)
    Image.fromarray(source, mode="RGB").save(src_path)

    mask = np.zeros((1000, 1600), dtype=np.uint8)
    mask[100:220, 100:260] = 255
    Image.fromarray(mask, mode="L").save(mask_path)

    # Whole reference: left half green, right half yellow.
    ref_arr = np.zeros((1000, 1000, 3), dtype=np.uint8)
    ref_arr[:, :500] = (10, 220, 10)
    ref_arr[:, 500:] = (220, 220, 10)
    Image.fromarray(ref_arr, mode="RGB").save(ref_path)

    selected = model("Q2_K", "qwen-image-edit-2511")
    request = {
        "job_id": "masked-with-ref",
        "model_id": selected["model_id"],
        "prompt": "Replace the painted area with the object from image 2.",
        "device": "mps",
        "max_dimension": 512,
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(src_path),
        "mask_path": str(mask_path),
        "reference_paths": [str(ref_path)],
        "output_path": str(out_path),
        "scratch_directory": str(scratch),
    }
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in selected["files"]},
    )
    seen_refs: list[tuple[tuple[int, int], tuple[int, int, int], tuple[int, int, int]]] = []

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            for idx, token in enumerate(native):
                if token == "-r":
                    with Image.open(native[idx + 1]) as img:
                        seen_refs.append(
                            (
                                img.size,
                                img.getpixel((0, 0)),
                                img.getpixel((img.width - 1, img.height - 1)),
                            )
                        )
            w = int(native[native.index("-W") + 1])
            h = int(native[native.index("-H") + 1])
            Image.new("RGB", (w, h), (90, 90, 90)).save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    memory = EditMemory(64 * GIB, 56 * GIB, unified=True)
    image_edit.run_edit_job(request, threading.Event(), lambda _: None, sampler=lambda _: memory)

    assert len(seen_refs) == 2
    # Image 1 is the cropped red window; image 2 is the whole reference (green on left, yellow on right).
    assert seen_refs[0][1] == (200, 10, 10)
    assert seen_refs[0][2] == (200, 10, 10)
    assert seen_refs[1][0] == (512, 512)
    assert seen_refs[1][1] == (10, 220, 10)
    assert seen_refs[1][2] == (220, 220, 10)


def test_more_references_than_model_takes_is_refused(tmp_path):
    qwen = model("Q2_K", "qwen-image-edit-2511")
    klein = model("Q4_0", "flux2-klein-4b")
    mage = model("Q6_K", "mage-flow-edit-turbo")

    base = {
        "prompt": "Change sky",
        "max_dimension": 512,
        "steps": 4,
        "seed": 42,
        "accepted_terms": True,
    }
    image_edit.validate_request(
        {**base, "model_id": qwen["model_id"], "reference_paths": ["/a.png", "/b.png"]}
    )
    with pytest.raises(ValueError, match="at most 2 references"):
        image_edit.validate_request(
            {
                **base,
                "model_id": qwen["model_id"],
                "reference_paths": ["/a.png", "/b.png", "/c.png"],
            }
        )

    image_edit.validate_request(
        {
            **base,
            "model_id": klein["model_id"],
            "reference_paths": ["/a.png", "/b.png", "/c.png"],
        }
    )
    with pytest.raises(ValueError, match="at most 3 references"):
        image_edit.validate_request(
            {
                **base,
                "model_id": klein["model_id"],
                "reference_paths": ["/a.png", "/b.png", "/c.png", "/d.png"],
            }
        )

    with pytest.raises(ValueError, match="takes no reference images"):
        image_edit.validate_request(
            {**base, "model_id": mage["model_id"], "reference_paths": ["/a.png"]}
        )

    custom_files = {}
    for role in ("diffusion", "text_encoder", "vae"):
        p = tmp_path / f"{role}.gguf"
        p.write_bytes(b"x" * 16)
        custom_files[role] = str(p)
    with pytest.raises(ValueError, match="takes no reference images"):
        image_edit.validate_request(
            {
                **base,
                "model_id": image_edit.CUSTOM_EDIT_MODEL_ID,
                "family": "flux2-klein",
                "custom_files": custom_files,
                "reference_paths": ["/a.png"],
            }
        )


def _fixture_edit_request(tmp_path, monkeypatch, *, on_run=None):
    from PIL import Image

    request = {
        "job_id": "fixture-edit",
        "model_id": model()["model_id"],
        "prompt": "Change the background.",
        "device": "mps",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(tmp_path / "source.png"),
        "output_path": str(tmp_path / "output.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    (tmp_path / "scratch").mkdir()
    Image.new("RGB", (128, 96)).save(request["image_path"])
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in model()["files"]},
    )

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            Image.new("RGB", (128, 96), "red").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"fixture log\n")
            self.returncode = 0
            if on_run:
                on_run()

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    return request


def test_a_finished_edit_says_its_notes_are_not_a_skipped_fix(monkeypatch, tmp_path):
    request = _fixture_edit_request(tmp_path, monkeypatch)
    messages = []
    memory = EditMemory(26 * GIB, 25 * GIB, unified=True)
    image_edit.run_edit_job(request, threading.Event(), messages.append, sampler=lambda _: memory)
    completed = json.loads(messages[-1].to_json())["data"]
    assert completed["notes"]
    assert completed["notes_are_info"] is True


def test_a_cancel_after_the_save_status_keeps_the_finished_edit(monkeypatch, tmp_path):
    cancel = threading.Event()
    request = _fixture_edit_request(tmp_path, monkeypatch)
    messages = []
    published_after = []
    real_publish = image_edit.publish_output

    def emit(message):
        messages.append(message)
        # The window's Cancel can still arrive between the status and the rename.
        if json.loads(message.to_json())["type"] == "engine_status":
            cancel.set()

    def watching_publish(staged, output, cancel_event=None, **kw):
        published_after.append(len(messages))
        return real_publish(staged, output, cancel_event, **kw)

    monkeypatch.setattr(image_edit, "publish_output", watching_publish)
    memory = EditMemory(26 * GIB, 25 * GIB, unified=True)
    image_edit.run_edit_job(request, cancel, emit, sampler=lambda _: memory)
    assert cancel.is_set()
    assert Path(request["output_path"]).is_file()
    assert json.loads(messages[-1].to_json())["type"] == "job_completed"
    kinds = [json.loads(m.to_json()) for m in messages]
    saving = [
        i
        for i, m in enumerate(kinds)
        if m["type"] == "engine_status" and m["data"]["message"].startswith("Writing a ")
    ]
    assert saving, "no save status was sent"
    assert kinds[saving[0]]["data"]["message"] == (
        "Writing a 128 \N{MULTIPLICATION SIGN} 96 PNG (0.0 MP)."
    )
    assert published_after == [saving[0] + 1]


def test_apply_edit_mask_preserves_transparency_on_palette_la_and_pa_images():
    import io

    from PIL import Image

    w, h = 16, 16
    box = (4, 4, 12, 12)
    mask = np.zeros((h, w), dtype=np.float32)
    mask[6:10, 6:10] = 1.0
    edited_window = Image.new("RGB", (8, 8), (200, 50, 90))

    # 1. Palette PNG with tRNS chunk (transparent, translucent, and opaque palette indices).
    rgba_src = Image.new("RGBA", (w, h), (10, 20, 30, 0))
    p_raw = Image.new("P", (w, h), 0)
    p_raw.putpalette([10, 20, 30, 0, 40, 80, 120, 255, 150, 60, 30, 128], rawmode="RGBA")
    for y in range(h):
        for x in range(w):
            if (x + y) % 3 == 0:
                rgba_src.putpixel((x, y), (40, 80, 120, 255))
                p_raw.putpixel((x, y), 1)
            elif (x + y) % 3 == 1:
                rgba_src.putpixel((x, y), (150, 60, 30, 128))
                p_raw.putpixel((x, y), 2)
    buf = io.BytesIO()
    p_raw.save(buf, format="PNG")
    buf.seek(0)
    p_trns = Image.open(buf)
    assert p_trns.mode == "P" and p_trns.has_transparency_data

    # 2. LA (greyscale + alpha) image.
    la_src = Image.new("LA", (w, h), (30, 0))
    la_src.putpixel((2, 2), (210, 255))
    la_src.putpixel((7, 7), (180, 90))
    la_src.putpixel((8, 8), (90, 255))

    # 3. PA (palette + alpha) image.
    pa_src = rgba_src.convert("PA")
    assert pa_src.mode == "PA"

    for label, orig in (("P+tRNS", p_trns), ("LA", la_src), ("PA", pa_src)):
        expected_rgba = np.asarray(orig.convert("RGBA"), dtype=np.uint8)
        composed = image_edit.apply_edit_mask(orig, edited_window, mask, box)
        assert composed.mode == "RGBA", f"{label} dropped alpha ({composed.mode})"
        out_arr = np.asarray(composed, dtype=np.uint8)
        outside = mask <= 0.0
        inside = mask >= 1.0
        assert np.array_equal(out_arr[outside], expected_rgba[outside]), label
        assert np.array_equal(out_arr[..., 3], expected_rgba[..., 3]), (
            f"{label} alpha changed inside or outside mask"
        )
        assert np.array_equal(
            out_arr[inside][..., :3],
            np.broadcast_to((200, 50, 90), out_arr[inside][..., :3].shape),
        ), label

    opaque_rgb = Image.new("RGB", (w, h), (10, 20, 30))
    assert image_edit.apply_edit_mask(opaque_rgb, edited_window, mask, box).mode == "RGB"


@pytest.mark.parametrize(
    ("installed", "available", "quantization", "expected"),
    [(36, 24, "Q6_K", 512), (48, 20, "Q3_K_S", 768), (48, 17, "Q3_K_S", 512)],
)
def test_mac_edit_automatic_size_descends_with_live_memory(
    installed, available, quantization, expected
):
    selected = model(quantization, "qwen-image-edit-2511")
    memory = EditMemory(installed * GIB, available * GIB, unified=True)
    assert plan_edit(selected, memory, 1024).max_dimension == expected


def test_edit_cpu_memory_and_only_cpu_model_can_run(monkeypatch):
    from localsr.core import edit_memory

    host = EditMemory(16 * GIB, int(11.2 * GIB))
    monkeypatch.setattr(edit_memory, "read_host_memory", lambda unified: host)
    assert edit_memory.read_edit_memory("cpu") == host
    mage = model("Q6_K", "mage-flow-edit-turbo")
    qwen = model("Q6_K", "qwen-image-edit-2511")
    request = {"device": "cpu", "prompt": "Add snow."}
    assert image_edit.validate_request({**request, "model_id": mage["model_id"]}) == mage
    with pytest.raises(ValueError, match="Mage-Flow"):
        image_edit.validate_request({**request, "model_id": qwen["model_id"]})


def test_edit_uses_exact_free_host_bytes_for_pc_reserve():
    selected = model("Q4_0", "flux2-klein-4b")
    mem = EditMemory(8 * GIB, int(5.6 * GIB), gpu_total=4 * GIB, gpu_free=int(3.5 * GIB))
    with pytest.raises(MemoryError, match="Edit needs about 6.6 GB of free RAM"):
        plan_edit(selected, mem)
    boundary = EditMemory(8 * GIB, 8 * GIB, gpu_total=mem.gpu_total, gpu_free=mem.gpu_free)
    plan = plan_edit(selected, boundary)
    exact = plan.required_ram + 4 * GIB
    assert (
        plan_edit(selected, EditMemory(8 * GIB, exact, gpu_total=4 * GIB, gpu_free=mem.gpu_free))
        == plan
    )
    with pytest.raises(MemoryError):
        plan_edit(
            selected, EditMemory(8 * GIB, exact - 1, gpu_total=4 * GIB, gpu_free=mem.gpu_free)
        )


def test_edit_preview_checks_the_exact_size_without_loading_weights(monkeypatch):
    qwen = model("Q6_K", "qwen-image-edit-2511")
    memory = EditMemory(36 * GIB, 24 * GIB, unified=True)
    candidates = [{"model_id": qwen["model_id"], "max_dimension": 768}]
    result = image_edit.preview_edits("mps", candidates, sampler=lambda _: memory)[0]
    assert result["plan"] is None
    assert result["smaller_size"] == 512
    assert result["reason"] == "host_memory"
    assert "768 px needs more free memory. Use 512 px." in result["message"]
    candidates[0]["max_dimension"] = 0
    result = image_edit.preview_edits("mps", candidates, sampler=lambda _: memory)[0]
    assert result["plan"]["max_dimension"] == 512
    assert result["ceiling"] == 768

    monkeypatch.setattr(
        image_edit, "verify_bundle", lambda *_: pytest.fail("The refused edit touched weights.")
    )
    request = {
        "model_id": qwen["model_id"],
        "device": "mps",
        "prompt": "Keep the framing.",
        "max_dimension": 768,
        "edit_exact_size": True,
    }
    with pytest.raises(
        image_edit.EditPlanChanged, match=r"768 px needs more free memory. Use 512 px."
    ):
        image_edit.run_edit_job(
            request, threading.Event(), lambda _: None, sampler=lambda _: memory
        )
    assert request["prompt"] == "Keep the framing." and request["max_dimension"] == 768


@pytest.mark.parametrize(
    ("installed", "available", "size"), [(8, 5.6, None), (16, 11.2, 512), (32, 22.4, 1024)]
)
def test_edit_preview_routes_only_mage_to_cpu(installed, available, size):
    mage = model("Q6_K", "mage-flow-edit-turbo")
    qwen = model("Q6_K", "qwen-image-edit-2511")
    memory = EditMemory(installed * GIB, int(available * GIB))
    candidates = [{"model_id": item["model_id"]} for item in (mage, qwen)]
    results = image_edit.preview_edits("cpu", candidates, sampler=lambda _: memory)
    by_id = {result["model_id"]: result for result in results}
    planned = by_id[mage["model_id"]]
    assert planned["device"] == "cpu"
    assert (planned["plan"] or {}).get("max_dimension") == size
    assert by_id[qwen["model_id"]]["reason"] == "unsupported_device"
    assert by_id[qwen["model_id"]]["plan"] is None


def test_vae_tile_overlap_defaults_to_025_and_honors_env_override(monkeypatch, tmp_path):
    from localsr.core import dereflect, remove_generative

    flux = model("Q4_0", "flux2-klein-4b")
    plan = plan_edit(flux, EditMemory(64 * GIB, 60 * GIB, gpu_total=16 * GIB, gpu_free=16 * GIB))
    files = {entry["role"]: tmp_path / entry["filename"] for entry in flux["files"]}

    monkeypatch.delenv("LOCALSR_EDIT_VAE_TILE_OVERLAP", raising=False)
    cmd = image_edit.build_edit_command(
        tmp_path / "sd-cli",
        flux,
        files,
        tmp_path / "ref.png",
        tmp_path / "out.png",
        "Add snow",
        plan,
        "cuda:0",
        4,
        42,
        (768, 768),
    )
    assert cmd[cmd.index("--vae-tile-overlap") + 1] == "0.25"

    ws_files = {role: tmp_path / role for role in ("diffusion", "vae", "conditioning")}
    ws_cmd = dereflect.build_tile_command(
        tmp_path / "sd-cli", ws_files, tmp_path / "in.png", tmp_path / "out.png", plan, "MTL0"
    )
    assert ws_cmd[ws_cmd.index("--vae-tile-overlap") + 1] == "0.25"

    rem_files = {role: tmp_path / role for role in ("diffusion", "vae", "text_encoder")}
    rem_cmd = remove_generative.build_command(
        tmp_path / "sd-cli",
        "flux2-klein-4b",
        rem_files,
        tmp_path / "in.png",
        tmp_path / "mask.png",
        tmp_path / "out.png",
        (768, 768),
        42,
        plan,
        "MTL0",
    )
    assert rem_cmd[rem_cmd.index("--vae-tile-overlap") + 1] == "0.25"

    monkeypatch.setenv("LOCALSR_EDIT_VAE_TILE_OVERLAP", "0.5")
    cmd_half = image_edit.build_edit_command(
        tmp_path / "sd-cli",
        flux,
        files,
        tmp_path / "ref.png",
        tmp_path / "out.png",
        "Add snow",
        plan,
        "cuda:0",
        4,
        42,
        (768, 768),
    )
    assert cmd_half[cmd_half.index("--vae-tile-overlap") + 1] == "0.5"


def test_mask_window_tightens_crop_for_high_res_budget_and_preserves_unmasked_pixels(monkeypatch):
    from PIL import Image

    monkeypatch.delenv("LOCALSR_EDIT_TIGHT_MASK_WINDOW", raising=False)
    mask = np.zeros((1536, 1536), dtype=np.float32)
    mask[576:960, 576:960] = 1.0  # 384x384 center mask

    box = image_edit.mask_window(mask, 1024)
    assert box == (480, 480, 1056, 1056)  # 384 + 2*96 = 576x576 instead of 1024x1024

    rng = np.random.default_rng(11)
    orig_arr = rng.integers(0, 256, (1536, 1536, 3), dtype=np.uint8)
    orig = Image.fromarray(orig_arr, mode="RGB")
    edited_crop = Image.new("RGB", (576, 576), (12, 234, 56))
    composed = np.asarray(image_edit.apply_edit_mask(orig, edited_crop, mask, box), dtype=np.uint8)
    assert np.array_equal(composed[mask <= 0], orig_arr[mask <= 0])
    assert np.all(composed[mask >= 1.0] == np.array([12, 234, 56], dtype=np.uint8))

    monkeypatch.setenv("LOCALSR_EDIT_TIGHT_MASK_WINDOW", "0")
    legacy_box = image_edit.mask_window(mask, 1024)
    assert legacy_box is not None and (legacy_box[2] - legacy_box[0]) == 1024


def test_unified_memory_stages_verified_2d_vae_families_on_gpu_without_raising_required_ram(
    monkeypatch,
):
    mac_16 = EditMemory(16 * GIB, int(13.6 * GIB), unified=True)
    for model_id in ("flux2_klein_4b_q4_0", "flux2_klein_4b_q8_0", "flux3_image_klein_q4_k_m"):
        entry = next(m for m in image_edit.edit_catalog() if m["model_id"] == model_id)
        monkeypatch.setenv("LOCALSR_EDIT_UNIFIED_STAGED_GPU", "0")
        cpu_plan = plan_edit(entry, mac_16, 512)
        assert (cpu_plan.text_encoder, cpu_plan.vae, cpu_plan.offload) == ("cpu", "cpu", True)

        monkeypatch.delenv("LOCALSR_EDIT_UNIFIED_STAGED_GPU", raising=False)
        staged_plan = plan_edit(entry, mac_16, 512)
        assert (staged_plan.text_encoder, staged_plan.vae, staged_plan.offload) == (
            "gpu",
            "gpu",
            True,
        )
        assert staged_plan.required_ram == cpu_plan.required_ram

    # Qwen 2511 (3D VAE) and Mage-Flow (cpu_only) stay on CPU on unified memory.
    qwen = next(m for m in image_edit.edit_catalog() if m["model_id"] == "qwen_edit_2511_q2_k")
    qwen_plan = plan_edit(qwen, EditMemory(24 * GIB, 20 * GIB, unified=True), 512)
    assert (qwen_plan.text_encoder, qwen_plan.vae, qwen_plan.offload) == ("cpu", "cpu", True)


def test_cpu_only_edit_pins_performance_core_threads_on_apple_silicon(monkeypatch, tmp_path):
    from localsr.core import edit_memory

    mage = model("Q6_K", "mage-flow-edit-turbo")
    plan = plan_edit(mage, EditMemory(16 * GIB, 14 * GIB, unified=True))
    files = {entry["role"]: tmp_path / entry["filename"] for entry in mage["files"]}

    monkeypatch.delenv("LOCALSR_EDIT_CPU_THREADS", raising=False)
    monkeypatch.setattr(image_edit.sys, "platform", "darwin")
    monkeypatch.setattr(
        edit_memory,
        "_sysctl_int",
        lambda name: 8 if name == "hw.perflevel0.physicalcpu" else 10,
    )
    cmd = image_edit.build_edit_command(
        tmp_path / "sd-cli",
        mage,
        files,
        tmp_path / "ref.png",
        tmp_path / "out.png",
        "Add snow",
        plan,
        "mps",
        4,
        42,
        (512, 512),
    )
    assert "--threads" in cmd
    threads_val = int(cmd[cmd.index("--threads") + 1])
    assert 4 <= threads_val <= 8

    monkeypatch.setenv("LOCALSR_EDIT_CPU_THREADS", "0")
    cmd_off = image_edit.build_edit_command(
        tmp_path / "sd-cli",
        mage,
        files,
        tmp_path / "ref.png",
        tmp_path / "out.png",
        "Add snow",
        plan,
        "mps",
        4,
        42,
        (512, 512),
    )
    assert "--threads" not in cmd_off


def test_flux2_q4_8gb_mac_admits_at_exact_5_5_gib_boundary_and_refuses_one_byte_below(tmp_path):
    from localsr.core.edit_memory import EditAdmissionError

    flux = model("Q4_0", "flux2-klein-4b")
    boundary = 5_905_580_032
    assert boundary == int(5.5 * GIB)

    at_boundary = EditMemory(
        8 * GIB, boundary, unified=True, pressure="low", obtainable_ram=boundary
    )
    plan = plan_edit(flux, at_boundary, 512)
    assert plan == EditPlan(
        required_ram=int(3.5 * GIB),
        reserve_ram=2 * GIB,
        gpu_budget=int(3.5 * GIB),
        max_dimension=512,
        process_limit=4 * GIB,
        text_encoder="cpu",
        vae="gpu",
        offload=True,
    )

    files = {entry["role"]: tmp_path / entry["filename"] for entry in flux["files"]}
    cmd = image_edit.build_edit_command(
        tmp_path / "sd-cli",
        flux,
        files,
        tmp_path / "ref.png",
        tmp_path / "out.png",
        "Put a red knitted scarf around the dog's neck.",
        plan,
        "mps",
        4,
        42,
        (448, 512),
    )
    assert cmd[cmd.index("--backend") + 1] == "diffusion=MTL0,te=cpu,vae=MTL0"
    assert cmd[cmd.index("--max-vram") + 1] == "3.50"
    assert cmd[cmd.index("--vae-tile-size") + 1] == "256"
    assert "--offload-to-cpu" in cmd

    # Admission stays monotonic above 5.5 GiB free on an 8 GiB Mac.
    for free_gib in (5.6, 6.0, 7.0):
        free = int(free_gib * GIB)
        roomy = EditMemory(8 * GIB, free, unified=True, pressure="low", obtainable_ram=free)
        assert plan_edit(flux, roomy, 512) == plan

    below = EditMemory(
        8 * GIB, boundary - 1, unified=True, pressure="low", obtainable_ram=boundary - 1
    )
    with pytest.raises(EditAdmissionError) as exc_info:
        plan_edit(flux, below, 512)
    assert exc_info.value.reason == "host_memory"
    assert exc_info.value.required_bytes == boundary
    assert str(exc_info.value) == (
        "Edit needs about 5.5 GB free on this Mac. About 5.4 GB is free now."
    )


@pytest.mark.parametrize("pressure", ["high", "critical"])
def test_flux2_q4_8gb_mac_refuses_high_and_critical_pressure(pressure):
    from localsr.core.edit_memory import EditAdmissionError

    flux = model("Q4_0", "flux2-klein-4b")
    free = int(7.5 * GIB)
    mem = EditMemory(8 * GIB, free, unified=True, pressure=pressure, obtainable_ram=free)
    with pytest.raises(EditAdmissionError) as exc_info:
        plan_edit(flux, mem, 512)
    assert exc_info.value.reason == "pressure"


def test_flux2_q4_8gb_mac_process_limit_stops_runaway_before_swap_thrash():
    flux = model("Q4_0", "flux2-klein-4b")
    boundary = 5_905_580_032
    mem = EditMemory(8 * GIB, boundary, unified=True, pressure="low", obtainable_ram=boundary)
    plan = plan_edit(flux, mem, 512)
    assert plan.process_limit == 4 * GIB
    # Measured peak with 3 extra reference images is 2.99 GB (~2.78 GiB): continues cleanly.
    check_edit_pressure(mem, plan, 0, int(2.99 * 10**9))
    # Runaway job exceeding 4.0 GiB stops well before the old 6.9 GiB limit and swap thrash.
    with pytest.raises(MemoryError, match=r"more than its 4\.0 GiB limit"):
        check_edit_pressure(mem, plan, 0, plan.process_limit + 1)


def test_flux2_q4_16gb_mac_plan_command_and_thresholds_are_unchanged(tmp_path):
    from localsr.core.edit_memory import EditAdmissionError

    flux = model("Q4_0", "flux2-klein-4b")
    expected_required = 4_847_922_846
    expected_reserve = 2 * GIB
    expected_boundary = expected_required + expected_reserve
    assert expected_boundary == 6_995_406_494

    mac_16 = EditMemory(16 * GIB, 10 * GIB, unified=True, pressure="low", obtainable_ram=10 * GIB)
    plan = plan_edit(flux, mac_16, 512)
    assert plan == EditPlan(
        required_ram=expected_required,
        reserve_ram=expected_reserve,
        gpu_budget=expected_required,
        max_dimension=512,
        process_limit=7_433_871_016,
        text_encoder="gpu",
        vae="gpu",
        offload=True,
    )

    files = {entry["role"]: tmp_path / entry["filename"] for entry in flux["files"]}
    cmd = image_edit.build_edit_command(
        tmp_path / "sd-cli",
        flux,
        files,
        tmp_path / "ref.png",
        tmp_path / "out.png",
        "Put a red knitted scarf around the dog's neck.",
        plan,
        "mps",
        4,
        42,
        (448, 512),
    )
    assert cmd[cmd.index("--backend") + 1] == "diffusion=MTL0,te=MTL0,vae=MTL0"
    assert cmd[cmd.index("--max-vram") + 1] == "4.51"
    assert cmd[cmd.index("--vae-tile-size") + 1] == "256"
    assert "--offload-to-cpu" in cmd

    at_16_boundary = EditMemory(
        16 * GIB,
        expected_boundary,
        unified=True,
        pressure="low",
        obtainable_ram=expected_boundary,
    )
    assert plan_edit(flux, at_16_boundary, 512) == plan

    below_16_boundary = EditMemory(
        16 * GIB,
        expected_boundary - 1,
        unified=True,
        pressure="low",
        obtainable_ram=expected_boundary - 1,
    )
    with pytest.raises(EditAdmissionError) as exc_info:
        plan_edit(flux, below_16_boundary, 512)
    assert exc_info.value.reason == "host_memory"
    assert exc_info.value.required_bytes == expected_boundary


def test_flux2_q4_catalog_values_and_mage_flow_floor():
    by_id = {entry["model_id"]: entry for entry in image_edit.edit_catalog()}
    flux_q4 = by_id["flux2_klein_4b_q4_0"]
    assert flux_q4["min_unified_memory_gb"] == 8
    assert flux_q4["description"] == (
        "On an 8 GB Mac it edits at 512 px when about 5.5 GB of memory is free."
    )
    assert by_id["flux2_klein_4b_q8_0"]["min_unified_memory_gb"] == 16
    assert by_id["mage_flow_edit_turbo_q6_k"]["min_unified_memory_gb"] == 16


def test_the_edit_plan_counts_photo_s_when_expand_will_use_it(tmp_path):
    # LocalSR Photo S stays loaded in the engine while the model runs (its resident part adds to
    # the edit) and enlarges the new area after the model process has exited (its peak counts
    # only where it is larger than the edit's own need).
    from localsr.core import edit_memory

    resident = edit_memory.EXPAND_PHOTO_MODEL_RESIDENT_BYTES
    peak = edit_memory.EXPAND_PHOTO_MODEL_PEAK_BYTES
    assert 0 < resident < peak
    plan = plan_edit(model("Q4_0", "flux2-klein-4b"), EditMemory(16 * GIB, 12 * GIB, unified=True))
    counted = edit_memory.with_expand_photo_model(plan)
    assert counted.required_ram == max(plan.required_ram + resident, peak)
    small = replace(plan, required_ram=peak // 4)
    assert edit_memory.with_expand_photo_model(small).required_ram == peak
    assert replace(counted, required_ram=plan.required_ram) == plan


def test_the_window_memory_check_includes_photo_s_for_an_expand(tmp_path):
    klein = model("Q4_0", "flux2-klein-4b")
    memory = EditMemory(16 * GIB, 12 * GIB, unified=True)
    base = {"model_id": klein["model_id"], "max_dimension": 512}
    plain = image_edit.preview_edits("mps", [base], sampler=lambda _: memory)[0]
    photo = str(tmp_path / "4xLocalSRPhoto_PULSE-64x8.safetensors")
    counted = image_edit.preview_edits(
        "mps", [{**base, "expand_upscale_model_path": photo}], sampler=lambda _: memory
    )[0]
    from localsr.core.edit_memory import with_expand_photo_model

    expected = with_expand_photo_model(EditPlan(**plain["plan"])).required_ram
    assert counted["plan"]["required_ram"] == expected > plain["plan"]["required_ram"]
    assert counted["required_bytes"] - plain["required_bytes"] == (
        expected - plain["plan"]["required_ram"]
    )
    # And the job itself is admitted with the same need.
    request = {"expand_upscale_model_path": photo, "max_dimension": 512, "edit_exact_size": True}
    admitted = image_edit._admit_edit_load(klein, None, memory, request)
    assert admitted.required_ram == expected


@pytest.mark.parametrize(
    "device,backend,rocm",
    [("mps", "", False), ("cuda:0", "", False), ("cuda:0", "", True), ("cuda:1", "VULKAN", False)],
)
def test_edit_command_always_pins_conv_direct(device, backend, rocm):
    """sd-cli's own auto probe times im2col against direct conv at every start, and the two
    paths give different bytes, so the same seed gave different outputs run to run."""
    selected = model("Q2_K", "qwen-image-edit-2511")
    files = {entry["role"]: Path("/models") / entry["filename"] for entry in selected["files"]}
    plan = plan_edit(selected, EditMemory(24 * GIB, 20 * GIB, unified=True))
    command = image_edit.build_edit_command(
        "/runtime/sd-cli",
        selected,
        files,
        "ref.png",
        "out.png",
        "Add snow",
        plan,
        device,
        4,
        42,
        (512, 384),
        rocm=rocm,
        backend=backend,
    )
    assert command[command.index("--conv-direct") + 1] in {"on", "off"}
    assert command.count("--conv-direct") == 1


def test_beside_edit_cleans_staged_temp_on_fat_when_flush_fails_after_allocating_clusters(
    monkeypatch, tmp_path
):
    import errno
    import os

    if os.name != "posix":
        return

    from PIL import Image

    from tests.test_output_publish import _beside_folder, _identity, _number_files_like_fat

    folder, scratch = _beside_folder(tmp_path.resolve())
    source = folder / "IMG_0002.JPG"
    Image.new("RGB", (128, 96)).save(source, format="JPEG")
    result = folder / "IMG_0002_localsr_edit.png"
    request = {
        "job_id": "beside-edit-enospc",
        "model_id": model()["model_id"],
        "prompt": "Change the background.",
        "device": "mps",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(source),
        "output_path": str(result),
        "scratch_directory": str(scratch),
        "output_temporary_directory": str(scratch),
        "expected_output_dir_identity": _identity(folder),
        "expected_scratch_dir_identity": _identity(scratch),
    }
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in model()["files"]},
    )

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            Image.new("RGB", (128, 96), "blue").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    real_open = image_edit.open_owned_temporary_verified

    class _FlushFailsAfterClusterAlloc:
        def __init__(self, inner):
            self._inner = inner

        def fileno(self):
            return self._inner.fileno()

        def write(self, payload):
            self._inner.write(payload[:64])
            self._inner.flush()
            raise OSError(errno.ENOSPC, "No space left on device")

        def flush(self):
            return self._inner.flush()

        def close(self):
            return self._inner.close()

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

    def _open_failing_temp(*args, **kwargs):
        staged_path, handle = real_open(*args, **kwargs)
        return staged_path, _FlushFailsAfterClusterAlloc(handle)

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    monkeypatch.setattr(image_edit, "open_owned_temporary_verified", _open_failing_temp)
    memory = EditMemory(26 * GIB, 25 * GIB, unified=True)
    _number_files_like_fat(monkeypatch)
    with pytest.raises(OSError):
        image_edit.run_edit_job(
            request, threading.Event(), lambda _: None, sampler=lambda _: memory
        )
    monkeypatch.undo()
    assert not result.exists()
    assert not list(scratch.iterdir())
