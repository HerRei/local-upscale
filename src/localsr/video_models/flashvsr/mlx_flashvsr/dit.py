# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Hermes Reisner. Part of the MLX port of FlashVSR (https://github.com/OpenImagingLab/FlashVSR).

import math
from typing import Optional, Tuple

import mlx.core as mx
import mlx.nn as nn

from . import launches
from .attention import CrossAttention, SelfAttention

WAN_1_3B_CONFIG = {
    "dim": 1536,
    "num_heads": 12,
    "head_dim": 128,
    "ffn_dim": 8960,
    "num_layers": 30,
    "eps": 1e-6,
    "patch_size": (1, 2, 2),
    "in_dim": 16,
    "out_dim": 16,
    "text_dim": 4096,
    "freq_dim": 256,
}


def modulate(x: mx.array, shift: mx.array, scale: mx.array) -> mx.array:
    return x * (1 + scale) + shift


class GateModule(nn.Module):
    def __init__(self):
        super().__init__()

    def __call__(self, x: mx.array, gate: mx.array, residual: mx.array) -> mx.array:
        return x + gate * residual


class DiTBlock(nn.Module):
    def __init__(self, dim: int, num_heads: int, ffn_dim: int, eps: float = 1e-6):
        super().__init__()
        self.dim = dim
        self.num_heads = num_heads
        self.ffn_dim = ffn_dim

        self.self_attn = SelfAttention(dim, num_heads, eps)
        self.cross_attn = CrossAttention(dim, num_heads, eps)

        self.norm1 = nn.LayerNorm(dim, eps=eps, affine=False)
        self.norm2 = nn.LayerNorm(dim, eps=eps, affine=False)
        self.norm3 = nn.LayerNorm(dim, eps=eps, affine=True)
        self.ffn = nn.Sequential(
            nn.Linear(dim, ffn_dim),
            nn.GELU(approx="tanh"),
            nn.Linear(ffn_dim, dim),
        )
        self.modulation = mx.random.normal((1, 6, dim)) / (dim**0.5)
        self.gate = GateModule()
        self._compiled_ffn = None

    def _get_compiled_ffn(self):
        if self._compiled_ffn is None:
            norm2 = self.norm2
            ffn = self.ffn
            gate_mod = self.gate

            @mx.compile
            def _ffn_chunk(xs, shift, scale, gate):
                return gate_mod(xs, gate, ffn(modulate(norm2(xs), shift, scale)))

            self._compiled_ffn = _ffn_chunk
        return self._compiled_ffn

    def __call__(
        self,
        x: mx.array,
        context: Optional[mx.array],
        t_mod: mx.array,
        freqs: mx.array,
        f: int,
        h: int,
        w: int,
        local_num: Optional[int] = None,
        topk: Optional[int] = None,
        train_img: bool = False,
        block_id: Optional[int] = None,
        kv_len: Optional[int] = None,
        is_full_block: bool = False,
        is_stream: bool = False,
        pre_cache_k: Optional[mx.array] = None,
        pre_cache_v: Optional[mx.array] = None,
        local_range: int = 9,
    ):
        mod = self.modulation.astype(t_mod.dtype) + t_mod
        shift_msa, scale_msa, gate_msa, shift_mlp, scale_mlp, gate_mlp = mx.split(mod, 6, axis=1)
        input_x = modulate(self.norm1(x), shift_msa, scale_msa)

        if is_stream:
            self_attn_output, self_attn_cache_k, self_attn_cache_v = self.self_attn(
                input_x,
                freqs,
                f,
                h,
                w,
                local_num,
                topk,
                train_img,
                block_id,
                kv_len=kv_len,
                is_full_block=is_full_block,
                is_stream=True,
                pre_cache_k=pre_cache_k,
                pre_cache_v=pre_cache_v,
                local_range=local_range,
            )
        else:
            self_attn_output = self.self_attn(
                input_x,
                freqs,
                f,
                h,
                w,
                local_num,
                topk,
                train_img,
                block_id,
                kv_len=kv_len,
                is_full_block=is_full_block,
                is_stream=False,
                pre_cache_k=pre_cache_k,
                pre_cache_v=pre_cache_v,
                local_range=local_range,
            )

        x = self.gate(x, gate_msa, self_attn_output)
        x = x + self.cross_attn(self.norm3(x), context, is_stream=is_stream)
        x = self._ffn_residual(x, shift_mlp, scale_mlp, gate_mlp)

        if is_stream:
            return x, self_attn_cache_k, self_attn_cache_v
        return x

    def _ffn_residual(
        self, x: mx.array, shift: mx.array, scale: mx.array, gate: mx.array
    ) -> mx.array:
        """x + gate * ffn(modulate(norm2(x))), over token chunks of bounded GEMM size (GitHub #216).

        The FFN is per token, so splitting the tokens (in multiples of 1024, which keeps MLX's
        GEMM results bit-identical) only shortens each launch.
        """
        ranges = launches.chunk_ranges(x.shape[1], 2.0 * self.dim * self.ffn_dim, multiple=1024)
        fn = self._get_compiled_ffn()
        parts = []
        for start, stop in ranges:
            xs = x if len(ranges) == 1 else x[:, start:stop]
            ys = fn(xs, shift, scale, gate)
            if len(ranges) > 1:
                launches.submit_launch(ys)
            parts.append(ys)
        return parts[0] if len(parts) == 1 else mx.concatenate(parts, axis=1)


class MLP(nn.Module):
    def __init__(self, in_dim: int, out_dim: int, has_pos_emb: bool = False):
        super().__init__()
        self.proj = nn.Sequential(
            nn.LayerNorm(in_dim),
            nn.Linear(in_dim, in_dim),
            nn.GELU(),
            nn.Linear(in_dim, out_dim),
            nn.LayerNorm(out_dim),
        )
        self.has_pos_emb = has_pos_emb
        if has_pos_emb:
            self.emb_pos = mx.zeros((1, 514, 1280))

    def __call__(self, x: mx.array) -> mx.array:
        if self.has_pos_emb:
            x = x + self.emb_pos.astype(x.dtype)
        return self.proj(x)


class Head(nn.Module):
    def __init__(self, dim: int, out_dim: int, patch_size: Tuple[int, int, int], eps: float):
        super().__init__()
        self.dim = dim
        self.patch_size = patch_size
        self.norm = nn.LayerNorm(dim, eps=eps, affine=False)
        self.head = nn.Linear(dim, out_dim * math.prod(patch_size))
        self.modulation = mx.random.normal((1, 2, dim)) / (dim**0.5)

    def __call__(self, x: mx.array, t_mod: mx.array) -> mx.array:
        mod = self.modulation.astype(t_mod.dtype) + t_mod
        shift, scale = mx.split(mod, 2, axis=1)
        return self.head(self.norm(x) * (1 + scale) + shift)
