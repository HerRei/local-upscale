"""Native Apple Silicon MLX implementation of Kandinsky VSR 2.0 K-VAE (Encoder & Decoder)
and Latent Upscaler.

Uses native MLX 3D convolutions (``mx.conv3d`` in NDHWC layout), ``mx.fast.rms_norm``,
and exact pre-upsample FiLM commutation in ``SpatialNorm3D`` / ``ModulatedNorm``
(applying 1x1x1 ``conv_y`` and ``conv_b`` at latent resolution before nearest-neighbor
upsampling, which is mathematically identical and cuts FiLM convolution FLOPs by up to 1024x).

Disable via ``LOCALSR_KVSR_MLX_VAE=0`` (falls back to PyTorch MPS ``conv3d_by_taps``).
"""

from __future__ import annotations

import math
import os
from typing import Any

import mlx.core as mx
import mlx.nn as nn
import numpy as np
import torch


def mlx_kvae_enabled() -> bool:
    return os.environ.get("LOCALSR_KVSR_MLX_VAE", "1") != "0"


def _conv3d_w(t: torch.Tensor, dtype: mx.Dtype) -> mx.array:
    # PyTorch Conv3d weight: (O, I, kT, kH, kW) -> MLX conv3d weight: (O, kT, kH, kW, I)
    arr = t.detach().cpu().float().permute(0, 2, 3, 4, 1).contiguous().numpy()
    return mx.array(arr).astype(dtype)


def _to_mx(t: torch.Tensor, dtype: mx.Dtype) -> mx.array:
    return mx.array(t.detach().cpu().float().numpy()).astype(dtype)


def _rms_norm_ndhwc(x: mx.array, gamma: mx.array) -> mx.array:
    # Kandinsky6VAERMSNorm: F.normalize(x.float(), dim=1).to(dtype) * sqrt(C) * gamma
    return mx.fast.rms_norm(x.astype(mx.float32), gamma.astype(mx.float32), 1e-12).astype(x.dtype)


