"""Speed modes (lane 397): Faster and Finest change only what Auto picks; Balanced is today."""

import json
from types import SimpleNamespace

import pytest
import torch
from torch import nn

from localsr.core import speed_modes
from localsr.core.inference import (
    InferenceEngine,
    load_fp16_gate,
    resolve_precision,
    speed_mode_effects,
)
from localsr.core.model_adapter import NormalizedModelInfo

# The committed gate's numbers for the entries these tests lean on (fp16_gate.json).
GATE = {
    "mps-apple": {
        "SPAN": {
            "passed": True,
            "min_psnr": 58.87,
            "max_abs_error": 8,
            "nan_inf": False,
            "speedup": 1.181,
        },
        "PLKSR": {
            "passed": False,
            "min_psnr": 48.88,
            "max_abs_error": 152,
            "nan_inf": False,
            "speedup": 1.319,
        },
        "HAT": {
            "passed": False,
            "min_psnr": None,
            "max_abs_error": 38,
            "nan_inf": True,
            "speedup": 0.0,
        },
    },
    "rocm-gfx906": {
        "ESRGAN": {
            "passed": False,
            "min_psnr": 45.61,
            "max_abs_error": 24,
            "nan_inf": False,
            "speedup": 1.624,
        },
        "FBCNN": {
            "passed": False,
            "min_psnr": 38.8,
            "max_abs_error": 201,
            "nan_inf": False,
            "speedup": 1.63,
        },
        "BiRefNet": {
            "passed": False,
            "min_psnr": 47.0,
            "max_abs_error": 82,
            "nan_inf": False,
            "speedup": 0.9,
        },
        "NAFNet": {
            "passed": False,
            "min_psnr": None,
            "max_abs_error": 255,
            "nan_inf": True,
            "speedup": 0.0,
        },
    },
}


def _auto(arch, mode, device="mps", backend=None, half=True):
    return resolve_precision(
        "auto",
        device,
        arch,
        half,
        coreml_active=False,
        gate=GATE,
        backend=backend,
        speed_mode=mode,
    )


def test_balanced_resolves_exactly_as_without_a_mode():
    for device, backend, arch in [
        ("mps", None, "SPAN"),
        ("mps", None, "PLKSR"),
        ("mps", None, "HAT"),
        ("cuda", "rocm-gfx906", "ESRGAN"),
        ("cuda", "rocm-gfx906", "FBCNN"),
        ("cpu", None, "SPAN"),
    ]:
        without = resolve_precision(
            "auto", device, arch, True, coreml_active=False, gate=GATE, backend=backend
        )
        assert _auto(arch, "balanced", device, backend) == without


def test_faster_picks_fp16_where_the_gate_measured_a_finite_speedup_above_45_db(monkeypatch):
    monkeypatch.setenv("LOCALSR_ROCM_AUTO_FP16", "1")
    # RealPLKSR on the Apple GPU: 1.319x at 48.88 dB (Balanced keeps FP32 for its max error).
    assert _auto("PLKSR", "balanced") == (torch.float32, False)
    assert _auto("PLKSR", "faster") == (torch.float16, True)
    assert _auto("RealPLKSR", "faster") == (torch.float16, True)
    # Real-ESRGAN on a Radeon VII: 1.624x at 45.61 dB.
    assert _auto("ESRGAN", "faster", "cuda", "rocm-gfx906") == (torch.float16, True)
    # Already FP16 in Balanced stays FP16.
    assert _auto("SPAN", "faster") == (torch.float16, True)


def test_faster_keeps_fp32_where_fp16_breaks_or_does_not_pay(monkeypatch):
    monkeypatch.setenv("LOCALSR_ROCM_AUTO_FP16", "1")
    assert _auto("HAT", "faster") == (torch.float32, False)  # NaN/Inf
    assert _auto("FBCNN", "faster", "cuda", "rocm-gfx906") == (torch.float32, False)  # 38.8 dB
    assert _auto("BiRefNet", "faster", "cuda", "rocm-gfx906") == (torch.float32, False)  # 0.9x
    assert _auto("NAFNet", "faster", "cuda", "rocm-gfx906") == (torch.float32, False)
    assert _auto("UnknownArch", "faster") == (torch.float32, False)
    assert _auto("PLKSR", "faster", half=False) == (torch.float32, False)
    # No gate entry for the backend (NVIDIA CUDA today): nothing measured, nothing changes.
    assert _auto("PLKSR", "faster", "cuda", "cuda-sm89") == (torch.float32, False)
    # The CPU always runs FP32.
    assert _auto("PLKSR", "faster", "cpu") == (torch.float32, False)


