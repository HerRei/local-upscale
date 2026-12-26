import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from PIL import Image
from torch import nn

from localsr.core.hardware import mps_usable
from localsr.core.image_io import ImageManager
from localsr.core.inference import (
    InferenceEngine,
    _apply_gpu_memory_limit,
    _clear_gpu_memory_limit,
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


def test_gpu_memory_limit_accepts_a_cuda_device_without_an_index(monkeypatch):
    # scripts/fp16_gate.py --device cuda (and any caller with a bare "cuda") loads models on
    # torch.device("cuda"); torch's set_per_process_memory_fraction refuses a device without an index.
    gib = 1024**3
    calls = []

    def strict_set(fraction, device):
        if isinstance(device, torch.device) and device.index is None:
            raise ValueError(f"Expected a torch.device with a specified index, but got:{device}")
        calls.append((fraction, str(device)))

    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _device=None: (4 * gib, 8 * gib))
    monkeypatch.setattr(torch.cuda, "set_per_process_memory_fraction", strict_set)
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)

    assert _apply_gpu_memory_limit(torch.device("cuda"), safe_memory=False) == pytest.approx(0.45)
    assert calls[-1] == (pytest.approx(0.45), "cuda:0")
    _clear_gpu_memory_limit(torch.device("cuda"))
    assert calls[-1] == (1.0, "cuda:0")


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


@pytest.mark.skipif(not mps_usable(), reason="needs an Apple GPU")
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


@pytest.mark.skipif(not mps_usable(), reason="needs an Apple GPU")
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
        "mps-apple": {
            "SPAN": {"passed": True, "min_psnr": 60.0, "speedup": 1.8},
            "HAT": {"passed": False, "min_psnr": None, "speedup": 0.0},
        }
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
    # Every other device keeps fp32 under auto when the table has no entry for its backend.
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
    table = json.loads(gate_path.read_text(encoding="utf-8"))
    assert table, "fp16_gate.json must not be empty"

    # The catalog names two Spandrel architectures differently (as in test_coreml_runtime.py).
    catalog_name = {"ESRGAN": "RealESRGAN", "PLKSR": "RealPLKSR"}
    # Measured by the gate on a checkpoint a user imports (realesr-general-x4v3), not in
    # the catalog: the engine names such an import's architecture the same way.
    imported_archs = {"RealESRGAN Compact"}
    catalog_archs = {model.architecture for model in MODEL_CATALOG} | imported_archs
    for backend, gate in table.items():
        assert isinstance(gate, dict) and gate, backend
        mapped = {catalog_name.get(arch, arch) for arch in gate}
        assert mapped <= catalog_archs
        for entry in gate.values():
            assert isinstance(entry["passed"], bool)
            assert "min_psnr" in entry
            assert "speedup" in entry
            assert isinstance(entry["measured_on"], str) and entry["measured_on"]
            assert isinstance(entry["date"], str) and entry["date"]


# The decisions the committed table made when it was a flat, Apple-only table (2026-11-27).
APPLE_DECISIONS = {
    "ESRGAN": True,
    "HAT": False,
    "PLKSR": False,
    "PULSE": True,
    "SPAN": True,
    "RealESRGAN": True,
    "RealPLKSR": False,
    "SomethingNew": False,
}


def test_committed_table_is_keyed_by_backend_and_apple_decisions_are_unchanged():
    from localsr.core.inference import load_fp16_gate, resolve_precision

    table = load_fp16_gate()
    assert set(table) == {"cuda-sm75", "mps-apple", "rocm-gfx1200", "rocm-gfx906"}
    for arch, fp16 in APPLE_DECISIONS.items():
        expected = (torch.float16, True) if fp16 else (torch.float32, False)
        assert resolve_precision("auto", "mps", arch, True) == expected, arch
        assert resolve_precision("auto", "mps", arch, False) == (torch.float32, False), arch
    # Unmeasured CUDA/XPU/CPU backends get nothing from Apple or ROCm entries, and FBCNN stays FP32.
    assert resolve_precision("auto", "cuda", "SPAN", True, backend="cuda-sm89") == (
        torch.float32,
        False,
    )
    for device in ("xpu", "cpu"):
        assert resolve_precision("auto", device, "SPAN", True) == (torch.float32, False)
    for backend in ("cuda-sm75", "cuda-sm89", "rocm-gfx906"):
        assert resolve_precision("auto", "cuda", "FBCNN", True, backend=backend) == (
            torch.float32,
            False,
        )


