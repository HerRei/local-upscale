from __future__ import annotations

from pathlib import Path

import torch
from diffusers.models.autoencoders.autoencoder_kandinsky6_sr import (
    Kandinsky6SRResnetBlock3D,
    Kandinsky6VAERMSNorm,
)
from diffusers.models.resnet import ResnetBlock2D
from torch.nn import functional as F

import localsr
from localsr.image_models.kandinsky_sr.engine import fuse_vae_group_norm_silu
from localsr.image_models.vosr.vae import ResidualBlock
from localsr.video_models.kandinsky_vsr.pipeline import conv3d_by_taps, fused_kvae_norms
from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.causal_inflation_lib import (
    causal_norm_silu_wrapper,
    mps_conv3d_as_conv2d,
)


def _device() -> torch.device:
    return torch.device("mps" if torch.backends.mps.is_available() else "cpu")


def test_vosr_norm_and_silu_fusion_preserves_residual(monkeypatch):
    assert Path(localsr.__file__).resolve().is_relative_to(Path(__file__).parents[1] / "src")
    print(f"localsr={localsr.__file__}")
    device = _device()
    generator = torch.Generator().manual_seed(19)
    layer = ResidualBlock(96, 96).to(device).eval().requires_grad_(False)
    with torch.no_grad():
        layer.norm1.gamma.copy_(torch.rand((96, 1, 1), generator=generator).to(device) + 0.5)
        layer.norm2.gamma.copy_(torch.rand((96, 1, 1), generator=generator).to(device) + 0.5)
    x = torch.randn((1, 96, 33, 35), generator=generator).to(device)
    x[:, :, 0, 0] = 0
    eager_silu = F.silu
    calls = []

    def record_silu(*args, **kwargs):
        calls.append(1)
        return eager_silu(*args, **kwargs)

    monkeypatch.setattr(F, "silu", record_silu)
    with torch.inference_mode():
        monkeypatch.setenv("LOCALSR_DISABLE_METAL_RMS_SILU", "1")
        reference = layer(x)
        assert len(calls) == 2
        calls.clear()
        monkeypatch.delenv("LOCALSR_DISABLE_METAL_RMS_SILU")
        result = layer(x)
    torch.testing.assert_close(result, reference, rtol=2e-5, atol=2e-6)
    assert len(calls) == (0 if device.type == "mps" else 2)


def test_vosr_vec4_path_matches_reference(monkeypatch):
    device = _device()
    generator = torch.Generator().manual_seed(23)
    layer = ResidualBlock(192, 192).to(device).eval().requires_grad_(False)
    with torch.no_grad():
        layer.norm1.gamma.copy_(torch.rand((192, 1, 1), generator=generator).to(device) + 0.5)
        layer.norm2.gamma.copy_(torch.rand((192, 1, 1), generator=generator).to(device) + 0.5)
    # 128*128 = 16384 pixels (divisible by 4) triggers the vec4 fp32 shader on MPS.
    x = torch.randn((1, 192, 128, 128), generator=generator).to(device)
    with torch.inference_mode():
        monkeypatch.setenv("LOCALSR_DISABLE_METAL_RMS_SILU", "1")
        reference = layer(x)
        monkeypatch.delenv("LOCALSR_DISABLE_METAL_RMS_SILU")
        result = layer(x)
    torch.testing.assert_close(result, reference, rtol=2e-5, atol=2e-6)


