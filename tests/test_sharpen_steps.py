"""The model-less `dehalo` and `sharpen` steps: registry, algorithms against synthetic pictures
with a known ground truth, photo jobs, the video frame filter and the video chain."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import torch
from PIL import Image
from test_grain_step import _pixels, _run, _upscale
from test_video_chain import _make_clip, _make_hdr_clip

from localsr.core import dehalo as dehalo_module
from localsr.core import natural_sharpen as sharpen_module
from localsr.core.inference import InferenceEngine
from localsr.core.luma_ops import chw_to_hwc, hwc_to_chw, luma, noise_sigma
from localsr.core.sharpen_steps import SHARPENING_STEPS, FrameFilter, run_on_tensor
from localsr.core.steps import (
    LIMITS,
    PHASES,
    REQUIRED_STEP_FEATURES,
    STEP_STAGE_IDS,
    STEPS_BY_ID,
    parameter_for,
    resolved_step_params,
    validate_step_params,
)
from localsr.core.video_io import VideoStageError, decode_timed_frames
from localsr.core.video_pipeline import VideoFixStage, VideoJobConfig, run_video_job
from localsr.worker.server import WorkerServer


def scene(height: int = 160, width: int = 224, seed: int = 0) -> np.ndarray:
    """Flat regions with clean edges, a circle, stripes, a thin line on flat ground and a patch of
    fine texture, softened by the blur of an ordinary lens: a stand-in for a sharp photo."""
    rng = np.random.default_rng(seed)
    image = np.full((height, width, 3), 0.45, np.float32)
    image[:, : width // 3] = (0.15, 0.2, 0.3)
    image[20:90, 30:110] = (0.85, 0.8, 0.7)
    image[100:150, 120:200] = (0.1, 0.1, 0.12)
    cv2.circle(image, (160, 55), 28, (0.9, 0.35, 0.3), -1)
    for x in range(20, 100, 8):
        image[110:150, x : x + 3] = 0.8
    image[8:10, 20:200] = 0.95
    texture = cv2.GaussianBlur(rng.standard_normal((height, width)).astype(np.float32), (0, 0), 1.2)
    image[95:150, 5:60] += 0.03 * texture[95:150, 5:60, None]
    return np.clip(cv2.GaussianBlur(image, (0, 0), 0.7), 0.0, 1.0)


def unsharp(image: np.ndarray, sigma: float, amount: float) -> np.ndarray:
    blurred = cv2.GaussianBlur(image, (0, 0), sigma)
    return np.clip(image + amount * (image - blurred), 0.0, 1.0)


def psnr(first: np.ndarray, second: np.ndarray) -> float:
    return float(10 * np.log10(1.0 / np.mean((first - second) ** 2)))


def ssim(first: np.ndarray, second: np.ndarray) -> float:
    c1, c2 = 0.01**2, 0.03**2
    values = []
    for channel in range(3):
        a, b = first[..., channel], second[..., channel]

        def blur(plane: np.ndarray) -> np.ndarray:
            return cv2.GaussianBlur(plane, (11, 11), 1.5)

        mean_a, mean_b = blur(a), blur(b)
        var_a, var_b = blur(a * a) - mean_a**2, blur(b * b) - mean_b**2
        covariance = blur(a * b) - mean_a * mean_b
        values.append(
            np.mean(
                ((2 * mean_a * mean_b + c1) * (2 * covariance + c2))
                / ((mean_a**2 + mean_b**2 + c1) * (var_a + var_b + c2))
            )
        )
    return float(np.mean(values))


def overshoot(result: np.ndarray, truth: np.ndarray, radius: int = 2) -> float:
    """The mean amount by which the result leaves the truth's range within ``radius`` pixels."""
    kernel = np.ones((2 * radius + 1, 2 * radius + 1), np.uint8)
    plane, reference = luma(result), luma(truth)
    high, low = cv2.dilate(reference, kernel), cv2.erode(reference, kernel)
    return float(np.mean(np.maximum(plane - high, 0) + np.maximum(low - plane, 0)))


# --- registry ------------------------------------------------------------------------------


def test_dehalo_and_natural_sharpen_are_modelless_steps_after_the_main_model():
    assert SHARPENING_STEPS == ("dehalo", "sharpen")
    for step_id, label, feature in [
        ("dehalo", "Dehalo", "image_dehalo"),
        ("sharpen", "Natural sharpen", "image_sharpen"),
    ]:
        step = STEPS_BY_ID[step_id]
        assert step.media == ("image", "video")
        assert step.phase == "grade" and PHASES.index(step.phase) > PHASES.index("face")
        assert step.in_image_pipeline and not step.is_fix_stage and not step.needs_model
        assert not step.dev_only and step.supports_mask and not step.requires_mask
        assert step.model_task is None and step.label == label
        assert step.required_feature == feature and feature in REQUIRED_STEP_FEATURES
        assert step_id in STEP_STAGE_IDS
    # Dehalo first, Natural sharpen after it, Film grain (a developer step) last.
    orders = [STEPS_BY_ID[step_id].order for step_id in ("dehalo", "sharpen", "grain")]
    assert orders == sorted(orders) and len(set(orders)) == 3
    assert LIMITS.max_step_stages == len(STEP_STAGE_IDS)


