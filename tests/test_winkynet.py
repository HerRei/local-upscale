"""WinkyNet architecture, Spandrel loader, ONNX export, worker pipeline, and official parity."""

from __future__ import annotations

import base64
import io
import json
import math
import os
import threading
from pathlib import Path

import numpy as np
import pytest
import spandrel
import torch
from PIL import Image
from safetensors.torch import load_file, save_file

from localsr.core.coreml_runtime import COMPUTE_UNITS, coreml_units_for_checkpoint
from localsr.core.image_io import ImageManager
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import MODEL_REGISTRY, CheckpointSecurityError, ModelAdapter
from localsr.core.model_catalog import CATALOG_BY_ID
from localsr.core.onnx_runtime import NPU_MINIMUM_PSNR, _psnr, _test_pattern
from localsr.image_models.winkynet import WinkyNet
from localsr.worker import server as worker_server
from localsr.worker.server import WorkerServer

_OFFICIAL_ASSETS_ENV = os.environ.get("LOCALSR_WINKY_ASSETS_DIR", "").strip()
OFFICIAL_ASSETS_DIR = Path(_OFFICIAL_ASSETS_ENV) if _OFFICIAL_ASSETS_ENV else None


def _randomize_weights(network: WinkyNet, seed: int = 0) -> WinkyNet:
    torch.manual_seed(seed)
    with torch.no_grad():
        for parameter in network.parameters():
            parameter.normal_(0.0, 0.04)
    return network.eval()


def tiny_winkynet(
    *,
    dim: int = 16,
    blocks: int = 2,
    detail: int = 8,
    pre: int = 0,
    post: int = 1,
    scale: int = 4,
    fine: tuple[int, ...] = (8, 4),
    full: int = 0,
    fused: bool = True,
) -> WinkyNet:
    return _randomize_weights(
        WinkyNet(
            dim=dim,
            blocks=blocks,
            detail=detail,
            pre=pre,
            post=post,
            scale=scale,
            fine=fine,
            full=full,
            fused=fused,
        )
    )


@pytest.fixture(scope="module")
def checkpoints(tmp_path_factory):
    folder = tmp_path_factory.mktemp("winkynet")
    network = tiny_winkynet()
    state_dict = {key: value.contiguous() for key, value in network.state_dict().items()}
    pth = folder / "own-winkynet.pth"
    torch.save(state_dict, pth)
    safetensors_fp32 = folder / "own-winkynet-fp32.safetensors"
    save_file(state_dict, str(safetensors_fp32))
    safetensors_fp16 = folder / "own-winkynet-fp16.safetensors"
    save_file({key: value.half() for key, value in state_dict.items()}, str(safetensors_fp16))
    return network, pth, safetensors_fp32, safetensors_fp16


def test_spandrel_alone_does_not_know_winkynet_and_global_registry_stays_unchanged(checkpoints):
    network, _, _, _ = checkpoints
    with pytest.raises(spandrel.UnsupportedModelError):
        spandrel.ModelLoader().load_from_state_dict(network.state_dict())
    assert "WinkyNet" not in spandrel.MAIN_REGISTRY
    assert "WinkyNet" in MODEL_REGISTRY


