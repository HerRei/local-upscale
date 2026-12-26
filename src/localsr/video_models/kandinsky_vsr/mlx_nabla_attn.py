# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Hermes Reisner.
#
# Custom Metal block-sparse flash attention for Kandinsky VSR 2.0 NABLA attention
# (block_size=64, head_dim=64). The Metal 8x8 MMA fragment helpers and online-softmax
# loop structure follow MLX's steel attention kernels (MIT License, Copyright (c) 2024-2026
# Apple Inc., mlx/backend/metal/kernels/steel/attn/; license text in
# src/localsr/video_models/flashvsr/LICENSES/MLX-MIT.txt).

"""Metal block-sparse attention (64-token NABLA blocks, head_dim=64) and reference fallback."""

from __future__ import annotations

import math
import os

import mlx.core as mx

from localsr.video_models.flashvsr.mlx_flashvsr import launches
from localsr.video_models.flashvsr.mlx_flashvsr.block_sparse_attn import compact_block_mask

_BLOCK_SIZE = 64
_HEAD_DIM = 64
_BQ = 32
_BK = 32
_WM = 4
_THREADGROUP_SIZE = _WM * 32  # 128 threads (4 simdgroups)

_METAL_HEADER = r"""
// Adapted from MLX steel attention (Copyright (c) 2024-2026 Apple Inc., MIT License).
#include <metal_stdlib>
#include <metal_simdgroup>
#include <metal_simdgroup_matrix>

using namespace metal;

#define NB_CONST static constant constexpr const
#define NB_UNROLL _Pragma("clang loop unroll(full)")

template <typename T>
struct NablaMMAFrag8x8 {
  typedef metal::simdgroup_matrix<T, 8, 8> mat_type;
  typedef metal::vec<T, 2> frag_type;

  template <typename U>
  using dtype_mat_t = typename metal::simdgroup_matrix<U, 8, 8>;
  template <typename U>
  using dtype_frag_t = typename metal::vec<U, 2>;

  static inline short2 get_coord(ushort simd_lane_id) {
    const short qid = simd_lane_id / 4;
    const short fm = (qid & 4) + ((simd_lane_id / 2) % 4);
    const short fn = (qid & 2) * 2 + (simd_lane_id % 2) * 2;
    return short2{fn, fm};
  }

  template <typename SrcPtrType>
  static inline void load(thread frag_type& dst, SrcPtrType src, int str_y) {
    dst[0] = static_cast<T>(src[0]);
    dst[1] = static_cast<T>(src[str_y]);
  }

  template <typename Atype, typename Btype, typename Ctype>
  static inline void mma(
      thread frag_type& D,
      thread dtype_frag_t<Atype>& A,
      thread dtype_frag_t<Btype>& B,
      thread dtype_frag_t<Ctype>& C) {
    mat_type D_mat;
    dtype_mat_t<Atype> A_mat;
    dtype_mat_t<Btype> B_mat;
    dtype_mat_t<Ctype> C_mat;

    reinterpret_cast<thread dtype_frag_t<Atype>&>(A_mat.thread_elements()) = A;
    reinterpret_cast<thread dtype_frag_t<Btype>&>(B_mat.thread_elements()) = B;
    reinterpret_cast<thread dtype_frag_t<Ctype>&>(C_mat.thread_elements()) = C;

    metal::simdgroup_multiply_accumulate(D_mat, A_mat, B_mat, C_mat);

    D = reinterpret_cast<thread frag_type&>(D_mat.thread_elements());
  }

  static inline void row_max(thread const frag_type& inp, thread T* out) {
    T t = metal::max(inp.x, inp.y);
    T q = metal::simd_shuffle_xor(t, ushort(1));
    q = metal::max(t, q);
    T s = metal::simd_shuffle_xor(q, ushort(8));
    s = metal::max(q, s);
    out[0] = metal::max(out[0], s);
  }

  static inline void row_sum(thread const frag_type& inp, thread T* out) {
    T t = inp.x + inp.y;
    T q = metal::simd_shuffle_xor(t, ushort(1));
    q = t + q;
    T s = metal::simd_shuffle_xor(q, ushort(8));
    s = q + s;
    out[0] = out[0] + s;
  }
};

template <typename T, int kTileRows_, int kTileCols_>
struct NablaMMATile8x8 {
  using Frag = NablaMMAFrag8x8<T>;
  typedef typename Frag::frag_type frag_type;
  NB_CONST int kTileRows = kTileRows_;
  NB_CONST int kTileCols = kTileCols_;
  NB_CONST int kNumFrags = kTileRows * kTileCols;
  NB_CONST int kElemsPerTile = kNumFrags * 2;

  frag_type val_frags[kNumFrags];

  inline void clear() thread {
    NB_UNROLL
    for (short i = 0; i < kNumFrags; ++i) {
      val_frags[i] = frag_type(0);
    }
  }

  inline thread frag_type& frag_at(short i, short j) thread {
    return val_frags[i * kTileCols + j];
  }

  inline thread T* elems() thread {
    return reinterpret_cast<thread T*>(val_frags);
  }

  template <typename U, int str_x, int str_y>
  inline void load_tgp(const threadgroup U* src) thread {
    NB_UNROLL
    for (short i = 0; i < kTileRows; ++i) {
      NB_UNROLL
      for (short j = 0; j < kTileCols; ++j) {
        Frag::load(
            frag_at(i, j),
            &src[(i * 8) * str_x + (j * 8) * str_y],
            str_y);
      }
    }
  }
};
"""

