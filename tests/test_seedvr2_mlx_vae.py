"""Tests for SeedVR2 MLX VAE gating, deduplicated causal convolutions, and upsampling."""

from __future__ import annotations

import pytest
import torch

from localsr.video_models.seedvr2 import engine as adapter


def test_should_use_mlx_vae_gates_device_model_and_env(monkeypatch):
    monkeypatch.delenv("LOCALSR_DISABLE_SEEDVR2_MLX_VAE", raising=False)
    monkeypatch.delenv("LOCALSR_ENABLE_SEEDVR2_MLX_VAE", raising=False)
    monkeypatch.setattr(adapter, "_mlx_vae_hardware_supported", lambda: True, raising=False)

    assert adapter._should_use_mlx_vae("mps", "seedvr2_3b_q4") is True
    assert adapter._should_use_mlx_vae("cpu", "seedvr2_3b_q4") is False
    assert adapter._should_use_mlx_vae("cuda", "seedvr2_3b_q4") is False
    assert adapter._should_use_mlx_vae("cuda:0", "seedvr2_3b_q4") is False
    assert adapter._should_use_mlx_vae("mps", "seedvr2_3b_bf16") is False
    assert adapter._should_use_mlx_vae("mps", "") is False

    monkeypatch.setenv("LOCALSR_DISABLE_SEEDVR2_MLX_VAE", "1")
    assert adapter._should_use_mlx_vae("mps", "seedvr2_3b_q4") is False

    monkeypatch.delenv("LOCALSR_DISABLE_SEEDVR2_MLX_VAE", raising=False)
    monkeypatch.setenv("LOCALSR_ENABLE_SEEDVR2_MLX_VAE", "0")
    assert adapter._should_use_mlx_vae("mps", "seedvr2_3b_q4") is False


@pytest.mark.parametrize(("frames", "expected_convs"), [(1, 1), (2, 2), (3, 3), (5, 3)])
def test_mlx_causal_conv_dedup_matches_torch(frames, expected_convs, monkeypatch):
    mx = pytest.importorskip("mlx.core")
    if not mx.metal.is_available():
        pytest.skip("MLX Metal unavailable")

    from localsr.video_models.seedvr2 import mlx_vae
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.causal_inflation_lib import (
        InflatedCausalConv3d,
    )
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.types import MemoryState

    torch.manual_seed(11 + frames)
    conv = InflatedCausalConv3d(
        in_channels=16,
        out_channels=16,
        kernel_size=3,
        stride=1,
        padding=1,
        inflation_mode="tail",
    ).eval()
    x = torch.randn(1, 16, frames, 8, 8, dtype=torch.float32)
    with torch.no_grad():
        ref = conv(x, memory_state=MemoryState.DISABLED)

    conv2d_calls = []
    orig_conv2d = mx.conv2d
    monkeypatch.setattr(
        mx, "conv2d", lambda *a, **kw: conv2d_calls.append(1) or orig_conv2d(*a, **kw)
    )

    fn = mlx_vae._conv(conv)
    x_mx = mx.array(x.permute(0, 2, 3, 4, 1).numpy()).astype(mx.float16)
    out_mx = fn(x_mx)
    mx.eval(out_mx)
    out = torch.from_numpy(out_mx.astype(mx.float32).__array__()).permute(0, 4, 1, 2, 3)

    assert len(conv2d_calls) == expected_convs
    assert out.shape == ref.shape
    assert torch.max(torch.abs(out - ref)).item() < 2e-2


def test_mlx_pointwise_1x1_conv_matches_torch_and_uses_matmul(monkeypatch):
    mx = pytest.importorskip("mlx.core")
    if not mx.metal.is_available():
        pytest.skip("MLX Metal unavailable")

    from localsr.video_models.seedvr2 import mlx_vae
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.causal_inflation_lib import (
        InflatedCausalConv3d,
    )
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.types import MemoryState

    torch.manual_seed(23)
    conv = InflatedCausalConv3d(
        in_channels=16,
        out_channels=32,
        kernel_size=1,
        stride=1,
        padding=0,
        inflation_mode="tail",
    ).eval()
    x = torch.randn(1, 16, 5, 8, 8, dtype=torch.float32)
    with torch.no_grad():
        ref = conv(x, memory_state=MemoryState.DISABLED)

    conv2d_calls = []
    orig_conv2d = mx.conv2d
    monkeypatch.setattr(
        mx, "conv2d", lambda *a, **kw: conv2d_calls.append(1) or orig_conv2d(*a, **kw)
    )

    fn = mlx_vae._conv(conv)
    x_mx = mx.array(x.permute(0, 2, 3, 4, 1).numpy()).astype(mx.float16)
    out_mx = fn(x_mx)
    mx.eval(out_mx)
    out = torch.from_numpy(out_mx.astype(mx.float32).__array__()).permute(0, 4, 1, 2, 3)

    assert conv2d_calls == []
    assert out.shape == ref.shape
    assert torch.max(torch.abs(out - ref)).item() < 2e-2


@pytest.mark.parametrize("temporal_up", [False, True])
def test_mlx_upsample_pruned_frame0_matches_torch(temporal_up):
    mx = pytest.importorskip("mlx.core")
    if not mx.metal.is_available():
        pytest.skip("MLX Metal unavailable")

    from localsr.video_models.seedvr2 import mlx_vae
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.attn_video_vae import (
        Upsample3D,
    )
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.types import MemoryState

    torch.manual_seed(31 + int(temporal_up))
    up = Upsample3D(
        channels=16,
        use_conv=True,
        interpolate=False,
        temporal_up=temporal_up,
        spatial_up=True,
        inflation_mode="tail",
    ).eval()
    frames = 3 if temporal_up else 5
    x = torch.randn(1, 16, frames, 8, 8, dtype=torch.float32)
    with torch.no_grad():
        ref = up(x, memory_state=MemoryState.DISABLED)

    fn = mlx_vae._upsample(up)
    x_mx = mx.array(x.permute(0, 2, 3, 4, 1).numpy()).astype(mx.float16)
    piped = []
    out_mx = fn(x_mx, piped.append)
    mx.eval(out_mx)
    out = torch.from_numpy(out_mx.astype(mx.float32).__array__()).permute(0, 4, 1, 2, 3)

    assert len(piped) == 2
    assert out.shape == ref.shape
    assert torch.max(torch.abs(out - ref)).item() < 3e-2
