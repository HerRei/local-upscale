"""The preview patch: a square of one photo run through a plan, with its cache."""

from __future__ import annotations

import base64
import io
import json
import threading
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
import spandrel.architectures.ESRGAN as E
import torch
from PIL import Image

from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import ModelAdapter
from localsr.worker import server as worker_server
from localsr.worker.server import WorkerServer

SIZE = (300, 260)  # width, height


def _checkpoint(path: Path, scale: int, seed: int) -> str:
    """A tiny ESRGAN that changes the picture visibly: untrained it answers near zero."""
    torch.manual_seed(seed)
    model = E.ESRGAN(in_nc=3, out_nc=3, num_filters=8, num_blocks=1, scale=scale)
    weights = model.state_dict()
    last = max(int(key.split(".")[1]) for key in weights if key.endswith("weight"))
    with torch.no_grad():
        weights[f"model.{last}.weight"].mul_(6)
        weights[f"model.{last}.bias"].add_(0.45)
    torch.save(weights, path)
    return str(path)


def _picture(path: Path, size: tuple[int, int] = SIZE, seed: int = 5) -> str:
    rng = np.random.default_rng(seed)
    width, height = size
    x = np.linspace(40, 210, width, dtype=np.float32)[None, :, None]
    y = np.linspace(0, 40, height, dtype=np.float32)[:, None, None]
    pixels = x + y + np.array([0, 12, 24], dtype=np.float32) + rng.normal(0, 14, (height, width, 3))
    Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8)).save(path)
    return str(path)


def _fix(model_path: str, fix: str = "noise") -> dict:
    return {
        "kind": "restore",
        "role": "fix",
        "fix": fix,
        "model_id": f"test-{fix}",
        "model_path": model_path,
    }


def _upscale(model_path: str) -> dict:
    return {
        "kind": "upscale",
        "role": "primary",
        "model_id": "test-upscale",
        "model_path": model_path,
    }


