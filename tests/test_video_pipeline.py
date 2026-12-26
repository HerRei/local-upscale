"""End-to-end video pipeline tests using PyAV and a dummy model.

The dummy model performs nearest-neighbor upscaling so the test runs on CPU
without real weights. The pipeline is exercised fully: probe → decode →
per-frame inference → encode → atomic rename. Cancellation is also covered.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest
import torch
from torch import nn

from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.video_io import (
    VideoStageError,
    decode_timed_frames,
    encode_video,
    probe_video,
    uint8_chw_to_rgb_hwc,
)
from localsr.core.video_pipeline import VideoJobConfig, rgb_to_tensor, run_video_job

FRAME_WIDTH = 32
FRAME_HEIGHT = 24
FRAME_COUNT = 6


def decode_frames(path, start_frame=None, end_frame=None):
    """(index, rgb) pairs, in decode order, for compact assertions."""
    return [(frame.index, frame.rgb) for frame in decode_timed_frames(path, start_frame, end_frame)]


FPS = 12.0


def _make_synthetic_video(
    path: Path,
    width: int = FRAME_WIDTH,
    height: int = FRAME_HEIGHT,
    frames: int = FRAME_COUNT,
    fps: float = FPS,
) -> Path:
    """Write a small, deterministic mp4 with a different color per frame."""
    container = av.open(str(path), mode="w", format="mp4")
    stream = container.add_stream("libvpx-vp9", rate=Fraction(int(fps * 1000), 1000))
    stream.width = width
    stream.height = height
    stream.pix_fmt = "yuv420p"
    stream.options = {"crf": "20", "b": "0", "deadline": "realtime", "cpu-used": "8"}
    for index in range(frames):
        # A different solid color per frame so decode order is verifiable.
        rgb = np.full((height, width, 3), index * 30, dtype=np.uint8)
        rgb[:, :, 1] = 255 - index * 20
        frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()
    return path


def _make_synthetic_video_with_audio(path: Path, *, frames: int = 8, fps: int = 8) -> Path:
    """Write a deterministic one-second VP9/Opus source for remux tests."""
    container = av.open(str(path), mode="w", format="mp4")
    video = container.add_stream("libvpx-vp9", rate=fps)
    video.width, video.height, video.pix_fmt = FRAME_WIDTH, FRAME_HEIGHT, "yuv420p"
    audio = container.add_stream("libopus", rate=48_000)
    samples_per_frame = 48_000 // fps
    for index in range(frames):
        rgb = np.full((FRAME_HEIGHT, FRAME_WIDTH, 3), (index * 25) % 256, dtype=np.uint8)
        for packet in video.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
            container.mux(packet)
        phase = np.linspace(0, 2 * np.pi, samples_per_frame, endpoint=False)
        samples = (np.sin(phase + index) * 8_000).astype(np.int16)
        frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = 48_000
        for packet in audio.encode(frame):
            container.mux(packet)
    for stream in (video, audio):
        for packet in stream.encode():
            container.mux(packet)
    container.close()
    return path


class DummyModel(nn.Module):
    def __init__(self, scale):
        super().__init__()
        self.scale = scale

    def forward(self, x):
        return torch.nn.functional.interpolate(x, scale_factor=self.scale, mode="nearest")


class DummyAdapter:
    def __init__(self, scale, in_c=3, out_c=3):
        self.scale = scale
        self.model_info = NormalizedModelInfo(
            architecture="Dummy",
            scale=scale,
            in_channels=in_c,
            out_channels=out_c,
            tiling_supported=True,
            half_supported=False,
            size_requirements_min=1,
            size_requirements_mult=1,
            filename="dummy.pth",
            warnings=[],
        )

    def load(self, path, device, precision):
        return DummyModel(self.scale).to(device).to(precision), None

    def release(self):
        pass


@pytest.fixture
def synthetic_video(tmp_path):
    path = tmp_path / "input.mp4"
    _make_synthetic_video(path)
    return path


def test_probe_video_returns_dimensions_and_fps(synthetic_video):
    probe = probe_video(str(synthetic_video))
    assert probe.width == FRAME_WIDTH
    assert probe.height == FRAME_HEIGHT
    assert probe.fps == pytest.approx(FPS, abs=0.1)
    assert probe.codec == "vp9"


def test_decode_frames_yields_every_frame_in_order(synthetic_video):
    frames = list(decode_frames(str(synthetic_video)))
    assert len(frames) == FRAME_COUNT
    for index, (frame_index, rgb) in enumerate(frames):
        assert frame_index == index
        assert rgb.shape == (FRAME_HEIGHT, FRAME_WIDTH, 3)
        assert rgb.dtype == np.uint8


def test_decode_frames_respects_start_and_end_bounds(synthetic_video):
    frames = list(decode_frames(str(synthetic_video), start_frame=2, end_frame=4))
    assert [index for index, _ in frames] == [2, 3, 4]


def test_encode_video_produces_playable_file_with_correct_dimensions(tmp_path):
    width, height, count = 40, 30, 4
    frames = (np.full((height, width, 3), 200, dtype=np.uint8) for _ in range(count))
    destination = tmp_path / "out.mp4"
    result = encode_video(
        frames,
        str(destination),
        fps=10.0,
        width=width,
        height=height,
    )
    assert result == str(destination)
    assert destination.is_file()
    probe = probe_video(str(destination))
    assert probe.width == width
    assert probe.height == height
    assert probe.fps == pytest.approx(10.0, abs=0.1)


def test_encode_video_atomic_rename_no_tmp_left_on_failure(tmp_path):
    destination = tmp_path / "broken.mp4"
    unrelated = Path(f"{destination}.tmp")
    unrelated.write_text("belongs to the user", encoding="utf-8")

    def bad_frames():
        yield np.full((64, 64, 3), 100, dtype=np.uint8)
        raise RuntimeError("simulated mid-encode failure")

    # SVT-AV1 fails to allocate for tiny frames on the Windows runner.
    with pytest.raises(RuntimeError, match="simulated"):
        encode_video(bad_frames(), str(destination), fps=5.0, width=64, height=64)
    assert not destination.exists()
    assert unrelated.read_text(encoding="utf-8") == "belongs to the user"
    assert not list(tmp_path.glob(".broken.mp4.localsr-*.tmp"))


def test_rgb_to_tensor_and_back_round_trip():
    rgb = np.array([[[10, 20, 30], [40, 50, 60]]], dtype=np.uint8)
    tensor = rgb_to_tensor(rgb)
    assert tensor.shape == (3, 1, 2)
    assert tensor.dtype == torch.float32
    back = uint8_chw_to_rgb_hwc((tensor * 255).byte().numpy())
    assert back.shape == (1, 2, 3)
    assert np.array_equal(back, rgb)


def test_run_video_job_upscales_every_frame(synthetic_video, tmp_path):
    scale = 2
    adapter = DummyAdapter(scale)
    engine = InferenceEngine(adapter)
    output = tmp_path / "upscaled.mp4"

    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path="dummy",
        output_video_path=str(output),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
    )

    started = []
    completed = []
    progress_events = []

    result = run_video_job(
        config=config,
        engine=engine,
        cancel_event=threading.Event(),
        frame_started_cb=lambda idx, total: started.append((idx, total)),
        frame_completed_cb=lambda idx, total, b64: completed.append((idx, total, b64)),
        progress_cb=lambda done, total, elapsed, _remaining: progress_events.append(
            (done, total, elapsed)
        ),
    )

    assert result.frames_processed == FRAME_COUNT
    assert output.is_file()
    probe = probe_video(str(output))
    assert probe.width == FRAME_WIDTH * scale
    assert probe.height == FRAME_HEIGHT * scale
    assert probe.fps == pytest.approx(FPS, abs=0.1)

    # The first decode of the output should yield the same number of frames.
    out_frames = list(decode_frames(str(output)))
    assert len(out_frames) == FRAME_COUNT

    # frame_started_cb fired once per frame, in order.
    assert [idx for idx, _ in started] == list(range(FRAME_COUNT))
    # frame_completed_cb fired once per frame.
    assert len(completed) == FRAME_COUNT
    # progress_cb fired at least once per frame.
    assert len(progress_events) >= FRAME_COUNT
    assert progress_events[-1][0] == FRAME_COUNT


def test_frame_video_respects_smaller_requested_scale(synthetic_video, tmp_path):
    """A native 4x model can produce the 2x/3x dimensions shown by the UI."""
    adapter = DummyAdapter(scale=4)
    engine = InferenceEngine(adapter)
    output = tmp_path / "requested-2x.mp4"
    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path="dummy",
        output_video_path=str(output),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        output_scale=2,
    )
    result = run_video_job(config, engine, threading.Event())
    probe = probe_video(result.output_path)
    assert (probe.width, probe.height) == (FRAME_WIDTH * 2, FRAME_HEIGHT * 2)


def test_a_video_that_does_not_fit_is_refused_before_any_frame_and_leaves_nothing(
    synthetic_video, tmp_path, monkeypatch
):
    import shutil

    from localsr.core import disk_space

    monkeypatch.delenv("LOCALSR_DISK_RESERVE_BYTES")

    monkeypatch.setattr(
        disk_space,
        "disk_usage",
        lambda _path: shutil._ntuple_diskusage(100 * 10**9, 99 * 10**9, 10**9),
    )
    adapter = DummyAdapter(2)
    folder = tmp_path / "out"
    folder.mkdir()
    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path="dummy",
        output_video_path=str(folder / "clip.mp4"),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
    )
    with pytest.raises(disk_space.DiskFullError, match="Not enough free disk space"):
        run_video_job(config, InferenceEngine(adapter), threading.Event())
    assert list(folder.iterdir()) == []


def test_frame_video_rejects_scale_above_model_native_scale(synthetic_video, tmp_path):
    adapter = DummyAdapter(scale=2)
    engine = InferenceEngine(adapter)
    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path="dummy",
        output_video_path=str(tmp_path / "invalid.mp4"),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        output_scale=4,
    )
    with pytest.raises(ValueError, match="native 2×"):
        run_video_job(config, engine, threading.Event())


def test_run_video_job_cancel_stops_before_encode(synthetic_video, tmp_path):
    scale = 2
    adapter = DummyAdapter(scale)
    engine = InferenceEngine(adapter)
    output = tmp_path / "cancelled.mp4"

    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path="dummy",
        output_video_path=str(output),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
    )

    cancel_event = threading.Event()
    cancel_event.set()
    with pytest.raises(InterruptedError, match="[Cc]ancelled"):
        run_video_job(config=config, engine=engine, cancel_event=cancel_event)
    assert not output.exists()
    assert not (tmp_path / "cancelled.mp4.tmp").exists()


def test_video_job_protocol_messages_include_video_specific_types():
    from localsr.protocol.messages import (
        VideoFrameCompleted,
        VideoFrameStarted,
        VideoJobCompleted,
    )

    started = VideoFrameStarted(job_id="j1", frame_index=3, total_frames=10)
    completed = VideoFrameCompleted(
        job_id="j1",
        frame_index=3,
        total_frames=10,
        frames_processed=4,
        elapsed_seconds=12.5,
        estimated_remaining_seconds=25.0,
        jpeg_base64="",
    )
    job_done = VideoJobCompleted(
        job_id="j1",
        output_path="/tmp/out.mp4",
        frames_processed=10,
        elapsed_seconds=40.0,
        inference_seconds=38.0,
    )

    import json

    assert json.loads(started.to_json())["type"] == "video_frame_started"
    assert json.loads(completed.to_json())["type"] == "video_frame_completed"
    assert json.loads(job_done.to_json())["type"] == "video_job_completed"


def test_deflicker_reduces_low_amplitude_static_flicker():
    """Reduce subtle output shimmer on a static source without breaking cuts."""
    from localsr.core.video_pipeline import _deflicker_frames

    rng = np.random.default_rng(17)
    src = np.full((24, 24, 3), 100, dtype=np.uint8)
    raw = [
        np.clip(100.0 + rng.normal(0.0, 6.0, (24, 24, 3)), 0, 255).round().astype(np.uint8)
        for _ in range(10)
    ]
    cancel = threading.Event()
    result = list(
        _deflicker_frames(zip(raw, [src] * 10, strict=True), window=3, cancel_event=cancel)
    )
    assert len(result) == 10
    raw_diff = float(
        np.mean([np.abs(raw[i].astype(np.float32) - raw[i - 1]).mean() for i in range(1, 10)])
    )
    out_diff = float(
        np.mean([np.abs(result[i].astype(np.float32) - result[i - 1]).mean() for i in range(1, 10)])
    )
    assert out_diff < raw_diff * 0.65


def test_deflicker_preserves_genuine_motion():
    """When a value steps and stays changed, deflicker preserves the step."""
    from localsr.core.video_pipeline import _deflicker_frames

    frames = [
        np.full((4, 4, 3), 10, dtype=np.uint8),
        np.full((4, 4, 3), 10, dtype=np.uint8),
        np.full((4, 4, 3), 100, dtype=np.uint8),
        np.full((4, 4, 3), 100, dtype=np.uint8),
        np.full((4, 4, 3), 100, dtype=np.uint8),
    ]
    cancel = threading.Event()
    result = list(_deflicker_frames(iter(frames), window=3, cancel_event=cancel))
    assert len(result) == 5
    # The first frames should be dark, the last frames should be bright.
    assert result[0].mean() < 30
    assert result[-1].mean() > 80


def test_deflicker_window_is_accepted_for_compatibility():
    """``window`` stays accepted for request compatibility and does not alter output."""
    from localsr.core.video_pipeline import _deflicker_frames

    frames = [np.full((16, 16, 3), 40, dtype=np.uint8) for _ in range(5)]
    out_one = list(_deflicker_frames(iter(frames), window=1, cancel_event=threading.Event()))
    out_nine = list(_deflicker_frames(iter(frames), window=9, cancel_event=threading.Event()))
    assert len(out_one) == len(out_nine) == 5
    for a, b in zip(out_one, out_nine, strict=True):
        np.testing.assert_array_equal(a, b)


def test_deflicker_keeps_only_a_bounded_streaming_window():
    """Long videos must not retain every restored frame in memory."""
    import gc
    import weakref

    from localsr.core.video_pipeline import _deflicker_frames

    references = []

    def frames():
        for value in range(40):
            gc.collect()
            assert sum(reference() is not None for reference in references) <= 5
            frame = np.full((8, 8, 3), value, dtype=np.uint8)
            references.append(weakref.ref(frame))
            yield frame

    for _ in _deflicker_frames(frames(), window=3, cancel_event=threading.Event()):
        pass


def test_video_job_request_includes_deflicker_fields():
    import json

    from localsr.protocol.messages import VideoJobRequest

    req = VideoJobRequest(
        job_id="j1",
        video_path="/tmp/test.mp4",
        model_path="/tmp/general.pth",
        output_video_path="/tmp/out.mp4",
        container="mp4",
        crf=18,
        fps=None,
        device="cpu",
        tile_size=128,
        halo=16,
        precision="fp32",
        safe_memory=True,
        deflicker=True,
        deflicker_window=3,
    )
    data = json.loads(req.to_json())["data"]
    assert data["deflicker"] is True
    assert data["deflicker_window"] == 3


def test_encode_video_remuxes_source_audio(tmp_path):
    import av
    import numpy as np

    from localsr.core.video_io import encode_video, probe_video

    source = tmp_path / "with-audio.mp4"
    container = av.open(str(source), mode="w")
    video = container.add_stream("libvpx-vp9", rate=8)
    video.width, video.height, video.pix_fmt = 64, 48, "yuv420p"
    audio = container.add_stream("libopus", rate=48000)
    for index in range(8):
        rgb = np.full((48, 64, 3), index * 20, dtype=np.uint8)
        for packet in video.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
            container.mux(packet)
        samples = (np.sin(np.linspace(0, 3.14, 6000)) * 8000).astype(np.int16)
        frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = 48000
        for packet in audio.encode(frame):
            container.mux(packet)
    for stream in (video, audio):
        for packet in stream.encode():
            container.mux(packet)
    container.close()

    frames = (np.full((96, 128, 3), i * 20, dtype=np.uint8) for i in range(8))
    destination = tmp_path / "out.mp4"
    encode_video(
        frames,
        str(destination),
        fps=8,
        width=128,
        height=96,
        audio_source=str(source),
    )
    assert destination.is_file()
    assert probe_video(str(destination)).frame_count == 8
    with av.open(str(destination)) as result:
        kinds = {stream.type for stream in result.streams}
    assert "audio" in kinds

    # A source without audio still encodes a valid silent video.
    silent = tmp_path / "silent.mp4"
    frames = (np.full((96, 128, 3), 40, dtype=np.uint8) for _ in range(4))
    encode_video(
        frames,
        str(silent),
        fps=8,
        width=128,
        height=96,
        audio_source=str(destination.with_name("missing.mp4")),
    )
    assert silent.is_file()


@pytest.mark.parametrize("container_format", ["mp4", "matroska"])
def test_generated_video_preserves_frame_count_timestamps_and_speed(tmp_path, container_format):
    suffix = "mp4" if container_format == "mp4" else "mkv"
    destination = tmp_path / f"timing.{suffix}"
    frame_count = 9
    fps = 30000 / 1001
    frames = (np.full((24, 32, 3), index * 10, dtype=np.uint8) for index in range(frame_count))
    encode_video(
        frames,
        str(destination),
        fps=fps,
        container_format=container_format,
        width=32,
        height=24,
    )

    decoded = list(decode_frames(str(destination)))
    assert len(decoded) == frame_count
    with av.open(str(destination)) as result:
        stream = next(stream for stream in result.streams if stream.type == "video")
        timestamps = [
            float(frame.pts * frame.time_base)
            for frame in result.decode(stream)
            if frame.pts is not None and frame.time_base is not None
        ]
    assert timestamps == sorted(timestamps)
    assert timestamps[-1] == pytest.approx((frame_count - 1) / fps, abs=0.02)
    assert probe_video(str(destination)).duration_seconds == pytest.approx(
        frame_count / fps, abs=0.08
    )


def test_trimmed_video_has_exact_range_and_synchronized_audio(tmp_path):
    synthetic_video = _make_synthetic_video_with_audio(tmp_path / "trim-source.mp4")
    adapter = DummyAdapter(scale=2)
    engine = InferenceEngine(adapter)
    output = tmp_path / "trimmed.mkv"
    started = []
    completed = []
    result = run_video_job(
        VideoJobConfig(
            video_path=str(synthetic_video),
            model_path="dummy",
            output_video_path=str(output),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=4,
            safe_memory=False,
            container="matroska",
            start_frame=2,
            end_frame=4,
        ),
        engine,
        threading.Event(),
        frame_started_cb=lambda index, total: started.append((index, total)),
        frame_completed_cb=lambda index, total, _preview: completed.append((index, total)),
    )
    assert result.frames_processed == 3
    assert started == [(0, 3), (1, 3), (2, 3)]
    assert completed == [(0, 3), (1, 3), (2, 3)]
    assert len(list(decode_frames(str(output)))) == 3
    with av.open(str(output)) as container:
        assert {stream.type for stream in container.streams} == {"video", "audio"}
        assert float(container.duration) / 1_000_000 < 0.6


def test_mkv_remuxes_compatible_generated_subtitles(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg CLI is unavailable for subtitle fixture generation")
    video = _make_synthetic_video(tmp_path / "plain.mp4")
    subtitles = tmp_path / "fixture.srt"
    subtitles.write_text(
        "1\n00:00:00,000 --> 00:00:00,400\nLocalSR fixture\n",
        encoding="utf-8",
    )
    source = tmp_path / "subtitled.mkv"
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video),
            "-i",
            str(subtitles),
            "-map",
            "0:v:0",
            "-map",
            "1:0",
            "-c:v",
            "copy",
            "-c:s",
            "srt",
            str(source),
        ],
        check=True,
    )
    output = tmp_path / "subtitled-output.mkv"
    encode_video(
        (np.zeros((24, 32, 3), dtype=np.uint8) for _ in range(FRAME_COUNT)),
        str(output),
        fps=FPS,
        container_format="matroska",
        width=32,
        height=24,
        audio_source=str(source),
    )
    with av.open(str(output)) as result:
        assert any(stream.type == "subtitle" for stream in result.streams)


def test_remux_failure_names_stage_and_cleans_every_temporary(tmp_path, monkeypatch):
    import localsr.core.video_io as video_io

    source = tmp_path / "source.mp4"
    source.write_bytes(b"exists")
    destination = tmp_path / "failure.mp4"

    def fail_remux(*_args, **_kwargs):
        raise VideoStageError("audio remux", "fixture failure")

    monkeypatch.setattr(video_io, "_remux_source_streams", fail_remux)
    with pytest.raises(VideoStageError, match="audio remux.*fixture failure"):
        encode_video(
            (np.zeros((24, 32, 3), dtype=np.uint8) for _ in range(2)),
            str(destination),
            fps=5,
            width=32,
            height=24,
            audio_source=str(source),
        )
    assert not destination.exists()
    assert not list(tmp_path.glob(".failure.mp4.localsr-*.tmp"))


def test_face_aware_video_runs_frames_without_a_face_on_the_general_model(
    synthetic_video, tmp_path, monkeypatch
):
    """The face checkpoint is loaded last; a frame without faces must still use the other."""
    from localsr.core import video_pipeline
    from localsr.core.face_detection import FaceBox, FaceMask

    class Constant(nn.Module):
        def __init__(self, scale, color):
            super().__init__()
            self.scale, self.color = scale, color

        def forward(self, x):
            _, _, height, width = x.shape
            return torch.full((1, 3, height * self.scale, width * self.scale), self.color)

    class TwoModels(DummyAdapter):
        def load(self, path, device, precision):
            color = 0.9 if "face" in path else 0.1
            return Constant(self.scale, color).to(device).to(precision), None

    adapter = TwoModels(2)
    engine = InferenceEngine(adapter)
    faces_in = {0: True, 1: False, 2: True, 3: False, 4: False, 5: False}
    calls = []

    def detect(rgb, cancel_event=None):
        index = len(calls)
        calls.append(index)
        full = np.ones(rgb.shape[:2], dtype=bool)
        if faces_in[index]:
            return FaceMask(mask=full, boxes=(FaceBox(0, 0, rgb.shape[1], rgb.shape[0], 1.0),))
        return FaceMask(mask=~full, boxes=())

    monkeypatch.setattr(video_pipeline, "detect_faces", detect)
    output = tmp_path / "faces.mp4"
    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path="general.pth",
        output_video_path=str(output),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        face_model_path="face.pth",
        face_model_info=adapter.model_info,
        face_fidelity=1.0,
        face_detection_interval=0,
    )
    run_video_job(config=config, engine=engine, cancel_event=threading.Event())
    means = [float(rgb.mean()) for _, rgb in decode_frames(str(output))]
    expected = [True, False, True, False, False, False]
    assert [mean > 128 for mean in means] == expected, means


def test_video_restore_without_fix_stages_runs_only_video_options(tmp_path):
    from test_frame_interpolation import RecordingSynthesizer

    source = _make_synthetic_video_with_audio(tmp_path / "source_audio.mp4", frames=4, fps=8)

    class FailOnLoadAdapter:
        def load(self, path, device, precision):
            raise AssertionError(f"Unexpected model load: {path}")

        def release(self):
            pass

    engine = InferenceEngine(FailOnLoadAdapter())
    output = tmp_path / "restore_options_only.mp4"
    config = VideoJobConfig(
        video_path=str(source),
        model_path="",
        output_video_path=str(output),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        output_scale=1,
        audio_path=str(source),
        deflicker=True,
        interpolation="x2",
        interpolation_order="after_upscale",
        preprocess_stages=(),
    )
    result = run_video_job(
        config=config,
        engine=engine,
        cancel_event=threading.Event(),
        synthesizer=RecordingSynthesizer(),
    )
    assert result.frames_processed == 4
    probe = probe_video(str(output))
    assert (probe.width, probe.height) == (FRAME_WIDTH, FRAME_HEIGHT)
    assert len(list(decode_frames(str(output)))) == 8


def test_video_restore_at_1x_preserves_dimensions_frames_timing_and_audio(tmp_path):
    source = _make_synthetic_video_with_audio(tmp_path / "source_audio.mp4", frames=8, fps=8)
    adapter = DummyAdapter(scale=1)
    engine = InferenceEngine(adapter)
    output = tmp_path / "restored_1x.mp4"
    config = VideoJobConfig(
        video_path=str(source),
        model_path="restore.pth",
        output_video_path=str(output),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        output_scale=1,
        audio_path=str(source),
    )
    run_video_job(config=config, engine=engine, cancel_event=threading.Event())
    probe = probe_video(str(output))
    assert (probe.width, probe.height) == (FRAME_WIDTH, FRAME_HEIGHT)
    assert probe.fps == pytest.approx(8.0, abs=0.2)
    frames = list(decode_frames(str(output)))
    assert len(frames) == 8
    with av.open(str(output)) as container:
        assert any(s.type == "audio" for s in container.streams)


def test_video_fix_first_and_upscale_with_1x_and_interpolation_and_unstable_fallback(
    tmp_path,
):
    from test_frame_interpolation import RecordingSynthesizer

    from localsr.core.inference import UnstableRestorationError
    from localsr.core.video_pipeline import VideoFixStage

    source = _make_synthetic_video_with_audio(tmp_path / "source_audio.mp4", frames=4, fps=8)

    class AddColorModel(nn.Module):
        def __init__(self, scale, delta=0.0, unstable=False):
            super().__init__()
            self.scale = scale
            self.delta = delta
            self.unstable = unstable

        def forward(self, x):
            if self.unstable:
                raise UnstableRestorationError("black frame")
            y = torch.nn.functional.interpolate(x, scale_factor=self.scale, mode="nearest")
            return (y + self.delta).clamp(0.0, 1.0)

    info_1x = DummyAdapter(1).model_info
    info_2x = DummyAdapter(2).model_info

    class MultiAdapter:
        def __init__(self):
            self.loaded = []

        def load(self, path, device, precision):
            self.loaded.append(path)
            if "unstable" in path:
                return AddColorModel(1, unstable=True).to(device).to(precision), info_1x
            if "fix" in path:
                return AddColorModel(1, delta=0.1).to(device).to(precision), info_1x
            return AddColorModel(2, delta=0.0).to(device).to(precision), info_2x

        def release(self):
            pass

    adapter = MultiAdapter()
    engine = InferenceEngine(adapter)

    # 1) Fix stage (1x) + 2x primary skipped at output_scale=1 + RIFE x2 interpolation + audio
    out_1x = tmp_path / "fix_1x_interp.mp4"
    config_1x = VideoJobConfig(
        video_path=str(source),
        model_path="upscale2x.pth",
        output_video_path=str(out_1x),
        model_info=info_2x,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        output_scale=1,
        audio_path=str(source),
        interpolation="x2",
        interpolation_order="after_upscale",
        preprocess_stages=(
            VideoFixStage(
                model_path="fix_noise.pth",
                model_info=info_1x,
                model_id="scunet_color_real_psnr",
                halo=8,
                fix="noise",
                time_factor=1.0,
            ),
        ),
    )
    run_video_job(
        config=config_1x,
        engine=engine,
        cancel_event=threading.Event(),
        synthesizer=RecordingSynthesizer(),
    )
    assert "upscale2x.pth" not in adapter.loaded
    probe = probe_video(str(out_1x))
    assert (probe.width, probe.height) == (FRAME_WIDTH, FRAME_HEIGHT)
    assert len(list(decode_frames(str(out_1x)))) == 8  # 4 frames x2 interpolated -> 8 frames
    with av.open(str(out_1x)) as container:
        assert any(s.type == "audio" for s in container.streams)

    # 2) Unstable fix stage skips gracefully with a warning and still completes.
    warnings: list[str] = []
    out_warn = tmp_path / "unstable_fix.mp4"
    config_warn = VideoJobConfig(
        video_path=str(source),
        model_path="upscale2x.pth",
        output_video_path=str(out_warn),
        model_info=info_2x,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        output_scale=2,
        preprocess_stages=(
            VideoFixStage(
                model_path="unstable_fix.pth",
                model_info=info_1x,
                model_id="fbcnn_color",
                halo=8,
                fix="jpeg",
                time_factor=1.0,
            ),
        ),
    )
    run_video_job(
        config=config_warn,
        engine=engine,
        cancel_event=threading.Event(),
        warning_callback=warnings.append,
    )
    assert len(warnings) == 1
    assert "skipped" in warnings[0]
    probe_warn = probe_video(str(out_warn))
    assert (probe_warn.width, probe_warn.height) == (FRAME_WIDTH * 2, FRAME_HEIGHT * 2)


def test_worker_server_runs_video_job_with_stages_payload(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from localsr.core.model_catalog import CatalogModel, ModelPurpose
    from localsr.worker.server import WorkerServer

    source = _make_synthetic_video(tmp_path / "in.mp4", frames=2, fps=8)
    fix_file = tmp_path / "fix.pth"
    primary_file = tmp_path / "primary.pth"
    fix_file.write_bytes(b"fix")
    primary_file.write_bytes(b"primary")

    fake_catalog = {
        "fix_model": CatalogModel(
            model_id="fix_model",
            name="Fix",
            filename="fix.pth",
            description="Fix",
            size_bytes=3,
            sha256="0" * 64,
            download_url="https://example.com/fix.pth",
            architecture="SCUNet",
            native_scale=1,
            purposes=(ModelPurpose.DENOISE,),
            recommended_halo=8,
            time_factor=1.5,
        ),
        "primary_model": CatalogModel(
            model_id="primary_model",
            name="Primary",
            filename="primary.pth",
            description="Primary",
            size_bytes=7,
            sha256="0" * 64,
            download_url="https://example.com/primary.pth",
            architecture="SPAN",
            native_scale=2,
            purposes=(ModelPurpose.GENERAL,),
            recommended_halo=8,
            time_factor=2.0,
        ),
    }
    info_1x = DummyAdapter(1).model_info
    info_2x = DummyAdapter(2).model_info

    class InspectAdapter:
        def inspect(self, path):
            return info_1x if "fix" in path else info_2x

        def load(self, path, device, precision):
            return DummyModel(1 if "fix" in path else 2).to(device).to(precision), None

        def release(self):
            pass

    captured = {}
    sent = []

    def fake_run_video_job(config, **_kwargs):
        captured["config"] = config
        return SimpleNamespace(
            output_path=config.output_video_path,
            frames_processed=2,
            elapsed_seconds=0.1,
            inference_seconds=0.1,
            partial=False,
            kept_seconds=0.0,
            kept_frames=0,
            notes=[],
        )

    monkeypatch.setattr("localsr.worker.server.run_video_job", fake_run_video_job)
    monkeypatch.setattr("localsr.worker.server.CATALOG_BY_ID", fake_catalog)
    monkeypatch.setattr("localsr.worker.server.send_message", sent.append)
    monkeypatch.setattr("localsr.worker.server.require_video_room", lambda *a, **kw: None)

    server = WorkerServer()
    server.model_adapter = InspectAdapter()
    server.engine = InferenceEngine(server.model_adapter)
    out = tmp_path / "out.mp4"
    server._run_video_job(
        "job-1",
        {
            "video_path": str(source),
            "model_path": str(primary_file),
            "model_id": "primary_model",
            "output_video_path": str(out),
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 128,
            "halo": 8,
            "safe_memory": False,
            "output_scale": 2,
            "stages": [
                {
                    "kind": "restore",
                    "model_id": "fix_model",
                    "model_path": str(fix_file),
                    "role": "fix",
                    "fix": "noise",
                },
                {
                    "kind": "upscale",
                    "model_id": "primary_model",
                    "model_path": str(primary_file),
                    "role": "primary",
                },
            ],
        },
    )
    cfg = captured["config"]
    assert len(cfg.preprocess_stages) == 1
    assert cfg.preprocess_stages[0].model_id == "fix_model"
    assert cfg.preprocess_stages[0].time_factor == pytest.approx(1.5)
    from localsr.protocol.messages import VideoJobCompleted

    assert cfg.primary_time_factor == pytest.approx(2.0)
    assert isinstance(sent[-1], VideoJobCompleted)
    assert sent[-1].output_path == str(out)


def test_1x_upscale_video_never_loads_or_calls_sr_model_and_runs_fix_and_audio(tmp_path):
    from localsr.core.video_pipeline import VideoFixStage

    source = _make_synthetic_video_with_audio(tmp_path / "source_audio.mp4", frames=4, fps=8)
    info_1x = DummyAdapter(1).model_info
    info_4x = DummyAdapter(4).model_info

    sr_calls = []

    class FixModel(nn.Module):
        def forward(self, x):
            sr_calls.append("fix_forward")
            return (x + 0.05).clamp(0.0, 1.0)

    class TrackingAdapter:
        def __init__(self):
            self.loaded = []

        def load(self, path, device, precision):
            self.loaded.append(path)
            if "upscale" in path:
                raise AssertionError(f"SR model {path} must not be loaded at 1x")
            return FixModel().to(device).to(precision), info_1x

        def release(self):
            pass

    class TrackingAudioDenoiser:
        def __init__(self):
            self.calls = 0

        def denoise_channels(self, samples, *, cancel_event=None, progress_cb=None):
            self.calls += 1
            return samples

    adapter = TrackingAdapter()
    denoiser = TrackingAudioDenoiser()
    engine = InferenceEngine(adapter)
    output = tmp_path / "upscale_1x.mp4"
    config = VideoJobConfig(
        video_path=str(source),
        model_path="upscale_x4.pth",
        output_video_path=str(output),
        model_info=info_4x,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        output_scale=1,
        audio_path=str(source),
        audio_denoise=True,
        audio_denoiser=denoiser,
        preprocess_stages=(
            VideoFixStage(
                model_path="fix_blur.pth",
                model_info=info_1x,
                model_id="nafnet_gopro_deblur",
                halo=8,
                fix="blur",
                time_factor=1.0,
            ),
        ),
    )
    result = run_video_job(config, engine, threading.Event())
    assert result.frames_processed == 4
    assert adapter.loaded == ["fix_blur.pth"]
    assert sr_calls == ["fix_forward"] * 4
    assert denoiser.calls > 0
    probe = probe_video(str(output))
    assert (probe.width, probe.height) == (FRAME_WIDTH, FRAME_HEIGHT)
    with av.open(str(output)) as container:
        assert any(s.type == "audio" for s in container.streams)


def test_worker_server_1x_upscale_skips_inspecting_sr_model(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from localsr.core.model_catalog import CatalogModel, ModelPurpose
    from localsr.worker.server import WorkerServer

    source = _make_synthetic_video(tmp_path / "in.mp4", frames=2, fps=8)
    fix_file = tmp_path / "fix.pth"
    fix_file.write_bytes(b"fix")

    fake_catalog = {
        "fix_model": CatalogModel(
            model_id="fix_model",
            name="Fix",
            filename="fix.pth",
            description="Fix",
            size_bytes=3,
            sha256="0" * 64,
            download_url="https://example.com/fix.pth",
            architecture="SCUNet",
            native_scale=1,
            purposes=(ModelPurpose.DENOISE,),
            recommended_halo=8,
            time_factor=1.5,
        ),
    }
    info_1x = DummyAdapter(1).model_info
    inspected = []

    class InspectAdapter:
        def inspect(self, path):
            inspected.append(path)
            if "missing_upscaler" in path:
                raise AssertionError("Unused 4x upscaler must not be inspected at 1x")
            return info_1x

        def release(self):
            pass

    captured = {}
    sent = []

    def fake_run_video_job(config, **_kwargs):
        captured["config"] = config
        return SimpleNamespace(
            output_path=config.output_video_path,
            frames_processed=2,
            elapsed_seconds=0.1,
            inference_seconds=0.1,
            partial=False,
            kept_seconds=0.0,
            kept_frames=0,
            notes=[],
        )

    monkeypatch.setattr("localsr.worker.server.run_video_job", fake_run_video_job)
    monkeypatch.setattr("localsr.worker.server.CATALOG_BY_ID", fake_catalog)
    monkeypatch.setattr("localsr.worker.server.send_message", sent.append)

    server = WorkerServer()
    server.model_adapter = InspectAdapter()
    server.engine = InferenceEngine(server.model_adapter)
    out = tmp_path / "out_1x.mp4"
    server._run_video_job(
        "job-1x",
        {
            "video_path": str(source),
            "model_path": str(tmp_path / "missing_upscaler.pth"),
            "output_video_path": str(out),
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 128,
            "halo": 8,
            "safe_memory": False,
            "output_scale": 1,
            "stages": [
                {
                    "kind": "restore",
                    "model_id": "fix_model",
                    "model_path": str(fix_file),
                    "role": "fix",
                    "fix": "noise",
                },
                {
                    "kind": "upscale",
                    "model_id": "span_photo_x4",
                    "model_path": str(tmp_path / "missing_upscaler.pth"),
                    "role": "primary",
                },
            ],
        },
    )
    cfg = captured["config"]
    assert inspected == [str(fix_file)]
    assert cfg.model_path == ""
    assert cfg.model_info is None
    assert len(cfg.preprocess_stages) == 1


@pytest.mark.parametrize(("codec", "container"), [("av1", "mp4"), ("vp9", "mkv"), ("ffv1", "mkv")])
@pytest.mark.parametrize("start", [0, 2])
def test_stopped_encoder_keeps_playable_trimmed_video_and_audio(tmp_path, codec, container, start):
    source = _make_synthetic_video_with_audio(tmp_path / "source.mp4", frames=16, fps=8)
    frames = decode_timed_frames(str(source), start_frame=start)

    def interrupted():
        for index, frame in enumerate(frames):
            if index == 4:
                raise InterruptedError("stopped")
            yield frame

    output = encode_video(
        interrupted(),
        str(tmp_path / f"output.{container}"),
        fps=8,
        container_format=container,
        video_codec=codec,
        width=FRAME_WIDTH,
        height=FRAME_HEIGHT,
        audio_source=str(source),
        keep_partial=True,
    )
    assert "_partial_0m00s" in output
    with av.open(output) as result:
        video = result.streams.video[0]
        assert len(list(result.decode(video))) == 4
    with av.open(output) as result:
        audio = result.streams.audio[0]
        samples = sum(frame.samples for frame in result.decode(audio))
        assert abs(samples / audio.codec_context.sample_rate - 0.5) <= 1 / 8


def test_video_job_reports_a_kept_prefix(synthetic_video, tmp_path):
    adapter = DummyAdapter(2)
    cancel = threading.Event()
    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path="dummy",
        output_video_path=str(tmp_path / "output.mp4"),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
    )

    def stop(index, total):
        if index >= 4:
            cancel.set()

    result = run_video_job(config, InferenceEngine(adapter), cancel, frame_started_cb=stop)
    assert result.partial
    assert result.kept_seconds > 0
    assert Path(result.output_path).is_file()
    assert 0 < len(decode_frames(result.output_path)) < FRAME_COUNT
    assert not Path(config.output_video_path).exists()


def test_stopped_subtitle_packet_is_cut_at_both_ends():
    from localsr.core.video_io import _next_trimmed_packet

    packet = av.Packet(b"caption")
    packet.time_base = Fraction(1, 1000)
    packet.pts = packet.dts = 500
    packet.duration = 2000
    result = _next_trimmed_packet(iter([packet]), 1.0, 2.0, cut_durations=True)
    assert result is packet
    assert packet.pts == 0
    assert packet.duration == 1000


def test_trimmed_packet_excludes_packet_at_float_rounded_end_boundary():
    from localsr.core.video_io import _next_trimmed_packet

    # 0.16 + 0.56 == 0.7200000000000001 in IEEE-754 float, which must not admit a packet
    # starting at the exact 0.720 s clip end.
    packet = av.Packet(b"audio")
    packet.time_base = Fraction(1, 1000)
    packet.pts = packet.dts = 720
    packet.duration = 96
    assert _next_trimmed_packet(iter([packet]), 0.16, 0.16 + 0.56) is None


def test_trimmed_video_shortens_straddling_subtitle_duration(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg CLI is unavailable for subtitle fixture generation")

    srt = tmp_path / "subs.srt"
    srt.write_text(
        "1\n00:00:00,200 --> 00:00:02,000\nFirst straddling start\n\n"
        "2\n00:00:00,600 --> 00:00:02,500\nSecond straddling start\n\n"
        "3\n00:00:02,600 --> 00:00:03,500\nThird inside\n",
        encoding="utf-8",
    )
    src = tmp_path / "src_subs.mkv"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x48:rate=25:duration=4",
            "-i",
            str(srt),
            "-c:v",
            "ffv1",
            "-c:s",
            "subrip",
            str(src),
        ],
        check=True,
    )
    trimmed_frames = list(decode_timed_frames(str(src), start_frame=25, end_frame=74))
    out = tmp_path / "trimmed_subs.mkv"
    encode_video(
        trimmed_frames,
        str(out),
        fps=25.0,
        container_format="mkv",
        video_codec="ffv1",
        width=64,
        height=48,
        audio_source=str(src),
    )
    with av.open(str(out)) as container:
        sub_stream = next(s for s in container.streams if s.type == "subtitle")
        packets = [
            (
                float(p.pts * p.time_base),
                float(p.duration * p.time_base),
            )
            for p in container.demux(sub_stream)
            if p.pts is not None and p.duration is not None
        ]
    # Trimmed window is [1.0s, 3.0s]:
    # [0.2..2.0] -> pts=0.0, dur=1.0
    # [0.6..2.5] -> pts=0.0, dur=1.5
    # [2.6..3.5] -> pts=1.6, dur=0.4 (clipped at 3.0s)
    assert len(packets) == 3
    assert packets[0][0] == pytest.approx(0.0, abs=0.02)
    assert packets[0][1] == pytest.approx(1.0, abs=0.02)
    assert packets[1][0] == pytest.approx(0.0, abs=0.02)
    assert packets[1][1] == pytest.approx(1.5, abs=0.02)
    assert packets[2][0] == pytest.approx(1.6, abs=0.02)
    assert packets[2][1] == pytest.approx(0.4, abs=0.02)


def test_encoder_shutdown_flushes_before_close_even_on_failure():
    from localsr.core.video_io import _close_encoder

    events = []

    class Stream:
        def encode(self):
            events.append("flush")
            return ["packet"]

    class Container:
        def close(self):
            events.append("close")

    def mux(packet):
        events.append(packet)
        raise ValueError("mux failed")

    with pytest.raises(ValueError, match="mux failed"):
        _close_encoder(Container(), Stream(), mux)
    assert events == ["flush", "packet", "close"]


def test_encode_video_flushes_encoder_before_close_when_frame_loop_fails(monkeypatch, tmp_path):
    import localsr.core.video_io as video_io

    events = []
    real_close = video_io._close_encoder

    def tracked_close(container, stream, mux):
        events.append("close_encoder")
        return real_close(container, stream, mux)

    monkeypatch.setattr(video_io, "_close_encoder", tracked_close)

    def failing_frames():
        yield np.zeros((32, 48, 3), dtype=np.uint8)
        raise RuntimeError("boom mid-encode")

    with pytest.raises(video_io.VideoStageError, match="boom mid-encode"):
        video_io._encode_video(
            failing_frames(),
            str(tmp_path / "failed.mp4"),
            fps=24,
            video_codec="av1",
            width=48,
            height=32,
        )
    assert events == ["close_encoder"]
    assert not list(tmp_path.iterdir())


def test_video_colour_preserves_timing_and_audio_with_sparse_keyframes(tmp_path):
    from types import SimpleNamespace

    source = _make_synthetic_video_with_audio(tmp_path / "colour-input.mp4", frames=24, fps=24)
    output = tmp_path / "colour-output.mp4"
    info = SimpleNamespace(architecture="DDColor", scale=1, in_channels=3, out_channels=3)

    class StubEngine:
        def __init__(self):
            self.calls = 0

        def load_model(self, *args):
            pass

        def switch_model(self, *args):
            pass

        def process_frame(self, *, img_tensor, **kwargs):
            self.calls += 1
            rgb = (img_tensor.numpy() * 255).astype(np.uint8)
            rgb[0] = np.maximum(rgb[0], 150)
            return rgb

    engine = StubEngine()
    config = VideoJobConfig(
        video_path=str(source),
        model_path="ddcolor.pth",
        output_video_path=str(output),
        model_info=info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        output_scale=1,
        audio_path=str(source),
        video_codec="vp9",
    )
    result = run_video_job(config, engine, threading.Event())
    assert result.frames_processed == 24
    source_frames = list(decode_timed_frames(str(source)))
    output_frames = list(decode_timed_frames(str(output)))
    assert len(output_frames) == 24
    assert [float(frame.timestamp) for frame in output_frames] == pytest.approx(
        [float(frame.timestamp) for frame in source_frames], abs=0.001
    )
    assert [float(frame.duration) for frame in output_frames] == pytest.approx(
        [float(frame.duration) for frame in source_frames], abs=0.001
    )
    assert probe_video(str(output)).fps == pytest.approx(24, abs=0.1)
    with av.open(str(output)) as container:
        assert any(stream.type == "audio" for stream in container.streams)
    assert engine.calls < 24


def test_video_colour_runs_between_other_fixes_before_upscale(tmp_path):
    from types import SimpleNamespace

    from localsr.core.video_pipeline import VideoFixStage

    source = _make_synthetic_video_with_audio(tmp_path / "ordered-input.mp4", frames=8, fps=8)
    output = tmp_path / "ordered-output.mp4"
    fix_info = SimpleNamespace(architecture="Dummy", scale=1, in_channels=3, out_channels=3)
    colour_info = SimpleNamespace(architecture="DDColor", scale=1, in_channels=3, out_channels=3)
    up_info = SimpleNamespace(architecture="Dummy", scale=2, in_channels=3, out_channels=3)

    class StageEngine:
        current = ""
        colour_calls = 0
        after_colour_calls = 0

        def load_model(self, *args):
            pass

        def switch_model(self, path):
            self.current = path

        def process_frame(self, *, img_tensor, **kwargs):
            pixels = (img_tensor.numpy() * 255).clip(0, 255).astype(np.uint8)
            if self.current == "before":
                pixels[:] = 100
            elif self.current == "colour":
                self.colour_calls += 1
                assert pixels.mean() == pytest.approx(100, abs=1)
                pixels[0] = 180
                pixels[1:] = 70
            elif self.current == "after":
                self.after_colour_calls += 1
                assert pixels[0].mean() > pixels[1].mean() + 20
            elif self.current == "up":
                pixels = np.repeat(np.repeat(pixels, 2, axis=1), 2, axis=2)
            return pixels

    engine = StageEngine()
    config = VideoJobConfig(
        video_path=str(source),
        model_path="up",
        output_video_path=str(output),
        model_info=up_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        output_scale=2,
        audio_path=str(source),
        video_codec="vp9",
        preprocess_stages=(
            VideoFixStage("before", fix_info, fix="noise"),
            VideoFixStage("colour", colour_info, fix="colour"),
            VideoFixStage("after", fix_info, fix="blur"),
        ),
    )
    events = []
    run_video_job(
        config,
        engine,
        threading.Event(),
        frame_started_cb=lambda index, total: events.append(("start", index)),
        source_frame_cb=lambda index, total, pixels: events.append(("source", index)),
    )
    assert events == [
        event for index in range(8) for event in (("start", index), ("source", index))
    ]
    assert engine.colour_calls == 1
    assert engine.after_colour_calls == 8
    probe = probe_video(str(output))
    assert (probe.width, probe.height) == (FRAME_WIDTH * 2, FRAME_HEIGHT * 2)
    assert len(list(decode_timed_frames(str(output)))) == 8


def test_video_colour_is_refused_with_hdr_preservation(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    import localsr.core.video_pipeline as video_pipeline

    source = _make_synthetic_video_with_audio(tmp_path / "hdr-colour.mp4", frames=4, fps=24)
    real_probe = video_pipeline.probe_video

    def hdr_probe(path):
        return replace(real_probe(path), hdr_format="PQ")

    monkeypatch.setattr(video_pipeline, "probe_video", hdr_probe)
    monkeypatch.setattr(video_pipeline, "validate_hdr_encoder", lambda *args: None)
    info = SimpleNamespace(architecture="DDColor", scale=1, in_channels=3, out_channels=3)
    config = VideoJobConfig(
        video_path=str(source),
        model_path="ddcolor.pth",
        output_video_path=str(tmp_path / "out.mkv"),
        model_info=info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        output_scale=1,
        hdr_mode="preserve",
    )
    with pytest.raises(ValueError, match="Colour is not yet supported with HDR"):
        run_video_job(config, SimpleNamespace(), threading.Event())


def test_the_frame_loop_is_reported_after_audio_cleanup(tmp_path):
    """After audio cleanup reaches 100 %, the frame loop must announce itself, or the
    app keeps the audio step's 100 % and shows "Saving the result" while models load."""
    from types import SimpleNamespace

    source = _make_synthetic_video_with_audio(tmp_path / "steps.mp4", frames=6, fps=24)
    info = SimpleNamespace(architecture="DDColor", scale=1, in_channels=3, out_channels=3)

    class StubEngine:
        def __init__(self):
            self.calls = 0
            self.notes = []

        def load_model(self, *args):
            pass

        def switch_model(self, *args):
            pass

        def add_note(self, note):
            self.notes.append(note)

        def process_frame(self, *, img_tensor, **kwargs):
            self.calls += 1
            return (img_tensor.numpy() * 255).astype(np.uint8)

    stages = []
    config = VideoJobConfig(
        video_path=str(source),
        model_path="ddcolor.pth",
        output_video_path=str(tmp_path / "out.mp4"),
        model_info=info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        output_scale=1,
        audio_path=str(source),
        video_codec="vp9",
    )
    run_video_job(
        config,
        StubEngine(),
        threading.Event(),
        stage_cb=lambda stage, *counts: stages.append(stage),
    )
    assert "reading_frames" in stages


