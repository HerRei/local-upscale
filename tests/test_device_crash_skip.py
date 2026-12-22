"""Tests for F8: automatic device choice skipping devices with recorded crashes/hangs."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
import torch

from localsr.core import gpu_guard, hardware, inference
from localsr.core.onnx_runtime import OnnxImageDescriptor, OnnxRoute


def _cpu_device() -> dict:
    gib = 1024**3
    return {
        "id": "cpu",
        "type": "cpu",
        "name": "CPU",
        "total_memory": 16 * gib,
        "free_memory": 10 * gib,
        "supports_fp16": False,
        "recommended_tile_sizes": [128, 256],
        "is_integrated": False,
    }


def _openvino_igpu(device_id: str = "openvino:0", driver: str = "27.20.100.8935") -> dict:
    gib = 1024**3
    return {
        "id": device_id,
        "type": "openvino",
        "name": "Intel(R) UHD Graphics 620 (iGPU) (OpenVINO)",
        "total_memory": 8 * gib,
        "free_memory": 4 * gib,
        "supports_fp16": False,
        "recommended_tile_sizes": [128, 256],
        "is_integrated": True,
        "driver": driver,
    }


def _directml_igpu(device_id: str = "directml:0", driver: str = "27.20.100.8935") -> dict:
    gib = 1024**3
    return {
        "id": device_id,
        "type": "directml",
        "name": "Intel(R) UHD Graphics 620 (DirectML)",
        "total_memory": 8 * gib,
        "free_memory": 4 * gib,
        "supports_fp16": False,
        "recommended_tile_sizes": [128, 256],
        "is_integrated": True,
        "driver": driver,
    }


def _cuda_gpu(index: int, name: str, vram_gb: int, driver: str = "560.70") -> dict:
    gib = 1024**3
    return {
        "id": f"cuda:{index}",
        "type": "cuda",
        "name": f"{name} (CUDA)",
        "total_memory": vram_gb * gib,
        "free_memory": (vram_gb - 1) * gib,
        "supports_fp16": True,
        "recommended_tile_sizes": [256, 512],
        "is_integrated": False,
        "driver": driver,
    }


def _npu_device(device_id: str = "openvino:npu0", driver: str = "32.0.100.2810") -> dict:
    gib = 1024**3
    return {
        "id": device_id,
        "type": "npu",
        "name": "Intel(R) AI Boost (NPU)",
        "total_memory": 8 * gib,
        "free_memory": 4 * gib,
        "supports_fp16": False,
        "recommended_tile_sizes": [128, 256],
        "is_integrated": True,
        "driver": driver,
    }


@pytest.fixture(autouse=True)
def _isolated_gate_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path / "gate"))
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    if hasattr(gpu_guard, "_CRASHED_RECORDS"):
        monkeypatch.setattr(gpu_guard, "_CRASHED_RECORDS", {})
    monkeypatch.setattr(gpu_guard, "_PREFLIGHT_TRIED", set())
    monkeypatch.setattr(gpu_guard, "_PREFLIGHT_TIMEOUTS", set())
    monkeypatch.setattr(gpu_guard, "COMPILE_TIMEOUTS", set())


def test_auto_skips_crashed_onnx_device_and_picks_next_best(monkeypatch, tmp_path):
    """Lane 283 F1: a legacy ONNX CrashNotes entry causes _device_choice to skip OpenVINO."""
    route = OnnxRoute(
        provider="OpenVINOExecutionProvider",
        ep_device=object(),
        device="openvino:0",
        identity="0|Intel UHD Graphics 620|5917|GPU|2025.1|27.20.100.8935",
        label="Intel UHD Graphics 620 (OpenVINO)",
        persist=True,
        kind="GPU",
    )
    monkeypatch.setattr(
        inference, "_onnx_route", lambda dev: route if dev == "openvino:0" else None
    )

    # Record a preflight crash using the existing OnnxImageDescriptor crash key.
    net = torch.nn.Conv2d(3, 3, 3, padding=1)
    import spandrel

    desc = spandrel.ImageModelDescriptor(
        net,
        state_dict=net.state_dict(),
        architecture=SimpleNamespace(name="SPAN"),
        purpose="Restoration",
        tags=[],
        supports_half=False,
        supports_bfloat16=False,
        scale=1,
        input_channels=3,
        output_channels=3,
        size_requirements=spandrel.SizeRequirements(minimum=8, multiple_of=8),
    )
    wrapped = OnnxImageDescriptor(desc, route=route)
    assert wrapped.model.crashes.mark(wrapped.model._crash_key(), "preflight")
    gpu_guard._CRASHED.clear()  # Simulate fresh engine restart reading disk only.

    # With DirectML + OpenVINO + CPU, Auto skips OpenVINO and picks DirectML.
    devices = [_openvino_igpu(), _directml_igpu(), _cpu_device()]
    choice = hardware._device_choice(devices)
    assert choice["device_id"] == "directml:0"
    assert choice["code"] == "picked"
    assert choice["skipped_device_id"] == "openvino:0"
    assert "Intel UHD Graphics 620" in choice["skipped_name"]

    # With only OpenVINO + CPU, Auto skips OpenVINO and moves to CPU.
    choice_cpu = hardware._device_choice([_openvino_igpu(), _cpu_device()])
    assert choice_cpu["device_id"] == "cpu"
    assert choice_cpu["code"] == "picked"
    assert choice_cpu["skipped_device_id"] == "openvino:0"


def test_family_scoped_crash_or_hang_skips_only_that_family(tmp_path):
    """A crash or hang recorded for one model family skips that device only for that family."""
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    notes.record_device_crash(
        "cuda:0",
        "hang",
        family="SPAN",
        device_name="NVIDIA GeForce RTX 4070 (CUDA)",
        driver="560.70",
    )

    devices = [
        _cuda_gpu(0, "NVIDIA GeForce RTX 4070", 12, driver="560.70"),
        _cuda_gpu(1, "NVIDIA GeForce RTX 3060", 8, driver="560.70"),
        _cpu_device(),
    ]

    # For SPAN, Auto skips cuda:0 and picks next-best cuda:1.
    span_choice = hardware.select_automatic_device(devices, family="SPAN")
    assert span_choice["device_id"] == "cuda:1"
    assert span_choice["skipped_device_id"] == "cuda:0"
    assert "RTX 4070" in span_choice["skipped_name"]

    # For ESRGAN, cuda:0 has no crash record, so Auto still picks cuda:0.
    esrgan_choice = hardware.select_automatic_device(devices, family="ESRGAN")
    assert esrgan_choice["device_id"] == "cuda:0"
    assert "skipped_device_id" not in esrgan_choice

    # General device_choice reports the active family skip so the host/UI knows about it.
    top_choice = hardware._device_choice(devices)
    assert top_choice["device_id"] == "cuda:0"
    assert top_choice["family_skips"]["SPAN"]["device_id"] == "cuda:1"
    assert top_choice["family_skips"]["SPAN"]["skipped_device_id"] == "cuda:0"


def test_manual_device_choice_still_works_despite_crash_record():
    """Manual override ignores Auto's skip list and keeps the user's selected device."""
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    notes.record_device_crash(
        "cuda:0",
        "engine",
        family="SPAN",
        device_name="NVIDIA GeForce RTX 4070 (CUDA)",
        driver="560.70",
    )
    devices = [
        _cuda_gpu(0, "NVIDIA GeForce RTX 4070", 12, driver="560.70"),
        _cuda_gpu(1, "NVIDIA GeForce RTX 3060", 8, driver="560.70"),
        _cpu_device(),
    ]

    manual = hardware.resolve_device_for_family(
        devices,
        requested_device="cuda:0",
        automatic=False,
        family="SPAN",
    )
    assert manual["device_id"] == "cuda:0"
    assert "skipped_device_id" not in manual

    auto = hardware.resolve_device_for_family(
        devices,
        requested_device="cuda:0",
        automatic=True,
        family="SPAN",
    )
    assert auto["device_id"] == "cuda:1"
    assert auto["skipped_device_id"] == "cuda:0"


def test_crash_record_clears_on_success_and_on_try_again():
    """A successful run on that device clears the record; Try again clears it explicitly."""
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    notes.record_device_crash(
        "openvino:npu0",
        "engine",
        family="SPAN",
        device_name="Intel AI Boost (NPU)",
        driver="32.0.100.2810",
    )
    devices = [_npu_device(), _cpu_device()]

    assert hardware.select_automatic_device(devices, family="SPAN")["device_id"] == "cpu"

    # Successful run on that device for that family clears the record.
    cleared = notes.clear_device("openvino:npu0", family="SPAN")
    assert cleared >= 1
    after_success = hardware.select_automatic_device(devices, family="SPAN")
    assert after_success["device_id"] == "openvino:npu0"
    assert "skipped_device_id" not in after_success

    # Record again (device-wide + another family), then clear via Try again (all_families=True).
    notes.record_device_crash(
        "openvino:npu0",
        "tile-timeout",
        family=None,
        device_name="Intel AI Boost (NPU)",
        driver="32.0.100.2810",
    )
    assert hardware._device_choice(devices)["device_id"] == "cpu"
    assert notes.clear_device("openvino:npu0", all_families=True) >= 1
    assert hardware._device_choice(devices)["device_id"] == "openvino:npu0"
    assert "skipped_device_id" not in hardware._device_choice(devices)


def test_crash_record_clears_after_app_or_driver_update(monkeypatch):
    """App update (__version__ change) or driver update invalidates and clears the old record."""
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    devices = [
        _cuda_gpu(0, "NVIDIA GeForce RTX 4070", 12, driver="560.70"),
        _cpu_device(),
    ]

    # Record crash on older app version.
    notes.record_device_crash(
        "cuda:0",
        "engine",
        device_name="NVIDIA GeForce RTX 4070 (CUDA)",
        driver="560.70",
        app_version="0.7.9",
    )
    choice_after_app_update = hardware._device_choice(devices)
    assert choice_after_app_update["device_id"] == "cuda:0"
    assert "skipped_device_id" not in choice_after_app_update
    assert list(gpu_guard.gate_cache_directory().glob("crash-*.json")) == []

    # Record crash on current app version with old driver, then update driver.
    notes.record_device_crash(
        "cuda:0",
        "engine",
        device_name="NVIDIA GeForce RTX 4070 (CUDA)",
        driver="560.70",
    )
    assert hardware._device_choice(devices)["device_id"] == "cpu"

    updated_driver_devices = [
        _cuda_gpu(0, "NVIDIA GeForce RTX 4070", 12, driver="566.14"),
        _cpu_device(),
    ]
    choice_after_driver_update = hardware._device_choice(updated_driver_devices)
    assert choice_after_driver_update["device_id"] == "cuda:0"
    assert "skipped_device_id" not in choice_after_driver_update
    assert list(gpu_guard.gate_cache_directory().glob("crash-*.json")) == []


def test_no_skip_when_only_one_device():
    """When only one device exists, Auto never skips it even if it has a recorded crash."""
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    notes.record_device_crash("cpu", "engine", device_name="CPU")
    assert hardware._device_choice([_cpu_device()]) == {
        "device_id": "cpu",
        "code": "only_device",
    }

    notes.record_device_crash(
        "cuda:0", "engine", device_name="NVIDIA GeForce RTX 4070 (CUDA)", driver="560.70"
    )
    only_gpu = [_cuda_gpu(0, "NVIDIA GeForce RTX 4070", 12, driver="560.70")]
    assert hardware._device_choice(only_gpu) == {
        "device_id": "cuda:0",
        "code": "only_device",
    }


def test_settle_preserves_device_and_family_metadata_from_running_note(tmp_path):
    """When an engine crashes natively inside watch(), settle() keeps device/family/driver."""
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    key = gpu_guard.device_crash_key("cuda:0", driver="560.70", family="SPAN")
    running = notes._note(key)
    running.parent.mkdir(parents=True, exist_ok=True)
    running.write_text(
        json.dumps(
            {
                "key": key,
                "pid": 98765,
                "device_id": "cuda:0",
                "device_name": "NVIDIA GeForce RTX 4070 (CUDA)",
                "family": "SPAN",
                "driver": "560.70",
                "app_version": gpu_guard.current_app_version(),
            }
        ),
        encoding="utf-8",
    )

    notes.settle(98765)
    gpu_guard._CRASHED.clear()

    devices = [
        _cuda_gpu(0, "NVIDIA GeForce RTX 4070", 12, driver="560.70"),
        _cpu_device(),
    ]
    assert hardware.select_automatic_device(devices, family="SPAN")["device_id"] == "cpu"
    assert hardware.select_automatic_device(devices, family="ESRGAN")["device_id"] == "cuda:0"


def test_engine_successful_run_clears_recorded_crash_for_that_device_and_family(
    monkeypatch, tmp_path
):
    """A successful run on a device clears its recorded crash for that family (manual override)."""
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    notes.record_device_crash(
        "cpu",
        "engine",
        family="SPAN",
        device_name="CPU",
    )
    assert notes.active_crash("cpu", family="SPAN") is not None

    class Adapter:
        def load(self, path, device, precision, **kwargs):
            import spandrel

            net = torch.nn.Conv2d(3, 3, 3, padding=1)
            desc = spandrel.ImageModelDescriptor(
                net,
                state_dict=net.state_dict(),
                architecture=SimpleNamespace(name="SPAN"),
                purpose="Restoration",
                tags=[],
                supports_half=False,
                supports_bfloat16=False,
                scale=1,
                input_channels=3,
                output_channels=3,
                size_requirements=spandrel.SizeRequirements(minimum=8, multiple_of=8),
            )
            return desc, None

    info = SimpleNamespace(
        half_supported=False,
        safe_memory=True,
        architecture="SPAN",
        scale=1,
        out_channels=3,
        size_requirements_min=8,
        size_requirements_mult=8,
    )
    engine = inference.InferenceEngine(Adapter())
    engine.automatic_device = False  # manual override
    image = torch.linspace(0, 1, 3 * 16 * 16).reshape(3, 16, 16)
    writer = engine.process_image(
        {"tensor": image},
        info,
        "model-span",
        "cpu",
        "fp32",
        16,
        0,
        threading.Event(),
        lambda *args: None,
        temporary_directory=str(tmp_path),
    )
    writer.close()

    assert notes.active_crash("cpu", family="SPAN") is None


def test_tensorrt_native_crash_does_not_also_skip_the_gpu_for_pulse():
    """A crash inside PULSE TensorRT disables only TensorRT: PyTorch CUDA stays the choice."""
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    notes.directory.mkdir(parents=True, exist_ok=True)
    device_key = gpu_guard.device_crash_key("cuda:0", driver="560.70", family="PULSE")
    tensorrt_key = "pulse-tensorrt:0123456789abcdef"
    for key, extra in (
        (
            device_key,
            {
                "device_id": "cuda:0",
                "device_name": "NVIDIA GeForce RTX 4070 (CUDA)",
                "family": "PULSE",
                "driver": "560.70",
                "app_version": gpu_guard.current_app_version(),
            },
        ),
        (tensorrt_key, {}),
    ):
        notes._note(key).write_text(json.dumps({"key": key, "pid": 98765, **extra}))

    notes.settle(98765)

    assert notes.crashed(tensorrt_key) == "engine"
    assert notes.crashed(device_key) is None
    devices = [_cuda_gpu(0, "NVIDIA GeForce RTX 4070", 12), _cpu_device()]
    assert hardware.select_automatic_device(devices, family="PULSE")["device_id"] == "cuda:0"
    assert list(notes.directory.glob("running-*.json")) == []


def test_pytorch_native_crash_for_pulse_still_skips_the_gpu():
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    notes.directory.mkdir(parents=True, exist_ok=True)
    device_key = gpu_guard.device_crash_key("cuda:0", driver="560.70", family="PULSE")
    notes._note(device_key).write_text(
        json.dumps(
            {
                "key": device_key,
                "pid": 98765,
                "device_id": "cuda:0",
                "family": "PULSE",
                "driver": "560.70",
                "app_version": gpu_guard.current_app_version(),
            }
        )
    )
    notes.settle(98765)
    devices = [_cuda_gpu(0, "NVIDIA GeForce RTX 4070", 12), _cpu_device()]
    assert hardware.select_automatic_device(devices, family="PULSE")["device_id"] == "cpu"


def _report_cuda_gpu() -> dict:
    """A CUDA device as the capability report really lists it: no "driver" key."""
    device = _cuda_gpu(0, "NVIDIA GeForce RTX 4070", 12)
    del device["driver"]
    return device


class _FakeNvml:
    def __init__(self, version: str):
        self.version = version

    def nvmlInit_v2(self):
        return 0

    def nvmlShutdown(self):
        return 0

    def nvmlSystemGetDriverVersion(self, buffer, _length):
        buffer.value = self.version.encode("ascii")
        return 0


def _forget_driver_versions():
    for name in dir(hardware):
        cache_clear = getattr(getattr(hardware, name), "cache_clear", None)
        if callable(cache_clear) and "driver" in name:
            cache_clear()


def test_nvidia_driver_update_clears_the_crash_record_on_windows(monkeypatch):
    import ctypes

    nvml = _FakeNvml("560.70")
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: nvml, raising=False)
    monkeypatch.setattr(torch.version, "cuda", "12.8")
    _forget_driver_versions()
    devices = [_report_cuda_gpu(), _cpu_device()]
    before = hardware.device_driver_fingerprint(devices[0])
    gpu_guard.CrashNotes(gpu_guard.gate_cache_directory()).record_device_crash(
        "cuda:0", "engine", device_name="NVIDIA GeForce RTX 4070 (CUDA)", driver=before or ""
    )
    assert hardware._device_choice(devices)["device_id"] == "cpu"

    nvml.version = "566.14"
    _forget_driver_versions()
    after = hardware.device_driver_fingerprint(devices[0])
    assert after != before
    assert hardware._device_choice(devices)["device_id"] == "cuda:0"
    _forget_driver_versions()


def test_in_kernel_amdgpu_update_changes_the_rocm_fingerprint(monkeypatch):
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_read_linux_module_version", lambda _module: None)
    monkeypatch.setattr(torch.version, "hip", "7.1.25424", raising=False)
    device = {"id": "cuda:0", "type": "rocm", "name": "AMD Radeon RX 9060 XT (ROCm)"}
    monkeypatch.setattr(hardware.platform, "release", lambda: "6.17.1-300.fc43.x86_64")
    _forget_driver_versions()
    before = hardware.device_driver_fingerprint(device)
    monkeypatch.setattr(hardware.platform, "release", lambda: "6.18.2-200.fc45.x86_64")
    _forget_driver_versions()
    assert hardware.device_driver_fingerprint(device) != before
    _forget_driver_versions()


def test_intel_gpu_driver_update_changes_the_xpu_fingerprint(monkeypatch):
    version = {"driver": "1.6.31294+21"}
    monkeypatch.setattr(
        torch,
        "xpu",
        SimpleNamespace(
            get_device_properties=lambda _index: SimpleNamespace(driver_version=version["driver"])
        ),
        raising=False,
    )
    monkeypatch.setattr(torch.version, "xpu", "20250101", raising=False)
    device = {"id": "xpu:0", "type": "xpu", "name": "Intel(R) Arc(TM) B580 Graphics (XPU)"}
    _forget_driver_versions()
    before = hardware.device_driver_fingerprint(device)
    version["driver"] = "1.6.32961+7"
    _forget_driver_versions()
    assert hardware.device_driver_fingerprint(device) != before
    _forget_driver_versions()
