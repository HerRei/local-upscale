"""Kandinsky ImageSR's baked DiT on MLX. Tensor names match the Torch implementation."""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn
import numpy as np
import torch

from .transformer import TransformerConfig, baked_timestep_index

GROUP_SIZE = 32
ROTATION_SIZE = 256
WEIGHT_BITS = 8
# Leave unified memory for the Torch allocator, which also runs the VAE.
MLX_CACHE_LIMIT = 2 * 2**30


def rotate(values: mx.array) -> mx.array:
    """Apply an orthonormal Hadamard transform independently to each group of channels."""
    width = values.shape[-1]
    group = next((size for size in (ROTATION_SIZE, 64, GROUP_SIZE) if width % size == 0), None)
    if group is None:
        raise ValueError(f"Kandinsky ImageSR cannot rotate a linear with {width} input channels.")
    return mx.hadamard_transform(values.reshape(-1, group)).reshape(values.shape)


def quantize_linear(name: str, weight: mx.array) -> dict[str, mx.array]:
    """Fold the input rotation into the weight before affine MLX quantization."""
    packed, scales, offsets = mx.quantize(rotate(weight), group_size=GROUP_SIZE, bits=WEIGHT_BITS)
    return {
        f"{name}.weight": packed,
        f"{name}.scales": scales.astype(mx.float16),
        f"{name}.offsets": offsets.astype(mx.float16),
    }


def linear(
    x: mx.array, name: str, weights: dict[str, mx.array], *, rotated: mx.array | None = None
) -> mx.array:
    weight = weights[f"{name}.weight"]
    bias = weights.get(f"{name}.bias")
    if weight.dtype == mx.uint32:
        # Keep the quantizer coefficients and the rotation in FP16. Round to the
        # activation dtype after adding the bias, as with the dense projection.
        values = rotate(x.astype(mx.float16)) if rotated is None else rotated
        out = mx.quantized_matmul(
            values,
            weight,
            weights[f"{name}.scales"],
            weights[f"{name}.offsets"],
            group_size=GROUP_SIZE,
            bits=WEIGHT_BITS,
        )
        if bias is not None:
            out = out + bias.astype(out.dtype)
        return out.astype(x.dtype)
    if bias is None:
        return x @ weight.T
    return mx.addmm(bias, x, weight.T)


