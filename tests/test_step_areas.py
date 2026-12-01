"""The area of a step: any fix or finish step that takes a mask runs on the painted part of the
photo only, in a job and in the preview patch. The mask is the host's soft one (grey values), so
the picture must equal the step's own result where the mask is full, the input where it is empty
and the linear mix in the soft edge."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from test_fix_strength import _job as run_job
from test_lowlight import lowlight_stage, tiny_cidnet
from test_patch_preview import Harness, _done, _fix, _png
from test_sharpen_steps import scene, unsharp

from localsr.core.pipeline import parse_pipeline_stages
from localsr.core.steps import STEPS_BY_ID
from localsr.worker.server import _engine_features

AREA_STEPS = ("noise", "blur", "jpeg", "colour", "lowlight", "dehalo", "sharpen")


@pytest.fixture
def harness(monkeypatch, tmp_path):
    return Harness(monkeypatch, tmp_path)


def _ramp(height: int, width: int, start: float = 0.35, end: float = 0.6) -> np.ndarray:
    """A soft area: empty on the left, full on the right, a linear edge in between (0..1)."""
    columns = np.clip((np.arange(width) / (width - 1) - start) / (end - start), 0.0, 1.0)
    return np.broadcast_to(columns, (height, width)).astype(np.float32)


def _save_mask(path: Path, alpha: np.ndarray) -> str:
    Image.fromarray(np.rint(alpha * 255).astype(np.uint8)).save(path)
    return str(path)


def _rgb(path: Path | str) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB")).astype(np.float32)


def _edgy_photo(path: Path) -> str:
    """Halos and soft edges, so Dehalo and Natural sharpen have something to do."""
    picture = unsharp(scene(), 2.0, 1.5)
    Image.fromarray(np.rint(picture * 255).astype(np.uint8)).save(path)
    return str(path)


def _stage(harness: Harness, step: str) -> dict:
    if step in ("noise", "blur", "jpeg", "colour"):
        return _fix(harness.noise, step)
    if step == "lowlight":
        return lowlight_stage(tiny_cidnet(harness.tmp / "tiny-lowlight.safetensors"), 1.0)
    return {"kind": step, "step": step, "params": {"strength": 1.0}}


def test_every_step_the_window_can_paint_takes_a_mask():
    for step_id in AREA_STEPS:
        step = STEPS_BY_ID[step_id]
        assert step.supports_mask, step_id
        assert not step.requires_mask and not step.mask_edits_detection, step_id
    # Dust & scratches and Remove objects still need paint; Text edits its detection.
    assert STEPS_BY_ID["repair"].requires_mask and STEPS_BY_ID["remove"].requires_mask
    assert STEPS_BY_ID["text"].mask_edits_detection
    # Things the area does not reach: the upscale, and the rest that never took a mask.
    for step_id in ("upscale", "restore", "deinterlace", "dereflect", "remove_background"):
        assert not STEPS_BY_ID[step_id].supports_mask, step_id


def test_the_engine_lists_the_feature_that_lets_any_step_take_a_mask():
    assert "image_step_areas" in _engine_features([])


@pytest.mark.parametrize("step_id", ["dehalo", "sharpen"])
def test_dehalo_and_natural_sharpen_accept_a_mask_instead_of_refusing(tmp_path, step_id):
    stage = {"kind": step_id, "step": step_id, "mask_path": str(tmp_path / "mask.png")}
    upscale = {"kind": "upscale", "role": "primary", "model_id": "u", "model_path": "/m/u.pth"}
    parsed = parse_pipeline_stages([upscale, stage])
    assert parsed[-1].step_id == step_id and parsed[-1].mask_path == str(tmp_path / "mask.png")


@pytest.mark.parametrize("step", AREA_STEPS)
def test_a_masked_step_equals_the_unmasked_one_inside_the_mask_and_the_input_outside(harness, step):
    if step in ("dehalo", "sharpen"):
        harness.image = _edgy_photo(harness.tmp / "edgy.png")
    stage = _stage(harness, step)
    source = _rgb(harness.image)
    height, width = source.shape[:2]
    alpha = _ramp(height, width)
    mask = _save_mask(harness.tmp / "mask.png", alpha)
    plain = _rgb(run_job(harness, "plain.png", [stage]))
    masked = _rgb(run_job(harness, "masked.png", [{**stage, "mask_path": mask}]))
    # Meaningful: the step really changes the photo, in the part the mask leaves alone too.
    assert np.abs(plain - source)[:, : int(width * 0.3)].max() > 4, step
    full, empty = alpha[..., None] == 1.0, alpha[..., None] == 0.0
    assert full.any() and empty.any() and ((alpha > 0) & (alpha < 1)).any()
    # Outside the mask nothing moved, inside it is the step's own result ...
    assert np.abs(masked - source)[np.broadcast_to(empty, masked.shape)].max() == 0.0, step
    assert np.abs(masked - plain)[np.broadcast_to(full, masked.shape)].max() <= 1.0, step
    # ... and across the soft edge it is the linear mix, to the 8-bit rounding.
    mixed = source + alpha[..., None] * (plain - source)
    assert np.abs(masked - mixed).max() <= 1.0, step


def test_a_masked_strength_and_a_restore_alone_mix_the_same_way(harness):
    source = _rgb(harness.image)
    alpha = _ramp(*source.shape[:2])
    mask = _save_mask(harness.tmp / "mask.png", alpha)
    noise = _fix(harness.noise)
    whole = _rgb(run_job(harness, "whole.png", [noise]))
    light = _rgb(
        run_job(harness, "light.png", [{**noise, "params": {"strength": 0.4}, "mask_path": mask}])
    )
    # The strength first, then the area.
    expected = source + alpha[..., None] * 0.4 * (whole - source)
    assert np.abs(light - expected).max() <= 1.0
    primary = {**noise, "role": "primary", "mask_path": mask}
    restored = _rgb(run_job(harness, "restored.png", [primary], model_path=harness.noise))
    assert np.abs(restored - (source + alpha[..., None] * (whole - source))).max() <= 1.0


def _region_of(harness: Harness, picture: np.ndarray) -> np.ndarray:
    return picture[30:222, 40:232]


@pytest.mark.parametrize("step", ["noise", "sharpen", "dehalo", "lowlight"])
def test_the_preview_patch_shows_a_masked_step_inside_its_area_only(harness, step):
    if step in ("dehalo", "sharpen"):
        harness.image = _edgy_photo(harness.tmp / "edgy.png")
    stage = _stage(harness, step)
    source = _rgb(harness.image)
    alpha = _ramp(*source.shape[:2])
    mask = _save_mask(harness.tmp / "mask.png", alpha)
    region = {"x": 20, "y": 10, "width": 160, "height": 120}
    box = (slice(10, 130), slice(20, 180))
    messages = harness.run([stage], region=region)
    plain = _png(_done(messages)[0]).astype(np.float32)
    messages = harness.run([{**stage, "mask_path": mask}], region=region)
    states = [m["data"]["state"] for m in messages if m["type"] == "patch_stage"]
    assert "skipped" not in states, messages
    shown = _png(_done(messages)[0]).astype(np.float32)
    crop = source[box]
    area = alpha[box][..., None]
    assert np.abs(plain - crop).max() > 4, step
    assert np.abs(shown - (crop + area * (plain - crop))).max() <= 1.0, step
    assert np.abs(shown - crop)[np.broadcast_to(area == 0, shown.shape)].max() == 0.0


def test_the_preview_patch_mixes_a_strength_and_a_new_mask_is_a_new_picture(harness):
    source = _rgb(harness.image)
    height, width = source.shape[:2]
    left = _save_mask(harness.tmp / "left.png", 1.0 - _ramp(height, width))
    right = _save_mask(harness.tmp / "right.png", _ramp(height, width))
    noise = _fix(harness.noise)
    region = {"x": 40, "y": 30, "width": 192, "height": 192}
    whole = _png(_done(harness.run([noise], region=region))[0]).astype(np.float32)
    crop = _region_of(harness, source)
    alpha = _region_of(harness, _ramp(height, width))[..., None]
    light = {**noise, "params": {"strength": 0.4}, "mask_path": right}
    shown = _png(_done(harness.run([light], region=region))[0]).astype(np.float32)
    assert np.abs(shown - (crop + alpha * 0.4 * (whole - crop))).max() <= 1.0
    loads = harness.loads
    again = harness.run([light], region=region)
    assert harness.loads == loads
    assert [m["data"]["cached"] for m in _done(again)] == [True]
    other = _png(_done(harness.run([{**light, "mask_path": left}], region=region))[0]).astype(
        np.float32
    )
    assert not np.array_equal(other, shown)
    assert np.abs(other - (crop + (1 - alpha) * 0.4 * (whole - crop))).max() <= 1.0


def test_a_masked_step_after_the_upscaler_is_cut_to_the_region_at_the_output_size(harness):
    harness.image = _edgy_photo(harness.tmp / "edgy.png")
    source = _rgb(harness.image)
    height, width = source.shape[:2]
    alpha = _ramp(height, width, 0.1, 0.35)
    mask = _save_mask(harness.tmp / "mask.png", alpha)
    upscale = {
        "kind": "upscale",
        "role": "primary",
        "model_id": "test-upscale",
        "model_path": harness.up2,
    }
    sharpen = {"kind": "sharpen", "step": "sharpen", "params": {"strength": 1.0}}
    region = {"x": 10, "y": 10, "width": 120, "height": 100}
    plain = harness.run([upscale, sharpen], region=region, output_scale=2)
    masked = harness.run([upscale, {**sharpen, "mask_path": mask}], region=region, output_scale=2)
    before, after = _png(_done(plain)[1]).astype(np.float32), _png(_done(masked)[1])
    first = _png(_done(masked)[0]).astype(np.float32)
    assert after.shape == before.shape == (200, 240, 3)
    # Where the mask is empty the picture is the upscaler's result; where full, the sharpened one.
    wide = np.kron(alpha[10:110, 10:130], np.ones((2, 2), np.float32))
    empty = np.broadcast_to((wide < 0.02)[..., None], after.shape)
    full = np.broadcast_to((wide > 0.98)[..., None], after.shape)
    assert empty.any() and full.any()
    assert np.abs(after.astype(np.float32) - first)[empty].max() <= 1.0
    assert np.abs(after.astype(np.float32) - before)[full].max() <= 1.0
