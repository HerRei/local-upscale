"""The face model through LocalSR's ONNX route: the same export the DirectML, OpenVINO and NPU
routes use for NAFNet, at the face model's 512 px crop and in blocks of crops."""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest
import torch
from safetensors.torch import save_file

pytest.importorskip("onnxruntime")
pytest.importorskip("onnx")


def _face_nafnet(path: Path):
    import spandrel
    import spandrel.architectures.NAFNet.__arch.NAFNet_arch as arch

    torch.manual_seed(1)
    net = arch.NAFNet(
        img_channel=3,
        width=8,
        middle_blk_num=1,
        enc_blk_nums=[1, 1, 1, 2],
        dec_blk_nums=[1, 1, 1, 1],
    )
    with torch.no_grad():
        for name, parameter in net.named_parameters():
            if name.endswith((".beta", ".gamma")):
                parameter.normal_(0, 0.2)
    save_file({k: v.contiguous() for k, v in net.state_dict().items()}, str(path))
    return spandrel.ModelLoader().load_from_file(str(path)).eval()


@pytest.mark.parametrize("batch", [1, 3])
def test_the_face_nafnet_exports_and_runs_on_onnx_runtime_like_pytorch(tmp_path, batch):
    import onnx
    import onnxruntime as ort

    from localsr.core.onnx_runtime import _RawImage

    descriptor = _face_nafnet(tmp_path / "face.safetensors")
    assert descriptor.architecture.name == "NAFNet" and descriptor.scale == 1
    raw = _RawImage(descriptor)
    sample = torch.rand(batch, 3, 512, 512)
    buffer = io.BytesIO()
    with torch.no_grad():
        torch.onnx.export(
            raw,
            (sample,),
            buffer,
            input_names=["image"],
            output_names=["restored"],
            opset_version=20,
            dynamo=False,
            external_data=False,
        )
    graph = buffer.getvalue()
    onnx.checker.check_model(graph)
    session = ort.InferenceSession(graph, providers=["CPUExecutionProvider"])
    got = session.run(None, {"image": sample.numpy()})[0]
    with torch.no_grad():
        want = raw(sample).numpy()
    assert got.shape == (batch, 3, 512, 512)
    assert np.abs(got - want).max() < 1e-3
