"""Combined Compare playback copy layout, time pairing, kept-frame truncation and CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest

from localsr.core.video_io import TimedVideoFrame, decode_timed_frames
from localsr.core.video_playback import (
    CompareSource,
    pair_compare_frames,
    plan_compare_layout,
    prepare_compare_playback,
)


def _make_solid_clip(
    path: Path,
    *,
    width: int,
    height: int,
    fps: int,
    frames: int,
    colors: list[tuple[int, int, int]] | None = None,
    audio_seconds: float = 0.0,
) -> Path:
    container = av.open(str(path), mode="w")
    vstream = container.add_stream("vp9", rate=fps)
    vstream.width = width
    vstream.height = height
    vstream.pix_fmt = "yuv420p"
    vstream.options = {"crf": "18", "b": "0", "deadline": "realtime", "cpu-used": "8"}

    astream = None
    if audio_seconds > 0:
        astream = container.add_stream("libopus", rate=48000)
        astream.layout = "mono"

    for index in range(frames):
        color = colors[index] if colors else ((index * 37) % 256, 80, 160)
        rgb = np.full((height, width, 3), color, dtype=np.uint8)
        frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
        for packet in vstream.encode(frame):
            container.mux(packet)
    for packet in vstream.encode():
        container.mux(packet)

    if astream is not None:
        sr = 48000
        total_samples = int(round(audio_seconds * sr))
        pos = 0
        chunk = 960
        while pos < total_samples:
            n = min(chunk, total_samples - pos)
            t = np.arange(pos, pos + n, dtype=np.float32) / sr
            samples = (0.05 * np.sin(2 * np.pi * 440.0 * t)).reshape(1, -1)
            aframe = av.AudioFrame.from_ndarray(samples, format="flt", layout="mono")
            aframe.sample_rate = sr
            aframe.pts = pos
            for packet in astream.encode(aframe):
                container.mux(packet)
            pos += n
        for packet in astream.encode():
            container.mux(packet)

    container.close()
    return path


def _synthetic_stream(fps: int, count: int, tag: int) -> list[TimedVideoFrame]:
    tb = Fraction(1, fps)
    return [
        TimedVideoFrame(
            index=i,
            rgb=np.full((4, 4, 3), (tag, i, 0), dtype=np.uint8),
            timestamp=Fraction(i, fps),
            duration=tb,
            time_base=tb,
        )
        for i in range(count)
    ]


def test_plan_compare_layout_handles_2_to_4_sides_and_mixed_aspect_ratios():
    # Two landscape 16:9 clips (one upscaled above 1280) stack vertically with even rects.
    two_landscape = plan_compare_layout([(640, 360), (2560, 1440)], max_dimension=1280, gutter=4)
    assert (two_landscape.width, two_landscape.height) == (1280, 360 + 4 + 720)
    assert [(s.x, s.y, s.width, s.height) for s in two_landscape.slots] == [
        (0, 0, 640, 360),
        (0, 364, 1280, 720),
    ]

    # Two portrait clips sit side by side.
    two_portrait = plan_compare_layout([(720, 1280), (1440, 2560)], max_dimension=1280, gutter=4)
    assert (two_portrait.width, two_portrait.height) == (720 + 4 + 720, 1280)
    assert [(s.x, s.y, s.width, s.height) for s in two_portrait.slots] == [
        (0, 0, 720, 1280),
        (724, 0, 720, 1280),
    ]

    # Three and four sides use a 2x2 grid with non-overlapping even coordinates.
    four_mixed = plan_compare_layout(
        [(1920, 1080), (800, 800), (640, 480), (1080, 1920)], max_dimension=1280, gutter=4
    )
    assert four_mixed.width % 2 == 0 and four_mixed.height % 2 == 0
    for i, a in enumerate(four_mixed.slots):
        assert a.x % 2 == 0 and a.y % 2 == 0 and a.width % 2 == 0 and a.height % 2 == 0
        assert a.x + a.width <= four_mixed.width and a.y + a.height <= four_mixed.height
        for b in four_mixed.slots[i + 1 :]:
            separated = (
                a.x + a.width + 4 <= b.x
                or b.x + b.width + 4 <= a.x
                or a.y + a.height + 4 <= b.y
                or b.y + b.height + 4 <= a.y
            )
            assert separated


def test_pair_compare_frames_pairs_different_frame_rates_and_truncates_unfinished_sides():
    # 30 fps (30 frames = 1.0 s) vs 24 fps (24 frames = 1.0 s).
    paired = list(
        pair_compare_frames(
            [iter(_synthetic_stream(30, 30, 1)), iter(_synthetic_stream(24, 24, 2))]
        )
    )
    timestamps = [float(t) for t, _, _ in paired]
    assert timestamps == sorted(timestamps)
    assert len(set(timestamps)) == len(timestamps)
    # At t = 2.5 / 24 = 0.10417 s: 30 fps is at frame 3, 24 fps is at frame 2.
    at_104ms = max(item for item in paired if item[0] <= Fraction(5, 48))
    assert (at_104ms[2][0].index, at_104ms[2][1].index) == (3, 2)
    # Total duration equals 1.0 s.
    last_t, last_dur, _ = paired[-1]
    assert last_t + last_dur == Fraction(1, 1)

    # Unfinished 24 fps side with 12 kept frames (0.5 s) stops a 3.0 s 30 fps side at 0.5 s.
    truncated = list(
        pair_compare_frames(
            [iter(_synthetic_stream(30, 90, 1)), iter(_synthetic_stream(24, 24, 2))],
            kept_frames=[None, 12],
        )
    )
    end_t = truncated[-1][0] + truncated[-1][1]
    assert end_t == Fraction(1, 2)
    assert max(frames[1].index for _, _, frames in truncated) == 11
    assert max(frames[0].index for _, _, frames in truncated) == 14


def test_prepare_compare_playback_builds_combined_webm_with_trimmed_audio_and_manifest(tmp_path):
    # Slot 0: 30 fps full (2s, 60 frames) with distinct red-ish frames and audio.
    # Slot 1: 24 fps unfinished (24 kept frames = 1.0s) with 1.5s audio overhang, blue-ish frames.
    # Slot 2: 60 fps full (2s, 120 frames) silent.
    s0 = _make_solid_clip(
        tmp_path / "s0.webm",
        width=64,
        height=36,
        fps=30,
        frames=60,
        colors=[(min(255, i * 4), 20, 20) for i in range(60)],
        audio_seconds=2.0,
    )
    s1 = _make_solid_clip(
        tmp_path / "s1.webm",
        width=64,
        height=36,
        fps=24,
        frames=24,
        colors=[(20, 20, min(255, i * 10)) for i in range(24)],
        audio_seconds=1.5,
    )
    s2 = _make_solid_clip(
        tmp_path / "s2.webm",
        width=64,
        height=36,
        fps=60,
        frames=120,
        colors=[(20, min(255, i * 2), 20) for i in range(120)],
        audio_seconds=0.0,
    )
    dest = tmp_path / "combined.webm"
    audio0 = tmp_path / "audio-0.webm"
    audio1 = tmp_path / "audio-1.webm"
    audio2 = tmp_path / "audio-2.webm"

    manifest = prepare_compare_playback(
        [
            CompareSource(s0, audio_path=audio0),
            CompareSource(s1, kept_frames=24, audio_path=audio1),
            CompareSource(s2, audio_path=audio2),
        ],
        dest,
    )

    assert dest.is_file() and dest.stat().st_size > 0
    assert audio0.is_file()
    assert audio1.is_file()
    assert not audio2.exists()
    assert manifest["duration"] == pytest.approx(1.0, abs=0.02)
    assert len(manifest["slots"]) == 3
    assert manifest["slots"][0]["has_audio"] is True
    assert manifest["slots"][1]["has_audio"] is True
    assert manifest["slots"][2]["has_audio"] is False

    # Trimmed audio for slot 0 and slot 1 must not exceed the 1.0 s unfinished limit.
    for audio_file in (audio0, audio1):
        with av.open(str(audio_file)) as container:
            samples = list(container.decode(audio=0))
            audio_dur = sum(f.samples / f.sample_rate for f in samples)
            assert abs(audio_dur - 1.0) < 0.08

    # Decoded combined video stops at ~1.0s and each tile shows the expected frame at ~0.5s.
    decoded = list(decode_timed_frames(str(dest)))
    assert decoded[-1].timestamp + decoded[-1].duration <= Fraction(105, 100)
    mid = min(decoded, key=lambda f: abs(float(f.timestamp) - 0.5))
    for slot_idx, expected_channel in [(0, (60, 20, 20)), (1, (20, 20, 120)), (2, (20, 60, 20))]:
        r = manifest["slots"][slot_idx]
        patch = mid.rgb[r["y"] + 4 : r["y"] + r["height"] - 4, r["x"] + 4 : r["x"] + r["width"] - 4]
        mean = patch.mean(axis=(0, 1))
        assert np.allclose(mean, expected_channel, atol=20), (slot_idx, mean, expected_channel)


def test_compare_playback_helper_runs_without_torch_and_supports_cancellation(tmp_path):
    s0 = _make_solid_clip(tmp_path / "a.webm", width=32, height=32, fps=15, frames=30)
    s1 = _make_solid_clip(tmp_path / "b.webm", width=32, height=32, fps=15, frames=30)
    dest = tmp_path / "out.webm"
    manifest_path = tmp_path / "manifest.json"
    req_path = tmp_path / "req.json"
    req_path.write_text(
        json.dumps(
            {
                "sources": [{"path": str(s0)}, {"path": str(s1)}],
                "output_video": str(dest),
                "output_manifest": str(manifest_path),
            }
        )
    )
    root = Path(__file__).resolve().parents[1]
    launcher = (
        "import runpy,sys; sys.modules['torch']=None; "
        "sys.argv=['localsr.worker']+sys.argv[1:]; "
        "runpy.run_module('localsr.worker',run_name='__main__')"
    )
    env = {**os.environ, "PYTHONPATH": str(root / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    res = subprocess.run(
        [sys.executable, "-c", launcher, "--video-compare-preview", str(req_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res.returncode == 0, res.stderr
    assert dest.is_file() and manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text())
    assert len(manifest["slots"]) == 2

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        prepare_compare_playback(
            [CompareSource(s0), CompareSource(s1)], tmp_path / "c.webm", cancel_event=cancel
        )


def test_combined_playback_declares_no_fixed_frame_duration(tmp_path):
    # A mixed 30/24 fps comparison is variable-rate. A Matroska DefaultDuration makes
    # GStreamer give every frame that fixed length, so seeks land on an earlier pair.
    a = _make_solid_clip(
        tmp_path / "a.webm",
        width=32,
        height=18,
        fps=30,
        frames=6,
        colors=[(i * 40, 0, 0) for i in range(6)],
        audio_seconds=0.0,
    )
    b = _make_solid_clip(
        tmp_path / "b.webm",
        width=32,
        height=18,
        fps=24,
        frames=5,
        colors=[(0, 0, i * 50) for i in range(5)],
        audio_seconds=0.0,
    )
    dest = tmp_path / "combined.webm"
    prepare_compare_playback([CompareSource(a), CompareSource(b)], dest)
    default_duration_id = bytes([0x23, 0xE3, 0x83])
    assert default_duration_id not in dest.read_bytes()[:8192]
    with av.open(str(dest)) as container:
        stream = container.streams.video[0]
        pts = [
            round(float(packet.pts * stream.time_base) * 1000)
            for packet in container.demux(stream)
            if packet.pts is not None
        ]
    assert pts[:4] == [0, 33, 42, 67]


def test_finished_preview_window_is_bounded_and_frame_aligned(tmp_path):
    # A 31-minute result and original, with identical frame indices but differently encoded.
    source = _make_solid_clip(tmp_path / "original.webm", width=16, height=16, fps=1, frames=1860)
    result = _make_solid_clip(tmp_path / "result.webm", width=32, height=32, fps=1, frames=1860)
    destination = tmp_path / "combined.webm"
    manifest_path = tmp_path / "manifest.json"
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "sources": [{"path": str(source)}, {"path": str(result)}],
                "output_video": str(destination),
                "output_manifest": str(manifest_path),
                "window_start": 1200,
            }
        )
    )
    from localsr.core.video_playback import compare_main

    assert compare_main([str(request)]) == 0
    manifest = json.loads(manifest_path.read_text())
    assert manifest["duration"] == pytest.approx(10, abs=0.01)
    assert manifest["window_start"] == 1200
    assert [slot["frames"] for slot in manifest["slots"]] == [10, 10]
    assert [slot["start_pts"] for slot in manifest["slots"]] == [1200, 1200]
    frames = list(decode_timed_frames(str(destination)))
    assert len(frames) == 10
    assert frames[0].timestamp == 0
    for offset in (0, 9):
        for slot in manifest["slots"]:
            patch = frames[offset].rgb[
                slot["y"] : slot["y"] + slot["height"],
                slot["x"] : slot["x"] + slot["width"],
            ]
            assert np.allclose(
                patch.mean(axis=(0, 1)), (((1200 + offset) * 37) % 256, 80, 160), atol=15
            )


def test_preview_window_preserves_exact_section_start_on_variable_rate_source(tmp_path):
    from test_video_timing import make_vfr

    original = make_vfr(tmp_path / "original.mp4")
    # Frames 4 through 7 of the original start at 480ms and hold for 360ms each.
    result = make_vfr(tmp_path / "result.mp4", times=(0, 360, 720, 1080))
    destination = tmp_path / "window.webm"
    manifest = prepare_compare_playback(
        [CompareSource(original, start_frame=4, end_frame=7), CompareSource(result)],
        destination,
        window_start=0,
    )
    assert manifest["slots"][0]["start_pts"] == pytest.approx(0.48)
    assert manifest["slots"][1]["start_pts"] == 0
    assert [slot["frames"] for slot in manifest["slots"]] == [4, 4]
    frames = list(decode_timed_frames(str(destination)))
    assert frames[0].timestamp == 0


def test_time_window_decode_works_when_hardware_decode_is_enabled(tmp_path, monkeypatch):
    from localsr.core import video_io

    clip = _make_solid_clip(tmp_path / "clip.webm", width=32, height=32, fps=10, frames=50)
    monkeypatch.setattr(video_io, "make_decode_hwaccel", lambda _codec: object())
    frames = list(decode_timed_frames(str(clip), time_window=(2.0, 1.0)))
    assert len(frames) == 10
    assert float(frames[0].timestamp) == pytest.approx(2.0, abs=0.002)
    assert float(frames[-1].timestamp) == pytest.approx(2.9, abs=0.002)


def _stepped_tone_clip(path: Path, *, seconds: int) -> Path:
    """A 1 fps clip whose mono tone gets louder every second (1 to 5 times 0.05, repeating)."""
    container = av.open(str(path), mode="w")
    video = container.add_stream("vp9", rate=1)
    video.width = video.height = 16
    video.pix_fmt = "yuv420p"
    video.options = {"deadline": "realtime", "cpu-used": "8"}
    audio = container.add_stream("libopus", rate=48000)
    audio.layout = "mono"
    for second in range(seconds):
        rgb = np.full((16, 16, 3), ((second * 37) % 256, 80, 160), dtype=np.uint8)
        for packet in video.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
            container.mux(packet)
        level = 0.05 * (1 + second % 5)
        for chunk in range(50):
            position = second * 48000 + chunk * 960
            t = np.arange(position, position + 960, dtype=np.float32) / 48000
            samples = (level * np.sin(2 * np.pi * 440.0 * t)).reshape(1, -1).astype(np.float32)
            frame = av.AudioFrame.from_ndarray(samples, format="flt", layout="mono")
            frame.sample_rate = 48000
            frame.pts = position
            for packet in audio.encode(frame):
                container.mux(packet)
    for stream in (video, audio):
        for packet in stream.encode():
            container.mux(packet)
    container.close()
    return path


@pytest.mark.parametrize("audio_suffix", ["webm", "wav"])
def test_late_preview_window_decodes_only_the_audio_it_plays(tmp_path, monkeypatch, audio_suffix):
    """Issue #269: a 10 s window near the end of a long finished video must not decode the
    soundtrack from the start of the file. Seeking keeps the window's sound in place."""
    from localsr.core import video_playback

    seconds = 600
    original = _stepped_tone_clip(tmp_path / "original.webm", seconds=seconds)
    result = _stepped_tone_clip(tmp_path / "result.webm", seconds=seconds)

    decoded_audio = []
    real_open = av.open

    class CountingContainer:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

        def decode(self, *args, **kwargs):
            for frame in self._inner.decode(*args, **kwargs):
                if isinstance(frame, av.AudioFrame):
                    decoded_audio.append(frame.samples / frame.sample_rate)
                yield frame

    def counting_open(*args, **kwargs):
        container = real_open(*args, **kwargs)
        return CountingContainer(container) if kwargs.get("mode", "r") == "r" else container

    monkeypatch.setattr(video_playback.av, "open", counting_open)
    audio_paths = [tmp_path / f"audio-{index}.{audio_suffix}" for index in range(2)]
    manifest = prepare_compare_playback(
        [
            CompareSource(original, audio_path=audio_paths[0]),
            CompareSource(result, audio_path=audio_paths[1]),
        ],
        tmp_path / "window.webm",
        window_start=590,
    )
    monkeypatch.setattr(video_playback.av, "open", real_open)

    assert manifest["window_start"] == 590
    assert [slot["has_audio"] for slot in manifest["slots"]] == [True, True]
    # Two 10 s windows plus a short pre-roll each, not 2 x 600 s of soundtrack.
    assert sum(decoded_audio) < 60, sum(decoded_audio)
    for path in audio_paths:
        with real_open(str(path)) as container:
            frames = list(container.decode(audio=0))
        samples = np.concatenate([frame.to_ndarray().reshape(-1) for frame in frames])
        rate = frames[0].sample_rate
        assert len(samples) / rate == pytest.approx(10, abs=0.1)
        # Second 590 of the clip is the quietest step (0.05), second 591 twice as loud.
        level = [
            float(
                np.sqrt(
                    np.mean(np.square(samples[int(a * rate) : int(b * rate)], dtype=np.float64))
                )
            )
            * np.sqrt(2)
            for a, b in ((0.2, 0.8), (1.2, 1.8))
        ]
        if np.issubdtype(samples.dtype, np.integer):
            level = [value / 32768 for value in level]
        assert level[0] == pytest.approx(0.05, rel=0.2), level
        assert level[1] == pytest.approx(0.10, rel=0.2), level


