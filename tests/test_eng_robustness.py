"""Failing-first and regression tests for 78-eng-robustness.

Covers:
1. OpenVINO iGPU per-tile watchdog timeout + crash mark + structured recovery error.
2. OpenVINO iGPU cold-job spot re-gate on a later interior tile.
3. Intel NPU missing-compiler error mapping (ZE_RESULT_ERROR_UNSUPPORTED_FEATURE /
   NPU_COMPILER_VERSION == "0"), no negative parity verdict, "that device" wording,
   and distro-aware npu_hint metadata.
4. ROCm generic device name resolution via sysfs + /usr/share/libdrm/amdgpu.ids,
   filtering `(null): No such file or directory` child log noise, and structured
   tile 512 -> 256 fallback warning/note.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import sys
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest
import spandrel
import torch

from localsr.core import gpu_guard, hardware, onnx_runtime
from localsr.core.inference import InferenceEngine
from localsr.core.onnx_runtime import (
    GpuDeviceLost,
    GpuRouteRejected,
    GpuTileTimeout,
    OnnxImageDescriptor,
    OnnxRoute,
)
from localsr.worker.server import _device_lost

pytest.importorskip("onnx")
pytest.importorskip("onnxruntime")


def _tiny_descriptor(architecture: str = "SPAN"):
    class IdentityScaleNet(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.conv = torch.nn.Conv2d(3, 3, 1)
            with torch.no_grad():
                self.conv.weight.zero_()
                for c in range(3):
                    self.conv.weight[c, c, 0, 0] = 1.0
                self.conv.bias.zero_()

        def forward(self, image):
            return self.conv(image)

    model = IdentityScaleNet()
    return spandrel.ImageModelDescriptor(
        model,
        state_dict=model.state_dict(),
        architecture=SimpleNamespace(name=architecture),
        purpose="Restoration",
        tags=[],
        supports_half=False,
        supports_bfloat16=False,
        scale=1,
        input_channels=3,
        output_channels=3,
        size_requirements=spandrel.SizeRequirements(minimum=8, multiple_of=8),
    )


def _detailed_tile(seed: int, size: int = 8) -> torch.Tensor:
    gen = torch.Generator().manual_seed(seed)
    return torch.rand(1, 3, size, size, generator=gen)


def _install_fake_openvino_gpu_session(monkeypatch, tmp_path, session_run):
    """Patch _open_ep_session and preflight so an OpenVINO GPU route runs in unit tests."""
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    monkeypatch.setattr(gpu_guard, "_PREFLIGHT_TRIED", set())
    monkeypatch.setattr(gpu_guard, "_PREFLIGHT_TIMEOUTS", set())
    monkeypatch.setattr(gpu_guard, "run", lambda *a, **k: "passed")
    monkeypatch.setattr(
        onnx_runtime,
        "_placement",
        lambda session, provider: {
            "nodes": 4,
            "cpu_nodes": 0,
            "cpu_subgraphs": 0,
            "cpu_heavy": [],
        },
    )
    monkeypatch.setattr(
        onnx_runtime._OnnxImage,
        "_close_profile",
        lambda self, state: {"OpenVINOExecutionProvider"},
    )

    class FakeSession:
        def disable_fallback(self):
            return None

        def get_providers(self):
            return ["OpenVINOExecutionProvider"]

        def end_profiling(self):
            return ""

        def run(self, outputs, feeds, run_options=None):
            return session_run(outputs, feeds, run_options)

    monkeypatch.setattr(
        onnx_runtime,
        "_open_ep_session",
        lambda ort_mod, graph, options, route, provider_options: FakeSession(),
    )
    route = OnnxRoute(
        provider="OpenVINOExecutionProvider",
        ep_device=object(),
        identity="igpu-test-driver-1",
        label="Intel Graphics (OpenVINO)",
        persist=True,
        device="openvino:igpu-test",
        kind="GPU",
    )
    return OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)


def test_openvino_gpu_watchdog_times_out_stalled_tile_and_marks_crashed(monkeypatch, tmp_path):
    """A stalled OpenVINO GPU tile must trip the watchdog, mark crashed, and request restart."""
    release_stall = threading.Event()
    calls = {"n": 0}

    def stalled_run(_outputs, feeds, _run_options):
        calls["n"] += 1
        # Calls 1-3 complete tile 0 + test pattern + timed gate run; call 4 is tile 1,
        # which stalls as in an i915 fence timeout.
        if calls["n"] >= 4:
            release_stall.wait(1.5)
        return [feeds["image"].copy()]

    converted = _install_fake_openvino_gpu_session(monkeypatch, tmp_path, stalled_run)

    try:
        # Tile 0 passes the cold gate under the normal default timeout so Windows xdist
        # CPU contention cannot trip the tight watchdog before reaching stalled tile 1.
        converted(_detailed_tile(1))
        monkeypatch.setattr(onnx_runtime, "OPENVINO_GPU_TILE_TIMEOUT_SECONDS", 0.08, raising=False)
        monkeypatch.setattr(
            onnx_runtime, "OPENVINO_GPU_TILE_TIMEOUT_MULTIPLIER", 0.0, raising=False
        )
        # Tile 1 stalls in session.run; watchdog must abort well before the 1.5 s stall ends.
        started = time.monotonic()
        with pytest.raises(GpuDeviceLost) as exc_info:
            converted(_detailed_tile(2))
        elapsed = time.monotonic() - started
    finally:
        release_stall.set()

    assert elapsed < 0.8, f"Watchdog did not abort stalled tile promptly ({elapsed:.2f}s)"
    assert isinstance(exc_info.value, GpuTileTimeout)
    assert exc_info.value.timeout_seconds == pytest.approx(0.08)
    assert exc_info.value.device == "openvino:igpu-test"
    assert exc_info.value.architecture == "SPAN"
    assert _device_lost(exc_info.value), "Watchdog error must trigger worker restart recovery"
    # The iGPU driver crash key must be marked on disk so the next worker refuses it cleanly.
    notes = gpu_guard.CrashNotes(tmp_path)
    assert notes.crashed(converted.model._crash_key()) is not None
    # A fresh descriptor with the same route refuses immediately from the crash mark.
    fresh = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=converted.model.route)
    with pytest.raises(GpuRouteRejected):
        fresh(_detailed_tile(3))


def test_openvino_gpu_cold_spot_regate_rejects_corrupted_later_tile(monkeypatch, tmp_path):
    """A cold OpenVINO GPU job that passes tile 0 then corrupts a later tile must reject."""
    calls = {"n": 0}

    def corrupt_later_run(_outputs, feeds, _run_options):
        calls["n"] += 1
        # Tile 0 (call 1), test pattern (call 2), timed run (call 3) are accurate;
        # later tiles return a grossly wrong image (~12-16 dB PSNR).
        if calls["n"] >= 4:
            return [np.clip(1.0 - feeds["image"], 0.0, 1.0).astype(np.float32)]
        return [feeds["image"].copy()]

    converted = _install_fake_openvino_gpu_session(monkeypatch, tmp_path, corrupt_later_run)

    # Tile 0 passes the cold gate and writes an accepted verdict.
    converted(_detailed_tile(10))
    assert converted.execution_verified

    # Running subsequent interior tiles on the same cold session must hit the spot re-gate
    # and reject the route rather than silently producing a corrupted image.
    with pytest.raises(GpuRouteRejected, match="gives different results on .* that device"):
        for seed in (11, 12, 13):
            converted(_detailed_tile(seed))

    assert not converted.execution_verified
    verdicts = json.loads((tmp_path / "verdicts.json").read_text(encoding="utf-8"))
    assert verdicts, "Spot re-gate should overwrite the stored accepted verdict"
    assert all(entry["accepted"] is False for entry in verdicts.values())


def test_npu_missing_compiler_ze_error_maps_message_without_storing_verdict(monkeypatch, tmp_path):
    """ZE_RESULT_ERROR_UNSUPPORTED_FEATURE (0x78000003) from compile_npu maps to missing compiler
    with NO negative parity verdict stored."""
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    monkeypatch.setattr(gpu_guard, "_PREFLIGHT_TRIED", set())
    monkeypatch.setattr(gpu_guard, "_PREFLIGHT_TIMEOUTS", set())
    monkeypatch.setattr(gpu_guard, "COMPILE_TIMEOUTS", set())
    monkeypatch.setattr(gpu_guard, "run", lambda *a, **k: "passed")
    monkeypatch.setattr(onnx_runtime, "_PROGRAMS", {})

    ze_child = [
        sys.executable,
        "-c",
        (
            "import sys; "
            "sys.stderr.write('Compilation failed. Level0 pfnCreate2 result: "
            "ZE_RESULT_ERROR_UNSUPPORTED_FEATURE, code 0x78000003\\n'); "
            "sys.exit(2)"
        ),
    ]
    monkeypatch.setattr(gpu_guard, "_child_command", lambda *args: ze_child)

    route = OnnxRoute(
        provider="OpenVINOExecutionProvider",
        ep_device=object(),
        identity="npu-uuid|Intel(R) AI Boost|||1.8.1|npu-driver:1779321600|npu-compiler:1",
        label="Intel AI Boost (NPU)",
        persist=True,
        device="openvino:npu-uuid",
        kind="NPU",
    )
    converted = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)

    with pytest.raises(GpuRouteRejected) as exc_info:
        converted(_detailed_tile(20))

    assert str(exc_info.value) == (
        "Intel AI Boost (NPU) cannot compile models because its compiler is not installed. "
        "Select the CPU."
    )
    assert not (tmp_path / "verdicts.json").exists()
    assert gpu_guard.CrashNotes(tmp_path).crashed(converted.model._crash_key()) is None


def test_npu_compiler_version_zero_maps_message_without_storing_verdict(monkeypatch, tmp_path):
    """NPU_COMPILER_VERSION == '0' maps directly to missing compiler with NO verdict stored."""
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    monkeypatch.setattr(gpu_guard, "_PREFLIGHT_TRIED", set())
    monkeypatch.setattr(gpu_guard, "_PREFLIGHT_TIMEOUTS", set())

    ep_device = SimpleNamespace(ep_metadata={"NPU_COMPILER_VERSION": "0"})
    route = OnnxRoute(
        provider="OpenVINOExecutionProvider",
        ep_device=ep_device,
        identity="npu-uuid|Intel(R) AI Boost|||1.8.1|npu-driver:1779321600|npu-compiler:0",
        label="Intel AI Boost (NPU)",
        persist=True,
        device="openvino:npu-uuid",
        kind="NPU",
    )
    converted = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)

    with pytest.raises(GpuRouteRejected) as exc_info:
        converted(_detailed_tile(21))

    assert str(exc_info.value) == (
        "Intel AI Boost (NPU) cannot compile models because its compiler is not installed. "
        "Select the CPU."
    )
    assert not (tmp_path / "verdicts.json").exists()


def test_rejected_default_wording_says_that_device():
    route = OnnxRoute(
        provider="OpenVINOExecutionProvider",
        ep_device=object(),
        label="Intel AI Boost (NPU)",
        kind="NPU",
    )
    converted = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)
    err = converted.model._rejected()
    assert "that device" in str(err)
    assert "that GPU" not in str(err)


class _SysfsPath:
    """A read-only stand-in for a path under /sys/bus/pci/devices, for Windows: its file
    names cannot hold the ':' of a PCI address such as 0000:04:00.0."""

    def __init__(self, files: dict[str, str], path: str = ""):
        self.files, self.path = files, path

    def __truediv__(self, name: str) -> "_SysfsPath":
        return _SysfsPath(self.files, f"{self.path}/{name}".lstrip("/"))

    def __lt__(self, other: "_SysfsPath") -> bool:
        return self.path < other.path

    def is_file(self) -> bool:
        return self.path in self.files

    def is_dir(self) -> bool:
        return any(key.startswith(self.path + "/") for key in self.files)

    def read_text(self, encoding: str | None = None) -> str:
        if self.path not in self.files:
            raise FileNotFoundError(self.path)
        return self.files[self.path]

    def glob(self, pattern: str) -> list["_SysfsPath"]:
        prefix = self.path + "/" if self.path else ""
        names = {key[len(prefix) :].split("/")[0] for key in self.files if key.startswith(prefix)}
        return [self / name for name in sorted(names) if fnmatch.fnmatch(name, pattern)]


def test_rocm_generic_name_resolves_from_sysfs_and_amdgpu_ids(monkeypatch, tmp_path):
    """When torch reports 'AMD Radeon Graphics' on ROCm, resolve PCI device/revision
    from sysfs against amdgpu.ids, with safe fallback when absent."""
    card = {"vendor": "0x1002\n", "device": "0x7590\n", "revision": "0xc0\n"}
    if sys.platform == "win32":
        pci_root = _SysfsPath({f"0000:04:00.0/{name}": text for name, text in card.items()})
    else:
        pci_root = tmp_path / "sys" / "bus" / "pci" / "devices"
        card_dir = pci_root / "0000:04:00.0"
        card_dir.mkdir(parents=True)
        for name, text in card.items():
            (card_dir / name).write_text(text, encoding="utf-8")

    ids_file = tmp_path / "amdgpu.ids"
    ids_file.write_text(
        "# AMD GPU PCI IDs\n1.0.0\n\n7590,\tC0,\tAMD Radeon RX 9060 XT\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(hardware, "_PCI_DEVICES_ROOT", pci_root, raising=False)
    monkeypatch.setattr(hardware, "_AMDGPU_IDS", ids_file, raising=False)

    gib = 1024**3
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_system_memory", lambda: (32 * gib, 20 * gib))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda *_: {})
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.version, "hip", "7.2.53211")
    monkeypatch.setattr(
        hardware.torch, "xpu", SimpleNamespace(is_available=lambda: False), raising=False
    )
    monkeypatch.setattr(hardware, "_detect_openvino", lambda *_: None)
    monkeypatch.setattr(hardware, "_npu_hint", lambda: None)

    # Integer pci_bus_id (actual torch _CudaDeviceProperties format from devcheck.json).
    fake_cuda = SimpleNamespace(
        is_available=lambda: True,
        device_count=lambda: 1,
        device=lambda _i: nullcontext(),
        mem_get_info=lambda _i: (16 * gib, 16 * gib),
        get_device_properties=lambda _i: SimpleNamespace(
            name="AMD Radeon Graphics",
            major=12,
            minor=0,
            pci_domain_id=0,
            pci_bus_id=4,
            pci_device_id=0,
        ),
    )
    monkeypatch.setattr(hardware.torch, "cuda", fake_cuda)

    report = hardware.get_capability_report()
    rocm = next(d for d in report["devices"] if d["type"] == "rocm")
    assert rocm["name"] == "AMD Radeon RX 9060 XT (ROCm)"

    # String pci_bus_id format ("0000:04:00.0") must also work.
    fake_cuda.get_device_properties = lambda _i: SimpleNamespace(
        name="AMD Radeon Graphics",
        major=12,
        minor=0,
        pci_bus_id="0000:04:00.0",
    )
    report_str = hardware.get_capability_report()
    rocm_str = next(d for d in report_str["devices"] if d["type"] == "rocm")
    assert rocm_str["name"] == "AMD Radeon RX 9060 XT (ROCm)"

    # Missing amdgpu.ids falls back safely to the original torch name.
    monkeypatch.setattr(hardware, "_AMDGPU_IDS", tmp_path / "missing.ids", raising=False)
    report_fallback = hardware.get_capability_report()
    rocm_fb = next(d for d in report_fallback["devices"] if d["type"] == "rocm")
    assert rocm_fb["name"] == "AMD Radeon Graphics (ROCm)"


def test_npu_hint_includes_linux_distro_for_fedora_and_ubuntu(monkeypatch, tmp_path):
    """_npu_hint exposes distro metadata on Linux so Fedora can show its specific hint."""
    from localsr.core import openvino_devices

    fake_npu = {
        "key": "npu-1",
        "name": "Intel(R) AI Boost",
        "kind": "NPU",
        "compiler": "0",
    }
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(openvino_devices, "npu_devices", lambda: [fake_npu])

    fedora_release = tmp_path / "os-release-fedora"
    fedora_release.write_text('NAME="Fedora Linux"\nID=fedora\nVERSION_ID=45\n', encoding="utf-8")
    monkeypatch.setattr(hardware, "_OS_RELEASE", fedora_release, raising=False)
    assert hardware._npu_hint() == {
        "name": "Intel(R) AI Boost",
        "missing": "compiler",
        "distro": "fedora",
    }

    ubuntu_release = tmp_path / "os-release-ubuntu"
    ubuntu_release.write_text(
        'NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\n', encoding="utf-8"
    )
    monkeypatch.setattr(hardware, "_OS_RELEASE", ubuntu_release, raising=False)
    assert hardware._npu_hint() == {
        "name": "Intel(R) AI Boost",
        "missing": "compiler",
        "distro": "ubuntu",
    }


def test_tile_fallback_512_to_256_records_warning_and_job_note(tmp_path, caplog):
    """When OOM forces tile size down from 512 to 256, log a warning and record a job note."""

    class FailOn512(torch.nn.Module):
        def forward(self, x):
            if max(x.shape[2], x.shape[3]) > 320:
                raise RuntimeError("HIP out of memory: failed to allocate workspace")
            return x.clone()

    class Adapter:
        def __init__(self):
            self.model_info = SimpleNamespace(
                scale=1,
                out_channels=3,
                size_requirements_mult=1,
                size_requirements_min=1,
                size_requirements_square=False,
                architecture="ESRGAN",
                half_supported=False,
                safe_memory=False,
            )

        def load(self, path, device, precision):
            return FailOn512().to(device).to(precision), None

    adapter = Adapter()
    engine = InferenceEngine(adapter)
    statuses: list[str] = []
    engine.status_callback = statuses.append

    # Image larger than 256 so tile 512 has input > 320 and fails, while tile 256 succeeds.
    img = torch.rand((3, 400, 400))
    with caplog.at_level(logging.WARNING, logger="localsr.core.inference"):
        writer = engine.process_image(
            {"tensor": img},
            adapter.model_info,
            "fake-resr",
            "cpu",
            "fp32",
            512,
            16,
            threading.Event(),
            lambda *_: None,
            safe_memory=False,
            temporary_directory=str(tmp_path),
        )
    try:
        notes = engine.take_notes()
    finally:
        writer.cleanup()

    assert any("512" in note and "256" in note for note in notes), (
        f"Expected tile 512 -> 256 fallback note, got {notes!r}"
    )
    assert any("512" in rec.message and "256" in rec.message for rec in caplog.records), (
        f"Expected warning log for tile 512 -> 256 fallback, got {[r.message for r in caplog.records]!r}"
    )
    assert any("512" in msg and "256" in msg for msg in statuses)


def test_openvino_gpu_watchdog_aborts_stall_during_gate_run(monkeypatch, tmp_path):
    """A hang during the gate's own timed run also triggers GpuTileTimeout and marks crashed."""
    release_stall = threading.Event()
    calls = {"n": 0}

    def stall_in_gate(_outputs, feeds, _run_options):
        calls["n"] += 1
        if calls["n"] == 3:
            release_stall.wait(1.5)
        return [feeds["image"].copy()]

    converted = _install_fake_openvino_gpu_session(monkeypatch, tmp_path, stall_in_gate)
    monkeypatch.setattr(onnx_runtime, "OPENVINO_GPU_TILE_TIMEOUT_SECONDS", 0.08)
    monkeypatch.setattr(onnx_runtime, "OPENVINO_GPU_TILE_TIMEOUT_MULTIPLIER", 0.0)
    try:
        started = time.monotonic()
        with pytest.raises(GpuTileTimeout):
            converted(_detailed_tile(31))
        elapsed = time.monotonic() - started
    finally:
        release_stall.set()

    # The stall lasts 1.5 s: finishing well before it proves the watchdog fired. 0.8 s was
    # too tight for a loaded CI runner (0.80 s seen on Linux CI, 24 Dec).
    assert elapsed < 1.2
    assert gpu_guard.CrashNotes(tmp_path).crashed(converted.model._crash_key()) == "tile-timeout"