@pytest.mark.parametrize(
    ("label", "config"),
    [
        (
            "fast_topology",
            {"dim": 32, "blocks": 3, "detail": 16, "pre": 0, "post": 1, "fine": (8, 4)},
        ),
        (
            "detailed_topology",
            {"dim": 48, "blocks": 4, "detail": 16, "pre": 1, "post": 2, "fine": (16, 8)},
        ),
        (
            "direct_tail_x2",
            {"dim": 16, "blocks": 2, "detail": 8, "pre": 1, "post": 1, "scale": 2, "fine": ()},
        ),
    ],
)
def test_detection_rebuilds_winkynet_topologies_and_supports_odd_dimensions(label, config):
    network = tiny_winkynet(**config)
    descriptor = spandrel.ModelLoader(registry=MODEL_REGISTRY).load_from_state_dict(
        network.state_dict()
    )
    scale = network.scale
    assert descriptor.architecture.id == "WinkyNet", label
    assert descriptor.scale == scale
    assert descriptor.purpose == "SR"
    assert descriptor.supports_half is True
    assert descriptor.supports_bfloat16 is True
    assert descriptor.input_channels == 3
    assert descriptor.output_channels == 3
    assert descriptor.size_requirements.minimum == 2
    assert descriptor.size_requirements.multiple_of == 2

    even = torch.rand(1, 3, 24, 28)
    odd = torch.rand(1, 3, 29, 33)
    with torch.no_grad():
        even_out = network(even)
        odd_out = network(odd)
        desc_even = descriptor.model.eval()(even)
        desc_odd = descriptor(odd)
    assert even_out.shape == (1, 3, 24 * scale, 28 * scale)
    assert odd_out.shape == (1, 3, 29 * scale, 33 * scale)
    assert desc_odd.shape == (1, 3, 29 * scale, 33 * scale)
    torch.testing.assert_close(desc_even, even_out, rtol=1e-5, atol=1e-6)


def test_unfused_to_fused_equivalence_and_idempotent_fuse_without_double_gain():
    unfused = tiny_winkynet(dim=16, blocks=2, detail=8, pre=1, post=1, fine=(8, 4), fused=False)
    assert unfused.gain == 4.0
    sample = torch.rand(1, 3, 18, 22)
    with torch.no_grad():
        expected = unfused(sample)

    unfused_state = {k: v.clone() for k, v in unfused.state_dict().items()}
    unfused.fuse()
    assert unfused.gain == 1.0
    fused_head = unfused.head.weight.detach().clone()
    # Calling fuse() again on an already-fused model must be a strict no-op (never re-multiply gain).
    unfused.fuse()
    torch.testing.assert_close(unfused.head.weight, fused_head, rtol=0, atol=0)

    with torch.no_grad():
        after_fuse = unfused(sample)
    torch.testing.assert_close(after_fuse, expected, rtol=1e-5, atol=2e-6)

    # Both WinkyNet.from_state_dict and Spandrel load must handle fused AND unfused state dicts.
    rebuilt_from_fused = WinkyNet.from_state_dict(unfused.state_dict())
    rebuilt_from_unfused = WinkyNet.from_state_dict(unfused_state)
    spandrel_from_unfused = spandrel.ModelLoader(registry=MODEL_REGISTRY).load_from_state_dict(
        unfused_state
    )
    with torch.no_grad():
        torch.testing.assert_close(rebuilt_from_fused(sample), after_fuse, rtol=0, atol=0)
        torch.testing.assert_close(rebuilt_from_unfused(sample), expected, rtol=1e-5, atol=2e-6)
        torch.testing.assert_close(
            spandrel_from_unfused.model.eval()(sample), expected, rtol=1e-5, atol=2e-6
        )


