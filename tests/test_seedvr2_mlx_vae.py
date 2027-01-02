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


def test_mlx_vae_phase_nonfinite_output_restarts_frame_in_pytorch_without_mixing_tiles():
    mx = pytest.importorskip("mlx.core")
    if not mx.metal.is_available() or not torch.backends.mps.is_available():
        pytest.skip("MLX/MPS unavailable")

    from types import SimpleNamespace

    from localsr.video_models.seedvr2.mlx_vae import MLXVAEPhase
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.attn_video_vae import (
        VideoAutoencoderKL,
    )
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.types import MemoryState
    from localsr.video_models.seedvr2.vendor.utils.debug import Debug

    class FakeVAE:
        spatial_downsample_factor = 8
        temporal_downsample_factor = 4
        use_slicing = False
        slicing_latent_min_size = 1
        training = False
        dtype = torch.bfloat16
        quant_conv = None
        post_quant_conv = None
        encoder = SimpleNamespace(conv_extra_cond=[])
        decoder = SimpleNamespace()
        debug = Debug(enabled=False)

        def __init__(self):
            self.device = torch.device("cpu")
            self.torch_calls = 0

        def to(self, device):
            self.device = torch.device(device)
            return self

        def slicing_decode(self, z):
            mlx_tile = getattr(self, "_localsr_mlx_vae_tile", None)
            if mlx_tile is not None:
                out = mlx_tile(z, MemoryState.DISABLED)
                if out is not None:
                    return out
            self.torch_calls += 1
            b, _c, t, h, w = z.shape
            return torch.full(
                (b, 3, t, h * 8, w * 8),
                0.25,
                dtype=z.dtype,
                device=z.device,
            )

    fake = FakeVAE()
    phase = MLXVAEPhase(
        encode=False,
        device=torch.device("mps"),
        debug=fake.debug,
        interrupt=None,
    )
    assert phase.bind(fake)
    mlx_calls = 0

    def fake_compute(x):
        nonlocal mlx_calls
        mlx_calls += 1
        b, t, h, w, _c = x.shape
        val = float("nan") if mlx_calls == 2 else 0.75
        return mx.full((b, t, h * 8, w * 8, 3), val, dtype=mx.float16)

    phase.compute = fake_compute
    z = torch.zeros((1, 4, 2, 6, 6), device="mps", dtype=torch.bfloat16)
    decoded = VideoAutoencoderKL.tiled_decode(fake, z, tile_size=(32, 32), tile_overlap=(8, 8))
    phase.close()

    assert torch.isfinite(decoded).all()
    # Tile 2 overflowed to NaN in MLX, so the whole frame must be decoded by PyTorch (0.25),
    # never mixing tile 1's MLX value (0.75) with tile 2's PyTorch value (0.25).
    torch.testing.assert_close(
        decoded.cpu(),
        torch.full((1, 3, 2, 48, 48), 0.25, dtype=torch.bfloat16),
    )


def test_tiled_vae_mlx_abort_releases_buffers_balances_observer_and_skips_tile1_restart(
    monkeypatch,
):
    """Tile-1 fallback must not restart; tile-2 fallback must free attempt-0 buffers first."""
    import gc
    import weakref
    from types import SimpleNamespace

    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules import (
        attn_video_vae as mod,
    )

    events: list[tuple[str, int, int]] = []
    boundaries: list[dict] = []

    class FakeCPUAbortVAE:
        spatial_downsample_factor = 8
        temporal_downsample_factor = 4
        use_slicing = False
        slicing_latent_min_size = 2

        def __init__(self, abort_on_call: int):
            self.abort_on_call = abort_on_call
            self.calls = 0
            self._localsr_mlx_vae_aborted = False
            self.debug = SimpleNamespace(
                tile_callback=lambda stage, phase, idx, total, *_rest: events.append(
                    (f"{stage}:{phase}", idx, total)
                ),
                decode_tile_boundaries=boundaries,
                log=lambda *_a, **_kw: None,
            )

        def slicing_decode(self, z):
            self.calls += 1
            val = 0.25
            if self.calls < self.abort_on_call:
                val = 0.75
            elif self.calls == self.abort_on_call:
                self._localsr_mlx_vae_aborted = True
            b, _c, t, h, w = z.shape
            return torch.full((b, 3, t, h * 8, w * 8), val, dtype=z.dtype, device=z.device)

    z = torch.zeros((1, 4, 2, 6, 6), dtype=torch.bfloat16)

    # 1. Tile-1 abort: tile 1 already ran PyTorch fallback, so zero restart (exact 4 tile calls).
    vae_t1 = FakeCPUAbortVAE(abort_on_call=1)
    out_t1 = mod.VideoAutoencoderKL.tiled_decode(vae_t1, z, tile_size=(32, 32), tile_overlap=(8, 8))
    assert vae_t1.calls == 4
    assert len(boundaries) == 4
    torch.testing.assert_close(out_t1, torch.full((1, 3, 2, 48, 48), 0.25, dtype=torch.bfloat16))

    # 2. Tile-2 abort: attempt-0 result & count tensors must be collected before attempt-1 allocates.
    events.clear()
    boundaries.clear()
    orig_zeros = mod.torch.zeros
    weak_buffers: list[weakref.ref] = []
    attempt1_saw_live_attempt0 = False

    def tracking_zeros(shape, *args, **kwargs):
        nonlocal attempt1_saw_live_attempt0
        arr = orig_zeros(shape, *args, **kwargs)
        if tuple(shape) in ((1, 3, 2, 48, 48), (48, 48)):
            if len(weak_buffers) >= 2:
                gc.collect()
                if any(ref() is not None for ref in weak_buffers[:2]):
                    attempt1_saw_live_attempt0 = True
            weak_buffers.append(weakref.ref(arr))
        return arr

    monkeypatch.setattr(mod.torch, "zeros", tracking_zeros)
    vae_t2 = FakeCPUAbortVAE(abort_on_call=2)
    out_t2 = mod.VideoAutoencoderKL.tiled_decode(vae_t2, z, tile_size=(32, 32), tile_overlap=(8, 8))
    assert vae_t2.calls == 6  # 2 tiles in attempt 0 + 4 tiles in attempt 1
    assert not attempt1_saw_live_attempt0, "attempt-0 buffers remained alive during attempt-1 alloc"
    assert len(boundaries) == 4
    started = [e for e in events if e[0] == "decoding:started"]
    completed = [e for e in events if e[0] == "decoding:completed"]
    assert len(started) == len(completed) == 6
    torch.testing.assert_close(out_t2, torch.full((1, 3, 2, 48, 48), 0.25, dtype=torch.bfloat16))