def test_colour_preparation_is_counted_before_the_first_frame(tmp_path):
    from types import SimpleNamespace

    source = _make_synthetic_video_with_audio(tmp_path / "grey.mp4", frames=6, fps=24)
    info = SimpleNamespace(architecture="DDColor", scale=1, in_channels=3, out_channels=3)

    class StubEngine:
        def __init__(self):
            self.calls = 0
            self.notes = []

        def load_model(self, *args):
            pass

        def switch_model(self, *args):
            pass

        def add_note(self, note):
            self.notes.append(note)

        def process_frame(self, *, img_tensor, **kwargs):
            self.calls += 1
            return (img_tensor.numpy() * 255).astype(np.uint8)

    calls = []
    config = VideoJobConfig(
        video_path=str(source),
        model_path="ddcolor.pth",
        output_video_path=str(tmp_path / "out.mp4"),
        model_info=info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        output_scale=1,
        video_codec="vp9",
    )
    run_video_job(
        config,
        StubEngine(),
        threading.Event(),
        stage_cb=lambda stage, *counts: calls.append((stage, *counts)),
    )
    counted = [call for call in calls if call[0] == "colour_preparing"]
    assert counted, calls
    assert [call[1] for call in counted] == list(range(1, len(counted) + 1))
    assert all(call[2] == 6 for call in counted)


