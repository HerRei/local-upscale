"""A cancel is honoured until the output is published; after that the job is complete."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest
from test_video_interpolation import patched_worker, worker_request
from test_video_timing import IdentityEngine, make_vfr

import localsr.core.video_io as video_io
import localsr.worker.server as server_module
from localsr.core.video_io import encode_video


def _frames(count=3):
    for index in range(count):
        yield np.full((64, 64, 3), 40 * index, dtype=np.uint8)


def _leftovers(directory):
    return [path.name for path in directory.iterdir()]


def test_cancel_during_the_encoder_flush_publishes_nothing(tmp_path):
    cancel = threading.Event()

    def frames_then_cancel():
        yield from _frames()
        cancel.set()

    destination = tmp_path / "out.mp4"
    with pytest.raises(InterruptedError):
        encode_video(
            frames_then_cancel(),
            str(destination),
            fps=5.0,
            width=64,
            height=64,
            cancel_event=cancel,
        )
    assert _leftovers(tmp_path) == []


def test_cancel_during_the_container_close_publishes_nothing(tmp_path, monkeypatch):
    cancel = threading.Event()
    real_open = video_io.av.open

    class CancelsOnClose:
        def __init__(self, container):
            self._container = container

        def __getattr__(self, name):
            return getattr(self._container, name)

        def close(self):
            cancel.set()
            self._container.close()

    def open_container(path, mode="r", **options):
        container = real_open(path, mode=mode, **options)
        return CancelsOnClose(container) if mode == "w" else container

    monkeypatch.setattr(video_io.av, "open", open_container)
    with pytest.raises(InterruptedError):
        encode_video(
            _frames(),
            str(tmp_path / "out.mp4"),
            fps=5.0,
            width=64,
            height=64,
            cancel_event=cancel,
        )
    assert _leftovers(tmp_path) == []


def _run_temporal(tmp_path, monkeypatch, wrap_encode, keep=False):
    source = make_vfr(tmp_path / "source.mp4")
    output = tmp_path / "output.mp4"
    messages = []
    monkeypatch.setattr(server_module, "send_message", messages.append)
    real_encode = video_io.encode_video
    cancel = threading.Event()
    monkeypatch.setattr(
        video_io, "encode_video", lambda *a, **k: wrap_encode(real_encode, cancel, *a, **k)
    )
    worker = SimpleNamespace(
        cancel_event=cancel,
        _emit_live_preview=lambda _: None,
        _keep_partial_for_job=lambda _job: keep,
    )
    server_module.WorkerServer._run_temporal_video_job(
        worker,
        "job",
        {
            "video_path": str(source),
            "output_video_path": str(output),
            "preview_enabled": False,
        },
        lambda *_: IdentityEngine(),
    )
    return output, [type(message).__name__ for message in messages], messages


def test_temporal_job_cancelled_during_the_flush_is_cancelled_and_leaves_no_file(
    tmp_path, monkeypatch
):
    def encode(real, cancel, frames, *args, **kwargs):
        def then_cancel():
            yield from frames
            cancel.set()

        return real(then_cancel(), *args, **kwargs)

    output, kinds, _ = _run_temporal(tmp_path, monkeypatch, encode)
    assert "JobCancelled" in kinds and "VideoJobCompleted" not in kinds
    assert not output.exists()


def test_temporal_job_cancelled_after_publication_reports_the_saved_output(tmp_path, monkeypatch):
    def encode(real, cancel, *args, **kwargs):
        result = real(*args, **kwargs)
        cancel.set()  # during the container close, the model release or other cleanup
        return result

    output, kinds, messages = _run_temporal(tmp_path, monkeypatch, encode)
    assert output.is_file()
    assert "VideoJobCompleted" in kinds and "JobCancelled" not in kinds
    completed = next(m for m in messages if type(m).__name__ == "VideoJobCompleted")
    assert completed.output_path == str(output)


def test_temporal_job_stopped_with_keep_reports_the_finished_part(tmp_path, monkeypatch):
    def encode(real, cancel, frames, *args, **kwargs):
        def cancel_after_two():
            for index, frame in enumerate(frames):
                if index == 2:
                    cancel.set()
                yield frame

        return real(cancel_after_two(), *args, **kwargs)

    output, kinds, messages = _run_temporal(tmp_path, monkeypatch, encode, keep=True)
    assert "VideoJobCompleted" in kinds and "JobCancelled" not in kinds
    completed = next(m for m in messages if type(m).__name__ == "VideoJobCompleted")
    assert completed.partial
    assert completed.output_path != str(output)
    assert Path(completed.output_path).is_file()
    assert "_partial_" in Path(completed.output_path).name
    assert not output.exists()


def _frame_by_frame_server(monkeypatch, tmp_path, fake_run):
    server, _bundle, _loaded, _captured = patched_worker(monkeypatch, tmp_path)
    messages = []
    monkeypatch.setattr(server_module, "send_message", messages.append)
    monkeypatch.setattr(server_module, "run_video_job", fake_run)
    server._run_video_job("job", worker_request(tmp_path))
    return server, [type(message).__name__ for message in messages], messages


def test_frame_by_frame_job_cancelled_after_publication_reports_the_saved_output(
    monkeypatch, tmp_path
):
    holder = {}

    def run_then_cancel(**kwargs):
        holder["cancel"] = kwargs["cancel_event"]
        kwargs["cancel_event"].set()
        return SimpleNamespace(
            output_path=kwargs["config"].output_video_path,
            frames_processed=3,
            elapsed_seconds=1.0,
            inference_seconds=1.0,
            partial=False,
            kept_seconds=0.0,
            kept_frames=0,
        )

    _server, kinds, messages = _frame_by_frame_server(monkeypatch, tmp_path, run_then_cancel)
    assert "VideoJobCompleted" in kinds and "JobCancelled" not in kinds
    completed = next(m for m in messages if type(m).__name__ == "VideoJobCompleted")
    assert completed.output_path == str(tmp_path / "output.mp4")


def test_frame_by_frame_job_cancelled_before_publication_is_cancelled(monkeypatch, tmp_path):
    def interrupted(**kwargs):
        kwargs["cancel_event"].set()
        raise InterruptedError("video job cancelled")

    _server, kinds, _ = _frame_by_frame_server(monkeypatch, tmp_path, interrupted)
    assert "JobCancelled" in kinds and "VideoJobCompleted" not in kinds


def test_streamed_system_stop_closes_input_and_publishes_partial(tmp_path, monkeypatch):
    from fractions import Fraction

    from localsr.core.video_io import TimedVideoFrame, _system_stream_export

    calls = []
    source = tmp_path / "source.mp4"
    source.touch()

    class FakeSystem:
        def encode_frames(self, frames, final, **options):
            assert options["cancel_event"] is None
            assert options["audio"] is None
            calls.append(len(list(frames)))
            final.write_bytes(b"video")

    def remux(video, audio, output, **options):
        assert audio == source
        assert options["force_audio_transcode"]
        assert options["cut_packet_durations"]
        output.write_bytes(video.read_bytes() + b"audio")
        return True

    monkeypatch.setattr(video_io, "_remux_source_streams", remux)
    rgb = np.zeros((4, 4, 3), dtype=np.uint8)

    def frames():
        yield TimedVideoFrame(0, rgb, Fraction(0), Fraction(1, 2), Fraction(1, 2))
        yield TimedVideoFrame(1, rgb, Fraction(1, 2), Fraction(1, 2), Fraction(1, 2))
        raise InterruptedError("stopped")

    result = _system_stream_export(
        frames(),
        tmp_path / "out.mp4",
        system=FakeSystem(),
        video_codec="hevc",
        container_format="mp4",
        crf=18,
        fps=2,
        audio_source=str(source),
        cancel_event=threading.Event(),
        temporary_directory=None,
        keep_partial=True,
        stage_callback=calls.append,
    )
    assert calls == ["partial_finalizing", 2]
    assert result.endswith("out_partial_0m01s.mp4")
    assert Path(result).read_bytes() == b"videoaudio"


@pytest.mark.parametrize("keep", [True, False])
def test_temporal_stop_right_after_the_first_window_keeps_that_window(tmp_path, monkeypatch, keep):
    """Bug hunt 2026-11-23: a stop after SeedVR's first window threw its frames away."""

    def encode(real, cancel, frames, *args, **kwargs):
        cancel.set()  # the window is done; the encoder has not read a frame yet
        return real(frames, *args, **kwargs)

    output, kinds, messages = _run_temporal(tmp_path, monkeypatch, encode, keep=keep)
    if not keep:
        assert "JobCancelled" in kinds and "VideoJobCompleted" not in kinds
        assert not any(path.name.startswith("output") for path in tmp_path.iterdir())
        return
    completed = next(m for m in messages if type(m).__name__ == "VideoJobCompleted")
    assert completed.partial
    with av.open(completed.output_path) as container:
        written = sum(1 for _ in container.decode(video=0))
    assert written > 0
    assert written == completed.frames_processed


