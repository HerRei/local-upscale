# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Hermes Reisner and LocalSR contributors. Part of the MLX port of FlashVSR (https://github.com/OpenImagingLab/FlashVSR).
#
# The fragment helpers and the loop in _METAL_HEADER / _METAL_SOURCE are adapted from MLX's steel
# attention for the M5's matrix units (MIT License, Copyright (c) 2025 Apple Inc.,
# mlx/backend/metal/kernels/steel/attn/nax.h and kernels/steel_attention_nax.h; text in
# LICENSES/MLX-MIT.txt).
"""The block-sparse attention kernel for GPUs with matrix units (M5 and newer).

``block_sparse_attn``'s kernel multiplies with ``simdgroup_multiply_accumulate``, which does not
use the matrix units an M5 has in every GPU core. This one computes the same sums with Metal 4's
``matmul2d``. On an M5 Max it runs about 4 times as fast (11.5 -> 45 to 49 TFLOPS) and is as
close to FP32 (relative error 0.0017 in BF16 for both).
"""

from __future__ import annotations

import functools
import logging
import os
import platform
import re

import mlx.core as mx

logger = logging.getLogger(__name__)

DISABLE_ENV = "LOCALSR_FLASHVSR_NAX"
# Rows of q per threadgroup: four SIMD groups with 16 rows each.
ROWS = 64
# The matrix units finish a launch of launches.MAX_LAUNCH_FLOPS in 3 ms on an M5 Max, and the gaps
# between launches then cost a third of the time. 2**39 FLOP take about 11 ms there and, at a
# quarter of the cores, 45 ms on an M5: the 35 to 50 ms launches.py allows an M1 Pro.
MAX_LAUNCH_FLOPS = 1 << 39

_METAL_HEADER = r"""
// Adapted from MLX steel attention (Copyright (c) 2025 Apple Inc., MIT License).
#include <metal_simdgroup>
#include <metal_simdgroup_matrix>
#include <metal_stdlib>
#include <MetalPerformancePrimitives/MetalPerformancePrimitives.h>

using namespace metal;

#define NAX_UNROLL _Pragma("clang loop unroll(full)")

// A 16x16 tile spread over the 32 threads of a SIMD group, 2 rows of 4 values in each.
struct NaxFrag {
  template <typename U>
  using frag_t = metal::vec<U, 8>;

  static short2 coord(ushort lane) {
    const short qid = lane >> 2;
    const short row = ((qid & 4) | ((lane >> 1) & 3));
    const short col = ((qid & 2) | (lane & 1)) * 4;
    return short2{col, row};
  }

  template <typename U>
  static void load(thread frag_t<U>& dst, const device U* src, int stride, short2 at) {
    src += at.y * stride + at.x;
    NAX_UNROLL
    for (short i = 0; i < 2; i++) {
      NAX_UNROLL
      for (short j = 0; j < 4; j++) {
        dst[i * 4 + j] = src[i * 8 * stride + j];
      }
    }
  }

  template <typename U>
  static void store(const thread frag_t<float>& src, device U* dst, int stride, short2 at) {
    dst += at.y * stride + at.x;
    NAX_UNROLL
    for (short i = 0; i < 2; i++) {
      NAX_UNROLL
      for (short j = 0; j < 4; j++) {
        dst[i * 8 * stride + j] = static_cast<U>(src[i * 4 + j]);
      }
    }
  }

  // C (16x32) += A (16x16) @ B (16x32, or 32x16 transposed)
  template <bool transpose_b, typename A, typename B>
  static void mma(
      thread frag_t<float>& c0,
      thread frag_t<float>& c1,
      const thread frag_t<A>& a,
      const thread frag_t<B>& b0,
      const thread frag_t<B>& b1) {
    constexpr auto desc = mpp::tensor_ops::matmul2d_descriptor(
        16, 32, 16, false, transpose_b, true,
        mpp::tensor_ops::matmul2d_descriptor::mode::multiply_accumulate);
    mpp::tensor_ops::matmul2d<desc, metal::execution_simdgroup> op;
    auto ta = op.template get_left_input_cooperative_tensor<A, B, float>();
    auto tb = op.template get_right_input_cooperative_tensor<A, B, float>();
    auto tc = op.template get_destination_cooperative_tensor<
        metal::remove_addrspace_t<decltype(ta)>,
        metal::remove_addrspace_t<decltype(tb)>,
        float>();
    NAX_UNROLL
    for (short i = 0; i < 8; i++) {
      ta[i] = a[i];
      tb[i] = b0[i];
      tb[8 + i] = b1[i];
      tc[i] = c0[i];
      tc[8 + i] = c1[i];
    }
    op.run(ta, tb, tc);
    NAX_UNROLL
    for (short i = 0; i < 8; i++) {
      c0[i] = tc[i];
      c1[i] = tc[8 + i];
    }
  }

  // v = (v - shift) as powers of two, and v *= factor, with one value per row.
  static void exp2_rows(thread frag_t<float>& v, float2 shift) {
    NAX_UNROLL
    for (short i = 0; i < 8; i++) {
      v[i] = fast::exp2(v[i] - shift[i / 4]);
    }
  }

  static void scale_rows(thread frag_t<float>& v, float2 factor) {
    NAX_UNROLL
    for (short i = 0; i < 8; i++) {
      v[i] *= factor[i / 4];
    }
  }

  // The largest value (or the sum) of each of a thread's two rows over the SIMD group.
  static float2 row_max(const thread frag_t<float>& v) {
    float2 t = float2(
        max(max(v[0], v[1]), max(v[2], v[3])), max(max(v[4], v[5]), max(v[6], v[7])));
    t = max(t, simd_shuffle_xor(t, ushort(1)));
    return max(t, simd_shuffle_xor(t, ushort(8)));
  }

  static float2 row_sum(const thread frag_t<float>& v) {
    float2 t = float2((v[0] + v[1]) + (v[2] + v[3]), (v[4] + v[5]) + (v[6] + v[7]));
    t = t + simd_shuffle_xor(t, ushort(1));
    return t + simd_shuffle_xor(t, ushort(8));
  }
};
"""

