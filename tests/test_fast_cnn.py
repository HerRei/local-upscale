"""Tests for shared CNN/transformer inference optimizations and video/tile fast paths."""

from __future__ import annotations

import copy
from collections import Counter

import numpy as np
import torch
import torch.nn.functional as F
from torch.utils._python_dispatch import TorchDispatchMode

from localsr.core import inference, video_chain
from localsr.image_models.pulse.arch import PULSE


class _OpCounter(TorchDispatchMode):
    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()

    def __torch_dispatch__(self, func, types, args=(), kwargs=None):
        self.counts[str(func)] += 1
        return func(*args, **(kwargs or {}))


def test_pulse_eval_uses_single_pixel_shuffle_and_is_bit_exact():
    torch.manual_seed(148)
    model = PULSE(dim=16, scale=4, n_blocks=2).eval()
    x = torch.rand(1, 3, 24, 24)

    # Exact original reference computation (two separate pixel_shuffles + add)
    with torch.no_grad():
        feat = model.stem(x)
        body_out = feat
        for blk in model.body:
            body_out = body_out + blk.conv2(F.relu(blk.conv1(body_out)))
        feat = feat + body_out
        expected = model.base(x) + model.head(feat)

    counter = _OpCounter()
    with torch.no_grad(), counter:
        actual = model(x)

    assert counter.counts["aten.pixel_shuffle.default"] == 1
    assert torch.equal(actual, expected)


def test_rrdb_optimization_removes_concatenations_and_is_bit_exact(monkeypatch):
    from spandrel.architectures.ESRGAN import ESRGAN

    from localsr.core import fast_cnn

    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    for in_nc, shuffle in ((3, None), (12, 2)):
        torch.manual_seed(148)
        ref = ESRGAN(
            in_nc=in_nc,
            out_nc=3,
            num_filters=16,
            num_blocks=2,
            scale=2,
            shuffle_factor=shuffle,
        ).eval()
        opt = copy.deepcopy(ref).eval()
        fast_cnn.optimize_model(opt, "ESRGAN")

        x = torch.rand(1, 3, 24, 28)
        with torch.no_grad():
            expected = ref(x)
            counter = _OpCounter()
            with counter:
                actual = opt(x)

        assert counter.counts["aten.cat.default"] == 0
        assert torch.equal(actual, expected)
        # No scratch buffers retained after forward finishes
        assert not getattr(opt, "_lsr_rrdb_scratch", {})


def test_compact_optimization_removes_hr_nearest_upsample_and_is_bit_exact(monkeypatch):
    from spandrel.architectures.Compact import Compact

    from localsr.core import fast_cnn

    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    torch.manual_seed(148)
    ref = Compact(num_in_ch=3, num_out_ch=3, num_feat=16, num_conv=4, upscale=4).eval()
    x = torch.rand(1, 3, 24, 28)
    with torch.no_grad():
        expected = ref(x)

    for arch_name in ("Compact", "RealESRGAN Compact"):
        opt = copy.deepcopy(ref).eval()
        fast_cnn.optimize_model(opt, arch_name)

        with torch.no_grad():
            counter = _OpCounter()
            with counter:
                actual = opt(x)

        assert counter.counts["aten.upsample_nearest2d.vec"] == 0
        assert counter.counts["aten.upsample_nearest2d.default"] == 0
        assert torch.equal(actual, expected)


def test_span_optimization_keeps_conv_cat_by_default_and_supports_opt_in_split(monkeypatch):
    from spandrel.architectures.SPAN import SPAN

    from localsr.core import fast_cnn

    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    monkeypatch.delenv(fast_cnn.ENABLE_SPAN_CONV_CAT_SPLIT_ENV, raising=False)
    torch.manual_seed(148)
    ref = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=16, upscale=2).eval()
    inference._fuse_span_once(ref)
    opt = copy.deepcopy(ref).eval()
    fast_cnn.optimize_model(opt, "SPAN")

    x = torch.rand(1, 3, 24, 28)
    with torch.no_grad():
        expected = ref(x)
        counter_default = _OpCounter()
        with counter_default:
            actual_default = opt(x)

    # Default on torch 2.15 keeps conv_cat intact (4x split regresses -1.86% on 2.15)
    assert counter_default.counts["aten.cat.default"] == 1
    assert hasattr(opt.block_1, "_lsr_orig_forward")
    torch.testing.assert_close(actual_default, expected, rtol=1e-5, atol=1e-5)

    # Opt-in switch enables zero-cat 4x 1x1 conv_cat split
    monkeypatch.setenv(fast_cnn.ENABLE_SPAN_CONV_CAT_SPLIT_ENV, "1")
    with torch.no_grad():
        counter_split = _OpCounter()
        with counter_split:
            actual_split = opt(x)

    assert counter_split.counts["aten.cat.default"] == 0
    torch.testing.assert_close(actual_split, expected, rtol=1e-5, atol=1e-5)


