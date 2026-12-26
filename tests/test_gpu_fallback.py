"""Windows Intel XPU edition: DirectML on the same GPU when the XPU route cannot run.

The Windows ROCm edition shares this fallback (core/gpu_fallback.py); its own cases are in
tests/test_windows_rocm_edition.py.

Mocks only (no Intel GPU): torch.xpu, the kernel check and the DirectML adapters are fakes,
so these run on the Linux test gate and on any CI runner.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import torch

from localsr.core import gpu_fallback, gpu_guard, hardware

GIB = 1024**3
UHD_620 = "Intel(R) UHD Graphics 620"
ARC_A770 = "Intel(R) Arc(TM) A770 Graphics"


@pytest.fixture(autouse=True)
def fresh_crash_records(monkeypatch):
    # Crash records live in this process as well as on disk; every test starts a new engine.
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    monkeypatch.setattr(gpu_guard, "_CRASHED_RECORDS", {})


def _fake_xpu(names, *, available=True, count_error=None):
    def device_count():
        if count_error is not None:
            raise count_error
        return len(names)

    return SimpleNamespace(
        is_available=lambda: available,
        device_count=device_count,
        mem_get_info=lambda index: (6 * GIB, 8 * GIB),
        get_device_properties=lambda index: SimpleNamespace(
            name=names[index], has_fp16=True, is_integrated_gpu="UHD" in names[index]
        ),
    )


@pytest.fixture
def windows_xpu_engine(monkeypatch, tmp_path):
    """A Windows XPU engine on a machine whose DirectML adapters the test names."""
    from localsr.core import onnx_runtime, windows_adapters

    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    hardware.cpu_brand.cache_clear()
    monkeypatch.setattr(hardware, "_raw_cpu_brand", lambda: "Test CPU")
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * GIB, 8 * GIB))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda _total, _available: {})
    monkeypatch.setattr(hardware, "_detect_qnn", lambda *_args: None)
    monkeypatch.setattr(hardware, "_detect_openvino", lambda *_args: None)
    monkeypatch.setattr(hardware, "_npu_hint", lambda: None)
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.version, "xpu", "20260102", raising=False)
    monkeypatch.delenv("LOCALSR_SKIP_DIRECTML_PROBE", raising=False)
    monkeypatch.setattr(onnx_runtime, "directml_available", lambda: True)
    adapters: list[dict] = []
    monkeypatch.setattr(windows_adapters, "directml_adapters", lambda **_: list(adapters))
    monkeypatch.setattr(windows_adapters, "adapter_identities", lambda found: [None] * len(found))

    def machine(xpu, directml_names, probe=lambda device_id: None):
        monkeypatch.setattr(hardware.torch, "xpu", xpu, raising=False)
        adapters[:] = [
            {
                "index": index,
                "name": name,
                "dedicated_memory": 128 * 1024**2 if "UHD" in name else 16 * GIB,
                "uma": "UHD" in name,
            }
            for index, name in enumerate(directml_names)
        ]
        probes: list[str] = []

        def recorded(_torch, device_id):
            probes.append(device_id)
            return probe(device_id)

        monkeypatch.setattr(gpu_fallback, "kernel_probe", recorded)
        return probes

    return machine


def test_unsupported_intel_gpu_falls_back_to_directml_on_the_same_gpu(windows_xpu_engine):
    # Gen9 UHD 620: torch.xpu lists it, but the build has no kernels for it.
    probes = windows_xpu_engine(
        _fake_xpu([UHD_620]),
        [UHD_620],
        probe=lambda _device: "UR_RESULT_ERROR_INVALID_BINARY: no kernel image for this device",
    )

    report = hardware.get_capability_report()

    assert probes == ["xpu:0"]
    assert [device["id"] for device in report["devices"]] == ["directml:0", "cpu"]
    assert report["device_choice"] == {"device_id": "directml:0", "code": "picked"}
    assert report["gpu_fallback"] == {
        "route": "xpu",
        "route_name": "Intel XPU",
        "reason": "unsupported",
        "device_name": "Intel UHD Graphics 620",
        "fallback_device_id": "directml:0",
        "fallback_name": "Intel UHD Graphics 620 (DirectML)",
        "detail": "UR_RESULT_ERROR_INVALID_BINARY: no kernel image for this device",
    }


def test_supported_arc_gpu_keeps_xpu_first_with_directml_beside_it(windows_xpu_engine):
    windows_xpu_engine(_fake_xpu([ARC_A770]), [ARC_A770])

    report = hardware.get_capability_report()

    assert [device["id"] for device in report["devices"]] == ["xpu:0", "directml:0", "cpu"]
    assert report["device_choice"] == {"device_id": "xpu:0", "code": "picked"}
    assert "gpu_fallback" not in report


def test_failed_level_zero_start_falls_back_to_directml(windows_xpu_engine):
    windows_xpu_engine(
        _fake_xpu([ARC_A770], count_error=RuntimeError("ZE_RESULT_ERROR_UNINITIALIZED")),
        ["NVIDIA GeForce RTX 3060", ARC_A770],
    )

    report = hardware.get_capability_report()

    assert all(device["type"] != "xpu" for device in report["devices"])
    notice = report["gpu_fallback"]
    assert notice["reason"] == "init_failed"
    assert notice["detail"] == "ZE_RESULT_ERROR_UNINITIALIZED"
    assert notice["fallback_device_id"] == report["device_choice"]["device_id"] == "directml:0"
    assert notice["fallback_name"] == "NVIDIA GeForce RTX 3060 (DirectML)"
    assert notice["device_name"] == "Intel Arc A770 Graphics"


def test_xpu_runtime_without_devices_on_a_computer_without_intel_graphics_says_nothing(
    windows_xpu_engine,
):
    windows_xpu_engine(_fake_xpu([], available=False), ["AMD Radeon RX 7800 XT"])

    report = hardware.get_capability_report()

    assert "gpu_fallback" not in report
    assert report["device_choice"]["device_id"] == "directml:0"


def test_without_directml_the_lost_route_goes_to_the_cpu(windows_xpu_engine, monkeypatch):
    from localsr.core import onnx_runtime

    windows_xpu_engine(_fake_xpu([UHD_620]), [], probe=lambda _device: "PI_ERROR_INVALID_BINARY")
    monkeypatch.setattr(onnx_runtime, "directml_available", lambda: False)
    monkeypatch.setitem(
        __import__("sys").modules, "torch_directml", SimpleNamespace(is_available=lambda: False)
    )

    report = hardware.get_capability_report()

    assert [device["id"] for device in report["devices"]] == ["cpu"]
    assert report["gpu_fallback"]["fallback_device_id"] == "cpu"
    assert report["gpu_fallback"]["fallback_name"] == "CPU"


def test_a_gpu_that_crashed_the_probe_is_not_probed_again(windows_xpu_engine, tmp_path):
    probes = windows_xpu_engine(_fake_xpu([UHD_620]), [UHD_620])
    notes = gpu_guard.CrashNotes(tmp_path)
    notes.record_device_crash("xpu:0", "engine", device_name=UHD_620)

    report = hardware.get_capability_report()

    assert probes == []
    # It stays listed: Automatic skips it with the usual crashed-device note (Try again).
    assert [device["id"] for device in report["devices"]] == ["xpu:0", "directml:0", "cpu"]
    assert "gpu_fallback" not in report
    assert report["device_choice"]["device_id"] == "directml:0"
    assert report["device_choice"]["skipped_device_id"] == "xpu:0"


def test_no_note_while_xpu_still_runs_on_another_intel_gpu(windows_xpu_engine):
    windows_xpu_engine(
        _fake_xpu([ARC_A770, UHD_620]),
        [ARC_A770, UHD_620],
        probe=lambda device: "PI_ERROR_INVALID_BINARY" if device == "xpu:1" else None,
    )

    report = hardware.get_capability_report()

    assert [device["id"] for device in report["devices"]][:1] == ["xpu:0"]
    assert report["device_choice"]["device_id"] == "xpu:0"
    assert "gpu_fallback" not in report


def test_the_probe_runs_inside_a_crash_note(windows_xpu_engine, tmp_path):
    seen: list[list[dict]] = []

    def probe(_device_id):
        seen.append(gpu_guard.CrashNotes(tmp_path).running())
        return None

    windows_xpu_engine(_fake_xpu([ARC_A770]), [ARC_A770], probe=probe)
    hardware.get_capability_report()

    assert [note["device_id"] for note in seen[0]] == ["xpu:0"]
    assert gpu_guard.CrashNotes(tmp_path).running() == []


def test_cpu_and_directml_editions_on_windows_never_probe_torch_xpu(
    windows_xpu_engine, monkeypatch
):
    probes = windows_xpu_engine(_fake_xpu([ARC_A770], available=False), [ARC_A770])
    monkeypatch.setattr(hardware.torch.version, "xpu", None, raising=False)
    monkeypatch.setattr(hardware.torch, "__version__", "2.15.0+cpu")

    report = hardware.get_capability_report()

    assert probes == []
    assert "gpu_fallback" not in report
    assert [device["id"] for device in report["devices"]] == ["directml:0", "cpu"]


def test_linux_xpu_discovery_is_unchanged(monkeypatch):
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.version, "xpu", "20260102", raising=False)
    monkeypatch.setattr(hardware.torch, "xpu", _fake_xpu([ARC_A770]), raising=False)
    monkeypatch.setattr(hardware, "_detect_openvino", lambda *_args: None)
    probes: list[str] = []
    monkeypatch.setattr(
        gpu_fallback, "kernel_probe", lambda _torch, device: probes.append(device) or "broken"
    )

    report = hardware.get_capability_report()

    assert probes == []
    assert any(device["id"] == "xpu:0" for device in report["devices"])
    assert "gpu_fallback" not in report


def test_linux_xpu_discovery_works_without_os_sysconf(monkeypatch):
    # Simulates running test_linux_xpu_discovery_is_unchanged on Windows Python, where
    # os.sysconf does not exist even when sys.platform is patched to "linux".
    monkeypatch.delattr(hardware.os, "sysconf", raising=False)
    test_linux_xpu_discovery_is_unchanged(monkeypatch)


@pytest.mark.parametrize(
    ("message", "native"),
    [
        ("UR_RESULT_ERROR_DEVICE_LOST", True),
        ("Native API failed. Native API returns: -5 (PI_ERROR_OUT_OF_RESOURCES)", True),
        ("level_zero backend failed with error: 2147483646", True),
        ("XPU out of memory. Tried to allocate 2.00 GiB", False),
        ("Expected all tensors to be on the same device", False),
        ("Stopped by the user", False),
    ],
)
def test_native_route_failures_exclude_full_allocators_and_ordinary_errors(message, native):
    assert gpu_fallback.is_native_route_failure(RuntimeError(message)) is native


def test_kernel_probe_reports_the_error_of_a_device_without_kernels():
    assert gpu_fallback.kernel_probe(torch, "cpu") is None
    fake = SimpleNamespace(
        ones=lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("PI_ERROR_INVALID_BINARY\nmore")
        )
    )
    assert gpu_fallback.kernel_probe(fake, "xpu:0") == "PI_ERROR_INVALID_BINARY"


def _engine_on(device_id: str, name: str):
    from localsr.core.inference import InferenceEngine

    engine = InferenceEngine.__new__(InferenceEngine)
    engine._torch_route = True
    engine.available_devices = [
        {"id": device_id, "type": "xpu", "name": f"{name} (Intel XPU, integrated)"},
        {"id": "directml:0", "type": "directml", "name": f"{name} (DirectML)"},
        {"id": "cpu", "type": "cpu", "name": "CPU"},
    ]
    return engine


def test_a_runtime_error_on_xpu_records_the_gpu_and_auto_moves_to_directml(
    windows_xpu_engine, monkeypatch, tmp_path
):
    windows_xpu_engine(_fake_xpu([UHD_620]), [UHD_620])
    engine = _engine_on("xpu:0", UHD_620)
    monkeypatch.setattr(type(engine), "active_backend_id", property(lambda _self: "xpu:0"))

    failure = engine._route_failure(
        torch.device("xpu", 0), RuntimeError("UR_RESULT_ERROR_DEVICE_LOST")
    )

    assert isinstance(failure, gpu_fallback.RouteFailure)
    assert str(failure) == (
        "Intel XPU stopped on Intel UHD Graphics 620 (UR_RESULT_ERROR_DEVICE_LOST). "
        "Automatic uses DirectML on this GPU from the next run."
    )
    record = gpu_guard.CrashNotes(tmp_path).active_crash("xpu:0")
    assert record is not None and record["cause"].startswith("runtime_error")
    choice = hardware.select_automatic_device(
        engine.available_devices, crash_notes=gpu_guard.CrashNotes(tmp_path), verdicts={}
    )
    assert choice["device_id"] == "directml:0"
    assert choice["skipped_device_id"] == "xpu:0"


def test_out_of_memory_on_xpu_is_not_recorded(windows_xpu_engine, monkeypatch, tmp_path):
    windows_xpu_engine(_fake_xpu([ARC_A770]), [ARC_A770])
    engine = _engine_on("xpu:0", ARC_A770)
    monkeypatch.setattr(type(engine), "active_backend_id", property(lambda _self: "xpu:0"))

    failure = engine._route_failure(
        torch.device("xpu", 0), RuntimeError("XPU out of memory. Tried to allocate 1 GiB")
    )

    assert failure is None
    assert gpu_guard.CrashNotes(tmp_path).records() == []


def test_a_native_xpu_error_in_any_job_restarts_the_engine_and_records_the_gpu(
    windows_xpu_engine, tmp_path
):
    from localsr.worker import server

    windows_xpu_engine(_fake_xpu([ARC_A770]), [ARC_A770])
    notes = gpu_guard.CrashNotes(tmp_path)

    assert (
        server._note_device_lost(RuntimeError("XPU out of memory. Tried 2 GiB"), "xpu:0") is False
    )
    assert notes.records() == []
    assert server._note_device_lost(RuntimeError("UR_RESULT_ERROR_DEVICE_LOST"), "xpu:0") is True
    record = notes.active_crash("xpu:0")
    assert record is not None and record["cause"].startswith("runtime_error")
    assert record["device_name"] == f"{ARC_A770} (Intel XPU)"
    # An error the inference engine already recorded (RouteFailure) only restarts it.
    failure = gpu_fallback.RouteFailure("Intel XPU stopped")
    assert server._note_device_lost(failure, "directml:0") is True


def test_runtime_errors_outside_windows_are_left_alone(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(gpu_fallback.sys, "platform", "linux")
    engine = _engine_on("xpu:0", ARC_A770)
    monkeypatch.setattr(type(engine), "active_backend_id", property(lambda _self: "xpu:0"))

    assert engine._route_failure(torch.device("xpu", 0), RuntimeError("DEVICE_LOST")) is None
    assert gpu_guard.CrashNotes(tmp_path).records() == []


def _packaged_xpu_probe(monkeypatch, providers):
    """The installer smoke test's --backend-probe Intel-XPU on a Windows engine."""
    import onnxruntime

    from localsr.core import backend_validation

    monkeypatch.setattr(backend_validation.sys, "platform", "win32")
    monkeypatch.setattr(hardware.torch, "__version__", "2.15.0+xpu")
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: list(providers))
    monkeypatch.setattr(onnxruntime, "disable_telemetry_events", lambda: None)
    return backend_validation.probe("Intel-XPU")


