"""Image latent upscaling settings and sampling utilities for Steppe models.

Adapted from the MIT-licensed Steppe reference implementation by TensorForger.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

import torch
import torch.nn.functional as functional

from .flux_transformer import WINDOW_SIZE, SteppeFluxTransformer
from .latent_spaces import LatentSpace

UpscalerNetwork = SteppeFluxTransformer

NOISE_SCALE_SPATIAL = 1.0
STUDENT_SIGMA = 1.0


@dataclass(frozen=True)
class UpscaleSettings:
    """Sampling parameters for Steppe spatial latent upscalers."""

    spatial: bool = True
    temporal: bool = False
    hff: float | None = -1.0
    guidance: float = 1.0
    negative_hff: float | None = None
    steps: int | None = None
    shift: float | None = None
    noise_scale: float | None = None
    seed: int = 200
    temporal_window: int = 0
    temporal_context: int = 2


def shift_sigmas(sigmas: torch.Tensor, shift: float) -> torch.Tensor:
    return shift * sigmas / (1.0 + (shift - 1.0) * sigmas)


def hff_inputs(value: float | None, device: torch.device) -> tuple[torch.Tensor, torch.Tensor]:
    enabled = value is not None and value >= 0
    hff = torch.full((1,), float(value) if enabled else 0.0, device=device)
    hff_mask = torch.full((1,), enabled, dtype=torch.bool, device=device)
    return hff, hff_mask


def pad_to_window_grid(latents: torch.Tensor, spatial: bool) -> torch.Tensor:
    multiple = WINDOW_SIZE // 2 if spatial else WINDOW_SIZE
    pad_height = -latents.shape[3] % multiple
    pad_width = -latents.shape[4] % multiple
    if pad_height == 0 and pad_width == 0:
        return latents
    return functional.pad(latents, (0, pad_width, 0, pad_height, 0, 0), mode="replicate")


@torch.no_grad()
def sample_flow(
    model: UpscalerNetwork,
    latents_source: torch.Tensor,
    noise: torch.Tensor,
    settings: UpscaleSettings,
    on_pass: Callable[[], None],
) -> torch.Tensor:
    assert settings.steps is not None and settings.shift is not None
    device = latents_source.device
    dtype = model.dtype
    samples = noise.float()
    source = latents_source.to(dtype)
    sigmas = shift_sigmas(
        torch.linspace(1.0, 0.0, settings.steps + 1, device=device), settings.shift
    )
    positive_hff, positive_mask = hff_inputs(settings.hff, device)
    negative_hff, negative_mask = hff_inputs(settings.negative_hff, device)
    use_guidance = settings.guidance != 1.0 and not model.guided
    guidance = torch.full((1,), float(settings.guidance), device=device) if model.guided else None
    for current_sigma, next_sigma in zip(sigmas[:-1], sigmas[1:], strict=True):
        sigma_batch = current_sigma.expand(1)
        velocity = model(
            samples.to(dtype), sigma_batch, source, positive_hff, positive_mask, guidance
        ).float()
        on_pass()
        if use_guidance:
            negative_velocity = model(
                samples.to(dtype), sigma_batch, source, negative_hff, negative_mask
            ).float()
            velocity = negative_velocity + settings.guidance * (velocity - negative_velocity)
            on_pass()
        samples = samples + (next_sigma - current_sigma) * velocity
    return samples


@torch.no_grad()
def sample_single_step(
    model: UpscalerNetwork,
    latents_source: torch.Tensor,
    noise: torch.Tensor,
    settings: UpscaleSettings,
    on_pass: Callable[[], None],
) -> torch.Tensor:
    device = latents_source.device
    dtype = model.dtype
    hff, hff_mask = hff_inputs(settings.hff, device)
    guidance = torch.full((1,), float(settings.guidance), device=device)
    sigmas = torch.full((1,), STUDENT_SIGMA, device=device)
    velocity = model(noise.to(dtype), sigmas, latents_source.to(dtype), hff, hff_mask, guidance)
    on_pass()
    return noise.float() - velocity.float()


@torch.no_grad()
def upscale_latents(
    model: UpscalerNetwork,
    latent_space: LatentSpace,
    latents: torch.Tensor,
    settings: UpscaleSettings,
    device: torch.device,
    on_pass: Callable[[], None] = lambda: None,
) -> torch.Tensor:
    if latents.ndim != 5 or latents.shape[1] != latent_space.channels:
        raise ValueError(
            f"Expected {latent_space.display_name} latents [B, {latent_space.channels}, T, H, W], "
            f"got {tuple(latents.shape)}"
        )
    if settings.noise_scale is None:
        settings = replace(settings, noise_scale=NOISE_SCALE_SPATIAL)
    sampler = sample_single_step if model.guided else sample_flow
    results = []
    for index in range(latents.shape[0]):
        normalized = latent_space.normalize(latents[index : index + 1].to(device))
        frames, height, width = normalized.shape[2:]
        target_size = (frames, height * 2, width * 2)
        padded = pad_to_window_grid(normalized, settings.spatial)
        padded_target = (padded.shape[2], padded.shape[3] * 2, padded.shape[4] * 2)
        generator = torch.Generator().manual_seed(settings.seed + index)
        noise = torch.randn((1, padded.shape[1], *padded_target), generator=generator)
        noise = settings.noise_scale * noise.to(device)
        residual = sampler(model, padded, noise, settings, on_pass)
        upscaled = model.from_residual(residual, padded)[
            :, :, : target_size[0], : target_size[1], : target_size[2]
        ]
        results.append(latent_space.denormalize(upscaled).cpu())
    return torch.cat(results)
