"""Tests for backfilling a short final temporal window on non-blending engines."""

from __future__ import annotations

import threading
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest

import localsr.core.video_io as video_io
import localsr.worker.server as server_module
from localsr.core.video_io import count_video_frames, decode_timed_frames
from localsr.worker.server import WorkerServer


def _make_indexed_video(path: Path, count: int, *, fps: int = 25) -> list[np.ndarray]:
    """Write a lossless-ish MP4 with distinct frame-index luma so frames stay identifiable."""
    frames: list[np.ndarray] = []
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libvpx-vp9", rate=fps)
        stream.width = 48
        stream.height = 32
        stream.pix_fmt = "yuv420p"
        stream.options = {"lossless": "1"}
        stream.time_base = Fraction(1, fps)
        for index in range(count):
            # Spread values across [16, 235] so YUV420 round-trips cleanly.
            level = 20 + (index * 4) % 212
            rgb = np.full((32, 48, 3), level, dtype=np.uint8)
            rgb[0:8, 0:8, 0] = (index * 5) % 256
            rgb[0:8, 8:16, 1] = (index * 7 + 13) % 256
            rgb[0:8, 16:24, 2] = (index * 11 + 29) % 256
            frames.append(rgb)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = index
            frame.time_base = Fraction(1, fps)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return frames


def _frame_id(rgb: np.ndarray) -> int:
    return int(rgb[0, 0, 0])


def _run_temporal_job(
    tmp_path: Path,
    monkeypatch,
    *,
    frame_count: int,
    window: int,
    overlap: int,
    engine,
    model_kind: str = "seedvr2",
    keep_partial: bool = False,
):
    source = tmp_path / f"source_{frame_count}.mp4"
    _make_indexed_video(source, frame_count)
    # Use decoded RGB frames as ground truth so comparison is independent of YUV420 conversion.
    decoded_frames = [
        frame.with_pixels(np.full((32, 48, 3), frame.index, dtype=np.uint8))
        for frame in decode_timed_frames(str(source))
    ]

    def fake_decode(*_args, **_kwargs):
        yield from decoded_frames

    monkeypatch.setattr(video_io, "decode_timed_frames", fake_decode)

    emitted: list[np.ndarray] = []
    real_encode = video_io.encode_video

    def capture_encode(frames, *args, **kwargs):
        def record():
            for frame in frames:
                emitted.append(frame.rgb.copy())
                yield frame

        return real_encode(record(), *args, **kwargs)

    monkeypatch.setattr(video_io, "encode_video", capture_encode)

    messages: list[object] = []
    monkeypatch.setattr(server_module, "send_message", messages.append)

    cancel = threading.Event()
    worker = SimpleNamespace(
        cancel_event=cancel,
        _emit_live_preview=lambda _: None,
        _keep_partial_for_job=lambda _job: keep_partial,
    )
    output = tmp_path / "output.mp4"
    WorkerServer._run_temporal_video_job(
        worker,
        "tail-job",
        {
            "video_path": str(source),
            "output_video_path": str(output),
            "model_kind": model_kind,
            "temporal_window": window,
            "temporal_overlap": overlap,
            "video_codec": "vp9",
            "container": "mp4",
            "preview_enabled": False,
        },
        lambda *_a, **_k: engine,
    )
    return output, emitted, messages, cancel


class _RecordingEngine:
    def __init__(
        self,
        *,
        window: int,
        overlap: int | None = None,
        blends_context: bool = False,
        corrupt_context: bool = False,
        cancel_on_call: int | None = None,
    ) -> None:
        self.max_temporal_window = window
        if overlap is not None:
            self.max_temporal_overlap = overlap
        self.blends_context = blends_context
        self._corrupt_context = corrupt_context
        self._cancel_on_call = cancel_on_call
        self.calls: list[dict[str, object]] = []

    def process_frames(
        self,
        frames: list[np.ndarray],
        *,
        batch_size: int = 0,
        temporal_overlap: int = 0,
        cancel_event: threading.Event | None = None,
        **_kwargs,
    ) -> list[np.ndarray]:
        call_index = len(self.calls)
        frame_ids = [_frame_id(frame) for frame in frames]
        self.calls.append(
            {
                "count": len(frames),
                "frame_ids": frame_ids,
                "batch_size": batch_size,
                "temporal_overlap": temporal_overlap,
            }
        )
        if self._cancel_on_call == call_index:
            assert cancel_event is not None
            cancel_event.set()
            raise InterruptedError("cancelled during target window")
        outputs = [frame.copy() for frame in frames]
        if self._corrupt_context and temporal_overlap > 0:
            # Mark context outputs with a sentinel so any leaked context frame fails the check.
            for idx in range(temporal_overlap):
                outputs[idx] = np.full_like(outputs[idx], 255)
        return outputs