def test_plksr_overlap_save_fft_matches_direct_conv_and_preserves_group_norm_hooks(monkeypatch):
    from spandrel.architectures.PLKSR import RealPLKSR

    from localsr.core import fast_cnn

    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    torch.manual_seed(148)
    conv = torch.nn.Conv2d(4, 4, 17, padding=8, bias=True).eval()
    x_conv = torch.randn(1, 4, 80, 96)
    with torch.no_grad():
        expected_conv = conv(x_conv)
        w_c = fast_cnn._make_os_fft_weight(conv.weight.detach(), bsize=64)
        actual_conv = fast_cnn.overlap_save_fft_conv2d(
            x_conv, w_c, conv.bias.detach().view(1, -1, 1, 1), bsize=64, kernel_size=17
        )
    torch.testing.assert_close(actual_conv, expected_conv, rtol=1e-4, atol=2e-5)

    torch.manual_seed(148)
    ref = RealPLKSR(dim=16, n_blocks=2, upscaling_factor=2, kernel_size=17, split_ratio=0.25).eval()
    opt = copy.deepcopy(ref).eval()
    fast_cnn.optimize_model(opt, "PLKSR")

    gn_hits = 0

    def _on_gn(_module, _args, _out):
        nonlocal gn_hits
        gn_hits += 1

    hooks = [
        m.register_forward_hook(_on_gn) for m in opt.modules() if isinstance(m, torch.nn.GroupNorm)
    ]
    try:
        x = torch.rand(1, 3, 24, 24)
        with torch.no_grad():
            expected = ref(x)
            actual = opt(x)
    finally:
        for h in hooks:
            h.remove()

    assert gn_hits == 2
    torch.testing.assert_close(actual, expected, rtol=1e-4, atol=5e-5)


def test_plksr_optimize_model_patches_only_real_plkblock(monkeypatch):
    from spandrel.architectures.PLKSR.__arch.PLKSR import PLKBlock as StandardPLKBlock
    from spandrel.architectures.PLKSR.__arch.RealPLKSR import PLKBlock as RealPLKBlock

    from localsr.core import fast_cnn

    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    monkeypatch.delenv(fast_cnn.DISABLE_ARCHS_ENV, raising=False)

    torch.manual_seed(148)
    std_ref = StandardPLKBlock(dim=16, ccm_type="CCM", max_kernel_size=17, split_ratio=0.25).eval()
    std_opt = copy.deepcopy(std_ref).eval()
    fast_cnn.optimize_model(std_opt, "PLKSR")

    torch.manual_seed(148)
    real_ref = RealPLKBlock(dim=16, kernel_size=17, split_ratio=0.25).eval()
    real_opt = copy.deepcopy(real_ref).eval()
    fast_cnn.optimize_model(real_opt, "PLKSR")

    x = torch.rand(1, 16, 24, 24)
    with torch.no_grad():
        std_expected = std_ref(x.clone())
        std_actual = std_opt(x.clone())
        real_expected = real_ref(x.clone())
        real_actual = real_opt(x.clone())

    assert not hasattr(std_opt, "_lsr_orig_forward")
    assert hasattr(real_opt, "_lsr_orig_forward")
    torch.testing.assert_close(std_actual, std_expected, rtol=1e-4, atol=5e-5)
    torch.testing.assert_close(real_actual, real_expected, rtol=1e-4, atol=5e-5)


