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
        "slower_name": "Intel Graphics",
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
        self.parsed = self.parsed_path = None

    def load(self, path, device, precision, **_):
        self.loads.append(device.type)
        if self.parsed_path != path:
            self.parsed = Model()
            self.parsed_path = path
        self.parsed.device = device
        self.parsed.dtype = precision
        return self.parsed, None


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

    assert adapter.parsed is built.active_model
    assert adapter.parsed.device == torch.device("xpu:0")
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
    def broken(model, sample, device, dtype, **kwargs):
        if device.type == "cpu":
            raise RuntimeError("CPU timing unavailable")
        return 60.0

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


@pytest.mark.parametrize("cpu_fails", [False, True])
def test_real_adapter_preserves_live_xpu_weights(fake_xpu, monkeypatch, cpu_fails):
    from torch.utils._python_dispatch import TorchDispatchMode

    from localsr.core.model_adapter import ModelAdapter

    class Network(torch.nn.Sequential):
        def to(self, *, device, dtype):
            self.target = device
            return super().to(dtype=dtype)

        def forward(self, tile):
            assert tile.target == self.target
            assert tile.dtype == self[0].weight.dtype
            return super().forward(tile)

    class NoNativeGroupNorm(TorchDispatchMode):
        def __torch_dispatch__(self, func, types, args=(), kwargs=None):
            assert func != torch.ops.aten.native_group_norm.default
            return func(*args, **(kwargs or {}))

    def read(self, path):
        return None, Network(torch.nn.Conv2d(3, 4, 1), torch.nn.GroupNorm(2, 4))

    def run(model, sample, device, dtype, **kwargs):
        tile = sample.to(dtype)
        tile.target = device
        model(tile)
        if device.type == "cpu" and cpu_fails:
            raise RuntimeError("CPU probe failed")
        return 60 if device.type == "xpu" else 150

    monkeypatch.setenv("LOCALSR_MMAP_WEIGHTS", "1")
    monkeypatch.setattr(ModelAdapter, "_read", read)
    monkeypatch.setattr(xpu_speed, "time_run", run)
    adapter = ModelAdapter()
    built = InferenceEngine(adapter)
    built.available_devices = [IGPU, CPU]
    built.automatic_device = True
    info = SimpleNamespace(**{**vars(INFO), "half_supported": True})
    built.load_model("span.safetensors", "xpu:0", "fp16", info)
    live = built.active_model
    assert adapter.parsed is live
    assert live.target == torch.device("xpu:0")
    assert all(p.dtype == torch.float16 for p in live.parameters())
    assert live[1]._xpu_group_norm
    assert bool(stored()) is not cpu_fails
    with NoNativeGroupNorm():
        run(live, xpu_speed.probe_input(), torch.device("xpu:0"), torch.float16)


@pytest.mark.parametrize(
    ("message", "restart"),
    [
        ("ZE_RESULT_ERROR_MODULE_BUILD_FAILURE", True),
        ("backend compiler failed build", True),
        ("UR_RESULT_ERROR_DEVICE_LOST", True),
        ("XPU out of memory. Tried to allocate 2.00 GiB", False),
    ],
)
def test_gpu_probe_failure_reaches_worker(fake_xpu, monkeypatch, message, restart):
    from localsr.core import gpu_guard
    from localsr.worker import server

    monkeypatch.setattr(hardware.sys, "platform", "win32")
    monkeypatch.setattr(torch.version, "xpu", "20260102", raising=False)
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    monkeypatch.setattr(gpu_guard, "_CRASHED_RECORDS", {})

    def fail(*args, **kwargs):
        raise RuntimeError(message)

    monkeypatch.setattr(xpu_speed, "time_run", fail)
    built, _, _ = engine()
    with pytest.raises(RuntimeError, match=message) as caught:
        built.load_model("span.safetensors", "xpu:0", "auto", INFO)
    assert not stored()
    assert server._note_device_lost(caught.value, "xpu:0") is restart


@pytest.mark.parametrize(
    "error",
    [
        InterruptedError(),
        RuntimeError("UR_RESULT_ERROR_DEVICE_LOST"),
        RuntimeError("XPU out of memory. Tried to allocate 2.00 GiB"),
    ],
)
def test_fatal_cpu_probe_errors_propagate(fake_xpu, monkeypatch, error):
    from localsr.core import gpu_fallback

    def run(model, sample, device, dtype, **kwargs):
        if device.type == "cpu":
            raise error
        return 60

    monkeypatch.setattr(xpu_speed, "time_run", run)
    built, _, _ = engine()
    with pytest.raises(type(error)) as caught:
        built.load_model("span.safetensors", "xpu:0", "auto", INFO)
    if gpu_fallback.applies() and gpu_fallback.is_native_route_failure(error):
        assert isinstance(caught.value, gpu_fallback.RouteFailure)
        assert caught.value.__cause__ is error
    else:
        assert caught.value is error
    assert not stored()


def test_recorded_verdict_survives_rounding(fake_xpu):
    built, _, _ = engine()
    key = built._xpu_verdict_key(IGPU, "span.safetensors", "SPAN")
    xpu_speed.record(built._xpu_verdicts(), key, IGPU, "SPAN", 10.04, 10.01)
    entry = stored()[key]
    assert xpu_speed.slower_than_cpu(entry) is True
    assert hardware.select_automatic_device([IGPU, CPU], verdicts=stored())["code"] == "cpu_faster"


