"""Steppe image flows in AyVAE's training space, with public ayvae_v1 codes at both boundaries.

Adapted from the MIT-licensed Steppe AyVAE-2D reference implementation by TensorForger.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

import torch
import torch.nn.functional as functional
from safetensors.torch import load_file

from . import ayvae
from .flux_transformer import WINDOW_SIZE, align_source, parse_config, rows_per_band
from .latent_spaces import get_latent_space
from .sampling import UpscaleSettings, hff_inputs, shift_sigmas
from .translator_transformer import ImageTransformer

if TYPE_CHECKING:
    from .model import ModelInfo

CORRECTION = 0.55


def reference_path(path: str | Path) -> str:
    """Require an explicit local companion `ayvae_2d.safetensors` beside the transformer file."""
    folder = Path(path).parent
    for directory in (folder, folder.parent / "AyVAE-2D", folder.parent / "vae"):
        candidate = directory / "ayvae_2d.safetensors"
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError(
        f"Missing verified local companion AyVAE-2D checkpoint (ayvae_2d.safetensors) for {path}."
    )


class SteppeAyTransformer(ImageTransformer):
    """Row-banded AyVAE-2D residual velocity network."""

    supports_temporal = False

    def __init__(self, info: ModelInfo) -> None:
        config = parse_config(info.config)
        self.translate = info.is_translator
        self.single_step = info.kind == "single_step"
        self.source = get_latent_space(info.source_latent_space or info.latent_space)
        self.flux = self.source.name == "flux_2"
        channels = 48 if self.source.name == "ayvae_v1" else 32
        if len(config.residual_std) != channels:
            raise ValueError(f"Expected {channels} output channels for {info.name}")
        packed = self.translate and self.source.spatial_compression == 8
        source_channels = self.source.model_channels * (4 if packed else 1)
        super().__init__(config, source_channels, guided=self.single_step and not self.translate)
        self.stats = torch.nn.Module()
        for key in (
            "center",
            "scale",
            "std" if self.translate else "residual",
            "rgb_center",
            "rgb_scale",
        ):
            self.stats.register_buffer(
                key, torch.empty(1, 32 if key.startswith("rgb") else channels, 1, 1)
            )
        if self.translate:
            outputs = channels if self.flux else channels * 4
            inputs = 32 if self.flux else source_channels
            self.stats.register_buffer("kernel", torch.empty(outputs, inputs, 3, 3))
            self.stats.register_buffer("bias", torch.empty(outputs))
        self.codec: ayvae.AyVAE | None = None

    def embed(self, stacked: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
        count, _, height, width = stacked.shape
        if rows_per_band(count, height, width) == height:
            features = self.input_conv(stacked) + self.source_encoder(source)
            return features.permute(0, 2, 3, 1).contiguous()
        return super().embed(stacked, source)

    def load_reference(self, path: str | Path) -> None:
        resolved = Path(path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Missing local AyVAE-2D checkpoint: {resolved}")
        info = ayvae.read_metadata(str(resolved))
        with torch.device("meta"):
            encoder = ayvae.AyVAEEncoder(alpha_only=True)
        weights = {
            k.removeprefix("encoder."): v
            for k, v in load_file(str(resolved)).items()
            if k.startswith("encoder.alpha.")
        }
        encoder.load_state_dict(weights, assign=True)
        self.encoder = encoder.to(dtype=self.dtype, memory_format=torch.channels_last)
        self.codec = ayvae.AyVAE({"encoder": self.encoder}, info)

    def activation_bytes(self, *shape: int) -> int:
        height, width = shape[-2:]
        estimate = (
            super().activation_bytes(height, width) + height * width * self.output.out_features * 16
        )
        return max(estimate, 512 * 2**20 if self.output.out_features == 48 else 0)

    def opaque(self, codes: torch.Tensor) -> torch.Tensor:
        assert self.codec is not None
        height, width = codes.shape[-2:]
        return self.codec.opaque_region(height, width, 0, height, 0, width, codes.device)

    def standardize(self, codes: torch.Tensor) -> torch.Tensor:
        assert self.codec is not None
        rgb = codes[:, :32] * self.stats.rgb_scale + self.stats.rgb_center
        alpha = codes[:, 32:] * self.codec.alpha_scale.to(codes.device) + self.opaque(codes)
        return (torch.cat((rgb, alpha), 1) - self.stats.center) / self.stats.scale

    def public_codes(self, raw: torch.Tensor, opaque: bool) -> torch.Tensor:
        assert self.codec is not None
        rgb = (raw[:, :32] - self.stats.rgb_center) / self.stats.rgb_scale
        if opaque or raw.shape[1] == 32:
            return functional.pad(rgb, (0, 0, 0, 0, 0, 16))
        alpha = (raw[:, 32:] - self.opaque(raw)) / self.codec.alpha_scale.to(raw.device)
        return torch.cat((rgb, alpha), 1)

    def prepare(self, codes: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor, int, int]:
        factor = self.source.spatial_compression // 8 if self.translate else 2
        height, width = (n * factor for n in codes.shape[-2:])
        if not self.translate:
            codes = self.standardize(codes)
        bottom, right = (-n % WINDOW_SIZE // factor for n in (height, width))
        if bottom or right:
            codes = functional.pad(codes, (0, right, 0, bottom), mode="replicate")
        if not self.translate:
            return codes, align_source(codes), height, width
        source = functional.pixel_unshuffle(codes, 2) if factor == 1 else codes
        base = functional.conv2d(
            codes if self.flux else source, self.stats.kernel, self.stats.bias, padding=1
        )
        return source, base if self.flux else functional.pixel_shuffle(base, 2), height, width

    def sample(
        self,
        source: torch.Tensor,
        base: torch.Tensor,
        noise: torch.Tensor,
        settings: UpscaleSettings,
        on_pass: Callable[[], None],
    ) -> torch.Tensor:
        assert settings.steps is not None and settings.shift is not None
        device = source.device
        times = torch.linspace(1, 0, (1 if self.single_step else settings.steps) + 1, device=device)
        times = shift_sigmas(times, settings.shift)
        positive = hff_inputs(settings.hff, device)
        negative = hff_inputs(settings.negative_hff, device)
        guidance = times.new_full((1,), settings.guidance) if self.guided else None
        source = source.to(self.dtype)
        condition = base.to(self.dtype) if self.translate else align_source(source)
        residual = noise
        previous = None
        previous_delta = None
        for time_step, delta in zip(times[:-1], times.diff(), strict=True):
            args = (residual.to(self.dtype), time_step.expand(1), source, condition)
            mixed = self.translate and device.type == "cuda" and self.dtype == torch.bfloat16
            with torch.autocast("cuda", dtype=torch.bfloat16) if mixed else nullcontext():
                velocity = self(*args, *positive, guidance).float()
                on_pass()
                if not self.single_step and settings.guidance != 1:
                    unconditional = self(*args, *negative).float()
                    velocity = unconditional + settings.guidance * (velocity - unconditional)
                    on_pass()
            update = (
                velocity
                if previous is None or previous_delta is None
                else velocity + CORRECTION * (delta / previous_delta) * (velocity - previous)
            )
            residual = residual + delta * update
            previous, previous_delta = velocity, delta
        if self.translate:
            return (base + self.stats.std * residual) * self.stats.scale + self.stats.center
        return base * self.stats.scale + self.stats.center + residual * self.stats.residual

    @torch.no_grad()
    def run_single_with_noise(
        self,
        codes_cpu_or_dev: torch.Tensor,
        noise_cpu: torch.Tensor,
        settings: UpscaleSettings,
        device: torch.device,
        on_pass: Callable[[], None],
        *,
        force_opaque: bool | None = None,
    ) -> torch.Tensor:
        """Upscale a single [1, 48, h, w] latent tile using an explicit pre-drawn noise slice."""
        codes = codes_cpu_or_dev.to(device=device, dtype=torch.float32)
        opaque = (
            force_opaque
            if force_opaque is not None
            else (not self.translate and not bool(codes[:, 32:].any()))
        )
        source, base, height, width = self.prepare(codes)
        pad_h, pad_w = base.shape[-2:]
        if noise_cpu.shape[-2] < pad_h or noise_cpu.shape[-1] < pad_w:
            noise_padded = functional.pad(
                noise_cpu,
                (0, max(0, pad_w - noise_cpu.shape[-1]), 0, max(0, pad_h - noise_cpu.shape[-2])),
                mode="replicate",
            )
        else:
            noise_padded = noise_cpu[:, :, :pad_h, :pad_w]
        noise = noise_padded.to(device=device, dtype=torch.float32)
        if settings.noise_scale is not None:
            noise = noise * float(settings.noise_scale)
        if self.translate:
            noise[:, 32:] = 0
        raw = self.sample(source, base, noise, settings, on_pass)
        return self.public_codes(raw[:, :, :height, :width], opaque).cpu()

    @torch.no_grad()
    def run(
        self,
        latents: torch.Tensor,
        settings: UpscaleSettings,
        device: torch.device,
        on_pass: Callable[[], None],
    ) -> torch.Tensor:
        if latents.ndim != 5 or latents.shape[1:3] != (self.source.channels, 1):
            raise ValueError(
                f"Expected single-frame {self.source.display_name} latents, got {tuple(latents.shape)}"
            )
        results = []
        for index, image in enumerate(latents.split(1)):
            codes = self.source.normalize(image.to(device))[:, :, 0]
            opaque = not self.translate and not bool(codes[:, 32:].any())
            source, base, height, width = self.prepare(codes)
            generator = torch.Generator().manual_seed(settings.seed + index)
            noise = torch.randn(base.shape, generator=generator).to(device)
            if settings.noise_scale is not None:
                noise.mul_(settings.noise_scale)
            if self.translate:
                noise[:, 32:] = 0
            raw = self.sample(source, base, noise, settings, on_pass)
            results.append(self.public_codes(raw[:, :, :height, :width], opaque).cpu())
        return torch.cat(results)


def load_ay_network(
    path: str,
    info: ModelInfo,
    dtype: torch.dtype,
    resolve_vae: Callable[[], str] | None = None,
    *,
    codec: ayvae.AyVAE | None = None,
) -> SteppeAyTransformer:
    model = SteppeAyTransformer(info).to(dtype=dtype, memory_format=torch.channels_last)
    model.stats.float()
    model.load_state_dict(load_file(path))
    if model.output.out_features == 48:
        if codec is not None:
            model.codec = codec
        else:
            vae_file = resolve_vae() if resolve_vae is not None else reference_path(path)
            model.load_reference(vae_file)
    return model.requires_grad_(False).eval()
