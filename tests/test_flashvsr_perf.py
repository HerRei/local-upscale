"""Failing-first parity and regression tests for FlashVSR performance optimizations."""

from __future__ import annotations

import pytest
import torch
from einops import rearrange

from localsr.video_models.flashvsr.torch_flashvsr import rocm_attention
from localsr.video_models.flashvsr.torch_flashvsr.lq_proj import (
    Causal_LQ4x_Proj,
    CausalConv3d,
    RMS_norm,
)
from localsr.video_models.flashvsr.torch_flashvsr.pipeline import FlashVSRTinyPipeline
from localsr.video_models.flashvsr.torch_flashvsr.tcdecoder import (
    apply_model_with_memblocks,
    build_tcdecoder,
)
from localsr.video_models.flashvsr.torch_flashvsr.wan_video_dit import (
    WanModel,
    build_local_block_mask_shifted_vec_normal_slide,
    generate_draft_block_mask,
)


def _tiny_lq_proj(out_dim: int, layer_num: int = 1) -> Causal_LQ4x_Proj:
    with torch.device("meta"):
        proj = Causal_LQ4x_Proj(in_dim=3, out_dim=out_dim, layer_num=layer_num)
    in_ch = 3 * proj.ff * proj.hh * proj.ww
    proj.hidden_dim1 = 16
    proj.hidden_dim2 = 24
    proj.conv1 = CausalConv3d(in_ch, 16, (4, 3, 3), stride=(2, 1, 1), padding=(1, 1, 1))
    proj.norm1 = RMS_norm(16, images=False)
    proj.conv2 = CausalConv3d(16, 24, (4, 3, 3), stride=(2, 1, 1), padding=(1, 1, 1))
    proj.norm2 = RMS_norm(24, images=False)
    proj.linear_layers = torch.nn.ModuleList(
        [torch.nn.Linear(24, out_dim) for _ in range(layer_num)]
    )
    return proj


