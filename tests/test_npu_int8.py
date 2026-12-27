"""The opt-in INT8 (W8A8) graph for PULSE on an Intel NPU (core/npu_int8.py)."""

import json
import os

import numpy as np
import pytest
import torch

from localsr.core import npu_int8, onnx_runtime
from localsr.core.gpu_guard import GATE_CACHE_ENV
from localsr.core.onnx_runtime import OnnxRoute
from localsr.image_models.pulse.arch import PULSE
from localsr.image_models.pulse.loader import PULSEArch

if os.environ.get("CI"):
    import importlib

    importlib.import_module("onnx")
    importlib.import_module("onnxruntime")
else:
    pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")


@pytest.fixture(autouse=True)
def gate_cache(monkeypatch, tmp_path):
    monkeypatch.setenv(GATE_CACHE_ENV, str(tmp_path))


def pulse_descriptor(seed=0, dim=8, blocks=2):
    torch.manual_seed(seed)
    model = PULSE(dim=dim, scale=4, n_blocks=blocks)
    with torch.no_grad():  # the init makes the head tiny; give the body a visible effect
        model.head[0].weight.mul_(300)
    return PULSEArch().load(model.state_dict())


def body_convs(model):
    return {
        f"/body/body.{i}/conv{j}/Conv": getattr(block, f"conv{j}")
        for i, block in enumerate(model.body)
        for j in (1, 2)
    }


def calibrate(model, image) -> dict:
    """Scales as NNCF would store them: per-tensor input (int8, or uint8 after the ReLU),
    per-channel weights."""
    convs, seen = body_convs(model), {}

    def hook(name):
        def record(module, inputs, output):
            seen[name] = inputs[0].abs().max()  # returns None: the output stays as it is

        return record

    hooks = [conv.register_forward_hook(hook(name)) for name, conv in convs.items()]
    with torch.no_grad():
        model(image)
    for registered in hooks:
        registered.remove()
    params = {}
    for name, conv in convs.items():
        unsigned = name.endswith("conv2/Conv")
        params[name] = {
            "input_scale": float(seen[name]) / (255 if unsigned else 127),
            "input_zero_point": 0,
            "input_dtype": "uint8" if unsigned else "int8",
            "weight_scale": (conv.weight.abs().amax(dim=(1, 2, 3)) / 127).tolist(),
        }
    return {"convs": params}


def fake_quant_reference(model, params, image):
    """PyTorch with the same rounding as ONNX QuantizeLinear (half to even, saturate)."""
    convs = body_convs(model)
    originals = {}

    def make(name, conv):
        entry = params["convs"][name]
        lo, hi = (0, 255) if entry["input_dtype"] == "uint8" else (-128, 127)
        w_scale = torch.tensor(entry["weight_scale"]).view(-1, 1, 1, 1)
        weight = torch.clamp(torch.round(conv.weight / w_scale), -128, 127) * w_scale

        def forward(x):
            s = entry["input_scale"]
            xq = torch.clamp(torch.round(x / s), lo, hi) * s
            return torch.nn.functional.conv2d(xq, weight, None, 1, 1)

        return forward

    for name, conv in convs.items():
        originals[name] = conv.forward
        conv.forward = make(name, conv)
    try:
        with torch.no_grad():
            return model(image).numpy()
    finally:
        for name, conv in convs.items():
            conv.forward = originals[name]


def export(desc, side=32) -> bytes:
    route = OnnxRoute("CPUExecutionProvider")
    return onnx_runtime._OnnxImage(desc, route)._export(torch.zeros(1, 3, side, side))


def test_the_int8_graph_computes_what_its_scales_say():
    import onnx
    import onnxruntime as ort

    desc = pulse_descriptor()
    image = torch.rand(1, 3, 32, 32)
    params = calibrate(desc.model, image)
    graph = export(desc)
    quantized = npu_int8.quantize_graph(graph, params)

    nodes = onnx.load_from_string(quantized).graph.node
    assert sum(n.op_type == "QuantizeLinear" for n in nodes) == 4  # one per body conv input
    # The pixel-facing convolutions (stem, Magic Kernel Sharp base, head) keep float inputs.
    producers = {o: n for n in nodes for o in n.output}
    for n in nodes:
        if n.op_type == "Conv" and "/body/" not in n.name:
            assert all(
                producers.get(i) is None or producers[i].op_type != "DequantizeLinear"
                for i in n.input
            ), n.name

    def run(g):
        # Evaluate the QDQ nodes directly instead of fusing to MLAS QLinearConv, whose x86
        # non-VNNI VPMADDUBSW kernel saturates 16-bit uint8*int8 sums on older Xeon runners.
        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
        return ort.InferenceSession(
            g, sess_options=options, providers=["CPUExecutionProvider"]
        ).run(None, {"image": image.numpy()})[0]

    got = run(quantized)
    want = fake_quant_reference(desc.model, params, image)
    assert np.max(np.abs(got - want)) < 1e-4
    # It is a real quantisation: different from the FP32 graph, but close to it.
    diff = np.abs(got - run(graph))
    assert 0 < diff.max() < 0.1