def test_faster_obeys_the_rocm_auto_fp16_switch(monkeypatch):
    monkeypatch.setenv("LOCALSR_ROCM_AUTO_FP16", "0")
    assert _auto("ESRGAN", "faster", "cuda", "rocm-gfx906") == (torch.float32, False)


def test_finest_keeps_fp32_for_auto_but_not_for_an_explicit_choice():
    assert _auto("SPAN", "balanced") == (torch.float16, True)
    assert _auto("SPAN", "finest") == (torch.float32, False)
    explicit = resolve_precision(
        "fp16", "mps", "SPAN", True, coreml_active=False, gate=GATE, speed_mode="finest"
    )
    assert explicit == (torch.float16, False)


def test_faster_floor_matches_the_committed_gate():
    """Which committed entries Faster turns on: the spec's table, from fp16_gate.json."""
    table = load_fp16_gate()
    allowed = {
        (backend, arch)
        for backend, entries in table.items()
        for arch, entry in entries.items()
        if speed_modes.faster_allows_fp16(entry) and entry.get("passed") is not True
    }
    assert allowed == {
        ("cuda-sm75", "PLKSR"),
        ("mps-apple", "PLKSR"),
        ("rocm-gfx1200", "ESRGAN"),
        ("rocm-gfx906", "ESRGAN"),
    }


def test_speed_mode_of_defaults_to_balanced():
    assert speed_modes.speed_mode_of({}) == "balanced"
    assert speed_modes.speed_mode_of({"speed_mode": None}) == "balanced"
    assert speed_modes.speed_mode_of({"speed_mode": "turbo"}) == "balanced"
    assert speed_modes.speed_mode_of({"speed_mode": "faster"}) == "faster"
    assert speed_modes.speed_mode_of({"speed_mode": "finest"}) == "finest"


class _FakeModel(nn.Module):
    def to(self, *args, **kwargs):
        return self

    def eval(self):
        return self


class _Adapter:
    status_callback = None

    def __init__(self, arch):
        self.model_info = NormalizedModelInfo(
            architecture=arch,
            scale=4,
            in_channels=3,
            out_channels=3,
            tiling_supported=True,
            half_supported=True,
            size_requirements_min=0,
            size_requirements_mult=1,
            filename=f"{arch.lower()}.pth",
            warnings=[],
        )
        self.loaded = []
        self.coreml_loaded = []

    def load(self, path, device, precision, **_kwargs):
        self.loaded.append(precision)
        return _FakeModel(), None


def _mps_engine(monkeypatch, arch):
    import localsr.core.coreml_runtime as coreml_runtime
    import localsr.core.inference as inference

    fake_mps = SimpleNamespace(
        type="mps", index=None, __eq__=lambda s, o: getattr(o, "type", None) == "mps"
    )
    monkeypatch.setattr(inference, "_resolve_torch_device", lambda _d: fake_mps)
    monkeypatch.setattr(inference, "_apply_gpu_memory_limit", lambda _d, _s: None)
    monkeypatch.setattr(inference, "load_fp16_gate", lambda: GATE)
    monkeypatch.setattr(coreml_runtime, "coreml_units_for", lambda _arch: ())
    adapter = _Adapter(arch)
    return InferenceEngine(adapter), adapter


def test_the_engine_resolves_auto_through_its_speed_mode(monkeypatch):
    engine, adapter = _mps_engine(monkeypatch, "PLKSR")
    engine.neural_engine_enabled = False
    assert engine.speed_mode == "balanced"
    _dev, precision = engine.load_model("plksr.pth", "mps", "auto", adapter.model_info)
    assert precision == torch.float32
    engine.speed_mode = "faster"
    _dev, precision = engine.load_model("plksr.pth", "mps", "auto", adapter.model_info)
    assert precision == torch.float16
    engine.speed_mode = "finest"
    _dev, precision = engine.load_model("plksr.pth", "mps", "auto", adapter.model_info)
    assert precision == torch.float32


