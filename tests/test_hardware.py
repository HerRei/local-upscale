import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from localsr.core import hardware


@pytest.fixture(autouse=True)
def isolate_directml_hardware(monkeypatch):
    from localsr.core import onnx_runtime

    # These are discovery tests, not probes of the CI host's physical adapter.
    monkeypatch.setattr(onnx_runtime, "directml_available", lambda: False)


def test_onnx_discovery_keeps_dxgi_ids_and_separates_shared_memory(monkeypatch):
    from localsr.core import onnx_runtime, windows_adapters

    gib = 1024**3
    monkeypatch.delenv("LOCALSR_SKIP_DIRECTML_PROBE", raising=False)
    monkeypatch.setattr(onnx_runtime, "directml_available", lambda: True)
    monkeypatch.setattr(
        windows_adapters,
        "directml_adapters",
        lambda: [
            {"index": 2, "name": "Intel UHD", "dedicated_memory": 128 * 1024**2},
            {"index": 5, "name": "Discrete GPU", "dedicated_memory": 6 * gib},
        ],
    )
    devices = []
    hardware._detect_directml(devices, 16 * gib, 8 * gib)
    assert [device["id"] for device in devices] == ["directml:2", "directml:5"]
    assert [device["is_integrated"] for device in devices] == [True, False]
    assert [device["total_memory"] for device in devices] == [16 * gib, 6 * gib]
    assert all(device["free_memory"] == 4 * gib for device in devices)
    assert all(not device["supports_fp16"] for device in devices)


def test_mps_and_cpu_capabilities_always_describe_shared_memory(monkeypatch):
    gib = 1024**3
    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(hardware.platform, "mac_ver", lambda: ("15.4", ("", "", ""), ""))
    monkeypatch.delenv("LOCALSR_EDITION", raising=False)
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * gib, 8 * gib))
    monkeypatch.setattr(hardware, "_mps_memory", lambda _total, _available: (12 * gib, 6 * gib))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda _total, _available: {})
    monkeypatch.setattr(hardware.torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        hardware.torch,
        "xpu",
        SimpleNamespace(is_available=lambda: False),
        raising=False,
    )

    devices = hardware.get_capability_report()["devices"]

    assert next(device for device in devices if device["id"] == "mps")["is_integrated"] is True
    assert next(device for device in devices if device["id"] == "cpu")["is_integrated"] is False
    assert all(isinstance(device["is_integrated"], bool) for device in devices)


def test_directml_probe_can_be_explicitly_skipped_for_hardwareless_packaging_vm(
    monkeypatch,
):
    fake_directml = SimpleNamespace(
        is_available=lambda: (_ for _ in ()).throw(
            AssertionError("DirectML hardware probe should have been skipped")
        )
    )
    monkeypatch.setitem(sys.modules, "torch_directml", fake_directml)
    monkeypatch.setenv("LOCALSR_SKIP_DIRECTML_PROBE", "1")
    devices = []

    hardware._detect_directml(devices, 16 * 1024**3, 8 * 1024**3)

    assert devices == []


def test_discovers_each_available_directml_adapter(monkeypatch):
    gib = 1024**3
    monkeypatch.delenv("LOCALSR_SKIP_DIRECTML_PROBE", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "torch_directml",
        SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: 2,
            device_name=lambda index: ["Intel(R) Iris(R) Xe Graphics\x00", "NVIDIA GeForce RTX"][
                index
            ],
        ),
    )
    devices = []

    hardware._detect_directml(devices, 16 * gib, 8 * gib)

    assert [device["id"] for device in devices] == ["directml:0", "directml:1"]
    assert all(device["type"] == "directml" for device in devices)
    assert all(device["is_integrated"] is True for device in devices)
    assert devices[0]["name"] == "Intel(R) Iris(R) Xe Graphics (DirectML)"
    assert devices[1]["name"] == "NVIDIA GeForce RTX (DirectML)"


def test_directml_name_failure_keeps_adapter_ids_selectable(monkeypatch):
    def name(index):
        if index == 0:
            raise RuntimeError("Driver name lookup failed")
        return "Intel(R) UHD Graphics"

    monkeypatch.delenv("LOCALSR_SKIP_DIRECTML_PROBE", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "torch_directml",
        SimpleNamespace(is_available=lambda: True, device_count=lambda: 2, device_name=name),
    )
    devices = []
    hardware._detect_directml(devices, 16 * 1024**3, 8 * 1024**3)
    assert [(device["id"], device["name"]) for device in devices] == [
        ("directml:0", "DirectML Device 0"),
        ("directml:1", "Intel(R) UHD Graphics (DirectML)"),
    ]


@pytest.mark.parametrize(
    "failure", [OSError("DirectML.dll missing"), RuntimeError("Driver failed")]
)
def test_directml_driver_failure_preserves_cpu_capabilities(monkeypatch, failure):
    def unavailable():
        raise failure

    monkeypatch.setattr(hardware.sys, "platform", "win32")
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * 1024**3, 8 * 1024**3))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda *_: {})
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        hardware.torch, "xpu", SimpleNamespace(is_available=lambda: False), raising=False
    )
    monkeypatch.delenv("LOCALSR_SKIP_DIRECTML_PROBE", raising=False)
    monkeypatch.setitem(sys.modules, "torch_directml", SimpleNamespace(is_available=unavailable))

    assert [d["id"] for d in hardware.get_capability_report()["devices"]] == ["cpu"]


def _setup_fake_win_arm64(monkeypatch, tmp_path, *, machine="ARM64", platform="win32"):
    from localsr.core import qnn_devices

    gib = 1024**3
    qnn_devices.clear_cache()
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(hardware.sys, "platform", platform)
    # The CPU brand reads the registry on win32, which a Mac or Linux has none of; it is cached
    # too, so an earlier test's answer would otherwise decide whether this one passes.
    hardware.cpu_brand.cache_clear()
    monkeypatch.setattr(hardware, "_raw_cpu_brand", lambda: "Test CPU")
    monkeypatch.setattr(qnn_devices.platform, "machine", lambda: machine)
    monkeypatch.setattr(qnn_devices.platform, "version", lambda: "10.0.26100")
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * gib, 8 * gib))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda _total, _available: {})
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        hardware.torch,
        "xpu",
        SimpleNamespace(is_available=lambda: False),
        raising=False,
    )
    monkeypatch.setenv("LOCALSR_SKIP_DIRECTML_PROBE", "1")
    return qnn_devices


def _fake_ort_with_qnn(*, providers=None, session_factory=None, ep_devices=None, registered=None):
    class _SessionOptions:
        def __init__(self):
            self.entries = {}
            self.ep_devices = []

        def add_session_config_entry(self, key, value):
            self.entries[key] = value

        def add_provider_for_devices(self, devices, options):
            self.ep_devices.append((devices, options))

    def _default_session(graph, sess_options=None, providers=None):
        if session_factory is not None:
            return session_factory(graph, sess_options=sess_options, providers=providers)
        return SimpleNamespace(
            disable_fallback=lambda: None,
            get_providers=lambda: ["QNNExecutionProvider"],
        )

    return SimpleNamespace(
        __version__="1.31.1",
        SessionOptions=_SessionOptions,
        InferenceSession=_default_session,
        disable_telemetry_events=lambda: None,
        get_available_providers=lambda: list(providers or []),
        get_ep_devices=lambda: list(ep_devices or []),
        register_execution_provider_library=lambda name, path: (
            registered.append((name, path)) if registered is not None else None
        ),
    )


@pytest.mark.parametrize(
    ("platform_name", "machine"),
    [("darwin", "arm64"), ("linux", "aarch64"), ("win32", "AMD64")],
)
def test_qnn_never_appears_off_windows_arm64(monkeypatch, tmp_path, platform_name, machine):
    _setup_fake_win_arm64(monkeypatch, tmp_path, machine=machine, platform=platform_name)
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        _fake_ort_with_qnn(providers=["QNNExecutionProvider"]),
    )

    report = hardware.get_capability_report()

    assert all(not device["id"].startswith("qnn:") for device in report["devices"])
    assert report["npu_architectures"] is None
    assert report["device_choice"] == {"device_id": "cpu", "code": "only_device"}


def test_qnn_is_absent_when_provider_is_missing_or_htp_session_fails(monkeypatch, tmp_path):
    qnn_devices = _setup_fake_win_arm64(monkeypatch, tmp_path)
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        _fake_ort_with_qnn(providers=["CPUExecutionProvider"]),
    )
    monkeypatch.delitem(sys.modules, "onnxruntime_qnn", raising=False)

    report = hardware.get_capability_report()
    assert [d["id"] for d in report["devices"]] == ["cpu"]
    assert report["device_choice"] == {"device_id": "cpu", "code": "only_device"}

    # Provider is reported, but creating a session on QnnHtp.dll fails.
    probe_calls = []

    def failing_session(graph, sess_options=None, providers=None):
        probe_calls.append((sess_options, providers))
        raise RuntimeError("QnnHtp.dll failed to load")

    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        _fake_ort_with_qnn(providers=["QNNExecutionProvider"], session_factory=failing_session),
    )
    report = hardware.get_capability_report()
    assert [d["id"] for d in report["devices"]] == ["cpu"]
    assert len(probe_calls) == 1

    # The negative verdict is cached across fresh in-memory state.
    qnn_devices.clear_cache()
    assert hardware.get_capability_report()["devices"][0]["id"] == "cpu"
    assert len(probe_calls) == 1