def test_video_colour_is_skipped_with_a_note_when_the_video_has_colour(tmp_path):
    from types import SimpleNamespace

    from localsr.core.video_pipeline import _video_has_colour

    def _write_clip(path: Path, *, colourful: bool) -> None:
        with av.open(str(path), mode="w", format="mp4") as container:
            stream = container.add_stream("libvpx-vp9", rate=24)
            stream.width, stream.height, stream.pix_fmt = 96, 64, "yuv420p"
            stream.options = {"lossless": "1", "lag-in-frames": "0"}
            for index in range(8):
                rgb = np.empty((64, 96, 3), dtype=np.uint8)
                if colourful:
                    rgb[:, :32] = [220, 40, 40]
                    rgb[:, 32:64] = [40, 200, 60]
                    rgb[:, 64:] = [40, 80, 220]
                else:
                    rgb[...] = 80 + index * 10
                for packet in stream.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)

    source = tmp_path / "colourful.mp4"
    _write_clip(source, colourful=True)
    assert _video_has_colour(
        SimpleNamespace(video_path=str(source), start_frame=0, hdr_mode="reject")
    )
    grey = tmp_path / "grey.mp4"
    _write_clip(grey, colourful=False)
    assert not _video_has_colour(
        SimpleNamespace(video_path=str(grey), start_frame=0, hdr_mode="reject")
    )

    info = SimpleNamespace(architecture="DDColor", scale=1, in_channels=3, out_channels=3)

    class StubEngine:
        def __init__(self):
            self.calls = 0
            self.notes = []

        def load_model(self, *args):
            pass

        def switch_model(self, *args):
            pass

        def add_note(self, note):
            self.notes.append(note)

        def process_frame(self, *, img_tensor, **kwargs):
            self.calls += 1
            return (img_tensor.numpy() * 255).astype(np.uint8)

    engine = StubEngine()
    loaded = []
    engine.load_model = lambda path, *args, **kwargs: loaded.append(path)
    warnings = []
    config = VideoJobConfig(
        video_path=str(source),
        model_path="ddcolor.pth",
        output_video_path=str(tmp_path / "out.mp4"),
        model_info=info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        output_scale=1,
        video_codec="vp9",
    )
    result = run_video_job(config, engine, threading.Event(), warning_callback=warnings.append)
    assert result.frames_processed == 8
    assert engine.calls == 0
    assert warnings == ["This video already has colour, so Colour was skipped."]
    assert engine.notes == warnings
    # The skipped DDColor is never loaded onto the graphics card.
    assert "ddcolor.pth" not in loaded


