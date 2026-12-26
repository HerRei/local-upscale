"""ComfyUI INT8 ConvRot SeedVR2 checkpoints (Comfy-Org/SeedVR2, Apache-2.0).

The fixtures quantize like ComfyUI's converter: rotate each 256-wide input group
with a normalized regular Hadamard matrix, then store per-output-row int8 codes
and FP32 scales beside a ``<layer>.comfy_quant`` JSON tag.
"""

import json
import os
from collections import OrderedDict

import pytest
import torch
from safetensors.torch import save_file
from torch import nn

DEVICES = [
    "cpu",
    pytest.param(
        "mps",
        marks=pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs Metal"),
    ),
]
INT8_DIT = "seedvr2_3b_int8_convrot.safetensors"


def _vendor():
    os.environ.setdefault("SEEDVR2_OPTIMIZATIONS_LOGGED", "1")
    from localsr.video_models.seedvr2.vendor.core import model_loader
    from localsr.video_models.seedvr2.vendor.utils.debug import Debug

    return model_loader, Debug(enabled=False)


def _regular_hadamard(size: int) -> torch.Tensor:
    h4 = torch.tensor([[1, 1, 1, -1], [1, 1, -1, 1], [1, -1, 1, 1], [-1, 1, 1, 1]])
    matrix = h4.double()
    while matrix.shape[0] < size:
        matrix = torch.kron(matrix, h4.double())
    return matrix / size**0.5


def _comfy_quantize(weight: torch.Tensor, group: int = 256):
    out_features, in_features = weight.shape
    h = _regular_hadamard(group)
    rotated = (weight.double().reshape(out_features, -1, group) @ h.T).reshape(weight.shape)
    scale = (rotated.abs().amax(dim=1, keepdim=True) / 127.0).clamp_min(1e-30)
    codes = (rotated / scale).round().clamp(-128, 127).to(torch.int8)
    return codes, scale.float()


def _tag(config: dict) -> torch.Tensor:
    return torch.tensor(list(json.dumps(config).encode("utf-8")), dtype=torch.uint8)


def _tiny_dit() -> nn.Sequential:
    return nn.Sequential(
        OrderedDict(proj=nn.Linear(512, 96), act=nn.GELU(), plain=nn.Linear(96, 32))
    )


def _write_int8_checkpoint(path, reference: nn.Sequential, config: dict | None = None) -> None:
    codes, scale = _comfy_quantize(reference.proj.weight.detach())
    save_file(
        {
            "proj.weight": codes,
            "proj.weight_scale": scale,
            "proj.bias": reference.proj.bias.detach().half(),
            "proj.comfy_quant": _tag(
                config or {"format": "int8_tensorwise", "convrot": True, "convrot_groupsize": 256}
            ),
            "plain.weight": reference.plain.weight.detach().half(),
            "plain.bias": reference.plain.bias.detach().half(),
            "positive_conditioning": torch.zeros(2, 8, dtype=torch.bfloat16),
        },
        str(path),
    )


def _relative_error(actual: torch.Tensor, expected: torch.Tensor) -> float:
    return float((actual.float() - expected.float()).norm() / expected.float().norm())


@pytest.mark.parametrize("device", DEVICES)
def test_comfy_int8_convrot_checkpoint_loads_and_matches_float_weights(tmp_path, device):
    model_loader, debug = _vendor()
    torch.manual_seed(0)
    reference = _tiny_dit()
    path = tmp_path / INT8_DIT
    _write_int8_checkpoint(path, reference)
    with torch.device("meta"):
        model = _tiny_dit()

    model = model_loader._load_model_weights(
        model, str(path), torch.device(device), True, "DiT", "", debug
    )

    # The codes stay int8 in memory instead of being read as float weights.
    assert type(model.proj).__name__ == "Int8ConvRotLinear"
    assert model.proj.weight.dtype == torch.int8
    assert model.proj.weight_scale.dtype == torch.float32
    x = torch.randn(7, 512)
    with torch.no_grad():
        expected = reference(x)
        actual = model.to(torch.float32)(x.to(device)).cpu()
    assert torch.isfinite(actual).all()
    assert _relative_error(actual, expected) < 0.02