def test_fp32_and_fp16_state_dicts_and_precision_preserving_forward(checkpoints):
    network, pth, safetensors_fp32, safetensors_fp16 = checkpoints

    with pytest.raises(CheckpointSecurityError, match="blocks unverified"):
        ModelAdapter(allow_unverified_checkpoints=False).inspect(str(pth))

    for st_path in (safetensors_fp32, safetensors_fp16):
        info = ModelAdapter(allow_unverified_checkpoints=False).inspect(str(st_path))
        assert info.architecture == "WinkyNet"
        assert info.scale == 4
        assert info.in_channels == 3
        assert info.out_channels == 3
        assert info.half_supported is True
        assert info.tiling_supported is True
        assert info.size_requirements_min == 2
        assert info.size_requirements_mult == 2
        assert info.warnings == []

    # Core ML stays opt-in to allowlisted ANE architectures; WinkyNet skips Core ML with zero delay.
    assert "WinkyNet" not in COMPUTE_UNITS
    assert coreml_units_for_checkpoint("winky_v2_fast_x4", "WinkyNet") == ()
    assert coreml_units_for_checkpoint("winky_v2_detailed_x4", "WinkyNet") == ()

    sample = torch.rand(1, 3, 19, 23, dtype=torch.float32)
    net_fp16 = WinkyNet.from_state_dict(load_file(str(safetensors_fp16)))
    assert next(net_fp16.parameters()).dtype == torch.float16
    with torch.no_grad():
        out_fp32 = network(sample)
        out_fp16 = net_fp16(sample.half())
    assert out_fp32.dtype == torch.float32
    assert out_fp16.dtype == torch.float16
    assert out_fp16.shape == (1, 3, 76, 92)
    torch.testing.assert_close(out_fp16.float(), out_fp32, rtol=2e-2, atol=2e-2)

    if torch.backends.mps.is_available():
        adapter = ModelAdapter(allow_unverified_checkpoints=False)
        desc_mps32, _ = adapter.load(str(safetensors_fp32), torch.device("mps"), torch.float32)
        out_mps32 = desc_mps32(sample.to("mps")).cpu()
        assert out_mps32.shape == (1, 3, 76, 92)
        torch.testing.assert_close(out_mps32, out_fp32.clamp(0, 1), rtol=1e-4, atol=1e-4)

        adapter_half = ModelAdapter(allow_unverified_checkpoints=False)
        desc_mps16, _ = adapter_half.load(str(safetensors_fp32), torch.device("mps"), torch.float16)
        out_mps16 = desc_mps16(sample.to(device="mps", dtype=torch.float16)).cpu()
        assert out_mps16.dtype == torch.float16
        assert out_mps16.shape == (1, 3, 76, 92)


def test_onnx_export_parity_on_even_and_odd_shapes(checkpoints):
    if not os.environ.get("CI"):
        pytest.importorskip("onnx")
        pytest.importorskip("onnxruntime")
    from localsr.core.onnx_runtime import OnnxImageDescriptor

    _, _, safetensors_fp32, _ = checkpoints
    descriptor = spandrel.ModelLoader(registry=MODEL_REGISTRY).load_from_file(str(safetensors_fp32))
    descriptor.eval()
    converted = OnnxImageDescriptor(descriptor, provider="CPUExecutionProvider")

    for height, width in ((32, 32), (29, 33)):
        image = torch.rand(1, 3, height, width)
        expected = descriptor(image)
        actual = converted(image)
        assert actual.shape == (1, 3, height * 4, width * 4)
        np.testing.assert_allclose(actual.numpy(), expected.numpy(), atol=1e-5)
    assert converted.execution_verified


def test_winkynet_loads_on_the_npu_route(checkpoints, monkeypatch):
    """The engine hands WinkyNet to the NPU route. This checks the routing only; whether an NPU
    matches the CPU is decided by the first-tile check on the machine itself."""
    from localsr.core import inference
    from localsr.core.onnx_runtime import OnnxRoute

    _, _, safetensors_fp32, _ = checkpoints
    npu = OnnxRoute(
        "OpenVINOExecutionProvider", ep_device=object(), kind="NPU", label="Intel(R) AI Boost (NPU)"
    )
    monkeypatch.setattr(inference, "_onnx_route", lambda device: npu)
    loads = []

    class _Adapter:
        def load(self, path, device, precision, **kwargs):
            loads.append(kwargs.get("onnx_route"))
            return object(), None

    engine = InferenceEngine(_Adapter())
    messages = []
    engine.status_callback = messages.append
    monkeypatch.setattr(engine, "_attach_status", lambda model: None)
    info = ModelAdapter(allow_unverified_checkpoints=False).inspect(str(safetensors_fp32))
    engine.load_model(str(safetensors_fp32), "openvino:80d1", "fp32", info)
    assert loads == [npu]
    assert not any("does not run on" in message for message in messages)