def test_a_graph_without_the_measured_convolutions_is_refused():
    desc = pulse_descriptor(blocks=2)
    params = calibrate(pulse_descriptor(blocks=3).model, torch.rand(1, 3, 16, 16))
    with pytest.raises(ValueError, match="lacks"):
        npu_int8.quantize_graph(export(desc, 16), params)


def test_the_int8_graph_is_opt_in_and_only_for_known_pulse_weights_on_intel_npu(monkeypatch):
    desc = pulse_descriptor()
    graph = export(desc, 16)
    params = calibrate(desc.model, torch.rand(1, 3, 16, 16))
    table = {"models": {npu_int8.weights_fingerprint(desc.model): params}}
    monkeypatch.setattr(npu_int8, "_table", lambda: table)

    monkeypatch.delenv(npu_int8.ENV, raising=False)
    assert npu_int8.maybe_quantize(graph, desc.model, "PULSE", "NPU") == (graph, False)
    monkeypatch.setenv(npu_int8.ENV, "1")
    assert npu_int8.maybe_quantize(graph, desc.model, "PULSE", "GPU") == (graph, False)
    assert npu_int8.maybe_quantize(graph, desc.model, "PULSE", "NPU", "QNNExecutionProvider") == (
        graph,
        False,
    )
    assert npu_int8.maybe_quantize(graph, desc.model, "SPAN", "NPU") == (graph, False)
    other = pulse_descriptor(seed=1)  # same layout, other weights: no scales
    assert npu_int8.maybe_quantize(graph, other.model, "PULSE", "NPU") == (graph, False)
    quantized, applied = npu_int8.maybe_quantize(graph, desc.model, "PULSE", "NPU")
    assert applied and quantized != graph


def test_the_npu_route_exports_the_int8_graph_until_its_check_rejects_it(monkeypatch):
    import onnx

    monkeypatch.setenv(npu_int8.ENV, "1")
    desc = pulse_descriptor()
    params = calibrate(desc.model, torch.rand(1, 3, 16, 16))
    monkeypatch.setattr(
        npu_int8, "_table", lambda: {"models": {npu_int8.weights_fingerprint(desc.model): params}}
    )
    route = OnnxRoute(
        "OpenVINOExecutionProvider", ep_device=object(), kind="NPU", identity="npu-test"
    )
    model = onnx_runtime._OnnxImage(desc, route)

    def quantizers(graph):
        return sum(n.op_type == "QuantizeLinear" for n in onnx.load_from_string(graph).graph.node)

    graph = model._export(torch.zeros(1, 3, 16, 16))
    assert quantizers(graph) == 4 and model.int8_graph
    key = model._verdict_key(onnx_runtime.hashlib.sha256(graph).hexdigest()[:24], "npu-fp16")
    model.verdicts.put(key, {"accepted": False, "reason": "psnr"})
    fp16 = model._export(torch.zeros(1, 3, 16, 16))
    assert quantizers(fp16) == 0 and not model.int8_graph

    qnn = onnx_runtime._OnnxImage(desc, OnnxRoute("QNNExecutionProvider", kind="NPU"))
    assert quantizers(qnn._export(torch.zeros(1, 3, 16, 16))) == 0 and not qnn.int8_graph

    monkeypatch.delenv(npu_int8.ENV)
    gpu = onnx_runtime._OnnxImage(desc, OnnxRoute("OpenVINOExecutionProvider", ep_device=object()))
    assert quantizers(gpu._export(torch.zeros(1, 3, 16, 16))) == 0


def test_the_shipped_scales_cover_photo_s_and_m_body_convolutions():
    table = json.loads(npu_int8.QPARAMS_PATH.read_text(encoding="utf-8"))
    by_name = {entry["name"]: entry for entry in table["models"].values()}
    assert set(by_name) == {
        "4xLocalSRPhoto_PULSE-64x8.safetensors",
        "4xLocalSRPhoto_PULSE-96x12.safetensors",
    }
    for name, (blocks, dim) in {
        "4xLocalSRPhoto_PULSE-64x8.safetensors": (8, 64),
        "4xLocalSRPhoto_PULSE-96x12.safetensors": (12, 96),
    }.items():
        convs = by_name[name]["convs"]
        assert set(convs) == {f"/body/body.{i}/conv{j}/Conv" for i in range(blocks) for j in (1, 2)}
        for conv, entry in convs.items():
            assert entry["input_scale"] > 0 and len(entry["weight_scale"]) == dim
            assert min(entry["weight_scale"]) > 0
            # conv2 reads a ReLU output: unsigned; conv1 reads the signed residual stream
            assert entry["input_dtype"] == ("uint8" if conv.endswith("conv2/Conv") else "int8")