def test_flux_vae_group_norm_silu_fusion_preserves_output(monkeypatch):
    device = _device()
    dtype = torch.float16 if device.type == "mps" else torch.float32
    generator = torch.Generator().manual_seed(29)
    block = (
        ResnetBlock2D(
            in_channels=128,
            out_channels=128,
            temb_channels=None,
            groups=32,
            eps=1e-6,
            non_linearity="silu",
        )
        .to(device=device, dtype=dtype)
        .eval()
        .requires_grad_(False)
    )
    with torch.no_grad():
        for norm in (block.norm1, block.norm2):
            norm.weight.copy_((torch.rand(128, generator=generator) + 0.5).to(device, dtype))
            norm.bias.copy_((torch.randn(128, generator=generator) * 0.1).to(device, dtype))
    assert fuse_vae_group_norm_silu(block) == 1
    assert fuse_vae_group_norm_silu(block) == 0  # idempotent

    x = torch.randn((1, 128, 64, 64), generator=generator).to(device, dtype)
    eager_gn = F.group_norm
    calls = []

    def record_gn(*args, **kwargs):
        calls.append(1)
        return eager_gn(*args, **kwargs)

    monkeypatch.setattr(F, "group_norm", record_gn)
    with torch.inference_mode():
        monkeypatch.setenv("LOCALSR_DISABLE_METAL_GROUP_SILU", "1")
        reference = block(x, temb=None)
        assert len(calls) == 2
        calls.clear()
        monkeypatch.delenv("LOCALSR_DISABLE_METAL_GROUP_SILU")
        result = block(x, temb=None)
    tol = (5e-3, 5e-3) if dtype == torch.float16 else (2e-5, 2e-5)
    torch.testing.assert_close(result.float(), reference.float(), rtol=tol[0], atol=tol[1])
    assert len(calls) == (0 if device.type == "mps" else 2)


def test_seedvr2_5d_group_norm_silu_and_conv_taps(monkeypatch):
    device = _device()
    dtype = torch.bfloat16 if device.type == "mps" else torch.float32
    generator = torch.Generator().manual_seed(37)
    norm = torch.nn.GroupNorm(32, 128, eps=1e-6).to(device=device, dtype=dtype).eval()
    with torch.no_grad():
        norm.weight.copy_((torch.rand(128, generator=generator) + 0.5).to(device, dtype))
        norm.bias.copy_((torch.randn(128, generator=generator) * 0.1).to(device, dtype))
    act = torch.nn.SiLU()

    x_ncthw = torch.randn((1, 128, 5, 32, 32), generator=generator).to(device, dtype)
    # Also test BTCHW-strided 5D view (the exact layout returned by mps_conv3d_as_conv2d).
    x_btchw_view = x_ncthw.permute(0, 2, 1, 3, 4).contiguous().permute(0, 2, 1, 3, 4)
    assert not x_btchw_view.is_contiguous()

    with torch.inference_mode():
        monkeypatch.setenv("LOCALSR_DISABLE_METAL_GROUP_SILU", "1")
        ref = causal_norm_silu_wrapper(norm, act, x_ncthw)
        monkeypatch.delenv("LOCALSR_DISABLE_METAL_GROUP_SILU")
        monkeypatch.setenv("LOCALSR_ENABLE_SEEDVR2_METAL_GROUP", "1")
        out_ncthw = causal_norm_silu_wrapper(norm, act, x_ncthw)
        out_btchw = causal_norm_silu_wrapper(norm, act, x_btchw_view)

    tol = (2e-2, 4e-2) if dtype == torch.bfloat16 else (2e-5, 2e-5)
    torch.testing.assert_close(out_ncthw.float(), ref.float(), rtol=tol[0], atol=tol[1])
    torch.testing.assert_close(out_btchw.float(), ref.float(), rtol=tol[0], atol=tol[1])

    # Conv3d-as-Conv2d matches stock F.conv3d numerically on CPU/MPS.
    w = (torch.randn(64, 128, 3, 3, 3, generator=generator) * 0.05).to(device, dtype)
    b = (torch.randn(64, generator=generator) * 0.01).to(device, dtype)
    with torch.inference_mode():
        conv_taps = mps_conv3d_as_conv2d(x_ncthw, w, b, (1, 1, 1), (0, 1, 1))
        conv_ref = F.conv3d(x_ncthw, w, b, stride=(1, 1, 1), padding=(0, 1, 1))
    torch.testing.assert_close(conv_taps.float(), conv_ref.float(), rtol=tol[0], atol=tol[1])


