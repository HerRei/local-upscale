"""Kandinsky ImageSR 2.0 INT8 ConvRot (lane 400): the catalog entry, the loader of the official
INT8 ConvRot Safetensors, the INT8 layer's math and its automatic fallback, and the AMD-only,
resident-only admission. The INT8 kernels themselves need a ROCm GPU (measured on ddp's
RX 9060 XT); here the dequantized route and the route decisions run on the CPU."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import torch
import torch.nn.functional as F

from localsr.core import kandinsky_sr
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
from localsr.image_models.kandinsky_sr import engine as E
from localsr.image_models.kandinsky_sr.transformer import (
    KandinskyImageSRBakedTransformer,
    TransformerConfig,
)

GIB = 1024**3
TINY = TransformerConfig(
    time_dim=16, model_dim=32, ff_dim=64, num_visual_blocks=2, axes_dims=(4, 6, 6),
    baked_latent_size=8,
)  # fmt: skip
GROUP = 16  # a power of 4 that divides the tiny model's 32 and 64 features
INT8_ID = "kandinsky_imagesr_2_int8"


def int8_model():
    return PHOTO_CATALOG_BY_ID[INT8_ID]


def tiny_transformer(seed: int = 0) -> KandinskyImageSRBakedTransformer:
    torch.manual_seed(seed)
    model = KandinskyImageSRBakedTransformer(TINY)
    with torch.no_grad():
        for parameter in model.parameters():
            parameter.normal_(0.0, 0.05)
        for name, buffer in model.named_buffers():
            if "table" in name:
                buffer.normal_(0.0, 0.05)
    return model.eval()


def convrot_quantize(weight: torch.Tensor, group: int) -> tuple[torch.Tensor, torch.Tensor]:
    """What ComfyUI's converter stores: int8 codes of ``W @ H^T`` and one scale per row."""
    from localsr.image_models.kandinsky_sr.int8_convrot import hadamard

    out_features, in_features = weight.shape
    h = hadamard(group, "cpu", torch.float64)
    rotated = (weight.double().reshape(out_features, -1, group) @ h.T).reshape(weight.shape)
    scale = rotated.abs().amax(dim=1) / 127.0
    codes = (rotated / scale[:, None]).round().clamp(-127, 127).to(torch.int8)
    return codes, scale.float()


def tag(group: int, fmt: str = "int8_tensorwise") -> torch.Tensor:
    raw = json.dumps({"format": fmt, "convrot": True, "convrot_groupsize": group}).encode()
    return torch.tensor(list(raw), dtype=torch.uint8)


def config_metadata(config: TransformerConfig) -> dict[str, str]:
    return {
        "format": "pt",
        "kandinsky-imagesr.transformer_config": json.dumps(
            {
                "attention_type": "regular",
                "axes_dims": list(config.axes_dims),
                "baked_latent_size": config.baked_latent_size,
                "baked_timesteps": list(config.baked_timesteps),
                "baked_visual_modulation": True,
                "ff_dim": config.ff_dim,
                "in_visual_dim": config.in_visual_dim,
                "model_dim": config.model_dim,
                "num_visual_blocks": config.num_visual_blocks,
                "out_visual_dim": config.out_visual_dim,
                "patch_size": list(config.patch_size),
                "time_dim": config.time_dim,
                "visual_cond": False,
            }
        ),
    }


def write_tiny_int8(path, model, *, fmt="int8_tensorwise", metadata=None):
    """A file laid out like the official release: the visual blocks' linear weights as INT8
    ConvRot codes, scales and tags; every other tensor in BF16 or (tables) FP32."""
    from safetensors.torch import save_file

    linears = {
        name
        for name, module in model.named_modules()
        if isinstance(module, torch.nn.Linear)
        and name.startswith("visual_transformer_blocks.")
        and "modulation" not in name
    }
    tensors: dict[str, torch.Tensor] = {}
    dequantized: dict[str, torch.Tensor] = {}
    for name, tensor in model.state_dict().items():
        owner = name.rpartition(".")[0]
        if name.endswith(".weight") and owner in linears:
            codes, scale = convrot_quantize(tensor, GROUP)
            tensors[name] = codes
            tensors[f"{owner}.weight_scale"] = scale.reshape(-1, 1)
            tensors[f"{owner}.comfy_quant"] = tag(GROUP, fmt)
            dequantized[owner] = codes.float() * scale[:, None]
        elif E.keeps_fp32(name):
            tensors[name] = tensor.float().contiguous()
        else:
            tensors[name] = tensor.to(torch.bfloat16).contiguous()
    save_file(tensors, path, metadata=config_metadata(TINY) if metadata is None else metadata)
    return dequantized