@pytest.mark.parametrize("change", ["driver", "runtime", "app", "adapter"])
@pytest.mark.parametrize("legacy", [True, False])
def test_stale_xpu_verdict_is_retimed(fake_xpu, monkeypatch, change, legacy):
    from localsr.core import gpu_guard

    monkeypatch.setattr(torch.version, "xpu", "old", raising=False)
    monkeypatch.setattr(gpu_guard, "current_app_version", lambda: "old")
    built, _, _ = engine()
    built.load_model("span.safetensors", "xpu:0", "auto", INFO)
    verdicts = stored()
    [entry] = verdicts.values()
    if legacy:
        for field in ("driver", "xpu_runtime", "app_version"):
            entry.pop(field, None)
    assert choose([IGPU, CPU], verdicts)["code"] == "cpu_faster"
    device = IGPU.copy()
    if change == "driver":
        monkeypatch.setattr(hardware, "_xpu_driver_version", lambda _: "new")
    elif change == "runtime":
        monkeypatch.setattr(torch.version, "xpu", "new")
    elif change == "app":
        monkeypatch.setattr(gpu_guard, "current_app_version", lambda: "new")
    else:
        device["name"] = "Intel UHD Graphics 620 (Intel XPU, integrated)"
    assert choose([device, CPU], verdicts)["device_id"] == "xpu:0"
    if not legacy:
        assert (entry["driver"], entry["xpu_runtime"], entry["app_version"]) == (
            "1.6.32567",
            "old",
            "old",
        )
    times, runs = fake_xpu
    times["xpu"] = 60
    again, _, _ = engine()
    again.available_devices = [device, CPU]
    assert again.load_model("span.safetensors", "xpu:0", "auto", INFO)[0].type == "xpu"
    assert runs == ["xpu", "cpu"] * 2


def test_slow_xpu_leaves_directml_on_same_chip_eligible():
    dml = {**IGPU, "id": "directml:0", "type": "directml", "name": "Intel(R) Graphics (DirectML)"}
    devices = [IGPU, dml, CPU]
    verdicts = {"xpu": timing(IGPU, 410, 150)}
    assert choose(devices, verdicts)["device_id"] == "directml:0"
    verdicts["dml"] = timing(dml, 260, 150)
    assert choose(devices, verdicts)["device_id"] == "cpu"


@pytest.mark.parametrize(
    "malformed",
    [
        {"accepted": True, "slower_than_cpu": True},
        {"accepted": True, "slower_than_cpu": True, "gpu_ms": "400", "cpu_ms": 150.0},
        {"accepted": True, "slower_than_cpu": True, "gpu_ms": True, "cpu_ms": 150.0},
        {"accepted": True, "slower_than_cpu": False, "gpu_ms": 90.0, "cpu_ms": None},
    ],
)
def test_malformed_xpu_verdict_is_ignored_and_does_not_crash_load_model(fake_xpu, malformed):
    times, runs = fake_xpu
    times["xpu"] = 60.0
    assert xpu_speed.slower_than_cpu(malformed) is None

    built, _, _ = engine()
    key = built._xpu_verdict_key(IGPU, "span.safetensors", "SPAN")
    built._xpu_verdicts().put(key, malformed)

    device, _ = built.load_model("span.safetensors", "xpu:0", "auto", INFO)
    assert device.type == "xpu"
    assert runs == ["xpu", "cpu"]
    assert stored()[key]["gpu_ms"] == 60.0
    assert stored()[key]["cpu_ms"] == 150.0


def test_non_sticky_xpu_probe_error_keeps_device_and_stores_nothing(fake_xpu, monkeypatch):
    def broken(model, sample, device, dtype, **kwargs):
        if device.type == "xpu":
            raise RuntimeError("transient XPU probe hiccup")
        return 150.0

    monkeypatch.setattr(xpu_speed, "time_run", broken)
    built, _, statuses = engine()

    device, _ = built.load_model("span.safetensors", "xpu:0", "auto", INFO)
    assert device.type == "xpu"
    assert statuses == []
    assert stored() == {}


@pytest.mark.parametrize("legacy", [False, True])
def test_unknown_current_xpu_driver_does_not_match_known_driver_verdict(
    fake_xpu, monkeypatch, legacy
):
    from localsr.core import gpu_guard

    monkeypatch.setattr(torch.version, "xpu", "20260102", raising=False)
    monkeypatch.setattr(gpu_guard, "current_app_version", lambda: "0.8.0")
    built, _, _ = engine()
    built.load_model("span.safetensors", "xpu:0", "auto", INFO)
    verdicts = stored()
    [entry] = verdicts.values()
    if legacy:
        entry.pop("driver", None)
    assert choose([IGPU, CPU], verdicts)["code"] == "cpu_faster"

    # When the current driver version cannot be read, do not reuse a known-driver verdict.
    monkeypatch.setattr(hardware, "_xpu_driver_version", lambda _: None)
    assert choose([IGPU, CPU], verdicts)["device_id"] == "xpu:0"