def test_kvae_fused_norms_and_conv_taps_preserve_output(monkeypatch):
    device = _device()
    dtype = torch.bfloat16 if device.type == "mps" else torch.float32
    generator = torch.Generator().manual_seed(43)

    # 1. Strided single-frame 5D RMSNorm slice (as called by _spatial_norm_by_frame).
    rms = Kandinsky6VAERMSNorm(128).to(device=device, dtype=dtype).eval()
    with torch.no_grad():
        rms.gamma.copy_((torch.rand((128, 1, 1, 1), generator=generator) + 0.5).to(device, dtype))
    vol = torch.randn((1, 128, 4, 32, 32), generator=generator).to(device, dtype)
    frame_slice = vol[:, :, 1:2]
    assert not frame_slice.is_contiguous()

    with torch.inference_mode():
        ref_slice = rms(frame_slice)
        monkeypatch.setenv("LOCALSR_ENABLE_FUSED_KVAE_NORMS", "1")
        with fused_kvae_norms(rms, device):
            out_slice = rms(frame_slice)
    tol = (2e-2, 4e-2) if dtype == torch.bfloat16 else (2e-5, 2e-5)
    torch.testing.assert_close(out_slice.float(), ref_slice.float(), rtol=tol[0], atol=tol[1])

    # 2. Encoder ResnetBlock3D with fused RMSNorm + SiLU and copy-optimized Conv2d taps.
    block = Kandinsky6SRResnetBlock3D(64, 64).to(device=device, dtype=dtype).eval()
    x = torch.randn((1, 64, 4, 16, 16), generator=generator).to(device, dtype)
    with torch.inference_mode():
        monkeypatch.setenv("LOCALSR_DISABLE_TAPS_COPY_OPT", "1")
        with conv3d_by_taps(block, device, force=True):
            ref_block = block(x, block.make_cache())
        monkeypatch.delenv("LOCALSR_DISABLE_TAPS_COPY_OPT")
        with conv3d_by_taps(block, device, force=True):
            opt_taps_block = block(x, block.make_cache())
        # Copy-opt alone is bit-identical.
        assert torch.equal(opt_taps_block, ref_block)

        monkeypatch.setenv("LOCALSR_ENABLE_FUSED_KVAE_NORMS", "1")
        with fused_kvae_norms(block, device), conv3d_by_taps(block, device, force=True):
            fused_block = block(x, block.make_cache())
    torch.testing.assert_close(fused_block.float(), ref_block.float(), rtol=tol[0], atol=tol[1])


def test_fused_kvae_norms_off_by_default(monkeypatch):
    block = Kandinsky6SRResnetBlock3D(16, 16).eval()
    monkeypatch.delenv("LOCALSR_ENABLE_FUSED_KVAE_NORMS", raising=False)
    for backend in ("mps", "cuda"):
        with fused_kvae_norms(block, torch.device(backend)):
            assert "forward" not in block.__dict__
            assert "forward" not in block.norm1.__dict__
            assert "forward" not in block.norm2.__dict__

    monkeypatch.setenv("LOCALSR_ENABLE_FUSED_KVAE_NORMS", "0")
    for backend in ("mps", "cuda"):
        with fused_kvae_norms(block, torch.device(backend)):
            assert "forward" not in block.__dict__
            assert "forward" not in block.norm1.__dict__
            assert "forward" not in block.norm2.__dict__


def test_fused_kvae_norms_switch_patches_mps_and_cuda(monkeypatch):
    block = Kandinsky6SRResnetBlock3D(16, 16).eval()
    monkeypatch.setenv("LOCALSR_ENABLE_FUSED_KVAE_NORMS", "1")
    for backend in ("mps", "cuda"):
        with fused_kvae_norms(block, torch.device(backend)):
            assert "forward" in block.__dict__
            assert "forward" in block.norm1.__dict__
            assert "forward" in block.norm2.__dict__
        assert "forward" not in block.__dict__
        assert "forward" not in block.norm1.__dict__
        assert "forward" not in block.norm2.__dict__

    with fused_kvae_norms(block, torch.device("cpu")):
        assert "forward" not in block.__dict__
        assert "forward" not in block.norm1.__dict__
        assert "forward" not in block.norm2.__dict__
