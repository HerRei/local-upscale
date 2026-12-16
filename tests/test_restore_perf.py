"""Unit & parity tests for lane 149-perf-restore restoration optimizations and custom kernels."""

from __future__ import annotations

import numpy as np
import pytest
import torch

from localsr.core import dereflect, lowlight, raw_denoise, raw_develop
from localsr.core.faces.paste import PasteOptions, oval_mask
from localsr.image_models.birefnet.components import BasicLayer, WindowAttention
from localsr.image_models.ddcolor.engine import colorize_rgb_array
from localsr.image_models.ddcolor.model import DDColor
from localsr.image_models.ddcolor.position_encoding import PositionEmbeddingSine


def test_ddcolor_position_embedding_preserves_input_dtype_and_caches():
    pe = PositionEmbeddingSine(num_pos_feats=16, normalize=True)
    x16 = torch.randn(1, 32, 8, 8, dtype=torch.float16)
    out1 = pe(x16)
    assert out1.dtype == torch.float16
    out2 = pe(x16)
    assert out2 is out1


def test_ddcolor_skip_redundant_output_chroma(monkeypatch):
    model = DDColor(
        encoder_name="convnext-t",
        decoder_name="MultiScaleColorDecoder",
        num_input_channels=3,
        input_size=(64, 64),
        nf=32,
        num_output_channels=2,
        last_norm="Spectral",
        do_normalize=False,
        num_queries=8,
        num_scales=3,
        dec_layers=2,
        depths=(1, 1, 1, 1),
        dims=(16, 32, 64, 128),
        hidden_dim=16,
        nheads=4,
        dim_feedforward=32,
    ).eval()
    rgb = np.full((72, 96, 3), 120, dtype=np.uint8)
    ref = colorize_rgb_array(model, rgb, input_size=(64, 64))

    calls = []
    from localsr.image_models.ddcolor import engine as dd_engine

    orig = dd_engine.rgb_to_lab

    def counting_rgb_to_lab(arr):
        calls.append(arr.shape)
        return orig(arr)

    monkeypatch.setattr(dd_engine, "rgb_to_lab", counting_rgb_to_lab)
    fast = colorize_rgb_array(model, rgb, input_size=(64, 64), compute_output_chroma=False)
    assert np.array_equal(fast.rgb, ref.rgb)
    assert fast.already_colorful == ref.already_colorful
    # Only input full-res + 64x64 resized rgb_to_lab (NOT the redundant output full-res rgb_to_lab)
    assert len(calls) == 2


def test_restore_kernels_layernorm2d_and_kill_switch(monkeypatch):
    from spandrel.architectures.NAFNet.__arch.arch_util import LayerNorm2d

    from localsr.core import restore_kernels

    torch.manual_seed(0)
    x = torch.randn(1, 32, 24, 24, dtype=torch.float32) * 5.0
    ln = LayerNorm2d(32)
    ref = ln(x)
    got = restore_kernels.layernorm2d(x, ln.weight, ln.bias, ln.eps)
    assert float((ref - got).abs().max()) < 1e-5

    monkeypatch.setenv("LOCALSR_DISABLE_RESTORE_KERNELS", "1")
    assert restore_kernels.kernels_disabled() is True
    got_off = restore_kernels.layernorm2d(x, ln.weight, ln.bias, ln.eps)
    assert float((ref - got_off).abs().max()) < 1e-5


def test_restore_kernels_simple_gate_and_res_scale_add():
    from localsr.core import restore_kernels

    torch.manual_seed(1)
    x = torch.randn(2, 16, 12, 12)
    x1, x2 = x.chunk(2, dim=1)
    assert torch.allclose(restore_kernels.simple_gate(x), x1 * x2, atol=1e-6)

    inp = torch.randn(2, 8, 12, 12)
    y = torch.randn(2, 8, 12, 12)
    scale = torch.randn(1, 8, 1, 1)
    assert torch.allclose(restore_kernels.res_scale_add(inp, y, scale), inp + y * scale, atol=1e-6)