def test_qnn_npu_discovery_caches_probe_and_reports_c24_fields(monkeypatch, tmp_path):
    qnn_devices = _setup_fake_win_arm64(monkeypatch, tmp_path)
    probe_calls = []
    registered = []
    ep_device = SimpleNamespace(
        ep_name="QNNExecutionProvider",
        device=SimpleNamespace(type="OrtHardwareDeviceType.NPU", metadata={}),
        ep_metadata={"FULL_DEVICE_NAME": "Snapdragon X Elite NPU", "version": "2.9.0"},
    )

    def ok_session(graph, sess_options=None, providers=None):
        probe_calls.append((graph, sess_options.entries, sess_options.ep_devices, providers))
        return SimpleNamespace(
            disable_fallback=lambda: None,
            get_providers=lambda: ["QNNExecutionProvider"],
        )

    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        _fake_ort_with_qnn(
            providers=["CPUExecutionProvider"],
            ep_devices=[ep_device],
            registered=registered,
            session_factory=ok_session,
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime_qnn",
        SimpleNamespace(
            __version__="2.9.0",
            get_library_path=lambda: "C:/qnn/onnxruntime_providers_qnn.dll",
            get_qnn_htp_path=lambda: "C:/qnn/QnnHtp.dll",
        ),
    )

    report = hardware.get_capability_report()

    qnn_dev = next(d for d in report["devices"] if d["id"] == "qnn:0")
    assert qnn_dev["type"] == "npu"
    assert qnn_dev["name"] == "Snapdragon X Elite NPU (QNN)"
    assert qnn_dev["supports_fp16"] is False
    assert qnn_dev["is_integrated"] is True
    assert report["npu_architectures"] == [
        "SPAN",
        "PULSE",
        "ESRGAN",
        "FBCNN",
        "NAFNet",
        "WinkyNet",
    ]
    assert report["device_choice"] == {"device_id": "qnn:0", "code": "picked"}
    assert report["gpu_suggestion"] is None
    assert registered == [("QNNExecutionProvider", "C:/qnn/onnxruntime_providers_qnn.dll")]
    assert len(probe_calls) == 1
    assert probe_calls[0][1]["session.disable_cpu_ep_fallback"] == "1"
    assert probe_calls[0][2][0][1] == {"backend_path": "C:/qnn/QnnHtp.dll"}

    # Probe verdict stays cached on disk across process restarts (cleared memory cache).
    qnn_devices.clear_cache()
    report_again = hardware.get_capability_report()
    assert any(d["id"] == "qnn:0" for d in report_again["devices"])
    assert len(probe_calls) == 1


def test_device_choice_reports_cpu_faster_when_speed_check_favours_cpu(monkeypatch, tmp_path):
    import json

    _setup_fake_win_arm64(monkeypatch, tmp_path, machine="AMD64", platform="win32")
    monkeypatch.delenv("LOCALSR_SKIP_DIRECTML_PROBE", raising=False)
    from localsr.core import onnx_runtime, windows_adapters

    monkeypatch.setattr(onnx_runtime, "directml_available", lambda: True)
    monkeypatch.setattr(
        windows_adapters,
        "directml_adapters",
        lambda **_: [
            {
                "index": 0,
                "name": "NVIDIA GeForce GT 1030",
                "dedicated_memory": 2 * 1024**3,
                "shared_memory": 4 * 1024**3,
                "uma": False,
            }
        ],
    )
    (tmp_path / "verdicts.json").write_text(
        json.dumps(
            {
                "gt1030": {
                    "accepted": True,
                    "device": "NVIDIA GeForce GT 1030 (DirectML)",
                    "device_id": "directml:0",
                    "gpu_ms": 950.0,
                    "cpu_ms": 210.0,
                }
            }
        ),
        encoding="utf-8",
    )

    report = hardware.get_capability_report()

    assert report["device_choice"] == {
        "device_id": "cpu",
        "code": "cpu_faster",
        "slower_name": "NVIDIA GeForce GT 1030",
    }


def test_discovers_rocm_and_intel_integrated_xpu(monkeypatch):
    gib = 1024**3
    # The Linux ROCm engine; Windows HIP adds an arch gate (test_windows_rocm_edition.py).
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * gib, 8 * gib))
    monkeypatch.setattr(
        hardware,
        "_system_pressure_snapshot",
        lambda _total, _available: {
            "system_memory_pressure_percent": 50.0,
            "system_memory_pressure_level": "low",
            "system_compressed_memory": 0,
            "system_swap_total": 0,
            "system_swap_used": 0,
        },
    )
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.version, "hip", "6.4")

    fake_cuda = SimpleNamespace(
        is_available=lambda: True,
        device_count=lambda: 1,
        device=lambda _index: nullcontext(),
        mem_get_info=lambda _index: (6 * gib, 8 * gib),
        get_device_properties=lambda _index: SimpleNamespace(
            name="Test Radeon",
            major=9,
            minor=0,
        ),
    )
    fake_xpu = SimpleNamespace(
        is_available=lambda: True,
        device_count=lambda: 1,
        mem_get_info=lambda _index: (5 * gib, 8 * gib),
        get_device_properties=lambda _index: SimpleNamespace(
            name="Test Intel Graphics",
            has_fp16=True,
            is_integrated_gpu=True,
        ),
    )
    monkeypatch.setattr(hardware.torch, "cuda", fake_cuda)
    monkeypatch.setattr(hardware.torch, "xpu", fake_xpu, raising=False)

    report = hardware.get_capability_report()
    rocm = next(device for device in report["devices"] if device["type"] == "rocm")
    xpu = next(device for device in report["devices"] if device["type"] == "xpu")

    assert rocm["id"] == "cuda:0"
    assert "ROCm" in rocm["name"]
    assert rocm["free_memory"] == 6 * gib
    assert xpu["id"] == "xpu:0"
    assert "Intel XPU" in xpu["name"]
    assert xpu["is_integrated"] is True
    assert xpu["supports_fp16"] is True

    snapshot = hardware.get_memory_snapshot("xpu:0")
    assert snapshot["device_total_memory"] == 8 * gib
    assert snapshot["device_free_memory"] == 5 * gib


def test_macos_pressure_and_swap_parsers():
    assert hardware._parse_macos_pressure("System-wide memory free percentage: 71%\n") == 29.0
    assert hardware._parse_macos_pressure("not available") is None
    assert hardware._parse_macos_swap("total = 2.00G  used = 384.50M  free = 1.62G") == (
        2 * 1024**3,
        int(384.5 * 1024**2),
    )
    assert hardware._pressure_level(74.9) == "low"
    assert hardware._pressure_level(75.0) == "moderate"
    assert hardware._pressure_level(90.0) == "high"


macos_only = pytest.mark.skipif(sys.platform != "darwin", reason="reads the macOS VM counters")


@macos_only
def test_macos_memory_readings_start_no_program(monkeypatch):
    """A job reads memory every second; the readings come from the kernel in this process.
    Four programs per reading (vm_stat twice, memory_pressure, sysctl) cost a fast photo job
    about 7 % of its time."""
    import subprocess

    def refuse(*_args, **_kwargs):
        raise AssertionError("a memory reading started a program")

    monkeypatch.setattr(subprocess, "check_output", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    total, available = hardware._system_memory()
    readings = hardware._system_pressure_snapshot(total, available)
    assert total > 0 and 0 < available <= total
    assert 0.0 <= readings["system_memory_pressure_percent"] <= 100.0
    assert readings["system_swap_total"] >= readings["system_swap_used"] >= 0
    assert readings["system_compressed_memory"] >= 0


@macos_only
def test_macos_memory_readings_mean_what_the_system_tools_say():
    """The in-process readings agree with vm_stat, memory_pressure -Q and sysctl
    vm.swapusage, read just before and just after (memory moves in between)."""
    import re
    import subprocess

    def tools():
        vm = subprocess.check_output(["vm_stat"], text=True)
        page = int(re.search(r"page size of (\d+) bytes", vm).group(1))
        pages = {k.lower(): int(v) for k, v in re.findall(r"Pages ([\w ]+):\s+(\d+)\.", vm)}
        reclaimable = sum(pages[k] for k in ("free", "inactive", "speculative", "purgeable"))
        pressure = hardware._parse_macos_pressure(
            subprocess.check_output(["memory_pressure", "-Q"], text=True)
        )
        swap_total, swap_used = hardware._parse_macos_swap(
            subprocess.check_output(["sysctl", "vm.swapusage"], text=True)
        )
        return {
            "available": reclaimable * page,
            "pressure": pressure,
            "compressed": pages["occupied by compressor"] * page,
            "swap_total": swap_total,
            "swap_used": swap_used,
        }

    before = tools()
    total, available = hardware._system_memory()
    readings = hardware._system_pressure_snapshot(total, available)
    after = tools()
    mib, gib = 1024**2, 1024**3

    def agrees(value, key, slack):
        low, high = sorted((before[key], after[key]))
        assert low - slack <= value <= high + slack, (key, value, before[key], after[key])

    agrees(available, "available", gib / 4)
    agrees(readings["system_memory_pressure_percent"], "pressure", 2.0)
    agrees(readings["system_compressed_memory"], "compressed", gib / 4)
    # sysctl prints swap in MiB with two decimals.
    agrees(readings["system_swap_total"], "swap_total", 0.01 * mib)
    agrees(readings["system_swap_used"], "swap_used", 64 * mib)


def test_mps_snapshot_exposes_allocator_and_pressure(monkeypatch):
    gib = 1024**3
    # An Apple silicon Mac: the Intel Mac edition never reports MPS, so the CI smoke on
    # macos-15-intel must not take this path.
    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(hardware.platform, "mac_ver", lambda: ("15.4", ("", "", ""), ""))
    monkeypatch.delenv("LOCALSR_EDITION", raising=False)
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * gib, 5 * gib))
    monkeypatch.setattr(hardware.torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(hardware.torch.mps, "current_allocated_memory", lambda: 1 * gib)
    monkeypatch.setattr(hardware.torch.mps, "driver_allocated_memory", lambda: 2 * gib)
    monkeypatch.setattr(
        hardware.torch.mps, "recommended_max_memory", lambda: 10 * gib, raising=False
    )
    monkeypatch.setattr(
        hardware,
        "_system_pressure_snapshot",
        lambda _total, _available: {
            "system_memory_pressure_percent": 82.0,
            "system_memory_pressure_level": "moderate",
            "system_compressed_memory": 3 * gib,
            "system_swap_total": 4 * gib,
            "system_swap_used": 1 * gib,
        },
    )

    snapshot = hardware.get_memory_snapshot("mps")

    assert snapshot["mps_tensor_allocated_memory"] == 1 * gib
    assert snapshot["mps_driver_allocated_memory"] == 2 * gib
    assert snapshot["mps_recommended_max_memory"] == 10 * gib
    assert snapshot["system_memory_pressure_level"] == "moderate"
    assert snapshot["system_compressed_memory"] == 3 * gib


def test_discovers_nvidia_cuda_and_intel_discrete_xpu(monkeypatch):
    gib = 1024**3
    monkeypatch.setattr(hardware, "_system_memory", lambda: (32 * gib, 20 * gib))
    monkeypatch.setattr(
        hardware,
        "_system_pressure_snapshot",
        lambda _total, _available: {
            "system_memory_pressure_percent": 30.0,
            "system_memory_pressure_level": "low",
            "system_compressed_memory": 0,
            "system_swap_total": 0,
            "system_swap_used": 0,
        },
    )
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.version, "hip", None)

    fake_cuda = SimpleNamespace(
        is_available=lambda: True,
        device_count=lambda: 2,
        device=lambda _index: nullcontext(),
        mem_get_info=lambda index: ((10 - index) * gib, 12 * gib),
        get_device_properties=lambda index: SimpleNamespace(
            name=f"Test GeForce {index}",
            major=8 if index == 0 else 5,
            minor=9 if index == 0 else 0,
        ),
    )
    fake_xpu = SimpleNamespace(
        is_available=lambda: True,
        device_count=lambda: 1,
        mem_get_info=lambda _index: (14 * gib, 16 * gib),
        get_device_properties=lambda _index: SimpleNamespace(
            name="Test Arc A770",
            has_fp16=True,
            is_integrated_gpu=False,
        ),
    )
    monkeypatch.setattr(hardware.torch, "cuda", fake_cuda)
    monkeypatch.setattr(hardware.torch, "xpu", fake_xpu, raising=False)

    report = hardware.get_capability_report()
    cuda_devices = [device for device in report["devices"] if device["type"] == "cuda"]
    xpu = next(device for device in report["devices"] if device["type"] == "xpu")

    assert [device["id"] for device in cuda_devices] == ["cuda:0", "cuda:1"]
    assert all("CUDA" in device["name"] for device in cuda_devices)
    # Compute capability 8.9 supports fp16; 5.0 predates fp16 support.
    assert cuda_devices[0]["supports_fp16"] is True
    assert cuda_devices[1]["supports_fp16"] is False
    assert cuda_devices[0]["free_memory"] == 10 * gib
    assert xpu["name"] == "Test Arc A770 (Intel XPU, discrete)"
    assert xpu["is_integrated"] is False
    # The CPU fallback is always enumerated last.
    assert report["devices"][-1]["id"] == "cpu"