def test_winkynet_fp16_clears_the_npu_bar_on_the_gate_pattern(checkpoints):
    """An NPU computes in FP16, so FP16 on the CPU must stay above the bar the NPU is held to."""
    network, _, _, safetensors_fp16 = checkpoints
    pattern = _test_pattern((1, 3, 64, 64))
    half = WinkyNet.from_state_dict(load_file(str(safetensors_fp16)))
    with torch.no_grad():
        expected = network(pattern).numpy()
        actual = half(pattern.half()).float().numpy()
    assert np.isfinite(actual).all()
    assert _psnr(actual, expected) >= NPU_MINIMUM_PSNR


def test_engine_tiled_rgba_odd_dimensions_and_worker_preview_patch(
    checkpoints, monkeypatch, tmp_path
):
    _, _, safetensors_fp32, _ = checkpoints
    path = str(safetensors_fp32)
    rng = np.random.default_rng(7)
    rgb = rng.integers(24, 232, (67, 83, 3), dtype=np.uint8)
    alpha = np.zeros((67, 83, 1), dtype=np.uint8)
    alpha[:, 40:, 0] = 255
    rgba = np.concatenate([rgb, alpha], axis=2)

    input_path = tmp_path / "odd_rgba.png"
    output_path = tmp_path / "odd_rgba_x4.png"
    Image.fromarray(rgba, mode="RGBA").save(input_path)

    adapter = ModelAdapter(allow_unverified_checkpoints=False)
    info = adapter.inspect(path)
    image_manager = ImageManager()
    loaded = image_manager.load(str(input_path))
    device_str = "mps" if torch.backends.mps.is_available() else "cpu"
    writer = InferenceEngine(adapter).process_image(
        img_data=loaded,
        model_info=info,
        model_path=path,
        device_str=device_str,
        precision_str="fp32",
        tile_size=64,
        halo=16,
        cancel_event=threading.Event(),
        progress_callback=lambda *_: None,
        safe_memory=False,
    )
    try:
        image_manager.save(writer, str(output_path), format="png", scale=4)
    finally:
        writer.cleanup()

    with Image.open(output_path) as saved:
        assert saved.mode == "RGBA"
        assert saved.size == (83 * 4, 67 * 4)
        saved_arr = np.asarray(saved)
        assert saved_arr[:, :120, 3].max() == 0
        assert saved_arr[:, 200:, 3].min() == 255

    # Worker patch preview crop using WinkyNet checkpoint.
    monkeypatch.setenv("LOCALSR_WORK_DIR", str(tmp_path / "work"))
    server = WorkerServer()
    server.model_adapter = ModelAdapter(allow_unverified_checkpoints=False)
    server.engine = InferenceEngine(server.model_adapter)
    sent: list = []
    monkeypatch.setattr(worker_server, "send_message", sent.append)
    server._run_patch(
        {
            "patch_id": "winky-p1",
            "slot": "a",
            "image_path": str(input_path),
            "frame_index": -1,
            "region": {"x": 8, "y": 6, "width": 48, "height": 44},
            "padding": 16,
            "stages": [
                {
                    "kind": "upscale",
                    "role": "primary",
                    "model_id": "winky_v2_fast_x4",
                    "model_path": path,
                }
            ],
            "output_scale": 4,
            "device": device_str,
            "precision": "fp32",
            "tile_size": 64,
            "halo": 16,
            "neural_engine": False,
            "safe_memory": False,
        }
    )
    messages = [json.loads(m.to_json()) for m in sent]
    done = [m for m in messages if m["type"] == "patch_stage" and m["data"]["state"] == "done"]
    assert len(done) == 1
    patch_png = base64.b64decode(done[0]["data"]["png_base64"])
    with Image.open(io.BytesIO(patch_png)) as patch_im:
        assert patch_im.size == (48 * 4, 44 * 4)


