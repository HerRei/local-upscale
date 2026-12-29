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
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from localsr.core import (  # noqa: E402
    dereflect,
    edit_memory,
    kandinsky_sr,
    lowlight,
    seedvr2_photo,
    steppe_sr,
    vosr_sr,
)
from localsr.core.coreml_runtime import coreml_units_for_checkpoint  # noqa: E402
from localsr.core.hardware import _recommended_tiles  # noqa: E402
from localsr.core.image_edit import (  # noqa: E402
    edit_catalog,
    plan_or_suggest_alternative,
    preview_edits,
    speed_addon,
    step_models,
)
from localsr.core.inference import (  # noqa: E402
    CPU_ONLY_ON_OTHER_BACKENDS,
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
from localsr.core.video_memory import choose_video_bundle_from_preview, preview_video_bundle  # noqa: E402
from localsr.video_models.flashvsr.engine import (  # noqa: E402
    DISCRETE_BUDGET_FRACTION as FLASHVSR_DISCRETE_FRACTION,
)
from localsr.video_models.flashvsr.engine import (  # noqa: E402
    MAC_COMPACT_TILE,
    plan_mac_memory,
)
from localsr.video_models.flashvsr.engine import plan_tiles as flashvsr_plan_tiles  # noqa: E402
from localsr.video_models.kandinsky_vsr import plans as kvsr_plans  # noqa: E402
from localsr.video_models.rife.engine import torch_device_for as rife_device_for  # noqa: E402

GIB = 1024**3
MIB = 1024**2
# Mirror of modelTime.ts LIVE_SECONDS_PER_FRAME (Live ×2 per 720p frame, M1 Pro, encoder included).
LIVE_SECONDS_PER_FRAME = 0.05

# Measured runs the gates and estimates are held against (shared with the desktop drift test),
# and the simulated Python admissions the desktop test compares its own gates with.
MEASUREMENTS_PATH = ROOT / "desktop" / "src" / "lib" / "hardwareMeasurements.json"
FIXTURE_PATH = ROOT / "desktop" / "src" / "lib" / "hardwareTiers.fixture.json"
HEAVY_CATEGORIES = ("photo_bundle", "video", "edit", "reflection")

DISCRETE_VRAM_TIERS_GB = (2, 3, 4, 6, 8, 10, 11, 12, 16, 20, 22, 24)
DISCRETE_RAM_TIERS_GB = (8, 16, 32)
APPLE_UNIFIED_TIERS_GB = (8, 16, 18, 24, 32, 36, 48, 64)
CPU_RAM_TIERS_GB = (8, 16, 32, 64)
# Intel Macs on macOS 14+: 8 GB (2018-2020 MacBook Air, base Mac mini), 16 and 32 GB.
INTEL_MAC_RAM_TIERS_GB = (8, 16, 32)
INTEL_MAC_NO_EDIT = "Not in the Intel Mac edition"

# Desktop UI mirrors (desktop/src/lib/modelTime.ts, editing.ts, fixRows.ts, neuralEngine.ts).
M1_PRO_MPS_S_PER_OUTPUT_MP = 0.8337
M1_PRO_COREML_S_PER_OUTPUT_MP = 0.3878
HEAVY_SHARE = 2.0 / 3.0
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
    "winky_v2_fast_x4": 0.055,
    "winky_v2_detailed_x4": 0.3,
}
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
    # The build bundles the native editing runtime (sd-cli); the Intel Mac edition leaves it out.
    edit_runtime: bool = True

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

    # Integrated AMD Radeon APU under ROCm (shared system memory, budgeted at half of available RAM).
    rocm_apu_avail = _idle_free_ram(64)
    profiles.append(
        MachineProfile(
            machine_id="rocm-igpu-ram64g",
            backend="rocm",
            device_id="cuda:0",
            device_name="AMD Radeon 890M (ROCm)",
            vram_gb=64.0,
            free_vram_gb=round(rocm_apu_avail / 2.0, 2),
            ram_gb=64,
            free_ram_gb=rocm_apu_avail,
            unified=False,
            is_integrated=True,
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
                # Representative chip metadata from current hardware detection.
                device_name="Apple M1 Pro (Metal)",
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

    # Intel Mac edition (macos-x86_64-cpu, Labs): the CPU with PyTorch 2.2.2, the last torch
    # with Intel Mac wheels; no Metal, Neural Engine or MLX, and no editing runtime.
    for ram in INTEL_MAC_RAM_TIERS_GB:
        avail = _idle_free_ram(ram)
        profiles.append(
            MachineProfile(
                machine_id=f"intel-mac-ram{ram}g",
                backend="cpu",
                device_id="cpu",
                device_name="Intel Core i7 (CPU, Intel Mac edition)",
                vram_gb=float(ram),
                free_vram_gb=avail,
                ram_gb=ram,
                free_ram_gb=avail,
                unified=False,
                is_integrated=False,
                has_torch_25=False,
                has_diffusers_42=False,
                edit_runtime=False,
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
        if 0 < (profile.ram_gb if profile.unified else profile.vram_gb) < 15.0:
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
        # M5 uses M4's multiplier as a stand-in until measured.
        gen_boost = (
            0.72
            if re.search(r"\bm[45]\b", name)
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
    backend_factor = 1.5 if kind in ("directml", "openvino") else 1.0
    if vram_gb >= 20:
        return 0.24 * backend_factor
    if vram_gb >= 14:
        return 0.38 * backend_factor
    if vram_gb >= 10:
        return 0.52 * backend_factor
    if vram_gb >= 7:
        return 0.76 * backend_factor
    if vram_gb > 0:
        return 1.15 * backend_factor
    return 0.75 * backend_factor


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
        if mid == "localsr_live_x2_v1":
            # Neural Engine, measured with the hardware encoder: no GPU multiplier, no floor.
            secs = LIVE_SECONDS_PER_FRAME
            return secs, f"~{secs:g} s/frame (720p)"
        if "flashvsr_plus_turbo" in mid:
            base = 18.0 if profile.backend == "rocm" else 13.0
        elif "flashvsr_plus_base" in mid:
            base = 20.0
        elif "flashvsr" in mid:
            base = 25.0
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
    if kind == "photo_bundle" and mid == seedvr2_photo.PHOTO_MODEL_ID:
        # Recover: 25 s model load + 16 MP at 10.5 s/MP (T4 class), 22 s/MP (ROCm, Radeon VII)
        # or 50 s/MP (Macs: M1 Pro 16 GB, lane 441, 12 MP in 601 s, 1 MP in ~64 s).
        if profile.backend == "rocm":
            per_mp = 22.0
        elif profile.backend == "cuda":
            per_mp = 10.5 * mult / 0.38
        else:
            per_mp = 50.0 * mult
        secs = round(max(5.0, 25.0 + 16 * per_mp), 1)
        return secs, f"~{secs:g} s (1 MP->16 MP)"
    if kind == "photo_bundle":
        if mid.startswith("steppe_2_1_recursive_"):
            base = 30.0 if mid.endswith("_500m") else 18.0 if mid.endswith("_100m") else 14.0
            secs = round(max(5.0, base * mult), 1)
            return secs, f"~{secs:g} s (1 MP->16 MP)"
        base = 25 * 3.65 if "vosr" in mid else 900.0 if "bf16" in mid else 650.0
        if "vosr" not in mid and profile.device_id.startswith("cuda") and not profile.is_integrated:
            # Graphics cards gain more on ImageSR than the classic multiplier says (RX 9060 XT
            # measured); streamed small cards pay for host transfers.
            base *= 0.5 * (1.6 if profile.vram_gb < 8 else 1.0)
        secs = round(max(5.0, base * mult), 1)
        return secs, f"~{secs:g} s (1 MP->16 MP)"
    if kind == "reflection":
        base = 400.0 if "q4" in mid else 320.0 if "q3" in mid else 300.0
        secs = round(max(5.0, base * mult), 1)
        return secs, f"~{secs:g} s (12 MP)"
    if kind == "edit":
        if cpu_only and "flux2_klein" in mid:
            # FLUX.2 klein 4B on the CPU route, before a measured run (modelTime.ts).
            base = 210.0 if "q8" in mid else 180.0
        elif cpu_only or "mage_flow" in mid:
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
    if tier == HardwareTier.NPU:
        pool = [m for m in pool if m.architecture in NPU_ARCHITECTURES] or pool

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
        pool = within
        if not pool:
            continue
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


def _photo_previews(profile: MachineProfile) -> dict[str, dict]:
    # The hardware and installed runtime are inputs of the simulation. All
    # admission and memory calculations below are production implementations.
    with (
        patch.object(
            kandinsky_sr,
            "runtime_issue",
            return_value=None
            if profile.has_torch_25 and profile.has_diffusers_42
            else "missing runtime",
        ),
        patch.object(
            vosr_sr,
            "runtime_issue",
            return_value=None if profile.has_torch_25 else "missing runtime",
        ),
        patch.object(vosr_sr, "backend_for", return_value=profile.backend),
        patch.object(
            steppe_sr,
            "runtime_issue",
            return_value=None if profile.has_torch_25 else "missing runtime",
        ),
        patch.object(steppe_sr, "backend_for", return_value=profile.backend),
        patch.object(
            seedvr2_photo,
            "runtime_issue",
            return_value=None if profile.has_torch_25 else "missing runtime",
        ),
        patch.object(seedvr2_photo, "backend_for", return_value=profile.backend),
        patch.object(kandinsky_sr, "_apple_silicon", return_value=profile.unified),
        patch.object(kandinsky_sr, "_mlx_available", return_value=profile.has_mlx),
        patch("torch.cuda.is_available", return_value=False),
    ):
        previews = kandinsky_sr.preview_photo_plans(
            profile.device_id,
            total_ram=profile.total_ram_bytes,
            ram_free=profile.free_ram_bytes,
            device_total=profile.total_memory_bytes,
            device_free=profile.free_memory_bytes,
        )
    return {entry["model_id"]: entry for entry in previews}


def _video_engines(profile: MachineProfile) -> list[str]:
    """The temporal video engines the worker lists on ``profile``."""
    engines = []
    if profile.has_torch_25:
        engines.append("seedvr2")
        if profile.has_diffusers_42:
            engines.append("kandinsky_vsr")
        if profile.device_id.startswith("cuda") or profile.has_mlx:
            engines.append("flashvsr")
    return engines


def _photo_features(profile: MachineProfile) -> list[str]:
    """The photo-bundle features the worker lists on ``profile`` (see ``runtime_issue``)."""
    features = []
    if profile.has_torch_25 and profile.has_diffusers_42:
        features.append("image_kandinsky_sr")
        features.append("image_kandinsky_sr_flash")
    if profile.has_torch_25:
        features.append("image_vosr")
        features.append("image_steppe")
    return features


def _video_preview(model: CatalogVideoModel, profile: MachineProfile):
    return preview_video_bundle(
        model,
        device_id=profile.device_id,
        video_engines=_video_engines(profile),
        device_type=profile.backend,
        total_gpu_bytes=profile.total_memory_bytes,
        free_gpu_bytes=profile.free_memory_bytes,
        total_ram_bytes=profile.total_ram_bytes,
        free_ram_bytes=profile.free_ram_bytes,
    )


def _desktop_bundle_picks(profile: MachineProfile, photos: dict[str, dict]) -> dict[str, str]:
    picks = {}
    # Recover and Steppe (Labs) are chosen by hand only (hardwarePreset.ts::choosePhotoBundleForPreset).
    avail_photo = [
        m
        for m in PHOTO_MODEL_CATALOG
        if photos[m.model_id]["admitted"]
        and m.engine_kind not in (seedvr2_photo.ENGINE_KIND, steppe_sr.ENGINE_KIND)
    ]
    for quality in ("quick", "best"):
        prefer_bf16 = quality == "best" and (
            (profile.unified and profile.ram_gb >= 30)
            or (not profile.unified and not profile.is_integrated and profile.vram_gb >= 22)
            or (not profile.unified and profile.is_integrated and profile.vram_gb >= 48)
        )
        order = ("bf16", "q8") if prefer_bf16 else ("q8", "bf16")
        if avail_photo:
            chosen = next(
                (m for quant in order for m in avail_photo if quant in m.model_id), avail_photo[0]
            )
            picks[f"{quality}_photo_bundle"] = chosen.model_id
        video = choose_video_bundle_from_preview(
            [_video_preview(m, profile) for m in VIDEO_MODEL_CATALOG],
            quality,
            device_id=profile.device_id,
            total_gpu_bytes=profile.total_memory_bytes,
            total_ram_bytes=profile.total_ram_bytes,
        )
        if video:
            picks[f"{quality}_video_ai"] = video.model_id
    return picks


def _can_edit_device(profile: MachineProfile) -> bool:
    return profile.device_id == "mps" or (
        not profile.is_integrated and bool(re.fullmatch(r"cuda(?::\d+)?", profile.device_id))
    )


def _edit_probe_device(profile: MachineProfile) -> str:
    if profile.is_integrated and profile.device_id.startswith("cuda"):
        return "cpu"
    return profile.device_id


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


def _edit_previews(profile: MachineProfile) -> dict[str, dict]:
    candidates = [
        {
            "model_id": model["model_id"],
            "max_dimension": 0,
            "speed": "lightning" if speed_addon(model["family"], "lightning") else "full",
        }
        for model in edit_catalog()
    ]
    memory = _make_edit_memory(profile)
    from dataclasses import replace

    def sample(device: str):
        if device == "cpu":
            return replace(memory, gpu_total=0, gpu_free=0)
        return memory

    # CUDA and ROCm use the same PyTorch device IDs but different memory budgets.
    backend = profile.backend if profile.backend in ("cuda", "rocm") else "cuda"
    with patch.object(edit_memory, "default_discrete_backend", return_value=backend):
        return {
            entry["model_id"]: entry
            for entry in preview_edits(_edit_probe_device(profile), candidates, sampler=sample)
        }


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
        obtainable_ram=profile.free_ram_bytes if profile.unified else None,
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
        low_plan = lowlight.plan_lowlight(
            profile.device_id,
            profile.total_memory_bytes,
            free_bytes=profile.free_memory_bytes,
            host_total_bytes=profile.total_ram_bytes,
            host_free_bytes=profile.free_ram_bytes,
        )
        fit = "runs" if low_plan.admitted else "too_heavy"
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
        admitted_plan = f"lowlight {low_plan.pixels} pixels on {low_plan.execution_device}"
        plan_need = low_plan.required_bytes / GIB
        admitted = low_plan.admitted
        refusal = low_plan.reason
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
            coreml_units_for_checkpoint(
                model.model_id,
                model.architecture,
                shared_tile_statistics=model.shared_tile_statistics,
            )
            if profile.backend == "mps"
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
            notes.append("single-crop batches on tight GPUs; measured 1123 MiB peak")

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
    entry: CatalogEntry,
    profile: MachineProfile,
    bundle_picks: dict[str, str],
    preview: dict,
) -> AuditRow:
    model: CatalogPhotoModel = entry.raw
    offered = preview["admitted"]
    fit_label = "Runs well here" if offered else preview["reason_code"]
    roles = [
        k
        for k, mid in bundle_picks.items()
        if k.endswith("_photo_bundle") and mid == model.model_id
    ]
    notes = []
    admitted = False
    admitted_plan = preview["plan"]
    plan_need = round(preview["required_bytes"] / GIB, 2)
    host_need = round(preview["host_required_bytes"] / GIB, 2)
    refusal = preview["reason_code"]
    budget = profile.free_memory_bytes
    if profile.unified:
        budget = min(budget, profile.free_ram_bytes)
    if not profile.has_torch_25 or (
        model.engine_kind == "kandinsky_sr" and not profile.has_diffusers_42
    ):
        refusal = "runtime_unavailable"
    elif model.engine_kind == "kandinsky_sr":
        try:
            kandinsky_sr.admit(
                model,
                profile.device_id,
                "auto",
                total_ram=profile.total_ram_bytes,
                cuda_total=profile.total_memory_bytes,
                cuda_free=profile.free_memory_bytes,
                cuda_bf16=True,
                ram_free=profile.free_ram_bytes,
                mps_free=budget,
                # The preview's reference result (preview_photo_plans' default); Flash's need
                # grows with the result, the 4B's tiles do not.
                output_shape=(4096, 4096),
            )
            admitted = True
        except kandinsky_sr.KandinskyRefused as exc:
            refusal = str(exc)
    elif model.engine_kind == seedvr2_photo.ENGINE_KIND:
        # Recover's gate, for the 1 MP -> 16 MP reference (seedvr2_photo.admit).
        if profile.device_id.startswith("cuda") and profile.vram_gb < model.min_vram_gb:
            refusal = "installed_gpu_too_small"
        else:
            try:
                plan = seedvr2_photo.admit(
                    profile.backend,
                    total_bytes=profile.total_ram_bytes
                    if profile.unified
                    else profile.total_memory_bytes,
                    free_bytes=budget,
                    output_pixels=16_000_000,
                )
                admitted = True
                admitted_plan = plan.sentence(16_000_000)
            except seedvr2_photo.RecoverRefused as exc:
                refusal = str(exc)
    elif model.engine_kind == "vosr":
        # VOSR's published minimum is enforced before the load planner.
        if profile.device_id.startswith("cuda") and profile.vram_gb < model.min_vram_gb:
            refusal = "installed_gpu_too_small"
        else:
            try:
                plan = vosr_sr.choose_plan(
                    profile.device_id,
                    budget,
                    profile.free_ram_bytes,
                    total_ram=profile.total_ram_bytes,
                    min_unified_memory_gb=model.min_unified_memory_gb,
                    backend=profile.backend,
                )
                admitted = True
                admitted_plan = plan.sentence()
            except vosr_sr.VosrRefused as exc:
                refusal = str(exc)
    elif model.engine_kind == steppe_sr.ENGINE_KIND:
        if profile.device_id.startswith("cuda") and profile.vram_gb < model.min_vram_gb:
            refusal = "installed_gpu_too_small"
        else:
            try:
                plan = steppe_sr.choose_plan(
                    profile.device_id,
                    budget,
                    profile.free_ram_bytes,
                    model_id=model.model_id,
                    total_ram=profile.total_ram_bytes,
                    total_vram=profile.total_memory_bytes
                    if profile.device_id.startswith("cuda")
                    else None,
                    min_unified_memory_gb=model.min_unified_memory_gb,
                    min_vram_gb=model.min_vram_gb,
                    backend=profile.backend,
                )
                admitted = True
                admitted_plan = plan.sentence(steppe_sr.shown_name(model.model_id))
            except steppe_sr.SteppeRefused as exc:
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
        refusal_text="" if admitted else refusal,
        estimated_time_s=est_s,
        estimated_time_label=est_label,
        notes="; ".join(notes),
    )


def _eval_video_model(
    entry: CatalogEntry, profile: MachineProfile, bundle_picks: dict[str, str]
) -> AuditRow:
    model: CatalogVideoModel = entry.raw
    preview = _video_preview(model, profile)
    offered = preview.admitted
    fit_label = "Runs well here" if offered else preview.reason_code
    roles = [
        k for k, mid in bundle_picks.items() if k.endswith("_video_ai") and mid == model.model_id
    ]
    notes: list[str] = []
    admitted = False
    admitted_plan = ""
    plan_need: float | None = None
    host_need: float | None = None
    refusal = ""

    if not offered:
        refusal = preview.reason
    elif model.engine_kind == "kandinsky_vsr":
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
            plan2, need2 = kvsr_plans.choose_plan(
                free_b, "cuda", 2.0, host_free_bytes=profile.free_ram_bytes
            )
            plan4, need4 = kvsr_plans.choose_plan(
                free_b, "cuda", 4.0, host_free_bytes=profile.free_ram_bytes
            )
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
                    host_need = kvsr_plans.plan_host_need_bytes(plan2, "cuda", 2.0) / GIB
                    if host_need > profile.free_ram_gb:
                        notes.append("staged host cache may exceed 8 GB RAM")
            else:
                refusal = kvsr_plans.refusal(free_b, need2, "cuda", profile.device_id, 2.0)
                plan_need = round(need2 / GIB, 2)
        else:
            refusal = "Kandinsky VSR 2.0 runs on Apple Metal, NVIDIA CUDA or AMD ROCm."
    elif model.engine_kind == "flashvsr":
        if profile.device_id == "mps" and profile.has_mlx:
            budget = 0
            try:
                mac_plan = plan_mac_memory(
                    "mps",
                    available_bytes=profile.free_ram_bytes,
                    working_set_bytes=profile.total_memory_bytes,
                )
                budget = mac_plan.budget_bytes
                tile_plan = flashvsr_plan_tiles(
                    1920,
                    1080,
                    n_frames=min(model.temporal_window, mac_plan.max_temporal_window),
                    backend="mps",
                    device="mps",
                    budget_bytes=budget,
                    tile_size_override=MAC_COMPACT_TILE if mac_plan.quantization_bits else None,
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
        admitted = preview.admitted
        admitted_plan = preview.plan
        plan_need = preview.required_gpu_bytes / GIB
        host_need = preview.required_host_bytes / GIB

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
        refusal_text=refusal,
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
    entry: CatalogEntry,
    profile: MachineProfile,
    default_edit_id: str,
    preview: dict,
) -> AuditRow:
    # FLUX.2 klein 4B on a computer with no GPU that can edit runs on the CPU, as the host
    # lists it (editing.rs::on_this_computer) and the engine plans it (edit_memory.on_device).
    model: dict = edit_memory.on_device(entry.raw, _edit_probe_device(profile))
    addon = speed_addon(model["family"], "lightning")
    quick = addon is not None
    offered = preview["plan"] is not None and profile.edit_runtime
    fit_label = "Fits this computer" if offered else preview["reason"]
    notes = []
    admitted = False
    admitted_plan = ""
    plan_need = None
    host_need = None
    refusal = preview["message"]
    if not profile.edit_runtime:
        # The engine lists no edit feature, so the app offers no Edit task at all.
        fit_label = refusal = INTEL_MAC_NO_EDIT
    elif _can_edit_device(profile) or model.get("cpu_only"):
        memory = _make_edit_memory(profile)
        if model.get("cpu_only"):
            from dataclasses import replace

            memory = replace(memory, gpu_total=0, gpu_free=0)
        planned = edit_memory.with_addon(model, addon) if addon else model
        size = (
            preview["plan"]["max_dimension"]
            if offered
            else edit_memory.edit_ceiling(planned, memory)
        )
        backend = profile.backend if profile.backend in ("cuda", "rocm") else "cuda"
        try:
            with patch.object(edit_memory, "default_discrete_backend", return_value=backend):
                plan = plan_or_suggest_alternative(
                    model, addon, memory, {"max_dimension": size, "edit_exact_size": offered}
                )
            admitted = True
            admitted_plan = f"{plan.max_dimension}px te={plan.text_encoder} vae={plan.vae} offload={plan.offload}"
            plan_need = plan.gpu_budget / GIB
            host_need = (plan.required_ram + plan.reserve_ram) / GIB
            if host_need > profile.free_ram_gb + 0.001:
                notes.append("host memory over budget")
            if (
                not profile.unified
                and not model.get("cpu_only")
                and not edit_memory.is_kandinsky_i2i(model)
            ):
                diffusion = _edit_role_bytes(model, "diffusion") + edit_memory.lora_footprint(
                    planned, False
                )
                if (
                    diffusion + edit_memory.activation_memory(False, plan.max_dimension)
                    > plan.gpu_budget
                ):
                    if not plan.offload:
                        notes.append("diffusion weights exceed gpu_budget without offload")
        except (MemoryError, ValueError) as exc:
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
        with _simulated_runtime(profile):
            rows.extend(_audit_profile(profile, entries))
    return rows


@contextmanager
def _simulated_runtime(profile: MachineProfile) -> Iterator[None]:
    """Run ``profile`` with the PyTorch build it would have: AMD cards run a ROCm (HIP)
    PyTorch, which the engines read from ``torch.version.hip``, without inheriting host
    ``MIOPEN_DEBUG_CONV_GEMM`` overrides."""
    import torch

    with (
        patch.dict(os.environ),
        patch.object(torch.version, "hip", "7.2.0" if profile.backend == "rocm" else None),
    ):
        os.environ.pop("MIOPEN_DEBUG_CONV_GEMM", None)
        yield


def _audit_profile(profile: MachineProfile, entries: list[CatalogEntry]) -> list[AuditRow]:
    rows: list[AuditRow] = []
    desktop_up = _desktop_upscaler_picks(profile)
    python_up = _python_upscaler_picks(profile)
    desktop_fix = _desktop_fix_picks(profile)
    photos = _photo_previews(profile)
    bundle_picks = _desktop_bundle_picks(profile, photos)
    edits = _edit_previews(profile)
    default_edit = next(
        (entry["model_id"] for entry in edits.values() if entry["automatic"] and entry["plan"]),
        "",
    )
    if not profile.edit_runtime:
        default_edit = ""
    default_dereflect = _dereflect_default_ui(profile)

    for entry in entries:
        if entry.category in ("upscale", "fix", "step"):
            rows.append(_eval_classic_model(entry, profile, desktop_up, python_up, desktop_fix))
        elif entry.category == "photo_bundle":
            rows.append(_eval_photo_bundle(entry, profile, bundle_picks, photos[entry.model_id]))
        elif entry.category == "video":
            rows.append(_eval_video_model(entry, profile, bundle_picks))
        elif entry.category in ("interpolation", "audio"):
            rows.append(_eval_interp_or_audio(entry, profile))
        elif entry.category == "edit":
            rows.append(_eval_edit_model(entry, profile, default_edit, edits[entry.model_id]))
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

    # VOSR and Kandinsky admission now use measured per-backend ladders
    # and host-memory checks at both preview and load. Their drift is checked
    # by comparing those decisions in collect_findings.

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
                        "the current MLX path measured 20–21 s per tile."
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


def load_measurements() -> dict[str, Any]:
    """The measured runs in ``desktop/src/lib/hardwareMeasurements.json``."""
    return json.loads(MEASUREMENTS_PATH.read_text(encoding="utf-8"))


def _check_measurements(rows: list[AuditRow]) -> list[Finding]:
    """Hold admission gates and catalog memory estimates against measured peaks.

    A gate entry names the machine profile closest to the measured one: where the simulation
    admits the model there, the memory the plan reserves must cover the measured peak (no
    tolerance: a lower reservation is the out-of-memory the gate exists to prevent). A
    catalog entry checks ``vram_estimate_mb`` lies between the measured peak and
    ``estimate_upper_factor`` times it (above that it hides the model on cards it fits).
    """
    table = load_measurements()
    upper = float(table.get("tolerance", {}).get("estimate_upper_factor", 3.0))
    by_key = {(r.machine_id, r.model_id): r for r in rows}
    catalog = {m.model_id: m for m in MODEL_CATALOG}
    findings: list[Finding] = []
    for entry in table.get("memory", []):
        model_id, machine_id = entry["model_id"], entry["machine_id"]
        if entry.get("check") == "catalog_estimate":
            model = catalog.get(model_id)
            if model is None:
                continue
            peak_mib = float(entry["gpu_gib"]) * 1024
            if not peak_mib <= model.vram_estimate_mb <= peak_mib * upper:
                findings.append(
                    Finding(
                        kind="estimate_vs_measured_peak",
                        severity="high" if model.vram_estimate_mb < peak_mib else "medium",
                        model_id=model_id,
                        machine_id=machine_id,
                        location="src/localsr/core/model_catalog.py",
                        detail=(
                            f"vram_estimate_mb={model.vram_estimate_mb} is outside "
                            f"[{peak_mib:.0f}, {peak_mib * upper:.0f}] MiB around the measured "
                            f"{peak_mib:.0f} MiB ({entry['source']})."
                        ),
                    )
                )
            continue
        row = by_key.get((machine_id, model_id))
        if row is None or not row.admitted:
            continue
        short = []
        gpu = entry.get("gpu_gib")
        if gpu is not None and not row.unified and (row.plan_need_gb or 0) + 1e-6 < gpu:
            short.append(f"graphics memory {row.plan_need_gb or 0:.2f} < measured {gpu:.2f} GiB")
        host = entry.get("host_gib")
        if host is not None and (row.host_ram_need_gb or 0) + 1e-6 < host:
            short.append(f"system memory {row.host_ram_need_gb or 0:.2f} < measured {host:.2f} GiB")
        if short:
            findings.append(
                Finding(
                    kind="gate_below_measured_peak",
                    severity="critical" if row.recommended else "high",
                    model_id=model_id,
                    machine_id=machine_id,
                    location=f"{row.category}/{model_id}",
                    detail=f"Admitted plan reserves less than was measured ({entry['source']}): "
                    + "; ".join(short),
                )
            )
    return findings


def _catalog_by_id() -> dict[str, Any]:
    return {entry.model_id: entry.raw for entry in all_catalog_entries()}


def _missing_gate_reason(row: AuditRow, model: Any) -> str:
    """Why admitting ``row`` contradicts the model's published requirements, or ''.

    Photo and video bundles and reflection steps publish hard floors (``min_vram_gb``,
    ``min_rocm_vram_gb`` on AMD, ``min_unified_memory_gb`` on a Mac, 0 or None meaning "not
    on a Mac") and run only on CUDA, ROCm and Apple GPUs. Edit models may stream below their
    graphics-memory minimum, so only the Mac floor and the device kinds apply to them.
    """
    if row.category not in HEAVY_CATEGORIES:
        return ""
    if row.category == "edit" and isinstance(model, dict):
        model = edit_memory.on_device(model, row.device_id)

    def field(name: str) -> Any:
        return model.get(name) if isinstance(model, dict) else getattr(model, name, None)

    backend = row.backend
    unsupported = tuple(field("unsupported_backends") or ())
    if backend in unsupported:
        return f"catalog lists {backend} as unsupported"
    if backend == "mps":
        floor = field("min_unified_memory_gb") or 0
        if row.category in ("edit", "reflection") and not floor:
            return "no Mac memory floor is published, so it does not run on a Mac"
        if row.category in ("photo_bundle", "video") and not floor:
            return ""
        if row.ram_gb < floor:
            return f"Mac has {row.ram_gb} GB, below the published {floor} GB"
        return ""
    if backend in ("cuda", "rocm"):
        if row.category == "edit":
            return ""
        floor = field("min_vram_gb") or 0
        if backend == "rocm" and (field("min_rocm_vram_gb") or 0) > 0:
            floor = field("min_rocm_vram_gb")
        if row.vram_gb < floor:
            return f"card has {row.vram_gb:g} GB, below the published {floor} GB"
        return ""
    if row.category == "edit" and field("cpu_only"):
        return ""
    return f"{row.category} models do not run on {backend}"


def collect_findings(rows: list[AuditRow]) -> list[Finding]:
    """Summarize all friction points and drift checks found in ``rows``."""
    findings: list[Finding] = []
    findings.extend(_check_stale_requirement_text())
    findings.extend(_check_measured_peaks(rows))
    findings.extend(_check_measurements(rows))
    catalog = _catalog_by_id()

    for model in MODEL_CATALOG:
        if model.availability == "available" and model.vram_estimate_mb <= 0:
            findings.append(
                Finding(
                    kind="missing_memory_estimate",
                    severity="medium",
                    model_id=model.model_id,
                    machine_id="all",
                    location="src/localsr/core/model_catalog.py",
                    detail="Available model has no measured or conservative memory estimate.",
                )
            )

    for r in rows:
        if r.category == "video" and r.admitted:
            gpu_over = not r.unified and (r.plan_need_gb or 0) > r.free_vram_gb + 0.01
            host_over = (r.host_ram_need_gb or 0) > r.free_ram_gb + 0.01
            if gpu_over or host_over:
                findings.append(
                    Finding(
                        kind="over_budget_admission",
                        severity="high",
                        model_id=r.model_id,
                        machine_id=r.machine_id,
                        location=f"video/{r.model_id}",
                        detail="Admitted video plan reports more required memory than is available.",
                    )
                )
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
        if r.recommended and not r.admitted:
            findings.append(
                Finding(
                    kind="default_refused_at_start",
                    severity="critical",
                    model_id=r.model_id,
                    machine_id=r.machine_id,
                    location=f"{r.category}/{r.model_id}",
                    detail=(
                        f"Default for {r.default_role} is refused when the job starts: "
                        f"{r.refusal_text}"
                    ),
                )
            )
        gap = _missing_gate_reason(r, catalog.get(r.model_id)) if r.admitted else ""
        if gap:
            findings.append(
                Finding(
                    kind="missing_admission_gate",
                    severity="critical" if r.recommended else "high",
                    model_id=r.model_id,
                    machine_id=r.machine_id,
                    location=f"{r.category}/{r.model_id}",
                    detail=f"Admitted although {gap}.",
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
        if "diffusion weights exceed gpu_budget" in r.notes or "host memory over budget" in r.notes:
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


def build_fixture(rows: list[AuditRow] | None = None) -> dict[str, Any]:
    """What ``desktop/src/lib/hardwareTiersDrift.test.ts`` compares the window's own gates,
    defaults and estimates with: every profile, and per heavy model what the worker does
    when the job starts (``admitted``) and the estimate this audit mirrors (``seconds``)."""
    profiles = build_machine_profiles()
    profile_by_id = {p.machine_id: p for p in profiles}
    rows = rows if rows is not None else run_audit(profiles)
    catalog = _catalog_by_id()
    models: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.category not in HEAVY_CATEGORIES:
            continue
        cell: dict[str, Any] = {"admitted": row.admitted}
        if row.estimated_time_s is not None:
            cell["seconds"] = row.estimated_time_s
        model = catalog[row.model_id]
        if row.category == "edit":
            probe_device = (
                _edit_probe_device(profile_by_id[row.machine_id])
                if row.machine_id in profile_by_id
                else row.device_id
            )
            effective = edit_memory.on_device(model, probe_device)
            if effective.get("cpu_only"):
                cell["cpuOnly"] = True
            if speed_addon(effective["family"], "lightning") is not None:
                cell["speed"] = "lightning"
        models.setdefault(row.machine_id, {})[row.model_id] = cell
    kinds = {
        entry.model_id: entry.category
        for entry in all_catalog_entries()
        if entry.category in HEAVY_CATEGORIES
    }
    return {
        "about": (
            "Generated by `PYTHONPATH=src python scripts/hardware_tiers.py --write-fixture`; "
            "tests/test_hardware_tiers.py fails when it is stale."
        ),
        "kinds": dict(sorted(kinds.items())),
        "profiles": [
            {
                "machine_id": p.machine_id,
                "backend": p.backend,
                "device_id": p.device_id,
                "device_name": p.device_name,
                "total_memory": p.total_memory_bytes,
                "free_memory": p.free_memory_bytes,
                "system_ram_total": p.total_ram_bytes,
                "system_ram_available": p.free_ram_bytes,
                "unified": p.unified,
                "is_integrated": p.is_integrated,
                "neural_engine": p.neural_engine,
                "features": _photo_features(p),
                "video_engines": _video_engines(p),
            }
            for p in profiles
        ],
        "rows": {machine: dict(sorted(cells.items())) for machine, cells in models.items()},
    }


def format_fixture(fixture: dict[str, Any]) -> str:
    """JSON with one line per profile and per machine's row of models, for short diffs."""

    def line(value: Any) -> str:
        return json.dumps(value, separators=(",", ":"))

    parts = [
        "{",
        f' "about": {line(fixture["about"])},',
        f' "kinds": {line(fixture["kinds"])},',
        ' "profiles": [',
        ",\n".join(f"  {line(p)}" for p in fixture["profiles"]),
        " ],",
        ' "rows": {',
        ",\n".join(f"  {line(k)}: {line(v)}" for k, v in fixture["rows"].items()),
        " }",
        "}",
    ]
    return "\n".join(parts) + "\n"


def write_fixture(path: Path = FIXTURE_PATH) -> None:
    path.write_text(format_fixture(build_fixture()), encoding="utf-8")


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
    parser.add_argument(
        "--write-fixture",
        action="store_true",
        help=f"Write the desktop drift test's fixture ({FIXTURE_PATH.relative_to(ROOT)}) and exit.",
    )
    args = parser.parse_args(argv)

    if args.write_fixture:
        write_fixture()
        return 0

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