def test_gather_attention_bucketed_matches_reference(monkeypatch):
    monkeypatch.delenv("FLASHVSR_ROCM_PRECISION", raising=False)
    torch.manual_seed(123)

    # 1. Exact block multiples (the FlashVSR hot path: tail_len == 0 -> mask-free SDPA).
    q_exact = torch.randn(1, 4, 512, 64, dtype=torch.float32)
    k_exact = torch.randn(1, 4, 768, 64, dtype=torch.float32)
    v_exact = torch.randn(1, 4, 768, 64, dtype=torch.float32)
    mask_exact = torch.rand(1, 4, 4, 6) > 0.45
    mask_exact[0, 0, 1, :] = False  # empty row
    mask_exact[0, 2, :, :] = False  # entire head empty
    mask_exact[0, 3, 0, :] = True  # full row

    ref_exact = rocm_attention.reference_attention(q_exact, k_exact, v_exact, mask_exact)
    monkeypatch.setenv("FLASHVSR_ATTENTION", "gather_bucket")
    actual_exact = rocm_attention.sparse_attention(q_exact, k_exact, v_exact, mask_exact)
    actual_exact_chunked = rocm_attention.gather_attention_bucketed(
        q_exact, k_exact, v_exact, mask_exact, chunk_bytes=32 * 1024
    )
    assert float((actual_exact - ref_exact).abs().max().item()) <= 1e-5
    assert float((actual_exact_chunked - ref_exact).abs().max().item()) <= 1e-5
    assert actual_exact[0, 0, 128:256].abs().max().item() == 0.0
    assert actual_exact[0, 2].abs().max().item() == 0.0

    # 2. Ragged tail + multi-batch/head.
    q = torch.randn(2, 3, 260, 64, dtype=torch.float32)
    k = torch.randn(2, 3, 391, 64, dtype=torch.float32)
    v = torch.randn(2, 3, 391, 64, dtype=torch.float32)
    mask = torch.rand(2, 3, 3, 4) > 0.5
    mask[0, 0, 1, :] = False
    mask[1, 2, 2, :] = True
    ref_rag = rocm_attention.reference_attention(q, k, v, mask)
    actual_rag = rocm_attention.gather_attention_bucketed(q, k, v, mask)
    assert float((actual_rag - ref_rag).abs().max().item()) <= 1e-5
    assert actual_rag[0, 0, 128:256].abs().max().item() == 0.0

    # 3. LCSA mask parity.
    B, H, D = 1, 4, 64
    q_w = torch.randn(B * 2 * 2 * 4, 128, H * D, dtype=torch.float32)
    k_w = torch.randn(B * 3 * 2 * 4, 128, H * D, dtype=torch.float32)
    v_w = torch.randn_like(k_w)
    local_mask = build_local_block_mask_shifted_vec_normal_slide(
        2, 4, win_h=3, win_w=3, include_self=True
    )
    lcsa_mask = generate_draft_block_mask(B, H, 2, q_w, k_w, topk=20, local_attn_mask=local_mask)
    q_h = rearrange(q_w.reshape(B, -1, H * D), "b s (n d) -> b n s d", n=H)
    k_h = rearrange(k_w.reshape(B, -1, H * D), "b s (n d) -> b n s d", n=H)
    v_h = rearrange(v_w.reshape(B, -1, H * D), "b s (n d) -> b n s d", n=H)
    assert (
        float(
            (
                rocm_attention.gather_attention_bucketed(q_h, k_h, v_h, lcsa_mask)
                - rocm_attention.reference_attention(q_h, k_h, v_h, lcsa_mask)
            )
            .abs()
            .max()
            .item()
        )
        <= 1e-5
    )


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 5])
def test_torch_tcdecoder_chunked_parallel_matches_sequential(chunk_size: int):
    torch.manual_seed(11)
    tcd = build_tcdecoder(
        new_channels=(16, 16, 8, 8),
        device="cpu",
        dtype=torch.float32,
        new_latent_channels=16 + 768,
    ).eval()

    x = torch.randn(1, 5, 16 + 768, 8, 12, dtype=torch.float32)
    mem_seq = [None] * len(tcd.decoder)
    with torch.no_grad():
        out_seq, mem_seq = apply_model_with_memblocks(
            tcd.decoder, x, parallel=False, show_progress_bar=False, mem=mem_seq
        )
        mem_chk = [None] * len(tcd.decoder)
        out_chk, mem_chk = apply_model_with_memblocks(
            tcd.decoder,
            x,
            parallel=False,
            show_progress_bar=False,
            mem=mem_chk,
            parallel_chunk_size=chunk_size,
        )

    assert out_chk.shape == out_seq.shape
    assert float((out_chk - out_seq).abs().max().item()) <= 1e-5

    # Verify streaming mem carryover matches on a second call.
    x2 = torch.randn(1, 3, 16 + 768, 8, 12, dtype=torch.float32)
    with torch.no_grad():
        out_seq2, _ = apply_model_with_memblocks(
            tcd.decoder, x2, parallel=False, show_progress_bar=False, mem=mem_seq
        )
        out_chk2, _ = apply_model_with_memblocks(
            tcd.decoder,
            x2,
            parallel=False,
            show_progress_bar=False,
            mem=mem_chk,
            parallel_chunk_size=chunk_size,
        )
    assert float((out_chk2 - out_seq2).abs().max().item()) <= 1e-5


