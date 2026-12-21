"""Runtime inference optimizations for CNN and transformer upscalers.

All optimizations are inference-only (training mode falls back to the original forward),
keep existing engine APIs and memory budgets, release transient scratch buffers after
each forward, and can be disabled with ``LOCALSR_DISABLE_FAST_CNN=1``.
"""

from __future__ import annotations

import functools
import logging
import os
import types

import torch
import torch.nn.functional as F

logger = logging.getLogger(__name__)

DISABLE_ENV = "LOCALSR_DISABLE_FAST_CNN"
DISABLE_ARCHS_ENV = "LOCALSR_DISABLE_FAST_CNN_ARCHS"
DISABLE_PLKSR_FFT_ENV = "LOCALSR_DISABLE_PLKSR_FFT"
DISABLE_METAL_KERNELS_ENV = "LOCALSR_DISABLE_FAST_CNN_METAL"
ENABLE_SPAN_CONV_CAT_SPLIT_ENV = "LOCALSR_ENABLE_SPAN_CONV_CAT_SPLIT"

_PLKSR_FFT_BSIZE = 64

_METAL_SOURCE = """
#include <metal_stdlib>
using namespace metal;

kernel void spab_tail_half(device const half4* out3, device const half4* x,
                           device half4* dst, uint idx [[thread_position_in_grid]]) {
    half4 a = out3[idx];
    half4 b = x[idx];
    half4 s = half4(1.0f / (1.0f + exp(-float4(a)))) - half4(0.5h);
    dst[idx] = (a + b) * s;
}

kernel void spab_tail_float(device const float4* out3, device const float4* x,
                            device float4* dst, uint idx [[thread_position_in_grid]]) {
    float4 a = out3[idx];
    float4 b = x[idx];
    float4 s = 1.0f / (1.0f + exp(-a)) - 0.5f;
    dst[idx] = (a + b) * s;
}

kernel void prelu_2d_f32(device float4* data, device const float* weight,
                         constant uint& plane_vec4, constant uint& channels,
                         uint3 gid [[thread_position_in_grid]]) {
    if (gid.x >= plane_vec4) return;
    float w = weight[gid.y];
    uint idx = (gid.z * channels + gid.y) * plane_vec4 + gid.x;
    float4 v = data[idx];
    data[idx] = select(v * w, v, v > 0.0f);
}

kernel void prelu_2d_f16(device half4* data, device const half* weight,
                         constant uint& plane_vec4, constant uint& channels,
                         uint3 gid [[thread_position_in_grid]]) {
    if (gid.x >= plane_vec4) return;
    half w = weight[gid.y];
    uint idx = (gid.z * channels + gid.y) * plane_vec4 + gid.x;
    half4 v = data[idx];
    data[idx] = select(v * w, v, v > half4(0.0h));
}

kernel void mul_sigmoid_f32(device const float4* x, device const float4* g,
                            device float4* dst, uint idx [[thread_position_in_grid]]) {
    float4 xv = x[idx];
    float4 gv = g[idx];
    dst[idx] = xv / (1.0f + exp(-gv));
}

kernel void mul_sigmoid_f16(device const half4* x, device const half4* g,
                            device half4* dst, uint idx [[thread_position_in_grid]]) {
    float4 xv = float4(x[idx]);
    float4 gv = float4(g[idx]);
    dst[idx] = half4(xv / (1.0f + exp(-gv)));
}

kernel void mish_inplace_f32(device float4* data, uint idx [[thread_position_in_grid]]) {
    float4 x = data[idx];
    float4 sp = select(log(1.0f + exp(x)), x, x > 20.0f);
    data[idx] = x * tanh(sp);
}

// Single-pass register-tiled in-place bias + optional mask + softmax for Nk <= 256.
kernel void bias_mask_softmax_reg_f32(
    device float* attn,
    device const float* rpb,
    device const float* mask,
    constant uint& nW,
    constant uint& nH,
    constant uint& Nq,
    constant uint& Nk,
    constant uint& has_mask,
    uint3 tgid [[threadgroup_position_in_grid]],
    uint lane [[thread_index_in_simdgroup]]
) {
    uint q = tgid.x;
    uint h = tgid.y;
    uint bw = tgid.z;
    uint w = bw % nW;
    device float* row = attn + (((bw * nH + h) * Nq + q) * Nk);
    device const float* rpb_row = rpb + ((h * Nq + q) * Nk);
    device const float* mask_row = has_mask ? (mask + ((w * Nq + q) * Nk)) : nullptr;

    float vals[8];
    uint cnt = 0;
    float local_max = -INFINITY;
    for (uint k = lane; k < Nk; k += 32) {
        float v = row[k] + rpb_row[k];
        if (has_mask) v += mask_row[k];
        vals[cnt++] = v;
        local_max = max(local_max, v);
    }
    float row_max = simd_max(local_max);

    float local_sum = 0.0f;
    for (uint i = 0; i < cnt; ++i) {
        float e = exp(vals[i] - row_max);
        vals[i] = e;
        local_sum += e;
    }
    float inv_sum = 1.0f / simd_sum(local_sum);

    for (uint i = 0, k = lane; i < cnt; ++i, k += 32) {
        row[k] = vals[i] * inv_sum;
    }
}

// General in-place bias + optional mask + softmax for Nk > 256 (e.g. HAT OCAB Nk=576).
kernel void bias_mask_softmax_gen_f32(
    device float* attn,
    device const float* rpb,
    device const float* mask,
    constant uint& nW,
    constant uint& nH,
    constant uint& Nq,
    constant uint& Nk,
    constant uint& has_mask,
    uint3 tgid [[threadgroup_position_in_grid]],
    uint lane [[thread_index_in_simdgroup]]
) {
    uint q = tgid.x;
    uint h = tgid.y;
    uint bw = tgid.z;
    uint w = bw % nW;
    device float* row = attn + (((bw * nH + h) * Nq + q) * Nk);
    device const float* rpb_row = rpb + ((h * Nq + q) * Nk);
    device const float* mask_row = has_mask ? (mask + ((w * Nq + q) * Nk)) : nullptr;

    float local_max = -INFINITY;
    for (uint k = lane; k < Nk; k += 32) {
        float v = row[k] + rpb_row[k];
        if (has_mask) v += mask_row[k];
        row[k] = v;
        local_max = max(local_max, v);
    }
    float row_max = simd_max(local_max);

    float local_sum = 0.0f;
    for (uint k = lane; k < Nk; k += 32) {
        float e = exp(row[k] - row_max);
        row[k] = e;
        local_sum += e;
    }
    float inv_sum = 1.0f / simd_sum(local_sum);

    for (uint k = lane; k < Nk; k += 32) {
        row[k] *= inv_sum;
    }
}
"""


