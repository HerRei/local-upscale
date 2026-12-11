import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from PIL import Image
from torch import nn

from localsr.core.image_io import ImageManager
from localsr.core.inference import (
    InferenceEngine,
    _apply_gpu_memory_limit,
    _resolve_torch_device,
)
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.model_catalog import CATALOG_BY_ID


class DummyModel(nn.Module):
    def __init__(self, scale):
        super().__init__()
        self.scale = scale

    def forward(self, x):
        # Dummy super-resolution: just nearest neighbor upscale
        return torch.nn.functional.interpolate(x, scale_factor=self.scale, mode="nearest")


class DummyAdapter:
    def __init__(self, scale, in_c=3, out_c=3, min_req=1, mult_req=1):
        self.scale = scale
        self.model_info = NormalizedModelInfo(
            architecture="Dummy",
            scale=scale,
            in_channels=in_c,
            out_channels=out_c,
            tiling_supported=True,
            half_supported=False,
            size_requirements_min=min_req,
            size_requirements_mult=mult_req,
            filename="dummy.pth",
            warnings=[],
        )

    def load(self, path, device, precision):
        model = DummyModel(self.scale).to(device).to(precision)
        return model, None

    def release(self):
        pass


def test_hard_gpu_memory_limits(monkeypatch):
    gib = 1024**3
    calls = []
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _device: (4 * gib, 8 * gib))
    monkeypatch.setattr(
        torch.cuda,
        "set_per_process_memory_fraction",
        lambda fraction, device: calls.append(("cuda", fraction, str(device))),
    )

    cuda_fraction = _apply_gpu_memory_limit(torch.device("cuda:0"), safe_memory=False)
    assert cuda_fraction == pytest.approx(0.45)
    assert calls[-1] == ("cuda", pytest.approx(0.45), "cuda:0")

    monkeypatch.setattr(
        torch,
        "xpu",
        SimpleNamespace(
            mem_get_info=lambda _device: (6 * gib, 8 * gib),
            set_per_process_memory_fraction=lambda fraction, device: calls.append(
                ("xpu", fraction, str(device))
            ),
        ),
        raising=False,
    )

    xpu_fraction = _apply_gpu_memory_limit(torch.device("xpu:0"), safe_memory=True)
    assert xpu_fraction == pytest.approx(0.60)
    assert calls[-1] == ("xpu", pytest.approx(0.60), "xpu:0")

    monkeypatch.setattr(
        torch.mps,
        "set_per_process_memory_fraction",
        lambda fraction: calls.append(("mps", fraction)),
    )
    mps_fraction = _apply_gpu_memory_limit(torch.device("mps"), safe_memory=True)
    assert mps_fraction == pytest.approx(0.52)
    assert calls[-1] == ("mps", pytest.approx(0.52))


def test_directml_device_ids_use_the_backend_factory(monkeypatch):
    calls = []
    fake_directml = SimpleNamespace(
        is_available=lambda: True,
        device_count=lambda: 3,
        device=lambda index: calls.append(index) or torch.device(f"privateuseone:{index}"),
    )
    monkeypatch.setitem(sys.modules, "torch_directml", fake_directml)

    resolved = _resolve_torch_device("directml:2")

    assert resolved == torch.device("privateuseone:2")
    assert calls == [2]


def test_missing_directml_adapter_does_not_silently_select_cpu_or_another_gpu(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "torch_directml",
        SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: 1,
            device=lambda _index: pytest.fail("An unavailable adapter must not be used"),
        ),
    )
    with pytest.raises(RuntimeError, match="adapter 1 is no longer available"):
        _resolve_torch_device("directml:1")


def test_directml_resolution_fails_honestly_when_no_adapter_is_available(monkeypatch):
    fake_directml = SimpleNamespace(
        is_available=lambda: False,
        device=lambda _index: pytest.fail("device factory must not be called"),
    )
    monkeypatch.setitem(sys.modules, "torch_directml", fake_directml)

    with pytest.raises(RuntimeError, match="no compatible adapter"):
        _resolve_torch_device("directml:0")