def test_strength_is_the_one_parameter_of_each_step():
    for step_id, default in [("dehalo", 1.0), ("sharpen", 0.5)]:
        strength = parameter_for(step_id, "strength")
        assert (strength.kind, strength.minimum, strength.maximum) == ("number", 0.0, 1.0)
        assert strength.default == default
        assert [param.name for param in STEPS_BY_ID[step_id].parameters] == ["strength"]
        assert resolved_step_params(step_id, {}) == {"strength": default}
        assert validate_step_params(STEPS_BY_ID[step_id], {"strength": 0.25}) == {"strength": 0.25}
        for bad in (-0.1, 1.1, "1", float("nan")):
            with pytest.raises(ValueError, match="strength"):
                validate_step_params(STEPS_BY_ID[step_id], {"strength": bad})
        with pytest.raises(ValueError, match="Unknown parameter"):
            validate_step_params(STEPS_BY_ID[step_id], {"radius": 2})


def test_the_engine_lists_both_features_without_the_developer_flag(monkeypatch):
    from localsr.worker.server import _engine_features

    monkeypatch.delenv("LOCALSR_DEV_STEPS", raising=False)
    features = _engine_features([])
    assert {"image_dehalo", "image_sharpen"} <= set(features)


# --- dehalo --------------------------------------------------------------------------------


def test_dehalo_takes_the_halos_off_and_gets_closer_to_the_clean_picture():
    clean = scene()
    haloed = unsharp(clean, 2.0, 1.2)
    cleaned = dehalo_module.dehalo(haloed, radius=2.0)
    assert psnr(cleaned, clean) > psnr(haloed, clean) + 1.0
    assert ssim(cleaned, clean) > ssim(haloed, clean)
    assert overshoot(cleaned, clean) < 0.7 * overshoot(haloed, clean)


def test_dehalo_leaves_a_picture_without_halos_nearly_as_it_is():
    clean = scene()
    cleaned = dehalo_module.dehalo(clean, radius=2.0)
    assert psnr(cleaned, clean) > 40.0
    # The thin bright line on flat ground and the texture patch keep their contrast.
    assert abs(float(cleaned[8:10, 40:180].mean()) - float(clean[8:10, 40:180].mean())) < 0.04
    texture = (slice(120, 148), slice(8, 58))
    assert float(cleaned[texture].std()) > 0.9 * float(clean[texture].std())
    # A flat picture and a smooth ramp are not touched at all.
    flat = np.full((32, 48, 3), 0.4, np.float32)
    ramp = np.tile(np.linspace(0.1, 0.9, 48, dtype=np.float32)[None, :, None], (32, 1, 3))
    np.testing.assert_allclose(dehalo_module.dehalo(flat), flat, atol=1e-6)
    np.testing.assert_allclose(dehalo_module.dehalo(ramp), ramp, atol=1e-6)


def test_dehalo_changes_the_brightness_and_keeps_the_colour():
    haloed = unsharp(scene(), 2.0, 1.2)
    cleaned = dehalo_module.dehalo(haloed, radius=2.0)
    difference = cleaned - haloed
    changed = np.abs(difference).max(axis=2) > 1e-3
    assert changed.any()
    # The same amount is added to the three channels wherever none reached 0 or 1.
    inside = changed & (cleaned.min(axis=2) > 0.001) & (cleaned.max(axis=2) < 0.999)
    spread = difference[inside].max(axis=1) - difference[inside].min(axis=1)
    assert float(spread.max()) < 1e-4


def test_dehalo_of_a_crop_with_the_reach_as_margin_equals_the_whole_picture():
    haloed = unsharp(scene(), 2.0, 1.2)
    whole = dehalo_module.dehalo(haloed, radius=2.0)
    margin = dehalo_module.reach(2.0)
    top, bottom, left, right = 40, 110, 50, 150
    crop = dehalo_module.dehalo(
        haloed[top - margin : bottom + margin, left - margin : right + margin], radius=2.0
    )
    np.testing.assert_allclose(
        crop[margin:-margin, margin:-margin], whole[top:bottom, left:right], atol=1e-5
    )


# --- natural sharpen -----------------------------------------------------------------------


def test_natural_sharpen_makes_a_soft_picture_closer_to_the_sharp_one_without_halos():
    sharp = scene()
    soft = cv2.GaussianBlur(sharp, (0, 0), 1.4)
    result = sharpen_module.natural_sharpen(soft, radius=1.4, amount=1.5)
    assert psnr(result, sharp) > psnr(soft, sharp) + 1.5
    assert ssim(result, sharp) > ssim(soft, sharp) + 0.01
    # Unsharp masking of the same strength draws a rim beside every edge; this does not.
    plain = unsharp(soft, 1.4, 1.5)
    assert overshoot(result, sharp) < 0.5 * overshoot(plain, sharp)