def test_packaged_probe_checks_directml_beside_xpu_on_a_runner_without_an_intel_gpu(
    windows_xpu_engine, monkeypatch
):
    # A CI runner: no Level Zero device, and the smoke test skips the DirectML adapters.
    windows_xpu_engine(_fake_xpu([], available=False), [])
    monkeypatch.setenv("LOCALSR_SKIP_DIRECTML_PROBE", "1")

    result = _packaged_xpu_probe(monkeypatch, ["DmlExecutionProvider", "CPUExecutionProvider"])

    assert result["xpu_build"] is True
    assert result["devices"] == ["cpu"]
    assert result["gpu_fallback"] is None
    assert result["fallback_device"] == "cpu"
    assert result["runtime_verified"] is True


def test_packaged_probe_names_the_directml_device_an_unsupported_intel_gpu_moves_to(
    windows_xpu_engine, monkeypatch
):
    windows_xpu_engine(
        _fake_xpu([UHD_620]), [UHD_620], probe=lambda _device: "PI_ERROR_INVALID_BINARY"
    )

    result = _packaged_xpu_probe(monkeypatch, ["DmlExecutionProvider", "CPUExecutionProvider"])

    assert result["devices"] == ["directml:0", "cpu"]
    assert result["fallback_device"] == "directml:0"