_METAL_SOURCE = f"""
// Adapted from MLX steel attention (Copyright (c) 2025 Apple Inc., MIT License).
constexpr short BQ = {ROWS};
constexpr short BK = 32;
constexpr short BD = 128;
constexpr short BLOCK = 128;
constexpr short TD = BD / 16;

const int l_q = q_shape[2];
const int l_kv = k_shape[2];
const int n_qb = l_q / BLOCK;
const int n_kb = l_kv / BLOCK;

// One launch covers the q tiles [tile_offset, tile_offset + grid.x) of the flattened
// (batch * head, q tile) index, as in block_sparse_attn.
const int n_q_tiles = l_q / BQ;
const int local_tile = int(threadgroup_position_in_grid.x);
const int global_tile = tile_offset[0] + local_tile;
const int q_tile = global_tile % n_q_tiles;
const int bh = global_tile / n_q_tiles;
const int row = bh * n_qb + q_tile * BQ / BLOCK;
const int count = counts[row];

const short rows_before = short(simdgroup_index_in_threadgroup) * 16;
const short2 at = NaxFrag::coord(ushort(thread_index_in_simdgroup));
const device T* Q = q + size_t(bh) * size_t(l_q) * BD + size_t(q_tile * BQ + rows_before) * BD;
const device T* K_head = k + size_t(bh) * size_t(l_kv) * BD;
const device T* V_head = v + size_t(bh) * size_t(l_kv) * BD;
device T* O = out + size_t(local_tile * BQ + rows_before) * BD;

vec<float, 8> acc[TD];
NAX_UNROLL
for (short id = 0; id < TD; id++) {{
  acc[id] = vec<float, 8>(0.0f);
}}
float2 top = float2(-FLT_MAX);
float2 total = float2(0.0f);

// 1 / sqrt(128) * log2(e)
const float scale_log2e = 0.08838834764831845f * M_LOG2E_F;

for (int i_blk = 0; i_blk < count; ++i_blk) {{
  const size_t first = size_t(selected_kb[row * n_kb + i_blk]) * BLOCK * BD;
  const device T* K = K_head + first;
  const device T* V = V_head + first;

  for (short sub = 0; sub < BLOCK / BK; ++sub, K += BK * BD, V += BK * BD) {{
    vec<float, 8> s0 = vec<float, 8>(0.0f);
    vec<float, 8> s1 = vec<float, 8>(0.0f);

#pragma clang loop unroll_count(4)
    for (short id = 0; id < TD; id++) {{
      vec<T, 8> qf, k0, k1;
      NaxFrag::load(qf, Q + id * 16, BD, at);
      NaxFrag::load(k0, K + id * 16, BD, at);
      NaxFrag::load(k1, K + 16 * BD + id * 16, BD, at);
      NaxFrag::template mma<true>(s0, s1, qf, k0, k1);
    }}
    s0 *= scale_log2e;
    s1 *= scale_log2e;

    const float2 new_top = max(top, max(NaxFrag::row_max(s0), NaxFrag::row_max(s1)));
    const float2 factor = fast::exp2(top - new_top);
    top = new_top;
    NaxFrag::exp2_rows(s0, new_top);
    NaxFrag::exp2_rows(s1, new_top);
    total = total * factor + NaxFrag::row_sum(s0) + NaxFrag::row_sum(s1);
    NAX_UNROLL
    for (short id = 0; id < TD; id++) {{
      NaxFrag::scale_rows(acc[id], factor);
    }}

    simdgroup_barrier(mem_flags::mem_none);
    NAX_UNROLL
    for (short id = 0; id < TD; id += 2) {{
      if (id == 4) {{
        threadgroup_barrier(mem_flags::mem_none);
      }}
      vec<T, 8> v0, v1;
      NaxFrag::load(v0, V + id * 16, BD, at);
      NaxFrag::load(v1, V + id * 16 + 16, BD, at);
      NaxFrag::template mma<false>(acc[id], acc[id + 1], s0, v0, v1);
      NaxFrag::load(v0, V + 16 * BD + id * 16, BD, at);
      NaxFrag::load(v1, V + 16 * BD + id * 16 + 16, BD, at);
      NaxFrag::template mma<false>(acc[id], acc[id + 1], s1, v0, v1);
    }}
  }}
}}

threadgroup_barrier(mem_flags::mem_none);
// A row without a selected block has no sum and comes out as zeros.
const float2 inv = select(float2(0.0f), 1.0f / total, total > 0.0f);
NAX_UNROLL
for (short id = 0; id < TD; id++) {{
  NaxFrag::scale_rows(acc[id], inv);
  NaxFrag::store(acc[id], O + id * 16, BD, at);
}}
"""

