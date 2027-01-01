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

    from localsr.video_models.flashvsr.mlx_flashvsr import attention, block_sparse_nax, launches
    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_attn as bsa

    assert hasattr(bsa, "_get_kernel_fp16")
    monkeypatch.setattr(block_sparse_nax, "usable", lambda: False)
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


def test_rocm_free_memory_bytes_includes_pytorch_reserved_pool_preventing_warm_tile_flip(
    monkeypatch,
):
    from localsr.video_models.flashvsr import engine as flashvsr_engine

    # Simulate an NVIDIA L4 (22.49 GiB usable total) right after a cold run:
    # 4.5 GiB live weights allocated, 10.5 GiB total reserved by PyTorch's caching allocator,
    # so driver mem_get_info reports free = total - reserved = 11.99 GiB.
    total = int(22.49 * (2**30))
    allocated = int(4.50 * (2**30))
    reserved = int(10.50 * (2**30))
    driver_free = total - reserved

    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _dev="cuda:0": (driver_free, total))
    monkeypatch.setattr(torch.cuda, "memory_allocated", lambda _dev="cuda:0": allocated)
    monkeypatch.setattr(torch.cuda, "memory_reserved", lambda _dev="cuda:0": reserved)

    avail = flashvsr_engine.rocm_free_memory_bytes("cuda:0")
    assert avail == total, f"Expected full reusable VRAM ({total}), got {avail}"

    # 352x288 -> 4x 1408x1152 at 33 frames (L4 competitor round case) must remain 1 single tile
    # on warm run instead of degrading to 2+ tiles due to reserved-but-unallocated cache.
    plan = flashvsr_engine.plan_tiles(1408, 1152, n_frames=33, backend="cuda", device="cuda:0")
    assert len(plan.tiles) == 1
    assert (plan.tile_width, plan.tile_height) == (1408, 1152)


def test_torch_pipeline_releases_tcdecoder_mem_after_run_and_on_error(monkeypatch):
    monkeypatch.setenv("FLASHVSR_ATTENTION", "gather_bucket")
    torch.manual_seed(5)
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
        "num_layers": 1,
    }
    dit = WanModel(**cfg).float().eval()
    dit.LQ_proj_in = _tiny_lq_proj(out_dim=cfg["dim"], layer_num=1).float().eval()
    tcd = build_tcdecoder(
        new_channels=(16, 16, 8, 8),
        device="cpu",
        dtype=torch.float32,
        new_latent_channels=16 + 768,
    ).eval()
    pipe = FlashVSRTinyPipeline(dit=dit, tcdecoder=tcd, device="cpu", torch_dtype=torch.float32)
    pipe.init_cross_kv(context_tensor=torch.randn(1, 4, cfg["text_dim"]))

    lq = torch.rand(1, 3, 25, 128, 128, dtype=torch.float32) * 2.0 - 1.0
    out = pipe(height=128, width=128, num_frames=25, seed=0, LQ_video=lq, if_buffer=True)
    assert out.shape == (3, 21, 128, 128)
    assert all(m is None for m in pipe.TCDecoder.mem), "TCDecoder.mem leaked tensors after run"

    # Also release TCDecoder.mem when an error interrupts decoding.
    orig_decode = pipe.TCDecoder.decode_video

    def failing_decode(*args, **kwargs):
        orig_decode(*args, **kwargs)
        assert any(m is not None for m in pipe.TCDecoder.mem)
        raise RuntimeError("simulated decode failure")

    monkeypatch.setattr(pipe.TCDecoder, "decode_video", failing_decode)
    with pytest.raises(RuntimeError, match="simulated decode failure"):
        pipe(height=128, width=128, num_frames=25, seed=0, LQ_video=lq, if_buffer=True)
    assert all(m is None for m in pipe.TCDecoder.mem), "TCDecoder.mem leaked after decode error"