def test_unknown_comfy_quant_format_fails_at_load(tmp_path):
    model_loader, debug = _vendor()
    reference = _tiny_dit()
    path = tmp_path / INT8_DIT
    _write_int8_checkpoint(path, reference, {"format": "float8_e4m3fn"})
    with torch.device("meta"):
        model = _tiny_dit()
    with pytest.raises(ValueError, match="Only ComfyUI INT8 ConvRot"):
        model_loader._load_model_weights(
            model, str(path), torch.device("cpu"), True, "DiT", "", debug
        )


@pytest.mark.parametrize("rows", [5, 45, 64])
def test_int8_gemm_route_matches_dequantized_linear(rows):
    from localsr.video_models.seedvr2.int8_convrot import Int8ConvRotLinear, int8_convrot_linear

    torch.manual_seed(1)
    weight = torch.randn(64, 512) * 0.05
    codes, scale = _comfy_quantize(weight)
    layer = Int8ConvRotLinear(512, 64, True, 256)
    layer.weight.copy_(codes)
    layer.weight_scale.copy_(scale)
    layer.bias.data.normal_()
    x = torch.randn(rows, 512)
    # Activations beyond FP16 range must survive the rotation (ComfyUI issue 17014
    # traced SeedVR2 modulation outputs near 94k).
    x[0] *= 4e5
    expected = torch.nn.functional.linear(x, layer.dequantize(torch.float32), layer.bias)
    actual = int8_convrot_linear(
        x, layer.weight, layer.weight_scale, layer.bias, 256, torch.float32
    )
    assert torch.isfinite(actual).all()
    for row in range(rows):
        assert _relative_error(actual[row], expected[row]) < 0.03


def test_dequantized_route_follows_the_activation_dtype():
    from localsr.video_models.seedvr2.int8_convrot import Int8ConvRotLinear

    codes, scale = _comfy_quantize(torch.randn(32, 256) * 0.05)
    layer = Int8ConvRotLinear(256, 32, False, 256)
    layer.weight.copy_(codes)
    layer.weight_scale.copy_(scale)
    assert layer(torch.randn(3, 256, dtype=torch.bfloat16)).dtype == torch.bfloat16


def test_int8_gemm_probe_is_limited_to_nvidia_turing_and_newer(monkeypatch):
    from localsr.video_models.seedvr2 import int8_convrot

    monkeypatch.delenv(int8_convrot.INT8_MM_ENV, raising=False)
    monkeypatch.setattr(torch.version, "hip", None)
    capability = {"value": (7, 5)}
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _device: capability["value"])
    cuda = torch.device("cuda:0")
    assert not int8_convrot.int8_mm_eligible(cuda)
    monkeypatch.setenv(int8_convrot.INT8_MM_ENV, "1")
    assert int8_convrot.int8_mm_eligible(cuda)
    capability["value"] = (7, 0)
    assert not int8_convrot.int8_mm_eligible(cuda)
    capability["value"] = (8, 9)
    monkeypatch.setenv(int8_convrot.INT8_MM_ENV, "0")
    assert not int8_convrot.int8_mm_eligible(cuda)
    monkeypatch.delenv(int8_convrot.INT8_MM_ENV)
    assert not int8_convrot.int8_mm_eligible(torch.device("mps"))
    assert not int8_convrot.int8_mm_eligible(torch.device("cpu"))
    # INT8 GEMM is currently scoped to NVIDIA CUDA.
    monkeypatch.setattr(torch.version, "hip", "7.2")
    assert not int8_convrot.int8_mm_eligible(cuda)
    monkeypatch.setenv(int8_convrot.INT8_MM_ENV, "1")
    assert not int8_convrot.int8_mm_eligible(cuda)


def test_mps_precision_pass_keeps_int8_codes_and_fp32_scales():
    from localsr.video_models.seedvr2.int8_convrot import Int8ConvRotLinear
    from localsr.video_models.seedvr2.vendor.optimization.compatibility import CompatibleDiT
    from localsr.video_models.seedvr2.vendor.utils.debug import Debug

    model = nn.Sequential(OrderedDict(proj=Int8ConvRotLinear(256, 32, True, 256)))
    model.proj.weight_scale.fill_(1 / 3)
    CompatibleDiT(model, Debug(enabled=False), torch.bfloat16, device=torch.device("mps"))
    assert model.proj.weight.dtype == torch.int8
    assert model.proj.weight_scale.dtype == torch.float32
    assert model.proj.bias.dtype == torch.bfloat16


