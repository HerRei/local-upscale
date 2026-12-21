# SPDX-License-Identifier: Apache-2.0
# Algorithm derived from OpenImagingLab/FlashVSR_Plus operators/flashvsr_attn
# (https://github.com/OpenImagingLab/FlashVSR_Plus, commit b515ffc6dba57fdc9ad84c66cadd87d05f27590a,
# Apache-2.0): FlashAttention-2 online-softmax loop over fixed-width packed row indices with zero
# host-device synchronization.
# Extended for LocalSR: native empty-row zeroing (no dummy-block attention), tail-token masking for
# non-128-aligned sequences, and safe prepare-time probing on CUDA and ROCm.
"""Direct Triton block-sparse attention kernel for FlashVSR's 128-token LCSA masks."""

from __future__ import annotations

import math

import torch
import torch.nn.functional as F

BLOCK_TOKENS = 128

try:
    import triton
    import triton.language as tl

    _HAS_TRITON = True
except (ImportError, OSError, RuntimeError):  # pragma: no cover - Triton is optional
    triton = None  # type: ignore[assignment]
    tl = None  # type: ignore[assignment]
    _HAS_TRITON = False


def triton_available() -> bool:
    """Return True when the optional ``triton`` package is importable."""
    return bool(_HAS_TRITON)


