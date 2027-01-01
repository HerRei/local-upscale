"""Kandinsky VSR 2.0 transformer on Apple Silicon MLX.

Loads GGUF Q8_0 linear layers losslessly into MLX affine 8-bit quantized_matmul
(group_size=32, bits=8, bias = -128 * scale) with zero re-quantization error and
no disk cache, and dispatches NABLA 64-token block-sparse attention to the custom
Metal kernel in ``mlx_nabla_attn.py``.
"""

from __future__ import annotations

import math
import os
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import mlx.core as mx
import mlx.nn as nn
import numpy as np
import torch

from localsr.image_models.kandinsky_sr.engine import Q8_BLOCK, Q8_BLOCK_BYTES

from .mlx_nabla_attn import nabla_block_sparse_attention

GROUP_SIZE = 32
WEIGHT_BITS = 8
FRACTAL_BLOCK_SIZE = 8
NABLA_BLOCK = FRACTAL_BLOCK_SIZE * FRACTAL_BLOCK_SIZE
MLX_CACHE_LIMIT = 1024 * 2**20


def mlx_kvsr_enabled() -> bool:
    return os.environ.get("LOCALSR_KVSR_MLX", "1") != "0"


@dataclass(frozen=True)
class KVSRTransformerConfig:
    in_visual_dim: int = 64
    out_visual_dim: int = 640
    time_dim: int = 512
    patch_size: tuple[int, int, int] = (1, 1, 1)
    model_dim: int = 1792
    ff_dim: int = 7168
    num_visual_blocks: int = 32
    axes_dims: tuple[int, int, int] = (16, 24, 24)
    scale_factor: tuple[float, float, float] = (1.0, 2.0, 2.0)
    nabla_threshold: float = 0.8
    nabla_window: tuple[int, int, int] = (11, 7, 7)
    tile_sizes: tuple[tuple[int, int], ...] = ((512, 512), (512, 768), (768, 512))

    @property
    def head_dim(self) -> int:
        return sum(self.axes_dims)

    @property
    def num_heads(self) -> int:
        return self.model_dim // self.head_dim


