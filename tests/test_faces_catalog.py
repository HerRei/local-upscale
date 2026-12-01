"""The slot of the face model in the catalog: shaped like the step models, listed nowhere until released."""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import replace
from pathlib import Path

from localsr.core.model_catalog import (
    FACE_RECOVERY_SLOT,
    MODEL_CATALOG,
    ModelPurpose,
)

ROOT = Path(__file__).resolve().parents[1]


def _exporter():
    spec = importlib.util.spec_from_file_location(
        "export_desktop_catalog", ROOT / "scripts" / "export_desktop_catalog.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_face_model_is_not_in_the_catalog_until_a_file_exists():
    assert FACE_RECOVERY_SLOT not in MODEL_CATALOG
    assert all(ModelPurpose.FACE_RECOVERY not in model.purposes for model in MODEL_CATALOG)
    # Nothing to fetch: no digest, no size, no URL.
    assert (FACE_RECOVERY_SLOT.sha256, FACE_RECOVERY_SLOT.size_bytes) == ("", 0)
    assert FACE_RECOVERY_SLOT.download_url == ""
    assert FACE_RECOVERY_SLOT.commercial_use_status != "allowed"


def test_the_slot_is_a_one_times_step_model_that_no_fix_upscaler_or_preset_may_pick():
    slot = FACE_RECOVERY_SLOT
    assert slot.native_scale == 1 and slot.purposes == (ModelPurpose.FACE_RECOVERY,)
    assert slot.stage_kind == "face_recovery"
    assert slot.fixes == () and not slot.preset_eligible
    assert slot.architecture == "NAFNet"


def test_a_released_slot_exports_for_the_window_as_a_labs_step_model(monkeypatch):
    exporter = _exporter()
    released = replace(
        FACE_RECOVERY_SLOT,
        size_bytes=68_000_000,
        sha256="ab" * 32,
        download_url="https://example.invalid/localsr_faces_x1.safetensors",
        license_name="MIT",
        commercial_use_status="allowed",
        source_url="https://example.invalid/localsr-faces",
    )
    monkeypatch.setattr(exporter, "MODEL_CATALOG", (*MODEL_CATALOG, released))
    entry = next(
        item
        for item in exporter.build_manifest()["models"]
        if item["model_id"] == "localsr_faces_x1"
    )
    assert entry["purposes"] == ["face_recovery"]
    assert entry["stage"] == "face_recovery" and entry["fixes"] == []
    assert entry["support_tier"] == "labs" and entry["rights_status"] == "verified"
    assert entry["engine_id"] == "localsr.pytorch-spandrel"