@functools.lru_cache(maxsize=1)
def _metal_lib():
    if os.environ.get(DISABLE_METAL_KERNELS_ENV) == "1":
        return None
    if not (hasattr(torch, "mps") and hasattr(torch.mps, "compile_shader")):
        return None
    try:
        return torch.mps.compile_shader(_METAL_SOURCE)
    except (AttributeError, RuntimeError):
        logger.debug("Fast CNN Metal shaders are unavailable.", exc_info=True)
        return None


@functools.lru_cache(maxsize=1)
def _mps_dummy_mask() -> torch.Tensor:
    return torch.zeros(1, device="mps", dtype=torch.float32)


def _metal_bias_mask_softmax(
    attn: torch.Tensor, rpb: torch.Tensor, mask: torch.Tensor | None
) -> bool:
    """In-place fused (attn + rpb [+ mask]) -> softmax on MPS FP32. Returns True if dispatched."""
    if (
        attn.device.type != "mps"
        or attn.dtype != torch.float32
        or not attn.is_contiguous()
        or os.environ.get(DISABLE_METAL_KERNELS_ENV) == "1"
    ):
        return False
    lib = _metal_lib()
    if lib is None:
        return False
    bw, nh, nq, nk = attn.shape
    if mask is not None and (not mask.is_contiguous() or mask.dtype != torch.float32):
        mask = mask.to(device=attn.device, dtype=torch.float32).contiguous()
    nw = mask.shape[0] if mask is not None else bw
    kern = lib.bias_mask_softmax_reg_f32 if nk <= 256 else lib.bias_mask_softmax_gen_f32
    kern(
        attn,
        rpb,
        mask if mask is not None else _mps_dummy_mask(),
        nw,
        nh,
        nq,
        nk,
        1 if mask is not None else 0,
        threads=(nq * 32, nh, bw),
        group_size=(32, 1, 1),
    )
    return True


def _disabled() -> bool:
    return os.environ.get(DISABLE_ENV) == "1"


def clear_runtime_caches(model) -> None:
    """Drop derived GPU/CPU caches (FFT weights, RPB tables, window masks) before parking."""
    network = getattr(model, "model", model)
    if not isinstance(network, torch.nn.Module):
        return
    for module in network.modules():
        for attr in (
            "_lsr_fft_cache",
            "_lsr_rpb_cache",
            "_lsr_mask_cache",
            "_lsr_cat_weights",
            "_lsr_rrdb_scratch",
        ):
            cache = module.__dict__.get(attr)
            if isinstance(cache, dict):
                cache.clear()
            elif cache is not None:
                module.__dict__[attr] = None


# ---------------------------------------------------------------------------
# 1. RRDB / ESRGAN: zero-cat shared dense scratch buffer + exact in-place add
# ---------------------------------------------------------------------------
def _optimize_rrdb(network: torch.nn.Module) -> None:
    scratch: dict[tuple, torch.Tensor] = {}
    network.__dict__["_lsr_rrdb_scratch"] = scratch
    patched_any = False

    for module in network.modules():
        name = type(module).__name__
        if name == "ResidualDenseBlock_5C" and not hasattr(module, "_lsr_orig_forward"):
            orig_fwd = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_fwd

            def _fast_rdb(self, x, _orig=orig_fwd, _scratch=scratch):
                if (
                    self.training
                    or self.conv1x1 is not None
                    or not x.is_contiguous()
                    or torch.jit.is_tracing()
                    or torch.onnx.is_in_onnx_export()
                ):
                    return _orig(x)
                b, c, h, w = x.shape
                first = self.conv1[0] if isinstance(self.conv1, torch.nn.Sequential) else self.conv1
                gc_ch = first.out_channels
                key = (b, c + 4 * gc_ch, h, w, x.dtype, x.device)
                buf = _scratch.get(key)
                if buf is None:
                    buf = torch.empty((b, c + 4 * gc_ch, h, w), dtype=x.dtype, device=x.device)
                    _scratch[key] = buf
                buf[:, :c].copy_(x)
                c1 = c + gc_ch
                buf[:, c:c1].copy_(self.conv1(buf[:, :c]))
                c2 = c1 + gc_ch
                buf[:, c1:c2].copy_(self.conv2(buf[:, :c1]))
                c3 = c2 + gc_ch
                buf[:, c2:c3].copy_(self.conv3(buf[:, :c2]))
                c4 = c3 + gc_ch
                buf[:, c3:c4].copy_(self.conv4(buf[:, :c3]))
                x5 = self.conv5(buf)
                return x5.mul_(0.2).add_(x)

            module.forward = types.MethodType(_fast_rdb, module)
            patched_any = True
        elif name == "RRDB" and not hasattr(module, "_lsr_orig_forward"):
            orig_rrdb = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_rrdb

            def _fast_rrdb(self, x, _orig=orig_rrdb):
                if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                    return _orig(x)
                out = self.RDB1(x)
                out = self.RDB2(out)
                out = self.RDB3(out)
                return out.mul_(0.2).add_(x)

            module.forward = types.MethodType(_fast_rrdb, module)
            patched_any = True

    if patched_any and not hasattr(network, "_lsr_rrdb_wrapped"):
        orig_net_fwd = network.forward
        network.__dict__["_lsr_rrdb_wrapped"] = True

        def _net_fwd_with_cleanup(self, x, _orig=orig_net_fwd, _scratch=scratch):
            try:
                return _orig(x)
            finally:
                _scratch.clear()

        network.forward = types.MethodType(_net_fwd_with_cleanup, network)


