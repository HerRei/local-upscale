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
    FLOW_CACHE_BUDGET_BYTES,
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


def spy_on_filter(monkeypatch):
    """Record what the filter is given for each frame: (shot, noise level carried in, the shots
    of its neighbours, their distances)."""
    from localsr.core import temporal_denoise

    seen = []
    real = temporal_denoise._denoise_one

    def spy(entry, neighbours, *, strength, noise, check_cancelled):
        seen.append(
            (entry.shot, noise, [n.shot for n, _ in neighbours], [d for _, d in neighbours])
        )
        return real(
            entry, neighbours, strength=strength, noise=noise, check_cancelled=check_cancelled
        )

    monkeypatch.setattr(temporal_denoise, "_denoise_one", spy)
    return seen


def test_a_cut_is_never_averaged_across(monkeypatch):
    seen = spy_on_filter(monkeypatch)
    first = scene(seed=11)
    second = 255 - scene(seed=12)
    frames = [with_noise(first, 8, i) for i in range(5)] + [
        with_noise(second, 8, 9 + i) for i in range(5)
    ]
    out = denoised(frames, 75)
    # The cut is found (this used to pass without the detection ever firing) ...
    assert [shot for shot, *_ in seen] == [0] * 5 + [1] * 5
    # ... no frame is given a neighbour of the other shot ...
    assert all(set(shots) <= {shot} for shot, _noise, shots, _ in seen)
    # ... and the frame right after the cut stays near its own shot: nothing of the first scene.
    assert error([out[5]], [second]) < error([out[5]], [first]) / 20
    assert error([out[4]], [first]) < error([out[4]], [second]) / 20


def test_a_cut_between_scenes_of_one_tonal_range_is_found_and_a_shot_is_not_cut():
    from localsr.core.temporal_denoise import flow_grey, is_cut

    def grey(frame):
        return flow_grey(frame)

    base = scene()
    # Unrelated scenes of the same tonal range differ by only 15 to 21 grey levels on average:
    # the mean difference of video_colour's cut test (90, or 35 with a histogram) never saw them.
    for seed in range(20, 30, 2):
        a, b = with_noise(scene(seed=seed), 8, 1), with_noise(scene(seed=seed + 1), 8, 2)
        assert is_cut(grey(a), grey(b)), seed
    assert is_cut(
        grey(with_noise(scene(seed=11), 8, 1)), grey(with_noise(255 - scene(seed=12), 8, 2))
    )
    # The same shot: noise, a moving object, a pan, a flash and a fade are not cuts.
    assert not is_cut(grey(with_noise(base, 10, 1)), grey(with_noise(base, 10, 2)))
    assert not is_cut(
        grey(with_noise(moving_square(2), 8, 1)), grey(with_noise(moving_square(3), 8, 2))
    )
    assert not is_cut(grey(base), grey(np.roll(base, 6, axis=1)))
    assert not is_cut(
        grey(base), grey(np.clip(base.astype(np.float32) * 1.5, 0, 255).astype(np.uint8))
    )
    assert not is_cut(grey(base), grey((base * 0.5).astype(np.uint8)))
    # A flat frame has no correlation to speak of: a black frame then a scene is a cut, two
    # black frames are not.
    black = np.zeros_like(base)
    assert is_cut(grey(black), grey(base)) and not is_cut(grey(black), grey(black))


def test_a_cut_does_not_hand_the_noise_level_to_the_next_shot(monkeypatch):
    seen = spy_on_filter(monkeypatch)
    loud = [with_noise(scene(seed=11), 25, i) for i in range(6)]
    quiet = [with_noise(255 - scene(seed=12), 1, 20 + i) for i in range(6)]
    denoised(loud + quiet, 75)
    # Frames of the first shot leave after the second shot's first frames have arrived; their
    # level (about 25) used to be written over the new shot's, and decayed over its first frames.
    first_of_quiet = next(noise for shot, noise, *_ in seen if shot == 1)
    assert first_of_quiet is None
    assert all(noise < 5 for shot, noise, *_ in seen if shot == 1 and noise is not None)
    assert all(noise > 15 for shot, noise, *_ in seen if shot == 0 and noise is not None)


def test_repeated_frames_do_not_stop_the_noise_from_being_measured_or_removed():
    clean = scene()
    noisy = [with_noise(clean, 10, seed) for seed in range(10)]
    twice = [frame for frame in noisy for _ in range(2)]
    plain = denoised(noisy, 75)
    out = denoised(twice, 75)
    middle = slice(4, 16)
    before = error(twice[middle], [clean] * 12)
    after = error(out[middle], [clean] * 12)
    # Measured: 99.8 -> 85.7 before the fix (the repeat had no noise to measure, the level fell
    # to its floor and no real neighbour counted), 20.1 after; the same ten frames without
    # repeats give 11.9. The margin: a fifth of the noise, and within twice the plain clip.
    assert after < before * 0.3, (before, after)
    assert after < 2.0 * error(plain[2:8], [clean] * 6), after
    # A clip that is all one repeated picture is handed back untouched.
    still = [noisy[0]] * 6
    assert all(np.array_equal(a, b) for a, b in zip(denoised(still, 75), still, strict=True))


