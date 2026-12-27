"""The Live ×2 (Labs) video job: refusals, the streamed run, audio passthrough and stops."""

from __future__ import annotations

import json
import threading
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest

import localsr.worker.server as server_module
from localsr.core import live_video, video_engines
from localsr.worker import live_job
from localsr.worker.server import WorkerServer


def _make_video(path: Path, count: int, *, width=64, height=48, fps=25, audio=True) -> Path:
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libvpx-vp9", rate=fps)
        stream.width, stream.height = width, height
        stream.pix_fmt = "yuv420p"
        stream.options = {"lossless": "1"}
        stream.time_base = Fraction(1, fps)
        sound = container.add_stream("aac", rate=44100) if audio else None
        for index in range(count):
            rgb = np.full((height, width, 3), 20 + (index * 7) % 200, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = index
            frame.time_base = Fraction(1, fps)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
        if sound is not None:
            pts = 0
            while pts < 44100 * count // fps:
                block = av.AudioFrame(format="fltp", layout="mono", samples=1024)
                block.sample_rate = 44100
                block.pts = pts
                for plane in block.planes:
                    plane.update(bytes(plane.buffer_size))
                for packet in sound.encode(block):
                    container.mux(packet)
                pts += 1024
            for packet in sound.encode():
                container.mux(packet)
    return path


class _Nearest:
    """Stands in for the Neural Engine program: nearest ×2."""

    instances: list = []

    def __init__(self, checkpoint, shape, *, expected_frames=1, cancel_event=None, **_kw):
        self.checkpoint, self.shape, self.expected_frames = checkpoint, shape, expected_frames
        self.calls = 0
        self.closed = False
        self.unit = "CPU_AND_NE"
        self.on_call = None
        _Nearest.instances.append(self)

    def __call__(self, rgb):
        self.calls += 1
        if self.on_call is not None:
            self.on_call(self)
        return rgb.repeat(2, axis=0).repeat(2, axis=1)

    def close(self):
        self.closed = True


def _worker(tmp_path, cancel=None, keep_partial=False):
    bundle = tmp_path / "bundle"
    bundle.mkdir(exist_ok=True)
    worker = SimpleNamespace(
        cancel_event=cancel or threading.Event(),
        _emit_live_preview=lambda _packet: None,
        _keep_partial_for_job=lambda _job: keep_partial,
        _verify_temporal_bundle=lambda data, job_id="": bundle,
    )
    worker._create_video_preview_encoders = lambda job_id, data: (
        WorkerServer._create_video_preview_encoders(worker, job_id, data)
    )
    return worker


def _request(source: Path, output: Path, **extra):
    return {
        "video_path": str(source),
        "output_video_path": str(output),
        "model_kind": "live_ane",
        "video_model_id": "localsr_live_x2_v1",
        "bundle_dir": "unused",
        "video_codec": "vp9",
        "container": "mp4",
        "preview_enabled": False,
        **extra,
    }


@pytest.fixture
def messages(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(
        server_module, "send_message", lambda msg: sent.append(json.loads(msg.to_json()))
    )
    monkeypatch.setattr(live_job, "runtime_issue", lambda: None)
    _Nearest.instances.clear()
    return sent


def test_live_job_doubles_every_frame_and_keeps_the_sound(tmp_path, messages):
    source = _make_video(tmp_path / "in.mp4", 30)
    output = tmp_path / "out.mp4"
    live_job.run_live_video_job(
        _worker(tmp_path), "live-1", _request(source, output), upscaler_factory=_Nearest
    )
    assert output.is_file()
    with av.open(str(output)) as result:
        video = result.streams.video[0]
        assert (video.width, video.height) == (128, 96)
        assert len(result.streams.audio) == 1
        frames = sum(1 for _ in result.decode(video=0))
    assert frames == 30
    (upscaler,) = _Nearest.instances
    assert upscaler.calls == 30 and upscaler.closed
    assert upscaler.shape == live_video.LANDSCAPE_SHAPE
    assert upscaler.expected_frames == 30
    assert upscaler.checkpoint.name == "2xLocalSRLive_PULSE-32x4.safetensors"
    done = [m for m in messages if m["type"] == "video_job_completed"]
    assert len(done) == 1 and done[0]["data"]["frames_processed"] == 30
    assert done[0]["data"]["partial"] is False
    progress = [m for m in messages if m["type"] == "video_frame_completed"]
    assert progress and progress[-1]["data"]["frames_processed"] == 30


def test_live_job_refuses_a_video_larger_than_720p_before_loading(tmp_path, messages):
    source = _make_video(tmp_path / "big.mp4", 2, width=1920, height=1080, audio=False)
    with pytest.raises(ValueError, match="1280×720"):
        live_job.run_live_video_job(
            _worker(tmp_path),
            "live-2",
            _request(source, tmp_path / "out.mp4"),
            upscaler_factory=_Nearest,
        )
    assert _Nearest.instances == []
    assert not (tmp_path / "out.mp4").exists()


def test_live_job_runs_portrait_video_in_the_upright_program(tmp_path, messages):
    source = _make_video(tmp_path / "tall.mp4", 3, width=48, height=64, audio=False)
    live_job.run_live_video_job(
        _worker(tmp_path),
        "live-3",
        _request(source, tmp_path / "out.mp4"),
        upscaler_factory=_Nearest,
    )
    assert _Nearest.instances[0].shape == live_video.PORTRAIT_SHAPE


def test_live_job_stop_reports_cancelled_and_publishes_nothing(tmp_path, messages):
    source = _make_video(tmp_path / "in.mp4", 40, audio=False)
    cancel = threading.Event()

    def stop_after_five(upscaler):
        if upscaler.calls == 5:
            cancel.set()

    def factory(*args, **kwargs):
        made = _Nearest(*args, **kwargs)
        made.on_call = stop_after_five
        return made

    output = tmp_path / "out.mp4"
    live_job.run_live_video_job(
        _worker(tmp_path, cancel), "live-4", _request(source, output), upscaler_factory=factory
    )
    ends = [m["type"] for m in messages if m["type"] in {"job_cancelled", "video_job_completed"}]
    assert ends == ["job_cancelled"]
    assert not output.exists()
    assert _Nearest.instances[0].closed


@pytest.mark.parametrize(
    ("extra", "needle"),
    [
        ({"video_bit_depth": 10}, "8-bit"),
        ({"video_codec": "prores_hq"}, "8-bit"),
        ({"container": "sequence"}, "8-bit"),
        ({"hdr_mode": "preserve"}, "SDR"),
        ({"fps": 50.0}, "frame rate"),
        ({"interpolation": "x2"}, "interpolation"),
    ],
)
def test_live_job_refuses_what_the_live_mode_cannot_write(tmp_path, messages, extra, needle):
    with pytest.raises(ValueError, match=needle):
        live_job.run_live_video_job(
            _worker(tmp_path),
            "live-5",
            _request(tmp_path / "missing.mp4", tmp_path / "out.mp4", **extra),
            upscaler_factory=_Nearest,
        )
    assert _Nearest.instances == []


def test_live_job_refuses_off_apple_silicon(tmp_path, monkeypatch):
    monkeypatch.setattr(live_job, "runtime_issue", lambda: video_engines.LIVE_NOT_APPLE_SILICON)
    with pytest.raises(ValueError, match="Apple silicon"):
        live_job.run_live_video_job(
            _worker(tmp_path), "live-6", _request(tmp_path / "x.mp4", tmp_path / "o.mp4")
        )


def test_engine_lists_live_mode_only_where_it_runs(monkeypatch):
    from localsr.core import video_engines

    monkeypatch.setattr(video_engines, "live_runtime_issue", lambda: None)
    assert "live_ane" in server_module._video_engines()
    monkeypatch.setattr(
        video_engines, "live_runtime_issue", lambda: video_engines.LIVE_NOT_APPLE_SILICON
    )
    assert "live_ane" not in server_module._video_engines()


def test_video_job_dispatches_live_requests_to_the_live_job(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        live_job, "run_live_video_job", lambda server, job_id, data: calls.append(job_id)
    )
    monkeypatch.setattr(server_module, "send_message", lambda _msg: None)
    worker = SimpleNamespace(cancel_event=threading.Event(), _engine=None)
    WorkerServer._run_video_job(
        worker, "live-7", _request(tmp_path / "in.mp4", tmp_path / "out.mp4")
    )
    assert calls == ["live-7"]


def _fake_system_bridge(*supported):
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


@pytest.mark.parametrize(
    ("extra", "master"),
    [
        # Automatic on a Mac: the whole clip streams to the system HEVC encoder, no master.
        ({"video_codec": "hevc", "_automatic_codec": True}, False),
        ({"video_codec": "h264"}, False),
        # A trimmed clip goes through a lossless master first, so its room is still counted.
        ({"video_codec": "hevc", "start_frame": 2}, True),
        # AV1 is encoded in process: never a master.
        ({"video_codec": "av1"}, False),
    ],
)
def test_live_job_counts_a_master_only_where_one_is_written(
    tmp_path, messages, monkeypatch, extra, master
):
    from localsr.core import disk_space, media_bridge

    class StopAfterRoom(RuntimeError):
        pass

    seen = []

    def room(data, width, height, frames, master=False):
        seen.append((width, height, master))
        raise StopAfterRoom

    bridge = _fake_system_bridge(("h264", "mp4"), ("hevc", "mp4"))
    monkeypatch.setattr(media_bridge, "load_media_bridge", lambda _setting: bridge)
    monkeypatch.setattr(media_bridge, "validate_export", lambda *a, **kw: None)
    monkeypatch.setattr(disk_space, "require_video_room", room)
    source = _make_video(tmp_path / "in.mp4", 6, audio=False)
    with pytest.raises(StopAfterRoom):
        live_job.run_live_video_job(
            _worker(tmp_path),
            "live-room",
            _request(source, tmp_path / "out.mp4", **extra),
            upscaler_factory=_Nearest,
        )
    assert seen == [(128, 96, master)]


def test_live_job_reports_the_encoder_error_when_decoding_is_slow(tmp_path, messages, monkeypatch):
    # Bug hunt V8: the job closed the decoder while its thread was still inside it, and
    # "generator already executing" replaced the encoder's own error.
    import time

    import localsr.core.video_io as video_io

    source = _make_video(tmp_path / "in.mp4", 40)
    real = video_io.decode_timed_frames

    def slow(*args, **kwargs):
        for frame in real(*args, **kwargs):
            time.sleep(0.3)  # a source the system decoder reads slowly
            yield frame

    monkeypatch.setattr(video_io, "decode_timed_frames", slow)

    class Broken(_Nearest):
        def __call__(self, rgb):
            out = super().__call__(rgb)
            return out if self.calls < 3 else out[:-2]  # the encoder refuses frame 3

    with pytest.raises(Exception) as caught:
        live_job.run_live_video_job(
            _worker(tmp_path),
            "live-slow",
            _request(source, tmp_path / "out.mp4"),
            upscaler_factory=Broken,
        )
    assert "generator already executing" not in str(caught.value)
    assert "shape" in str(caught.value)
    assert Broken.instances[0].closed


def test_live_job_is_not_partial_when_its_output_path_is_spelled_unnormalised(tmp_path, messages):
    source = _make_video(tmp_path / "in.mp4", 6, audio=False)
    live_job.run_live_video_job(
        _worker(tmp_path),
        "live-path",
        _request(source, str(tmp_path) + "//out.mp4"),
        upscaler_factory=_Nearest,
    )
    (done,) = [m for m in messages if m["type"] == "video_job_completed"]
    assert done["data"]["partial"] is False and done["data"]["kept_frames"] == 0


def _make_tone_video(path: Path, count: int, fps: int = 25) -> Path:
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libvpx-vp9", rate=fps)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        sound = container.add_stream("flac", rate=48000)
        sound.layout = "mono"
        for index in range(count):
            frame = av.VideoFrame.from_ndarray(
                np.full((48, 64, 3), 60, dtype=np.uint8), format="rgb24"
            )
            frame.pts = index
            frame.time_base = Fraction(1, fps)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
        total = 48000 * count // fps
        tone = (0.3 * 32767 * np.sin(2 * np.pi * 440 * np.arange(total) / 48000)).astype(np.int16)
        for start in range(0, total, 1024):
            block = av.AudioFrame.from_ndarray(
                tone[None, start : start + 1024], format="s16", layout="mono"
            )
            block.sample_rate = 48000
            block.pts = start
            for packet in sound.encode(block):
                container.mux(packet)
        for packet in sound.encode():
            container.mux(packet)
    return path


def _loudest_sample(path: Path) -> float:
    with av.open(str(path)) as result:
        return max(
            float(np.abs(frame.to_ndarray().astype(np.float64)).max())
            for frame in result.decode(audio=0)
        )


def test_live_job_cleans_up_audio_when_asked(tmp_path, messages):
    # Bug hunt V13: the plan listed "Clean up audio" for Live x2, which ignored it.
    class Silencer:
        sample_rate = 48_000
        calls = 0

        def denoise_channels(self, channels, *, cancel_event=None, progress_cb=None):
            Silencer.calls += 1
            return np.zeros_like(channels)

    source = _make_tone_video(tmp_path / "in.mkv", 25)
    worker = _worker(tmp_path)
    worker._audio_denoiser = lambda _job_id, _data: Silencer()
    plain, cleaned = tmp_path / "plain.mkv", tmp_path / "cleaned.mkv"
    live_job.run_live_video_job(
        worker,
        "live-a",
        _request(source, plain, container="mkv", video_codec="av1"),
        upscaler_factory=_Nearest,
    )
    live_job.run_live_video_job(
        worker,
        "live-b",
        _request(source, cleaned, container="mkv", video_codec="av1", audio_denoise=True),
        upscaler_factory=_Nearest,
    )
    assert Silencer.calls >= 1
    assert _loudest_sample(plain) > 0.1 * _loudest_sample(source) > 0
    assert _loudest_sample(cleaned) < 0.01 * _loudest_sample(source)
    stages = {m["data"]["stage"] for m in messages if m["type"] == "video_stage_progress"}
    assert "audio_denoise" in stages
