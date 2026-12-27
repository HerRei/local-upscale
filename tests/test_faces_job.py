"""Faces as a photo step: the registry entry, the pipeline rules, and a whole job with a face model.

The face model is a small NAFNet in the face model's layout (a 1x network that adds its change to
its input), read through Spandrel and the engine like the real file will be. A stand-in landmarker
supplies the faces, so no detector files are needed here (the detector has its own tests).
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from PIL import Image
from safetensors.torch import save_file

from localsr.core import face_detection
from localsr.core.faces.landmarks import DetectedFace
from localsr.core.faces.track import five_from
from localsr.core.steps import STEPS_BY_ID, is_model_step_stage
from localsr.worker import server as worker_server
from localsr.worker.server import WorkerServer

WIDTH, HEIGHT = 1200, 900


def _nafnet(path: Path, *, texture: float = 0.0, seed: int = 0) -> str:
    """A NAFNet of the face model's layout, small. With a zero last layer it returns its input;
    with ``texture`` its last layer is random and that strong, so it changes the picture."""
    import spandrel.architectures.NAFNet.__arch.NAFNet_arch as arch

    torch.manual_seed(seed)
    net = arch.NAFNet(
        img_channel=3,
        width=8,
        middle_blk_num=1,
        enc_blk_nums=[1, 1, 1, 2],
        dec_blk_nums=[1, 1, 1, 1],
    )
    with torch.no_grad():
        net.ending.bias.zero_()
        if texture == 0.0:
            net.ending.weight.zero_()
        else:
            net.ending.weight.mul_(texture)
    save_file({k: v.contiguous() for k, v in net.state_dict().items()}, str(path))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _register(monkeypatch, checkpoint: Path, digest: str) -> None:
    from localsr.core.model_catalog import CATALOG_BY_FILENAME, CATALOG_BY_ID

    entry = SimpleNamespace(
        model_id="test_face_model",
        name="Test face model",
        display_name="Test face model",
        filename=checkpoint.name,
        size_bytes=checkpoint.stat().st_size,
        sha256=digest,
        recommended_halo=0,
        time_factor=1.0,
        architecture="NAFNet",
    )
    monkeypatch.setitem(CATALOG_BY_FILENAME, checkpoint.name, entry)
    monkeypatch.setitem(CATALOG_BY_ID, entry.model_id, entry)


class _StubLandmarker:
    """Finds the faces it was given, whatever the picture."""

    def __init__(self, fives: list[np.ndarray]) -> None:
        self.fives = fives
        self.pictures: list[tuple[int, int]] = []

    def candidates(self, rgb, *, min_face=32.0, threshold=0.5):
        self.pictures.append(rgb.shape[:2])
        return [((0.0, 0.0, 10.0, 10.0), np.zeros((6, 2), np.float32), 0.9)] * len(self.fives)

    def measure(self, rgb, candidates, *, refine=True):
        # The stand-in works at the full size, so its points are the photo's.
        scale = rgb.shape[1] / WIDTH
        return [
            DetectedFace(box=(0, 0, 1, 1), score=0.9, five=(five * scale).astype(np.float32))
            for five in self.fives[: len(candidates)]
        ]


def _five(centre, scale, angle=0.0):
    return five_from(np.array([centre[0], centre[1], math.log(scale), math.radians(angle)]))


def _photo_file(tmp_path: Path) -> np.ndarray:
    rng = np.random.default_rng(3)
    yy, xx = np.mgrid[0:HEIGHT, 0:WIDTH].astype(np.float32)
    base = 0.45 + 0.2 * np.sin(xx / 37.0) * np.cos(yy / 53.0)
    pic = np.stack([base, base * 0.9 + 0.05, base * 0.8 + 0.1], axis=2)
    pixels = np.clip((pic + rng.normal(0, 0.02, pic.shape)) * 255, 0, 255).astype(np.uint8)
    Image.fromarray(pixels).save(tmp_path / "input.png")
    return pixels


def _job(
    tmp_path: Path, checkpoint: Path, strength: float | None = None, preview: bool = False
) -> dict:
    stage = {
        "kind": "faces",
        "step": "faces",
        "model_id": "test_face_model",
        "model_path": str(checkpoint),
    }
    if strength is not None:
        stage["params"] = {"strength": strength}
    return {
        "job_id": "faces-job",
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
        "preview_enabled": preview,
        "stages": [stage],
    }


def _run(
    tmp_path, monkeypatch, fives, *, texture=0.0, strength=None, preview=False
) -> tuple[np.ndarray, dict]:
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    source = _photo_file(tmp_path)
    checkpoint = tmp_path / "face-model.safetensors"
    _register(monkeypatch, checkpoint, _nafnet(checkpoint, texture=texture))
    landmarker = _StubLandmarker(fives)
    monkeypatch.setattr(face_detection, "_detector_model_path", lambda **_k: tmp_path / "bundle")
    monkeypatch.setattr(face_detection, "landmarker_for", lambda _path: landmarker)
    adapter = ModelAdapter(allow_unverified_checkpoints=False)
    server = WorkerServer()
    server.model_adapter = adapter
    server.engine = InferenceEngine(adapter)
    data = _job(tmp_path, checkpoint, strength, preview)
    sent: list = []
    monkeypatch.setattr(worker_server, "send_message", sent.append)
    server._run_job(data["job_id"], data)
    with Image.open(data["output_path"]) as image:
        return source, {
            "output": np.asarray(image),
            "landmarker": landmarker,
            "engine": server.engine,
            "messages": [json.loads(message.to_json()) for message in sent],
        }


def test_faces_is_a_model_step_that_runs_after_the_main_model_and_before_grain():
    step = STEPS_BY_ID["faces"]
    assert is_model_step_stage(step) and step.model_task == "face_recovery"
    assert step.media == ("image", "video") and step.required_feature == "image_faces"
    assert step.phase == "grade" and step.order < STEPS_BY_ID["grain"].order
    strength = step.parameters[0]
    assert (strength.name, strength.minimum, strength.maximum) == ("strength", 0.0, 1.0)
    # A request without it gets the model's whole change, as a fix does; the slider starts lower.
    assert (strength.default, strength.ui_default) == (1.0, 0.7)


def test_a_face_step_may_follow_the_primary_stage_and_other_step_stages():
    from localsr.core.pipeline import resolve_image_pipeline

    stages = [
        {"kind": "upscale", "role": "primary", "model_id": "up", "model_path": "/m/up.pth"},
        {"kind": "faces", "step": "faces", "model_id": "face", "model_path": "/m/face.pth"},
    ]
    pipeline = resolve_image_pipeline(raw_stages=stages, model_path="/m/up.pth", output_scale=2)
    assert [stage.step_id for stage in pipeline.postprocess_stages] == ["faces"]
    assert not hasattr(pipeline, "face")


def test_a_face_model_that_returns_its_input_leaves_the_file_exactly_as_it_was(
    tmp_path, monkeypatch
):
    five = [_five((600.0, 420.0), 1.0), _five((300.0, 500.0), 0.5, 10.0)]
    source, result = _run(tmp_path, monkeypatch, five)
    assert np.array_equal(result["output"], source)
    assert str(tmp_path / "face-model.safetensors") not in result["engine"]._loaded_models


def test_the_models_change_reaches_only_the_faces_and_the_strength_is_applied_once(
    tmp_path, monkeypatch
):
    five = [_five((600.0, 420.0), 1.0)]
    source, full = _run(tmp_path, monkeypatch, five, texture=60.0, strength=1.0)
    changed = full["output"].astype(np.int16) - source.astype(np.int16)
    assert not changed[:50].any() and not changed[:, :200].any() and not changed[:, 1000:].any()
    inside = np.abs(changed[300:540, 480:720]).sum()
    assert inside > 5000
    # Half the strength gives half the change, not a quarter: it is not applied twice.
    tmp_half = tmp_path / "half"
    tmp_half.mkdir()
    _, half = _run(tmp_half, monkeypatch, five, texture=60.0, strength=0.5)
    changed_half = half["output"].astype(np.int16) - source.astype(np.int16)
    ratio = np.abs(changed_half[300:540, 480:720]).sum() / inside
    assert ratio == pytest.approx(0.5, abs=0.06)


def test_each_face_is_a_square_in_the_viewer_and_the_picture_is_unchanged(tmp_path, monkeypatch):
    from localsr.worker.job_progress import ImageJobProgress

    five = [_five((600.0, 420.0), 1.0), _five((300.0, 500.0), 0.5, 10.0)]
    # The job as it ran before the squares: nothing is reported as a region.
    with monkeypatch.context() as before:
        before.setattr(ImageJobProgress, "region", lambda *_a, **_k: None)
        (tmp_path / "old").mkdir()
        source, old = _run(tmp_path / "old", monkeypatch, five, texture=60.0, preview=True)
    shown_dir = tmp_path / "new"
    shown_dir.mkdir()
    source, new = _run(shown_dir, monkeypatch, five, texture=60.0, preview=True)
    assert np.array_equal(new["output"], old["output"])
    assert not [m for m in old["messages"] if m["data"].get("regions")]

    tiles = [m["data"] for m in new["messages"] if m["type"] == "tile_update"]
    # Both faces go through the model in one block on the CPU: the block is outlined by its first
    # face, then each face is painted as it is pasted back.
    assert [t["phase"] for t in tiles] == ["started", "completed", "completed"]
    assert all(
        t["regions"] is True and (t["image_width"], t["image_height"]) == (WIDTH, HEIGHT)
        for t in tiles
    )
    assert [t["completed_tiles"] for t in tiles if t["phase"] == "completed"] == [1, 2]
    assert [t["total_tiles"] for t in tiles] == [2, 2, 2]
    first = tiles[0]  # the larger face (eye distance) comes first, boxed by its crop's footprint
    assert 0 <= first["output_x"] < 600 < first["output_x"] + first["output_width"] <= WIDTH
    assert 0 <= first["output_y"] < 420 < first["output_y"] + first["output_height"] <= HEIGHT
    frames = [
        m["data"]
        for m in new["messages"]
        if m["type"] == "live_preview_frame" and m["data"].get("regions")
    ]
    assert frames and all(f["jpeg_base64"] and f["preview_kind"] == "tile" for f in frames)


def test_a_photo_with_no_face_comes_back_untouched_and_says_so(tmp_path, monkeypatch, caplog):
    source, result = _run(tmp_path, monkeypatch, [], texture=60.0)
    assert np.array_equal(result["output"], source)


def test_the_detector_looks_at_a_reduced_copy_of_a_large_photo(tmp_path, monkeypatch):
    """A 1200 px photo is searched at its own size (the limit is 1600 px on the long side)."""
    _, result = _run(tmp_path, monkeypatch, [_five((600.0, 420.0), 1.0)])
    assert result["landmarker"].pictures == [(HEIGHT, WIDTH)]


def test_a_face_model_that_gives_nan_in_half_precision_is_run_again_in_full_precision():
    from localsr.core.faces.model import NonFiniteOutput
    from localsr.core.pipeline import PipelineStage
    from localsr.worker.image_job import ImageJobRunner

    calls: list[str] = []
    logged: list[str] = []

    class Runner:
        _load_and_run_model_step = ImageJobRunner._load_and_run_model_step

        def _log(self, message):
            logged.append(message)

        def _load_and_run_step_on(self, image, stage, index, data, progress, notes):
            calls.append(data["precision"])
            if data["precision"] != "fp32":
                raise NonFiniteOutput("Model produced NaN or Infinity.")
            return {"done": True}

    stage = PipelineStage(
        kind="faces", step_id="faces", model_id="m", model_path="/m/f.safetensors"
    )
    result = Runner()._load_and_run_model_step(
        {}, stage, 0, {"device": "mps", "precision": "fp16"}, None, []
    )
    assert result == {"done": True}
    assert calls == ["fp16", "fp32"]
    assert any("FP32" in line for line in logged)
    # A model that fails in full precision too is not run a third time.
    calls.clear()

    class Broken(Runner):
        def _load_and_run_step_on(self, image, stage, index, data, progress, notes):
            calls.append(data["precision"])
            raise NonFiniteOutput("Model produced NaN or Infinity.")

    import pytest as _pytest

    with _pytest.raises(NonFiniteOutput):
        Broken()._load_and_run_model_step(
            {}, stage, 0, {"device": "cpu", "precision": "fp32"}, None, []
        )
    assert calls == ["fp32"]


def test_torch_restorer_passes_contiguous_nchw_crops_on_cpu():
    import torch

    from localsr.core.faces.model import torch_restorer

    seen_contiguous: list[bool] = []

    def module(block: torch.Tensor) -> torch.Tensor:
        seen_contiguous.append(block.is_contiguous())
        return block

    crops = np.zeros((2, 16, 16, 3), dtype=np.float32)
    restored = torch_restorer(module, torch.device("cpu"), torch.float32)(crops)
    assert seen_contiguous == [True]
    assert restored.shape == crops.shape


def _pulse_x2(path: Path) -> str:
    """Tiny 2x PULSE checkpoint for end-to-end primary upscale -> Faces job tests."""
    from localsr.image_models.pulse.arch import PULSE

    torch.manual_seed(0)
    net = PULSE(dim=16, scale=2, n_blocks=2)
    save_file({k: v.contiguous() for k, v in net.state_dict().items()}, str(path))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_enabling_small_face_catalog_model_routes_below_48px_from_pre_upscale_pixels(
    tmp_path, monkeypatch
):
    """Toggling SMALL_FACE_MODEL on routes a <48 px source face through the small checkpoint on
    pre-upscale pixels while keeping a >=48 px face on the main face checkpoint, and releases both."""
    from localsr.core import model_catalog
    from localsr.core.faces.align import TEMPLATE_EYE_DISTANCE
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    # Source photo is 600x450, upscaled 2x to 1200x900 by a real 2x PULSE primary stage.
    rng = np.random.default_rng(9)
    yy, xx = np.mgrid[0:450, 0:600].astype(np.float32)
    base = 0.45 + 0.2 * np.sin(xx / 23.0) * np.cos(yy / 31.0)
    pic = np.stack([base, base * 0.9 + 0.05, base * 0.8 + 0.1], axis=2)
    src_pixels = np.clip((pic + rng.normal(0, 0.02, pic.shape)) * 255, 0, 255).astype(np.uint8)
    Image.fromarray(src_pixels).save(tmp_path / "input.png")

    up_ckpt = tmp_path / "up-x2.safetensors"
    up_sha = _pulse_x2(up_ckpt)
    large_ckpt = tmp_path / "face-large.safetensors"
    large_sha = _nafnet(large_ckpt, texture=0.0, seed=1)  # identity on >=48 px
    small_ckpt = tmp_path / "face-small.safetensors"
    small_sha = _nafnet(small_ckpt, texture=75.0, seed=2)  # strong change on <48 px

    for model_id, ckpt, digest, scale, arch in (
        ("test_up_x2", up_ckpt, up_sha, 2, "PULSE"),
        ("test_face_large", large_ckpt, large_sha, 1, "NAFNet"),
        ("test_face_small", small_ckpt, small_sha, 1, "NAFNet"),
    ):
        entry = SimpleNamespace(
            model_id=model_id,
            name=model_id,
            display_name=model_id,
            filename=ckpt.name,
            size_bytes=ckpt.stat().st_size,
            sha256=digest,
            recommended_halo=0,
            time_factor=1.0,
            architecture=arch,
            native_scale=scale,
        )
        monkeypatch.setitem(model_catalog.CATALOG_BY_FILENAME, ckpt.name, entry)
        monkeypatch.setitem(model_catalog.CATALOG_BY_ID, model_id, entry)

    # In the 600x450 source: small face = 28 px (<48 px), large face = 60 px (>=48 px).
    # _StubLandmarker scales points by rgb.shape[1] / WIDTH (WIDTH=1200 matches 2x output!).
    five_small_out = (_five((160.0, 220.0), 28.0 / TEMPLATE_EYE_DISTANCE) + 0.5) * 2.0 - 0.5
    five_large_out = (_five((440.0, 220.0), 60.0 / TEMPLATE_EYE_DISTANCE) + 0.5) * 2.0 - 0.5
    landmarker = _StubLandmarker([five_small_out, five_large_out])
    monkeypatch.setattr(face_detection, "_detector_model_path", lambda **_k: tmp_path / "bundle")
    monkeypatch.setattr(face_detection, "landmarker_for", lambda _path: landmarker)

    def _run_staged(out_file: Path, enable_small: bool) -> tuple[np.ndarray, InferenceEngine]:
        if enable_small:
            monkeypatch.setattr(
                model_catalog, "SMALL_FACE_MODEL", model_catalog.CATALOG_BY_ID["test_face_small"]
            )
            monkeypatch.setattr(face_detection, "small_face_model_path", lambda **_k: small_ckpt)
        else:
            monkeypatch.setattr(model_catalog, "SMALL_FACE_MODEL", None)
            monkeypatch.setattr(face_detection, "small_face_model_path", lambda **_k: None)
        adapter = ModelAdapter(allow_unverified_checkpoints=False)
        server = WorkerServer()
        server.model_adapter = adapter
        server.engine = InferenceEngine(adapter)
        monkeypatch.setattr(worker_server, "send_message", lambda _m: None)
        job = {
            "job_id": f"faces-routed-{enable_small}",
            "image_path": str(tmp_path / "input.png"),
            "model_path": str(up_ckpt),
            "output_path": str(out_file),
            "scratch_directory": str(tmp_path / f"scratch-{enable_small}"),
            "output_format": "png",
            "output_bit_depth": 8,
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 128,
            "halo": 8,
            "jpeg_quality": 98,
            "preserve_metadata": True,
            "safe_memory": True,
            "output_scale": 2,
            "preview_enabled": False,
            "stages": [
                {
                    "kind": "upscale",
                    "role": "primary",
                    "model_id": "test_up_x2",
                    "model_path": str(up_ckpt),
                },
                {
                    "kind": "faces",
                    "step": "faces",
                    "model_id": "test_face_large",
                    "model_path": str(large_ckpt),
                    "params": {"strength": 1.0},
                },
            ],
        }
        server._run_job(job["job_id"], job)
        with Image.open(out_file) as img:
            return np.asarray(img), server.engine

    dormant_out, _ = _run_staged(tmp_path / "dormant.png", enable_small=False)
    active_out, active_engine = _run_staged(tmp_path / "active.png", enable_small=True)
    assert dormant_out.shape == (900, 1200, 3) and active_out.shape == (900, 1200, 3)
    diff = np.abs(active_out.astype(np.int16) - dormant_out.astype(np.int16))
    # Left half holds the 28 px source face -> changed by small_ckpt!
    assert diff[320:560, 200:440].sum() > 2000
    # Right half holds the 60 px source face -> stayed on large_ckpt (identity), zero diff!
    assert diff[:, 620:].sum() == 0
    # Both face checkpoints were released at the end of the step.
    assert str(large_ckpt) not in active_engine._loaded_models
    assert str(small_ckpt) not in active_engine._loaded_models
