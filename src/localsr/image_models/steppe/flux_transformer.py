"""Steppe spatial window-transformer building blocks for image latent upscaling.

Adapted from the MIT-licensed Steppe reference implementation by TensorForger.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import torch
import torch.nn as nn
import torch.nn.functional as functional

LATENT_CHANNELS = 32
WINDOW_SIZE = 8
FREQUENCY_DIM = 256
SIGMA_SCALE = 1000.0
HFF_SCALE = 1000.0
GUIDANCE_SCALE = 500.0
MAX_NORM_GROUPS = 32
TOKENS_PER_CHUNK = 16384
BAND_ACTIVATION_FACTOR = 3
SAMPLER_BYTES_PER_VALUE_SINGLE_STEP = 16
SAMPLER_BYTES_PER_VALUE_FLOW = 24


@dataclass(frozen=True)
class FluxTransformerConfig:
    width: int = 768
    depth: int = 18
    head_dim: int = 64
    mlp_hidden: int = 3072
    condition_dim: int = 512
    source_encoder_width: int = 512
    source_encoder_blocks: int = 2
    residual_std: tuple[float, ...] = (1.0,) * LATENT_CHANNELS

    def __post_init__(self) -> None:
        object.__setattr__(self, "residual_std", tuple(float(value) for value in self.residual_std))
        if len(self.residual_std) not in (LATENT_CHANNELS, 48):
            raise ValueError(f"Unsupported residual_std channel count: {len(self.residual_std)}")


UNSUPPORTED_CONFIG_DEFAULTS = {"base_mlp_hidden": 0}


def parse_config(values: dict) -> FluxTransformerConfig:
    values = dict(values)
    for key, default in UNSUPPORTED_CONFIG_DEFAULTS.items():
        value = values.pop(key, default)
        if value != default:
            raise ValueError(f"Model config {key}={value} is not supported by this Steppe version")
    return FluxTransformerConfig(**values)


def align_source(latents_source: torch.Tensor) -> torch.Tensor:
    return functional.interpolate(
        latents_source, scale_factor=2, mode="bilinear", align_corners=False
    )


def conv_rows(conv: nn.Conv2d, features: torch.Tensor, start: int, end: int) -> torch.Tensor:
    height = features.shape[2]
    rows = features[:, :, max(0, start - 1) : min(height, end + 1)]
    rows = functional.pad(rows, (0, 0, int(start == 0), int(end == height)))
    return functional.conv2d(rows, conv.weight, conv.bias, padding=(0, 1))


def make_group_norm(channels: int) -> nn.GroupNorm:
    groups = min(MAX_NORM_GROUPS, channels)
    while channels % groups != 0:
        groups -= 1
    return nn.GroupNorm(groups, channels, eps=1e-6)


def sinusoidal_embedding(values: torch.Tensor, scale: float) -> torch.Tensor:
    half_dim = FREQUENCY_DIM // 2
    frequencies = torch.exp(
        -math.log(10000.0)
        * torch.arange(half_dim, device=values.device, dtype=torch.float32)
        / half_dim
    )
    angles = values.float()[:, None] * scale * frequencies[None, :]
    return torch.cat([angles.sin(), angles.cos()], dim=1)


def make_projection(condition_dim: int) -> nn.Sequential:
    return nn.Sequential(
        nn.Linear(FREQUENCY_DIM, condition_dim),
        nn.SiLU(),
        nn.Linear(condition_dim, condition_dim),
    )


class ConditioningEncoder(nn.Module):
    """RMS-normalized sum of MLP embeddings for noise level, HFF, and guidance."""

    def __init__(self, condition_dim: int, guided: bool) -> None:
        super().__init__()
        self.sigma_projection = make_projection(condition_dim)
        self.hff_projection = make_projection(condition_dim)
        self.null_hff = nn.Parameter(torch.zeros(condition_dim))
        if guided:
            self.guidance_projection = make_projection(condition_dim)

    def forward(
        self,
        sigmas: torch.Tensor,
        hff: torch.Tensor,
        hff_mask: torch.Tensor,
        guidance: torch.Tensor | None = None,
    ) -> torch.Tensor:
        weight_dtype = self.sigma_projection[0].weight.dtype
        sigma_embedding = self.sigma_projection(
            sinusoidal_embedding(sigmas, SIGMA_SCALE).to(weight_dtype)
        )
        hff_embedding = self.hff_projection(sinusoidal_embedding(hff, HFF_SCALE).to(weight_dtype))
        hff_embedding = torch.where(
            hff_mask[:, None], hff_embedding, self.null_hff.to(hff_embedding.dtype)[None]
        )
        condition = sigma_embedding + hff_embedding
        if hasattr(self, "guidance_projection"):
            if guidance is None:
                raise ValueError("Single-step Steppe models require a guidance value")
            guidance_embedding = self.guidance_projection(
                sinusoidal_embedding(guidance - 1.0, GUIDANCE_SCALE).to(weight_dtype)
            )
            condition = condition + guidance_embedding
        return functional.rms_norm(condition, (condition.shape[-1],))


class PlainResidualBlock(nn.Module):
    def __init__(self, channels: int) -> None:
        super().__init__()
        self.norm_first = make_group_norm(channels)
        self.conv_first = nn.Conv2d(channels, channels, 3, padding=1)
        self.norm_second = make_group_norm(channels)
        self.conv_second = nn.Conv2d(channels, channels, 3, padding=1)

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        hidden = self.conv_first(functional.silu(self.norm_first(features)))
        return features + self.conv_second(functional.silu(self.norm_second(hidden)))


class SourceEncoder(nn.Module):
    """Learned 2x upsampling of source latents to the transformer width."""

    def __init__(
        self,
        channels: int,
        output_channels: int,
        num_blocks: int,
        input_channels: int = LATENT_CHANNELS,
    ) -> None:
        super().__init__()
        self.input_conv = nn.Conv2d(input_channels, channels, 3, padding=1)
        self.blocks = nn.Sequential(*(PlainResidualBlock(channels) for _ in range(num_blocks)))
        self.upsample_norm = make_group_norm(channels)
        self.upsample = nn.Conv2d(channels, 4 * channels, 3, padding=1)
        self.output = nn.Conv2d(channels, output_channels, 1)

    def forward(self, latents_source: torch.Tensor) -> torch.Tensor:
        features = self.blocks(self.input_conv(latents_source))
        features = functional.pixel_shuffle(
            self.upsample(functional.silu(self.upsample_norm(features))), 2
        )
        return self.output(features)

    def encode(self, latents_source: torch.Tensor) -> torch.Tensor:
        return functional.silu(self.upsample_norm(self.blocks(self.input_conv(latents_source))))

    def upsample_rows(self, activated: torch.Tensor, start: int, end: int) -> torch.Tensor:
        return self.output(
            functional.pixel_shuffle(conv_rows(self.upsample, activated, start, end), 2)
        )


def embed_tokens(
    input_conv: nn.Conv2d,
    source_encoder: SourceEncoder,
    stacked: torch.Tensor,
    source: torch.Tensor,
) -> torch.Tensor:
    count, _, height, width = stacked.shape
    activated = source_encoder.encode(source)
    tokens = stacked.new_empty(count, height, width, input_conv.out_channels)
    band_rows = rows_per_band(count, height, width)
    for start in range(0, height, band_rows):
        end = min(height, start + band_rows)
        features = conv_rows(input_conv, stacked, start, end)
        features += source_encoder.upsample_rows(activated, start // 2, end // 2)
        tokens[:, start:end] = features.permute(0, 2, 3, 1)
    return tokens


def project_output(
    tokens: torch.Tensor,
    condition: torch.Tensor,
    output_modulation: nn.Module,
    output_norm: nn.Module,
    output: nn.Linear,
) -> torch.Tensor:
    count, height, width, _ = tokens.shape
    shift, scale = output_modulation(condition)[:, None, None, :].chunk(2, dim=-1)
    velocity = tokens.new_empty(count, height, width, output.out_features)
    band_rows = rows_per_band(count, height, width)
    for start in range(0, height, band_rows):
        end = min(height, start + band_rows)
        velocity[:, start:end] = output(output_norm(tokens[:, start:end]) * (1 + scale) + shift)
    return velocity


def window_partition(tokens: torch.Tensor) -> torch.Tensor:
    count, height, width, dim = tokens.shape
    rows, columns = height // WINDOW_SIZE, width // WINDOW_SIZE
    tokens = tokens.reshape(count, rows, WINDOW_SIZE, columns, WINDOW_SIZE, dim).permute(
        0, 1, 3, 2, 4, 5
    )
    return tokens.reshape(count, rows * columns, WINDOW_SIZE * WINDOW_SIZE, dim)


def window_merge(windows: torch.Tensor, height: int, width: int) -> torch.Tensor:
    count, _, _, dim = windows.shape
    rows, columns = height // WINDOW_SIZE, width // WINDOW_SIZE
    windows = windows.reshape(count, rows, columns, WINDOW_SIZE, WINDOW_SIZE, dim).permute(
        0, 1, 3, 2, 4, 5
    )
    return windows.reshape(count, height, width, dim)


def shifted_window_mask(height: int, width: int, shift: int, device: torch.device) -> torch.Tensor:
    region = torch.zeros(height, width, device=device)
    label = 0
    for row_slice in (slice(0, -WINDOW_SIZE), slice(-WINDOW_SIZE, -shift), slice(-shift, None)):
        for column_slice in (
            slice(0, -WINDOW_SIZE),
            slice(-WINDOW_SIZE, -shift),
            slice(-shift, None),
        ):
            region[row_slice, column_slice] = label
            label += 1
    region_windows = window_partition(region[None, :, :, None])[0, :, :, 0]
    return region_windows[:, :, None] == region_windows[:, None, :]


def rows_per_band(count: int, height: int, width: int) -> int:
    window_rows = max(1, TOKENS_PER_CHUNK // (count * width * WINDOW_SIZE))
    return min(height, window_rows * WINDOW_SIZE)


def activation_bytes(
    config: FluxTransformerConfig, dtype: torch.dtype, tokens: int, guided: bool
) -> int:
    element_size = torch.finfo(dtype).bits // 8
    band = BAND_ACTIVATION_FACTOR * min(tokens, TOKENS_PER_CHUNK) * config.mlp_hidden
    sampler_bytes = SAMPLER_BYTES_PER_VALUE_SINGLE_STEP if guided else SAMPLER_BYTES_PER_VALUE_FLOW
    return element_size * (tokens * config.width + band) + sampler_bytes * tokens * len(
        config.residual_std
    )


class TransformerBlock(nn.Module):
    """DiT-style block with adaLN-zero modulation, shifted window attention, and depthwise-conv MLP."""

    def __init__(self, config: FluxTransformerConfig, shift: bool) -> None:
        super().__init__()
        dim = config.width
        self.head_dim = config.head_dim
        self.heads = dim // config.head_dim
        self.shift = WINDOW_SIZE // 2 if shift else 0
        self.modulation = nn.Sequential(nn.SiLU(), nn.Linear(config.condition_dim, 6 * dim))
        self.norm = nn.LayerNorm(dim, elementwise_affine=False, eps=1e-6)
        self.qkv = nn.Linear(dim, 3 * dim)
        self.attention_output = nn.Linear(dim, dim)
        self.query_norm = nn.RMSNorm(config.head_dim, eps=1e-6)
        self.key_norm = nn.RMSNorm(config.head_dim, eps=1e-6)
        self.relative_bias = nn.Parameter(torch.zeros(self.heads, (2 * WINDOW_SIZE - 1) ** 2))
        coordinates = torch.stack(
            torch.meshgrid(torch.arange(WINDOW_SIZE), torch.arange(WINDOW_SIZE), indexing="ij")
        ).flatten(1)
        relative = coordinates[:, :, None] - coordinates[:, None, :] + WINDOW_SIZE - 1
        self.register_buffer(
            "relative_index", relative[0] * (2 * WINDOW_SIZE - 1) + relative[1], persistent=False
        )
        self.feed_forward_input = nn.Linear(dim, config.mlp_hidden)
        self.feed_forward_conv = nn.Conv2d(
            config.mlp_hidden, config.mlp_hidden, 3, padding=1, groups=config.mlp_hidden
        )
        self.feed_forward_output = nn.Linear(config.mlp_hidden, dim)

    def _attention(self, tokens: torch.Tensor, shift_mask: torch.Tensor | None) -> torch.Tensor:
        count, height, width, dim = tokens.shape
        windows = window_partition(self.qkv(tokens))
        num_windows, window_tokens = windows.shape[1], windows.shape[2]
        qkv = windows.reshape(
            count * num_windows, window_tokens, 3, self.heads, self.head_dim
        ).permute(2, 0, 3, 1, 4)
        del windows
        qkv = torch.stack([self.query_norm(qkv[0]), self.key_norm(qkv[1]), qkv[2]])
        bias = self.relative_bias[:, self.relative_index].to(qkv.dtype)[None]
        if shift_mask is not None:
            bias = bias.masked_fill(~shift_mask[:, None], float("-inf"))
            bias = bias.expand(count, -1, -1, -1, -1).reshape(
                count * num_windows, self.heads, window_tokens, window_tokens
            )
        attended = functional.scaled_dot_product_attention(qkv[0], qkv[1], qkv[2], attn_mask=bias)
        del qkv
        attended = attended.permute(0, 2, 1, 3).reshape(count, num_windows, window_tokens, dim)
        return window_merge(self.attention_output(attended), height, width)

    def _feed_forward(self, tokens: torch.Tensor, crop: tuple[int, int] = (0, 0)) -> torch.Tensor:
        hidden = self.feed_forward_input(tokens).permute(0, 3, 1, 2)
        hidden = self.feed_forward_conv(hidden)
        hidden = hidden[:, :, crop[0] : hidden.shape[2] - crop[1]].permute(0, 2, 3, 1)
        return self.feed_forward_output(functional.gelu(hidden, approximate="tanh"))

    def forward(
        self, tokens: torch.Tensor, condition: torch.Tensor, shift_mask: torch.Tensor
    ) -> torch.Tensor:
        count, height, width, _ = tokens.shape
        modulation = self.modulation(condition)[:, None, None, :].chunk(6, dim=-1)
        shift_a, scale_a, gate_a, shift_f, scale_f, gate_f = modulation
        band_rows = rows_per_band(count, height, width)
        columns = width // WINDOW_SIZE
        for start in range(0, height, band_rows):
            end = min(height, start + band_rows)
            if self.shift:
                rows = (torch.arange(start, end, device=tokens.device) + self.shift) % height
                band = torch.roll(tokens.index_select(1, rows), -self.shift, dims=2)
                mask = shift_mask[start // WINDOW_SIZE * columns : end // WINDOW_SIZE * columns]
                attended = self._attention(self.norm(band) * (1 + scale_a) + shift_a, mask)
                tokens.index_add_(1, rows, gate_a * torch.roll(attended, self.shift, dims=2))
            else:
                band = tokens[:, start:end]
                attended = self._attention(self.norm(band) * (1 + scale_a) + shift_a, None)
                band += gate_a * attended
            del band, attended
        previous_row = None
        for start in range(0, height, band_rows):
            end = min(height, start + band_rows)
            halo_end = min(height, end + 1)
            band = tokens[:, start:halo_end]
            if previous_row is not None:
                band = torch.cat([previous_row, band], dim=1)
            crop = (int(previous_row is not None), halo_end - end)
            output = self._feed_forward(self.norm(band) * (1 + scale_f) + shift_f, crop)
            del band
            previous_row = tokens[:, end - 1 : end].clone() if end < height else None
            tokens[:, start:end] += gate_f * output
            del output
        return tokens


class SteppeFluxTransformer(nn.Module):
    """Velocity model of the residual flow on unpacked FLUX.2 latents (32 channels)."""

    supports_temporal = False

    def __init__(self, config: FluxTransformerConfig, guided: bool) -> None:
        super().__init__()
        dim = config.width
        self.config = config
        self.guided = guided
        self.conditioning = ConditioningEncoder(config.condition_dim, guided)
        self.input_conv = nn.Conv2d(2 * LATENT_CHANNELS, dim, 3, padding=1)
        self.source_encoder = SourceEncoder(
            config.source_encoder_width, dim, config.source_encoder_blocks
        )
        self.blocks = nn.ModuleList(
            TransformerBlock(config, shift=index % 2 == 1) for index in range(config.depth)
        )
        self.output_modulation = nn.Sequential(nn.SiLU(), nn.Linear(config.condition_dim, 2 * dim))
        self.output_norm = nn.LayerNorm(dim, elementwise_affine=False, eps=1e-6)
        self.output = nn.Linear(dim, LATENT_CHANNELS)

    @property
    def dtype(self) -> torch.dtype:
        return self.input_conv.weight.dtype

    def activation_bytes(self, num_frames: int, height: int, width: int) -> int:
        return activation_bytes(self.config, self.dtype, num_frames * height * width, self.guided)

    def from_residual(self, residual: torch.Tensor, latents_source: torch.Tensor) -> torch.Tensor:
        batch_size, channels, num_frames, height, width = latents_source.shape
        folded = (
            latents_source.float()
            .permute(0, 2, 1, 3, 4)
            .reshape(batch_size * num_frames, channels, height, width)
        )
        base = align_source(folded).reshape(batch_size, num_frames, channels, 2 * height, 2 * width)
        scale = torch.tensor(self.config.residual_std, device=residual.device, dtype=torch.float32)
        return base.permute(0, 2, 1, 3, 4) + scale[None, :, None, None, None] * residual.float()

    def forward(
        self,
        noisy_residual: torch.Tensor,
        sigmas: torch.Tensor,
        latents_source: torch.Tensor,
        hff: torch.Tensor,
        hff_mask: torch.Tensor,
        guidance: torch.Tensor | None = None,
    ) -> torch.Tensor:
        batch_size, channels, num_frames, height, width = noisy_residual.shape
        if latents_source.shape[2] != num_frames:
            raise ValueError("FLUX.2 models upscale spatially only")
        if (2 * latents_source.shape[3], 2 * latents_source.shape[4]) != (height, width):
            raise ValueError("Expected target grid to be 2x source latent grid")
        condition = self.conditioning(sigmas, hff, hff_mask, guidance).repeat_interleave(
            num_frames, dim=0
        )
        noisy = noisy_residual.permute(0, 2, 1, 3, 4).reshape(
            batch_size * num_frames, channels, height, width
        )
        source = latents_source.permute(0, 2, 1, 3, 4).reshape(
            batch_size * num_frames, channels, height // 2, width // 2
        )
        source = source.to(noisy.dtype)
        stacked = torch.cat([noisy, align_source(source)], dim=1)
        tokens = embed_tokens(self.input_conv, self.source_encoder, stacked, source)
        del stacked, noisy
        shift_mask = shifted_window_mask(height, width, WINDOW_SIZE // 2, tokens.device)
        for block in self.blocks:
            tokens = block(tokens, condition, shift_mask)
        velocity = project_output(
            tokens, condition, self.output_modulation, self.output_norm, self.output
        )
        return velocity.reshape(batch_size, num_frames, height, width, channels).permute(
            0, 4, 1, 2, 3
        )
