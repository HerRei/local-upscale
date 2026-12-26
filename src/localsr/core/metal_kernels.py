"""Shared Metal inference kernels for Apple Silicon (PyTorch MPS).

Compiled at runtime from embedded Metal source via ``torch.mps.compile_shader`` (no
precompiled binaries or extra dependencies). Every entry point returns ``None`` whenever
disabled by environment variable, invoked outside MPS inference, given an unsupported
dtype/layout, or if shader compilation fails, so callers always fall back to the stock
PyTorch reference path.

Environment switches:
- ``LOCALSR_DISABLE_METAL_RMS_SILU=1``: disable fused channelwise RMSNorm(+SiLU).
- ``LOCALSR_DISABLE_METAL_GROUP_SILU=1``: disable fused 4D/5D GroupNorm+SiLU.
"""

from __future__ import annotations

import os
from functools import lru_cache

import torch

DISABLE_METAL_RMS_SILU_ENV = "LOCALSR_DISABLE_METAL_RMS_SILU"
DISABLE_METAL_GROUP_SILU_ENV = "LOCALSR_DISABLE_METAL_GROUP_SILU"

_RMS_F32_SRC = r"""
#include <metal_stdlib>
using namespace metal;

// 4 SIMD groups (128 threads), 1 pixel/lane. Fastest for C<=96 @ 512^2 and small spatial (64^2).
kernel void rms_silu_f32(
    device const float* x [[buffer(0)]],
    device const float* gamma [[buffer(1)]],
    device float* out [[buffer(2)]],
    constant uint& channels [[buffer(3)]],
    constant uint& pixels [[buffer(4)]],
    constant float& scale [[buffer(5)]],
    uint index [[thread_index_in_threadgroup]],
    uint2 group [[threadgroup_position_in_grid]])
{
    threadgroup float sums[128];
    uint partition = index >> 5;
    uint lane = index & 31u;
    uint pixel = group.x * 32u + lane;
    uint base = group.y * channels * pixels + pixel;
    float total = 0.0f;
    if (pixel < pixels) {
        for (uint c = partition; c < channels; c += 4u) {
            float value = x[base + c * pixels];
            total = fma(value, value, total);
        }
    }
    sums[index] = total;
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (pixel >= pixels) return;
    float length = sqrt((sums[lane] + sums[lane + 32u]) + (sums[lane + 64u] + sums[lane + 96u]));
    if (length < 1e-12f) length = 1e-12f;
    float inv = scale / length;
    for (uint c = partition; c < channels; c += 4u) {
        uint offset = base + c * pixels;
        float value = (x[offset] * inv) * gamma[c];
        out[offset] = value / (1.0f + exp(-value));
    }
}

// 8 SIMD groups (256 threads), float4 pixels (128 pixels/TG). 1.4x-3.6x faster for C>=128, P>=16384.
kernel void rms_silu_vec4_f32(
    device const float4* x [[buffer(0)]],
    device const float* gamma [[buffer(1)]],
    device float4* out [[buffer(2)]],
    constant uint& channels [[buffer(3)]],
    constant uint& vec_pixels [[buffer(4)]],
    constant float& scale [[buffer(5)]],
    uint tid [[thread_index_in_threadgroup]],
    uint2 gid [[threadgroup_position_in_grid]])
{
    threadgroup float4 sums[256];
    uint part = tid >> 5;
    uint lane = tid & 31u;
    uint vp = gid.x * 32u + lane;
    uint base = gid.y * channels * vec_pixels + vp;
    float4 acc = float4(0.0f);
    if (vp < vec_pixels) {
        for (uint c = part; c < channels; c += 8u) {
            float4 v = x[base + c * vec_pixels];
            acc = fma(v, v, acc);
        }
    }
    sums[tid] = acc;
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (vp >= vec_pixels) return;
    float4 s0 = (sums[lane] + sums[lane + 32u]) + (sums[lane + 64u] + sums[lane + 96u]);
    float4 s1 = (sums[lane + 128u] + sums[lane + 160u]) + (sums[lane + 192u] + sums[lane + 224u]);
    float4 inv = float4(scale) / max(sqrt(s0 + s1), float4(1e-12f));
    for (uint c = part; c < channels; c += 8u) {
        uint off = base + c * vec_pixels;
        float4 v = x[off] * inv * gamma[c];
        out[off] = v / (float4(1.0f) + exp(-v));
    }
}
"""