# ----- catalog ------------------------------------------------------------------------------


def test_catalog_pins_the_official_int8_convrot_release():
    model = int8_model()
    transformer = next(file for file in model.files if file.role == "transformer")
    assert transformer.filename == "Kandinsky-ImageSR-2.0-INT8-ConvRot.safetensors"
    assert transformer.size_bytes == 4_002_479_920
    assert transformer.sha256 == "0235bdb16fa3c6c1169975b247f70f52127ceecae76b58399955a2172ddaf084"
    assert transformer.download_url.startswith(
        "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-INT8-ConvRot/resolve/"
        "5e70a96166b13154cad9f773d1fc3d66a27f3946/"
    )
    assert any(file.role == "vae" for file in model.files)
    assert model.family == "kandinsky_imagesr_2" and model.engine_kind == "kandinsky_sr"
    assert model.quantized and model.gpu_only and model.scales == (1, 2, 4)
    assert {part.part: part.license_name for part in model.licenses} == {
        "transformer": "MIT",
        "vae": "Apache-2.0",
    }
    assert "5e70a96166b13154cad9f773d1fc3d66a27f3946/LICENSE" in model.licenses[0].url
    assert set(model.unsupported_backends) == {"mps", "cuda"}
    assert model.min_vram_gb == 16
    assert kandinsky_sr.resident_only(model)
    assert not kandinsky_sr.resident_only(PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"])


# ----- the INT8 layer -----------------------------------------------------------------------


def test_hadamard_is_the_orthogonal_regular_matrix_of_the_converter():
    from localsr.image_models.kandinsky_sr.int8_convrot import hadamard

    for size in (4, 16, 256):
        h = hadamard(size, "cpu", torch.float64)
        assert torch.allclose(h @ h.T, torch.eye(size, dtype=torch.float64), atol=1e-12)
        assert torch.allclose(h.abs(), torch.full_like(h, size**-0.5))
    for bad in (2, 8, 32, 100):
        with pytest.raises(ValueError, match="power of 4"):
            hadamard(bad, "cpu", torch.float32)


def test_int8_layer_matches_the_linear_it_was_quantized_from():
    from localsr.image_models.kandinsky_sr.int8_convrot import Int8ConvRotLinear, rotate

    torch.manual_seed(3)
    weight = torch.randn(48, 64) * 0.05
    bias = torch.randn(48) * 0.1
    codes, scale = convrot_quantize(weight, GROUP)
    layer = Int8ConvRotLinear(64, 48, GROUP)
    layer.qweight, layer.weight_scale = codes, scale
    layer.bias = torch.nn.Parameter(bias, requires_grad=False)
    x = torch.randn(5, 7, 64)
    out = layer(x)
    assert out.shape == (5, 7, 48) and out.dtype == torch.float32
    # Exactly the rotated product of the dequantized codes...
    exact = F.linear(rotate(x, GROUP), codes.float() * scale[:, None], bias)
    assert torch.allclose(out, exact, atol=1e-5)
    # ...which is the original linear up to the int8 rounding of the weight.
    original = F.linear(x, weight, bias)
    assert ((out - original).norm() / original.norm()) < 0.02


def test_int8_layer_refuses_a_group_that_does_not_divide_its_features():
    from localsr.image_models.kandinsky_sr.int8_convrot import Int8ConvRotLinear

    with pytest.raises(ValueError, match="does not divide"):
        Int8ConvRotLinear(40, 8, GROUP)


def test_int8_route_is_amd_only_and_can_be_switched_off(monkeypatch):
    from localsr.image_models.kandinsky_sr import int8_convrot

    monkeypatch.setattr(int8_convrot, "_route", {})
    assert int8_convrot.int8_route(torch.device("cpu"))[0] is False
    assert int8_convrot.int8_route(torch.device("mps"))[0] is False
    monkeypatch.setattr(torch.version, "hip", None)
    ok, reason = int8_convrot.int8_route(torch.device("cuda:0"))
    assert not ok and "AMD" in reason
    monkeypatch.setenv(int8_convrot.INT8_KERNELS_ENV, "0")
    monkeypatch.setattr(int8_convrot, "_route", {})
    ok, reason = int8_convrot.int8_route(torch.device("cuda:0"))
    assert not ok and int8_convrot.INT8_KERNELS_ENV in reason


def test_a_failing_int8_kernel_falls_back_to_the_dequantized_route(monkeypatch):
    from localsr.image_models.kandinsky_sr import int8_convrot

    torch.manual_seed(4)
    codes, scale = convrot_quantize(torch.randn(16, 32) * 0.05, GROUP)
    layer = int8_convrot.Int8ConvRotLinear(32, 16, GROUP)
    layer.qweight, layer.weight_scale = codes, scale
    x = torch.randn(3, 32, dtype=torch.bfloat16)
    device = str(x.device)
    monkeypatch.setattr(int8_convrot, "_route", {device: (True, "INT8 kernels")})
    calls = []

    def broken(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("hipErrorNoBinaryForGpu")

    monkeypatch.setattr(int8_convrot, "int8_linear", broken)
    out = layer(x)
    expected = F.linear(int8_convrot.rotate(x, GROUP), layer.dequantized(torch.bfloat16), None)
    assert len(calls) == 1 and torch.equal(out, expected)
    ok, reason = int8_convrot._route[device]
    assert not ok and "hipErrorNoBinaryForGpu" in reason
    layer(x)
    assert len(calls) == 1  # the route stays off for this device


# ----- the loader ---------------------------------------------------------------------------


def test_int8_loader_keeps_int8_layers_and_matches_the_dequantized_model(tmp_path):
    from localsr.image_models.kandinsky_sr.int8_convrot import Int8ConvRotLinear, rotate

    original = tiny_transformer(seed=11)
    path = tmp_path / "Kandinsky-ImageSR-2.0-INT8-ConvRot.safetensors"
    dequantized = write_tiny_int8(path, original)
    loaded = E.load_int8_convrot_transformer(path, torch.device("cpu"), torch.float32, config=TINY)
    layers = {name: m for name, m in loaded.named_modules() if isinstance(m, Int8ConvRotLinear)}
    assert len(layers) == 6 * TINY.num_visual_blocks
    assert all(layer.qweight.dtype == torch.int8 for layer in layers.values())
    assert all(layer.weight_scale.shape == (layer.out_features,) for layer in layers.values())
    assert loaded.state_dict()["time_embed_table"].dtype == torch.float32

    # The same model with dense linears holding the rotated dequantized weights, fed rotated
    # inputs, is what the INT8 layers compute.
    reference = tiny_transformer(seed=11)
    state = {
        name: (tensor.to(torch.bfloat16).float() if not E.keeps_fp32(name) else tensor)
        for name, tensor in original.state_dict().items()
    }
    reference.load_state_dict(state)
    for owner, weight in dequantized.items():
        linear = reference.get_submodule(owner)
        linear.weight.data = weight
        linear.forward = lambda x, lin=linear: F.linear(rotate(x, GROUP), lin.weight, lin.bias)
    latent = torch.randn(1, 1, 8, 8, 16)
    index = torch.tensor([5])
    assert torch.allclose(loaded(latent, index), reference(latent, index), atol=1e-4)


def test_load_bundle_reads_the_int8_file_and_refuses_streamed_plans(tmp_path, monkeypatch):
    from localsr.image_models.kandinsky_sr.lowmem import LowMemoryPlan

    path = tmp_path / "Kandinsky-ImageSR-2.0-INT8-ConvRot.safetensors"
    write_tiny_int8(path, tiny_transformer())
    seen = {}

    def fake_int8(p, device, dtype, **kwargs):
        seen["path"] = p
        return torch.nn.Identity()

    monkeypatch.setattr(E, "load_int8_convrot_transformer", fake_int8)
    monkeypatch.setattr(E, "load_gguf_transformer", lambda *a, **k: pytest.fail("not GGUF"))
    monkeypatch.setattr(E, "load_vae", lambda *a, **k: torch.nn.Identity())
    monkeypatch.setattr(E, "maybe_compile_kandinsky_imagesr", lambda pipeline: None)
    pipeline = E.load_bundle(
        path,
        tmp_path / "vae.safetensors",
        quantized=True,
        device=torch.device("cpu"),
        compute_dtype=torch.float32,
        vae_dtype=torch.float32,
    )
    assert seen["path"] == path and isinstance(pipeline, E.KandinskyImageSR)
    with pytest.raises(ValueError, match="stays resident"):
        E.load_bundle(
            path,
            tmp_path / "vae.safetensors",
            quantized=True,
            device=torch.device("meta"),
            compute_dtype=torch.float32,
            vae_dtype=torch.float32,
            plan=LowMemoryPlan(stream_blocks=True),
        )


def test_int8_loader_refuses_other_quantizations_and_other_models(tmp_path):
    path = tmp_path / "other.safetensors"
    write_tiny_int8(path, tiny_transformer(), fmt="float8_e4m3fn")
    with pytest.raises(ValueError, match="unsupported quantization"):
        E.load_int8_convrot_transformer(path, torch.device("cpu"), torch.float32, config=TINY)
    write_tiny_int8(path, tiny_transformer(), metadata={"format": "pt"})
    with pytest.raises(ValueError, match="not a Kandinsky ImageSR 2.0 INT8 ConvRot file"):
        E.load_int8_convrot_transformer(path, torch.device("cpu"), torch.float32, config=TINY)
    # The release's own configuration is not the tiny one.
    write_tiny_int8(path, tiny_transformer())
    with pytest.raises(ValueError, match="not a Kandinsky ImageSR 2.0 INT8 ConvRot file"):
        E.load_int8_convrot_transformer(path, torch.device("cpu"), torch.float32)


# ----- admission and plans ------------------------------------------------------------------


def test_int8_is_refused_on_macs_nvidia_and_the_cpu(monkeypatch):
    model = int8_model()
    with pytest.raises(
        kandinsky_sr.KandinskyRefused, match="supported AMD graphics cards with ROCm only"
    ):
        kandinsky_sr.admit(model, "mps", "auto", total_ram=64 * GIB, mps_free=40 * GIB)
    monkeypatch.setattr(torch.version, "hip", None)
    with pytest.raises(
        kandinsky_sr.KandinskyRefused, match="supported AMD graphics cards with ROCm only"
    ):
        kandinsky_sr.admit(
            model, "cuda:0", "auto", cuda_free=20 * GIB, cuda_total=24 * GIB, cuda_bf16=True
        )
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="too slow on the CPU"):
        kandinsky_sr.admit(model, "cpu", "auto", total_ram=64 * GIB)


def test_int8_runs_resident_on_a_sixteen_gigabyte_amd_card_and_never_streams(monkeypatch):
    model = int8_model()
    monkeypatch.setattr(torch.version, "hip", "7.2.53211")
    admitted = kandinsky_sr.admit(
        model,
        "cuda:0",
        "auto",
        cuda_free=15 * GIB,
        cuda_total=16 * GIB,
        cuda_bf16=True,
        ram_free=16 * GIB,
    )
    assert admitted.device == torch.device("cuda:0") and admitted.compute_dtype == torch.bfloat16
    choice = kandinsky_sr.choose_memory_plan(
        model, "cuda:0", 15 * GIB, "test", host_free=16 * GIB, compute_dtype="bf16"
    )
    assert choice.plan.is_resident and not choice.plan.stream_blocks
    # Q8 streams its blocks on 8 GB free; INT8 has no such plan and is refused.
    q8 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"]
    q8_choice = kandinsky_sr.choose_memory_plan(
        q8, "cuda:0", 6 * GIB, "test", host_free=16 * GIB, compute_dtype="bf16"
    )
    assert not q8_choice.plan.is_resident
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="free graphics memory"):
        kandinsky_sr.choose_memory_plan(
            model, "cuda:0", 6 * GIB, "test", host_free=16 * GIB, compute_dtype="bf16"
        )
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="16 GB of GPU memory"):
        kandinsky_sr.admit(
            model,
            "cuda:0",
            "auto",
            cuda_free=7 * GIB,
            cuda_total=8 * GIB,
            cuda_bf16=True,
            ram_free=16 * GIB,
        )
    admission = SimpleNamespace(device=torch.device("cuda:0"))
    assert kandinsky_sr.next_oom_step_down_plan(model, None, admission) is None


def test_preview_names_the_backend_for_macs_and_nvidia(monkeypatch):
    monkeypatch.setattr(kandinsky_sr, "runtime_issue", lambda: None)
    mac = kandinsky_sr.preview_photo_plans(
        "mps",
        model_ids=[INT8_ID],
        total_ram=32 * GIB,
        ram_free=20 * GIB,
        device_free=20 * GIB,
    )
    assert mac == [
        kandinsky_sr._preview_entry(INT8_ID, admitted=False, reason_code="unsupported_backend")
    ]
    monkeypatch.setattr(torch.version, "hip", None)
    nvidia = kandinsky_sr.preview_photo_plans(
        "cuda:0",
        model_ids=[INT8_ID],
        total_ram=32 * GIB,
        ram_free=20 * GIB,
        device_total=24 * GIB,
        device_free=20 * GIB,
    )
    assert nvidia[0]["reason_code"] == "unsupported_backend" and not nvidia[0]["admitted"]