def test_qnn_routes_supported_architectures_and_falls_back_to_cpu_for_unsupported(monkeypatch):
    from localsr.core import inference, qnn_devices
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import NormalizedModelInfo
    from localsr.core.onnx_runtime import NPU_ARCHITECTURES, OnnxRoute

    with pytest.raises(RuntimeError, match="ONNX Runtime"):
        _resolve_torch_device("qnn:0")

    monkeypatch.setattr(qnn_devices, "device_for", lambda _key: None)
    with pytest.raises(RuntimeError, match="no longer available through QNN"):
        inference._onnx_route("qnn:0")

    fake_ep = object()
    monkeypatch.setattr(
        qnn_devices,
        "device_for",
        lambda key: (
            {
                "key": "0",
                "kind": "NPU",
                "name": "Snapdragon X Elite NPU",
                "backend_path": "QnnHtp.dll",
                "driver": "qnn:2.9.0|ort:1.31.1",
                "ep_device": fake_ep,
            }
            if key == "0"
            else None
        ),
    )
    route = inference._onnx_route("qnn:0")
    assert route == OnnxRoute(
        provider="QNNExecutionProvider",
        device_index=0,
        ep_device=fake_ep,
        identity="qnn:2.9.0|ort:1.31.1",
        label="Snapdragon X Elite NPU (QNN)",
        persist=True,
        device="qnn:0",
        kind="NPU",
        backend_path="QnnHtp.dll",
    )

    loads = []

    class _Adapter:
        def load(self, path, device, precision, **kwargs):
            loads.append((path, device.type, precision, kwargs.get("onnx_route")))
            return object(), None

    engine = InferenceEngine(_Adapter())
    notes = []
    engine.status_callback = notes.append
    monkeypatch.setattr(engine, "_attach_status", lambda _model: None)

    supported = sorted(NPU_ARCHITECTURES)[0]
    for arch in (supported, "HAT", "RealPLKSR", "DDColor", "BiRefNet", "HVI-CIDNet"):
        info = NormalizedModelInfo(arch, 4, 3, 3, True, True, 1, 1, f"{arch}.pth", [])
        engine.load_model(f"{arch}.pth", "qnn:0", "fp16", info)

    assert loads[0] == (f"{supported}.pth", "cpu", torch.float32, route)
    for index, arch in enumerate(("HAT", "RealPLKSR", "DDColor", "BiRefNet", "HVI-CIDNet"), 1):
        assert loads[index] == (f"{arch}.pth", "cpu", torch.float32, None)
        assert (
            f"{arch} does not run on Snapdragon X Elite NPU (QNN), so it runs on the CPU." in notes
        )


def test_inference_dimensions():
    # Test exactly 2x and 4x
    for scale in [2, 4]:
        adapter = DummyAdapter(scale)
        engine = InferenceEngine(adapter)

        img_tensor = torch.rand((3, 33, 47))
        img_data = {"tensor": img_tensor}

        cancel = threading.Event()

        def cb(c, t, s):
            pass

        writer = engine.process_image(
            img_data, adapter.model_info, "dummy", "cpu", "fp32", 32, 8, cancel, cb, False
        )

        arr = writer.get_array()
        assert arr.shape == (3, 33 * scale, 47 * scale)
        writer.cleanup()


def test_catalog_native_x2_contract_covers_tiling_alpha_and_cancellation(tmp_path):
    catalog_model = CATALOG_BY_ID.get("realesrgan_x2plus")
    assert catalog_model is not None
    assert catalog_model.native_scale == 2

    adapter = DummyAdapter(catalog_model.native_scale)
    engine = InferenceEngine(adapter)
    events = []
    writer = engine.process_image(
        {"tensor": torch.rand((3, 19, 23))},
        adapter.model_info,
        "dummy-x2",
        "cpu",
        "fp32",
        12,
        3,
        threading.Event(),
        lambda completed, total, _size: events.append((completed, total)),
        False,
    )
    try:
        assert writer.get_array().shape == (3, 38, 46)
        assert events[-1][0] == events[-1][1]
        assert events[-1][1] > 1

        manager = ImageManager()
        manager.alpha_channel = Image.new("L", (23, 19), color=173)
        output = tmp_path / "native-x2-alpha.png"
        manager.save(writer, str(output), "png", 95, False, None, {}, 2)
        with Image.open(output) as image:
            assert image.size == (46, 38)
            assert image.getchannel("A").getextrema() == (173, 173)
    finally:
        writer.cleanup()

    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(InterruptedError, match="Cancelled"):
        engine.process_frame(
            torch.rand((3, 19, 23)),
            adapter.model_info,
            12,
            3,
            cancelled,
            lambda *_args: None,
            False,
        )