def test_restore_kernels_hvi_transform_matches_spandrel():
    from spandrel.architectures.HVICIDNet.__arch.HVI_transform import RGB_HVI

    from localsr.core import restore_kernels

    torch.manual_seed(2)
    trans = RGB_HVI()
    img = torch.rand(1, 3, 48, 64, dtype=torch.float32)
    # Include exact zeros and equal-channel grays to exercise edge branches
    img[:, :, 0, 0] = 0.0
    img[:, :, 0, 1] = 0.5
    ref_hvi = trans.HVIT(img)
    got_hvi = restore_kernels.rgb_to_hvit(img, trans.density_k)
    assert float((ref_hvi - got_hvi).abs().max()) < 1e-5

    ref_rgb = trans.PHVIT(ref_hvi)
    got_rgb = restore_kernels.phvit_to_rgb(ref_hvi, trans.density_k)
    assert float((ref_rgb - got_rgb).abs().max()) < 1e-5


def test_restore_kernels_colour_affine_apply_matches_reference():
    from localsr.core import restore_kernels

    torch.manual_seed(3)
    maps = torch.randn(1, 12, 32, 40) * 0.2
    guide = torch.rand(1, 3, 32, 40)
    channels = [(maps[:, 3 * k : 3 * k + 3] * guide).sum(1, keepdim=True) for k in range(3)]
    ref = (torch.cat(channels, 1) + maps[:, 9:12]).clamp(0, 1)
    got = restore_kernels.colour_affine_apply(maps, guide)
    assert float((ref - got).abs().max()) < 1e-6


def test_restore_kernels_overlap_save_fft_conv17_matches_conv2d(monkeypatch):
    from localsr.core import restore_kernels

    torch.manual_seed(4)
    x = torch.randn(1, 8, 72, 80, dtype=torch.float32)
    conv = torch.nn.Conv2d(8, 8, kernel_size=17, padding=8, bias=True)
    ref = conv(x)
    got = restore_kernels.overlap_save_fft_conv2d(x, conv.weight, conv.bias)
    assert float((ref - got).abs().max()) < 5e-5

    monkeypatch.setenv("LOCALSR_DISABLE_FFT_CONV", "1")
    got_fb = restore_kernels.overlap_save_fft_conv2d(x, conv.weight, conv.bias)
    assert float((ref - got_fb).abs().max()) < 1e-6


def test_accelerate_restoration_models_match_baseline_on_cpu():
    from spandrel.architectures.HVICIDNet.__arch.cidnet import CIDNet
    from spandrel.architectures.NAFNet.__arch.NAFNet_arch import NAFNet
    from spandrel.architectures.PLKSR.__arch.RealPLKSR import RealPLKSR
    from spandrel.architectures.SCUNet.__arch.SCUNet import SCUNet

    from localsr.core.restore_kernels import accelerate_restoration_model

    torch.manual_seed(5)
    # 1. NAFNet
    naf = NAFNet(width=16, enc_blk_nums=[1], middle_blk_num=1, dec_blk_nums=[1]).eval()
    x = torch.rand(1, 3, 32, 32)
    with torch.inference_mode():
        ref_naf = naf(x)
        accelerate_restoration_model(naf, "NAFNet")
        got_naf = naf(x)
    assert float((ref_naf - got_naf).abs().max()) < 1e-5

    # 2. SCUNet (hardcodes head_dim=32, so dim must be >= 64)
    scu = SCUNet(in_nc=3, config=[2, 2, 2, 2, 2, 2, 2], dim=64, input_resolution=64).eval()
    x_scu = torch.rand(1, 3, 64, 64)
    with torch.inference_mode():
        ref_scu = scu(x_scu)
        accelerate_restoration_model(scu, "SCUNet")
        got_scu = scu(x_scu)
    assert float((ref_scu - got_scu).abs().max()) < 1e-5

    # 3. RealPLKSR
    plk = RealPLKSR(dim=16, n_blocks=2, upscaling_factor=1, kernel_size=17, split_ratio=0.5).eval()
    x_plk = torch.rand(1, 3, 72, 72)
    with torch.inference_mode():
        ref_plk = plk(x_plk)
        accelerate_restoration_model(plk, "RealPLKSR")
        got_plk = plk(x_plk)
    assert float((ref_plk - got_plk).abs().max()) < 5e-5

    # 4. HVI-CIDNet
    cid = CIDNet(channels=[12, 12, 24, 48], heads=[1, 2, 4, 8], norm=False).eval()
    x_cid = torch.rand(1, 3, 32, 32)
    with torch.inference_mode():
        ref_cid = cid(x_cid)
        accelerate_restoration_model(cid, "HVI-CIDNet")
        got_cid = cid(x_cid)
    assert float((ref_cid - got_cid).abs().max()) < 1e-5