def test_packaged_probe_refuses_an_xpu_engine_without_directml(windows_xpu_engine, monkeypatch):
    windows_xpu_engine(_fake_xpu([ARC_A770]), [ARC_A770])

    with pytest.raises(RuntimeError, match="lacks its DirectML fallback"):
        _packaged_xpu_probe(monkeypatch, ["CPUExecutionProvider"])


def test_failed_integrated_xpu_reports_discrete_choice(windows_xpu_engine):
    windows_xpu_engine(
        _fake_xpu([UHD_620]),
        ["NVIDIA GeForce RTX 3060", UHD_620],
        probe=lambda _: "PI_ERROR_INVALID_BINARY",
    )
    report = hardware.get_capability_report()
    notice = report["gpu_fallback"]
    assert notice["device_name"] == "Intel UHD Graphics 620"
    assert notice["fallback_device_id"] == report["device_choice"]["device_id"] == "directml:0"
    assert notice["fallback_name"] == "NVIDIA GeForce RTX 3060 (DirectML)"


@pytest.mark.parametrize(
    "error",
    [
        torch.OutOfMemoryError("allocation failed"),
        RuntimeError("XPU out of memory. Tried to allocate 64 MiB"),
    ],
)
def test_kernel_probe_preserves_oom_reason(error, tmp_path):
    def fail(*args, **kwargs):
        raise error

    issue = gpu_fallback.kernel_probe(SimpleNamespace(ones=fail), "xpu:0")
    assert isinstance(issue, str) and issue == str(error)
    _, [loss] = gpu_fallback.checked_devices(
        "xpu",
        [0],
        lambda _: {"name": UHD_620},
        lambda _: issue,
        notes=gpu_guard.CrashNotes(tmp_path),
    )
    assert loss.reason == "init_failed"
    assert type(loss.detail) is str