def test_inference_reports_started_and_completed_tiles():
    adapter = DummyAdapter(2)
    engine = InferenceEngine(adapter)
    events = []

    writer = engine.process_image(
        {"tensor": torch.rand((3, 19, 23))},
        adapter.model_info,
        "dummy",
        "cpu",
        "fp32",
        12,
        3,
        threading.Event(),
        lambda _completed, _total, _size: None,
        False,
        lambda phase, tile, data, completed, total, width, height, active_size: events.append(
            (phase, tile, data, completed, total, width, height, active_size)
        ),
    )

    started = [event for event in events if event[0] == "started"]
    completed = [event for event in events if event[0] == "completed"]
    assert len(started) == len(completed) > 1
    assert all(event[2] is None for event in started)
    assert all(event[2].dtype == np.uint8 for event in completed)
    assert completed[-1][3] == completed[-1][4]
    assert completed[-1][5:7] == (46, 38)
    writer.cleanup()


def test_inference_small_image_large_halo():
    # Halo larger than image dimensions
    adapter = DummyAdapter(2)
    engine = InferenceEngine(adapter)

    img_tensor = torch.rand((3, 10, 10))
    img_data = {"tensor": img_tensor}

    cancel = threading.Event()

    def cb(c, t, s):
        pass

    writer = engine.process_image(
        img_data, adapter.model_info, "dummy", "cpu", "fp32", 256, 32, cancel, cb, False
    )

    arr = writer.get_array()
    assert arr.shape == (3, 20, 20)
    writer.cleanup()


def test_divisibility_padding():
    # Force divisibility by 8
    adapter = DummyAdapter(2, mult_req=8)
    engine = InferenceEngine(adapter)

    img_tensor = torch.rand((3, 15, 15))
    img_data = {"tensor": img_tensor}

    cancel = threading.Event()

    def cb(c, t, s):
        pass

    writer = engine.process_image(
        img_data, adapter.model_info, "dummy", "cpu", "fp32", 10, 4, cancel, cb, False
    )

    arr = writer.get_array()
    assert arr.shape == (3, 30, 30)
    writer.cleanup()


def test_square_size_requirement_padding():
    class SquareModel(DummyModel):
        def __init__(self, scale):
            super().__init__(scale)
            self.seen_shapes = []

        def forward(self, x):
            self.seen_shapes.append(x.shape[-2:])
            assert x.shape[-2] == x.shape[-1]
            return super().forward(x)

    class SquareAdapter(DummyAdapter):
        def __init__(self):
            super().__init__(2)
            self.model_info.size_requirements_square = True
            self.model = SquareModel(2)

        def load(self, path, device, precision):
            return self.model.to(device).to(precision), None

    adapter = SquareAdapter()
    engine = InferenceEngine(adapter)
    writer = engine.process_image(
        {"tensor": torch.rand((3, 13, 29))},
        adapter.model_info,
        "dummy",
        "cpu",
        "fp32",
        64,
        4,
        threading.Event(),
        lambda _completed, _total, _size: None,
        False,
    )

    assert adapter.model.seen_shapes
    assert all(height == width for height, width in adapter.model.seen_shapes)
    assert writer.get_array().shape == (3, 26, 58)
    writer.cleanup()


def test_nan_inf_detection():
    class PoisonModel(nn.Module):
        def forward(self, x):
            return x * float("inf")

    class PoisonAdapter(DummyAdapter):
        def load(self, path, device, precision):
            return PoisonModel(), None

    adapter = PoisonAdapter(2)
    engine = InferenceEngine(adapter)
    img_tensor = torch.rand((3, 10, 10))
    cancel = threading.Event()

    with pytest.raises(ValueError, match="NaN or Infinity"):
        engine.process_image(
            {"tensor": img_tensor},
            adapter.model_info,
            "dummy",
            "cpu",
            "fp32",
            32,
            8,
            cancel,
            lambda c, t, s: None,
            False,
        )