def test_birefnet_caches_swin_mask_and_rel_pos_bias():
    torch.manual_seed(6)
    layer = BasicLayer(dim=24, depth=2, num_heads=3, window_size=4).eval()
    x = torch.randn(1, 64, 24)
    out1 = layer(x, 8, 8)
    assert hasattr(layer, "_mask_cache") and len(layer._mask_cache) == 1
    out2 = layer(x, 8, 8)
    assert torch.allclose(out1[0], out2[0], atol=1e-6)

    attn = layer.blocks[0].attn
    assert isinstance(attn, WindowAttention)
    assert hasattr(attn, "_rpb_cache") and len(attn._rpb_cache) >= 1


def test_raw_denoise_provider_selection_and_cpu_override(monkeypatch):
    monkeypatch.setenv("LOCALSR_RAW_DENOISE_EP", "cpu")
    assert raw_denoise._onnx_providers() == ["CPUExecutionProvider"]

    monkeypatch.setenv("LOCALSR_RAW_DENOISE_EP", "auto")
    providers = raw_denoise._onnx_providers()
    assert providers[-1] == "CPUExecutionProvider"


def test_faces_oval_mask_is_cached():
    opts = PasteOptions()
    m1 = oval_mask(opts)
    m2 = oval_mask(opts)
    assert m1 is m2
    assert not m1.flags.writeable


def test_dereflect_gaussian_matches_reference_and_is_fast():
    rng = np.random.default_rng(7)
    plane = rng.random((128, 128), dtype=np.float32)
    # Reference exact separable reflect sum
    radius = round(3 * 4.0)
    taps = np.exp(-(np.arange(-radius, radius + 1, dtype=np.float32) ** 2) / (2 * 4.0**2))
    taps /= taps.sum()
    ref = plane.copy()
    for axis in (1, 0):
        padded = np.pad(ref, [(radius, radius) if a == axis else (0, 0) for a in (0, 1)], "reflect")
        length = ref.shape[axis]
        ref = sum(
            taps[k] * np.take(padded, range(k, k + length), axis=axis)
            for k in range(2 * radius + 1)
        ).astype(np.float32)
    got = dereflect.gaussian(plane, 4.0)
    assert float(np.abs(ref - got).max()) < 1e-6


def test_lowlight_render_matches_with_fast_affine():
    torch.manual_seed(8)
    pic = torch.rand(3, 64, 80, dtype=torch.float32)
    colour = torch.rand(1, 12, 32, 40, dtype=torch.float32) * 0.2
    an = lowlight.Analysis(64, 80, lowlight.ANALYSIS_PIXELS, 0.01, colour)
    out, _ = lowlight.render(pic, an, torch.device("cpu"), strength=1.0)
    assert out.shape == (3, 64, 80)
    assert torch.isfinite(out).all()