def _counting_video_open(monkeypatch, decoded: list[float]):
    """Count the video pictures every container opened for reading decodes."""
    from localsr.core import video_playback

    real_open = av.open

    class CountingContainer:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

        def decode(self, *args, **kwargs):
            for frame in self._inner.decode(*args, **kwargs):
                if isinstance(frame, av.VideoFrame):
                    decoded.append(float(frame.pts * frame.time_base))
                yield frame

    def counting_open(*args, **kwargs):
        container = real_open(*args, **kwargs)
        return CountingContainer(container) if kwargs.get("mode", "r") == "r" else container

    monkeypatch.setattr(video_playback.av, "open", counting_open)
    return real_open


def _keyframed_clip(path: Path, *, frames: int, gop: int = 24) -> Path:
    """A 1 fps VP9 clip with a keyframe every ``gop`` frames, each frame its own colour."""
    container = av.open(str(path), mode="w")
    stream = container.add_stream("vp9", rate=1)
    stream.width = stream.height = 16
    stream.pix_fmt = "yuv420p"
    stream.options = {"deadline": "realtime", "cpu-used": "8", "g": str(gop)}
    for index in range(frames):
        rgb = np.full((16, 16, 3), ((index * 37) % 256, 80, 160), dtype=np.uint8)
        for packet in stream.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()
    return path