@pytest.mark.parametrize(
    ("issue", "reason"),
    [
        ("XPU out of memory. Tried to allocate 64 MiB", "init_failed"),
        ("PI_ERROR_INVALID_BINARY", "unsupported"),
    ],
)
def test_probe_failure_reason(windows_xpu_engine, issue, reason):
    windows_xpu_engine(_fake_xpu([UHD_620]), [UHD_620], probe=lambda _: issue)
    assert hardware.get_capability_report()["gpu_fallback"]["reason"] == reason


def test_failed_xpu_reports_cpu_when_directml_is_slower(windows_xpu_engine, monkeypatch):
    windows_xpu_engine(_fake_xpu([UHD_620]), [UHD_620], probe=lambda _: "PI_ERROR_INVALID_BINARY")
    monkeypatch.setattr(
        hardware,
        "_read_verdicts",
        lambda: {
            "timing": {"accepted": True, "device_id": "directml:0", "gpu_ms": 200, "cpu_ms": 100}
        },
    )
    report = hardware.get_capability_report()
    notice = report["gpu_fallback"]
    assert notice["fallback_device_id"] == report["device_choice"]["device_id"] == "cpu"
    assert notice["fallback_name"] == "CPU"


def test_runtime_failure_message_reflects_discrete_gpu_or_cpu_choice(
    windows_xpu_engine, monkeypatch
):
    windows_xpu_engine(_fake_xpu([UHD_620]), ["NVIDIA GeForce RTX 3060", UHD_620])
    engine = _engine_on("xpu:0", UHD_620)
    engine.available_devices = [
        {
            "id": "xpu:0",
            "type": "xpu",
            "name": f"{UHD_620} (Intel XPU, integrated)",
            "is_integrated": True,
            "total_memory": 4 * 1024**3,
        },
        {
            "id": "directml:0",
            "type": "directml",
            "name": "NVIDIA GeForce RTX 3060 (DirectML)",
            "is_integrated": False,
            "total_memory": 12 * 1024**3,
        },
        {
            "id": "directml:1",
            "type": "directml",
            "name": f"{UHD_620} (DirectML)",
            "is_integrated": True,
            "total_memory": 4 * 1024**3,
        },
        {"id": "cpu", "type": "cpu", "name": "CPU"},
    ]
    monkeypatch.setattr(type(engine), "active_backend_id", property(lambda _self: "xpu:0"))

    failure = engine._route_failure(
        torch.device("xpu", 0), RuntimeError("UR_RESULT_ERROR_DEVICE_LOST")
    )
    assert isinstance(failure, gpu_fallback.RouteFailure)
    assert str(failure) == (
        "Intel XPU stopped on Intel UHD Graphics 620 (UR_RESULT_ERROR_DEVICE_LOST). "
        "Automatic uses NVIDIA GeForce RTX 3060 (DirectML) from the next run."
    )

    # When same-GPU DirectML is slower than CPU and no discrete GPU exists, Automatic uses CPU.
    cpu_engine = _engine_on("xpu:0", UHD_620)
    monkeypatch.setattr(type(cpu_engine), "active_backend_id", property(lambda _self: "xpu:0"))
    monkeypatch.setattr(
        hardware,
        "_read_verdicts",
        lambda: {
            "timing": {"accepted": True, "device_id": "directml:0", "gpu_ms": 200, "cpu_ms": 100}
        },
    )
    cpu_failure = cpu_engine._route_failure(
        torch.device("xpu", 0), RuntimeError("UR_RESULT_ERROR_DEVICE_LOST")
    )
    assert isinstance(cpu_failure, gpu_fallback.RouteFailure)
    assert str(cpu_failure) == (
        "Intel XPU stopped on Intel UHD Graphics 620 (UR_RESULT_ERROR_DEVICE_LOST). "
        "Automatic uses the CPU from the next run."
    )
