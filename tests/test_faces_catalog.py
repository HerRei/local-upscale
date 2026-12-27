"""The face model in the catalog: LocalSR's trained face restoration model.

The entry is shaped like the other step models (Low light's HVI-CIDNet): a 1x checkpoint of aligned
512 px face crops that is never a fix, upscaler or preset choice. The release check refuses it
while its hosting revision is unset (tests/test_ci_tools.py).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from localsr.core.model_catalog import (
    CATALOG_BY_ID,
    FACE_DETECTOR_MODEL,
    FACES_MODEL_REVISION,
    MODEL_CATALOG,
    TEXT_DETECTOR_MODEL,
    ModelPurpose,
)
from localsr.core.steps import STEPS_BY_ID

ROOT = Path(__file__).resolve().parents[1]
FACES = CATALOG_BY_ID["localsr_faces_x1"]


def _exporter(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_catalog_lists_one_face_recovery_model():
    models = [m for m in MODEL_CATALOG if ModelPurpose.FACE_RECOVERY in m.purposes]
    assert models == [FACES]
    assert FACES.size_bytes == 68_510_420
    assert FACES.sha256 == "bd27f3bc34bd04a9b8b15435e4530947aa201ac8481cd131f0696ec71b689527"
    assert FACES.filename == "localsr_faces_x1.safetensors"
    assert FACES.license_name == "PolyForm-Shield-1.0.0"
    assert FACES.source_url == "https://github.com/HerRei/localsr-app-models"
    assert FACES_MODEL_REVISION == "v1"
    assert FACES.download_url == (
        "https://github.com/HerRei/localsr-app-models/releases/download/v1/"
        "localsr_faces_x1.safetensors"
    )


def test_the_model_is_a_one_times_step_model_that_no_fix_upscaler_or_preset_may_pick():
    assert FACES.native_scale == 1 and FACES.purposes == (ModelPurpose.FACE_RECOVERY,)
    assert FACES.stage_kind == "face_recovery"
    assert FACES.fixes == () and not FACES.preset_eligible
    assert FACES.architecture == "NAFNet"
    assert FACES.vram_estimate_mb > 0


def test_it_exports_for_the_window_as_a_labs_step_model():
    entry = next(
        item
        for item in _exporter("export_desktop_catalog").build_manifest()["models"]
        if item["model_id"] == "localsr_faces_x1"
    )
    assert entry["purposes"] == ["face_recovery"]
    assert entry["stage"] == "face_recovery" and entry["fixes"] == []
    assert entry["support_tier"] == "labs" and entry["rights_status"] == "verified"
    assert entry["engine_id"] == "localsr.pytorch-spandrel"
    assert entry["size_bytes"] == 68_510_420


def test_the_steps_list_the_detectors_they_fetch_with_their_sizes():
    assert STEPS_BY_ID["faces"].downloads == (FACE_DETECTOR_MODEL.model_id,)
    assert STEPS_BY_ID["text"].downloads == (TEXT_DETECTOR_MODEL.model_id,)
    exported = {
        step["id"]: step["downloads"]
        for step in _exporter("export_desktop_steps").build_manifest()["steps"]
    }
    assert exported["faces"] == [
        {
            "id": "face_landmarker_bundle",
            "name": "Face Landmarker bundle",
            "size_bytes": 3_758_596,
        }
    ]
    assert exported["text"] == [
        {
            "id": "ppocrv4_text_detector",
            "name": "PP-OCRv4 Text Detector (mobile)",
            "size_bytes": 4_745_517,
        }
    ]
    assert all(files == [] for step, files in exported.items() if step not in ("faces", "text"))
    # The sizes are the 3.8 MB and 4.7 MB the window names.
    assert (round(3_758_596 / 1e6, 1), round(4_745_517 / 1e6, 1)) == (3.8, 4.7)


def test_face_batch_is_one_when_gpu_memory_is_tight(monkeypatch):
    import torch

    from localsr.core.faces.model import face_batch_for_device

    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda device: (2 * 1024**3, 3 * 1024**3))
    assert face_batch_for_device("cuda:0", 4) == 1
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda device: (8 * 1024**3, 12 * 1024**3))
    assert face_batch_for_device("cuda:0", 4) == 4


def test_held_small_face_model_is_dormant_until_revision_is_set(tmp_path):
    import pytest

    from localsr.core import face_detection
    from localsr.core.model_catalog import (
        CATALOG_BY_FILENAME,
        CATALOG_BY_ID,
        HELD_SMALL_FACE_MODEL,
        SMALL_FACE_MODEL,
        SMALL_FACES_MODEL_REVISION,
        STEP_DOWNLOADS,
        UNSET_REVISION,
        ModelDownloadError,
        download_model,
    )

    assert SMALL_FACES_MODEL_REVISION == UNSET_REVISION
    assert SMALL_FACE_MODEL is None
    assert HELD_SMALL_FACE_MODEL not in MODEL_CATALOG
    assert HELD_SMALL_FACE_MODEL.model_id not in CATALOG_BY_ID
    assert HELD_SMALL_FACE_MODEL.filename not in CATALOG_BY_FILENAME
    assert HELD_SMALL_FACE_MODEL.model_id not in STEP_DOWNLOADS
    assert face_detection.small_face_model_path(allow_download=False) is None

    assert HELD_SMALL_FACE_MODEL.size_bytes == 68_510_212
    assert (
        HELD_SMALL_FACE_MODEL.sha256
        == "24c231023a8827bceea17c0aff469059a29a5c9d2f5ff3573991b51e6b1856e6"
    )
    assert HELD_SMALL_FACE_MODEL.architecture == "NAFNet"
    assert HELD_SMALL_FACE_MODEL.native_scale == 1
    assert HELD_SMALL_FACE_MODEL.license_name == "CC BY 4.0"

    with pytest.raises(ModelDownloadError, match="not available for download yet"):
        download_model(
            HELD_SMALL_FACE_MODEL,
            tmp_path / HELD_SMALL_FACE_MODEL.filename,
            opener=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("must not connect")),
            max_attempts=1,
        )