def test_natural_sharpen_does_not_lift_the_noise():
    sharp = scene()
    rng = np.random.default_rng(3)
    soft = cv2.GaussianBlur(sharp, (0, 0), 1.4)
    noisy = np.clip(soft + rng.normal(0, 0.01, soft.shape).astype(np.float32), 0, 1)
    result = sharpen_module.natural_sharpen(noisy, radius=1.4, amount=1.5)
    flat = (slice(30, 80), slice(3, 25))

    def spread(picture: np.ndarray) -> float:
        return float(luma(picture)[flat].std())

    assert spread(result) < 1.15 * spread(noisy)
    assert psnr(result, sharp) > psnr(noisy, sharp)
    # Plain unsharp masking multiplies the noise in the same flat patch.
    assert spread(unsharp(noisy, 1.4, 1.5)) > 1.4 * spread(noisy)
    assert noise_sigma(luma(noisy)) == pytest.approx(0.01, rel=0.35)


def test_natural_sharpen_at_amount_zero_and_on_flat_pictures_changes_nothing():
    soft = cv2.GaussianBlur(scene(), (0, 0), 1.4)
    np.testing.assert_allclose(
        sharpen_module.natural_sharpen(soft, radius=1.4, amount=0.0), soft, atol=1e-6
    )
    flat = np.full((24, 40, 3), 0.3, np.float32)
    np.testing.assert_allclose(sharpen_module.natural_sharpen(flat), flat, atol=1e-6)


def test_natural_sharpen_keeps_the_colour_and_a_crop_equals_the_whole_picture():
    soft = cv2.GaussianBlur(scene(), (0, 0), 1.4)
    noise = noise_sigma(luma(soft))
    whole = sharpen_module.natural_sharpen(soft, radius=1.4, amount=1.5, noise=noise)
    margin = sharpen_module.reach(1.4)
    top, bottom, left, right = 40, 110, 50, 150
    crop = sharpen_module.natural_sharpen(
        soft[top - margin : bottom + margin, left - margin : right + margin],
        radius=1.4,
        amount=1.5,
        noise=noise,
    )
    np.testing.assert_allclose(
        crop[margin:-margin, margin:-margin], whole[top:bottom, left:right], atol=1e-5
    )
    difference = whole - soft
    inside = (np.abs(difference).max(axis=2) > 1e-3) & (whole.min(axis=2) > 0.001)
    inside &= whole.max(axis=2) < 0.999
    assert float((difference[inside].max(axis=1) - difference[inside].min(axis=1)).max()) < 1e-4


def test_the_default_radii_follow_the_size_of_the_picture_and_the_enlargement():
    assert sharpen_module.default_radius(100, 100) == 1.0
    assert sharpen_module.default_radius(1920, 1080) == 1.0
    assert sharpen_module.default_radius(7000, 4000) == pytest.approx(2.0)
    assert sharpen_module.default_radius(60000, 4000) == sharpen_module.MAX_RADIUS
    # The halo width follows how many times the picture was enlarged, not its size.
    assert dehalo_module.default_radius() == 1.5
    assert dehalo_module.default_radius(2) == 1.7
    assert dehalo_module.default_radius(4) == pytest.approx(3.4)
    assert dehalo_module.default_radius(100) == dehalo_module.MAX_RADIUS


# --- tensors and photo jobs ----------------------------------------------------------------


@pytest.mark.parametrize("step_id", SHARPENING_STEPS)
def test_a_step_keeps_the_shape_and_the_channel_count_of_the_tensor(step_id):
    picture = hwc_to_chw(unsharp(scene(), 2.0, 1.0))
    result = run_on_tensor(step_id, picture)
    assert result.shape == picture.shape and result.dtype == torch.float32
    grey = picture[:1]
    assert run_on_tensor(step_id, grey).shape == grey.shape
    assert torch.equal(
        run_on_tensor(step_id, hwc_to_chw(np.repeat(chw_to_hwc(grey)[..., :1], 3, axis=2)))[0],
        run_on_tensor(step_id, grey)[0],
    )
    with pytest.raises(ValueError, match="not a sharpening step"):
        run_on_tensor("blur", picture)


def _stage(step_id: str, **params) -> dict:
    return {"kind": step_id, "step": step_id, "params": params}


