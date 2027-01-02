"""Custom Metal compute kernels and structural inference accelerators for restoration models.

All kernels are compiled from pure Metal Shading Language source at runtime via
``torch.mps.compile_shader`` (zero precompiled binaries, zero extra dependencies) and fall back
cleanly to exact PyTorch reference implementations on CPU, CUDA, ROCm, XPU, or when disabled.

Environment switches:
- ``LOCALSR_DISABLE_RESTORE_KERNELS=1``: disable custom Metal compute shaders (use PyTorch fallback).
- ``LOCALSR_DISABLE_FFT_CONV=1``: disable overlap-save 2D FFT convolution for 17x17 kernels.
- ``LOCALSR_DISABLE_RESTORE_ACCEL=1``: disable all runtime module patching in
  ``accelerate_restoration_model``.
"""

from __future__ import annotations

import functools
import math
import os
import struct
from typing import Any

import torch
import torch.nn as nn
import torch.nn.functional as F

DISABLE_KERNELS_ENV = "LOCALSR_DISABLE_RESTORE_KERNELS"
DISABLE_FFT_CONV_ENV = "LOCALSR_DISABLE_FFT_CONV"
DISABLE_ACCEL_ENV = "LOCALSR_DISABLE_RESTORE_ACCEL"

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def kernels_disabled() -> bool:
    return os.environ.get(DISABLE_KERNELS_ENV, "").strip().lower() in _TRUTHY


def fft_conv_disabled() -> bool:
    return os.environ.get(DISABLE_FFT_CONV_ENV, "").strip().lower() in _TRUTHY


def accel_disabled() -> bool:
    return os.environ.get(DISABLE_ACCEL_ENV, "").strip().lower() in _TRUTHY


# ---------------------------------------------------------------------------
# Runtime-compiled Metal Shading Language kernels (Apple Silicon MPS)
# ---------------------------------------------------------------------------