# T4 (sm_75) run of scripts/fp16_gate.py --device cuda, lane 428 (2026-12-23).
TURING_DECISIONS = {
    "RealESRGAN Compact": True,
    "SPAN": True,
    # Passed the gate on the T4 (max error 11 over the checkpoints and the real photos): its
    # own passed entry lets Balanced take FP16 here although RealESRGAN-style models stay FP32
    # on every other non-Apple backend.
    "ESRGAN": True,
    "RealESRGAN": True,
    "PLKSR": False,
    "RealPLKSR": False,
    "DAT": False,
    "PULSE": False,
    "FBCNN": False,
}


def test_turing_cards_take_fp16_where_the_t4_gate_passed_and_other_nvidia_cards_stay_fp32():
    from localsr.core.inference import load_fp16_gate, resolve_precision

    turing = load_fp16_gate()["cuda-sm75"]
    assert {arch: entry["passed"] for arch, entry in turing.items()} == {
        "DAT": False,
        "ESRGAN": True,
        "PLKSR": False,
        "RealESRGAN Compact": True,
        "SPAN": True,
    }
    assert {entry["measured_on"] for entry in turing.values()} == {"Tesla T4"}
    for arch, fp16 in TURING_DECISIONS.items():
        expected = (torch.float16, True) if fp16 else (torch.float32, False)
        assert resolve_precision("auto", "cuda", arch, True, backend="cuda-sm75") == expected
        assert resolve_precision("auto", "cuda", arch, False, backend="cuda-sm75") == (
            torch.float32,
            False,
        )
        # Finest keeps FP32 on Turing as everywhere.
        assert resolve_precision(
            "auto", "cuda", arch, True, backend="cuda-sm75", speed_mode="finest"
        ) == (torch.float32, False)
    # Faster also takes FP16 where the numbers meet its floor (PSNR, speed-up), as on Apple.
    for arch, fp16 in {"ESRGAN": True, "PLKSR": True, "DAT": False}.items():
        expected = (torch.float16, True) if fp16 else (torch.float32, False)
        assert (
            resolve_precision("auto", "cuda", arch, True, backend="cuda-sm75", speed_mode="faster")
            == expected
        ), arch
    # Only the measured architecture: Pascal, Volta, Ampere, Ada, Hopper and Blackwell keep FP32.
    for backend in ("cuda-sm61", "cuda-sm70", "cuda-sm80", "cuda-sm86", "cuda-sm89", "cuda-sm120"):
        for arch in TURING_DECISIONS:
            assert resolve_precision("auto", "cuda", arch, True, backend=backend) == (
                torch.float32,
                False,
            ), (backend, arch)


def _entry(**overrides):
    entry = {
        "passed": True,
        "min_psnr": 50.0,
        "max_abs_error": 8,
        "nan_inf": False,
        "speedup": 1.4,
    }
    entry.update(overrides)
    return entry


def test_resolve_precision_reads_only_its_own_backend():
    from localsr.core.inference import resolve_precision

    gate = {
        "rocm-gfx1200": {"PULSE": _entry(), "SPAN": _entry()},
        "mps-apple": {"HAT": _entry()},
    }
    fp16 = (torch.float16, True)
    fp32 = (torch.float32, False)

    def auto(arch, backend, device="cuda"):
        return resolve_precision("auto", device, arch, True, gate=gate, backend=backend)

    assert auto("PULSE", "rocm-gfx1200") == fp16
    assert auto("SPAN", "rocm-gfx1200") == fp16
    # Another GPU, a card with no entry and a missing name all stay FP32.
    assert auto("PULSE", "cuda-sm89") == fp32
    assert auto("PULSE", "rocm-gfx1100") == fp32
    assert auto("PULSE", None, device="xpu") == fp32
    # The Apple entry is invisible to ROCm and the ROCm entry to Apple.
    assert auto("HAT", "rocm-gfx1200") == fp32
    assert auto("PULSE", "mps-apple", device="mps") == fp32
    # Explicit precisions and the CPU are unaffected by the table.
    assert resolve_precision("fp16", "cuda", "HAT", True, gate=gate, backend="x") == (
        torch.float16,
        False,
    )
    for requested, device in (("fp32", "cuda"), ("auto", "cpu")):
        assert resolve_precision(
            requested, device, "PULSE", True, gate=gate, backend="rocm-gfx1200"
        ) == (torch.float32, False)
    # A model that cannot run half stays FP32.
    assert resolve_precision("auto", "cuda", "PULSE", False, gate=gate, backend="rocm-gfx1200") == (
        torch.float32,
        False,
    )


