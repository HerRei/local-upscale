"""Opt-in INT8 graphs for the Intel NPU (LocalSR Photo S and M, PULSE).

An Intel NPU 3720 runs an int8 x int8 convolution about twice as fast as an FP16 one. The
shipped NPU route hands it the FP32 ONNX export and the NPU computes it in FP16. With
LOCALSR_NPU_INT8=1 the route instead gets the same export with QuantizeLinear/DequantizeLinear
pairs on the body convolutions (W8A8): per-channel int8 weights and per-tensor int8 inputs, with
the scales NNCF found on 64 CC0 tiles (tools/int8_pulse). The stem, the head, the Magic Kernel
Sharp base, every residual add and the output stay FP16, which keeps the result at about 50 dB of
the FP16 route (the NPU's own bar is 45 dB, NPU_MINIMUM_PSNR, and the usual first-tile gate still
applies).

Measured on a Core Ultra 7 270K Plus (NPU 3720, driver 1.32), 320-pixel window, through ONNX
Runtime's OpenVINO plugin: Photo S 46.2 -> 36.4 ms (1.27x), Photo M 107.7 -> 68.7 ms (1.57x).
Photo XS gains 1.12x and Anime S has no scales, so they keep the FP16 graph.

The scales are keyed by a fingerprint of the weights (weights_fingerprint), not by file name, so
a retrained model never gets another model's scales.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

ENV = "LOCALSR_NPU_INT8"
QPARAMS_PATH = Path(__file__).with_name("npu_int8_qparams.json")


def enabled() -> bool:
    return os.environ.get(ENV) == "1"


def weights_fingerprint(module) -> str:
    """sha256 over the module's persistent tensors in key order (FP32 bytes)."""
    digest = hashlib.sha256()
    for key, value in sorted(module.state_dict().items()):
        digest.update(key.encode("utf-8"))
        digest.update(value.detach().cpu().float().contiguous().numpy().tobytes())
    return digest.hexdigest()


@functools.cache
def _table() -> dict:
    try:
        return json.loads(QPARAMS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.debug("NPU INT8 table unreadable", exc_info=True)
        return {}


def qparams_for(module, architecture: str) -> dict | None:
    if architecture != "PULSE":
        return None
    return _table().get("models", {}).get(weights_fingerprint(module))


def _base_name(name: str) -> str:
    """Node name without the export wrapper's module prefix ("/model/body/..." -> "/body/...")."""
    for marker in ("/body/", "/stem/", "/head/", "/base/"):
        index = name.find(marker)
        if index >= 0:
            return name[index:]
    return name


def quantize_graph(graph: bytes, params: dict) -> bytes:
    """Insert the W8A8 pairs of ``params`` into an FP32 PULSE export. Raises ValueError when
    the graph does not have every convolution the scales were measured on."""
    import onnx
    from onnx import helper, numpy_helper

    model = onnx.load_from_string(graph)
    inits = {init.name: init for init in model.graph.initializer}
    convs = {_base_name(node.name): node for node in model.graph.node if node.op_type == "Conv"}
    entries = params["convs"]
    missing = [name for name in entries if name not in convs]
    if missing:
        raise ValueError(f"graph lacks {len(missing)} convolutions, e.g. {missing[0]}")
    new_nodes: dict[str, list] = {}
    for name, entry in entries.items():
        node = convs[name]
        weight_name = node.input[1]
        if weight_name not in inits:
            raise ValueError(f"{name}: weight {weight_name} is not an initializer")
        weight = numpy_helper.to_array(inits[weight_name]).astype(np.float32)
        w_scale = np.asarray(entry["weight_scale"], np.float32)
        if w_scale.shape != (weight.shape[0],):
            raise ValueError(
                f"{name}: {w_scale.shape[0]} weight scales for {weight.shape[0]} channels"
            )
        q_weight = np.clip(np.round(weight / w_scale[:, None, None, None]), -128, 127).astype(
            np.int8
        )
        tag = name.strip("/").replace("/", "_")
        model.graph.initializer.extend(
            [
                numpy_helper.from_array(q_weight, f"{tag}_w_q"),
                numpy_helper.from_array(w_scale, f"{tag}_w_scale"),
                numpy_helper.from_array(np.zeros(weight.shape[0], np.int8), f"{tag}_w_zp"),
                numpy_helper.from_array(
                    np.asarray(entry["input_scale"], np.float32), f"{tag}_x_scale"
                ),
                numpy_helper.from_array(
                    np.asarray(
                        entry["input_zero_point"],
                        np.uint8 if entry["input_dtype"] == "uint8" else np.int8,
                    ),
                    f"{tag}_x_zp",
                ),
            ]
        )
        x = node.input[0]
        nodes = [
            helper.make_node(
                "QuantizeLinear",
                [x, f"{tag}_x_scale", f"{tag}_x_zp"],
                [f"{tag}_x_q"],
                name=f"{tag}_x_quantize",
            ),
            helper.make_node(
                "DequantizeLinear",
                [f"{tag}_x_q", f"{tag}_x_scale", f"{tag}_x_zp"],
                [f"{tag}_x_dq"],
                name=f"{tag}_x_dequantize",
            ),
            helper.make_node(
                "DequantizeLinear",
                [f"{tag}_w_q", f"{tag}_w_scale", f"{tag}_w_zp"],
                [f"{tag}_w_dq"],
                name=f"{tag}_w_dequantize",
                axis=0,
            ),
        ]
        node.input[0] = f"{tag}_x_dq"
        node.input[1] = f"{tag}_w_dq"
        new_nodes[node.name] = nodes
    # Keep the graph topologically sorted: each pair goes right before its convolution.
    ordered = []
    for node in model.graph.node:
        ordered.extend(new_nodes.get(node.name, ()))
        ordered.append(node)
    del model.graph.node[:]
    model.graph.node.extend(ordered)
    used = {name for node in model.graph.node for name in node.input}
    kept = [init for init in model.graph.initializer if init.name in used]
    del model.graph.initializer[:]
    model.graph.initializer.extend(kept)
    out = model.SerializeToString()
    onnx.checker.check_model(out)
    return out


def maybe_quantize(
    graph: bytes,
    module,
    architecture: str,
    route_kind: str,
    provider: str = "OpenVINOExecutionProvider",
) -> tuple[bytes, bool]:
    """The INT8 graph when the opt-in is on, the route is an Intel OpenVINO NPU and the model
    has scales; otherwise the graph unchanged. Returns (graph, quantized)."""
    if route_kind != "NPU" or provider != "OpenVINOExecutionProvider" or not enabled():
        return graph, False
    params = qparams_for(module, architecture)
    if params is None:
        return graph, False
    try:
        return quantize_graph(graph, params), True
    except (ValueError, KeyError) as error:
        logger.warning("NPU INT8 graph not built, keeping FP16: %s", error)
        return graph, False
