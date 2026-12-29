"""Row-banded image transformer base class shared by Steppe AyVAE-2D upscalers.

Adapted from the MIT-licensed Steppe reference implementation by TensorForger.
"""

from __future__ import annotations

import torch
import torch.nn as nn

from .flux_transformer import (
    WINDOW_SIZE,
    ConditioningEncoder,
    FluxTransformerConfig,
    SourceEncoder,
    TransformerBlock,
    activation_bytes,
    embed_tokens,
    project_output,
    shifted_window_mask,
)

SCALE = 2


class ImageTransformer(nn.Module):
    """Row-banded velocity predictor with a source grid at half the residual resolution."""

    def __init__(self, config: FluxTransformerConfig, source_channels: int, guided: bool) -> None:
        super().__init__()
        dim = config.width
        channels = len(config.residual_std)
        self.config = config
        self.guided = guided
        self.conditioning = ConditioningEncoder(config.condition_dim, guided)
        self.input_conv = nn.Conv2d(2 * channels, dim, 3, padding=1)
        self.source_encoder = SourceEncoder(
            config.source_encoder_width,
            dim,
            config.source_encoder_blocks,
            input_channels=source_channels,
        )
        self.blocks = nn.ModuleList(
            TransformerBlock(config, shift=index % 2 == 1) for index in range(config.depth)
        )
        self.output_modulation = nn.Sequential(nn.SiLU(), nn.Linear(config.condition_dim, 2 * dim))
        self.output_norm = nn.LayerNorm(dim, elementwise_affine=False, eps=1e-6)
        self.output = nn.Linear(dim, channels)

    @property
    def dtype(self) -> torch.dtype:
        return self.input_conv.weight.dtype

    def activation_bytes(self, height: int, width: int) -> int:
        return activation_bytes(self.config, self.dtype, height * width, self.guided)

    def embed(self, stacked: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
        return embed_tokens(self.input_conv, self.source_encoder, stacked, source)

    def forward(
        self,
        noisy_residual: torch.Tensor,
        sigmas: torch.Tensor,
        latents_source: torch.Tensor,
        latents_base: torch.Tensor,
        hff: torch.Tensor,
        hff_mask: torch.Tensor,
        guidance: torch.Tensor | None = None,
    ) -> torch.Tensor:
        height, width = noisy_residual.shape[2:]
        if (SCALE * latents_source.shape[2], SCALE * latents_source.shape[3]) != (height, width):
            raise ValueError("Expected target grid to be 2x source latent grid")
        condition = self.conditioning(sigmas, hff, hff_mask, guidance)
        stacked = torch.cat([noisy_residual, latents_base.to(noisy_residual.dtype)], dim=1)
        tokens = self.embed(stacked, latents_source.to(noisy_residual.dtype))
        del stacked
        shift_mask = shifted_window_mask(height, width, WINDOW_SIZE // 2, tokens.device)
        for block in self.blocks:
            tokens = block(tokens, condition, shift_mask)
        velocity = project_output(
            tokens, condition, self.output_modulation, self.output_norm, self.output
        )
        return velocity.permute(0, 3, 1, 2)
