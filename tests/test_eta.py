"""Remaining-time estimates stay near the truth for synthetic progress sequences.

Each test feeds the progress reporter the callbacks the engine makes, with a fake clock, and
compares every estimate it emits with the time that really remained in that simulation.
"""

from __future__ import annotations

import math
import os
import random
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_video_timing import make_vfr

from localsr.core import video_pipeline
from localsr.core.eta import RemainingTime
from localsr.core.pipeline import resolve_image_pipeline
from localsr.core.video_pipeline import VideoJobConfig, run_video_job
from localsr.worker.job_progress import ImageJobProgress
from localsr.worker.server import WorkerServer


def _pipeline(stage_count: int):
    stages = [
        {"kind": "restore", "model_id": f"fix{i}", "model_path": f"fix{i}.pth"}
        for i in range(stage_count - 1)
    ]
    stages.append({"kind": "upscale", "model_id": "up", "model_path": "up.pth"})
    return resolve_image_pipeline(raw_stages=stages, model_path="up.pth")


class Run:
    """One simulated image job: tiles of any size, each with its own duration."""

    def __init__(self, monkeypatch, stage_count: int = 1, width: int = 640, height: int = 640):
        monkeypatch.setattr("localsr.worker.job_progress.get_memory_snapshot", lambda _: {})
        self.now = 1000.0
        self.pipeline = _pipeline(stage_count)
        self.messages: list = []
        self.progress = ImageJobProgress(
            "job",
            self.pipeline,
            "cpu",
            self.messages.append,
            Mock(),
            clock=lambda: self.now,
        )
        self.width, self.height = width, height
        # (time, remaining seconds the worker reported, stage index)
        self.samples: list[tuple[float, float, int]] = []
        self.stage = 0

    def start_stage(self, index: int, span: int = 1) -> None:
        self.stage = index
        self.progress.start(index, self.pipeline.stages[index], span=span)

    def tile(self, completed: int, total: int, x: int, y: int, size: int, seconds: float) -> None:
        tile = SimpleNamespace(out_x=x, out_y=y, out_w=size, out_h=size)
        args = (tile, None, completed - 1, total, self.width, self.height, size)
        self.progress.tile("started", *args)
        self.now += seconds
        self.progress.tile("completed", tile, b"", completed, total, self.width, self.height, size)
        self.progress.update(completed, total, size)
        self.record()

    def reset(self, size: int) -> None:
        self.progress.tile("reset", None, None, 0, 0, self.width, self.height, size)

    def record(self) -> None:
        update = [m for m in self.messages if type(m).__name__ == "ProgressUpdate"][-1]
        self.samples.append((self.now, update.estimated_remaining_seconds, self.stage))

    def check_against_truth(self, finished_at: float, *, after: float = 0.0) -> None:
        """Every estimate is finite and not negative; later ones sit near the truth.

        Within a factor of two in the first half of the job, a quarter after that.
        """
        total = finished_at - 1000.0
        for moment, estimate, _stage in self.samples:
            assert math.isfinite(estimate) and estimate >= 0
            true = finished_at - moment
            if estimate == 0 or moment - 1000.0 < after * total:
                continue
            fraction = (moment - 1000.0) / total
            factor = 2.0 if fraction < 0.5 else 1.25
            assert true / factor <= estimate <= true * factor, (
                f"at {fraction:.0%}: shows {estimate:.1f}s, {true:.1f}s remain"
            )


def _grid(run: Run, count: int, durations, size: int = 64, first: int = 1, total=None) -> None:
    total = total or count
    for number in range(first, first + count):
        run.tile(number, total, 0, 0, size, durations(number))


def test_the_first_slow_tile_does_not_inflate_the_estimate(monkeypatch):
    # The first tile pays for compiling the model: 30 s, then half a second per tile.
    run = Run(monkeypatch, width=640, height=640)
    run.start_stage(0)
    _grid(run, 100, lambda n: 30.0 if n == 1 else 0.5)
    run.check_against_truth(run.now)
    first = run.samples[0][1]
    # With one tile done there is no steady rate yet: say nothing rather than 2970 s.
    assert first == 0
    # After 10 % of the tiles the number is within a factor of two of the truth.
    assert any(estimate > 0 for _t, estimate, _s in run.samples[:12])


def test_an_estimate_needs_evidence_before_it_is_shown(monkeypatch):
    run = Run(monkeypatch)
    run.start_stage(0)
    _grid(run, 3, lambda n: 1.0, total=100)
    assert [estimate for _t, estimate, _s in run.samples][:2] == [0, 0]