def test_openvino_gpu_spot_regate_runs_once_cold_and_never_on_warm(monkeypatch, tmp_path):
    """A healthy cold OpenVINO GPU job checks one later tile; a warm job runs zero CPU refs."""
    ref_calls = []
    real_ref = onnx_runtime._OnnxImage._reference

    def spy_ref(self, image):
        ref_calls.append(tuple(image.shape))
        return real_ref(self, image)

    monkeypatch.setattr(onnx_runtime._OnnxImage, "_reference", spy_ref)
    converted = _install_fake_openvino_gpu_session(
        monkeypatch, tmp_path, lambda _o, feeds, _r: [feeds["image"].copy()]
    )

    # Cold job: tile 0 triggers initial gate (pattern + tile 0 = 2 refs);
    # tile 2 triggers one spot re-gate (+1 ref); tiles 3-4 add 0 refs.
    for seed in (40, 41, 42, 43, 44):
        converted(_detailed_tile(seed))
    assert len(ref_calls) == 3

    # Warm job with cached verdict: 0 CPU reference calls across multiple tiles.
    ref_calls.clear()
    warm = _install_fake_openvino_gpu_session(
        monkeypatch, tmp_path, lambda _o, feeds, _r: [feeds["image"].copy()]
    )
    for seed in (50, 51, 52, 53):
        warm(_detailed_tile(seed))
    assert ref_calls == []