_METAL_SOURCE = r"""
#include <metal_stdlib>
using namespace metal;

kernel void layernorm2d_f32(
    device const float* inp [[buffer(0)]],
    device const float* weight [[buffer(1)]],
    device const float* bias [[buffer(2)]],
    device float* out [[buffer(3)]],
    constant uint* params [[buffer(4)]], // [N, C, HW, eps_bits]
    uint gid [[thread_position_in_grid]]
) {
    uint N = params[0];
    uint C = params[1];
    uint HW = params[2];
    float eps = as_type<float>(params[3]);
    if (gid >= N * HW) return;
    uint n = gid / HW;
    uint hw = gid - n * HW;
    uint base = n * C * HW + hw;

    float sum = 0.0f;
    for (uint c = 0; c < C; ++c) {
        sum += inp[base + c * HW];
    }
    float invC = 1.0f / float(C);
    float mu = sum * invC;

    float var_sum = 0.0f;
    for (uint c = 0; c < C; ++c) {
        float d = inp[base + c * HW] - mu;
        var_sum += d * d;
    }
    float inv_std = rsqrt(var_sum * invC + eps);

    for (uint c = 0; c < C; ++c) {
        uint idx = base + c * HW;
        out[idx] = (inp[idx] - mu) * inv_std * weight[c] + bias[c];
    }
}

kernel void layernorm2d_f16(
    device const half* inp [[buffer(0)]],
    device const half* weight [[buffer(1)]],
    device const half* bias [[buffer(2)]],
    device half* out [[buffer(3)]],
    constant uint* params [[buffer(4)]], // [N, C, HW, eps_bits]
    uint gid [[thread_position_in_grid]]
) {
    uint N = params[0];
    uint C = params[1];
    uint HW = params[2];
    float eps = as_type<float>(params[3]);
    if (gid >= N * HW) return;
    uint n = gid / HW;
    uint hw = gid - n * HW;
    uint base = n * C * HW + hw;

    float sum = 0.0f;
    for (uint c = 0; c < C; ++c) {
        sum += float(inp[base + c * HW]);
    }
    float invC = 1.0f / float(C);
    float mu = sum * invC;

    float var_sum = 0.0f;
    for (uint c = 0; c < C; ++c) {
        float d = float(inp[base + c * HW]) - mu;
        var_sum += d * d;
    }
    float inv_std = rsqrt(var_sum * invC + eps);

    for (uint c = 0; c < C; ++c) {
        uint idx = base + c * HW;
        float val = (float(inp[idx]) - mu) * inv_std * float(weight[c]) + float(bias[c]);
        out[idx] = half(val);
    }
}

kernel void simple_gate_f32(
    device const float* inp [[buffer(0)]],
    device float* out [[buffer(1)]],
    constant uint* params [[buffer(2)]], // [N, C_half, HW]
    uint gid [[thread_position_in_grid]]
) {
    uint N = params[0];
    uint C_half = params[1];
    uint HW = params[2];
    uint stride = C_half * HW;
    if (gid >= N * stride) return;
    uint n = gid / stride;
    uint rem = gid - n * stride;
    uint base = n * 2 * stride + rem;
    out[gid] = inp[base] * inp[base + stride];
}

kernel void simple_gate_f16(
    device const half* inp [[buffer(0)]],
    device half* out [[buffer(1)]],
    constant uint* params [[buffer(2)]], // [N, C_half, HW]
    uint gid [[thread_position_in_grid]]
) {
    uint N = params[0];
    uint C_half = params[1];
    uint HW = params[2];
    uint stride = C_half * HW;
    if (gid >= N * stride) return;
    uint n = gid / stride;
    uint rem = gid - n * stride;
    uint base = n * 2 * stride + rem;
    out[gid] = half(float(inp[base]) * float(inp[base + stride]));
}

kernel void res_scale_add_f32(
    device const float* inp [[buffer(0)]],
    device const float* x [[buffer(1)]],
    device const float* scale [[buffer(2)]],
    device float* out [[buffer(3)]],
    constant uint* params [[buffer(4)]], // [N, C, HW]
    uint gid [[thread_position_in_grid]]
) {
    uint N = params[0];
    uint C = params[1];
    uint HW = params[2];
    if (gid >= N * C * HW) return;
    uint c = (gid / HW) % C;
    out[gid] = inp[gid] + x[gid] * scale[c];
}

kernel void res_scale_add_f16(
    device const half* inp [[buffer(0)]],
    device const half* x [[buffer(1)]],
    device const half* scale [[buffer(2)]],
    device half* out [[buffer(3)]],
    constant uint* params [[buffer(4)]], // [N, C, HW]
    uint gid [[thread_position_in_grid]]
) {
    uint N = params[0];
    uint C = params[1];
    uint HW = params[2];
    if (gid >= N * C * HW) return;
    uint c = (gid / HW) % C;
    out[gid] = half(float(inp[gid]) + float(x[gid]) * float(scale[c]));
}

kernel void rgb_to_hvit_f32(
    device const float* inp [[buffer(0)]],
    device float* out [[buffer(1)]],
    device const float* k_buf [[buffer(2)]],
    constant uint* params [[buffer(3)]], // [N, HW]
    uint gid [[thread_position_in_grid]]
) {
    uint N = params[0];
    uint HW = params[1];
    if (gid >= N * HW) return;
    uint n = gid / HW;
    uint hw = gid - n * HW;
    uint base = n * 3 * HW + hw;
    float r = inp[base];
    float g = inp[base + HW];
    float b = inp[base + 2 * HW];
    float eps = 1e-8f;
    float mx = max(r, max(g, b));
    float mn = min(r, min(g, b));
    float diff = mx - mn;
    float hue = 0.0f;
    if (mn != mx) {
        if (r == mx) {
            float raw = (g - b) / (diff + eps);
            hue = fmod(fmod(raw, 6.0f) + 6.0f, 6.0f);
        } else if (g == mx) {
            hue = 2.0f + (b - r) / (diff + eps);
        } else {
            hue = 4.0f + (r - g) / (diff + eps);
        }
    }
    hue = hue / 6.0f;
    float sat = (mx == 0.0f) ? 0.0f : (diff / (mx + eps));
    float k = k_buf[0];
    float cs = pow(sin(mx * 1.57079632679f) + eps, k);
    float ang = 6.28318530718f * hue;
    out[base] = cs * sat * cos(ang);
    out[base + HW] = cs * sat * sin(ang);
    out[base + 2 * HW] = mx;
}

kernel void phvit_to_rgb_f32(
    device const float* inp [[buffer(0)]],
    device float* out [[buffer(1)]],
    device const float* k_buf [[buffer(2)]],
    constant uint* params [[buffer(3)]], // [N, HW]
    uint gid [[thread_position_in_grid]]
) {
    uint N = params[0];
    uint HW = params[1];
    if (gid >= N * HW) return;
    uint n = gid / HW;
    uint hw = gid - n * HW;
    uint base = n * 3 * HW + hw;
    float eps = 1e-8f;
    float H = clamp(inp[base], -1.0f, 1.0f);
    float V = clamp(inp[base + HW], -1.0f, 1.0f);
    float I = clamp(inp[base + 2 * HW], 0.0f, 1.0f);
    float k = k_buf[0];
    float cs = pow(sin(I * 1.57079632679f) + eps, k);
    H = clamp(H / (cs + eps), -1.0f, 1.0f);
    V = clamp(V / (cs + eps), -1.0f, 1.0f);
    float h = atan2(V, H) / 6.28318530718f;
    h = h - floor(h);
    float s = clamp(sqrt(H * H + V * V), 0.0f, 1.0f);
    float v = I;
    float h6 = h * 6.0f;
    int hi = int(floor(h6));
    float f = h6 - float(hi);
    float p = v * (1.0f - s);
    float q = v * (1.0f - f * s);
    float t = v * (1.0f - (1.0f - f) * s);
    float r = 0.0f, g = 0.0f, b = 0.0f;
    if (hi == 0) { r = v; g = t; b = p; }
    else if (hi == 1) { r = q; g = v; b = p; }
    else if (hi == 2) { r = p; g = v; b = t; }
    else if (hi == 3) { r = p; g = q; b = v; }
    else if (hi == 4) { r = t; g = p; b = v; }
    else if (hi == 5) { r = v; g = p; b = q; }
    out[base] = r;
    out[base + HW] = g;
    out[base + 2 * HW] = b;
}

kernel void colour_affine_apply_f32(
    device const float* maps [[buffer(0)]],  // [N, 12, H, W]
    device const float* guide [[buffer(1)]], // [N, 3, H, W]
    device float* out [[buffer(2)]],         // [N, 3, H, W]
    constant uint* params [[buffer(3)]],     // [N, HW]
    uint gid [[thread_position_in_grid]]
) {
    uint N = params[0];
    uint HW = params[1];
    if (gid >= N * HW) return;
    uint n = gid / HW;
    uint hw = gid - n * HW;
    uint gbase = n * 3 * HW + hw;
    uint mbase = n * 12 * HW + hw;
    float g0 = guide[gbase];
    float g1 = guide[gbase + HW];
    float g2 = guide[gbase + 2 * HW];
    float r = maps[mbase + 0 * HW] * g0 + maps[mbase + 1 * HW] * g1 + maps[mbase + 2 * HW] * g2 + maps[mbase + 9 * HW];
    float g = maps[mbase + 3 * HW] * g0 + maps[mbase + 4 * HW] * g1 + maps[mbase + 5 * HW] * g2 + maps[mbase + 10 * HW];
    float b = maps[mbase + 6 * HW] * g0 + maps[mbase + 7 * HW] * g1 + maps[mbase + 8 * HW] * g2 + maps[mbase + 11 * HW];
    out[gbase] = clamp(r, 0.0f, 1.0f);
    out[gbase + HW] = clamp(g, 0.0f, 1.0f);
    out[gbase + 2 * HW] = clamp(b, 0.0f, 1.0f);
}
"""