# ---------------------------------------------------------------------------
# 2. Compact (SRVGGNetCompact): pre-shuffle nearest residual + 2D Metal PReLU
# ---------------------------------------------------------------------------
def _optimize_compact(network: torch.nn.Module) -> None:
    if type(network).__name__ != "SRVGGNetCompact" or hasattr(network, "_lsr_orig_forward"):
        return
    orig_fwd = network.forward
    network.__dict__["_lsr_orig_forward"] = orig_fwd

    def _fast_compact(self, x, _orig=orig_fwd):
        if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
            return _orig(x)
        out = x
        lib = (
            _metal_lib()
            if (x.device.type == "mps" and os.environ.get(DISABLE_METAL_KERNELS_ENV) != "1")
            else None
        )
        for layer in self.body:
            if (
                lib is not None
                and isinstance(layer, torch.nn.PReLU)
                and out.device.type == "mps"
                and out.dtype in (torch.float32, torch.float16)
                and out.is_contiguous()
                and layer.weight.numel() == out.shape[1]
            ):
                b, c, h, w = out.shape
                plane = h * w
                if plane % 4 == 0:
                    p4 = plane // 4
                    kern = lib.prelu_2d_f32 if out.dtype == torch.float32 else lib.prelu_2d_f16
                    kern(out, layer.weight, p4, c, threads=(p4, c, b))
                    continue
            out = layer(out)
        # Pre-shuffle nearest residual: pixel_shuffle(out + repeat_x) == pixel_shuffle(out) + nearest(x)
        b, c, h, w = x.shape
        if self.num_in_ch == self.num_out_ch and out.shape[1] == c * self.upscale * self.upscale:
            s2 = self.upscale * self.upscale
            out = out.view(b, c, s2, h, w).add_(x.unsqueeze(2)).view(b, c * s2, h, w)
            return self.upsampler(out)
        out = self.upsampler(out)
        return out.add_(F.interpolate(x, scale_factor=self.upscale, mode="nearest"))

    network.forward = types.MethodType(_fast_compact, network)