@pytest.mark.parametrize("frame", [False, True])
def test_safe_memory_accepts_small_tiles(frame, tmp_path):
    adapter = DummyAdapter(2)
    engine = InferenceEngine(adapter)
    tensor = torch.rand((3, 16, 16))
    cancel = threading.Event()
    if frame:
        engine.load_model("dummy", "cpu", "fp32", adapter.model_info)
        result = engine.process_frame(tensor, adapter.model_info, 32, 0, cancel, lambda *_: None)
        assert result.shape == (3, 32, 32)
    else:
        writer = engine.process_image(
            {"tensor": tensor},
            adapter.model_info,
            "dummy",
            "cpu",
            "fp32",
            32,
            0,
            cancel,
            lambda *_: None,
            temporary_directory=str(tmp_path),
        )
        try:
            assert writer.get_array().shape == (3, 32, 32)
        finally:
            writer.cleanup()


def test_a_tile_size_that_cannot_be_used_leaves_no_output_file_behind(tmp_path):
    adapter = DummyAdapter(2)
    engine = InferenceEngine(adapter)
    with pytest.raises(TypeError):
        engine.process_image(
            {"tensor": torch.rand((3, 16, 16))},
            adapter.model_info,
            "dummy",
            "cpu",
            "fp32",
            "64",
            8,
            threading.Event(),
            lambda *_: None,
            temporary_directory=str(tmp_path),
        )
    assert list(tmp_path.glob("localsr-output-*")) == []


def test_tile_output_is_rounded_to_the_nearest_level_not_truncated(tmp_path):
    class Fixed(nn.Module):
        def forward(self, x):
            return torch.full((1, 3, x.shape[2], x.shape[3]), 100.7 / 255.0)

    class FixedAdapter(DummyAdapter):
        def load(self, path, device, precision):
            return Fixed().to(device).to(precision), None

    adapter = FixedAdapter(1)
    engine = InferenceEngine(adapter)
    writer = engine.process_image(
        {"tensor": torch.rand((3, 8, 8))},
        adapter.model_info,
        "fixed",
        "cpu",
        "fp32",
        32,
        0,
        threading.Event(),
        lambda *_: None,
        temporary_directory=str(tmp_path),
    )
    try:
        assert set(np.unique(writer.get_array()).tolist()) == {101}
    finally:
        writer.cleanup()


class _WeightedModel(nn.Module):
    """A 1× model with real weights, so parking has something to move."""

    def __init__(self, events=None):
        super().__init__()
        self.conv = nn.Conv2d(3, 3, 3, padding=1)
        self.register_buffer("offset", torch.full((1, 3, 1, 1), 0.01))
        self.events = events

    def forward(self, x):
        if self.events is not None:
            self.events.append(("forward", self.conv.weight.device.type))
        return self.conv(x) + self.offset


class _WeightedAdapter(DummyAdapter):
    def __init__(self, model):
        super().__init__(1)
        self.model = model

    def load(self, path, device, precision):
        return self.model.to(device).to(precision), None


def test_parked_models_come_back_before_the_next_frame(monkeypatch):
    import localsr.core.inference as inference

    events: list = []
    adapter = _WeightedAdapter(_WeightedModel(events))
    engine = InferenceEngine(adapter)
    engine.load_model("a", "cpu", "fp32", adapter.model_info)
    # Pretend the weights sit on a GPU: record the moves instead of making them.
    monkeypatch.setattr(
        inference,
        "_park_tensors",
        lambda model, target: (
            events.append(("park",)) or [(None, "parameter", "weight", torch.device("cpu"))]
        ),
    )
    monkeypatch.setattr(inference, "_restore_tensors", lambda moved: events.append(("restore",)))
    assert engine.park_models() is True
    engine.process_frame(
        torch.rand(3, 8, 8), adapter.model_info, 8, 0, threading.Event(), lambda *_: None
    )
    assert [event[0] for event in events] == ["park", "restore", "forward"]
    # Nothing is parked any more: the next frame restores nothing.
    events.clear()
    engine.process_frame(
        torch.rand(3, 8, 8), adapter.model_info, 8, 0, threading.Event(), lambda *_: None
    )
    assert [event[0] for event in events] == ["forward"]


