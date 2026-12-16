"""Native Apple Silicon MLX implementation of Practical-RIFE 4.26 (IFNet).

Includes three custom Metal kernels via ``mx.fast.metal_kernel``:
1. ``rife_bilinear_warp``: exact ``F.grid_sample(mode="bilinear", padding_mode="border",
   align_corners=True)`` in FP32 pixel coordinates with zero base-grid allocation;
2. ``rife_bilinear_resize``: exact ``F.interpolate(mode="bilinear", align_corners=False)``
   for both downsampling and upsampling in NHWC layout;
3. ``rife_fused_warp_blend``: fuses backward-warping both frames and blending with
   ``sigmoid(mask)`` into a single GPU pass (saves two full-resolution DRAM round-trips).

Each custom kernel has a pure-MLX reference fallback selectable via
``LOCALSR_RIFE_METAL_KERNELS=0``; the MLX backend itself can be disabled with
``LOCALSR_RIFE_MLX=0``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import mlx.core as mx
import mlx.nn as nn
import torch

MLX_CACHE_LIMIT = 512 * 2**20


def mlx_rife_enabled() -> bool:
    return os.environ.get("LOCALSR_RIFE_MLX", "1") != "0"


def metal_rife_kernels_enabled() -> bool:
    return os.environ.get("LOCALSR_RIFE_METAL_KERNELS", "1") != "0"


# ---------------------------------------------------------------------------
# Custom Metal kernels (with pure-MLX reference fallbacks)
# ---------------------------------------------------------------------------
_WARP_SOURCE = r"""
uint elem = thread_position_in_grid.x;
int B = img_shape[0];
int H = img_shape[1];
int W = img_shape[2];
int C = img_shape[3];
int total = B * H * W;
if ((int)elem >= total) return;

int x = (int)(elem % W);
int tmp = (int)(elem / W);
int y = tmp % H;
int b = tmp / H;

int flow_off = ((b * H + y) * W + x) * 2;
float fx = (float)x + (float)flow[flow_off];
float fy = (float)y + (float)flow[flow_off + 1];

// padding_mode="border", align_corners=True
fx = clamp(fx, 0.0f, (float)(W - 1));
fy = clamp(fy, 0.0f, (float)(H - 1));

int x0 = (int)floor(fx);
int y0 = (int)floor(fy);
int x1 = min(x0 + 1, W - 1);
int y1 = min(y0 + 1, H - 1);
float wx = fx - (float)x0;
float wy = fy - (float)y0;

float w00 = (1.0f - wx) * (1.0f - wy);
float w01 = wx * (1.0f - wy);
float w10 = (1.0f - wx) * wy;
float w11 = wx * wy;

size_t base_b = (size_t)b * (size_t)H * (size_t)W * (size_t)C;
size_t o00 = base_b + ((size_t)y0 * W + x0) * C;
size_t o01 = base_b + ((size_t)y0 * W + x1) * C;
size_t o10 = base_b + ((size_t)y1 * W + x0) * C;
size_t o11 = base_b + ((size_t)y1 * W + x1) * C;
size_t out_off = (size_t)elem * (size_t)C;

for (int c = 0; c < C; ++c) {
    float v = w00 * (float)img[o00 + c]
            + w01 * (float)img[o01 + c]
            + w10 * (float)img[o10 + c]
            + w11 * (float)img[o11 + c];
    out[out_off + c] = (T)v;
}
"""

_RESIZE_SOURCE = r"""
uint elem = thread_position_in_grid.x;
int B = img_shape[0];
int in_H = img_shape[1];
int in_W = img_shape[2];
int C = img_shape[3];
int out_H = dims[0];
int out_W = dims[1];
int total = B * out_H * out_W;
if ((int)elem >= total) return;

int ox = (int)(elem % out_W);
int tmp = (int)(elem / out_W);
int oy = tmp % out_H;
int b = tmp / out_H;

