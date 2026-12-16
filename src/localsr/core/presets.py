from collections.abc import Sequence, Set
from enum import StrEnum

from .model_catalog import (
    CatalogModel,
    ModelAvailability,
    ModelPurpose,
)


class Preset(StrEnum):
    FAST = "fast"
    BALANCED = "balanced"
    QUALITY = "quality"
    ULTRA = "ultra"


class PresetMode(StrEnum):
    QUICK_UPSCALE = "quick_upscale"
    BEST_UPSCALE = "best_upscale"
    QUICK_DENOISE = "quick_denoise"
    BEST_DENOISE = "best_denoise"
    COMBO = "combo"


class NoCompatibleModelError(ValueError):
    pass


def _purpose_match(model: CatalogModel, purpose: ModelPurpose | str) -> int:
    target = str(purpose).lower()
    model_purposes = [str(p).lower() for p in model.purposes]

    if target in model_purposes:
        return 2
    if target in ("illustration", "anime") and any(
        p in ("illustration", "anime") for p in model_purposes
    ):
        return 2
    if target in ("film", "old_video"):
        if target in model_purposes:
            return 2
        if "photo" in model_purposes or "general" in model_purposes:
            return 1
        return 0
    if target in ("deblur", "restoration") and any(
        p in ("deblur", "restoration") for p in model_purposes
    ):
        return 2
    if "general" in model_purposes:
        return 1
    return 0


def _rights_allow_preset(model: CatalogModel) -> bool:
    """Quick/Best never pick a checkpoint whose rights are unresolved or non-commercial.

    Labs status is a separate axis (validation), so a Labs model with verified
    rights stays eligible.
    """
    return model.commercial_use_status == "allowed"


def _mode_category(mode: Preset | PresetMode | str) -> str:
    val = str(mode.value if isinstance(mode, (Preset, PresetMode)) else mode).lower()
    if val in (Preset.FAST.value, PresetMode.QUICK_UPSCALE.value, PresetMode.QUICK_DENOISE.value):
        return "fast"
    if val in (Preset.BALANCED.value,):
        return "balanced"
    if val in (Preset.QUALITY.value,):
        return "quality"
    if val in (
        Preset.ULTRA.value,
        PresetMode.BEST_UPSCALE.value,
        PresetMode.BEST_DENOISE.value,
        PresetMode.COMBO.value,
    ):
        return "ultra"
    return "fast"


def _balanced_score(model: CatalogModel) -> float:
    quality_val = float(int(model.quality_tier))
    speed_val = float(int(model.speed_tier))
    speed_factor = getattr(model, "speed_factor", 0.5)
    mem_factor = float(model.memory_factor)
    return (quality_val * 2.0) + (speed_val * 1.5) + (speed_factor * 1.0) - (mem_factor * 0.8)


class HardwareTier(StrEnum):
    CPU = "cpu"
    NPU = "npu"
    IGPU_SMALL = "igpu_small"
    IGPU_LARGE = "igpu_large"
    DGPU = "dgpu"


def _npu_architecture_matches(architecture: str, supported: Set[str]) -> bool:
    if architecture in supported:
        return True
    if architecture == "RealESRGAN" and "ESRGAN" in supported:
        return True
    if architecture == "ESRGAN" and "RealESRGAN" in supported:
        return True
    return False


def _default_npu_architectures() -> frozenset[str]:
    from .onnx_runtime import NPU_ARCHITECTURES

    return NPU_ARCHITECTURES


