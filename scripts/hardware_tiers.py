#!/usr/bin/env python3
"""Audit LocalSR's hardware-tier behaviour across all catalog models and backends.

Drives LocalSR's real admission, memory-planning and preset-ranking functions with
simulated hardware profiles (discrete GPU VRAM, Apple unified memory, CPU-only RAM,
across CUDA, ROCm, Apple MPS/MLX/Core ML, DirectML, Intel XPU, OpenVINO GPU/NPU and
CPU) and mirrors the desktop UI's fit labels, recommendations and cold-start speed
estimates so every discrepancy and stale requirement string surfaces automatically.

Examples:
    PYTHONPATH=src .venv/bin/python scripts/hardware_tiers.py --format md
    PYTHONPATH=src .venv/bin/python scripts/hardware_tiers.py --format csv --output matrix.csv
    PYTHONPATH=src .venv/bin/python scripts/hardware_tiers.py --check
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from localsr.core import dereflect, edit_memory, kandinsky_sr, lowlight, vosr_sr  # noqa: E402
from localsr.core.coreml_runtime import coreml_units_for_checkpoint  # noqa: E402
from localsr.core.hardware import _recommended_tiles  # noqa: E402
from localsr.core.image_edit import (  # noqa: E402
    edit_catalog,
    plan_or_suggest_alternative,
    speed_addon,
    step_models,
)
from localsr.core.inference import (  # noqa: E402
    CPU_ONLY_ON_OTHER_BACKENDS,
    gpu_memory_headroom,
    mps_memory_fraction,
)
from localsr.core.model_catalog import (  # noqa: E402
    AUDIO_MODEL_CATALOG,
    INTERPOLATION_MODEL_CATALOG,
    MODEL_CATALOG,
    PHOTO_MODEL_CATALOG,
    VIDEO_MODEL_CATALOG,
    CatalogModel,
    CatalogPhotoModel,
    CatalogVideoModel,
    ModelPurpose,
)
from localsr.core.onnx_runtime import NPU_ARCHITECTURES  # noqa: E402
from localsr.core.presets import (  # noqa: E402
    HardwareTier,
    PresetMode,
    rank_models_for_preset,
)
from localsr.core.video_memory import seed_memory_plan  # noqa: E402
from localsr.video_models.flashvsr.engine import (  # noqa: E402
    BUDGET_FRACTION as FLASHVSR_MPS_FRACTION,
)
from localsr.video_models.flashvsr.engine import (  # noqa: E402
    DISCRETE_BUDGET_FRACTION as FLASHVSR_DISCRETE_FRACTION,
)
from localsr.video_models.flashvsr.engine import plan_tiles as flashvsr_plan_tiles  # noqa: E402
from localsr.video_models.kandinsky_vsr import plans as kvsr_plans  # noqa: E402
from localsr.video_models.rife.engine import torch_device_for as rife_device_for  # noqa: E402

GIB = 1024**3
MIB = 1024**2

DISCRETE_VRAM_TIERS_GB = (2, 3, 4, 6, 8, 10, 11, 12, 16, 20, 22, 24)
DISCRETE_RAM_TIERS_GB = (8, 16, 32)
APPLE_UNIFIED_TIERS_GB = (8, 16, 18, 24, 32, 36, 48, 64)
CPU_RAM_TIERS_GB = (8, 16, 32, 64)

# Desktop UI mirrors (desktop/src/lib/modelTime.ts, editing.ts, fixRows.ts, neuralEngine.ts).
M1_PRO_MPS_S_PER_OUTPUT_MP = 0.8337
M1_PRO_COREML_S_PER_OUTPUT_MP = 0.3878
LOWLIGHT_CPU_MEMORY_BYTES = (3.67e9 * 1.333) / 0.5
HEAVY_SHARE = 2.0 / 3.0
MAC_DEFAULT_EDIT_SHARE = 0.35
FIXED_RUN_M1_PRO_SECONDS: dict[str, float] = {
    "ddcolor_modelscope": 14.3,
    "birefnet_general": 25.3,
    "migan": 2.2,
    "cidnet_lowlight": 6.8,
    "localsr_faces_x1": 1.2,
    "face_landmarker_bundle": 0.4,
    "ppocrv4_text_detector": 0.5,
    "localsr_diagnosis_v2": 0.4,
}
FALLBACK_RELATIVE_TIME: dict[str, float] = {
    "nafnet_reds_deblur": 6.9,
}
EDIT_FAMILY_ORDER = (
    "qwen-image-edit-2511",
    "flux2-klein-4b",
    "mage-flow-edit-turbo",
    "flux-3-image-klein",
    "kandinsky-5-i2i-lite",
)
NEURAL_ENGINE_ARCHS = frozenset({"SPAN", "ESRGAN", "RealESRGAN", "FBCNN", "PULSE"})


@dataclass(frozen=True)
class MachineProfile:
    """Simulated hardware snapshot matching hardware.get_capability_report()."""

    machine_id: str
    backend: str  # cuda, rocm, mps, directml, xpu, openvino, npu, cpu
    device_id: str  # cuda:0, mps, directml:0, xpu:0, openvino:GPU.0, openvino:NPU, cpu
    device_name: str
    vram_gb: float  # Nominal VRAM for discrete GPUs, recommended Metal working set for MPS, RAM for CPU/iGPU
    free_vram_gb: float
    ram_gb: int
    free_ram_gb: float
    unified: bool
    is_integrated: bool
    neural_engine: bool = False
    has_mlx: bool = False
    has_torch_25: bool = True
    has_diffusers_42: bool = True

    @property
    def total_memory_bytes(self) -> int:
        return int(round(self.vram_gb * GIB))

    @property
    def free_memory_bytes(self) -> int:
        return int(round(self.free_vram_gb * GIB))

    @property
    def total_ram_bytes(self) -> int:
        return int(self.ram_gb * GIB)

    @property
    def free_ram_bytes(self) -> int:
        return int(round(self.free_ram_gb * GIB))


@dataclass(frozen=True)
class CatalogEntry:
    model_id: str
    name: str
    category: str  # upscale, fix, step, photo_bundle, video, interpolation, audio, edit, reflection
    raw: Any


@dataclass(frozen=True)
class AuditRow:
    machine_id: str
    backend: str
    device_id: str
    vram_gb: float
    free_vram_gb: float
    ram_gb: int
    free_ram_gb: float
    unified: bool
    model_id: str
    model_name: str
    category: str
    offered: bool
    recommended: bool
    default_role: str
    fit_label: str
    admitted: bool
    admitted_plan: str
    plan_need_gb: float | None
    host_ram_need_gb: float | None
    refusal_text: str
    estimated_time_s: float | None
    estimated_time_label: str
    notes: str = ""


@dataclass(frozen=True)
class Finding:
    kind: str
    severity: str
    model_id: str
    machine_id: str
    location: str
    detail: str


def _idle_discrete_free_vram(vram_gb: int) -> float:
    """Typical idle free VRAM after desktop compositor/driver overhead.

    Matches lanes 131-133 targets: ~3.5 GiB on 4 GB cards and ~7.2 GiB on 8 GB cards.
    """
    return round(min(vram_gb - 0.5, vram_gb * 0.90), 2)


def _idle_free_ram(ram_gb: int) -> float:
    """Typical idle available host RAM (~70%, matching edit_memory.py and dereflect.py)."""
    return round(ram_gb * 0.70, 2)


def _mps_recommended_gb(ram_gb: int) -> float:
    """Apple Metal recommended_max_memory (~2/3 on 8 GB, ~0.74-0.75x on 16 GB+ Macs)."""
    if ram_gb <= 8:
        return round(ram_gb * (2.0 / 3.0), 2)
    if ram_gb == 16:
        return 11.84  # Measured on M1 Pro 16 GB in this environment
    return round(ram_gb * 0.75, 2)


def build_machine_profiles() -> list[MachineProfile]:
    """Build the full simulated machine matrix required by the audit."""
    profiles: list[MachineProfile] = []

    # Discrete NVIDIA CUDA: all 12 VRAM tiers x 8, 16, 32 GB RAM.
    for vram in DISCRETE_VRAM_TIERS_GB:
        free_v = _idle_discrete_free_vram(vram)
        for ram in DISCRETE_RAM_TIERS_GB:
            profiles.append(
                MachineProfile(
                    machine_id=f"cuda-{vram}g-ram{ram}g",
                    backend="cuda",
                    device_id="cuda:0",
                    device_name=f"NVIDIA GeForce RTX ({vram} GB) (CUDA)",
                    vram_gb=float(vram),
                    free_vram_gb=free_v,
                    ram_gb=ram,
                    free_ram_gb=_idle_free_ram(ram),
                    unified=False,
                    is_integrated=False,
                )
            )

    # Discrete AMD ROCm: all 12 VRAM tiers at 16 GB RAM, plus 8/32 GB RAM at key tiers (4, 8, 16 GB).
    for vram in DISCRETE_VRAM_TIERS_GB:
        free_v = _idle_discrete_free_vram(vram)
        rams = DISCRETE_RAM_TIERS_GB if vram in (4, 8, 16) else (16,)
        for ram in rams:
            profiles.append(
                MachineProfile(
                    machine_id=f"rocm-{vram}g-ram{ram}g",
                    backend="rocm",
                    device_id="cuda:0",
                    device_name=f"AMD Radeon RX ({vram} GB) (ROCm)",
                    vram_gb=float(vram),
                    free_vram_gb=free_v,
                    ram_gb=ram,
                    free_ram_gb=_idle_free_ram(ram),
                    unified=False,
                    is_integrated=False,
                )
            )

    # Apple unified memory (MPS + Core ML Neural Engine + MLX): 8, 16, 18, 24, 32, 36, 48, 64 GB.
    for ram in APPLE_UNIFIED_TIERS_GB:
        rec = _mps_recommended_gb(ram)
        avail = _idle_free_ram(ram)
        free_mps = round(min(rec, avail * 0.85), 2)
        profiles.append(
            MachineProfile(
                machine_id=f"mps-{ram}g",
                backend="mps",
                device_id="mps",
                # Exact device name reported by hardware.py:495 on every Apple Silicon Mac.
                device_name="Apple GPU (Metal)",
                vram_gb=rec,
                free_vram_gb=free_mps,
                ram_gb=ram,
                free_ram_gb=avail,
                unified=True,
                is_integrated=True,
                neural_engine=True,
                has_mlx=True,
            )
        )

    # DirectML (Windows ONNX Runtime DirectML; pinned Torch 2.4 cannot run modern Diffusers).
    for vram, ram in ((2, 8), (4, 8), (4, 16), (6, 16), (8, 16), (12, 16), (16, 32)):
        free_v = round(min(_idle_discrete_free_vram(vram), _idle_free_ram(ram) / 2.0), 2)
        profiles.append(
            MachineProfile(
                machine_id=f"directml-{vram}g-ram{ram}g",
                backend="directml",
                device_id="directml:0",
                device_name=f"DirectML Discrete GPU ({vram} GB) (DirectML)",
                vram_gb=float(vram),
                free_vram_gb=free_v,
                ram_gb=ram,
                free_ram_gb=_idle_free_ram(ram),
                unified=False,
                is_integrated=False,
                has_torch_25=False,
                has_diffusers_42=False,
            )
        )
    for ram in (8, 16):
        avail = _idle_free_ram(ram)
        profiles.append(
            MachineProfile(
                machine_id=f"directml-igpu-ram{ram}g",
                backend="directml",
                device_id="directml:0",
                device_name="Intel Iris Xe Graphics (DirectML)",
                vram_gb=float(ram),
                free_vram_gb=round(avail / 2.0, 2),
                ram_gb=ram,
                free_ram_gb=avail,
                unified=False,
                is_integrated=True,
                has_torch_25=False,
                has_diffusers_42=False,
            )
        )

    # Intel XPU (discrete Arc + integrated).
    for vram, ram in ((4, 16), (8, 16), (12, 16), (16, 32)):
        profiles.append(
            MachineProfile(
                machine_id=f"xpu-{vram}g-ram{ram}g",
                backend="xpu",
                device_id="xpu:0",
                device_name=f"Intel Arc ({vram} GB) (Intel XPU, discrete)",
                vram_gb=float(vram),
                free_vram_gb=_idle_discrete_free_vram(vram),
                ram_gb=ram,
                free_ram_gb=_idle_free_ram(ram),
                unified=False,
                is_integrated=False,
            )
        )
    profiles.append(
        MachineProfile(
            machine_id="xpu-igpu-ram16g",
            backend="xpu",
            device_id="xpu:0",
            device_name="Intel Arc Graphics (Intel XPU, integrated)",
            vram_gb=16.0,
            free_vram_gb=round(_idle_free_ram(16) / 2.0, 2),
            ram_gb=16,
            free_ram_gb=_idle_free_ram(16),
            unified=False,
            is_integrated=True,
        )
    )

    # OpenVINO (discrete GPU, integrated GPU, and Intel NPU).
    for ram in (8, 16):
        avail = _idle_free_ram(ram)
        profiles.append(
            MachineProfile(
                machine_id=f"openvino-igpu-ram{ram}g",
                backend="openvino",
                device_id="openvino:GPU.0",
                device_name="Intel Graphics (iGPU) (OpenVINO)",
                vram_gb=round(avail / 2.0, 2),
                free_vram_gb=round(avail / 2.0, 2),
                ram_gb=ram,
                free_ram_gb=avail,
                unified=False,
                is_integrated=True,
            )
        )
    profiles.append(
        MachineProfile(
            machine_id="openvino-8g-ram16g",
            backend="openvino",
            device_id="openvino:GPU.1",
            device_name="Intel Arc (dGPU) (OpenVINO)",
            vram_gb=8.0,
            free_vram_gb=round(min(8.0, _idle_free_ram(16) / 2.0), 2),
            ram_gb=16,
            free_ram_gb=_idle_free_ram(16),
            unified=False,
            is_integrated=False,
        )
    )
    profiles.append(
        MachineProfile(
            machine_id="npu-ram16g",
            backend="npu",
            device_id="openvino:NPU",
            device_name="Intel AI Boost (NPU)",
            vram_gb=_idle_free_ram(16),
            free_vram_gb=round(_idle_free_ram(16) / 2.0, 2),
            ram_gb=16,
            free_ram_gb=_idle_free_ram(16),
            unified=False,
            is_integrated=True,
        )
    )

    # CPU only (no usable GPU): 8, 16, 32, 64 GB RAM.
    for ram in CPU_RAM_TIERS_GB:
        avail = _idle_free_ram(ram)
        profiles.append(
            MachineProfile(
                machine_id=f"cpu-ram{ram}g",
                backend="cpu",
                device_id="cpu",
                device_name="CPU",
                vram_gb=float(ram),
                free_vram_gb=avail,
                ram_gb=ram,
                free_ram_gb=avail,
                unified=False,
                is_integrated=False,
            )
        )

    return profiles


def all_catalog_entries() -> list[CatalogEntry]:
    """Return every available model across model_catalog.py and edit_catalog.json."""
    entries: list[CatalogEntry] = []
    for model in MODEL_CATALOG:
        if model.stage_kind == "upscale":
            cat = "upscale"
        elif model.stage_kind in ("restore", "deblock"):
            cat = "fix"
        else:
            cat = "step"
        entries.append(CatalogEntry(model.model_id, model.name, cat, model))
    for model in PHOTO_MODEL_CATALOG:
        entries.append(CatalogEntry(model.model_id, model.name, "photo_bundle", model))
    for model in VIDEO_MODEL_CATALOG:
        entries.append(CatalogEntry(model.model_id, model.name, "video", model))
    for model in INTERPOLATION_MODEL_CATALOG:
        entries.append(CatalogEntry(model.model_id, model.name, "interpolation", model))
    for model in AUDIO_MODEL_CATALOG:
        entries.append(CatalogEntry(model.model_id, model.name, "audio", model))
    for model in edit_catalog():
        entries.append(CatalogEntry(model["model_id"], model["name"], "edit", model))
    for model in step_models("dereflect"):
        entries.append(CatalogEntry(model["model_id"], model["name"], "reflection", model))
    return entries


# ---- Desktop UI mirror helpers (faithful to desktop/src/lib/*.ts) ----------------------------


def classify_hardware_ui(profile: MachineProfile) -> HardwareTier:
    """Mirror desktop/src/lib/hardwarePreset.ts::classifyHardware."""
    if profile.backend == "cpu":
        return HardwareTier.CPU
    if profile.backend == "npu":
        return HardwareTier.NPU
    if profile.backend == "mps" or profile.is_integrated:
        if 0 < profile.vram_gb < 15.0:
            return HardwareTier.IGPU_SMALL
        return HardwareTier.IGPU_LARGE
    return HardwareTier.DGPU


def fit_for_classic(vram_estimate_mb: int, total_memory_bytes: int) -> str:
    """Mirror desktop/src/lib/plan.ts::fitFor."""
    if not total_memory_bytes or not vram_estimate_mb:
        return "unknown"
    needed = vram_estimate_mb * MIB
    if needed > total_memory_bytes:
        return "too_heavy"
    if needed > (total_memory_bytes * 2) / 3:
        return "heavy"
    return "runs"


def fit_label_classic(fit: str) -> str:
    return {
        "runs": "Runs well here",
        "heavy": "Heavy here · safe-memory mode",
        "too_heavy": "Too heavy for this device",
        "unknown": "",
    }[fit]


def hardware_duration_multiplier(profile: MachineProfile) -> float:
    """Mirror desktop/src/lib/modelTime.ts::hardwareDurationMultiplier."""
    kind = profile.backend
    name = profile.device_name.lower()
    if kind == "cpu":
        return 6.5
    if kind == "mps":
        gen_boost = (
            0.72
            if re.search(r"\bm4\b", name)
            else 0.84
            if re.search(r"\bm3\b", name)
            else 0.92
            if re.search(r"\bm2\b", name)
            else 1.0
        )
        if re.search(r"\bultra\b", name):
            return 0.36 * gen_boost
        if re.search(r"\bmax\b", name):
            return 0.56 * gen_boost
        if re.search(r"\bpro\b", name):
            return 1.0 * gen_boost
        return 1.45 * gen_boost
    if profile.is_integrated:
        return 2.2
    vram_gb = profile.vram_gb
    if vram_gb >= 20:
        return 0.24
    if vram_gb >= 14:
        return 0.38
    if vram_gb >= 10:
        return 0.52
    if vram_gb >= 7:
        return 0.76
    if vram_gb > 0:
        return 1.15
    return 0.75


def estimate_classic_time(model: CatalogModel, profile: MachineProfile) -> tuple[float | None, str]:
    """Mirror desktop/src/lib/modelTime.ts::modelTime (cold-start hardware basis)."""
    relative = model.relative_time or FALLBACK_RELATIVE_TIME.get(model.model_id, 0.0)
    mult = hardware_duration_multiplier(profile)
    if model.architecture == "DDColor" or relative <= 0:
        fixed = FIXED_RUN_M1_PRO_SECONDS.get(model.model_id)
        if fixed is None and model.architecture == "DDColor":
            fixed = 14.3
        if fixed is None:
            return None, ""
        secs = round(fixed * mult, 1)
        return secs, f"~{secs:g} s (per run)"
    uses_ne = profile.neural_engine and model.architecture in NEURAL_ENGINE_ARCHS
    base_per_mp = (M1_PRO_COREML_S_PER_OUTPUT_MP if uses_ne else M1_PRO_MPS_S_PER_OUTPUT_MP) * mult
    scale = max(1, model.native_scale)
    ref_mp = float(scale * scale) if scale > 1 else 12.0
    ref_desc = f"1 MP->{scale * scale} MP" if scale > 1 else "12 MP"
    secs = round(base_per_mp * relative * ref_mp, 1)
    return secs, f"~{secs:g} s ({ref_desc})"


def estimate_bundle_time(
    kind: str,
    model_id: str,
    profile: MachineProfile,
    *,
    cpu_only: bool = False,
    quick: bool = False,
) -> tuple[float | None, str]:
    """Mirror desktop/src/lib/modelTime.ts::hardwareBundleEstimate."""
    mult = 1.0 if cpu_only else hardware_duration_multiplier(profile)
    mid = model_id.lower()
    if kind == "video":
        if mid == "kandinsky_vsr_2_q8":
            return None, ""
        if "flashvsr" in mid:
            base = 42.0
        elif "7b" in mid:
            base = 68.0 if "q4" in mid else 82.0
        elif "3b" in mid:
            base = 36.0 if "q4" in mid else 44.0
        else:
            base = 38.0
        secs = round(max(0.2, base * mult), 1)
        return secs, f"~{secs:g} s/frame (1080p)"
    if kind == "interpolation":
        secs = round(max(0.05, 0.38 * mult), 2)
        return secs, f"~{secs:g} s/frame (1080p)"
    if kind == "photo_bundle":
        base = 115.0 if "bf16" in mid else 80.0
        secs = round(max(5.0, base * mult), 1)
        return secs, f"~{secs:g} s (1 MP->16 MP)"
    if kind == "reflection":
        base = 125.0 if "q4" in mid else 105.0 if "q3" in mid else 85.0
        secs = round(max(5.0, base * mult), 1)
        return secs, f"~{secs:g} s (12 MP)"
    if kind == "edit":
        if cpu_only or "mage_flow" in mid:
            base = 90.0
        elif "flux2_klein" in mid:
            base = (95.0 if "q8" in mid else 65.0) * mult
        elif "flux3_image_klein" in mid:
            base = (190.0 if "q8" in mid else 140.0) * mult
        elif "kandinsky_5_i2i" in mid:
            base = 530.0 * mult
        elif "qwen" in mid:
            q_mult = (
                1.35
                if "q8" in mid
                else 1.2
                if ("q6" in mid or "q5" in mid)
                else 1.05
                if "q4" in mid
                else 0.95
            )
            step_base = 210.0 if quick else 620.0
            base = step_base * q_mult * mult
        else:
            base = 120.0 * mult
        secs = round(max(5.0, base), 1)
        return secs, f"~{secs:g} s/edit"
    return None, ""


# ---- UI preset & recommendation mirrors ------------------------------------------------------


def _desktop_upscaler_picks(profile: MachineProfile) -> dict[str, str]:
    """Mirror desktop/src/lib/hardwarePreset.ts::rankUpscalersForHardware + plan.ts."""
    tier = classify_hardware_ui(profile)
    mem_bytes = profile.total_memory_bytes
    mem_gb = profile.vram_gb
    eligible = [
        m
        for m in MODEL_CATALOG
        if m.native_scale > 1
        and ModelPurpose.FACE not in m.purposes
        and m.stage_kind == "upscale"
        and m.commercial_use_status == "allowed"
        and m.preset_eligible
        and (ModelPurpose.PHOTO in m.purposes or ModelPurpose.GENERAL in m.purposes)
    ]
    best_match = max(2 if ModelPurpose.PHOTO in m.purposes else 1 for m in eligible)
    top_matched = [
        m for m in eligible if (2 if ModelPurpose.PHOTO in m.purposes else 1) == best_match
    ]
    within = [
        m for m in top_matched if not m.vram_estimate_mb or m.vram_estimate_mb * MIB <= mem_bytes
    ]
    pool = within or top_matched

    # Quick
    if tier == HardwareTier.DGPU and mem_gb >= 5.5:
        fast_enough = [m for m in pool if m.speed_factor >= 0.85]
        quick_ranked = (
            sorted(
                fast_enough,
                key=lambda m: (
                    -int(m.quality_tier),
                    -int(m.speed_tier),
                    -m.speed_factor,
                    m.memory_factor,
                    m.model_id,
                ),
            )
            if fast_enough
            else []
        )
    else:
        quick_ranked = []
    if not quick_ranked:
        quick_ranked = sorted(
            pool,
            key=lambda m: (
                -int(m.speed_tier),
                -m.speed_factor,
                m.memory_factor,
                m.size_bytes,
                m.model_id,
            ),
        )

    # Best (desktop only restricts CPU, unlike presets.py which restricts CPU/NPU/IGPU_SMALL)
    best_pool = pool
    if tier == HardwareTier.CPU:
        responsive = [m for m in pool if m.speed_factor >= 0.80]
        if responsive:
            best_pool = responsive
    best_ranked = sorted(
        best_pool,
        key=lambda m: (-int(m.quality_tier), -m.size_bytes, -int(m.speed_tier), m.model_id),
    )

    picks: dict[str, str] = {}
    if quick_ranked:
        picks["quick_photo"] = quick_ranked[0].model_id
    if best_ranked:
        picks["best_photo"] = best_ranked[0].model_id
    return picks


def _python_upscaler_picks(profile: MachineProfile) -> dict[str, str]:
    """Call real src/localsr/core/presets.py::rank_models_for_preset."""
    tier = classify_hardware_ui(profile)
    quick = rank_models_for_preset(
        MODEL_CATALOG,
        PresetMode.QUICK_UPSCALE,
        purpose=ModelPurpose.PHOTO,
        output_scale=4,
        hardware_tier=tier,
        device_memory_bytes=profile.total_memory_bytes,
    )
    best = rank_models_for_preset(
        MODEL_CATALOG,
        PresetMode.BEST_UPSCALE,
        purpose=ModelPurpose.PHOTO,
        output_scale=4,
        hardware_tier=tier,
        device_memory_bytes=profile.total_memory_bytes,
    )
    return {
        "quick_photo": quick[0].model_id if quick else "",
        "best_photo": best[0].model_id if best else "",
    }


def _desktop_fix_picks(profile: MachineProfile) -> dict[str, str]:
    """Mirror desktop/src/lib/fixStages.ts::chooseFixModel + hardwarePreset.ts."""
    tier = classify_hardware_ui(profile)
    mem_bytes = profile.total_memory_bytes
    picks: dict[str, str] = {}
    for fix in ("noise", "blur", "jpeg", "colour"):
        candidates = [
            m
            for m in MODEL_CATALOG
            if m.native_scale == 1
            and fix in m.fixes
            and m.commercial_use_status == "allowed"
            and m.preset_eligible
        ]
        if not candidates:
            continue
        within = [
            m for m in candidates if not m.vram_estimate_mb or m.vram_estimate_mb * MIB <= mem_bytes
        ]
        pool = within or candidates
        quick_sorted = sorted(
            pool,
            key=lambda m: (
                -int(m.speed_tier),
                -m.speed_factor,
                m.memory_factor,
                m.size_bytes,
                m.model_id,
            ),
        )
        best_pool = pool
        if tier == HardwareTier.CPU:
            cpu_safe = [m for m in pool if m.memory_factor <= 1.3]
            if cpu_safe:
                best_pool = cpu_safe
        best_sorted = sorted(
            best_pool,
            key=lambda m: (-int(m.quality_tier), -m.size_bytes, -int(m.speed_tier), m.model_id),
        )
        picks[f"quick_fix:{fix}"] = quick_sorted[0].model_id
        picks[f"best_fix:{fix}"] = best_sorted[0].model_id
    return picks


def _photo_bundle_unavailable(
    model: CatalogPhotoModel, profile: MachineProfile
) -> tuple[str, str] | None:
    """Mirror desktop/src/lib/photoBundles.ts::photoModelUnavailable."""
    name = model.name.split(" — ")[0]
    if not profile.has_torch_25 or (
        model.engine_kind == "kandinsky_sr" and not profile.has_diffusers_42
    ):
        return (
            f"This installation cannot run {name}. Update LocalSR or choose another model.",
            "Unavailable",
        )
    installed_ram = profile.ram_gb
    dev = profile.device_id
    is_cuda = bool(re.fullmatch(r"cuda(?::\d+)?", dev))
    if model.engine_kind == "vosr":
        if dev == "cpu":
            return (
                "VOSR 2.0 is too slow on the CPU. Choose an Apple, NVIDIA or AMD graphics device.",
                "Not on the CPU",
            )
        if not is_cuda and dev != "mps":
            return ("VOSR 2.0 runs on Apple, NVIDIA and AMD graphics.", "Not on this device")
        gpu_gb = round(profile.vram_gb)
        if is_cuda and 0 < gpu_gb < 6 and 0 < installed_ram < 8:
            return (
                "VOSR 2.0 needs 8 GB of system memory to offload weights on this GPU.",
                "Needs 8 GB RAM",
            )
    if dev == "mps":
        needed = model.min_unified_memory_gb
        if installed_ram < needed:
            return (
                f"{name} needs {needed} GB of memory. This Mac has {installed_ram} GB.",
                f"Needs {needed} GB",
            )
        return None
    if is_cuda:
        needed = model.min_vram_gb
        gpu_gb = round(profile.vram_gb)
        if needed > 0 and gpu_gb < needed:
            return (
                f"{name} needs {needed} GB of GPU memory. This GPU has {gpu_gb} GB.",
                f"Needs {needed} GB",
            )
        return None
    if dev == "cpu" and model.gpu_only:
        return (
            f"{name} is too slow on the CPU to run there. Choose an Apple, NVIDIA or AMD graphics device.",
            "Not on the CPU",
        )
    if dev == "cpu":
        needed = math.ceil((model.peak_memory_bytes + 2 * GIB) / GIB)
        if installed_ram < needed:
            return (
                f"{name} needs about {needed} GB of memory on the CPU. This computer has {installed_ram} GB.",
                f"Needs {needed} GB",
            )
        return None
    return (
        f"{name} runs on Apple, NVIDIA and AMD graphics or on the CPU. Choose one of those devices, or another model.",
        "Not on this device",
    )


def _video_bundle_unavailable(
    model: CatalogVideoModel, profile: MachineProfile
) -> tuple[str, str] | None:
    """Mirror desktop/src/lib/videoEngines.ts::videoModelUnavailable."""
    dev = profile.device_id
    is_cuda = bool(re.fullmatch(r"cuda(?::\d+)?", dev))
    if model.engine_kind == "seedvr2":
        if not profile.has_torch_25:
            return (
                "This installation supports frame-by-frame models. SeedVR2 requires a compatible CUDA, ROCm or Metal engine.",
                "Unavailable",
            )
        if re.match(r"^(directml|xpu|openvino)(:|$)", dev):
            return (
                "SeedVR2 cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.",
                "Unavailable",
            )
        return None
    if model.engine_kind == "flashvsr":
        listed = (dev == "mps" and profile.has_mlx) or (is_cuda and profile.has_torch_25)
        if not listed:
            if dev == "mps" and profile.ram_gb < model.min_unified_memory_gb:
                return (
                    f"FlashVSR needs {model.min_unified_memory_gb} GB of memory. This Mac has {profile.ram_gb} GB.",
                    f"Needs {model.min_unified_memory_gb} GB",
                )
            return (
                "This installation supports frame-by-frame models. FlashVSR requires a compatible CUDA, ROCm or Metal engine.",
                "Unavailable",
            )
        if dev == "mps":
            if profile.ram_gb < model.min_unified_memory_gb:
                return (
                    f"FlashVSR needs {model.min_unified_memory_gb} GB of memory. This Mac has {profile.ram_gb} GB.",
                    f"Needs {model.min_unified_memory_gb} GB",
                )
            return None
        if is_cuda:
            if model.min_vram_gb > 0 and round(profile.vram_gb) < model.min_vram_gb:
                return (
                    f"FlashVSR needs {model.min_vram_gb} GB of GPU memory. This GPU has {round(profile.vram_gb)} GB.",
                    f"Needs {model.min_vram_gb} GB",
                )
            return None
        return (
            "FlashVSR cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.",
            "Unavailable",
        )
    if model.engine_kind == "kandinsky_vsr":
        listed = profile.has_torch_25 and profile.has_diffusers_42
        if not listed:
            return (
                "This installation supports frame-by-frame models. Kandinsky VSR requires a compatible CUDA, ROCm or Metal engine.",
                "Unavailable",
            )
        if dev == "mps":
            if profile.ram_gb < model.min_unified_memory_gb:
                return (
                    f"Kandinsky VSR needs {model.min_unified_memory_gb} GB of memory. This Mac has {profile.ram_gb} GB.",
                    f"Needs {model.min_unified_memory_gb} GB",
                )
            return None
        if is_cuda:
            if model.min_vram_gb > 0 and round(profile.vram_gb) < model.min_vram_gb:
                return (
                    f"Kandinsky VSR needs {model.min_vram_gb} GB of GPU memory. This GPU has {round(profile.vram_gb)} GB.",
                    f"Needs {model.min_vram_gb} GB",
                )
            return None
        return (
            "Kandinsky VSR cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.",
            "Unavailable",
        )
    return None


def _desktop_bundle_picks(profile: MachineProfile) -> dict[str, str]:
    """Mirror choosePhotoBundleForPreset and chooseVideoBundleForPreset."""
    tier = classify_hardware_ui(profile)
    mem_gb = profile.vram_gb
    picks: dict[str, str] = {}

    avail_photo = [m for m in PHOTO_MODEL_CATALOG if _photo_bundle_unavailable(m, profile) is None]
    if avail_photo:
        for q in ("quick", "best"):
            prefer_bf16 = q == "best" and (
                (tier == HardwareTier.DGPU and mem_gb >= 22)
                or (tier == HardwareTier.IGPU_LARGE and mem_gb >= 30)
            )
            chosen = None
            if prefer_bf16:
                chosen = next((b for b in avail_photo if "bf16" in b.model_id), None)
            if chosen is None:
                chosen = next((b for b in avail_photo if "q8" in b.model_id), None)
            if chosen is None:
                chosen = avail_photo[0]
            picks[f"{q}_photo_bundle"] = chosen.model_id

    avail_video = [m for m in VIDEO_MODEL_CATALOG if _video_bundle_unavailable(m, profile) is None]
    if avail_video:
        flash = next((b for b in avail_video if b.engine_kind == "flashvsr"), None)
        q_pick = (
            flash
            or next((b for b in avail_video if b.model_id == "seedvr2_3b_q4"), None)
            or avail_video[0]
        )
        picks["quick_video_ai"] = q_pick.model_id
        if (tier == HardwareTier.DGPU and mem_gb >= 22) or (
            tier == HardwareTier.IGPU_LARGE and mem_gb >= 30
        ):
            order = ("seedvr2_3b", "seedvr2_3b_fp8", "seedvr2_7b_sharp_q4", "seedvr2_3b_q4")
        elif (tier == HardwareTier.DGPU and mem_gb >= 14) or (
            tier == HardwareTier.IGPU_LARGE and mem_gb >= 16
        ):
            order = ("seedvr2_3b_fp8", "seedvr2_7b_sharp_q4", "seedvr2_3b_q4", "seedvr2_3b")
        else:
            order = ("seedvr2_3b_q4", "seedvr2_7b_sharp_q4", "seedvr2_3b_fp8", "seedvr2_3b")
        b_pick = next(
            (b for mid in order for b in avail_video if b.model_id == mid),
            next((b for b in avail_video if b.engine_kind == "seedvr2"), None)
            or flash
            or avail_video[0],
        )
        picks["best_video_ai"] = b_pick.model_id
    return picks


def _can_edit_device(profile: MachineProfile) -> bool:
    return profile.device_id == "mps" or bool(re.fullmatch(r"cuda(?::\d+)?", profile.device_id))


def _edit_role_bytes(model: dict, role: str) -> int:
    return sum(int(f["size_bytes"]) for f in model["files"] if f["role"] == role)


def _edit_system_needed_512(model: dict, profile: MachineProfile, addon: dict | None = None) -> int:
    """Mirror desktop/src/lib/editing.ts::editSystemMemoryNeededForSize at 512 px."""
    total_ram = profile.total_ram_bytes
    host_only = bool(model.get("cpu_only")) and profile.device_id != "mps"
    if profile.unified or host_only:
        reserve = edit_memory.reserve_for(total_ram, profile.unified)
        peak = (
            model.get("peak_unified_quick_bytes") if addon else model.get("peak_unified_bytes")
        ) or model.get("peak_unified_bytes", 0)
        encoders = _edit_role_bytes(model, "text_encoder") + _edit_role_bytes(model, "vision")
        diff = _edit_role_bytes(model, "diffusion")
        vae = _edit_role_bytes(model, "vae")
        file_sampling = diff + vae + edit_memory.activation_memory(True, 512)
        if peak:
            if encoders > file_sampling:
                req = int(max(encoders, file_sampling) * 1.1)
            else:
                req = max(int(encoders * 1.1), int(peak))
        else:
            req = int(max(encoders, file_sampling) * 1.1)
        return req + reserve

    reserve = edit_memory.reserve_for(total_ram, False)
    if edit_memory.is_kandinsky_i2i(model):
        return int(3.3 * GIB * 1.1) + reserve
    total_gpu = profile.total_memory_bytes
    free_gpu = profile.free_memory_bytes
    gpu_reserve = max(GIB, int(total_gpu * 0.08))
    budget = min(int(total_gpu * 0.90), free_gpu - gpu_reserve)
    diff = _edit_role_bytes(model, "diffusion") + (
        sum(f["size_bytes"] for f in addon["files"]) if addon else 0
    )
    vae = _edit_role_bytes(model, "vae")
    encoders = _edit_role_bytes(model, "text_encoder") + _edit_role_bytes(model, "vision")
    working = edit_memory.activation_memory(False, 512)
    vae_on_cpu = (diff + vae + working) > budget
    te_on_cpu = not ((not vae_on_cpu) and (diff + vae + encoders + working <= budget))
    cond = encoders if te_on_cpu else 0
    samp = (vae if vae_on_cpu else 0) + working
    return int(max(cond, samp) * 1.1) + reserve


def _edit_model_fits_ui(model: dict, profile: MachineProfile, addon: dict | None = None) -> bool:
    """Mirror desktop/src/lib/editing.ts::editModelFits."""
    if not _can_edit_device(profile):
        return False
    host_only = bool(model.get("cpu_only")) and profile.device_id != "mps"
    peak = model.get("peak_unified_bytes", 0)
    if host_only and peak:
        return (
            peak + edit_memory.reserve_for(profile.total_ram_bytes, False)
            <= profile.total_ram_bytes
        )
    if profile.unified:
        req = int(model.get("min_unified_memory_gb", 0)) * GIB
        return profile.total_ram_bytes >= req
    cap = profile.total_memory_bytes + GIB // 4
    req = int(model.get("min_vram_gb", 0)) * GIB
    if cap < req:
        return False
    return _edit_system_needed_512(model, profile, addon) <= profile.total_ram_bytes


def _edit_fit_ui(
    model: dict, profile: MachineProfile, *, quick: bool = False, addon: dict | None = None
) -> str:
    """Mirror desktop/src/lib/editing.ts::editFitFor."""
    if not _can_edit_device(profile):
        return "unknown"
    if not _edit_model_fits_ui(model, profile, addon if quick else None):
        return "too_heavy"
    host_only = bool(model.get("cpu_only")) and profile.device_id != "mps"
    total_ram = profile.total_ram_bytes
    if profile.unified or host_only:
        peak = (
            model.get("peak_unified_quick_bytes")
            if quick and addon
            else model.get("peak_unified_bytes")
        ) or model.get("peak_unified_bytes", 0)
        if peak + edit_memory.reserve_for(total_ram, not host_only) > total_ram * HEAVY_SHARE:
            return "heavy"
        return "runs"
    total_needed = _edit_system_needed_512(model, profile, addon if quick else None)
    if total_needed > total_ram * HEAVY_SHARE:
        return "heavy"
    return "runs"


def _edit_recommended_size_ui(
    model: dict, profile: MachineProfile, addon: dict | None = None
) -> int:
    """Mirror desktop/src/lib/editing.ts::editRecommendedSize."""
    if not _can_edit_device(profile):
        return 512
    if profile.unified:
        if profile.ram_gb < 36:
            return 512
        if profile.ram_gb < 48:
            return 768
        return 1024
    if model.get("cpu_only"):
        for cand in (1024, 768):
            req = edit_memory.estimate_edit_memory(model, True, cand)
            total = req + edit_memory.reserve_for(profile.total_ram_bytes, False)
            if total <= profile.total_ram_bytes * HEAVY_SHARE:
                return cand
        return 512
    total_gpu = profile.total_memory_bytes
    free_gpu = profile.free_memory_bytes
    gpu_reserve = max(GIB, int(total_gpu * 0.08))
    budget = min(int(total_gpu * 0.90), free_gpu - gpu_reserve)
    if edit_memory.is_kandinsky_i2i(model):
        if total_gpu + GIB // 4 >= int(model.get("min_vram_gb", 16)) * GIB and budget >= 11 * GIB:
            return 1024
        return 512
    diff = _edit_role_bytes(model, "diffusion") + (
        sum(f["size_bytes"] for f in addon["files"]) if addon else 0
    )
    for cand in (1024, 768):
        working = edit_memory.activation_memory(False, cand)
        if (
            total_gpu + GIB // 4 >= int(model.get("min_vram_gb", 0)) * GIB
            and diff + working <= budget
        ):
            return cand
    return 512


def _recommend_edit_model_ui(profile: MachineProfile) -> str:
    """Mirror desktop/src/lib/editing.ts::recommendAnyEditModel."""
    if not _can_edit_device(profile):
        return ""
    eligible = [
        m
        for m in edit_catalog()
        if not m.get("kind")
        and not m.get("alternative_to")
        and not m.get("terms_acceptance_required")
        and m.get("support_tier") != "labs"
    ]
    if profile.unified:
        budget = profile.total_ram_bytes * MAC_DEFAULT_EDIT_SHARE
        for family in EDIT_FAMILY_ORDER:
            matches = []
            for m in eligible:
                if m["family"] != family or m.get("quantization") == "Q2_K":
                    continue
                if not _edit_model_fits_ui(m, profile):
                    continue
                addon = speed_addon(m["family"], "lightning")
                peak = (
                    m.get("peak_unified_quick_bytes") if addon else m.get("peak_unified_bytes")
                ) or m.get("peak_unified_bytes", 0)
                if peak <= budget:
                    matches.append(m)
            if matches:
                return matches[-1]["model_id"]
    for family in EDIT_FAMILY_ORDER:
        matches = [m for m in eligible if m["family"] == family and _edit_model_fits_ui(m, profile)]
        if matches:
            return matches[-1]["model_id"]
    smallest = sorted(eligible, key=lambda m: sum(f["size_bytes"] for f in m["files"]))
    return smallest[0]["model_id"] if smallest else ""


def _dereflect_default_ui(profile: MachineProfile) -> str:
    """Mirror desktop/src/lib/dereflect.ts::dereflectDefault."""
    if not _can_edit_device(profile):
        return ""
    models = sorted(
        step_models("dereflect"), key=lambda m: sum(f["size_bytes"] for f in m["files"])
    )
    ok = [
        m
        for m in models
        if (not profile.unified or m.get("min_unified_memory_gb", 0) > 0)
        and _edit_fit_ui(m, profile) != "too_heavy"
    ]
    if not ok:
        return ""
    # Medium is index 1 when 3 sizes exist (Small=q2, Medium=q3, Large=q4).
    if len(models) == 3 and models[1] in ok:
        return models[1]["model_id"]
    return ok[0]["model_id"]


# ---- Real backend evaluation per category ----------------------------------------------------


def _make_edit_memory(profile: MachineProfile) -> edit_memory.EditMemory:
    return edit_memory.EditMemory(
        total_ram=profile.total_ram_bytes,
        available_ram=profile.free_ram_bytes,
        swap_used=0,
        gpu_total=0 if profile.unified or profile.backend == "cpu" else profile.total_memory_bytes,
        gpu_free=0 if profile.unified or profile.backend == "cpu" else profile.free_memory_bytes,
        unified=profile.unified,
        pressure="low",
        obtainable_ram=profile.free_ram_bytes if profile.unified else 0,
    )


def _eval_classic_model(
    entry: CatalogEntry,
    profile: MachineProfile,
    desktop_up: dict[str, str],
    python_up: dict[str, str],
    desktop_fix: dict[str, str],
) -> AuditRow:
    model: CatalogModel = entry.raw
    notes: list[str] = []

    # Execution route mirroring inference.py:1393-1457.
    on_cpu_fallback = False
    if profile.backend == "npu" and model.architecture not in NPU_ARCHITECTURES:
        on_cpu_fallback = True
        notes.append("NPU unsupported -> CPU fallback")
    elif (
        profile.backend in ("directml", "openvino", "npu")
        and model.architecture in CPU_ONLY_ON_OTHER_BACKENDS
    ):
        on_cpu_fallback = True
        notes.append(f"{profile.backend} unsupported -> CPU fallback")

    # Fit label mirroring fixRows.ts::shownFit + neuralEngine.ts::fitLine.
    if ModelPurpose.LOWLIGHT in model.purposes:
        if profile.backend == "cpu" or on_cpu_fallback:
            fit = "runs" if profile.total_ram_bytes >= LOWLIGHT_CPU_MEMORY_BYTES else "too_heavy"
        else:
            raw_fit = fit_for_classic(model.vram_estimate_mb, profile.total_memory_bytes)
            fit = "runs" if raw_fit == "heavy" else raw_fit
    else:
        mem_for_fit = profile.total_ram_bytes if on_cpu_fallback else profile.total_memory_bytes
        fit = fit_for_classic(model.vram_estimate_mb, mem_for_fit)

    fit_label = fit_label_classic(fit) or "Unknown (vram_estimate_mb=0)"
    offered = fit != "too_heavy"

    # Roles & recommendations.
    roles: list[str] = []
    for k, mid in desktop_up.items():
        if mid == model.model_id:
            roles.append(k)
    for k, mid in desktop_fix.items():
        if mid == model.model_id:
            roles.append(k)
    if entry.category == "upscale":
        for k, py_mid in python_up.items():
            if py_mid == model.model_id and desktop_up.get(k) != py_mid:
                notes.append(f"presets.py picks for {k} (desktop picks {desktop_up.get(k)})")
            elif desktop_up.get(k) == model.model_id and py_mid != model.model_id:
                notes.append(f"desktop picks for {k} (presets.py picks {py_mid})")

    # Real runtime plan: tiles, memory cap, Core ML / Lowlight budget.
    if ModelPurpose.LOWLIGHT in model.purposes:
        if profile.backend == "mps":
            budget = int(profile.total_memory_bytes * mps_memory_fraction(False))
        elif profile.backend in ("cuda", "rocm", "xpu") and not profile.is_integrated:
            budget = int(profile.total_memory_bytes * gpu_memory_headroom(False))
        else:
            budget = int(profile.total_ram_bytes * lowlight.CPU_MEMORY_SHARE)
        px = lowlight.pixels_for(budget)
        admitted_plan = f"lowlight {'full 1600x1200' if px == lowlight.ANALYSIS_PIXELS else 'small 1333x1000'} (budget {budget / GIB:.2f} GiB)"
        plan_need = round(4.5 if not (profile.backend == "cpu" or on_cpu_fallback) else 4.9, 2)
        admitted = True  # lowlight.py has no upfront hard refusal; retries small analysis on OOM
        refusal = ""
        if budget < int(4.5 * GIB):
            notes.append(f"budget {budget / GIB:.2f} GiB < measured 4.5 GiB min (OOM risk)")
    else:
        tiles = _recommended_tiles(
            profile.free_ram_bytes if on_cpu_fallback else profile.free_memory_bytes
        )
        # Auto 512 px tile check mirroring commands.rs::large_tile_fits.
        auto_512 = (
            not model.shared_tile_statistics
            and model.vram_estimate_mb > 0
            and profile.free_memory_bytes >= max(4 * GIB, model.vram_estimate_mb * MIB * 4)
        )
        coreml_units = (
            coreml_units_for_checkpoint(model.model_id, model.architecture)
            if profile.backend == "mps" and not model.shared_tile_statistics
            else ()
        )
        route = (
            "CPU"
            if (profile.backend == "cpu" or on_cpu_fallback)
            else f"CoreML({','.join(coreml_units)})"
            if coreml_units
            else profile.backend.upper()
        )
        tile_desc = "auto 512px" if auto_512 else f"256px (rec max {tiles[-1]}px)"
        admitted_plan = f"{route} · {tile_desc} (OOM halves to 64px)"
        plan_need = round(model.vram_estimate_mb / 1024.0, 2) if model.vram_estimate_mb else None
        admitted = (
            True  # Spandrel models have no upfront hard refusal; OOM halves tile size down to 64px
        )
        refusal = ""
        if (
            model.model_id == "localsr_faces_x1"
            and profile.backend in ("cuda", "rocm", "xpu")
            and profile.vram_gb < 4
        ):
            notes.append("batch=4 needs 3.2 GB; batch=1 measured at 1.18 GB")

    est_s, est_label = estimate_classic_time(model, profile)
    return AuditRow(
        machine_id=profile.machine_id,
        backend=profile.backend,
        device_id=profile.device_id,
        vram_gb=profile.vram_gb,
        free_vram_gb=profile.free_vram_gb,
        ram_gb=profile.ram_gb,
        free_ram_gb=profile.free_ram_gb,
        unified=profile.unified,
        model_id=model.model_id,
        model_name=model.name,
        category=entry.category,
        offered=offered,
        recommended=bool(roles),
        default_role=",".join(roles),
        fit_label=fit_label,
        admitted=admitted,
        admitted_plan=admitted_plan,
        plan_need_gb=plan_need,
        host_ram_need_gb=plan_need if (profile.backend == "cpu" or on_cpu_fallback) else None,
        refusal_text=refusal,
        estimated_time_s=est_s,
        estimated_time_label=est_label,
        notes="; ".join(notes),
    )


def _eval_photo_bundle(
    entry: CatalogEntry, profile: MachineProfile, bundle_picks: dict[str, str]
) -> AuditRow:
    model: CatalogPhotoModel = entry.raw
    unavail = _photo_bundle_unavailable(model, profile)
    offered = unavail is None
    fit_label = unavail[1] if unavail else "Runs well here"
    roles = [
        k
        for k, mid in bundle_picks.items()
        if k.endswith("_photo_bundle") and mid == model.model_id
    ]
    notes: list[str] = []
    admitted = False
    admitted_plan = ""
    plan_need: float | None = None
    host_need: float | None = None
    refusal = ""

    if model.engine_kind == "kandinsky_sr":
        if not profile.has_torch_25 or not profile.has_diffusers_42:
            refusal = (
                "Kandinsky ImageSR needs PyTorch 2.5 and Diffusers 0.38 or newer in the engine."
            )
        else:
            try:
                kandinsky_sr.admit(
                    model,
                    profile.device_id,
                    "auto",
                    total_ram=profile.total_ram_bytes,
                    cuda_free=profile.free_memory_bytes,
                    cuda_bf16=True,
                )
                # Real memory_reading() on MPS uses recommended_max_memory - driver_allocated
                # (ignores other apps' RAM usage!). On CUDA it uses free VRAM.
                budget = (
                    profile.total_memory_bytes
                    if profile.device_id == "mps"
                    else profile.free_memory_bytes
                )
                choice = kandinsky_sr.choose_memory_plan(
                    model, profile.device_id, budget, f"{budget / GIB:.1f} GB"
                )
                admitted = True
                admitted_plan = str(choice.plan) + (" (short)" if choice.short else "")
                plan_need = round(choice.need_bytes / GIB, 2)
                if choice.plan.stream_blocks and not profile.unified:
                    weights_gib = round(sum(f.size_bytes for f in model.files) / GIB, 2)
                    host_need = round(weights_gib + 2.5, 2)
                    if host_need > profile.free_ram_gb:
                        notes.append(
                            f"pinned host weights ~{weights_gib} GiB + runtime > {profile.free_ram_gb} GiB free RAM (no RAM gate)"
                        )
                if profile.device_id == "mps" and plan_need > profile.free_ram_gb:
                    notes.append(
                        f"memory_reading uses Metal working set ({profile.vram_gb} GiB) ignoring free RAM ({profile.free_ram_gb} GiB)"
                    )
            except kandinsky_sr.KandinskyRefused as exc:
                refusal = str(exc)
    elif model.engine_kind == "vosr":
        if not profile.has_torch_25:
            refusal = "VOSR 2.0 needs PyTorch 2.5 or newer in the engine."
        else:
            try:
                # Real vosr_sr.load() passes kandinsky_sr.memory_reading() as gpu_free.
                gpu_free = (
                    profile.total_memory_bytes
                    if profile.device_id == "mps"
                    else profile.free_memory_bytes
                )
                plan = vosr_sr.choose_plan(
                    profile.device_id,
                    gpu_free,
                    profile.free_ram_bytes,
                    vae_tile=vosr_sr.DEFAULT_VAE_TILE,
                    total_ram=profile.total_ram_bytes,
                )
                admitted = True
                admitted_plan = plan.sentence()
                plan_need = round(plan.need_bytes / GIB, 2)
                host_need = 8.15 if plan.offload else 4.7
                if profile.device_id == "mps" and profile.ram_gb == 16:
                    notes.append(
                        "58-vosr probe peaked at 5.91 GiB physical footprint and was killed by Mac memory guard (swap > 2 GB/60s)"
                    )
            except vosr_sr.VosrRefused as exc:
                refusal = str(exc)

    est_s, est_label = estimate_bundle_time("photo_bundle", model.model_id, profile)
    return AuditRow(
        machine_id=profile.machine_id,
        backend=profile.backend,
        device_id=profile.device_id,
        vram_gb=profile.vram_gb,
        free_vram_gb=profile.free_vram_gb,
        ram_gb=profile.ram_gb,
        free_ram_gb=profile.free_ram_gb,
        unified=profile.unified,
        model_id=model.model_id,
        model_name=model.name,
        category=entry.category,
        offered=offered,
        recommended=bool(roles),
        default_role=",".join(roles),
        fit_label=fit_label,
        admitted=admitted,
        admitted_plan=admitted_plan,
        plan_need_gb=plan_need,
        host_ram_need_gb=host_need,
        refusal_text=refusal or (unavail[0] if unavail else ""),
        estimated_time_s=est_s,
        estimated_time_label=est_label,
        notes="; ".join(notes),
    )


def _eval_video_model(
    entry: CatalogEntry, profile: MachineProfile, bundle_picks: dict[str, str]
) -> AuditRow:
    model: CatalogVideoModel = entry.raw
    unavail = _video_bundle_unavailable(model, profile)
    offered = unavail is None
    fit_label = unavail[1] if unavail else "Runs well here"
    roles = [
        k for k, mid in bundle_picks.items() if k.endswith("_video_ai") and mid == model.model_id
    ]
    notes: list[str] = []
    admitted = False
    admitted_plan = ""
    plan_need: float | None = None
    host_need: float | None = None
    refusal = ""

    if model.engine_kind == "kandinsky_vsr":
        if not profile.has_torch_25 or not profile.has_diffusers_42:
            refusal = (
                "Kandinsky VSR 2.0 is unavailable with this engine's PyTorch or Diffusers version."
            )
        elif profile.device_id == "mps":
            free_b = min(profile.total_memory_bytes, profile.free_ram_bytes)
            plan, need = kvsr_plans.choose_plan(free_b, "mps", 2.0)
            if plan is not None:
                admitted = True
                admitted_plan = f"2x {plan.describe()} (4x refused on Mac)"
                plan_need = round(need / GIB, 2)
                notes.append("4x not supported on Apple Metal")
            else:
                refusal = kvsr_plans.refusal(free_b, need, "mps", "RAM available", 2.0)
                plan_need = round(need / GIB, 2)
        elif profile.device_id.startswith("cuda"):
            free_b = profile.free_memory_bytes
            plan2, need2 = kvsr_plans.choose_plan(free_b, "cuda", 2.0)
            plan4, need4 = kvsr_plans.choose_plan(free_b, "cuda", 4.0)
            if plan2 is not None:
                admitted = True
                p4_desc = (
                    f"4x={plan4.name} ({need4 / GIB:.1f} GiB)"
                    if plan4
                    else f"4x refused (needs {need4 / GIB:.1f} GiB)"
                )
                admitted_plan = f"2x={plan2.name} ({need2 / GIB:.1f} GiB); {p4_desc}"
                plan_need = round(need2 / GIB, 2)
                if plan2.staged:
                    host_need = 9.0
                    if host_need > profile.free_ram_gb:
                        notes.append("staged host cache may exceed 8 GB RAM")
            else:
                refusal = kvsr_plans.refusal(free_b, need2, "cuda", profile.device_id, 2.0)
                plan_need = round(need2 / GIB, 2)
        else:
            refusal = "Kandinsky VSR 2.0 runs on Apple Metal, NVIDIA CUDA or AMD ROCm."
    elif model.engine_kind == "flashvsr":
        if profile.device_id == "mps" and profile.has_mlx:
            budget = int(profile.total_memory_bytes * FLASHVSR_MPS_FRACTION)
            try:
                tile_plan = flashvsr_plan_tiles(
                    1920, 1080, n_frames=37, backend="mps", device="mps", budget_bytes=budget
                )
                admitted = True
                admitted_plan = (
                    f"MLX 1080p {len(tile_plan.tiles)} tiles "
                    f"{tile_plan.tile_width}x{tile_plan.tile_height} (budget {budget / GIB:.2f} GiB)"
                )
                plan_need = round(budget / GIB, 2)
            except RuntimeError as exc:
                refusal = str(exc)
                plan_need = round(budget / GIB, 2)
        elif profile.device_id.startswith("cuda") and profile.has_torch_25:
            backend = "rocm" if profile.backend == "rocm" else "cuda"
            budget = int(profile.free_memory_bytes * FLASHVSR_DISCRETE_FRACTION)
            try:
                tile_plan = flashvsr_plan_tiles(
                    1920,
                    1080,
                    n_frames=37,
                    backend=backend,
                    device=profile.device_id,
                    budget_bytes=budget,
                )
                admitted = True
                admitted_plan = (
                    f"{backend.upper()} 1080p {len(tile_plan.tiles)} tiles "
                    f"{tile_plan.tile_width}x{tile_plan.tile_height} (budget {budget / GIB:.2f} GiB)"
                )
                plan_need = round(budget / GIB, 2)
            except RuntimeError as exc:
                refusal = str(exc)
                plan_need = round(budget / GIB, 2)
        else:
            refusal = "FlashVSR requires Apple Silicon (macOS arm64), NVIDIA CUDA, or AMD ROCm."
    elif model.engine_kind == "seedvr2":
        if not profile.has_torch_25 or profile.backend in ("directml", "xpu", "openvino", "npu"):
            refusal = "SeedVR2 requires a compatible CUDA, ROCm or Metal engine."
        else:
            splan = seed_memory_plan(profile.device_id, low_memory=True)
            admitted = True  # SeedVR2 has NO upfront memory admission check!
            admitted_plan = (
                f"no admission check · clip={splan.clip_frames} vae_tile={splan.vae_tile_size} "
                f"swap_blocks={splan.blocks_to_swap} offload={splan.offload_tensors}"
            )
            plan_need = float(model.min_unified_memory_gb if profile.unified else model.min_vram_gb)
            if model.model_id.startswith("seedvr2_7b"):
                host_need = 11.3
            elif model.model_id == "seedvr2_3b_q4":
                host_need = 7.1
            if profile.backend == "cpu":
                notes.append("NO VRAM/RAM/CPU admission gate: UI & engine allow SeedVR2 on CPU")
            elif profile.unified and profile.ram_gb < model.min_unified_memory_gb:
                notes.append(
                    f"NO Mac RAM gate: {profile.ram_gb} GB < min_unified {model.min_unified_memory_gb} GB (OOM risk)"
                )
            elif not profile.unified and profile.vram_gb < model.min_vram_gb:
                notes.append(
                    f"NO VRAM gate: {profile.vram_gb:g} GB < min_vram {model.min_vram_gb} GB (OOM risk)"
                )
            if host_need and host_need > profile.free_ram_gb and not profile.unified:
                notes.append(
                    f"measured host RAM {host_need} GiB > {profile.free_ram_gb} GiB free RAM"
                )
            if model.model_id == "seedvr2_3b_fp8" and profile.unified:
                notes.append("FP8 description targets CUDA/ROCm; Best picks it on 24-36 GB Macs")

    est_s, est_label = estimate_bundle_time("video", model.model_id, profile)
    return AuditRow(
        machine_id=profile.machine_id,
        backend=profile.backend,
        device_id=profile.device_id,
        vram_gb=profile.vram_gb,
        free_vram_gb=profile.free_vram_gb,
        ram_gb=profile.ram_gb,
        free_ram_gb=profile.free_ram_gb,
        unified=profile.unified,
        model_id=model.model_id,
        model_name=model.name,
        category=entry.category,
        offered=offered,
        recommended=bool(roles),
        default_role=",".join(roles),
        fit_label=fit_label,
        admitted=admitted,
        admitted_plan=admitted_plan,
        plan_need_gb=plan_need,
        host_ram_need_gb=host_need,
        refusal_text=refusal or (unavail[0] if unavail else ""),
        estimated_time_s=est_s,
        estimated_time_label=est_label,
        notes="; ".join(notes),
    )


def _eval_interp_or_audio(entry: CatalogEntry, profile: MachineProfile) -> AuditRow:
    model: CatalogVideoModel = entry.raw
    if entry.category == "interpolation":
        target = rife_device_for(profile.device_id)
        notes = ""
        if target.type == "cpu" and profile.backend != "cpu":
            notes = f"{profile.backend} routes RIFE to CPU"
        est_s, est_label = estimate_bundle_time("interpolation", model.model_id, profile)
        return AuditRow(
            machine_id=profile.machine_id,
            backend=profile.backend,
            device_id=profile.device_id,
            vram_gb=profile.vram_gb,
            free_vram_gb=profile.free_vram_gb,
            ram_gb=profile.ram_gb,
            free_ram_gb=profile.free_ram_gb,
            unified=profile.unified,
            model_id=model.model_id,
            model_name=model.name,
            category=entry.category,
            offered=True,
            recommended=True,
            default_role="default_interp",
            fit_label="Runs well here",
            admitted=True,
            admitted_plan=f"RIFE on {target.type} (OOM falls back to CPU)",
            plan_need_gb=float(model.min_vram_gb) if not profile.unified else None,
            host_ram_need_gb=None,
            refusal_text="",
            estimated_time_s=est_s,
            estimated_time_label=est_label,
            notes=notes,
        )
    # Audio denoise (always CPU ONNX Runtime).
    is_default = model.model_id == "deepfilternet3"
    return AuditRow(
        machine_id=profile.machine_id,
        backend=profile.backend,
        device_id=profile.device_id,
        vram_gb=profile.vram_gb,
        free_vram_gb=profile.free_vram_gb,
        ram_gb=profile.ram_gb,
        free_ram_gb=profile.free_ram_gb,
        unified=profile.unified,
        model_id=model.model_id,
        model_name=model.name,
        category="audio",
        offered=True,
        recommended=is_default,
        default_role="default_audio" if is_default else "",
        fit_label="Runs well here · CPU",
        admitted=True,
        admitted_plan="CPU ONNX Runtime (8s chunks)",
        plan_need_gb=None,
        host_ram_need_gb=0.3,
        refusal_text="",
        estimated_time_s=None,
        estimated_time_label="",
        notes="",
    )


def _eval_edit_model(
    entry: CatalogEntry, profile: MachineProfile, default_edit_id: str
) -> AuditRow:
    model: dict = entry.raw
    addon = speed_addon(model["family"], "lightning")
    quick = addon is not None
    notes: list[str] = []

    if not _can_edit_device(profile):
        offered = False
        fit_label = "No editing GPU (CUDA/ROCm/Metal required)"
        admitted = False
        admitted_plan = ""
        plan_need = None
        host_need = None
        refusal = "Editing requires Apple Silicon Metal or a CUDA/ROCm GPU."
        if model.get("cpu_only"):
            notes.append("cpu_only model blocked on non-CUDA/MPS hardware")
    else:
        fit = _edit_fit_ui(model, profile, quick=quick, addon=addon)
        offered = fit != "too_heavy"
        fit_label = {
            "runs": "Fits this computer",
            "heavy": "Needs most of the memory",
            "too_heavy": "Too heavy for this computer",
            "unknown": "",
        }[fit]
        rec_size = _edit_recommended_size_ui(model, profile, addon if quick else None)
        mem = _make_edit_memory(profile)
        try:
            plan = plan_or_suggest_alternative(
                model,
                addon if quick else None,
                mem,
                {"max_dimension": rec_size},
            )
            admitted = True
            flags = []
            if plan.vae_tiling:
                flags.append("vae_tiling")
            if plan.stream_text_encoder:
                flags.append("stream_te")
            if plan.stream_dit_blocks:
                flags.append("stream_dit")
            flag_str = f" [{','.join(flags)}]" if flags else ""
            admitted_plan = (
                f"{plan.max_dimension}px te={plan.text_encoder} vae={plan.vae} "
                f"offload={plan.offload} gpu_budget={plan.gpu_budget / GIB:.2f}GiB{flag_str}"
            )
            plan_need = (
                round(plan.gpu_budget / GIB, 2)
                if not profile.unified
                else round(plan.required_ram / GIB, 2)
            )
            host_need = round(plan.required_ram / GIB, 2)
            refusal = ""

            # Flag discrete GPU budget < diffusion weight size (hidden offload without host RAM accounting).
            if (
                not profile.unified
                and not model.get("cpu_only")
                and not edit_memory.is_kandinsky_i2i(model)
            ):
                diff_bytes = _edit_role_bytes(model, "diffusion") + (
                    edit_memory.lora_size(edit_memory.with_addon(model, addon))
                    if quick and addon
                    else 0
                )
                if diff_bytes > plan.gpu_budget:
                    notes.append(
                        f"diffusion {diff_bytes / GIB:.2f} GiB > gpu_budget {plan.gpu_budget / GIB:.2f} GiB "
                        f"(streams from RAM, host RAM need undercounted at {host_need:.2f} GiB)"
                    )
        except (MemoryError, ValueError) as exc:
            admitted = False
            admitted_plan = ""
            plan_need = float(
                model.get("min_unified_memory_gb" if profile.unified else "min_vram_gb", 0)
            )
            host_need = None
            refusal = str(exc)

    est_s, est_label = estimate_bundle_time(
        "edit", model["model_id"], profile, cpu_only=bool(model.get("cpu_only")), quick=quick
    )
    return AuditRow(
        machine_id=profile.machine_id,
        backend=profile.backend,
        device_id=profile.device_id,
        vram_gb=profile.vram_gb,
        free_vram_gb=profile.free_vram_gb,
        ram_gb=profile.ram_gb,
        free_ram_gb=profile.free_ram_gb,
        unified=profile.unified,
        model_id=model["model_id"],
        model_name=model["name"],
        category="edit",
        offered=offered,
        recommended=model["model_id"] == default_edit_id,
        default_role="default_edit" if model["model_id"] == default_edit_id else "",
        fit_label=fit_label,
        admitted=admitted,
        admitted_plan=admitted_plan,
        plan_need_gb=plan_need,
        host_ram_need_gb=host_need,
        refusal_text=refusal,
        estimated_time_s=est_s,
        estimated_time_label=est_label,
        notes="; ".join(notes),
    )


def _eval_reflection_model(
    entry: CatalogEntry, profile: MachineProfile, default_dereflect_id: str
) -> AuditRow:
    model: dict = entry.raw
    if not _can_edit_device(profile):
        offered = False
        fit_label = "No editing GPU (CUDA/ROCm/Metal required)"
        admitted = False
        admitted_plan = ""
        plan_need = None
        host_need = None
        refusal = "Reflections requires Apple Silicon Metal or a CUDA/ROCm GPU."
    else:
        if profile.unified and not model.get("min_unified_memory_gb"):
            fit = "too_heavy"
        else:
            fit = _edit_fit_ui(model, profile)
        offered = fit != "too_heavy"
        fit_label = {
            "runs": "Fits this computer",
            "heavy": "Needs most of the memory",
            "too_heavy": "Not offered on a Mac"
            if profile.unified and not model.get("min_unified_memory_gb")
            else "Too heavy for this computer",
            "unknown": "",
        }[fit]
        mem = _make_edit_memory(profile)
        try:
            plan = dereflect.plan_dereflect(model, mem)
            admitted = True
            admitted_plan = (
                f"768px vae={plan.vae} gpu_budget={plan.gpu_budget / GIB:.2f}GiB "
                f"req_ram={plan.required_ram / GIB:.2f}GiB"
            )
            plan_need = (
                round(plan.gpu_budget / GIB, 2)
                if not profile.unified
                else round(plan.required_ram / GIB, 2)
            )
            host_need = round(plan.required_ram / GIB, 2)
            refusal = ""
        except dereflect.DereflectRefused as exc:
            admitted = False
            admitted_plan = ""
            plan_need = float(
                model.get("min_unified_memory_gb" if profile.unified else "min_vram_gb", 0)
            )
            host_need = None
            refusal = str(exc)

    est_s, est_label = estimate_bundle_time("reflection", model["model_id"], profile)
    return AuditRow(
        machine_id=profile.machine_id,
        backend=profile.backend,
        device_id=profile.device_id,
        vram_gb=profile.vram_gb,
        free_vram_gb=profile.free_vram_gb,
        ram_gb=profile.ram_gb,
        free_ram_gb=profile.free_ram_gb,
        unified=profile.unified,
        model_id=model["model_id"],
        model_name=model["name"],
        category="reflection",
        offered=offered,
        recommended=model["model_id"] == default_dereflect_id,
        default_role="default_dereflect" if model["model_id"] == default_dereflect_id else "",
        fit_label=fit_label,
        admitted=admitted,
        admitted_plan=admitted_plan,
        plan_need_gb=plan_need,
        host_ram_need_gb=host_need,
        refusal_text=refusal,
        estimated_time_s=est_s,
        estimated_time_label=est_label,
        notes="",
    )


def run_audit(profiles: list[MachineProfile] | None = None) -> list[AuditRow]:
    """Run the real-code audit across all profiles and catalog entries."""
    profiles = profiles if profiles is not None else build_machine_profiles()
    entries = all_catalog_entries()
    rows: list[AuditRow] = []

    for profile in profiles:
        desktop_up = _desktop_upscaler_picks(profile)
        python_up = _python_upscaler_picks(profile)
        desktop_fix = _desktop_fix_picks(profile)
        bundle_picks = _desktop_bundle_picks(profile)
        default_edit = _recommend_edit_model_ui(profile)
        default_dereflect = _dereflect_default_ui(profile)

        for entry in entries:
            if entry.category in ("upscale", "fix", "step"):
                rows.append(_eval_classic_model(entry, profile, desktop_up, python_up, desktop_fix))
            elif entry.category == "photo_bundle":
                rows.append(_eval_photo_bundle(entry, profile, bundle_picks))
            elif entry.category == "video":
                rows.append(_eval_video_model(entry, profile, bundle_picks))
            elif entry.category in ("interpolation", "audio"):
                rows.append(_eval_interp_or_audio(entry, profile))
            elif entry.category == "edit":
                rows.append(_eval_edit_model(entry, profile, default_edit))
            elif entry.category == "reflection":
                rows.append(_eval_reflection_model(entry, profile, default_dereflect))
    return rows


# ---- Consistency, stale-text and measured-peak drift checks ----------------------------------


def _check_stale_requirement_text() -> list[Finding]:
    """Catch hardcoded GB numbers in UI/catalog prose that disagree with catalog fields."""
    findings: list[Finding] = []
    model_sizes = ROOT / "desktop" / "src" / "ModelSizes.svelte"
    if model_sizes.is_file():
        text = model_sizes.read_text(encoding="utf-8")
        q8 = next(m for m in PHOTO_MODEL_CATALOG if m.model_id == "kandinsky_imagesr_2_q8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            match = re.search(r"fits\s+(\d+)\s*GB\s+Macs\s+and\s+(\d+)\s*GB\s+GPUs", line)
            if match:
                mac_gb, gpu_gb = int(match.group(1)), int(match.group(2))
                if gpu_gb != q8.min_vram_gb or mac_gb != q8.min_unified_memory_gb:
                    findings.append(
                        Finding(
                            kind="stale_requirement_text",
                            severity="high",
                            model_id=q8.model_id,
                            machine_id="all",
                            location=f"desktop/src/ModelSizes.svelte:{lineno}",
                            detail=(
                                f"Hardcoded 'fits {mac_gb} GB Macs and {gpu_gb} GB GPUs' "
                                f"disagrees with catalog min_unified={q8.min_unified_memory_gb} GB, "
                                f"min_vram={q8.min_vram_gb} GB (lane 134)."
                            ),
                        )
                    )
    photo_bundles = ROOT / "desktop" / "src" / "lib" / "photoBundles.ts"
    if photo_bundles.is_file():
        for lineno, line in enumerate(
            photo_bundles.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if "needs 10 GB of GPU memory" in line:
                findings.append(
                    Finding(
                        kind="stale_requirement_text",
                        severity="low",
                        model_id="kandinsky_imagesr_2_q8",
                        machine_id="all",
                        location=f"desktop/src/lib/photoBundles.ts:{lineno}",
                        detail="Doc comment still cites 'needs 10 GB of GPU memory' (catalog is 4 GB).",
                    )
                )
    return findings


def _check_measured_peaks(rows: list[AuditRow]) -> list[Finding]:
    """Compare admitted plan needs against recorded hardware measurements."""
    findings: list[Finding] = []
    by_key = {(r.machine_id, r.model_id): r for r in rows}

    # 1. VOSR 2.0 resident vs tables.txt measured peaks (4.871 GiB alloc at 4096 px, vt=512;
    #    5.349-5.888 GiB alloc untiled at 1024 px; offload 2.890 GiB alloc + 8.15 GiB host RAM).
    if ("cuda-6g-ram16g", "vosr_2") in by_key:
        r = by_key[("cuda-6g-ram16g", "vosr_2")]
        if r.admitted and "GPU resident" in r.admitted_plan:
            findings.append(
                Finding(
                    kind="measured_peak_mismatch",
                    severity="high",
                    model_id="vosr_2",
                    machine_id="cuda-6g-ram16g",
                    location="src/localsr/core/vosr_sr.py:89-91",
                    detail=(
                        "Admits GPU resident at 5.0 GiB free (6 GB card has 5.4 GiB free), "
                        "but tables.txt:399 measured 4.871 GiB allocated at 4096 px (vt=512), "
                        "leaving < 0.55 GiB for PyTorch allocator reserve (~10-17% -> OOM risk)."
                    ),
                )
            )
    if ("mps-16g", "vosr_2") in by_key:
        r = by_key[("mps-16g", "vosr_2")]
        if r.admitted:
            findings.append(
                Finding(
                    kind="measured_peak_mismatch",
                    severity="high",
                    model_id="vosr_2",
                    machine_id="mps-16g",
                    location="src/localsr/core/vosr_sr.py:70-84",
                    detail=(
                        "Admits on 16 GB Mac (needs 5.0 GiB Metal working set), but 58-vosr/REPORT.md:36 "
                        "peaked at 5.58-5.91 GiB physical footprint and was killed by the Mac memory guard "
                        "(swap grew 2.1 GB in 60 s)."
                    ),
                )
            )

    # 2. Kandinsky ImageSR Q8 on 4 GB GPU vs KLM measurements.
    if ("cuda-4g-ram16g", "kandinsky_imagesr_2_q8") in by_key:
        r = by_key[("cuda-4g-ram16g", "kandinsky_imagesr_2_q8")]
        if r.admitted and r.plan_need_gb is not None and r.plan_need_gb >= 3.3:
            findings.append(
                Finding(
                    kind="measured_peak_mismatch",
                    severity="medium",
                    model_id="kandinsky_imagesr_2_q8",
                    machine_id="cuda-4g-ram16g",
                    location="src/localsr/image_models/kandinsky_sr/lowmem.py:590,614",
                    detail=(
                        f"Admits whole_vae plan ({r.plan_need_gb} GiB) on 4 GB card (3.5 GiB free); "
                        "only 0.19 GiB margin before banded savers (2.15 GiB). On 3 GB cards, "
                        "savers (2.15 GiB) and small (1.85 GiB) fit KLM 3 GB/2 GB caps yet UI hides Q8."
                    ),
                )
            )

    # 3. FlashVSR v1.1 on 12 GB discrete GPU: catalog min_vram_gb=12, but 0.70 * 10.8 GiB = 7.56 GiB.
    if ("cuda-12g-ram16g", "flashvsr_v11") in by_key:
        r = by_key[("cuda-12g-ram16g", "flashvsr_v11")]
        if not r.admitted:
            findings.append(
                Finding(
                    kind="measured_peak_mismatch",
                    severity="high",
                    model_id="flashvsr_v11",
                    machine_id="cuda-12g-ram16g",
                    location="src/localsr/video_models/flashvsr/engine.py:69-71,411",
                    detail=(
                        f"Catalog sets min_vram_gb=12, but plan_tiles uses 0.70 * free VRAM "
                        f"({r.plan_need_gb} GiB) against ROCM_FIXED=4.84 GB and refuses 1080p: {r.refusal_text}"
                    ),
                )
            )

    # 4. HVI-CIDNet Low light on 6 GB discrete GPU: vram_estimate_mb=7450 was derived for MPS 0.62 cap.
    if ("cuda-6g-ram16g", "cidnet_lowlight") in by_key:
        r = by_key[("cuda-6g-ram16g", "cidnet_lowlight")]
        if not r.offered:
            findings.append(
                Finding(
                    kind="measured_peak_mismatch",
                    severity="medium",
                    model_id="cidnet_lowlight",
                    machine_id="cuda-6g-ram16g",
                    location="src/localsr/core/model_catalog.py:1158-1164",
                    detail=(
                        "Measured peak is 4.5 GiB; vram_estimate_mb=7450 was scaled by 1/0.62 for MPS, "
                        "which needlessly hides Low light on 6 GB discrete GPUs (0.90 headroom = 5.4 GiB > 4.5 GiB)."
                    ),
                )
            )

    # 5. Speed estimate drift against recorded measurements (modelTime.ts).
    if ("mps-16g", "kandinsky_imagesr_2_q8") in by_key:
        r = by_key[("mps-16g", "kandinsky_imagesr_2_q8")]
        if r.estimated_time_s is not None and r.estimated_time_s < 400.0:
            findings.append(
                Finding(
                    kind="speed_estimate_drift",
                    severity="high",
                    model_id="kandinsky_imagesr_2_q8",
                    machine_id="mps-16g",
                    location="desktop/src/lib/modelTime.ts:189-199,424-426",
                    detail=(
                        f"Cold-start estimate is {r.estimated_time_s:.0f} s for 1 MP->16 MP (4x), "
                        "but docs/models/kandinsky-imagesr.md:129 measured 13-14 min (~800 s) on M1 Pro (~7x off); "
                        "also hardwareDurationMultiplier regexes never match 'Apple GPU (Metal)'."
                    ),
                )
            )
    if ("mps-16g", "windowseat_q2") in by_key:
        r = by_key[("mps-16g", "windowseat_q2")]
        if r.estimated_time_s is not None and r.estimated_time_s < 200.0:
            findings.append(
                Finding(
                    kind="speed_estimate_drift",
                    severity="medium",
                    model_id="windowseat_q2",
                    machine_id="mps-16g",
                    location="desktop/src/lib/modelTime.ts:441-443",
                    detail=(
                        f"Cold-start estimate is {r.estimated_time_s:.0f} s for 12 MP (2 tiles), "
                        "but dereflect.py:73 measured 146-160 s per tile (~300 s for 12 MP) on M1 Pro."
                    ),
                )
            )

    return findings


def collect_findings(rows: list[AuditRow]) -> list[Finding]:
    """Summarize all friction points and drift checks found in ``rows``."""
    findings: list[Finding] = []
    findings.extend(_check_stale_requirement_text())
    findings.extend(_check_measured_peaks(rows))

    for r in rows:
        if r.offered and not r.admitted:
            findings.append(
                Finding(
                    kind="offered_but_refused",
                    severity="critical" if r.recommended else "high",
                    model_id=r.model_id,
                    machine_id=r.machine_id,
                    location=f"{r.category}/{r.model_id}",
                    detail=f"UI offers ({r.fit_label}) but real admission refuses: {r.refusal_text}",
                )
            )
        if (
            not r.offered
            and r.admitted
            and r.category in ("photo_bundle", "video", "edit", "reflection")
        ):
            findings.append(
                Finding(
                    kind="hidden_but_admitted",
                    severity="medium",
                    model_id=r.model_id,
                    machine_id=r.machine_id,
                    location=f"{r.category}/{r.model_id}",
                    detail=f"UI blocks ({r.fit_label}) yet real backend admits: {r.admitted_plan}",
                )
            )
        if r.recommended and not r.offered:
            findings.append(
                Finding(
                    kind="default_too_heavy",
                    severity="critical",
                    model_id=r.model_id,
                    machine_id=r.machine_id,
                    location=f"{r.category}/{r.model_id}",
                    detail=f"Recommended for {r.default_role} despite fit '{r.fit_label}'",
                )
            )
        if (
            "NO VRAM/RAM/CPU admission gate" in r.notes
            or "NO VRAM gate" in r.notes
            or "NO Mac RAM gate" in r.notes
        ):
            findings.append(
                Finding(
                    kind="missing_admission_gate",
                    severity="critical" if r.recommended else "high",
                    model_id=r.model_id,
                    machine_id=r.machine_id,
                    location="desktop/src/lib/videoEngines.ts:87-96",
                    detail=r.notes,
                )
            )
        if "presets.py picks" in r.notes or "desktop picks" in r.notes:
            findings.append(
                Finding(
                    kind="preset_drift",
                    severity="medium",
                    model_id=r.model_id,
                    machine_id=r.machine_id,
                    location="src/localsr/core/presets.py:187 vs desktop/src/lib/hardwarePreset.ts:237",
                    detail=r.notes,
                )
            )
        if "diffusion " in r.notes and "> gpu_budget" in r.notes:
            findings.append(
                Finding(
                    kind="over_budget_admission",
                    severity="high" if r.recommended else "medium",
                    model_id=r.model_id,
                    machine_id=r.machine_id,
                    location="src/localsr/core/edit_memory.py:488,655",
                    detail=r.notes,
                )
            )
    return findings


# ---- Output formatters -----------------------------------------------------------------------


CSV_FIELDS = (
    "machine_id",
    "backend",
    "device_id",
    "vram_gb",
    "free_vram_gb",
    "ram_gb",
    "free_ram_gb",
    "unified",
    "model_id",
    "model_name",
    "category",
    "offered",
    "recommended",
    "default_role",
    "fit_label",
    "admitted",
    "admitted_plan",
    "plan_need_gb",
    "host_ram_need_gb",
    "refusal_text",
    "estimated_time_s",
    "estimated_time_label",
    "notes",
)


def format_csv(rows: list[AuditRow]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_FIELDS)
    writer.writeheader()
    for row in rows:
        writer.writerow(asdict(row))
    return buf.getvalue()


def format_json(rows: list[AuditRow], findings: list[Finding]) -> str:
    return json.dumps(
        {
            "machines": len({r.machine_id for r in rows}),
            "models": len({r.model_id for r in rows}),
            "rows": [asdict(r) for r in rows],
            "findings": [asdict(f) for f in findings],
        },
        indent=2,
    )


def format_markdown(rows: list[AuditRow], findings: list[Finding]) -> str:
    machines = sorted({r.machine_id for r in rows})
    models = sorted({r.model_id for r in rows})
    by_kind: dict[str, int] = {}
    for f in findings:
        by_kind[f.kind] = by_kind.get(f.kind, 0) + 1

    lines = [
        "# Hardware Tiers Audit Matrix",
        "",
        f"Simulated **{len(machines)}** hardware profiles × **{len(models)}** catalog models "
        f"= **{len(rows)}** machine/model evaluations.",
        "",
        "## Findings summary",
        "",
        "| Finding kind | Count |",
        "| --- | ---: |",
    ]
    for kind, count in sorted(by_kind.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"| `{kind}` | {count} |")

    lines.extend(
        [
            "",
            "## Defaults and key models by machine",
            "",
            "| Machine | Backend | VRAM / RAM | Quick photo | Best photo | Photo AI (Quick/Best) | Video AI (Quick/Best) | Default Edit | Offered-but-refused |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | ---: |",
        ]
    )
    by_machine: dict[str, list[AuditRow]] = {}
    for r in rows:
        by_machine.setdefault(r.machine_id, []).append(r)

    for mid in machines:
        mrows = by_machine[mid]
        first = mrows[0]

        def _role(tag: str, rows_for_machine: list[AuditRow] = mrows) -> str:
            return next(
                (r.model_id for r in rows_for_machine if tag in r.default_role.split(",")),
                "—",
            )

        mem_col = (
            f"{first.ram_gb} GB unified (MPS {first.vram_gb:g} GiB)"
            if first.unified
            else f"{first.ram_gb} GB RAM"
            if first.backend == "cpu"
            else f"{first.vram_gb:g} GB / {first.ram_gb} GB RAM"
        )
        obr = sum(1 for r in mrows if r.offered and not r.admitted)
        lines.append(
            f"| `{mid}` | {first.backend} | {mem_col} | `{_role('quick_photo')}` | "
            f"`{_role('best_photo')}` | `{_role('quick_photo_bundle')}` / `{_role('best_photo_bundle')}` | "
            f"`{_role('quick_video_ai')}` / `{_role('best_video_ai')}` | `{_role('default_edit')}` | {obr} |"
        )

    lines.extend(
        [
            "",
            "## Key heavy models (plan, memory need, host RAM, cold-start estimate)",
            "",
            "| Machine | Model | Offered | Admitted | Plan / Refusal | Device need (GiB) | Host RAM (GiB) | Cold-start est |",
            "| --- | --- | --- | --- | --- | ---: | ---: | --- |",
        ]
    )
    spotlight_models = {
        "kandinsky_imagesr_2_q8",
        "vosr_2",
        "kandinsky_vsr_2_q8",
        "flashvsr_v11",
        "seedvr2_3b_q4",
        "qwen_edit_2511_q2_k",
        "flux2_klein_4b_q4_0",
        "kandinsky_5_i2i_lite_int8",
    }
    spotlight_machines = {
        "cuda-2g-ram8g",
        "cuda-4g-ram8g",
        "cuda-4g-ram16g",
        "cuda-6g-ram16g",
        "cuda-8g-ram16g",
        "cuda-12g-ram16g",
        "cuda-16g-ram16g",
        "cuda-24g-ram32g",
        "mps-8g",
        "mps-16g",
        "mps-24g",
        "mps-36g",
        "mps-48g",
        "cpu-ram8g",
        "cpu-ram16g",
    }
    for r in rows:
        if r.machine_id not in spotlight_machines or r.model_id not in spotlight_models:
            continue
        plan_or_ref = r.admitted_plan if r.admitted else f"REFUSED: {r.refusal_text[:72]}"
        dev_need = f"{r.plan_need_gb:.2f}" if r.plan_need_gb is not None else "—"
        host_need = f"{r.host_ram_need_gb:.2f}" if r.host_ram_need_gb is not None else "—"
        est = r.estimated_time_label or "—"
        lines.append(
            f"| `{r.machine_id}` | `{r.model_id}` | {'yes' if r.offered else 'no'} | "
            f"{'yes' if r.admitted else 'no'} | {plan_or_ref} | {dev_need} | {host_need} | {est} |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit LocalSR hardware tiers across all models.")
    parser.add_argument(
        "--format",
        choices=("md", "csv", "json"),
        default="md",
        help="Output format (default: md).",
    )
    parser.add_argument("--output", type=Path, default=None, help="Write output to this file.")
    parser.add_argument(
        "--backend",
        default="",
        help="Optional comma-separated backend filter (e.g. cuda,mps,cpu).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit 1 when any drift/consistency findings are present (for CI).",
    )
    args = parser.parse_args(argv)

    profiles = build_machine_profiles()
    if args.backend:
        wanted = {b.strip().lower() for b in args.backend.split(",") if b.strip()}
        profiles = [p for p in profiles if p.backend in wanted]

    rows = run_audit(profiles)
    findings = collect_findings(rows)

    if args.format == "csv":
        rendered = format_csv(rows)
    elif args.format == "json":
        rendered = format_json(rows, findings)
    else:
        rendered = format_markdown(rows, findings)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)

    if args.check and findings:
        sys.stderr.write(f"hardware_tiers --check: {len(findings)} finding(s)\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