def test_torch_lq_proj_batched_matches_stream_forward():
    torch.manual_seed(19)
    proj_ref = _tiny_lq_proj(out_dim=48, layer_num=1).float().eval()
    proj_opt = _tiny_lq_proj(out_dim=48, layer_num=1).float().eval()
    proj_opt.load_state_dict(proj_ref.state_dict(), strict=True)

    # 33 frames -> chunk 0 consumes frames [0..25) (1 + 6*4), chunk 1 consumes [25..33) (2*4).
    video = torch.randn(1, 3, 33, 64, 96, dtype=torch.float32)

    with torch.no_grad():
        # Reference: exact pipeline.py clip-by-clip stream_forward.
        proj_ref.clear_cache()
        ref_chunk0 = None
        for inner_idx in range(7):
            clip = video[:, :, max(0, inner_idx * 4 - 3) : (inner_idx + 1) * 4 - 3]
            cur = proj_ref.stream_forward(clip)
            if cur is None:
                continue
            if ref_chunk0 is None:
                ref_chunk0 = cur
            else:
                ref_chunk0 = [
                    torch.cat([a, b], dim=1) for a, b in zip(ref_chunk0, cur, strict=True)
                ]

        ref_chunk1 = None
        for inner_idx in range(2):
            start_f = 25 + inner_idx * 4
            cur = proj_ref.stream_forward(video[:, :, start_f : start_f + 4])
            assert cur is not None
            if ref_chunk1 is None:
                ref_chunk1 = cur
            else:
                ref_chunk1 = [
                    torch.cat([a, b], dim=1) for a, b in zip(ref_chunk1, cur, strict=True)
                ]

        # Batched:
        proj_opt.clear_cache()
        opt_chunk0 = proj_opt.stream_forward_batched(video[:, :, :25])
        opt_chunk1 = proj_opt.stream_forward_batched(video[:, :, 25:33])

    assert ref_chunk0 is not None and opt_chunk0 is not None
    assert ref_chunk1 is not None and opt_chunk1 is not None
    for a, b in zip(ref_chunk0, opt_chunk0, strict=True):
        assert float((a - b).abs().max().item()) <= 1e-5
    for a, b in zip(ref_chunk1, opt_chunk1, strict=True):
        assert float((a - b).abs().max().item()) <= 1e-5


def test_torch_pipeline_fast_options_match_baseline(monkeypatch):
    monkeypatch.delenv("FLASHVSR_ATTENTION", raising=False)
    torch.manual_seed(31)
    cfg = {
        "dim": 48,
        "in_dim": 16,
        "ffn_dim": 96,
        "out_dim": 16,
        "text_dim": 32,
        "freq_dim": 16,
        "eps": 1e-6,
        "patch_size": (1, 2, 2),
        "num_heads": 2,
        "num_layers": 2,
    }

    def make_pipe() -> FlashVSRTinyPipeline:
        dit = WanModel(**cfg).float().eval()
        dit.LQ_proj_in = _tiny_lq_proj(out_dim=cfg["dim"], layer_num=1).float().eval()
        tcd = build_tcdecoder(
            new_channels=(16, 16, 8, 8),
            device="cpu",
            dtype=torch.float32,
            new_latent_channels=16 + 768,
        ).eval()
        return FlashVSRTinyPipeline(dit=dit, tcdecoder=tcd, device="cpu", torch_dtype=torch.float32)

    base = make_pipe()
    opt = make_pipe()
    opt.dit.load_state_dict(base.dit.state_dict(), strict=True)
    opt.TCDecoder.load_state_dict(base.TCDecoder.state_dict(), strict=True)

    # Enable all opt-in fast paths on `opt`.
    opt.dit.set_fast_options(
        rope_fp32=True,
        fast_rmsnorm=True,
        fast_draft_mask=True,
        pretranspose_cross_kv=True,
    )
    opt.dit.fuse_qkv_projections()
    opt.batched_lq_proj = True
    opt.tcd_parallel_chunk_size = 2

    ctx = torch.randn(1, 6, cfg["text_dim"], dtype=torch.float32)
    base.init_cross_kv(context_tensor=ctx)
    opt.init_cross_kv(context_tensor=ctx)

    num_frames, height, width = 41, 128, 256
    lq = torch.rand(1, 3, num_frames, height, width, dtype=torch.float32) * 2.0 - 1.0
    topk_ratio = 2.0 * 768.0 * 1280.0 / float(height * width)

    out_base = base(
        height=height,
        width=width,
        num_frames=num_frames,
        seed=0,
        LQ_video=lq.clone(),
        is_full_block=False,
        if_buffer=True,
        topk_ratio=topk_ratio,
        kv_ratio=3.0,
        local_range=11,
        color_fix=True,
    )
    monkeypatch.setenv("FLASHVSR_ATTENTION", "gather_bucket")
    out_opt = opt(
        height=height,
        width=width,
        num_frames=num_frames,
        seed=0,
        LQ_video=lq.clone(),
        is_full_block=False,
        if_buffer=True,
        topk_ratio=topk_ratio,
        kv_ratio=3.0,
        local_range=11,
        color_fix=True,
    )

    assert out_opt.shape == out_base.shape
    max_diff = float((out_opt - out_base).abs().max().item())
    assert max_diff <= 1e-4, f"max_diff={max_diff:.3e}"