def test_stopped_video_job_discards_partial_and_cleans_scratch_when_keep_partial_is_false(
    synthetic_video, tmp_path
):
    adapter = DummyAdapter(2)
    cancel = threading.Event()
    out_dir = tmp_path / "out"
    scratch_dir = tmp_path / "scratch"
    out_dir.mkdir()
    scratch_dir.mkdir()
    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path="dummy",
        output_video_path=str(out_dir / "output.mp4"),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        temporary_directory=str(scratch_dir),
    )

    def stop(index, total):
        if index >= 4:
            cancel.set()

    with pytest.raises(InterruptedError):
        run_video_job(
            config,
            InferenceEngine(adapter),
            cancel,
            frame_started_cb=stop,
            keep_partial=False,
        )
    assert list(out_dir.iterdir()) == []
    assert list(scratch_dir.iterdir()) == []


def test_deflicker_reports_each_frame_it_smooths():
    import threading

    from localsr.core.video_pipeline import _deflicker_frames

    frames = [np.full((4, 4, 3), value, dtype=np.uint8) for value in (10, 12, 11, 13, 10)]
    reported = []
    out = list(_deflicker_frames(iter(frames), 3, threading.Event(), reported.append))
    assert len(out) == 5
    assert reported == [0, 1, 2, 3, 4]