_KERNEL = None


def get_kernel():
    global _KERNEL
    if _KERNEL is None:
        _KERNEL = mx.fast.metal_kernel(
            name="flashvsr_block_sparse_attn_nax",
            input_names=["q", "k", "v", "selected_kb", "counts", "tile_offset"],
            output_names=["out"],
            header=_METAL_HEADER,
            source=_METAL_SOURCE,
            ensure_row_contiguous=True,
        )
    return _KERNEL


def has_matrix_units(architecture: str, macos: str) -> bool:
    """MLX's own rule (``is_nax_available``): macOS 26.2 and GPU generation 17, 18 on a phone."""
    match = re.fullmatch(r"applegpu_g(\d+)([a-z])", architecture)
    try:
        version = tuple(int(part) for part in macos.split(".")[:2])
    except ValueError:
        return False
    if match is None or version < (26, 2):
        return False
    return int(match[1]) >= (18 if match[2] == "p" else 17)


def available() -> bool:
    """Whether this Mac has the matrix units; LOCALSR_FLASHVSR_NAX=0 says no."""
    if os.environ.get(DISABLE_ENV, "").strip() == "0":
        return False
    architecture = str(mx.device_info(mx.gpu).get("architecture", ""))
    return has_matrix_units(architecture, platform.mac_ver()[0])


@functools.cache
def usable() -> bool:
    """Whether this Mac has the matrix units and the kernel computes the right sums on them.

    The check runs once per process, on a small attention: a system whose Metal compiler or
    driver cannot run the kernel keeps the other one.
    """
    if not available():
        return False
    from .block_sparse_attn import block_sparse_attention_metal

    try:
        keys = mx.random.split(mx.random.key(7), 4)
        q, k, v = (
            mx.random.normal((1, 2, length, 128), key=key).astype(mx.bfloat16)
            for length, key in zip((256, 512, 512), keys[:3], strict=True)
        )
        mask = mx.random.uniform(shape=(1, 2, 2, 4), key=keys[3]) < 0.5
        mask[:, 0, 1] = False
        with_units = block_sparse_attention_metal(q, k, v, mask, matrix_units=True)
        without = block_sparse_attention_metal(q, k, v, mask, matrix_units=False)
        difference = mx.max(mx.abs(with_units.astype(mx.float32) - without.astype(mx.float32)))
        # A NaN compares false, so it fails the check too.
        good = float(difference.item()) < 0.05
    except Exception as error:  # noqa: BLE001 - the other kernel runs everywhere
        logger.warning("The matrix-unit attention kernel is unavailable: %s", error)
        return False
    if not good:
        logger.warning("The matrix-unit attention kernel failed its check; using the other one")
    return good