def _require_mlx():
    from localsr.core import video_engines

    if not video_engines.mlx_installed():
        pytest.skip("MLX is only available on Apple Silicon (macOS arm64)")
    if not video_engines.mlx_usable():
        pytest.skip("MLX is not usable on this Mac")


def test_mlx_block_sparse_attention_fp16_qreg_bk32_matches_dense_and_splits_launches(monkeypatch):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import attention, launches
    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_attn as bsa

    assert hasattr(bsa, "_get_kernel_fp16")
    keys = mx.random.split(mx.random.key(9), 4)
    q = (
        (mx.random.normal((1, 256, 2, 128), key=keys[0]) * 0.5)
        .astype(mx.float16)
        .transpose(0, 2, 1, 3)
    )
    k = (
        (mx.random.normal((1, 512, 2, 128), key=keys[1]) * 0.5)
        .astype(mx.float16)
        .transpose(0, 2, 1, 3)
    )
    v = (
        (mx.random.normal((1, 512, 2, 128), key=keys[2]) * 0.5)
        .astype(mx.float16)
        .transpose(0, 2, 1, 3)
    )
    mask = mx.random.uniform(shape=(1, 2, 2, 4), key=keys[3]) < 0.5
    mask[:, 0, 1, :] = False
    mx.eval(q, k, v, mask)

    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", float(1 << 60))
    whole = bsa.block_sparse_attention_metal(q, k, v, mask)
    mx.eval(whole)

    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", 3 * 4 * 32 * 128 * 128 * 4)
    split = bsa.block_sparse_attention_metal(q, k, v, mask)
    dense = attention._block_sparse_attention_dense(q, k, v, mask)
    mx.eval(split, dense)

    assert split.dtype == mx.float16
    assert bool(mx.array_equal(split, whole).item())
    assert float(mx.max(mx.abs(split[:, 0, 128:256].astype(mx.float32))).item()) == 0.0
    diff = float(mx.max(mx.abs(split.astype(mx.float32) - dense.astype(mx.float32))).item())
    assert diff < 0.02