def test_deflicker_hands_on_its_held_back_frame_when_a_stop_keeps_the_finished_part():
    """Bug hunt 2026-11-23: 20 finished frames, 19 in the kept part."""
    import threading

    from localsr.core.video_pipeline import _deflicker_frames

    cancel = threading.Event()
    frames = [np.full((4, 4, 3), 10 + index, dtype=np.uint8) for index in range(5)]

    def upstream():
        yield from frames
        cancel.set()
        raise InterruptedError("stopped")

    kept = []
    with pytest.raises(InterruptedError):
        for frame in _deflicker_frames(upstream(), 3, cancel, keep=lambda: True):
            kept.append(frame)
    assert len(kept) == 5

    discarded = []
    cancel.clear()
    with pytest.raises(InterruptedError):
        for frame in _deflicker_frames(upstream(), 3, cancel, keep=lambda: False):
            discarded.append(frame)
    assert len(discarded) == 2  # the 3 held-back look-ahead frames go with the discarded job


def test_truncated_video_reports_note_and_real_duration(tmp_path):
    from localsr.core.video_io import written_seconds

    full = tmp_path / "full.mp4"
    with av.open(str(full), mode="w", format="mp4", options={"movflags": "faststart"}) as container:
        stream = container.add_stream("libvpx-vp9", rate=25)
        stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
        rng = np.random.default_rng(42)
        for index in range(50):
            rgb = rng.integers(0, 255, (64, 64, 3), dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = index
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)

    truncated = tmp_path / "truncated.mp4"
    raw = full.read_bytes()
    truncated.write_bytes(raw[: int(len(raw) * 0.55)])

    adapter = DummyAdapter(1)
    engine = InferenceEngine(adapter)
    out = tmp_path / "out.mp4"
    result = run_video_job(
        VideoJobConfig(
            video_path=str(truncated),
            model_path="dummy",
            output_video_path=str(out),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=4,
            safe_memory=False,
            output_scale=1,
        ),
        engine,
        threading.Event(),
    )
    notes = engine.take_notes()
    assert result.partial is False
    assert 0 < result.frames_processed < 50
    actual = written_seconds(result.output_path)
    assert result.output_duration_seconds == pytest.approx(actual, abs=0.05)
    assert result.output_duration_seconds < 1.5
    assert any("ended early" in note and "2 s" in note for note in notes), notes

    # Untruncated source emits no early-end note and reports its full written length.
    full_engine = InferenceEngine(adapter)
    full_out = tmp_path / "full_out.mp4"
    full_result = run_video_job(
        VideoJobConfig(
            video_path=str(full),
            model_path="dummy",
            output_video_path=str(full_out),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=4,
            safe_memory=False,
            output_scale=1,
        ),
        full_engine,
        threading.Event(),
    )
    assert full_result.frames_processed == 50
    assert full_result.output_duration_seconds == pytest.approx(2.0, abs=0.1)
    assert not any("ended early" in note for note in full_engine.take_notes())


def test_mp4_output_keeps_text_subtitles_as_mov_text(tmp_path):
    import shutil
    import subprocess

    binary = shutil.which("ffmpeg")
    if not binary:
        pytest.skip("FFmpeg needed to mux synthetic SRT subtitle fixture")
    srt = tmp_path / "captions.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:00,500\nHello MP4\n\n"
        "2\n00:00:00,600 --> 00:00:01,000\nSecond line\n",
        encoding="utf-8",
    )
    source = tmp_path / "with_srt.mkv"
    subprocess.run(
        [
            binary,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=64x64:d=1.2:r=10",
            "-i",
            str(srt),
            "-c:v",
            "libvpx-vp9",
            "-c:s",
            "srt",
            "-metadata:s:s:0",
            "language=eng",
            str(source),
        ],
        check=True,
    )

    adapter = DummyAdapter(1)
    engine = InferenceEngine(adapter)
    out = tmp_path / "out.mp4"
    run_video_job(
        VideoJobConfig(
            video_path=str(source),
            model_path="dummy",
            output_video_path=str(out),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=4,
            safe_memory=False,
            output_scale=1,
            container="mp4",
            video_codec="av1",
        ),
        engine,
        threading.Event(),
    )
    assert engine.take_notes() == []
    with av.open(str(out)) as container:
        subs = list(container.streams.subtitles)
        assert len(subs) == 1
        assert subs[0].codec_context.name == "mov_text"
        assert subs[0].metadata.get("language") == "eng"
        texts = [
            item.dialogue.decode("utf-8", errors="ignore")
            for packet in container.demux(subs[0])
            if packet.pts is not None or packet.dts is not None
            for item in packet.decode()
            if getattr(item, "dialogue", b"")
        ]
    assert texts == ["Hello MP4", "Second line"]