@pytest.mark.parametrize("step_id", SHARPENING_STEPS)
def test_a_photo_job_runs_the_step_after_the_upscaler_and_strength_zero_is_the_identity(
    tmp_path, step_id, monkeypatch
):
    from localsr.worker import image_job

    monkeypatch.delenv("LOCALSR_DEV_STEPS", raising=False)
    # A small picture with halos and soft edges, so that both steps have something to do.
    small = cv2.resize(unsharp(scene(), 2.0, 1.5), (32, 24), interpolation=cv2.INTER_AREA)
    Image.fromarray(np.rint(small * 255).astype(np.uint8)).save(tmp_path / "input.png")
    plain = _run(tmp_path, "plain", [_upscale(tmp_path)])
    zero = _run(tmp_path, "zero", [_upscale(tmp_path), _stage(step_id, strength=0)])
    full = _run(tmp_path, "full", [_upscale(tmp_path), _stage(step_id, strength=1)])
    half = _run(tmp_path, "half", [_upscale(tmp_path), _stage(step_id, strength=0.5)])
    assert zero == plain
    assert full != plain
    plain_pixels, full_pixels, half_pixels = (_pixels(raw, tmp_path) for raw in (plain, full, half))
    assert full_pixels.shape == plain_pixels.shape == (48, 64, 3)
    # The half-strength result lies between the input and the whole effect.
    whole = np.abs(full_pixels - plain_pixels).sum()
    assert 0 < np.abs(half_pixels - plain_pixels).sum() < whole

    def untouched(*_args):
        raise AssertionError("a job without the step ran its handler")

    monkeypatch.setitem(image_job.IMAGE_STEP_HANDLERS, step_id, untouched)
    assert _run(tmp_path, "without", [_upscale(tmp_path)]) == plain


def test_a_photo_job_at_the_same_size_runs_the_steps_alone_in_registry_order(tmp_path, monkeypatch):
    from localsr.core.pipeline import resolve_image_pipeline
    from localsr.worker import image_job

    stages = [_stage("sharpen", strength=1), _stage("dehalo")]
    pipeline = resolve_image_pipeline(raw_stages=stages, model_path="", output_scale=1)
    assert [stage.step_id for stage in pipeline.stages] == ["dehalo", "sharpen"]
    calls = []

    def observed(step_id, *args, **kwargs):
        calls.append(step_id)
        return run_on_tensor(step_id, *args, **kwargs)

    monkeypatch.setattr(image_job, "run_sharpening_step", observed)
    result = _run(tmp_path, "same-size", stages, output_scale=1)
    assert calls == ["dehalo", "sharpen"]
    assert _pixels(result, tmp_path).shape == (12, 16, 3)


def test_a_step_may_run_only_once_and_takes_a_mask_as_its_area(tmp_path):
    from localsr.core.pipeline import parse_pipeline_stages

    with pytest.raises(ValueError, match="only once"):
        parse_pipeline_stages([_upscale(tmp_path), _stage("sharpen"), _stage("sharpen")])
    masked = {**_stage("dehalo"), "mask_path": str(tmp_path / "mask.png")}
    stages = parse_pipeline_stages([_upscale(tmp_path), masked])
    assert stages[-1].mask_path == str(tmp_path / "mask.png")


def test_the_steps_run_after_the_main_model_and_the_face_stage_and_never_before_it(tmp_path):
    from localsr.core.pipeline import parse_pipeline_stages

    face = {
        "kind": "face_restore",
        "model_id": "face",
        "model_path": str(tmp_path / "face.pth"),
        "execution": "fused-with-upscale",
    }
    stages = parse_pipeline_stages(
        [_upscale(tmp_path), face, _stage("dehalo"), _stage("sharpen", strength=0.4)]
    )
    assert [stage.step_id for stage in stages] == [
        "upscale",
        "face_restore",
        "dehalo",
        "sharpen",
    ]
    with pytest.raises(ValueError, match="may precede the primary stage"):
        parse_pipeline_stages([_stage("sharpen"), _upscale(tmp_path)])


# --- video ---------------------------------------------------------------------------------


def _frames(count: int = 6, seed: int = 0) -> list[np.ndarray]:
    """The same picture with fresh sensor noise on every frame, as 8-bit frames."""
    base = cv2.GaussianBlur(scene(96, 128), (0, 0), 1.2)
    rng = np.random.default_rng(seed)
    return [
        np.rint(np.clip(base + rng.normal(0, 0.008, base.shape), 0, 1) * 255).astype(np.uint8)
        for _ in range(count)
    ]


@pytest.mark.parametrize("step_id", SHARPENING_STEPS)
def test_the_frame_filter_keeps_the_depth_and_strength_zero_is_the_identity(step_id):
    frame = _frames(1)[0]
    assert FrameFilter(step_id, {"strength": 0}).__call__(frame) is frame
    result = FrameFilter(step_id, {"strength": 1.0})(frame)
    assert result.dtype == np.uint8 and result.shape == frame.shape
    assert not np.array_equal(result, frame)
    as_float = FrameFilter(step_id, {"strength": 1.0})(frame.astype(np.float32) / 255.0)
    assert as_float.dtype == np.float32 and 0.0 <= as_float.min() and as_float.max() <= 1.0
    assert np.abs(as_float - result.astype(np.float32) / 255.0).max() < 1.5 / 255.0
    with pytest.raises(ValueError, match="not a sharpening step"):
        FrameFilter("blur", {})