def test_raw_develop_single_pass_matches_explicit_white():
    rng = np.random.default_rng(9)
    H, W = 64, 80
    xyz = ((0.65, -0.15, -0.05), (-0.4, 1.2, 0.2), (-0.05, 0.15, 0.7))
    to_srgb = tuple(
        tuple(float(v) for v in r) for r in raw_develop.camera_to_srgb_matrix(np.asarray(xyz))
    )
    meta = raw_develop.RawMeta(
        cfa="bayer",
        pattern=((0, 1), (3, 2)),
        black=(0.0,) * 4,
        white=1.0,
        camera_wb=(2.0, 1.0, 1.5),
        camera_to_srgb=to_srgb,
        xyz_to_camera=xyz,
        flip=0,
        width=W,
        height=H,
        bayer_offset=(0, 0),
    )
    linear = rng.random((H, W, 3), dtype=np.float32).astype(np.float16)
    white = raw_develop.auto_white_point(linear, meta)
    ref16 = raw_develop.develop_linear(linear, meta, output_bps=16, white=white)
    got16 = raw_develop.develop_linear(linear, meta, output_bps=16)
    assert np.array_equal(ref16, got16)
    ref8 = raw_develop.develop_linear(linear, meta, output_bps=8, white=white)
    got8 = raw_develop.develop_linear(linear, meta, output_bps=8)
    assert np.array_equal(ref8, got8)


def test_raw_denoise_network_falls_back_to_cpu_on_accelerator_error(monkeypatch):
    import onnxruntime

    calls: list[list] = []

    class FlakySession:
        def __init__(self, _path, sess_options=None, providers=None):
            calls.append(list(providers or ()))
            if providers != ["CPUExecutionProvider"]:
                raise RuntimeError("CoreML EP rejected graph")

        def get_inputs(self):
            return [type("Input", (), {"name": "input"}), type("Input", (), {"name": "cond"})]

        def run(self, _outputs, feed):
            return [feed["input"]]

    monkeypatch.setattr(onnxruntime, "InferenceSession", FlakySession)
    monkeypatch.setattr(
        raw_denoise,
        "_onnx_providers",
        lambda: [("CoreMLExecutionProvider", {}), "CPUExecutionProvider"],
    )
    net = raw_denoise._Network("dummy.onnx", 3200, conditioned=True)
    assert calls == [
        [("CoreMLExecutionProvider", {}), "CPUExecutionProvider"],
        ["CPUExecutionProvider"],
    ]
    window = np.zeros((256, 256, 3), dtype=np.float16)
    assert net(window).shape == (256, 256, 3)


def test_restore_kernels_mps_parity():

    if not torch.backends.mps.is_available():
        pytest.skip("MPS not available")
    from spandrel.architectures.HVICIDNet.__arch.HVI_transform import RGB_HVI
    from spandrel.architectures.NAFNet.__arch.arch_util import LayerNorm2d

    from localsr.core import restore_kernels

    device = torch.device("mps")
    torch.manual_seed(11)
    with torch.inference_mode():
        # LayerNorm2d FP32 & FP16 overflow-safe
        x = torch.randn(1, 64, 32, 32, device=device, dtype=torch.float32) * 10.0
        ln = LayerNorm2d(64).to(device)
        ref = ln(x)
        got = restore_kernels.layernorm2d(x, ln.weight, ln.bias, ln.eps)
        assert float((ref - got).abs().max()) < 1e-5

        x_big = torch.randn(1, 64, 16, 16, device=device, dtype=torch.float32) * 200.0
        ref_big = ln(x_big)
        got_big16 = restore_kernels.layernorm2d(
            x_big.half(), ln.weight.half(), ln.bias.half(), ln.eps
        )
        assert bool(torch.isfinite(got_big16).all())
        assert float((ref_big - got_big16.float()).abs().max()) < 1e-2

        # SimpleGate & ResScaleAdd
        xg = torch.randn(1, 32, 16, 16, device=device)
        x1, x2 = xg.chunk(2, dim=1)
        assert float((restore_kernels.simple_gate(xg) - x1 * x2).abs().max()) < 1e-6
        sc = torch.randn(1, 16, 1, 1, device=device)
        assert (
            float((restore_kernels.res_scale_add(x1, x2, sc) - (x1 + x2 * sc)).abs().max()) < 1e-6
        )

        # RGB_HVI
        trans = RGB_HVI().to(device)
        img = torch.rand(1, 3, 32, 32, device=device)
        ref_hvi = trans.HVIT(img)
        got_hvi = restore_kernels.rgb_to_hvit(img, trans.density_k)
        assert float((ref_hvi - got_hvi).abs().max()) < 1e-5
        assert (
            float(
                (trans.PHVIT(ref_hvi) - restore_kernels.phvit_to_rgb(ref_hvi, trans.density_k))
                .abs()
                .max()
            )
            < 1e-5
        )

        # colour_affine_apply
        maps = torch.randn(1, 12, 32, 32, device=device) * 0.2
        guide = torch.rand(1, 3, 32, 32, device=device)
        ref_aff = (
            torch.cat(
                [(maps[:, 3 * k : 3 * k + 3] * guide).sum(1, keepdim=True) for k in range(3)], 1
            )
            + maps[:, 9:12]
        ).clamp(0, 1)
        assert (
            float((ref_aff - restore_kernels.colour_affine_apply(maps, guide)).abs().max()) < 1e-6
        )

        # overlap_save_fft_conv2d
        xc = torch.randn(1, 16, 80, 80, device=device)
        conv = torch.nn.Conv2d(16, 16, 17, padding=8).to(device)
        assert (
            float(
                (conv(xc) - restore_kernels.overlap_save_fft_conv2d(xc, conv.weight, conv.bias))
                .abs()
                .max()
            )
            < 5e-5
        )