def test_mp4_output_notes_omitted_bitmap_subtitles(tmp_path):
    import shutil

    from localsr.core.external_ffmpeg import load_external_ffmpeg
    from localsr.core.media_bridge import MediaBridge

    source = tmp_path / "with_bitmap.mkv"
    with av.open(str(source), mode="w", format="matroska") as container:
        video = container.add_stream("libvpx-vp9", rate=10)
        video.width, video.height, video.pix_fmt = 64, 64, "yuv420p"
        sub = container.add_stream("dvbsub")
        sub.time_base = Fraction(1, 1000)
        sub.codec_context.time_base = Fraction(1, 1000)
        sub.codec_context.open()
        frame = av.VideoFrame.from_ndarray(np.zeros((64, 64, 3), dtype=np.uint8), format="rgb24")
        for index in range(10):
            frame.pts = index
            for packet in video.encode(frame):
                container.mux(packet)
        for packet in video.encode():
            container.mux(packet)
        packet = av.Packet(b"\x20\x00\x0f\x80\x00\x01\x00\x00\xff")
        packet.stream = sub
        packet.pts = packet.dts = 100
        packet.duration = 500
        packet.time_base = Fraction(1, 1000)
        container.mux(packet)

    adapter = DummyAdapter(1)
    engine = InferenceEngine(adapter)
    out = tmp_path / "out_av1.mp4"
    run_video_job(
        VideoJobConfig(
            video_path=str(source),
            model_path="dummy",
            output_video_path=str(out),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=4,
            safe_memory=False,
            output_scale=1,
            container="mp4",
            video_codec="av1",
        ),
        engine,
        threading.Event(),
    )
    notes = engine.take_notes()
    assert any("bitmap" in note.lower() and "mp4" in note.lower() for note in notes), notes
    with av.open(str(out)) as container:
        assert len(container.streams.subtitles) == 0

    binary = shutil.which("ffmpeg")
    if binary:
        ext_engine = InferenceEngine(adapter)
        ext_out = tmp_path / "out_h264.mp4"
        run_video_job(
            VideoJobConfig(
                video_path=str(source),
                model_path="dummy",
                output_video_path=str(ext_out),
                model_info=adapter.model_info,
                device_str="cpu",
                precision_str="fp32",
                tile_size=64,
                halo=4,
                safe_memory=False,
                output_scale=1,
                container="mp4",
                video_codec="h264",
                external_ffmpeg=MediaBridge(user=load_external_ffmpeg(binary)),
                temporary_directory=str(tmp_path),
            ),
            ext_engine,
            threading.Event(),
        )
        ext_notes = ext_engine.take_notes()
        assert any("bitmap" in note.lower() and "mp4" in note.lower() for note in ext_notes), (
            ext_notes
        )
        with av.open(str(ext_out)) as container:
            assert len(container.streams.subtitles) == 0


@pytest.mark.parametrize(
    ("container", "video_codec", "video_bit_depth"),
    [
        ("mkv", "ffv1", 10),
        ("mov", "prores_hq", 8),
        ("sequence", "png16", 8),
    ],
)
def test_high_depth_video_rejects_temporal_denoise_before_loading_models(
    tmp_path, container, video_codec, video_bit_depth
):
    from localsr.core.external_ffmpeg import ExternalFFmpeg
    from localsr.core.video_pipeline import VideoFixStage

    src = _make_synthetic_video(tmp_path / "src.mp4", frames=3)
    adapter = DummyAdapter(scale=1)
    loaded = []

    class _SpyEngine:
        def load_model(self, *args, **kwargs):
            loaded.append(args)

    ext_ff = (
        ExternalFFmpeg(Path("/usr/bin/ffmpeg"), "7.0", frozenset({"prores_ks"}))
        if video_codec == "prores_hq"
        else None
    )
    cfg = VideoJobConfig(
        video_path=str(src),
        model_path="dummy.pth",
        output_video_path=str(tmp_path / f"out.{container}"),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container=container,
        video_codec=video_codec,
        video_bit_depth=video_bit_depth,
        external_ffmpeg=ext_ff,
        preprocess_stages=(
            VideoFixStage(
                model_path="", model_info=None, step_id="temporal_denoise", params={"strength": 50}
            ),
        ),
    )
    with pytest.raises(ValueError, match="Temporal denoise"):
        run_video_job(cfg, _SpyEngine(), threading.Event())
    assert loaded == []


