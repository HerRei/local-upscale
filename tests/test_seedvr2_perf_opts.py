from __future__ import annotations

import inspect
from types import SimpleNamespace

import numpy as np
import pytest
import torch
import torch.nn.functional as F

from localsr.video_models.seedvr2 import engine as seedvr2_engine
from localsr.video_models.seedvr2.vendor.models.dit_3b import (
    attention as dit3_attn,
)
from localsr.video_models.seedvr2.vendor.models.dit_3b import (
    modulation as dit3_mod,
)
from localsr.video_models.seedvr2.vendor.models.dit_3b import (
    nadit as dit3_nadit,
)
from localsr.video_models.seedvr2.vendor.models.dit_3b import (
    rope as dit3_rope,
)
from localsr.video_models.seedvr2.vendor.models.dit_3b.nablocks.attention import (
    mmattn as dit3_mmattn,
)
from localsr.video_models.seedvr2.vendor.models.dit_7b import (
    modulation as dit7_mod,
)
from localsr.video_models.seedvr2.vendor.models.dit_7b import (
    nadit as dit7_nadit,
)
from localsr.video_models.seedvr2.vendor.models.dit_7b import (
    rope as dit7_rope,
)
from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.causal_inflation_lib import (
    mps_conv3d_as_conv2d,
)
from localsr.video_models.seedvr2.vendor.optimization import gguf_dequant, gguf_ops
from localsr.video_models.seedvr2.vendor.utils import color_fix
from localsr.video_models.seedvr2.vendor.utils.debug import Debug

try:
    import mlx.core as _mx  # noqa: F401

    _HAS_MLX = True
except ImportError:
    _HAS_MLX = False


def _make_tiny_dit_3b() -> dit3_nadit.NaDiT:
    torch.manual_seed(0)
    return dit3_nadit.NaDiT(
        vid_in_channels=16,
        vid_out_channels=16,
        vid_dim=64,
        txt_in_dim=64,
        txt_dim=64,
        emb_dim=6 * 64,
        heads=2,
        head_dim=32,
        expand_ratio=4,
        norm="rms",
        norm_eps=1e-5,
        ada="single",
        qk_bias=False,
        qk_norm="rms",
        patch_size=(1, 2, 2),
        num_layers=2,
        block_type=("mmdit_sr", "mmdit_sr"),
        mm_layers=2,
        mlp_type="swiglu",
        patch_type="v1",
        rope_type="mmrope3d",
        rope_dim=30,
        window=((1, 2, 2), (1, 2, 2)),
        window_method=("720pwin_by_size_bysize", "720pwin_by_size_bysize"),
        vid_out_norm="fusedrms",
    ).eval()


def _make_tiny_dit_7b() -> dit7_nadit.NaDiT:
    torch.manual_seed(0)
    return dit7_nadit.NaDiT(
        vid_in_channels=16,
        vid_out_channels=16,
        vid_dim=64,
        txt_in_dim=64,
        txt_dim=64,
        emb_dim=6 * 64,
        heads=2,
        head_dim=32,
        expand_ratio=4,
        norm="rms",
        norm_eps=1e-5,
        ada="single",
        qk_bias=False,
        qk_rope=True,
        qk_norm="rms",
        patch_size=(1, 2, 2),
        num_layers=2,
        block_type=("mmdit_sr", "mmdit_sr"),
        mlp_type="swiglu",
        rope_type="mmrope3d",
        rope_dim=30,
        window=((1, 2, 2), (1, 2, 2)),
        window_method=("720pwin_by_size_bysize", "720pwin_by_size_bysize"),
    ).eval()


def test_dit_7b_forward_enables_cache_by_default() -> None:
    """NaDiT7B.forward must keep block-level window/RoPE caching enabled by default."""
    sig = inspect.signature(dit7_nadit.NaDiT.forward)
    assert sig.parameters["disable_cache"].default is False

    dit = _make_tiny_dit_7b()
    captured_disabled: list[bool] = []
    orig_block_fwd = dit.blocks[0].forward

    def _spy(*args, **kwargs):
        cache = kwargs.get("cache")
        if cache is not None:
            captured_disabled.append(bool(cache.disable))
        return orig_block_fwd(*args, **kwargs)

    dit.blocks[0].forward = _spy  # type: ignore[method-assign]

    vid = torch.randn(2 * 4 * 4, 16)
    vid_shape = torch.tensor([[2, 4, 4]], dtype=torch.long)
    txt = torch.randn(4, 64)
    txt_shape = torch.tensor([[4]], dtype=torch.long)
    timestep = torch.tensor([500.0])

    with torch.no_grad():
        out_default = dit(
            vid=vid, txt=txt, vid_shape=vid_shape, txt_shape=txt_shape, timestep=timestep
        ).vid_sample
        out_nocache = dit(
            vid=vid,
            txt=txt,
            vid_shape=vid_shape,
            txt_shape=txt_shape,
            timestep=timestep,
            disable_cache=True,
        ).vid_sample

    assert captured_disabled == [False, True]
    assert torch.equal(out_default, out_nocache)