_RMS_GENERIC_SRC = r"""
#include <metal_stdlib>
using namespace metal;
using data_t = DATA_TYPE;

// Generic fp32/fp16/bf16 channelwise RMSNorm (+ optional SiLU) on 4D or 5D [B, C, P].
// Supports non-contiguous channel stride (e.g. single-frame 5D slice hidden_states[:, :, t:t+1])
// so KVAE frame-by-frame spatial norm runs zero-copy without allocating fp32 intermediates.
kernel void rms_norm_strided(
    device const data_t* x [[buffer(0)]],
    device const data_t* gamma [[buffer(1)]],
    device data_t* out [[buffer(2)]],
    constant uint& channels [[buffer(3)]],
    constant uint& pixels [[buffer(4)]],
    constant uint& x_c_stride [[buffer(5)]],
    constant uint& x_b_stride [[buffer(6)]],
    constant float& scale [[buffer(7)]],
    constant uint& do_silu [[buffer(8)]],
    uint tid [[thread_index_in_threadgroup]],
    uint2 gid [[threadgroup_position_in_grid]])
{
    threadgroup float sums[256];
    uint part = tid >> 5;
    uint lane = tid & 31u;
    uint pixel = gid.x * 32u + lane;
    uint x_base = gid.y * x_b_stride + pixel;
    uint o_base = gid.y * channels * pixels + pixel;
    float acc = 0.0f;
    if (pixel < pixels) {
        for (uint c = part; c < channels; c += 8u) {
            float v = float(x[x_base + c * x_c_stride]);
            acc = fma(v, v, acc);
        }
    }
    sums[tid] = acc;
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (pixel >= pixels) return;
    float s0 = (sums[lane] + sums[lane + 32u]) + (sums[lane + 64u] + sums[lane + 96u]);
    float s1 = (sums[lane + 128u] + sums[lane + 160u]) + (sums[lane + 192u] + sums[lane + 224u]);
    float inv = 1.0f / max(sqrt(s0 + s1), 1e-12f);
    for (uint c = part; c < channels; c += 8u) {
        float norm_val = float(data_t(float(x[x_base + c * x_c_stride]) * inv));
        float v = norm_val * scale * float(gamma[c]);
        if (do_silu) {
            float vr = float(data_t(v));
            v = vr / (1.0f + exp(-vr));
        }
        out[o_base + c * pixels] = data_t(v);
    }
}
"""

_GROUP_SILU_SRC = r"""
#include <metal_stdlib>
using namespace metal;
using data_t = DATA_TYPE;

// Vectorized, division-free 4D NCHW (T=1) and 5D NCTHW per-frame GroupNorm + SiLU.
// One threadgroup reduces and normalizes one (batch, frame, group) slice directly in-layout.
kernel void group_silu_5d(
    device const data_t* x [[buffer(0)]],
    device const data_t* gain [[buffer(1)]],
    device const data_t* bias [[buffer(2)]],
    device data_t* out [[buffer(3)]],
    constant uint& C [[buffer(4)]],
    constant uint& T [[buffer(5)]],
    constant uint& spatial [[buffer(6)]],
    constant uint& groups [[buffer(7)]],
    constant float& eps [[buffer(8)]],
    uint tid [[thread_index_in_threadgroup]],
    uint tg_id [[threadgroup_position_in_grid]],
    uint subgroup [[simdgroup_index_in_threadgroup]],
    uint lane [[thread_index_in_simdgroup]])
{
    constexpr uint TG = TG_SIZE;
    constexpr uint NSIMD = TG / 32u;
    threadgroup float s_sum[NSIMD], s_sq[NSIMD];

    uint g = tg_id % groups;
    uint bt = tg_id / groups;
    uint t = bt % T;
    uint b = bt / T;

    uint cpg = C / groups;
    uint c0 = g * cpg;
    uint plane_stride = T * spatial;
    uint base_bt = (b * C + c0) * plane_stride + t * spatial;

    const float anchor = float(x[base_bt]);
    float partial = 0.0f;
    float sq = 0.0f;

    uint spatial4 = spatial & ~3u;
    for (uint lc = 0; lc < cpg; ++lc) {
        device const data_t* xp = x + base_bt + lc * plane_stride;
        for (uint p = tid * 4u; p < spatial4; p += TG * 4u) {
            float d0 = float(xp[p]) - anchor;
            float d1 = float(xp[p + 1u]) - anchor;
            float d2 = float(xp[p + 2u]) - anchor;
            float d3 = float(xp[p + 3u]) - anchor;
            partial += (d0 + d1) + (d2 + d3);
            sq = fma(d0, d0, fma(d1, d1, fma(d2, d2, fma(d3, d3, sq))));
        }
        for (uint p = spatial4 + tid; p < spatial; p += TG) {
            float d = float(xp[p]) - anchor;
            partial += d;
            sq = fma(d, d, sq);
        }
    }

    partial = simd_sum(partial);
    sq = simd_sum(sq);
    if (lane == 0) {
        s_sum[subgroup] = partial;
        s_sq[subgroup] = sq;
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);

    float mean = 0.0f;
    float variance = 0.0f;
    for (uint i = 0; i < NSIMD; ++i) {
        mean += s_sum[i];
        variance += s_sq[i];
    }
    float inv_n = 1.0f / float(cpg * spatial);
    mean *= inv_n;
    variance = max(0.0f, variance * inv_n - mean * mean);
    const float inv_std = rsqrt(variance + eps);
    const float shift_mean = anchor + mean;

    for (uint lc = 0; lc < cpg; ++lc) {
        uint c = c0 + lc;
        float w_eff = float(gain[c]) * inv_std;
        float b_eff = float(bias[c]) - shift_mean * w_eff;
        device const data_t* xp = x + base_bt + lc * plane_stride;
        device data_t* op = out + base_bt + lc * plane_stride;
        for (uint p = tid * 4u; p < spatial4; p += TG * 4u) {
            float n0 = float(data_t(fma(float(xp[p]), w_eff, b_eff)));
            float n1 = float(data_t(fma(float(xp[p + 1u]), w_eff, b_eff)));
            float n2 = float(data_t(fma(float(xp[p + 2u]), w_eff, b_eff)));
            float n3 = float(data_t(fma(float(xp[p + 3u]), w_eff, b_eff)));
            op[p]      = data_t(n0 / (1.0f + exp(-n0)));
            op[p + 1u] = data_t(n1 / (1.0f + exp(-n1)));
            op[p + 2u] = data_t(n2 / (1.0f + exp(-n2)));
            op[p + 3u] = data_t(n3 / (1.0f + exp(-n3)));
        }
        for (uint p = spatial4 + tid; p < spatial; p += TG) {
            float n = float(data_t(fma(float(xp[p]), w_eff, b_eff)));
            op[p] = data_t(n / (1.0f + exp(-n)));
        }
    }
}
"""

