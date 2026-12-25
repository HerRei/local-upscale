"""Automatic hardware leaves an integrated Intel GPU (PyTorch XPU) that is slower than the CPU."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import torch

from localsr.core import hardware, inference, xpu_speed
from localsr.core.gpu_guard import gate_cache_directory
from localsr.core.inference import InferenceEngine

IGPU = {
    "id": "xpu:0",
    "type": "xpu",
    "name": "Intel(R) Graphics (Intel XPU, integrated)",
    "total_memory": 8 * 1024**3,
    "free_memory": 6 * 1024**3,
    "supports_fp16": True,
    "recommended_tile_sizes": [256],
    "is_integrated": True,
}
ARC = {
    **IGPU,
    "id": "xpu:1",
    "name": "Intel(R) Arc(TM) A770 Graphics (Intel XPU, discrete)",
    "total_memory": 16 * 1024**3,
    "is_integrated": False,
}
CPU = {"id": "cpu", "type": "cpu", "name": "CPU", "total_memory": 16 * 1024**3}


class NoCrashes:
    def prune_stale(self, **_):
        pass

    def active_crash(self, *_args, **_kwargs):
        return None


def choose(devices, verdicts):
    return hardware.select_automatic_device(devices, verdicts=verdicts, crash_notes=NoCrashes())


def timing(device, gpu_ms, cpu_ms, architecture="SPAN"):
    return {
        "accepted": True,
        "device": device["name"],
        "device_id": device["id"],
        "architecture": architecture,
        "gpu_ms": gpu_ms,
        "cpu_ms": cpu_ms,
    }


def test_an_integrated_xpu_timed_slower_than_the_cpu_leaves_the_cpu():
    choice = choose([IGPU, CPU], {"a": timing(IGPU, 410.0, 150.0)})

    assert choice == {
        "device_id": "cpu",
        "code": "cpu_faster",
        "slower_name": "Intel Graphics (Intel XPU, integrated)",
    }


def test_an_integrated_xpu_faster_than_the_cpu_or_not_yet_timed_stays_picked():
    assert choose([IGPU, CPU], {"a": timing(IGPU, 90.0, 150.0)})["device_id"] == "xpu:0"
    assert choose([IGPU, CPU], {})["device_id"] == "xpu:0"


def test_a_slower_integrated_xpu_leaves_a_discrete_arc_card_eligible():
    assert choose([IGPU, ARC, CPU], {"a": timing(IGPU, 410.0, 150.0)})["device_id"] == "xpu:1"


def test_a_discrete_arc_card_is_never_timed():
    assert xpu_speed.integrated_xpu("xpu:1", [IGPU, ARC, CPU]) is None
    assert xpu_speed.integrated_xpu("xpu:0", [IGPU, ARC, CPU]) is IGPU
    assert xpu_speed.integrated_xpu("cpu", [IGPU, CPU]) is None


class Model(torch.nn.Module):
    def forward(self, tile):
        return tile.repeat_interleave(2, -1).repeat_interleave(2, -2)


class Adapter:
    def __init__(self):
        self.loads = []

    def load(self, path, device, precision, **_):
        self.loads.append(device.type)
        return Model(), None


INFO = SimpleNamespace(architecture="SPAN", scale=2, half_supported=False, safe_memory=True)


@pytest.fixture
def fake_xpu(monkeypatch):
    """XPU runs that take ``times['xpu']`` ms, CPU runs ``times['cpu']`` ms."""
    times = {"xpu": 400.0, "cpu": 150.0}
    runs = []

    def time_run(model, sample, device, dtype, synchronize=lambda: None):
        runs.append(device.type)
        return times[device.type]

    monkeypatch.setattr(xpu_speed, "time_run", time_run)
    monkeypatch.setattr(hardware, "_xpu_driver_version", lambda _device: "1.6.32567")
    # This PyTorch has no XPU backend to read the device's memory from.
    monkeypatch.setattr(inference, "_apply_gpu_memory_limit", lambda _device, _safe: None)
    return times, runs


def engine(automatic=True):
    statuses = []
    adapter = Adapter()
    built = InferenceEngine(adapter)
    built.status_callback = statuses.append
    built.available_devices = [IGPU, CPU]
    built.automatic_device = automatic
    return built, adapter, statuses


def stored():
    path = gate_cache_directory() / "verdicts.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def test_automatic_times_an_integrated_xpu_and_runs_a_slower_one_on_the_cpu(fake_xpu):
    _, runs = fake_xpu
    built, adapter, statuses = engine()

    device, precision = built.load_model("span.safetensors", "xpu:0", "auto", INFO)

    assert (device.type, precision) == ("cpu", torch.float32)
    assert runs == ["xpu", "cpu"]
    assert statuses == [
        "SPAN runs on the CPU because Intel Graphics was slower (400 ms against 150 ms per tile)."
    ]
    assert built.backend_of("span.safetensors") == ("cpu", "float32")
    [entry] = stored().values()
    assert (entry["device_id"], entry["gpu_ms"], entry["cpu_ms"]) == ("xpu:0", 400.0, 150.0)
    # The automatic choice reads the same entry from then on.
    assert choose([IGPU, CPU], stored())["code"] == "cpu_faster"

    # The next job does not time it again and goes straight to the CPU.
    again, adapter_again, statuses_again = engine()
    device, _ = again.load_model("span.safetensors", "xpu:0", "auto", INFO)
    assert device.type == "cpu" and runs == ["xpu", "cpu"]
    assert adapter_again.loads == ["cpu"]
    assert len(statuses_again) == 1


def test_a_faster_integrated_xpu_keeps_the_model(fake_xpu, monkeypatch):
    times, runs = fake_xpu
    times["xpu"] = 60.0
    built, adapter, statuses = engine()

    device, _ = built.load_model("span.safetensors", "xpu:0", "auto", INFO)

    assert device.type == "xpu" and statuses == [] and runs == ["xpu", "cpu"]
    assert [entry["slower_than_cpu"] for entry in stored().values()] == [False]
    built.load_model("other.safetensors", "xpu:0", "auto", INFO)
    assert runs == ["xpu", "cpu", "xpu", "cpu"]


def test_a_hand_picked_or_discrete_xpu_is_not_timed(fake_xpu):
    _, runs = fake_xpu
    manual, _, _ = engine(automatic=False)
    assert manual.load_model("span.safetensors", "xpu:0", "auto", INFO)[0].type == "xpu"
    arc, _, _ = engine()
    arc.available_devices = [IGPU, ARC, CPU]
    assert arc.load_model("span.safetensors", "xpu:1", "auto", INFO)[0].type == "xpu"

    assert runs == [] and stored() == {}


def test_a_failed_timing_keeps_the_device_and_stores_nothing(fake_xpu, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY")

    monkeypatch.setattr(xpu_speed, "time_run", broken)
    built, _, statuses = engine()

    assert built.load_model("span.safetensors", "xpu:0", "auto", INFO)[0].type == "xpu"
    assert statuses == [] and stored() == {}


def test_the_test_tile_is_the_same_on_every_run():
    first, second = xpu_speed.probe_input(), xpu_speed.probe_input()

    assert first.shape == (1, 3, xpu_speed.PROBE_SIZE, xpu_speed.PROBE_SIZE)
    assert torch.equal(first, second)


def test_time_run_warms_up_then_times_one_run():
    calls = []

    class Counting(torch.nn.Module):
        def forward(self, tile):
            calls.append(tile.dtype)
            return tile

    milliseconds = xpu_speed.time_run(
        Counting(), xpu_speed.probe_input(), torch.device("cpu"), torch.float32
    )

    assert calls == [torch.float32, torch.float32] and milliseconds >= 0