def _nearest_3d_ndhwc(x: mx.array, out_t: int, out_h: int, out_w: int) -> mx.array:
    """Exact nearest-neighbor 3D resize matching PyTorch ``F.interpolate(..., mode='nearest')``."""
    _, in_t, in_h, in_w, _ = x.shape
    if (in_t, in_h, in_w) == (out_t, out_h, out_w):
        return x
    if in_t != out_t:
        t_idx = mx.array([(i * in_t) // out_t for i in range(out_t)], dtype=mx.int32)
        x = mx.take(x, t_idx, axis=1)
    if in_h != out_h:
        if out_h % in_h == 0:
            rep = out_h // in_h
            b, t, h, w, c = x.shape
            x = mx.broadcast_to(x[:, :, :, None, :, :], (b, t, h, rep, w, c)).reshape(
                b, t, out_h, w, c
            )
        else:
            h_idx = mx.array([(i * in_h) // out_h for i in range(out_h)], dtype=mx.int32)
            x = mx.take(x, h_idx, axis=2)
    if in_w != out_w:
        if out_w % in_w == 0:
            rep = out_w // in_w
            b, t, h, w, c = x.shape
            x = mx.broadcast_to(x[:, :, :, :, None, :], (b, t, h, w, rep, c)).reshape(
                b, t, h, out_w, c
            )
        else:
            w_idx = mx.array([(i * in_w) // out_w for i in range(out_w)], dtype=mx.int32)
            x = mx.take(x, w_idx, axis=3)
    return x


class _MLXKVAEBase:
    def __init__(self, weights: dict[str, mx.array], dtype: mx.Dtype) -> None:
        self.w = weights
        self.dtype = dtype

    def _conv3d(
        self,
        x: mx.array,
        prefix: str,
        *,
        stride: tuple[int, int, int] = (1, 1, 1),
        padding: tuple[int, int, int] = (0, 0, 0),
    ) -> mx.array:
        w = self.w[f"{prefix}.weight"]
        b = self.w.get(f"{prefix}.bias")
        # Fast pointwise 1x1x1 path: matmul directly (avoids conv3d overhead)
        if (
            w.shape[1] == 1
            and w.shape[2] == 1
            and w.shape[3] == 1
            and stride == (1, 1, 1)
            and padding == (0, 0, 0)
        ):
            w2d = w.reshape(w.shape[0], w.shape[4])
            y = x @ w2d.T
            return y + b if b is not None else y
        kt = int(w.shape[1])
        st, sh, sw = stride
        pt, ph, pw = padding
        c_out, c_in = int(w.shape[0]), int(w.shape[4])
        # Interleaved A/B on M1 Pro (A26) showed per-tap mx.conv2d beats mx.conv3d by
        # +5.35% (95% CI [+3.07%, +7.62%], bit-identical 0.0 diff) at lower peak memory
        # (5.35 GB). Default to per-tap conv2d; set LOCALSR_KVSR_MLX_CONV2D_TAPS=0 for mx.conv3d.
        use_taps = os.environ.get("LOCALSR_KVSR_MLX_CONV2D_TAPS", "1") != "0"
        outside_fast_3d = kt > 1 and (c_in % 16 != 0 or c_out % 16 != 0)
        if pt == 0 and (use_taps or outside_fast_3d):
            batch, frames, height, width, _ = x.shape
            out_frames = (frames - kt) // st + 1
            total = None
            for tap in range(kt):
                sl = x[:, tap : tap + (out_frames - 1) * st + 1 : st, :, :, :]
                x2d = sl.reshape(batch * out_frames, height, width, c_in)
                part = mx.conv2d(x2d, w[:, tap, :, :, :], stride=(sh, sw), padding=(ph, pw))
                total = part if total is None else (total + part)
            assert total is not None
            y = total.reshape(batch, out_frames, total.shape[1], total.shape[2], total.shape[3])
            return y + b if b is not None else y
        y = mx.conv3d(x, w, stride=stride, padding=padding)
        return y + b if b is not None else y

    def _causal_conv3d(
        self,
        x: mx.array,
        prefix: str,
        cache: dict[str, Any],
        *,
        time_stride: int = 1,
    ) -> mx.array:
        w = self.w[f"{prefix}.conv.weight"]
        kt, kh, kw = int(w.shape[1]), int(w.shape[2]), int(w.shape[3])
        h_pad = kh // 2
        w_pad = kw // 2
        t_pad = kt - 1
        num_frames = int(x.shape[1])

        if cache["padding"] is None:
            first = x[:, :1, :, :, :]
            padding = mx.broadcast_to(
                first, (x.shape[0], t_pad, x.shape[2], x.shape[3], x.shape[4])
            )
        else:
            padding = cache["padding"]

        # Concatenate carried temporal padding + current segment once and pass spatial
        # padding directly to conv3d/conv2d (mathematically identical to pre-padding H/W,
        # without copying the full 5D activation tensor).
        offset_out = math.ceil(int(padding.shape[1]) / time_stride)
        offset_in = offset_out * time_stride - int(padding.shape[1])
        if t_pad > 0:
            full = mx.concatenate([padding, x], axis=1)
        else:
            full = x
        out = self._conv3d(
            full, f"{prefix}.conv", stride=(time_stride, 1, 1), padding=(0, h_pad, w_pad)
        )

        # Exact same cache["padding"] update as Kandinsky6SRCausalConv3d
        pad_offset = (
            offset_in
            + time_stride * math.trunc((num_frames - offset_in - kt) / time_stride)
            + time_stride
        )
        if pad_offset < 0:
            cache["padding"] = mx.concatenate([padding[:, pad_offset:, :, :, :], x], axis=1)
        else:
            cache["padding"] = x[:, pad_offset:, :, :, :]
        return out

    def _spatial_norm(
        self, x: mx.array, zq: mx.array, prefix: str, cache: dict[str, Any]
    ) -> mx.array:
        """Exact pre-upsample FiLM commutation: conv_y(zq) and conv_b(zq) at latent grid first!"""
        y_lat = self._conv3d(zq, f"{prefix}.conv_y")
        b_lat = self._conv3d(zq, f"{prefix}.conv_b")
        _, t_out, h_out, w_out, c_out = x.shape
        gamma = self.w[f"{prefix}.norm_layer.gamma"]
        first_seg = cache["is_first_segment"]
        cache["is_first_segment"] = False

        # For large spatial tensors (lvl 1/0), normalize one frame at a time so float32
        # RMSNorm intermediates and upsampled FiLM maps stay 4-5x smaller in Metal memory.
        if t_out > 1 and t_out * h_out * w_out * c_out >= 4_000_000:
            z_t = int(y_lat.shape[1])
            parts = []
            reuse_film = os.environ.get("LOCALSR_KVSR_MLX_REUSE_FILM") == "1"
            previous_z_idx = -1
            for frame in range(t_out):
                if first_seg:
                    z_idx = (
                        0
                        if (frame == 0 or z_t == 1)
                        else 1 + ((frame - 1) * (z_t - 1)) // (t_out - 1)
                    )
                else:
                    z_idx = (frame * z_t) // t_out
                if not reuse_film or z_idx != previous_z_idx:
                    y_f = _nearest_3d_ndhwc(y_lat[:, z_idx : z_idx + 1], 1, h_out, w_out)
                    b_f = _nearest_3d_ndhwc(b_lat[:, z_idx : z_idx + 1], 1, h_out, w_out)
                    previous_z_idx = z_idx
                normed_f = _rms_norm_ndhwc(x[:, frame : frame + 1], gamma)
                out_f = normed_f * y_f + b_f
                mx.eval(out_f)
                parts.append(out_f)
            return mx.concatenate(parts, axis=1)

        if first_seg:
            y0 = _nearest_3d_ndhwc(y_lat[:, :1], 1, h_out, w_out)
            b0 = _nearest_3d_ndhwc(b_lat[:, :1], 1, h_out, w_out)
            if y_lat.shape[1] > 1:
                yr = _nearest_3d_ndhwc(y_lat[:, 1:], t_out - 1, h_out, w_out)
                br = _nearest_3d_ndhwc(b_lat[:, 1:], t_out - 1, h_out, w_out)
                y_up = mx.concatenate([y0, yr], axis=1)
                b_up = mx.concatenate([b0, br], axis=1)
            else:
                y_up, b_up = y0, b0
        else:
            y_up = _nearest_3d_ndhwc(y_lat, t_out, h_out, w_out)
            b_up = _nearest_3d_ndhwc(b_lat, t_out, h_out, w_out)
        normed = _rms_norm_ndhwc(x, gamma)
        return normed * y_up + b_up

    def _resblock(
        self,
        x: mx.array,
        prefix: str,
        cache: dict[str, Any],
        zq: mx.array | None = None,
    ) -> mx.array:
        residual = x
        if zq is None:
            h = _rms_norm_ndhwc(x, self.w[f"{prefix}.norm1.gamma"])
        else:
            h = self._spatial_norm(x, zq, f"{prefix}.norm1", cache["norm1"])
        h = self._causal_conv3d(nn.silu(h), f"{prefix}.conv1", cache["conv1"])
        if zq is not None:
            mx.eval(h)
        if zq is None:
            h = _rms_norm_ndhwc(h, self.w[f"{prefix}.norm2.gamma"])
        else:
            h = self._spatial_norm(h, zq, f"{prefix}.norm2", cache["norm2"])
        h = self._causal_conv3d(nn.silu(h), f"{prefix}.conv2", cache["conv2"])
        if f"{prefix}.nin_shortcut.weight" in self.w:
            residual = self._conv3d(residual, f"{prefix}.nin_shortcut")
        return residual + h


class MLXKVAEEncoder(_MLXKVAEBase):
    """Native MLX port of ``Kandinsky6SREncoder3D``."""

    def __init__(
        self,
        weights: dict[str, mx.array],
        *,
        num_levels: int,
        layers_per_block: int,
        compress_levels: tuple[bool, ...],
        scaling_factor: float,
        dtype: mx.Dtype = mx.bfloat16,
    ) -> None:
        super().__init__(weights, dtype)
        self.num_levels = num_levels
        self.layers_per_block = layers_per_block
        self.compress_levels = compress_levels
        self.scaling_factor = scaling_factor

    def make_cache(self) -> dict[str, Any]:
        return {
            "conv_in": {"padding": None},
            "down": [
                {
                    "block": [
                        {"conv1": {"padding": None}, "conv2": {"padding": None}}
                        for _ in range(self.layers_per_block)
                    ],
                    "downsample": (
                        {"temporal_conv": [{"padding": None}, {"padding": None}]}
                        if (lvl < self.num_levels - 1 and self.compress_levels[lvl])
                        else {}
                    ),
                }
                for lvl in range(self.num_levels)
            ],
            "mid_1": {"conv1": {"padding": None}, "conv2": {"padding": None}},
            "mid_2": {"conv1": {"padding": None}, "conv2": {"padding": None}},
            "conv_out": {"padding": None},
        }

    def _downsample(
        self, x: mx.array, prefix: str, cache: dict[str, Any], compress_time: bool
    ) -> mx.array:
        b, t, h, w, c = x.shape
        # Spatial: pixel_unshuffle(2) in PyTorch NCHW gives (C, 2, 2) -> mean pairs over (2C, 2)
        # In NHWC: reshape(b, t, h//2, 2, w//2, 2, c) -> transpose(b, t, h//2, w//2, c, 2, 2)
        # -> reshape(b, t, h//2, w//2, 2*c, 2).mean(axis=-1)
        unsh = (
            x.reshape(b, t, h // 2, 2, w // 2, 2, c)
            .transpose(0, 1, 2, 4, 6, 3, 5)
            .reshape(b, t, h // 2, w // 2, 2 * c, 2)
            .mean(axis=-1)
        )
        x = self._conv3d(x, f"{prefix}.spatial_conv", stride=(1, 2, 2), padding=(0, 1, 1)) + unsh
        if not compress_time:
            return self._conv3d(x, f"{prefix}.linear")

        b, t, h2, w2, c2 = x.shape
        if cache["temporal_conv"][0]["padding"] is None:
            first, rest = x[:, :1], x[:, 1:]
            if rest.shape[1] > 0:
                pooled_rest = rest.reshape(b, rest.shape[1] // 2, 2, h2, w2, c2).mean(axis=2)
                pooled = mx.concatenate([first, pooled_rest], axis=1)
            else:
                pooled = first
        else:
            pooled = x.reshape(b, t // 2, 2, h2, w2, c2).mean(axis=2)

        c_out = self._causal_conv3d(
            x, f"{prefix}.temporal_conv.0", cache["temporal_conv"][0], time_stride=1
        )
        c_out = self._causal_conv3d(
            c_out, f"{prefix}.temporal_conv.1", cache["temporal_conv"][1], time_stride=2
        )
        return self._conv3d(c_out + pooled, f"{prefix}.linear")

    def forward_segment(self, x: mx.array, cache: dict[str, Any]) -> mx.array:
        x = self._causal_conv3d(x, "encoder.conv_in", cache["conv_in"])
        for lvl in range(self.num_levels):
            lc = cache["down"][lvl]
            for i in range(self.layers_per_block):
                x = self._resblock(x, f"encoder.down.{lvl}.block.{i}", lc["block"][i])
            if lvl < self.num_levels - 1:
                x = self._downsample(
                    x, f"encoder.down.{lvl}.downsample", lc["downsample"], self.compress_levels[lvl]
                )
            mx.eval(x)
        x = self._resblock(x, "encoder.mid.block_1", cache["mid_1"])
        x = self._resblock(x, "encoder.mid.block_2", cache["mid_2"])
        x = nn.silu(_rms_norm_ndhwc(x, self.w["encoder.norm_out.gamma"]))
        return self._causal_conv3d(x, "encoder.conv_out", cache["conv_out"])

    def encode_video(self, video_ncthw: mx.array, segment: int) -> mx.array:
        """Matches ``encode_latents(vae, video, segment)`` -> (1, C_lat, t_lat, h_lat, w_lat)."""
        x = ((video_ncthw.astype(self.dtype) + 1.0) * (127.5 / 128.0) - 1.0).transpose(
            0, 2, 3, 4, 1
        )
        cache = self.make_cache()
        total_f = int(x.shape[1])
        lengths = [min(segment + 1, total_f)]
        rem = total_f - lengths[0]
        while rem > 0:
            lengths.append(min(segment, rem))
            rem -= segment
        parts = []
        pos = 0
        for ln in lengths:
            seg_out = self.forward_segment(x[:, pos : pos + ln], cache)
            mx.eval(seg_out)
            parts.append(seg_out)
            pos += ln
        moments = parts[0] if len(parts) == 1 else mx.concatenate(parts, axis=1)
        mean = mx.split(moments, 2, axis=-1)[0] * self.scaling_factor
        return mean.transpose(0, 4, 1, 2, 3)

    @classmethod
    def from_torch(cls, vae: torch.nn.Module, dtype: mx.Dtype = mx.bfloat16) -> MLXKVAEEncoder:
        weights: dict[str, mx.array] = {}
        for name, param in vae.state_dict().items():
            if not name.startswith("encoder."):
                continue
            if param.ndim == 5:
                weights[name] = _conv3d_w(param, dtype)
            elif name.endswith(".gamma"):
                weights[name] = mx.array(param.detach().cpu().float().reshape(-1).numpy()).astype(
                    dtype
                )
            else:
                weights[name] = _to_mx(param, dtype)
        mx.eval(*weights.values())
        enc = vae.encoder
        compress_levels = tuple(
            bool(hasattr(d, "downsample") and d.downsample.compress_time) for d in enc.down
        )
        return cls(
            weights,
            num_levels=len(enc.down),
            layers_per_block=len(enc.down[0].block),
            compress_levels=compress_levels,
            scaling_factor=float(vae.config.scaling_factor),
            dtype=dtype,
        )


class MLXKVAEDecoder(_MLXKVAEBase):
    """Native MLX port of ``Kandinsky6SRDecoder3D``."""

    def __init__(
        self,
        weights: dict[str, mx.array],
        *,
        num_levels: int,
        blocks_per_level: int,
        compress_levels: tuple[bool, ...],
        scaling_factor: float,
        temporal_compression_ratio: int = 4,
        dtype: mx.Dtype = mx.bfloat16,
    ) -> None:
        super().__init__(weights, dtype)
        self.num_levels = num_levels
        self.blocks_per_level = blocks_per_level
        self.compress_levels = compress_levels
        self.scaling_factor = scaling_factor
        self.temporal_compression_ratio = temporal_compression_ratio

    def _make_res_cache(self) -> dict[str, Any]:
        return {
            "conv1": {"padding": None},
            "conv2": {"padding": None},
            "norm1": {"is_first_segment": True},
            "norm2": {"is_first_segment": True},
        }

    def make_cache(self) -> dict[str, Any]:
        return {
            "conv_in": {"padding": None},
            "mid_1": self._make_res_cache(),
            "mid_2": self._make_res_cache(),
            "up": [
                {
                    "block": [self._make_res_cache() for _ in range(self.blocks_per_level)],
                    "upsample": (
                        {"temporal_conv": {"padding": None}}
                        if (lvl > 0 and self.compress_levels[lvl])
                        else {}
                    ),
                }
                for lvl in range(self.num_levels)
            ],
            "norm_out": {"is_first_segment": True},
            "conv_out": {"padding": None},
        }

    def _upsample(
        self, x: mx.array, prefix: str, cache: dict[str, Any], compress_time: bool
    ) -> mx.array:
        if compress_time:
            b, t, h, w, c = x.shape
            rep = mx.broadcast_to(x[:, :, None, :, :, :], (b, t, 2, h, w, c)).reshape(
                b, t * 2, h, w, c
            )
            if cache["temporal_conv"]["padding"] is None:
                rep = rep[:, 1:]
            x = self._causal_conv3d(rep, f"{prefix}.temporal_conv", cache["temporal_conv"]) + rep
            mx.eval(x)
        b, t, h, w, c = x.shape
        x = mx.broadcast_to(x[:, :, :, None, :, None, :], (b, t, h, 2, w, 2, c)).reshape(
            b, t, h * 2, w * 2, c
        )
        x = x + self._conv3d(x, f"{prefix}.spatial_conv", stride=(1, 1, 1), padding=(0, 1, 1))
        mx.eval(x)
        return self._conv3d(x, f"{prefix}.linear")

    def forward_segment(self, z_ndhwc: mx.array, cache: dict[str, Any]) -> mx.array:
        x = self._causal_conv3d(z_ndhwc, "decoder.conv_in", cache["conv_in"])
        x = self._resblock(x, "decoder.mid.block_1", cache["mid_1"], zq=z_ndhwc)
        x = self._resblock(x, "decoder.mid.block_2", cache["mid_2"], zq=z_ndhwc)
        mx.eval(x)
        for lvl in reversed(range(self.num_levels)):
            lc = cache["up"][lvl]
            for i in range(self.blocks_per_level):
                x = self._resblock(x, f"decoder.up.{lvl}.block.{i}", lc["block"][i], zq=z_ndhwc)
                mx.eval(x)
            if lvl > 0:
                x = self._upsample(
                    x, f"decoder.up.{lvl}.upsample", lc["upsample"], self.compress_levels[lvl]
                )
                mx.eval(x)
        x = self._spatial_norm(x, z_ndhwc, "decoder.norm_out", cache["norm_out"])
        x = nn.silu(x)
        return self._causal_conv3d(x, "decoder.conv_out", cache["conv_out"])

    def decode_latents(self, latents_ncthw: mx.array, segment: int) -> np.ndarray:
        """Matches ``decode_latents(vae, latents, segment)`` -> float32 (1, 3, T, H, W) numpy."""
        z = (latents_ncthw.astype(self.dtype) / self.scaling_factor).transpose(0, 2, 3, 4, 1)
        cache = self.make_cache()
        lat_seg = segment // self.temporal_compression_ratio
        count = int(z.shape[1])
        if count == 1:
            lengths = [1]
        else:
            lengths = [lat_seg] * ((count - 1) // lat_seg)
            if (count - 1) % lat_seg:
                lengths.append((count - 1) % lat_seg)
            lengths[0] += 1
        out_parts = []
        pos = 0
        for ln in lengths:
            seg = self.forward_segment(z[:, pos : pos + ln], cache).astype(mx.float32)
            mx.eval(seg)
            out_parts.append(np.array(seg).transpose(0, 4, 1, 2, 3))
            pos += ln
        video = np.concatenate(out_parts, axis=2) if len(out_parts) > 1 else out_parts[0]
        return np.clip((video + 1.0) * (128.0 / 127.5) - 1.0, -1.0, 1.0)

    @classmethod
    def from_torch(cls, vae: torch.nn.Module, dtype: mx.Dtype = mx.bfloat16) -> MLXKVAEDecoder:
        weights: dict[str, mx.array] = {}
        for name, param in vae.state_dict().items():
            if not name.startswith("decoder."):
                continue
            if param.ndim == 5:
                weights[name] = _conv3d_w(param, dtype)
            elif name.endswith(".gamma"):
                weights[name] = mx.array(param.detach().cpu().float().reshape(-1).numpy()).astype(
                    dtype
                )
            else:
                weights[name] = _to_mx(param, dtype)
        mx.eval(*weights.values())
        dec = vae.decoder
        compress_levels = tuple(
            bool(hasattr(u, "upsample") and u.upsample.compress_time) for u in dec.up
        )
        return cls(
            weights,
            num_levels=len(dec.up),
            blocks_per_level=len(dec.up[0].block),
            compress_levels=compress_levels,
            scaling_factor=float(vae.config.scaling_factor),
            temporal_compression_ratio=int(vae.temporal_compression_ratio),
            dtype=dtype,
        )


def _load_safetensors_mlx(
    path: Any,
    names: dict[str, str],
    dtype: mx.Dtype,
    cancel_event: Any = None,
    what: str = "KVAE MLX",
) -> dict[str, mx.array]:
    from safetensors import safe_open

    from .pipeline import _check_cancel

    weights: dict[str, mx.array] = {}
    with safe_open(str(path), framework="pt", device="cpu") as handle:
        available = set(handle.keys())
        absent = sorted(set(names) - available)
        if absent:
            raise ValueError(f"The {what} file lacks the tensor {absent[0]!r}.")
        for file_name, model_name in names.items():
            _check_cancel(cancel_event, what)
            tensor = handle.get_tensor(file_name)
            if tensor.ndim == 5:
                weights[model_name] = _conv3d_w(tensor, dtype)
            elif model_name.endswith(".gamma"):
                weights[model_name] = mx.array(tensor.float().reshape(-1).numpy()).astype(dtype)
            else:
                weights[model_name] = _to_mx(tensor, dtype)
            mx.eval(weights[model_name])
    return weights


def load_mlx_kvae_encoder(
    path: Any, dtype: mx.Dtype = mx.bfloat16, *, cancel_event: Any = None
) -> MLXKVAEEncoder:
    from .pipeline import _empty_vae

    ref = _empty_vae()
    names = {n: n for n in ref.state_dict() if n.startswith("encoder.")}
    weights = _load_safetensors_mlx(path, names, dtype, cancel_event, "KVAE encoder MLX")
    enc = ref.encoder
    compress_levels = tuple(
        bool(hasattr(d, "downsample") and d.downsample.compress_time) for d in enc.down
    )
    return MLXKVAEEncoder(
        weights,
        num_levels=len(enc.down),
        layers_per_block=len(enc.down[0].block),
        compress_levels=compress_levels,
        scaling_factor=float(ref.config.scaling_factor),
        dtype=dtype,
    )


def load_mlx_kvae_decoder(
    path: Any, dtype: mx.Dtype = mx.bfloat16, *, cancel_event: Any = None
) -> MLXKVAEDecoder:
    from .pipeline import _empty_vae

    ref = _empty_vae()
    names = {n: n for n in ref.state_dict() if n.startswith("decoder.")}
    weights = _load_safetensors_mlx(path, names, dtype, cancel_event, "KVAE decoder MLX")
    dec = ref.decoder
    compress_levels = tuple(
        bool(hasattr(u, "upsample") and u.upsample.compress_time) for u in dec.up
    )
    return MLXKVAEDecoder(
        weights,
        num_levels=len(dec.up),
        blocks_per_level=len(dec.up[0].block),
        compress_levels=compress_levels,
        scaling_factor=float(ref.config.scaling_factor),
        temporal_compression_ratio=int(ref.temporal_compression_ratio),
        dtype=dtype,
    )