@pytest.mark.parametrize("size", [(4, 4), (8, 8), (8, 40), (15, 15), (15, 64)])
def test_tiny_frames_pass_through_instead_of_crashing(size):
    rng = np.random.default_rng(1)
    frames = [rng.integers(60, 200, (*size, 3)).astype(np.uint8) for _ in range(5)]
    out = denoised(frames, 75)
    assert all(a is b or np.array_equal(a, b) for a, b in zip(out, frames, strict=True))
    # One side of 16 is enough for the motion search.
    ok = [with_noise(scene(16, 16), 8, i) for i in range(4)]
    assert [f.shape for f in denoised(ok, 75)] == [f.shape for f in ok]


def test_neighbours_are_picked_by_time_when_the_frames_have_it(monkeypatch):
    seen = spy_on_filter(monkeypatch)
    frames = [with_noise(scene(), 8, i) for i in range(10)]
    # 25 fps, then a two second pause after frame 4, and a dropped frame after frame 7.
    times = [0.04 * i for i in range(5)] + [2.16 + 0.04 * i for i in range(3)] + [2.4, 2.44]
    pairs = temporal_denoise_frames(
        ((t, f) for t, f in zip(times, frames, strict=True)),
        strength=75,
        time_of=lambda t: t,
    )
    assert len(list(pairs)) == 10
    # The frame after the pause (index 5) has nothing from before it: those are 50 frames away
    # in time, not 1 to 3 in the list; nor has the frame before the pause anything from after
    # it. Frame 8 follows a gap of four frame intervals (three dropped frames): it is as far
    # from frame 7 as that.
    by_frame = {i: sorted(distances) for i, (_s, _n, _shots, distances) in enumerate(seen)}
    assert by_frame[5] == [1, 2] and by_frame[4] == [1, 2, 3]
    assert by_frame[7] == [1, 2] and by_frame[8] == [1]
    # Without times the same clip counts places in the list.
    seen.clear()
    list(temporal_denoise_frames(((i, f) for i, f in enumerate(frames)), strength=75))
    assert sorted(seen[5][3]) == [1, 1, 2, 2, 3, 3]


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


def _count_dis_calls(monkeypatch):
    """Spy on cv2.DISOpticalFlow_create().calc calls and return the call counter."""
    real_create = cv2.DISOpticalFlow_create
    counter = {"calls": 0}

    class _WrappedDIS:
        def __init__(self, inner):
            self._inner = inner

        def calc(self, src, dst, flow):
            counter["calls"] += 1
            return self._inner.calc(src, dst, flow)

    monkeypatch.setattr(
        cv2, "DISOpticalFlow_create", lambda preset: _WrappedDIS(real_create(preset))
    )
    return counter


def test_flow_cache_reuses_reverse_flows_and_bounds_memory(monkeypatch):
    from localsr.core import temporal_denoise

    counter = _count_dis_calls(monkeypatch)
    frames = [with_noise(moving_square(i), 10, 50 + i) for i in range(10)]

    # Uncached computes every directed pair (48 calls for 10 frames at radius 3).
    uncached = list(
        temporal_denoise_frames(
            ((i, f) for i, f in enumerate(frames)), strength=75, flow_cache_bytes=0
        )
    )
    assert counter["calls"] == 48

    # Track live cache bytes inside _FlowCache during cached execution.
    peak_bytes = {"max": 0}
    orig_get = temporal_denoise._FlowCache.get

    def spy_get(self, *args, **kwargs):
        res = orig_get(self, *args, **kwargs)
        peak_bytes["max"] = max(peak_bytes["max"], self.used_bytes)
        assert self.used_bytes <= self.max_bytes
        return res

    monkeypatch.setattr(temporal_denoise._FlowCache, "get", spy_get)

    counter["calls"] = 0
    cached = list(temporal_denoise_frames(((i, f) for i, f in enumerate(frames)), strength=75))
    assert len(cached) == len(uncached) == 10
    assert counter["calls"] == 24
    assert 0 < peak_bytes["max"] <= FLOW_CACHE_BUDGET_BYTES

    # A tight budget covering one flow (96x128x2 float32 = 98304 B) strictly bounds memory.
    one_flow_bytes = 96 * 128 * 2 * 4
    counter["calls"] = 0
    peak_bytes["max"] = 0
    list(
        temporal_denoise_frames(
            ((i, f) for i, f in enumerate(frames)),
            strength=75,
            flow_cache_bytes=one_flow_bytes,
        )
    )
    assert peak_bytes["max"] <= one_flow_bytes
    assert counter["calls"] == 47