def test_a_stop_that_keeps_after_the_last_frame_saves_the_whole_video(tmp_path):
    """Argon 11-23: every frame was written, then Keep; the finished video must not be lost."""
    cancel = threading.Event()

    def frames_then_stop():
        yield from _frames()
        cancel.set()

    destination = tmp_path / "out.mp4"
    written = encode_video(
        frames_then_stop(),
        str(destination),
        fps=5.0,
        width=64,
        height=64,
        cancel_event=cancel,
        keep_partial=True,
    )
    assert written == str(destination)
    with av.open(written) as container:
        assert sum(1 for _ in container.decode(video=0)) == 3


def test_a_kept_part_with_the_name_of_an_earlier_one_gets_a_number(tmp_path):
    """Hermes, 11-23: a second kept part of the same length found the name taken and the
    whole kept part was lost ("already exists ... this result was not saved")."""
    names = []
    for _ in range(2):
        cancel = threading.Event()

        def stopped_after_two(cancel=cancel):
            frames = _frames()
            yield next(frames)
            yield next(frames)
            cancel.set()
            raise InterruptedError("stopped")

        names.append(
            encode_video(
                stopped_after_two(),
                str(tmp_path / "clip_video_4x.mkv"),
                fps=5.0,
                width=64,
                height=64,
                container_format="mkv",
                cancel_event=cancel,
                keep_partial=True,
            )
        )
    assert [Path(name).name for name in names] == [
        "clip_video_4x_partial_0m00s.mkv",
        "clip_video_4x_partial_0m00s-2.mkv",
    ]
    assert all(Path(name).is_file() for name in names)