def test_a_released_model_is_not_restored(monkeypatch):
    import localsr.core.inference as inference

    adapter = _WeightedAdapter(_WeightedModel())
    engine = InferenceEngine(adapter)
    engine.load_model("a", "cpu", "fp32", adapter.model_info)
    restored = []
    monkeypatch.setattr(
        inference,
        "_park_tensors",
        lambda model, target: [(None, "parameter", "weight", torch.device("cpu"))],
    )
    monkeypatch.setattr(inference, "_restore_tensors", restored.append)
    engine.park_models()
    engine.release_model()
    engine._unpark()
    assert restored == []


def test_models_on_the_cpu_have_nothing_to_park():
    adapter = _WeightedAdapter(_WeightedModel())
    engine = InferenceEngine(adapter)
    engine.load_model("a", "cpu", "fp32", adapter.model_info)
    assert engine.park_models() is False


@pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs an Apple GPU")
def test_parking_frees_gpu_memory_and_gives_the_same_frame():
    torch.manual_seed(0)
    adapter = _WeightedAdapter(_WeightedModel())
    engine = InferenceEngine(adapter)
    engine.load_model("a", "mps", "fp32", adapter.model_info)
    frame = torch.rand(3, 32, 32)
    args = (adapter.model_info, 32, 0, threading.Event(), lambda *_: None)
    expected = engine.process_frame(frame, *args)
    assert engine.park_models() is True
    assert adapter.model.conv.weight.device.type == "cpu"
    assert adapter.model.offset.device.type == "cpu"
    actual = engine.process_frame(frame, *args)
    assert adapter.model.conv.weight.device.type == "mps"
    np.testing.assert_array_equal(actual, expected)


def test_the_cpu_runs_fp32_when_fp16_was_asked_for():
    # A GPU setting saved with FP16 that fell back to the CPU kept FP16 there, and PyTorch's
    # FP16 path on the CPU took many minutes for one tile of a 4x photo.
    adapter = _WeightedAdapter(_WeightedModel())
    adapter.model_info.half_supported = True
    engine = InferenceEngine(adapter)
    device, precision = engine.load_model("a", "cpu", "fp16", adapter.model_info)
    assert device.type == "cpu"
    assert precision == torch.float32
    assert adapter.model.conv.weight.dtype == torch.float32


@pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs an Apple GPU")
def test_a_gpu_keeps_fp16():
    adapter = _WeightedAdapter(_WeightedModel())
    adapter.model_info.half_supported = True
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False
    _device, precision = engine.load_model("a", "mps", "fp16", adapter.model_info)
    assert precision == torch.float16