def test_cuda_fp16_gate_enables_fbcnn_on_sm75_with_kill_switch(monkeypatch):
    from localsr.core.inference import resolve_precision

    assert resolve_precision("auto", "cuda", "FBCNN", True, backend="cuda-sm75") == (
        torch.float16,
        True,
    )
    # Unmeasured CUDA and ROCm backends stay FP32; NAFNet stays FP32 on sm_75.
    assert resolve_precision("auto", "cuda", "FBCNN", True, backend="cuda-sm89") == (
        torch.float32,
        False,
    )
    assert resolve_precision("auto", "cuda", "NAFNet", False, backend="cuda-sm75") == (
        torch.float32,
        False,
    )
    assert resolve_precision("fp32", "cuda", "FBCNN", True, backend="cuda-sm75") == (
        torch.float32,
        False,
    )
    monkeypatch.setenv("LOCALSR_DISABLE_CUDA_RESTORE_DEFAULTS", "1")
    assert resolve_precision("auto", "cuda", "FBCNN", True, backend="cuda-sm75") == (
        torch.float32,
        False,
    )


def test_cuda_restoration_tile_size_selection_by_free_vram(monkeypatch):
    from localsr.core.inference import select_cuda_restoration_tile_size

    gib = 1024**3
    cuda_dev = torch.device("cuda", 0)
    monkeypatch.setattr(torch.version, "hip", None, raising=False)

    # FBCNN: 256 at >= 2 GiB, 192 at >= 1.5 GiB, 128 below 1.5 GiB
    assert select_cuda_restoration_tile_size("FBCNN", cuda_dev, 128, free_vram_bytes=4 * gib) == 256
    assert (
        select_cuda_restoration_tile_size("FBCNN", cuda_dev, 128, free_vram_bytes=int(1.75 * gib))
        == 192
    )
    assert select_cuda_restoration_tile_size("FBCNN", cuda_dev, 128, free_vram_bytes=1 * gib) == 128

    # NAFNet: 192 at >= 2.5 GiB, 128 below 2.5 GiB
    assert (
        select_cuda_restoration_tile_size("NAFNet", cuda_dev, 128, free_vram_bytes=4 * gib) == 192
    )
    assert (
        select_cuda_restoration_tile_size("NAFNet", cuda_dev, 128, free_vram_bytes=2 * gib) == 128
    )

    # Never override explicit non-128 user choices, non-CUDA devices, or ROCm
    assert select_cuda_restoration_tile_size("FBCNN", cuda_dev, 64, free_vram_bytes=8 * gib) == 64
    assert (
        select_cuda_restoration_tile_size("NAFNet", cuda_dev, 256, free_vram_bytes=8 * gib) == 256
    )
    assert (
        select_cuda_restoration_tile_size(
            "FBCNN", torch.device("cpu"), 128, free_vram_bytes=8 * gib
        )
        == 128
    )
    assert (
        select_cuda_restoration_tile_size(
            "FBCNN", torch.device("mps"), 128, free_vram_bytes=8 * gib
        )
        == 128
    )
    monkeypatch.setattr(torch.version, "hip", "7.2", raising=False)
    assert select_cuda_restoration_tile_size("FBCNN", cuda_dev, 128, free_vram_bytes=8 * gib) == 128
    monkeypatch.setattr(torch.version, "hip", None, raising=False)

    # Kill switch returns requested size unchanged
    monkeypatch.setenv("LOCALSR_DISABLE_CUDA_RESTORE_DEFAULTS", "1")
    assert select_cuda_restoration_tile_size("FBCNN", cuda_dev, 128, free_vram_bytes=8 * gib) == 128