def test_dat2_optimization_fuses_bn_caches_masks_and_matches_reference(monkeypatch):
    from spandrel.architectures.DAT import DAT

    from localsr.core import fast_cnn

    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    torch.manual_seed(148)
    ref = DAT(
        upscale=2,
        in_chans=3,
        img_size=32,
        img_range=1.0,
        split_size=[8, 16],
        depth=[2, 2],
        embed_dim=24,
        num_heads=[2, 2],
        expansion_factor=2.0,
        resi_connection="1conv",
    ).eval()
    opt = copy.deepcopy(ref).eval()
    fast_cnn.optimize_model(opt, "DAT")

    x1 = torch.rand(1, 3, 48, 48)
    x2 = torch.rand(1, 3, 48, 48)
    with torch.no_grad():
        expected1 = ref(x1)
        expected2 = ref(x2)
        counter = _OpCounter()
        with counter:
            actual1 = opt(x1)
            actual2 = opt(x2)

    assert counter.counts["aten.batch_norm.default"] == 0
    assert counter.counts["aten.adaptive_avg_pool2d.default"] == 0
    torch.testing.assert_close(actual1, expected1, rtol=1e-4, atol=2e-5)
    torch.testing.assert_close(actual2, expected2, rtol=1e-4, atol=2e-5)


def test_swinir_and_hat_optimization_cache_masks_and_match_reference(monkeypatch):
    from spandrel.architectures.HAT import HAT
    from spandrel.architectures.SwinIR import SwinIR

    from localsr.core import fast_cnn

    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    torch.manual_seed(148)
    swin_ref = SwinIR(
        upscale=2,
        in_chans=3,
        img_size=16,
        window_size=8,
        img_range=1.0,
        depths=[2, 2],
        embed_dim=24,
        num_heads=[2, 2],
        mlp_ratio=2.0,
    ).eval()
    swin_opt = copy.deepcopy(swin_ref).eval()
    fast_cnn.optimize_model(swin_opt, "SwinIR")

    x = torch.rand(1, 3, 32, 32)
    with torch.no_grad():
        torch.testing.assert_close(swin_opt(x), swin_ref(x), rtol=1e-4, atol=2e-5)
        torch.testing.assert_close(swin_opt(x), swin_ref(x), rtol=1e-4, atol=2e-5)

    torch.manual_seed(148)
    hat_ref = HAT(
        upscale=2,
        in_chans=3,
        img_size=16,
        window_size=8,
        compress_ratio=4,
        squeeze_factor=4,
        conv_scale=0.01,
        overlap_ratio=0.5,
        img_range=1.0,
        depths=(2, 2),
        embed_dim=24,
        num_heads=(2, 2),
        mlp_ratio=2.0,
    ).eval()
    hat_opt = copy.deepcopy(hat_ref).eval()
    fast_cnn.optimize_model(hat_opt, "HAT")

    with torch.no_grad():
        counter = _OpCounter()
        with counter:
            hat_actual = hat_opt(x)
        hat_expected = hat_ref(x)

    assert counter.counts["aten.adaptive_avg_pool2d.default"] == 0
    torch.testing.assert_close(hat_actual, hat_expected, rtol=1e-4, atol=2e-5)


def test_disable_env_skips_fast_cnn(monkeypatch):
    from spandrel.architectures.ESRGAN import ESRGAN

    from localsr.core import fast_cnn

    monkeypatch.setenv(fast_cnn.DISABLE_ENV, "1")
    model = ESRGAN(num_filters=16, num_blocks=1, scale=2).eval()
    fast_cnn.optimize_model(model, "ESRGAN")
    x = torch.rand(1, 3, 16, 16)
    counter = _OpCounter()
    with torch.no_grad(), counter:
        _ = model(x)
    assert counter.counts["aten.cat.default"] > 0