def test_non_apple_entry_needs_the_measured_bar_not_just_passed():
    from localsr.core.inference import FP16_PASS_SPEEDUP, resolve_precision

    assert FP16_PASS_SPEEDUP == 1.15
    fp16 = (torch.float16, True)
    fp32 = (torch.float32, False)

    def auto(entry):
        gate = {"rocm-gfx1200": {"PULSE": entry}}
        return resolve_precision("auto", "cuda", "PULSE", True, gate=gate, backend="rocm-gfx1200")

    assert auto(_entry(speedup=1.15)) == fp16
    assert auto(_entry(speedup=1.149)) == fp32
    assert auto(_entry(speedup=None)) == fp32
    assert auto(_entry(min_psnr=44.99)) == fp32
    assert auto(_entry(min_psnr=45.0, max_abs_error=16)) == fp16
    assert auto(_entry(max_abs_error=17)) == fp32
    assert auto(_entry(nan_inf=True)) == fp32
    assert auto(_entry(passed=False)) == fp32
    assert auto(_entry(passed="yes")) == fp32
    assert auto({}) == fp32


def test_realesrgan_runs_fp16_off_apple_only_where_its_own_backend_entry_passed():
    from localsr.core.inference import resolve_precision

    fp16 = (torch.float16, True)
    fp32 = (torch.float32, False)
    gate = {
        "cuda-sm75": {"ESRGAN": _entry()},
        # ROCm as measured: fails the strict bar (max error 24-25), Faster's floor still passes.
        "rocm-gfx1200": {"ESRGAN": _entry(passed=False, min_psnr=46.06, max_abs_error=25)},
        "rocm-gfx906": {"ESRGAN": _entry(passed=False, min_psnr=45.61, max_abs_error=24)},
        # A bare "passed" without the numbers is not a pass.
        "cuda-sm89": {"ESRGAN": {"passed": True}},
        # An entry for another architecture says nothing about ESRGAN.
        "cuda-sm86": {"SPAN": _entry()},
    }

    def auto(arch, backend, device="cuda", speed_mode="balanced"):
        return resolve_precision(
            "auto", device, arch, True, gate=gate, backend=backend, speed_mode=speed_mode
        )

    for arch in ("ESRGAN", "RealESRGAN"):
        assert auto(arch, "cuda-sm75") == fp16, arch
        for backend in ("rocm-gfx1200", "rocm-gfx906", "cuda-sm89", "cuda-sm86", "cuda-sm61"):
            assert auto(arch, backend) == fp32, (arch, backend)
        # DirectML, XPU and the CPU have no backend key: FP32 whatever the table holds.
        for device in ("privateuseone", "xpu", "cpu"):
            assert auto(arch, None, device=device) == fp32, (arch, device)
            assert auto(arch, "cuda-sm75", device=device) == fp32, (arch, device)
        # Faster is unchanged: its floor checks PSNR and speed-up, so ROCm takes FP16 there.
        assert auto(arch, "cuda-sm75", speed_mode="faster") == fp16
        assert auto(arch, "rocm-gfx1200", speed_mode="faster") == fp16
        assert auto(arch, "rocm-gfx906", speed_mode="faster") == fp16
        assert auto(arch, "cuda-sm89", speed_mode="faster") == fp32
        assert auto(arch, "cuda-sm75", speed_mode="finest") == fp32
        assert (
            resolve_precision("auto", "cuda", arch, False, gate=gate, backend="cuda-sm75") == fp32
        )


def test_committed_gate_turns_on_esrgan_fp16_only_on_turing():
    from localsr.core.inference import load_fp16_gate, resolve_precision

    fp16 = (torch.float16, True)
    fp32 = (torch.float32, False)
    table = load_fp16_gate()
    passed_off_apple = {
        backend
        for backend, entries in table.items()
        if backend != "mps-apple" and entries.get("ESRGAN", {}).get("passed") is True
    }
    assert passed_off_apple == {"cuda-sm75"}
    for arch in ("ESRGAN", "RealESRGAN"):
        assert resolve_precision("auto", "cuda", arch, True, backend="cuda-sm75") == fp16
        for backend in (
            "cuda-sm61",
            "cuda-sm70",
            "cuda-sm80",
            "cuda-sm86",
            "cuda-sm89",
            "cuda-sm90",
            "cuda-sm120",
            "rocm-gfx1200",
            "rocm-gfx906",
            "rocm-gfx1100",
        ):
            assert resolve_precision("auto", "cuda", arch, True, backend=backend) == fp32, backend
        for device in ("privateuseone", "xpu", "cpu"):
            assert resolve_precision("auto", device, arch, True) == fp32, device
        # Apple keeps its own decision, and Faster on ROCm is as before.
        assert resolve_precision("auto", "mps", arch, True) == fp16
        for backend in ("rocm-gfx1200", "rocm-gfx906"):
            assert (
                resolve_precision("auto", "cuda", arch, True, backend=backend, speed_mode="faster")
                == fp16
            )