def test_late_section_finds_its_start_without_decoding_the_whole_prefix(tmp_path, monkeypatch):
    """A section late in a long VP9/AV1/FFV1 original: its exact start comes from a keyframe
    seek, not from decoding every picture before it (lane 437, after issue #269)."""
    from localsr.core.video_playback import _section_times, preview_stream_info

    clip = _keyframed_clip(tmp_path / "original.webm", frames=1500)
    info = preview_stream_info(clip)
    decoded: list[float] = []
    real_open = _counting_video_open(monkeypatch, decoded)
    times = _section_times(CompareSource(clip, start_frame=1400, end_frame=1409), info)
    monkeypatch.setattr(av, "open", real_open)

    assert times == pytest.approx((1400.0, 10.0))
    # One GOP before each boundary, never the 1,400 pictures before the section.
    assert len(decoded) < 100, len(decoded)


def test_section_start_falls_back_to_decoding_when_the_seek_fails(tmp_path, monkeypatch):
    from localsr.core.video_playback import _section_times, preview_stream_info

    clip = _keyframed_clip(tmp_path / "original.webm", frames=120)
    info = preview_stream_info(clip)
    monkeypatch.setattr(
        av.container.InputContainer,
        "seek",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(av.error.PermissionError(1, "seek")),
    )
    assert _section_times(
        CompareSource(clip, start_frame=100, end_frame=109), info
    ) == pytest.approx((100.0, 10.0))
    # The last frame of the file: the section ends with the clip.
    assert _section_times(CompareSource(clip, start_frame=110), info) == pytest.approx(
        (110.0, 10.0)
    )