def test_process_frame_tile_fallback_512_to_256_records_note(caplog):
    """Video process_frame tile 512 -> 256 OOM fallback also logs a warning and job note."""

    class FailOn512(torch.nn.Module):
        def forward(self, x):
            if max(x.shape[2], x.shape[3]) > 320:
                raise RuntimeError("HIP out of memory: failed to allocate workspace")
            return x.clone()

    class Adapter:
        def __init__(self):
            self.model_info = SimpleNamespace(
                scale=1,
                out_channels=3,
                size_requirements_mult=1,
                size_requirements_min=1,
                size_requirements_square=False,
                architecture="ESRGAN",
                half_supported=False,
                safe_memory=False,
            )

        def load(self, path, device, precision):
            return FailOn512().to(device).to(precision), None

    adapter = Adapter()
    engine = InferenceEngine(adapter)
    engine.load_model("fake-resr", "cpu", "fp32", adapter.model_info, safe_memory=False)
    img = torch.rand((3, 400, 400))
    with caplog.at_level(logging.WARNING, logger="localsr.core.inference"):
        out = engine.process_frame(
            img,
            adapter.model_info,
            512,
            16,
            threading.Event(),
            lambda *_: None,
            safe_memory=False,
        )
    assert out.shape == (3, 400, 400)
    notes = engine.take_notes()
    assert any("512" in note and "256" in note for note in notes)
    assert any("512" in rec.message and "256" in rec.message for rec in caplog.records)


def test_gpu_guard_filters_rocm_null_stderr_noise(monkeypatch, caplog):
    """Child process logs strip ROCm's `(null): No such file or directory` stderr noise."""
    noisy_child = [
        sys.executable,
        "-c",
        (
            "import sys; "
            "sys.stderr.write('(null): No such file or directory\\n'); "
            "sys.stderr.write('real child error line\\n'); "
            "sys.stderr.write('(null): No such file or directory\\n'); "
            "sys.exit(2)"
        ),
    ]
    monkeypatch.setattr(gpu_guard, "_child_command", lambda *args: noisy_child)
    with caplog.at_level(logging.WARNING, logger="localsr.core.gpu_guard"):
        outcome = gpu_guard.compile_npu("openvino:npu", b"graph", "SPAN", threading.Event())
    assert outcome == "failed"
    joined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "real child error line" in joined
    assert "(null): No such file or directory" not in joined