def _fake_cuda(monkeypatch, *, hip, name="gfx1200", major=12, minor=0, index=0):
    import localsr.core.inference as inference

    seen = []

    def get_device_properties(device):
        seen.append(device)
        return SimpleNamespace(gcnArchName=name, major=major, minor=minor)

    monkeypatch.setattr(inference.torch.cuda, "get_device_properties", get_device_properties)
    monkeypatch.setattr(inference.torch.cuda, "current_device", lambda: index)
    monkeypatch.setattr(inference.torch.version, "hip", hip, raising=False)
    return seen


def test_fp16_backend_key_names_the_backend(monkeypatch):
    from localsr.core.inference import fp16_backend_key

    assert fp16_backend_key("mps") == "mps-apple"
    assert fp16_backend_key("cpu") is None
    assert fp16_backend_key("xpu") is None

    seen = _fake_cuda(monkeypatch, hip="6.4.1", name="gfx1200")
    assert fp16_backend_key("cuda") == "rocm-gfx1200"
    assert seen == [0]
    _fake_cuda(monkeypatch, hip="6.4.1", name="gfx90a:sramecc+:xnack-")
    assert fp16_backend_key("cuda") == "rocm-gfx90a"
    seen = _fake_cuda(monkeypatch, hip=None, major=8, minor=9, index=1)
    assert fp16_backend_key("cuda") == "cuda-sm89"
    assert seen == [1]
    assert fp16_backend_key("cuda", 3) == "cuda-sm89"
    assert seen == [1, 3]
    # A ROCm build that reports no usable gfx name has no backend key.
    _fake_cuda(monkeypatch, hip="6.4.1", name="")
    assert fp16_backend_key("cuda") is None


def test_auto_picks_fp16_on_a_rocm_card_with_an_entry(monkeypatch):
    import localsr.core.inference as inference
    from localsr.core.inference import AUTO_FP16_NOTE, InferenceEngine

    _fake_cuda(monkeypatch, hip="6.4.1", name="gfx1200")
    monkeypatch.setattr(inference, "load_fp16_gate", lambda: {"rocm-gfx1200": {"PULSE": _entry()}})
    monkeypatch.setattr(inference, "_apply_gpu_memory_limit", lambda _d, _s: None)
    fake = SimpleNamespace(type="cuda", index=0, __eq__=lambda s, o: True)
    monkeypatch.setattr(inference, "_resolve_torch_device", lambda _d: fake)

    class FakeModel(nn.Module):
        def to(self, *args, **kwargs):
            return self

        def eval(self):
            return self

    class FakeAdapter(DummyAdapter):
        def __init__(self, arch):
            super().__init__(4)
            self.model_info.architecture = arch
            self.model_info.half_supported = True

        def load(self, path, device, precision, **_kwargs):
            return FakeModel(), None

    adapter = FakeAdapter("PULSE")
    engine = InferenceEngine(adapter)
    _dev, precision = engine.load_model("pulse.pth", "cuda:0", "auto", adapter.model_info)
    assert precision == torch.float16
    notes = engine.take_notes()
    assert notes and AUTO_FP16_NOTE not in notes  # not the Apple wording
    other = FakeAdapter("SPAN")
    engine = InferenceEngine(other)
    _dev, precision = engine.load_model("span.pth", "cuda:0", "auto", other.model_info)
    assert precision == torch.float32
    assert engine.take_notes() == []


