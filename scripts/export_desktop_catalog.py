#!/usr/bin/env python3
"""Export the Python model catalog for the non-Python desktop control plane."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from localsr.core.model_catalog import (  # noqa: E402
    AUDIO_MODEL_CATALOG,
    CATALOG_REVISION,
    INTERPOLATION_MODEL_CATALOG,
    MODEL_CATALOG,
    PHOTO_MODEL_CATALOG,
    VIDEO_MODEL_CATALOG,
    ModelPurpose,
)

DEFAULT_OUTPUT = ROOT / "desktop" / "src-tauri" / "resources" / "model-catalog.json"


def _license_policy(name: str, commercial_status: str, license_url: str) -> dict:
    normalized = name.strip()
    unclear = "clarify" in normalized.lower() or commercial_status == "unclear"
    noncommercial = commercial_status == "not-allowed" or "NC" in normalized.upper()
    return {
        "license_url": license_url,
        # The app downloads from the publisher's pinned HTTPS URL; it does not
        # mirror a checkpoint merely because an upstream URL exists.
        "automated_download_allowed": not unclear,
        "redistribution_allowed": False,
        "commercial_use_allowed": False if noncommercial else None if unclear else True,
        "attribution_required": normalized not in {"MIT", "MIT OR Apache-2.0"},
        "terms_acceptance_required": noncommercial or unclear,
    }


def build_manifest() -> dict:
    models = []
    for model in MODEL_CATALOG:
        entry = asdict(model)
        # An engine detail the window does not use.
        entry.pop("shared_tile_statistics")
        entry["purposes"] = [purpose.value for purpose in model.purposes]
        entry["quality_tier"] = int(model.quality_tier)
        entry["speed_tier"] = int(model.speed_tier)
        entry.update(
            _license_policy(model.license_name, model.commercial_use_status, model.license_url)
        )
        # The Dust & scratches model runs on ONNX Runtime inside its step, not through Spandrel.
        entry["engine_id"] = (
            "localsr.onnx" if model.filename.endswith(".onnx") else "localsr.pytorch-spandrel"
        )
        # Two separate axes: `support_tier` is validation status (supported or
        # labs); `rights_status` is what the checkpoint's terms allow. Presets
        # may use Labs models whose rights are verified, never the reverse.
        entry["support_tier"] = "labs" if model.commercial_use_status != "allowed" else "supported"
        if ModelPurpose.RAWDENOISE in model.purposes:
            # RAW denoise is a Labs step: new, measured on a few files, and a licence still to
            # be confirmed in writing (docs/model-licenses.md).
            entry["support_tier"] = "labs"
        if ModelPurpose.LOWLIGHT in model.purposes:
            # Low light is a Labs step: measured on one machine, and the most memory of a fix.
            entry["support_tier"] = "labs"
        entry["rights_status"] = model.rights_status
        entry["display_name"] = model.display_name
        entry["role"] = model.role
        entry["stage"] = model.stage_kind
        entry["fixes"] = list(model.fixes)
        entry["content"] = list(model.content)
        if model.model_id in {"realplksr_hfa2k_anime_x4", "realplksr_nomoswebphoto_x4"}:
            # Both author's model cards explicitly declare CC BY 4.0; the
            # checkpoint provenance is recorded in docs/model-licenses.md.
            # This describes the license grant, not a decision to bundle weights.
            entry["redistribution_allowed"] = (
                model.license_name == "CC BY 4.0" and model.commercial_use_status == "allowed"
            )
            # License clarification does not broaden quality/hardware claims.
            entry["support_tier"] = "labs"
        models.append(entry)

    video_models = []
    for model in VIDEO_MODEL_CATALOG:
        entry = asdict(model)
        entry["files"] = [asdict(file) for file in model.files]
        entry["quality_tier"] = int(model.quality_tier)
        entry["speed_tier"] = int(model.speed_tier)
        entry.update(_license_policy(model.license_name, "allowed", model.license_url))
        entry["engine_id"] = f"localsr.video.{model.engine_kind}"
        entry["support_tier"] = "labs"
        video_models.append(entry)

    interpolation_models = []
    for model in INTERPOLATION_MODEL_CATALOG:
        entry = asdict(model)
        entry["files"] = [asdict(file) for file in model.files]
        entry.update(_license_policy(model.license_name, "allowed", model.license_url))
        entry["engine_id"] = "localsr.video.rife"
        entry["support_tier"] = "labs"
        interpolation_models.append(entry)

    audio_models = []
    for model in AUDIO_MODEL_CATALOG:
        entry = asdict(model)
        entry["files"] = [asdict(file) for file in model.files]
        entry.update(_license_policy(model.license_name, "allowed", model.license_url))
        entry["engine_id"] = f"localsr.audio.{model.engine_kind}"
        entry["support_tier"] = "supported"
        audio_models.append(entry)

    photo_models = []
    for model in PHOTO_MODEL_CATALOG:
        entry = asdict(model)
        entry["files"] = [asdict(file) for file in model.files]
        entry["licenses"] = [asdict(part) for part in model.licenses]
        entry["scales"] = list(model.scales)
        entry["parameters"] = list(model.parameters)
        entry["quality_tier"] = int(model.quality_tier)
        entry["speed_tier"] = int(model.speed_tier)
        entry.update(_license_policy(model.license_name, "allowed", model.license_url))
        entry["engine_id"] = f"localsr.image.{model.engine_kind}"
        entry["support_tier"] = "labs"
        photo_models.append(entry)

    return {
        # Schema 2 adds the model-library fields (role, stage, fixes, content,
        # rights_status, display_name); schema 3 adds interpolation_models, the
        # optional frame-interpolation stage of a video job; schema 4 adds photo_models,
        # photo models that come as bundles (Kandinsky ImageSR). Every earlier field is
        # unchanged.
        "schema_version": 4,
        "catalog_revision": CATALOG_REVISION,
        "models": models,
        "video_models": video_models,
        "interpolation_models": interpolation_models,
        "audio_models": audio_models,
        "photo_models": photo_models,
    }


def encoded_manifest() -> str:
    return json.dumps(build_manifest(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    content = encoded_manifest()

    if args.check:
        try:
            current = args.output.read_text(encoding="utf-8")
        except OSError:
            print(f"missing generated desktop catalog: {args.output}", file=sys.stderr)
            return 1
        if current != content:
            print(
                "desktop model catalog is stale; run python scripts/export_desktop_catalog.py",
                file=sys.stderr,
            )
            return 1
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