def test_directml_uses_uma_and_counts_shared_memory_for_integrated_gpus(monkeypatch):
    from localsr.core import onnx_runtime, windows_adapters

    gib = 1024**3
    monkeypatch.delenv("LOCALSR_SKIP_DIRECTML_PROBE", raising=False)
    monkeypatch.setattr(onnx_runtime, "directml_available", lambda: True)
    adapters = [
        # An AMD APU with a 2 GiB BIOS carve-out: the old "< 512 MiB" guess called it discrete.
        {
            "index": 0,
            "name": "AMD Radeon 780M",
            "dedicated_memory": 2 * gib,
            "uma": True,
            "budget": 2 * gib,
            "usage": 0,
            "shared_budget": 7 * gib,
            "shared_usage": 0,
        },
        # Windows grants this process little right now: the budget follows it.
        {
            "index": 1,
            "name": "Intel UHD",
            "dedicated_memory": 128 * 1024**2,
            "uma": None,
            "budget": 3 * gib,
            "usage": 1 * gib,
            "shared_budget": 0,
            "shared_usage": 0,
        },
    ]
    monkeypatch.setattr(windows_adapters, "directml_adapters", lambda **_: adapters)
    devices = []
    hardware._detect_directml(devices, 16 * gib, 12 * gib)
    amd, intel = devices
    assert amd["is_integrated"] is True and amd["total_memory"] == 16 * gib
    assert amd["free_memory"] == 6 * gib  # half the available RAM, not the 2 GiB carve-out
    assert intel["is_integrated"] is True  # no UMA answer: the old guess decides
    assert intel["free_memory"] == int(2 * gib * 0.85)


def test_integrated_rocm_gpu_is_budgeted_from_shared_memory(monkeypatch):
    from contextlib import nullcontext

    gib = 1024**3
    # The Linux ROCm engine; Windows HIP adds an arch gate (test_windows_rocm_edition.py).
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_system_memory", lambda: (32 * gib, 20 * gib))
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.version, "hip", "7.2")
    monkeypatch.setattr(
        hardware.torch,
        "cuda",
        SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: 1,
            device=lambda _index: nullcontext(),
            mem_get_info=lambda _index: (400 * 1024**2, 512 * 1024**2),
            get_device_properties=lambda _index: SimpleNamespace(
                name="AMD Radeon 780M", major=11, minor=0, is_integrated=1
            ),
        ),
    )
    monkeypatch.setattr(
        hardware.torch, "xpu", SimpleNamespace(is_available=lambda: False), raising=False
    )
    report = hardware.get_capability_report()
    apu = next(device for device in report["devices"] if device["id"] == "cuda:0")
    assert apu["is_integrated"] is True
    assert apu["free_memory"] == 10 * gib  # not the 400 MiB the carve-out reports


def test_integrated_gpu_gets_no_allocator_cap_against_its_carve_out(monkeypatch):
    from localsr.core import inference

    calls = []
    fake = SimpleNamespace(
        get_device_properties=lambda _device: SimpleNamespace(is_integrated=1),
        mem_get_info=lambda _device: (400 * 1024**2, 512 * 1024**2),
        set_per_process_memory_fraction=lambda *args: calls.append(args),
    )
    monkeypatch.setattr(inference.torch, "cuda", fake)
    assert inference._apply_gpu_memory_limit(inference.torch.device("cuda", 0), True) is None
    assert calls == []


def test_openvino_gpus_are_offered_with_stable_ids(monkeypatch):
    from localsr.core import openvino_devices

    gib = 1024**3
    monkeypatch.setattr(
        openvino_devices,
        "gpu_devices",
        lambda: [
            {
                "key": "8680677d060000000002000000000000",
                "name": "Intel(R) Graphics (iGPU)",
                "integrated": True,
                "total_memory": 30 * gib,
                "max_allocation": 4 * gib,
                "luid": "20cc4f2663550000",
                "device_id": "0x7d67",
                "architecture": "GPU: vendor=0x8086 arch=v12.70.4",
                "plugin_version": "1.8.1",
                "ep_device": object(),
            }
        ],
    )
    devices = []
    hardware._detect_openvino(devices, 12 * gib)
    (device,) = devices
    assert device["id"] == "openvino:8680677d060000000002000000000000"
    assert device["type"] == "openvino" and device["is_integrated"]
    assert device["free_memory"] == 6 * gib and not device["supports_fp16"]


def test_openvino_discovery_failure_hides_nothing_else(monkeypatch):
    from localsr.core import openvino_devices

    def broken():
        raise OSError("plugin library missing")

    monkeypatch.setattr(openvino_devices, "gpu_devices", broken)
    devices = [{"id": "cpu"}]
    hardware._detect_openvino(devices, 1024**3)
    assert devices == [{"id": "cpu"}]


@pytest.mark.skipif(sys.platform != "win32", reason="real DXGI and D3D12 calls")
def test_dxgi_queries_work_on_the_windows_software_adapter():
    """Every Windows machine has WARP, Microsoft's software D3D12 adapter, so the raw COM
    calls (function-table slots, structure layouts) run against a real adapter here."""
    from localsr.core.windows_adapters import directml_adapters

    adapters = directml_adapters(include_software=True)
    warp = next(adapter for adapter in adapters if adapter["software"])
    assert warp["vendor_id"] == 0x1414
    assert len(warp["luid"]) == 16 and int(warp["luid"], 16) >= 0
    assert warp["uma"] is True  # WARP renders in system memory
    assert warp["budget"] > 0 and warp["usage"] >= 0
    assert warp["shared_budget"] >= 0 and warp["shared_usage"] >= 0
    version = warp["driver_version"]
    assert version is None or len(version.split(".")) == 4
    # Without include_software the WARP adapter is never offered.
    assert not any(adapter["software"] for adapter in directml_adapters())
    # A lookup without a Direct3D device still reads names, ids, memory and the driver.
    looked_up = next(
        adapter
        for adapter in directml_adapters(include_software=True, probe=False)
        if adapter["software"]
    )
    assert looked_up["luid"] == warp["luid"] and looked_up["uma"] is None
    assert looked_up["driver_version"] == warp["driver_version"]


def test_a_cpu_only_edition_names_the_download_for_its_gpu(monkeypatch, tmp_path):
    from localsr.core import windows_adapters

    cpu = [{"type": "cpu"}]
    monkeypatch.setattr(hardware, "_edition_gpu_download", lambda: None)
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    adapters = [{"name": "Intel(R) UHD Graphics 620", "vendor_id": 0x8086}]
    monkeypatch.setattr(windows_adapters, "directml_adapters", lambda **_: adapters)
    assert hardware._gpu_suggestion(cpu) == {
        "name": "Intel(R) UHD Graphics 620",
        "download": "DirectML",
    }
    adapters[0] = {"name": "NVIDIA GeForce RTX 4060", "vendor_id": 0x10DE}
    assert hardware._gpu_suggestion(cpu)["download"] == "CUDA"
    # An edition that already uses a GPU suggests nothing.
    assert hardware._gpu_suggestion([{"type": "directml"}, *cpu]) is None

    from localsr.core import openvino_devices

    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_DRM_ROOT", tmp_path)
    monkeypatch.setattr(openvino_devices, "plugin_registered", lambda: True)
    monkeypatch.setattr(openvino_devices, "intel_gpu_runtime_installed", lambda: False)
    (tmp_path / "card0" / "device").mkdir(parents=True)
    (tmp_path / "card0" / "device" / "vendor").write_text("0x8086\n")
    assert hardware._gpu_suggestion(cpu) == {"name": "Intel graphics", "download": "intel-driver"}
    # Intel's driver is already there: installing it again would not help.
    monkeypatch.setattr(openvino_devices, "intel_gpu_runtime_installed", lambda: True)
    assert hardware._gpu_suggestion(cpu) is None
    # An edition without OpenVINO cannot use Intel graphics at all.
    monkeypatch.setattr(openvino_devices, "intel_gpu_runtime_installed", lambda: False)
    monkeypatch.setattr(openvino_devices, "plugin_registered", lambda: False)
    assert hardware._gpu_suggestion(cpu) is None
    # A second, NVIDIA or AMD card wins over the integrated Intel graphics on card0.
    (tmp_path / "card1" / "device").mkdir(parents=True)
    (tmp_path / "card1" / "device" / "vendor").write_text("0x1002\n")
    assert hardware._gpu_suggestion(cpu) == {"name": "an AMD GPU", "download": "ROCm"}