def _load_gate_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "fp16_gate.py"
    spec = importlib.util.spec_from_file_location("fp16_gate_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gate_script_keeps_the_shared_pass_bar_and_other_backends():
    import localsr.core.inference as inference

    script = _load_gate_script()
    assert script.PASS_PSNR_DB == inference.FP16_PASS_PSNR_DB == 45.0
    assert script.PASS_MAX_ABS_ERROR == inference.FP16_PASS_MAX_ABS_ERROR == 16
    assert script.PASS_SPEEDUP == inference.FP16_PASS_SPEEDUP == 1.15

    apple = {"SPAN": _entry()}
    merged = script.merge_backend_entry({"mps-apple": apple}, "rocm-gfx1200", {"PULSE": _entry()})
    assert merged == {"mps-apple": apple, "rocm-gfx1200": {"PULSE": _entry()}}
    # A re-run replaces only its own backend; a missing or odd file starts a fresh table.
    again = script.merge_backend_entry(merged, "rocm-gfx1200", {"SPAN": _entry()})
    assert again["rocm-gfx1200"] == {"SPAN": _entry()} and again["mps-apple"] == apple
    assert script.merge_backend_entry({}, "cuda-sm89", {}) == {"cuda-sm89": {}}
    assert script.merge_backend_entry([], "cuda-sm89", {}) == {"cuda-sm89": {}}


def test_realplksr_disables_mkldnn_only_on_x86_cpu(monkeypatch):
    import contextlib
    import platform

    import localsr.core.inference as inference
    from localsr.core.tiling import make_tile

    entered = []

    @contextlib.contextmanager
    def fake_flags(*, enabled=False, **_kwargs):
        entered.append(enabled)
        yield

    monkeypatch.setattr(inference.torch.backends.mkldnn, "flags", fake_flags)

    class ProbeModel(nn.Module):
        def forward(self, x):
            return x

    def run_launch(arch: str, machine: str, device_type: str):
        entered.clear()
        monkeypatch.setattr(platform, "machine", lambda: machine)
        adapter = DummyAdapter(1)
        adapter.model_info.architecture = arch
        engine = InferenceEngine(adapter)
        tile = make_tile(8, 8, 0, 0, 8, 8, 0, 1)
        tile_input = torch.zeros((3, 8, 8), dtype=torch.float32)
        if device_type == "cpu":
            device = torch.device("cpu")
        else:
            device = SimpleNamespace(type=device_type)
            orig_to = torch.Tensor.to
            monkeypatch.setattr(
                torch.Tensor,
                "to",
                lambda self, target=None, *a, **kw: (
                    self if target is device else orig_to(self, target, *a, **kw)
                ),
            )
        engine._launch_tile(
            tile_input, tile, adapter.model_info, device, torch.float32, ProbeModel(), 0, 0
        )
        return list(entered)

    for arch in ("RealPLKSR", "PLKSR"):
        assert run_launch(arch, "x86_64", "cpu") == [False]
        assert run_launch(arch, "AMD64", "cpu") == [False]
        assert run_launch(arch, "arm64", "cpu") == []
        assert run_launch(arch, "aarch64", "cpu") == []
        assert run_launch(arch, "x86_64", "cuda") == []
        assert run_launch(arch, "x86_64", "mps") == []

    assert run_launch("SPAN", "x86_64", "cpu") == []
    assert run_launch("NAFNet", "x86_64", "cpu") == []


@pytest.mark.parametrize("shape,expected_whole", [((3, 256, 512), 512), ((3, 32, 48), 48)])
def test_coreml_whole_frame_oom_retries_tiled_with_frame_none(shape, expected_whole):
    calls = []

    class WholeFrameModel(DummyModel):
        def whole_frame_shape(self, height, width, halo):
            return (height + 2 * halo, width + 2 * halo)

        def prepare_tiles(self, tile_size, halo, frame=None):
            calls.append((tile_size, halo, frame))
            if frame is not None:
                raise RuntimeError("Out of memory while preparing whole frame")

    class WholeFrameAdapter(DummyAdapter):
        def load(self, path, device, precision):
            return WholeFrameModel(self.scale).to(device).to(precision), None

    adapter = WholeFrameAdapter(2)
    engine = InferenceEngine(adapter)
    engine.load_model("dummy-whole", "cpu", "fp32", adapter.model_info)
    frame = torch.rand(shape)
    result = engine.process_frame(
        frame,
        adapter.model_info,
        128,
        8,
        threading.Event(),
        lambda *_: None,
        safe_memory=True,
        whole_frame=True,
    )
    h, w = shape[1], shape[2]
    assert calls == [(expected_whole, 8, (h, w)), (128, 8, None)]
    assert result.shape == (3, h * 2, w * 2)
    assert not any("Tile size reduced" in n for n in engine.notes)


def test_coreml_small_whole_frame_runs_initial_attempt():
    calls = []

    class WholeFrameModel(DummyModel):
        def whole_frame_shape(self, height, width, halo):
            return (height + 2 * halo, width + 2 * halo)

        def prepare_tiles(self, tile_size, halo, frame=None):
            calls.append((tile_size, halo, frame))

    class WholeFrameAdapter(DummyAdapter):
        def load(self, path, device, precision):
            return WholeFrameModel(self.scale).to(device).to(precision), None

    adapter = WholeFrameAdapter(2)
    engine = InferenceEngine(adapter)
    engine.load_model("dummy-whole-small", "cpu", "fp32", adapter.model_info)
    result = engine.process_frame(
        torch.rand((3, 32, 48)),
        adapter.model_info,
        128,
        8,
        threading.Event(),
        lambda *_: None,
        safe_memory=True,
        whole_frame=True,
    )
    assert calls == [(48, 8, (32, 48))]
    assert result.shape == (3, 64, 96)


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("unexpected coreml failure"),
        RuntimeError(
            "[metal] command buffer execution failed (kIOGPUCommandBufferCallbackErrorTimeout)"
        ),
    ],
)
def test_coreml_whole_frame_non_oom_is_not_retried(error):
    calls = []

    class WholeFrameModel(DummyModel):
        def whole_frame_shape(self, height, width, halo):
            return (height + 2 * halo, width + 2 * halo)

        def prepare_tiles(self, tile_size, halo, frame=None):
            calls.append((tile_size, halo, frame))
            raise error

    class WholeFrameAdapter(DummyAdapter):
        def load(self, path, device, precision):
            return WholeFrameModel(self.scale).to(device).to(precision), None

    adapter = WholeFrameAdapter(2)
    engine = InferenceEngine(adapter)
    engine.load_model("dummy-whole-err", "cpu", "fp32", adapter.model_info)
    with pytest.raises(RuntimeError) as exc_info:
        engine.process_frame(
            torch.rand((3, 128, 128)),
            adapter.model_info,
            128,
            8,
            threading.Event(),
            lambda *_: None,
            safe_memory=True,
            whole_frame=True,
        )
    assert exc_info.value is error
    assert calls == [(128, 8, (128, 128))]


