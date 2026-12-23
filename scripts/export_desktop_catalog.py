#!/usr/bin/env python3
"""Export the Python model catalog for the non-Python desktop control plane."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from localsr.core.coreml_runtime import catalog_coreml_units  # noqa: E402
from localsr.core.model_catalog import (  # noqa: E402
    AUDIO_MODEL_CATALOG,
    CATALOG_REVISION,
    INTERPOLATION_MODEL_CATALOG,
    PHOTO_MODEL_CATALOG,
    STEP_DOWNLOADS,
    CatalogModel,
    ModelAvailability,
    ModelPurpose,
    all_catalog_models,
    all_video_models,
)

DEFAULT_OUTPUT = ROOT / "desktop" / "src-tauri" / "resources" / "model-catalog.json"
BENCHMARK_PROFILES_SOURCE = ROOT / "src" / "localsr" / "core" / "benchmark_profiles.json.gz"
EDIT_CATALOG_SOURCE = ROOT / "src" / "localsr" / "core" / "edit_catalog.json"
DEFAULT_EDIT_OUTPUT = ROOT / "desktop" / "src-tauri" / "resources" / "edit-catalog.json"
DEFAULT_EN_LOCALE = ROOT / "desktop" / "src" / "locales" / "en.json"

_MODEL_CATALOG_SECTIONS = (
    "models",
    "video_models",
    "interpolation_models",
    "audio_models",
    "photo_models",
)
_MODEL_CATALOG_FIELDS = ("role", "summary", "description")
_MODEL_CATALOG_RESERVED_PREFIXES = (
    "modelCatalog.variant.",
    "modelCatalog.fix.",
    "modelCatalog.step.",
)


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


def _load_benchmark_profiles(
    path: Path = BENCHMARK_PROFILES_SOURCE,
) -> dict[str, tuple[str, str]]:
    """Map catalog model_id -> (profile_id, digest) from benchmark_profiles.json.gz (shipped
    with the engine; a missing file is an error, not a catalog without estimates)."""
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        raw = json.load(handle)
    mapping: dict[str, tuple[str, str]] = {}
    for profile_id, profile in raw.get("profiles", {}).items():
        digest = str(profile.get("digest", ""))
        for model_id in profile.get("models", ()):
            mapping[str(model_id)] = (str(profile_id), digest)
    return mapping


def _encode_catalog_model(
    model: CatalogModel,
    bench_profiles: dict[str, tuple[str, str]] | None = None,
) -> dict:
    entry = asdict(model)
    profile_id, profile_digest = (bench_profiles or {}).get(model.model_id, ("", ""))
    entry["bench_profile"] = profile_id
    entry["bench_profile_digest"] = profile_digest
    entry["availability"] = str(model.availability)
    entry["purposes"] = [purpose.value for purpose in model.purposes]
    entry["quality_tier"] = int(model.quality_tier)
    entry["speed_tier"] = int(model.speed_tier)
    entry.update(
        _license_policy(model.license_name, model.commercial_use_status, model.license_url)
    )
    if model.availability == ModelAvailability.COMING_SOON:
        entry["automated_download_allowed"] = False
        entry["redistribution_allowed"] = False
        entry["preset_eligible"] = False
    # Dust & scratches and Text detector run on ONNX Runtime inside their step, not through Spandrel.
    entry["engine_id"] = (
        "localsr.onnx" if model.filename.endswith(".onnx") else "localsr.pytorch-spandrel"
    )
    # Two separate axes: `support_tier` is validation status (supported or
    # labs); `rights_status` is what the checkpoint's terms allow. Presets
    # may use Labs models whose rights are verified, never the reverse.
    entry["support_tier"] = "labs" if model.commercial_use_status != "allowed" else "supported"
    if (
        ModelPurpose.LOWLIGHT in model.purposes
        or ModelPurpose.FACE_RECOVERY in model.purposes
        or ModelPurpose.DIAGNOSIS in model.purposes
        or ModelPurpose.RAWDENOISE in model.purposes
    ):
        # Low light, Faces, Photo Check (Suggestions), and RAW denoise are Labs step models.
        entry["support_tier"] = "labs"
    entry["rights_status"] = model.rights_status
    # What Core ML runs it on (Neural Engine first, or the GPU), by the engine's own rule.
    entry["core_ml_units"] = list(catalog_coreml_units(model))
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
    if model.model_id == "realplksr_hfa2k_anime_x4":
        # Softens lines and screentones, darkens paper and washes out colour on
        # manga and comic scans (#97, #122).
        entry["support_tier"] = "labs"
    return entry


def build_manifest(profiles_path: Path = BENCHMARK_PROFILES_SOURCE) -> dict:
    bench_profiles = _load_benchmark_profiles(profiles_path)
    models = [_encode_catalog_model(model, bench_profiles) for model in all_catalog_models()]
    step_downloads = [
        _encode_catalog_model(model, bench_profiles) for model in STEP_DOWNLOADS.values()
    ]

    video_models = []
    for model in all_video_models():
        entry = asdict(model)
        entry["availability"] = str(model.availability)
        entry["files"] = [asdict(file) for file in model.files]
        entry["scales"] = list(model.scales)
        entry["unsupported_backends"] = list(model.unsupported_backends)
        entry["quality_tier"] = int(model.quality_tier)
        entry["speed_tier"] = int(model.speed_tier)
        entry.update(_license_policy(model.license_name, "allowed", model.license_url))
        if model.availability == ModelAvailability.COMING_SOON:
            entry["automated_download_allowed"] = False
            entry["redistribution_allowed"] = False
        entry["engine_id"] = f"localsr.video.{model.engine_kind}"
        entry["support_tier"] = "labs"
        video_models.append(entry)

    interpolation_models = []
    for model in INTERPOLATION_MODEL_CATALOG:
        entry = asdict(model)
        entry["availability"] = str(model.availability)
        entry["files"] = [asdict(file) for file in model.files]
        entry["scales"] = list(model.scales)
        entry["unsupported_backends"] = list(model.unsupported_backends)
        entry.update(_license_policy(model.license_name, "allowed", model.license_url))
        entry["engine_id"] = "localsr.video.rife"
        entry["support_tier"] = "labs"
        interpolation_models.append(entry)

    audio_models = []
    for model in AUDIO_MODEL_CATALOG:
        entry = asdict(model)
        entry["availability"] = str(model.availability)
        entry["files"] = [asdict(file) for file in model.files]
        entry["scales"] = list(model.scales)
        entry["unsupported_backends"] = list(model.unsupported_backends)
        entry.update(_license_policy(model.license_name, "allowed", model.license_url))
        entry["engine_id"] = f"localsr.audio.{model.engine_kind}"
        entry["support_tier"] = "supported"
        audio_models.append(entry)

    photo_models = []
    for model in PHOTO_MODEL_CATALOG:
        entry = asdict(model)
        entry["availability"] = str(model.availability)
        entry["files"] = [asdict(file) for file in model.files]
        entry["licenses"] = [asdict(part) for part in model.licenses]
        entry["scales"] = list(model.scales)
        entry["parameters"] = list(model.parameters)
        entry["unsupported_backends"] = list(model.unsupported_backends)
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
        "step_downloads": step_downloads,
    }


def encoded_manifest() -> str:
    return json.dumps(build_manifest(), indent=2, sort_keys=True) + "\n"


def build_edit_manifest() -> dict:
    raw = json.loads(EDIT_CATALOG_SOURCE.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return {"models": raw, "edit_kinds": []}
    return {
        "models": list(raw.get("models", ())),
        "edit_kinds": list(raw.get("edit_kinds", ())),
    }


def encoded_edit_manifest(manifest: dict | None = None) -> str:
    return json.dumps(build_edit_manifest() if manifest is None else manifest, indent=2) + "\n"


def _write_or_check(target: Path, content: str, *, check: bool, label: str) -> int:
    if check:
        try:
            current = target.read_text(encoding="utf-8")
        except OSError:
            print(f"missing generated desktop {label}: {target}", file=sys.stderr)
            return 1
        if current != content:
            print(
                f"desktop {label} is stale; run python scripts/export_desktop_catalog.py",
                file=sys.stderr,
            )
            return 1
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(target)
    return 0


def check_en_catalog_sync(
    manifest: dict, en_path: Path, edit_manifest: dict | None = None
) -> list[str]:
    """Return drift errors between exported model catalog copy and desktop `en.json`."""
    try:
        en_data = json.loads(en_path.read_text(encoding="utf-8"))
    except OSError as error:
        return [f"missing desktop English locale catalog {en_path}: {error}"]
    except json.JSONDecodeError as error:
        return [f"invalid JSON in desktop English locale catalog {en_path}: {error}"]
    if not isinstance(en_data, dict):
        return [f"desktop English locale catalog {en_path} must be a JSON object"]

    expected: dict[str, str] = {}
    for section in _MODEL_CATALOG_SECTIONS:
        for entry in manifest.get(section, ()):
            model_id = str(entry.get("model_id", "")).strip()
            if not model_id:
                continue
            for field in _MODEL_CATALOG_FIELDS:
                raw = entry.get(field)
                if isinstance(raw, str) and raw.strip():
                    expected[f"modelCatalog.{model_id}.{field}"] = raw.strip()
    if edit_manifest is not None:
        for entry in edit_manifest.get("models", ()):
            model_id = str(entry.get("model_id", "")).strip()
            if not model_id:
                continue
            for field in _MODEL_CATALOG_FIELDS:
                raw = entry.get(field)
                if isinstance(raw, str) and raw.strip():
                    expected[f"modelCatalog.{model_id}.{field}"] = raw.strip()

    errors: list[str] = []
    for key, value in sorted(expected.items()):
        if key not in en_data:
            errors.append(
                f"{en_path.name}: missing model catalog key {key!r} "
                "(run `node desktop/scripts/i18n-check.mjs --write`)"
            )
        elif en_data[key] != value:
            errors.append(
                f"{en_path.name}: model catalog value for {key!r} differs from model_catalog.py "
                "(run `node desktop/scripts/i18n-check.mjs --write`)"
            )

    for key in sorted(en_data):
        if (
            key.startswith("modelCatalog.")
            and not key.startswith(_MODEL_CATALOG_RESERVED_PREFIXES)
            and key not in expected
        ):
            errors.append(
                f"{en_path.name}: stale model catalog key {key!r} not in model_catalog.py "
                "(run `node desktop/scripts/i18n-check.mjs --write`)"
            )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--edit-output", type=Path, default=None)
    parser.add_argument("--en-locale", type=Path, default=None)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    edit_output = (
        args.edit_output
        if args.edit_output is not None
        else DEFAULT_EDIT_OUTPUT
        if args.output == DEFAULT_OUTPUT
        else args.output.with_name("edit-catalog.json")
    )

    manifest = build_manifest()
    edit_manifest = build_edit_manifest()
    if _write_or_check(
        args.output,
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        check=args.check,
        label="model catalog",
    ):
        return 1
    if _write_or_check(
        edit_output,
        encoded_edit_manifest(edit_manifest),
        check=args.check,
        label="edit catalog",
    ):
        return 1
    if args.check:
        en_locale = (
            args.en_locale
            if args.en_locale is not None
            else DEFAULT_EN_LOCALE
            if args.output == DEFAULT_OUTPUT
            else None
        )
        if en_locale is not None:
            sync_errors = check_en_catalog_sync(manifest, en_locale, edit_manifest)
            if sync_errors:
                for error in sync_errors:
                    print(error, file=sys.stderr)
                return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