def test_independent_switches_control_pulse_native_rgb_view_and_per_arch(monkeypatch):
    from spandrel.architectures.ESRGAN import ESRGAN

    from localsr.core import fast_cnn

    # 1. PULSE fast forward disable switches
    torch.manual_seed(148)
    pulse = PULSE(dim=16, scale=4, n_blocks=2).eval()
    x = torch.rand(1, 3, 16, 16)
    for env_var in ("LOCALSR_DISABLE_PULSE_FAST", fast_cnn.DISABLE_ENV):
        monkeypatch.delenv("LOCALSR_DISABLE_PULSE_FAST", raising=False)
        monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
        monkeypatch.setenv(env_var, "1")
        counter = _OpCounter()
        with torch.no_grad(), counter:
            _ = pulse(x)
        assert counter.counts["aten.pixel_shuffle.default"] == 2

    # 2. Native-scale SDR RGB zero-copy view disable switch
    rng = np.random.default_rng(148)
    hwc = rng.integers(0, 256, (12, 20, 3), dtype=np.uint8)
    chw = hwc.transpose(2, 0, 1)
    monkeypatch.setenv("LOCALSR_DISABLE_NATIVE_RGB_VIEW", "1")
    copied = video_chain._native_scale_sdr_rgb(chw)
    np.testing.assert_array_equal(copied, hwc)
    assert not np.shares_memory(copied, hwc)

    # 3. Per-architecture disable switch in fast_cnn
    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    monkeypatch.setenv(fast_cnn.DISABLE_ARCHS_ENV, "esrgan,span")
    rrdb = ESRGAN(num_filters=16, num_blocks=1, scale=2).eval()
    fast_cnn.optimize_model(rrdb, "ESRGAN")
    counter_rrdb = _OpCounter()
    with torch.no_grad(), counter_rrdb:
        _ = rrdb(x)
    assert counter_rrdb.counts["aten.cat.default"] > 0


def test_rgb_to_tensor_matches_reference_and_uses_inplace_scaling():
    rng = np.random.default_rng(148)
    rgb = rng.integers(0, 256, (16, 20, 3), dtype=np.uint8)
    expected = torch.from_numpy(rgb.astype(np.float32) / np.float32(255.0)).permute(2, 0, 1)
    actual = video_chain.rgb_to_tensor(rgb)
    assert torch.equal(actual, expected)
    # Verify rgb_to_tensor source scales in place rather than allocating a second float32 buffer
    import inspect

    assert "/=" in inspect.getsource(video_chain.rgb_to_tensor)


def test_effective_halo_clamps_pulse_s_and_span_to_aligned_receptive_radius():
    from spandrel.architectures.SPAN import SPAN

    pulse_s = PULSE(dim=64, scale=4, n_blocks=8).eval()
    pulse_m = PULSE(dim=96, scale=4, n_blocks=12).eval()
    span = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=48, upscale=4).eval()

    # PULSE-S radius=18 -> aligned-to-8 lossless halo=24; SPAN radius=21 -> 24; PULSE-M radius=26 -> 32
    assert inference._effective_halo(pulse_s, "PULSE", 32) == 24
    assert inference._effective_halo(span, "SPAN", 32) == 24
    assert inference._effective_halo(pulse_m, "PULSE", 32) == 32
    # Never increases a smaller caller-requested halo
    assert inference._effective_halo(pulse_s, "PULSE", 16) == 16


def test_mps_quantise_hwc_is_bit_exact_and_returns_hwc_backing(monkeypatch):
    import pytest

    from localsr.core import mps_quantise

    if not torch.backends.mps.is_available():
        pytest.skip("needs an Apple GPU")
    assert hasattr(mps_quantise, "quantise_core_hwc")
    device = torch.device("mps")
    for dtype in (torch.float16, torch.float32):
        torch.manual_seed(148)
        full = torch.rand(1, 3, 40, 48, dtype=dtype, device=device) * 1.2 - 0.1
        core = full[0, :, 4:36, 4:44]
        monkeypatch.delenv(mps_quantise.DISABLE_ENV, raising=False)
        hwc = mps_quantise.quantise_core_hwc(core)
        assert hwc is not None
        assert hwc.shape == (32, 40, 3)
        assert hwc.dtype == torch.uint8
        ref = inference._quantise_8bit(core.cpu()).numpy()
        np.testing.assert_array_equal(hwc.cpu().numpy().transpose(2, 0, 1), ref)

        monkeypatch.setenv(mps_quantise.DISABLE_ENV, "1")
        assert mps_quantise.quantise_core_hwc(core) is None


