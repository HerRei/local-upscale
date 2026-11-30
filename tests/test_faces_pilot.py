"""The owner's own face model (a pilot file) end to end on a public-domain portrait.

Skipped unless LOCALSR_FACE_PILOT points at the model file (a .safetensors, NAFNet width 32, one
512 px aligned crop in and out). The detector bundle comes from LOCALSR_FACE_BUNDLE or LocalSR's
pinned downloader, as in test_faces_detection.py; without either the job test is skipped too.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from PIL import Image

from localsr.core import face_detection
from localsr.worker.server import WorkerServer

FIXTURES = Path(__file__).parent / "fixtures" / "faces"
PILOT_ENV = os.environ.get("LOCALSR_FACE_PILOT", "")

pytestmark = pytest.mark.skipif(
    not (PILOT_ENV and Path(PILOT_ENV).is_file()),
    reason="LOCALSR_FACE_PILOT does not point at a face model file",
)


@pytest.fixture(scope="module")
def bundle(tmp_path_factory) -> Path:
    from localsr.core.model_catalog import FACE_DETECTOR_MODEL, download_model

    given = os.environ.get("LOCALSR_FACE_BUNDLE")
    if given and Path(given).is_file():
        return Path(given)
    path = tmp_path_factory.mktemp("bundle") / FACE_DETECTOR_MODEL.filename
    try:
        download_model(FACE_DETECTOR_MODEL, path, max_seconds=90.0)
    except Exception as error:  # noqa: BLE001 - offline machine
        pytest.skip(f"the face detector bundle is not available: {error}")
    return path


def _register(monkeypatch, checkpoint: Path) -> None:
    from localsr.core.model_catalog import CATALOG_BY_FILENAME, CATALOG_BY_ID

    entry = SimpleNamespace(
        model_id="pilot_face_model",
        name="Pilot face model",
        display_name="Pilot face model",
        filename=checkpoint.name,
        size_bytes=checkpoint.stat().st_size,
        sha256=hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
        recommended_halo=0,
        time_factor=1.0,
        architecture="NAFNet",
    )
    monkeypatch.setitem(CATALOG_BY_FILENAME, checkpoint.name, entry)
    monkeypatch.setitem(CATALOG_BY_ID, entry.model_id, entry)


def test_the_pilot_loads_as_a_one_times_nafnet_and_gives_a_512_px_crop_back():
    from localsr.core.model_adapter import ModelAdapter

    adapter = ModelAdapter(allow_unverified_checkpoints=False)
    info = adapter.inspect(PILOT_ENV)
    assert (info.architecture, info.scale) == ("NAFNet", 1)
    assert (info.in_channels, info.out_channels) == (3, 3)
    descriptor, _ = adapter.load(PILOT_ENV, torch.device("cpu"), torch.float32)
    generator = torch.Generator().manual_seed(0)
    crop = torch.rand(1, 3, 512, 512, generator=generator)
    with torch.inference_mode():
        restored = descriptor(crop)
    assert restored.shape == crop.shape and torch.isfinite(restored).all()
    # A restorer of faces, not a generator: its answer stays near the range of its input.
    assert -0.5 < float(restored.min()) and float(restored.max()) < 1.5


def _job(tmp_path: Path, checkpoint: Path, strength: float) -> dict:
    return {
        "job_id": "pilot-job",
        "image_path": str(tmp_path / "input.png"),
        "model_path": "",
        "output_path": str(tmp_path / "output.png"),
        "scratch_directory": str(tmp_path / "scratch"),
        "output_format": "png",
        "output_bit_depth": 8,
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 64,
        "halo": 8,
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": True,
        "output_scale": 1,
        "preview_enabled": False,
        "stages": [
            {
                "kind": "faces",
                "step": "faces",
                "model_id": "pilot_face_model",
                "model_path": str(checkpoint),
                "params": {"strength": strength},
            }
        ],
    }


def _run(tmp_path, monkeypatch, bundle, strength) -> tuple[np.ndarray, np.ndarray]:
    import cv2

    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    tmp_path.mkdir(exist_ok=True)
    # The portrait blurred a little: a face that needs restoring, so the change is large enough
    # that 8-bit rounding does not hide how the strength scales it.
    photo = np.asarray(Image.open(FIXTURES / "single_portrait.jpg").convert("RGB"))
    source = cv2.GaussianBlur(photo, (0, 0), 2.5)
    Image.fromarray(source).save(tmp_path / "input.png")
    checkpoint = Path(PILOT_ENV)
    _register(monkeypatch, checkpoint)
    monkeypatch.setattr(face_detection, "_detector_model_path", lambda **_k: bundle)
    adapter = ModelAdapter(allow_unverified_checkpoints=False)
    server = WorkerServer()
    server.model_adapter = adapter
    server.engine = InferenceEngine(adapter)
    data = _job(tmp_path, checkpoint, strength)
    server._run_job(data["job_id"], data)
    with Image.open(data["output_path"]) as image:
        return source, np.asarray(image.convert("RGB"))


def test_the_pilot_restores_the_one_face_of_a_portrait_and_leaves_the_rest_alone(
    tmp_path, monkeypatch, bundle
):
    import cv2

    from localsr.core.faces.landmarks import FaceLandmarker
    from localsr.core.faces.restore import FaceSettings, find_faces

    source, full = _run(tmp_path / "full", monkeypatch, bundle, 1.0)
    assert full.shape == source.shape and full.dtype == np.uint8
    (face,) = find_faces(FaceLandmarker(bundle), source.astype(np.float32) / 255, FaceSettings())
    x, y, w, h = (int(v) for v in face.box)
    change = np.abs(full.astype(np.int16) - source.astype(np.int16)).sum(axis=2)
    # The model changed the face ...
    assert change[y : y + h, x : x + w].mean() > 2.0
    # ... and nothing beyond the face oval and its feather (a margin of one face width round it).
    mask = np.zeros(change.shape, np.uint8)
    cv2.rectangle(mask, (x - w, y - h), (x + 2 * w, y + 2 * h), 1, -1)
    assert change[mask == 0].sum() == 0
    # Half the strength gives about half the change.
    _, half = _run(tmp_path / "half", monkeypatch, bundle, 0.5)
    ratio = np.abs(half.astype(np.int16) - source.astype(np.int16)).sum() / max(change.sum(), 1)
    assert ratio == pytest.approx(0.5, abs=0.1)