# ---------------------------------------------------------------------------
# 3. SPAN: Metal fused SPAB tail + zero-cat conv_cat
# ---------------------------------------------------------------------------
def _optimize_span(network: torch.nn.Module) -> None:
    if type(network).__name__ != "SPAN" or hasattr(network, "_lsr_orig_forward"):
        return
    for module in network.modules():
        if type(module).__name__ == "SPAB" and not hasattr(module, "_lsr_orig_forward"):
            orig_spab = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_spab

            def _fast_spab(self, x, _orig=orig_spab):
                if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                    return _orig(x)
                out1 = self.act1(self.c1_r(x))
                out2 = self.act1(self.c2_r(out1))
                out3 = self.c3_r(out2)
                if (
                    out3.device.type == "mps"
                    and out3.dtype in (torch.float16, torch.float32)
                    and out3.is_contiguous()
                    and x.is_contiguous()
                    and out3.numel() % 4 == 0
                    and os.environ.get(DISABLE_METAL_KERNELS_ENV) != "1"
                ):
                    lib = _metal_lib()
                    if lib is not None:
                        dst = torch.empty_like(out3)
                        kern = (
                            lib.spab_tail_half
                            if out3.dtype == torch.float16
                            else lib.spab_tail_float
                        )
                        kern(out3, x, dst, threads=out3.numel() // 4)
                        return dst, out1, None
                sim_att = torch.sigmoid(out3) - 0.5
                return (out3 + x) * sim_att, out1, sim_att

            module.forward = types.MethodType(_fast_spab, module)

    orig_span = network.forward
    network.__dict__["_lsr_orig_forward"] = orig_span
    network.__dict__["_lsr_cat_weights"] = {}

    def _fast_span(self, x, _orig=orig_span):
        if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
            return _orig(x)
        if self.is_norm:
            if self.mean.device != x.device or self.mean.dtype != x.dtype:
                self.mean = self.mean.type_as(x)
            x = (x - self.mean) * self.img_range
        out_feature = self.conv_1(x)
        out_b1, _, _ = self.block_1(out_feature)
        out_b2, _, _ = self.block_2(out_b1)
        out_b3, _, _ = self.block_3(out_b2)
        out_b4, _, _ = self.block_4(out_b3)
        out_b5, _, _ = self.block_5(out_b4)
        out_b6, out_b5_2, _ = self.block_6(out_b5)
        out_b6 = self.conv_2(out_b6)

        w = self.conv_cat.weight
        b = self.conv_cat.bias
        c = out_feature.shape[1]
        if (
            os.environ.get(ENABLE_SPAN_CONV_CAT_SPLIT_ENV) == "1"
            and w.shape[1] == 4 * c
            and w.shape[2] == 1
            and w.shape[3] == 1
        ):
            key = (w.data_ptr(), w.device, w.dtype)
            cache = self.__dict__["_lsr_cat_weights"]
            parts = cache.get(key)
            if parts is None:
                cache.clear()
                parts = (
                    w[:, :c].contiguous(),
                    w[:, c : 2 * c].contiguous(),
                    w[:, 2 * c : 3 * c].contiguous(),
                    w[:, 3 * c :].contiguous(),
                )
                cache[key] = parts
            out = F.conv2d(out_feature, parts[0], b)
            out.add_(F.conv2d(out_b6, parts[1]))
            out.add_(F.conv2d(out_b1, parts[2]))
            out.add_(F.conv2d(out_b5_2, parts[3]))
        else:
            out = self.conv_cat(torch.cat([out_feature, out_b6, out_b1, out_b5_2], 1))
        return self.upsampler(out)

    network.forward = types.MethodType(_fast_span, network)


# ---------------------------------------------------------------------------
# 4. RealPLKSR: Overlap-Save 64x64 2D FFT 17x17 conv + Metal EA + in-place ops
# ---------------------------------------------------------------------------
def _make_os_fft_weight(weight: torch.Tensor, bsize: int = _PLKSR_FFT_BSIZE) -> torch.Tensor:
    """Precompute flipped 2D rFFT weight tensor of shape (bsize * (bsize//2 + 1), C_in, C_out)."""
    out_c, in_c, k, _ = weight.shape
    wf = torch.zeros((out_c, in_c, bsize, bsize), device=weight.device, dtype=torch.float32)
    wf[:, :, :k, :k] = weight.flip(-2, -1)
    w_fft = torch.fft.rfft2(wf, s=(bsize, bsize))
    return w_fft.permute(2, 3, 1, 0).reshape(-1, in_c, out_c).contiguous()


def overlap_save_fft_conv2d(
    inp: torch.Tensor,
    w_c: torch.Tensor,
    bias: torch.Tensor | None,
    *,
    bsize: int = _PLKSR_FFT_BSIZE,
    kernel_size: int = 17,
) -> torch.Tensor:
    """Exact linear 2D convolution via radix-2 overlap-save 2D rFFT + complex bmm."""
    _, c_in, h, w_in = inp.shape
    pad = kernel_size // 2
    valid = bsize - kernel_size + 1
    ny = (h + valid - 1) // valid
    nx = (w_in + valid - 1) // valid
    pad_h = ny * valid + kernel_size - 1 - h - pad
    pad_w = nx * valid + kernel_size - 1 - w_in - pad
    padded = F.pad(inp[0], (pad, pad_w, pad, pad_h))
    patches = (
        padded.unfold(1, bsize, valid)
        .unfold(2, bsize, valid)
        .permute(1, 2, 0, 3, 4)
        .reshape(ny * nx, c_in, bsize, bsize)
    )
    x_f = torch.fft.rfft2(patches, s=(bsize, bsize))
    nblk = ny * nx
    br = bsize // 2 + 1
    c_out = w_c.shape[-1]
    xf = x_f.permute(2, 3, 0, 1).reshape(bsize * br, nblk, c_in)
    yf = torch.bmm(xf, w_c)
    y_f = yf.view(bsize, br, nblk, c_out).permute(2, 3, 0, 1)
    y_blk = torch.fft.irfft2(y_f, s=(bsize, bsize))[:, :, kernel_size - 1 :, kernel_size - 1 :]
    y = (
        y_blk.view(ny, nx, c_out, valid, valid)
        .permute(2, 0, 3, 1, 4)
        .reshape(1, c_out, ny * valid, nx * valid)
    )
    out = y[:, :, :h, :w_in]
    return out + bias if bias is not None else out


def _optimize_plksr(network: torch.nn.Module) -> None:
    for module in network.modules():
        name = type(module).__name__
        if name == "PLKConv2d" and not hasattr(module, "_lsr_orig_forward"):
            orig_plk = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_plk
            module.__dict__["_lsr_fft_cache"] = None

            def _fast_plk(self, x, _orig=orig_plk):
                if (
                    self.training
                    or x.device.type != "mps"
                    or x.dtype != torch.float32
                    or x.shape[0] != 1
                    or os.environ.get(DISABLE_PLKSR_FFT_ENV) == "1"
                    or torch.jit.is_tracing()
                    or torch.onnx.is_in_onnx_export()
                ):
                    return _orig(x)
                w = self.conv.weight
                k = w.shape[-1]
                if (
                    k < 13
                    or k != w.shape[-2]
                    or x.shape[-2] < _PLKSR_FFT_BSIZE
                    or x.shape[-1] < _PLKSR_FFT_BSIZE
                ):
                    return _orig(x)
                cached = self.__dict__["_lsr_fft_cache"]
                key = (w.data_ptr(), w.device, w.dtype)
                if cached is None or cached[0] != key:
                    w_c = _make_os_fft_weight(w.detach(), _PLKSR_FFT_BSIZE)
                    b = (
                        self.conv.bias.detach().view(1, -1, 1, 1)
                        if self.conv.bias is not None
                        else None
                    )
                    self.__dict__["_lsr_fft_cache"] = (key, w_c, b)
                else:
                    _, w_c, b = cached
                x[:, : self.idx] = overlap_save_fft_conv2d(
                    x[:, : self.idx], w_c, b, bsize=_PLKSR_FFT_BSIZE, kernel_size=k
                )
                return x

            module.forward = types.MethodType(_fast_plk, module)
        elif name == "EA" and not hasattr(module, "_lsr_orig_forward"):
            orig_ea = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_ea

            def _fast_ea(self, x, _orig=orig_ea):
                if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                    return _orig(x)
                if (
                    x.device.type == "mps"
                    and x.dtype in (torch.float32, torch.float16)
                    and x.is_contiguous()
                    and x.numel() % 4 == 0
                    and os.environ.get(DISABLE_METAL_KERNELS_ENV) != "1"
                ):
                    lib = _metal_lib()
                    if lib is not None:
                        g = self.f[0](x)
                        if g.is_contiguous():
                            dst = torch.empty_like(x)
                            kern = (
                                lib.mul_sigmoid_f32
                                if x.dtype == torch.float32
                                else lib.mul_sigmoid_f16
                            )
                            kern(x, g, dst, threads=x.numel() // 4)
                            return dst
                return _orig(x)

            module.forward = types.MethodType(_fast_ea, module)
        elif name == "DCCM" and not hasattr(module, "_lsr_orig_forward"):
            if len(module) == 3 and isinstance(module[1], torch.nn.Mish):
                module[1].inplace = True
                orig_dccm = module.forward
                module.__dict__["_lsr_orig_forward"] = orig_dccm

                def _fast_dccm(self, x, _orig=orig_dccm):
                    if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                        return _orig(x)
                    out = self[0](x)
                    if (
                        out.device.type == "mps"
                        and out.dtype == torch.float32
                        and out.is_contiguous()
                        and out.numel() % 4 == 0
                        and os.environ.get(DISABLE_METAL_KERNELS_ENV) != "1"
                    ):
                        lib = _metal_lib()
                        if lib is not None:
                            lib.mish_inplace_f32(out, threads=out.numel() // 4)
                            return self[2](out)
                    return self[2](self[1](out))

                module.forward = types.MethodType(_fast_dccm, module)
        elif (
            name == "PLKBlock"
            and not hasattr(module, "_lsr_orig_forward")
            and all(
                isinstance(getattr(module, attr, None), torch.nn.Module)
                for attr in ("layer_norm", "channel_mixer", "lk", "attn", "refine", "norm")
            )
        ):
            orig_blk = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_blk

            def _fast_plk_block(self, x, _orig=orig_blk):
                if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                    return _orig(x)
                x_skip = x
                x = self.layer_norm(x)
                x = self.channel_mixer(x)
                x = self.lk(x)
                x = self.attn(x)
                x = self.refine(x)
                x = self.norm(x)
                return x.add_(x_skip)

            module.forward = types.MethodType(_fast_plk_block, module)


# ---------------------------------------------------------------------------
# 5. DAT / DAT2: Conv+BN eval fusion, cached RPB, zero-copy im2win, mask cache
# ---------------------------------------------------------------------------
def _optimize_dat(network: torch.nn.Module) -> None:
    if not network.training:
        for module in network.modules():
            if isinstance(module, torch.nn.Sequential):
                for idx in range(len(module) - 1):
                    if isinstance(module[idx], torch.nn.Conv2d) and isinstance(
                        module[idx + 1], torch.nn.BatchNorm2d
                    ):
                        module[idx] = torch.nn.utils.fusion.fuse_conv_bn_eval(
                            module[idx], module[idx + 1]
                        )
                        module[idx + 1] = torch.nn.Identity()

    mask_cache: dict[tuple, tuple[torch.Tensor, torch.Tensor]] = {}
    network.__dict__["_lsr_mask_cache"] = mask_cache

    for module in network.modules():
        name = type(module).__name__
        if name == "Spatial_Attention" and not hasattr(module, "_lsr_orig_forward"):
            orig_sa = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_sa
            module.__dict__["_lsr_rpb_cache"] = {}

            def _fast_sa(self, qkv, H, W, mask=None, _orig=orig_sa):
                if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                    return _orig(qkv, H, W, mask)
                q, k, v = qkv[0], qkv[1], qkv[2]
                b, _, c = q.shape
                nh = self.num_heads
                hd = c // nh
                hsp, wsp = self.H_sp, self.W_sp

                def _win(t: torch.Tensor) -> torch.Tensor:
                    return (
                        t.view(b, H // hsp, hsp, W // wsp, wsp, nh, hd)
                        .permute(0, 1, 3, 5, 2, 4, 6)
                        .reshape(-1, nh, hsp * wsp, hd)
                    )

                q, k, v = _win(q), _win(k), _win(v)
                attn = (q * self.scale) @ k.transpose(-2, -1)
                n_tok = attn.shape[3]
                rpb = None
                if self.position_bias:
                    key = (q.device, q.dtype)
                    cache = self.__dict__["_lsr_rpb_cache"]
                    rpb = cache.get(key)
                    if rpb is None:
                        cache.clear()
                        pos = self.pos(self.rpe_biases)
                        rpb = (
                            pos[self.relative_position_index.view(-1)]
                            .view(hsp * wsp, hsp * wsp, -1)
                            .permute(2, 0, 1)
                            .contiguous()
                        )
                        cache[key] = rpb
                if rpb is not None and _metal_bias_mask_softmax(attn, rpb, mask):
                    pass
                else:
                    if rpb is not None:
                        attn = attn + rpb.unsqueeze(0)
                    if mask is not None:
                        nw = mask.shape[0]
                        attn = attn.view(b, nw, nh, n_tok, n_tok) + mask.unsqueeze(1).unsqueeze(0)
                        attn = attn.view(-1, nh, n_tok, n_tok)
                    attn = F.softmax(attn, dim=-1, dtype=attn.dtype)
                out = (attn @ v).transpose(1, 2).reshape(b, H // hsp, W // wsp, hsp, wsp, c)
                return out.permute(0, 1, 3, 2, 4, 5).contiguous().view(b, H, W, c)

            module.forward = types.MethodType(_fast_sa, module)
        elif name == "Adaptive_Spatial_Attention" and not hasattr(module, "_lsr_orig_forward"):
            # Replace AdaptiveAvgPool2d(1) in channel_interaction with mean
            ci = getattr(module, "channel_interaction", None)
            if (
                isinstance(ci, torch.nn.Sequential)
                and len(ci) >= 1
                and isinstance(ci[0], torch.nn.AdaptiveAvgPool2d)
            ):
                orig_ci = ci.forward

                def _fast_ci(self, x, _orig=orig_ci):
                    if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                        return _orig(x)
                    y = x.mean(dim=(-2, -1), keepdim=True)
                    for idx in range(1, len(self)):
                        y = self[idx](y)
                    return y

                ci.forward = types.MethodType(_fast_ci, ci)

            orig_calc = module.calculate_mask
            orig_asa = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_asa

            def _fast_asa(self, x, H, W, _orig=orig_asa, _orig_calc=orig_calc, _mcache=mask_cache):
                if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                    return _orig(x, H, W)
                max_sp = max(self.split_size[0], self.split_size[1])
                if H % max_sp != 0 or W % max_sp != 0:
                    return _orig(x, H, W)
                b, length, c = x.shape
                qkv = self.qkv(x).reshape(b, length, 3, c).permute(2, 0, 1, 3)
                v = qkv[2].transpose(-2, -1).contiguous().view(b, c, H, W)
                shifted = (
                    self.rg_idx % 2 == 0 and self.b_idx > 0 and (self.b_idx - 2) % 4 == 0
                ) or (self.rg_idx % 2 != 0 and self.b_idx % 4 == 0)
                if shifted:
                    qkv_hw = qkv.reshape(3, b, H, W, c)
                    qkv_0 = torch.roll(
                        qkv_hw[:, :, :, :, : c // 2],
                        shifts=(-self.shift_size[0], -self.shift_size[1]),
                        dims=(2, 3),
                    ).reshape(3, b, length, c // 2)
                    qkv_1 = torch.roll(
                        qkv_hw[:, :, :, :, c // 2 :],
                        shifts=(-self.shift_size[1], -self.shift_size[0]),
                        dims=(2, 3),
                    ).reshape(3, b, length, c // 2)
                    if self.patches_resolution != H or self.patches_resolution != W:
                        key = (
                            tuple(self.split_size),
                            tuple(self.shift_size),
                            H,
                            W,
                            x.dtype,
                            x.device,
                        )
                        masks = _mcache.get(key)
                        if masks is None:
                            if len(_mcache) >= 8:
                                _mcache.clear()
                            m0, m1 = _orig_calc(H, W, dtype=x.dtype)
                            masks = (m0.to(x.device), m1.to(x.device))
                            _mcache[key] = masks
                        m0, m1 = masks
                    else:
                        m0, m1 = self.attn_mask_0, self.attn_mask_1
                    x1 = torch.roll(
                        self.attns[0](qkv_0, H, W, mask=m0),
                        shifts=(self.shift_size[0], self.shift_size[1]),
                        dims=(1, 2),
                    ).reshape(b, length, c // 2)
                    x2 = torch.roll(
                        self.attns[1](qkv_1, H, W, mask=m1),
                        shifts=(self.shift_size[1], self.shift_size[0]),
                        dims=(1, 2),
                    ).reshape(b, length, c // 2)
                    attened_x = torch.cat([x1, x2], dim=2)
                else:
                    x1 = self.attns[0](qkv[:, :, :, : c // 2], H, W).reshape(b, length, c // 2)
                    x2 = self.attns[1](qkv[:, :, :, c // 2 :], H, W).reshape(b, length, c // 2)
                    attened_x = torch.cat([x1, x2], dim=2)
                conv_x = self.dwconv(v)
                channel_map = (
                    self.channel_interaction(conv_x).permute(0, 2, 3, 1).contiguous().view(b, 1, c)
                )
                spatial_map = self.spatial_interaction(
                    attened_x.transpose(-2, -1).contiguous().view(b, c, H, W)
                )
                attened_x = attened_x * torch.sigmoid(channel_map)
                conv_x = (
                    (torch.sigmoid(spatial_map) * conv_x)
                    .permute(0, 2, 3, 1)
                    .contiguous()
                    .view(b, length, c)
                )
                return self.proj(attened_x + conv_x)

            module.forward = types.MethodType(_fast_asa, module)


# ---------------------------------------------------------------------------
# 6. SwinIR & HAT: shared on-device mask cache, cached RPB, Metal softmax, mean
# ---------------------------------------------------------------------------
def _optimize_swinir_and_hat(network: torch.nn.Module) -> None:
    mask_cache: dict[tuple, torch.Tensor] = {}
    network.__dict__["_lsr_mask_cache"] = mask_cache

    for module in network.modules():
        name = type(module).__name__
        if name == "ChannelAttention" and not hasattr(module, "_lsr_orig_forward"):
            attn_seq = getattr(module, "attention", None)
            if (
                isinstance(attn_seq, torch.nn.Sequential)
                and len(attn_seq) >= 1
                and isinstance(attn_seq[0], torch.nn.AdaptiveAvgPool2d)
            ):
                orig_ca = module.forward
                module.__dict__["_lsr_orig_forward"] = orig_ca

                def _fast_ca(self, x, _orig=orig_ca):
                    if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                        return _orig(x)
                    y = x.mean(dim=(-2, -1), keepdim=True)
                    for idx in range(1, len(self.attention)):
                        y = self.attention[idx](y)
                    return x * y

                module.forward = types.MethodType(_fast_ca, module)

        elif name == "SwinTransformerBlock" and not hasattr(module, "_lsr_orig_calc_mask"):
            orig_calc = module.calculate_mask
            module.__dict__["_lsr_orig_calc_mask"] = orig_calc

            def _cached_swin_mask(self, x_size, _orig=orig_calc, _mcache=mask_cache):
                dev = self.norm1.weight.device
                dt = self.norm1.weight.dtype
                key = ("swin", self.window_size, self.shift_size, x_size, dev, dt)
                cached = _mcache.get(key)
                if cached is None:
                    if len(_mcache) >= 8:
                        _mcache.clear()
                    cached = _orig(x_size).to(device=dev, dtype=dt)
                    _mcache[key] = cached
                return cached

            module.calculate_mask = types.MethodType(_cached_swin_mask, module)

        elif name == "HAT" and not hasattr(module, "_lsr_orig_calc_mask"):
            orig_calc = module.calculate_mask
            module.__dict__["_lsr_orig_calc_mask"] = orig_calc

            def _cached_hat_mask(self, x_size, dtype=None, _orig=orig_calc, _mcache=mask_cache):
                dev = self.conv_first.weight.device
                key = ("hat", x_size, dtype, dev)
                cached = _mcache.get(key)
                if cached is None:
                    if len(_mcache) >= 8:
                        _mcache.clear()
                    cached = _orig(x_size, dtype=dtype).to(device=dev)
                    _mcache[key] = cached
                return cached

            module.calculate_mask = types.MethodType(_cached_hat_mask, module)

        elif name == "WindowAttention" and not hasattr(module, "_lsr_orig_forward"):
            orig_wa = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_wa
            module.__dict__["_lsr_rpb_cache"] = {}
            if hasattr(module, "relative_position_index"):
                # SwinIR WindowAttention(x, mask=None)
                def _fast_swin_wa(self, x, mask=None, _orig=orig_wa):
                    if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                        return _orig(x, mask)
                    b_, n, c = x.shape
                    nh = self.num_heads
                    tbl = self.relative_position_bias_table
                    key = (tbl.data_ptr(), tbl.device, tbl.dtype)
                    cache = self.__dict__["_lsr_rpb_cache"]
                    rpb = cache.get(key)
                    if rpb is None:
                        cache.clear()
                        ws0, ws1 = self.window_size
                        rpb = (
                            tbl[self.relative_position_index.view(-1)]
                            .view(ws0 * ws1, ws0 * ws1, -1)
                            .permute(2, 0, 1)
                            .contiguous()
                        )
                        cache[key] = rpb
                    qkv = self.qkv(x).reshape(b_, n, 3, nh, c // nh).permute(2, 0, 3, 1, 4)
                    q, k, v = qkv[0], qkv[1], qkv[2]
                    attn = (q * self.scale) @ k.transpose(-2, -1)
                    if not _metal_bias_mask_softmax(attn, rpb, mask):
                        attn = attn + rpb.unsqueeze(0)
                        if mask is not None:
                            nw = mask.shape[0]
                            attn = attn.view(b_ // nw, nw, nh, n, n) + mask.unsqueeze(1).unsqueeze(
                                0
                            )
                            attn = attn.view(-1, nh, n, n)
                        attn = self.softmax(attn)
                    return self.proj((attn @ v).transpose(1, 2).reshape(b_, n, c))

                module.forward = types.MethodType(_fast_swin_wa, module)
            else:
                # HAT WindowAttention(x, rpi, mask=None)
                def _fast_hat_wa(self, x, rpi, mask=None, _orig=orig_wa):
                    if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                        return _orig(x, rpi, mask)
                    b_, n, c = x.shape
                    nh = self.num_heads
                    tbl = self.relative_position_bias_table
                    key = (rpi.data_ptr(), tbl.data_ptr(), tbl.device, tbl.dtype)
                    cache = self.__dict__["_lsr_rpb_cache"]
                    rpb = cache.get(key)
                    if rpb is None:
                        if len(cache) >= 4:
                            cache.clear()
                        ws0, ws1 = self.window_size
                        rpb = (
                            tbl[rpi.view(-1)]
                            .view(ws0 * ws1, ws0 * ws1, -1)
                            .permute(2, 0, 1)
                            .contiguous()
                        )
                        cache[key] = rpb
                    qkv = self.qkv(x).reshape(b_, n, 3, nh, c // nh).permute(2, 0, 3, 1, 4)
                    q, k, v = qkv[0], qkv[1], qkv[2]
                    attn = (q * self.scale) @ k.transpose(-2, -1)
                    if not _metal_bias_mask_softmax(attn, rpb, mask):
                        attn = attn + rpb.unsqueeze(0)
                        if mask is not None:
                            nw = mask.shape[0]
                            attn = attn.view(b_ // nw, nw, nh, n, n) + mask.unsqueeze(1).unsqueeze(
                                0
                            )
                            attn = attn.view(-1, nh, n, n)
                        attn = self.softmax(attn)
                    return self.proj((attn @ v).transpose(1, 2).reshape(b_, n, c))

                module.forward = types.MethodType(_fast_hat_wa, module)

        elif name == "OCAB" and not hasattr(module, "_lsr_orig_forward"):
            orig_ocab = module.forward
            module.__dict__["_lsr_orig_forward"] = orig_ocab
            module.__dict__["_lsr_rpb_cache"] = {}

            def _fast_ocab(self, x, x_size, rpi, _orig=orig_ocab):
                if self.training or torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
                    return _orig(x, x_size, rpi)
                h, w = x_size
                b, _, c = x.shape
                shortcut = x
                xn = self.norm1(x).view(b, h, w, c)
                qkv = self.qkv(xn).reshape(b, h, w, 3, c)
                q = qkv[:, :, :, 0, :]
                ws = self.window_size
                q_win = (
                    q.view(b, h // ws, ws, w // ws, ws, c)
                    .permute(0, 1, 3, 2, 4, 5)
                    .reshape(-1, ws * ws, c)
                )
                kv = qkv[:, :, :, 1:, :].permute(0, 3, 4, 1, 2).reshape(b, 2 * c, h, w)
                kv_win = self.unfold(kv)
                ow = self.overlap_win_size
                nw = kv_win.shape[-1]
                kv_win = (
                    kv_win.view(b, 2, c, ow * ow, nw)
                    .permute(1, 0, 4, 3, 2)
                    .reshape(2, b * nw, ow * ow, c)
                )
                b_, nq, _ = q_win.shape
                nk = ow * ow
                nh = self.num_heads
                d = self.dim // nh
                q_h = q_win.reshape(b_, nq, nh, d).permute(0, 2, 1, 3)
                k_h = kv_win[0].reshape(b_, nk, nh, d).permute(0, 2, 1, 3)
                v_h = kv_win[1].reshape(b_, nk, nh, d).permute(0, 2, 1, 3)
                attn = (q_h * self.scale) @ k_h.transpose(-2, -1)
                tbl = self.relative_position_bias_table
                key = (rpi.data_ptr(), tbl.data_ptr(), tbl.device, tbl.dtype)
                cache = self.__dict__["_lsr_rpb_cache"]
                rpb = cache.get(key)
                if rpb is None:
                    if len(cache) >= 4:
                        cache.clear()
                    rpb = tbl[rpi.view(-1)].view(nq, nk, -1).permute(2, 0, 1).contiguous()
                    cache[key] = rpb
                if not _metal_bias_mask_softmax(attn, rpb, None):
                    attn = self.softmax(attn + rpb.unsqueeze(0))
                attn_win = (
                    (attn @ v_h).transpose(1, 2).reshape(b, h // ws, w // ws, ws, ws, self.dim)
                )
                out = attn_win.permute(0, 1, 3, 2, 4, 5).contiguous().view(b, h * w, self.dim)
                out = self.proj(out) + shortcut
                return out + self.mlp(self.norm2(out))

            module.forward = types.MethodType(_fast_ocab, module)


def _arch_disabled(arch: str) -> bool:
    raw = os.environ.get(DISABLE_ARCHS_ENV, "")
    if not raw:
        return False
    disabled = {item.strip().lower() for item in raw.split(",") if item.strip()}
    return arch in disabled


def optimize_model(model, architecture: str) -> None:
    """Apply inference-only graph/kernel optimizations to a loaded PyTorch SR model."""
    if _disabled():
        return
    network = getattr(model, "model", model)
    if not isinstance(network, torch.nn.Module):
        return
    arch = architecture.lower()
    if _arch_disabled(arch):
        return
    if arch in {"esrgan", "realesrgan"}:
        if _arch_disabled("esrgan") or _arch_disabled("realesrgan") or _arch_disabled("rrdb"):
            return
        _optimize_rrdb(network)
    elif arch in {"compact", "realesrgan compact", "srvggnetcompact"}:
        if _arch_disabled("compact") or _arch_disabled("realesrgan compact"):
            return
        _optimize_compact(network)
    elif arch == "span":
        _optimize_span(network)
    elif arch in {"plksr", "realplksr"}:
        if _arch_disabled("plksr") or _arch_disabled("realplksr"):
            return
        _optimize_plksr(network)
    elif arch == "dat":
        _optimize_dat(network)
    elif arch in {"swinir", "hat"}:
        _optimize_swinir_and_hat(network)