def test_one_slow_tile_among_steady_ones_does_not_swing_the_estimate(monkeypatch):
    run = Run(monkeypatch)
    run.start_stage(0)
    _grid(run, 100, lambda n: 20.0 if n == 50 else 1.0)
    previous = None
    for _time, estimate, _stage in run.samples:
        if previous and estimate:
            assert estimate <= previous * 1.5 + 5
        previous = estimate or previous
    assert max(estimate for _t, estimate, _s in run.samples[10:49]) < 100


def test_a_fix_stage_estimates_future_work_and_recalibrates(monkeypatch):
    # The first estimate is provisional; the second stage supplies its own speed.
    run = Run(monkeypatch, stage_count=2, width=256, height=256)
    run.start_stage(0)
    _grid(run, 16, lambda n: 0.1)
    assert any(estimate > 0 for _t, estimate, stage in run.samples if stage == 0)
    run.start_stage(1)
    _grid(run, 16, lambda n: 3.0)
    run.samples = [sample for sample in run.samples if sample[2] == 1]
    run.check_against_truth(run.now, after=0.3)
    assert any(estimate > 0 for _t, estimate, stage in run.samples if stage == 1)


def test_memory_back_off_keeps_the_measured_speed_and_restarts_the_work(monkeypatch):
    # 8 x 8 tiles of 128 px, 1 s each. After 32 tiles the tile size halves: 16 x 16 tiles
    # of 64 px that take a quarter of a second each, so the 64 s of work start again.
    run = Run(monkeypatch, width=1024, height=1024)
    run.start_stage(0)
    _grid(run, 32, lambda n: 1.0, size=128, total=64)
    run.reset(64)
    run.samples.clear()
    _grid(run, 256, lambda n: 0.25, size=64, total=256)
    run.check_against_truth(run.now, after=0.1)
    assert all(estimate <= 80 for _t, estimate, _s in run.samples)


def test_a_clock_that_stands_still_or_runs_backwards_gives_no_nonsense(monkeypatch):
    run = Run(monkeypatch)
    run.start_stage(0)
    for number in range(1, 20):
        run.tile(number, 40, 0, 0, 64, 0.0 if number % 3 else -0.5)
    for _time, estimate, _stage in run.samples:
        assert math.isfinite(estimate) and estimate >= 0


def test_a_lasting_slowdown_is_followed(monkeypatch):
    # The GPU gives up after 40 tiles and the rest run on the CPU, ten times slower.
    run = Run(monkeypatch)
    run.start_stage(0)
    _grid(run, 100, lambda n: 0.2 if n <= 40 else 2.0)
    finish = run.now
    late = [(t, e) for t, e, _s in run.samples[70:-1]]
    for moment, estimate in late:
        assert (finish - moment) / 1.6 <= estimate <= (finish - moment) * 1.6


class Clock:
    now = 5000.0


class SlowFirstEngine:
    """Four tiles per frame; the model loads slowly and the first tile compiles for 30 s."""

    def __init__(self, clock, frame_seconds=2.0, tiles=4):
        self.clock, self.frame_seconds, self.tiles, self.frames = clock, frame_seconds, tiles, 0

    def load_model(self, *_args):
        self.clock.now += 20.0

    def process_frame(self, *, img_tensor, tile_callback, **_kwargs):
        first_frame = self.frames == 0
        self.frames += 1
        height, width = img_tensor.shape[-2:]
        for number in range(1, self.tiles + 1):
            tile_callback("started", None, None, number - 1, self.tiles, width, height, 64)
            self.clock.now += self.frame_seconds / self.tiles
            if first_frame and number == 1:
                self.clock.now += 30.0
            tile_callback("completed", None, None, number, self.tiles, width, height, 64)
        return (img_tensor * 255).round().byte().numpy()