# Q fits entirely in registers (TQ=1, TD=8 => 16 elements/thread) after one cooperative load;
# KV_smem uses (32 * 72) * 2 B = 4,608 B so Apple GPUs get high threadgroup occupancy.
_METAL_SOURCE = f"""
constexpr short BQ = {_BQ};
constexpr short BK = {_BK};
constexpr short BD = {_HEAD_DIM};
constexpr short WM = {_WM};
constexpr short TGP_SIZE = {_THREADGROUP_SIZE};
constexpr short TQ = BQ / (WM * 8);
constexpr short TK = BK / 8;
constexpr short TD = BD / 8;
constexpr short padQ = 8;
constexpr short padKV = 8;
constexpr short LDQ_tgp = BD + padQ;
constexpr short LDKV_tgp = BD + padKV;

threadgroup uint4 Q_smem_u4[(BQ * LDQ_tgp) / 8];
threadgroup uint4 KV_smem_u4[(BK * LDKV_tgp) / 8];
threadgroup T* Q_smem = reinterpret_cast<threadgroup T*>(Q_smem_u4);
threadgroup T* KV_smem = reinterpret_cast<threadgroup T*>(KV_smem_u4);

const uint simd_lane_id = thread_index_in_simdgroup;
const uint simd_group_id = simdgroup_index_in_threadgroup;
const uint lid_flat = simd_group_id * 32 + simd_lane_id;

const int n_qb = q_shape[2] / {_BLOCK_SIZE};
const int n_kb = k_shape[2] / {_BLOCK_SIZE};
const int l_q = q_shape[2];
const int l_kv = k_shape[2];

const int n_q_tiles = l_q / BQ;
const int local_tile = int(threadgroup_position_in_grid.x);
const int global_tile = tile_offset[0] + local_tile;
const int q_tile_idx = global_tile % n_q_tiles;
const int bh_idx = global_tile / n_q_tiles;

const int q_row_start = q_tile_idx * BQ;
const int qb = q_row_start / {_BLOCK_SIZE};

const int sel_row_idx = bh_idx * n_qb + qb;
const int count = counts[sel_row_idx];

const size_t qo_head_off = size_t(bh_idx) * size_t(l_q) * size_t(BD);
device T* O_tile = out + size_t(local_tile) * size_t(BQ) * size_t(BD);

if (count <= 0) {{
  for (int idx = int(lid_flat); idx < BQ * BD; idx += TGP_SIZE) {{
    O_tile[idx] = T(0);
  }}
  return;
}}

const device T* Q_tile = q + qo_head_off + size_t(q_row_start) * size_t(BD);
const device T* K_head = k + size_t(bh_idx) * size_t(l_kv) * size_t(BD);
const device T* V_head = v + size_t(bh_idx) * size_t(l_kv) * size_t(BD);
const int sel_base = sel_row_idx * n_kb;

constexpr int vecs_per_row = BD / 8;
constexpr int q_total_vecs = BQ * vecs_per_row;
for (int v_idx = int(lid_flat); v_idx < q_total_vecs; v_idx += TGP_SIZE) {{
  int r = v_idx / vecs_per_row;
  int c8 = (v_idx % vecs_per_row) * 8;
  Q_smem_u4[(r * LDQ_tgp + c8) / 8] = *((const device uint4*)(&Q_tile[r * BD + c8]));
}}
threadgroup_barrier(mem_flags::mem_threadgroup);

using FragAcc = NablaMMAFrag8x8<float>;
NablaMMATile8x8<T, TQ, TD> Qreg;
NablaMMATile8x8<T, 1, TK> Ktile;
NablaMMATile8x8<float, TQ, TK> Stile;
NablaMMATile8x8<T, 1, 1> Vtile;
NablaMMATile8x8<float, TQ, TD> Otile;
Otile.clear();

const short2 sc = FragAcc::get_coord(ushort(simd_lane_id));
const short sm = sc.y;
const short sn = sc.x;
const short tm = short(simd_group_id) * (8 * TQ);

const short Qs_offset = (tm + sm) * LDQ_tgp + sn;
const short Ks_offset = sn * LDKV_tgp + sm;
const short Vs_offset = sm * LDKV_tgp + sn;

// Preload all TD=8 Q fragments into registers once per threadgroup.
NB_UNROLL
for (short dd = 0; dd < TD; ++dd) {{
  NB_UNROLL
  for (short iq = 0; iq < TQ; ++iq) {{
    NablaMMAFrag8x8<T>::load(
        Qreg.frag_at(iq, dd),
        &Q_smem[Qs_offset + iq * 8 * LDQ_tgp + dd * 8],
        1);
  }}
}}

float max_score[TQ];
float sum_score[TQ];
NB_UNROLL
for (short i = 0; i < TQ; ++i) {{
  max_score[i] = -FLT_MAX;
  sum_score[i] = 0.0f;
}}

// 1 / sqrt(64) * log2(e) = 0.125 * log2(e)
const float scale_log2e = 0.125f * M_LOG2E_F;
constexpr int n_sub = {_BLOCK_SIZE} / BK;
constexpr int kv_total_vecs = BK * vecs_per_row;

for (int i_blk = 0; i_blk < count; ++i_blk) {{
  const int kb = selected_kb[sel_base + i_blk];
  const device T* K_blk = K_head + size_t(kb) * {_BLOCK_SIZE} * size_t(BD);
  const device T* V_blk = V_head + size_t(kb) * {_BLOCK_SIZE} * size_t(BD);

  for (int sub = 0; sub < n_sub; ++sub) {{
    const bool is_first = (i_blk == 0) && (sub == 0);
    const device T* K_sub = K_blk + size_t(sub * BK) * size_t(BD);
    const device T* V_sub = V_blk + size_t(sub * BK) * size_t(BD);

    threadgroup_barrier(mem_flags::mem_threadgroup);
    for (int v_idx = int(lid_flat); v_idx < kv_total_vecs; v_idx += TGP_SIZE) {{
      int kr = v_idx / vecs_per_row;
      int kc = (v_idx % vecs_per_row) * 8;
      KV_smem_u4[(kr * LDKV_tgp + kc) / 8] = *((const device uint4*)(&K_sub[kr * BD + kc]));
    }}

    Stile.clear();
    threadgroup_barrier(mem_flags::mem_threadgroup);

    NB_UNROLL
    for (short dd = 0; dd < TD; ++dd) {{
      NB_UNROLL
      for (short ik = 0; ik < TK; ++ik) {{
        NablaMMAFrag8x8<T>::load(
            Ktile.frag_at(0, ik),
            &KV_smem[Ks_offset + ik * 8 * LDKV_tgp + dd * 8],
            LDKV_tgp);
      }}
      NB_UNROLL
      for (short iq = 0; iq < TQ; ++iq) {{
        NB_UNROLL
        for (short ik = 0; ik < TK; ++ik) {{
          FragAcc::mma(
              Stile.frag_at(iq, ik),
              Qreg.frag_at(iq, dd),
              Ktile.frag_at(0, ik),
              Stile.frag_at(iq, ik));
        }}
      }}
    }}

    NB_UNROLL
    for (short ii = 0; ii < NablaMMATile8x8<float, TQ, TK>::kElemsPerTile; ++ii) {{
      Stile.elems()[ii] *= scale_log2e;
    }}

    threadgroup_barrier(mem_flags::mem_threadgroup);
    for (int v_idx = int(lid_flat); v_idx < kv_total_vecs; v_idx += TGP_SIZE) {{
      int vr = v_idx / vecs_per_row;
      int vc = (v_idx % vecs_per_row) * 8;
      KV_smem_u4[(vr * LDKV_tgp + vc) / 8] = *((const device uint4*)(&V_sub[vr * BD + vc]));
    }}

    float new_max[TQ];
    float factor[TQ];
    NB_UNROLL
    for (short iq = 0; iq < TQ; ++iq) {{
      new_max[iq] = is_first ? -FLT_MAX : max_score[iq];
      NB_UNROLL
      for (short ik = 0; ik < TK; ++ik) {{
        FragAcc::row_max(Stile.frag_at(iq, ik), &new_max[iq]);
      }}
      factor[iq] = is_first ? 0.0f : fast::exp2(max_score[iq] - new_max[iq]);
      max_score[iq] = new_max[iq];

      float sum_tmp = 0.0f;
      NB_UNROLL
      for (short ik = 0; ik < TK; ++ik) {{
        Stile.frag_at(iq, ik)[0] = fast::exp2(Stile.frag_at(iq, ik)[0] - new_max[iq]);
        Stile.frag_at(iq, ik)[1] = fast::exp2(Stile.frag_at(iq, ik)[1] - new_max[iq]);
        FragAcc::row_sum(Stile.frag_at(iq, ik), &sum_tmp);
      }}
      sum_score[iq] = sum_score[iq] * factor[iq] + sum_tmp;

      NB_UNROLL
      for (short id = 0; id < TD; ++id) {{
        Otile.frag_at(iq, id)[0] *= factor[iq];
        Otile.frag_at(iq, id)[1] *= factor[iq];
      }}
    }}

    threadgroup_barrier(mem_flags::mem_threadgroup);

    NB_UNROLL
    for (short iq = 0; iq < TQ; ++iq) {{
      NB_UNROLL
      for (short id = 0; id < TD; ++id) {{
        NB_UNROLL
        for (short ik = 0; ik < TK; ++ik) {{
          Vtile.template load_tgp<T, LDKV_tgp, 1>(&KV_smem[Vs_offset + ik * 8 * LDKV_tgp + id * 8]);
          FragAcc::mma(
              Otile.frag_at(iq, id),
              Stile.frag_at(iq, ik),
              Vtile.frag_at(0, 0),
              Otile.frag_at(iq, id));
        }}
      }}
    }}
  }}
}}

NB_UNROLL
for (short iq = 0; iq < TQ; ++iq) {{
  float inv_sum = (sum_score[iq] > 0.0f) ? (1.0f / sum_score[iq]) : 0.0f;
  int row = tm + sm + iq * 8;
  NB_UNROLL
  for (short id = 0; id < TD; ++id) {{
    int col = sn + id * 8;
    float2 val = Otile.frag_at(iq, id) * inv_sum;
    O_tile[row * BD + col] = static_cast<T>(val.x);
    O_tile[row * BD + col + 1] = static_cast<T>(val.y);
  }}
}}
"""