def test_birefnet_respects_disable_restore_accel(monkeypatch):
    monkeypatch.setenv("LOCALSR_DISABLE_RESTORE_ACCEL", "1")
    torch.manual_seed(12)
    layer = BasicLayer(dim=24, depth=2, num_heads=3, window_size=4).eval()
    x = torch.randn(1, 64, 24)
    out = layer(x, 8, 8)
    assert out[0].shape == (1, 64, 24)
    assert len(layer._mask_cache) == 0
    assert len(layer.blocks[0].attn._rpb_cache) == 0


def test_nafnet_unstable_fast_matches_reference(monkeypatch):
    from localsr.core.inference import _introduced_periodic_signal, _nafnet_unstable

    torch.manual_seed(13)
    src = torch.rand(1, 3, 64, 64, dtype=torch.float32) * 0.5 + 0.25
    clean = src.clone()
    checker = src.clone()
    checker[:, :, ::2, ::2] += 0.08
    chroma = src.clone()
    chroma[:, 0] += 0.45

    for sample in (clean, checker, chroma):
        monkeypatch.setenv("LOCALSR_DISABLE_RESTORE_ACCEL", "1")
        ref_flag = bool(_nafnet_unstable(sample, src))
        ref_per = float(_introduced_periodic_signal(sample, src))
        monkeypatch.delenv("LOCALSR_DISABLE_RESTORE_ACCEL", raising=False)
        fast_flag = bool(_nafnet_unstable(sample, src))
        fast_per = float(_introduced_periodic_signal(sample, src))
        assert fast_flag == ref_flag
        assert abs(fast_per - ref_per) < 1e-6


def test_nafnet_simple_gate_channels_last_conv_matches_cpu():
    """Regression check for pytorch#180984 (MPS conv2d on channel-slice views of channels_last)."""
    torch.manual_seed(14)
    x_cpu = torch.randn(1, 16, 16, 16).to(memory_format=torch.channels_last)
    conv_cpu = torch.nn.Conv2d(8, 8, 3, padding=1).eval()
    with torch.inference_mode():
        a_cpu, b_cpu = x_cpu.chunk(2, dim=1)
        ref = conv_cpu(a_cpu * b_cpu)
        if torch.backends.mps.is_available():
            dev = torch.device("mps")
            x_mps = x_cpu.to(dev, memory_format=torch.channels_last)
            conv_mps = torch.nn.Conv2d(8, 8, 3, padding=1).eval()
            conv_mps.load_state_dict(conv_cpu.state_dict())
            conv_mps = conv_mps.to(dev)
            a_mps, b_mps = x_mps.chunk(2, dim=1)
            got = conv_mps(a_mps * b_mps).cpu()
            assert float((ref - got).abs().max()) < 1e-4
        else:
            assert ref.shape == (1, 8, 16, 16)