@pytest.mark.parametrize("step_id", SHARPENING_STEPS)
def test_a_video_frame_filter_is_deterministic_and_does_not_add_flicker(step_id):
    frames = _frames()

    def run():
        filter_frame = FrameFilter(step_id, {"strength": 1.0})
        return [filter_frame(frame) for frame in frames]

    first, again = run(), run()
    assert all(np.array_equal(a, b) for a, b in zip(first, again, strict=True))

    # One filter for the whole clip: a still scene with fresh noise changes from frame to frame
    # by no more than it did before (the noise figure moves slowly, nothing else is temporal).
    def flicker(clip: list[np.ndarray]) -> float:
        return float(
            np.mean(
                [
                    np.abs(a.astype(np.float32) - b.astype(np.float32)).mean()
                    for a, b in zip(clip, clip[1:], strict=False)
                ]
            )
        )

    assert flicker(first) < 1.25 * flicker(frames)


def test_the_noise_figure_of_a_video_moves_slowly():
    frames = _frames(8)
    chain = FrameFilter("sharpen", {"strength": 1.0})
    levels = []
    for frame in frames:
        chain(frame)
        levels.append(chain._noise)
    assert all(level is not None for level in levels)
    assert max(levels) - min(levels) < 0.2 * float(np.mean(levels))


@pytest.mark.parametrize("output_scale", [1, 2])
def test_a_video_job_runs_the_steps_on_every_frame_at_the_final_size(
    tmp_path: Path, output_scale: int, monkeypatch
):
    from dataclasses import replace

    from test_16bit_pipeline import _identity_engine_and_adapter

    from localsr.core import video_chain

    calls = []

    class ObservedFilter(FrameFilter):
        def __call__(self, frame):
            calls.append((self.step_id, self.scale, frame.shape))
            return super().__call__(frame)

    monkeypatch.setattr(video_chain, "FrameFilter", ObservedFilter)
    source = _make_clip(tmp_path / "in.mp4", frames=3, width=64, height=48)
    stages = (
        VideoFixStage("", None, step_id="dehalo", params={"strength": 1.0}),
        VideoFixStage("", None, step_id="sharpen", params={"strength": 0.7}),
    )

    class NoModelAdapter:
        def load(self, path, device, precision):
            raise AssertionError(f"Unexpected model load: {path}")

        def release(self):
            pass

    def run(post: tuple[VideoFixStage, ...]) -> list[np.ndarray]:
        engine = InferenceEngine(NoModelAdapter())
        model_path, info = "", None
        if output_scale == 2:

            class Nearest4x(torch.nn.Module):
                def forward(self, picture):
                    return torch.nn.functional.interpolate(picture, scale_factor=4, mode="nearest")

            engine, adapter, info = _identity_engine_and_adapter()
            info = replace(info, scale=4)
            adapter.load = lambda *_: (Nearest4x(), info)
            model_path = "nearest4x.pth"
        config = VideoJobConfig(
            video_path=str(source),
            model_path=model_path,
            output_video_path=str(tmp_path / f"out-{len(post)}.mkv"),
            model_info=info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=0,
            safe_memory=False,
            container="mkv",
            video_codec="ffv1",
            output_scale=output_scale,
            postprocess_stages=post,
        )
        frames: list[np.ndarray] = []
        result = run_video_job(
            config,
            engine,
            threading.Event(),
            enhanced_frame_cb=lambda _index, _total, rgb: frames.append(rgb.copy()),
        )
        assert result.frames_processed == 3
        return frames

    plain = run(())
    processed = run(stages)
    assert len(processed) == len(plain) == 3
    shape = (48 * output_scale, 64 * output_scale, 3)
    assert calls == [(step, output_scale, shape) for step in ("dehalo", "sharpen")] * 3
    expected = [
        FrameFilter("dehalo", {"strength": 1.0}, output_scale),
        FrameFilter("sharpen", {"strength": 0.7}, output_scale),
    ]
    for before, after in zip(plain, processed, strict=True):
        want = expected[1](expected[0](before))
        np.testing.assert_array_equal(after, want)
        assert after.shape == before.shape
    assert any(not np.array_equal(a, b) for a, b in zip(plain, processed, strict=True))
    assert len(list(decode_timed_frames(str(tmp_path / "out-2.mkv")))) == 3


def test_a_video_job_refuses_the_steps_with_hdr_preservation(tmp_path: Path):
    config = VideoJobConfig(
        video_path=str(_make_hdr_clip(tmp_path / "hdr.mkv")),
        model_path="",
        output_video_path=str(tmp_path / "out.mkv"),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        hdr_mode="preserve",
        postprocess_stages=(VideoFixStage("", None, step_id="dehalo"),),
    )
    with pytest.raises(ValueError, match="Dehalo is not yet supported with HDR preservation"):
        run_video_job(config, SimpleNamespace(), threading.Event())  # type: ignore[arg-type]