def test_video_estimate_leaves_out_model_loading_and_the_first_frame(tmp_path, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(video_pipeline, "time", SimpleNamespace(perf_counter=lambda: clock.now))
    source = make_vfr(tmp_path / "clip.mp4", tuple(index * 40 for index in range(30)))
    tiles, frames = [], []
    run_video_job(
        VideoJobConfig(
            str(source),
            "test",
            str(tmp_path / "out.mp4"),
            SimpleNamespace(scale=1),
            "cpu",
            "fp32",
            64,
            4,
            False,
        ),
        SlowFirstEngine(clock),
        threading.Event(),
        progress_cb=lambda done, total, elapsed, remaining=None: frames.append(
            (clock.now, done, remaining)
        ),
        tile_progress_cb=lambda frame, total, done, count, elapsed, remaining, size: tiles.append(
            (clock.now, frame + done / count, remaining)
        ),
    )
    finished = clock.now
    shown = [(t, f, r) for t, f, r in tiles if r is not None]
    assert shown, "an estimate is shown once the speed is measured"
    for time_now, fraction, remaining in shown:
        true = finished - time_now
        assert math.isfinite(remaining) and remaining >= 0
        # The first frame (and so about 3 % of the job) is warm-up; after 10 % every
        # estimate is within a factor of two of what really remains.
        if fraction >= 3:
            assert true / 2 <= remaining <= true * 2, f"{remaining:.0f}s shown, {true:.0f}s left"
    # The frame-completed number is the same one, not a second formula.
    for time_now, _done, remaining in frames[3:-1]:
        assert remaining is not None
        assert (finished - time_now) / 2 <= remaining <= (finished - time_now) * 2


def test_temporal_estimate_leaves_out_model_loading_and_the_first_chunk(tmp_path, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(time, "monotonic", lambda: clock.now)
    source = make_vfr(tmp_path / "long.mp4", tuple(index * 40 for index in range(73)))
    messages = []
    monkeypatch.setattr("localsr.worker.server.send_message", messages.append)

    class Engine:
        calls = 0
        max_temporal_window = 9

        def process_frames(self, frames, **_kwargs):
            clock.now += 1.2 * len(frames) + (40.0 if self.calls == 0 else 0.0)
            self.calls += 1
            return frames

    def load(*_args):
        clock.now += 60.0
        return Engine()

    worker = SimpleNamespace(cancel_event=threading.Event(), _emit_live_preview=lambda _: None)
    WorkerServer._run_temporal_video_job(
        worker,
        "long",
        {
            "video_path": str(source),
            "output_video_path": str(tmp_path / "out.mp4"),
            "preview_enabled": False,
        },
        load,
    )
    done = [m for m in messages if type(m).__name__ == "VideoFrameCompleted"]
    finished = clock.now
    assert len(done) > 5
    # The job's clock started at 5000, so a report's time is 5000 plus its elapsed seconds.
    first = done[0]
    assert first.estimated_remaining_seconds == 0, "no speed is known after the warm-up chunk"
    # The last chunk may hold a single new frame that still costs a model window.
    for message in done[1:-2]:
        true = finished - (5000.0 + message.elapsed_seconds)
        assert true / 2 <= message.estimated_remaining_seconds <= true * 2


def test_a_sleep_inside_one_tile_does_not_poison_the_estimate(monkeypatch):
    # The computer sleeps for an hour during tile 50 on a clock that keeps counting.
    run = Run(monkeypatch)
    run.start_stage(0)
    _grid(run, 100, lambda n: 3600.0 if n == 50 else 1.0)
    for _moment, estimate, _stage in run.samples[48:]:
        assert estimate < 120


def _noisy(seed: int, count: int = 150, base: float = 0.5, warmup: float = 8.0):
    """Tile durations with +-30 % noise, a slow tile now and then, a slow first tile."""
    rng = random.Random(seed)
    durations = []
    for number in range(1, count + 1):
        seconds = base * (1 + rng.uniform(-0.3, 0.3))
        if rng.random() < 0.02:
            seconds *= 3
        durations.append(seconds + (warmup if number == 1 else 0.0))
    return durations


def test_estimates_from_noisy_tiles_are_within_the_accuracy_targets(monkeypatch):
    # After 15 % of the work the number is within 25 % of what remains, after 50 % within
    # 15 % (until the last fifth, where one slow tile left to come is a quarter of the rest).
    for seed in range(60):
        run = Run(monkeypatch, width=1500, height=1000)
        run.start_stage(0)
        count = 150
        for number, seconds in enumerate(_noisy(seed, count), 1):
            run.tile(number, count, 0, 0, 100, seconds)
        finish = run.now
        for number, (moment, estimate, _stage) in enumerate(run.samples, 1):
            fraction, true = number / count, finish - moment
            if fraction < 0.15 or fraction > 0.8 or estimate == 0:
                continue
            tolerance = 0.25 if fraction < 0.5 else 0.15
            assert abs(estimate - true) <= tolerance * true, (
                f"seed {seed} at {fraction:.0%}: shows {estimate:.1f}s, {true:.1f}s remain"
            )


def test_one_slower_tile_moves_the_estimate_by_its_share_of_the_work_so_far(monkeypatch):
    # Steady 1 s tiles, then one that takes 2 s at tile 60 of 100. The speed is the average
    # over the 59 steady tiles and this one, so the estimate may rise by about the extra
    # second spread over the work done (+1.7 %), not by the share of a recent window.
    run = Run(monkeypatch)
    run.start_stage(0)
    _grid(run, 59, lambda n: 1.0, total=100)
    before = run.samples[-1][1]
    _grid(run, 1, lambda n: 2.0, total=100, first=60)
    after = run.samples[-1][1]
    one_tile_less = before - 1.0
    assert abs(after - one_tile_less) <= 0.02 * before


def test_lanes_that_finish_tiles_a_moment_apart_do_not_slow_the_estimate(monkeypatch):
    # Two lanes at 1 s per tile finish within 10 ms of each other: reports come as 10 ms and
    # 990 ms intervals. The batch finishes 2 tiles per second, whatever the report spacing.
    run = Run(monkeypatch, width=1000, height=2000)
    run.start_stage(0)
    count = 200
    run.now += 5.0
    run.tile(1, count, 0, 0, 100, 0.0)
    for number in range(2, count + 1):
        run.tile(number, count, 0, 0, 100, 0.99 if number % 2 else 0.01)
    finish = run.now
    for number, (moment, estimate, _stage) in enumerate(run.samples, 1):
        if number > 0.1 * count and estimate:
            assert abs(estimate - (finish - moment)) <= 0.05 * (finish - moment) + 1.0


def test_a_lasting_speed_up_is_followed(monkeypatch):
    # A second lane joins after 40 tiles and the tiles take a fifth of the time.
    run = Run(monkeypatch)
    run.start_stage(0)
    _grid(run, 100, lambda n: 1.0 if n <= 40 else 0.2)
    finish = run.now
    for moment, estimate, _stage in run.samples[75:-1]:
        assert (finish - moment) / 1.6 <= estimate <= (finish - moment) * 1.6


class Batch:
    """Two photos of 100 tiles each, rendered by two lanes of different speed.

    The lanes take tiles from one queue in photo order, so a lane's completion belongs to
    whichever photo the tile was from, and the reports of the two lanes interleave.
    """

    def __init__(self, monkeypatch, speeds=(0.2, 0.55), warm=(1.0, 2.0), seed=3):
        monkeypatch.setattr("localsr.worker.job_progress.get_memory_snapshot", lambda _: {})
        self.now = 2000.0
        rng = random.Random(seed)
        self.messages: list[list] = [[], []]
        pipeline = _pipeline(1)
        self.rate = RemainingTime(2 * 100 * 64 * 64, warmup=len(speeds))
        self.photos = [
            ImageJobProgress(
                f"photo{index}",
                pipeline,
                "mps",
                self.messages[index].append,
                Mock(),
                clock=lambda: self.now,
                rate=self.rate,
            )
            for index in range(2)
        ]
        # (time of completion, lane) for every tile, from the lanes working side by side.
        free = [0.0] * len(speeds)
        events = []
        for number in range(200):
            lane = free.index(min(free))
            free[lane] += speeds[lane] * (1 + rng.uniform(-0.3, 0.3))
            if number < len(speeds):
                free[lane] += warm[lane]
            events.append(free[lane])
        self.events = sorted(events)
        self.samples: list[tuple[int, float, float]] = []  # (photo, time, estimate)

    def run(self):
        start, done = self.now, [0, 0]
        for number, moment in enumerate(self.events, 1):
            index = 0 if number <= 100 else 1
            self.now = start + moment
            if done[index] == 0:
                self.photos[index].start(0, self.photos[index].pipeline.primary)
            done[index] += 1
            tile = SimpleNamespace(out_x=0, out_y=0, out_w=64, out_h=64)
            args = (done[index], 100, 640, 640, 64)
            self.photos[index].tile("started", tile, None, done[index] - 1, 100, 640, 640, 64)
            self.rate.update(self.now, number * 64 * 64)
            self.photos[index].tile("completed", tile, b"", *args)
            self.photos[index].update(done[index], 100, 64)
            update = [m for m in self.messages[index] if type(m).__name__ == "ProgressUpdate"][-1]
            self.samples.append((index, self.now, update.estimated_remaining_seconds))
        return start + self.events[-1]


def test_a_batch_shares_one_speed_across_its_lanes_and_photos(monkeypatch):
    batch = Batch(monkeypatch)
    finish = batch.run()
    first_shown = {}
    previous = {}
    for index, moment, estimate in batch.samples:
        first_shown.setdefault(index, moment) if estimate else None
        if estimate and index in previous and moment > batch.events[14] + 2000.0:
            # The lanes' reports interleave, but the number only counts down (a tile's worth
            # of speed noise is the most it may rise by).
            assert estimate <= previous[index] * 1.04, "the estimate went up"
        if estimate:
            previous[index] = estimate
    # The second photo starts with the speed the batch has measured: no new "measuring".
    starts = [m for m in batch.samples if m[0] == 1][:2]
    assert all(estimate > 0 for _i, _t, estimate in starts)
    # Photo 1 ends when its last tile is done; what it shows is that photo's time at the
    # speed of both lanes together.
    ends = [moment for index, moment, _e in batch.samples if index == 0][-1]
    for index, moment, estimate in batch.samples:
        number = len([s for s in batch.samples if s[0] == index and s[1] <= moment])
        if index == 0 and number >= 15 and estimate:
            true = ends - moment
            assert abs(estimate - true) <= 0.25 * true + 1.0
    assert finish > ends


def test_video_estimate_weights_fix_stage_time_factors_and_skips_stage_compile(
    tmp_path, monkeypatch
):
    from localsr.core.video_pipeline import VideoFixStage

    clock = Clock()
    monkeypatch.setattr(video_pipeline, "time", SimpleNamespace(perf_counter=lambda: clock.now))
    source = make_vfr(tmp_path / "clip.mp4", tuple(index * 40 for index in range(20)))
    tiles = []

    class MultiStageEngine:
        active = "fix"
        first_primary_pending = True

        def load_model(self, path, *_a, **_kw):
            self.active = path
            return None

        def switch_model(self, path):
            self.active = path

        def process_frame(self, img_tensor, model_info, tile_callback=None, **_kwargs):
            # Fix stage takes 2x slower (4s/frame across 2 tiles) vs primary (2s/frame);
            # first tile of primary on frame 0 adds 25s model compile spike.
            is_fix = "fix" in self.active
            frame_dur = 4.0 if is_fix else 2.0
            first_primary = (not is_fix) and self.first_primary_pending
            if first_primary:
                self.first_primary_pending = False
            for number in range(1, 3):
                clock.now += frame_dur / 2
                if first_primary and number == 1:
                    clock.now += 25.0
                if tile_callback is not None:
                    tile_callback("completed", None, None, number, 2, 16, 16, 64)
            return (img_tensor * 255).round().byte().numpy()

    info = SimpleNamespace(scale=1, in_channels=3, out_channels=3, architecture="SCUNet")
    run_video_job(
        VideoJobConfig(
            str(source),
            "primary.pth",
            str(tmp_path / "out.mp4"),
            info,
            "cpu",
            "fp32",
            64,
            4,
            False,
            output_scale=1,
            primary_time_factor=1.0,
            preprocess_stages=(
                VideoFixStage(
                    model_path="fix.pth",
                    model_info=info,
                    model_id="fix_model",
                    halo=8,
                    fix="noise",
                    time_factor=2.0,
                ),
            ),
        ),
        MultiStageEngine(),
        threading.Event(),
        tile_progress_cb=lambda frame, total, done, count, elapsed, remaining, size: tiles.append(
            (clock.now, frame + done / count, remaining)
        ),
    )
    finished = clock.now
    late = [(t, f, r) for t, f, r in tiles if f >= 3 and r is not None]
    assert late
    for time_now, _fraction, remaining in late:
        true = finished - time_now
        assert true / 2 <= remaining <= true * 2, f"shown {remaining:.1f}s vs true {true:.1f}s"


def test_fixed_shape_edge_tiles_1600x1200_4x_estimate_tracks_true_remaining(tmp_path, monkeypatch):
    """A 1600x1200 4x upscale at tile_size=512 has 12 tiles whose right and bottom edge tiles
    hold far fewer core pixels than interior tiles, yet fixed-shape runtimes (ONNX/CoreML) run
    every tile at the full shape. Progress and ETA must weight by tile compute work, not core
    output pixels alone."""
    import numpy as np
    import torch

    from localsr.core.inference import InferenceEngine

    monkeypatch.setattr("localsr.worker.job_progress.get_memory_snapshot", lambda _: {})
    now = [1000.0]
    messages: list = []
    pipeline = _pipeline(1)
    progress = ImageJobProgress(
        "job",
        pipeline,
        "cpu",
        messages.append,
        Mock(),
        clock=lambda: now[0],
    )
    progress.configure_work(1600, 1200, 4)
    progress.start(0, pipeline.stages[0])

    engine = InferenceEngine(Mock())

    class FixedShapeModel:
        fixed_input_shape = (576, 576)

        def eval(self):
            return self

        def to(self, *_args, **_kwargs):
            return self

    def fake_load(*_a, **_kw):
        engine._active_path = "up.pth"
        engine._loaded_models["up.pth"] = (FixedShapeModel(), torch.device("cpu"), torch.float32)
        return torch.device("cpu"), torch.float32

    def fake_run_tile(tile, *_args, **_kwargs):
        now[0] += 5.0
        return np.zeros((3, tile.out_h, tile.out_w), dtype=np.uint8)

    monkeypatch.setattr(engine, "load_model", fake_load)
    monkeypatch.setattr(engine, "prepare_tiles", lambda *_a, **_kw: None)
    monkeypatch.setattr(engine, "run_tile", fake_run_tile)

    model_info = SimpleNamespace(
        scale=4,
        out_channels=3,
        architecture="PULSE",
        size_requirements_mult=1,
        size_requirements_min=1,
        size_requirements_square=False,
    )
    img_data = {"tensor": torch.zeros((3, 1200, 1600), dtype=torch.float32)}
    writer = engine.process_image(
        img_data=img_data,
        model_info=model_info,
        model_path="up.pth",
        device_str="cpu",
        precision_str="fp32",
        tile_size=512,
        halo=32,
        cancel_event=threading.Event(),
        progress_callback=progress.update,
        safe_memory=False,
        tile_callback=progress.tile,
        temporary_directory=str(tmp_path),
    )
    writer.cleanup()

    finished = now[0]
    updates = [m for m in messages if type(m).__name__ == "ProgressUpdate"]
    assert len(updates) == 12
    # From tile 3 through tile 11, every ETA must stay within 25% of the true remaining time.
    for index in range(2, 11):
        elapsed = updates[index].elapsed_seconds
        true_remaining = (finished - 1000.0) - elapsed
        estimate = updates[index].estimated_remaining_seconds
        assert true_remaining * 0.75 <= estimate <= true_remaining * 1.25, (
            f"tile {index + 1}/12 ({updates[index].percentage:.1f}%): "
            f"estimate {estimate:.1f}s vs true {true_remaining:.1f}s"
        )


# The runners CI uses have 3 or 4 cores, a Mac 8 or more.
@pytest.mark.parametrize("cores", [3, 4, 10])
def test_save_estimate_is_included_at_40_percent_and_counts_down_during_save(monkeypatch, cores):
    """Output save time is included in remaining time during inference (at 40% and beyond)
    and counts down during the save phase itself, varying by output format and bit depth."""
    from localsr.core import png_writer
    from localsr.worker.job_progress import estimate_save_seconds

    monkeypatch.setattr("localsr.worker.job_progress.get_memory_snapshot", lambda _: {})
    monkeypatch.setattr(os, "cpu_count", lambda: cores)
    # The table's Mac writes eight strips at once (the strip writer's own estimate on fewer
    # cores is tested with it).
    monkeypatch.setattr(png_writer, "workers", lambda: 8)

    # Below png_writer.MIN_PIXELS an 8-bit PNG is Pillow's, on one core.
    assert estimate_save_seconds(1200, 1000, "png", 8) > estimate_save_seconds(1200, 1000, "tif", 8)
    # Format/bit-depth ordering reflects measured encoder speeds on 31 MP output.
    png8 = estimate_save_seconds(6400, 4800, "png", 8)
    jpg8 = estimate_save_seconds(6400, 4800, "jpg", 8)
    webp8 = estimate_save_seconds(6400, 4800, "webp", 8)
    tif8 = estimate_save_seconds(6400, 4800, "tif", 8)
    png16 = estimate_save_seconds(6400, 4800, "png", 16)
    tif16 = estimate_save_seconds(6400, 4800, "tif", 16)
    dng16 = estimate_save_seconds(6400, 4800, "dng", 16)
    assert jpg8 > 0
    # An 8-bit PNG this large is written in strips on several cores (png_writer).
    assert tif8 > png8 > 0
    assert webp8 > tif8 > jpg8
    assert png16 > tif16 > 0
    assert dng16 > 0

    now = [1000.0]
    messages: list = []
    pipeline = _pipeline(1)
    progress = ImageJobProgress(
        "job",
        pipeline,
        "cpu",
        messages.append,
        Mock(),
        clock=lambda: now[0],
    )
    progress.configure_work(1600, 1200, 4, output_format="png", output_bit_depth=8)
    progress.start(0, pipeline.stages[0])

    # 12 uniform tiles at 0.5 s each -> 6.0 s total inference; at tile 5 (~42%), 3.5 s inference
    # remains plus the ~2 s PNG save estimate.
    tile = SimpleNamespace(out_x=0, out_y=0, out_w=1600, out_h=1600)
    for n in range(1, 13):
        progress.tile("started", tile, None, n - 1, 12, 6400, 4800, 512)
        now[0] += 0.5
        progress.tile("completed", tile, b"", n, 12, 6400, 4800, 512)
        progress.update(n, 12, 512)

    updates = [m for m in messages if type(m).__name__ == "ProgressUpdate"]
    assert len(updates) == 12
    at_40_pct = updates[4]  # 5 of 12 tiles (~41.7%)
    inference_left_at_5 = 7 * 0.5
    assert at_40_pct.estimated_remaining_seconds >= inference_left_at_5 + png8 * 0.9
    assert at_40_pct.estimated_remaining_seconds <= inference_left_at_5 + png8 * 1.1 + 0.5

    # After the last tile, the save estimate remains rather than dropping to 0.
    assert updates[-1].percentage == 100.0
    assert math.isclose(updates[-1].estimated_remaining_seconds, png8, rel_tol=1e-3)

    # During the save itself, the ETA counts down the save estimate to 0.
    save_detail = "Writing a 6,400 \N{MULTIPLICATION SIGN} 4,800 PNG (31 MP)."
    progress.begin_save()
    now[0] += 0.5
    progress.save_progress(detail=save_detail)
    now[0] += 1.0
    progress.save_progress(detail=save_detail)
    now[0] += png8 + 2.0
    progress.save_progress(detail=save_detail)

    save_updates = [m for m in messages if type(m).__name__ == "ProgressUpdate"][12:]
    # Starting the save sends nothing: a quick save adds no update.
    assert len(save_updates) == 3
    assert all(u.percentage == 100.0 and u.detail == save_detail for u in save_updates)
    assert math.isclose(
        save_updates[0].estimated_remaining_seconds, max(0.0, png8 - 0.5), rel_tol=1e-3
    )
    assert math.isclose(
        save_updates[1].estimated_remaining_seconds, max(0.0, png8 - 1.5), rel_tol=1e-3
    )
    assert save_updates[2].estimated_remaining_seconds == 0.0


def _saving_progress(now):
    progress = ImageJobProgress("job", _pipeline(1), "cpu", [].append, Mock(), clock=lambda: now[0])
    progress.configure_work(1600, 1200, 4, output_format="png", output_bit_depth=8)
    return progress


def test_a_slower_computer_gets_a_longer_save_estimate_and_a_save_sets_the_next(monkeypatch):
    """Tester L, build 12 (Linux CPU): a 31 MP PNG took 8 s to save where the Mac table says
    2 s, so the countdown ran out after 2 s. The first estimate scales with this computer's
    speed, and every finished save sets the next estimate for its format."""
    from localsr.worker import job_progress as jp

    monkeypatch.setattr("localsr.worker.job_progress.get_memory_snapshot", lambda _: {})
    mac = jp.estimate_save_seconds(6400, 4800, "png", 8)
    monkeypatch.setattr(jp, "_machine_factor", 4.0)
    assert math.isclose(jp.estimate_save_seconds(6400, 4800, "png", 8), 4 * mac)

    now = [1000.0]
    with _saving_progress(now).saving(detail="Writing", interval=0):
        now[0] += 9.0
    # 30.72 MP saved in 9 s: the next 31 MP PNG is estimated at 9 s, whatever the table says.
    assert math.isclose(jp.estimate_save_seconds(6400, 4800, "png", 8), 9.0, rel_tol=1e-6)
    # Another format keeps the scaled table until it has been saved once.
    assert math.isclose(
        jp.estimate_save_seconds(6400, 4800, "jpg", 8), 4 * 30.72 * 0.015, rel_tol=1e-6
    )
    # A save under 1 MP is too short to measure and teaches nothing.
    jp.record_save("png", 8, 0.5, 30.0)
    assert math.isclose(jp.estimate_save_seconds(6400, 4800, "png", 8), 9.0, rel_tol=1e-6)


def test_a_large_8bit_png_is_estimated_at_the_strip_writers_speed(monkeypatch):
    """An 8-bit PNG of MIN_PIXELS (2 MP) or more is written in strips on several cores
    (png_writer), about four times faster than Pillow on one core: a 192 MP result takes
    about 3 s, not the 12.7 s of Pillow's rate, and the countdown and remaining time say so."""
    from localsr.core import png_writer
    from localsr.worker import job_progress as jp

    monkeypatch.setattr(png_writer, "workers", lambda: 8)
    assert math.isclose(jp.estimate_save_seconds(1200, 1000, "png", 8), 1.2 * 0.066)
    assert math.isclose(jp.estimate_save_seconds(4000, 3000, "png", 8), 12 * 0.015)
    assert math.isclose(jp.estimate_save_seconds(16000, 12000, "png", 8), 192 * 0.015)
    assert math.isclose(jp.estimate_save_seconds(16000, 12000, "png", 16), 192 * 0.056)
    # Fewer cores write fewer strips at once.
    monkeypatch.setattr(png_writer, "workers", lambda: 2)
    assert math.isclose(jp.estimate_save_seconds(16000, 12000, "png", 8), 4 * 192 * 0.015)
    # A small PNG's save says nothing about a large one's, and the other way round.
    jp.record_save("png", 8, 1.2, 0.6)
    assert math.isclose(jp.estimate_save_seconds(16000, 12000, "png", 8), 4 * 192 * 0.015)
    jp.record_save("png", 8, 192.0, 3.84, strips=True)
    assert math.isclose(jp.estimate_save_seconds(16000, 12000, "png", 8), 3.84)
    assert math.isclose(jp.estimate_save_seconds(1200, 1000, "png", 8), 0.6)


def test_the_save_estimate_follows_the_writer_the_save_takes(monkeypatch):
    """Only a large 8-bit PNG at the model's own size and without alpha is written in strips
    (image_io.save_from_writer); a resized or transparent one is Pillow's, so it is estimated
    as Pillow's, and its save teaches nothing about the strips' speed."""
    from localsr.core import png_writer
    from localsr.worker import job_progress as jp

    monkeypatch.setattr(png_writer, "workers", lambda: 8)
    strips = jp.estimate_save_seconds(16000, 12000, "png", 8)
    pillow = 192 * 0.066
    assert math.isclose(strips, 192 * 0.015)
    now = [1000.0]

    def progress(width=4000, height=3000, **work):
        made = ImageJobProgress("job", _pipeline(1), "cpu", [].append, Mock(), clock=lambda: now[0])
        made.configure_work(width, height, 4, output_format="png", output_bit_depth=8, **work)
        return made

    assert math.isclose(progress().save_seconds, strips)
    assert math.isclose(progress(target_pixels=(16000, 12000)).save_seconds, strips)
    # With alpha (known when the photo is read).
    assert math.isclose(progress(alpha=True).save_seconds, pillow)
    # Resized from the model's 4x (Pillow resizes, then writes).
    resized = progress(8000, 6000, output_scale=2)
    assert math.isclose(resized.save_seconds, pillow)
    assert math.isclose(progress(target_pixels=(16000, 11999)).save_seconds, 191.984 * 0.066)
    with resized.saving(detail="Writing", interval=0):
        now[0] += 12.0
    assert math.isclose(jp.estimate_save_seconds(16000, 12000, "png", 8), strips)
    assert math.isclose(progress(alpha=True).save_seconds, 12.0)
    # A save that took Pillow after all (a step added alpha) is learnt as Pillow's.
    with progress().saving(detail="Writing", interval=0, strips=lambda: False):
        now[0] += 13.0
    assert math.isclose(jp.estimate_save_seconds(16000, 12000, "png", 8), strips)
    with progress().saving(detail="Writing", interval=0, strips=lambda: True):
        now[0] += 3.84
    assert math.isclose(jp.estimate_save_seconds(16000, 12000, "png", 8), 3.84)


def test_a_failed_save_teaches_no_speed(monkeypatch):
    from localsr.worker import job_progress as jp

    monkeypatch.setattr("localsr.worker.job_progress.get_memory_snapshot", lambda _: {})
    before = jp.estimate_save_seconds(6400, 4800, "png", 8)
    now = [1000.0]
    with pytest.raises(OSError), _saving_progress(now).saving(detail="Writing", interval=0):
        now[0] += 50.0
        raise OSError("disk full")
    assert jp.estimate_save_seconds(6400, 4800, "png", 8) == before


def test_the_machine_probe_runs_once_and_stays_in_bounds(monkeypatch):
    from localsr.worker import job_progress as jp

    monkeypatch.setattr(jp, "_machine_factor", None)
    calls = []
    probe = jp._probe_image
    monkeypatch.setattr(jp, "_probe_image", lambda: calls.append(1) or probe())
    first = jp.machine_save_factor()
    assert 0.5 <= first <= 10.0
    assert jp.machine_save_factor() == first
    assert calls == [1]


def test_machine_save_factor_probes_whole_save_path(monkeypatch):
    """080-list.md:83: the first save probe exercises the whole save path (pixel conversion,
    PNG encode, disk write + flush/fsync, SHA-256 hash, and atomic replace), not just an
    in-memory BytesIO encode."""
    from localsr.worker import job_progress as jp

    monkeypatch.setattr(jp, "_machine_factor", None)
    replaced: list[tuple[str, str]] = []
    fsynced: list[int] = []
    real_replace = os.replace
    real_fsync = os.fsync

    def spy_replace(src, dst):
        replaced.append((str(src), str(dst)))
        return real_replace(src, dst)

    def spy_fsync(fd):
        fsynced.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    factor = jp.machine_save_factor()
    assert 0.5 <= factor <= 10.0
    assert len(replaced) >= 1, "first save probe must exercise atomic file replace on disk"
    assert len(fsynced) >= 1, "first save probe must flush/fsync the written file"
