#!/usr/bin/env python3
"""Headless 500-image soak test harness for the LocalSR 0.7.0 release check.

Generates deterministic CC0-safe synthetic images spanning 0.3-50 MP across
JPEG, PNG, TIFF, HEIC (macOS ImageIO), and camera-RAW-like Bayer DNG, runs
mixed fixes, finishing steps, and output sizes through the isolated worker
JSON-lines protocol (matching ``scripts/acceptance_worker.py``), measures per-job
timing and worker process-tree RSS memory growth/leaks, and writes JSON and
Markdown reports.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import queue
import random
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import psutil
import tifffile
from PIL import Image, ImageCms

ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from localsr.core.image_formats import system_image_output_formats  # noqa: E402
from localsr.core.image_io_16bit import write_png_16, write_tiff_16  # noqa: E402
from localsr.core.model_catalog import CATALOG_BY_ID, CatalogModel, ModelStore  # noqa: E402
from localsr.core.target_size import FORMAT_MAX_EDGE, TargetSize  # noqa: E402
from localsr.protocol.messages import HandshakeRequest, JobRequest  # noqa: E402

# Size tiers spanning 0.3 MP to 50.0 MP (even dimensions so Bayer CFA is valid).
SIZE_TIERS: tuple[tuple[str, int, int], ...] = (
    ("0.3mp_landscape", 640, 480),
    ("0.3mp_portrait", 500, 600),
    ("0.6mp_square", 768, 768),
    ("1.2mp_landscape", 1280, 960),
    ("2.1mp_portrait", 1080, 1920),
    ("4.3mp_landscape", 2400, 1800),
    ("7.7mp_portrait", 2400, 3200),
    ("12mp_landscape", 4000, 3000),
    ("24mp_landscape", 6000, 4000),
    ("36mp_landscape", 7200, 5000),
    ("50mp_landscape", 8000, 6250),
)

# Relative tier frequencies for large runs; small runs still touch every tier first.
_TIER_WEIGHTS: tuple[int, ...] = (12, 10, 10, 14, 12, 12, 10, 8, 5, 4, 3)

INPUT_FORMATS: tuple[str, ...] = ("jpeg", "png", "tiff", "heic", "raw")
SIZE_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("<1 MP", 0.0, 1.0),
    ("1-5 MP", 1.0, 5.0),
    ("5-15 MP", 5.0, 15.0),
    ("15-35 MP", 15.0, 35.0),
    (">=35 MP", 35.0, float("inf")),
)

FIX_CANDIDATE_MODELS: dict[str, tuple[str, ...]] = {
    "jpeg": ("fbcnn_color",),
    "noise": ("denoise_realplksr_1x", "scunet_color_real_psnr", "nafnet_sidd_width64"),
    "blur": ("nafnet_reds_deblur", "nafnet_gopro_deblur"),
    "colour": ("ddcolor_modelscope",),
}

DEFAULT_LEAK_SLOPE_MIB_PER_100 = 25.0
DEFAULT_LEAK_HALF_GROWTH_MIB = 128.0


@dataclass(frozen=True)
class SoakPhotoSpec:
    """Deterministic configuration for one synthetic soak photo and job."""

    index: int
    job_id: str
    width: int
    height: int
    input_megapixels: float
    input_format: str
    input_variant: str
    output_format: str
    output_bit_depth: int
    output_scale: int | None
    target_size: dict[str, object] | None
    output_ppi: int | None
    recipe_label: str
    fixes: list[str]
    steps: list[str]
    model_id: str
    model_path: str
    stages: list[dict[str, object]]
    needs_mask: bool
    preserve_metadata: bool
    preview_enabled: bool


@dataclass
class PhotoOutcome:
    """Measured outcome, timing, and worker memory footprint for one photo."""

    index: int
    job_id: str
    outcome: str
    input_format: str
    input_variant: str
    output_format: str
    output_bit_depth: int
    width: int
    height: int
    input_megapixels: float
    recipe_label: str
    fixes: list[str]
    steps: list[str]
    output_scale: int | None
    target_size: dict[str, object] | None
    wall_seconds: float
    engine_elapsed_seconds: float
    inference_seconds: float
    rss_before_bytes: int
    rss_peak_bytes: int
    rss_after_bytes: int
    rss_delta_bytes: int
    output_bytes: int
    output_width: int | None
    output_height: int | None
    error_message: str = ""
    notes: str = ""
    worker_restarted: bool = False


@dataclass(frozen=True)
class InstalledModels:
    """Catalog checkpoints available on this machine for the soak run."""

    primary: CatalogModel
    secondary_upscale: CatalogModel | None
    fix_models: dict[str, CatalogModel]
    local_override_path: Path | None = None


@dataclass(frozen=True)
class RssSample:
    """Memory sample recorded after one completed job."""

    index: int
    rss_after_bytes: int
    rss_peak_bytes: int


def size_bucket_for_mp(megapixels: float) -> str:
    """Return the reporting size bucket label for an input megapixel count."""
    for label, lower, upper in SIZE_BUCKETS:
        if lower <= megapixels < upper:
            return label
    return SIZE_BUCKETS[-1][0]


def heic_supported() -> bool:
    """Whether this OS can generate and decode HEIC via LocalSR's system codec path."""
    return "heic" in system_image_output_formats()


def discover_installed_models(
    model_selector: str | None = None,
    *,
    store: ModelStore | None = None,
) -> InstalledModels:
    """Find installed primary, optional secondary, and fix checkpoints in ``ModelStore``."""
    resolved_store = store or ModelStore()
    override_path: Path | None = None
    primary: CatalogModel | None = None

    if model_selector:
        candidate_path = Path(model_selector).expanduser()
        if candidate_path.is_file():
            override_path = candidate_path.resolve()
            primary = next(
                (m for m in CATALOG_BY_ID.values() if m.filename == override_path.name),
                CATALOG_BY_ID["localsr_quick_x4_v1"],
            )
        elif model_selector in CATALOG_BY_ID:
            chosen = CATALOG_BY_ID[model_selector]
            if not resolved_store.is_installed(chosen):
                raise FileNotFoundError(
                    f"Model {model_selector!r} is not installed at {resolved_store.path_for(chosen)}."
                )
            primary = chosen
        else:
            raise ValueError(f"Unknown model id or missing checkpoint file: {model_selector!r}")
    else:
        for preferred in (
            "localsr_quick_x4_v1",
            "span_photo_x4",
            "localsr_best_x4_v1",
            "realplksr_nomoswebphoto_x4",
            "realesrgan_x4plus",
            "realesrgan_x2plus",
        ):
            model = CATALOG_BY_ID[preferred]
            if resolved_store.is_installed(model):
                primary = model
                break
        if primary is None:
            for model in CATALOG_BY_ID.values():
                if model.stage_kind == "upscale" and resolved_store.is_installed(model):
                    primary = model
                    break
        if primary is None:
            raise FileNotFoundError(
                "No upscale checkpoint is installed in LocalSR's ModelStore. "
                "Install a model first or pass --model /path/to/checkpoint."
            )

    secondary: CatalogModel | None = None
    if override_path is None:
        for candidate_id in ("realplksr_nomoswebphoto_x4", "span_photo_x4", "localsr_best_x4_v1"):
            candidate = CATALOG_BY_ID[candidate_id]
            if candidate.model_id != primary.model_id and resolved_store.is_installed(candidate):
                secondary = candidate
                break

    fix_models: dict[str, CatalogModel] = {}
    for fix_kind, candidate_ids in FIX_CANDIDATE_MODELS.items():
        for candidate_id in candidate_ids:
            candidate = CATALOG_BY_ID[candidate_id]
            if resolved_store.is_installed(candidate):
                fix_models[fix_kind] = candidate
                break

    return InstalledModels(
        primary=primary,
        secondary_upscale=secondary,
        fix_models=fix_models,
        local_override_path=override_path,
    )