def test_mlx_dit_fused_qkv_fast_rms_and_compiled_blocks_match_reference(monkeypatch):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import launches
    from localsr.video_models.flashvsr.mlx_flashvsr.model import WanModel
    from localsr.video_models.flashvsr.mlx_flashvsr.pipeline import FlashVSRTinyPipeline

    mx.random.seed(13)
    cfg = {
        "dim": 256,
        "in_dim": 16,
        "ffn_dim": 512,
        "out_dim": 16,
        "text_dim": 64,
        "freq_dim": 32,
        "eps": 1e-6,
        "patch_size": (1, 2, 2),
        "num_heads": 2,
        "num_layers": 2,
    }
    dit_ref = WanModel(**cfg)
    mx.eval(dit_ref.parameters())

    dit_opt = WanModel(**cfg)
    dit_opt.update(dit_ref.parameters())
    mx.eval(dit_opt.parameters())

    # Fusion must replace separate q/k/v weights so parameter count does not grow.
    def _param_count(mod) -> int:
        from mlx.utils import tree_flatten

        return sum(int(v.size) for _, v in tree_flatten(mod.parameters()))

    before_params = _param_count(dit_opt)
    dit_opt.fuse_qkv_projections()
    after_params = _param_count(dit_opt)
    assert after_params == before_params

    # Exact float32 parity across 2 streaming chunks (proves mathematical identity of fused QKV +
    # compiled pre-attn / cross-attn / FFN).
    ctx = mx.random.normal((1, 8, cfg["text_dim"])) * 0.2
    pipe_ref = FlashVSRTinyPipeline(dit=dit_ref, tcdecoder=None, dtype=mx.float32)
    pipe_opt = FlashVSRTinyPipeline(dit=dit_opt, tcdecoder=None, dtype=mx.float32)
    pipe_ref.init_cross_kv(context_tensor=ctx)
    pipe_opt.init_cross_kv(context_tensor=ctx)

    noise = mx.random.normal((1, 16, 8, 16, 16)) * 0.2
    mx.eval(noise)
    out_ref = pipe_ref(
        height=128,
        width=128,
        num_frames=33,
        seed=0,
        LQ_video=None,
        if_buffer=True,
        noise=noise,
        return_latents=True,
    )
    out_opt = pipe_opt(
        height=128,
        width=128,
        num_frames=33,
        seed=0,
        LQ_video=None,
        if_buffer=True,
        noise=noise,
        return_latents=True,
    )
    mx.eval(out_ref, out_opt)
    max_diff = float(mx.max(mx.abs(out_ref - out_opt)).item())
    assert max_diff < 1e-4, f"float32 max_diff={max_diff:.3e}"

    # FFN chunking for #216 must still submit separate launches when MAX_LAUNCH_FLOPS is small.
    submits: list = []
    monkeypatch.setattr(launches, "submit_launch", lambda *a: submits.append(a))
    blk = dit_opt.blocks[0]
    x = mx.random.normal((1, 4096, cfg["dim"])).astype(mx.bfloat16)
    mod = (mx.random.normal((1, 3, cfg["dim"])) * 0.1).astype(mx.bfloat16)
    mx.eval(x, mod)
    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", 2048 * 2.0 * cfg["dim"] * cfg["ffn_dim"])
    y = blk._ffn_residual(x, mod[:, 0:1], mod[:, 1:2], mod[:, 2:3])
    mx.eval(y)
    assert len(submits) == 2


def test_mlx_tcdecoder_fp16_matches_bf16_and_parallel_and_bounds_memory():
    _require_mlx()
    import gc

    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr.tcdecoder import build_tcdecoder

    mx.random.seed(21)
    tcd_bf = build_tcdecoder((32, 16, 16, 16), dtype=mx.bfloat16, new_latent_channels=16 + 768)
    mx.eval(tcd_bf.parameters())
    tcd_f16 = build_tcdecoder((32, 16, 16, 16), dtype=mx.float16, new_latent_channels=16 + 768)
    tcd_f16.update(tcd_bf.parameters())
    tcd_f16.set_dtype(mx.float16)
    mx.eval(tcd_f16.parameters())

    lat = (mx.random.normal((1, 2, 16, 16, 16)) * 0.5).astype(mx.bfloat16)
    cond = (mx.random.uniform(shape=(1, 3, 8, 128, 128)) * 2 - 1).astype(mx.bfloat16)
    mx.eval(lat, cond)

    out_bf = tcd_bf.decode_video(lat, parallel=False, cond=cond)
    out_f16_seq = tcd_f16.decode_video(lat, parallel=False, cond=cond)
    tcd_f16.clean_mem()
    out_f16_par = tcd_f16.decode_video(lat, parallel=True, cond=cond)
    mx.eval(out_bf, out_f16_seq, out_f16_par)

    assert out_f16_seq.dtype == mx.float16
    assert (
        float(
            mx.max(mx.abs(out_f16_seq.astype(mx.float32) - out_f16_par.astype(mx.float32))).item()
        )
        == 0.0
    )
    assert (
        float(mx.max(mx.abs(out_f16_seq.astype(mx.float32) - out_bf.astype(mx.float32))).item())
        < 0.005
    )

    del tcd_bf, tcd_f16
    gc.collect()
    mx.clear_cache()