def test_dit_3b_structural_opts_bit_identical(monkeypatch) -> None:
    dit = _make_tiny_dit_3b()
    vid = torch.randn(2 * 4 * 4, 16)
    vid_shape = torch.tensor([[2, 4, 4]], dtype=torch.long)
    txt = torch.randn(4, 64)
    txt_shape = torch.tensor([[4]], dtype=torch.long)
    timestep = torch.tensor([500.0])

    with torch.no_grad():
        monkeypatch.setattr(dit3_mod, "FAST_ADA_BROADCAST", False)
        monkeypatch.setattr(dit3_rope, "FAST_ROPE_CACHE", False)
        monkeypatch.setattr(dit3_mmattn, "FAST_TEXT_REPEAT", False)
        monkeypatch.setattr(dit3_attn, "FAST_BATCHED_VARLEN_SDPA", False)
        out_ref = dit(
            vid=vid, txt=txt, vid_shape=vid_shape, txt_shape=txt_shape, timestep=timestep
        ).vid_sample

        monkeypatch.setattr(dit3_mod, "FAST_ADA_BROADCAST", True)
        monkeypatch.setattr(dit3_rope, "FAST_ROPE_CACHE", True)
        monkeypatch.setattr(dit3_mmattn, "FAST_TEXT_REPEAT", True)
        monkeypatch.setattr(dit3_attn, "FAST_BATCHED_VARLEN_SDPA", True)
        out_fast = dit(
            vid=vid, txt=txt, vid_shape=vid_shape, txt_shape=txt_shape, timestep=timestep
        ).vid_sample

    assert torch.equal(out_ref, out_fast)


def test_dit_7b_structural_opts_bit_identical(monkeypatch) -> None:
    dit = _make_tiny_dit_7b()
    vid = torch.randn(2 * 4 * 4, 16)
    vid_shape = torch.tensor([[2, 4, 4]], dtype=torch.long)
    txt = torch.randn(4, 64)
    txt_shape = torch.tensor([[4]], dtype=torch.long)
    timestep = torch.tensor([500.0])

    with torch.no_grad():
        monkeypatch.setattr(dit7_mod, "FAST_ADA_BROADCAST", False)
        monkeypatch.setattr(dit7_rope, "FAST_ROPE_CACHE", False)
        monkeypatch.setattr(dit3_attn, "FAST_BATCHED_VARLEN_SDPA", False)
        out_ref = dit(
            vid=vid, txt=txt, vid_shape=vid_shape, txt_shape=txt_shape, timestep=timestep
        ).vid_sample

        monkeypatch.setattr(dit7_mod, "FAST_ADA_BROADCAST", True)
        monkeypatch.setattr(dit7_rope, "FAST_ROPE_CACHE", True)
        monkeypatch.setattr(dit3_attn, "FAST_BATCHED_VARLEN_SDPA", True)
        out_fast = dit(
            vid=vid, txt=txt, vid_shape=vid_shape, txt_shape=txt_shape, timestep=timestep
        ).vid_sample

    assert torch.equal(out_ref, out_fast)


def test_color_fix_scatter_bit_identical(monkeypatch) -> None:
    torch.manual_seed(11)
    content = torch.rand(3, 3, 64, 96)
    style = torch.rand(3, 3, 64, 96)
    dbg = Debug(enabled=False)

    monkeypatch.setattr(color_fix, "FAST_COLOR_FIX", False)
    lab_ref = color_fix.lab_color_transfer(content.clone(), style.clone(), debug=dbg)
    wav_ref = color_fix.wavelet_reconstruction(content.clone(), style.clone())

    monkeypatch.setattr(color_fix, "FAST_COLOR_FIX", True)
    lab_fast = color_fix.lab_color_transfer(content.clone(), style.clone(), debug=dbg)
    wav_fast = color_fix.wavelet_reconstruction(content.clone(), style.clone())

    assert torch.equal(lab_ref, lab_fast)
    assert torch.equal(wav_ref, wav_fast)