@pytest.mark.parametrize("keep", [True, False])
def test_frame_by_frame_deflicker_stop_honours_keep_and_discard(tmp_path, keep):
    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    source = make_vfr(tmp_path / "source.mp4")
    output = tmp_path / "out.mp4"
    cancel = threading.Event()

    class StopAfterSixEngine(IdentityEngine):
        def process_frame(self, *, img_tensor, **kwargs):
            self.calls = getattr(self, "calls", 0) + 1
            if self.calls == 6:
                cancel.set()
            return super().process_frame(img_tensor=img_tensor, **kwargs)

    config = VideoJobConfig(
        video_path=str(source),
        model_path="identity.pth",
        output_video_path=str(output),
        model_info=SimpleNamespace(scale=1),
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        deflicker=True,
        keep_partial=keep,
    )
    if not keep:
        with pytest.raises(InterruptedError):
            run_video_job(config=config, engine=StopAfterSixEngine(), cancel_event=cancel)
        assert not output.exists()
        assert not list(tmp_path.glob("out_partial_*"))
        return

    result = run_video_job(config=config, engine=StopAfterSixEngine(), cancel_event=cancel)
    assert result.partial
    assert Path(result.output_path).is_file()
    assert result.kept_frames == 6
    assert not output.exists()


def test_sequence_export_places_frames_temp_folder_inside_scratch_or_beside_output(tmp_path):
    import os
    import subprocess
    import sys

    out_dir = tmp_path / "outputs"
    out_dir.mkdir()
    scratch = out_dir / ".localsr-job-00000000-0000-4000-8000-000000000001"
    scratch.mkdir()

    seen_during: dict[str, list[str]] = {}

    def watched_frames():
        frames = list(_frames())
        yield frames[0]
        seen_during["out"] = sorted(p.name for p in out_dir.iterdir())
        seen_during["scratch"] = sorted(p.name for p in scratch.iterdir())
        yield from frames[1:]

    seq_dest = out_dir / "seq_out"
    written = encode_video(
        watched_frames(),
        str(seq_dest),
        fps=5.0,
        width=64,
        height=64,
        container_format="sequence",
        video_codec="png16",
        temporary_directory=str(scratch),
    )
    assert written == str(seq_dest)
    assert seen_during["out"] == [scratch.name]
    assert any(name.startswith(".localsr-frames-") for name in seen_during["scratch"])
    assert (seq_dest / "frame_000003.png").is_file()
    assert (seq_dest / "sequence.json").is_file()
    assert list(scratch.iterdir()) == []

    # Real uncatchable process exit mid-sequence: host cleanup of .localsr-job-* leaves nothing.
    crash_scratch = out_dir / ".localsr-job-00000000-0000-4000-8000-000000000002"
    crash_scratch.mkdir()
    script = (
        "import os, numpy as np\n"
        "from localsr.core.video_io import encode_video\n"
        "def dying():\n"
        "    yield np.zeros((16, 16, 3), dtype=np.uint8)\n"
        "    os._exit(99)\n"
        f"encode_video(dying(), {str(out_dir / 'crashed_seq')!r}, fps=5.0, width=16, height=16, "
        f"container_format='sequence', video_codec='png16', temporary_directory={str(crash_scratch)!r})\n"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    proc = subprocess.run([sys.executable, "-c", script], env=env, check=False)
    assert proc.returncode == 99
    assert sorted(p.name for p in out_dir.iterdir()) == sorted(
        [seq_dest.name, scratch.name, crash_scratch.name]
    )
    assert any(p.name.startswith(".localsr-frames-") for p in crash_scratch.iterdir())

    # CLI path (temporary_directory=None) still stages in destination.parent and publishes cleanly.
    cli_dir = tmp_path / "cli_outputs"
    cli_dir.mkdir()
    cli_seen: list[str] = []

    def cli_frames():
        frames = list(_frames())
        yield frames[0]
        cli_seen.extend(sorted(p.name for p in cli_dir.iterdir()))
        yield from frames[1:]

    cli_dest = cli_dir / "seq_cli"
    encode_video(
        cli_frames(),
        str(cli_dest),
        fps=5.0,
        width=64,
        height=64,
        container_format="sequence",
        video_codec="tiff16",
        temporary_directory=None,
    )
    assert any(name.startswith(".localsr-frames-") for name in cli_seen)
    assert sorted(p.name for p in cli_dir.iterdir()) == ["seq_cli"]
    assert (cli_dest / "frame_000003.tiff").is_file()


def test_system_stream_export_places_media_temp_folder_inside_scratch_or_beside_output(tmp_path):
    import os
    import subprocess
    import sys

    from localsr.core.video_io import _system_stream_export

    out_dir = tmp_path / "video_outputs"
    out_dir.mkdir()
    scratch = out_dir / ".localsr-job-00000000-0000-4000-8000-000000000003"
    scratch.mkdir()
    audio_in = tmp_path / "audio_source.mkv"
    with av.open(str(audio_in), "w") as container:
        a_stream = container.add_stream("pcm_s16le", rate=48000)
        a_stream.layout = "mono"
        frame = av.AudioFrame.from_ndarray(
            np.zeros((1, 480), dtype=np.int16), format="s16", layout="mono"
        )
        frame.sample_rate = 48000
        for packet in a_stream.encode(frame):
            container.mux(packet)
        for packet in a_stream.encode():
            container.mux(packet)

    observed_wav_parents: list[Path] = []
    observed_out_entries: list[str] = []

    class FakeSystem:
        def source_audio(self, source: Path, wav_path: Path, _cancel_event):
            observed_wav_parents.append(wav_path.parent.parent)
            wav_path.write_bytes(b"RIFF")
            return wav_path

        def encode_frames(self, frames, final: Path, **options):
            assert options["audio"] is not None and options["audio"].is_file()
            observed_out_entries.extend(sorted(p.name for p in out_dir.iterdir()))
            list(frames)
            final.write_bytes(b"encoded-mp4")

    dest = out_dir / "movie.mp4"
    written = _system_stream_export(
        _frames(),
        dest,
        system=FakeSystem(),
        video_codec="h264",
        container_format="mp4",
        crf=18,
        fps=5.0,
        audio_source=str(audio_in),
        cancel_event=threading.Event(),
        temporary_directory=str(scratch),
    )
    assert written == str(dest)
    assert observed_wav_parents == [scratch]
    assert observed_out_entries == [scratch.name]
    assert dest.read_bytes() == b"encoded-mp4"
    assert list(scratch.iterdir()) == []

    # Real uncatchable process exit mid-encode leaves localsr-media-* inside crash_scratch only.
    crash_scratch = out_dir / ".localsr-job-00000000-0000-4000-8000-000000000004"
    crash_scratch.mkdir()
    script = (
        "import os\n"
        "from pathlib import Path\n"
        "from localsr.core.video_io import _system_stream_export\n"
        "class DyingSystem:\n"
        "    def source_audio(self, src, wav, cancel):\n"
        "        wav.write_bytes(b'RIFF')\n"
        "        return wav\n"
        "    def encode_frames(self, frames, final, **kw):\n"
        "        os._exit(98)\n"
        f"_system_stream_export(iter(()), Path({str(out_dir / 'crashed.mp4')!r}), "
        f"system=DyingSystem(), video_codec='h264', container_format='mp4', crf=18, fps=5.0, "
        f"audio_source={str(audio_in)!r}, cancel_event=None, temporary_directory={str(crash_scratch)!r})\n"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    proc = subprocess.run([sys.executable, "-c", script], env=env, check=False)
    assert proc.returncode == 98
    assert sorted(p.name for p in out_dir.iterdir()) == sorted(
        [dest.name, scratch.name, crash_scratch.name]
    )
    assert any(p.name.startswith("localsr-media-") for p in crash_scratch.iterdir())

    # CLI path (temporary_directory=None) stages in destination.parent and cleans up on completion.
    cli_dir = tmp_path / "cli_video_outputs"
    cli_dir.mkdir()
    observed_wav_parents.clear()
    observed_out_entries.clear()
    cli_dest = cli_dir / "cli_movie.mp4"

    class CliFakeSystem(FakeSystem):
        def encode_frames(self, frames, final: Path, **options):
            observed_out_entries.extend(sorted(p.name for p in cli_dir.iterdir()))
            list(frames)
            final.write_bytes(b"cli-mp4")

    _system_stream_export(
        _frames(),
        cli_dest,
        system=CliFakeSystem(),
        video_codec="h264",
        container_format="mp4",
        crf=18,
        fps=5.0,
        audio_source=str(audio_in),
        cancel_event=threading.Event(),
        temporary_directory=None,
    )
    assert observed_wav_parents == [cli_dir]
    assert any(name.startswith("localsr-media-") for name in observed_out_entries)
    assert sorted(p.name for p in cli_dir.iterdir()) == ["cli_movie.mp4"]


@pytest.mark.parametrize(
    "field_name", ["scratch_directory", "output_temporary_directory", "temporary_directory"]
)
def test_worker_video_job_forwards_all_scratch_directory_fields(monkeypatch, tmp_path, field_name):
    captured: list[str | None] = []
    scratch = tmp_path / f"scratch-{field_name}"
    scratch.mkdir()

    def record_job(**kwargs):
        config = kwargs["config"]
        captured.append(config.temporary_directory)
        return SimpleNamespace(
            output_path=config.output_video_path,
            frames_processed=3,
            elapsed_seconds=1.0,
            inference_seconds=1.0,
            partial=False,
            kept_seconds=0.0,
            kept_frames=0,
        )

    server, _bundle, _loaded, _captured = patched_worker(monkeypatch, tmp_path)
    monkeypatch.setattr(server_module, "send_message", lambda _m: None)
    monkeypatch.setattr(server_module, "run_video_job", record_job)
    req = worker_request(tmp_path)
    req.pop("temporary_directory", None)
    req.pop("scratch_directory", None)
    req.pop("output_temporary_directory", None)
    req[field_name] = str(scratch)
    server._run_video_job(f"vid-{field_name}", req)
    assert captured == [str(scratch)]
