"""Mocked ONNX Runtime QNN tests covering HTP options, EP context caching, PSNR gating, and C24 data."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import spandrel
import torch

from localsr.core import gpu_guard, onnx_runtime
from localsr.core.onnx_runtime import GpuRouteRejected, OnnxImageDescriptor, OnnxRoute


def _tiny_descriptor(architecture: str = "SPAN"):
    class _Net(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.conv = torch.nn.Conv2d(3, 3, 1)
            with torch.no_grad():
                self.conv.weight.zero_()
                for channel in range(3):
                    self.conv.weight[channel, channel, 0, 0] = 1.0
                self.conv.bias.zero_()

        def forward(self, image):
            return self.conv(image)

    model = _Net()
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


def _install_fake_ort(monkeypatch, *, session_calls=None, delta=0.0, fail_ctx=False):
    class _SessionOptions:
        def __init__(self):
            self.entries: dict[str, str] = {}
            self.ep_devices: list[tuple[list, dict]] = []
            self.execution_mode = None
            self.enable_mem_pattern = True
            self.intra_op_num_threads = 0
            self.graph_optimization_level = None
            self.enable_profiling = False
            self.profile_file_prefix = ""

        def add_session_config_entry(self, key: str, value: str) -> None:
            self.entries[key] = value

        def add_provider_for_devices(self, devices, options: dict) -> None:
            self.ep_devices.append((list(devices), dict(options)))

    class _RunOptions:
        def __init__(self):
            self.terminate = False

    class _FakeSession:
        def __init__(self, graph, sess_options=None, providers=None):
            entries = dict(getattr(sess_options, "entries", {}))
            ep_devices = list(getattr(sess_options, "ep_devices", []))
            if fail_ctx and graph == b"corrupt-ctx":
                raise RuntimeError("Invalid QNN context binary")
            if entries.get("ep.context_enable") == "1":
                ctx_file = Path(entries["ep.context_file_path"])
                ctx_file.parent.mkdir(parents=True, exist_ok=True)
                ctx_file.write_bytes(b"qnn-compiled-context")
            if session_calls is not None:
                session_calls.append(
                    {
                        "graph": graph,
                        "entries": entries,
                        "ep_devices": ep_devices,
                        "providers": providers,
                        "profile_prefix": getattr(sess_options, "profile_file_prefix", ""),
                    }
                )
            self._profile_prefix = getattr(sess_options, "profile_file_prefix", "")

        def disable_fallback(self) -> None:
            pass

        def get_providers(self) -> list[str]:
            return ["QNNExecutionProvider"]

        def get_provider_graph_assignment_info(self) -> list:
            return []

        def end_profiling(self) -> str:
            path = Path(f"{self._profile_prefix}_trace.json")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps([{"args": {"provider": "QNNExecutionProvider"}}]),
                encoding="utf-8",
            )
            return str(path)

        def run(self, _outputs, inputs, _run_options=None):
            arr = np.asarray(inputs["image"], dtype=np.float32)
            return [arr + delta]

    fake_ort = SimpleNamespace(
        __version__="1.31.1",
        SessionOptions=_SessionOptions,
        RunOptions=_RunOptions,
        ExecutionMode=SimpleNamespace(ORT_SEQUENTIAL=0),
        GraphOptimizationLevel=SimpleNamespace(ORT_DISABLE_ALL=0, ORT_ENABLE_BASIC=1),
        InferenceSession=_FakeSession,
        disable_telemetry_events=lambda: None,
        get_available_providers=lambda: ["QNNExecutionProvider", "CPUExecutionProvider"],
        get_ep_devices=lambda: [],
    )
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    return fake_ort


def test_qnn_probe_graph_is_valid_static_onnx():
    ort = pytest.importorskip("onnxruntime")
    from localsr.core.qnn_devices import _PROBE_GRAPH

    session = ort.InferenceSession(_PROBE_GRAPH, providers=["CPUExecutionProvider"])
    assert [inp.shape for inp in session.get_inputs()] == [[1, 3, 8, 8]]
    sample = np.array([-0.5, 0.75] * (3 * 8 * 4), dtype=np.float32).reshape(1, 3, 8, 8)
    out = session.run(["restored"], {"image": sample})[0]
    assert out.shape == (1, 3, 8, 8)
    assert float(out.min()) == 0.0 and float(out.max()) == 0.75


def test_qnn_provider_options_and_static_tile_shape(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    route = OnnxRoute(
        "QNNExecutionProvider",
        device_index=0,
        ep_device=object(),
        identity="qnn:2.9.0",
        label="Snapdragon X Elite NPU (QNN)",
        device="qnn:0",
        kind="NPU",
        backend_path="C:/qnn/QnnHtp.dll",
    )
    options = onnx_runtime._provider_options(route, {})
    assert options == {
        "backend_path": "C:/qnn/QnnHtp.dll",
        "htp_performance_mode": "burst",
        "enable_htp_fp16_precision": "1",
    }
    assert [cfg[0] for cfg in onnx_runtime._route_configs(route)] == ["npu-fp16"]

    converted = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)
    assert converted.fixed_input_shape is None
    converted.prepare_tiles(256, 16)
    assert converted.fixed_input_shape == (288, 288)


def test_qnn_ep_context_cache_generates_reuses_and_recovers(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    session_calls: list[dict] = []
    _install_fake_ort(monkeypatch, session_calls=session_calls)
    fake_ep = object()
    route = OnnxRoute(
        "QNNExecutionProvider",
        ep_device=fake_ep,
        identity="qnn:2.9.0",
        label="Snapdragon X Elite NPU (QNN)",
        device="qnn:0",
        kind="NPU",
        backend_path="QnnHtp.dll",
    )

    # 1. compile_into_cache compiles once with ep.context_enable=1 into npu-cache.
    onnx_runtime.compile_into_cache(route, b"raw-onnx-graph", architecture="SPAN")
    assert len(session_calls) == 1
    first = session_calls[0]
    assert first["graph"] == b"raw-onnx-graph"
    assert first["entries"]["ep.context_enable"] == "1"
    assert first["entries"]["ep.context_embed_mode"] == "1"
    ctx_path = Path(first["entries"]["ep.context_file_path"])
    assert ctx_path.parent == tmp_path / "npu-cache"
    assert ctx_path.read_bytes() == b"qnn-compiled-context"
    assert first["ep_devices"] == [
        (
            [fake_ep],
            {
                "backend_path": "QnnHtp.dll",
                "htp_performance_mode": "burst",
                "enable_htp_fp16_precision": "1",
            },
        )
    ]

    # 2. Opening a session for the same graph reuses the cached context without ep.context_enable.
    converted = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)
    session, trace = converted.model._create(b"raw-onnx-graph", ("npu-fp16", {}, "all"))
    trace.cleanup()
    del session
    assert len(session_calls) == 2
    second = session_calls[1]
    assert second["graph"] == b"qnn-compiled-context"
    assert "ep.context_enable" not in second["entries"]

    # 3. Corrupt cached context is removed and recompiled transparently from raw graph.
    ctx_path.write_bytes(b"corrupt-ctx")
    _install_fake_ort(monkeypatch, session_calls=session_calls, fail_ctx=True)
    session, trace = converted.model._create(b"raw-onnx-graph", ("npu-fp16", {}, "all"))
    trace.cleanup()
    del session
    assert len(session_calls) == 3
    assert session_calls[2]["entries"]["ep.context_enable"] == "1"
    assert ctx_path.read_bytes() == b"qnn-compiled-context"


def test_qnn_compile_in_child_emits_preparation_status_and_caches(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.delenv(gpu_guard.CHILD_ENV, raising=False)
    monkeypatch.setattr(gpu_guard, "COMPILE_TIMEOUTS", set())
    monkeypatch.setattr(onnx_runtime, "_PROGRAMS", {})
    _install_fake_ort(monkeypatch)

    route = OnnxRoute(
        "QNNExecutionProvider",
        ep_device=object(),
        identity="qnn:2.9.0",
        label="Snapdragon X Elite NPU (QNN)",
        device="qnn:0",
        kind="NPU",
        backend_path="QnnHtp.dll",
    )
    compile_calls = []

    def fake_compile(device, graph, architecture, stop):
        compile_calls.append((device, architecture))
        ctx_path = onnx_runtime._qnn_context_path(
            route,
            onnx_runtime.hashlib.sha256(graph).hexdigest()[:24],
            "npu-fp16",
        )
        ctx_path.parent.mkdir(parents=True, exist_ok=True)
        ctx_path.write_bytes(b"qnn-compiled-context")
        return "done"

    monkeypatch.setattr(gpu_guard, "compile_npu", fake_compile)
    monkeypatch.setattr(onnx_runtime._OnnxImage, "_preflight", lambda self: None)
    monkeypatch.setattr(onnx_runtime._OnnxImage, "_export", lambda self, image: b"fake-graph")

    converted = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)
    statuses: list[str] = []
    converted.set_status_callback(statuses.append)
    out = converted(torch.rand(1, 3, 8, 8))
    assert out.shape == (1, 3, 8, 8)
    assert compile_calls == [("qnn:0", "SPAN")]
    assert any(
        msg.startswith("Compiling the model for Snapdragon X Elite NPU (QNN).") for msg in statuses
    )

    # Second run reuses the cached context binary and does not spawn compile_npu again.
    again = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)
    again(torch.rand(1, 3, 8, 8))
    assert len(compile_calls) == 1


def test_qnn_psnr_validation_accepts_fp16_and_rejects_bad_output(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.delenv(gpu_guard.CHILD_ENV, raising=False)
    monkeypatch.setattr(onnx_runtime._OnnxImage, "_preflight", lambda self: None)
    monkeypatch.setattr(onnx_runtime._OnnxImage, "_compile_in_child", lambda self, state: None)
    monkeypatch.setattr(onnx_runtime._OnnxImage, "_export", lambda self, image: b"graph-psnr")

    route = OnnxRoute(
        "QNNExecutionProvider",
        identity="qnn:2.9.0",
        label="Snapdragon X Elite NPU (QNN)",
        device="qnn:0",
        kind="NPU",
    )

    # 1. ~47 dB error passes NPU_MINIMUM_PSNR (45 dB) and records device_id in verdicts.json.
    _install_fake_ort(monkeypatch, delta=0.0045)
    ok_desc = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)
    image = torch.linspace(0.1, 0.9, 3 * 8 * 8).reshape(1, 3, 8, 8)
    ok_out = ok_desc(image)
    assert ok_out.shape == (1, 3, 8, 8)
    assert ok_desc.execution_verified
    verdicts = json.loads((tmp_path / "verdicts.json").read_text(encoding="utf-8"))
    (entry,) = verdicts.values()
    assert entry["accepted"] is True
    assert entry["device_id"] == "qnn:0"

    # 2. Large drift fails PSNR gate -> GpuRouteRejected and cached rejection.
    (tmp_path / "verdicts.json").unlink()
    _install_fake_ort(monkeypatch, delta=0.25)
    bad_desc = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)
    with pytest.raises(GpuRouteRejected, match="gives different results on .* Select the CPU"):
        bad_desc(image)
    verdicts = json.loads((tmp_path / "verdicts.json").read_text(encoding="utf-8"))
    (bad_entry,) = verdicts.values()
    assert bad_entry["accepted"] is False

    # Re-trying immediately rejects from stored verdicts without creating a session.
    calls: list[dict] = []
    _install_fake_ort(monkeypatch, session_calls=calls, delta=0.0)
    again = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)
    with pytest.raises(GpuRouteRejected):
        again(image)
    assert calls == []


def test_qnn_unstable_cpu_reference_falls_back_to_cpu_tiles(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path))
    monkeypatch.setattr(onnx_runtime._OnnxImage, "_preflight", lambda self: None)
    monkeypatch.setattr(onnx_runtime._OnnxImage, "_compile_in_child", lambda self, state: None)
    monkeypatch.setattr(onnx_runtime._OnnxImage, "_export", lambda self, image: b"graph-unstable")
    _install_fake_ort(monkeypatch, delta=0.0)

    route = OnnxRoute(
        "QNNExecutionProvider",
        identity="qnn:2.9.0",
        label="Snapdragon X Elite NPU (QNN)",
        device="qnn:0",
        kind="NPU",
    )
    desc = OnnxImageDescriptor(_tiny_descriptor("SPAN"), route=route)
    monkeypatch.setattr(desc.model, "_pattern_check", lambda state, shape: None)
    out = desc(torch.rand(1, 3, 8, 8))
    assert out.shape == (1, 3, 8, 8)
    assert desc.model.cpu_tiles == 1
    assert not desc.execution_verified


def test_benchmark_v3_verifies_qnn_and_falls_back_to_cpu_on_validation_failure(
    monkeypatch, tmp_path
):
    from localsr.core import benchmark_v3
    from localsr.core.model_catalog import MODEL_CATALOG, ModelPurpose
    from localsr.core.presets import PresetMode, select_model_for_preset

    quick = select_model_for_preset(
        MODEL_CATALOG, PresetMode.QUICK_UPSCALE, purpose=ModelPurpose.PHOTO
    )
    model_file = tmp_path / quick.filename
    model_file.write_bytes(b"stub")

    class _FakeStore:
        def is_installed(self, model):
            return model.model_id == quick.model_id

        def path_for(self, model):
            return model_file

    class _FakeAdapter:
        def inspect(self, _path):
            return SimpleNamespace(
                architecture="SPAN",
                scale=1,
                in_channels=3,
                out_channels=3,
                half_supported=False,
                size_requirements_min=8,
                size_requirements_mult=8,
                size_requirements_square=False,
            )

    class _FakeEngine:
        def __init__(self):
            self.active_model = None
            self.neural_engine_enabled = True
            self.device = "cpu"

        def load_model(self, _path, device_str, _precision, _info):
            self.device = device_str
            if device_str == "qnn:0":
                self.active_model = SimpleNamespace(
                    execution_provider="QNNExecutionProvider",
                    execution_verified=True,
                    cpu_tiles=0,
                    reset_execution_evidence=lambda: None,
                )
            else:
                self.active_model = SimpleNamespace()
            return torch.device("cpu"), torch.float32

        def process_frame(self, img_tensor, model_info, **_kwargs):
            if self.device == "qnn:0":
                raise GpuRouteRejected("SPAN gives different results on Snapdragon X Elite NPU")
            return (img_tensor.clamp(0, 1) * 255.0).byte().numpy()

    ticks = iter(range(1, 1000))
    monkeypatch.setattr(benchmark_v3, "V3_SCENES", (benchmark_v3.V3_SCENES[0],))
    monkeypatch.setattr(benchmark_v3, "MEASURE_MIN_ITERATIONS", 2)
    monkeypatch.setattr(benchmark_v3, "MEASURE_MIN_SLOW_ITERATIONS", 2)
    monkeypatch.setattr(benchmark_v3, "MEASURE_TARGET_SECONDS", 0.01)
    monkeypatch.setattr(benchmark_v3, "MEASURE_MAX_SECONDS", 0.01)
    monkeypatch.setattr(benchmark_v3, "THREAD_PROBE_SECONDS", 0.01)
    monkeypatch.setattr(benchmark_v3, "THREAD_PROBE_MIN_ITERATIONS", 2)
    monkeypatch.setattr(benchmark_v3, "_cool_down", lambda *_a, **_kw: None)
    monkeypatch.setattr(benchmark_v3, "_run_v3_builtin_cleanup", lambda **_kw: None)

    result = benchmark_v3.run_benchmark_v3(
        engine=_FakeEngine(),
        model_adapter=_FakeAdapter(),
        cancel_event=threading.Event(),
        store=_FakeStore(),
        capabilities={
            "devices": [
                {"id": "qnn:0", "type": "npu", "name": "Snapdragon X Elite NPU (QNN)"},
                {"id": "cpu", "type": "cpu", "name": "CPU"},
            ]
        },
        clock=lambda: float(next(ticks)),
    )

    assert result.recommended_device == "cpu"
    qnn_res = next(d for d in result.device_results if d["device"] == "qnn:0")
    assert qnn_res["matched_cpu"] is False
    assert qnn_res["status"] == "mismatch"

    # Also verify _verify_backend_execution recognizes QNNExecutionProvider for qnn:0.
    qnn_entry = {"id": "qnn:0", "type": "npu", "name": "Snapdragon X Elite NPU (QNN)"}
    ok_engine = SimpleNamespace(
        active_model=SimpleNamespace(
            execution_provider="QNNExecutionProvider", execution_verified=True, cpu_tiles=0
        )
    )
    assert benchmark_v3._verify_backend_execution(ok_engine, qnn_entry) == (True, None)
    unverified_engine = SimpleNamespace(
        active_model=SimpleNamespace(
            execution_provider="QNNExecutionProvider", execution_verified=False, cpu_tiles=1
        )
    )
    assert benchmark_v3._verify_backend_execution(unverified_engine, qnn_entry) == (
        False,
        "did not verify GPU/NPU execution",
    )


def test_capabilities_info_serializes_c24_fields():
    from localsr.protocol.messages import CapabilitiesInfo

    plain = json.loads(
        CapabilitiesInfo(
            system_ram_total=16,
            system_ram_available=8,
            devices=[{"id": "cpu", "type": "cpu", "name": "CPU"}],
        ).to_json()
    )
    assert "npu_architectures" not in plain["data"]
    assert "device_choice" not in plain["data"]

    with_c24 = json.loads(
        CapabilitiesInfo(
            system_ram_total=16,
            system_ram_available=8,
            devices=[
                {"id": "qnn:0", "type": "npu", "name": "Snapdragon X Elite NPU (QNN)"},
                {"id": "cpu", "type": "cpu", "name": "CPU"},
            ],
            npu_architectures=["SPAN", "ESRGAN", "FBCNN", "NAFNet"],
            device_choice={"device_id": "qnn:0", "code": "picked"},
        ).to_json()
    )
    assert with_c24["data"]["npu_architectures"] == ["SPAN", "ESRGAN", "FBCNN", "NAFNet"]
    assert with_c24["data"]["device_choice"] == {"device_id": "qnn:0", "code": "picked"}


def test_backend_validation_probe_qnn_checks_provider_without_claiming_hardware(monkeypatch):
    from localsr.core import backend_validation, qnn_devices

    qnn_devices.clear_cache()
    monkeypatch.setitem(sys.modules, "onnx", SimpleNamespace(__version__="1.23.2"))
    monkeypatch.delitem(sys.modules, "onnxruntime_qnn", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(
            __version__="1.31.1",
            __file__="/tmp/ort/__init__.py",
            disable_telemetry_events=lambda: None,
            get_available_providers=lambda: ["CPUExecutionProvider"],
        ),
    )
    with pytest.raises(RuntimeError, match="lacks its ONNX execution provider"):
        backend_validation.probe("qnn")

    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(
            __version__="1.31.1",
            __file__="/tmp/ort/__init__.py",
            disable_telemetry_events=lambda: None,
            get_available_providers=lambda: ["QNNExecutionProvider", "CPUExecutionProvider"],
        ),
    )
    res = backend_validation.probe("qnn")
    assert res["runtime_verified"]
    assert res["cpu_inference_verified"]
    assert not res["hardware_tested"]


def test_worker_refuses_seedvr2_on_qnn(tmp_path):
    from localsr.worker.server import WorkerServer

    server = WorkerServer()
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"")
    with pytest.raises(ValueError, match="SeedVR2 does not support this GPU backend"):
        server._run_video_job(
            "job-qnn",
            {
                "job_id": "job-qnn",
                "video_path": str(video),
                "output_path": str(tmp_path / "out.mp4"),
                "model_kind": "seedvr2",
                "device": "qnn:0",
                "video_codec": "h264",
            },
        )