// Exact PyTorch align_corners=False bilinear coordinate mapping
float fx = ((float)ox + 0.5f) * ((float)in_W / (float)out_W) - 0.5f;
float fy = ((float)oy + 0.5f) * ((float)in_H / (float)out_H) - 0.5f;
fx = clamp(fx, 0.0f, (float)(in_W - 1));
fy = clamp(fy, 0.0f, (float)(in_H - 1));

int x0 = (int)floor(fx);
int y0 = (int)floor(fy);
int x1 = min(x0 + 1, in_W - 1);
int y1 = min(y0 + 1, in_H - 1);
float wx = fx - (float)x0;
float wy = fy - (float)y0;

float w00 = (1.0f - wx) * (1.0f - wy);
float w01 = wx * (1.0f - wy);
float w10 = (1.0f - wx) * wy;
float w11 = wx * wy;

size_t base_b = (size_t)b * (size_t)in_H * (size_t)in_W * (size_t)C;
size_t o00 = base_b + ((size_t)y0 * in_W + x0) * C;
size_t o01 = base_b + ((size_t)y0 * in_W + x1) * C;
size_t o10 = base_b + ((size_t)y1 * in_W + x0) * C;
size_t o11 = base_b + ((size_t)y1 * in_W + x1) * C;
size_t out_off = (size_t)elem * (size_t)C;

for (int c = 0; c < C; ++c) {
    float v = w00 * (float)img[o00 + c]
            + w01 * (float)img[o01 + c]
            + w10 * (float)img[o10 + c]
            + w11 * (float)img[o11 + c];
    out[out_off + c] = (T)v;
}
"""

_FUSED_BLEND_SOURCE = r"""
uint elem = thread_position_in_grid.x;
int B = img0_shape[0];
int H = img0_shape[1];
int W = img0_shape[2];
int total = B * H * W;
if ((int)elem >= total) return;

int x = (int)(elem % W);
int tmp = (int)(elem / W);
int y = tmp % H;
int b = tmp / H;

size_t pix = (size_t)elem;
size_t f_off = pix * 4;
float m = 1.0f / (1.0f + exp(-(float)mask[pix]));
float inv_m = 1.0f - m;

// Warp img0 along flow[0:2]
float fx0 = clamp((float)x + (float)flow[f_off + 0], 0.0f, (float)(W - 1));
float fy0 = clamp((float)y + (float)flow[f_off + 1], 0.0f, (float)(H - 1));
int x00 = (int)floor(fx0), y00 = (int)floor(fy0);
int x01 = min(x00 + 1, W - 1), y01 = min(y00 + 1, H - 1);
float wx0 = fx0 - (float)x00, wy0 = fy0 - (float)y00;

// Warp img1 along flow[2:4]
float fx1 = clamp((float)x + (float)flow[f_off + 2], 0.0f, (float)(W - 1));
float fy1 = clamp((float)y + (float)flow[f_off + 3], 0.0f, (float)(H - 1));
int x10 = (int)floor(fx1), y10 = (int)floor(fy1);
int x11 = min(x10 + 1, W - 1), y11 = min(y10 + 1, H - 1);
float wx1 = fx1 - (float)x10, wy1 = fy1 - (float)y10;

size_t base_b = (size_t)b * (size_t)H * (size_t)W * 3;
size_t a00 = base_b + ((size_t)y00 * W + x00) * 3;
size_t a01 = base_b + ((size_t)y00 * W + x01) * 3;
size_t a10 = base_b + ((size_t)y01 * W + x00) * 3;
size_t a11 = base_b + ((size_t)y01 * W + x01) * 3;

size_t b00 = base_b + ((size_t)y10 * W + x10) * 3;
size_t b01 = base_b + ((size_t)y10 * W + x11) * 3;
size_t b10 = base_b + ((size_t)y11 * W + x10) * 3;
size_t b11 = base_b + ((size_t)y11 * W + x11) * 3;