def _model_path_for(model: CatalogModel, installed: InstalledModels, store: ModelStore) -> str:
    if installed.local_override_path is not None and model.model_id == installed.primary.model_id:
        return str(installed.local_override_path)
    return str(store.path_for(model))


def _stratified_tier_indices(count: int, rng: random.Random) -> list[int]:
    """Build a deterministic tier schedule hitting every 0.3-50 MP tier early and often."""
    n_tiers = len(SIZE_TIERS)
    if count <= n_tiers:
        # Spread evenly from smallest (0.3 MP) to largest (50 MP).
        if count == 1:
            return [0]
        return [round(i * (n_tiers - 1) / (count - 1)) for i in range(count)]

    # Guarantee every tier appears at least once in the opening pass (including 50 MP).
    indices = list(range(n_tiers))
    remaining = count - n_tiers
    pool: list[int] = []
    for tier_idx, weight in enumerate(_TIER_WEIGHTS):
        pool.extend([tier_idx] * weight)
    while len(indices) < count:
        chunk = list(pool)
        rng.shuffle(chunk)
        take = min(remaining, len(chunk))
        indices.extend(chunk[:take])
        remaining -= take
    # Keep the opening 0.3..50 MP sweep interleaved rather than strictly monotonic.
    head = indices[:n_tiers]
    tail = indices[n_tiers:]
    rng.shuffle(head)
    # Place the 50 MP tier early-ish (within the first 10 when count >= 10) and keep a 0.3 MP first.
    if 0 in head:
        head.remove(0)
        head.insert(0, 0)
    if n_tiers - 1 in head and len(head) >= 8:
        head.remove(n_tiers - 1)
        head.insert(min(7, len(head)), n_tiers - 1)
    rng.shuffle(tail)
    return head + tail


def _choose_output_geometry(
    width: int,
    height: int,
    megapixels: float,
    primary_scale: int,
    output_format: str,
    index: int,
    *,
    has_primary: bool,
) -> tuple[int | None, dict[str, object] | None, int | None]:
    """Pick a valid ``(output_scale, target_size, output_ppi)`` tuple for the photo."""
    if not has_primary:
        return 1, None, None

    # Huge inputs (>= 24 MP) avoid 4x 800-MP encodes while still exercising 4x tiled
    # inference at 2x downsample, target_size resample_only, and 1x passthrough.
    if megapixels >= 24.0:
        mode = index % 3
        if mode == 0:
            return 1, None, None
        if mode == 1:
            target: dict[str, object] = {"max_width": 4096, "max_height": 4096}
            return None, target, 300
        return min(2, primary_scale), None, None

    if megapixels >= 10.0:
        mode = index % 4
        if mode == 0:
            return 1, None, None
        if mode == 1:
            return min(2, primary_scale), None, None
        if mode == 2:
            target = {"max_width": 5000, "max_height": 5000}
            return None, target, 300
        # 4x on 12 MP is 48 MP (safe for PNG/TIFF/JPG/DNG, check WebP edge <= 16383).
        if output_format == "webp" and max(width, height) * primary_scale > FORMAT_MAX_EDGE["webp"]:
            return min(2, primary_scale), None, None
        return primary_scale, None, None

    # Small / medium photos (< 10 MP): exercise 4x, 2x, 1x, and all TargetSize box shapes.
    mode = index % 7
    if mode in (0, 1):
        scale = primary_scale
        if output_format == "webp" and max(width, height) * scale > FORMAT_MAX_EDGE["webp"]:
            scale = min(2, primary_scale)
        return scale, None, None
    if mode == 2:
        return min(2, primary_scale), None, None
    if mode == 3:
        return 1, None, None
    if mode == 4:
        long_edge = min(4096, max(width, height) * 2)
        return None, {"max_width": long_edge, "max_height": long_edge}, 300
    if mode == 5:
        return None, {"max_width": min(3600, max(1200, width * 2))}, None
    # Mode 6: print-size box with match_orientation (also tests resample_only when <= input).
    box_long = max(600, round(max(width, height) * (0.8 if index % 14 == 6 else 1.5)))
    box_short = max(400, round(box_long * 2 / 3))
    return (
        None,
        {"max_width": box_long, "max_height": box_short, "match_orientation": True},
        240,
    )


