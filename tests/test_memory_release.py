"""Regression tests for model memory release across engine, adapter, ONNX, and Core ML."""

from __future__ import annotations

import gc
import hashlib
import os
import time
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest
import spandrel.architectures.ESRGAN as E
import torch
from safetensors.torch import save_file

import localsr.core.coreml_runtime as coreml_runtime
import localsr.core.model_catalog as model_catalog
import localsr.core.onnx_runtime as onnx_runtime
from localsr.core import preparation
from localsr.core.coreml_runtime import NEURAL_ENGINE
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import ModelAdapter
from localsr.core.onnx_runtime import OnnxImageDescriptor, OnnxRoute
from localsr.image_models.birefnet import BiRefNet
from localsr.image_models.ddcolor import DDColor


@pytest.fixture
def settled_clock(monkeypatch):
    model_catalog._VERIFIED_FILE_HASHES.clear()
    real_ns = time.time_ns
    monkeypatch.setattr(model_catalog.time, "time_ns", lambda: real_ns() + 3600 * 10**9)
    yield
    model_catalog._VERIFIED_FILE_HASHES.clear()


def _save_esrgan_safetensors(path: Path) -> Path:
    torch.manual_seed(0)
    net = E.ESRGAN(in_nc=3, out_nc=3, num_filters=4, num_blocks=1, scale=2).eval()
    save_file(net.state_dict(), str(path))
    return path


def _save_ddcolor_pth(path: Path) -> Path:
    torch.manual_seed(0)
    net = DDColor(
        encoder_name="convnext-t",
        decoder_name="MultiScaleColorDecoder",
        num_input_channels=3,
        input_size=(64, 64),
        nf=32,
        num_output_channels=2,
        last_norm="Spectral",
        do_normalize=False,
        num_queries=8,
        num_scales=3,
        dec_layers=2,
        depths=(1, 1, 1, 1),
        dims=(16, 32, 64, 128),
        hidden_dim=16,
        nheads=4,
        dim_feedforward=32,
    ).eval()
    torch.save({"params": net.state_dict()}, path)
    return path


def _save_birefnet_safetensors(path: Path) -> Path:
    torch.manual_seed(0)
    net = BiRefNet(embed_dim=8, depths=(1, 1, 1, 1), heads=(1, 2, 4, 8), window_size=4).eval()
    save_file(net.state_dict(), str(path))
    return path


# ── Item 1: InferenceEngine.release_model drops ModelAdapter.parsed & clears cache ──


@pytest.mark.parametrize(
    "release_fn",
    [
        lambda engine, path: engine.release_model(path),
        lambda engine, _path: engine.release_model(),
        lambda engine, _path: engine.release_under_memory_pressure(),
        lambda engine, _path: engine.release_models_except(set()),
    ],
)
def test_release_model_drops_adapter_parsed_and_keeps_info_cache(
    tmp_path, monkeypatch, settled_clock, release_fn
):
    path = _save_esrgan_safetensors(tmp_path / "esrgan.safetensors")
    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    info1 = adapter.inspect(str(path))
    engine.load_model(str(path), "cpu", "fp32", info1)

    parsed_ref = weakref.ref(adapter.parsed)
    module_ref = weakref.ref(engine.active_model.model)

    release_fn(engine, str(path))
    gc.collect()

    assert adapter.parsed is None
    assert adapter.parsed_path is None
    assert parsed_ref() is None
    assert module_ref() is None

    # inspect()'s _info_cache still hits without deserializing the file again.
    monkeypatch.setattr(
        adapter.loader,
        "load_state_dict_from_file",
        lambda _p: (_ for _ in ()).throw(AssertionError("should not re-read checkpoint")),
    )
    info2 = adapter.inspect(str(path))
    assert info2 == info1


def test_release_model_of_older_path_keeps_newer_adapter_parsed(tmp_path):
    path_a = _save_esrgan_safetensors(tmp_path / "a.safetensors")
    path_b = _save_esrgan_safetensors(tmp_path / "b.safetensors")
    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    info_a = adapter.inspect(str(path_a))
    engine.load_model(str(path_a), "cpu", "fp32", info_a)
    info_b = adapter.inspect(str(path_b))
    engine.load_model(str(path_b), "cpu", "fp32", info_b)

    engine.release_model(str(path_a))
    assert adapter.parsed is not None
    assert adapter.parsed_path == os.path.abspath(str(path_b))

    parsed_b_ref = weakref.ref(adapter.parsed)
    engine.release_model(str(path_b))
    gc.collect()
    assert adapter.parsed is None
    assert parsed_b_ref() is None