def test_the_worker_hands_the_steps_after_the_main_model_to_the_video_job(tmp_path, monkeypatch):
    captured = []

    def run(config, **_kwargs):
        captured.append(config)
        return SimpleNamespace(
            output_path=config.output_video_path,
            frames_processed=1,
            elapsed_seconds=1.0,
            inference_seconds=1.0,
            partial=False,
            kept_seconds=0.0,
            kept_frames=0,
        )

    monkeypatch.setattr("localsr.worker.server.run_video_job", run)
    monkeypatch.setattr("localsr.worker.server.send_message", lambda message: None)
    server = WorkerServer()
    upscale_info = SimpleNamespace(architecture="Dummy", scale=2, in_channels=3, out_channels=3)
    server.model_adapter.inspect = lambda path: upscale_info
    data = {
        "video_path": str(tmp_path / "in.mp4"),
        "model_path": str(tmp_path / "up.pth"),
        "output_video_path": str(tmp_path / "out.mp4"),
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 128,
        "halo": 8,
        "preview_enabled": False,
        "output_scale": 2,
    }
    upscale = {
        "kind": "upscale",
        "role": "primary",
        "model_id": "up",
        "model_path": str(tmp_path / "up.pth"),
    }
    server._run_video_job(
        "with-main-model",
        {**data, "stages": [upscale, _stage("dehalo"), _stage("sharpen", strength=0.3)]},
    )
    config = captured[-1]
    assert [stage.step_id for stage in config.postprocess_stages] == ["dehalo", "sharpen"]
    assert config.postprocess_stages[1].params == {"strength": 0.3}
    assert config.preprocess_stages == ()

    # A job without a main model (Same size) lists its steps with the other stages; the steps
    # that run after the main model still go to the end of the frame chain.
    server._run_video_job(
        "same-size",
        {**data, "model_path": "", "output_scale": 1, "stages": [_stage("sharpen")]},
    )
    config = captured[-1]
    assert [stage.step_id for stage in config.postprocess_stages] == ["sharpen"]
    assert config.preprocess_stages == ()


def test_the_worker_splits_the_finish_steps_from_sdr_to_hdr(tmp_path, monkeypatch):
    captured = []

    def run(config, **_kwargs):
        captured.append(config)
        return SimpleNamespace(
            output_path=config.output_video_path,
            frames_processed=1,
            elapsed_seconds=1.0,
            inference_seconds=1.0,
            partial=False,
            kept_seconds=0.0,
            kept_frames=0,
        )

    monkeypatch.setattr("localsr.worker.server.run_video_job", run)
    monkeypatch.setattr("localsr.worker.server.send_message", lambda message: None)
    server = WorkerServer()
    upscale_info = SimpleNamespace(architecture="Dummy", scale=2, in_channels=3, out_channels=3)
    server.model_adapter.inspect = lambda path: upscale_info
    data = {
        "video_path": str(tmp_path / "in.mp4"),
        "model_path": str(tmp_path / "up.pth"),
        "output_video_path": str(tmp_path / "out.mkv"),
        "container": "mkv",
        "video_codec": "ffv1",
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 128,
        "halo": 8,
        "preview_enabled": False,
        "output_scale": 2,
    }
    upscale = {
        "kind": "upscale",
        "role": "primary",
        "model_id": "up",
        "model_path": str(tmp_path / "up.pth"),
    }
    stages = [
        upscale,
        _stage("dehalo"),
        _stage("sharpen", strength=0.3),
        _stage("grain"),
        _stage("sdr_to_hdr"),
    ]
    server._run_video_job("with-main-model", {**data, "stages": stages})
    config = captured[-1]
    # The finish steps and Film grain stay SDR steps in the frame chain; SDR to HDR is the
    # job's own field.
    assert [stage.step_id for stage in config.postprocess_stages] == ["dehalo", "sharpen", "grain"]
    assert config.sdr_to_hdr is not None
    assert config.preprocess_stages == ()

    # Same size: the same split, with the steps listed beside the other stages.
    server._run_video_job(
        "same-size",
        {
            **data,
            "model_path": "",
            "output_scale": 1,
            "stages": [_stage("sharpen"), _stage("grain"), _stage("sdr_to_hdr")],
        },
    )
    config = captured[-1]
    assert [stage.step_id for stage in config.postprocess_stages] == ["sharpen", "grain"]
    assert config.sdr_to_hdr is not None
    assert config.preprocess_stages == ()


def test_the_video_chain_runs_the_steps_between_the_resize_and_the_frame_report(monkeypatch):
    from localsr.core import video_chain

    calls: list[str] = []
    for name, label in {
        "_resize_and_anchor_stage": "resize",
        "_postprocess_stage": "post",
        "_frame_complete_stage": "complete",
    }.items():
        original = getattr(video_chain, name)

        def recorder(*args, _original=original, _label=label):
            calls.append(
                f"{_label}:{args[0].step_id}" if _label == "post" else _label  # noqa: B023
            )
            return _original(*args)

        monkeypatch.setattr(video_chain, name, recorder)
    ctx = SimpleNamespace(
        colour_index=None,
        config=SimpleNamespace(
            preprocess_stages=(),
            postprocess_stages=(
                VideoFixStage("", None, step_id="sharpen"),
                VideoFixStage("", None, step_id="dehalo"),
            ),
            faces=None,
            deflicker=False,
            slow_motion=False,
        ),
        before_upscale=False,
        interpolation=None,
        skip_primary_sr=True,
        output_scale=1,
        preserve_hdr=False,
        high_depth_sdr=False,
        sdr_to_hdr=None,
        prefetch_fn=lambda frames, _depth: frames,
        release_after_last_fn=lambda frames, *_args: frames,
    )
    video_chain.build_video_stages(ctx)  # type: ignore[arg-type]
    # Registry order, whatever order the host listed them in.
    assert calls == ["resize", "post:dehalo", "post:sharpen", "complete"]