def block_mask_to_packed(block_mask: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
    """Pack ``[B, H, Q_blocks, K_blocks]`` boolean mask to fixed-width int32 indices without syncs.

    Returns ``row_counts`` of shape ``[B * H, Q_blocks]`` (int32) and ``col_idx`` of shape
    ``[B * H, Q_blocks, K_blocks]`` (int32). Only the first ``row_counts[bh, q]`` entries of each
    row are valid key-block indices; rows with zero allowed keys retain ``row_counts == 0``.
    Uses ``cumsum`` + ``scatter_reduce_("amin")`` to avoid ``nonzero()`` host synchronizations.
    """
    if block_mask.ndim != 4:
        raise ValueError("block_mask must have shape [batch, heads, query_blocks, key_blocks]")
    if block_mask.dtype != torch.bool:
        block_mask = block_mask.bool()
    batch, heads, query_blocks, key_blocks = block_mask.shape
    if key_blocks <= 0:
        raise ValueError("block_mask must contain at least one key block")

    flat = block_mask.reshape(batch * heads, query_blocks, key_blocks)
    row_counts = flat.sum(dim=-1, dtype=torch.int32)
    rank = flat.to(torch.int32).cumsum(dim=-1) - 1
    positions = rank.clamp_min(0)
    key_numbers = torch.arange(key_blocks, device=flat.device, dtype=torch.int32).view(
        1, 1, key_blocks
    )
    key_numbers = key_numbers.expand_as(flat)
    sentinel = torch.full_like(key_numbers, key_blocks)
    values = torch.where(flat, key_numbers, sentinel)
    packed = torch.full_like(key_numbers, key_blocks)
    packed.scatter_reduce_(2, positions, values, reduce="amin", include_self=True)
    return row_counts.contiguous(), packed.contiguous()


if _HAS_TRITON:

    @triton.jit
    def _block_sparse_fwd(
        q_ptr,
        k_ptr,
        v_ptr,
        row_counts_ptr,
        col_idx_ptr,
        out_ptr,
        stride_q_bh,
        stride_q_block,
        stride_q_token,
        stride_q_dim,
        stride_k_bh,
        stride_k_block,
        stride_k_token,
        stride_k_dim,
        stride_v_bh,
        stride_v_block,
        stride_v_token,
        stride_v_dim,
        stride_o_bh,
        stride_o_block,
        stride_o_token,
        stride_o_dim,
        q_blocks,
        sk_len,
        row_stride,
        col_stride,
        softmax_scale,
        HEAD_DIM: tl.constexpr,
        BLOCK_M: tl.constexpr,
        BLOCK_N: tl.constexpr,
        HAS_TAIL_K: tl.constexpr,
    ):
        """Online-softmax FlashAttention-2 loop over packed 128-token sparse key blocks."""
        pid = tl.program_id(0)
        tiles_per_query = 128 // BLOCK_M
        q_block = pid % q_blocks
        tile = (pid // q_blocks) % tiles_per_query
        bh = pid // (q_blocks * tiles_per_query)

        offs_m = tile * BLOCK_M + tl.max_contiguous(tl.arange(0, BLOCK_M), BLOCK_M)
        offs_d = tl.max_contiguous(tl.arange(0, HEAD_DIM), HEAD_DIM)
        tl.multiple_of(offs_d, 16)

        q_base = q_ptr + bh * stride_q_bh + q_block * stride_q_block
        q_ptrs = q_base + offs_m[:, None] * stride_q_token + offs_d[None, :] * stride_q_dim
        q = tl.load(q_ptrs)

        m_i = tl.full((BLOCK_M,), float("-inf"), dtype=tl.float32)
        l_i = tl.zeros((BLOCK_M,), dtype=tl.float32)
        acc = tl.zeros((BLOCK_M, HEAD_DIM), dtype=tl.float32)

        count = tl.load(row_counts_ptr + bh * row_stride + q_block)
        col_base = col_idx_ptr + bh * q_blocks * col_stride + q_block * col_stride

        for selected in tl.range(0, count):
            k_block = tl.load(col_base + selected)
            k_base = k_ptr + bh * stride_k_bh + k_block * stride_k_block
            v_base = v_ptr + bh * stride_v_bh + k_block * stride_v_block

            for n_start in tl.static_range(0, 128, BLOCK_N):
                offs_n = n_start + tl.arange(0, BLOCK_N)
                k_ptrs = k_base + offs_n[:, None] * stride_k_token + offs_d[None, :] * stride_k_dim
                v_ptrs = v_base + offs_n[:, None] * stride_v_token + offs_d[None, :] * stride_v_dim
                k = tl.load(k_ptrs)
                v = tl.load(v_ptrs)

                qk = tl.dot(q, tl.trans(k)) * softmax_scale
                if HAS_TAIL_K:
                    key_pos = k_block * 128 + offs_n
                    qk = tl.where(key_pos[None, :] < sk_len, qk, float("-inf"))
                m_ij = tl.max(qk, axis=1)
                m_new = tl.maximum(m_i, m_ij)
                # Guard -inf - (-inf) when a tail tile is completely masked.
                safe_m_new = tl.where(m_new > float("-inf"), m_new, 0.0)
                alpha = tl.where(m_i > float("-inf"), tl.exp(m_i - safe_m_new), 0.0)
                p = tl.where(qk > float("-inf"), tl.exp(qk - safe_m_new[:, None]), 0.0)
                l_i = l_i * alpha + tl.sum(p, axis=1)
                acc = acc * alpha[:, None] + tl.dot(p.to(v.dtype), v).to(tl.float32)
                m_i = m_new

        # Empty rows (count == 0) have l_i == 0 and store exact zeros rather than NaN.
        denom = tl.where(l_i > 0.0, l_i, 1.0)
        out = tl.where(l_i[:, None] > 0.0, acc / denom[:, None], 0.0)
        o_base = out_ptr + bh * stride_o_bh + q_block * stride_o_block
        o_ptrs = o_base + offs_m[:, None] * stride_o_token + offs_d[None, :] * stride_o_dim
        tl.store(o_ptrs, out.to(out_ptr.dtype.element_ty))


def triton_block_sparse_attention(
    q: torch.Tensor,
    k: torch.Tensor,
    v: torch.Tensor,
    mask: torch.Tensor,
    *,
    block_m: int = 128,
    block_n: int = 64,
    num_warps: int | None = None,
    num_stages: int = 2,
    aot: bool = False,
) -> torch.Tensor:
    """Run exact-mask Triton block-sparse attention on ``(B, H, Sq, D)`` GPU tensors."""
    if not aot and not _HAS_TRITON:
        raise RuntimeError("triton package is not installed")
    if not q.is_cuda:
        raise RuntimeError("triton_block_sparse_attention requires a CUDA or ROCm GPU tensor")
    if q.dtype not in (torch.float16, torch.bfloat16):
        raise RuntimeError(
            f"triton_block_sparse_attention requires float16 or bfloat16, got {q.dtype}"
        )

    B, H, Sq, D = q.shape
    Sk = k.shape[2]
    if Sq == 0 or Sk == 0 or B == 0 or H == 0:
        return torch.zeros_like(q)
    if D not in (64, 128):
        raise ValueError(f"triton_block_sparse_attention supports head_dim 64 or 128, got {D}")
    if block_m not in (64, 128) or BLOCK_TOKENS % block_m != 0:
        raise ValueError(f"block_m must be 64 or 128, got {block_m}")
    if block_n not in (64, 128) or BLOCK_TOKENS % block_n != 0:
        raise ValueError(f"block_n must be 64 or 128, got {block_n}")

    n_q = (Sq + BLOCK_TOKENS - 1) // BLOCK_TOKENS
    n_k = (Sk + BLOCK_TOKENS - 1) // BLOCK_TOKENS
    pad_q = n_q * BLOCK_TOKENS - Sq
    pad_k = n_k * BLOCK_TOKENS - Sk
    q_pad = F.pad(q, (0, 0, 0, pad_q)) if pad_q else q
    k_pad = F.pad(k, (0, 0, 0, pad_k)) if pad_k else k
    v_pad = F.pad(v, (0, 0, 0, pad_k)) if pad_k else v

    q_blk = q_pad.contiguous().reshape(B * H, n_q, BLOCK_TOKENS, D)
    k_blk = k_pad.contiguous().reshape(B * H, n_k, BLOCK_TOKENS, D)
    v_blk = v_pad.contiguous().reshape(B * H, n_k, BLOCK_TOKENS, D)

    row_counts, col_idx = block_mask_to_packed(mask)
    out_blk = torch.empty_like(q_blk)

    warps = (8 if block_m == 128 else 4) if num_warps is None else num_warps
    grid = (B * H * n_q * (BLOCK_TOKENS // block_m),)
    if aot:
        from .aot_attention import launch

        if (block_m, block_n, warps, num_stages) != (128, 64, 8, 2):
            raise ValueError("FlashVSR AOT attention uses the fixed compiled launch configuration")
        launch(q_blk, k_blk, v_blk, row_counts, col_idx, out_blk, sk_len=Sk)
    else:
        _block_sparse_fwd[grid](
            q_blk,
            k_blk,
            v_blk,
            row_counts,
            col_idx,
            out_blk,
            *q_blk.stride(),
            *k_blk.stride(),
            *v_blk.stride(),
            *out_blk.stride(),
            n_q,
            Sk,
            n_q,
            n_k,
            1.0 / math.sqrt(D),
            HEAD_DIM=D,
            BLOCK_M=block_m,
            BLOCK_N=block_n,
            HAS_TAIL_K=(pad_k > 0),
            num_warps=warps,
            num_stages=num_stages,
        )
    out = out_blk.reshape(B, H, n_q * BLOCK_TOKENS, D)
    return out[:, :, :Sq, :].contiguous() if pad_q else out