def test_release_model_empties_device_cache(tmp_path, monkeypatch):
    import localsr.core.inference as inference

    path = _save_esrgan_safetensors(tmp_path / "esrgan.safetensors")
    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    info = adapter.inspect(str(path))

    cleared: list[str] = []
    monkeypatch.setattr(inference, "_clear_device_cache", lambda dev: cleared.append(dev.type))

    # Pretend the loaded entry sat on an accelerator device.
    engine.load_model(str(path), "cpu", "fp32", info)
    model, _dev, prec = engine._loaded_models[str(path)]
    engine._loaded_models[str(path)] = (model, SimpleNamespace(type="mps"), prec)

    engine.release_model(str(path))
    assert cleared == ["mps"]


@pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs an Apple GPU")
def test_release_model_drops_mps_weights_and_empties_mps_cache(tmp_path, monkeypatch):
    path = _save_esrgan_safetensors(tmp_path / "esrgan.safetensors")
    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False
    info = adapter.inspect(str(path))
    engine.load_model(str(path), "mps", "fp32", info)

    module_ref = weakref.ref(engine.active_model.model)
    empty_calls = 0
    real_empty = torch.mps.empty_cache

    def counted_empty():
        nonlocal empty_calls
        empty_calls += 1
        real_empty()

    monkeypatch.setattr(torch.mps, "empty_cache", counted_empty)
    engine.release_under_memory_pressure()
    gc.collect()

    assert adapter.parsed is None
    assert module_ref() is None
    assert empty_calls >= 1


# ── Item 2: ModelAdapter._read() must not deserialize checkpoints twice ──


def test_model_adapter_reads_ddcolor_and_birefnet_once(tmp_path, monkeypatch, settled_clock):
    import spandrel.__helpers.loader as spandrel_loader

    ddcolor_path = _save_ddcolor_pth(tmp_path / "ddcolor.pth")
    birefnet_path = _save_birefnet_safetensors(tmp_path / "birefnet.safetensors")
    esrgan_path = _save_esrgan_safetensors(tmp_path / "esrgan.safetensors")

    torch_reads = 0
    safetensors_reads = 0
    real_torch_load = spandrel_loader.torch.load
    real_st_load = spandrel_loader.load_file

    def counting_torch_load(*args, **kwargs):
        nonlocal torch_reads
        torch_reads += 1
        return real_torch_load(*args, **kwargs)

    def counting_st_load(*args, **kwargs):
        nonlocal safetensors_reads
        safetensors_reads += 1
        return real_st_load(*args, **kwargs)

    monkeypatch.setattr(spandrel_loader.torch, "load", counting_torch_load)
    monkeypatch.setattr(spandrel_loader, "load_file", counting_st_load)

    adapter = ModelAdapter(allow_unverified_checkpoints=True)
    info_dd = adapter.inspect(str(ddcolor_path))
    assert info_dd.architecture == "DDColor"
    adapter.load(str(ddcolor_path), torch.device("cpu"), torch.float32)
    assert torch_reads == 1

    info_br = adapter.inspect(str(birefnet_path))
    assert info_br.architecture == "BiRefNet"
    adapter.load(str(birefnet_path), torch.device("cpu"), torch.float32)
    assert safetensors_reads == 1

    info_es = adapter.inspect(str(esrgan_path))
    assert info_es.architecture == "ESRGAN"
    adapter.load(str(esrgan_path), torch.device("cpu"), torch.float32)
    assert safetensors_reads == 2

    # Release and re-inspect still hits _info_cache with 0 reads.
    adapter.release()
    assert adapter.inspect(str(ddcolor_path)) == info_dd
    assert adapter.inspect(str(birefnet_path)) == info_br
    assert torch_reads == 1
    assert safetensors_reads == 2


# ── Item 3: _OnnxImage drops duplicate/resident CPU copies after verdicts pass ──


def _tiny_span_descriptor():
    torch.manual_seed(0)
    net = torch.nn.Sequential(torch.nn.Conv2d(3, 12, 3, padding=1), torch.nn.PixelShuffle(2)).eval()
    import spandrel

    return spandrel.ImageModelDescriptor(
        net,
        state_dict=net.state_dict(),
        architecture=SimpleNamespace(name="SPAN"),
        purpose="SR",
        tags=[],
        supports_half=True,
        supports_bfloat16=True,
        scale=2,
        input_channels=3,
        output_channels=3,
        size_requirements=spandrel.SizeRequirements(minimum=8, multiple_of=8),
    )