def test_the_rocm_edition_never_offers_the_rocm_download_for_a_gpu_it_cannot_reach(
    monkeypatch, tmp_path
):
    """R1-01: the ROCm AppImage without /dev/kfd said "the ROCm download of LocalSR can use"
    the AMD GPU, which is the download already running. It says what keeps the GPU away."""
    cpu = [{"type": "cpu"}]
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_DRM_ROOT", tmp_path)
    (tmp_path / "card1" / "device").mkdir(parents=True)
    (tmp_path / "card1" / "device" / "vendor").write_text("0x1002\n")
    monkeypatch.setattr(hardware, "_edition_gpu_download", lambda: "ROCm")
    monkeypatch.setattr(hardware, "_KFD", tmp_path / "kfd")
    assert hardware._gpu_suggestion(cpu) == {
        "name": "an AMD GPU",
        "download": "ROCm",
        "unusable": "kfd",
    }
    # /dev/kfd is there and open to this user: ROCm itself does not take the card.
    (tmp_path / "kfd").write_text("")
    assert hardware._gpu_suggestion(cpu)["unusable"] == "driver"
    # A CPU-only edition still names the ROCm download.
    monkeypatch.setattr(hardware, "_edition_gpu_download", lambda: None)
    assert hardware._gpu_suggestion(cpu) == {"name": "an AMD GPU", "download": "ROCm"}
    # The CUDA edition on an NVIDIA card it cannot use does not offer CUDA either.
    (tmp_path / "card1" / "device" / "vendor").write_text("0x10de\n")
    monkeypatch.setattr(hardware, "_edition_gpu_download", lambda: "CUDA")
    assert hardware._gpu_suggestion(cpu) == {
        "name": "an NVIDIA GPU",
        "download": "CUDA",
        "unusable": "driver",
    }


def _npu(compiler="458781"):
    return {
        "key": "80d1d11eb73811eab3de0242ac130004",
        "name": "Intel(R) AI Boost",
        "kind": "NPU",
        "integrated": True,
        "total_memory": 0,
        "max_allocation": 0,
        "luid": "",
        "device_id": "",
        "architecture": "3720",
        "plugin_version": "1.8.1",
        "driver": "npu-driver:1779321600|npu-compiler:458781",
        "compiler": compiler,
        "ep_device": object(),
    }


def test_an_intel_npu_is_offered_as_its_own_device(monkeypatch):
    from localsr.core import openvino_devices

    gib = 1024**3
    monkeypatch.setattr(openvino_devices, "gpu_devices", lambda: [])
    monkeypatch.setattr(openvino_devices, "npu_devices", lambda: [_npu()])
    devices = []
    hardware._detect_openvino(devices, 12 * gib)
    (device,) = devices
    assert device["id"] == "openvino:80d1d11eb73811eab3de0242ac130004"
    assert device["type"] == "npu" and device["name"] == "Intel(R) AI Boost (NPU)"
    assert device["is_integrated"] and not device["supports_fp16"]
    assert device["free_memory"] == 6 * gib


def test_an_npu_without_its_compiler_is_not_offered_but_named_in_a_hint(monkeypatch):
    from localsr.core import openvino_devices

    monkeypatch.setattr(openvino_devices, "gpu_devices", lambda: [])
    monkeypatch.setattr(openvino_devices, "npu_devices", lambda: [_npu(compiler="0")])
    devices = []
    hardware._detect_openvino(devices, 8 * 1024**3)
    assert devices == []
    hint = hardware._npu_hint()
    assert hint is not None
    assert hint["name"] == "Intel(R) AI Boost"
    assert hint["missing"] == "compiler"
    monkeypatch.setattr(openvino_devices, "npu_devices", lambda: [_npu()])
    assert hardware._npu_hint() is None


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("Intel(R) UHD Graphics 620", "Intel UHD Graphics 620"),
        ("Intel(R) UHD Graphics 620 (iGPU)", "Intel UHD Graphics 620"),
        ("Intel(R) Arc(TM) A770 Graphics (dGPU)", "Intel Arc A770 Graphics"),
        ("Intel® Arc™ 140V GPU (16GB)", "Intel Arc 140V GPU (16GB)"),
        ("Intel(R) AI Boost", "Intel AI Boost"),
        ("NVIDIA GeForce RTX 3060", "NVIDIA GeForce RTX 3060"),
    ],
)
def test_display_name_matches_the_hardware_menu(raw, shown):
    # desktop/src/lib/hardwareRoutes.test.ts checks cleanDeviceName with the same names.
    assert hardware.display_name(raw) == shown


def _fake_cuda_cards(monkeypatch, cards, architectures):
    """Two-card CUDA host: ``cards`` is a list of (name, major, minor)."""
    gib = 1024**3
    monkeypatch.setattr(hardware, "_system_memory", lambda: (32 * gib, 20 * gib))
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.version, "hip", None)
    attributes = {
        "is_available": lambda: True,
        "device_count": lambda: len(cards),
        "device": lambda _index: nullcontext(),
        "mem_get_info": lambda _index: (8 * gib, 8 * gib),
        "get_device_properties": lambda index: SimpleNamespace(
            name=cards[index][0], major=cards[index][1], minor=cards[index][2]
        ),
    }
    if architectures is not None:
        attributes["get_arch_list"] = lambda: architectures
    monkeypatch.setattr(hardware.torch, "cuda", SimpleNamespace(**attributes))
    monkeypatch.setattr(
        hardware.torch, "xpu", SimpleNamespace(is_available=lambda: False), raising=False
    )


CUDA13_ARCHITECTURES = ["sm_75", "sm_80", "sm_86", "sm_90", "sm_100", "sm_120"]


def test_a_card_the_cuda_build_has_no_code_for_is_not_offered_beside_a_newer_one(monkeypatch):
    # The old card is cuda:0, so before the fix the first-run and "auto" choices
    # (the first GPU in this list) picked the one card that cannot run a job.
    _fake_cuda_cards(
        monkeypatch,
        [("GeForce GTX 1070", 6, 1), ("GeForce RTX 3060", 8, 6)],
        CUDA13_ARCHITECTURES,
    )
    report = hardware.get_capability_report()
    cuda = [device for device in report["devices"] if device["type"] == "cuda"]
    assert [device["id"] for device in cuda] == ["cuda:1"]
    assert "RTX 3060" in cuda[0]["name"]
    from localsr.automation import select_device

    assert select_device("auto") == "cuda:1"


@pytest.mark.parametrize("card", [("GeForce GTX 1080 Ti", 6, 1), ("Tesla V100", 7, 0)])
def test_a_host_with_only_unsupported_cuda_cards_offers_none_of_them(monkeypatch, card):
    _fake_cuda_cards(monkeypatch, [card], CUDA13_ARCHITECTURES)
    report = hardware.get_capability_report()
    assert [device["id"] for device in report["devices"]] == ["cpu"]
    from localsr.automation import select_device

    assert select_device("auto") == "cpu"


@pytest.mark.parametrize(
    ("capability", "architectures", "expected"),
    [
        ((7, 5), CUDA13_ARCHITECTURES, True),  # RTX 20 and GTX 16 (TU116/117)
        ((8, 9), CUDA13_ARCHITECTURES, True),  # Ada runs the sm_86 code
        ((12, 0), CUDA13_ARCHITECTURES, True),
        ((7, 0), CUDA13_ARCHITECTURES, False),  # Volta
        ((6, 1), CUDA13_ARCHITECTURES, False),  # Pascal
        ((6, 1), ["sm_61", "sm_75"], True),  # an older build still serves Pascal
        ((7, 5), ["sm_90a"], False),
        ((8, 0), ["compute_75"], True),  # PTX is compiled at run time
    ],
)
def test_cuda_arch_support_follows_the_build(capability, architectures, expected):
    assert hardware._cuda_arch_supported(capability, architectures) is expected


def test_cuda_cards_stay_listed_when_the_build_cannot_name_its_architectures(monkeypatch):
    _fake_cuda_cards(monkeypatch, [("GeForce GTX 1070", 6, 1)], None)
    report = hardware.get_capability_report()
    assert [device["id"] for device in report["devices"]] == ["cuda:0", "cpu"]


def test_mps_capability_report_carries_apple_chip_name(monkeypatch):
    gib = 1024**3
    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(hardware.platform, "mac_ver", lambda: ("15.4", ("", "", ""), ""))
    monkeypatch.delenv("LOCALSR_EDITION", raising=False)
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * gib, 11 * gib))
    monkeypatch.setattr(hardware, "_mps_memory", lambda _total, _available: (12 * gib, 8 * gib))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda _total, _available: {})
    monkeypatch.setattr(hardware.torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        hardware.torch,
        "xpu",
        SimpleNamespace(is_available=lambda: False),
        raising=False,
    )
    monkeypatch.setattr(
        hardware.subprocess,
        "check_output",
        lambda cmd, **_kw: "Apple M1 Pro\n" if "machdep.cpu.brand_string" in cmd else "",
    )

    report = hardware.get_capability_report()
    mps = next(device for device in report["devices"] if device["id"] == "mps")
    assert mps["name"] == "Apple GPU (Metal)"
    assert mps.get("chip") == "Apple M1 Pro"


def test_windows_intel_igpu_detected_on_both_directml_and_openvino(monkeypatch, tmp_path):
    from localsr.core import onnx_runtime, openvino_devices, windows_adapters

    gib = 1024**3
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.delenv("LOCALSR_SKIP_DIRECTML_PROBE", raising=False)
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * gib, 12 * gib))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda _total, _available: {})
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        hardware.torch, "xpu", SimpleNamespace(is_available=lambda: False), raising=False
    )
    monkeypatch.setattr(onnx_runtime, "directml_available", lambda: True)
    monkeypatch.setattr(
        windows_adapters,
        "directml_adapters",
        lambda **_: [
            {
                "index": 0,
                "name": "Intel(R) Iris(R) Xe Graphics",
                "dedicated_memory": 128 * 1024**2,
                "shared_memory": 8 * gib,
                "vendor_id": 0x8086,
                "uma": True,
                "budget": 6 * gib,
                "usage": 0,
                "shared_budget": 4 * gib,
                "shared_usage": 0,
            }
        ],
    )
    monkeypatch.setattr(
        openvino_devices,
        "gpu_devices",
        lambda: [
            {
                "key": "8680a09a010000000002000000000000",
                "name": "Intel(R) Iris(R) Xe Graphics (iGPU)",
                "integrated": True,
                "total_memory": 8 * gib,
                "max_allocation": 4 * gib,
                "luid": "",
                "device_id": "0x9aa0",
                "architecture": "GPU: vendor=0x8086",
                "plugin_version": "1.8.1",
                "ep_device": object(),
            }
        ],
    )
    monkeypatch.setattr(openvino_devices, "npu_devices", lambda: [])

    report = hardware.get_capability_report()
    by_id = {device["id"]: device for device in report["devices"]}

    assert {"directml:0", "openvino:8680a09a010000000002000000000000", "cpu"} == set(by_id)
    assert by_id["directml:0"]["is_integrated"] is True
    assert by_id["directml:0"]["free_memory"] == 6 * gib
    assert by_id["openvino:8680a09a010000000002000000000000"]["is_integrated"] is True
    assert by_id["openvino:8680a09a010000000002000000000000"]["free_memory"] == 6 * gib
    assert report["device_choice"]["code"] == "picked"
    assert report["device_choice"]["device_id"] in {
        "directml:0",
        "openvino:8680a09a010000000002000000000000",
    }