_METAL_DTYPE = {
    torch.float32: "float",
    torch.float16: "half",
    torch.bfloat16: "bfloat",
}


@lru_cache(maxsize=1)
def _rms_f32_shaders():
    compile_shader = getattr(torch.mps, "compile_shader", None)
    if compile_shader is None:
        return None
    try:
        mod = compile_shader(_RMS_F32_SRC)
        return mod.rms_silu_f32, mod.rms_silu_vec4_f32
    except (RuntimeError, SyntaxError):
        return None


@lru_cache(maxsize=4)
def _rms_generic_shader(dtype: torch.dtype):
    compile_shader = getattr(torch.mps, "compile_shader", None)
    metal_type = _METAL_DTYPE.get(dtype)
    if compile_shader is None or metal_type is None:
        return None
    try:
        return compile_shader(_RMS_GENERIC_SRC.replace("DATA_TYPE", metal_type)).rms_norm_strided
    except (RuntimeError, SyntaxError):
        return None


@lru_cache(maxsize=12)
def _group_silu_shader(dtype: torch.dtype, tg_size: int):
    compile_shader = getattr(torch.mps, "compile_shader", None)
    metal_type = _METAL_DTYPE.get(dtype)
    if compile_shader is None or metal_type is None:
        return None
    try:
        src = _GROUP_SILU_SRC.replace("DATA_TYPE", metal_type).replace("TG_SIZE", str(tg_size))
        return compile_shader(src).group_silu_5d
    except (RuntimeError, SyntaxError):
        return None


def _channel_plane_strides(x: torch.Tensor) -> tuple[int, int, int, int, int] | None:
    """Return ``(batch, channels, pixels, c_stride, b_stride)`` if each channel plane is contiguous."""
    if x.ndim == 4:
        batch, channels, height, width = x.shape
        pixels = height * width
        if not x.is_contiguous():
            if x.stride(3) != 1 or (height > 1 and x.stride(2) != width):
                return None
        return batch, channels, pixels, x.stride(1), x.stride(0)
    if x.ndim == 5:
        batch, channels, frames, height, width = x.shape
        pixels = frames * height * width
        if not x.is_contiguous():
            if x.stride(4) != 1 or (height > 1 and x.stride(3) != width):
                return None
            if frames > 1 and x.stride(2) != height * width:
                return None
        return batch, channels, pixels, x.stride(1), x.stride(0)
    return None