@pytest.mark.parametrize(
    "error",
    [
        MemoryError("host memory exhausted"),
        RuntimeError(
            "[metal] command buffer execution failed (kIOGPUCommandBufferCallbackErrorOutOfMemory)"
        ),
    ],
)
@pytest.mark.parametrize("frame_mode", [True, False])
def test_inference_recovers_from_memory_error_and_metal_oom(error, frame_mode, tmp_path):
    from localsr.core.inference import _out_of_memory

    assert _out_of_memory(error)
    assert _out_of_memory(RuntimeError("Out of memory"))
    assert _out_of_memory(RuntimeError("not enough memory"))
    assert _out_of_memory(RuntimeError("unable to allocate"))
    assert not _out_of_memory(
        RuntimeError(
            "[metal] command buffer execution failed (kIOGPUCommandBufferCallbackErrorTimeout)"
        )
    )
    assert not _out_of_memory(RuntimeError("unrelated shape mismatch"))

    seen_tiles = []

    class FailOnceLargeTileModel(DummyModel):
        def forward(self, x):
            seen_tiles.append((x.shape[-2], x.shape[-1]))
            if max(x.shape[-2], x.shape[-1]) >= 128:
                raise error
            return super().forward(x)

    class FailOnceAdapter(DummyAdapter):
        def load(self, path, device, precision):
            return FailOnceLargeTileModel(self.scale).to(device).to(precision), None

    adapter = FailOnceAdapter(2)
    engine = InferenceEngine(adapter)
    tensor = torch.rand((3, 128, 128))
    if frame_mode:
        engine.load_model("dummy-oom", "cpu", "fp32", adapter.model_info)
        result = engine.process_frame(
            tensor,
            adapter.model_info,
            128,
            0,
            threading.Event(),
            lambda *_: None,
            safe_memory=True,
        )
        assert result.shape == (3, 256, 256)
    else:
        writer = engine.process_image(
            {"tensor": tensor},
            adapter.model_info,
            "dummy-oom",
            "cpu",
            "fp32",
            128,
            0,
            threading.Event(),
            lambda *_: None,
            safe_memory=True,
            temporary_directory=str(tmp_path),
        )
        try:
            assert writer.get_array().shape == (3, 256, 256)
        finally:
            writer.cleanup()
    assert seen_tiles[0] == (128, 128)
    assert any(max(h, w) == 64 for h, w in seen_tiles)


