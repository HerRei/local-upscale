"""Offline Steppe model loader and upscaler wrapper for AyVAE-2D Safetensors checkpoints.

Adapted from the MIT-licensed Steppe reference implementation by TensorForger.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace

import torch
from safetensors import safe_open
from safetensors.torch import load_file

from . import ayvae
from .ay_transformer import SteppeAyTransformer, load_ay_network
from .flux_transformer import SteppeFluxTransformer, parse_config
from .latent_spaces import LatentSpace, get_latent_space
from .sampling import UpscalerNetwork, UpscaleSettings, upscale_latents

FORMAT_KEY = "steppe.format"
FORMAT_VERSION = "1"
KIND_FLOW = "flow"
KIND_SINGLE_STEP = "single_step"
DEVELOPMENT_ARCHITECTURES = {
    "FluxUpscalerTransformer": ("flux_2", KIND_FLOW),
    "FluxStudentTransformer": ("flux_2", KIND_SINGLE_STEP),
}
RECOMMENDED_SAMPLERS = {"ayvae_v1": (6, 1.25), "flux_2": (30, 2.0)}


@dataclass(frozen=True)
class ModelInfo:
    name: str
    latent_space: str
    kind: str
    version: str | None
    config: dict
    source_latent_space: str = ""

    @property
    def is_translator(self) -> bool:
        return bool(self.source_latent_space)


def read_metadata(path: str) -> dict[str, str]:
    with safe_open(path, framework="pt") as file:
        return dict(file.metadata() or {})


def parse_model_info(path: str, metadata: dict[str, str]) -> ModelInfo | None:
    name = os.path.splitext(os.path.basename(path))[0]
    if FORMAT_KEY in metadata:
        return ModelInfo(
            name=metadata.get("steppe.name", name),
            latent_space=metadata["steppe.latent_space"],
            kind=metadata["steppe.kind"],
            version=metadata.get("steppe.version"),
            config=json.loads(metadata["steppe.model_config"]),
            source_latent_space=metadata.get("steppe.source_latent_space", ""),
        )
    vae = metadata.get("vae")
    if "model_config" in metadata:
        architecture = metadata.get("architecture")
        if architecture not in DEVELOPMENT_ARCHITECTURES:
            return None
        latent_space, kind = DEVELOPMENT_ARCHITECTURES[architecture]
        if vae != latent_space:
            return None
        return ModelInfo(
            name=name,
            latent_space=latent_space,
            kind=kind,
            version=None,
            config=json.loads(metadata["model_config"]),
        )
    return None


def make_release_metadata(info: ModelInfo, title: str, description: str) -> dict[str, str]:
    architecture = f"steppe-{info.latent_space.replace('_', '-')}/latent-upscaler"
    if info.is_translator:
        source = info.source_latent_space.replace("_", "-")
        architecture = f"steppe-{source}-to-{info.latent_space.replace('_', '-')}/latent-translator"
    metadata = {
        FORMAT_KEY: FORMAT_VERSION,
        "steppe.name": info.name,
        "steppe.latent_space": info.latent_space,
        "steppe.kind": info.kind,
        "steppe.version": info.version or "1.0",
        "steppe.model_config": json.dumps(info.config),
        "modelspec.sai_model_spec": "1.0.0",
        "modelspec.architecture": architecture,
        "modelspec.implementation": "https://github.com/TensorForger/ComfyUI-Steppe",
        "modelspec.title": title,
        "modelspec.description": description,
        "modelspec.author": "TensorForger",
        "modelspec.license": "MIT",
    }
    if info.is_translator:
        metadata["steppe.source_latent_space"] = info.source_latent_space
    return metadata


DEFAULT_UPSCALE_SETTINGS = UpscaleSettings()


class SteppeUpscaler:
    """Loaded Steppe model for 2x spatial upscaling of image VAE latents."""

    def __init__(self, model: UpscalerNetwork | SteppeAyTransformer, info: ModelInfo) -> None:
        self.model = model
        self.info = info
        self.latent_space: LatentSpace = get_latent_space(info.latent_space)

    @property
    def is_single_step(self) -> bool:
        return self.info.kind == KIND_SINGLE_STEP

    @property
    def supports_temporal(self) -> bool:
        return self.model.supports_temporal

    def resolve_settings(self, settings: UpscaleSettings) -> UpscaleSettings:
        steps, shift = RECOMMENDED_SAMPLERS[self.info.latent_space]
        return replace(
            settings,
            steps=steps if settings.steps is None else settings.steps,
            shift=shift if settings.shift is None else settings.shift,
            temporal=False,
        )

    def upscale(
        self,
        latents: torch.Tensor,
        settings: UpscaleSettings = DEFAULT_UPSCALE_SETTINGS,
        device: torch.device | str | None = None,
        on_pass: Callable[[], None] = lambda: None,
    ) -> torch.Tensor:
        device = torch.device(device) if device is not None else self.model.input_conv.weight.device
        image_layout = latents.ndim == 4
        if image_layout:
            latents = latents[:, :, None]
        settings = self.resolve_settings(settings)
        if isinstance(self.model, SteppeAyTransformer):
            if not settings.spatial:
                raise ValueError("AyVAE upscalers require spatial upscaling")
            result = self.model.run(latents, settings, device, on_pass)
            return result if image_layout else result[:, :, None]
        upscaled = upscale_latents(
            self.model, self.latent_space, latents, settings, device, on_pass
        )
        return upscaled[:, :, 0] if image_layout else upscaled


def build_model(info: ModelInfo) -> UpscalerNetwork:
    guided = info.kind == KIND_SINGLE_STEP
    if info.latent_space == "flux_2":
        return SteppeFluxTransformer(parse_config(info.config), guided=guided)
    raise ValueError(f"Unsupported Steppe latent space '{info.latent_space}'")


def load_upscaler_file(
    path: str,
    dtype: torch.dtype = torch.bfloat16,
    *,
    resolve_vae: Callable[[], str] | None = None,
    codec: ayvae.AyVAE | None = None,
) -> SteppeUpscaler:
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Missing local Steppe checkpoint: {path}")
    info = parse_model_info(path, read_metadata(path))
    if info is None:
        raise ValueError(f"{path} is not a Steppe model file (missing Steppe metadata)")
    if info.is_translator:
        raise ValueError(f"{path} is a Steppe latent translator, not an upscaler")
    if info.latent_space == "ayvae_v1":
        return SteppeUpscaler(
            load_ay_network(path, info, dtype, resolve_vae, codec=codec),
            info,
        )
    model = build_model(info).to(dtype)
    model.load_state_dict(load_file(path))
    model.eval().requires_grad_(False)
    return SteppeUpscaler(model, info)


__all__ = ["ModelInfo", "SteppeUpscaler", "load_upscaler_file", "make_release_metadata"]
