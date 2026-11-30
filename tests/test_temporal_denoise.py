"""The `temporal_denoise` video step: registry entry, the filter, the stage and its place in the job."""

from __future__ import annotations

import threading
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import cv2
import numpy as np
import pytest

from localsr.core.steps import STEPS_BY_ID, parameter_for
from localsr.core.temporal_denoise import (
    MAX_RADIUS,
    radius_for,
    share_for,
    temporal_denoise_frames,
)
from localsr.core.video_chain import VIDEO_STEP_HANDLERS, StreamFrame, VideoStepContext
from localsr.core.video_io import TimedVideoFrame, decode_timed_frames
from localsr.core.video_pipeline import VideoFixStage, VideoJobConfig

FPS = 12


def scene(height=96, width=128, seed=3):
    """A smooth, detailed still in the middle of the range (no clipping when noise is added)."""
    rng = np.random.default_rng(seed)
    fine = cv2.GaussianBlur(rng.random((height, width), dtype=np.float32), (0, 0), 1.2)
    coarse = cv2.GaussianBlur(rng.random((height, width), dtype=np.float32), (0, 0), 6)
    grey = 0.5 * (fine - fine.mean()) / fine.std() + (coarse - coarse.mean()) / coarse.std()
    grey = (grey - grey.min()) / (grey.max() - grey.min())
    return np.clip(np.rint(70 + 110 * grey[..., None] + np.array([0, 6, 12])), 0, 255).astype(
        np.uint8
    )


def with_noise(clean, sigma, seed):
    rng = np.random.default_rng(seed)
    noisy = clean.astype(np.float32) + rng.normal(0, sigma, clean.shape).astype(np.float32)
    return np.clip(np.rint(noisy), 0, 255).astype(np.uint8)


def error(frames, clean_frames):
    return float(
        np.mean(
            [(a.astype(np.float32) - b) ** 2 for a, b in zip(frames, clean_frames, strict=True)]
        )
    )


def flicker(frames):
    """Mean squared change from one frame to the next."""
    return float(
        np.mean([(a.astype(np.float32) - b) ** 2 for a, b in zip(frames[1:], frames, strict=False)])
    )


def denoised(frames, strength):
    pairs = temporal_denoise_frames(((i, f) for i, f in enumerate(frames)), strength=strength)
    return [rgb for _, rgb in pairs]


def test_temporal_denoise_is_a_video_only_step_before_the_fixes():
    step = STEPS_BY_ID["temporal_denoise"]
    assert step.media == ("video",)
    assert step.phase == "cleanup" and step.in_image_pipeline
    assert not step.needs_model and not step.dev_only and not step.is_fix_stage
    assert step.required_feature == "video_temporal_denoise"
    assert step.order > STEPS_BY_ID["remove_background"].order
    strength = parameter_for("temporal_denoise", "strength")
    assert (strength.kind, strength.minimum, strength.maximum, strength.default) == (
        "int",
        0,
        100,
        75,
    )
    assert "temporal_denoise" in VIDEO_STEP_HANDLERS


def test_the_worker_takes_it_for_video_before_the_main_model_and_refuses_photos():
    from localsr.core.pipeline import resolve_image_pipeline

    upscale = {"kind": "upscale", "role": "primary", "model_id": "up", "model_path": "/m/up"}
    stage = {"kind": "temporal_denoise", "step": "temporal_denoise", "params": {"strength": 70}}
    pipeline = resolve_image_pipeline(
        raw_stages=[stage, upscale], model_path="/m/up", output_scale=2, media="video"
    )
    assert [s.step_id for s in pipeline.stages] == ["temporal_denoise", "upscale"]
    assert pipeline.preprocess_stages[0].params == {"strength": 70}
    with pytest.raises(ValueError, match="does not run on image"):
        resolve_image_pipeline(raw_stages=[stage, upscale], model_path="/m/up", output_scale=2)
    with pytest.raises(ValueError, match=r"strength.*<= 100"):
        resolve_image_pipeline(
            raw_stages=[{**stage, "params": {"strength": 101}}, upscale],
            model_path="/m/up",
            output_scale=2,
            media="video",
        )