def _track_export_copies(monkeypatch):
    """Weak references to every export copy _RawImage makes."""
    copies: list[weakref.ref] = []
    real_init = onnx_runtime._RawImage.__init__

    def tracking_init(self, descriptor):
        real_init(self, descriptor)
        copies.append(weakref.ref(self.model))

    monkeypatch.setattr(onnx_runtime._RawImage, "__init__", tracking_init)
    return copies


def test_onnx_image_frees_export_copy_after_each_export(monkeypatch):
    pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    copies = _track_export_copies(monkeypatch)

    converted = OnnxImageDescriptor(_tiny_span_descriptor(), provider="CPUExecutionProvider")
    # Building the descriptor makes no export copy.
    assert copies == []
    assert not hasattr(converted.model, "source")

    out = converted(torch.rand(1, 3, 8, 8))
    assert out.shape == (1, 3, 16, 16)
    gc.collect()
    assert len(copies) == 1
    assert copies[0]() is None
    # A new shape exports again from the one resident model, then frees that copy too.
    out2 = converted(torch.rand(1, 3, 16, 16))
    assert out2.shape == (1, 3, 32, 32)
    gc.collect()
    assert len(copies) == 2
    assert all(ref() is None for ref in copies)


def test_onnx_image_from_checkpoint_keeps_one_cpu_copy_of_the_weights(
    tmp_path, monkeypatch, settled_clock
):
    pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    copies = _track_export_copies(monkeypatch)

    monkeypatch.setenv("LOCALSR_ONNX_GATE_CACHE", str(tmp_path / "gate"))
    monkeypatch.setitem(
        onnx_runtime.ROUTE_CONFIGS,
        "CPUExecutionProvider",
        (("default", {}, "all"),),
    )
    monkeypatch.setattr(onnx_runtime._OnnxImage, "_gated", property(lambda self: True))

    ckpt = _save_esrgan_safetensors(tmp_path / "esrgan.safetensors")
    adapter = ModelAdapter()
    adapter.inspect(str(ckpt))
    route = OnnxRoute(
        provider="CPUExecutionProvider",
        device="test-gpu:0",
        identity="test-gpu:0",
        persist=True,
        kind="GPU",
    )
    loaded, _ = adapter.load(str(ckpt), torch.device("cpu"), torch.float32, onnx_route=route)

    image = torch.linspace(0, 1, 3 * 16 * 16).reshape(1, 3, 16, 16)
    out = loaded(image)
    assert out.shape == (1, 3, 32, 32)
    assert loaded.execution_verified
    gc.collect()
    assert copies and all(ref() is None for ref in copies)

    # Every parameter storage the job still holds: the reference model, which is also the
    # adapter's parsed model. No second copy.
    holders = [loaded.model.reference_model, adapter.parsed.model]
    storages = {p.data_ptr() for holder in holders for p in holder.parameters()}
    assert len(storages) == sum(1 for _ in loaded.model.reference_model.parameters())

    # Releasing the adapter's reference leaves the route working (it keeps its own).
    adapter.release_parsed()
    edge_tile = torch.linspace(0, 1, 3 * 16 * 8).reshape(1, 3, 16, 8)
    assert loaded(edge_tile).shape == (1, 3, 32, 16)


# ── Item 4: _CoreMLImage keeps fallback on CPU unless needed, empties MPS after gate ──


class _CompiledProgram:
    """Stands in for the compiled program's folder: everything inside "exists"."""

    def __truediv__(self, _name):
        return SimpleNamespace(exists=lambda: True)


class _FakeProgram:
    stores: dict = {}

    def __init__(self, _root, _architecture, identity, shape):
        self.shape = shape
        self.key = (identity, shape)
        self.compiled = _CompiledProgram()
        self.verdicts = _FakeProgram.stores.setdefault(self.key, {})

    def verdict(self, unit):
        return self.verdicts.get(unit)

    def store_verdict(self, unit, verdict):
        self.verdicts[unit] = verdict

    def clear_timeouts(self, units):
        for unit in units:
            if self.verdicts.get(unit, {}).get("timed_out"):
                del self.verdicts[unit]

    def ensure_compiled(self, _source, _input_channels):
        pass


class _FakeRunner:
    def __init__(self, unit, reference, *, fail: bool = False):
        self.unit = unit
        self.reference = reference
        self.fail = fail

    def predict(self, inputs):
        if self.fail:
            raise RuntimeError("ANE failure")
        return {"restored": self.reference(torch.from_numpy(inputs["image"])).numpy()}