@pytest.mark.parametrize("dtype", [np.uint8, np.float32])
def test_chw_tile_core_is_written_by_a_threaded_torch_copy_with_the_same_bytes(dtype, monkeypatch):
    # Lane 403: the numpy CHW -> HWC scatter of a 4K float frame took ~30 ms in the
    # inference thread; torch's copy of the permuted view gives the same bytes in ~2 ms.
    from localsr.core import inference

    rng = np.random.default_rng(413)
    out_hwc = (rng.random((40, 50, 3)) * 200).astype(dtype)
    out_array = out_hwc.transpose(2, 0, 1)
    tile = SimpleNamespace(out_x=7, out_y=5, out_w=20, out_h=30)
    core = (rng.random((3, 30, 20)) * 255).astype(dtype)
    expected = out_hwc.copy()
    expected.transpose(2, 0, 1)[:, 5:35, 7:27] = core

    copies = []
    from_numpy = torch.from_numpy
    monkeypatch.setattr(torch, "from_numpy", lambda array: copies.append(1) or from_numpy(array))
    inference._write_tile_core(out_hwc, out_array, tile, core)
    assert out_hwc.tobytes() == expected.tobytes()
    assert copies


@pytest.mark.parametrize("float_output", [False, True])
def test_tiled_frame_bytes_match_the_model_output_after_the_tile_write(float_output):
    adapter = DummyAdapter(4)
    engine = InferenceEngine(adapter)
    engine.load_model("dummy-write", "cpu", "fp32", adapter.model_info)
    frame = torch.rand((3, 45, 70), generator=torch.Generator().manual_seed(5))
    result = engine.process_frame(
        frame,
        adapter.model_info,
        32,
        4,
        threading.Event(),
        lambda *_: None,
        safe_memory=False,
        float_output=float_output,
    )
    upscaled = torch.nn.functional.interpolate(frame[None], scale_factor=4, mode="nearest")[0]
    if float_output:
        expected = upscaled.numpy()
    else:
        expected = upscaled.clamp(0, 1).mul(255.0).round().to(torch.uint8).numpy()
    assert result.shape == expected.shape
    assert np.ascontiguousarray(result).tobytes() == np.ascontiguousarray(expected).tobytes()


# mps_usable(): the Intel Mac edition (PyTorch 2.2) never runs on MPS, even under Rosetta.
@pytest.mark.skipif(not mps_usable(), reason="needs a GPU device (MPS)")
def test_gpu_tiles_without_the_metal_hwc_kernel_come_back_interleaved_with_cpu_bytes(
    monkeypatch,
):
    # CUDA and ROCm have no HWC rounding kernel: they now permute on the device before the
    # copy back. MPS with its kernel turned off runs that same code on a real GPU here.
    from localsr.core import inference, mps_quantise

    monkeypatch.setenv(mps_quantise.DISABLE_ENV, "1")
    layouts = []
    write = inference._write_tile_core

    def watched(out_hwc, out_array, tile, core):
        layouts.append(core.transpose(1, 2, 0).flags.c_contiguous)
        return write(out_hwc, out_array, tile, core)

    monkeypatch.setattr(inference, "_write_tile_core", watched)
    frame = torch.rand((3, 72, 96), generator=torch.Generator().manual_seed(9))
    results = {}
    for device in ("cpu", "mps"):
        adapter = DummyAdapter(2)
        engine = InferenceEngine(adapter)
        engine.load_model(f"dummy-{device}", device, "fp32", adapter.model_info)
        layouts.clear()
        results[device] = engine.process_frame(
            frame, adapter.model_info, 32, 4, threading.Event(), lambda *_: None, safe_memory=False
        )
    assert len(layouts) > 1 and all(layouts)
    assert np.ascontiguousarray(results["mps"]).tobytes() == (
        np.ascontiguousarray(results["cpu"]).tobytes()
    )


def _oom_above_adapter(limit, forwards):
    class OomAboveModel(DummyModel):
        def forward(self, x):
            too_big = max(x.shape[-2], x.shape[-1]) > limit
            forwards.append("oom" if too_big else "ok")
            if too_big:
                raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
            return super().forward(x)

    class OomAboveAdapter(DummyAdapter):
        def load(self, path, device, precision):
            return OomAboveModel(self.scale).to(device).to(precision), None

    return OomAboveAdapter(2)