_PARAM_CACHE: dict[tuple[str, tuple[int, ...]], torch.Tensor] = {}


@functools.cache
def _metal_lib() -> Any | None:
    from .hardware import mps_usable

    if not (hasattr(torch, "mps") and hasattr(torch.mps, "compile_shader")):
        return None
    if not mps_usable():
        return None
    try:
        return torch.mps.compile_shader(_METAL_SOURCE)
    except Exception:  # noqa: BLE001 - fall back to PyTorch reference
        return None


def _u32_params(device: torch.device, vals: tuple[int, ...]) -> torch.Tensor:
    key = (str(device), vals)
    cached = _PARAM_CACHE.get(key)
    if cached is not None:
        return cached
    if len(_PARAM_CACHE) > 256:
        _PARAM_CACHE.clear()
    tensor = torch.tensor(vals, dtype=torch.uint32, device=device)
    _PARAM_CACHE[key] = tensor
    return tensor


def _use_metal(tensor: torch.Tensor) -> Any | None:
    if tensor.device.type != "mps" or kernels_disabled():
        return None
    if tensor.dtype not in (torch.float32, torch.float16):
        return None
    return _metal_lib()


# ---------------------------------------------------------------------------
# Public kernel ops with exact reference fallbacks
# ---------------------------------------------------------------------------