def _install_fake_coreml(monkeypatch, *, fail_predict: bool = False):
    _FakeProgram.stores = {}
    ref_net = _tiny_span_descriptor()

    def reference(image):
        with torch.no_grad():
            return ref_net.model(image)

    monkeypatch.setattr(coreml_runtime, "_Program", _FakeProgram)
    monkeypatch.setattr(
        coreml_runtime,
        "_load_compiled",
        lambda _path, unit: _FakeRunner(unit, reference, fail=fail_predict),
    )
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    preparation._abandoned.clear()
    return ref_net


@pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs an Apple GPU")
def test_coreml_cached_verdict_keeps_fallback_on_cpu_via_model_adapter(
    tmp_path, monkeypatch, settled_clock
):
    _install_fake_coreml(monkeypatch)
    ckpt = _save_esrgan_safetensors(tmp_path / "esrgan.safetensors")
    identity = hashlib.sha256(ckpt.read_bytes()).hexdigest()
    _FakeProgram.stores[(identity, (32, 32))] = {NEURAL_ENGINE: {"accepted": True}}

    adapter = ModelAdapter()
    adapter.inspect(str(ckpt))
    target_device = torch.device("mps")
    # Simulate ModelAdapter.load with Core ML active.
    loaded, _ = adapter.load(
        str(ckpt),
        target_device,
        torch.float32,
        coreml_units=(NEURAL_ENGINE,),
    )
    # Until Core ML is known good the fallback is the GPU reference.
    assert all(p.device.type == "mps" for p in loaded.model.fallback.parameters())
    loaded.prepare_tiles(16, 8)
    tile = torch.linspace(0, 1, 3 * 32 * 32).reshape(1, 3, 32, 32)
    out = loaded(tile)
    assert out.shape == (1, 3, 64, 64)
    assert all(p.device.type == "cpu" for p in loaded.model.fallback.parameters())


@pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs an Apple GPU")
def test_coreml_mps_gate_parks_fallback_to_cpu_empties_cache_and_recovers_on_failure(
    tmp_path, monkeypatch, settled_clock
):
    _FakeProgram.stores = {}
    ckpt = _save_esrgan_safetensors(tmp_path / "esrgan.safetensors")
    adapter = ModelAdapter()
    adapter.inspect(str(ckpt))
    loaded_ref_only = ModelAdapter()
    ref_desc, _ = loaded_ref_only.load(str(ckpt), torch.device("cpu"), torch.float32)

    def reference(image):
        with torch.no_grad():
            return ref_desc(image)

    fail_flag = {"fail": False}

    class SwitchRunner:
        def __init__(self, unit):
            self.unit = unit

        def predict(self, inputs):
            if fail_flag["fail"]:
                raise RuntimeError("ANE failure")
            return {"restored": reference(torch.from_numpy(inputs["image"])).numpy()}

    monkeypatch.setattr(coreml_runtime, "_Program", _FakeProgram)
    monkeypatch.setattr(coreml_runtime, "_load_compiled", lambda _path, unit: SwitchRunner(unit))
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    preparation._abandoned.clear()

    loaded, _ = adapter.load(
        str(ckpt),
        torch.device("mps"),
        torch.float32,
        coreml_units=(NEURAL_ENGINE,),
    )
    # The gate needs the GPU reference, so the fallback starts on the GPU.
    assert all(p.device.type == "mps" for p in loaded.model.fallback.parameters())

    empty_calls = 0
    real_empty = torch.mps.empty_cache

    def counted_empty():
        nonlocal empty_calls
        empty_calls += 1
        real_empty()

    monkeypatch.setattr(torch.mps, "empty_cache", counted_empty)

    loaded.prepare_tiles(16, 8)
    tile = torch.linspace(0, 1, 3 * 32 * 32).reshape(1, 3, 32, 32)
    out = loaded(tile)
    assert out.shape == (1, 3, 64, 64)
    assert empty_calls >= 1
    assert all(p.device.type == "cpu" for p in loaded.model.fallback.parameters())

    # Now Core ML fails -> fallback moves to MPS on demand and computes identical output.
    fail_flag["fail"] = True
    out_fb = loaded(tile)
    assert all(p.device.type == "mps" for p in loaded.model.fallback.parameters())
    torch.testing.assert_close(out_fb.cpu(), reference(tile), atol=1e-4, rtol=1e-4)

    # Oversized tile also routes through fallback cleanly.
    big_tile = torch.rand(1, 3, 64, 64)
    out_big = loaded(big_tile)
    torch.testing.assert_close(out_big.cpu(), reference(big_tile), atol=1e-4, rtol=1e-4)
