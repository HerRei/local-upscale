# Copyright (c) 2026 kandinskylab
# Copyright (c) 2026 gen-ai-team
# SPDX-License-Identifier: MIT
#
# Adapted from kandinsky-image-sr 1.1.1, src/kandinsky_image_sr/baked_transformer.py
# (https://github.com/kandinskylab/kandinsky-image-sr, commit 968896e3). Modified for LocalSR;
# NOTICE.md lists the changes. The Kandinsky 5 building blocks come from Diffusers (Apache-2.0).
"""The baked Kandinsky ImageSR 2.0 transformer: a text-free Kandinsky 5 DiT whose zero-text
conditioning and visual modulation are tables for 26 fixed timesteps."""

from __future__ import annotations

import os
from dataclasses import dataclass

import torch
import torch.nn as nn

if os.environ.get("LOCALSR_KANDINSKY_LAZY_DIFFUSERS", "1").strip() == "0":
    from diffusers.models.transformers.transformer_kandinsky import (  # noqa: F401
        Kandinsky5Attention,
        Kandinsky5FeedForward,
        Kandinsky5OutLayer,
        Kandinsky5RoPE3D,
        Kandinsky5VisualEmbeddings,
        fractal_flatten,
        fractal_unflatten,
    )


def _kandinsky_blocks():
    from diffusers.models.transformers import transformer_kandinsky as tk

    return tk


# The timesteps the released bundle baked its tables for (SOURCE.json, transformer/config.json).
BAKED_TIMESTEPS: tuple[float, ...] = (
    0.005,
    0.01,
    0.015,
    0.02,
    0.025,
    0.035,
    0.05,
    0.07,
    0.086,
    0.1,
    0.118,
    0.134,
    0.15,
    0.17,
    0.18,
    0.1885,
    0.207,
    0.21,
    0.2255,
    0.244,
    0.27,
    0.278,
    0.3,
    0.312,
    0.346,
    0.38,
)

# Tensors the release stores in FP32 and the model keeps there (upstream `_keep_in_fp32_modules`
# matched against the parts of a tensor's name).
FP32_NAME_PARTS: frozenset[str] = frozenset(
    {"modulation", "visual_modulation", "time_embed_table", "xattn_bias_table"}
)


@dataclass(frozen=True)
class TransformerConfig:
    """transformer/config.json of the pinned release; tests use smaller dimensions."""

    in_visual_dim: int = 16
    out_visual_dim: int = 16
    time_dim: int = 512
    patch_size: tuple[int, int, int] = (1, 2, 2)
    model_dim: int = 2560
    ff_dim: int = 10240
    num_visual_blocks: int = 50
    axes_dims: tuple[int, int, int] = (32, 48, 48)
    baked_timesteps: tuple[float, ...] = BAKED_TIMESTEPS
    baked_latent_size: int = 128

    @property
    def head_dim(self) -> int:
        return sum(self.axes_dims)


def keeps_fp32(name: str) -> bool:
    """Whether the tensor ``name`` stays in FP32 whatever the compute dtype."""
    return any(part in FP32_NAME_PARTS for part in name.split("."))


def baked_timestep_index(config: TransformerConfig, timestep: float) -> int:
    """Find the release's table row for a supported timestep."""
    for index, value in enumerate(config.baked_timesteps):
        if abs(float(value) - float(timestep)) <= 1e-6:
            return index
    raise ValueError(
        f"timestep {timestep} is not baked; available values: {list(config.baked_timesteps)}"
    )