def test_auto_device_choice_prefers_discrete_gpu_over_integrated_gpu(monkeypatch, tmp_path):
    gib = 1024**3
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))

    # Hybrid DirectML laptop: iGPU listed first with 16 GiB shared RAM, dGPU second with 6 GiB VRAM.
    dml_hybrid = [
        {
            "id": "directml:0",
            "type": "directml",
            "name": "Intel(R) Iris(R) Xe Graphics (DirectML)",
            "total_memory": 16 * gib,
            "is_integrated": True,
        },
        {
            "id": "directml:1",
            "type": "directml",
            "name": "AMD Radeon RX 6600M (DirectML)",
            "total_memory": 6 * gib,
            "is_integrated": False,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 16 * gib,
            "is_integrated": False,
        },
    ]
    assert hardware._device_choice(dml_hybrid) == {"device_id": "directml:1", "code": "picked"}

    # Native ROCm/CUDA dGPU beats Intel OpenVINO iGPU even when the iGPU reports more shared RAM.
    rocm_and_igpu = [
        {
            "id": "openvino:8680677d060000000002000000000000",
            "type": "openvino",
            "name": "Intel(R) Graphics (iGPU) (OpenVINO)",
            "total_memory": 30 * gib,
            "is_integrated": True,
        },
        {
            "id": "cuda:0",
            "type": "rocm",
            "name": "AMD Radeon RX 9060 XT (ROCm)",
            "total_memory": 16 * gib,
            "is_integrated": False,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 64 * gib,
            "is_integrated": False,
        },
    ]
    assert hardware._device_choice(rocm_and_igpu) == {"device_id": "cuda:0", "code": "picked"}

    # Intel XPU discrete Arc beats Intel XPU integrated even when iGPU reports higher shared memory.
    xpu_hybrid = [
        {
            "id": "xpu:0",
            "type": "xpu",
            "name": "Intel Arc Graphics (Intel XPU, integrated)",
            "total_memory": 16 * gib,
            "is_integrated": True,
        },
        {
            "id": "xpu:1",
            "type": "xpu",
            "name": "Intel Arc A750 (Intel XPU, discrete)",
            "total_memory": 8 * gib,
            "is_integrated": False,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 32 * gib,
            "is_integrated": False,
        },
    ]
    assert hardware._device_choice(xpu_hybrid) == {"device_id": "xpu:1", "code": "picked"}

    # OpenVINO iGPU (tier 2) beats OpenVINO NPU (tier 1).
    igpu_and_npu = [
        {
            "id": "openvino:npu0",
            "type": "npu",
            "name": "Intel(R) AI Boost (NPU)",
            "total_memory": 12 * gib,
            "is_integrated": True,
        },
        {
            "id": "openvino:gpu0",
            "type": "openvino",
            "name": "Intel(R) Graphics (iGPU) (OpenVINO)",
            "total_memory": 8 * gib,
            "is_integrated": True,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 16 * gib,
            "is_integrated": False,
        },
    ]
    assert hardware._device_choice(igpu_and_npu) == {"device_id": "openvino:gpu0", "code": "picked"}


def test_igpu_fallback_picks_sole_igpu_and_falls_back_when_slower_than_cpu(monkeypatch, tmp_path):
    import json

    gib = 1024**3
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))

    # Sole AMD APU is picked automatically when no dGPU is present.
    sole_apu = [
        {
            "id": "directml:0",
            "type": "directml",
            "name": "AMD Radeon 780M (DirectML)",
            "total_memory": 16 * gib,
            "is_integrated": True,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 16 * gib,
            "is_integrated": False,
        },
    ]
    assert hardware._device_choice(sole_apu) == {"device_id": "directml:0", "code": "picked"}

    # Apple Silicon unified MPS is picked even though is_integrated=True.
    apple_mps = [
        {
            "id": "mps",
            "type": "mps",
            "name": "Apple GPU (Metal)",
            "total_memory": 12 * gib,
            "is_integrated": True,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 16 * gib,
            "is_integrated": False,
        },
    ]
    assert hardware._device_choice(apple_mps) == {"device_id": "mps", "code": "picked"}

    # When an Intel OpenVINO iGPU is slower than CPU, Auto falls back to CPU with cleaned name.
    (tmp_path / "verdicts.json").write_text(
        json.dumps(
            {
                "uhd620-ov": {
                    "accepted": True,
                    "device": "Intel(R) UHD Graphics 620 (iGPU) (OpenVINO)",
                    "device_id": "openvino:uhd620",
                    "gpu_ms": 620.0,
                    "cpu_ms": 180.0,
                }
            }
        ),
        encoding="utf-8",
    )
    ov_igpu = [
        {
            "id": "openvino:uhd620",
            "type": "openvino",
            "name": "Intel(R) UHD Graphics 620 (iGPU) (OpenVINO)",
            "total_memory": 8 * gib,
            "is_integrated": True,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 16 * gib,
            "is_integrated": False,
        },
    ]
    assert hardware._device_choice(ov_igpu) == {
        "device_id": "cpu",
        "code": "cpu_faster",
        "slower_name": "Intel UHD Graphics 620",
    }

    # When one iGPU route (OpenVINO) is slower than CPU, Auto falls back to the other (DirectML).
    dual_route_igpu = [
        *ov_igpu[:-1],
        {
            "id": "directml:0",
            "type": "directml",
            "name": "Intel(R) UHD Graphics 620 (DirectML)",
            "total_memory": 16 * gib,
            "is_integrated": True,
        },
        ov_igpu[-1],
    ]
    assert hardware._device_choice(dual_route_igpu) == {
        "device_id": "directml:0",
        "code": "picked",
    }