@lru_cache(maxsize=8)
def _rope(grid: tuple[int, int, int], axes: tuple[int, int, int]) -> tuple[mx.array, mx.array]:
    angles = []
    for axis, (length, dims) in enumerate(zip(grid, axes, strict=True)):
        pairs = dims // 2
        frequency = mx.exp(-math.log(10000.0) * mx.arange(pairs, dtype=mx.float32) / pairs)
        shape = [1, 1, 1, pairs]
        shape[axis] = length
        angle = mx.arange(length, dtype=mx.float32)[:, None] * frequency
        angles.append(mx.broadcast_to(angle.reshape(shape), (*grid, pairs)))
    angle = mx.concatenate(angles, axis=-1).reshape(-1, 1, sum(axes) // 2)
    cosine, sine = mx.cos(angle), mx.sin(angle)
    mx.eval(cosine, sine)
    return cosine, sine


def _apply_rope(x: mx.array, rope: tuple[mx.array, mx.array]) -> mx.array:
    pairs = x.astype(mx.float32).reshape(*x.shape[:-1], -1, 2)
    real, imag = pairs[..., 0], pairs[..., 1]
    cosine, sine = rope
    output = mx.stack((real * cosine - imag * sine, real * sine + imag * cosine), axis=-1)
    # Diffusers rounds rotated queries and keys through BF16 even for an FP16 DiT.
    return output.reshape(x.shape).astype(mx.bfloat16).astype(x.dtype)


def _modulate(x: mx.array, shift: mx.array, scale: mx.array) -> mx.array:
    norm = mx.fast.layer_norm(x.astype(mx.float32), None, None, 1e-5)
    return (norm * (1.0 + scale) + shift).astype(x.dtype)


class MLXDiT:
    """One-tile transformer with a fixed table row for the selected timestep."""

    def __init__(self, config: TransformerConfig, weights: dict[str, mx.array]) -> None:
        self.config = config
        self.weights = weights
        self.heads = config.model_dim // config.head_dim

    def _attention(self, x: mx.array, name: str, rope: tuple[mx.array, mx.array]) -> mx.array:
        rotated = (
            rotate(x.astype(mx.float16))
            if self.weights[f"{name}.to_query.weight"].dtype == mx.uint32
            else None
        )
        query, key, value = (
            linear(x, f"{name}.to_{projection}", self.weights, rotated=rotated).reshape(
                1, -1, self.heads, self.config.head_dim
            )
            for projection in ("query", "key", "value")
        )
        query, key = (
            _apply_rope(
                mx.fast.rms_norm(
                    values.astype(mx.float32),
                    self.weights[f"{name}.{kind}_norm.weight"],
                    mx.finfo(mx.float32).eps,
                ).astype(x.dtype),
                rope,
            ).transpose(0, 2, 1, 3)
            for values, kind in ((query, "query"), (key, "key"))
        )
        # Keep activation rounding outside the FP16 attention kernel.
        attention_dtype = mx.float16 if x.dtype == mx.bfloat16 else x.dtype
        out = mx.fast.scaled_dot_product_attention(
            query.astype(attention_dtype),
            key.astype(attention_dtype),
            value.transpose(0, 2, 1, 3).astype(attention_dtype),
            scale=self.config.head_dim**-0.5,
        ).astype(x.dtype)
        return linear(out.transpose(0, 2, 1, 3).reshape(x.shape), f"{name}.out_layer", self.weights)

    def _block(
        self, x: mx.array, name: str, index: int, rope: tuple[mx.array, mx.array]
    ) -> mx.array:
        shift, scale, gate, ff_shift, ff_scale, ff_gate = mx.split(
            self.weights[f"{name}.visual_modulation_table"][index].astype(mx.float32), 6
        )
        attended = self._attention(_modulate(x, shift, scale), f"{name}.self_attention", rope)
        x = (x.astype(mx.float32) + gate * attended.astype(mx.float32)).astype(x.dtype)
        x = (x.astype(mx.float32) + self.weights[f"{name}.xattn_bias_table"][index]).astype(x.dtype)

        ff = linear(_modulate(x, ff_shift, ff_scale), f"{name}.feed_forward.in_layer", self.weights)
        ff = linear(nn.gelu(ff), f"{name}.feed_forward.out_layer", self.weights)
        return (x.astype(mx.float32) + ff_gate * ff.astype(mx.float32)).astype(x.dtype)

    def __call__(self, latent: mx.array, index: int, *, consume_weights: bool = False) -> mx.array:
        size = self.config.baked_latent_size
        if latent.shape[0] != 1 or latent.shape[2:4] != (size, size):
            raise ValueError(f"The baked transformer expects one tile of {size}x{size} latents.")
        _, duration, height, width, channels = latent.shape
        pt, ph, pw = self.config.patch_size
        t, h, w = duration // pt, height // ph, width // pw
        x = latent.reshape(1, t, pt, h, ph, w, pw, channels).transpose(0, 1, 3, 5, 2, 4, 6, 7)
        x = linear(x.reshape(1, t * h * w, -1), "visual_embeddings.in_layer", self.weights)
        rope = _rope((t, h, w), self.config.axes_dims)
        for block in range(self.config.num_visual_blocks):
            name = f"visual_transformer_blocks.{block}"
            x = self._block(x, name, index, rope)
            # Bound the live activation graph to one block on shared-memory Macs.
            mx.eval(x)
            if consume_weights:
                prefix = f"{name}."
                for key in tuple(self.weights):
                    if key.startswith(prefix):
                        del self.weights[key]

        time = self.weights["time_embed_table"][index : index + 1]
        shift, scale = mx.split(
            linear(nn.silu(time), "out_layer.modulation.out_layer", self.weights), 2, axis=-1
        )
        out = linear(_modulate(x, shift, scale), "out_layer.out_layer", self.weights)
        out = out.reshape(1, t, h, w, self.config.out_visual_dim, pt, ph, pw)
        return out.transpose(0, 1, 5, 2, 6, 3, 7, 4).reshape(1, duration, height, width, -1)


class TorchMLXDiT(torch.nn.Module):
    """Adapter for the existing Torch VAE and tile loop."""

    def __init__(self, config: TransformerConfig, cache: Path) -> None:
        super().__init__()
        self.config = config
        self.cache = cache

    def timestep_index(self, timestep: float) -> int:
        return baked_timestep_index(self.config, timestep)

    def model(self, latent: mx.array, index: int) -> mx.array:
        # Schedule lazy reads on the thread that evaluates them. Each block's
        # weights can go back to the allocator as soon as its output is ready.
        weights = mx.load(str(self.cache))
        from .flash import FlashConfig

        if isinstance(self.config, FlashConfig):
            from .mlx_flash import MLXFlashDiT

            return MLXFlashDiT(self.config, weights)(latent, index, consume_weights=True)
        return MLXDiT(self.config, weights)(latent, index, consume_weights=True)

    def forward(self, latent: torch.Tensor, index: torch.Tensor) -> torch.Tensor:
        dtype = mx.float16 if latent.dtype == torch.float16 else mx.bfloat16
        previous_limit = mx.set_cache_limit(MLX_CACHE_LIMIT)
        if previous_limit < MLX_CACHE_LIMIT:
            mx.set_cache_limit(previous_limit)
        try:
            with mx.stream(mx.gpu):
                result = self.model(
                    mx.array(latent.detach().cpu().float().numpy()).astype(dtype), int(index.item())
                ).astype(mx.float32)
                output = np.array(result)
            if not np.isfinite(output).all():
                raise RuntimeError("Kandinsky ImageSR MLX produced non-finite values.")
            return torch.from_numpy(output).to(device=latent.device, dtype=latent.dtype)
        finally:
            mx.clear_cache()
            mx.set_cache_limit(previous_limit)