def test_auto_precision_resolution_without_gpu(monkeypatch):
    import localsr.core.coreml_runtime as coreml_runtime
    import localsr.core.inference as inference
    from localsr.core.inference import AUTO_FP16_NOTE, resolve_precision

    gate = {
        "SPAN": {"passed": True, "min_psnr": 60.0, "speedup": 1.8},
        "HAT": {"passed": False, "min_psnr": None, "speedup": 0.0},
    }

    # MPS + no Core ML + passed gate + half_supported -> fp16 + note
    assert resolve_precision("auto", "mps", "SPAN", True, coreml_active=False, gate=gate) == (
        torch.float16,
        True,
    )
    # MPS + Core ML active (Neural Engine runs this model) -> fp32 + no note
    assert resolve_precision("auto", "mps", "SPAN", True, coreml_active=True, gate=gate) == (
        torch.float32,
        False,
    )
    # MPS + failed gate / unknown arch / half_supported=False -> fp32 + no note
    assert resolve_precision("auto", "mps", "HAT", True, coreml_active=False, gate=gate) == (
        torch.float32,
        False,
    )
    assert resolve_precision(
        "auto", "mps", "UnknownArch", True, coreml_active=False, gate=gate
    ) == (
        torch.float32,
        False,
    )
    assert resolve_precision("auto", "mps", "SPAN", False, coreml_active=False, gate=gate) == (
        torch.float32,
        False,
    )
    # Every other device keeps fp32 under auto (CUDA and others are not measured yet).
    for other_device in ("cpu", "cuda", "xpu", "privateuseone"):
        assert resolve_precision(
            "auto", other_device, "SPAN", True, coreml_active=False, gate=gate
        ) == (torch.float32, False)

    # Explicit precisions keep their exact existing meaning.
    assert resolve_precision("fp32", "mps", "SPAN", True, coreml_active=False, gate=gate) == (
        torch.float32,
        False,
    )
    assert resolve_precision("bf16", "mps", "SPAN", True, coreml_active=False, gate=gate) == (
        torch.float32,
        False,
    )
    assert resolve_precision("fp16", "mps", "HAT", True, coreml_active=False, gate=gate) == (
        torch.float16,
        False,
    )
    assert resolve_precision("fp16", "mps", "HAT", False, coreml_active=False, gate=gate) == (
        torch.float32,
        False,
    )
    assert resolve_precision("fp16", "cpu", "SPAN", True, coreml_active=False, gate=gate) == (
        torch.float32,
        False,
    )

    # Load-path test without requiring a real MPS GPU: pretend _resolve_torch_device("mps")
    # returns a CPU device whose type property reports "mps" via a lightweight adapter check.
    class FakeMpsModel(nn.Module):
        def to(self, *args, **kwargs):
            return self

        def eval(self):
            return self

    class FakeMpsAdapter(DummyAdapter):
        def __init__(self, arch: str, half: bool):
            super().__init__(4)
            self.model_info.architecture = arch
            self.model_info.half_supported = half
            self.loaded_precisions = []

        def load(self, path, device, precision, **_kwargs):
            self.loaded_precisions.append(precision)
            return FakeMpsModel(), None

    fake_mps = SimpleNamespace(type="mps", __eq__=lambda s, o: getattr(o, "type", None) == "mps")
    monkeypatch.setattr(inference, "_resolve_torch_device", lambda _d: fake_mps)
    monkeypatch.setattr(inference, "_apply_gpu_memory_limit", lambda _d, _s: None)
    monkeypatch.setattr(inference, "load_fp16_gate", lambda: gate)
    monkeypatch.setattr(
        coreml_runtime, "coreml_units_for", lambda arch: ("CPU_AND_NE",) if arch == "SPAN" else ()
    )

    # SPAN with Neural Engine ON runs Core ML -> auto resolves PyTorch side to fp32, no note.
    span_adapter = FakeMpsAdapter("SPAN", True)
    engine = InferenceEngine(span_adapter)
    engine.neural_engine_enabled = True
    _dev, prec = engine.load_model("span.pth", "mps", "auto", span_adapter.model_info)
    assert prec == torch.float32
    assert engine.take_notes() == []

    # SPAN with Neural Engine OFF -> auto picks fp16 and records the note (including on cache hit).
    engine.neural_engine_enabled = False
    _dev, prec = engine.load_model("span.pth", "mps", "auto", span_adapter.model_info)
    assert prec == torch.float16
    assert engine.take_notes() == [AUTO_FP16_NOTE]
    _dev, prec = engine.load_model("span.pth", "mps", "auto", span_adapter.model_info)
    assert prec == torch.float16
    assert engine.take_notes() == [AUTO_FP16_NOTE]

    # Explicit fp16 does not emit the auto-chosen note.
    _dev, prec = engine.load_model("span.pth", "mps", "fp16", span_adapter.model_info)
    assert prec == torch.float16
    assert engine.take_notes() == []


def test_committed_fp16_gate_lists_only_catalog_architectures():
    import json
    from pathlib import Path

    from localsr.core.model_catalog import MODEL_CATALOG

    gate_path = Path(__file__).resolve().parents[1] / "src" / "localsr" / "core" / "fp16_gate.json"
    gate = json.loads(gate_path.read_text(encoding="utf-8"))
    assert gate, "fp16_gate.json must not be empty"

    # The catalog names two Spandrel architectures differently (as in test_coreml_runtime.py).
    catalog_name = {"ESRGAN": "RealESRGAN", "PLKSR": "RealPLKSR"}
    catalog_archs = {model.architecture for model in MODEL_CATALOG}
    mapped = {catalog_name.get(arch, arch) for arch in gate}
    assert mapped <= catalog_archs
    for entry in gate.values():
        assert isinstance(entry["passed"], bool)
        assert "min_psnr" in entry
        assert "speedup" in entry
        assert isinstance(entry["measured_on"], str) and entry["measured_on"]
        assert isinstance(entry["date"], str) and entry["date"]