def layernorm2d(
    x: torch.Tensor, weight: torch.Tensor, bias: torch.Tensor, eps: float = 1e-6
) -> torch.Tensor:
    """Channels-first LayerNorm2d on (N, C, H, W) with FP32 variance accumulation."""
    lib = _use_metal(x)
    if lib is not None and x.ndim == 4 and x.numel() > 0:
        x_c = x.contiguous()
        n, c, h, w = x_c.shape
        hw = h * w
        out = torch.empty_like(x_c)
        eps_bits = struct.unpack("<I", struct.pack("<f", float(eps)))[0]
        params = _u32_params(x_c.device, (n, c, hw, eps_bits))
        total = n * hw
        tg = min(256, total)
        grid = ((total + tg - 1) // tg) * tg
        fn = lib.layernorm2d_f16 if x_c.dtype == torch.float16 else lib.layernorm2d_f32
        fn(x_c, weight.contiguous(), bias.contiguous(), out, params, threads=grid, group_size=tg)
        return out
    # Reference fallback: compute statistics in FP32 when x is FP16/BF16 to avoid overflow.
    x_f = x.float() if x.dtype in (torch.float16, torch.bfloat16) else x
    mu = x_f.mean(1, keepdim=True)
    var = (x_f - mu).pow(2).mean(1, keepdim=True)
    y = (x_f - mu) * torch.rsqrt(var + eps)
    y = y * weight.float().view(1, -1, 1, 1) + bias.float().view(1, -1, 1, 1)
    return y.to(x.dtype)


def simple_gate(x: torch.Tensor) -> torch.Tensor:
    """NAFNet SimpleGate: split channels in half and multiply."""
    lib = _use_metal(x)
    if lib is not None and x.ndim == 4 and x.shape[1] % 2 == 0 and x.numel() > 0:
        x_c = x.contiguous()
        n, c2, h, w = x_c.shape
        c_half = c2 // 2
        hw = h * w
        out = torch.empty((n, c_half, h, w), dtype=x_c.dtype, device=x_c.device)
        params = _u32_params(x_c.device, (n, c_half, hw))
        total = n * c_half * hw
        tg = min(256, total)
        grid = ((total + tg - 1) // tg) * tg
        fn = lib.simple_gate_f16 if x_c.dtype == torch.float16 else lib.simple_gate_f32
        fn(x_c, out, params, threads=grid, group_size=tg)
        return out
    x1, x2 = x.chunk(2, dim=1)
    return x1 * x2


def res_scale_add(inp: torch.Tensor, x: torch.Tensor, scale: torch.Tensor) -> torch.Tensor:
    """Fused residual channel-scale add: ``inp + x * scale``."""
    lib = _use_metal(inp)
    if (
        lib is not None
        and inp.ndim == 4
        and inp.shape == x.shape
        and inp.dtype == x.dtype
        and inp.numel() > 0
    ):
        inp_c = inp.contiguous()
        x_c = x.contiguous()
        n, c, h, w = inp_c.shape
        hw = h * w
        out = torch.empty_like(inp_c)
        params = _u32_params(inp_c.device, (n, c, hw))
        total = n * c * hw
        tg = min(256, total)
        grid = ((total + tg - 1) // tg) * tg
        fn = lib.res_scale_add_f16 if inp_c.dtype == torch.float16 else lib.res_scale_add_f32
        fn(inp_c, x_c, scale.reshape(-1).contiguous(), out, params, threads=grid, group_size=tg)
        return out
    return inp + x * scale


def rgb_to_hvit(img: torch.Tensor, density_k: torch.Tensor) -> torch.Tensor:
    """Branchless, zero-sync RGB -> HVI transform matching Spandrel ``RGB_HVI.HVIT``."""
    lib = _use_metal(img)
    if lib is not None and img.ndim == 4 and img.shape[1] == 3 and img.numel() > 0:
        x_f = img.float().contiguous()
        n, _, h, w = x_f.shape
        hw = h * w
        out = torch.empty_like(x_f)
        params = _u32_params(x_f.device, (n, hw))
        total = n * hw
        tg = min(256, total)
        grid = ((total + tg - 1) // tg) * tg
        lib.rgb_to_hvit_f32(
            x_f, out, density_k.float().contiguous(), params, threads=grid, group_size=tg
        )
        return out.to(img.dtype)

    # Branchless PyTorch fallback (zero boolean-mask CPU syncs on CUDA/ROCm/CPU).
    x_f = img.float()
    eps = 1e-8
    r, g, b = x_f[:, 0], x_f[:, 1], x_f[:, 2]
    value = x_f.amax(dim=1)
    img_min = x_f.amin(dim=1)
    diff = value - img_min
    denom = diff + eps
    hue = torch.zeros_like(value)
    hue = torch.where(b == value, 4.0 + (r - g) / denom, hue)
    hue = torch.where(g == value, 2.0 + (b - r) / denom, hue)
    hue = torch.where(r == value, ((g - b) / denom) % 6.0, hue)
    hue = torch.where(img_min == value, torch.zeros_like(hue), hue) / 6.0

    saturation = torch.where(value == 0.0, torch.zeros_like(value), diff / (value + eps))
    k = density_k.float()
    color_sensitive = (torch.sin(value * (0.5 * math.pi)) + eps).pow(k)
    angle = (2.0 * math.pi) * hue
    cx = torch.cos(angle)
    cy = torch.sin(angle)
    hx = color_sensitive * saturation * cx
    vy = color_sensitive * saturation * cy
    return torch.stack((hx, vy, value), dim=1).to(img.dtype)


def phvit_to_rgb(
    img: torch.Tensor,
    density_k: torch.Tensor,
    *,
    gated: bool = False,
    gated2: bool = False,
    alpha: float = 1.0,
) -> torch.Tensor:
    """Branchless, zero-sync HVI -> RGB inverse transform matching Spandrel ``RGB_HVI.PHVIT``."""
    lib = _use_metal(img)
    if (
        lib is not None
        and not gated
        and not gated2
        and img.ndim == 4
        and img.shape[1] == 3
        and img.numel() > 0
    ):
        x_f = img.float().contiguous()
        n, _, h, w = x_f.shape
        hw = h * w
        out = torch.empty_like(x_f)
        params = _u32_params(x_f.device, (n, hw))
        total = n * hw
        tg = min(256, total)
        grid = ((total + tg - 1) // tg) * tg
        lib.phvit_to_rgb_f32(
            x_f, out, density_k.float().contiguous(), params, threads=grid, group_size=tg
        )
        return out.to(img.dtype)

    x_f = img.float()
    eps = 1e-8
    h_ch = x_f[:, 0].clamp(-1.0, 1.0)
    v_ch = x_f[:, 1].clamp(-1.0, 1.0)
    i_ch = x_f[:, 2].clamp(0.0, 1.0)
    k = density_k.float()
    cs = (torch.sin(i_ch * (0.5 * math.pi)) + eps).pow(k)
    h_ch = (h_ch / (cs + eps)).clamp(-1.0, 1.0)
    v_ch = (v_ch / (cs + eps)).clamp(-1.0, 1.0)
    hue = (torch.atan2(v_ch, h_ch) / (2.0 * math.pi)) % 1.0
    sat = torch.sqrt(h_ch * h_ch + v_ch * v_ch)
    if gated:
        sat = sat * 1.3
    sat = sat.clamp(0.0, 1.0)
    val = i_ch
    hi = torch.floor(hue * 6.0)
    frac = hue * 6.0 - hi
    p = val * (1.0 - sat)
    q = val * (1.0 - frac * sat)
    t = val * (1.0 - (1.0 - frac) * sat)
    zeros = torch.zeros_like(val)

    r = torch.where(hi == 0, val, zeros)
    r = torch.where(hi == 1, q, r)
    r = torch.where((hi == 2) | (hi == 3), p, r)
    r = torch.where(hi == 4, t, r)
    r = torch.where(hi == 5, val, r)

    g = torch.where(hi == 0, t, zeros)
    g = torch.where((hi == 1) | (hi == 2), val, g)
    g = torch.where(hi == 3, q, g)
    g = torch.where((hi == 4) | (hi == 5), p, g)

    b = torch.where((hi == 0) | (hi == 1), p, zeros)
    b = torch.where(hi == 2, t, b)
    b = torch.where((hi == 3) | (hi == 4), val, b)
    b = torch.where(hi == 5, q, b)

    rgb = torch.stack((r, g, b), dim=1)
    if gated2:
        rgb = rgb * alpha
    return rgb.to(img.dtype)


def colour_affine_apply(maps: torch.Tensor, guide: torch.Tensor) -> torch.Tensor:
    """Apply 12-channel per-pixel colour guided-filter affine map to 3-channel ``guide``.

    Avoids PyTorch MPS's slow strided ``.sum(dim=1)`` reduction (510 ms -> <5 ms on 12 MP).
    """
    lib = _use_metal(guide)
    if (
        lib is not None
        and guide.dtype == torch.float32
        and maps.dtype == torch.float32
        and guide.ndim == 4
        and maps.ndim == 4
        and guide.shape[1] == 3
        and maps.shape[1] == 12
        and guide.numel() > 0
    ):
        mc = maps.contiguous()
        gc_ = guide.contiguous()
        n, _, h, w = gc_.shape
        hw = h * w
        out = torch.empty_like(gc_)
        params = _u32_params(gc_.device, (n, hw))
        total = n * hw
        tg = min(256, total)
        grid = ((total + tg - 1) // tg) * tg
        lib.colour_affine_apply_f32(mc, gc_, out, params, threads=grid, group_size=tg)
        return out

    # Fast unrolled PyTorch fallback (also avoids slow .sum(1) on every backend).
    g0, g1, g2 = guide[:, 0:1], guide[:, 1:2], guide[:, 2:3]
    r = maps[:, 0:1] * g0 + maps[:, 1:2] * g1 + maps[:, 2:3] * g2 + maps[:, 9:10]
    g = maps[:, 3:4] * g0 + maps[:, 4:5] * g1 + maps[:, 5:6] * g2 + maps[:, 10:11]
    b = maps[:, 6:7] * g0 + maps[:, 7:8] * g1 + maps[:, 8:9] * g2 + maps[:, 11:12]
    return torch.cat((r, g, b), dim=1).clamp_(0.0, 1.0)


def overlap_save_fft_conv2d(
    x: torch.Tensor,
    weight: torch.Tensor,
    bias: torch.Tensor | None = None,
    *,
    block: int = 64,
) -> torch.Tensor:
    """Exact large-kernel dense Conv2d via power-of-2 overlap-save 2D FFT (zero persistent cache).

    Requires square odd kernels with ``padding = k // 2``, ``stride = 1``, ``groups = 1``.
    Falls back to ``F.conv2d`` when disabled or when spatial dims are too small for FFT to pay off.
    """
    co, ci, kh, kw = weight.shape
    pad = kh // 2
    if (
        fft_conv_disabled()
        or kh != kw
        or kh % 2 == 0
        or block <= 2 * pad
        or x.shape[-2] < block
        or x.shape[-1] < block
    ):
        return F.conv2d(x, weight, bias, stride=1, padding=pad)

    n, _, h, w = x.shape
    step = block - 2 * pad
    rem_h = (step - (h % step)) % step
    rem_w = (step - (w % step)) % step
    xp = F.pad(x.float(), (pad, pad + rem_w, pad, pad + rem_h), mode="constant", value=0.0)
    patches = xp.unfold(2, block, step).unfold(3, block, step)
    nh, nw = patches.shape[2], patches.shape[3]
    b_total = n * nh * nw
    patches = patches.permute(0, 2, 3, 1, 4, 5).reshape(b_total, ci, block, block)

    w_flip = torch.flip(weight.detach().float(), dims=(-2, -1))
    wp = torch.zeros((co, ci, block, block), device=x.device, dtype=torch.float32)
    wp[:, :, :kh, :kw] = w_flip
    wp = torch.roll(wp, shifts=(-pad, -pad), dims=(-2, -1))
    wf_m = torch.fft.rfft2(wp, s=(block, block)).flatten(2).permute(2, 1, 0)

    xf_m = torch.fft.rfft2(patches, s=(block, block)).flatten(2).permute(2, 0, 1)
    yf_m = torch.bmm(xf_m, wf_m)
    yf = yf_m.permute(1, 2, 0).reshape(b_total, co, block, block // 2 + 1)
    y_patches = torch.fft.irfft2(yf, s=(block, block))[:, :, pad : pad + step, pad : pad + step]
    y = (
        y_patches.reshape(n, nh, nw, co, step, step)
        .permute(0, 3, 1, 4, 2, 5)
        .reshape(n, co, nh * step, nw * step)[:, :, :h, :w]
    )
    if bias is not None:
        y = y + bias.float().view(1, co, 1, 1)
    return y.to(x.dtype)


# ---------------------------------------------------------------------------
# Runtime model accelerators (idempotent, exact math, reversible via env switch)
# ---------------------------------------------------------------------------


def _fold_conv_bn(conv: nn.Conv2d, bn: nn.BatchNorm2d) -> None:
    """Fold an eval-mode BatchNorm2d into its preceding Conv2d in place (exact math)."""
    if bn.running_mean is None or bn.running_var is None:
        return
    w = conv.weight.detach().float()
    b = (
        conv.bias.detach().float()
        if conv.bias is not None
        else torch.zeros(w.shape[0], device=w.device, dtype=torch.float32)
    )
    inv_std = torch.rsqrt(bn.running_var.float() + bn.eps)
    scale = (bn.weight.detach().float() if bn.affine else 1.0) * inv_std
    beta = bn.bias.detach().float() if bn.affine else torch.zeros_like(b)
    new_w = w * scale.view(-1, 1, 1, 1)
    new_b = (b - bn.running_mean.float()) * scale + beta
    conv.weight.data.copy_(new_w.to(conv.weight.dtype))
    if conv.bias is None:
        conv.bias = nn.Parameter(new_b.to(conv.weight.dtype))
    else:
        conv.bias.data.copy_(new_b.to(conv.weight.dtype))


def _accelerate_nafnet(root: nn.Module) -> bool:
    changed = False
    for mod in root.modules():
        cls = type(mod).__name__
        if (
            cls == "LayerNorm2d"
            and hasattr(mod, "weight")
            and hasattr(mod, "bias")
            and hasattr(mod, "eps")
        ):
            if not getattr(mod, "_localsr_accel", False):

                def _make_ln(m_ref):
                    def _fwd(x: torch.Tensor) -> torch.Tensor:
                        return layernorm2d(x, m_ref.weight, m_ref.bias, m_ref.eps)

                    return _fwd

                mod.forward = _make_ln(mod)  # type: ignore[method-assign]
                mod._localsr_accel = True  # type: ignore[attr-defined]
                changed = True
        elif (
            cls == "NAFBlock"
            and hasattr(mod, "norm1")
            and hasattr(mod, "beta")
            and hasattr(mod, "gamma")
        ):
            if not getattr(mod, "_localsr_accel", False):

                def _make_blk(b_ref):
                    def _fwd(inp: torch.Tensor) -> torch.Tensor:
                        x = layernorm2d(inp, b_ref.norm1.weight, b_ref.norm1.bias, b_ref.norm1.eps)
                        x = b_ref.conv1(x)
                        x = b_ref.conv2(x)
                        x = simple_gate(x)
                        x = x * b_ref.sca(x)
                        x = b_ref.conv3(x)
                        if b_ref.training:
                            x = b_ref.dropout1(x)
                        y = res_scale_add(inp, x, b_ref.beta)
                        x = b_ref.conv4(
                            layernorm2d(y, b_ref.norm2.weight, b_ref.norm2.bias, b_ref.norm2.eps)
                        )
                        x = simple_gate(x)
                        x = b_ref.conv5(x)
                        if b_ref.training:
                            x = b_ref.dropout2(x)
                        return res_scale_add(y, x, b_ref.gamma)

                    return _fwd

                mod.forward = _make_blk(mod)  # type: ignore[method-assign]
                mod._localsr_accel = True  # type: ignore[attr-defined]
                changed = True
    return changed


def _accelerate_scunet(root: nn.Module) -> bool:
    changed = False
    mask_cache: dict[tuple[int, int, int, int, torch.device, torch.dtype], torch.Tensor] = {}

    def _get_sw_mask(
        hw: int, ww: int, p: int, shift: int, device: torch.device, dtype: torch.dtype
    ) -> torch.Tensor:
        key = (hw, ww, p, shift, device, dtype)
        cached = mask_cache.get(key)
        if cached is not None:
            return cached
        if len(mask_cache) > 64:
            mask_cache.clear()
        am = torch.zeros(hw, ww, p, p, p, p, dtype=torch.bool, device=device)
        s = p - shift
        am[-1, :, :s, :, s:, :] = True
        am[-1, :, s:, :, :s, :] = True
        am[:, -1, :, :s, :, s:] = True
        am[:, -1, :, s:, :, :s] = True
        am = am.reshape(hw * ww, p * p, p * p)
        bias = torch.zeros_like(am, dtype=dtype)
        bias.masked_fill_(am, float("-inf"))
        bias = bias.unsqueeze(1)
        mask_cache[key] = bias
        return bias

    for mod in root.modules():
        cls = type(mod).__name__
        if (
            cls == "WMSA"
            and hasattr(mod, "relative_position_params")
            and hasattr(mod, "window_size")
        ):
            if not getattr(mod, "_localsr_accel", False):
                p = int(mod.window_size)
                coords = torch.stack(
                    torch.meshgrid(torch.arange(p), torch.arange(p), indexing="ij"), dim=-1
                ).reshape(-1, 2)
                rel = coords[:, None, :] - coords[None, :, :] + p - 1
                mod._rel_i = rel[:, :, 0].long()  # type: ignore[attr-defined]
                mod._rel_j = rel[:, :, 1].long()  # type: ignore[attr-defined]
                mod._rel_cache = {}  # type: ignore[attr-defined]
                mod._comb_cache = {}  # type: ignore[attr-defined]

                def _make_wmsa(m_ref):
                    def _fwd(x: torch.Tensor) -> torch.Tensor:
                        p_ = int(m_ref.window_size)
                        shift = p_ // 2
                        is_sw = m_ref.type != "W"
                        if is_sw:
                            x = torch.roll(x, shifts=(-shift, -shift), dims=(1, 2))
                        b, h, w, c = x.shape
                        hw, ww = h // p_, w // p_
                        nw, np_ = hw * ww, p_ * p_
                        xw = (
                            x.view(b, hw, p_, ww, p_, c)
                            .permute(0, 1, 3, 2, 4, 5)
                            .reshape(b * nw, np_, c)
                        )
                        nh, hd = int(m_ref.n_heads), int(m_ref.head_dim)
                        qkv = (
                            m_ref.embedding_layer(xw)
                            .view(b * nw, np_, 3, nh, hd)
                            .permute(2, 0, 3, 1, 4)
                        )
                        q, k, v = qkv[0], qkv[1], qkv[2]
                        rkey = (x.device, x.dtype, m_ref.relative_position_params.data_ptr())
                        rel_bias = m_ref._rel_cache.get(rkey)
                        if rel_bias is None:
                            m_ref._rel_cache.clear()
                            rel_bias = (
                                m_ref.relative_position_params[:, m_ref._rel_i, m_ref._rel_j]
                                .to(device=x.device, dtype=x.dtype)
                                .contiguous()
                            )
                            m_ref._rel_cache[rkey] = rel_bias
                        if is_sw:
                            ckey = (hw, ww, rkey)
                            comb = m_ref._comb_cache.get(ckey)
                            if comb is None:
                                if len(m_ref._comb_cache) > 16:
                                    m_ref._comb_cache.clear()
                                sw_mask = _get_sw_mask(hw, ww, p_, shift, x.device, x.dtype)
                                comb = (sw_mask + rel_bias.unsqueeze(0)).contiguous()
                                m_ref._comb_cache[ckey] = comb
                            attn_bias = comb if b == 1 else comb.repeat(b, 1, 1, 1)
                        else:
                            attn_bias = rel_bias.unsqueeze(0)
                        out = F.scaled_dot_product_attention(
                            q, k, v, attn_mask=attn_bias, scale=m_ref.scale
                        )
                        out = m_ref.linear(out.transpose(1, 2).reshape(b * nw, np_, c))
                        out = (
                            out.view(b, hw, ww, p_, p_, c)
                            .permute(0, 1, 3, 2, 4, 5)
                            .reshape(b, h, w, c)
                        )
                        if is_sw:
                            out = torch.roll(out, shifts=(shift, shift), dims=(1, 2))
                        return out

                    return _fwd

                mod.forward = _make_wmsa(mod)  # type: ignore[method-assign]
                mod._localsr_accel = True  # type: ignore[attr-defined]
                changed = True
        elif cls == "ConvTransBlock" and hasattr(mod, "conv1_1") and hasattr(mod, "trans_block"):
            if not getattr(mod, "_localsr_accel", False):

                def _make_ctb(b_ref):
                    def _fwd(x: torch.Tensor) -> torch.Tensor:
                        conv_x, trans_x = torch.split(
                            b_ref.conv1_1(x), (b_ref.conv_dim, b_ref.trans_dim), dim=1
                        )
                        conv_x = b_ref.conv_block(conv_x) + conv_x
                        trans_x = trans_x.permute(0, 2, 3, 1).contiguous()
                        trans_x = b_ref.trans_block(trans_x)
                        trans_x = trans_x.permute(0, 3, 1, 2).contiguous()
                        res = b_ref.conv1_2(torch.cat((conv_x, trans_x), dim=1))
                        return x + res

                    return _fwd

                mod.forward = _make_ctb(mod)  # type: ignore[method-assign]
                mod._localsr_accel = True  # type: ignore[attr-defined]
                changed = True
    return changed


def _accelerate_realplksr(root: nn.Module) -> bool:
    changed = False
    for mod in root.modules():
        if type(mod).__name__ == "PLKConv2d" and hasattr(mod, "conv") and hasattr(mod, "idx"):
            ks = mod.conv.kernel_size
            k_val = ks[0] if isinstance(ks, tuple) else int(ks)
            if k_val >= 13 and not getattr(mod, "_localsr_accel", False):

                def _make_plk(l_ref):
                    def _fwd(x: torch.Tensor) -> torch.Tensor:
                        if l_ref.training:
                            x1, x2 = torch.split(x, [l_ref.idx, x.size(1) - l_ref.idx], dim=1)
                            return torch.cat([l_ref.conv(x1), x2], dim=1)
                        x_part = x[:, : l_ref.idx]
                        if x.device.type == "mps":
                            x[:, : l_ref.idx] = overlap_save_fft_conv2d(
                                x_part, l_ref.conv.weight, l_ref.conv.bias
                            )
                        else:
                            x[:, : l_ref.idx] = l_ref.conv(x_part)
                        return x

                    return _fwd

                mod.forward = _make_plk(mod)  # type: ignore[method-assign]
                mod._localsr_accel = True  # type: ignore[attr-defined]
                changed = True
    return changed


def _accelerate_cidnet(root: nn.Module) -> bool:
    changed = False
    for mod in root.modules():
        cls = type(mod).__name__
        if cls == "RGB_HVI" and hasattr(mod, "density_k"):
            if not getattr(mod, "_localsr_accel", False):

                def _make_hvit(t_ref):
                    def _hvit(img: torch.Tensor) -> torch.Tensor:
                        return rgb_to_hvit(img, t_ref.density_k)

                    return _hvit

                def _make_phvit(t_ref):
                    def _phvit(img: torch.Tensor) -> torch.Tensor:
                        return phvit_to_rgb(
                            img,
                            t_ref.density_k,
                            gated=bool(getattr(t_ref, "gated", False)),
                            gated2=bool(getattr(t_ref, "gated2", False)),
                            alpha=float(getattr(t_ref, "alpha", 1.0)),
                        )

                    return _phvit

                for attr, fn in (("HVIT", _make_hvit(mod)), ("PHVIT", _make_phvit(mod))):
                    setattr(mod, attr, fn)
                mod._localsr_accel = True  # type: ignore[attr-defined]
                changed = True
        elif (
            cls == "LayerNorm"
            and getattr(mod, "data_format", None) == "channels_first"
            and hasattr(mod, "weight")
            and hasattr(mod, "bias")
        ):
            if not getattr(mod, "_localsr_accel", False):

                def _make_ln(m_ref):
                    def _fwd(x: torch.Tensor) -> torch.Tensor:
                        return layernorm2d(x, m_ref.weight, m_ref.bias, m_ref.eps)

                    return _fwd

                mod.forward = _make_ln(mod)  # type: ignore[method-assign]
                mod._localsr_accel = True  # type: ignore[attr-defined]
                changed = True
        elif cls == "CAB" and hasattr(mod, "q_dwconv") and hasattr(mod, "kv_dwconv"):
            if not getattr(mod, "_localsr_accel", False):

                def _make_cab(c_ref):
                    def _fwd(x: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
                        b, c, h, w = x.shape
                        nh = int(c_ref.num_heads)
                        cd = c // nh
                        q = c_ref.q_dwconv(c_ref.q(x)).view(b, nh, cd, h * w)
                        k, v = c_ref.kv_dwconv(c_ref.kv(y)).chunk(2, dim=1)
                        k = k.view(b, nh, cd, h * w)
                        v = v.view(b, nh, cd, h * w)
                        q = F.normalize(q, dim=-1)
                        k = F.normalize(k, dim=-1)
                        attn = ((q @ k.transpose(-2, -1)) * c_ref.temperature).softmax(dim=-1)
                        out = (attn @ v).view(b, c, h, w)
                        return c_ref.project_out(out)

                    return _fwd

                mod.forward = _make_cab(mod)  # type: ignore[method-assign]
                mod._localsr_accel = True  # type: ignore[attr-defined]
                changed = True
    return changed


def _accelerate_birefnet(root: nn.Module) -> bool:
    changed = False
    for mod in root.modules():
        if type(mod).__name__ == "BasicDecBlk" and not getattr(mod, "_localsr_bn_folded", False):
            if isinstance(getattr(mod, "conv_in", None), nn.Conv2d) and isinstance(
                getattr(mod, "bn_in", None), nn.BatchNorm2d
            ):
                _fold_conv_bn(mod.conv_in, mod.bn_in)
                mod.bn_in = nn.Identity()  # type: ignore[assignment]
                changed = True
            if isinstance(getattr(mod, "conv_out", None), nn.Conv2d) and isinstance(
                getattr(mod, "bn_out", None), nn.BatchNorm2d
            ):
                _fold_conv_bn(mod.conv_out, mod.bn_out)
                mod.bn_out = nn.Identity()  # type: ignore[assignment]
                changed = True
            mod._localsr_bn_folded = True  # type: ignore[attr-defined]
    return changed


def accelerate_restoration_model(model: Any, architecture: str) -> bool:
    """Apply verified, inference-exact optimizations to a loaded PyTorch restoration model.

    Safe to call repeatedly (idempotent) and no-ops when ``LOCALSR_DISABLE_RESTORE_ACCEL=1``.
    Returns True if any module was accelerated.
    """
    if accel_disabled():
        return False
    root = model if isinstance(model, nn.Module) else getattr(model, "model", None)
    if not isinstance(root, nn.Module):
        return False
    arch = architecture.strip().lower()
    if arch == "nafnet":
        return _accelerate_nafnet(root)
    if arch == "scunet":
        return _accelerate_scunet(root)
    if arch in {"plksr", "realplksr"}:
        return _accelerate_realplksr(root)
    if arch in {"hvi-cidnet", "hvicidnet", "cidnet"}:
        return _accelerate_cidnet(root)
    if arch == "birefnet":
        return _accelerate_birefnet(root)
    return False