def test_finest_takes_the_gpu_route_instead_of_the_neural_engine(monkeypatch):
    import localsr.core.coreml_runtime as coreml_runtime

    asked = []

    def units(model_id, arch):
        asked.append(arch)
        return ("CPU_AND_NE",)

    monkeypatch.setattr(coreml_runtime, "coreml_units_for_checkpoint", units)
    engine, adapter = _mps_engine(monkeypatch, "SPAN")
    engine.neural_engine_enabled = True
    engine.speed_mode = "finest"
    _dev, precision = engine.load_model("span.pth", "mps", "auto", adapter.model_info)
    assert asked == []  # the Core ML route was not even considered
    assert precision == torch.float32
    assert adapter.loaded == [torch.float32]
    assert speed_modes.uses_neural_engine(True, "balanced") is True
    assert speed_modes.uses_neural_engine(True, "faster") is True
    assert speed_modes.uses_neural_engine(True, "finest") is False
    assert speed_modes.uses_neural_engine(False, "balanced") is False


def test_a_finest_photo_batch_leaves_the_neural_engine_lanes(tmp_path):
    from localsr.worker.image_batch import batch_settings

    data = dict(
        job_id="1",
        image_path=str(tmp_path / "a.png"),
        model_path="span.pth",
        output_path=str(tmp_path / "b.png"),
        output_format="png",
        device="mps",
        precision="fp32",
        tile_size=256,
        halo=16,
        jpeg_quality=98,
        preserve_metadata=True,
        safe_memory=True,
        neural_engine=True,
        output_bit_depth=8,
    )
    # Balanced and Faster keep the Neural Engine lanes (the mode is part of the shared recipe,
    # so photos with different speeds are not batched together); Finest leaves them.
    assert batch_settings(data) is not None
    assert batch_settings({**data, "speed_mode": "faster"}) is not None
    assert batch_settings({**data, "speed_mode": "faster"}) != batch_settings(data)
    assert batch_settings({**data, "speed_mode": "finest"}) is None


def test_the_protocol_takes_the_mode_and_balanced_stays_off_the_wire():
    from localsr.protocol.messages import JobRequest
    from localsr.worker.request_validation import InvalidRequest, validate_image_job

    base = dict(
        job_id="j",
        image_path="/tmp/in.png",
        model_path="/tmp/m.pth",
        output_path="/tmp/out.png",
        output_format="png",
        device="cpu",
        tile_size=256,
        halo=16,
        precision="auto",
        jpeg_quality=95,
        preserve_metadata=True,
        safe_memory=False,
    )
    assert "speed_mode" not in json.loads(JobRequest(**base).to_json())["data"]
    sent = json.loads(JobRequest(**base, speed_mode="faster").to_json())["data"]
    assert sent["speed_mode"] == "faster"
    validate_image_job(sent)
    validate_image_job({**sent, "speed_mode": "finest"})
    with pytest.raises(InvalidRequest):
        validate_image_job({**sent, "speed_mode": "turbo"})


def test_the_video_request_takes_the_mode():
    from localsr.worker.request_validation import InvalidRequest, validate_video_job

    data = dict(
        job_id="v",
        video_path="/tmp/in.mp4",
        model_path="/tmp/m.pth",
        output_video_path="/tmp/out.mp4",
        container="mp4",
        crf=18,
        device="cpu",
        tile_size=256,
        halo=16,
        precision="auto",
        safe_memory=False,
        model_kind="spandrel_image",
    )
    validate_video_job({**data, "speed_mode": "finest"})
    with pytest.raises(InvalidRequest):
        validate_video_job({**data, "speed_mode": "fast"})


def test_the_engine_lists_the_feature():
    from localsr.worker import server

    features, _engines = server._handshake_lists()
    assert speed_modes.FEATURE in features


def test_a_job_sets_the_mode_and_the_engine_returns_to_balanced(monkeypatch):
    from localsr.worker import image_job, server

    seen = []

    class Runner:
        def __init__(self, engine, **_kwargs):
            self.engine = engine

        def run(self, job_id, data):
            seen.append(self.engine.speed_mode)
            raise RuntimeError("stop here")

    monkeypatch.setattr(image_job, "ImageJobRunner", Runner)
    worker = server.WorkerServer.__new__(server.WorkerServer)
    engine = SimpleNamespace(speed_mode="balanced")
    monkeypatch.setattr(server.WorkerServer, "engine", property(lambda self: engine))
    monkeypatch.setattr(server.WorkerServer, "model_adapter", property(lambda self: None))
    worker.cancel_event = None
    worker.result_previews = None
    worker._batch_save_pipeline = None
    worker._batch_has_more = None
    monkeypatch.setattr(server.WorkerServer, "_warn_standin_stages", lambda self, _s: None)
    with pytest.raises(RuntimeError):
        worker._run_job("j", {"speed_mode": "finest"})
    assert seen == ["finest"]
    assert engine.speed_mode == "balanced"