def test_torch_self_attention_kv_cache_is_compact_clone_not_untruncated_view(monkeypatch):
    monkeypatch.setenv("FLASHVSR_ATTENTION", "gather_bucket")
    from localsr.video_models.flashvsr.torch_flashvsr.wan_video_dit import (
        SelfAttention,
        precompute_freqs_cis_3d,
    )

    torch.manual_seed(17)
    dim, num_heads = 48, 2
    attn = SelfAttention(dim, num_heads).float().eval()
    f, h, w = 2, 8, 8
    freqs_3d = precompute_freqs_cis_3d(dim // num_heads)
    freqs = torch.cat(
        [
            freqs_3d[0][:f].view(f, 1, 1, -1).expand(f, h, w, -1),
            freqs_3d[1][:h].view(1, h, 1, -1).expand(f, h, w, -1),
            freqs_3d[2][:w].view(1, 1, w, -1).expand(f, h, w, -1),
        ],
        dim=-1,
    ).reshape(f * h * w, 1, -1)

    x = torch.randn(1, f * h * w, dim)
    # Two prior temporal chunks (kv_len=2); appending 1 new chunk triggers truncation to last 2.
    pre_k = torch.randn(2, 128, dim)
    pre_v = torch.randn(2, 128, dim)
    with torch.no_grad():
        _out, cache_k, cache_v = attn(
            x,
            freqs,
            f=f,
            h=h,
            w=w,
            topk=4,
            kv_len=2,
            is_stream=True,
            pre_cache_k=pre_k,
            pre_cache_v=pre_v,
            local_range=3,
        )

    assert cache_k.shape == (2, 128, dim)
    assert cache_k.untyped_storage().nbytes() == cache_k.numel() * cache_k.element_size()
    assert cache_v.untyped_storage().nbytes() == cache_v.numel() * cache_v.element_size()


def test_tcdecoder_serial_channels_last_matches_nchw_and_handles_compiled_memblock():
    from localsr.video_models.flashvsr.torch_flashvsr.tcdecoder import MemBlock

    torch.manual_seed(23)
    tcd_ref = build_tcdecoder(
        new_channels=(16, 16, 8, 8),
        device="cpu",
        dtype=torch.float32,
        new_latent_channels=16 + 768,
    ).eval()
    tcd_nhwc = build_tcdecoder(
        new_channels=(16, 16, 8, 8),
        device="cpu",
        dtype=torch.float32,
        new_latent_channels=16 + 768,
    ).eval()
    tcd_nhwc.load_state_dict(tcd_ref.state_dict(), strict=True)
    tcd_nhwc.decoder.to(memory_format=torch.channels_last)

    x = torch.randn(1, 3, 16 + 768, 8, 12, dtype=torch.float32)
    with torch.no_grad():
        out_ref, _ = apply_model_with_memblocks(
            tcd_ref.decoder,
            x,
            parallel=False,
            show_progress_bar=False,
            mem=[None] * len(tcd_ref.decoder),
            channels_last=False,
        )
        out_nhwc, mem_nhwc = apply_model_with_memblocks(
            tcd_nhwc.decoder,
            x,
            parallel=False,
            show_progress_bar=False,
            mem=[None] * len(tcd_nhwc.decoder),
            channels_last=True,
        )
    assert float((out_nhwc - out_ref).abs().max().item()) <= 1e-5
    # Verify MemBlock feature memories were actually kept in channels_last format!
    mem_tensors = [m for m in mem_nhwc if isinstance(m, torch.Tensor)]
    assert mem_tensors and all(
        m.is_contiguous(memory_format=torch.channels_last) for m in mem_tensors
    )

    # Wrapping MemBlock like torch.compile's OptimizedModule (_orig_mod) must not raise TypeError.
    class _FakeCompiled(torch.nn.Module):
        def __init__(self, orig: torch.nn.Module):
            super().__init__()
            self._orig_mod = orig

        def forward(self, *args, **kwargs):
            return self._orig_mod(*args, **kwargs)

    for idx, layer in enumerate(tcd_ref.decoder):
        if isinstance(layer, MemBlock):
            tcd_ref.decoder[idx] = _FakeCompiled(layer)
    with torch.no_grad():
        out_comp_seq, _ = apply_model_with_memblocks(
            tcd_ref.decoder,
            x,
            parallel=False,
            show_progress_bar=False,
            mem=[None] * len(tcd_ref.decoder),
        )
        out_comp_par, _ = apply_model_with_memblocks(
            tcd_ref.decoder,
            x,
            parallel=False,
            show_progress_bar=False,
            mem=[None] * len(tcd_ref.decoder),
            parallel_chunk_size=2,
        )
    assert float((out_comp_seq - out_ref).abs().max().item()) <= 1e-5
    assert float((out_comp_par - out_ref).abs().max().item()) <= 1e-5


def test_triton_block_mask_to_packed_and_auto_attention_probe_fallback(monkeypatch):
    from types import SimpleNamespace

    from localsr.core import triton_runtime
    from localsr.video_models.flashvsr.torch_flashvsr import triton_attention

    # 1. Packed index helper matches mask exactly, including empty rows.
    mask = torch.tensor(
        [
            [
                [[True, False, True, False], [False, False, False, False]],
                [[True, True, True, True], [False, True, False, True]],
            ]
        ],
        dtype=torch.bool,
    )
    row_counts, col_idx = triton_attention.block_mask_to_packed(mask)
    assert row_counts.tolist() == [[2, 0], [4, 2]]
    assert col_idx[0, 0, :2].tolist() == [0, 2]
    assert col_idx[1, 0, :4].tolist() == [0, 1, 2, 3]
    assert col_idx[1, 1, :2].tolist() == [1, 3]

    # 2. Auto probe catches Triton & Flex compile failures, caches verdict, and falls back safely.
    rocm_attention.reset_auto_backend_cache()
    try:
        probe_attempts: list[str] = []

        def failing_probe(candidate: str, _device, _dtype):
            probe_attempts.append(candidate)
            if candidate in ("triton", "flex_dynamic"):
                raise RuntimeError(f"simulated {candidate} compile error")
            return True

        monkeypatch.setattr(rocm_attention, "_probe_attention_backend", failing_probe)
        monkeypatch.setattr(triton_attention, "triton_available", lambda: True)
        monkeypatch.setattr(
            triton_runtime,
            "probe_triton_for_device",
            lambda *_args, **_kw: triton_runtime.TritonCapability(
                True, "ok", "cuda", "sm_89", "3.7.1", "/usr/bin/cc"
            ),
        )
        monkeypatch.setattr(torch.version, "hip", None)
        monkeypatch.setattr(torch.version, "cuda", "13.0")
        monkeypatch.setattr(
            torch.cuda,
            "get_device_properties",
            lambda _dev: SimpleNamespace(major=8, minor=9, gcnArchName=None),
        )

        # Simulate a CUDA device resolution (without needing an actual CUDA GPU).
        resolved_1 = rocm_attention.resolve_auto_attention_backend(
            torch.device("cuda", 0), torch.bfloat16
        )
        assert resolved_1 == "gather_bucket"
        assert probe_attempts == ["triton", "flex_dynamic"]

        # Second call hits cache and never re-attempts failed compiles.
        resolved_2 = rocm_attention.resolve_auto_attention_backend(
            torch.device("cuda", 0), torch.bfloat16
        )
        assert resolved_2 == "gather_bucket"
        assert probe_attempts == ["triton", "flex_dynamic"]

        # gfx906 (Vega20) skips Triton/Flex immediately without probing them.
        rocm_attention.reset_auto_backend_cache()
        probe_attempts.clear()
        monkeypatch.setattr(torch.version, "hip", "7.2.0")
        monkeypatch.setattr(
            torch.cuda,
            "get_device_properties",
            lambda _dev: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-"),
        )
        resolved_vega = rocm_attention.resolve_auto_attention_backend(
            torch.device("cuda", 0), torch.bfloat16
        )
        assert resolved_vega == "gather_bucket"
        assert probe_attempts == []
    finally:
        rocm_attention.reset_auto_backend_cache()


def test_engine_auto_dtype_turing_fp16_and_cuda_serial_channels_last(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from localsr.video_models.flashvsr import engine as flashvsr_engine

    captured: dict[str, object] = {}

    class _FakePipe:
        def __init__(self, dtype: torch.dtype):
            self.torch_dtype = dtype
            self.batched_lq_proj = False
            self.tcd_channels_last = False
            self.dit = SimpleNamespace(clear_cross_kv=lambda: None, LQ_proj_in=None)
            self.rocm_release_calls: list[bool] = []
            self.decoder_formats: list[object] = []
            self.TCDecoder = SimpleNamespace(
                decoder=SimpleNamespace(
                    to=lambda **kw: self.decoder_formats.append(kw.get("memory_format"))
                ),
                set_rocm_cache_release=lambda v: self.rocm_release_calls.append(bool(v)),
                clean_mem=lambda: None,
            )

    def fake_from_pretrained(cls, bundle_dir, *, device, dtype, layout="v11"):
        captured["dtype"] = dtype
        pipe = _FakePipe(dtype)
        captured["pipe"] = pipe
        return pipe

    monkeypatch.setattr(FlashVSRTinyPipeline, "from_pretrained", classmethod(fake_from_pretrained))
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)

    # Simulate the native BF16 query and indexed device context on CPU CI.
    from contextlib import nullcontext

    monkeypatch.setattr(torch.cuda, "device", lambda _dev: nullcontext())
    monkeypatch.setattr(
        torch.cuda,
        "is_bf16_supported",
        lambda *, including_emulation=True: (
            including_emulation
            or torch.version.hip is not None
            or torch.cuda.get_device_properties("cuda:0").major >= 8
        ),
    )

    # 1. NVIDIA Turing (sm_75, Tesla T4): defaults to float16 + serial channels_last.
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _dev: (7, 5))
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _dev: (14 * 1024**3, 16 * 1024**3))
    monkeypatch.setattr(torch.version, "hip", None)
    monkeypatch.setattr(torch.version, "cuda", "13.0")
    monkeypatch.setattr(
        torch.cuda,
        "get_device_properties",
        lambda _dev: SimpleNamespace(major=7, minor=5, gcnArchName=None),
    )
    monkeypatch.delenv("LOCALSR_FLASHVSR_TORCH_DTYPE", raising=False)
    monkeypatch.delenv("LOCALSR_FLASHVSR_TCD_CHANNELS_LAST", raising=False)
    monkeypatch.delenv("LOCALSR_FLASHVSR_BATCHED_LQ", raising=False)
    eng_t4 = flashvsr_engine.FlashVSREngine(str(tmp_path), device="cuda:0")
    assert captured["dtype"] == torch.float16
    assert captured["pipe"].batched_lq_proj is False
    assert captured["pipe"].tcd_channels_last is True
    assert captured["pipe"].decoder_formats == [torch.channels_last]
    eng_t4.close()

    # Env override forces bfloat16 & disables channels_last.
    monkeypatch.setenv("LOCALSR_FLASHVSR_TORCH_DTYPE", "bfloat16")
    monkeypatch.setenv("LOCALSR_FLASHVSR_TCD_CHANNELS_LAST", "0")
    monkeypatch.setenv("LOCALSR_FLASHVSR_BATCHED_LQ", "1")
    eng_t4_ov = flashvsr_engine.FlashVSREngine(str(tmp_path), device="cuda:0")
    assert captured["dtype"] == torch.bfloat16
    assert captured["pipe"].tcd_channels_last is False
    assert captured["pipe"].batched_lq_proj is True
    eng_t4_ov.close()
    monkeypatch.delenv("LOCALSR_FLASHVSR_BATCHED_LQ")

    # 2. NVIDIA Ada (sm_89, L4): defaults to bfloat16 + serial channels_last + batched LQ.
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _dev: (8, 9))
    monkeypatch.delenv("LOCALSR_FLASHVSR_TORCH_DTYPE", raising=False)
    monkeypatch.delenv("LOCALSR_FLASHVSR_TCD_CHANNELS_LAST", raising=False)
    monkeypatch.setattr(
        torch.cuda,
        "get_device_properties",
        lambda _dev: SimpleNamespace(major=8, minor=9, gcnArchName=None),
    )
    eng_l4 = flashvsr_engine.FlashVSREngine(str(tmp_path), device="cuda:0")
    assert captured["dtype"] == torch.bfloat16
    assert captured["pipe"].batched_lq_proj is True
    assert captured["pipe"].tcd_channels_last is True
    eng_l4.close()

    # 3. AMD ROCm gfx1200 (RX 9060 XT): bfloat16, channels_last OFF, per-MemBlock empty_cache OFF.
    monkeypatch.setattr(torch.version, "hip", "7.2.0")
    monkeypatch.setattr(
        torch.cuda,
        "get_device_properties",
        lambda _dev: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
    )
    monkeypatch.delenv("LOCALSR_FLASHVSR_ROCM_TCD_EMPTY_CACHE", raising=False)
    eng_rdna4 = flashvsr_engine.FlashVSREngine(str(tmp_path), device="cuda:0")
    assert captured["dtype"] == torch.bfloat16
    assert captured["pipe"].tcd_channels_last is False
    assert captured["pipe"].rocm_release_calls == [False]
    assert captured["pipe"].batched_lq_proj is True
    eng_rdna4.close()