def test_short_tail_backfills_to_full_window_and_drops_context_outputs(tmp_path, monkeypatch):
    """33 frames with window 25, overlap 2: last call gets 17 context + 8 new = 25 frames."""
    engine = _RecordingEngine(window=25, corrupt_context=True)
    output, emitted, messages, _cancel = _run_temporal_job(
        tmp_path, monkeypatch, frame_count=33, window=25, overlap=2, engine=engine
    )

    assert len(engine.calls) == 2
    assert engine.calls[0] == {
        "count": 25,
        "frame_ids": list(range(0, 25)),
        "batch_size": 25,
        "temporal_overlap": 0,
    }
    assert engine.calls[1] == {
        "count": 25,
        "frame_ids": list(range(8, 33)),
        "batch_size": 25,
        "temporal_overlap": 17,
    }
    assert len(emitted) == 33
    assert [_frame_id(frame) for frame in emitted] == list(range(33))
    assert count_video_frames(str(output)) == 33

    started = [m for m in messages if type(m).__name__ == "VideoFrameStarted"]
    completed = [m for m in messages if type(m).__name__ == "VideoFrameCompleted"]
    done = [m for m in messages if type(m).__name__ == "VideoJobCompleted"]
    assert [m.frame_index for m in started] == [0, 25]
    assert [(m.frame_index, m.frames_processed) for m in completed] == [(24, 25), (32, 33)]
    assert len(done) == 1 and done[0].frames_processed == 33


def test_multi_window_short_tail_backfills_across_previous_chunk_boundary(tmp_path, monkeypatch):
    """49 frames with window 25, overlap 2: chunk 2 has 1 new frame and needs 24 context frames
    spanning frame 24 (from chunk 0) and frames 25..47 (from chunk 1)."""
    engine = _RecordingEngine(window=25, corrupt_context=True)
    output, emitted, _messages, _cancel = _run_temporal_job(
        tmp_path, monkeypatch, frame_count=49, window=25, overlap=2, engine=engine
    )

    assert len(engine.calls) == 3
    assert engine.calls[0]["frame_ids"] == list(range(0, 25))
    assert engine.calls[0]["temporal_overlap"] == 0
    assert engine.calls[1]["frame_ids"] == list(range(23, 48))
    assert engine.calls[1]["temporal_overlap"] == 2
    assert engine.calls[2]["frame_ids"] == list(range(24, 49))
    assert engine.calls[2]["temporal_overlap"] == 24
    assert [_frame_id(frame) for frame in emitted] == list(range(49))
    assert count_video_frames(str(output)) == 49


@pytest.mark.parametrize(
    ("frame_count", "expected_calls"),
    [
        (25, [(list(range(0, 25)), 0)]),
        (48, [(list(range(0, 25)), 0), (list(range(23, 48)), 2)]),
    ],
)
def test_exact_window_boundary_is_unchanged(tmp_path, monkeypatch, frame_count, expected_calls):
    engine = _RecordingEngine(window=25, corrupt_context=True)
    output, emitted, _messages, _cancel = _run_temporal_job(
        tmp_path, monkeypatch, frame_count=frame_count, window=25, overlap=2, engine=engine
    )

    assert [(c["frame_ids"], c["temporal_overlap"]) for c in engine.calls] == expected_calls
    assert [_frame_id(frame) for frame in emitted] == list(range(frame_count))
    assert count_video_frames(str(output)) == frame_count


def test_clip_shorter_than_one_window_is_unchanged(tmp_path, monkeypatch):
    engine = _RecordingEngine(window=25, corrupt_context=True)
    output, emitted, _messages, _cancel = _run_temporal_job(
        tmp_path, monkeypatch, frame_count=10, window=25, overlap=2, engine=engine
    )

    assert engine.calls == [
        {
            "count": 10,
            "frame_ids": list(range(0, 10)),
            "batch_size": 25,
            "temporal_overlap": 0,
        }
    ]
    assert [_frame_id(frame) for frame in emitted] == list(range(10))
    assert count_video_frames(str(output)) == 10


def test_blending_engine_keeps_identical_unbackfilled_calls(tmp_path, monkeypatch):
    """A blending engine (blends_context=True) must not backfill the final window."""
    engine = _RecordingEngine(window=25, overlap=2, blends_context=True)
    output, emitted, _messages, _cancel = _run_temporal_job(
        tmp_path,
        monkeypatch,
        frame_count=33,
        window=25,
        overlap=2,
        engine=engine,
        model_kind="kandinsky_vsr",
    )

    assert engine.calls == [
        {
            "count": 25,
            "frame_ids": list(range(0, 25)),
            "batch_size": 25,
            "temporal_overlap": 0,
        },
        {
            "count": 10,
            "frame_ids": list(range(23, 33)),
            "batch_size": 25,
            "temporal_overlap": 2,
        },
    ]
    assert [_frame_id(frame) for frame in emitted] == list(range(33))
    assert count_video_frames(str(output)) == 33


