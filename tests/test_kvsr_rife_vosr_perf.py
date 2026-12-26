"""Tests for Kandinsky VSR 2.0, VOSR 2.0, and RIFE 4.26 performance optimizations.

Verifies:
- KVSR pre-upsample FiLM commutation (1x1x1 conv_y/conv_b run at latent resolution);
- KVSR MLX DiT + custom Metal 64x64 NABLA attention + MLX KVAE parity and env switches;
- VOSR DINOv2 pos_embed cache, LightningDiT t=1 cache, and MLX backend parity;
- RIFE batched-channel IFNet (<= 4 full-res planes), cross-pair encode cache, and MLX/Metal kernels.
"""

from __future__ import annotations

import numpy as np
import pytest
import torch
import torch.nn.functional as F


# ---------------------------------------------------------------------------
# 1. Kandinsky VSR 2.0
# ---------------------------------------------------------------------------
def test_kvsr_spatial_norm_runs_film_convs_at_latent_resolution():
    """KV1: conv_y and conv_b (1x1x1) must run on latent zq before nearest upsampling."""
    from diffusers.models.autoencoders.autoencoder_kandinsky6_sr import Kandinsky6SRSpatialNorm3D

    from localsr.video_models.kandinsky_vsr.pipeline import lean_decoder

    torch.manual_seed(0)
    norm = Kandinsky6SRSpatialNorm3D(num_channels=8, zq_channels=4).eval()
    hidden = torch.randn(1, 8, 5, 16, 16)
    zq = torch.randn(1, 4, 2, 2, 2)

    with torch.inference_mode():
        ref = norm(hidden, zq, norm.make_cache())

    seen_shapes: list[tuple[int, ...]] = []
    orig_conv_y = norm.conv_y.forward

    def spy_conv_y(inp):
        seen_shapes.append(tuple(inp.shape))
        return orig_conv_y(inp)

    norm.conv_y.forward = spy_conv_y
    with torch.inference_mode(), lean_decoder(norm):
        out = norm(hidden, zq, norm.make_cache())

    torch.testing.assert_close(out, ref, atol=1e-5, rtol=1e-5)
    # Must operate at latent resolution (2, 2), NOT upsampled pixel resolution (16, 16).
    assert seen_shapes, "conv_y was never called"
    assert all(s[-2:] == (2, 2) for s in seen_shapes), (
        f"Expected conv_y to run at latent spatial size (2, 2), got {seen_shapes}"
    )


def test_kvsr_latent_upscaler_norm_runs_film_convs_at_latent_resolution():
    """KV1: LatentUpscalerModulatedNorm must also commute 1x1x1 convs before upsampling."""
    from diffusers.models.latent_upscaler.latent_upscaler_kandinsky6_sr import (
        Kandinsky6SRLatentUpscalerModulatedNorm,
    )

    from localsr.video_models.kandinsky_vsr.pipeline import lean_upscaler

    torch.manual_seed(1)
    norm = Kandinsky6SRLatentUpscalerModulatedNorm(num_channels=8, zq_channels=4).eval()
    hidden = torch.randn(1, 8, 3, 16, 16)
    zq = torch.randn(1, 4, 3, 4, 4)

    with torch.inference_mode():
        ref = norm(hidden, zq)

    seen_shapes: list[tuple[int, ...]] = []
    orig_conv_y = norm.conv_y.forward

    def spy_conv_y(inp):
        seen_shapes.append(tuple(inp.shape))
        return orig_conv_y(inp)

    norm.conv_y.forward = spy_conv_y
    with torch.inference_mode(), lean_upscaler(norm):
        out = norm(hidden, zq)

    torch.testing.assert_close(out, ref, atol=1e-5, rtol=1e-5)
    assert seen_shapes and all(s[-2:] == (4, 4) for s in seen_shapes), (
        f"Expected conv_y at latent size (4, 4), got {seen_shapes}"
    )