def test_gguf_fast_dequant_bit_identical(monkeypatch) -> None:
    rng = np.random.default_rng(7)
    raw_q4 = rng.integers(0, 256, size=(16, 144), dtype=np.uint8)
    raw_q4[:, :4] = (raw_q4[:, :4] & 0x3F) | 0x30
    t_q4 = torch.from_numpy(raw_q4.copy())

    monkeypatch.setattr(gguf_dequant, "FAST_GGUF_DEQUANT", False)
    ref_q4 = gguf_dequant.dequantize_blocks_Q4_K(t_q4, 144, 256, torch.float16)

    monkeypatch.setattr(gguf_dequant, "FAST_GGUF_DEQUANT", True)
    fast_q4 = gguf_dequant.dequantize_blocks_Q4_K(t_q4, 144, 256, torch.float16)

    assert torch.equal(ref_q4, fast_q4)


@pytest.mark.parametrize(
    ("kt", "stride", "padding"),
    [
        (1, (1, 1, 1), (0, 1, 1)),
        (3, (1, 1, 1), (0, 1, 1)),
        (3, (1, 1, 1), (1, 1, 1)),
        (3, (2, 2, 2), (0, 1, 1)),
    ],
)
def test_mps_conv3d_as_conv2d_matches_conv3d_fp32(
    kt: int, stride: tuple[int, int, int], padding: tuple[int, int, int]
) -> None:
    torch.manual_seed(3)
    x = torch.randn(1, 8, 5, 16, 16)
    w = torch.randn(12, 8, kt, 3, 3) * 0.1
    b = torch.randn(12) * 0.05

    ref = F.conv3d(x, w, b, stride=stride, padding=padding)
    got = mps_conv3d_as_conv2d(x, w, b, stride=stride, padding=padding)
    torch.testing.assert_close(got, ref, atol=1e-5, rtol=1e-5)


def test_non_mps_engine_never_enables_mlx_dit() -> None:
    assert seedvr2_engine._should_use_mlx_dit("cpu", None) is False
    assert seedvr2_engine._should_use_mlx_dit("cuda:0", None) is False