def rank_models_for_preset(
    models: Sequence[CatalogModel],
    mode: Preset | PresetMode | str,
    *,
    purpose: ModelPurpose | str = ModelPurpose.PHOTO,
    output_scale: int | None = None,
    installed_model_ids: Set[str] = frozenset(),
    hardware_tier: HardwareTier | str | None = None,
    device_memory_bytes: int = 0,
    npu_architectures: Set[str] | None = None,
) -> tuple[CatalogModel, ...]:
    if output_scale is not None and output_scale < 1:
        raise ValueError("Output scale must be at least 1.")

    target_scale = output_scale
    if target_scale is None:
        p_lower = str(purpose).lower()
        target_scale = 1 if p_lower in ("deblur", "denoise", "restoration") else 4

    eligible = [
        model
        for model in models
        if model.availability == ModelAvailability.AVAILABLE
        and model.native_scale >= target_scale
        and _purpose_match(model, purpose) > 0
        and _rights_allow_preset(model)
        and model.preset_eligible
    ]
    tier = HardwareTier(str(hardware_tier).lower()) if hardware_tier is not None else None
    mem_gb = device_memory_bytes / (1024**3) if device_memory_bytes > 0 else 0.0
    if eligible and device_memory_bytes > 0:
        within_memory = [
            model
            for model in eligible
            if not model.vram_estimate_mb
            or model.vram_estimate_mb * 1024 * 1024 <= device_memory_bytes
        ]
        if within_memory:
            eligible = within_memory

    # On a selected NPU, rank native architectures first (Quick by speed, Best by quality).
    # Only fall back to the CPU-capped pool when no native candidate exists (SPEC §9).
    npu_cpu_fallback = False
    if tier == HardwareTier.NPU and eligible:
        supported_npu = (
            frozenset(npu_architectures)
            if npu_architectures is not None
            else _default_npu_architectures()
        )
        native = [
            model
            for model in eligible
            if _npu_architecture_matches(model.architecture, supported_npu)
        ]
        if native:
            eligible = native
        else:
            npu_cpu_fallback = True

    category = _mode_category(mode)
    if category == "fast":
        if tier == HardwareTier.DGPU and mem_gb >= 5.5 and target_scale > 1:
            fast_enough = [m for m in eligible if getattr(m, "speed_factor", 0.0) >= 0.85]
            if fast_enough:
                fast_enough.sort(
                    key=lambda model: (
                        -_purpose_match(model, purpose),
                        -int(model.quality_tier),
                        -int(model.speed_tier),
                        -getattr(model, "speed_factor", 0.0),
                        model.memory_factor,
                        -(model.model_id in installed_model_ids),
                        model.model_id,
                    )
                )
                return tuple(fast_enough)
        eligible.sort(
            key=lambda model: (
                -_purpose_match(model, purpose),
                -int(model.speed_tier),
                -getattr(model, "speed_factor", 0.0),
                model.memory_factor,
                model.size_bytes,
                -(model.model_id in installed_model_ids),
                -int(model.quality_tier),
                model.model_id,
            )
        )
    elif category == "balanced":
        eligible.sort(
            key=lambda model: (
                -_purpose_match(model, purpose),
                -_balanced_score(model),
                -(model.model_id in installed_model_ids),
                model.model_id,
            )
        )
    elif category == "quality":
        eligible.sort(
            key=lambda model: (
                -_purpose_match(model, purpose),
                -int(model.quality_tier),
                -getattr(model, "speed_factor", 0.0),
                -int(model.speed_tier),
                -(model.model_id in installed_model_ids),
                model.model_id,
            )
        )
    else:  # ultra / best
        cpu_capped = tier == HardwareTier.CPU or (tier == HardwareTier.NPU and npu_cpu_fallback)
        if cpu_capped and target_scale > 1:
            best_match = max((_purpose_match(m, purpose) for m in eligible), default=0)
            responsive = [
                m
                for m in eligible
                if _purpose_match(m, purpose) == best_match
                and getattr(m, "speed_factor", 0.0) >= 0.80
            ]
            if responsive:
                eligible = responsive
        elif cpu_capped and target_scale == 1:
            cpu_safe = [m for m in eligible if model_memory_safe_on_cpu(m)]
            if cpu_safe:
                eligible = cpu_safe
        eligible.sort(
            key=lambda model: (
                -_purpose_match(model, purpose),
                -int(model.quality_tier),
                -model.size_bytes,
                -int(model.speed_tier),
                -(model.model_id in installed_model_ids),
                model.model_id,
            )
        )
    return tuple(eligible)


def model_memory_safe_on_cpu(model: CatalogModel) -> bool:
    return float(model.memory_factor) <= 1.3


def select_model_for_preset(
    models: Sequence[CatalogModel],
    mode: Preset | PresetMode | str,
    **kwargs,
) -> CatalogModel:
    ranked = rank_models_for_preset(models, mode, **kwargs)
    if not ranked:
        raise NoCompatibleModelError("No compatible model is available for this preset.")
    return ranked[0]