def metal_rms_silu(
    x: torch.Tensor,
    gamma: torch.Tensor,
    scale: float,
    *,
    apply_silu: bool = True,
) -> torch.Tensor | None:
    """Fuse channelwise RMSNorm (+ optional SiLU) for 4D NCHW or 5D NCTHW tensors on MPS."""
    if (
        x.device.type != "mps"
        or x.dtype not in _METAL_DTYPE
        or x.ndim not in (4, 5)
        or not gamma.is_contiguous()
        or gamma.dtype != x.dtype
        or gamma.device != x.device
        or torch.is_grad_enabled()
        or os.getenv(DISABLE_METAL_RMS_SILU_ENV) == "1"
    ):
        return None
    layout = _channel_plane_strides(x)
    if layout is None:
        return None
    batch, channels, pixels, c_stride, b_stride = layout
    if pixels <= 0 or channels <= 0 or gamma.numel() != channels:
        return None
    max_index = (batch - 1) * b_stride + (channels - 1) * c_stride + pixels
    if max_index >= 2**31 or x.numel() >= 2**31:
        return None

    # Fast fp32 contiguous path (VOSR QwenVAE): vec4 for mid-channels, scalar v1 otherwise.
    if x.is_contiguous() and x.dtype == torch.float32 and apply_silu:
        shaders = _rms_f32_shaders()
        if shaders is None:
            return None
        scalar_sh, vec4_sh = shaders
        out = torch.empty_like(x)
        if channels >= 128 and pixels >= 16384 and pixels % 4 == 0:
            vp = pixels // 4
            vec4_sh(
                x,
                gamma,
                out,
                channels,
                vp,
                float(scale),
                threads=((vp + 31) // 32 * 256, batch),
                group_size=(256, 1),
                arg_casts={3: "int32", 4: "int32"},
            )
            return out
        scalar_sh(
            x,
            gamma,
            out,
            channels,
            pixels,
            float(scale),
            threads=((pixels + 31) // 32 * 128, batch),
            group_size=(128, 1),
            arg_casts={3: "int32", 4: "int32"},
        )
        return out

    # Generic fp16/bf16/fp32 (and strided single-frame 5D slices in KVAE).
    shader = _rms_generic_shader(x.dtype)
    if shader is None:
        return None
    out = torch.empty(x.shape, dtype=x.dtype, device=x.device)
    shader(
        x,
        gamma,
        out,
        channels,
        pixels,
        c_stride,
        b_stride,
        float(scale),
        1 if apply_silu else 0,
        threads=((pixels + 31) // 32 * 256, batch),
        group_size=(256, 1),
        arg_casts={3: "int32", 4: "int32", 5: "int32", 6: "int32", 8: "int32"},
    )
    return out


def metal_group_silu(
    x: torch.Tensor,
    weight: torch.Tensor | None,
    bias: torch.Tensor | None,
    num_groups: int,
    eps: float = 1e-6,
) -> torch.Tensor | None:
    """Fuse 4D NCHW or 5D NCTHW per-frame GroupNorm + SiLU on MPS.

    Handles both contiguous 5D ``(B, C, T, H, W)`` directly in-layout and 5D views whose
    underlying storage is already ``(B, T, C, H, W)`` (e.g. output of ``mps_conv3d_as_conv2d``)
    with zero transpose copies.
    """
    if (
        x.device.type != "mps"
        or x.dtype not in _METAL_DTYPE
        or x.ndim not in (4, 5)
        or weight is None
        or bias is None
        or not weight.is_contiguous()
        or not bias.is_contiguous()
        or weight.dtype != x.dtype
        or bias.dtype != x.dtype
        or weight.device != x.device
        or bias.device != x.device
        or torch.is_grad_enabled()
        or os.getenv(DISABLE_METAL_GROUP_SILU_ENV) == "1"
    ):
        return None
    if not (0 < x.numel() < 2**31):
        return None

    # Handle 5D BTCHW-strided views (from mps_conv3d_as_conv2d) zero-copy via 4D dispatch.
    if x.ndim == 5 and not x.is_contiguous():
        btchw = x.permute(0, 2, 1, 3, 4)
        if not btchw.is_contiguous():
            return None
        b, t, c, h, w = btchw.shape
        out4 = metal_group_silu(btchw.reshape(b * t, c, h, w), weight, bias, num_groups, eps)
        if out4 is None:
            return None
        return out4.reshape(b, t, c, h, w).permute(0, 2, 1, 3, 4)

    if not x.is_contiguous():
        return None

    if x.ndim == 4:
        batch, channels, height, width = x.shape
        frames = 1
    else:
        batch, channels, frames, height, width = x.shape

    if num_groups <= 0 or channels % num_groups != 0 or height <= 0 or width <= 0 or frames <= 0:
        return None
    if weight.numel() != channels or bias.numel() != channels:
        return None

    spatial = height * width
    total_groups = batch * frames * num_groups
    if total_groups <= 32 and spatial >= 4096:
        tg_size = 1024
    elif total_groups <= 64 and spatial >= 1024:
        tg_size = 512
    else:
        tg_size = 256

    shader = _group_silu_shader(x.dtype, tg_size)
    if shader is None:
        return None

    out = torch.empty_like(x)
    shader(
        x,
        weight,
        bias,
        out,
        channels,
        frames,
        spatial,
        num_groups,
        float(eps),
        threads=total_groups * tg_size,
        group_size=tg_size,
        arg_casts={4: "int32", 5: "int32", 6: "int32", 7: "int32"},
    )
    return out