def test_catalog_pins_both_winky_v2_models():
    fast = CATALOG_BY_ID["winky_v2_fast_x4"]
    detailed = CATALOG_BY_ID["winky_v2_detailed_x4"]

    assert (fast.family, fast.variant) == ("winky_v2", "Small")
    assert (detailed.family, detailed.variant) == ("winky_v2", "Large")
    assert fast.architecture == detailed.architecture == "WinkyNet"
    assert fast.scale == detailed.scale == 4
    assert fast.recommended_halo == 32
    assert detailed.recommended_halo == 48
    assert fast.license_name == detailed.license_name == "Apache-2.0"
    assert fast.author == detailed.author == "WinkyUpscaler 2 by Luca Castelli / getwinky.me"
    assert fast.source_url == detailed.source_url == "https://github.com/zyromay/Winky"
    assert fast.commercial_use_status == detailed.commercial_use_status == "allowed"
    assert fast.preset_eligible is False and detailed.preset_eligible is False
    assert fast.size_bytes == 6_472_940
    assert fast.sha256 == "880dd0468dc697d01b96ba21b0956f4e19c5cf4b700640b698bdfc35bb89689f"
    assert detailed.size_bytes == 40_866_972
    assert detailed.sha256 == "fca51d75519d6b6650bdc26cc549805d29e6c6a1a63ad9909a53a052c814b231"


@pytest.mark.skipif(
    OFFICIAL_ASSETS_DIR is None
    or not (OFFICIAL_ASSETS_DIR / "WinkyUpscaler2-Fast_x4.safetensors").is_file()
    or not (OFFICIAL_ASSETS_DIR / "WinkyUpscaler2-Fast_x4_dynamic.onnx").is_file()
    or not (OFFICIAL_ASSETS_DIR / "WinkyUpscaler2-Detailed_x4.safetensors").is_file()
    or not (OFFICIAL_ASSETS_DIR / "WinkyUpscaler2-Detailed_x4_dynamic.onnx").is_file(),
    reason="set LOCALSR_WINKY_ASSETS_DIR to staged WinkyUpscaler2 release assets to verify parity",
)
@pytest.mark.parametrize(
    ("model_id", "tag"),
    [("winky_v2_fast_x4", "Fast"), ("winky_v2_detailed_x4", "Detailed")],
)
def test_official_safetensors_match_official_dynamic_onnx(model_id, tag):
    assert OFFICIAL_ASSETS_DIR is not None
    ort = pytest.importorskip("onnxruntime")
    st_path = OFFICIAL_ASSETS_DIR / f"WinkyUpscaler2-{tag}_x4.safetensors"
    ox_path = OFFICIAL_ASSETS_DIR / f"WinkyUpscaler2-{tag}_x4_dynamic.onnx"

    # ModelAdapter verifies the catalog SHA-256 and size_bytes automatically because filename matches.
    adapter = ModelAdapter(allow_unverified_checkpoints=False)
    info = adapter.inspect(str(st_path))
    assert info.architecture == "WinkyNet"
    assert info.filename == CATALOG_BY_ID[model_id].filename

    net = WinkyNet.from_state_dict(load_file(str(st_path)))
    torch.manual_seed(20261227)
    sample = torch.rand(1, 3, 128, 128, dtype=torch.float32)
    with torch.no_grad():
        pt_out = net(sample).numpy()

    ort.disable_telemetry_events()
    session = ort.InferenceSession(str(ox_path), providers=["CPUExecutionProvider"])
    ox_out = session.run(None, {"input": sample.numpy()})[0]

    max_diff = float(np.abs(pt_out - ox_out).max())
    mse = float(np.mean((np.clip(pt_out, 0, 1) - np.clip(ox_out, 0, 1)) ** 2))
    psnr = math.inf if mse == 0 else 10.0 * math.log10(1.0 / mse)
    assert max_diff < 1e-5, f"{tag} max_abs_diff={max_diff}"
    assert psnr >= 120.0, f"{tag} psnr={psnr}"