def test_the_video_chain_converts_to_hdr_after_the_finish_steps(monkeypatch):
    from localsr.core import video_chain

    calls: list[str] = []
    for name, label in {
        "_postprocess_stage": "post",
        "_frame_complete_stage": "complete",
        "_dispatch_preprocess_stage": "grain",
        "_sdr_to_hdr_stage": "hdr",
    }.items():
        original = getattr(video_chain, name)

        def recorder(*args, _original=original, _label=label, **kwargs):
            calls.append(_label)
            return _original(*args, **kwargs)

        monkeypatch.setattr(video_chain, name, recorder)
    ctx = SimpleNamespace(
        colour_index=None,
        config=SimpleNamespace(
            preprocess_stages=(),
            postprocess_stages=(
                VideoFixStage("", None, step_id="dehalo"),
                VideoFixStage("", None, step_id="grain", params={"strength": 20}),
            ),
            faces=None,
            deflicker=False,
            slow_motion=False,
        ),
        before_upscale=False,
        interpolation=None,
        skip_primary_sr=True,
        output_scale=1,
        preserve_hdr=False,
        high_depth_sdr=False,
        sdr_to_hdr=lambda rgb: rgb,
        prefetch_fn=lambda frames, _depth: frames,
        release_after_last_fn=lambda frames, *_args: frames,
    )
    video_chain.build_video_stages(ctx)  # type: ignore[arg-type]
    # Dehalo finishes the SDR frames, Film grain follows the added frames and the HDR
    # conversion is after everything else.
    assert calls == ["post", "complete", "grain", "hdr"]


@pytest.mark.parametrize(
    "step_id,requested_scale", [("dehalo", 2), ("sharpen", 2), ("dehalo", None)]
)
def test_photo_finish_uses_the_effective_output_scale(
    tmp_path, monkeypatch, step_id, requested_scale
):
    from dataclasses import replace

    from test_grain_step import _Adapter, _job

    original = _Adapter.inspect
    monkeypatch.setattr(
        _Adapter, "inspect", lambda self, path: replace(original(self, path), scale=4)
    )
    pixels = np.tile(np.array([64, 64, 64, 64, 32, 210, 150, 150, 150, 150], np.uint8), (12, 1))
    Image.fromarray(np.repeat(pixels[..., None], 3, axis=2)).save(tmp_path / "input.png")

    def run(name, post):
        data = _job(tmp_path, name, [_upscale(tmp_path), *post])
        data["output_scale"] = requested_scale
        from test_grain_step import _NearestUpscaler

        server = WorkerServer()
        server.model_adapter = _Adapter()
        server.engine = _NearestUpscaler()
        server._run_job(name, data)
        return np.asarray(Image.open(data["output_path"])).astype(np.int16)

    plain = run("plain", [])
    actual = run("finish", [_stage(step_id, strength=1)])
    scale = requested_scale or 4
    expected = chw_to_hwc(run_on_tensor(step_id, hwc_to_chw(plain.astype(np.float32) / 255), scale))
    np.testing.assert_array_equal(actual, np.rint(expected * 255))


def test_photo_sharpen_ignores_hidden_rgb_at_a_transparent_edge(tmp_path):
    visible = []
    for hidden in (0, 255):
        rgba = np.full((32, 32, 4), 128, dtype=np.uint8)
        rgba[:, :16, :3] = hidden
        rgba[:, :16, 3] = 0
        rgba[:, 16:, 3] = 255
        Image.fromarray(rgba).save(tmp_path / "input.png")
        _run(tmp_path, f"alpha-{hidden}", [_stage("sharpen", strength=1)], output_scale=1)
        output = np.asarray(Image.open(tmp_path / f"alpha-{hidden}.png"))
        np.testing.assert_array_equal(output[..., 3], rgba[..., 3])
        visible.append(output[:, 16:, :3])
    np.testing.assert_array_equal(*visible)


def test_photo_omitted_sharpen_strength_matches_half(tmp_path):
    picture = np.rint(255 * cv2.GaussianBlur(scene(), (0, 0), 1.2)).astype(np.uint8)
    Image.fromarray(picture).save(tmp_path / "input.png")
    default = _pixels(_run(tmp_path, "default", [{"kind": "sharpen"}], output_scale=1), tmp_path)
    half = _pixels(
        _run(tmp_path, "half", [_stage("sharpen", strength=0.5)], output_scale=1), tmp_path
    )
    full = _pixels(
        _run(tmp_path, "full", [_stage("sharpen", strength=1)], output_scale=1), tmp_path
    )
    np.testing.assert_array_equal(default, half)
    assert np.abs(full - default).max() > 1