def test_int8_checkpoint_is_not_doubled_for_fp32_dit_memory_plan(monkeypatch, tmp_path):
    from localsr.core import cuda_precision
    from localsr.video_models.seedvr2 import engine

    checkpoint = tmp_path / INT8_DIT
    save_file(
        {
            "codes": torch.zeros(4096, dtype=torch.int8),
            "dense": torch.zeros(32, dtype=torch.float16),
        },
        str(checkpoint),
    )
    monkeypatch.delenv(cuda_precision.NON_NATIVE_BF16_ENV, raising=False)
    monkeypatch.delenv("LSR_SEEDVR2_CUDA_MEMORY_PLAN", raising=False)
    monkeypatch.setattr(torch.version, "hip", None)
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _selected: (7, 5))
    monkeypatch.setattr(cuda_precision, "cuda_supports_native_bf16", lambda _selected, **_kw: False)
    monkeypatch.setattr(engine, "read_memory", lambda _device: {"device_free_memory": 15 * 2**30})
    monkeypatch.setattr(engine, "load_text_embeddings", lambda *args: {})
    monkeypatch.setattr(engine, "prepare_runner", lambda **_kwargs: (object(), {}))
    planned = {}
    real_plan = engine.seed_memory_plan

    def capture_plan(*args, **kwargs):
        planned["dit_bytes"] = kwargs["dit_bytes"]
        return real_plan(*args, **kwargs)

    monkeypatch.setattr(engine, "seed_memory_plan", capture_plan)
    loaded = engine.SeedVR2Engine(
        str(tmp_path), "cuda:0", "fp16", total_frames=33, output_size=(704, 576)
    )
    assert loaded.ctx["compute_dtype"] == torch.float32
    # INT8 codes stay int8 under FP32 compute; only FP16/FP8 storage is widened.
    assert planned["dit_bytes"] == checkpoint.stat().st_size + 64


def test_catalog_q4_can_opt_into_local_int8_checkpoint_only_when_resident(monkeypatch, tmp_path):
    from localsr.core import cuda_precision
    from localsr.video_models.seedvr2 import engine, int8_convrot

    q4 = tmp_path / "seedvr2_ema_3b-Q4_K_M.gguf"
    q4.write_bytes(b"q4")
    # Real Q4 (~2.13 GiB) and INT8 (~3.33 GiB FP32-widened) checkpoint sizes so tight-VRAM
    # residency checks run above SeedVR2's scaled live GPU admission floor (3.5 GB at 704x576).
    os.truncate(q4, 2_285_000_000)
    int8 = tmp_path / "seedvr2_3b_old_int8_convrot.safetensors"
    save_file({"codes": torch.zeros(4096, dtype=torch.int8)}, str(int8))
    monkeypatch.setattr(torch.version, "hip", None)
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _selected: (7, 5))
    monkeypatch.setattr(cuda_precision, "cuda_supports_native_bf16", lambda _selected, **_kw: False)
    monkeypatch.setattr(int8_convrot, "fp32_checkpoint_bytes", lambda _path: 3_580_000_000)
    free = 15 * 2**30
    monkeypatch.setattr(engine, "read_memory", lambda _device: {"device_free_memory": free})
    monkeypatch.setattr(engine, "load_text_embeddings", lambda *args: {})
    monkeypatch.setattr(engine, "prepare_runner", lambda **_kwargs: (object(), {}))
    monkeypatch.setattr(int8_convrot, "int8_mm_available", lambda _device: True)

    def build():
        return engine.SeedVR2Engine(
            str(tmp_path),
            "cuda:0",
            "fp16",
            model_id="seedvr2_3b_q4",
            total_frames=33,
            output_size=(704, 576),
        )

    monkeypatch.delenv(int8_convrot.INT8_MM_ENV, raising=False)
    assert build().dit_model == q4.name
    monkeypatch.setenv(int8_convrot.INT8_MM_ENV, "1")
    selected = build()
    assert selected.dit_model == int8.name
    assert not selected.ctx["dit_fp16_gemm"]
    assert selected.max_temporal_window == 33
    free = int(6.5 * 2**30)
    selected = build()
    assert selected.dit_model == q4.name and selected.max_temporal_window == 5
    free = 3 * 2**30
    with pytest.raises(RuntimeError, match="3.5 GB of free GPU memory"):
        build()
    free = 15 * 2**30
    monkeypatch.setattr(int8_convrot, "int8_mm_available", lambda _device: False)
    assert build().dit_model == q4.name