def pack_q8_0_lossless(
    qweight_int8: np.ndarray, scales_fp16: np.ndarray
) -> tuple[mx.array, mx.array, mx.array]:
    """Lossless 1-to-1 conversion from GGUF Q8_0 (signed int8 * fp16 scale) to MLX
    8-bit affine quantization: u = q + 128 (uint8 packed as uint32), bias = -128 * scale."""
    out_features, in_features = qweight_int8.shape
    u8 = np.bitwise_xor(np.ascontiguousarray(qweight_int8).view(np.uint8), np.uint8(0x80))
    packed = np.ascontiguousarray(u8).view(np.uint32).reshape(out_features, in_features // 4)
    scales_np = np.ascontiguousarray(scales_fp16, dtype=np.float16).reshape(
        out_features, in_features // GROUP_SIZE
    )
    biases_np = (-128.0 * scales_np.astype(np.float32)).astype(np.float16)
    return mx.array(packed), mx.array(scales_np), mx.array(biases_np)


def _q8_raw_to_mlx(
    raw: Any, out_features: int, in_features: int
) -> tuple[mx.array, mx.array, mx.array]:
    blocks_per_row = in_features // Q8_BLOCK
    expected = out_features * blocks_per_row * Q8_BLOCK_BYTES
    data = np.asarray(raw, dtype=np.uint8)
    if data.size != expected:
        raise ValueError("The Q8_0 tensor does not match the transformer layer it fills.")
    blocks = data.reshape(out_features * blocks_per_row, Q8_BLOCK_BYTES)
    scales = np.ascontiguousarray(blocks[:, :2]).view(np.float16).reshape(out_features, -1)
    values = np.ascontiguousarray(blocks[:, 2:]).view(np.int8).reshape(out_features, in_features)
    return pack_q8_0_lossless(values, scales)


def _linear(x: mx.array, name: str, weights: dict[str, mx.array]) -> mx.array:
    weight = weights[f"{name}.weight"]
    bias = weights.get(f"{name}.bias")
    if weight.dtype == mx.uint32:
        scales = weights[f"{name}.scales"]
        biases = weights[f"{name}.biases"]
        # Run 8-bit affine quantized_matmul in fp16 (matching kandinsky_sr/mlx_dit.py)
        # to avoid bf16 7-bit mantissa cancellation in (u * scale - 128 * scale).
        q_dtype = mx.float32 if x.dtype == mx.float32 else mx.float16
        out = mx.quantized_matmul(
            x.astype(q_dtype),
            weight,
            scales.astype(q_dtype),
            biases.astype(q_dtype),
            transpose=True,
            group_size=GROUP_SIZE,
            bits=WEIGHT_BITS,
        )
        if bias is not None:
            out = out + bias.astype(out.dtype)
        return out.astype(x.dtype)
    w = weight.astype(x.dtype) if weight.dtype != x.dtype else weight
    if bias is None:
        return x @ w.T
    return mx.addmm(bias.astype(x.dtype), x, w.T)


def _timestep_embedding(timestep: mx.array, embedding_dim: int) -> mx.array:
    """Matches Diffusers ``Timesteps(embedding_dim, flip_sin_to_cos=True, downscale_freq_shift=0)``."""
    half = embedding_dim // 2
    exponent = -math.log(10000.0) * mx.arange(half, dtype=mx.float32) / float(half)
    emb = timestep[:, None].astype(mx.float32) * mx.exp(exponent)[None, :]
    return mx.concatenate([mx.cos(emb), mx.sin(emb)], axis=-1)


def _local_patch(x: mx.array, shape: tuple[int, int, int], dim: int) -> mx.array:
    t, h, w = shape
    g = FRACTAL_BLOCK_SIZE
    x = x.reshape(*x.shape[:dim], t, 1, h // g, g, w // g, g, *x.shape[dim + 3 :])
    axes = list(range(dim)) + [dim, dim + 2, dim + 4, dim + 1, dim + 3, dim + 5]
    axes += list(range(dim + 6, x.ndim))
    x = x.transpose(*axes)
    return x.reshape(*x.shape[:dim], t * (h // g) * (w // g) * (g * g), *x.shape[dim + 6 :])


def _local_merge(x: mx.array, shape: tuple[int, int, int], dim: int) -> mx.array:
    t, h, w = shape
    g = FRACTAL_BLOCK_SIZE
    x = x.reshape(*x.shape[:dim], t, h // g, w // g, 1, g, g, *x.shape[dim + 1 :])
    axes = list(range(dim)) + [dim, dim + 3, dim + 1, dim + 4, dim + 2, dim + 5]
    axes += list(range(dim + 6, x.ndim))
    x = x.transpose(*axes)
    return x.reshape(*x.shape[:dim], t, h, w, *x.shape[dim + 6 :])


@lru_cache(maxsize=16)
def _rope_cos_sin(
    grid: tuple[int, int, int],
    axes_dims: tuple[int, int, int],
    scale_factor: tuple[float, float, float],
) -> tuple[mx.array, mx.array]:
    """Precomputed, locally-patched (cos, sin) of shape (1, tokens, 1, head_dim // 2)."""
    t, h, w = grid
    parts = []
    for axis, (length, dim, sf) in enumerate(zip(grid, axes_dims, scale_factor, strict=True)):
        half = dim // 2
        freq = mx.exp(-math.log(10000.0) * mx.arange(half, dtype=mx.float32) / float(half))
        pos = mx.arange(length, dtype=mx.float32)
        angle = (pos[:, None] * freq[None, :]) / float(sf)
        shape = [1, 1, 1, half]
        shape[axis] = length
        parts.append(mx.broadcast_to(angle.reshape(shape), (t, h, w, half)))
    angles = mx.concatenate(parts, axis=-1)  # (T, H, W, head_dim // 2)
    angles = _local_patch(angles, grid, dim=0)  # (tokens, head_dim // 2)
    cos = mx.cos(angles)[None, :, None, :]
    sin = mx.sin(angles)[None, :, None, :]
    mx.eval(cos, sin)
    return cos, sin


@lru_cache(maxsize=16)
def _sta_mask(num_frames: int, hb: int, wb: int, window: tuple[int, int, int]) -> mx.array:
    wt, wh, ww = window
    max_len = max(num_frames, hb, wb)
    pos = np.arange(max_len)
    dist = np.abs(pos[:, None] - pos[None, :])
    near_t = (dist[:num_frames, :num_frames] <= wt // 2).reshape(-1)
    near_h = (dist[:hb, :hb] <= wh // 2).reshape(-1)
    near_w = (dist[:wb, :wb] <= ww // 2).reshape(-1)
    near_hw = (
        (near_h[:, None] & near_w[None, :])
        .reshape(hb, hb, wb, wb)
        .transpose(0, 2, 1, 3)
        .reshape(-1)
    )
    near = (near_t[:, None] & near_hw[None, :]).reshape(num_frames, num_frames, hb * wb, hb * wb)
    mask = near.transpose(0, 2, 1, 3).reshape(num_frames * hb * wb, num_frames * hb * wb)
    arr = mx.array(mask)
    mx.eval(arr)
    return arr


@mx.compile
def _apply_rotary(x: mx.array, cos: mx.array, sin: mx.array) -> mx.array:
    """Matches Diffusers ``apply_rotary`` with rope = [[cos, -sin], [sin, cos]]."""
    pairs = x.astype(mx.float32).reshape(*x.shape[:-1], -1, 2)
    x0, x1 = pairs[..., 0], pairs[..., 1]
    out0 = x0 * cos - x1 * sin
    out1 = x0 * sin + x1 * cos
    return mx.stack((out0, out1), axis=-1).reshape(x.shape).astype(x.dtype)


def _nabla_mask_mlx(q: mx.array, k: mx.array, sta: mx.array, threshold: float) -> mx.array:
    """Block-level NABLA mask [B, H, n_blocks, n_blocks] in MLX."""
    b, h, tokens, dim = q.shape
    n_blk = tokens // NABLA_BLOCK
    qa = q.reshape(b, h, n_blk, NABLA_BLOCK, dim).mean(axis=-2)
    ka = k.reshape(b, h, n_blk, NABLA_BLOCK, dim).mean(axis=-2).transpose(0, 1, 3, 2)
    scores = (qa @ ka) * (1.0 / math.sqrt(dim))
    attn_map = mx.softmax(scores.astype(mx.float32), axis=-1).astype(q.dtype)
    inds = mx.argsort(attn_map, axis=-1)
    vals = mx.take_along_axis(attn_map, inds, axis=-1)
    kept = mx.cumsum(vals, axis=-1) >= (1.0 - threshold)
    inv_inds = mx.argsort(inds, axis=-1)
    mask = mx.take_along_axis(kept, inv_inds, axis=-1)
    return mx.logical_or(mask, sta)


@mx.compile
def _modulate(x: mx.array, scale: mx.array, shift: mx.array) -> mx.array:
    normed = mx.fast.layer_norm(x.astype(mx.float32), None, None, 1e-5)
    return (normed * (scale.astype(mx.float32) + 1.0) + shift.astype(mx.float32)).astype(x.dtype)


@mx.compile
def _gate_sum(x: mx.array, out: mx.array, gate: mx.array) -> mx.array:
    return (x.astype(mx.float32) + gate.astype(mx.float32) * out.astype(mx.float32)).astype(x.dtype)


@mx.compile
def _gelu_compiled(x: mx.array) -> mx.array:
    return nn.gelu(x)


def _fuse_qkv_weights(weights: dict[str, mx.array], num_blocks: int) -> None:
    """Concatenate per-block Q/K/V weights into one fused QKV projection (same math, 1 launch)."""
    for idx in range(num_blocks):
        base = f"visual_transformer_blocks.{idx}.self_attention"
        qk = f"{base}.to_query.weight"
        kk = f"{base}.to_key.weight"
        vk = f"{base}.to_value.weight"
        if qk not in weights or kk not in weights or vk not in weights:
            continue
        qw, kw, vw = weights[qk], weights[kk], weights[vk]
        if qw.dtype != kw.dtype or qw.dtype != vw.dtype:
            continue
        weights[f"{base}.to_qkv.weight"] = mx.concatenate([qw, kw, vw], axis=0)
        del weights[qk], weights[kk], weights[vk]
        if qw.dtype == mx.uint32:
            weights[f"{base}.to_qkv.scales"] = mx.concatenate(
                [
                    weights.pop(f"{base}.to_query.scales"),
                    weights.pop(f"{base}.to_key.scales"),
                    weights.pop(f"{base}.to_value.scales"),
                ],
                axis=0,
            )
            weights[f"{base}.to_qkv.biases"] = mx.concatenate(
                [
                    weights.pop(f"{base}.to_query.biases"),
                    weights.pop(f"{base}.to_key.biases"),
                    weights.pop(f"{base}.to_value.biases"),
                ],
                axis=0,
            )
        if f"{base}.to_query.bias" in weights:
            weights[f"{base}.to_qkv.bias"] = mx.concatenate(
                [
                    weights.pop(f"{base}.to_query.bias"),
                    weights.pop(f"{base}.to_key.bias"),
                    weights.pop(f"{base}.to_value.bias"),
                ],
                axis=0,
            )
        mx.eval(weights[f"{base}.to_qkv.weight"])


class MLXKVSRDiT:
    """Native MLX forward pass for ``Kandinsky6SRTransformer3DModel``."""

    def __init__(self, config: KVSRTransformerConfig, weights: dict[str, mx.array]) -> None:
        self.config = config
        self.weights = weights
        _fuse_qkv_weights(self.weights, config.num_visual_blocks)

    def _attention(
        self,
        x: mx.array,
        name: str,
        cos: mx.array,
        sin: mx.array,
        sta: mx.array,
    ) -> mx.array:
        b, tokens, _ = x.shape
        heads = self.config.num_heads
        head_dim = self.config.head_dim

        if f"{name}.to_qkv.weight" in self.weights:
            qkv = _linear(x, f"{name}.to_qkv", self.weights).reshape(b, tokens, 3, heads, head_dim)
            q, k, v = qkv[:, :, 0], qkv[:, :, 1], qkv[:, :, 2]
        else:
            q = _linear(x, f"{name}.to_query", self.weights).reshape(b, tokens, heads, head_dim)
            k = _linear(x, f"{name}.to_key", self.weights).reshape(b, tokens, heads, head_dim)
            v = _linear(x, f"{name}.to_value", self.weights).reshape(b, tokens, heads, head_dim)

        eps = float(mx.finfo(mx.float32).eps)
        q = mx.fast.rms_norm(
            q.astype(mx.float32), self.weights[f"{name}.query_norm.weight"], eps
        ).astype(x.dtype)
        k = mx.fast.rms_norm(
            k.astype(mx.float32), self.weights[f"{name}.key_norm.weight"], eps
        ).astype(x.dtype)

        q = _apply_rotary(q, cos, sin).transpose(0, 2, 1, 3)
        k = _apply_rotary(k, cos, sin).transpose(0, 2, 1, 3)
        v = v.transpose(0, 2, 1, 3)

        mask = _nabla_mask_mlx(q, k, sta, self.config.nabla_threshold)
        # Cast to float16 for faster Metal MMA inside block-sparse attention when compute is bf16
        # if requested, else stay in compute dtype (default: keep exact compute dtype).
        attn_dtype = mx.float16 if os.environ.get("LOCALSR_KVSR_ATTN_FP16", "0") == "1" else x.dtype
        if attn_dtype != q.dtype:
            out = nabla_block_sparse_attention(
                q.astype(attn_dtype), k.astype(attn_dtype), v.astype(attn_dtype), mask
            ).astype(x.dtype)
        else:
            out = nabla_block_sparse_attention(q, k, v, mask)
        out = out.transpose(0, 2, 1, 3).reshape(b, tokens, heads * head_dim)
        return _linear(out, f"{name}.out_layer", self.weights)

    def _block(
        self,
        x: mx.array,
        temb: mx.array,
        name: str,
        cos: mx.array,
        sin: mx.array,
        sta: mx.array,
    ) -> mx.array:
        mod = _linear(nn.silu(temb), f"{name}.visual_modulation.out_layer", self.weights)
        shift1, scale1, gate1, shift2, scale2, gate2 = mx.split(mod[:, None, :], 6, axis=-1)
        attn_in = _modulate(x, scale1, shift1)
        x = _gate_sum(x, self._attention(attn_in, f"{name}.self_attention", cos, sin, sta), gate1)
        ff_in = _modulate(x, scale2, shift2)
        ff = _linear(ff_in, f"{name}.feed_forward.net.0.proj", self.weights)
        ff = _linear(_gelu_compiled(ff), f"{name}.feed_forward.net.2", self.weights)
        return _gate_sum(x, ff, gate2)

    def __call__(self, hidden_states: mx.array, timestep: mx.array) -> mx.array:
        # 1. Timestep embedding (fp32)
        t_emb = _timestep_embedding(timestep, self.config.model_dim)
        t_emb = _linear(t_emb, "time_embeddings.timestep_embedder.linear_1", self.weights)
        t_emb = _linear(nn.silu(t_emb), "time_embeddings.timestep_embedder.linear_2", self.weights)
        temb = t_emb + self.weights["pooled_bias"]

        # 2. Patchify (patch_size = (1, 1, 1) in KVSR 2.0; general reshape supported)
        b, duration, height, width, channels = hidden_states.shape
        pt, ph, pw = self.config.patch_size
        t, h, w = duration // pt, height // ph, width // pw
        if (pt, ph, pw) != (1, 1, 1):
            x = hidden_states.reshape(b, t, pt, h, ph, w, pw, channels).transpose(
                0, 1, 3, 5, 2, 4, 6, 7
            )
            x = x.reshape(b, t, h, w, pt * ph * pw * channels)
        else:
            x = hidden_states
        x = _linear(x, "visual_embeddings.in_layer", self.weights)

        if h % FRACTAL_BLOCK_SIZE or w % FRACTAL_BLOCK_SIZE:
            raise ValueError(
                f"NABLA attention needs token grid {(h, w)} divisible by {FRACTAL_BLOCK_SIZE}."
            )
        cos, sin = _rope_cos_sin((t, h, w), self.config.axes_dims, self.config.scale_factor)
        sta = _sta_mask(
            t, h // FRACTAL_BLOCK_SIZE, w // FRACTAL_BLOCK_SIZE, self.config.nabla_window
        )
        x = _local_patch(x, (t, h, w), dim=1)

        # 3. Transformer blocks (evaluate every 4 blocks to bound live graph without per-block syncs)
        for idx in range(self.config.num_visual_blocks):
            x = self._block(x, temb, f"visual_transformer_blocks.{idx}", cos, sin, sta)
            if (idx + 1) % 4 == 0:
                mx.eval(x)

        # 4. Unpatchify + output projection
        x = _local_merge(x, (t, h, w), dim=1)
        out_mod = _linear(nn.silu(temb), "out_layer.modulation.out_layer", self.weights)
        shift, scale = mx.split(out_mod[:, None, None, None, :], 2, axis=-1)
        out = _linear(_modulate(x, scale, shift), "out_layer.out_layer", self.weights)
        if (pt, ph, pw) != (1, 1, 1):
            out = out.reshape(b, t, h, w, self.config.out_visual_dim, pt, ph, pw)
            out = out.transpose(0, 1, 5, 2, 6, 3, 7, 4).reshape(
                b, duration, height, width, self.config.out_visual_dim
            )
        return out


def load_mlx_gguf_transformer(
    path: str | Path,
    dtype: mx.Dtype = mx.bfloat16,
    *,
    cancel_event: threading.Event | None = None,
) -> tuple[KVSRTransformerConfig, dict[str, mx.array]]:
    """Read Kandinsky VSR Q8_0 GGUF directly into lossless MLX weights."""
    import gguf

    from .pipeline import GGUF_ARCHITECTURE, _check_cancel, _empty_transformer, keeps_fp32

    reader = gguf.GGUFReader(str(path))
    architecture = reader.get_field("general.architecture")
    if architecture is None or architecture.contents() != GGUF_ARCHITECTURE:
        raise ValueError(f"{Path(path).name} is not a Kandinsky VSR GGUF file.")
    ref = _empty_transformer()
    expected = {name: tuple(t.shape) for name, t in ref.state_dict().items()}
    q8 = gguf.GGMLQuantizationType.Q8_0
    plain = {gguf.GGMLQuantizationType.F16, gguf.GGMLQuantizationType.F32}

    weights: dict[str, mx.array] = {}
    for entry in reader.tensors:
        _check_cancel(cancel_event, "Kandinsky VSR MLX")
        name = str(entry.name)
        if name not in expected:
            raise ValueError(f"The GGUF file has an unknown tensor {name!r}.")
        owner, _, attr = name.rpartition(".")
        if entry.tensor_type == q8:
            out_f, in_f = expected[name]
            packed, scales, biases = _q8_raw_to_mlx(entry.data, out_f, in_f)
            if keeps_fp32(name):
                # Modulation / timestep layers stay float32 for precision.
                dense = mx.dequantize(
                    packed, scales, biases, group_size=GROUP_SIZE, bits=WEIGHT_BITS
                ).astype(mx.float32)
                weights[name] = dense
            else:
                weights[f"{owner}.weight"] = packed
                weights[f"{owner}.scales"] = scales
                weights[f"{owner}.biases"] = biases
        elif entry.tensor_type in plain:
            arr = np.array(entry.data, copy=True)
            if tuple(arr.shape) != expected[name]:
                raise ValueError(f"The GGUF tensor {name!r} has the wrong shape.")
            target_dtype = mx.float32 if keeps_fp32(name) else dtype
            weights[name] = mx.array(arr).astype(target_dtype)
        else:
            raise ValueError(f"The GGUF tensor {name!r} uses an unsupported type.")
    mx.eval(*weights.values())
    cfg_raw = ref.config
    config = KVSRTransformerConfig(
        in_visual_dim=cfg_raw.in_visual_dim,
        out_visual_dim=cfg_raw.out_visual_dim,
        time_dim=cfg_raw.time_dim,
        patch_size=tuple(cfg_raw.patch_size),
        model_dim=cfg_raw.model_dim,
        ff_dim=cfg_raw.ff_dim,
        num_visual_blocks=cfg_raw.num_visual_blocks,
        axes_dims=tuple(cfg_raw.axes_dims),
        scale_factor=tuple(cfg_raw.scale_factor),
        nabla_threshold=float(cfg_raw.nabla_threshold),
        nabla_window=tuple(cfg_raw.nabla_window),
        tile_sizes=tuple(tuple(s) for s in cfg_raw.tile_sizes),
    )
    return config, weights


def from_torch_transformer(model: torch.nn.Module, dtype: mx.Dtype = mx.bfloat16) -> MLXKVSRDiT:
    """Convert an in-memory PyTorch ``Kandinsky6SRTransformer3DModel`` (Q8Linear or dense) to MLX."""
    from localsr.image_models.kandinsky_sr.engine import Q8Linear

    from .pipeline import keeps_fp32

    weights: dict[str, mx.array] = {}
    q8_owners: set[str] = set()
    for name, module in model.named_modules():
        if isinstance(module, Q8Linear):
            q8_owners.add(name)
            qw = module.qweight.detach().cpu().numpy()
            sc = module.scales.detach().cpu().to(torch.float16).numpy()
            packed, scales, biases = pack_q8_0_lossless(qw, sc)
            if keeps_fp32(f"{name}.weight"):
                weights[f"{name}.weight"] = mx.dequantize(
                    packed, scales, biases, group_size=GROUP_SIZE, bits=WEIGHT_BITS
                ).astype(mx.float32)
            else:
                weights[f"{name}.weight"] = packed
                weights[f"{name}.scales"] = scales
                weights[f"{name}.biases"] = biases
            if module.bias is not None:
                t_dtype = mx.float32 if keeps_fp32(f"{name}.bias") else dtype
                weights[f"{name}.bias"] = mx.array(
                    module.bias.detach().cpu().float().numpy()
                ).astype(t_dtype)
    for name, param in model.named_parameters():
        owner, _, _ = name.rpartition(".")
        if owner in q8_owners:
            continue
        t_dtype = mx.float32 if keeps_fp32(name) else dtype
        weights[name] = mx.array(param.detach().cpu().float().numpy()).astype(t_dtype)
    mx.eval(*weights.values())
    cfg_raw = model.config
    config = KVSRTransformerConfig(
        in_visual_dim=cfg_raw.in_visual_dim,
        out_visual_dim=cfg_raw.out_visual_dim,
        time_dim=cfg_raw.time_dim,
        patch_size=tuple(cfg_raw.patch_size),
        model_dim=cfg_raw.model_dim,
        ff_dim=cfg_raw.ff_dim,
        num_visual_blocks=cfg_raw.num_visual_blocks,
        axes_dims=tuple(cfg_raw.axes_dims),
        scale_factor=tuple(cfg_raw.scale_factor),
        nabla_threshold=float(cfg_raw.nabla_threshold),
        nabla_window=tuple(cfg_raw.nabla_window),
        tile_sizes=tuple(tuple(s) for s in cfg_raw.tile_sizes),
    )
    return MLXKVSRDiT(config, weights)


class TorchMLXKVSRDiT(torch.nn.Module):
    """Drop-in ``Kandinsky6SRTransformer3DModel`` adapter running ``MLXKVSRDiT`` on Apple GPU."""

    def __init__(self, mlx_dit: MLXKVSRDiT) -> None:
        super().__init__()
        self.mlx_dit = mlx_dit
        self.config = mlx_dit.config

    def forward(
        self,
        hidden_states: torch.Tensor,
        timestep: torch.Tensor,
        return_dict: bool = True,
    ):
        mx_dtype = mx.float16 if hidden_states.dtype == torch.float16 else mx.bfloat16
        prev_limit = mx.set_cache_limit(MLX_CACHE_LIMIT)
        if prev_limit < MLX_CACHE_LIMIT:
            mx.set_cache_limit(prev_limit)
        try:
            with mx.stream(mx.gpu):
                x_mx = mx.array(hidden_states.detach().cpu().float().numpy()).astype(mx_dtype)
                t_mx = mx.array(timestep.detach().cpu().float().numpy())
                y_mx = self.mlx_dit(x_mx, t_mx).astype(mx.float32)
                mx.eval(y_mx)
                out_np = np.array(y_mx)
            del x_mx, t_mx, y_mx
            mx.clear_cache()
            if not np.isfinite(out_np).all():
                raise RuntimeError("Kandinsky VSR MLX transformer produced non-finite values.")
            out = torch.from_numpy(out_np).to(
                device=hidden_states.device, dtype=hidden_states.dtype
            )
            return (out,) if not return_dict else out
        finally:
            mx.clear_cache()
            mx.set_cache_limit(prev_limit)