def test_strength_sets_the_frames_used_and_how_much_the_outer_ones_count():
    assert [radius_for(s) for s in (0, 1, 25, 26, 50, 75, 100)] == [0, 1, 1, 2, 2, 3, 4]
    assert radius_for(100) == MAX_RADIUS
    assert [share_for(50, d) for d in (1, 2, 3)] == [1.0, 1.0, 0.0]
    assert share_for(30, 2) == pytest.approx(0.2)
    assert share_for(10, 1) == pytest.approx(0.4)


def test_noise_on_a_still_scene_drops_and_the_frames_stop_flickering():
    clean = scene()
    noisy = [with_noise(clean, 12, seed) for seed in range(10)]
    reference = [clean] * 10
    out = denoised(noisy, 50)
    # Five frames in the middle average to about a fifth of the noise power (here 7 dB).
    middle = slice(2, 8)
    gain = 10 * np.log10(
        error(noisy[middle], reference[middle]) / error(out[middle], reference[middle])
    )
    assert gain > 5.5, gain
    assert flicker(out[middle]) < flicker(noisy[middle]) / 3
    # Strength 100 uses nine frames and removes more.
    stronger = denoised(noisy, 100)
    assert error(stronger[middle], reference[middle]) < error(out[middle], reference[middle])


def test_strength_zero_hands_every_frame_back_untouched():
    frames = [with_noise(scene(), 10, seed) for seed in range(4)]
    out = denoised(frames, 0)
    assert all(a is b for a, b in zip(out, frames, strict=True))


def test_keys_come_back_in_order_for_any_clip_length():
    for count in (1, 2, 3, 7):
        frames = [with_noise(scene(48, 64), 8, seed) for seed in range(count)]
        pairs = list(
            temporal_denoise_frames(((f"k{i}", f) for i, f in enumerate(frames)), strength=75)
        )
        assert [key for key, _ in pairs] == [f"k{i}" for i in range(count)]
        assert all(rgb.shape == frames[0].shape and rgb.dtype == np.uint8 for _, rgb in pairs)


def moving_square(index, size=96):
    """A textured scene with a bright square that moves 6 px right per frame."""
    frame = scene(size, size + 32).copy()
    left = 10 + 6 * index
    frame[30:62, left : left + 32] = [235, 60, 40]
    return frame


def test_a_moving_object_is_followed_not_smeared():
    clean = [moving_square(i) for i in range(9)]
    noisy = [with_noise(f, 10, 50 + i) for i, f in enumerate(clean)]
    out = denoised(noisy, 50)
    middle = slice(2, 7)
    # Inside the square's own area the result is as close to the truth as the noisy frame is,
    # or closer: averaging straight over the frames would smear its edges by 12 px.
    rows = slice(30, 62)
    inside = lambda frames: [f[rows] for f in frames]  # noqa: E731
    assert error(inside(out[middle]), inside(clean[middle])) < error(
        inside(noisy[middle]), inside(clean[middle])
    )
    # A plain average of the five frames is much worse there than the filter.
    plain = [np.mean(noisy[i - 2 : i + 3], axis=0) for i in range(2, 7)]
    assert (
        error(inside(out[middle]), inside(clean[middle]))
        < error(inside(plain), inside(clean[middle])) / 2
    )


def test_a_cut_is_never_averaged_across():
    first = scene(seed=11)
    second = 255 - scene(seed=12)
    frames = [with_noise(first, 8, i) for i in range(5)] + [
        with_noise(second, 8, 9 + i) for i in range(5)
    ]
    out = denoised(frames, 75)
    # The frame right after the cut stays near its own shot: nothing of the first scene.
    assert error([out[5]], [second]) < error([out[5]], [first]) / 20
    assert error([out[4]], [first]) < error([out[4]], [second]) / 20