def test_flow_cache_keeps_output_close_to_uncached_on_synthetic_clip():
    clean_mv = [moving_square(i) for i in range(9)]
    noisy_mv = [with_noise(f, 10, 50 + i) for i, f in enumerate(clean_mv)]

    uncached = [
        rgb
        for _, rgb in temporal_denoise_frames(
            ((i, f) for i, f in enumerate(noisy_mv)), strength=75, flow_cache_bytes=0
        )
    ]
    cached = [
        rgb
        for _, rgb in temporal_denoise_frames(((i, f) for i, f in enumerate(noisy_mv)), strength=75)
    ]

    diffs = np.concatenate(
        [
            np.abs(a.astype(np.int16) - b.astype(np.int16)).ravel()
            for a, b in zip(cached, uncached, strict=True)
        ]
    )
    assert float(diffs.mean()) < 1.0
    assert float(np.percentile(diffs, 90)) <= 1.0
    assert error(cached, clean_mv) <= error(uncached, clean_mv) * 1.05

    # Clean static clip is bit-exact.
    still = [scene().copy() for _ in range(6)]
    still_uncached = [
        rgb
        for _, rgb in temporal_denoise_frames(
            ((i, f) for i, f in enumerate(still)), strength=75, flow_cache_bytes=0
        )
    ]
    still_cached = [
        rgb
        for _, rgb in temporal_denoise_frames(((i, f) for i, f in enumerate(still)), strength=75)
    ]
    assert all(np.array_equal(a, b) for a, b in zip(still_cached, still_uncached, strict=True))


def test_flow_cache_reuses_flows_across_repeated_frames(monkeypatch):
    counter = _count_dis_calls(monkeypatch)
    clean = scene()
    noisy = [with_noise(clean, 10, seed) for seed in range(5)]
    doubled = [f for f in noisy for _ in range(2)]

    list(temporal_denoise_frames(((i, f) for i, f in enumerate(doubled)), strength=75))
    # 5 distinct pictures within window -> at most 5*(5-1)/2 = 10 unique pairs instead of 20+.
    assert counter["calls"] <= 10


def test_flow_cache_evicts_past_shots_and_unused_frames(monkeypatch):
    from localsr.core import temporal_denoise

    seen_caches = []
    orig_evict = temporal_denoise._FlowCache.evict_unused

    def spy_evict(self, alive_ids):
        orig_evict(self, alive_ids)
        seen_caches.append(self)

    monkeypatch.setattr(temporal_denoise._FlowCache, "evict_unused", spy_evict)

    shot_a = [with_noise(scene(48, 64, seed=11), 8, i) for i in range(5)]
    shot_b = [with_noise(scene(64, 96, seed=22), 8, 20 + i) for i in range(5)]
    out = denoised(shot_a + shot_b, 75)
    assert len(out) == 10
    assert seen_caches
    assert seen_caches[-1].used_bytes == 0


def test_denoise_writes_rounded_strips_to_final_buffer(monkeypatch):
    frames = [with_noise(scene(145, 96), 10, seed) for seed in range(5)]
    write_strips = []
    convert = cv2.convertScaleAbs

    def record_strip(source, dst=None):
        expected = np.rint(source).clip(0, 255).astype(np.uint8)
        converted = convert(source, dst=dst)
        np.testing.assert_array_equal(converted, expected)
        write_strips.append(converted)
        return converted

    monkeypatch.setattr(cv2, "convertScaleAbs", record_strip)
    outputs = denoised(frames, 75)

    assert len(write_strips) == 2 * len(outputs)
    for frame, first, last in zip(outputs, write_strips[::2], write_strips[1::2], strict=True):
        assert np.shares_memory(frame[:128], first)
        assert np.shares_memory(frame[128:], last)


def test_video_denoise_starts_next_flow_while_accumulating(monkeypatch):
    from localsr.core import temporal_denoise

    next_flow_started = threading.Event()
    calls = []
    get_flow = temporal_denoise._FlowCache.get
    accumulate = temporal_denoise._accumulate_neighbour

    def get(self, src_id, dst_id, src_grey, dst_grey):
        calls.append((src_id, dst_id))
        if len(calls) == 2:
            next_flow_started.set()
        return get_flow(self, src_id, dst_id, src_grey, dst_grey)

    def check_overlap(*args):
        assert next_flow_started.wait(5), "the next flow did not start during accumulation"
        return accumulate(*args)

    monkeypatch.setattr(temporal_denoise._FlowCache, "get", get)
    monkeypatch.setattr(temporal_denoise, "_accumulate_neighbour", check_overlap)
    base = scene(720, 1280)
    outputs = denoised([with_noise(base, 10, seed) for seed in range(4)], 75)
    assert len(outputs) == 4


def test_full_strength_keeps_needed_flows_with_space_for_16_pairs(monkeypatch):
    calls = _count_dis_calls(monkeypatch)
    base = scene(96, 128)
    frames = [with_noise(base, 10, seed) for seed in range(20)]
    bytes_per_flow = base.shape[0] * base.shape[1] * 2 * np.dtype(np.float32).itemsize

    list(
        temporal_denoise_frames(
            enumerate(frames), strength=100, flow_cache_bytes=16 * bytes_per_flow
        )
    )

    assert calls["calls"] == sum(len(frames) - gap for gap in range(1, MAX_RADIUS + 1))