_KERNEL = None


def _get_kernel():
    global _KERNEL
    if _KERNEL is None:
        _KERNEL = mx.fast.metal_kernel(
            name="kvsr_nabla_block_sparse_attn_64",
            input_names=["q", "k", "v", "selected_kb", "counts", "tile_offset"],
            output_names=["out"],
            header=_METAL_HEADER,
            source=_METAL_SOURCE,
            ensure_row_contiguous=True,
        )
    return _KERNEL


def metal_nabla_enabled() -> bool:
    return os.environ.get("LOCALSR_KVSR_METAL_NABLA", "1") != "0"


def nabla_attention_reference(
    q: mx.array,
    k: mx.array,
    v: mx.array,
    mask: mx.array,
    *,
    query_chunk: int = 512,
) -> mx.array:
    """Pure-MLX chunked masked SDPA reference for NABLA 64-token block masks."""
    _, _, tokens, head_dim = q.shape
    scale = 1.0 / math.sqrt(head_dim)
    parts = []
    for start in range(0, tokens, query_chunk):
        stop = min(start + query_chunk, tokens)
        rows = mask[:, :, start // _BLOCK_SIZE : stop // _BLOCK_SIZE]
        token_mask = mx.repeat(mx.repeat(rows, _BLOCK_SIZE, axis=2), _BLOCK_SIZE, axis=3)
        parts.append(
            mx.fast.scaled_dot_product_attention(
                q[:, :, start:stop], k, v, scale=scale, mask=token_mask
            )
        )
    return parts[0] if len(parts) == 1 else mx.concatenate(parts, axis=2)


def nabla_block_sparse_attention(
    q: mx.array,
    k: mx.array,
    v: mx.array,
    mask: mx.array,
) -> mx.array:
    """Dispatch NABLA 64x64 block-sparse attention to the custom Metal kernel (or reference)."""
    b, h, l_q, d = q.shape
    l_kv = k.shape[2]
    can_metal = (
        metal_nabla_enabled()
        and mx.is_available(mx.gpu)
        and d == _HEAD_DIM
        and l_q % _BLOCK_SIZE == 0
        and l_kv % _BLOCK_SIZE == 0
        and q.dtype in (mx.float16, mx.bfloat16)
        and k.dtype == q.dtype
        and v.dtype == q.dtype
    )
    if not can_metal:
        return nabla_attention_reference(q, k, v, mask)

    n_kb = l_kv // _BLOCK_SIZE
    selected_kb, counts = compact_block_mask(mask)
    q, k, v, selected_kb, counts = (mx.contiguous(a) for a in (q, k, v, selected_kb, counts))
    total_tiles = b * h * (l_q // _BQ)
    tile_flops = 4.0 * _BQ * n_kb * _BLOCK_SIZE * _HEAD_DIM
    ranges = launches.chunk_ranges(total_tiles, tile_flops)
    kernel = _get_kernel()
    outs = []
    for start, stop in ranges:
        part = kernel(
            inputs=[q, k, v, selected_kb, counts, mx.array([start], dtype=mx.int32)],
            template=[("T", q.dtype)],
            grid=((stop - start) * _THREADGROUP_SIZE, 1, 1),
            threadgroup=(_THREADGROUP_SIZE, 1, 1),
            output_shapes=[((stop - start) * _BQ, _HEAD_DIM)],
            output_dtypes=[q.dtype],
        )[0]
        if len(ranges) > 1:
            launches.submit_launch(part)
        outs.append(part)
    out = outs[0] if len(outs) == 1 else mx.concatenate(outs, axis=0)
    return out.reshape(b, h, l_q, d)