def test_intel_mac_edition_disables_mps_even_when_torch_reports_mps_available(monkeypatch):
    gib = 1024**3
    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.platform, "machine", lambda: "x86_64")
    monkeypatch.delenv("LOCALSR_EDITION", raising=False)
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * gib, 11 * gib))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda _total, _available: {})
    monkeypatch.setattr(hardware.torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        hardware.torch,
        "xpu",
        SimpleNamespace(is_available=lambda: False),
        raising=False,
    )

    assert hardware.is_intel_mac_edition() is True
    assert hardware.mps_usable() is False
    report = hardware.get_capability_report()
    assert [device["id"] for device in report["devices"]] == ["cpu"]

    # Apple silicon macOS keeps MPS usable when PyTorch reports MPS available.
    monkeypatch.setattr(hardware.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(hardware.platform, "mac_ver", lambda: ("15.4", ("", "", ""), ""))
    assert hardware.is_intel_mac_edition() is False
    assert hardware.mps_usable() is True


def test_legacy_apple_silicon_macos_disables_gpu_and_emits_fallback_without_probing_mps(
    monkeypatch,
):
    from pathlib import Path

    from localsr.core import (
        coreml_runtime,
        edition,
        image_edit,
        inference,
        live_video,
        raw_denoise,
        video_engines,
    )
    from localsr.video_models.flashvsr import engine as flashvsr_engine

    gib = 1024**3
    monkeypatch.setattr(edition.sys, "platform", "darwin")
    monkeypatch.setattr(edition.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(edition.platform, "mac_ver", lambda: ("14.8.3", ("", "", ""), ""))
    monkeypatch.delenv("LOCALSR_EDITION", raising=False)
    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(hardware, "_system_memory", lambda: (32 * gib, 20 * gib))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda _total, _available: {})
    monkeypatch.setattr(hardware, "_apple_chip_name", lambda: "Apple M2 Pro")

    def forbid_mps():
        raise AssertionError("MPS must never be probed on macOS < 15")

    monkeypatch.setattr(hardware.torch.backends.mps, "is_built", forbid_mps)
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", forbid_mps)
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        hardware.torch,
        "xpu",
        SimpleNamespace(is_available=lambda: False),
        raising=False,
    )

    assert edition.is_legacy_apple_silicon_macos() is True
    assert hardware.mps_usable() is False

    coreml_runtime.coreml_available.cache_clear()
    try:
        assert coreml_runtime.coreml_available() is False
    finally:
        coreml_runtime.coreml_available.cache_clear()

    report = hardware.get_capability_report()
    assert [device["id"] for device in report["devices"]] == ["cpu"]
    assert report["gpu_fallback"]["route"] == "mps"
    assert report["gpu_fallback"]["reason"] == "legacy_macos"
    assert report["gpu_fallback"]["device_name"] == "Apple M2 Pro"
    assert report["gpu_fallback"]["fallback_device_id"] == "cpu"

    with pytest.raises(RuntimeError, match="macOS 15"):
        inference._resolve_torch_device("mps")
    with pytest.raises(RuntimeError, match="macOS 15"):
        inference._resolve_torch_device("mps:0")
    assert inference._resolve_torch_device("cpu").type == "cpu"

    assert video_engines.mlx_usable() is False
    assert "macOS 15" in (video_engines.seedvr2_runtime_issue() or "")
    assert "macOS 15" in (video_engines.flashvsr_runtime_issue() or "")
    assert "macOS 15" in (video_engines.kandinsky_vsr_runtime_issue() or "")
    assert "macOS 15" in (video_engines.live_runtime_issue() or "")

    with pytest.raises(ValueError, match="macOS 15"):
        flashvsr_engine._resolve_device_and_backend("mps")
    with pytest.raises(ValueError, match="macOS 15"):
        flashvsr_engine._resolve_device_and_backend("auto")
    with pytest.raises(live_video.LiveVideoUnavailable, match="macOS 15"):
        live_video.LiveEngine("/nonexistent.pth", (256, 256))
    with pytest.raises(ValueError, match="macOS 15"):
        image_edit.resolve_edit_gpu(Path("/bin/true"), "mps", "METAL")

    monkeypatch.setattr(raw_denoise.sys, "platform", "darwin")
    monkeypatch.setattr(raw_denoise.platform, "machine", lambda: "arm64")
    monkeypatch.delenv(raw_denoise.EP_ENV, raising=False)
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(
            get_available_providers=lambda: ["CoreMLExecutionProvider", "CPUExecutionProvider"]
        ),
    )
    assert raw_denoise._onnx_providers() == ["CPUExecutionProvider"]
    monkeypatch.setenv(raw_denoise.EP_ENV, "coreml")
    assert raw_denoise._onnx_providers() == ["CPUExecutionProvider"]

    # Additional P1/P2 Sonoma paths: worker request normalization (explicit + automatic),
    # RIFE, VOSR, Steppe, Kandinsky SR, SeedVR2 factory/photo, Kandinsky VSR, sleep recovery,
    # video pipeline cleanup, backend probe, and GGML_METAL_DEVICES=0 in native_environment.
    from localsr.core import (
        backend_validation,
        child_processes,
        kandinsky_sr,
        seedvr2_photo,
        sleep_recovery,
        steppe_sr,
        video_pipeline,
        vosr_sr,
    )
    from localsr.video_models.kandinsky_vsr import engine as kandinsky_vsr_engine
    from localsr.video_models.rife import engine as rife_engine
    from localsr.worker.server import WorkerServer

    worker = WorkerServer.__new__(WorkerServer)
    worker._engine = None
    worker.last_capabilities = None
    assert worker._resolve_automatic_request_device({"device": "mps"})["device"] == "cpu"
    assert (
        worker._resolve_automatic_request_device({"device": "mps", "automatic_device": False})[
            "device"
        ]
        == "cpu"
    )
    assert (
        worker._resolve_automatic_request_device({"device": "mps:0", "automatic_device": True})[
            "device"
        ]
        == "cpu"
    )

    assert rife_engine.torch_device_for("mps").type == "cpu"
    with pytest.raises(vosr_sr.VosrRefused, match="macOS 15"):
        vosr_sr.load(None, None, Path("/tmp"), "mps", 512, 512)
    with pytest.raises(steppe_sr.SteppeRefused, match="macOS 15"):
        steppe_sr.load(None, None, Path("/tmp"), "mps", 512, 512)
    assert vosr_sr._mps_supports_bf16("mps") is False
    assert steppe_sr._mps_supports_bf16("mps") is False
    assert "RAM" in kandinsky_sr.memory_reading("mps")[1]
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="macOS 15"):
        kandinsky_sr.admit(kandinsky_sr.photo_model("kandinsky_imagesr_2_q8"), "mps", "auto")
    with pytest.raises(video_engines.TemporalEngineUnavailable, match="macOS 15"):
        video_engines.resolve_video_engine("seedvr2")
    with pytest.raises(seedvr2_photo.RecoverRefused, match="macOS 15"):
        seedvr2_photo._engine_class()
    with pytest.raises(video_engines.TemporalEngineUnavailable, match="macOS 15"):
        kandinsky_vsr_engine.resolve_device("mps")
    assert video_engines.mlx_probe_main() == 1
    assert backend_validation.probe("cpu")["mps_is_built"] is False
    assert child_processes.native_environment().get("GGML_METAL_DEVICES") == "0"

    # Sleep recovery and video cleanup must not touch MPS or import MLX on Sonoma.
    sleep_recovery.reset_gpu_after_sleep("mps", model_kind="flashvsr")
    assert list(video_pipeline._release_after_last_frame(iter([1, 2]), None, "mps")) == [1, 2]

    # Unreadable SystemVersion.plist must not crash worker startup and must fall back
    # to the Darwin kernel version cleanly.
    def deny_mac_ver():
        raise PermissionError("SystemVersion.plist unreadable")

    monkeypatch.setattr(edition.platform, "mac_ver", deny_mac_ver)
    monkeypatch.setattr(
        edition.os,
        "uname",
        lambda: SimpleNamespace(sysname="Darwin", release="23.6.0"),
        raising=False,
    )
    assert edition.is_legacy_apple_silicon_macos(sys_platform="darwin", machine="arm64") is True
    monkeypatch.setattr(
        edition.os,
        "uname",
        lambda: SimpleNamespace(sysname="Darwin", release="24.1.0"),
        raising=False,
    )
    assert edition.is_legacy_apple_silicon_macos(sys_platform="darwin", machine="arm64") is False

    # Unknown macOS version fails closed when passed explicitly; macOS 15+, Intel, Linux,
    # and Windows are unaffected.
    assert (
        edition.is_legacy_apple_silicon_macos(sys_platform="darwin", machine="arm64", mac_ver="")
        is True
    )
    assert (
        edition.is_legacy_apple_silicon_macos(
            sys_platform="darwin", machine="arm64", mac_ver="15.0"
        )
        is False
    )
    assert (
        edition.is_legacy_apple_silicon_macos(
            sys_platform="darwin", machine="arm64", mac_ver="26.2"
        )
        is False
    )
    assert (
        edition.is_legacy_apple_silicon_macos(
            sys_platform="darwin", machine="x86_64", mac_ver="14.8.3"
        )
        is False
    )
    assert (
        edition.is_legacy_apple_silicon_macos(
            sys_platform="linux", machine="aarch64", mac_ver="14.8.3"
        )
        is False
    )
    assert (
        edition.is_legacy_apple_silicon_macos(
            sys_platform="win32", machine="arm64", mac_ver="14.8.3"
        )
        is False
    )


def test_intel_mac_edition_lists_no_edit_features(monkeypatch):
    """The Intel Mac build ships no editing runtime: Edit, its options and Expand are absent
    (not offered and failing), and every other step the engine has stays listed."""
    from localsr.core.edition import INTEL_MAC_MISSING_FEATURES
    from localsr.worker.server import _engine_features

    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.platform, "machine", lambda: "arm64")
    monkeypatch.delenv("LOCALSR_EDITION", raising=False)
    apple_silicon = set(_engine_features(["spandrel_image"]))
    assert set(INTEL_MAC_MISSING_FEATURES) <= apple_silicon

    monkeypatch.setattr(hardware.platform, "machine", lambda: "x86_64")
    intel = set(_engine_features(["spandrel_image"]))
    assert not intel & set(INTEL_MAC_MISSING_FEATURES)
    assert intel == apple_silicon - set(INTEL_MAC_MISSING_FEATURES)

    # The edition variable names it too (a Rosetta run of an arm64 dev tree, the host's env).
    monkeypatch.setattr(hardware.platform, "machine", lambda: "arm64")
    monkeypatch.setenv("LOCALSR_EDITION", "macos-intel")
    assert not set(_engine_features(["spandrel_image"])) & set(INTEL_MAC_MISSING_FEATURES)


def test_windows_arm_edition_lists_no_edit_features(monkeypatch):
    """The Windows on ARM build ships no editing runtime either (supports_edit_runtime is False
    on win32 arm64, lane 468): Edit, its options and Expand are absent there too. The Intel
    Mac rules for Metal and pickled checkpoints stay Intel Mac only."""
    from localsr.core.edition import INTEL_MAC_MISSING_FEATURES, is_intel_mac_edition
    from localsr.worker.server import _engine_features

    monkeypatch.delenv("LOCALSR_EDITION", raising=False)
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    monkeypatch.setattr(hardware.platform, "machine", lambda: "AMD64")
    x64 = set(_engine_features(["spandrel_image"]))
    assert set(INTEL_MAC_MISSING_FEATURES) <= x64

    monkeypatch.setattr(hardware.platform, "machine", lambda: "ARM64")
    arm = set(_engine_features(["spandrel_image"]))
    assert not arm & set(INTEL_MAC_MISSING_FEATURES)
    assert arm == x64 - set(INTEL_MAC_MISSING_FEATURES)
    assert not is_intel_mac_edition()

    # The host names the edition (types.rs BuildInfo: windows + aarch64 + Labs).
    monkeypatch.setattr(hardware.platform, "machine", lambda: "AMD64")
    monkeypatch.setenv("LOCALSR_EDITION", "windows-arm")
    assert not set(_engine_features(["spandrel_image"])) & set(INTEL_MAC_MISSING_FEATURES)
    assert not is_intel_mac_edition()


def test_is_windows_arm_edition_checks_platform_arch_and_env(monkeypatch):
    """T21: is_windows_arm_edition matches native win32 arm64/aarch64 or LOCALSR_EDITION,
    never macOS/Linux arm64 or Windows x64 emulation."""
    from localsr.core.edition import (
        INTEL_MAC_MISSING_FEATURES,
        is_windows_arm_edition,
        missing_features,
    )

    monkeypatch.delenv("LOCALSR_EDITION", raising=False)
    assert is_windows_arm_edition(sys_platform="win32", machine="ARM64") is True
    assert is_windows_arm_edition(sys_platform="win32", machine="aarch64") is True
    assert is_windows_arm_edition(sys_platform="win32", machine="AMD64") is False
    assert is_windows_arm_edition(sys_platform="darwin", machine="arm64") is False
    assert is_windows_arm_edition(sys_platform="linux", machine="aarch64") is False

    monkeypatch.setenv("LOCALSR_EDITION", "  WINDOWS-ARM ")
    assert is_windows_arm_edition(sys_platform="win32", machine="AMD64") is True
    assert missing_features() == INTEL_MAC_MISSING_FEATURES


def test_automatic_never_picks_an_unmeasured_gpu_over_a_measured_cpu(monkeypatch, tmp_path):
    """Issue 268: the GTX 850M measured slower than the CPU and was dropped; the unmeasured
    HD 4600 then won by rank. A GPU nobody timed must not replace a CPU that was timed."""
    import json

    gib = 1024**3
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    (tmp_path / "verdicts.json").write_text(
        json.dumps(
            {
                "gtx850m": {
                    "accepted": True,
                    "device": "NVIDIA GeForce GTX 850M (DirectML)",
                    "device_id": "directml:1",
                    "gpu_ms": 900.0,
                    "cpu_ms": 300.0,
                }
            }
        ),
        encoding="utf-8",
    )
    devices = [
        {
            "id": "directml:0",
            "type": "directml",
            "name": "Intel(R) HD Graphics 4600 (DirectML)",
            "total_memory": 8 * gib,
            "is_integrated": True,
        },
        {
            "id": "directml:1",
            "type": "directml",
            "name": "NVIDIA GeForce GTX 850M (DirectML)",
            "total_memory": 4 * gib,
            "is_integrated": False,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 16 * gib,
            "is_integrated": False,
        },
    ]
    choice = hardware._device_choice(devices)
    assert choice["device_id"] == "cpu"
    assert choice["code"] == "cpu_faster"
    assert choice["slower_name"] == "NVIDIA GeForce GTX 850M"

    # Once the iGPU was timed and is faster than the CPU, Automatic uses it.
    verdicts = json.loads((tmp_path / "verdicts.json").read_text(encoding="utf-8"))
    verdicts["hd4600"] = {
        "accepted": True,
        "device": "Intel(R) HD Graphics 4600 (DirectML)",
        "device_id": "directml:0",
        "gpu_ms": 100.0,
        "cpu_ms": 300.0,
    }
    (tmp_path / "verdicts.json").write_text(json.dumps(verdicts), encoding="utf-8")
    assert hardware._device_choice(devices) == {"device_id": "directml:0", "code": "picked"}