float wa00 = (1.0f - wx0) * (1.0f - wy0), wa01 = wx0 * (1.0f - wy0);
float wa10 = (1.0f - wx0) * wy0, wa11 = wx0 * wy0;
float wb00 = (1.0f - wx1) * (1.0f - wy1), wb01 = wx1 * (1.0f - wy1);
float wb10 = (1.0f - wx1) * wy1, wb11 = wx1 * wy1;

size_t out_off = pix * 3;
for (int c = 0; c < 3; ++c) {
    float v0 = wa00 * (float)img0[a00 + c] + wa01 * (float)img0[a01 + c]
             + wa10 * (float)img0[a10 + c] + wa11 * (float)img0[a11 + c];
    float v1 = wb00 * (float)img1[b00 + c] + wb01 * (float)img1[b01 + c]
             + wb10 * (float)img1[b10 + c] + wb11 * (float)img1[b11 + c];
    out[out_off + c] = (T)(v0 * m + v1 * inv_m);
}
"""

_WARP_KERNEL = None
_RESIZE_KERNEL = None
_BLEND_KERNEL = None


def _get_warp_kernel():
    global _WARP_KERNEL
    if _WARP_KERNEL is None:
        _WARP_KERNEL = mx.fast.metal_kernel(
            name="rife_bilinear_warp",
            input_names=["img", "flow"],
            output_names=["out"],
            source=_WARP_SOURCE,
            ensure_row_contiguous=True,
        )
    return _WARP_KERNEL


def _get_resize_kernel():
    global _RESIZE_KERNEL
    if _RESIZE_KERNEL is None:
        _RESIZE_KERNEL = mx.fast.metal_kernel(
            name="rife_bilinear_resize",
            input_names=["img", "dims"],
            output_names=["out"],
            source=_RESIZE_SOURCE,
            ensure_row_contiguous=True,
        )
    return _RESIZE_KERNEL


def _get_blend_kernel():
    global _BLEND_KERNEL
    if _BLEND_KERNEL is None:
        _BLEND_KERNEL = mx.fast.metal_kernel(
            name="rife_fused_warp_blend",
            input_names=["img0", "img1", "flow", "mask"],
            output_names=["out"],
            source=_FUSED_BLEND_SOURCE,
            ensure_row_contiguous=True,
        )
    return _BLEND_KERNEL


def _bilinear_gather_ref(img: mx.array, fx: mx.array, fy: mx.array) -> mx.array:
    """Pure-MLX bilinear sampling reference (NHWC img, BHW float32 fx/fy)."""
    b, h, w, c = img.shape
    fx = mx.clip(fx, 0.0, float(w - 1))
    fy = mx.clip(fy, 0.0, float(h - 1))
    x0 = mx.floor(fx).astype(mx.int32)
    y0 = mx.floor(fy).astype(mx.int32)
    x1 = mx.minimum(x0 + 1, w - 1)
    y1 = mx.minimum(y0 + 1, h - 1)
    wx = (fx - x0.astype(mx.float32))[..., None]
    wy = (fy - y0.astype(mx.float32))[..., None]

    flat = img.reshape(b, h * w, c).astype(mx.float32)
    i00 = (y0 * w + x0).reshape(b, -1)
    i01 = (y0 * w + x1).reshape(b, -1)
    i10 = (y1 * w + x0).reshape(b, -1)
    i11 = (y1 * w + x1).reshape(b, -1)
    batch_idx = mx.arange(b, dtype=mx.int32)[:, None]
    v00 = flat[batch_idx, i00]
    v01 = flat[batch_idx, i01]
    v10 = flat[batch_idx, i10]
    v11 = flat[batch_idx, i11]
    out = (
        v00 * ((1.0 - wx).reshape(b, -1, 1) * (1.0 - wy).reshape(b, -1, 1))
        + v01 * (wx.reshape(b, -1, 1) * (1.0 - wy).reshape(b, -1, 1))
        + v10 * ((1.0 - wx).reshape(b, -1, 1) * wy.reshape(b, -1, 1))
        + v11 * (wx.reshape(b, -1, 1) * wy.reshape(b, -1, 1))
    )
    return out.reshape(b, fx.shape[1], fx.shape[2], c).astype(img.dtype)


def bilinear_warp(img: mx.array, flow: mx.array) -> mx.array:
    """Warp NHWC ``img`` (B, H, W, C) along ``flow`` (B, H, W, 2) with FP32 coordinates."""
    b, h, w, c = img.shape
    flow_f32 = flow.astype(mx.float32)
    if metal_rife_kernels_enabled() and mx.is_available(mx.gpu):
        n_pix = b * h * w
        tg = 256
        grid_x = ((n_pix + tg - 1) // tg) * tg
        return _get_warp_kernel()(
            inputs=[img, flow_f32],
            template=[("T", img.dtype)],
            grid=(grid_x, 1, 1),
            threadgroup=(tg, 1, 1),
            output_shapes=[(b, h, w, c)],
            output_dtypes=[img.dtype],
        )[0]
    gx = mx.arange(w, dtype=mx.float32)[None, None, :] + flow_f32[..., 0]
    gy = mx.arange(h, dtype=mx.float32)[None, :, None] + flow_f32[..., 1]
    return _bilinear_gather_ref(img, gx, gy)


def bilinear_resize(img: mx.array, scale_factor: float) -> mx.array:
    """Bilinear resize NHWC ``img`` matching PyTorch ``F.interpolate(align_corners=False)``."""
    b, in_h, in_w, c = img.shape
    out_h = max(1, int(in_h * scale_factor))
    out_w = max(1, int(in_w * scale_factor))
    if out_h == in_h and out_w == in_w:
        return img
    if metal_rife_kernels_enabled() and mx.is_available(mx.gpu):
        n_pix = b * out_h * out_w
        tg = 256
        grid_x = ((n_pix + tg - 1) // tg) * tg
        dims = mx.array([out_h, out_w], dtype=mx.int32)
        return _get_resize_kernel()(
            inputs=[img, dims],
            template=[("T", img.dtype)],
            grid=(grid_x, 1, 1),
            threadgroup=(tg, 1, 1),
            output_shapes=[(b, out_h, out_w, c)],
            output_dtypes=[img.dtype],
        )[0]
    ox = (mx.arange(out_w, dtype=mx.float32) + 0.5) * (in_w / float(out_w)) - 0.5
    oy = (mx.arange(out_h, dtype=mx.float32) + 0.5) * (in_h / float(out_h)) - 0.5
    gx = mx.broadcast_to(ox[None, None, :], (b, out_h, out_w))
    gy = mx.broadcast_to(oy[None, :, None], (b, out_h, out_w))
    return _bilinear_gather_ref(img, gx, gy)


def fused_warp_blend(
    img0: mx.array, img1: mx.array, flow: mx.array, mask_logits: mx.array
) -> mx.array:
    """Warp ``img0`` and ``img1`` and blend with ``sigmoid(mask_logits)`` in one GPU pass."""
    b, h, w, _ = img0.shape
    flow_f32 = flow.astype(mx.float32)
    mask_f32 = mask_logits.astype(mx.float32)
    if metal_rife_kernels_enabled() and mx.is_available(mx.gpu):
        n_pix = b * h * w
        tg = 256
        grid_x = ((n_pix + tg - 1) // tg) * tg
        return _get_blend_kernel()(
            inputs=[img0, img1, flow_f32, mask_f32],
            template=[("T", img0.dtype)],
            grid=(grid_x, 1, 1),
            threadgroup=(tg, 1, 1),
            output_shapes=[(b, h, w, 3)],
            output_dtypes=[img0.dtype],
        )[0]
    m = mx.sigmoid(mask_f32).astype(img0.dtype)
    w0 = bilinear_warp(img0, flow_f32[..., :2])
    w1 = bilinear_warp(img1, flow_f32[..., 2:4])
    return w0 * m + w1 * (1.0 - m)


# ---------------------------------------------------------------------------
# MLX IFNet (Practical-RIFE 4.26)
# ---------------------------------------------------------------------------
def _leaky_relu(x: mx.array) -> mx.array:
    return nn.leaky_relu(x, negative_slope=0.2)


def _pixel_shuffle_2x(x: mx.array) -> mx.array:
    """NHWC PixelShuffle(2): PyTorch NCHW (C*4, H, W) -> (C, 2H, 2W) has channel order (C, 2, 2)."""
    b, h, w, c4 = x.shape
    c = c4 // 4
    return x.reshape(b, h, w, c, 2, 2).transpose(0, 1, 4, 2, 5, 3).reshape(b, h * 2, w * 2, c)


def _conv2d_w(t: torch.Tensor, dtype: mx.Dtype) -> mx.array:
    # PyTorch Conv2d (O, I, kH, kW) -> MLX (O, kH, kW, I)
    return mx.array(t.detach().cpu().float().permute(0, 2, 3, 1).contiguous().numpy()).astype(dtype)


def _conv_transpose2d_w(t: torch.Tensor, dtype: mx.Dtype) -> mx.array:
    # PyTorch ConvTranspose2d (I, O, kH, kW) -> MLX conv_transpose2d (O, kH, kW, I)
    return mx.array(t.detach().cpu().float().permute(1, 2, 3, 0).contiguous().numpy()).astype(dtype)


class MLXIFNet:
    """Native MLX port of Practical-RIFE 4.26 ``IFNet`` supporting batched timesteps."""

    def __init__(self, weights: dict[str, mx.array], dtype: mx.Dtype = mx.float32) -> None:
        self.w = weights
        self.dtype = dtype

    def _conv(self, x: mx.array, name: str, *, stride: int = 1, padding: int = 1) -> mx.array:
        return (
            mx.conv2d(x, self.w[f"{name}.weight"], stride=stride, padding=padding)
            + self.w[f"{name}.bias"]
        )

    def _conv_t(self, x: mx.array, name: str, *, stride: int = 2, padding: int = 1) -> mx.array:
        return (
            mx.conv_transpose2d(x, self.w[f"{name}.weight"], stride=stride, padding=padding)
            + self.w[f"{name}.bias"]
        )

    def encode(self, x: mx.array) -> mx.array:
        x = _leaky_relu(self._conv(x, "encode.cnn0", stride=2, padding=1))
        x = _leaky_relu(self._conv(x, "encode.cnn1", stride=1, padding=1))
        x = _leaky_relu(self._conv(x, "encode.cnn2", stride=1, padding=1))
        return self._conv_t(x, "encode.cnn3", stride=2, padding=1)

    def _ifblock_low(
        self, idx: int, inputs: list[mx.array], flow: mx.array | None, scale: float
    ) -> mx.array:
        p = f"block{idx}"
        if flow is not None:
            inputs = [*inputs, bilinear_resize(flow, 1.0 / scale) * (1.0 / scale)]
        x = mx.concatenate(inputs, axis=-1)
        x = _leaky_relu(self._conv(x, f"{p}.conv0.0.0", stride=2, padding=1))
        x = _leaky_relu(self._conv(x, f"{p}.conv0.1.0", stride=2, padding=1))
        for r in range(8):
            c_out = self._conv(x, f"{p}.convblock.{r}.conv", stride=1, padding=1)
            x = _leaky_relu(c_out * self.w[f"{p}.convblock.{r}.beta"] + x)
        x = self._conv_t(x, f"{p}.lastconv.0", stride=2, padding=1)
        return _pixel_shuffle_2x(x)

    def forward(
        self,
        img0: mx.array,
        img1: mx.array,
        timesteps: Sequence[float],
        scale_list: Sequence[float],
        f0: mx.array | None = None,
        f1: mx.array | None = None,
    ) -> mx.array:
        """Synthesize ``len(timesteps)`` frames in one batched forward pass (NHWC)."""
        b = len(timesteps)
        if f0 is None:
            f0 = self.encode(img0)
        if f1 is None:
            f1 = self.encode(img1)
        if b > 1:
            img0_b = mx.broadcast_to(img0, (b, *img0.shape[1:]))
            img1_b = mx.broadcast_to(img1, (b, *img1.shape[1:]))
            f0_b = mx.broadcast_to(f0, (b, *f0.shape[1:]))
            f1_b = mx.broadcast_to(f1, (b, *f1.shape[1:]))
        else:
            img0_b, img1_b, f0_b, f1_b = img0, img1, f0, f1

        _, h, w, _ = img0_b.shape
        t_vals = mx.array(list(timesteps), dtype=self.dtype).reshape(b, 1, 1, 1)

        flow = None
        mask = None
        tmp = None
        low_img0 = low_img1 = None
        prev_scale = 1.0
        for i in range(5):
            scale = float(scale_list[i])
            th = max(1, int(h / scale))
            tw = max(1, int(w / scale))
            ts_plane = mx.broadcast_to(t_vals, (b, th, tw, 1))
            if flow is None:
                # For block0, img0/img1/f0/f1 are identical across timesteps; resize once at B=1 then broadcast!
                s_inv = 1.0 / scale
                i0_s = mx.broadcast_to(bilinear_resize(img0, s_inv), (b, th, tw, 3))
                i1_s = mx.broadcast_to(bilinear_resize(img1, s_inv), (b, th, tw, 3))
                f0_s = mx.broadcast_to(bilinear_resize(f0, s_inv), (b, th, tw, 4))
                f1_s = mx.broadcast_to(bilinear_resize(f1, s_inv), (b, th, tw, 4))
                tmp = self._ifblock_low(i, [i0_s, i1_s, f0_s, f1_s, ts_plane], None, scale)
                flow = bilinear_resize(tmp[..., :4], scale) * scale
            else:
                # Match exact upstream semantics: upsample by prev_scale, then downsample by 1/scale
                feat = bilinear_resize(bilinear_resize(tmp[..., 5:], prev_scale), 1.0 / scale)
                wf0 = bilinear_resize(bilinear_warp(f0_b, flow[..., :2]), 1.0 / scale)
                wf1 = bilinear_resize(bilinear_warp(f1_b, flow[..., 2:4]), 1.0 / scale)
                inputs = [
                    low_img0,
                    low_img1,
                    wf0,
                    wf1,
                    ts_plane,
                    bilinear_resize(mask, 1.0 / scale),
                    feat,
                ]
                tmp = self._ifblock_low(i, inputs, flow, scale)
                flow = flow + bilinear_resize(tmp[..., :4], scale) * scale
            mask = bilinear_resize(tmp[..., 4:5], scale)
            prev_scale = scale
            if i + 1 < 5:
                nxt = 1.0 / float(scale_list[i + 1])
                low_img0 = bilinear_resize(bilinear_warp(img0_b, flow[..., :2]), nxt)
                low_img1 = bilinear_resize(bilinear_warp(img1_b, flow[..., 2:4]), nxt)
        return fused_warp_blend(img0_b, img1_b, flow, mask)

    @classmethod
    def from_torch(cls, model: torch.nn.Module, dtype: mx.Dtype = mx.float32) -> MLXIFNet:
        weights: dict[str, mx.array] = {}
        for name, param in model.state_dict().items():
            if name.endswith(".weight") and param.ndim == 4:
                if "cnn3" in name or "lastconv.0" in name:
                    weights[name] = _conv_transpose2d_w(param, dtype)
                else:
                    weights[name] = _conv2d_w(param, dtype)
            elif name.endswith(".beta"):
                weights[name] = mx.array(
                    param.detach().cpu().float().reshape(1, 1, 1, -1).numpy()
                ).astype(dtype)
            else:
                weights[name] = mx.array(param.detach().cpu().float().numpy()).astype(dtype)
        mx.eval(*weights.values())
        return cls(weights, dtype=dtype)