class KandinskyImageSRBakedBlock(nn.Module):
    """Kandinsky 5 visual block with zero-text cross-attention replaced by a table."""

    def __init__(self, model_dim: int, ff_dim: int, head_dim: int, num_timesteps: int) -> None:
        super().__init__()
        tk = _kandinsky_blocks()
        self.register_buffer(
            "visual_modulation_table",
            torch.zeros(num_timesteps, 6 * model_dim, dtype=torch.bfloat16),
        )
        self.self_attention_norm = nn.LayerNorm(model_dim, elementwise_affine=False)
        self.self_attention = tk.Kandinsky5Attention(model_dim, head_dim)
        self.feed_forward_norm = nn.LayerNorm(model_dim, elementwise_affine=False)
        self.feed_forward = tk.Kandinsky5FeedForward(model_dim, ff_dim)
        self.register_buffer(
            "xattn_bias_table", torch.zeros(num_timesteps, model_dim, dtype=torch.float32)
        )

    def forward(
        self, visual_embed: torch.Tensor, rope: torch.Tensor, timestep_indices: torch.Tensor
    ) -> torch.Tensor:
        modulation = self.visual_modulation_table.index_select(0, timestep_indices).unsqueeze(1)
        self_attn_params, ff_params = modulation.chunk(2, dim=-1)

        shift, scale, gate = torch.chunk(self_attn_params, 3, dim=-1)
        visual_out = (
            self.self_attention_norm(visual_embed.float()) * (scale.float() + 1.0) + shift.float()
        ).type_as(visual_embed)
        visual_out = self.self_attention(visual_out, rotary_emb=rope, sparse_params=None)
        visual_embed = (visual_embed.float() + gate.float() * visual_out.float()).type_as(
            visual_embed
        )

        baked_bias = self.xattn_bias_table.index_select(0, timestep_indices).unsqueeze(1)
        visual_embed = (visual_embed.float() + baked_bias).type_as(visual_embed)

        shift, scale, gate = torch.chunk(ff_params, 3, dim=-1)
        visual_out = (
            self.feed_forward_norm(visual_embed.float()) * (scale.float() + 1.0) + shift.float()
        ).type_as(visual_embed)
        visual_out = self.feed_forward(visual_out)
        return (visual_embed.float() + gate.float() * visual_out.float()).type_as(visual_embed)


class KandinskyImageSRBakedTransformer(nn.Module):
    """Kandinsky 5 ImageSR DiT with zero-text conditioning baked for fixed timesteps.

    The text encoder, the time and pooled-text encoders and all visual cross-attention modules
    are absent: their deterministic zero-text outputs are the tables loaded with the weights.
    """

    def __init__(self, config: TransformerConfig) -> None:
        super().__init__()
        if not config.baked_timesteps:
            raise ValueError("baked_timesteps must not be empty")
        tk = _kandinsky_blocks()
        self.config = config
        self.visual_embeddings = tk.Kandinsky5VisualEmbeddings(
            config.in_visual_dim, config.model_dim, config.patch_size
        )
        self.visual_rope_embeddings = tk.Kandinsky5RoPE3D(config.axes_dims)
        self.visual_transformer_blocks = nn.ModuleList(
            [
                KandinskyImageSRBakedBlock(
                    config.model_dim,
                    config.ff_dim,
                    config.head_dim,
                    len(config.baked_timesteps),
                )
                for _ in range(config.num_visual_blocks)
            ]
        )
        self.out_layer = tk.Kandinsky5OutLayer(
            config.model_dim, config.time_dim, config.out_visual_dim, config.patch_size
        )
        self.register_buffer(
            "time_embed_table",
            torch.zeros(len(config.baked_timesteps), config.time_dim, dtype=torch.float32),
        )

    def timestep_index(self, timestep: float) -> int:
        """The table row of ``timestep``; a value the release did not bake is refused."""
        return baked_timestep_index(self.config, timestep)

    def forward(self, hidden_states: torch.Tensor, timestep_index: torch.Tensor) -> torch.Tensor:
        """Predict the flow for one latent tile.

        ``hidden_states`` is (1, 1, H, W, C) with H = W = ``baked_latent_size``;
        ``timestep_index`` a one-element long tensor on the same device.
        """
        size = self.config.baked_latent_size
        if tuple(hidden_states.shape[2:4]) != (size, size):
            raise ValueError(
                f"baked transformer expects {size}x{size} latents, "
                f"got {tuple(hidden_states.shape[2:4])}"
            )
        if hidden_states.shape[0] != 1:
            raise ValueError("The baked modulation bundle requires one tile per transformer call")
        device = hidden_states.device
        patch_t, patch_h, patch_w = self.config.patch_size
        _, duration, height, width, _ = hidden_states.shape
        visual_rope_pos = (
            torch.arange(duration // patch_t, device=device),
            torch.arange(height // patch_h, device=device),
            torch.arange(width // patch_w, device=device),
        )
        time_embed = self.time_embed_table.index_select(0, timestep_index)
        visual_embed = self.visual_embeddings(hidden_states)
        visual_shape = visual_embed.shape[:-1]
        visual_rope = self.visual_rope_embeddings(visual_shape, visual_rope_pos, (1.0, 1.0, 1.0))
        tk = _kandinsky_blocks()
        visual_embed, visual_rope = tk.fractal_flatten(
            visual_embed, visual_rope, visual_shape, block_mask=False
        )
        for block in self.visual_transformer_blocks:
            visual_embed = block(visual_embed, visual_rope, timestep_index)
        visual_embed = tk.fractal_unflatten(visual_embed, visual_shape, block_mask=False)
        return self.out_layer(visual_embed, None, time_embed)