def test_fast_cnn_metal_kernels_match_reference_and_respect_disable_env(monkeypatch):
    import pytest
    from spandrel.architectures.Compact import Compact
    from spandrel.architectures.HAT import HAT
    from spandrel.architectures.PLKSR import RealPLKSR
    from spandrel.architectures.SPAN import SPAN

    from localsr.core import fast_cnn

    if not torch.backends.mps.is_available():
        pytest.skip("needs an Apple GPU")
    device = torch.device("mps")
    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    monkeypatch.delenv(fast_cnn.DISABLE_METAL_KERNELS_ENV, raising=False)
    monkeypatch.delenv(fast_cnn.DISABLE_PLKSR_FFT_ENV, raising=False)

    # 1. SPAN Metal SPAB tail + zero-cat (FP16)
    torch.manual_seed(148)
    span_ref = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=16, upscale=2).eval()
    with torch.no_grad():
        # Match [0, 1] output scale (SPAN normalizes inputs by img_range=255.0).
        span_ref.upsampler[0].weight.mul_(0.005)
    inference._fuse_span_once(span_ref)
    span_opt = copy.deepcopy(span_ref).eval()
    span_ref = span_ref.to(device=device, dtype=torch.float16)
    span_opt = span_opt.to(device=device, dtype=torch.float16)
    fast_cnn.optimize_model(span_opt, "SPAN")
    x16 = torch.rand(1, 3, 32, 32, device=device, dtype=torch.float16)
    with torch.no_grad():
        torch.testing.assert_close(span_opt(x16), span_ref(x16), rtol=5e-3, atol=2e-3)

    # 2. Compact 2D Metal PReLU + pre-shuffle nearest (FP32, bit-exact)
    torch.manual_seed(148)
    comp_ref = (
        Compact(num_in_ch=3, num_out_ch=3, num_feat=16, num_conv=4, upscale=4).eval().to(device)
    )
    comp_opt = copy.deepcopy(comp_ref).eval()
    fast_cnn.optimize_model(comp_opt, "Compact")
    x32 = torch.rand(1, 3, 32, 32, device=device, dtype=torch.float32)
    with torch.no_grad():
        assert torch.equal(comp_opt(x32), comp_ref(x32))

    # 3. RealPLKSR Overlap-Save 64x64 FFT + Metal EA + Metal Mish (FP32, 64x64 triggers FFT!)
    torch.manual_seed(148)
    plk_ref = (
        RealPLKSR(dim=16, n_blocks=2, upscaling_factor=2, kernel_size=17, split_ratio=0.25)
        .eval()
        .to(device)
    )
    plk_opt = copy.deepcopy(plk_ref).eval()
    fast_cnn.optimize_model(plk_opt, "PLKSR")
    x64 = torch.rand(1, 3, 64, 64, device=device, dtype=torch.float32)
    with torch.no_grad():
        torch.testing.assert_close(plk_opt(x64), plk_ref(x64), rtol=1e-4, atol=5e-5)

    # 4. HAT Metal register-tiled (Nk=64) and general (Nk=144 / OCAB) bias_mask_softmax (FP32)
    torch.manual_seed(148)
    hat_ref = (
        HAT(
            upscale=2,
            in_chans=3,
            img_size=16,
            window_size=8,
            compress_ratio=4,
            squeeze_factor=4,
            conv_scale=0.01,
            overlap_ratio=0.5,
            img_range=1.0,
            depths=(2, 2),
            embed_dim=24,
            num_heads=(2, 2),
            mlp_ratio=2.0,
        )
        .eval()
        .to(device)
    )
    hat_opt = copy.deepcopy(hat_ref).eval()
    fast_cnn.optimize_model(hat_opt, "HAT")
    with torch.no_grad():
        torch.testing.assert_close(hat_opt(x32), hat_ref(x32), rtol=1e-4, atol=1e-5)

    # 5. Disable Metal kernels env var falls back cleanly
    monkeypatch.setenv(fast_cnn.DISABLE_METAL_KERNELS_ENV, "1")
    with torch.no_grad():
        torch.testing.assert_close(hat_opt(x32), hat_ref(x32), rtol=1e-4, atol=1e-5)
        assert torch.equal(comp_opt(x32), comp_ref(x32))
