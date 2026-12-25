"""Remove objects: registry entry, window geometry, fade, method choice, variations, refusals,
generative admission, the exemplar fill, and the step in a job."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from localsr.core import remove_generative, remove_objects
from localsr.core.edit_memory import GIB, EditMemory
from localsr.core.exemplar_fill import exemplar_fill, hole_thickness
from localsr.core.remove_objects import (
    CONTEXT,
    GAN_SIDE,
    MERGE_DISTANCE,
    choose_method,
    feather_weight,
    plan_windows,
    window_around,
)

# ----- registry and features ------------------------------------------------------------------


def test_remove_is_a_photo_cleanup_step_before_dust_and_scratches_that_needs_paint():
    from localsr.core.steps import STEPS_BY_ID, resolved_step_params, validate_step_params

    step = STEPS_BY_ID["remove"]
    assert step.media == ("image",) and step.phase == "cleanup"
    assert not step.needs_model and step.model_task == "inpaint"
    assert step.requires_mask and step.supports_mask and step.blends_mask_itself
    assert step.required_feature == "image_remove_objects" and not step.dev_only
    assert step.order < STEPS_BY_ID["repair"].order
    assert resolved_step_params("remove", {}) == {
        "remove_method": "auto",
        "remove_seed": 0,
        "remove_variations": 1,
    }
    for bad in (
        {"remove_method": "lama"},
        {"remove_variations": 0},
        {"remove_variations": 4},
        {"remove_seed": -1},
    ):
        with pytest.raises(ValueError):
            validate_step_params(step, bad)


def test_the_export_carries_the_step_without_the_engine_only_flag():
    manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "desktop/src-tauri/resources/steps.json").read_text(
            encoding="utf-8"
        )
    )
    step = next(entry for entry in manifest["steps"] if entry["id"] == "remove")
    assert step["requires_mask"] and step["label"] == "Remove objects"
    assert "blends_mask_itself" not in step


def test_the_engine_lists_the_step_and_the_gan_feature_with_onnxruntime(monkeypatch):
    from localsr.core import repair
    from localsr.worker.server import _engine_features

    monkeypatch.setattr(repair, "has_onnxruntime", lambda: True)
    monkeypatch.setattr(remove_generative, "feature_available", lambda: False)
    features = _engine_features([])
    assert "image_remove_objects" in features and "image_remove_objects_model" in features
    assert "image_remove_objects_generative" not in features
    monkeypatch.setattr(repair, "has_onnxruntime", lambda: False)
    monkeypatch.setattr(remove_generative, "feature_available", lambda: True)
    features = _engine_features([])
    assert "image_remove_objects_model" not in features
    assert "image_remove_objects_generative" in features


def test_a_remove_stage_without_a_mask_is_refused():
    from localsr.core.pipeline import resolve_image_pipeline

    with pytest.raises(ValueError, match="The remove stage needs a mask."):
        resolve_image_pipeline(
            raw_stages=[{"kind": "remove", "step": "remove"}], model_path="", output_scale=1
        )


# ----- geometry ---------------------------------------------------------------------------------


def _mask(height: int, width: int, *boxes) -> np.ndarray:
    mask = np.zeros((height, width), dtype=bool)
    for x0, y0, x1, y1 in boxes:
        mask[y0:y1, x0:x1] = True
    return mask


def test_a_window_is_context_times_the_object_centred_and_inside_the_picture():
    mask = _mask(3000, 4000, (1900, 1400, 2300, 1600))  # 400 x 200
    (window,) = plan_windows(mask, GAN_SIDE)
    left, top, right, bottom = window.box
    assert right - left == bottom - top == int(CONTEXT * 400)
    assert (left + right) // 2 == 2100 and (top + bottom) // 2 == 1500
    assert window.marks == (1900, 1400, 2300, 1600)
    # Near the corner it is moved inside, never cut.
    corner = plan_windows(_mask(3000, 4000, (0, 0, 100, 100)), GAN_SIDE)[0]
    assert corner.box == (0, 0, GAN_SIDE, GAN_SIDE)
    # A small object gets at least the working size.
    small = plan_windows(_mask(3000, 4000, (2000, 2000, 2010, 2010)), GAN_SIDE)[0]
    assert small.box[2] - small.box[0] == GAN_SIDE


def test_a_window_never_exceeds_the_picture():
    assert window_around((10, 10, 90, 50), 512, 300, 200) == (0, 0, 300, 200)


def test_near_marks_share_a_window_far_ones_do_not():
    near = _mask(2000, 2000, (500, 500, 560, 560), (560 + MERGE_DISTANCE - 2, 500, 640, 560))
    far = _mask(2000, 2000, (100, 100, 160, 160), (1500, 1500, 1560, 1560))
    assert len(plan_windows(near, GAN_SIDE)) == 1
    assert len(plan_windows(far, GAN_SIDE)) == 2


def test_a_long_thin_object_is_cut_into_cells_of_the_working_size():
    cable = _mask(3000, 4000, (100, 1000, 3900, 1012))
    windows = plan_windows(cable, GAN_SIDE)
    assert len(windows) > 5
    for window in windows:
        left, top, right, bottom = window.box
        assert right - left == bottom - top == GAN_SIDE
        assert window.marks[2] - window.marks[0] <= GAN_SIDE // 2
    covered = np.zeros_like(cable)
    for window in windows:
        x0, y0, x1, y1 = window.marks
        covered[y0:y1, x0:x1] = True
    assert covered[cable].all()


def test_the_fade_is_one_on_the_hole_and_zero_beyond_its_band():
    hole = _mask(100, 100, (40, 40, 60, 60))
    weight = feather_weight(hole, 6)
    assert (weight[hole] == 1).all()
    assert weight[50, 64] > 0 and weight[50, 64] < 1
    assert weight[50, 67] == 0 and weight[0, 0] == 0
    row = weight[50, 60:68]
    assert (np.diff(row) <= 0).all()
    np.testing.assert_array_equal(feather_weight(hole, 0), hole.astype(np.float32))


# ----- the orchestration with stand-in fills -----------------------------------------------------


def _picture(height: int = 600, width: int = 800) -> np.ndarray:
    rng = np.random.default_rng(1)
    return rng.random((height, width, 3), dtype=np.float32)


def _constant_fill(value: float, sizes: list | None = None):
    """A stand-in model: the window as it is, with its hole set to ``value``."""

    def fill(window, hole, seed):
        if sizes is not None:
            sizes.append((window.shape, int(hole.sum()), seed))
        out = window.copy()
        out[hole] = value
        return out

    return fill


def test_pixels_beyond_the_fade_band_never_change_and_the_hole_takes_the_fill():
    picture = _picture()
    mask = _mask(600, 800, (300, 200, 420, 330))
    result = remove_objects.remove_objects(
        picture, mask, method="gan", fills={"classic": None, "gan": _constant_fill(0.5)}
    )
    assert result.picture.shape == picture.shape and result.picture.dtype == np.float32
    np.testing.assert_allclose(result.picture[mask], 0.5, atol=1e-5)
    (window,) = plan_windows(mask, GAN_SIDE)
    band = remove_objects.band_for(window.box, GAN_SIDE)
    far = ~remove_objects.grow(mask, band + 1)
    np.testing.assert_array_equal(result.picture[far], picture[far])


def test_the_gan_fill_works_at_512_and_returns_the_full_window():
    seen: list = []

    def session(window8, hole):
        seen.append(window8.shape)
        assert window8.dtype == np.uint8 and hole.shape == window8.shape[:2]
        return np.full_like(window8, 128)

    fill = remove_objects.gan_fill(session)
    out = fill(np.zeros((1600, 1200, 3), np.float32), np.ones((1600, 1200), bool), 0)
    assert seen == [(512, 384, 3)] and out.shape == (1600, 1200, 3)
    np.testing.assert_allclose(out, 128 / 255, atol=1e-6)
    # A window smaller than 512 is never enlarged.
    fill(np.zeros((300, 200, 3), np.float32), np.ones((300, 200), bool), 0)
    assert seen[-1] == (300, 200, 3)


def test_auto_picks_classic_for_thin_objects_and_the_learned_fill_for_thick_ones():
    assert choose_method(10, ("classic", "gan", "generative")) == "classic"
    assert choose_method(200, ("classic", "gan", "generative")) == "generative"
    assert choose_method(200, ("classic", "gan")) == "gan"
    assert choose_method(200, ("classic",)) == "classic"
    picture = _picture(1000, 1000)
    mask = _mask(1000, 1000, (100, 100, 110, 300), (500, 500, 800, 800))
    calls: dict[str, int] = {}

    def counting(name):
        def fill(window, hole, seed):
            calls[name] = calls.get(name, 0) + 1
            return window

        return fill

    result = remove_objects.remove_objects(
        picture,
        mask,
        method="auto",
        fills={"classic": counting("classic"), "gan": counting("gan")},
    )
    assert calls == {"classic": 1, "gan": 1} and result.method == "classic+gan"


def test_a_generative_fill_makes_one_picture_per_variation_with_consecutive_seeds():
    picture = _picture()
    mask = _mask(600, 800, (300, 200, 420, 330))
    calls: list = []

    def fill(window, hole, seed):
        calls.append(seed)
        out = window.copy()
        out[hole] = seed / 100.0
        return out

    result = remove_objects.remove_objects(
        picture,
        mask,
        method="generative",
        fills={"classic": None, "generative": fill},
        seed=40,
        variations=3,
    )
    assert calls == [40, 41, 42]
    np.testing.assert_allclose(result.picture[mask], 0.40, atol=1e-5)
    assert [seed for seed, _ in result.variations] == [41, 42]
    for seed, pixels in result.variations:
        np.testing.assert_allclose(pixels[mask], seed / 100.0, atol=1e-5)
        np.testing.assert_array_equal(
            pixels[~remove_objects.grow(mask, 40)], picture[~remove_objects.grow(mask, 40)]
        )


def test_variations_are_ignored_without_a_generative_fill():
    result = remove_objects.remove_objects(
        _picture(),
        _mask(600, 800, (300, 200, 420, 330)),
        method="gan",
        fills={"classic": None, "gan": _constant_fill(0.2)},
        variations=3,
    )
    assert result.variations == []


@pytest.mark.parametrize(
    ("method", "mask", "variations", "match"),
    [
        ("gan", (300, 200, 420, 330), 1, "cannot remove objects with the gan method"),
        ("generative", (300, 200, 420, 330), 1, "with the generative method"),
        ("lama", (300, 200, 420, 330), 1, "Unknown removal method"),
        ("classic", None, 1, "Paint over the objects"),
        ("classic", (300, 200, 420, 330), 4, "Variations must be 1 to 3"),
    ],
)
def test_refusals(method, mask, variations, match):
    boxes = () if mask is None else (mask,)
    with pytest.raises(ValueError, match=match):
        remove_objects.remove_objects(
            _picture(),
            _mask(600, 800, *boxes),
            method=method,
            fills={"classic": _constant_fill(0.1)},
            variations=variations,
        )


def test_windows_report_progress_and_cancel_between_them():
    reports: list = []
    mask = _mask(1200, 1200, (100, 100, 150, 150), (900, 900, 950, 950))

    def cancel_after_first():
        if len(reports) > 1:
            raise InterruptedError("stop")

    with pytest.raises(InterruptedError):
        remove_objects.remove_objects(
            _picture(1200, 1200),
            mask,
            method="classic",
            fills={"classic": _constant_fill(0.3)},
            check_cancelled=cancel_after_first,
            report=lambda done, total: reports.append((done, total)),
        )
    assert reports == [(0, 2), (1, 2)]


def test_a_learned_fill_takes_the_photos_tone_at_its_edge():
    rng = np.random.default_rng(2)
    window = (0.5 + 0.05 * rng.standard_normal((300, 300, 3))).astype(np.float32)
    hole = _mask(300, 300, (100, 100, 200, 200))
    # A model whose whole picture came back 0.1 darker, as an autoencoder can.
    fill = window - 0.1
    matched = remove_objects.match_tone(fill, window, remove_objects.grow(hole, 3))
    assert abs(float((matched[hole] - window[hole]).mean())) < 0.01
    # Its detail stays its own: the change is smooth.
    change = matched[hole] - fill[hole]
    assert float(change.std()) < 0.01
    # Far from the hole nothing is touched.
    np.testing.assert_array_equal(matched[:50, :50], fill[:50, :50])


# ----- the exemplar fill -------------------------------------------------------------------------


def _stripes(height: int = 160, width: int = 200) -> np.ndarray:
    x = np.arange(width)[None, :]
    plane = np.where((x // 6) % 2 == 0, 0.8, 0.2).astype(np.float32)
    plane = np.broadcast_to(plane, (height, width))
    return np.stack([plane, plane * 0.5 + 0.1, 1 - plane], axis=2).copy()


def test_the_exemplar_fill_continues_a_texture_and_leaves_known_pixels():
    import cv2

    clean = _stripes()
    hole = _mask(160, 200, (80, 60, 120, 100))
    damaged = clean.copy()
    damaged[hole] = 1.0
    filled = exemplar_fill(damaged, hole, seed=3)
    np.testing.assert_array_equal(filled[~hole], damaged[~hole])
    error = float(np.abs(filled[hole] - clean[hole]).mean())
    telea = np.stack(
        [
            cv2.inpaint(
                np.rint(damaged[..., c] * 255).astype(np.uint8),
                hole.astype(np.uint8) * 255,
                3,
                cv2.INPAINT_TELEA,
            )
            / 255.0
            for c in range(3)
        ],
        axis=2,
    )
    telea_error = float(np.abs(telea[hole] - clean[hole]).mean())
    assert error < 0.5 * telea_error, (error, telea_error)


def test_the_exemplar_fill_is_reproducible_by_seed_and_handles_the_edge():
    picture = _stripes()
    hole = _mask(160, 200, (0, 0, 30, 40))
    picture[hole] = (1.0, 0.0, 0.0)
    first = exemplar_fill(picture, hole, seed=5)
    np.testing.assert_array_equal(first, exemplar_fill(picture, hole, seed=5))
    np.testing.assert_array_equal(first[~hole], picture[~hole])
    assert not np.any(np.all(first[hole] == (1.0, 0.0, 0.0), axis=1))
    assert np.isfinite(first).all()


def test_hole_thickness_is_twice_the_deepest_distance():
    assert hole_thickness(np.zeros((10, 10), bool)) == 0
    assert 18 <= hole_thickness(_mask(100, 100, (40, 40, 60, 60))) <= 22


# ----- generative admission ----------------------------------------------------------------------

BUNDLE = {
    "model_id": "test_fill",
    "name": "Test fill",
    "family": "sd15-inpaint",
    "files": [{"role": "checkpoint", "filename": "c.safetensors", "size_bytes": 2 * GIB}],
    "min_vram_gb": 8,
}


def _memory(**values) -> EditMemory:
    base = {"total_ram": 16 * GIB, "available_ram": 10 * GIB}
    base.update(values)
    return EditMemory(**base)


def test_an_unmeasured_bundle_does_not_run_on_a_mac(monkeypatch):
    monkeypatch.setattr(remove_generative, "UNIFIED_PEAKS", {})
    with pytest.raises(MemoryError, match="not been measured on a Mac"):
        remove_generative.plan_fill(BUNDLE, _memory(unified=True))


def test_a_mac_needs_the_measured_budget_free(monkeypatch):
    monkeypatch.setattr(remove_generative, "UNIFIED_PEAKS", {"test_fill": int(3 * GIB)})
    plan = remove_generative.plan_fill(BUNDLE, _memory(unified=True, available_ram=10 * GIB))
    assert plan.gpu_budget == int(3 * GIB * remove_generative.UNIFIED_MARGIN)
    assert plan.max_dimension == 512
    with pytest.raises(MemoryError, match="needs about 3.3 GB of free memory"):
        remove_generative.plan_fill(BUNDLE, _memory(unified=True, available_ram=4 * GIB))


def test_a_graphics_card_needs_the_catalog_size_and_free_memory():
    with pytest.raises(MemoryError, match="graphics card with 8 GB"):
        remove_generative.plan_fill(BUNDLE, _memory(gpu_total=6 * GIB, gpu_free=6 * GIB))
    with pytest.raises(MemoryError, match="free graphics memory"):
        remove_generative.plan_fill(BUNDLE, _memory(gpu_total=8 * GIB, gpu_free=3 * GIB))
    plan = remove_generative.plan_fill(BUNDLE, _memory(gpu_total=12 * GIB, gpu_free=11 * GIB))
    assert plan.vae == "gpu"


def test_the_command_names_the_window_mask_and_seed():
    from localsr.core.edit_memory import EditPlan

    plan = EditPlan(0, 0, 4 * GIB, 768, 0)
    command = remove_generative.build_command(
        Path("sd-cli"),
        "flex2",
        {
            "diffusion": Path("d.gguf"),
            "vae": Path("v.safetensors"),
            "t5xxl": Path("t5.gguf"),
            "clip_l": Path("c.safetensors"),
        },
        Path("w.png"),
        Path("m.png"),
        Path("o.png"),
        (768, 512),
        41,
        plan,
        "MTL0",
    )
    joined = " ".join(command)
    assert "-i w.png --mask m.png -o o.png" in joined
    assert "--seed 41 -W 768 -H 512" in joined and "--strength 1" in joined
    assert "--t5xxl t5.gguf --clip_l c.safetensors" in joined


# ----- the step in a job -------------------------------------------------------------------------


class _NoUpscaler:
    def release_model(self, path=None) -> None:
        pass

    def release_models_except(self, keep) -> None:
        pass


class _Adapter:
    allow_unverified_checkpoints = False

    def inspect(self, path):
        raise AssertionError(path)

    def release(self) -> None:
        pass


def _job(tmp_path, monkeypatch, picture8: np.ndarray, mask8: np.ndarray, stage: dict, **extra):
    from localsr.core.live_preview import LatestPreviewEncoder
    from localsr.worker import server as worker_server
    from localsr.worker.server import WorkerServer

    sent: list = []
    monkeypatch.setattr(worker_server, "send_message", sent.append)
    # The encoder runs on its own thread and the job closes it (dropping what is queued) as it
    # ends, so on a loaded machine the last frame could be lost: wait for it before the close.
    real_close = LatestPreviewEncoder.close

    def close_after_the_frames(self):
        self.flush(timeout=30.0)
        real_close(self)

    monkeypatch.setattr(LatestPreviewEncoder, "close", close_after_the_frames)
    source, mask = tmp_path / "in.png", tmp_path / "mask.png"
    Image.fromarray(picture8).save(source)
    Image.fromarray(mask8).save(mask)
    data = {
        "job_id": "job",
        "image_path": str(source),
        "model_path": "",
        "output_path": str(tmp_path / "out.png"),
        "scratch_directory": str(tmp_path / "scratch"),
        "output_format": "png",
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 64,
        "halo": 8,
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": True,
        "output_scale": 1,
        "preview_enabled": False,
        "stages": [{"kind": "remove", "step": "remove", "mask_path": str(mask), **stage}],
        **extra,
    }
    server = WorkerServer()
    server.model_adapter = _Adapter()
    server.engine = _NoUpscaler()
    server._run_job("job", data)
    messages = [json.loads(message.to_json()) for message in sent]
    return Path(data["output_path"]), messages


def _scene() -> tuple[np.ndarray, np.ndarray]:
    picture = np.rint(_stripes(120, 160) * 255).astype(np.uint8)
    picture[40:70, 60:95] = (250, 20, 20)  # the object
    mask = np.zeros((120, 160), np.uint8)
    mask[37:73, 57:98] = 255
    return picture, mask


def test_a_classic_job_removes_the_object_and_keeps_the_rest(tmp_path, monkeypatch):
    picture, mask = _scene()
    out, messages = _job(
        tmp_path, monkeypatch, picture, mask, {"params": {"remove_method": "classic"}}
    )
    assert not [m for m in messages if m["type"] == "job_failed"], messages
    with Image.open(out) as image:
        result = np.asarray(image.convert("RGB"))
    painted = mask > 0
    np.testing.assert_array_equal(result[~painted], picture[~painted])
    red = (result[..., 0] > 200) & (result[..., 1] < 60)
    assert not red[painted].any()


def test_a_job_shows_each_object_as_a_square_and_the_picture_is_unchanged(tmp_path, monkeypatch):
    from localsr.worker.job_progress import ImageJobProgress

    picture, mask = _scene()
    stage = {"params": {"remove_method": "classic"}}
    with monkeypatch.context() as before:
        before.setattr(ImageJobProgress, "region", lambda *_a, **_k: None)
        (tmp_path / "old").mkdir()
        old_out, old_messages = _job(
            tmp_path / "old", monkeypatch, picture, mask, stage, preview_enabled=True
        )
    out, messages = _job(tmp_path, monkeypatch, picture, mask, stage, preview_enabled=True)
    assert out.read_bytes() == old_out.read_bytes()
    assert not [m for m in old_messages if m["data"].get("regions")]
    tiles = [m["data"] for m in messages if m["type"] == "tile_update"]
    assert [t["phase"] for t in tiles] == ["started", "completed"]
    started, done = tiles
    assert (started["output_x"], started["output_y"]) == (done["output_x"], done["output_y"])
    assert (started["output_width"], started["output_height"]) == (
        done["output_width"],
        done["output_height"],
    )
    assert all(
        t["regions"] is True and (t["image_width"], t["image_height"]) == (160, 120) for t in tiles
    )
    # The object lies inside the box the fill covers.
    assert started["output_x"] <= 57 and started["output_x"] + started["output_width"] >= 98
    assert started["output_y"] <= 37 and started["output_y"] + started["output_height"] >= 73
    frames = [
        m["data"]
        for m in messages
        if m["type"] == "live_preview_frame" and m["data"].get("regions")
    ]
    assert len(frames) == 1 and frames[0]["jpeg_base64"]


def test_the_last_object_frame_survives_a_slow_preview_encoder(tmp_path, monkeypatch):
    # The encoder keeps one pending frame; the step's finished picture used to replace the
    # object's frame when the encoder thread had not yet taken it (CI under load: 0 frames).
    from localsr.core.live_preview import LatestPreviewEncoder

    real_run = LatestPreviewEncoder._run

    def late_run(self):
        time.sleep(0.4)
        real_run(self)

    monkeypatch.setattr(LatestPreviewEncoder, "_run", late_run)
    picture, mask = _scene()
    stage = {"params": {"remove_method": "classic"}}
    _out, messages = _job(tmp_path, monkeypatch, picture, mask, stage, preview_enabled=True)
    frames = [
        m["data"]
        for m in messages
        if m["type"] == "live_preview_frame" and m["data"].get("regions")
    ]
    assert len(frames) == 1 and frames[0]["jpeg_base64"]


def test_a_gan_job_without_the_model_fails_with_the_reason(tmp_path, monkeypatch):
    from localsr.core.pipeline import PipelineStageError

    picture, mask = _scene()
    with pytest.raises(PipelineStageError, match="needs MI-GAN"):
        _job(tmp_path, monkeypatch, picture, mask, {"params": {"remove_method": "gan"}})


def test_a_generative_job_without_its_model_fails_with_the_reason(tmp_path, monkeypatch):
    from localsr.core.pipeline import PipelineStageError

    picture, mask = _scene()
    with pytest.raises(PipelineStageError, match="generative fill needs its model"):
        _job(tmp_path, monkeypatch, picture, mask, {"params": {"remove_method": "generative"}})


def test_a_generative_job_sends_its_variations_with_the_step_picture(tmp_path, monkeypatch):
    seeds: list[int] = []

    def fake_open(model_id, bundle_dir, device, cancel, work, **_kwargs):
        assert model_id == "fill_bundle" and bundle_dir == tmp_path / "bundle"

        def fill(window, hole, seed):
            seeds.append(seed)
            out = window.copy()
            out[hole] = 0.25 if seed == 9 else 0.75
            return out

        return fill

    monkeypatch.setattr(remove_generative, "open_fill", fake_open)
    monkeypatch.setattr(remove_generative, "working_side", lambda _id: 512)
    picture, mask = _scene()
    out, messages = _job(
        tmp_path,
        monkeypatch,
        picture,
        mask,
        {
            "params": {
                "remove_method": "generative",
                "remove_seed": 9,
                "remove_variations": 2,
            },
            "model_id": "fill_bundle",
            "model_path": str(tmp_path / "bundle"),
        },
        stage_picture_max_dimension=256,
        stage_results_directory=str(tmp_path / "steps"),
    )
    assert not [m for m in messages if m["type"] == "job_failed"], messages
    assert seeds == [9, 10]
    (stage,) = [m["data"] for m in messages if m["type"] == "stage_result"]
    assert stage["step"] == "remove" and len(stage["variations"]) == 1
    variation = stage["variations"][0]
    assert variation["seed"] == 10
    assert Path(variation["image_path"]).name == "0-v1.png"
    assert os.path.isfile(variation["image_path"])
    with Image.open(variation["image_path"]) as image:
        other = np.asarray(image.convert("RGB"))
    with Image.open(out) as image:
        result = np.asarray(image.convert("RGB"))
    painted = mask > 0
    assert abs(int(result[painted].mean()) - 64) <= 1
    assert abs(int(other[painted].mean()) - 191) <= 1


# ----- the real models, only where they are on this computer -------------------------------------

REAL_MIGAN = Path(__file__).resolve().parents[1] / ".cache/migan/migan_pipeline_v2.onnx"


@pytest.mark.skipif(not REAL_MIGAN.is_file(), reason="OPTIONAL: MI-GAN not cached in .cache/migan")
def test_real_migan_removes_an_object_through_the_crop_strategy():
    from localsr.core import repair

    clean = _stripes(900, 1200)
    picture = clean.copy()
    picture[400:560, 500:640] = (0.9, 0.1, 0.1)
    mask = _mask(900, 1200, (492, 392, 648, 568))
    fill = remove_objects.gan_fill(repair.open_migan(REAL_MIGAN))
    result = remove_objects.remove_objects(
        picture, mask, method="gan", fills={"classic": None, "gan": fill}
    )
    red = (result.picture[..., 0] > 0.8) & (result.picture[..., 1] < 0.2)
    assert not red[mask].any()


REAL_BUNDLE = os.environ.get("LOCALSR_REMOVE_BUNDLE", "")


@pytest.mark.skipif(
    not REAL_BUNDLE, reason="OPTIONAL: set LOCALSR_REMOVE_BUNDLE=<model_id>:<folder> to run"
)
def test_real_generative_fill_removes_an_object(tmp_path):
    import threading

    model_id, _, folder = REAL_BUNDLE.partition(":")
    picture = _stripes(600, 800)
    picture[200:330, 300:420] = (0.9, 0.1, 0.1)
    mask = _mask(600, 800, (292, 192, 428, 338))
    fill = remove_generative.open_fill(model_id, Path(folder), "mps", threading.Event(), tmp_path)
    result = remove_objects.remove_objects(
        picture,
        mask,
        method="generative",
        fills={"classic": None, "generative": fill},
        generative_side=remove_generative.working_side(model_id),
    )
    red = (result.picture[..., 0] > 0.8) & (result.picture[..., 1] < 0.2)
    assert red[mask].mean() < 0.02


def test_auto_does_not_open_generative_for_thin_paint(tmp_path, monkeypatch):
    monkeypatch.setattr(remove_generative, "working_side", lambda _: 512)
    monkeypatch.setattr(
        remove_generative, "open_fill", lambda *a, **k: pytest.fail("opened generative")
    )
    monkeypatch.setattr(remove_objects, "classic_fill", lambda *_: _constant_fill(0.3))
    picture = np.zeros((120, 160, 3), np.uint8)
    mask = np.zeros((120, 160), np.uint8)
    mask[20:100, 50:52] = 255
    _, messages = _job(
        tmp_path,
        monkeypatch,
        picture,
        mask,
        {"model_id": "bundle", "model_path": str(tmp_path / "bundle")},
    )
    assert not [m for m in messages if m["type"] == "job_failed"], messages


def test_auto_reports_the_method_that_ran_and_an_explicit_one_reports_none(tmp_path, monkeypatch):
    # Auto with a learned fill on hand fills a thin object with Classic: the completed job
    # says so, so the result is not labelled with the model the request named (080-list).
    monkeypatch.setattr(remove_generative, "working_side", lambda _: 512)
    monkeypatch.setattr(
        remove_generative, "open_fill", lambda *a, **k: pytest.fail("opened generative")
    )
    monkeypatch.setattr(remove_objects, "classic_fill", lambda *_: _constant_fill(0.3))
    picture = np.zeros((120, 160, 3), np.uint8)
    mask = np.zeros((120, 160), np.uint8)
    mask[20:100, 50:52] = 255
    _, messages = _job(
        tmp_path,
        monkeypatch,
        picture,
        mask,
        {"model_id": "bundle", "model_path": str(tmp_path / "bundle")},
    )
    (completed,) = [m for m in messages if m["type"] == "job_completed"]
    assert completed["data"]["remove_method"] == "classic"

    explicit = tmp_path / "explicit"
    explicit.mkdir()
    _, messages = _job(
        explicit, monkeypatch, picture, mask, {"params": {"remove_method": "classic"}}
    )
    (completed,) = [m for m in messages if m["type"] == "job_completed"]
    assert "remove_method" not in completed["data"]


# ----- the squares the viewer shows ----------------------------------------------------------


def test_each_object_is_a_square_painted_once_its_fill_is_pasted():
    picture = _picture(1000, 1000)
    mask = _mask(1000, 1000, (100, 100, 110, 300), (500, 500, 800, 800))
    fills = {"classic": _constant_fill(0.3), "gan": _constant_fill(0.7)}
    plain = remove_objects.remove_objects(picture, mask, method="auto", fills=fills)
    seen = []

    def region(phase, box, pixels, done, total):
        seen.append((phase, box, None if pixels is None else pixels().copy(), done, total))

    shown = remove_objects.remove_objects(
        picture, mask, method="auto", fills=fills, on_region=region
    )
    np.testing.assert_array_equal(shown.picture, plain.picture)
    groups = remove_objects.plan_objects(mask, method="auto", available=("classic", "gan"))
    assert [(phase, box, done, total) for phase, box, _p, done, total in seen] == [
        item
        for number, group in enumerate(groups)
        for item in (
            ("started", group.paste_box, number, 2),
            ("completed", group.paste_box, number + 1, 2),
        )
    ]
    for phase, (left, top, right, bottom), pixels, _done, _total in seen:
        if phase == "completed":
            # What is shown is the result's own pixels there; nothing is read after it changes.
            assert pixels.shape == (bottom - top, right - left, 3)
    # Objects do not overlap here, so each box holds the final picture.
    for phase, (left, top, right, bottom), pixels, _done, _total in seen:
        if phase == "completed":
            np.testing.assert_array_equal(pixels, shown.picture[top:bottom, left:right])


@pytest.mark.parametrize("method", ["auto", "classic"])
def test_a_mask_over_the_whole_photo_is_refused_in_words_for_the_status_line(method):
    # GUI R2 C2-05: a stroke over a 1x1 photo failed at run time with "remove stage (migan)
    # failed: Classic fill needs some unmasked pixels in the window."
    from localsr.core.memory_errors import Refusal
    from localsr.core.pipeline import PipelineStage, PipelineStageError

    with pytest.raises(Refusal) as refused:
        remove_objects.remove_objects(
            _picture(),
            np.ones((600, 800), dtype=bool),
            method=method,
            fills={"classic": remove_objects.classic_fill()},
        )
    assert str(refused.value) == remove_objects.WHOLE_PHOTO_PAINTED
    stage = PipelineStage(kind="remove", step_id="remove", model_id="migan")
    try:
        raise PipelineStageError(stage, str(refused.value)) from refused.value
    except PipelineStageError as error:
        assert str(error) == remove_objects.WHOLE_PHOTO_PAINTED


def test_a_window_with_nothing_unpainted_is_refused_in_the_same_words():
    from localsr.core.memory_errors import Refusal

    with pytest.raises(Refusal, match="Leave part of the photo unpainted"):
        remove_objects.classic_fill()(_picture()[:40, :40], np.ones((40, 40), dtype=bool), 0)


def test_the_job_refuses_a_whole_photo_mask_before_any_fill_opens(tmp_path, monkeypatch):
    monkeypatch.setattr(remove_generative, "working_side", lambda _: 512)
    monkeypatch.setattr(
        remove_generative, "open_fill", lambda *a, **k: pytest.fail("opened generative")
    )
    picture = np.zeros((1, 1, 3), np.uint8)
    mask = np.full((1, 1), 255, np.uint8)
    from localsr.core.pipeline import PipelineStageError

    with pytest.raises(PipelineStageError) as failed:
        _job(
            tmp_path,
            monkeypatch,
            picture,
            mask,
            {"model_id": "bundle", "model_path": str(tmp_path / "bundle")},
        )
    # The status line gets the sentence alone, without "remove stage (bundle) failed:".
    assert str(failed.value) == remove_objects.WHOLE_PHOTO_PAINTED