def _make_audio_only_mp4(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("aac", rate=44100)
        frame = av.AudioFrame(format="fltp", layout="mono", samples=1024)
        frame.sample_rate = 44100
        frame.pts = 0
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def test_audio_only_video_probe_says_plain_sentence_without_full_path(tmp_path):
    from localsr.core.external_ffmpeg import plan_source
    from localsr.core.video_io import probe_video_preview

    audio_only = _make_audio_only_mp4(tmp_path / "secret_parent" / "audio_only.mp4")

    with pytest.raises(ValueError) as probe_err:
        probe_video_preview(str(audio_only))
    assert str(probe_err.value) == "audio_only.mp4 has no picture, only sound."
    assert "secret_parent" not in str(probe_err.value)

    with pytest.raises(ValueError) as plan_err:
        plan_source(str(audio_only))
    assert str(plan_err.value) == "audio_only.mp4 has no picture, only sound."
    assert "secret_parent" not in str(plan_err.value)


def test_media_probe_failed_never_leaks_full_path_for_audio_only_missing_or_corrupt(
    tmp_path, monkeypatch
):
    import json

    from localsr.worker import server as worker_server

    sent: list[dict] = []
    monkeypatch.setattr(
        worker_server, "send_message", lambda msg: sent.append(json.loads(msg.to_json()))
    )

    folder = tmp_path / "secret_parent" / "videos"
    audio_only = _make_audio_only_mp4(folder / "audio_only.mp4")
    corrupt_mp4 = folder / "corrupt.mp4"
    corrupt_mp4.write_bytes(b"not a video at all")
    missing_mp4 = folder / "missing.mp4"
    missing_png = folder / "missing.png"

    lines = [
        json.dumps({"type": "media_probe_request", "data": {"media_path": str(path)}}) + "\n"
        for path in (audio_only, corrupt_mp4, missing_mp4, missing_png)
    ]
    worker_server.WorkerServer(requests=iter(lines)).run()
    failures = [item for item in sent if item["type"] == "media_probe_failed"]
    assert len(failures) == 4
    assert failures[0]["data"]["error_message"] == "audio_only.mp4 has no picture, only sound."
    for failure in failures:
        message = failure["data"]["error_message"]
        assert "secret_parent" not in message, f"full path leaked: {message}"
        assert "/" not in message and "\\" not in message, f"path separator leaked: {message}"


def _fake_system_bridge(*supported: tuple[str, str]):
    from types import SimpleNamespace

    from localsr.core.media_bridge import MediaBridge
    from localsr.core.system_codecs import SystemCodecsError

    def encoder_for(codec, *, hdr=False, container="mp4", video_bit_depth=8):
        if (codec, container) in supported and not hdr and video_bit_depth == 8:
            return f"fake-{codec}"
        raise SystemCodecsError(f"unsupported {(codec, container, hdr, video_bit_depth)}")

    system = SimpleNamespace(
        label="FakeSystem",
        encoder_for=encoder_for,
        can_encode=lambda codec, *a, **kw: any(c == codec for c, _ in supported),
        readable=lambda *_a, **_kw: False,
    )
    user = SimpleNamespace(encoder_for=lambda codec, *, hdr=False, **_kw: f"user-{codec}")
    return MediaBridge(system=system, user=user)


def test_streams_to_system_and_video_room_master_flag(tmp_path, monkeypatch):
    from localsr.core import disk_space, media_bridge, video_io, video_pipeline
    from localsr.core.video_io import VideoProbe

    bridge = _fake_system_bridge(
        ("h264", "mp4"), ("hevc", "mp4"), ("hevc", "mov"), ("prores", "mov")
    )
    no_system = _fake_system_bridge()

    assert video_io.streams_to_system(bridge, "h264", "mp4", "", 8, 64, 48, True) is True
    assert video_io.streams_to_system(bridge, "hevc", "mp4", "", 8, 64, 48, True) is True
    assert video_io.streams_to_system(bridge, "prores", "mov", "", 8, 64, 48, True) is True
    assert video_io.streams_to_system(bridge, "h264", "mp4", "", 8, 64, 48, False) is False
    assert video_io.streams_to_system(bridge, "hevc", "mp4", "", 10, 64, 48, True) is False
    assert video_io.streams_to_system(bridge, "prores_hq", "mov", "", 8, 64, 48, True) is False
    assert video_io.streams_to_system(bridge, "hevc", "mp4", "PQ", 8, 64, 48, True) is False
    assert video_io.streams_to_system(bridge, "h264", "mp4", "", 8, 63, 48, True) is False
    assert video_io.streams_to_system(bridge, "h264", "mp4", "", 8, 64, 47, True) is False
    assert video_io.streams_to_system(no_system, "h264", "mp4", "", 8, 64, 48, True) is False
    assert video_io.streams_to_system(None, "h264", "mp4", "", 8, 64, 48, True) is False

    seen_master: list[bool] = []
    probe_state = {"width": 32, "height": 24, "hdr": ""}

    def fake_probe(_path, *_a, **_kw):
        return VideoProbe(
            width=probe_state["width"],
            height=probe_state["height"],
            fps=30.0,
            frame_count=10,
            codec="vp9",
            duration_seconds=10 / 30.0,
            hdr_format=probe_state["hdr"],
            has_audio=False,
        )

    class StopAfterRoom(RuntimeError):
        pass

    def fake_room(data, width, height, frames, master=False):
        seen_master.append(master)
        raise StopAfterRoom

    monkeypatch.setattr(video_pipeline, "probe_video", fake_probe)
    monkeypatch.setattr(video_pipeline, "require_video_room", fake_room)
    monkeypatch.setattr(media_bridge, "validate_export", lambda *a, **kw: None)
    monkeypatch.setattr(video_pipeline, "validate_hdr_encoder", lambda *a, **kw: None)
    monkeypatch.setattr(
        disk_space, "disk_usage", lambda _p: shutil._ntuple_diskusage(10**15, 0, 10**15)
    )

    adapter = DummyAdapter(2)
    engine = InferenceEngine(adapter)
    no_cbs = {
        "frame_started_cb": None,
        "frame_completed_cb": None,
        "enhanced_frame_cb": None,
        "progress_cb": None,
        "tile_callback": None,
        "tile_progress_cb": None,
        "warning_callback": None,
        "source_frame_cb": None,
        "stage_cb": None,
    }

    def check_master(**overrides):
        seen_master.clear()
        params = {
            "video_path": str(tmp_path / "in.mp4"),
            "model_path": "dummy",
            "output_video_path": str(tmp_path / "out.mp4"),
            "model_info": adapter.model_info,
            "device_str": "cpu",
            "precision_str": "fp32",
            "tile_size": 64,
            "halo": 4,
            "safe_memory": False,
            "external_ffmpeg": bridge,
            **overrides,
        }
        cfg = VideoJobConfig(**params)
        with pytest.raises(StopAfterRoom):
            video_pipeline._run_video_job(cfg, engine, threading.Event(), **no_cbs)
        return seen_master[-1]

    # Whole SDR 8-bit H.264 / HEVC with accepting system encoder -> no master.
    assert check_master(video_codec="h264", container="mp4") is False
    assert check_master(video_codec="hevc", container="mp4") is False
    # Trimmed, FPS override, 10-bit, HDR, odd size (prores), or no system encoder -> master.
    assert check_master(video_codec="hevc", container="mp4", start_frame=1) is True
    assert check_master(video_codec="hevc", container="mp4", end_frame=8) is True
    assert check_master(video_codec="hevc", container="mp4", fps_override=60.0) is True
    assert check_master(video_codec="hevc", container="mp4", video_bit_depth=10) is True
    assert (
        check_master(
            video_codec="hevc", container="mp4", sdr_to_hdr={"format": "pq", "strength": 0.5}
        )
        is True
    )
    probe_state["hdr"] = "PQ"
    hat_info = NormalizedModelInfo(
        architecture="HAT",
        scale=2,
        in_channels=3,
        out_channels=3,
        tiling_supported=True,
        half_supported=False,
        size_requirements_min=1,
        size_requirements_mult=1,
        filename="hat.pth",
        warnings=[],
    )
    assert (
        check_master(video_codec="hevc", container="mp4", hdr_mode="preserve", model_info=hat_info)
        is True
    )
    probe_state["hdr"] = ""
    probe_state["width"] = 31
    assert check_master(video_codec="prores", container="mov", output_scale=1) is True
    probe_state["width"] = 32
    assert check_master(video_codec="h264", container="mp4", external_ffmpeg=no_system) is True


def test_1080p_4x_streamed_hevc_does_not_count_lossless_master(tmp_path, monkeypatch):
    from localsr.core import disk_space, video_pipeline
    from localsr.core.video_io import VideoProbe
    from localsr.core.video_pipeline import VideoJobResult

    bridge = _fake_system_bridge(("hevc", "mp4"))
    monkeypatch.delenv("LOCALSR_DISK_RESERVE_BYTES", raising=False)
    monkeypatch.setattr(
        disk_space,
        "disk_usage",
        lambda _p: shutil._ntuple_diskusage(500_000_000_000, 391_690_000_000, 108_310_000_000),
    )
    monkeypatch.setattr(
        video_pipeline,
        "probe_video",
        lambda _p, *_a, **_kw: VideoProbe(
            width=1920,
            height=1080,
            fps=30.0,
            frame_count=6510,
            codec="h264",
            duration_seconds=217.0,
            has_audio=False,
        ),
    )

    recorded: list[tuple[int, int, int, bool]] = []
    orig_room = disk_space.require_video_room

    def spy_room(data, width, height, frames, master=False):
        recorded.append((width, height, frames, master))
        return orig_room(data, width, height, frames, master=master)

    monkeypatch.setattr(video_pipeline, "require_video_room", spy_room)
    monkeypatch.setattr(
        video_pipeline,
        "_run_video_frames",
        lambda *a, **kw: VideoJobResult(
            output_path=str(tmp_path / "out.mp4"),
            frames_processed=6510,
            elapsed_seconds=1.0,
            inference_seconds=1.0,
        ),
    )

    adapter = DummyAdapter(4)
    engine = InferenceEngine(adapter)
    no_cbs = {
        "frame_started_cb": None,
        "frame_completed_cb": None,
        "enhanced_frame_cb": None,
        "progress_cb": None,
        "tile_callback": None,
        "tile_progress_cb": None,
        "warning_callback": None,
        "source_frame_cb": None,
        "stage_cb": None,
    }
    base_cfg = VideoJobConfig(
        video_path=str(tmp_path / "in.mp4"),
        model_path="dummy",
        output_video_path=str(tmp_path / "out.mp4"),
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        video_codec="hevc",
        container="mp4",
        external_ffmpeg=bridge,
    )
    video_pipeline._run_video_job(base_cfg, engine, threading.Event(), **no_cbs)
    assert recorded == [(7680, 4320, 6510, False)]
    need = disk_space.video_bytes(7680, 4320, 6510, master=False)
    assert need == 21_600_714_752
    assert 21_000_000_000 < need < 22_000_000_000

    # When trimmed, a master IS needed (~216 GB) and 108.31 GB free refuses it.
    from dataclasses import replace

    trimmed_cfg = replace(base_cfg, start_frame=0, end_frame=6510)
    with pytest.raises(disk_space.DiskFullError, match="Not enough free disk space"):
        video_pipeline._run_video_job(trimmed_cfg, engine, threading.Event(), **no_cbs)


def test_system_stream_export_keeps_subtitles_without_duplicating_audio_when_keep_partial_false(
    tmp_path,
):
    """ENG-25: streamed system export with keep_partial=False (e.g. automation CLI) preserves
    subtitles without duplicating the audio track encoded by the system helper."""
    import io

    from localsr.core.media_bridge import MediaBridge
    from localsr.core.media_codecs import encoder_available
    from localsr.core.system_codecs import SystemCodecs
    from localsr.core.video_io import TimedVideoFrame, encode_video

    def write_source_mkv(path):
        srt = (
            b"1\n00:00:00,000 --> 00:00:00,400\nFirst caption\n\n"
            b"2\n00:00:00,500 --> 00:00:00,900\nSecond caption\n"
        )
        with (
            av.open(io.BytesIO(srt), format="srt") as sub_in,
            av.open(str(path), mode="w", format="matroska") as out,
        ):
            v_stream = out.add_stream("libvpx-vp9", rate=10)
            v_stream.width = v_stream.height = 64
            v_stream.pix_fmt = "yuv420p"
            s_in = sub_in.streams.subtitles[0]
            s_out = out.add_stream_from_template(s_in)
            s_out.metadata["language"] = "eng"
            a_stream = out.add_stream("pcm_s16le", rate=48000)
            a_stream.layout = "mono"
            for idx in range(12):
                frame = av.VideoFrame.from_ndarray(
                    np.full((64, 64, 3), 40, dtype=np.uint8), format="rgb24"
                )
                frame.pts = idx
                for pkt in v_stream.encode(frame):
                    out.mux(pkt)
            for pkt in v_stream.encode():
                out.mux(pkt)
            for pkt in sub_in.demux(s_in):
                if pkt.pts is not None or pkt.dts is not None:
                    pkt.stream = s_out
                    out.mux(pkt)
            for start in range(0, 48000 * 12 // 10, 1024):
                count = min(1024, 48000 * 12 // 10 - start)
                t = np.arange(start, start + count, dtype=np.float32) / 48000
                wave = (0.2 * np.sin(2 * np.pi * 440.0 * t) * 32767).astype(np.int16)[None, :]
                af = av.AudioFrame.from_ndarray(wave, format="s16", layout="mono")
                af.sample_rate = 48000
                af.pts = start
                af.time_base = Fraction(1, 48000)
                for pkt in a_stream.encode(af):
                    out.mux(pkt)
            for pkt in a_stream.encode():
                out.mux(pkt)

    def write_cleaned_flac_mkv(path):
        with av.open(str(path), mode="w", format="matroska") as out:
            streams = []
            for _idx in range(2):
                stream = out.add_stream("flac", rate=48000)
                stream.layout = "mono"
                streams.append(stream)
            for start in range(0, 48000 * 12 // 10, 1024):
                count = min(1024, 48000 * 12 // 10 - start)
                wave = np.zeros((1, count), dtype=np.int16)
                for stream in streams:
                    af = av.AudioFrame.from_ndarray(wave, format="s16", layout="mono")
                    af.sample_rate = 48000
                    af.pts = start
                    af.time_base = Fraction(1, 48000)
                    for pkt in stream.encode(af):
                        out.mux(pkt)
            for stream in streams:
                for pkt in stream.encode():
                    out.mux(pkt)

    mp4_system_audio_codec = "aac" if encoder_available("aac") else "libopus"
    expected_mp4_audio_name = "aac" if mp4_system_audio_codec == "aac" else "opus"
    received_audio_counts: list[int] = []

    class FakeSystem:
        def encoder_for(self, codec, *, container="mp4", **_kw):
            if (codec, container) in {("hevc", "mp4"), ("hevc", "mov")}:
                return "stub"
            raise RuntimeError(f"unsupported {(codec, container)}")

        def source_audio(self, source, wav, cancel_event):
            paths = SystemCodecs._master_audios(source, wav, cancel_event)
            if not paths:
                return None
            return paths[0] if len(paths) == 1 else paths

        def encode_frames(self, frames, final, *, container, audio=None, **_kw):
            items = list(frames)
            wav_paths = (
                []
                if audio is None
                else [Path(audio)]
                if isinstance(audio, (str, Path))
                else [Path(p) for p in audio]
            )
            received_audio_counts.append(len(wav_paths))
            fmt = "mov" if container == "mov" else "mp4"
            audio_codec = "pcm_s16le" if container == "mov" else mp4_system_audio_codec
            with av.open(str(final), mode="w", format=fmt) as out:
                v_out = out.add_stream("mpeg4", rate=10)
                v_out.width = v_out.height = 64
                v_out.pix_fmt = "yuv420p"
                a_outs = []
                for wav_path in wav_paths:
                    with av.open(str(wav_path)) as w_in:
                        in_a = w_in.streams.audio[0]
                        a_out = out.add_stream(audio_codec, rate=int(in_a.rate or 48000))
                        a_out.layout = "mono" if in_a.channels == 1 else "stereo"
                        if audio_codec == "aac":
                            a_out.format = "fltp"
                        elif audio_codec == "libopus":
                            a_out.format = "flt"
                        else:
                            a_out.format = "s16"
                        a_outs.append((wav_path, a_out))
                origin = items[0].timestamp
                for item in items:
                    vf = av.VideoFrame.from_ndarray(item.rgb, format="rgb24")
                    vf.pts = int(round((item.timestamp - origin) * 10))
                    vf.time_base = Fraction(1, 10)
                    for pkt in v_out.encode(vf):
                        out.mux(pkt)
                for pkt in v_out.encode():
                    out.mux(pkt)
                for wav_path, a_out in a_outs:
                    with av.open(str(wav_path)) as w_in:
                        resampler = av.AudioResampler(
                            format=a_out.format.name,
                            layout=a_out.layout.name,
                            rate=a_out.rate,
                        )
                        for frame in w_in.decode(audio=0):
                            for resampled in resampler.resample(frame):
                                for pkt in a_out.encode(resampled):
                                    out.mux(pkt)
                        for resampled in resampler.resample(None):
                            for pkt in a_out.encode(resampled):
                                out.mux(pkt)
                        for pkt in a_out.encode():
                            out.mux(pkt)
            return len(items)

    def make_frames(start_index: int = 0, count: int = 12):
        rgb = np.full((64, 64, 3), 90, dtype=np.uint8)
        return [
            TimedVideoFrame(i, rgb, Fraction(start_index + i, 10), Fraction(1, 10), Fraction(1, 10))
            for i in range(count)
        ]

    def read_captions(path):
        with av.open(str(path)) as c:
            sub = c.streams.subtitles[0]
            out = []
            for pkt in c.demux(sub):
                if pkt.pts is None and pkt.dts is None:
                    continue
                pts = float(pkt.pts * pkt.time_base) if pkt.pts is not None else 0.0
                for item in pkt.decode():
                    dialogue = getattr(item, "dialogue", b"")
                    if dialogue:
                        out.append((pts, dialogue.decode("utf-8", errors="ignore")))
            return out

    source = tmp_path / "source_with_sub.mkv"
    cleaned = tmp_path / "cleaned_two_flac.mkv"
    write_source_mkv(source)
    write_cleaned_flac_mkv(cleaned)
    bridge = MediaBridge(system=FakeSystem())

    # 1. Automation-style single source (keep_partial=False, subtitle_source=None) into MP4:
    #    must keep subtitles as mov_text AND keep exactly 1 system-encoded audio track.
    out_mp4 = tmp_path / "auto.mp4"
    encode_video(
        iter(make_frames()),
        str(out_mp4),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=bridge,
        stream_to_system=True,
        keep_partial=False,
    )
    assert received_audio_counts[-1] == 1
    with av.open(str(out_mp4)) as out:
        assert len(out.streams.video) == 1
        assert [s.codec_context.name for s in out.streams.audio] == [expected_mp4_audio_name]
        assert len(out.streams.subtitles) == 1
        assert out.streams.subtitles[0].codec_context.name == "mov_text"
        assert out.streams.subtitles[0].metadata.get("language") == "eng"
    assert [text for _, text in read_captions(out_mp4)] == ["First caption", "Second caption"]

    # 2. Non-zero start timestamp (0.5s) with keep_partial=False:
    #    subtitle cues align to the shifted video origin.
    out_offset = tmp_path / "auto_offset.mp4"
    encode_video(
        iter(make_frames(start_index=5, count=7)),
        str(out_offset),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=bridge,
        stream_to_system=True,
        keep_partial=False,
    )
    offset_cues = read_captions(out_offset)
    assert [text for _, text in offset_cues] == ["Second caption"]
    assert abs(offset_cues[0][0] - 0.0) < 0.05

    # 3. Cleaned 2-track FLAC + separate original subtitle source with keep_partial=False:
    #    must preserve exactly 2 system-encoded audio tracks (never 3 or 4, never raw FLAC)
    #    and convert the index-1 subtitle to mov_text.
    out_cleaned = tmp_path / "auto_cleaned.mp4"
    encode_video(
        iter(make_frames()),
        str(out_cleaned),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        container_format="mp4",
        audio_source=str(cleaned),
        subtitle_source=str(source),
        reencode_audio=True,
        external_ffmpeg=bridge,
        stream_to_system=True,
        keep_partial=False,
    )
    assert received_audio_counts[-1] == 2
    with av.open(str(out_cleaned)) as out:
        assert len(out.streams.video) == 1
        assert [s.codec_context.name for s in out.streams.audio] == [
            expected_mp4_audio_name,
            expected_mp4_audio_name,
        ]
        assert len(out.streams.subtitles) == 1
        assert out.streams.subtitles[0].codec_context.name == "mov_text"
    assert [text for _, text in read_captions(out_cleaned)] == ["First caption", "Second caption"]

    # 4. MOV container with keep_partial=False and native MOV PCM audio: copies PCM
    #    losslessly via remux (without decoding/re-encoding through encode_frames) and
    #    converts SRT subtitle to mov_text without duplicating audio.
    out_mov = tmp_path / "auto.mov"
    encode_video(
        iter(make_frames()),
        str(out_mov),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        container_format="mov",
        audio_source=str(source),
        external_ffmpeg=bridge,
        stream_to_system=True,
        keep_partial=False,
    )
    assert received_audio_counts[-1] == 0
    with av.open(str(out_mov)) as out:
        assert len(out.streams.video) == 1
        assert [s.codec_context.name for s in out.streams.audio] == ["pcm_s16le"]
        assert len(out.streams.subtitles) == 1
        assert out.streams.subtitles[0].codec_context.name == "mov_text"
    assert [text for _, text in read_captions(out_mov)] == ["First caption", "Second caption"]

    # 5. MOV container with keep_partial=False and non-native FLAC audio: passes WAVs to
    #    encode_frames without duplicating audio when remuxing subtitles.
    out_mov_flac = tmp_path / "auto_flac.mov"
    encode_video(
        iter(make_frames()),
        str(out_mov_flac),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        container_format="mov",
        audio_source=str(cleaned),
        subtitle_source=str(source),
        external_ffmpeg=bridge,
        stream_to_system=True,
        keep_partial=False,
    )
    assert received_audio_counts[-1] == 2
    with av.open(str(out_mov_flac)) as out:
        assert len(out.streams.video) == 1
        assert [s.codec_context.name for s in out.streams.audio] == ["pcm_s16le", "pcm_s16le"]
        assert len(out.streams.subtitles) == 1
        assert out.streams.subtitles[0].codec_context.name == "mov_text"
    assert [text for _, text in read_captions(out_mov_flac)] == ["First caption", "Second caption"]


@pytest.mark.parametrize(
    ("primary_path", "primary_scale"),
    [
        ("", None),
        ("primary_2x.pth", 2),
    ],
)
def test_faces_loads_independently_of_skipped_primary_and_across_sleep_rebuild(
    synthetic_video, tmp_path, monkeypatch, primary_path, primary_scale
):
    """Cold-cache SDR video with Faces and skipped primary SR must load Faces on start and rebuild."""
    from localsr.core import sleep_recovery
    from localsr.core.video_pipeline import VideoFacesConfig

    loaded_paths: list[str] = []

    class RecordingAdapter(DummyAdapter):
        def load(self, path, device, precision):
            loaded_paths.append(path)
            if path != "face.pth":
                raise AssertionError(f"Primary SR should not be loaded, got {path!r}")
            return DummyModel(1).to(device).to(precision), None

    class FakeClock:
        def __init__(self) -> None:
            self.continuous = 100.0
            self.awake = 100.0

        def advance(self, *, awake: float, sleep: float = 0.0) -> None:
            self.awake += awake
            self.continuous += awake + sleep

    clock = FakeClock()
    detector = sleep_recovery.SleepDetector(
        continuous_clock=lambda: clock.continuous,
        awake_clock=lambda: clock.awake,
        platform_name="darwin",
    )
    monkeypatch.setattr(sleep_recovery, "get_sleep_detector", lambda: detector)
    monkeypatch.setattr(sleep_recovery, "reset_gpu_after_sleep", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        sleep_recovery,
        "is_sleep_gpu_error",
        lambda err, *_a, **_kw: "sleep" in str(err).lower(),
    )

    class RebuildTriggerLandmarker:
        def __init__(self) -> None:
            self.calls = 0
            self.triggered_rebuild = False

        def detect(self, rgb, *, min_face=32.0, threshold=0.5, refine=True):
            self.calls += 1
            if self.calls == 2 and not self.triggered_rebuild:
                self.triggered_rebuild = True
                clock.advance(awake=0.1, sleep=20.0)
                raise RuntimeError("simulated GPU sleep error")
            clock.advance(awake=0.1)
            return []

        def mesh_at(self, rgb, crop_to_photo):
            return None

    face_info = DummyAdapter(1).model_info
    primary_info = DummyAdapter(primary_scale).model_info if primary_scale is not None else None
    engine = InferenceEngine(RecordingAdapter(1))
    landmarker = RebuildTriggerLandmarker()
    output = tmp_path / "faces_only.mp4"
    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path=primary_path,
        output_video_path=str(output),
        model_info=primary_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        output_scale=1,
        face_model_path="companion_face.pth",
        face_model_info=primary_info,
        faces=VideoFacesConfig(
            model_path="face.pth",
            model_info=face_info,
            detect_every=1,
            landmarker=landmarker,
        ),
    )

    result = run_video_job(config=config, engine=engine, cancel_event=threading.Event())
    assert result.frames_processed == FRAME_COUNT
    assert output.is_file()
    assert len(decode_frames(str(output))) == FRAME_COUNT
    assert landmarker.triggered_rebuild is True
    assert loaded_paths == ["face.pth", "face.pth"]


def test_video_model_preload_order_with_primary_faces_and_face_aware(
    synthetic_video, tmp_path, monkeypatch
):
    """Preload order stays fix -> primary -> Faces -> face-aware companion when all are active."""
    from localsr.core import video_pipeline
    from localsr.core.face_detection import FaceMask
    from localsr.core.video_pipeline import VideoFacesConfig, VideoFixStage

    loaded_paths: list[str] = []

    class RecordingAdapter(DummyAdapter):
        def load(self, path, device, precision):
            loaded_paths.append(path)
            scale = 2 if path in {"general.pth", "companion.pth"} else 1
            return DummyModel(scale).to(device).to(precision), None

    class EmptyLandmarker:
        def detect(self, rgb, *, min_face=32.0, threshold=0.5, refine=True):
            return []

        def mesh_at(self, rgb, crop_to_photo):
            return None

    monkeypatch.setattr(
        video_pipeline,
        "detect_faces",
        lambda rgb, cancel_event=None: FaceMask(mask=np.zeros(rgb.shape[:2], dtype=bool), boxes=()),
    )

    scale_1_info = DummyAdapter(1).model_info
    scale_2_info = DummyAdapter(2).model_info
    engine = InferenceEngine(RecordingAdapter(2))
    output = tmp_path / "preload_order.mp4"
    config = VideoJobConfig(
        video_path=str(synthetic_video),
        model_path="general.pth",
        output_video_path=str(output),
        model_info=scale_2_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        output_scale=2,
        preprocess_stages=(
            VideoFixStage(model_path="fix.pth", model_info=scale_1_info, step_id="noise"),
        ),
        face_model_path="companion.pth",
        face_model_info=scale_2_info,
        face_detection_interval=0,
        faces=VideoFacesConfig(
            model_path="faces_step.pth",
            model_info=scale_1_info,
            detect_every=1,
            landmarker=EmptyLandmarker(),
        ),
    )

    result = run_video_job(config=config, engine=engine, cancel_event=threading.Event())
    assert result.frames_processed == FRAME_COUNT
    assert loaded_paths == ["fix.pth", "general.pth", "faces_step.pth", "companion.pth"]


@pytest.mark.parametrize("container_format", ["webm", "matroska"])
def test_a_whole_variable_rate_webm_is_not_called_damaged(tmp_path, container_format):
    """Bug hunt V4: Matroska stores no frame count, so the count is duration x average
    rate; a healthy screen recording (bursts, then still stretches) has far fewer frames
    and was reported as "ended early ... may be damaged"."""
    source = tmp_path / ("vfr.webm" if container_format == "webm" else "vfr.mkv")
    stamps = []
    for second in range(3):
        base = second * 2000
        stamps += [base + i * 33 for i in range(15)]  # a 0.5 s burst at 30 fps
        stamps += [base + 500 + i * 500 for i in range(3)]  # then a frame every 0.5 s
    with av.open(str(source), mode="w", format=container_format) as container:
        stream = container.add_stream("libvpx-vp9", rate=30)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        stream.codec_context.time_base = Fraction(1, 1000)
        for index, stamp in enumerate(stamps):
            rgb = np.full((48, 64, 3), (index * 9) % 250, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = stamp
            frame.time_base = Fraction(1, 1000)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    probe = probe_video(str(source))
    assert probe.frame_count_estimated and probe.frame_count > len(stamps) * 1.5

    adapter = DummyAdapter(1)
    engine = InferenceEngine(adapter)
    warnings: list[str] = []
    result = run_video_job(
        VideoJobConfig(
            video_path=str(source),
            model_path="dummy",
            output_video_path=str(tmp_path / "out.mkv"),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=4,
            safe_memory=False,
            output_scale=1,
            container="mkv",
            video_codec="av1",
        ),
        engine,
        threading.Event(),
        warning_callback=warnings.append,
    )
    assert result.frames_processed == len(stamps)
    assert result.output_duration_seconds > 5.4
    notes = engine.take_notes()
    assert not [note for note in notes + warnings if "ended early" in note], notes + warnings


def test_a_webm_cut_off_mid_file_says_how_many_frames_it_had(tmp_path):
    """R2-01: a VP9 WebM cut off with `head -c` (9 of 24 frames) finished as Complete with no
    word. The job must say that the source ended early, frames done against frames expected."""
    full = tmp_path / "s160_vp9.webm"
    with av.open(str(full), mode="w", format="webm") as container:
        stream = container.add_stream("libvpx-vp9", rate=12)
        stream.width, stream.height, stream.pix_fmt = 160, 90, "yuv420p"
        stream.bit_rate = 1_000_000
        rng = np.random.default_rng(7)
        for index in range(24):
            rgb = rng.integers(0, 255, (90, 160, 3), dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = index
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    truncated = tmp_path / "truncated.webm"
    raw = full.read_bytes()
    truncated.write_bytes(raw[: int(len(raw) * 0.45)])

    adapter = DummyAdapter(1)
    engine = InferenceEngine(adapter)
    result = run_video_job(
        VideoJobConfig(
            video_path=str(truncated),
            model_path="dummy",
            output_video_path=str(tmp_path / "out.webm"),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=4,
            safe_memory=False,
            output_scale=1,
            container="webm",
            video_codec="vp9",
        ),
        engine,
        threading.Event(),
    )
    notes = engine.take_notes()
    assert 0 < result.frames_processed < 24
    assert any(
        "ended early" in note and f"{result.frames_processed} of 24 frames" in note
        for note in notes
    ), notes


def test_a_whole_job_is_not_partial_when_its_output_path_is_spelled_unnormalised(tmp_path):
    # Bug hunt V11: the encoders return a normalised path and the request's spelling was
    # compared as a string, so a finished job was reported as a kept part.
    source = _make_synthetic_video_with_audio(tmp_path / "source.mp4", frames=8, fps=8)
    adapter = DummyAdapter(2)
    config = VideoJobConfig(
        video_path=str(source),
        model_path="dummy",
        output_video_path=str(tmp_path) + "//output.mp4",
        model_info=adapter.model_info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
    )
    result = run_video_job(config, InferenceEngine(adapter), threading.Event())
    assert not result.partial
    assert result.kept_frames == 0
    from localsr.core.video_io import is_partial_output

    assert is_partial_output(str(tmp_path / "o_partial_0m02s.mp4"), str(tmp_path / "o.mp4"))
    assert not is_partial_output(None, str(tmp_path / "o.mp4"))
