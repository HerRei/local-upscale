"""Image latent spaces supported by the offline Steppe AyVAE-2D runtime.

Adapted from the MIT-licensed Steppe reference implementation by TensorForger.
"""

from __future__ import annotations

from dataclasses import dataclass

import torch


@dataclass(frozen=True)
class LatentSpace:
    name: str
    display_name: str
    channels: int
    mean: tuple[float, ...]
    std: tuple[float, ...]
    temporal_compression: int | None
    patch_size: int = 1
    video: bool = False
    compatible_models: str = ""
    spatial_compression: int = 8

    @property
    def model_channels(self) -> int:
        return self.channels // (self.patch_size * self.patch_size)

    def statistics(self, device: torch.device) -> tuple[torch.Tensor, torch.Tensor]:
        mean = torch.tensor(self.mean, device=device)[None, :, None, None, None]
        std = torch.tensor(self.std, device=device)[None, :, None, None, None]
        return mean, std

    def unpack(self, latents: torch.Tensor) -> torch.Tensor:
        patch = self.patch_size
        if patch == 1:
            return latents
        batch_size, channels, frames, height, width = latents.shape
        latents = latents.reshape(
            batch_size, channels // (patch * patch), patch, patch, frames, height, width
        )
        latents = latents.permute(0, 1, 4, 5, 2, 6, 3)
        return latents.reshape(
            batch_size, channels // (patch * patch), frames, height * patch, width * patch
        )

    def pack(self, latents: torch.Tensor) -> torch.Tensor:
        patch = self.patch_size
        if patch == 1:
            return latents
        batch_size, channels, frames, height, width = latents.shape
        latents = latents.reshape(
            batch_size, channels, frames, height // patch, patch, width // patch, patch
        )
        latents = latents.permute(0, 1, 4, 6, 2, 3, 5)
        return latents.reshape(
            batch_size, channels * patch * patch, frames, height // patch, width // patch
        )

    def normalize(self, latents: torch.Tensor) -> torch.Tensor:
        latents = self.unpack(latents.float())
        if not self.mean:
            return latents
        mean, std = self.statistics(latents.device)
        return (latents - mean) / std

    def denormalize(self, latents: torch.Tensor) -> torch.Tensor:
        latents = latents.float()
        if self.mean:
            mean, std = self.statistics(latents.device)
            latents = latents * std + mean
        return self.pack(latents)


AYVAE = LatentSpace(
    name="ayvae_v1",
    display_name="AyVAE-2D",
    channels=48,
    mean=(),
    std=(),
    temporal_compression=1,
    video=False,
    compatible_models="AyVAE-2D",
)

FLUX_2 = LatentSpace(
    name="flux_2",
    display_name="FLUX.2 VAE",
    channels=128,
    mean=(),
    std=(),
    temporal_compression=1,
    patch_size=2,
    video=False,
    compatible_models="FLUX.2",
)

LATENT_SPACES: dict[str, LatentSpace] = {space.name: space for space in (AYVAE, FLUX_2)}


def get_latent_space(name: str) -> LatentSpace:
    if name not in LATENT_SPACES:
        raise ValueError(f"Unknown latent space '{name}', supported: {', '.join(LATENT_SPACES)}")
    return LATENT_SPACES[name]