@pytest.mark.skipif(not _HAS_MLX, reason="MLX is only available on Apple Silicon macOS")
def test_mlx_dit_parity_dense_q4_k_and_cancellation(monkeypatch, tmp_path) -> None:
    import gguf
    import mlx.core as mx

    from localsr.video_models.seedvr2.mlx_dit import (
        MLXNaDiT,
        _repack_q4_k_to_mlx,
        is_mlx_dit_compatible,
        should_use_mlx_dit,
    )

    prev_dev = mx.default_device()
    mx.set_default_device(mx.cpu)
    try:
        # 1. Lossless 1-to-1 Q4_K block repacking matches PyTorch dequant bit-for-bit.
        rng = np.random.default_rng(19)
        raw_q4 = rng.integers(0, 256, size=(32, 4, 144), dtype=np.uint8)
        raw_q4[..., 0:4] = (raw_q4[..., 0:4] & 0x3F) | 0x30
        w_pt = gguf_dequant.dequantize_blocks_Q4_K(
            torch.from_numpy(raw_q4.reshape(-1, 144).copy()), 144, 256, torch.float32
        ).reshape(32, 1024)
        wq, sc, bi = _repack_q4_k_to_mlx(
            torch.from_numpy(raw_q4.reshape(32, -1).copy()), (32, 1024), mx.float32
        )
        w_mx = mx.dequantize(wq, sc, bi, group_size=32, bits=4)
        mx.eval(w_mx)
        assert float((w_pt - torch.from_numpy(np.array(w_mx))).abs().max().item()) == 0.0

        # 2. Dense 3B and 7B parity in fp32.
        vid = torch.randn(2 * 4 * 4, 16)
        vid_shape = torch.tensor([[2, 4, 4]], dtype=torch.long)
        txt = torch.randn(4, 64)
        txt_shape = torch.tensor([[4]], dtype=torch.long)
        ts = torch.tensor([500.0])

        for dit in (_make_tiny_dit_3b(), _make_tiny_dit_7b()):
            assert is_mlx_dit_compatible(dit)
            with torch.no_grad():
                pt_out = dit(
                    vid=vid, txt=txt, vid_shape=vid_shape, txt_shape=txt_shape, timestep=ts
                ).vid_sample
            mlx_model = MLXNaDiT(dit, compute_dtype=mx.float32, release_torch_weights=False)
            mx_out = mlx_model(
                vid=vid, txt=txt, vid_shape=vid_shape, txt_shape=txt_shape, timestep=ts
            ).vid_sample
            torch.testing.assert_close(mx_out, pt_out, atol=1e-5, rtol=1e-5)

        # 3. Full NaDiT3B with Q4_K GGUFQuantizedLinear layers matches PyTorch fp32.
        class _MockQTensor(torch.Tensor):
            @staticmethod
            def __new__(cls, data, tensor_type, tensor_shape):
                t = torch.Tensor._make_subclass(cls, data, require_grad=False)
                t.tensor_type = tensor_type
                t.tensor_shape = tensor_shape
                return t

        torch.manual_seed(42)
        dit_q4 = dit3_nadit.NaDiT(
            vid_in_channels=16,
            vid_out_channels=16,
            vid_dim=256,
            txt_in_dim=256,
            txt_dim=256,
            emb_dim=6 * 256,
            heads=4,
            head_dim=64,
            expand_ratio=4,
            norm="rms",
            norm_eps=1e-5,
            ada="single",
            qk_bias=False,
            qk_norm="rms",
            patch_size=(1, 2, 2),
            num_layers=2,
            block_type=("mmdit_sr", "mmdit_sr"),
            mm_layers=2,
            mlp_type="swiglu",
            patch_type="v1",
            rope_type="mmrope3d",
            rope_dim=60,
            window=((1, 2, 2), (1, 2, 2)),
            window_method=("720pwin_by_size_bysize", "720pwin_by_size_bysize"),
            vid_out_norm="fusedrms",
        ).eval()
        for name, mod in list(dit_q4.named_modules()):
            if isinstance(mod, torch.nn.Linear) and mod.in_features % 256 == 0 and "blocks" in name:
                out_f, in_f = mod.out_features, mod.in_features
                raw = rng.integers(0, 256, size=(out_f, in_f // 256, 144), dtype=np.uint8)
                raw[..., 0:4] = (raw[..., 0:4] & 0x0F) | 0x20
                gl = gguf_ops.GGUFQuantizedLinear(in_f, out_f, bias=mod.bias is not None)
                qt = _MockQTensor(
                    torch.from_numpy(raw.reshape(out_f, -1).copy()),
                    gguf.GGMLQuantizationType.Q4_K,
                    torch.Size([out_f, in_f]),
                )
                gl.load_quantized_weight(
                    qt, mod.bias.detach().clone() if mod.bias is not None else None
                )
                parent_name, attr = name.rsplit(".", 1)
                setattr(dit_q4.get_submodule(parent_name), attr, gl)

        prev_direct = gguf_ops.FAST_GGUF_DIRECT_DTYPE
        gguf_ops.FAST_GGUF_DIRECT_DTYPE = True
        try:
            txt_256 = torch.randn(4, 256)
            with torch.no_grad():
                pt_q4 = dit_q4(
                    vid=vid, txt=txt_256, vid_shape=vid_shape, txt_shape=txt_shape, timestep=ts
                ).vid_sample
        finally:
            gguf_ops.FAST_GGUF_DIRECT_DTYPE = prev_direct

        mlx_q4 = MLXNaDiT(dit_q4, compute_dtype=mx.float32, release_torch_weights=False)
        mx_q4 = mlx_q4(
            vid=vid, txt=txt_256, vid_shape=vid_shape, txt_shape=txt_shape, timestep=ts
        ).vid_sample
        torch.testing.assert_close(mx_q4, pt_q4, atol=5e-5, rtol=1e-4)

        # 4. Cancellation fires between blocks cleanly.
        def _cancel() -> None:
            raise seedvr2_engine.SeedVR2CancelledError("cancelled")

        mlx_q4.interrupt_fn = _cancel
        with pytest.raises(seedvr2_engine.SeedVR2CancelledError):
            mlx_q4(vid=vid, txt=txt_256, vid_shape=vid_shape, txt_shape=txt_shape, timestep=ts)

        # 5. Compatibility guard rejects unsupported objects and non-MPS devices.
        assert is_mlx_dit_compatible(SimpleNamespace()) is False
        assert should_use_mlx_dit("cpu", None) is False

        # Cancellation is checked before releasing the next block, including conversion.
        from localsr.video_models.seedvr2 import mlx_dit as mlx_seed

        converted = []
        create = mlx_seed._MLXBlock

        def convert_block(*args, **kwargs):
            converted.append(1)
            return create(*args, **kwargs)

        def cancel_between_blocks():
            if converted:
                raise seedvr2_engine.SeedVR2CancelledError("cancelled during conversion")

        monkeypatch.setattr(mlx_seed, "_MLXBlock", convert_block)
        with pytest.raises(seedvr2_engine.SeedVR2CancelledError, match="during conversion"):
            MLXNaDiT(_make_tiny_dit_3b(), interrupt_fn=cancel_between_blocks)
        assert len(converted) == 1

        # The second block faults after the first one's PyTorch weights have been dropped.
        def fail_second(*args, **kwargs):
            if converted:
                raise RuntimeError("[malloc] Unable to allocate")
            return convert_block(*args, **kwargs)

        converted.clear()
        monkeypatch.setattr(mlx_seed, "_MLXBlock", fail_second)
        runner = SimpleNamespace(dit=_make_tiny_dit_3b())
        with pytest.raises(RuntimeError, match="SeedVR2 MLX DiT conversion failed"):
            mlx_seed.convert_runner_dit_to_mlx(runner, {"compute_dtype": torch.float32})
        assert len(converted) == 1

        monkeypatch.setenv("LSR_SEEDVR2_MLX", "auto")
        monkeypatch.setattr("psutil.virtual_memory", lambda: SimpleNamespace(available=8 * 2**30))
        q4 = tmp_path / "seedvr2_ema_3b-Q4_K_M.gguf"
        fp8 = tmp_path / "seedvr2_ema_3b_fp8_e4m3fn.safetensors"
        q4.touch()
        fp8.touch()
        assert should_use_mlx_dit("mps", q4, (960, 540))
        assert not should_use_mlx_dit("mps", fp8, (960, 540))
        assert not should_use_mlx_dit("mps", q4, (1920, 1080))
        monkeypatch.setenv("LSR_SEEDVR2_MLX", "all")
        assert should_use_mlx_dit("mps", fp8, (960, 540))
    finally:
        mx.set_default_device(prev_dev)


# A macOS VM can offer MLX a Metal device that PyTorch refuses ("Apple Paravirtual device
# that does not support Metal 2.0"), so moving the shim to "mps" needs PyTorch's Apple GPU.
@pytest.mark.skipif(not _HAS_MLX, reason="MLX is only available on Apple Silicon macOS")
@pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs an Apple GPU")
def test_mlx_dit_shim_moved_to_mps_keeps_the_original_rope_helper_on_cpu() -> None:
    import mlx.core as mx

    from localsr.video_models.seedvr2.mlx_dit import MLXNaDiT

    prev_dev = mx.default_device()
    mx.set_default_device(mx.cpu)
    try:
        raw = _make_tiny_dit_3b()
        vid = torch.randn(2 * 4 * 4, 16)
        vid_shape = torch.tensor([[2, 4, 4]], dtype=torch.long)
        txt = torch.randn(4, 64)
        txt_shape = torch.tensor([[4]], dtype=torch.long)
        ts = torch.tensor([500.0])
        wrapped = MLXNaDiT(raw, compute_dtype=mx.float32, release_torch_weights=False).to("mps")
        assert "_rope_module_cpu" not in dict(wrapped.named_modules())
        actual = wrapped(
            vid=vid.to("mps"),
            txt=txt.to("mps"),
            vid_shape=vid_shape,
            txt_shape=txt_shape,
            timestep=ts,
        ).vid_sample
        expected = raw(vid=vid, txt=txt, vid_shape=vid_shape, txt_shape=txt_shape, timestep=ts)
        torch.testing.assert_close(actual.cpu(), expected.vid_sample, atol=1e-5, rtol=1e-5)
    finally:
        mx.set_default_device(prev_dev)


def test_gguf_q4_shift_auto_is_scoped_to_real_measured_mps_shapes(monkeypatch):
    from types import SimpleNamespace

    from localsr.video_models.seedvr2.vendor.optimization import gguf_dequant

    monkeypatch.setattr(gguf_dequant, "FAST_GGUF_DEQUANT", None)
    monkeypatch.delenv("LOCALSR_SEEDVR2_FAST_GGUF_DEQUANT", raising=False)
    monkeypatch.setattr(gguf_dequant, "_m1_pro_q4", lambda: True)

    def cache(device="mps", blocks=25600, dtype=torch.float16):
        packed = SimpleNamespace(device=torch.device(device), shape=(blocks, 144))
        return gguf_dequant._cache_q4_shift(packed, dtype)

    assert cache()
    assert cache(blocks=76800)
    assert cache(blocks=69120)
    assert not cache(blocks=16)
    assert not cache(device="cpu")
    assert not cache(dtype=torch.float32)
    monkeypatch.setenv("LOCALSR_SEEDVR2_FAST_GGUF_DEQUANT", "0")
    assert not cache()
    monkeypatch.setattr(gguf_dequant, "FAST_GGUF_DEQUANT", True)
    assert cache(device="cpu")
