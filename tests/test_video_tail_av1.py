"""Tests for temporal overlap tails, SAR-tolerant codec thread caps, compact AV1 cap, and FlashVSR catalog."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import localsr.core.video_io as video_io
import localsr.worker.server as server_module
from localsr.core.media_codecs import encode_spec
from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID
from localsr.core.video_io import _effective_codec_threads, count_video_frames, decode_timed_frames
from localsr.video_models.flashvsr import engine as flashvsr_engine
from localsr.worker.server import WorkerServer
from tests.test_temporal_tail_backfill import (
    _frame_id,
    _make_indexed_video,
    _RecordingEngine,
    _run_temporal_job,
)

GIB = 1024**3
ROOT = Path(__file__).resolve().parents[1]
EXPECTED_MAC_DESCRIPTION = (
    "FlashVSR on 8 GB Apple silicon Macs needs 5 GB of free memory. "
    "It upscales 480p and 720p inputs up to 2160p, but much more slowly than with 16 GB: "
    "about two to three minutes per 2160p frame on an M1 Pro held to the 8 GB memory budget. "
    "SDR output only."
)


def test_large_overlap_middle_windows_keep_full_context_and_order(tmp_path, monkeypatch):
    """Window 13, overlap 8 on 40 frames: every middle window gets 8 context frames and 5 new."""
    engine = _RecordingEngine(window=13, overlap=8, corrupt_context=True)
    output, emitted, _messages, _cancel = _run_temporal_job(
        tmp_path,
        monkeypatch,
        frame_count=40,
        window=37,
        overlap=8,
        engine=engine,
        model_kind="flashvsr",
    )

    assert len(engine.calls) == 7
    assert engine.calls[0] == {
        "count": 13,
        "frame_ids": list(range(0, 13)),
        "batch_size": 13,
        "temporal_overlap": 0,
    }
    expected_middle_starts = [5, 10, 15, 20, 25]
    for idx, start in enumerate(expected_middle_starts, start=1):
        assert engine.calls[idx] == {
            "count": 13,
            "frame_ids": list(range(start, start + 13)),
            "batch_size": 13,
            "temporal_overlap": 8,
        }
    # Short final window (frames 38, 39) still backfills to the full 13-frame window.
    assert engine.calls[6] == {
        "count": 13,
        "frame_ids": list(range(27, 40)),
        "batch_size": 13,
        "temporal_overlap": 11,
    }
    assert [_frame_id(frame) for frame in emitted] == list(range(40))
    assert count_video_frames(str(output)) == 40


def test_blending_engine_unchanged_when_overlap_at_most_step(tmp_path, monkeypatch):
    """Blending engines keep identical calls, overlap blending, and output order for overlap <= step."""

    class _BlendingEngine(_RecordingEngine):
        def process_frames(
            self,
            frames: list[np.ndarray],
            *,
            batch_size: int = 0,
            temporal_overlap: int = 0,
            cancel_event: threading.Event | None = None,
            **_kwargs,
        ) -> list[np.ndarray]:
            outputs = super().process_frames(
                frames,
                batch_size=batch_size,
                temporal_overlap=temporal_overlap,
                cancel_event=cancel_event,
            )
            # Mark blended context outputs in green channel so we can verify held frames were replaced.
            for idx in range(temporal_overlap):
                outputs[idx][0, 1, 1] = 200
            return outputs

    engine = _BlendingEngine(window=9, overlap=4, blends_context=True)
    output, emitted, _messages, _cancel = _run_temporal_job(
        tmp_path,
        monkeypatch,
        frame_count=22,
        window=9,
        overlap=4,
        engine=engine,
        model_kind="kandinsky_vsr",
    )

    assert [(call["frame_ids"], call["temporal_overlap"]) for call in engine.calls] == [
        (list(range(0, 9)), 0),
        (list(range(5, 14)), 4),
        (list(range(10, 19)), 4),
        (list(range(15, 22)), 4),
    ]
    assert [_frame_id(frame) for frame in emitted] == list(range(22))
    # Overlap frames (5..8, 10..13, 15..18) were replaced with blended versions from the next chunk.
    for blended_index in (*range(5, 9), *range(10, 14), *range(15, 19)):
        assert int(emitted[blended_index][0, 1, 1]) == 200
    assert count_video_frames(str(output)) == 22


@pytest.mark.parametrize(
    ("width", "height", "expected"),
    [
        (3838, 2160, 4),
        (3840, 2160, 4),
        (1918, 1080, 6),
        (1920, 1080, 6),
        (1280, 720, 8),
    ],
)
def test_effective_codec_threads_tolerates_sar_corrected_tiers(
    monkeypatch, width, height, expected
):
    monkeypatch.setattr(os, "cpu_count", lambda: 10)
    assert _effective_codec_threads(0, width, height) == expected


@pytest.mark.parametrize(
    ("width", "height", "expected_lp"),
    [
        (3838, 2160, "lp=4"),
        (3840, 2160, "lp=4"),
        (1918, 1080, "lp=6"),
        (1920, 1080, "lp=6"),
    ],
)
def test_encode_video_passes_sar_tolerant_lp_to_svtav1(
    tmp_path, monkeypatch, width, height, expected_lp
):
    monkeypatch.setattr(os, "cpu_count", lambda: 10)
    captured: list[dict[str, str]] = []
    real_encode_spec = video_io.encode_spec

    class _StopAfterSpec(Exception):
        pass

    def capture_spec(*args, **kwargs):
        spec = real_encode_spec(*args, **kwargs)
        captured.append(dict(spec.options))
        raise _StopAfterSpec

    monkeypatch.setattr(video_io, "encode_spec", capture_spec)
    with pytest.raises(_StopAfterSpec):
        video_io.encode_video(
            iter([]),
            tmp_path / "out.mp4",
            fps=30.0,
            container_format="mp4",
            video_codec="av1",
            width=width,
            height=height,
        )

    assert captured
    assert expected_lp in captured[0].get("svtav1-params", "").split(":")


def test_compact_plan_av1_encoder_threads_at_2160p_vs_1080p():
    compact = flashvsr_engine.FlashVSREngine.__new__(flashvsr_engine.FlashVSREngine)
    compact._mac_plan = flashvsr_engine.plan_mac_memory(
        "mlx", available_bytes=5 * GIB, working_set_bytes=int(5.3 * GIB)
    )
    dense = flashvsr_engine.FlashVSREngine.__new__(flashvsr_engine.FlashVSREngine)
    dense._mac_plan = flashvsr_engine.plan_mac_memory(
        "mlx", available_bytes=12 * GIB, working_set_bytes=int(11.84 * GIB)
    )

    threads_2160 = compact.encoder_threads_for("av1", 3838, 2160)
    assert threads_2160 == 2
    assert encode_spec("av1", threads=threads_2160).options["svtav1-params"] == "lp=2"
    assert compact.encoder_threads_for("av1", 3840, 2160) == 2
    assert compact.encoder_threads_for("av1", 2160, 3840) == 2
    assert compact.encoder_threads_for("av1", 2560, 1440) == 2
    assert compact.encoder_threads_for("av1", 1920, 1080) == 0
    assert compact.encoder_threads_for("av1", 1918, 1080) == 0
    assert compact.encoder_threads_for("hevc", 3840, 2160) == 0
    assert dense.encoder_threads_for("av1", 3840, 2160) == 0


@pytest.mark.parametrize(
    ("out_width", "out_height", "expected_threads"),
    [
        (3838, 2160, 2),
        (1920, 1080, 0),
    ],
)
def test_worker_passes_compact_av1_encoder_threads_without_changing_codec(
    tmp_path, monkeypatch, out_width, out_height, expected_threads
):
    source = tmp_path / "src.mp4"
    _make_indexed_video(source, 4)
    decoded = list(decode_timed_frames(str(source)))

    def fake_decode(*_a, **_k):
        yield from decoded

    monkeypatch.setattr(video_io, "decode_timed_frames", fake_decode)
    monkeypatch.setattr(server_module, "send_message", lambda _msg: None)

    recorded: dict[str, object] = {}

    def fake_encode(frames, output_path, **kwargs):
        recorded["codec"] = kwargs.get("video_codec")
        recorded["encoder_threads"] = kwargs.get("encoder_threads")
        recorded["width"] = kwargs.get("width")
        recorded["height"] = kwargs.get("height")
        recorded["count"] = sum(1 for _ in frames)
        return Path(output_path)

    monkeypatch.setattr(video_io, "encode_video", fake_encode)

    class _CompactStubEngine:
        max_temporal_window = 13

        def __init__(self) -> None:
            self._mac_plan = flashvsr_engine.plan_mac_memory(
                "mlx", available_bytes=5 * GIB, working_set_bytes=int(5.3 * GIB)
            )

        def encoder_threads_for(self, video_codec: str, width: int, height: int) -> int:
            return flashvsr_engine.compact_mac_encoder_threads(
                self._mac_plan, video_codec, width, height
            )

        def process_frames(self, frames, **_kwargs):
            return [np.zeros((out_height, out_width, 3), dtype=np.uint8) for _ in frames]

    worker = SimpleNamespace(
        cancel_event=threading.Event(),
        _emit_live_preview=lambda _: None,
        _keep_partial_for_job=lambda _job: False,
    )
    WorkerServer._run_temporal_video_job(
        worker,
        "compact-av1-job",
        {
            "video_path": str(source),
            "output_video_path": str(tmp_path / "out.mp4"),
            "model_kind": "flashvsr",
            "temporal_window": 37,
            "temporal_overlap": 8,
            "video_codec": "av1",
            "container": "mp4",
            "preview_enabled": False,
        },
        lambda *_a, **_k: _CompactStubEngine(),
    )

    assert recorded == {
        "codec": "av1",
        "encoder_threads": expected_threads,
        "width": out_width,
        "height": out_height,
        "count": 4,
    }


def test_flashvsr_catalog_8gb_mac_requirement_and_description():
    model = VIDEO_CATALOG_BY_ID["flashvsr_v11"]
    assert model.min_unified_memory_gb == 8
    assert model.min_vram_gb == 12
    assert EXPECTED_MAC_DESCRIPTION in model.description
    assert "Needs 16 GB unified" not in model.description

    exported = json.loads(
        (ROOT / "desktop" / "src-tauri" / "resources" / "model-catalog.json").read_text(
            encoding="utf-8"
        )
    )
    entry = next(m for m in exported["video_models"] if m["model_id"] == "flashvsr_v11")
    assert entry["min_unified_memory_gb"] == 8
    assert entry["min_vram_gb"] == 12
    assert EXPECTED_MAC_DESCRIPTION in entry["description"]

    en_locale = json.loads(
        (ROOT / "desktop" / "src" / "locales" / "en.json").read_text(encoding="utf-8")
    )
    assert en_locale["modelCatalog.flashvsr_v11.description"] == model.description