def build_soak_plan(
    count: int,
    installed: InstalledModels,
    *,
    seed: int = 2026070,
    store: ModelStore | None = None,
    heic_enabled: bool | None = None,
    mix_models: bool = True,
) -> list[SoakPhotoSpec]:
    """Create a deterministic, stratified list of ``count`` synthetic soak jobs."""
    if count < 1:
        raise ValueError("count must be at least 1.")
    resolved_store = store or ModelStore()
    use_heic = heic_supported() if heic_enabled is None else heic_enabled
    rng = random.Random(seed)
    tier_indices = _stratified_tier_indices(count, rng)

    available_formats = [fmt if (fmt != "heic" or use_heic) else "png" for fmt in INPUT_FORMATS]

    # Build a rich cycle of recipe templates covering fixes, steps, and plain upscaling.
    recipe_templates: list[dict[str, Any]] = [
        {"label": "upscale_only", "fixes": [], "steps": []},
        {"label": "sharpen", "fixes": [], "steps": ["sharpen"]},
        {"label": "dehalo_sharpen", "fixes": [], "steps": ["dehalo", "sharpen"]},
        {"label": "grain", "fixes": [], "steps": ["grain"]},
        {"label": "repair_mask", "fixes": [], "steps": ["repair"]},
        {"label": "remove_classic", "fixes": [], "steps": ["remove"]},
        {"label": "dehalo_sharpen_grain", "fixes": [], "steps": ["dehalo", "sharpen", "grain"]},
        {"label": "repair_dehalo", "fixes": [], "steps": ["repair", "dehalo"]},
    ]
    for fix_kind in ("noise", "blur", "jpeg", "colour"):
        if fix_kind in installed.fix_models:
            recipe_templates.append({"label": f"fix_{fix_kind}", "fixes": [fix_kind], "steps": []})
            recipe_templates.append(
                {"label": f"fix_{fix_kind}_sharpen", "fixes": [fix_kind], "steps": ["sharpen"]}
            )

    specs: list[SoakPhotoSpec] = []
    for index in range(count):
        _tier_name, width, height = SIZE_TIERS[tier_indices[index]]
        megapixels = round((width * height) / 1_000_000, 3)
        input_format = available_formats[index % len(available_formats)]

        # Vary pixel variants per format (RGBA, grayscale, 16-bit, EXIF orientation).
        if input_format == "jpeg":
            input_variant = "exif_rot6" if index % 3 == 0 else "rgb"
        elif input_format == "png":
            variant_cycle = ("rgb", "rgba", "gray", "rgb16")
            input_variant = variant_cycle[(index // len(available_formats)) % len(variant_cycle)]
        elif input_format == "tiff":
            variant_cycle = ("rgb", "rgb16", "gray")
            input_variant = variant_cycle[(index // len(available_formats)) % len(variant_cycle)]
        elif input_format == "heic":
            input_variant = "heic_8bit"
        else:
            input_variant = "bayer_dng"

        template = recipe_templates[index % len(recipe_templates)]
        fixes = list(template["fixes"])
        steps = list(template["steps"])
        recipe_label = str(template["label"])

        # Colour fix only makes sense on grayscale or normal RGB; ensure grayscale variant gets tested.
        if "colour" in fixes:
            input_variant = "gray" if input_format in ("png", "tiff") else input_variant

        # Choose primary model (mix secondary upscale model on ~10% of <= 4.5 MP photos).
        primary_model = installed.primary
        if (
            mix_models
            and installed.secondary_upscale is not None
            and megapixels <= 4.5
            and index % 10 == 5
        ):
            primary_model = installed.secondary_upscale
        primary_path = _model_path_for(primary_model, installed, resolved_store)

        # Pick output format & bit depth compatible with input and target.
        if input_format == "raw" and index % 2 == 0:
            output_format = "dng"
            output_bit_depth = 16
        elif input_variant in ("rgb16",) and index % 2 == 0:
            output_format = "png" if input_format == "png" else "tif"
            output_bit_depth = 16
        else:
            out_choices = ["png", "jpg", "tif", "webp"]
            if use_heic and input_variant != "rgba":
                out_choices.append("heic")
            output_format = out_choices[index % len(out_choices)]
            output_bit_depth = 8

        # DNG rejects RGBA and WebP cannot store > 16383 px on a side.
        if output_format == "dng" and input_variant == "rgba":
            output_format = "tif"
        if output_format == "webp" and max(width, height) > FORMAT_MAX_EDGE["webp"]:
            output_format = "png"

        # Decide whether this job runs the primary upscaler or 1x fix/step-only.
        # Postprocess float32 steps (dehalo/sharpen/grain) convert the entire output
        # buffer into a float32 tensor (4.6 GB at 24 MP x4), so on >= 15 MP photos run
        # them at 1x instead of stacking them on top of a 4x upscaler.
        has_steps_or_fixes = bool(fixes or steps)
        has_postprocess_step = any(step in {"dehalo", "sharpen", "grain"} for step in steps)
        fix_only_1x = (has_steps_or_fixes and (index % 5 == 4)) or (
            megapixels >= 15.0 and has_postprocess_step
        )
        out_scale, target_size, output_ppi = _choose_output_geometry(
            width,
            height,
            megapixels,
            primary_model.native_scale,
            output_format,
            index,
            has_primary=not fix_only_1x,
        )

        # Ensure WebP output edge never exceeds 16383 even after scaling.
        if output_format == "webp":
            eff_scale = out_scale if out_scale is not None else 1
            if max(width, height) * eff_scale > FORMAT_MAX_EDGE["webp"]:
                output_format = "png"

        stages: list[dict[str, object]] = []
        needs_mask = False
        pre_steps: list[dict[str, object]] = []
        post_steps: list[dict[str, object]] = []
        for step_id in steps:
            step_stage: dict[str, object] = {"step": step_id}
            if step_id == "dehalo":
                step_stage["params"] = {"strength": 0.6}
                post_steps.append(step_stage)
            elif step_id == "sharpen":
                step_stage["params"] = {"strength": 0.5}
                post_steps.append(step_stage)
            elif step_id == "grain":
                step_stage["params"] = {
                    "strength": 18,
                    "size": 1.5,
                    "colour": False,
                    "seed": (index % 97) + 1,
                }
                post_steps.append(step_stage)
            elif step_id == "repair":
                needs_mask = True
                pre_steps.append(step_stage)
            elif step_id == "remove":
                needs_mask = True
                step_stage["params"] = {"remove_method": "classic"}
                pre_steps.append(step_stage)

        stages.extend(pre_steps)
        for fix_kind in fixes:
            fix_model = installed.fix_models[fix_kind]
            stage: dict[str, object] = {
                "kind": "deblock" if fix_kind == "jpeg" else "restore",
                "role": "fix",
                "fix": fix_kind,
                "model_id": fix_model.model_id,
                "model_path": str(resolved_store.path_for(fix_model)),
            }
            if fix_kind in ("blur", "jpeg", "noise"):
                stage["params"] = {"strength": 0.85}
            stages.append(stage)

        effective_model_path = ""
        if not fix_only_1x:
            effective_model_path = primary_path
            stages.append(
                {
                    "kind": "upscale",
                    "role": "primary",
                    "model_id": primary_model.model_id,
                    "model_path": primary_path,
                }
            )
        stages.extend(post_steps)

        specs.append(
            SoakPhotoSpec(
                index=index,
                job_id=f"soak-{index:04d}",
                width=width,
                height=height,
                input_megapixels=megapixels,
                input_format=input_format,
                input_variant=input_variant,
                output_format=output_format,
                output_bit_depth=output_bit_depth,
                output_scale=out_scale,
                target_size=target_size,
                output_ppi=output_ppi,
                recipe_label=recipe_label,
                fixes=fixes,
                steps=steps,
                model_id="" if fix_only_1x else primary_model.model_id,
                model_path=effective_model_path,
                stages=stages,
                needs_mask=needs_mask,
                preserve_metadata=(index % 4 != 3),
                preview_enabled=(index % 10 == 0),
            )
        )
    return specs


def _fill_synthetic_rgb(width: int, height: int, seed: int) -> np.ndarray:
    """Generate a deterministic CC0-safe (H, W, 3) uint8 RGB image in bounded memory."""
    rng = np.random.default_rng(seed)
    rgb = np.empty((height, width, 3), dtype=np.uint8)
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]
    wave_x = np.sin(x * (2.0 * math.pi * 6.0 + (seed % 5)))
    strip = 512
    for top in range(0, height, strip):
        end = min(height, top + strip)
        rows = end - top
        y = np.linspace(
            top / max(1, height - 1), (end - 1) / max(1, height - 1), rows, dtype=np.float32
        )[:, None]
        wave_y = np.cos(y * (2.0 * math.pi * 4.0 + (seed % 7)))
        checker = (
            ((np.arange(top, end)[:, None] // 24) + (np.arange(width)[None, :] // 24)) & 1
        ).astype(np.float32) * 0.12
        noise = rng.integers(-6, 7, size=(rows, width, 1), dtype=np.int16)

        r = np.clip((0.18 + 0.55 * x + 0.12 * wave_y + checker) * 255.0, 0, 255).astype(np.int16)
        g = np.clip((0.20 + 0.55 * y + 0.10 * wave_x + checker * 0.5) * 255.0, 0, 255).astype(
            np.int16
        )
        b = np.clip(
            (0.25 + 0.30 * (1.0 - x) + 0.30 * y + 0.10 * wave_x * wave_y) * 255.0, 0, 255
        ).astype(np.int16)

        rgb[top:end, :, 0] = np.clip(r + noise[:, :, 0], 0, 255).astype(np.uint8)
        rgb[top:end, :, 1] = np.clip(g + noise[:, :, 0], 0, 255).astype(np.uint8)
        rgb[top:end, :, 2] = np.clip(b + noise[:, :, 0], 0, 255).astype(np.uint8)
    return rgb


def _rational(values: Sequence[float]) -> tuple[int, ...]:
    return tuple(v for x in values for v in (int(round(x * 10000)), 10000))


def _write_synthetic_bayer_dng(path: Path, width: int, height: int, seed: int) -> None:
    """Write a synthetic RGGB Bayer DNG readable by LibRaw/rawpy."""
    w = width & ~1
    h = height & ~1
    rng = np.random.default_rng(seed)
    x = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]

    mosaic = np.empty((h, w), dtype=np.uint16)
    strip = 512
    for top in range(0, h, strip):
        end = min(h, top + strip)
        ys = y[top:end]
        # Build RGGB Bayer pattern directly by strip to keep memory bounded at 50 MP.
        r = 0.25 + 0.50 * x[:, 0::2] + 0.0 * ys[0::2]
        g1 = 0.35 + 0.40 * ys[0::2] + 0.0 * x[:, 1::2]
        g2 = 0.35 + 0.40 * ys[1::2] + 0.0 * x[:, 0::2]
        b = 0.55 - 0.30 * x[:, 1::2] + 0.10 * np.sin(ys[1::2] * 12.0)

        rows_even = (end - top) // 2
        cols_even = w // 2
        block = np.empty((end - top, w), dtype=np.float32)
        block[0::2, 0::2] = r[:rows_even, :cols_even]
        block[0::2, 1::2] = g1[:rows_even, :cols_even]
        block[1::2, 0::2] = g2[:rows_even, :cols_even]
        block[1::2, 1::2] = b[:rows_even, :cols_even]
        values = (
            64.0
            + block * (0.2 * (4095 - 64))
            + rng.normal(0.0, 3.0, block.shape).astype(np.float32)
        )
        mosaic[top:end] = np.clip(values, 64, 4095).astype(np.uint16)

    extra = [
        (271, "s", 0, "LocalSR Synthetic", True),
        (272, "s", 0, "SoakCam 1", True),
        (306, "s", 0, "2026:12:01 12:00:00", True),
        (315, "s", 0, "CC0 Synthetic", True),
        (33432, "s", 0, "CC0 1.0", True),
        (50706, "B", 4, (1, 4, 0, 0), True),
        (50707, "B", 4, (1, 1, 0, 0), True),
        (50708, "s", 0, "SoakCam 1", True),
        (33421, "H", 2, (2, 2), True),
        (33422, "B", 4, (0, 1, 1, 2), True),
        (50710, "B", 3, (0, 1, 2), True),
        (50711, "H", 1, 1, True),
        (50714, "H", 1, 64, True),
        (50717, "H", 1, 4095, True),
        (50721, 10, 9, _rational([0.8, -0.2, -0.05, -0.3, 1.1, 0.15, -0.05, 0.1, 0.65]), True),
        (50728, 5, 3, _rational([0.5, 1.0, 0.6]), True),
        (50778, "H", 1, 21, True),
    ]
    tifffile.imwrite(path, mosaic, photometric=32803, extratags=extra, compression=None)


def _write_synthetic_heic(rgb: np.ndarray, destination: Path, temp_dir: Path) -> None:
    """Encode an RGB array to HEIC via macOS ``sips``."""
    tiff_source = temp_dir / f"{destination.stem}-src.tiff"
    try:
        Image.fromarray(rgb, mode="RGB").save(tiff_source, format="TIFF", compression="raw")
        result = subprocess.run(
            [
                "/usr/bin/sips",
                "-s",
                "format",
                "heic",
                "-s",
                "formatOptions",
                "85",
                str(tiff_source),
                "--out",
                str(destination),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if result.returncode != 0 or not destination.is_file() or destination.stat().st_size == 0:
            raise OSError(f"sips failed to encode HEIC: {result.stderr or result.stdout}")
    finally:
        tiff_source.unlink(missing_ok=True)


def generate_synthetic_image(
    spec: SoakPhotoSpec,
    directory: Path,
    *,
    seed: int = 2026070,
) -> tuple[Path, Path | None]:
    """Generate the input image (and optional mask) described by ``spec`` in ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    ext_map = {"jpeg": ".jpg", "png": ".png", "tiff": ".tif", "heic": ".heic", "raw": ".dng"}
    image_path = directory / f"{spec.job_id}{ext_map[spec.input_format]}"
    photo_seed = seed + spec.index * 31

    if spec.input_format == "raw":
        _write_synthetic_bayer_dng(image_path, spec.width, spec.height, photo_seed)
    else:
        rgb = _fill_synthetic_rgb(spec.width, spec.height, photo_seed)
        if spec.input_format == "heic":
            _write_synthetic_heic(rgb, image_path, directory)
        elif spec.input_variant == "rgb16":
            rgb16 = rgb.astype(np.uint16) * 257
            if spec.input_format == "png":
                write_png_16(image_path, rgb16)
            else:
                write_tiff_16(image_path, rgb16)
        elif spec.input_variant == "rgba":
            alpha = np.broadcast_to(
                np.linspace(32, 255, spec.width, dtype=np.uint8)[None, :],
                (spec.height, spec.width),
            )
            rgba = np.dstack((rgb, alpha))
            Image.fromarray(rgba, mode="RGBA").save(image_path, format="PNG")
        elif spec.input_variant == "gray":
            luma = (
                (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2])
                .clip(0, 255)
                .astype(np.uint8)
            )
            fmt = "PNG" if spec.input_format == "png" else "TIFF"
            Image.fromarray(luma, mode="L").save(image_path, format=fmt)
        elif spec.input_format == "jpeg":
            img = Image.fromarray(rgb, mode="RGB")
            icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            exif = img.getexif()
            exif[306] = "2026:12:01 12:00:00"
            exif[315] = "CC0 Synthetic"
            if spec.input_variant == "exif_rot6":
                exif[274] = 6
            img.save(image_path, format="JPEG", quality=92, exif=exif, icc_profile=icc)
        elif spec.input_format == "png":
            Image.fromarray(rgb, mode="RGB").save(image_path, format="PNG", compress_level=1)
        elif spec.input_format == "tiff":
            Image.fromarray(rgb, mode="RGB").save(
                image_path, format="TIFF", compression="tiff_deflate"
            )
        else:
            raise ValueError(f"Unsupported input format: {spec.input_format!r}")

    mask_path: Path | None = None
    if spec.needs_mask:
        mask_path = directory / f"{spec.job_id}-mask.png"
        # Paint a compact dust/object mask in the centre so repair/remove has real work.
        mask = np.zeros((spec.height, spec.width), dtype=np.uint8)
        cx, cy = spec.width // 2, spec.height // 2
        half_w = max(8, min(64, spec.width // 16))
        half_h = max(6, min(48, spec.height // 16))
        mask[cy - 2 : cy + 2, max(0, cx - half_w) : min(spec.width, cx + half_w)] = 255
        mask[max(0, cy - half_h) : min(spec.height, cy + half_h), cx - 2 : cx + 2] = 255
        Image.fromarray(mask, mode="L").save(mask_path, format="PNG", compress_level=1)

    return image_path, mask_path


def verify_output_image(
    output_path: Path,
    spec: SoakPhotoSpec,
) -> tuple[int | None, int | None, int]:
    """Check that ``output_path`` exists, is non-empty, and matches expected dimensions."""
    if not output_path.is_file():
        raise FileNotFoundError(f"Expected output file missing: {output_path}")
    size_bytes = output_path.stat().st_size
    if size_bytes <= 0:
        raise ValueError(f"Output file is empty: {output_path}")

    oriented_w, oriented_h = (
        (spec.height, spec.width)
        if spec.input_variant == "exif_rot6"
        else (spec.width, spec.height)
    )
    if spec.target_size is not None:
        exp_w, exp_h = TargetSize.from_request(spec.target_size).resolve(oriented_w, oriented_h)
    else:
        scale = spec.output_scale or 1
        exp_w, exp_h = oriented_w * scale, oriented_h * scale

    fmt = spec.output_format.lower()
    out_w: int | None = None
    out_h: int | None = None
    if fmt == "dng":
        with tifffile.TiffFile(output_path) as tiff:
            first = tiff.pages[0]
            page = first.pages[0] if (first.subifds and first.pages is not None) else first
            out_h, out_w = int(page.shape[0]), int(page.shape[1])
    elif fmt == "heic":
        proc = subprocess.run(
            ["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", str(output_path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            raise ValueError(f"sips could not inspect HEIC output: {proc.stderr or proc.stdout}")
        for line in proc.stdout.splitlines():
            if "pixelWidth:" in line:
                out_w = int(line.split(":", 1)[1].strip())
            elif "pixelHeight:" in line:
                out_h = int(line.split(":", 1)[1].strip())
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            previous_limit = Image.MAX_IMAGE_PIXELS
            Image.MAX_IMAGE_PIXELS = None
            try:
                with Image.open(output_path) as img:
                    out_w, out_h = img.size
            finally:
                Image.MAX_IMAGE_PIXELS = previous_limit

    if (out_w, out_h) != (exp_w, exp_h):
        raise ValueError(
            f"Output dimensions {(out_w, out_h)} differ from expected {(exp_w, exp_h)} "
            f"for {spec.job_id}"
        )
    return out_w, out_h, size_bytes


def tree_rss_bytes(ps_proc: psutil.Process | None) -> int:
    """Total resident set size in bytes for ``ps_proc`` and any live child processes."""
    if ps_proc is None:
        return 0
    processes = [ps_proc]
    try:
        processes.extend(ps_proc.children(recursive=True))
    except psutil.Error:
        pass
    total = 0
    for member in processes:
        try:
            total += int(member.memory_info().rss)
        except psutil.Error:
            pass
    return total


class SoakWorker:
    """Headless worker process communicating via LocalSR's JSON-lines protocol."""

    def __init__(
        self,
        executable: Path,
        work_dir: Path,
        *,
        source_root: Path | None = None,
    ) -> None:
        self.executable = executable
        self.work_dir = work_dir
        self.source_root = source_root
        env = dict(os.environ, LOCALSR_WORK_DIR=str(work_dir / "worker-scratch"), PYTHONUTF8="1")
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        command = [os.path.abspath(executable)]
        if source_root is not None:
            env["PYTHONPATH"] = os.path.abspath(source_root / "src")
            command.extend(["-m", "localsr.worker.server"])
        self.log_path = work_dir / "worker.log"
        self.errors = self.log_path.open("a", encoding="utf-8")
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.errors,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.ps_proc: psutil.Process | None
        try:
            self.ps_proc = psutil.Process(self.process.pid)
        except psutil.Error:
            self.ps_proc = None
        self.messages: queue.Queue[dict[str, Any]] = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            try:
                self.messages.put(json.loads(line))
            except ValueError:
                continue
        self.messages.put({"type": "process_exit", "data": {}})

    def send(self, kind: str, data: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps({"type": kind, "data": data}) + "\n")
        self.process.stdin.flush()

    def send_raw(self, raw_json: str) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(raw_json + "\n")
        self.process.stdin.flush()

    def current_rss(self) -> int:
        return tree_rss_bytes(self.ps_proc)

    def wait_for(self, target_type: str, *, timeout: float = 120.0) -> dict[str, Any]:
        started = time.monotonic()
        while True:
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for {target_type}")
            try:
                event = self.messages.get(timeout=min(0.1, remaining))
            except queue.Empty:
                continue
            etype = event.get("type")
            if etype == target_type:
                return dict(event.get("data") or {})
            if etype in {"process_exit", "protocol_error"}:
                self.errors.flush()
                log_tail = ""
                if self.log_path.is_file():
                    log_tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
                raise RuntimeError(
                    f"Worker aborted waiting for {target_type}: {event}\n{log_tail}".rstrip()
                )

    def run_job(self, request_json: str, *, timeout: float = 600.0) -> dict[str, Any]:
        """Submit a ``job_request`` and poll worker RSS until a terminal event arrives."""
        rss_before = self.current_rss()
        rss_peak = rss_before
        started = time.monotonic()
        self.send_raw(request_json)
        while True:
            rss_now = self.current_rss()
            if rss_now > rss_peak:
                rss_peak = rss_now
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                return {
                    "type": "timeout",
                    "data": {"error_message": f"Job timed out after {timeout:.0f} s"},
                    "wall_seconds": time.monotonic() - started,
                    "rss_before_bytes": rss_before,
                    "rss_peak_bytes": rss_peak,
                    "rss_after_bytes": self.current_rss(),
                }
            try:
                event = self.messages.get(timeout=min(0.08, remaining))
            except queue.Empty:
                continue
            etype = event.get("type")
            if etype in {
                "job_completed",
                "job_failed",
                "job_cancelled",
                "process_exit",
                "protocol_error",
            }:
                rss_after = self.current_rss()
                rss_peak = max(rss_peak, rss_after)
                return {
                    "type": etype,
                    "data": dict(event.get("data") or {}),
                    "wall_seconds": time.monotonic() - started,
                    "rss_before_bytes": rss_before,
                    "rss_peak_bytes": rss_peak,
                    "rss_after_bytes": rss_after,
                }

    def close(self) -> None:
        if self.process.poll() is None:
            try:
                self.send("shutdown_request", {})
            except (BrokenPipeError, OSError):
                pass
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                        check=False,
                        capture_output=True,
                        timeout=15,
                    )
                else:
                    self.process.kill()
                self.process.wait(timeout=15)
        self.reader.join(timeout=5)
        if self.process.stdin is not None:
            self.process.stdin.close()
        if self.process.stdout is not None:
            self.process.stdout.close()
        self.errors.close()


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return float(ordered[low])
    frac = rank - low
    return float(ordered[low] * (1.0 - frac) + ordered[high] * frac)


def _linear_regression(xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float]:
    """Return ``(slope, r_squared)`` via ordinary least squares."""
    n = len(xs)
    if n < 2:
        return 0.0, 0.0
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    ss_xx = sum((x - mean_x) ** 2 for x in xs)
    if ss_xx <= 0.0:
        return 0.0, 0.0
    ss_xy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    ss_yy = sum((y - mean_y) ** 2 for y in ys)
    slope = ss_xy / ss_xx
    if ss_yy <= 0.0:
        return slope, 0.0
    r_squared = min(1.0, max(0.0, (ss_xy**2) / (ss_xx * ss_yy)))
    return slope, r_squared


def analyze_rss_leak(
    samples: Sequence[RssSample],
    *,
    warmup_count: int | None = None,
    max_slope_mib_per_100: float = DEFAULT_LEAK_SLOPE_MIB_PER_100,
    max_half_growth_mib: float = DEFAULT_LEAK_HALF_GROWTH_MIB,
) -> dict[str, Any]:
    """Analyze post-warmup worker RSS samples for sustained memory growth."""
    ordered = sorted(samples, key=lambda sample: sample.index)
    total = len(ordered)
    if total == 0:
        return {
            "total_samples": 0,
            "warmup_count": 0,
            "steady_state_samples": 0,
            "initial_rss_bytes": 0,
            "baseline_rss_bytes": 0,
            "final_rss_bytes": 0,
            "overall_peak_rss_bytes": 0,
            "steady_peak_rss_bytes": 0,
            "net_growth_bytes": 0,
            "net_growth_mib": 0.0,
            "half_split_growth_bytes": 0,
            "half_split_growth_mib": 0.0,
            "slope_bytes_per_photo": 0.0,
            "slope_mib_per_100_photos": 0.0,
            "r_squared": 0.0,
            "thresholds": {
                "max_slope_mib_per_100_photos": max_slope_mib_per_100,
                "max_half_growth_mib": max_half_growth_mib,
            },
            "status": "insufficient_samples",
            "leak_detected": False,
        }

    if warmup_count is None:
        if total >= 8:
            warmup = min(5, max(1, total // 10))
        elif total >= 4:
            warmup = 1
        else:
            warmup = 0
    else:
        warmup = max(0, min(warmup_count, max(0, total - 1)))

    steady = ordered[warmup:]
    steady_after = [s.rss_after_bytes for s in steady]
    steady_indices = [float(s.index) for s in steady]

    initial_rss = ordered[0].rss_after_bytes
    baseline_rss = steady_after[0]
    final_rss = steady_after[-1]
    overall_peak = max(s.rss_peak_bytes for s in ordered)
    steady_peak = max(s.rss_peak_bytes for s in steady)
    net_growth_bytes = final_rss - baseline_rss
    net_growth_mib = net_growth_bytes / (1024.0 * 1024.0)

    mid = len(steady_after) // 2
    if mid >= 1 and len(steady_after) - mid >= 1:
        first_half_med = statistics.median(steady_after[:mid])
        second_half_med = statistics.median(steady_after[mid:])
        half_growth_bytes = int(round(second_half_med - first_half_med))
    else:
        half_growth_bytes = 0
    half_growth_mib = half_growth_bytes / (1024.0 * 1024.0)

    slope_bytes, r_squared = _linear_regression(steady_indices, [float(v) for v in steady_after])
    slope_mib_per_100 = slope_bytes * 100.0 / (1024.0 * 1024.0)

    if len(steady) < 6:
        status = "insufficient_samples"
        leak_detected = False
    elif half_growth_mib > max_half_growth_mib and slope_mib_per_100 > max_slope_mib_per_100:
        status = "leak_suspected"
        leak_detected = True
    elif (
        half_growth_mib > max_half_growth_mib * 0.5
        and slope_mib_per_100 > max_slope_mib_per_100 * 0.5
    ):
        status = "watch"
        leak_detected = False
    else:
        status = "ok"
        leak_detected = False

    return {
        "total_samples": total,
        "warmup_count": warmup,
        "steady_state_samples": len(steady),
        "initial_rss_bytes": initial_rss,
        "baseline_rss_bytes": baseline_rss,
        "final_rss_bytes": final_rss,
        "overall_peak_rss_bytes": overall_peak,
        "steady_peak_rss_bytes": steady_peak,
        "net_growth_bytes": net_growth_bytes,
        "net_growth_mib": round(net_growth_mib, 2),
        "half_split_growth_bytes": half_growth_bytes,
        "half_split_growth_mib": round(half_growth_mib, 2),
        "slope_bytes_per_photo": round(slope_bytes, 1),
        "slope_mib_per_100_photos": round(slope_mib_per_100, 2),
        "r_squared": round(r_squared, 4),
        "thresholds": {
            "max_slope_mib_per_100_photos": max_slope_mib_per_100,
            "max_half_growth_mib": max_half_growth_mib,
        },
        "status": status,
        "leak_detected": leak_detected,
    }


def _group_stats(outcomes: Sequence[PhotoOutcome], key_fn) -> dict[str, dict[str, Any]]:
    buckets: dict[str, list[PhotoOutcome]] = {}
    for item in outcomes:
        for key in key_fn(item):
            buckets.setdefault(key, []).append(item)
    summary: dict[str, dict[str, Any]] = {}
    for key in sorted(buckets):
        rows = buckets[key]
        passed = sum(1 for r in rows if r.outcome == "passed")
        failed = len(rows) - passed
        walls = [r.wall_seconds for r in rows]
        peaks = [r.rss_peak_bytes for r in rows]
        summary[key] = {
            "count": len(rows),
            "passed": passed,
            "failed": failed,
            "median_wall_seconds": round(statistics.median(walls), 3),
            "p95_wall_seconds": round(_percentile(walls, 95.0), 3),
            "peak_rss_mib": round(max(peaks) / (1024.0 * 1024.0), 2),
        }
    return summary


def summarize_outcomes(outcomes: Sequence[PhotoOutcome]) -> dict[str, Any]:
    """Compute aggregate timing, memory, breakdown, and failure statistics."""
    total = len(outcomes)
    passed_rows = [o for o in outcomes if o.outcome == "passed"]
    failed_rows = [o for o in outcomes if o.outcome != "passed"]
    walls = [o.wall_seconds for o in outcomes]
    engine_elapsed = [o.engine_elapsed_seconds for o in passed_rows if o.engine_elapsed_seconds > 0]
    inferences = [o.inference_seconds for o in passed_rows if o.inference_seconds > 0]
    befores = [o.rss_before_bytes for o in outcomes]
    peaks = [o.rss_peak_bytes for o in outcomes]
    afters = [o.rss_after_bytes for o in outcomes]
    deltas = [o.rss_delta_bytes for o in outcomes]
    total_wall = sum(walls)
    total_input_mp = sum(o.input_megapixels for o in outcomes)
    total_output_bytes = sum(o.output_bytes for o in passed_rows)

    return {
        "total": total,
        "passed": len(passed_rows),
        "failed": len(failed_rows),
        "pass_rate": round(len(passed_rows) / total, 4) if total else 0.0,
        "worker_restarts": sum(1 for o in outcomes if o.worker_restarted),
        "total_input_megapixels": round(total_input_mp, 2),
        "total_output_mib": round(total_output_bytes / (1024.0 * 1024.0), 2),
        "timing": {
            "total_wall_seconds": round(total_wall, 3),
            "min_wall_seconds": round(min(walls), 3) if walls else 0.0,
            "median_wall_seconds": round(statistics.median(walls), 3) if walls else 0.0,
            "mean_wall_seconds": round(statistics.mean(walls), 3) if walls else 0.0,
            "p95_wall_seconds": round(_percentile(walls, 95.0), 3),
            "max_wall_seconds": round(max(walls), 3) if walls else 0.0,
            "median_engine_elapsed_seconds": (
                round(statistics.median(engine_elapsed), 3) if engine_elapsed else 0.0
            ),
            "median_inference_seconds": (
                round(statistics.median(inferences), 3) if inferences else 0.0
            ),
            "input_megapixels_per_second": (
                round(total_input_mp / total_wall, 3) if total_wall > 0 else 0.0
            ),
        },
        "memory": {
            "initial_before_rss_mib": (
                round(befores[0] / (1024.0 * 1024.0), 2) if befores else 0.0
            ),
            "min_peak_rss_mib": round(min(peaks) / (1024.0 * 1024.0), 2) if peaks else 0.0,
            "median_peak_rss_mib": (
                round(statistics.median(peaks) / (1024.0 * 1024.0), 2) if peaks else 0.0
            ),
            "p95_peak_rss_mib": round(_percentile(peaks, 95.0) / (1024.0 * 1024.0), 2),
            "max_peak_rss_mib": round(max(peaks) / (1024.0 * 1024.0), 2) if peaks else 0.0,
            "median_rss_delta_mib": (
                round(statistics.median(deltas) / (1024.0 * 1024.0), 2) if deltas else 0.0
            ),
            "final_after_rss_mib": (round(afters[-1] / (1024.0 * 1024.0), 2) if afters else 0.0),
        },
        "by_input_format": _group_stats(outcomes, lambda o: [o.input_format]),
        "by_output_format": _group_stats(outcomes, lambda o: [o.output_format]),
        "by_size_bucket": _group_stats(
            outcomes, lambda o: [size_bucket_for_mp(o.input_megapixels)]
        ),
        "by_fix_or_step": _group_stats(
            outcomes,
            lambda o: (o.fixes + o.steps) if (o.fixes or o.steps) else ["upscale_only"],
        ),
        "failures": [
            {
                "index": o.index,
                "job_id": o.job_id,
                "outcome": o.outcome,
                "input_format": o.input_format,
                "output_format": o.output_format,
                "dimensions": f"{o.width}x{o.height}",
                "recipe_label": o.recipe_label,
                "error_message": o.error_message,
            }
            for o in failed_rows
        ],
    }


def build_soak_report(
    outcomes: Sequence[PhotoOutcome],
    *,
    config: dict[str, Any],
    max_slope_mib_per_100: float = DEFAULT_LEAK_SLOPE_MIB_PER_100,
    max_half_growth_mib: float = DEFAULT_LEAK_HALF_GROWTH_MIB,
    warmup_count: int | None = None,
) -> dict[str, Any]:
    """Assemble the complete JSON-serializable soak report from photo outcomes."""
    rss_samples = [
        RssSample(
            index=o.index,
            rss_after_bytes=o.rss_after_bytes,
            rss_peak_bytes=o.rss_peak_bytes,
        )
        for o in outcomes
        if o.outcome == "passed" and o.rss_after_bytes > 0
    ]
    leak = analyze_rss_leak(
        rss_samples,
        warmup_count=warmup_count,
        max_slope_mib_per_100=max_slope_mib_per_100,
        max_half_growth_mib=max_half_growth_mib,
    )
    summary = summarize_outcomes(outcomes)
    overall_passed = summary["total"] > 0 and summary["failed"] == 0 and not leak["leak_detected"]
    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "passed": overall_passed,
        "config": config,
        "summary": summary,
        "leak_analysis": leak,
        "photos": [asdict(o) for o in outcomes],
    }


def _mib(num_bytes: int | float) -> str:
    return f"{num_bytes / (1024.0 * 1024.0):.1f} MiB"


def render_markdown_report(report: dict[str, Any]) -> str:
    """Format a soak report dict as human-readable GitHub-flavored Markdown."""
    cfg = report["config"]
    summary = report["summary"]
    leak = report["leak_analysis"]
    timing = summary["timing"]
    memory = summary["memory"]

    verdict = "PASS" if report["passed"] else "FAIL"
    lines: list[str] = [
        f"# LocalSR Soak Test Report ({verdict})",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Photos:** {summary['passed']} / {summary['total']} passed ({summary['pass_rate'] * 100:.1f}%)",
        f"- **Device / Precision:** `{cfg.get('device')}` / `{cfg.get('precision')}` (Neural Engine: `{cfg.get('neural_engine')}`)",
        f"- **Primary Model:** `{cfg.get('primary_model_id')}`",
        f"- **Installed Fix Models:** {', '.join(cfg.get('installed_fix_models') or []) or 'none (non-model steps only)'}",
        f"- **Total Input Processed:** {summary['total_input_megapixels']:.1f} MP in {timing['total_wall_seconds']:.1f} s ({timing['input_megapixels_per_second']:.2f} MP/s), Output Written: {summary['total_output_mib']:.1f} MiB",
        f"- **Worker Restarts:** {summary['worker_restarts']}",
        "",
        "## Memory & Leak Analysis",
        "",
        f"- **Leak Verdict:** `{leak['status']}` (`leak_detected={leak['leak_detected']}`)",
        f"- **Samples:** {leak['total_samples']} total ({leak['warmup_count']} warmup skipped, {leak['steady_state_samples']} steady-state)",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Initial RSS (after photo 0) | {_mib(leak['initial_rss_bytes'])} |",
        f"| Baseline RSS (post-warmup) | {_mib(leak['baseline_rss_bytes'])} |",
        f"| Final RSS | {_mib(leak['final_rss_bytes'])} |",
        f"| Overall Peak RSS | {_mib(leak['overall_peak_rss_bytes'])} |",
        f"| Steady-State Peak RSS | {_mib(leak['steady_peak_rss_bytes'])} |",
        f"| Net RSS Growth (final - baseline) | {leak['net_growth_mib']:+.2f} MiB |",
        f"| Half-Split Median RSS Growth | {leak['half_split_growth_mib']:+.2f} MiB |",
        f"| OLS Slope | {leak['slope_mib_per_100_photos']:+.2f} MiB / 100 photos (R^2 = {leak['r_squared']:.4f}) |",
        "",
        "## Timing & Peak Memory Summary",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Wall Time (min / p50 / mean / p95 / max) | {timing['min_wall_seconds']:.2f}s / {timing['median_wall_seconds']:.2f}s / {timing['mean_wall_seconds']:.2f}s / {timing['p95_wall_seconds']:.2f}s / {timing['max_wall_seconds']:.2f}s |",
        f"| Median Inference Time | {timing['median_inference_seconds']:.2f}s |",
        f"| Peak RSS per Photo (min / p50 / p95 / max) | {memory['min_peak_rss_mib']:.1f} / {memory['median_peak_rss_mib']:.1f} / {memory['p95_peak_rss_mib']:.1f} / {memory['max_peak_rss_mib']:.1f} MiB |",
        "",
    ]

    for title, key in (
        ("By Input Format", "by_input_format"),
        ("By Size Bucket", "by_size_bucket"),
        ("By Output Format", "by_output_format"),
        ("By Fix / Step", "by_fix_or_step"),
    ):
        group = summary.get(key) or {}
        if not group:
            continue
        lines.extend(
            [
                f"## {title}",
                "",
                "| Category | Count | Passed | Failed | p50 Wall (s) | p95 Wall (s) | Peak RSS (MiB) |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for name, stats in group.items():
            lines.append(
                f"| `{name}` | {stats['count']} | {stats['passed']} | {stats['failed']} "
                f"| {stats['median_wall_seconds']:.2f} | {stats['p95_wall_seconds']:.2f} "
                f"| {stats['peak_rss_mib']:.1f} |"
            )
        lines.append("")

    failures = summary.get("failures") or []
    lines.append("## Failures")
    lines.append("")
    if not failures:
        lines.append("None.")
    else:
        lines.append("| Index | Job ID | Outcome | Format | Size | Recipe | Error |")
        lines.append("| ---: | --- | --- | --- | --- | --- | --- |")
        for fail in failures:
            err = str(fail["error_message"]).replace("\n", " ").replace("|", "/")[:160]
            lines.append(
                f"| {fail['index']} | `{fail['job_id']}` | `{fail['outcome']}` "
                f"| `{fail['input_format']}->{fail['output_format']}` | {fail['dimensions']} "
                f"| `{fail['recipe_label']}` | {err} |"
            )
    lines.append("")
    return "\n".join(lines)


def write_reports(
    report: dict[str, Any],
    *,
    json_path: Path,
    md_path: Path,
) -> None:
    """Write JSON and Markdown soak reports atomically enough for release archiving."""
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")


def resolve_device(requested: str) -> str:
    """Resolve ``auto`` to MPS on Apple silicon, CUDA where available, else CPU."""
    if requested != "auto":
        return requested
    import torch

    if torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def run_soak(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    """Execute the configured soak plan against a headless worker and write reports."""
    store = ModelStore()
    installed = discover_installed_models(args.model, store=store)
    device = resolve_device(args.device)
    specs = build_soak_plan(
        args.count,
        installed,
        seed=args.seed,
        store=store,
        mix_models=not args.single_model,
    )

    worker_exe = args.worker or Path(sys.executable)
    source_root = None if args.worker is not None else args.source_root

    cleanup_dir: tempfile.TemporaryDirectory[str] | None = None
    if args.work_dir is not None:
        work_root = args.work_dir
        work_root.mkdir(parents=True, exist_ok=True)
    else:
        cleanup_dir = tempfile.TemporaryDirectory(prefix="localsr-soak-")
        work_root = Path(cleanup_dir.name)

    media_dir = work_root / "media"
    scratch_dir = work_root / "scratch"
    out_tmp_dir = work_root / "out_tmp"
    media_dir.mkdir(parents=True, exist_ok=True)
    scratch_dir.mkdir(parents=True, exist_ok=True)
    out_tmp_dir.mkdir(parents=True, exist_ok=True)

    engine_info: dict[str, Any] = {}
    capabilities_info: dict[str, Any] = {}
    outcomes: list[PhotoOutcome] = []

    def start_worker() -> SoakWorker:
        nonlocal engine_info, capabilities_info
        worker = SoakWorker(worker_exe, work_root, source_root=source_root)
        worker.wait_for("worker_ready", timeout=120.0)
        handshake = HandshakeRequest(
            client_name="localsr-soak",
            client_version="0.7.0",
            protocol_version=1,
        )
        worker.send_raw(handshake.to_json())
        engine_info = worker.wait_for("engine_info", timeout=60.0)
        worker.send("capabilities_request", {})
        capabilities_info = worker.wait_for("capabilities_info", timeout=60.0)
        return worker

    worker: SoakWorker | None = None
    try:
        worker = start_worker()
        for spec in specs:
            if worker is None:
                worker = start_worker()
                restarted = True
            else:
                restarted = False

            input_path, mask_path = generate_synthetic_image(spec, media_dir, seed=args.seed)
            output_ext = "tif" if spec.output_format == "tif" else spec.output_format
            output_path = media_dir / f"{spec.job_id}-out.{output_ext}"

            stages_payload = []
            for stage in spec.stages:
                entry = dict(stage)
                if entry.get("step") in ("repair", "remove") and mask_path is not None:
                    entry["mask_path"] = str(mask_path)
                stages_payload.append(entry)

            halo = args.halo
            if halo is None:
                catalog_model = CATALOG_BY_ID.get(spec.model_id)
                halo = catalog_model.recommended_halo if catalog_model is not None else 16

            job = JobRequest(
                job_id=spec.job_id,
                image_path=str(input_path),
                model_path=spec.model_path,
                output_path=str(output_path),
                output_format=spec.output_format,
                device=device,
                tile_size=args.tile_size,
                halo=halo,
                precision=args.precision,
                jpeg_quality=92,
                preserve_metadata=spec.preserve_metadata,
                safe_memory=True,
                output_scale=spec.output_scale,
                target_size=spec.target_size,
                output_ppi=spec.output_ppi,
                preview_enabled=spec.preview_enabled,
                scratch_directory=str(scratch_dir),
                output_temporary_directory=str(out_tmp_dir),
                stages=stages_payload,
                neural_engine=not args.no_neural_engine,
                output_bit_depth=spec.output_bit_depth,
            )
            payload = json.loads(job.to_json())["data"]
            if payload.get("target_size") is None:
                payload.pop("target_size", None)
                payload.pop("output_ppi", None)
            if payload.get("output_scale") is None:
                payload.pop("output_scale", None)

            result = worker.run_job(
                json.dumps({"type": "job_request", "data": payload}),
                timeout=args.job_timeout,
            )
            etype = result["type"]
            data = result["data"]
            out_w: int | None = None
            out_h: int | None = None
            out_bytes = 0
            error_msg = ""
            notes = ""

            if etype == "job_completed":
                try:
                    out_w, out_h, out_bytes = verify_output_image(output_path, spec)
                    outcome_name = "passed"
                    notes = str(data.get("notes") or "")
                except Exception as error:  # noqa: BLE001
                    outcome_name = "failed"
                    error_msg = f"Output verification failed: {error}"
            elif etype == "job_failed":
                outcome_name = "failed"
                error_msg = str(data.get("error_message") or "Unknown job_failed")
            elif etype == "job_cancelled":
                outcome_name = "cancelled"
                error_msg = "Job cancelled unexpectedly"
            elif etype == "timeout":
                outcome_name = "timeout"
                error_msg = str(data.get("error_message") or "Job timed out")
            else:
                outcome_name = "worker_crashed"
                error_msg = f"Unexpected worker event {etype}: {data}"

            need_restart = etype in {"process_exit", "timeout", "protocol_error"} or bool(
                data.get("restart_required")
            )
            photo_outcome = PhotoOutcome(
                index=spec.index,
                job_id=spec.job_id,
                outcome=outcome_name,
                input_format=spec.input_format,
                input_variant=spec.input_variant,
                output_format=spec.output_format,
                output_bit_depth=spec.output_bit_depth,
                width=spec.width,
                height=spec.height,
                input_megapixels=spec.input_megapixels,
                recipe_label=spec.recipe_label,
                fixes=spec.fixes,
                steps=spec.steps,
                output_scale=spec.output_scale,
                target_size=spec.target_size,
                wall_seconds=round(float(result["wall_seconds"]), 3),
                engine_elapsed_seconds=round(float(data.get("elapsed_seconds") or 0.0), 3),
                inference_seconds=round(float(data.get("inference_seconds") or 0.0), 3),
                rss_before_bytes=int(result["rss_before_bytes"]),
                rss_peak_bytes=int(result["rss_peak_bytes"]),
                rss_after_bytes=int(result["rss_after_bytes"]),
                rss_delta_bytes=int(result["rss_after_bytes"]) - int(result["rss_before_bytes"]),
                output_bytes=out_bytes,
                output_width=out_w,
                output_height=out_h,
                error_message=error_msg,
                notes=notes,
                worker_restarted=restarted,
            )
            outcomes.append(photo_outcome)

            if not args.keep_media:
                input_path.unlink(missing_ok=True)
                output_path.unlink(missing_ok=True)
                if mask_path is not None:
                    mask_path.unlink(missing_ok=True)

            print(
                f"[{spec.index + 1}/{len(specs)}] {spec.job_id} "
                f"{spec.input_format}->{spec.output_format} {spec.width}x{spec.height} "
                f"({spec.input_megapixels:.2f} MP) {spec.recipe_label}: {outcome_name} "
                f"wall={photo_outcome.wall_seconds:.2f}s "
                f"peak_rss={photo_outcome.rss_peak_bytes / (1024 * 1024):.1f} MiB",
                flush=True,
            )

            if need_restart:
                worker.close()
                worker = None
            if (args.fail_fast and outcome_name != "passed") or data.get("disk_full"):
                break
    finally:
        if worker is not None:
            worker.close()

    config = {
        "count_requested": args.count,
        "count_completed": len(outcomes),
        "seed": args.seed,
        "device": device,
        "precision": args.precision,
        "tile_size": args.tile_size,
        "halo": args.halo,
        "neural_engine": not args.no_neural_engine,
        "primary_model_id": installed.primary.model_id,
        "secondary_model_id": (
            installed.secondary_upscale.model_id if installed.secondary_upscale else None
        ),
        "installed_fix_models": sorted(installed.fix_models.keys()),
        "packaged_worker": args.worker is not None,
        "heic_enabled": heic_supported(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "engine_info": {
            "engine_id": engine_info.get("engine_id"),
            "engine_version": engine_info.get("engine_version"),
            "protocol_version": engine_info.get("protocol_version"),
        },
        "system_ram_total_bytes": capabilities_info.get("system_ram_total"),
    }
    report = build_soak_report(
        outcomes,
        config=config,
        max_slope_mib_per_100=args.max_slope_mib_per_100,
        max_half_growth_mib=args.max_half_growth_mib,
    )

    json_path = args.json_report or (args.report_dir / "soak-report.json")
    md_path = args.md_report or (args.report_dir / "soak-report.md")
    write_reports(report, json_path=json_path, md_path=md_path)
    print(f"Wrote soak JSON report: {json_path}", flush=True)
    print(f"Wrote soak Markdown report: {md_path}", flush=True)

    if cleanup_dir is not None and not args.keep_media:
        cleanup_dir.cleanup()

    return report, (0 if report["passed"] else 1)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--count", type=int, default=500, help="Number of photos to run (default: 500)"
    )
    parser.add_argument(
        "--device", default="auto", help="Execution device: auto, cpu, mps, or cuda"
    )
    parser.add_argument(
        "--precision",
        choices=("auto", "fp32", "fp16", "bf16"),
        default="auto",
        help="Worker inference precision (default: auto)",
    )
    parser.add_argument(
        "--tile-size", type=int, default=256, help="Worker tile size (default: 256)"
    )
    parser.add_argument(
        "--halo", type=int, default=None, help="Tile overlap halo (default: model halo)"
    )
    parser.add_argument("--model", default=None, help="Catalog model ID or checkpoint path")
    parser.add_argument(
        "--single-model", action="store_true", help="Do not switch between installed upscalers"
    )
    parser.add_argument(
        "--worker", type=Path, default=None, help="Optional packaged worker executable"
    )
    parser.add_argument(
        "--source-root", type=Path, default=ROOT, help="Repository root for source worker"
    )
    parser.add_argument(
        "--work-dir", type=Path, default=None, help="Scratch directory for generated media"
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=Path(tempfile.gettempdir()) / "localsr-soak-report",
        help="Directory for soak-report.json and soak-report.md",
    )
    parser.add_argument("--json-report", type=Path, default=None, help="Explicit JSON report path")
    parser.add_argument(
        "--md-report", type=Path, default=None, help="Explicit Markdown report path"
    )
    parser.add_argument("--seed", type=int, default=2026070, help="Deterministic PRNG seed")
    parser.add_argument(
        "--job-timeout", type=float, default=600.0, help="Per-job timeout in seconds"
    )
    parser.add_argument(
        "--max-slope-mib-per-100",
        type=float,
        default=DEFAULT_LEAK_SLOPE_MIB_PER_100,
        help="RSS growth slope threshold in MiB per 100 photos",
    )
    parser.add_argument(
        "--max-half-growth-mib",
        type=float,
        default=DEFAULT_LEAK_HALF_GROWTH_MIB,
        help="Half-split median RSS growth threshold in MiB",
    )
    parser.add_argument(
        "--no-neural-engine", action="store_true", help="Disable Core ML / Neural Engine"
    )
    parser.add_argument(
        "--keep-media", action="store_true", help="Keep generated input/output media"
    )
    parser.add_argument("--fail-fast", action="store_true", help="Stop on first failed photo")
    args = parser.parse_args(argv)
    if args.count < 1:
        parser.error("--count must be at least 1")
    if args.tile_size < 32 or args.tile_size > 2048:
        parser.error("--tile-size must be between 32 and 2048")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    _report, exit_code = run_soak(args)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