def test_directml_adapters_carry_an_identity_that_survives_a_reorder(monkeypatch, tmp_path):
    """Issue 268: `directml:N` is the DXGI enumeration order, which Windows changes. The
    report names each adapter by what DXGI_ADAPTER_DESC1 says about it, never the LUID."""
    from localsr.core import onnx_runtime, windows_adapters

    _setup_fake_win_arm64(monkeypatch, tmp_path, machine="AMD64", platform="win32")
    monkeypatch.delenv("LOCALSR_SKIP_DIRECTML_PROBE", raising=False)
    monkeypatch.setattr(onnx_runtime, "directml_available", lambda: True)

    intel = {
        "name": "Intel(R) HD Graphics 4600",
        "dedicated_memory": 128 * 1024**2,
        "shared_memory": 4 * 1024**3,
        "uma": True,
        "vendor_id": 0x8086,
        "device_id": 0x0416,
        "subsystem_id": 0x05F31028,
        "revision": 6,
        "luid": "0000000000001111",
    }
    nvidia = {
        "name": "NVIDIA GeForce GTX 850M",
        "dedicated_memory": 4 * 1024**3,
        "shared_memory": 4 * 1024**3,
        "uma": False,
        "vendor_id": 0x10DE,
        "device_id": 0x1391,
        "subsystem_id": 0x05F31028,
        "revision": 162,
        "luid": "0000000000002222",
    }

    def report_for(order):
        adapters = [{**adapter, "index": index} for index, adapter in enumerate(order)]
        monkeypatch.setattr(windows_adapters, "directml_adapters", lambda **_: adapters)
        devices = hardware.get_capability_report()["devices"]
        return {d["identity"]: d["id"] for d in devices if d["type"] == "directml"}

    before = report_for([intel, nvidia])
    # A new boot: another LUID and the other enumeration order.
    after = report_for(
        [{**nvidia, "luid": "0000000000009999"}, {**intel, "luid": "0000000000008888"}]
    )
    assert set(before) == set(after)
    assert before["8086:0416:05f31028:06|Intel(R) HD Graphics 4600"] == "directml:0"
    assert after["8086:0416:05f31028:06|Intel(R) HD Graphics 4600"] == "directml:1"
    assert after["10de:1391:05f31028:a2|NVIDIA GeForce GTX 850M"] == "directml:0"
    assert not any("luid" in identity.lower() or "9999" in identity for identity in after)


def test_identical_adapters_get_distinct_identities():
    from localsr.core.windows_adapters import adapter_identities

    card = {"name": "AMD Radeon RX 6600", "vendor_id": 0x1002, "device_id": 0x73FF}
    identities = adapter_identities(
        [card, {"name": "Other", "vendor_id": 1}, dict(card), {"name": "x"}]
    )
    assert identities[0] == "1002:73ff:00000000:00|AMD Radeon RX 6600"
    assert identities[2] == identities[0] + "#2"
    assert len({i for i in identities if i}) == 3
    assert identities[3] is None


# ---------------------------------------------------------------- what macOS can free (lane 447)

# Readings on the 16 GB M1 Pro with Firefox, Thunderbird, Chrome and two Claude front ends open
# (23 Dec 2026): vm_stat free + inactive + speculative + purgeable 4.74 GiB (psutil "available"
# 4.65), anonymous app memory 4.43 GiB, swap 3.78 GiB, pressure level 1 (normal), 52 GiB of disk.
M1PRO_BROWSER_OPEN = dict(
    reclaimable=int(4.74 * 1024**3),
    app_bytes=int(4.43 * 1024**3),
    swap_used=int(3.78 * 1024**3),
    pressure_level=1,
    disk_free=52 * 1024**3,
)


def test_macos_counts_what_the_compressor_can_free_up_to_the_swap_ceiling():
    gib = 1024**3
    got = hardware.macos_obtainable(**M1PRO_BROWSER_OPEN)
    # Compression frees about half of what it squeezes (this Mac: 2.17 pages stored per page).
    assert got == M1PRO_BROWSER_OPEN["reclaimable"] + M1PRO_BROWSER_OPEN["app_bytes"] // 2
    # Swap close to the ceiling: only what is left below it counts.
    near = dict(M1PRO_BROWSER_OPEN, swap_used=int(5.5 * gib))
    assert hardware.macos_obtainable(**near) == (
        M1PRO_BROWSER_OPEN["reclaimable"] + hardware.MACOS_SWAP_CEILING - int(5.5 * gib)
    )
    over = dict(M1PRO_BROWSER_OPEN, swap_used=7 * gib)
    assert hardware.macos_obtainable(**over) == M1PRO_BROWSER_OPEN["reclaimable"]