def test_finest_does_not_take_the_tensorrt_fp16_route(monkeypatch):
    # TensorRT builds FP16 engines; Finest keeps FP32, so it must not even be considered.
    import localsr.core.coreml_runtime as coreml_runtime
    import localsr.core.inference as inference
    import localsr.core.pulse_tensorrt as pulse_tensorrt

    fake_cuda = SimpleNamespace(
        type="cuda", index=0, __eq__=lambda s, o: getattr(o, "type", None) == "cuda"
    )
    monkeypatch.setattr(inference, "_resolve_torch_device", lambda _d: fake_cuda)
    monkeypatch.setattr(inference, "_apply_gpu_memory_limit", lambda _d, _s: None)
    monkeypatch.setattr(inference, "load_fp16_gate", lambda: GATE)
    monkeypatch.setattr(coreml_runtime, "coreml_units_for", lambda _arch: ())
    asked = []

    def eligible(*args):
        asked.append(args)
        return False

    monkeypatch.setattr(pulse_tensorrt, "eligible", eligible)
    adapter = _Adapter("PULSE")
    engine = InferenceEngine(adapter)
    engine.speed_mode = "finest"
    _dev, precision = engine.load_model("pulse.pth", "cuda:0", "auto", adapter.model_info)
    assert precision == torch.float32
    assert asked == []
    engine.speed_mode = "balanced"
    engine.load_model("pulse.pth", "cuda:0", "auto", adapter.model_info)
    assert len(asked) == 1


BOTH = {"faster": True, "finest": True}
NEITHER = {"faster": False, "finest": False}


def test_the_speeds_change_something_only_where_the_engine_runs_them_differently():
    # Apple: PLKSR takes FP16 only in Faster, SPAN in Balanced (so Finest differs).
    assert speed_mode_effects("mps", gate=GATE) == BOTH
    # Radeon VII: ESRGAN takes FP16 in Faster; nothing passes the strict bar.
    assert speed_mode_effects("rocm", 0, gate=GATE, backend="rocm-gfx906") == {
        "faster": True,
        "finest": False,
    }
    # NVIDIA past Turing has no gate entries: only the PULSE TensorRT pack makes Finest differ.
    assert speed_mode_effects("cuda", 0, gate=GATE, backend="cuda-sm89", tensorrt=False) == NEITHER
    assert speed_mode_effects("cuda", 0, gate=GATE, backend="cuda-sm89", tensorrt=True) == {
        "faster": False,
        "finest": True,
    }
    for kind in ("cpu", "xpu", "directml", "openvino", "npu"):
        assert speed_mode_effects(kind, gate=GATE) == NEITHER


def test_finest_differs_on_a_mac_with_the_neural_engine_even_without_gate_entries():
    assert speed_mode_effects("mps", gate={}) == NEITHER
    assert speed_mode_effects("mps", gate={}, neural_engine=True) == {
        "faster": False,
        "finest": True,
    }


def test_the_rocm_switch_off_leaves_nothing_for_the_speeds(monkeypatch):
    monkeypatch.setenv("LOCALSR_ROCM_AUTO_FP16", "0")
    assert speed_mode_effects("rocm", 0, gate=GATE, backend="rocm-gfx906") == NEITHER


def test_the_committed_gate_gives_turing_and_apple_both_speeds():
    assert speed_mode_effects("cuda", 0, backend="cuda-sm75", tensorrt=False) == BOTH
    assert speed_mode_effects("mps") == BOTH


def test_the_capability_report_carries_each_devices_speed_effects():
    from localsr.core import hardware

    devices = [
        {"id": "xpu:0", "type": "xpu", "name": "Intel(R) Graphics (Intel XPU, integrated)"},
        {"id": "mps", "type": "mps", "name": "Apple GPU (Metal)", "neural_engine": True},
    ]
    hardware._add_speed_mode_effects(devices)

    assert [device["speed_modes"] for device in devices] == [NEITHER, BOTH]
    report = hardware.get_capability_report()
    cpu = next(device for device in report["devices"] if device["id"] == "cpu")
    assert cpu["speed_modes"] == NEITHER
    assert all("speed_modes" in device for device in report["devices"])