def test_a_new_frame_size_starts_a_new_shot():
    small = [with_noise(scene(48, 64), 8, i) for i in range(3)]
    large = [with_noise(scene(64, 96), 8, 10 + i) for i in range(3)]
    out = denoised(small + large, 50)
    assert [f.shape for f in out] == [f.shape for f in small + large]


def test_frames_deeper_than_8_bit_are_refused_not_misread():
    deep = scene().astype(np.uint16) * 257
    with pytest.raises(ValueError, match="8-bit"):
        denoised([deep, deep], 50)


def test_a_clean_clip_is_left_alone():
    clean = scene()
    frames = [clean.copy() for _ in range(6)]
    out = denoised(frames, 100)
    assert all(np.abs(o.astype(np.int16) - clean).max() <= 1 for o in out)


def test_the_stage_cancels_between_frames():
    cancel = threading.Event()

    def check():
        if cancel.is_set():
            raise InterruptedError("video job cancelled")

    shared = SimpleNamespace(check_cancelled=check)
    stage = VideoFixStage("", None, step_id="temporal_denoise", params={"strength": 50})
    handler = VIDEO_STEP_HANDLERS["temporal_denoise"](
        stage, VideoStepContext(shared, 0, False, False)
    )
    frames = [
        StreamFrame(
            TimedVideoFrame(
                i,
                with_noise(scene(48, 64), 8, i),
                Fraction(i, FPS),
                Fraction(1, FPS),
                Fraction(1, FPS),
            )
        )
        for i in range(6)
    ]
    stream = handler(iter(frames))
    assert next(stream).frame.index == 0
    cancel.set()
    with pytest.raises(InterruptedError):
        next(stream)


def _write_clip(path: Path, frames: list[np.ndarray]) -> None:
    with av.open(str(path), mode="w", format="matroska") as container:
        stream = container.add_stream("ffv1", rate=FPS)
        stream.height, stream.width = frames[0].shape[:2]
        stream.pix_fmt = "yuv444p"
        for rgb in frames:
            for packet in stream.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


class _NoModels:
    def load(self, *_args):
        raise AssertionError("no model is loaded for a model-less step")

    def release(self):
        pass


def test_a_video_job_runs_it_before_added_frames_and_keeps_every_frame(tmp_path):
    from localsr.core.inference import InferenceEngine
    from localsr.core.video_pipeline import run_video_job

    clean = scene(64, 96)
    noisy = [with_noise(clean, 12, i) for i in range(8)]
    source = tmp_path / "in.mkv"
    _write_clip(source, noisy)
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
        preprocess_stages=(
            VideoFixStage("", None, step_id="temporal_denoise", params={"strength": 50}),
        ),
    )
    result = run_video_job(config, InferenceEngine(_NoModels()), threading.Event())
    assert result.frames_processed == 8
    written = [f.rgb for f in decode_timed_frames(str(tmp_path / "out.mkv"))]
    assert len(written) == 8
    decoded_in = [f.rgb for f in decode_timed_frames(str(source))]
    middle = slice(2, 6)
    assert error(written[middle], [clean] * 4) < error(decoded_in[middle], [clean] * 4) / 3


def test_hdr_preservation_refuses_it(tmp_path, monkeypatch):
    from dataclasses import replace

    from localsr.core import video_pipeline
    from localsr.core.video_pipeline import run_video_job

    source = tmp_path / "in.mkv"
    _write_clip(source, [scene(32, 32)] * 2)
    real_probe = video_pipeline.probe_video
    monkeypatch.setattr(
        video_pipeline, "probe_video", lambda path: replace(real_probe(path), hdr_format="PQ")
    )
    monkeypatch.setattr(video_pipeline, "validate_hdr_encoder", lambda *args: None)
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
        preprocess_stages=(
            VideoFixStage("", None, step_id="temporal_denoise", params={"strength": 50}),
        ),
    )
    with pytest.raises(ValueError, match="Temporal denoise is not yet supported with HDR"):
        run_video_job(config, SimpleNamespace(), threading.Event())  # type: ignore[arg-type]