def test_macos_counts_no_compression_under_pressure_or_on_a_full_disk():
    gib = 1024**3
    for level in (2, 4):  # kern.memorystatus_vm_pressure_level: warn, critical
        warn = dict(M1PRO_BROWSER_OPEN, pressure_level=level)
        assert hardware.macos_obtainable(**warn) == M1PRO_BROWSER_OPEN["reclaimable"]
    # Swap lives on the startup disk: it can only grow into free disk above the reserve.
    disk = dict(M1PRO_BROWSER_OPEN, disk_free=hardware.MACOS_DISK_RESERVE + gib)
    assert hardware.macos_obtainable(**disk) == M1PRO_BROWSER_OPEN["reclaimable"] + gib
    full = dict(M1PRO_BROWSER_OPEN, disk_free=hardware.MACOS_DISK_RESERVE // 2)
    assert hardware.macos_obtainable(**full) == M1PRO_BROWSER_OPEN["reclaimable"]


def test_macos_swap_ceiling_scales_across_8_16_32_and_64_gb_macs():
    gib = 1024**3
    expected = {
        8: 3 * gib,
        16: 6 * gib,
        32: 12 * gib,
        64: 24 * gib,
    }
    for ram_gb, ceiling in expected.items():
        total_ram = ram_gb * gib
        assert hardware.macos_swap_ceiling(total_ram) == ceiling
        # 16 GB Mac safety stays at or below 6 GiB for mac-mem-guard.
        if ram_gb <= 16:
            assert ceiling <= 6 * gib
        # With 5 GiB swapped and plenty of app memory + disk, 8/16/32/64 GB Macs get their
        # respective remaining swap headroom (0, 1, 7, and 16 GiB capped by app_bytes // 2).
        reclaimable = 4 * gib
        app_bytes = 32 * gib
        got = hardware.macos_obtainable(
            reclaimable=reclaimable,
            app_bytes=app_bytes,
            swap_used=5 * gib,
            pressure_level=1,
            disk_free=100 * gib,
            total_ram=total_ram,
        )
        room = max(0, min(app_bytes // 2, ceiling - 5 * gib))
        assert got == reclaimable + room


def test_directml_speed_verdicts_and_crashes_follow_persistent_identity_across_dxgi_swap(
    monkeypatch, tmp_path
):
    """G12(a): after a Windows DXGI adapter reorder (directml:0 <-> directml:1), speed verdicts
    and crash records follow the physical adapter identity instead of positional directml:N."""
    import json

    from localsr.core import gpu_guard, inference, windows_adapters
    from localsr.core.onnx_runtime import OnnxImageDescriptor

    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    monkeypatch.setattr(gpu_guard, "_CRASHED_RECORDS", {})
    monkeypatch.setattr("localsr.core.onnx_runtime.directml_available", lambda: True)

    gib = 1024**3
    intel_raw = {
        "name": "Intel(R) HD Graphics 4600",
        "dedicated_memory": 128 * 1024**2,
        "shared_memory": 4 * gib,
        "uma": True,
        "vendor_id": 0x8086,
        "device_id": 0x0416,
        "subsystem_id": 0x05F31028,
        "revision": 6,
        "driver_version": "20.19.15.4531",
    }
    nvidia_raw = {
        "name": "NVIDIA GeForce GTX 850M",
        "dedicated_memory": 4 * gib,
        "shared_memory": 4 * gib,
        "uma": False,
        "vendor_id": 0x10DE,
        "device_id": 0x1391,
        "subsystem_id": 0x05F31028,
        "revision": 162,
        "driver_version": "31.0.15.4601",
    }
    intel_ident, nvidia_ident = windows_adapters.adapter_identities([intel_raw, nvidia_raw])
    assert intel_ident and nvidia_ident

    def make_devices(order):
        adapters = [{**entry, "index": idx} for idx, entry in enumerate(order)]
        monkeypatch.setattr(windows_adapters, "directml_adapters", lambda **_: adapters)
        idents = windows_adapters.adapter_identities(adapters)
        devs = [
            {
                "id": f"directml:{a['index']}",
                "type": "directml",
                "name": f"{a['name']} (DirectML)",
                "total_memory": 2 * gib if a["uma"] else 4 * gib,
                "is_integrated": bool(a["uma"]),
                "identity": ident,
            }
            for a, ident in zip(adapters, idents, strict=True)
        ]
        devs.append({"id": "cpu", "type": "cpu", "name": "CPU", "total_memory": 16 * gib})
        return devs

    # Boot 1: Intel iGPU is directml:0 (slower than CPU), NVIDIA dGPU is directml:1 (faster).
    boot1_devices = make_devices([intel_raw, nvidia_raw])
    route_intel_b1 = inference._onnx_route("directml:0")
    route_nvidia_b1 = inference._onnx_route("directml:1")
    assert route_intel_b1.adapter_identity == intel_ident
    assert route_nvidia_b1.adapter_identity == nvidia_ident

    verdicts = {
        "intel_slow": {
            "accepted": True,
            "device": route_intel_b1.label,
            "device_id": "directml:0",
            "device_identity": route_intel_b1.adapter_identity,
            "gpu_ms": 420.0,
            "cpu_ms": 180.0,
            "slower_than_cpu": True,
        },
        "nvidia_fast": {
            "accepted": True,
            "device": route_nvidia_b1.label,
            "device_id": "directml:1",
            "device_identity": route_nvidia_b1.adapter_identity,
            "gpu_ms": 45.0,
            "cpu_ms": 180.0,
            "slower_than_cpu": False,
        },
        # Legacy positional pre-0.8.1 verdict without device_identity must not poison GTX 850M
        # once GTX 850M moves to directml:0.
        "legacy_positional_slow": {
            "accepted": True,
            "device": "Old Card (DirectML)",
            "device_id": "directml:0",
            "gpu_ms": 999.0,
            "cpu_ms": 100.0,
            "slower_than_cpu": True,
        },
    }
    (tmp_path / "verdicts.json").write_text(json.dumps(verdicts), encoding="utf-8")
    assert hardware._device_choice(boot1_devices)["device_id"] == "directml:1"

    # Boot 2: Windows swaps DXGI order -> NVIDIA is now directml:0, Intel is now directml:1.
    boot2_devices = make_devices([nvidia_raw, intel_raw])
    assert hardware._device_slower_than_cpu(boot2_devices[0], verdicts) is False
    assert hardware._device_slower_than_cpu(boot2_devices[1], verdicts) is True
    assert hardware._device_choice(boot2_devices) == {"device_id": "directml:0", "code": "picked"}

    # Record a crash on NVIDIA while it is directml:0 (both family-scoped and preflight), then
    # swap DXGI order back so NVIDIA is directml:1 and Intel is directml:0.
    notes = gpu_guard.CrashNotes(tmp_path)
    route_nvidia_b2 = inference._onnx_route("directml:0")
    notes.record_device_crash(
        "directml:0",
        "hang",
        family="SPAN",
        device_identity=route_nvidia_b2.adapter_identity,
        device_name=route_nvidia_b2.label,
        driver=route_nvidia_b2.identity,
    )
    # Also plant a legacy positional directml:0 crash without device_identity; prune_stale drops it.
    notes.mark(
        "device-crash|directml:0||DmlExecutionProvider|*|0.8.1-beta",
        "engine",
        device_id="directml:0",
    )
    gpu_guard._CRASHED.clear()
    gpu_guard._CRASHED_RECORDS.clear()

    boot3_devices = make_devices([intel_raw, nvidia_raw])
    # NVIDIA is now directml:1: SPAN skips directml:1 (NVIDIA) -> falls back to CPU (since Intel
    # is slower than CPU), while ESRGAN still picks directml:1 (NVIDIA)!
    span_choice = hardware.select_automatic_device(boot3_devices, family="SPAN")
    assert span_choice["device_id"] == "cpu"
    assert span_choice["skipped_device_id"] == "directml:1"
    assert "GTX 850M" in span_choice["skipped_name"]
    esrgan_choice = hardware.select_automatic_device(boot3_devices, family="ESRGAN")
    assert esrgan_choice["device_id"] == "directml:1"

    # Clearing the crash via NVIDIA's new positional id (directml:1) resolves its identity and clears it.
    assert (
        notes.clear_device(
            "directml:1",
            family="SPAN",
            device_identity=hardware.device_persistent_identity("directml:1", boot3_devices),
        )
        == 1
    )
    assert (
        hardware.select_automatic_device(boot3_devices, family="SPAN")["device_id"] == "directml:1"
    )

    # Preflight crash recorded via OnnxImageDescriptor on Intel at directml:0 follows Intel to directml:1.
    import spandrel
    import torch

    net = torch.nn.Conv2d(3, 3, 3, padding=1)
    desc = spandrel.ImageModelDescriptor(
        net,
        state_dict=net.state_dict(),
        architecture=SimpleNamespace(name="ESRGAN"),
        purpose="Restoration",
        tags=[],
        supports_half=False,
        supports_bfloat16=False,
        scale=1,
        input_channels=3,
        output_channels=3,
        size_requirements=spandrel.SizeRequirements(minimum=8, multiple_of=8),
    )
    wrapped_b3 = OnnxImageDescriptor(desc, route=inference._onnx_route("directml:0"))
    assert wrapped_b3.model.crashes.mark(
        wrapped_b3.model._crash_key(),
        "preflight",
        device_id="directml:0",
        device_identity=intel_ident,
        driver=inference._onnx_route("directml:0").identity,
    )
    gpu_guard._CRASHED.clear()
    gpu_guard._CRASHED_RECORDS.clear()
    boot4_devices = make_devices([nvidia_raw, intel_raw])
    assert hardware._device_choice(boot4_devices)["device_id"] == "directml:0"
    wrapped_intel_b4 = OnnxImageDescriptor(desc, route=inference._onnx_route("directml:1"))
    wrapped_nvidia_b4 = OnnxImageDescriptor(desc, route=inference._onnx_route("directml:0"))
    assert (
        wrapped_intel_b4.model.crashes.crashed(wrapped_intel_b4.model._crash_key()) == "preflight"
    )
    assert wrapped_nvidia_b4.model.crashes.crashed(wrapped_nvidia_b4.model._crash_key()) is None
    assert notes.active_crash("directml:1", device_identity=intel_ident) is not None
    assert notes.active_crash("directml:0", device_identity=nvidia_ident) is None


def test_macos_obtainable_memory_is_none_off_macos(monkeypatch):
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    assert hardware.macos_obtainable_memory() is None


@macos_only
def test_macos_obtainable_memory_reads_the_kernel_without_programs(monkeypatch):
    import subprocess

    def refuse(*_args, **_kwargs):
        raise AssertionError("a memory reading started a program")

    monkeypatch.setattr(subprocess, "check_output", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    total, reclaimable = hardware._system_memory()
    got = hardware.macos_obtainable_memory()
    gib = 1024**3
    assert got is not None and reclaimable - gib / 4 <= got <= total
    assert got <= reclaimable + hardware.MACOS_SWAP_CEILING + gib / 4


@pytest.mark.parametrize(
    "query",
    [
        "is_available",
        "device_count",
        "get_device_properties",
        "device",
        "mem_get_info",
        "name",
        "empty",
    ],
)
def test_windows_rocm_query_failure_preserves_directml(monkeypatch, tmp_path, query):
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    monkeypatch.setattr(hardware.torch.version, "hip", "7.17")
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(
        hardware.torch, "xpu", SimpleNamespace(is_available=lambda: False), raising=False
    )
    monkeypatch.setattr(hardware, "cpu_brand", lambda: "CPU")
    monkeypatch.setattr(hardware, "_detect_qnn", lambda *_: None)
    monkeypatch.setattr(hardware, "_detect_openvino", lambda *_: None)
    monkeypatch.setattr(hardware, "_npu_hint", lambda: None)
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * 1024**3, 8 * 1024**3))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda *_: {})
    monkeypatch.setattr("localsr.core.media_bridge.media_capabilities", lambda: {})
    name = "AMD Radeon RX 7900 XTX"
    monkeypatch.setattr(
        "localsr.core.windows_adapters.directml_adapters",
        lambda **kwargs: [{"vendor_id": 0x1002, "name": name}],
    )
    props = SimpleNamespace(name=name, gcnArchName="gfx1100", major=11, minor=0)
    cuda = SimpleNamespace(
        is_available=lambda: True,
        device_count=lambda: 1,
        get_device_properties=lambda _: props,
        device=lambda _: nullcontext(),
        mem_get_info=lambda _: (8 * 1024**3, 16 * 1024**3),
    )
    monkeypatch.setattr(hardware.torch, "cuda", cuda)

    def fail(*args):
        raise RuntimeError("hipErrorUnknown")

    if query == "empty":
        cuda.device_count = lambda: 0
    elif query == "name":
        monkeypatch.setattr(hardware, "_resolve_rocm_device_name", fail)
    else:
        monkeypatch.setattr(cuda, query, fail)

    def detect(devices, *_):
        devices.append(
            {
                "id": "directml:0",
                "type": "directml",
                "name": f"{name} (DirectML)",
                "total_memory": 16 * 1024**3,
            }
        )

    monkeypatch.setattr(hardware, "_detect_directml", detect)
    report = hardware.get_capability_report()
    from localsr.protocol.messages import CapabilitiesInfo

    info = CapabilitiesInfo(**report)
    assert info.gpu_fallback == report["gpu_fallback"]
    assert [d["id"] for d in report["devices"]] == ["directml:0", "cpu"]
    assert report["device_choice"]["device_id"] == "directml:0"
    notice = report["gpu_fallback"]
    assert (notice["route"], notice["reason"], notice["detail"]) == (
        "rocm",
        "init_failed",
        "torch.cuda found no HIP device" if query == "empty" else "hipErrorUnknown",
    )


@pytest.mark.parametrize(
    "name",
    ["Intel Graphics (Intel XPU, integrated)", "Intel Arc A770 Graphics (Intel XPU, discrete)"],
)
def test_xpu_display_label_retains_route(name):
    raw = name.replace("Intel", "Intel(R)", 1)
    assert hardware.clean_device_name(raw) == name.split(" (Intel XPU")[0]
    assert hardware._device_display_label(raw) == name


def test_cuda_memory_info_and_snapshot_for_integrated_apu(monkeypatch):
    monkeypatch.setattr(hardware.torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(
        hardware.torch.cuda,
        "mem_get_info",
        lambda device=0: (256 * 1024**2, 512 * 1024**2),
    )
    monkeypatch.setattr(
        hardware.torch.cuda,
        "get_device_properties",
        lambda device=0: SimpleNamespace(is_integrated=True),
    )
    monkeypatch.setattr(hardware, "_system_memory", lambda: (32 * 1024**3, 18 * 1024**3))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda *_: {})

    assert hardware.cuda_memory_info(0) == (9 * 1024**3, 32 * 1024**3)
    snapshot = hardware.get_memory_snapshot("cuda:0")
    assert snapshot["device_total_memory"] == 32 * 1024**3
    assert snapshot["device_free_memory"] == 9 * 1024**3

    # Non-integrated or failing get_device_properties falls back cleanly to raw mem_get_info.
    monkeypatch.setattr(
        hardware.torch.cuda,
        "get_device_properties",
        lambda device=0: (_ for _ in ()).throw(RuntimeError("no props")),
    )
    assert hardware.cuda_memory_info(0) == (256 * 1024**2, 512 * 1024**2)