class Harness:
    def __init__(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setenv("LOCALSR_WORK_DIR", str(tmp_path / "work"))
        self.tmp = tmp_path
        self.server = WorkerServer()
        self.adapter = ModelAdapter(allow_unverified_checkpoints=True)
        self.engine = InferenceEngine(self.adapter)
        self.server.model_adapter = self.adapter
        self.server.engine = self.engine
        self.sent: list = []
        monkeypatch.setattr(worker_server, "send_message", self.sent.append)
        self.loads = 0
        original = self.engine.load_model

        def counted(*args, **kwargs):
            self.loads += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(self.engine, "load_model", counted)
        self.noise = _checkpoint(tmp_path / "noise.pth", 1, 1)
        self.jpeg = _checkpoint(tmp_path / "jpeg.pth", 1, 2)
        self.up2 = _checkpoint(tmp_path / "up2.pth", 2, 3)
        self.up4 = _checkpoint(tmp_path / "up4.pth", 4, 4)
        self.image = _picture(tmp_path / "photo.png")

    def data(self, stages: list[dict], **fields) -> dict:
        data = {
            "patch_id": "p1",
            "slot": "a",
            "image_path": self.image,
            "frame_index": -1,
            "region": {"x": 40, "y": 30, "width": 192, "height": 192},
            "padding": 32,
            "stages": stages,
            "output_scale": 1,
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 256,
            "halo": 16,
            "neural_engine": False,
            "safe_memory": True,
        }
        data.update(fields)
        return data

    def run(self, stages: list[dict], **fields) -> list[dict]:
        self.sent.clear()
        self.server._run_patch(self.data(stages, **fields))
        return [json.loads(message.to_json()) for message in self.sent]


@pytest.fixture
def harness(monkeypatch, tmp_path):
    return Harness(monkeypatch, tmp_path)


def _types(messages: list[dict]) -> list[str]:
    return [message["type"] for message in messages]


def _png(stage: dict) -> np.ndarray:
    data = base64.b64decode(stage["data"]["png_base64"])
    with Image.open(io.BytesIO(data)) as image:
        assert image.mode == "RGB"
        return np.asarray(image)


def _done(messages: list[dict]) -> list[dict]:
    return [m for m in messages if m["type"] == "patch_stage" and m["data"]["state"] == "done"]


def test_the_worker_lists_the_feature():
    from localsr.worker.server import _engine_features

    features = _engine_features([])
    assert "patch_preview" in features
    assert "patch_remove" in features
    assert "patch_external_ffmpeg" in features


def test_one_noise_step_answers_with_a_png_of_the_region(harness):
    messages = harness.run(
        [_fix(harness.noise)], region={"x": 40, "y": 30, "width": 192, "height": 192}
    )
    assert _types(messages) == ["patch_started", "patch_stage", "patch_stage", "patch_completed"]
    running, done = messages[1]["data"], messages[2]
    assert (running["state"], running["stage_index"], running["stage_count"]) == ("running", 0, 1)
    assert done["data"]["cached"] is False
    assert (done["data"]["width"], done["data"]["height"]) == (192, 192)
    assert _png(done).shape == (192, 192, 3)
    assert done["data"]["elapsed_seconds"] > 0
    assert messages[3]["data"]["patch_id"] == "p1"


def test_the_full_size_region_is_384_square(harness):
    harness.image = _picture(harness.tmp / "big.png", (500, 450))
    messages = harness.run(
        [_fix(harness.noise)], region={"x": 20, "y": 10, "width": 384, "height": 384}
    )
    assert _png(_done(messages)[0]).shape == (384, 384, 3)


def test_noise_then_the_upscaler_grows_the_second_picture(harness):
    harness.image = _picture(harness.tmp / "big.png", (500, 450))
    messages = harness.run(
        [_fix(harness.noise), _upscale(harness.up4)],
        region={"x": 20, "y": 10, "width": 384, "height": 384},
        output_scale=4,
    )
    first, second = _done(messages)
    assert _png(first).shape == (384, 384, 3)
    assert _png(second).shape == (1536, 1536, 3)
    assert (second["data"]["stage_index"], second["data"]["stage_count"]) == (1, 2)


def test_an_output_size_below_the_native_scale_is_resized(harness):
    messages = harness.run([_upscale(harness.up4)], output_scale=2)
    assert _png(_done(messages)[0]).shape == (384, 384, 3)


def test_the_same_request_again_is_answered_from_the_cache_without_loading_a_model(harness):
    stages = [_fix(harness.noise), _upscale(harness.up2)]
    first = harness.run(stages, output_scale=2)
    loads = harness.loads
    assert loads >= 2
    second = harness.run(stages, output_scale=2)
    assert harness.loads == loads
    assert [m["data"]["cached"] for m in _done(second)] == [True, True]
    assert "running" not in [m["data"].get("state") for m in second if m["type"] == "patch_stage"]
    for before, after in zip(_done(first), _done(second), strict=True):
        assert before["data"]["png_base64"] == after["data"]["png_base64"]


def test_a_changed_order_reuses_nothing_and_an_old_prefix_is_still_cached(harness):
    noise, jpeg = _fix(harness.noise), _fix(harness.jpeg, "jpeg")
    harness.run([noise])
    reordered = harness.run([jpeg, noise])
    assert [m["data"]["cached"] for m in _done(reordered)] == [False, False]
    alone = harness.run([noise])
    assert [m["data"]["cached"] for m in _done(alone)] == [True]


def test_a_new_last_step_runs_only_itself(harness):
    noise = _fix(harness.noise)
    harness.run([noise])
    loads = harness.loads
    grown = harness.run([noise, _upscale(harness.up2)], output_scale=2)
    assert [m["data"]["cached"] for m in _done(grown)] == [True, False]
    # The upscaler loads; the fix does not.
    assert harness.loads == loads + 1


def _with_strength(stage: dict, strength: float | None) -> dict:
    return stage if strength is None else {**stage, "params": {"strength": strength}}


def test_a_new_strength_mixes_again_without_the_model(harness):
    noise = _fix(harness.noise)
    full = harness.run([noise])
    loads = harness.loads
    assert loads == 1
    light = harness.run([_with_strength(noise, 0.4)])
    # The whole result is in the cache: the mix needs no model and says it was cached.
    assert harness.loads == loads
    assert [m["data"]["cached"] for m in _done(light)] == [True]
    assert "running" not in [m["data"].get("state") for m in light if m["type"] == "patch_stage"]
    full_png, light_png = _png(_done(full)[0]), _png(_done(light)[0])
    assert not np.array_equal(full_png, light_png)
    medium = harness.run([_with_strength(noise, 0.7)])
    assert harness.loads == loads
    again = harness.run([noise])
    assert harness.loads == loads
    assert [m["data"]["cached"] for m in _done(again)] == [True]
    assert _png(_done(again)[0]).tolist() == full_png.tolist()
    # The mix is the picture's own pixels moved toward the fix's, within one level.
    with Image.open(harness.image) as source:
        original = np.asarray(source.convert("RGB"))[30:222, 40:232].astype(np.float32)
    expected = original + 0.4 * (full_png.astype(np.float32) - original)
    assert np.abs(light_png.astype(np.float32) - expected).max() <= 1.0
    assert not np.array_equal(_png(_done(medium)[0]), light_png)


def test_a_strength_first_run_loads_the_model_once_and_a_following_step_runs_again(harness):
    noise = _with_strength(_fix(harness.noise), 0.4)
    first = harness.run([noise])
    assert [m["data"]["cached"] for m in _done(first)] == [False]
    assert harness.loads == 1
    loads = harness.loads
    grown = harness.run([noise, _upscale(harness.up2)], output_scale=2)
    assert [m["data"]["cached"] for m in _done(grown)] == [True, False]
    assert harness.loads == loads + 1
    # A new strength changes the second step's input, so it runs again.
    changed = harness.run(
        [_with_strength(_fix(harness.noise), 0.7), _upscale(harness.up2)], output_scale=2
    )
    assert [m["data"]["cached"] for m in _done(changed)] == [True, False]


@pytest.mark.parametrize(
    "region",
    [
        {"x": 0, "y": 0, "width": 192, "height": 192},
        {"x": 108, "y": 68, "width": 192, "height": 192},
    ],
)
def test_a_region_at_a_corner_has_its_size(harness, region):
    messages = harness.run([_fix(harness.noise)], region=region)
    assert _types(messages)[-1] == "patch_completed"
    assert _png(_done(messages)[0]).shape == (192, 192, 3)


def test_a_region_past_the_edge_is_cut_to_the_picture(harness):
    messages = harness.run(
        [_fix(harness.noise)], region={"x": 200, "y": 200, "width": 384, "height": 384}
    )
    assert _png(_done(messages)[0]).shape == (60, 100, 3)


def test_a_region_outside_the_picture_fails(harness):
    messages = harness.run(
        [_fix(harness.noise)], region={"x": 400, "y": 0, "width": 64, "height": 64}
    )
    assert messages[-1]["type"] == "patch_failed"
    assert "outside" in messages[-1]["data"]["error_message"]


def test_the_patch_equals_the_same_pixels_of_a_job(harness):
    from localsr.worker.server import WorkerServer as Server

    size = (200, 200)
    harness.image = _picture(harness.tmp / "tile.png", size)
    output = harness.tmp / "job.png"
    job = {
        "job_id": "job",
        "image_path": harness.image,
        "model_path": "",
        "output_path": str(output),
        "scratch_directory": str(harness.tmp / "scratch"),
        "output_format": "png",
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 256,
        "halo": 16,
        "jpeg_quality": 95,
        "preserve_metadata": False,
        "safe_memory": True,
        "output_scale": 1,
        "preview_enabled": False,
        "neural_engine": False,
        "stages": [_fix(harness.noise)],
    }
    Server._run_job(harness.server, "job", job)
    with Image.open(output) as result:
        expected = np.asarray(result.convert("RGB"))
    region = {"x": 68, "y": 68, "width": 64, "height": 64}
    messages = harness.run([_fix(harness.noise)], region=region)
    patch = _png(_done(messages)[0])
    window = expected[68:132, 68:132].astype(np.int16)
    assert np.abs(patch.astype(np.int16) - window).max() <= 1
    # The padding is what makes it so: with none, the square's edge sees a border.
    bare = _png(_done(harness.run([_fix(harness.noise)], region=region, padding=0))[0])
    assert np.abs(bare.astype(np.int16) - window).max() > 1


def test_a_masked_step_is_mixed_in_by_its_mask_and_the_picture_goes_on(
    harness, tmp_path, monkeypatch
):
    monkeypatch.setenv("LOCALSR_DEV_STEPS", "1")
    width, height = SIZE
    # The photo's own mask: the step works on the right half only.
    mask = tmp_path / "mask.png"
    covered = np.zeros((height, width), dtype=np.uint8)
    covered[:, width // 2 :] = 255
    Image.fromarray(covered).save(mask)
    grain = {"kind": "grain", "step": "grain", "params": {"strength": 60}}
    plain = harness.run([_upscale(harness.up2), grain], output_scale=2)
    masked = harness.run([_upscale(harness.up2), {**grain, "mask_path": str(mask)}], output_scale=2)
    assert not [m for m in masked if m["data"].get("state") == "skipped"]
    assert len(_done(masked)) == 2
    before, after = _png(_done(masked)[0]), _png(_done(masked)[1])
    assert after.shape == before.shape == (384, 384, 3)
    # The region starts at x = 40 of the photo and shows 192 px: the mask's edge (x = 150) is
    # at column 220 of the picture. Left of it the grain left the picture alone, right of it
    # it is the grain's own picture.
    assert np.array_equal(after[:, :216], before[:, :216])
    unmasked = _png(_done(plain)[1])
    assert not np.array_equal(unmasked[:, 224:], before[:, 224:])
    assert np.abs(after.astype(np.int16)[:, 224:] - unmasked.astype(np.int16)[:, 224:]).max() <= 1


def _smooth(path: Path, speck: tuple[int, int] | None = None) -> tuple[str, np.ndarray]:
    """A smooth gradient the size of the harness picture, with a black 5 x 5 speck at (x, y)."""
    width, height = SIZE
    x = np.linspace(60, 180, width, dtype=np.float32)[None, :, None]
    y = np.linspace(0, 30, height, dtype=np.float32)[:, None, None]
    clean = np.broadcast_to(x + y + np.array([0, 8, 16]), (height, width, 3)).astype(np.uint8)
    marked = clean.copy()
    if speck:
        marked[speck[1] : speck[1] + 5, speck[0] : speck[0] + 5] = 0
    Image.fromarray(marked).save(path)
    return str(path), clean


def _paint(path: Path, x: int, y: int) -> str:
    """The host's mask: the photo's size, white over the 5 x 5 speck at (x, y) and a little more."""
    width, height = SIZE
    mask = np.zeros((height, width), dtype=np.uint8)
    mask[y - 2 : y + 7, x - 2 : x + 7] = 255
    Image.fromarray(mask).save(path)
    return str(path)


def _repair(mask: str) -> dict:
    return {"kind": "repair", "step": "repair", "mask_path": mask}


def test_repair_is_cut_to_the_region(harness, tmp_path):
    # The region is x 40-232, y 30-222; with its padding the crop is x 8-264, y 0-254.
    harness.image, clean = _smooth(tmp_path / "speck.png", (100, 100))
    messages = harness.run([_repair(_paint(tmp_path / "inside.png", 100, 100))])
    assert not [m for m in messages if m["data"].get("state") == "skipped"]
    patch = _png(_done(messages)[0]).astype(np.int16)
    region = clean[30:222, 40:232].astype(np.int16)
    # The speck sits at x 60-65, y 70-75 of the region; it is filled from the gradient around it.
    assert np.abs(patch[70:75, 60:65] - region[70:75, 60:65]).max() <= 4
    outside = np.ones(patch.shape[:2], dtype=bool)
    outside[68:77, 58:67] = False
    assert np.array_equal(patch[outside], region[outside])

    # Paint outside the padded crop leaves the picture as it was.
    harness.image, _clean = _smooth(tmp_path / "far.png", (285, 5))
    with Image.open(harness.image) as opened:
        source = np.asarray(opened.convert("RGB"))[30:222, 40:232]
    far = harness.run([_repair(_paint(tmp_path / "far-mask.png", 285, 5))])
    assert np.array_equal(_png(_done(far)[0]), source)


def _remove_stage(mask_path: str, method: str = "classic", **extra) -> dict:
    return {
        "kind": "remove",
        "step": "remove",
        "mask_path": mask_path,
        "params": {"remove_method": method},
        **extra,
    }


def _strip_mask(path: Path, width: int, height: int, boxes: list[tuple[int, int, int, int]]) -> str:
    mask = np.zeros((height, width), dtype=np.uint8)
    for x0, y0, x1, y1 in boxes:
        mask[y0:y1, x0:x1] = 255
    Image.fromarray(mask, mode="L").save(path)
    return str(path)


def test_remove_objects_equals_the_job_reports_progress_and_caches_per_object(harness, tmp_path):
    from localsr.worker.patch_preview import NO_PAINT_NOTE
    from localsr.worker.server import WorkerServer as Server

    width, height = 700, 320
    harness.image = _picture(tmp_path / "cable.png", (width, height), seed=11)
    # A long thin horizontal object (300 px wide, 6 px tall -> >1 classic window) plus a far spot.
    mask = _strip_mask(
        tmp_path / "remove-mask.png",
        width,
        height,
        [(40, 100, 340, 106), (620, 100, 636, 116)],
    )
    stage = _remove_stage(mask, "classic")
    output = tmp_path / "job.png"
    Server._run_job(
        harness.server,
        "remove-job",
        {
            "job_id": "remove-job",
            "image_path": harness.image,
            "model_path": "",
            "output_path": str(output),
            "scratch_directory": str(tmp_path / "scratch"),
            "output_format": "png",
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 256,
            "halo": 16,
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": True,
            "output_scale": 1,
            "preview_enabled": False,
            "neural_engine": False,
            "stages": [stage],
        },
    )
    with Image.open(output) as saved:
        expected = np.asarray(saved.convert("RGB")).astype(np.int16)

    region_a = {"x": 30, "y": 50, "width": 160, "height": 160}
    messages = harness.run([stage], region=region_a)
    assert _types(messages)[-1] == "patch_completed"
    running = [
        (m["data"]["done"], m["data"]["total"])
        for m in messages
        if m["type"] == "patch_stage" and m["data"]["state"] == "running"
    ]
    assert len(running) >= 3
    assert running[0] == (0, running[0][1]) and running[-1][0] == running[-1][1] > 1
    patch_a = _png(_done(messages)[0]).astype(np.int16)
    assert np.abs(patch_a - expected[50:210, 30:190]).max() <= 1

    # Moving the square inside the same filled object reuses its cached fill and runs 0 windows.
    region_b = {"x": 180, "y": 50, "width": 160, "height": 160}
    moved = harness.run([stage], region=region_b)
    assert [m["data"]["cached"] for m in _done(moved)] == [True]
    assert not [m for m in moved if m["type"] == "patch_stage" and m["data"]["state"] == "running"]
    patch_b = _png(_done(moved)[0]).astype(np.int16)
    assert np.abs(patch_b - expected[50:210, 180:340]).max() <= 1

    # A square with no paint returns the picture before it with the note.
    empty = harness.run([stage], region={"x": 400, "y": 50, "width": 120, "height": 120})
    done_empty = _done(empty)[0]["data"]
    assert done_empty["note"] == NO_PAINT_NOTE
    with Image.open(harness.image) as opened:
        orig = np.asarray(opened.convert("RGB"))[50:170, 400:520]
    assert np.array_equal(_png(_done(empty)[0]), orig)

    # New mask file invalidates the object cache.
    mask2 = _strip_mask(tmp_path / "remove-mask-2.png", width, height, [(40, 100, 340, 106)])
    again = harness.run([_remove_stage(mask2, "classic")], region=region_b)
    assert [m["data"]["cached"] for m in _done(again)] == [False]


def test_remove_objects_generative_skips_and_auto_matches_job(harness, tmp_path, monkeypatch):
    from localsr.core import remove_generative, repair
    from localsr.worker.patch_preview import GENERATIVE_NOTE

    harness.image, clean = _smooth(tmp_path / "object.png", (100, 100))
    with Image.open(harness.image) as opened:
        source = np.asarray(opened.convert("RGB"))[30:222, 40:232]
    mask = _paint(tmp_path / "remove-mask.png", 100, 100)
    messages = harness.run([_remove_stage(mask, "generative"), _repair(mask)])
    skipped = [m["data"] for m in messages if m["data"].get("state") == "skipped"]
    assert [entry["note"] for entry in skipped] == [GENERATIVE_NOTE]
    # Dust & scratches after it starts from the unchanged picture.
    repaired = _png(_done(messages)[-1])
    reference = clean[30:222, 40:232].astype(np.int16)
    assert np.abs(repaired[70:75, 60:65].astype(np.int16) - reference[70:75, 60:65]).max() <= 4
    outside = np.ones(repaired.shape[:2], dtype=bool)
    outside[68:77, 58:67] = False
    assert np.array_equal(repaired[outside], source[outside])

    # Auto with a thick object (>48 px) and an installed generative bundle also skips.
    thick = _strip_mask(tmp_path / "thick.png", SIZE[0], SIZE[1], [(60, 60, 140, 140)])
    monkeypatch.setattr(remove_generative, "working_side", lambda _id: 512)
    auto_gen = harness.run(
        [_remove_stage(thick, "auto", model_id="qwen_fill", model_path=str(tmp_path / "bundle"))]
    )
    assert [m["data"]["note"] for m in auto_gen if m["data"].get("state") == "skipped"] == [
        GENERATIVE_NOTE
    ]

    # Auto with MI-GAN runs GAN on the thick object and matches a constant GAN fill.
    def fake_gan(window: np.ndarray, hole: np.ndarray) -> np.ndarray:
        out = window.copy()
        out[hole] = (30, 200, 80)
        return out

    monkeypatch.setattr(repair, "stage_model", lambda _id, _path: lambda: fake_gan)
    gan_path = tmp_path / "migan.onnx"
    gan_path.write_bytes(b"fake")
    auto_gan = harness.run(
        [
            _remove_stage(
                thick, "auto", model_id=repair.INPAINT_MODEL.model_id, model_path=str(gan_path)
            )
        ]
    )
    assert not [m for m in auto_gan if m["data"].get("state") == "skipped"]
    patch = _png(_done(auto_gan)[0])
    # Painted hole inside region (x 60..140, y 60..140 -> region offset (20..100, 30..110)) changed.
    assert not np.array_equal(patch[35:105, 25:95], source[35:105, 25:95])


def test_remove_objects_stale_and_cancellation(harness, tmp_path, monkeypatch):
    from localsr.core import exemplar_fill

    mask = _strip_mask(tmp_path / "spot.png", SIZE[0], SIZE[1], [(80, 80, 120, 120)])
    stage = _remove_stage(mask, "classic")
    stale = harness.run([stage], may_run_remove=False)
    assert stale[-1]["type"] == "patch_completed" and stale[-1]["data"]["stale"] is True
    assert _done(stale) == []

    # Cancel inside classic_fill's patchmatch loop triggers PatchCancelled promptly.
    original_patchmatch = exemplar_fill._patchmatch

    def cancelling_patchmatch(*args, **kwargs):
        harness.server.cancel_event.set()
        return original_patchmatch(*args, **kwargs)

    monkeypatch.setattr(exemplar_fill, "_patchmatch", cancelling_patchmatch)
    cancelled = harness.run([stage])
    assert _types(cancelled)[-1] == "patch_cancelled"


def test_more_paint_runs_the_repair_and_the_steps_after_it_again(harness, tmp_path):
    harness.image, _clean = _smooth(tmp_path / "speck.png", (100, 100))
    first = _paint(tmp_path / "media-1.png", 100, 100)
    noise = _fix(harness.noise)
    assert [m["data"]["cached"] for m in _done(harness.run([_repair(first), noise]))] == [
        False,
        False,
    ]
    # The host names a new file for each saved paint: the repair and what follows run again.
    more = _paint(tmp_path / "media-2.png", 120, 100)
    again = harness.run([_repair(more), noise])
    assert [m["data"]["cached"] for m in _done(again)] == [False, False]
    # The same paint with another step after it keeps the repair from the cache.
    changed = harness.run([_repair(more), _fix(harness.jpeg, "jpeg")])
    assert [m["data"]["cached"] for m in _done(changed)] == [True, False]
    # The cut masks are not left in the work folder.
    assert not list((tmp_path / "work").glob("patch-mask-*"))


def test_an_invalid_request_fails_with_its_patch_id(harness):
    data = harness.data([_fix(harness.noise)])
    data["slot"] = "c"
    harness.sent.clear()
    harness.server._run_patch(data)
    [message] = [json.loads(m.to_json()) for m in harness.sent]
    assert message["type"] == "patch_failed"
    assert message["data"]["patch_id"] == "p1"
    assert "slot" in message["data"]["error_message"]


def test_a_region_larger_than_the_protocol_allows_is_refused(harness):
    messages = harness.run(
        [_fix(harness.noise)], region={"x": 0, "y": 0, "width": 4096, "height": 64}
    )
    assert messages[-1]["type"] == "patch_failed"
    assert "width" in messages[-1]["data"]["error_message"]


# Colour -------------------------------------------------------------------------------


def _ddcolor_checkpoint(path: Path) -> str:
    from test_ddcolor import _save_small_checkpoint

    return str(_save_small_checkpoint(path))


def _colour_fix(path: str) -> dict:
    return {
        "kind": "restore",
        "role": "fix",
        "fix": "colour",
        "model_id": "test-colour",
        "model_path": path,
    }


def test_colour_runs_the_model_once_for_two_regions_of_one_file(harness, monkeypatch):
    from localsr.image_models.ddcolor import engine as dd_engine

    runs: list[tuple[int, int]] = []
    original = dd_engine.predict_ab

    def counted(model, rgb_float, **kwargs):
        runs.append(rgb_float.shape[:2])
        return original(model, rgb_float, **kwargs)

    monkeypatch.setattr(dd_engine, "predict_ab", counted)
    harness.image = _picture(harness.tmp / "wide.png", (900, 300))
    colour = _colour_fix(_ddcolor_checkpoint(harness.tmp / "ddcolor.pth"))
    first = harness.run([colour], region={"x": 10, "y": 10, "width": 200, "height": 200})
    second = harness.run([colour], region={"x": 600, "y": 40, "width": 200, "height": 200})
    assert [m["data"]["cached"] for m in _done(second)] == [False]
    assert len(runs) == 1
    # The whole picture, reduced to 512 on its long side, not the crop.
    assert runs[0] == (171, 512)
    for messages in (first, second):
        assert _png(_done(messages)[0]).shape == (200, 200, 3)


def test_colour_guesses_from_the_whole_picture_not_the_crop(harness, monkeypatch):
    """Two crops of one picture are coloured by one set of planes: where they overlap they
    agree, which a model run on each crop would not give."""
    harness.image = _picture(harness.tmp / "wide.png", (400, 300))
    colour = _colour_fix(_ddcolor_checkpoint(harness.tmp / "ddcolor.pth"))
    left = _png(
        _done(harness.run([colour], region={"x": 0, "y": 50, "width": 200, "height": 100}))[0]
    )
    right = _png(
        _done(harness.run([colour], region={"x": 100, "y": 50, "width": 200, "height": 100}))[0]
    )
    assert np.abs(left[:, 100:].astype(np.int16) - right[:, :100].astype(np.int16)).max() <= 1


# The Colour model between photos ----------------------------------------------------


def _count_loads(harness, monkeypatch) -> list[str]:
    loaded: list[str] = []
    original = harness.adapter.load

    def counted(path, *args, **kwargs):
        loaded.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(harness.adapter, "load", counted)
    return loaded


def _three_photos(harness) -> list[str]:
    return [
        _picture(harness.tmp / f"photo-{seed}.png", (420, 300), seed=seed) for seed in (11, 12, 13)
    ]


def test_colour_stays_loaded_so_a_new_photo_does_not_load_the_model_again(harness, monkeypatch):
    from localsr.worker import patch_preview

    monkeypatch.setattr(patch_preview, "colour_may_stay_loaded", lambda _device: True)
    loaded = _count_loads(harness, monkeypatch)
    path = _ddcolor_checkpoint(harness.tmp / "ddcolor.pth")
    colour = _colour_fix(path)
    for photo in _three_photos(harness):
        messages = harness.run([colour], image_path=photo)
        assert _types(messages)[-1] == "patch_completed"
    assert loaded == [path]
    assert path in harness.engine._loaded_models


def test_colour_is_loaded_again_where_the_device_has_no_room_to_keep_it(harness, monkeypatch):
    from localsr.worker import patch_preview

    monkeypatch.setattr(patch_preview, "colour_may_stay_loaded", lambda _device: False)
    loaded = _count_loads(harness, monkeypatch)
    path = _ddcolor_checkpoint(harness.tmp / "ddcolor.pth")
    for photo in _three_photos(harness)[:2]:
        harness.run([_colour_fix(path)], image_path=photo)
    assert loaded == [path, path]
    assert harness.engine._loaded_models == {}


def test_switching_the_patch_off_releases_the_colour_model(harness, monkeypatch):
    from localsr.worker import patch_preview

    monkeypatch.setattr(patch_preview, "colour_may_stay_loaded", lambda _device: True)
    path = _ddcolor_checkpoint(harness.tmp / "ddcolor.pth")
    harness.run([_colour_fix(path)])
    assert path in harness.engine._loaded_models
    harness.server._release_patch_colour()
    assert harness.engine._loaded_models == {}
    assert harness.server.patch_cache.colour_model is None


def test_the_patch_release_message_reaches_the_release(harness, monkeypatch):
    released = threading.Event()
    server = WorkerServer(requests=_lines({"type": "patch_release", "data": {}}))
    monkeypatch.setattr(server, "_release_patch_colour", released.set)
    server.model_adapter = harness.adapter
    server.engine = harness.engine
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    runner.join(60)
    assert not runner.is_alive()
    assert released.is_set()


def test_a_release_without_a_colour_patch_does_not_build_the_engine():
    server = WorkerServer()
    server._release_patch_colour()
    assert server._engine is None


def test_a_patch_without_colour_keeps_the_model_and_a_job_or_idle_release_drops_it(
    harness, monkeypatch
):
    from localsr.worker import patch_preview

    monkeypatch.setattr(patch_preview, "colour_may_stay_loaded", lambda _device: True)
    path = _ddcolor_checkpoint(harness.tmp / "ddcolor.pth")
    harness.run([_colour_fix(path)])
    harness.run([_fix(harness.noise)])
    assert path in harness.engine._loaded_models
    # A job that does not use it makes room for its own models, as for any warm model.
    harness.engine.release_models_except({harness.up2})
    assert path not in harness.engine._loaded_models
    harness.run([_colour_fix(path)], image_path=_three_photos(harness)[0])
    assert path in harness.engine._loaded_models
    server = harness.server
    server._idle_since = 0.0
    server._release_when_idle(worker_server.IDLE_RELEASE_SECONDS + 1)
    assert harness.engine._loaded_models == {}


# Cancelling and scheduling ----------------------------------------------------------


def test_cancel_during_a_run_reports_cancelled_and_the_next_request_runs(harness, monkeypatch):
    original = harness.engine.process_image
    cancelled: list[bool] = []

    def cancelling(*args, **kwargs):
        if not cancelled:
            cancelled.append(True)
            harness.server._read_line(
                json.dumps({"type": "cancel_request", "data": {"job_id": "p1"}})
            )
        return original(*args, **kwargs)

    monkeypatch.setattr(harness.engine, "process_image", cancelling)
    messages = harness.run([_fix(harness.noise), _upscale(harness.up2)], output_scale=2)
    assert _types(messages)[-1] == "patch_cancelled"
    assert "patch_completed" not in _types(messages)
    assert harness.server.active_job_id is None
    assert not harness.server.cancel_event.is_set()
    again = harness.run([_fix(harness.noise)], patch_id="p2")
    assert _types(again)[-1] == "patch_completed"


def _lines(*requests: dict):
    return [json.dumps(request) + "\n" for request in requests]


def test_a_job_queued_behind_a_cancelled_patch_starts(harness, monkeypatch, tmp_path):
    job_done = threading.Event()
    messages: list = []

    def collect(message):
        messages.append(json.loads(message.to_json()))
        if message.to_json().startswith('{"type": "job_'):
            kind = json.loads(message.to_json())["type"]
            if kind in {"job_completed", "job_failed", "job_cancelled"}:
                job_done.set()

    monkeypatch.setattr(worker_server, "send_message", collect)
    patch = {
        "type": "patch_request",
        "data": harness.data([_fix(harness.noise), _upscale(harness.up2)], output_scale=2),
    }
    cancel = {"type": "cancel_request", "data": {"job_id": "p1"}}
    job = {
        "type": "job_request",
        "data": {
            "job_id": "job-after",
            "image_path": harness.image,
            "model_path": harness.up2,
            "output_path": str(tmp_path / "out.png"),
            "scratch_directory": str(tmp_path / "scratch"),
            "output_format": "png",
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 256,
            "halo": 8,
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": True,
            "output_scale": 2,
            "allow_unverified_checkpoint": True,
            "preview_enabled": False,
            "neural_engine": False,
        },
    }

    def requests():
        yield from _lines(patch, cancel, job)
        # End of input cancels whatever still runs, so it waits for the job.
        job_done.wait(120)

    server = WorkerServer(requests=requests())
    server.model_adapter = harness.adapter
    server.engine = harness.engine
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    runner.join(180)
    assert not runner.is_alive()
    kinds = [m["type"] for m in messages]
    assert "patch_cancelled" in kinds and "patch_completed" not in kinds
    assert kinds.index("patch_cancelled") < kinds.index("job_started")
    assert "job_completed" in kinds
    assert (tmp_path / "out.png").is_file()


def test_two_queued_patches_for_one_slot_run_only_the_second(harness):
    first = {"type": "patch_request", "data": harness.data([_fix(harness.noise)], patch_id="old")}
    second = {"type": "patch_request", "data": harness.data([_fix(harness.noise)], patch_id="new")}
    other = {
        "type": "patch_request",
        "data": harness.data([_fix(harness.noise)], patch_id="b", slot="b"),
    }
    for request in (first, other, second):
        harness.server._read_line(json.dumps(request))
    queued = []
    while not harness.server.message_queue.empty():
        queued.append(harness.server.message_queue.get_nowait()["data"]["patch_id"])
    assert queued == ["b", "new"]
    dropped = [json.loads(m.to_json()) for m in harness.sent]
    assert [(m["type"], m["data"]["patch_id"]) for m in dropped] == [("patch_cancelled", "old")]


# Video --------------------------------------------------------------------------------


def _clip(path: Path, frames: int = 3, size: tuple[int, int] = (420, 400)) -> str:
    import av

    width, height = size
    with av.open(str(path), mode="w", format="mp4") as container:
        stream = container.add_stream("libvpx-vp9", rate=12)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.options = {"lossless": "1", "lag-in-frames": "0"}
        for index in range(frames):
            rgb = np.empty((height, width, 3), dtype=np.uint8)
            rgb[:, :, 0] = 60 + index * 60
            rgb[:, :, 1] = np.linspace(40, 200, width, dtype=np.uint8)[None, :]
            rgb[:, :, 2] = 100
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = index
            frame.time_base = Fraction(1, 12)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return str(path)


def test_a_patch_on_a_video_cuts_its_first_frame(harness, monkeypatch):
    monkeypatch.setenv("LOCALSR_DEV_STEPS", "1")
    clip = _clip(harness.tmp / "clip.mp4")
    grain = {"kind": "grain", "step": "grain", "params": {"strength": 30, "seed": 7}}
    messages = harness.run(
        [grain],
        image_path=clip,
        frame_index=0,
        region={"x": 10, "y": 8, "width": 384, "height": 384},
    )
    assert _types(messages)[-1] == "patch_completed"
    picture = _png(_done(messages)[0])
    assert picture.shape == (384, 384, 3)
    from localsr.core.video_io import decode_timed_frames

    first = next(decode_timed_frames(clip, 0, 0, hdr_mode="tone_map"))
    from localsr.core.grain import add_grain

    # The region and its 32 px of padding cover the whole 420 x 400 frame.
    grained = add_grain(
        torch.from_numpy(np.ascontiguousarray(first.rgb.transpose(2, 0, 1))).float().div(255),
        strength=30,
        seed=7,
    )
    expected = grained.mul(255).round().byte().numpy().transpose(1, 2, 0)[8:392, 10:394]
    assert np.abs(picture.astype(np.int16) - expected.astype(np.int16)).max() <= 1
    # Frame 2 is a different red: the patch is the frame it was told, not the last one.
    assert abs(int(picture[..., 0].mean()) - 60) < 10


# ---------------------------------------------------------------- Low light


def _lowlight_stage(harness: Harness, strength: float = 0.5) -> dict:
    from test_lowlight import lowlight_stage, tiny_cidnet

    path = harness.tmp / "lowlight.safetensors"
    if not path.exists():
        tiny_cidnet(path)
    return lowlight_stage(str(path), strength)


@pytest.fixture
def reduced_analysis(monkeypatch):
    """The 300 x 260 photo is analysed reduced, as a camera photo is, so the square's pixels
    come from the whole photo's analysis and not from the crop."""
    from localsr.core import lowlight

    monkeypatch.setattr(lowlight, "analysis_pixels", lambda _device, _safe: 128 * 111)


def _lowlight_job(harness: Harness, stage: dict, output: Path) -> np.ndarray:
    """The photo saved by a job of ``stage`` alone, at its own size."""
    harness.server._run_job(
        "lowlight-job",
        {
            "job_id": "lowlight-job",
            "image_path": harness.image,
            "model_path": "",
            "output_path": str(output),
            "scratch_directory": str(harness.tmp / "scratch"),
            "output_format": "png",
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 256,
            "halo": 16,
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": True,
            "output_scale": 1,
            "preview_enabled": False,
            "neural_engine": False,
            "stages": [stage],
        },
    )
    with Image.open(output) as saved:
        return np.asarray(saved.convert("RGB")).astype(np.int16)


@pytest.mark.parametrize("strength", [0.5, 1.0])
def test_the_lowlight_square_equals_the_job(harness, reduced_analysis, strength):
    stage = _lowlight_stage(harness, strength)
    job = _lowlight_job(harness, stage, harness.tmp / f"lowlight-{strength}.png")
    messages = harness.run([stage])
    assert _types(messages)[-1] == "patch_completed"
    square = _png(_done(messages)[0]).astype(np.int16)
    region = job[30 : 30 + 192, 40 : 40 + 192]
    assert square.shape == region.shape
    assert np.abs(square - region).max() <= 2
    with Image.open(harness.image) as opened:
        source = np.asarray(opened.convert("RGB")).astype(np.int16)[30:222, 40:232]
    assert np.abs(square - source).mean() > 1


def test_a_new_lowlight_strength_runs_no_model(harness, reduced_analysis):
    first = harness.run([_lowlight_stage(harness, 0.5)])
    assert harness.loads == 1
    assert [m["data"]["cached"] for m in _done(first)] == [False]
    second = harness.run([_lowlight_stage(harness, 0.8)])
    assert harness.loads == 1
    assert [m["data"]["cached"] for m in _done(second)] == [True]
    assert np.abs(_png(_done(second)[0]).astype(np.int16) - _png(_done(first)[0])).max() > 0
    # The whole result needs no gain map, and back at 50 % the first picture returns.
    harness.run([_lowlight_stage(harness, 1.0)])
    again = harness.run([_lowlight_stage(harness, 0.5)])
    assert harness.loads == 1
    np.testing.assert_array_equal(_png(_done(again)[0]), _png(_done(first)[0]))


def test_moving_the_square_keeps_the_analysis(harness, reduced_analysis):
    harness.run([_lowlight_stage(harness)])
    moved = harness.run(
        [_lowlight_stage(harness)], region={"x": 100, "y": 60, "width": 128, "height": 128}
    )
    assert harness.loads == 1
    assert [m["data"]["cached"] for m in _done(moved)] == [True]
    assert _png(_done(moved)[0]).shape == (128, 128, 3)


def _seen_by_the_model(monkeypatch, limit: int = 0) -> list[tuple[int, ...]]:
    """The input sizes HVI-CIDNet is given, in the job and in the patch; with a ``limit``, an
    input of more pixels runs out of graphics memory."""
    from localsr.worker import image_job

    seen: list[tuple[int, ...]] = []
    real = image_job.lowlight_network

    class Watched(torch.nn.Module):
        def __init__(self, network):
            super().__init__()
            self.network = network

        def forward(self, x):
            seen.append(tuple(x.shape[-2:]))
            if limit and x.shape[-2] * x.shape[-1] > limit:
                raise RuntimeError("MPS backend out of memory (MPS allocated: 7.01 GiB)")
            return self.network(x)

    monkeypatch.setattr(image_job, "lowlight_network", lambda model: Watched(real(model)))
    return seen


def test_a_square_photo_is_analysed_at_the_jobs_pixel_count_in_the_patch(harness, monkeypatch):
    from localsr.core import lowlight

    monkeypatch.setattr(lowlight, "analysis_budget", lambda _device, _safe: 8 * 10**9)
    seen = _seen_by_the_model(monkeypatch)
    harness.image = _picture(harness.tmp / "square.png", (2400, 2400))
    stage = _lowlight_stage(harness, 1.0)
    job = _lowlight_job(harness, stage, harness.tmp / "square-job.png")
    messages = harness.run([stage], region={"x": 1000, "y": 900, "width": 256, "height": 256})
    # 1386 x 1386 (1.92 MP, as 1600 x 1200), padded to a multiple of 8, in both.
    assert seen == [(1392, 1392), (1392, 1392)]
    square = _png(_done(messages)[0]).astype(np.int16)
    assert np.abs(square - job[900:1156, 1000:1256]).max() <= 2


def test_out_of_memory_in_the_patch_falls_back_as_the_job_does(harness, monkeypatch):
    from localsr.core import lowlight

    # The 300 x 260 photo stands in for a camera photo: 161 x 139 is the full analysis, 102 x 88
    # the lighter one, and the device has room for the lighter one only.
    monkeypatch.setattr(lowlight, "ANALYSIS_PIXELS", 160 * 140, raising=False)
    monkeypatch.setattr(lowlight, "SMALL_ANALYSIS_PIXELS", 100 * 90, raising=False)
    monkeypatch.setattr(lowlight, "analysis_budget", lambda _device, _safe: 8 * 10**9)
    seen = _seen_by_the_model(monkeypatch, limit=120 * 100)
    stage = _lowlight_stage(harness, 0.5)
    job = _lowlight_job(harness, stage, harness.tmp / "tight-job.png")
    messages = harness.run([stage])
    assert _types(messages)[-1] == "patch_completed"
    assert seen == [(144, 168), (88, 104), (144, 168), (88, 104)]
    square = _png(_done(messages)[0]).astype(np.int16)
    assert np.abs(square - job[30:222, 40:232]).max() <= 2
    # Kept under the size it was made at, and found there: a new strength runs no model.
    assert [key[-1] for key in harness.server.patch_cache.lowlight] == [100 * 90]
    again = harness.run([_lowlight_stage(harness, 0.8)])
    assert [m["data"]["cached"] for m in _done(again)] == [True]
    # One load for the job, one for the first patch.
    assert harness.loads == 2 and len(seen) == 4


def test_a_stop_while_the_gain_map_is_fitted_keeps_the_analysis(
    harness, reduced_analysis, monkeypatch
):
    from localsr.core import lowlight

    real = lowlight.with_gain

    def stopped(*_args, **_kwargs):
        raise InterruptedError("Cancelled between preview steps.")

    # 50 % needs the gain map, fitted after the model ran.
    monkeypatch.setattr(lowlight, "with_gain", stopped)
    assert _types(harness.run([_lowlight_stage(harness, 0.5)]))[-1] == "patch_cancelled"
    monkeypatch.setattr(lowlight, "with_gain", real)
    again = harness.run([_lowlight_stage(harness, 0.5)])
    assert harness.loads == 1
    assert [m["data"]["cached"] for m in _done(again)] == [True]


def test_a_job_and_the_idle_release_drop_the_lowlight_analyses(
    harness, reduced_analysis, monkeypatch, tmp_path
):
    kept_at_start: list[int] = []
    job_done = threading.Event()

    def collect(message):
        harness.sent.append(message)
        if json.loads(message.to_json())["type"] in {"job_completed", "job_failed"}:
            job_done.set()

    monkeypatch.setattr(worker_server, "send_message", collect)
    patch = {"type": "patch_request", "data": harness.data([_lowlight_stage(harness)])}
    job = {
        "type": "job_request",
        "data": {
            "job_id": "job-after",
            "image_path": harness.image,
            "model_path": harness.up2,
            "output_path": str(tmp_path / "out.png"),
            "scratch_directory": str(tmp_path / "scratch"),
            "output_format": "png",
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 256,
            "halo": 8,
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": True,
            "output_scale": 2,
            "allow_unverified_checkpoint": True,
            "preview_enabled": False,
            "neural_engine": False,
        },
    }

    def requests():
        yield from _lines(patch, job)
        # End of input cancels whatever still runs, so it waits for the job.
        job_done.wait(120)

    server = WorkerServer(requests=requests())
    server.model_adapter = harness.adapter
    server.engine = harness.engine
    real_job = server._run_image_job

    def run_image_job(data, *args, **kwargs):
        kept_at_start.append(len(server.patch_cache.lowlight))
        return real_job(data, *args, **kwargs)

    monkeypatch.setattr(server, "_run_image_job", run_image_job)
    runner = threading.Thread(target=server.run, name="localsr-test-worker")
    runner.start()
    runner.join(120)
    assert not runner.is_alive()
    kinds = _types([json.loads(m.to_json()) for m in harness.sent])
    assert "patch_completed" in kinds and "job_completed" in kinds
    assert kept_at_start == [0]

    # The engine's idle release lets them go too.
    harness.run([_lowlight_stage(harness)])
    assert len(harness.server.patch_cache.lowlight) == 1
    harness.server._idle_since = 0.0
    harness.server._release_when_idle(worker_server.IDLE_RELEASE_SECONDS + 1)
    assert len(harness.server.patch_cache.lowlight) == 0


def test_switching_the_patch_off_drops_the_lowlight_analyses(harness, reduced_analysis):
    harness.run([_lowlight_stage(harness)])
    assert len(harness.server.patch_cache.lowlight) == 1
    # The model's memory went back after the analysis; only the analysis is kept.
    assert harness.engine.active_model is None
    harness.server._release_patch_colour()
    assert len(harness.server.patch_cache.lowlight) == 0


# ---------------------------------------------------------------- Reflections


def _glass(harness: Harness) -> None:
    """A 1500 x 900 photo with structure everywhere: two tiles of 900 px overlap at 600-900."""
    rng = np.random.default_rng(7)
    pixels = rng.integers(0, 256, (900, 1500, 3), dtype=np.uint8)
    harness.image = str(harness.tmp / "glass.png")
    Image.fromarray(pixels).save(harness.image)


def _dereflect_job(harness: Harness, output: Path) -> np.ndarray:
    harness.server._run_job(
        "glass-job",
        {
            "job_id": "glass-job",
            "image_path": harness.image,
            "model_path": "",
            "output_path": str(output),
            "scratch_directory": str(harness.tmp / "scratch"),
            "output_format": "png",
            "device": "mps",
            "precision": "fp32",
            "tile_size": 256,
            "halo": 16,
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": True,
            "output_scale": 1,
            "preview_enabled": False,
            "neural_engine": False,
            "stages": [_dereflect_stage(harness)],
        },
    )
    with Image.open(output) as saved:
        return np.asarray(saved.convert("RGB")).astype(np.int16)


def _dereflect_stage(harness: Harness) -> dict:
    return {
        "kind": "dereflect",
        "step": "dereflect",
        "model_id": "windowseat_q2",
        "model_path": str(harness.tmp / "windowseat-reflection"),
    }


@pytest.fixture
def glass(monkeypatch, harness):
    """The fake runtime of test_dereflect, which darkens the bright half of every pixel value."""
    from test_dereflect import _Tiles, install_stub_runtime

    install_stub_runtime(monkeypatch, harness.tmp)

    from localsr.core import image_edit

    tiles = _Tiles(lambda tile: np.where(tile > 128, tile - 40, tile).astype(np.uint8))
    monkeypatch.setattr(image_edit.subprocess, "Popen", tiles)
    _glass(harness)
    (harness.tmp / "scratch").mkdir(exist_ok=True)
    return tiles


@pytest.mark.parametrize("x", [40, 640])
def test_the_dereflect_square_equals_the_job(harness, glass, x):
    """Also on the overlap of two tiles, where the square needs both."""
    job = _dereflect_job(harness, harness.tmp / f"glass-{x}.png")
    started = len(glass.commands)
    messages = harness.run(
        [_dereflect_stage(harness)],
        device="mps",
        region={"x": x, "y": 300, "width": 192, "height": 192},
    )
    assert _types(messages)[-1] == "patch_completed"
    square = _png(_done(messages)[0]).astype(np.int16)
    assert square.shape == (192, 192, 3)
    assert np.abs(square - job[300:492, x : x + 192]).max() <= 2
    # The square's padded box touches one tile at x=40 and both at x=640.
    assert len(glass.commands) - started == (1 if x == 40 else 2)


def test_moving_the_square_inside_a_tile_runs_nothing(harness, glass):
    stage = _dereflect_stage(harness)
    first = harness.run(
        [stage], device="mps", region={"x": 40, "y": 30, "width": 192, "height": 192}
    )
    assert [m["data"]["cached"] for m in _done(first)] == [False]
    assert len(glass.commands) == 1
    moved = harness.run(
        [stage], device="mps", region={"x": 300, "y": 400, "width": 192, "height": 192}
    )
    assert [m["data"]["cached"] for m in _done(moved)] == [True]
    assert len(glass.commands) == 1
    # Onto the overlap: only the second tile runs.
    harness.run([stage], device="mps", region={"x": 640, "y": 400, "width": 192, "height": 192})
    assert len(glass.commands) == 2
    # A job lets go of the kept tiles: a new square in the first tile runs it again.
    harness.server._release_lowlight_analyses()
    harness.run([stage], device="mps", region={"x": 200, "y": 200, "width": 192, "height": 192})
    assert len(glass.commands) == 3


def test_a_request_that_may_not_run_tiles_is_answered_stale_after_the_idle_release(harness, glass):
    """The idle release drops Reflections' tiles without a message, so the host can believe a
    square sits inside held tiles and ask for it under Automatic. Running WindowSeat then took
    minutes without the click the design requires: the engine answers stale instead."""
    stage = _dereflect_stage(harness)
    square = {"x": 40, "y": 30, "width": 192, "height": 192}
    first = harness.run([stage], device="mps", region=square)
    assert [m["data"]["cached"] for m in _done(first)] == [False]
    assert len(glass.commands) == 1
    # Held tile, tiles not allowed: nothing runs, nothing is stale.
    held = harness.run([stage], device="mps", region=square, may_run_tiles=False)
    assert _types(held)[-1] == "patch_completed" and not held[-1]["data"]["stale"]
    assert len(glass.commands) == 1
    # The engine's idle release.
    harness.server._idle_since = 0.0
    harness.server._release_when_idle(worker_server.IDLE_RELEASE_SECONDS + 1)
    # The square moved inside the tile the host believes held (the picture of the first square
    # is cached as a whole, so the same square would be answered from it).
    moved = {"x": 300, "y": 400, "width": 192, "height": 192}
    stale = harness.run([stage], device="mps", region=moved, may_run_tiles=False)
    assert _types(stale)[-1] == "patch_completed" and stale[-1]["data"]["stale"] is True
    assert _done(stale) == [] and len(glass.commands) == 1  # no tile ran
    # Allowed (Update preview, or the Always setting): it runs, and is not stale.
    allowed = harness.run([stage], device="mps", region=moved, may_run_tiles=True)
    assert _types(allowed)[-1] == "patch_completed" and not allowed[-1]["data"]["stale"]
    assert len(_done(allowed)) == 1 and len(glass.commands) == 2
    # A request without the field (an older host) keeps running them.
    harness.server._release_lowlight_analyses()
    other = {"x": 200, "y": 200, "width": 192, "height": 192}
    assert len(_done(harness.run([stage], device="mps", region=other))) == 1
    assert len(glass.commands) == 3


def _models_on_cpu(monkeypatch, harness) -> None:
    """The square takes a Mac's Reflections path, but LocalSR's own models run on the CPU, so
    the test needs no Apple GPU (CI's macOS runners have none that PyTorch can use)."""
    counted = harness.engine.load_model

    def on_cpu(model_path, device_str, *args, **kwargs):
        return counted(model_path, "cpu", *args, **kwargs)

    monkeypatch.setattr(harness.engine, "load_model", on_cpu)


def test_stale_ends_the_run_after_the_steps_that_do_not_need_tiles(monkeypatch, harness, glass):
    """A step before Reflections is answered; the run stops at Reflections."""
    _models_on_cpu(monkeypatch, harness)
    stages = [_fix(harness.noise), _dereflect_stage(harness)]
    messages = harness.run(
        stages,
        device="mps",
        may_run_tiles=False,
        region={"x": 40, "y": 30, "width": 192, "height": 192},
    )
    assert [m["data"]["stage_index"] for m in _done(messages)] == [0]
    assert messages[-1]["type"] == "patch_completed" and messages[-1]["data"]["stale"] is True
    assert len(glass.commands) == 0


def test_the_dereflect_square_runs_the_runtime_with_no_engine_model_loaded(
    monkeypatch, harness, glass
):
    """As in a job (_run_dereflect_stage): the runtime gets the memory, so the upscaler the last
    square kept loaded and the Colour model the patches keep are let go first; the admission
    counts them as other apps' memory otherwise. The upscaler loads again after the tiles."""
    from localsr.core import dereflect

    seen: list[tuple[list[str], str | None]] = []
    original = dereflect.run_tiles

    def recording(*args, **kwargs):
        seen.append((list(harness.engine._loaded_models), harness.server.patch_cache.colour_model))
        return original(*args, **kwargs)

    monkeypatch.setattr(dereflect, "run_tiles", recording)
    _models_on_cpu(monkeypatch, harness)
    stages = [_dereflect_stage(harness), _upscale(harness.up2)]
    first = harness.run(
        stages, device="mps", output_scale=2, region={"x": 40, "y": 30, "width": 192, "height": 192}
    )
    assert _types(first)[-1] == "patch_completed"
    assert harness.up2 in harness.engine._loaded_models
    harness.server.patch_cache.colour_model = harness.jpeg
    loads = harness.loads
    # Onto the second tile: Reflections runs again, then the upscaler.
    moved = harness.run(
        stages,
        device="mps",
        output_scale=2,
        region={"x": 1100, "y": 500, "width": 192, "height": 192},
    )
    assert _types(moved)[-1] == "patch_completed"
    assert seen[-1] == ([], None)
    assert harness.loads > loads
    assert harness.up2 in harness.engine._loaded_models


# ------------------------------------------------------------ Dehalo and Natural sharpen


def _edgy_picture(path: Path, size: tuple[int, int] = (200, 200)) -> str:
    """Rectangles and a disc with soft, over-sharpened edges and a little sensor noise."""
    import cv2

    width, height = size
    rng = np.random.default_rng(9)
    image = np.full((height, width, 3), 0.45, np.float32)
    image[:, : width // 3] = (0.15, 0.2, 0.3)
    image[20 : height // 2, 30 : width // 2] = (0.85, 0.8, 0.7)
    image[height // 2 + 10 : height - 20, width // 2 :] = (0.1, 0.1, 0.12)
    cv2.circle(image, (int(width * 0.7), int(height * 0.3)), 30, (0.9, 0.35, 0.3), -1)
    soft = cv2.GaussianBlur(image, (0, 0), 1.3)
    sharpened = np.clip(soft + 1.4 * (soft - cv2.GaussianBlur(soft, (0, 0), 2.0)), 0, 1)
    noisy = sharpened + rng.normal(0, 0.006, sharpened.shape)
    Image.fromarray(np.rint(np.clip(noisy, 0, 1) * 255).astype(np.uint8)).save(path)
    return str(path)


def _sharpening(step: str, strength: float | None = None) -> dict:
    """The stage as the window sends it: no `strength` at the whole effect."""
    stage: dict = {"kind": step, "step": step}
    if strength is not None:
        stage["params"] = {"strength": strength}
    return stage


@pytest.mark.parametrize("step", ["dehalo", "sharpen"])
def test_a_sharpening_square_equals_the_job_and_a_new_strength_runs_nothing(harness, step):
    harness.image = _edgy_picture(harness.tmp / "edgy.png")
    output = harness.tmp / "job.png"
    harness.server._run_job(
        "job",
        {
            "job_id": "job",
            "image_path": harness.image,
            "model_path": "",
            "output_path": str(output),
            "scratch_directory": str(harness.tmp / "scratch"),
            "output_format": "png",
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 256,
            "halo": 16,
            "jpeg_quality": 95,
            "preserve_metadata": False,
            "safe_memory": True,
            "output_scale": 1,
            "preview_enabled": False,
            "neural_engine": False,
            "stages": [_sharpening(step, 1)],
        },
    )
    with Image.open(output) as result:
        expected = np.asarray(result.convert("RGB")).astype(np.int16)
    with Image.open(harness.image) as source:
        original = np.asarray(source.convert("RGB")).astype(np.int16)
    assert np.abs(expected - original).max() > 4  # the step did something to this picture
    region = {"x": 68, "y": 68, "width": 64, "height": 64}
    full = harness.run([_sharpening(step, 1)], region=region)
    patch = _png(_done(full)[0])
    np.testing.assert_array_equal(patch, expected[68:132, 68:132])
    loads = harness.loads
    light = harness.run([_sharpening(step, 0.4)], region=region)
    assert harness.loads == loads == 0
    assert [m["data"]["cached"] for m in _done(light)] == [True]
    mixed = _png(_done(light)[0]).astype(np.float32)
    start = original[68:132, 68:132].astype(np.float32)
    assert np.abs(mixed - (start + 0.4 * (patch.astype(np.float32) - start))).max() <= 1.0


@pytest.mark.parametrize("first,second", [(1, 0.5), (0.5, 1)])
def test_sharpen_explicit_full_reuses_effect(harness, first, second):
    harness.image = _edgy_picture(harness.tmp / "edge-cache.png")
    harness.run([_sharpening("sharpen", first)])
    result = harness.run([_sharpening("sharpen", second)])
    assert _done(result)[0]["data"]["cached"] is True


@pytest.mark.parametrize("case", ["radius", "noise", "depth"])
def test_sharpen_patch_uses_the_jobs_full_picture_and_depth(harness, case):
    import cv2
    from test_grain_step import _job

    width, height = (7000, 96) if case == "radius" else (512, 512)
    x = np.arange(width)
    stripes = 0.5 + 0.15 * np.sin(x * (2 * np.pi / 12))
    plane = np.broadcast_to(stripes, (height, width)).copy()
    x0, y0 = (100, 16) if case == "radius" else (200, 200)
    region = {"x": x0, "y": y0, "width": 64, "height": 64}
    if case == "noise":
        checker = (np.indices((128, 128)).sum(axis=0) % 2) * 2 - 1
        plane[y0 - 32 : y0 + 96, x0 - 32 : x0 + 96] += 0.06 * checker
    depth = 16 if case == "depth" else 8
    maximum = (1 << depth) - 1
    dtype = np.uint16 if depth == 16 else np.uint8
    pixels = np.rint(np.repeat(plane[..., None], 3, axis=2) * maximum).astype(dtype)
    source = harness.tmp / "input.png"
    assert cv2.imwrite(str(source), pixels)
    harness.image = str(source)
    stages = [_sharpening("sharpen", 1)]
    data = _job(harness.tmp, "sharpened", stages, output_scale=1)
    data["output_bit_depth"] = depth
    harness.server._run_job("sharpened", data)
    result = cv2.imread(data["output_path"], cv2.IMREAD_UNCHANGED)
    expected = np.rint(result[y0 : y0 + 64, x0 : x0 + 64].astype(np.float32) * (255 / maximum))
    messages = harness.run(
        stages, region=region, **({"output_bit_depth": 16} if depth == 16 else {})
    )
    patch = _png(_done(messages)[0])
    np.testing.assert_array_equal(patch, expected)


def test_cold_zero_sharpen_preview_does_not_run_the_filter(harness, monkeypatch):
    from localsr.worker import image_job

    def unexpected(*args, **kwargs):
        pytest.fail("Zero strength should skip the filter")

    monkeypatch.setattr(image_job, "run_sharpening_step", unexpected)
    region = {"x": 40, "y": 30, "width": 64, "height": 64}
    result = harness.run([_sharpening("sharpen", 0)], region=region)
    with Image.open(harness.image) as source:
        np.testing.assert_array_equal(_png(_done(result)[0]), np.asarray(source)[30:94, 40:104])


def test_sharpen_noise_is_cached_from_the_full_prefix(harness, monkeypatch):
    from localsr.core.luma_ops import hwc_to_chw
    from localsr.core.sharpen_steps import run_on_tensor
    from localsr.worker import patch_preview

    harness.image = _edgy_picture(harness.tmp / "prefix.png")
    with Image.open(harness.image) as image:
        full = hwc_to_chw(np.asarray(image).astype(np.float32) / 255)
    expected = run_on_tensor("dehalo", full)
    measured = []
    photo_noise = patch_preview.photo_noise

    def observed(tensor, *args):
        measured.append(tensor)
        np.testing.assert_array_equal(tensor, expected)
        return photo_noise(tensor, *args)

    monkeypatch.setattr(patch_preview, "photo_noise", observed)
    stages = [_sharpening("dehalo", 1), _sharpening("sharpen", 1)]
    for x in (48, 60):
        region = {"x": x, "y": 60, "width": 64, "height": 64}
        assert len(_done(harness.run(stages, region=region))) == 2
    assert len(measured) == 1


# --- the decoded photo, kept for the next square of the same file ---


@pytest.fixture
def decodes(monkeypatch):
    """The paths the patch decoded a photo for."""
    from localsr.worker import patch_preview

    calls: list[str] = []
    original = patch_preview.load_source

    def counted(path, *args, **kwargs):
        calls.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(patch_preview, "load_source", counted)
    return calls


def _source_runner(bit_depth: int = 8):
    from localsr.worker import patch_preview

    runner = object.__new__(patch_preview.PatchRunner)
    runner.cache = patch_preview.PatchCache()
    runner.cancel_event = threading.Event()
    runner.bit_depth = bit_depth
    runner.source = None
    return runner


def _loaded(runner, path: Path):
    """What the next patch of this file starts from."""
    runner.source = None
    return runner._load(str(path), -1)


def test_a_moved_square_of_the_same_photo_decodes_it_once_and_cuts_the_same_pixels(
    harness, decodes
):
    first = harness.run([_fix(harness.noise)], region={"x": 40, "y": 30, "width": 64, "height": 64})
    moved = {"x": 120, "y": 90, "width": 96, "height": 80}
    second = harness.run([_fix(harness.noise)], region=moved)
    assert len(decodes) == 1
    harness.server.patch_cache.clear()
    fresh = harness.run([_fix(harness.noise)], region=moved)
    assert len(decodes) == 2
    assert _types(first)[-1] == _types(second)[-1] == "patch_completed"
    assert np.array_equal(_png(_done(second)[0]), _png(_done(fresh)[0]))


def test_the_kept_photo_gives_the_decoders_tensor_and_crop_exactly(tmp_path):
    from localsr.worker.patch_preview import _to_uint8

    # Every value of every channel, in a picture that is not square.
    values = np.arange(256, dtype=np.uint8)
    pixels = np.stack(
        [
            np.tile(values, (3, 1)),
            np.tile(values[::-1], (3, 1)),
            np.tile(np.roll(values, 7), (3, 1)),
        ],
        axis=2,
    )
    path = tmp_path / "ramp.png"
    Image.fromarray(pixels).save(path)
    runner = _source_runner()
    decoded = _loaded(runner, path)
    expected = decoded.tensor.clone()
    expected_crop = _to_uint8(decoded.tensor[:, 1:3, 10:200])
    kept = _loaded(runner, path)
    assert kept is not decoded and kept._tensor is None
    assert (kept.width, kept.height) == (256, 3)
    assert np.array_equal(kept.crop_uint8(10, 1, 200, 3), expected_crop)
    assert kept.tensor.dtype == expected.dtype and kept.tensor.shape == expected.shape
    assert torch.equal(kept.tensor, expected)


def test_the_kept_photo_keeps_its_transparency_and_profile(tmp_path):
    path = tmp_path / "alpha.png"
    rgba = np.zeros((20, 30, 4), dtype=np.uint8)
    rgba[..., :3] = 90
    rgba[5:15, 5:25, 3] = 255
    Image.fromarray(rgba).save(path)
    runner = _source_runner()
    decoded = _loaded(runner, path)
    kept = _loaded(runner, path)
    assert decoded.alpha is not None and kept.alpha is not None
    assert np.array_equal(np.asarray(kept.alpha), np.asarray(decoded.alpha))
    assert kept.profile == decoded.profile


def test_a_photo_rewritten_in_place_is_decoded_again_even_with_its_old_times(tmp_path, decodes):
    import os

    path = tmp_path / "photo.bmp"
    Image.fromarray(np.full((10, 12, 3), 20, dtype=np.uint8)).save(path)
    before = os.stat(path)
    runner = _source_runner()
    first = _loaded(runner, path).tensor.clone()
    assert len(decodes) == 1
    # Uncompressed BMP keeps the exact byte size across platforms; restore mtime to isolate
    # content/ctime invalidation from size and mtime changes.
    Image.fromarray(np.full((10, 12, 3), 200, dtype=np.uint8)).save(path)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert os.stat(path).st_size == before.st_size
    changed = _loaded(runner, path).tensor
    assert len(decodes) == 2
    assert not torch.equal(changed, first)
    assert float(changed[0, 0, 0]) == pytest.approx(200 / 255)


def test_a_photo_rewritten_in_place_with_identical_stat_is_decoded_again(
    tmp_path, decodes, monkeypatch
):
    import os

    # Simulate Windows NTFS where st_ctime_ns is birthtime and does not change on in-place write.
    real_stat = os.stat
    frozen: dict[str, os.stat_result] = {}

    def ntfs_stat(target, *args, **kwargs):
        if not isinstance(target, int):
            key = os.fspath(target)
            if key in frozen:
                return frozen[key]
        return real_stat(target, *args, **kwargs)

    monkeypatch.setattr(os, "stat", ntfs_stat)

    # Small file (<= 12 KiB) and larger file (> 12 KiB) where only the middle pixels change.
    small = tmp_path / "small.bmp"
    Image.fromarray(np.full((10, 12, 3), 20, dtype=np.uint8)).save(small)
    small_before = real_stat(small)
    runner = _source_runner()
    first_small = _loaded(runner, small).tensor.clone()
    Image.fromarray(np.full((10, 12, 3), 200, dtype=np.uint8)).save(small)
    os.utime(small, ns=(small_before.st_atime_ns, small_before.st_mtime_ns))
    assert real_stat(small).st_size == small_before.st_size
    frozen[str(small)] = small_before
    changed_small = _loaded(runner, small).tensor
    assert len(decodes) == 2
    assert not torch.equal(changed_small, first_small)
    assert float(changed_small[0, 0, 0]) == pytest.approx(200 / 255)

    large = tmp_path / "large.bmp"
    pixels = np.full((80, 80, 3), 30, dtype=np.uint8)
    Image.fromarray(pixels).save(large)
    large_before = real_stat(large)
    assert large_before.st_size > 12 * 1024
    first_large = _loaded(runner, large).tensor.clone()
    pixels[38:42, :, :] = 210
    Image.fromarray(pixels).save(large)
    os.utime(large, ns=(large_before.st_atime_ns, large_before.st_mtime_ns))
    assert real_stat(large).st_size == large_before.st_size
    frozen[str(large)] = large_before
    changed_large = _loaded(runner, large).tensor
    assert len(decodes) == 4
    assert not torch.equal(changed_large, first_large)
    assert float(changed_large[0, 40, 0]) == pytest.approx(210 / 255)


def test_a_photo_replaced_by_another_file_of_the_same_size_is_decoded_again(tmp_path, decodes):
    import os

    path = tmp_path / "photo.bmp"
    Image.fromarray(np.full((10, 12, 3), 20, dtype=np.uint8)).save(path)
    before = os.stat(path)
    runner = _source_runner()
    first = _loaded(runner, path).tensor.clone()
    other = tmp_path / "other.bmp"
    Image.fromarray(np.full((10, 12, 3), 200, dtype=np.uint8)).save(other)
    os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert os.stat(other).st_size == before.st_size
    os.replace(other, path)
    changed = _loaded(runner, path).tensor
    assert len(decodes) == 2
    assert not torch.equal(changed, first)


def test_another_photo_or_bit_depth_or_frame_does_not_reuse_the_kept_pixels(tmp_path, decodes):
    one, two = tmp_path / "one.png", tmp_path / "two.png"
    Image.fromarray(np.full((10, 12, 3), 20, dtype=np.uint8)).save(one)
    Image.fromarray(np.full((10, 12, 3), 90, dtype=np.uint8)).save(two)
    runner = _source_runner()
    _loaded(runner, one)
    _loaded(runner, one)
    assert len(decodes) == 1
    other = _loaded(runner, two)
    assert len(decodes) == 2 and float(other.tensor[0, 0, 0]) == pytest.approx(90 / 255)
    _loaded(runner, one)
    assert len(decodes) == 3
    runner.bit_depth = 16
    _loaded(runner, one)
    assert len(decodes) == 4
    runner.source = None
    runner._load(str(one), 3)
    assert len(decodes) == 5


def test_a_sixteen_bit_photo_is_not_kept(tmp_path, decodes):
    path = tmp_path / "deep.png"
    Image.fromarray(np.full((8, 8), 40000, dtype=np.uint16)).save(path)
    runner = _source_runner(bit_depth=16)
    _loaded(runner, path)
    _loaded(runner, path)
    assert len(decodes) == 2
    assert runner.cache.source is None


def test_a_photo_above_the_budget_is_decoded_every_time(tmp_path, decodes, monkeypatch):
    from localsr.worker import patch_preview

    path = tmp_path / "photo.png"
    Image.fromarray(np.full((10, 12, 3), 20, dtype=np.uint8)).save(path)
    monkeypatch.setattr(patch_preview, "PATCH_SOURCE_BYTES", 10 * 12 * 3 - 1)
    runner = _source_runner()
    _loaded(runner, path)
    _loaded(runner, path)
    assert len(decodes) == 2 and runner.cache.source is None
    monkeypatch.setattr(patch_preview, "PATCH_SOURCE_BYTES", 10 * 12 * 3)
    _loaded(runner, path)
    _loaded(runner, path)
    assert len(decodes) == 3 and runner.cache.source is not None


def test_a_video_frame_is_never_kept(tmp_path, monkeypatch):
    from localsr.worker import patch_preview

    path = tmp_path / "clip.mp4"
    path.write_bytes(b"x")
    frames = []

    def fake_load(path, frame, cancel, **kwargs):
        frames.append(frame)
        return patch_preview._Source(torch.zeros(3, 4, 4))

    monkeypatch.setattr(patch_preview, "load_source", fake_load)
    runner = _source_runner()
    _loaded(runner, path)
    _loaded(runner, path)
    assert frames == [-1, -1] and runner.cache.source is None


def test_clearing_the_patch_cache_and_a_job_release_drop_the_kept_photo(tmp_path):
    path = tmp_path / "photo.png"
    Image.fromarray(np.full((10, 12, 3), 20, dtype=np.uint8)).save(path)
    runner = _source_runner()
    _loaded(runner, path)
    assert runner.cache.source is not None
    runner.cache.clear()
    assert runner.cache.source is None
    _loaded(runner, path)
    server = WorkerServer()
    server.patch_cache = runner.cache
    server._release_lowlight_analyses()
    assert runner.cache.source is None


def test_fix_only_prefix_with_upscale_output_scale_runs_without_primary_stage(harness):
    messages = harness.run([_fix(harness.noise)], output_scale=2)
    assert _types(messages)[-1] == "patch_completed"
    assert len(_done(messages)) == 1


def test_undecodable_video_patch_decodes_bounded_window_via_external_ffmpeg(
    harness, monkeypatch, tmp_path
):
    from contextlib import contextmanager

    from localsr.core import external_ffmpeg, media_bridge
    from localsr.core.external_ffmpeg import SourcePlan
    from localsr.core.video_io import encode_video
    from localsr.worker import patch_preview

    # Build a small readable VP9 file to act as the converted window intermediate,
    # while reporting the user's .mp4 source as undecodable by the bundled runtime.
    intermediate = tmp_path / "window_intermediate.webm"
    frames_rgb = [np.full((64, 64, 3), 30 + idx * 25, dtype=np.uint8) for idx in range(6)]
    encode_video(
        iter(frames_rgb),
        str(intermediate),
        fps=24.0,
        width=64,
        height=64,
        container_format="webm",
        video_codec="vp9",
        fast=True,
    )
    patent_mp4 = tmp_path / "patent_hevc.mp4"
    patent_mp4.write_bytes(b"patent-hevc-placeholder")

    monkeypatch.setattr(
        patch_preview,
        "_video_needs_bridge",
        lambda path: Path(path) == patent_mp4,
        raising=False,
    )
    monkeypatch.setattr(
        external_ffmpeg,
        "plan_source",
        lambda path, *_a, **_kw: SourcePlan(
            video_decodable=Path(path) != patent_mp4,
            audio_needs_conversion=False,
        ),
    )

    seen_calls = []

    def fake_load_bridge(user_path):
        seen_calls.append(("load_bridge", user_path))
        if not user_path:
            return None
        return media_bridge.MediaBridge(
            system=None,
            user=external_ffmpeg.ExternalFFmpeg(str(user_path), "7.1", frozenset({"libx264"})),
        )

    @contextmanager
    def fake_user_decodable_source(path, *, ffmpeg, time_window=None, include_audio=True, **_kw):
        seen_calls.append(
            ("decodable_source", str(path), ffmpeg and ffmpeg.path, time_window, include_audio)
        )
        assert time_window is not None, (
            "patch preview must never convert the full video without time_window"
        )
        assert include_audio is False, "patch preview must skip audio demux/conversion"
        yield str(intermediate), str(intermediate)

    monkeypatch.setattr(media_bridge, "load_media_bridge", fake_load_bridge)
    monkeypatch.setattr(media_bridge, "external_timing", lambda _b, _p: (24.0, 6000.0))
    monkeypatch.setattr(external_ffmpeg, "decodable_source", fake_user_decodable_source)

    # Without external_ffmpeg selected, real media_bridge.decodable_source reports UndecodableVideoError.
    failed = harness.run(
        [_fix(harness.noise)],
        image_path=str(patent_mp4),
        frame_index=3,
        region={"x": 0, "y": 0, "width": 32, "height": 32},
    )
    assert _types(failed)[-1] == "patch_failed"
    assert "patent-licensed format" in failed[-1]["data"]["error_message"]

    # With external_ffmpeg selected on a late frame (frame 24_000 = 1000s @ 24 fps),
    # single-frame patch preview converts only a < 0.25s window around 1000s.
    seen_calls.clear()
    ok = harness.run(
        [_fix(harness.noise)],
        image_path=str(patent_mp4),
        frame_index=24_000,
        region={"x": 0, "y": 0, "width": 32, "height": 32},
        external_ffmpeg="/opt/bin/ffmpeg",
    )
    assert _types(ok)[-1] == "patch_completed", ok
    assert len(_done(ok)) == 1
    win_calls = [call for call in seen_calls if call[0] == "decodable_source"]
    assert len(win_calls) == 1
    _, _, used_ffmpeg, (win_start, win_len), inc_audio = win_calls[0]
    assert used_ffmpeg == "/opt/bin/ffmpeg"
    assert inc_audio is False
    assert abs(win_start - (23_999 / 24.0)) < 1e-3
    assert 0.05 < win_len < 0.25

    # Temporal video_ai patch preview also succeeds over a bounded 5-frame window
    # and selects the exact center frame.
    seen_calls.clear()
    bundle_dir = tmp_path / "temporal_bundle"
    bundle_dir.mkdir()
    harness.server._verify_preview_bundle = lambda _mid, _ek, bdir: Path(bdir)
    captured_means: list[list[float]] = []
    captured_output_sizes: list[tuple[int, int] | None] = []

    class StubTemporalEngine:
        def __init__(self, *_a, **kw):
            captured_output_sizes.append(kw.get("output_size"))

        def process_frames(self, frames, **_kw):
            assert 1 <= len(frames) <= 5
            captured_means.append([float(np.asarray(f).mean()) for f in frames])
            return [np.asarray(f, dtype=np.uint8) for f in frames]

    from localsr.core import video_engines

    monkeypatch.setattr(
        video_engines,
        "resolve_video_engine",
        lambda kind: StubTemporalEngine if kind == "seedvr2" else None,
    )
    temporal_ok = harness.run(
        [
            {
                "kind": "video_ai",
                "role": "primary",
                "model_id": "seedvr2_3b_q4",
                "model_path": str(bundle_dir),
                "params": {"engine_kind": "seedvr2", "target_resolution": 64, "frame_count": 240},
            }
        ],
        image_path=str(patent_mp4),
        frame_index=3,
        region={"x": 0, "y": 0, "width": 32, "height": 32},
        external_ffmpeg="/opt/bin/ffmpeg",
    )
    assert _types(temporal_ok)[-1] == "patch_completed", temporal_ok
    assert len(_done(temporal_ok)) == 1
    assert len(captured_means) == 1 and len(captured_means[0]) == 5
    assert len(captured_output_sizes) == 1 and captured_output_sizes[0] is not None
    assert all(side >= 64 for side in captured_output_sizes[0])
    # Frame 3 has pixel value 30 + 3 * 25 = 105, which must be the center frame returned.
    from io import BytesIO

    out_png = Image.open(BytesIO(base64.b64decode(_done(temporal_ok)[0]["data"]["png_base64"])))
    assert abs(float(np.asarray(out_png).mean()) - 105.0) < 1.0

    # A native-codec video (VP9) whose audio track would need conversion must never invoke the bridge.
    seen_calls.clear()
    monkeypatch.setattr(
        patch_preview,
        "_video_needs_bridge",
        patch_preview._video_needs_bridge,
    )
    monkeypatch.setattr(
        external_ffmpeg,
        "plan_source",
        lambda _p, *_a, **_kw: SourcePlan(video_decodable=True, audio_needs_conversion=True),
    )
    native_ok = harness.run(
        [_fix(harness.noise)],
        image_path=str(intermediate),
        frame_index=2,
        region={"x": 0, "y": 0, "width": 32, "height": 32},
    )
    assert _types(native_ok)[-1] == "patch_completed", native_ok
    assert seen_calls == []


def test_patch_video_external_ffmpeg_nonzero_start_and_fractional_23976_fps(
    tmp_path: Path, monkeypatch
):
    """Real FFmpeg seek with non-zero start_time and 24000/1001 rational late-frame selection."""
    import shutil
    import subprocess
    import threading
    from fractions import Fraction

    import av

    from localsr.core import external_ffmpeg, media_bridge
    from localsr.core.external_ffmpeg import SourcePlan
    from localsr.worker import patch_preview

    ffmpeg_bin = shutil.which("ffmpeg") or (
        "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").is_file() else None
    )
    if not ffmpeg_bin:
        pytest.skip("ffmpeg binary not installed")

    # 1. Exact rational 24000/1001 late-frame planning (frame 24_000 = exact 1001.0s + start_pts).
    ntsc_clip = tmp_path / "ntsc_header.mkv"
    with av.open(str(ntsc_clip), mode="w") as container:
        stream = container.add_stream("ffv1", rate=Fraction(24000, 1001))
        stream.width = 32
        stream.height = 32
        stream.pix_fmt = "yuv420p"
        frame = av.VideoFrame.from_ndarray(np.full((32, 32, 3), 64, dtype=np.uint8), format="rgb24")
        for pkt in stream.encode(frame):
            container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)

    # Even if FFmpeg stderr prints rounded 23.98 fps, container header rational rate must win.
    monkeypatch.setattr(media_bridge, "external_timing", lambda _b, _p: (23.98, 2000.0))
    win_start, win_len, target_ts, fps = patch_preview._video_window_plan(
        str(ntsc_clip),
        24_000,
        24_000,
        24_000,
        None,
        threading.Event(),
    )
    assert abs(target_ts - 1001.0) < 1e-6, f"expected exact 1001.0s at frame 24000, got {target_ts}"
    assert abs(win_start - (23_999 * 1001 / 24_000)) < 1e-6
    assert 0.08 < win_len < 0.20
    assert abs(fps - (24_000 / 1001)) < 1e-5

    # 2. Real FFmpeg conversion with non-zero start_time (1.4s) + 24000/1001 fps:
    # distinct grey level per frame so selecting the wrong frame fails immediately.
    raw_frames = tmp_path / "frames"
    raw_frames.mkdir()
    num_frames = 36
    for idx in range(num_frames):
        val = 20 + idx * 6  # 20, 26, ..., 230
        Image.fromarray(np.full((32, 32, 3), val, dtype=np.uint8), mode="RGB").save(
            raw_frames / f"f_{idx:03d}.png"
        )
    offset_clip = tmp_path / "offset_1p4s.mkv"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-framerate",
            "24000/1001",
            "-i",
            str(raw_frames / "f_%03d.png"),
            "-output_ts_offset",
            "1.4",
            "-c:v",
            "ffv1",
            "-pix_fmt",
            "rgb24",
            str(offset_clip),
        ],
        check=True,
        capture_output=True,
    )

    monkeypatch.setattr(patch_preview, "_video_needs_bridge", lambda _p: True)
    monkeypatch.setattr(
        external_ffmpeg,
        "plan_source",
        lambda _p, *_a, **_kw: SourcePlan(video_decodable=False, audio_needs_conversion=False),
    )
    monkeypatch.setattr(
        media_bridge,
        "load_media_bridge",
        lambda user_path: media_bridge.MediaBridge(
            system=None,
            user=external_ffmpeg.load_external_ffmpeg(user_path),
        ),
    )

    for probe_idx in (0, 17, num_frames - 1):
        decoded, center_idx = patch_preview._decode_video_window(
            str(offset_clip),
            probe_idx,
            probe_idx,
            probe_idx,
            threading.Event(),
            external_ffmpeg=ffmpeg_bin,
        )
        expected_val = 20 + probe_idx * 6
        actual_val = float(decoded[center_idx].mean())
        assert abs(actual_val - expected_val) < 1.5, (
            f"frame {probe_idx} with 1.4s start offset decoded {actual_val}, expected {expected_val}"
        )
