# Copyright (c) 2026 kandinskylab
# Copyright (c) 2026 gen-ai-team
# SPDX-License-Identifier: MIT
#
# The arithmetic of kandinsky-image-sr 1.2.0 fast.py (`predict`, `neighborhood_sdpa`) on MLX.
"""Kandinsky ImageSR 2.0 Flash on MLX: the ConvRot Q8 weights of ``mlx_cache.py`` (tensor
names match ``flash.KandinskyImageSRFlashTransformer``), the residual stream in FP32 and the
31 x 31 neighbourhood attention in query blocks, so no score matrix covers the whole latent."""

from __future__ import annotations

import mlx.core as mx
import mlx.nn as nn
import numpy as np

from .flash import FEED_FORWARD_TOKENS, QUERY_BLOCK, SCORE_BUDGET, FlashConfig, window_for
from .mlx_dit import _apply_rope, _rope, linear


def _axis(n: int, window: int, block: int):
    """flash._axis with NumPy: each query block's keys and its queries' windows among them."""
    span = min(block + window - 1, n)
    blocks = -(-n // block)
    queries = np.minimum(np.arange(blocks * block), n - 1).reshape(blocks, block)
    starts = np.clip(queries - window // 2, 0, n - window)
    first = np.clip(np.arange(blocks) * block - window // 2, 0, n - span)
    relative = (starts - first[:, None])[..., None]
    offsets = np.arange(span)
    mask = (offsets >= relative) & (offsets < relative + window)
    return queries, first[:, None] + offsets, mask


def neighbourhood_attention(
    q: mx.array, k: mx.array, v: mx.array, *, evaluate: bool = False
) -> mx.array:
    """Neighbourhood attention of q, k, v (1, H, W, heads, d), as flash.neighbourhood_attention.
    ``evaluate`` runs each band of query blocks before building the next, which bounds the
    memory of a large latent."""
    _, height, width, heads, dim = q.shape
    window = window_for(height, width)
    block = QUERY_BLOCK
    rows_q, rows_k, rows_mask = _axis(height, window, block)
    cols_q, cols_k, cols_mask = _axis(width, window, block)
    span_h, span_w = rows_k.shape[1], cols_k.shape[1]
    column_blocks = cols_q.shape[0]
    group = max(1, min(column_blocks, SCORE_BUDGET // (heads * block * block * span_h * span_w)))
    dtype = q.dtype
    # As the 4B's MLX attention: FP16 inside the kernel, the activations' rounding outside it.
    attention_dtype = mx.float16 if dtype == mx.bfloat16 else dtype
    scale = dim**-0.5
    bands = []
    for row in range(rows_q.shape[0]):
        count = min(block, height - row * block)
        q_band = mx.take(q[0], mx.array(rows_q[row]), axis=0)
        k_band = mx.take(k[0], mx.array(rows_k[row]), axis=0)
        v_band = mx.take(v[0], mx.array(rows_k[row]), axis=0)
        parts = []
        for first in range(0, column_blocks, group):
            last = min(first + group, column_blocks)
            n = last - first
            query = (
                mx.take(q_band, mx.array(cols_q[first:last].reshape(-1)), axis=1)
                .reshape(block, n, block, heads, dim)
                .transpose(1, 3, 0, 2, 4)
                .reshape(n, heads, block * block, dim)
            )
            index = mx.array(cols_k[first:last].reshape(-1))

            def gather(band: mx.array, index: mx.array = index, n: int = n) -> mx.array:
                return (
                    mx.take(band, index, axis=1)
                    .reshape(span_h, n, span_w, heads, dim)
                    .transpose(1, 3, 0, 2, 4)
                    .reshape(n, heads, span_h * span_w, dim)
                )

            mask = (
                rows_mask[row][None, :, None, :, None] & cols_mask[first:last][:, None, :, None, :]
            ).reshape(n, 1, block * block, span_h * span_w)
            result = mx.fast.scaled_dot_product_attention(
                query.astype(attention_dtype),
                gather(k_band).astype(attention_dtype),
                gather(v_band).astype(attention_dtype),
                scale=scale,
                mask=mx.array(mask),
            ).astype(dtype)
            parts.append(
                result.reshape(n, heads, block, block, dim)
                .transpose(2, 0, 3, 1, 4)
                .reshape(block, n * block, heads, dim)
            )
        band = mx.concatenate(parts, axis=1)[:count, :width]
        if evaluate:
            mx.eval(band)
        bands.append(band)
    return mx.concatenate(bands, axis=0)[None]


def _modulate(x: mx.array, shift: mx.array, scale: mx.array, dtype) -> mx.array:
    norm = mx.fast.layer_norm(x, None, None, 1e-5)
    return (norm * (1.0 + scale) + shift).astype(dtype)


class MLXFlashDiT:
    """The Flash transformer for one latent of any even size and a fixed table row."""

    def __init__(self, config: FlashConfig, weights: dict[str, mx.array]) -> None:
        self.config = config
        self.weights = weights

    def _norm_rope(self, values: mx.array, name: str, rope, dtype) -> mx.array:
        normed = mx.fast.rms_norm(
            values.astype(mx.float32), self.weights[name], mx.finfo(mx.float32).eps
        ).astype(dtype)
        return _apply_rope(normed, rope)

    def __call__(self, latent: mx.array, index: int, *, consume_weights: bool = False) -> mx.array:
        config = self.config
        weights = self.weights
        if latent.shape[0] != 1 or latent.shape[1] != 1:
            raise ValueError("Kandinsky ImageSR Flash runs one latent of one frame at a time.")
        _, _, height, width, channels = latent.shape
        if height % 2 or width % 2:
            raise ValueError("Kandinsky ImageSR Flash needs a latent with even sides.")
        h, w = height // 2, width // 2
        dtype = latent.dtype
        head = config.head_dim
        patches = latent.reshape(1, h, 2, w, 2, channels).transpose(0, 1, 3, 2, 4, 5)
        x = linear(patches.reshape(1, h * w, -1), "visual_embeddings.in_layer", weights)
        x = x.astype(mx.float32)
        rope = _rope((1, h, w), config.axes_dims)
        for block, (heads, _width) in enumerate(config.layout):
            name = f"visual_transformer_blocks.{block}"
            if block == config.bridge_block:
                bridged = linear(x.astype(dtype), "bridge", weights).astype(mx.float32)
                x = x + bridged + weights["bridge_bias"].astype(mx.float32)
            table = weights[f"{name}.visual_modulation_table"][index].astype(mx.float32)
            shift, scale, gate, ff_shift, ff_scale, ff_gate = mx.split(table, 6)
            bias = weights[f"{name}.xattn_bias_table"][index].astype(mx.float32)
            qkv = linear(_modulate(x, shift, scale, dtype), f"{name}.self_attention.qkv", weights)
            q, k, v = (part.reshape(1, h * w, heads, head) for part in mx.split(qkv, 3, axis=-1))
            q = self._norm_rope(q, f"{name}.self_attention.query_norm.weight", rope, dtype)
            k = self._norm_rope(k, f"{name}.self_attention.key_norm.weight", rope, dtype)
            y = neighbourhood_attention(
                *(t.reshape(1, h, w, heads, head) for t in (q, k, v)),
                evaluate=h * w > FEED_FORWARD_TOKENS // 4,
            )
            y = linear(
                y.reshape(1, h * w, heads * head), f"{name}.self_attention.out_layer", weights
            )
            x = x + gate * y.astype(mx.float32) + bias
            mx.eval(x)
            chunks = []
            for start in range(0, h * w, FEED_FORWARD_TOKENS):
                chunk = x[:, start : start + FEED_FORWARD_TOKENS]
                ff = linear(
                    _modulate(chunk, ff_shift, ff_scale, dtype),
                    f"{name}.feed_forward.in_layer",
                    weights,
                )
                ff = linear(nn.gelu(ff), f"{name}.feed_forward.out_layer", weights)
                chunk = chunk + ff_gate * ff.astype(mx.float32)
                mx.eval(chunk)
                chunks.append(chunk)
            x = chunks[0] if len(chunks) == 1 else mx.concatenate(chunks, axis=1)
            # Bound the live activation graph to one block on shared-memory Macs.
            mx.eval(x)
            if consume_weights:
                prefix = f"{name}."
                for key in tuple(weights):
                    if key.startswith(prefix):
                        del weights[key]

        time = weights["time_embed_table"][index : index + 1]
        # Under BF16 autocast the release's output modulation comes out of its linear in BF16.
        shift, scale = (
            part.astype(dtype).astype(mx.float32)
            for part in mx.split(
                linear(nn.silu(time), "out_layer.modulation.out_layer", weights), 2, axis=-1
            )
        )
        normed = _modulate(x, shift, scale, dtype)
        out = linear(normed, "out_layer.out_layer", weights)
        out = out.reshape(1, h, w, channels, 2, 2).transpose(0, 1, 4, 2, 5, 3)
        return out.reshape(1, 1, height, width, channels)