def test_video_finish_refuses_a_pq_frame_after_sdr(tmp_path):
    from fractions import Fraction

    import av

    from localsr.core.video_io import probe_video

    if not {"libx264", "h264"} <= av.codecs_available:
        pytest.skip("Requires H.264 encode and decode")
    source = tmp_path / "mixed.mkv"
    with av.open(str(source), "w") as container:
        stream = container.add_stream("libx264", rate=12)
        stream.width, stream.height, stream.pix_fmt = 32, 24, "yuv420p10le"
        for index, tags in enumerate(((1, 1, 1), (9, 16, 9))):
            encoder = av.CodecContext.create("libx264", "w")
            encoder.width, encoder.height, encoder.pix_fmt = 32, 24, stream.pix_fmt
            encoder.time_base = Fraction(1, 12)
            encoder.options = {"preset": "ultrafast", "x264-params": "repeat-headers=1"}
            encoder.color_primaries, encoder.color_trc, encoder.colorspace = tags
            encoder.color_range = 1
            frame = av.VideoFrame.from_ndarray(np.full((24, 32, 3), 128, np.uint8), format="rgb24")
            frame = frame.reformat(format=encoder.pix_fmt)
            frame.pts, frame.time_base = index, encoder.time_base
            for packet in encoder.encode(frame) + encoder.encode():
                packet.stream = stream
                container.mux(packet)

    assert probe_video(str(source)).hdr_format == ""
    assert [frame.rgb.dtype for frame in decode_timed_frames(str(source), hdr_mode="preserve")] == [
        np.uint8,
        np.float32,
    ]
    config = VideoJobConfig(
        video_path=str(source),
        model_path="",
        output_video_path=str(tmp_path / "out.mkv"),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        hdr_mode="preserve",
        postprocess_stages=(VideoFixStage("", None, step_id="dehalo"),),
    )
    engine = InferenceEngine(SimpleNamespace())
    with pytest.raises(VideoStageError, match="HDR preservation"):
        run_video_job(config, engine, threading.Event())
    assert not Path(config.output_video_path).exists()
    config.hdr_mode = "tone_map"
    assert run_video_job(config, engine, threading.Event()).frames_processed == 2


def test_linear_rec2020_equal_luminance_colours_have_no_sharpening_edge(tmp_path):
    from test_16bit_pipeline import _encode_png, _wide_rgb_profile
    from test_grain_step import _job

    profile = _wide_rgb_profile(
        primaries=((0.6370, 0.2627, 0), (0.1446, 0.6780, 0.0281), (0.1689, 0.0593, 1.0610))
    )
    rgb = np.zeros((32, 32, 3), dtype=np.uint16)
    rgb[:, :16, 0] = 65535
    rgb[:, 16:, 1] = round(65535 * 0.38746)
    (tmp_path / "input.png").write_bytes(
        _encode_png(rgb, color_type=2, bit_depth=16, icc_profile=profile)
    )
    data = _job(tmp_path, "linear", [_stage("sharpen", strength=1)], output_scale=1)
    data["output_bit_depth"] = 16
    WorkerServer()._run_job("linear", data)
    with Image.open(data["output_path"]) as output:
        assert output.info["icc_profile"] == profile
    bgr = cv2.imread(data["output_path"], cv2.IMREAD_UNCHANGED)
    np.testing.assert_array_equal(bgr[..., ::-1], rgb)


def test_run_on_tensor_skip_mask_leaves_protected_pixels_untouched():
    haloed = unsharp(scene(80, 112), 2.0, 1.2)
    tensor = hwc_to_chw(haloed)
    unmasked = run_on_tensor("dehalo", tensor, 2.0)

    # All-zero mask matches unmasked output.
    zeros = np.zeros((40, 56), dtype=np.float32)
    assert torch.equal(run_on_tensor("dehalo", tensor, 2.0, skip_mask=zeros), unmasked)

    # Half-size mask (as from Text detection at source resolution) is resized and feathered cleanly.
    mask = np.zeros((40, 56), dtype=np.float32)
    mask[10:25, 12:35] = 1.0
    mask = cv2.GaussianBlur(mask, (0, 0), sigmaX=1.5)
    mask[12:23, 14:33] = 1.0
    masked = run_on_tensor("dehalo", tensor, 2.0, skip_mask=mask)

    # Inside mask == 1: identical to input.
    inside = (slice(None), slice(26, 44), slice(30, 64))
    assert torch.equal(masked[inside], tensor[inside])
    assert not torch.equal(unmasked[inside], tensor[inside])

    # Outside mask == 0: identical to unmasked dehalo.
    outside = (slice(None), slice(0, 8), slice(0, 8))
    assert torch.equal(masked[outside], unmasked[outside])

    # Grayscale single-channel tensor also works with skip_mask.
    grey = tensor[:1]
    masked_grey = run_on_tensor("dehalo", grey, 2.0, skip_mask=mask)
    assert masked_grey.shape == grey.shape
    assert torch.equal(masked_grey[inside], grey[inside])