def test_video_tile_fallback_after_out_of_memory_is_kept_for_later_frames():
    from localsr.core.inference import TILE_FALLBACK_NOTE

    # Lane 403: every frame ran the failing tile size again, threw away its tiles and
    # cleared the caches (and the prepared backends) before falling back.
    forwards = []
    adapter = _oom_above_adapter(100, forwards)
    engine = InferenceEngine(adapter)
    engine.load_model("dummy-oom-video", "cpu", "fp32", adapter.model_info)
    frames = [
        torch.rand((3, 150, 150), generator=torch.Generator().manual_seed(i)) for i in range(3)
    ]
    per_frame = []
    for frame in frames:
        forwards.clear()
        result = engine.process_frame(
            frame, adapter.model_info, 128, 8, threading.Event(), lambda *_: None, safe_memory=False
        )
        expected = torch.nn.functional.interpolate(frame[None], scale_factor=2, mode="nearest")[0]
        assert np.array_equal(
            result, expected.clamp(0, 1).mul(255.0).round().to(torch.uint8).numpy()
        )
        per_frame.append(forwards.count("oom"))
    assert per_frame == [1, 0, 0]
    assert sum(note.startswith(TILE_FALLBACK_NOTE) for note in engine.notes) == 1

    # A new job (the model released and loaded again) starts from the requested size.
    engine.release_model()
    engine.load_model("dummy-oom-video", "cpu", "fp32", adapter.model_info)
    forwards.clear()
    engine.process_frame(
        frames[0], adapter.model_info, 128, 8, threading.Event(), lambda *_: None, safe_memory=False
    )
    assert forwards.count("oom") == 1


def test_video_auto_tile_size_is_decided_once_per_job(monkeypatch):
    # Lane 403: CUDA/ROCm re-read free VRAM on every frame; PyTorch's own cached blocks count
    # as used there, so frame 1 could drop from 256 to 192 px tiles and change seam bytes.
    from localsr.core import cuda_tuning

    decided = iter([64, 32, 32, 64, 32])
    calls = []

    def fake_select(architecture, requested, device=None, **kwargs):
        calls.append(requested)
        return next(decided)

    monkeypatch.setattr(cuda_tuning, "select_cuda_tile_size", fake_select)
    adapter = DummyAdapter(2)
    engine = InferenceEngine(adapter)
    engine.load_model("dummy-auto-tile", "cpu", "fp32", adapter.model_info)
    frame = torch.rand((3, 96, 96), generator=torch.Generator().manual_seed(1))
    sizes = []
    for _ in range(3):
        engine.process_frame(
            frame,
            adapter.model_info,
            128,
            4,
            threading.Event(),
            lambda done, total, size: sizes.append(size),
            safe_memory=False,
        )
    assert calls == [128]
    assert set(sizes) == {64}

    # A new job decides again.
    engine.release_model()
    engine.load_model("dummy-auto-tile", "cpu", "fp32", adapter.model_info)
    sizes.clear()
    engine.process_frame(
        frame,
        adapter.model_info,
        128,
        4,
        threading.Event(),
        lambda done, total, size: sizes.append(size),
        safe_memory=False,
    )
    assert calls == [128, 128] and set(sizes) == {32}


def _process_dummy_image(engine, adapter, work_dir, cancel, progress):
    return engine.process_image(
        {"tensor": torch.rand((3, 40, 40))},
        adapter.model_info,
        "dummy",
        "cpu",
        "fp32",
        12,
        3,
        cancel,
        progress,
        False,
        None,
        str(work_dir),
    )


def test_stop_mid_image_removes_the_output_memmap(tmp_path):
    # Stop raises InterruptedError (an OSError, not a RuntimeError): the full-size output
    # memmap must still be removed, not left for the 48 h stale sweep.
    adapter = DummyAdapter(2)
    cancel = threading.Event()
    with pytest.raises(InterruptedError):
        _process_dummy_image(
            InferenceEngine(adapter), adapter, tmp_path, cancel, lambda *_args: cancel.set()
        )
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_other_error_mid_image_removes_the_output_memmap(tmp_path):
    adapter = DummyAdapter(2)

    def boom(*_args):
        raise ValueError("boom")

    with pytest.raises(ValueError):
        _process_dummy_image(InferenceEngine(adapter), adapter, tmp_path, threading.Event(), boom)
    assert sorted(p.name for p in tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("scoped_active", "expected"),
    [(True, ("mps+coreml-auto", "float32")), (False, ("mps", "float16"))],
)
def test_scoped_core_ml_reports_the_backend_that_ran(scoped_active, expected):
    # A Compact model loaded for scoped Core ML runs on the Apple GPU's FP16 fast
    # fallback whenever the scope is off: the speed table must not call that Core ML / FP32.
    engine = InferenceEngine(DummyAdapter(2))
    runtime = SimpleNamespace(_scoped_active=scoped_active, fallback_fast_dtype=torch.float16)
    descriptor = SimpleNamespace(model=runtime, using_cpu_fallback=False)
    engine._loaded_models["compact.pth"] = (descriptor, torch.device("mps"), torch.float32)
    engine._loaded_backend_ids["compact.pth"] = "mps+coreml-auto"
    assert engine.backend_of("compact.pth") == expected