def test_compare_window_reports_each_sides_own_length(tmp_path):
    """Compare workspace windows (lane 437): three sides, one unfinished. The timeline ends with
    the unfinished side; each slot keeps its own length, so Compare can say which side ends it."""
    sides = [
        _make_solid_clip(
            tmp_path / f"side-{frames}.webm", width=16, height=16, fps=1, frames=frames
        )
        for frames in (40, 30, 35)
    ]
    manifest = prepare_compare_playback(
        [CompareSource(sides[0]), CompareSource(sides[1], kept_frames=25), CompareSource(sides[2])],
        tmp_path / "window.webm",
        window_start=20,
    )
    assert manifest["window_start"] == 20
    assert manifest["full_duration"] == pytest.approx(25)
    assert manifest["duration"] == pytest.approx(5, abs=0.01)
    assert [slot["frames"] for slot in manifest["slots"]] == [5, 5, 5]
    assert [slot["duration"] for slot in manifest["slots"]] == pytest.approx([40, 30, 35])


def test_compare_main_encodes_image_sequence_first_frame_and_folder_against_video(tmp_path):
    """C3-02: Image Sequence -> MP4/WebM comparison works from either first frame or folder."""
    import json

    from PIL import Image

    from localsr.core.video_playback import compare_main

    seq_dir = tmp_path / "seq"
    seq_dir.mkdir()
    for idx in range(1, 25):
        Image.new("RGB", (32, 24), (idx * 5, 80, 140)).save(seq_dir / f"frame_{idx:04d}.png")
    (seq_dir / "sequence.json").write_text(
        json.dumps({"first_frame": "frame_0001.png", "frame_rate": 12, "frame_count": 24}),
        encoding="utf-8",
    )
    enhanced = _make_solid_clip(
        tmp_path / "frame_0001_video_2x.webm", width=64, height=48, fps=12, frames=24
    )

    for label, source_path, explicit_fps, expected_fps, window_start in [
        ("first-frame-override", seq_dir / "frame_0001.png", 24.0, 24.0, 0),
        ("folder-sidecar", seq_dir, None, 12.0, 1),
    ]:
        work = tmp_path / label
        work.mkdir()
        result_clip = (
            _make_solid_clip(work / "enhanced_24.webm", width=64, height=48, fps=24, frames=24)
            if expected_fps == 24.0
            else enhanced
        )
        req = work / "request.json"
        out_video = work / "combined.webm"
        out_manifest = work / "manifest.json"
        req.write_text(
            json.dumps(
                {
                    "sources": [
                        {
                            "path": str(source_path),
                            "image_sequence": True,
                            "sequence_fps": explicit_fps,
                            "kept_frames": None,
                            "start_frame": None,
                            "end_frame": None,
                        },
                        {
                            "path": str(result_clip),
                            "kept_frames": None,
                            "start_frame": None,
                            "end_frame": None,
                        },
                    ],
                    "output_video": str(out_video),
                    "fallback_video": str(out_video),
                    "output_manifest": str(out_manifest),
                    "window_start": window_start,
                }
            ),
            encoding="utf-8",
        )
        assert compare_main([str(req)]) == 0
        manifest = json.loads(out_manifest.read_text(encoding="utf-8"))
        assert out_video.is_file() and out_video.stat().st_size > 0
        assert len(manifest["slots"]) == 2
        assert manifest["slots"][0]["fps"] == pytest.approx(expected_fps)
        assert manifest["slots"][1]["fps"] == pytest.approx(expected_fps)
        expected_frames = 24 if window_start == 0 else 12
        assert manifest["slots"][0]["frames"] == expected_frames
        assert manifest["slots"][1]["frames"] == expected_frames