@pytest.mark.parametrize("keep_partial", [True, False])
def test_cancel_during_backfilled_last_window_preserves_keep_and_discard(
    tmp_path, monkeypatch, keep_partial
):
    engine = _RecordingEngine(window=25, cancel_on_call=1)
    output, emitted, messages, _cancel = _run_temporal_job(
        tmp_path,
        monkeypatch,
        frame_count=33,
        window=25,
        overlap=2,
        engine=engine,
        keep_partial=keep_partial,
    )

    assert len(engine.calls) == 2
    assert engine.calls[1]["count"] == 25
    assert engine.calls[1]["temporal_overlap"] == 17
    kinds = [type(m).__name__ for m in messages]
    if not keep_partial:
        assert "JobCancelled" in kinds
        assert "VideoJobCompleted" not in kinds
        assert not output.exists()
        assert not list(tmp_path.glob("output_partial_*"))
        return

    assert "VideoJobCompleted" in kinds
    assert "JobCancelled" not in kinds
    done = next(m for m in messages if type(m).__name__ == "VideoJobCompleted")
    assert done.partial is True
    assert done.kept_frames == 25
    assert done.frames_processed == 25
    assert Path(done.output_path).is_file()
    assert count_video_frames(done.output_path) == 25
    assert [_frame_id(frame) for frame in emitted] == list(range(25))
    assert not output.exists()


def test_seedvr2_batch_loop_runs_single_batch_for_backfilled_temporal_overlap():
    """Verify SeedVR2's upstream batching logic runs exactly one batch when
    total_frames == batch_size and temporal_overlap == len(context) < batch_size."""
    from localsr.video_models.seedvr2.vendor.core.generation_utils import (
        calculate_optimal_batch_params,
    )

    for window, context_len in ((25, 0), (25, 2), (25, 17), (25, 24), (9, 8)):
        params = calculate_optimal_batch_params(window, window, context_len)
        step = window - context_len if context_len > 0 else window
        assert params["step"] == step
        assert params["temporal_overlap"] == context_len
        batches = []
        for idx in range(0, window, step):
            end_idx = min(idx + window, window)
            if idx > 0 and end_idx - idx <= context_len:
                break
            batches.append((idx, end_idx))
        assert batches == [(0, window)]


def test_tail_window_bench_harness_compares_before_and_after(tmp_path, monkeypatch):
    """Exercise bench_seedvr2_tail_window's before/after harnesses and PSNR summary offline."""
    import scripts.bench_seedvr2_tail_window as bench

    class FakeSeedEngine:
        max_temporal_window = 25
        adaptive_temporal_window = True
        memory_plan = "fake-plan-25"

        def prepare_frame(self, frame, _resolution):
            return frame

        def process_frames(self, frames, **_kwargs):
            return [frame.copy() for frame in frames]

        def close(self):
            pass

    monkeypatch.setattr(
        "localsr.core.video_engines.resolve_video_engine",
        lambda _kind: lambda *_a, **_k: FakeSeedEngine(),
    )

    frames = [np.full((16, 24, 3), idx * 5, dtype=np.uint8) for idx in range(33)]
    before_out, before_meta = bench._run_unbackfilled_before(
        frames=frames,
        model_id="seedvr2_3b_fp8",
        bundle_dir=tmp_path,
        device="cuda:0",
        resolution=720,
    )
    after_out, after_meta = bench._run_worker_path(
        frames=frames,
        model_id="seedvr2_3b_fp8",
        bundle_dir=tmp_path,
        device="cuda:0",
        resolution=720,
        out_dir=tmp_path,
    )

    assert len(before_out) == 33 and len(after_out) == 33
    assert [c["input_frames"] for c in before_meta["calls"]] == [25, 10]
    assert [c["input_frames"] for c in after_meta["calls"]] == [25, 25]
    assert [c["temporal_overlap"] for c in after_meta["calls"]] == [0, 17]

    gt = np.stack(frames)
    after_arr = np.stack(after_out)
    degraded = after_arr.copy()
    degraded[25:] = np.clip(degraded[25:].astype(np.int16) + 10, 0, 255).astype(np.uint8)
    cmp = bench.compare_clips(degraded, gt, tail_start=25)
    assert cmp["head_mean_psnr_db"] == float("inf")
    assert isinstance(cmp["tail_mean_psnr_db"], float) and cmp["tail_mean_psnr_db"] < 30.0
    assert cmp["frame_28_psnr_db"] == cmp["tail_mean_psnr_db"]
    assert len(cmp["per_frame_psnr_db"]) == 33