# ---------------------------------------------------------------------------
# 2. VOSR 2.0
# ---------------------------------------------------------------------------
def test_vosr_dino_caches_interpolated_pos_encoding(monkeypatch):
    """VO3: DINOv2 interpolate_pos_encoding must cache bicubic resize for repeated tile size."""
    from localsr.image_models.vosr.dino import DinoVisionTransformer

    torch.manual_seed(2)
    dino = DinoVisionTransformer(
        img_size=56, patch_size=14, embed_dim=16, depth=1, num_heads=2
    ).eval()
    calls = 0
    real_interp = F.interpolate

    def counted_interp(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_interp(*args, **kwargs)

    monkeypatch.setattr(F, "interpolate", counted_interp)
    x = torch.randn(1, 3, 28, 28)
    with torch.inference_mode():
        y1 = dino(x)
        y2 = dino(x)
    torch.testing.assert_close(y1, y2, atol=0, rtol=0)
    assert calls == 1, f"Expected 1 bicubic pos_embed resize across 2 identical tiles, got {calls}"


def test_vosr_dit_caches_constant_timestep_modulation(monkeypatch):
    """VO3: LightningDiT always runs at t=1 and must cache timestep/t_block across tiles."""
    from localsr.image_models.vosr.dit import LightningDiT

    torch.manual_seed(3)
    dit = LightningDiT(dim=16, heads=2, depth=2, vision_dim=16, channels=2, train_side=2).eval()
    calls = 0
    orig_t = dit.t_embedder.forward

    def counted_t(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_t(*args, **kwargs)

    monkeypatch.setattr(dit.t_embedder, "forward", counted_t)
    x = torch.randn(1, 4, 4, 4)
    z = torch.randn(1, 4, 16)
    with torch.inference_mode():
        y1 = dit(x, z)
        y2 = dit(x, z)
    torch.testing.assert_close(y1, y2, atol=0, rtol=0)
    assert calls == 1, f"Expected 1 t_embedder call across 2 identical tiles, got {calls}"


# ---------------------------------------------------------------------------
# 3. RIFE 4.26
# ---------------------------------------------------------------------------
def test_rife_ifnet_batches_grid_sample_across_channels(monkeypatch):
    """R1: IFNet must batch multi-channel grid_sample calls (<= 4 planes) instead of 1-channel loops."""
    from localsr.video_models.rife.ifnet import IFNet

    torch.manual_seed(4)
    model = IFNet().eval()
    calls = 0
    real_gs = F.grid_sample

    def counted_gs(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_gs(*args, **kwargs)

    monkeypatch.setattr(F, "grid_sample", counted_gs)
    i0 = torch.rand(1, 3, 64, 64)
    i1 = torch.rand(1, 3, 64, 64)
    with torch.inference_mode():
        model(i0, i1, 0.5, [16.0, 8.0, 4.0, 2.0, 1.0])
    # 4 blocks * 2 img warps + 4 blocks * 2 feat warps + 2 final warps = 18 batched calls
    # (vs 54 calls when splitting 3- and 4-channel tensors one plane at a time).
    assert calls <= 18, f"Expected <= 18 batched grid_sample calls, got {calls}"


def test_rife_synthesizer_reuses_encoded_frame_across_consecutive_pairs(tmp_path, monkeypatch):
    """R5: Consecutive pairs (A, B) and (B, C) must reuse B's encoded features instead of encoding twice."""
    from localsr.video_models.rife.engine import RifeSynthesizer
    from localsr.video_models.rife.ifnet import IFNet

    model = IFNet()
    ckpt = tmp_path / "flownet.pkl"
    torch.save({f"module.{k}": v for k, v in model.state_dict().items()}, ckpt)
    synth = RifeSynthesizer(ckpt, "cpu")

    encode_calls = 0
    orig_encode = synth.model.encode.forward

    def counted_encode(*args, **kwargs):
        nonlocal encode_calls
        encode_calls += 1
        return orig_encode(*args, **kwargs)

    monkeypatch.setattr(synth.model.encode, "forward", counted_encode)

    rng = np.random.default_rng(5)
    a = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
    b = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
    c = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)

    out1 = synth.synthesize(a, b, [0.25, 0.5, 0.75])
    out2 = synth.synthesize(b, c, [0.25, 0.5, 0.75])
    assert len(out1) == 3 and len(out2) == 3
    assert encode_calls == 3, (
        f"Expected 3 Head.encode calls for (A, B) + (B, C) with cross-pair reuse, got {encode_calls}"
    )


def test_kvsr_nabla_sdpa_skips_redundant_mask_sync(monkeypatch):
    """KV4: NablaSDPAttention must skip nabla_dense_mask when sta_mask is dense and
    avoid per-block mask.all() GPU->CPU syncs when sta_mask is sparse."""
    from diffusers.models.transformers.transformer_kandinsky6_sr import (
        Kandinsky6SRTransformer3DModel,
    )

    from localsr.video_models.kandinsky_vsr import pipeline as kp

    torch.manual_seed(6)
    tr = Kandinsky6SRTransformer3DModel(
        in_visual_dim=4,
        out_visual_dim=40,
        time_dim=32,
        model_dim=64,
        ff_dim=128,
        num_visual_blocks=2,
        axes_dims=(8, 12, 12),
        tile_sizes=((256, 256),),
    ).eval()
    kp.use_sdpa_attention(tr, 64)
    # 1 frame, 8x8 -> 64 tokens = 1 block -> sta_mask is all True (1x1)
    hs = torch.randn(1, 1, 8, 8, 9)
    ts = torch.tensor([500.0])

    monkeypatch.setenv("LOCALSR_KVSR_SKIP_DENSE_SYNC", "0")
    with torch.inference_mode():
        ref = tr(hidden_states=hs, timestep=ts, return_dict=False)[0]

    nabla_calls = 0
    orig_nabla = kp.nabla_dense_mask

    def spy_nabla(*args, **kwargs):
        nonlocal nabla_calls
        nabla_calls += 1
        return orig_nabla(*args, **kwargs)

    monkeypatch.setattr(kp, "nabla_dense_mask", spy_nabla)
    monkeypatch.setenv("LOCALSR_KVSR_SKIP_DENSE_SYNC", "1")
    with torch.inference_mode():
        opt = tr(hidden_states=hs, timestep=ts, return_dict=False)[0]

    torch.testing.assert_close(opt, ref, atol=0, rtol=0)
    assert nabla_calls == 0, (
        f"Expected 0 nabla_dense_mask calls on all-True sta_mask, got {nabla_calls}"
    )


def test_frame_signature_and_ssim_match_naive_reference():
    """R5: Toeplitz _ssim and linear-luma-commuted frame_signature match naive formulas."""
    from localsr.core.frame_interpolation import _ssim, frame_signature

    rng = np.random.default_rng(7)
    rgb_a = rng.integers(0, 256, (180, 320, 3), dtype=np.uint8)
    rgb_b = rng.integers(0, 256, (180, 320, 3), dtype=np.uint8)
    # Read-only view must also work without warnings or errors.
    rgb_ro = rgb_a.copy()
    rgb_ro.setflags(write=False)

    sig_a = frame_signature(rgb_a)
    sig_ro = frame_signature(rgb_ro)
    sig_b = frame_signature(rgb_b)
    np.testing.assert_array_equal(sig_a.fine, sig_ro.fine)
    np.testing.assert_array_equal(sig_a.coarse, sig_ro.coarse)

    # Naive reference for frame_signature
    sample = np.asarray(rgb_a[:, :, :3], dtype=np.float32)
    luma = torch.from_numpy(sample @ np.array([0.299, 0.587, 0.114], dtype=np.float32))
    ref_fine = F.adaptive_avg_pool2d(torch.from_numpy(sample).permute(2, 0, 1)[None], (90, 160))[
        0
    ].numpy()
    ref_coarse = F.adaptive_avg_pool2d(luma[None, None], (32, 32))[0, 0].numpy()
    np.testing.assert_allclose(sig_a.fine, ref_fine, atol=0, rtol=0)
    np.testing.assert_allclose(sig_a.coarse, ref_coarse, atol=1e-3, rtol=0)

    # Naive reference for _ssim
    taps = np.exp(-((np.arange(11) - 5) ** 2) / (2 * 1.5**2))
    taps /= taps.sum()

    def naive_blur(v):
        rows = np.apply_along_axis(np.convolve, 0, v, taps, mode="valid")
        return np.apply_along_axis(np.convolve, 1, rows, taps, mode="valid")

    a64, b64 = sig_a.coarse.astype(np.float64), sig_b.coarse.astype(np.float64)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    ma, mb = naive_blur(a64), naive_blur(b64)
    va = naive_blur(a64 * a64) - ma**2
    vb = naive_blur(b64 * b64) - mb**2
    cov = naive_blur(a64 * b64) - ma * mb
    ref_ssim = float(
        (((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma**2 + mb**2 + c1) * (va + vb + c2))).mean()
    )
    assert abs(_ssim(sig_a.coarse, sig_b.coarse) - ref_ssim) < 1e-12


def _has_mlx_gpu() -> bool:
    try:
        import mlx.core as mx

        return bool(mx.is_available(mx.gpu))
    except Exception:
        return False


_MLX_GPU = pytest.mark.skipif(not _has_mlx_gpu(), reason="requires Apple Silicon MLX GPU")


@_MLX_GPU
@pytest.mark.parametrize("dtype_name", ["fp16", "bf16"])
def test_kvsr_metal_nabla_kernel_matches_reference(monkeypatch, dtype_name):
    """Custom Metal 64x64 NABLA attention must match reference fallback and support env opt-out."""
    import mlx.core as mx

    from localsr.video_models.kandinsky_vsr.mlx_nabla_attn import (
        nabla_attention_reference,
        nabla_block_sparse_attention,
    )

    mx_dtype = mx.float16 if dtype_name == "fp16" else mx.bfloat16
    rng = np.random.default_rng(10)
    q = mx.array(rng.standard_normal((1, 4, 192, 64), dtype=np.float32) * 0.25).astype(mx_dtype)
    k = mx.array(rng.standard_normal((1, 4, 192, 64), dtype=np.float32) * 0.25).astype(mx_dtype)
    v = mx.array(rng.standard_normal((1, 4, 192, 64), dtype=np.float32) * 0.25).astype(mx_dtype)
    # 3 blocks x 3 blocks with non-trivial sparsity + an all-zero row edge case
    mask_np = np.array(
        [
            [True, False, True],
            [False, True, True],
            [False, False, False],
        ],
        dtype=bool,
    )
    mask = mx.array(np.broadcast_to(mask_np[None, None], (1, 4, 3, 3)).copy())

    with mx.stream(mx.gpu):
        monkeypatch.setenv("LOCALSR_KVSR_METAL_NABLA", "1")
        out_metal = nabla_block_sparse_attention(q, k, v, mask)
        monkeypatch.setenv("LOCALSR_KVSR_METAL_NABLA", "0")
        out_fallback = nabla_block_sparse_attention(q, k, v, mask)
        out_ref = nabla_attention_reference(q, k, v, mask)
        mx.eval(out_metal, out_fallback, out_ref)

    np.testing.assert_array_equal(
        np.array(out_fallback.astype(mx.float32)), np.array(out_ref.astype(mx.float32))
    )
    # Rows 0..127 (active blocks) must closely match reference; rows 128..191 (count=0) must be finite zeros.
    m_np = np.array(out_metal.astype(mx.float32))
    r_np = np.array(out_ref.astype(mx.float32))
    tol = 5e-3 if dtype_name == "fp16" else 2e-2
    assert float(np.abs(m_np[:, :, :128] - r_np[:, :, :128]).max()) < tol
    assert np.all(m_np[:, :, 128:] == 0.0)


@_MLX_GPU
def test_kvsr_q8_0_lossless_packing_and_mlx_dit_parity():
    """Lossless Q8_0 -> MLX affine packing and MLXKVSRDiT forward match PyTorch reference."""
    import mlx.core as mx
    from diffusers.models.transformers.transformer_kandinsky6_sr import (
        Kandinsky6SRTransformer3DModel,
    )

    from localsr.video_models.kandinsky_vsr import pipeline as kp
    from localsr.video_models.kandinsky_vsr.mlx_dit import (
        from_torch_transformer,
        pack_q8_0_lossless,
    )

    # 1. Exact Q8_0 packing identity (dequantized in fp32 for exact check, and in fp16 within fp16 ULP)
    rng = np.random.default_rng(11)
    qw = rng.integers(-128, 128, size=(64, 128), dtype=np.int8)
    sc = (rng.uniform(0.001, 0.05, size=(64, 4))).astype(np.float16)
    packed, scales, biases = pack_q8_0_lossless(qw, sc)
    deq_f32 = np.array(
        mx.dequantize(
            packed, scales.astype(mx.float32), biases.astype(mx.float32), group_size=32, bits=8
        )
    )
    ref_deq = (
        qw.astype(np.float32).reshape(64, 4, 32) * sc.astype(np.float32)[:, :, None]
    ).reshape(64, 128)
    np.testing.assert_allclose(deq_f32, ref_deq, atol=1e-6, rtol=1e-6)
    deq_f16 = np.array(
        mx.dequantize(packed, scales, biases, group_size=32, bits=8).astype(mx.float32)
    )
    np.testing.assert_allclose(deq_f16, ref_deq, atol=3e-3, rtol=1e-3)

    # 2. Tiny KVSR transformer parity (PyTorch FP32 vs MLX FP32 with fused QKV)
    torch.manual_seed(12)
    tr = Kandinsky6SRTransformer3DModel(
        in_visual_dim=4,
        out_visual_dim=40,
        time_dim=32,
        model_dim=64,
        ff_dim=128,
        num_visual_blocks=2,
        axes_dims=(16, 24, 24),
        tile_sizes=((256, 256),),
    ).eval()
    kp.use_sdpa_attention(tr, 64)
    mlx_dit = from_torch_transformer(tr, dtype=mx.float32)

    hs = torch.randn(1, 1, 8, 8, 9)
    ts = torch.tensor([500.0])
    with torch.inference_mode():
        pt_out = tr(hidden_states=hs, timestep=ts, return_dict=False)[0].numpy()
    with mx.stream(mx.gpu):
        mx_out = mlx_dit(mx.array(hs.numpy()), mx.array(ts.numpy()))
        mx.eval(mx_out)
    np.testing.assert_allclose(np.array(mx_out), pt_out, atol=2e-3, rtol=2e-3)


@_MLX_GPU
@pytest.mark.parametrize("conv2d_taps", ["0", "1"])
def test_kvsr_mlx_kvae_matches_pytorch(monkeypatch, conv2d_taps):
    """MLXKVAEEncoder and MLXKVAEDecoder (conv3d & conv2d_taps) match PyTorch."""
    import mlx.core as mx
    from diffusers.models.autoencoders.autoencoder_kandinsky6_sr import Kandinsky6SRVAE

    from localsr.video_models.kandinsky_vsr import pipeline as kp
    from localsr.video_models.kandinsky_vsr.mlx_kvae import MLXKVAEDecoder, MLXKVAEEncoder

    monkeypatch.setenv("LOCALSR_KVSR_MLX_CONV2D_TAPS", conv2d_taps)
    torch.manual_seed(13)
    vae = Kandinsky6SRVAE(
        latent_channels=4,
        encoder_block_out_channels=(4, 8, 8, 8, 8),
        decoder_block_out_channels=(4, 8, 8, 8, 8),
        layers_per_block=1,
    ).eval()
    vid = torch.randn(1, 3, 5, 32, 32)
    with torch.inference_mode():
        pt_lat = kp.encode_latents(vae, vid, segment=4)
        pt_dec = kp.decode_latents(vae, pt_lat, segment=4)

    enc_mx = MLXKVAEEncoder.from_torch(vae, dtype=mx.float32)
    dec_mx = MLXKVAEDecoder.from_torch(vae, dtype=mx.float32)
    with mx.stream(mx.gpu):
        mx_lat = enc_mx.encode_video(mx.array(vid.numpy()), segment=4)
        mx.eval(mx_lat)
        mx_dec = dec_mx.decode_latents(mx_lat, segment=4)
    np.testing.assert_allclose(np.array(mx_lat), pt_lat.numpy(), atol=5e-3, rtol=5e-3)
    np.testing.assert_allclose(mx_dec, pt_dec.numpy(), atol=1e-2, rtol=1e-2)


@_MLX_GPU
def test_rife_metal_kernels_and_mlx_ifnet_match_reference(monkeypatch):
    """All 3 custom RIFE Metal kernels and batched MLXIFNet match pure-MLX & PyTorch references."""
    import mlx.core as mx

    from localsr.video_models.rife.ifnet import IFNet
    from localsr.video_models.rife.mlx_rife import (
        MLXIFNet,
        bilinear_resize,
        bilinear_warp,
        fused_warp_blend,
    )

    rng = np.random.default_rng(14)
    img0 = mx.array(rng.random((2, 32, 48, 3), dtype=np.float32))
    img1 = mx.array(rng.random((2, 32, 48, 3), dtype=np.float32))
    flow4 = mx.array((rng.standard_normal((2, 32, 48, 4), dtype=np.float32)) * 3.0)
    mask = mx.array(rng.standard_normal((2, 32, 48, 1), dtype=np.float32))

    with mx.stream(mx.gpu):
        monkeypatch.setenv("LOCALSR_RIFE_METAL_KERNELS", "1")
        w_m = bilinear_warp(img0, flow4[..., :2])
        r_m = bilinear_resize(img0, 0.5)
        u_m = bilinear_resize(r_m, 2.0)
        b_m = fused_warp_blend(img0, img1, flow4, mask)
        monkeypatch.setenv("LOCALSR_RIFE_METAL_KERNELS", "0")
        w_r = bilinear_warp(img0, flow4[..., :2])
        r_r = bilinear_resize(img0, 0.5)
        u_r = bilinear_resize(r_r, 2.0)
        b_r = fused_warp_blend(img0, img1, flow4, mask)
        mx.eval(w_m, r_m, u_m, b_m, w_r, r_r, u_r, b_r)

    np.testing.assert_allclose(np.array(w_m), np.array(w_r), atol=1e-5, rtol=1e-5)
    np.testing.assert_allclose(np.array(r_m), np.array(r_r), atol=1e-5, rtol=1e-5)
    np.testing.assert_allclose(np.array(u_m), np.array(u_r), atol=1e-5, rtol=1e-5)
    np.testing.assert_allclose(np.array(b_m), np.array(b_r), atol=1e-5, rtol=1e-5)

    # Full batched MLXIFNet vs PyTorch IFNet
    monkeypatch.setenv("LOCALSR_RIFE_METAL_KERNELS", "1")
    torch.manual_seed(15)
    pt_model = IFNet().eval()
    mx_model = MLXIFNet.from_torch(pt_model, dtype=mx.float32)
    f0 = torch.rand(1, 3, 64, 64)
    f1 = torch.rand(1, 3, 64, 64)
    scales = [16.0, 8.0, 4.0, 2.0, 1.0]
    steps = [0.25, 0.5, 0.75]
    with torch.inference_mode():
        pt_outs = [pt_model(f0, f1, t, scales)[0].permute(1, 2, 0).numpy() for t in steps]
    with mx.stream(mx.gpu):
        a0 = mx.array(f0[0].permute(1, 2, 0).numpy())[None]
        a1 = mx.array(f1[0].permute(1, 2, 0).numpy())[None]
        mx_out = mx_model.forward(a0, a1, steps, scales)
        mx.eval(mx_out)
    mx_np = np.array(mx_out)
    for idx, pt_arr in enumerate(pt_outs):
        np.testing.assert_allclose(mx_np[idx], pt_arr, atol=2e-4, rtol=2e-4)


@_MLX_GPU
def test_vosr_mlx_backend_matches_pytorch_pipeline(monkeypatch):
    """End-to-end Vosr with MLXVosrBackend matches PyTorch Vosr and respects LOCALSR_VOSR_MLX=0."""
    import mlx.core as mx

    from localsr.image_models.vosr.dino import DinoVisionTransformer
    from localsr.image_models.vosr.dit import LightningDiT
    from localsr.image_models.vosr.engine import Vosr
    from localsr.image_models.vosr.mlx_models import MLXVosrBackend
    from localsr.image_models.vosr.vae import QwenVAE

    torch.manual_seed(16)
    dit = LightningDiT(dim=16, heads=2, depth=2, vision_dim=16, channels=2, train_side=2).eval()
    dino = DinoVisionTransformer(img_size=28, embed_dim=16, depth=1, num_heads=2).eval()
    vae = QwenVAE(base=4, channels=2, blocks=1).eval()
    backend = MLXVosrBackend.from_vosr(dit, dino, vae, dtype=mx.float32, vae_dtype=mx.float32)

    pipe_pt = Vosr(
        dit,
        dino,
        vae,
        torch.device("cpu"),
        torch.float32,
        vae_tile=32,
        vision_size=28,
        mean=(0.0, 0.0),
        std=(1.0, 1.0),
    ).eval()
    pipe_mx = Vosr(
        dit,
        dino,
        vae,
        torch.device("cpu"),
        torch.float32,
        vae_tile=32,
        vision_size=28,
        mean=(0.0, 0.0),
        std=(1.0, 1.0),
        mlx_backend=backend,
    ).eval()

    img = torch.rand(3, 16, 16, generator=torch.Generator().manual_seed(17))
    monkeypatch.setenv("LOCALSR_VOSR_MLX", "1")
    out_pt, _ = pipe_pt.run(img, 2, seed=42)
    out_mx, _ = pipe_mx.run(img, 2, seed=42)
    torch.testing.assert_close(out_mx, out_pt, atol=3e-3, rtol=3e-3)
    assert pipe_mx.mlx_bytes > 0

    # Hybrid default (PyTorch FP32 QwenVAE + MLX DINOv2 & LightningDiT) also matches PyTorch
    from localsr.image_models.vosr.mlx_models import mlx_vosr_vae_enabled

    monkeypatch.delenv("LOCALSR_VOSR_MLX_VAE", raising=False)
    monkeypatch.delenv("LOCALSR_VOSR_MLX_VAE_DTYPE", raising=False)
    assert not mlx_vosr_vae_enabled()
    monkeypatch.setenv("LOCALSR_VOSR_MLX_VAE_DTYPE", "bf16")
    assert mlx_vosr_vae_enabled()
    monkeypatch.setenv("LOCALSR_VOSR_MLX_VAE", "1")
    monkeypatch.delenv("LOCALSR_VOSR_MLX_VAE_DTYPE", raising=False)
    assert mlx_vosr_vae_enabled()

    hybrid_backend = MLXVosrBackend.from_vosr(dit, dino, None, dtype=mx.float32)
    pipe_hybrid = Vosr(
        dit,
        dino,
        vae,
        torch.device("cpu"),
        torch.float32,
        vae_tile=32,
        vision_size=28,
        mean=(0.0, 0.0),
        std=(1.0, 1.0),
        mlx_backend=hybrid_backend,
    ).eval()
    monkeypatch.setenv("LOCALSR_VOSR_MLX", "1")
    out_hybrid, _ = pipe_hybrid.run(img, 2, seed=42)
    torch.testing.assert_close(out_hybrid, out_pt, atol=3e-3, rtol=3e-3)
    assert 0 < pipe_hybrid.mlx_bytes < pipe_mx.mlx_bytes

    # Disabling LOCALSR_VOSR_MLX falls back cleanly to PyTorch weights
    monkeypatch.setenv("LOCALSR_VOSR_MLX", "0")
    out_fb, _ = pipe_mx.run(img, 2, seed=42)
    torch.testing.assert_close(out_fb, out_pt, atol=0, rtol=0)


def test_kvsr_mlx_encode_default_off_on_torch215(monkeypatch):
    """LOCALSR_KVSR_MLX_VAE_ENCODE defaults off (PyTorch 2.15 conv3d_by_taps beats MLX encode)."""
    from types import SimpleNamespace

    from localsr.video_models.kandinsky_vsr.pipeline import _try_mlx_encode_windows

    monkeypatch.delenv("LOCALSR_KVSR_MLX_VAE_ENCODE", raising=False)
    monkeypatch.delenv("LOCALSR_KVSR_MLX_VAE", raising=False)
    fake_models = SimpleNamespace(
        device=torch.device("mps"),
        staged=True,
        stream_blocks=False,
        vae_path="unused.safetensors",
    )
    assert _try_mlx_encode_windows(fake_models, [], lambda *_: None) is None


@_MLX_GPU
def test_rife_synthesizer_mlx_mps_parity_and_reuse(tmp_path, monkeypatch):
    """RifeSynthesizer on MPS uses MLX by default and reuses cross-pair features."""
    from localsr.video_models.rife.engine import RifeSynthesizer
    from localsr.video_models.rife.ifnet import IFNet

    torch.manual_seed(18)
    model = IFNet()
    ckpt = tmp_path / "flownet.pkl"
    torch.save({f"module.{k}": v for k, v in model.state_dict().items()}, ckpt)

    monkeypatch.setenv("LOCALSR_RIFE_MLX", "1")
    monkeypatch.setenv("LOCALSR_RIFE_MLX_FP16", "0")
    synth_mx = RifeSynthesizer(ckpt, "mps")
    assert synth_mx._mlx_model is not None

    encode_calls = 0
    orig_enc = synth_mx._mlx_model.encode

    def spy_enc(*args, **kwargs):
        nonlocal encode_calls
        encode_calls += 1
        return orig_enc(*args, **kwargs)

    monkeypatch.setattr(synth_mx._mlx_model, "encode", spy_enc)
    rng = np.random.default_rng(19)
    a = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
    b = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
    c = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)

    out1_mx = synth_mx.synthesize(a, b, [0.5])
    out2_mx = synth_mx.synthesize(b, c, [0.5])
    assert encode_calls == 3, f"Expected 3 MLX encode calls across (A,B)+(B,C), got {encode_calls}"

    synth_cpu = RifeSynthesizer(ckpt, "cpu")
    out1_cpu = synth_cpu.synthesize(a, b, [0.5])
    out2_cpu = synth_cpu.synthesize(b, c, [0.5])
    assert int(np.abs(out1_mx[0].astype(int) - out1_cpu[0].astype(int)).max()) <= 1
    assert int(np.abs(out2_mx[0].astype(int) - out2_cpu[0].astype(int)).max()) <= 1


# The opt-out runs RIFE in PyTorch on the Apple GPU. A macOS VM can offer MLX a Metal device
# that PyTorch refuses ("Apple Paravirtual device that does not support Metal 2.0").
@_MLX_GPU
@pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs an Apple GPU")
def test_rife_synthesizer_mlx_opt_out_on_mps(tmp_path, monkeypatch):
    """LOCALSR_RIFE_MLX=0 bypasses MLX cleanly on MPS."""
    from localsr.video_models.rife.engine import RifeSynthesizer
    from localsr.video_models.rife.ifnet import IFNet

    torch.manual_seed(18)
    ckpt = tmp_path / "flownet.pkl"
    torch.save({f"module.{k}": v for k, v in IFNet().state_dict().items()}, ckpt)

    monkeypatch.setenv("LOCALSR_RIFE_MLX", "0")
    synth_pt = RifeSynthesizer(ckpt, "mps")
    assert synth_pt._mlx_model is None


@_MLX_GPU
def test_rife_coreml_dynamic_timestep_matches_pytorch(tmp_path, monkeypatch):
    """CoreMLRifeRunner (opt-in LOCALSR_RIFE_COREML=1) supports dynamic timesteps with FP32 parity."""
    from localsr.video_models.rife.engine import RifeSynthesizer
    from localsr.video_models.rife.ifnet import IFNet

    torch.manual_seed(20)
    model = IFNet()
    ckpt = tmp_path / "flownet.pkl"
    torch.save({f"module.{k}": v for k, v in model.state_dict().items()}, ckpt)

    monkeypatch.setenv("LOCALSR_RIFE_COREML", "1")
    synth_cm = RifeSynthesizer(ckpt, "mps")
    assert synth_cm._coreml_runner is not None

    rng = np.random.default_rng(21)
    a = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
    b = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
    outs_cm = synth_cm.synthesize(a, b, [0.25, 0.75])

    synth_cpu = RifeSynthesizer(ckpt, "cpu")
    outs_cpu = synth_cpu.synthesize(a, b, [0.25, 0.75])
    # Must match PyTorch FP32 for BOTH distinct timesteps (proving timestep is dynamic, not baked).
    for cm_f, cpu_f in zip(outs_cm, outs_cpu, strict=True):
        assert int(np.abs(cm_f.astype(int) - cpu_f.astype(int)).max()) <= 1
    assert not np.array_equal(outs_cm[0], outs_cm[1])


@_MLX_GPU
@pytest.mark.parametrize(("first_segment", "frames"), [(True, 5), (False, 4)])
def test_kvsr_mlx_spatial_norm_reuses_repeated_film_maps(monkeypatch, first_segment, frames):
    import mlx.core as mx

    from localsr.video_models.kandinsky_vsr import mlx_kvae

    with mx.stream(mx.cpu):
        x = mx.random.normal((1, frames, 128, 128, 64), dtype=mx.bfloat16)
        zq = mx.random.normal((1, 2, 8, 8, 4), dtype=mx.bfloat16)
        weights = {
            "norm.conv_y.weight": mx.random.normal((64, 1, 1, 1, 4), dtype=mx.bfloat16),
            "norm.conv_b.weight": mx.random.normal((64, 1, 1, 1, 4), dtype=mx.bfloat16),
            "norm.norm_layer.gamma": mx.ones((64,), dtype=mx.bfloat16),
        }
        model = mlx_kvae._MLXKVAEBase(weights, mx.bfloat16)
        monkeypatch.setenv("LOCALSR_KVSR_MLX_REUSE_FILM", "0")
        expected = model._spatial_norm(x, zq, "norm", {"is_first_segment": first_segment})
        mx.eval(expected)
        calls = []
        nearest = mlx_kvae._nearest_3d_ndhwc

        def record(*args, **kwargs):
            calls.append(args[0].shape)
            return nearest(*args, **kwargs)

        monkeypatch.setattr(mlx_kvae, "_nearest_3d_ndhwc", record)
        monkeypatch.setenv("LOCALSR_KVSR_MLX_REUSE_FILM", "1")
        actual = model._spatial_norm(x, zq, "norm", {"is_first_segment": first_segment})
        mx.eval(actual)
        assert bool(mx.array_equal(expected, actual).item())
        # One y and one b map per latent is enough for both the first (1+4)
        # segment and the following segments.
        assert len(calls) == 4
