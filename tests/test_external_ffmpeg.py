"""The licensing boundary: bundled royalty-free codecs and an optional user-installed FFmpeg."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import av
import numpy as np
import pytest
from test_hdr import make_hdr
from test_video_delivery import caption_cues, make_mov_text_mp4
from test_video_timing import make_vfr, run_standard, timestamps

from localsr.core import external_ffmpeg, media_codecs
from localsr.core.external_ffmpeg import (
    ExternalFFmpeg,
    ExternalFFmpegError,
    SourcePlan,
    decodable_source,
    external_has_audio,
    external_timing,
    first_frame_source,
    load_external_ffmpeg,
    plan_source,
    transcode_output,
)
from localsr.core.video_io import (
    VideoStageError,
    decode_timed_frames,
    encode_video,
    probe_video,
    probe_video_preview,
)
from localsr.core.video_playback import prepare_playback


@pytest.fixture
def user_ffmpeg():
    binary = shutil.which("ffmpeg")
    if not binary:
        pytest.skip("needs a user-installed ffmpeg")
    return load_external_ffmpeg(binary)


@pytest.fixture
def clean_runtime():
    """Refusal tests need the licensing-clean runtime, not PyPI's PyAV."""
    if "h264" in av.codecs_available:
        pytest.skip(
            "this environment uses PyPI's PyAV; run packaging/ffmpeg/install_media_runtime.py"
        )


def ffprobe_streams(path: Path) -> list[dict]:
    binary = shutil.which("ffprobe")
    if not binary:
        pytest.skip("needs a user-installed ffprobe to inspect H.264/HEVC output")
    result = subprocess.run(
        [binary, "-v", "error", "-show_streams", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)["streams"]


def make_h264_aac(path: Path, user_ffmpeg, frames: int = 12) -> Path:
    subprocess.run(
        [
            user_ffmpeg.path,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=64x48:rate=12,trim=end_frame={frames}",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
    )
    return path


def test_bundled_runtime_contains_only_policy_codecs():
    policy = json.loads(
        (Path(__file__).resolve().parents[1] / "packaging/ffmpeg/codec-policy.json").read_text()
    )
    if "libx264" in av.codecs_available:
        pytest.skip("this environment uses a development PyAV with GPL codecs")
    names = {
        policy["runtime_codec_names"].get(n, n) for n in policy["decoders"] + policy["encoders"]
    }
    assert set(av.codecs_available) <= names
    for forbidden in ("h264", "hevc", "aac", "libx264", "libx265", "mpeg4", "wmv2"):
        assert forbidden not in av.codecs_available


@pytest.mark.parametrize(
    "codec,container,hdr,message",
    [
        ("ffv1", "mp4", False, "MKV"),
        ("h264", "mp4", True, "cannot preserve HDR"),
        ("x264", "mp4", False, "Unsupported video codec"),
        ("av1", "avi", False, "Unsupported video container"),
        ("vp9", "avi", False, "Unsupported video container"),
    ],
)
def test_output_validation_rejects_unsupported_combinations(codec, container, hdr, message):
    with pytest.raises(ValueError, match=message):
        media_codecs.validate_output(codec, container, hdr=hdr)


@pytest.mark.parametrize("codec,container", [("av1", "mp4"), ("vp9", "mkv"), ("ffv1", "mkv")])
def test_bundled_exports_round_trip_with_timing(tmp_path, codec, container):
    source = make_vfr(tmp_path / "source.mp4")
    output = tmp_path / f"out.{container}"
    run_standard(source, output, video_codec=codec, container=container)
    assert timestamps(output) == pytest.approx(timestamps(source), abs=0.002)
    expected = {"av1": "libdav1d", "vp9": "vp9", "ffv1": "ffv1"}[codec]
    with av.open(str(output)) as result:
        assert result.streams.video[0].codec_context.name == expected


def test_probe_failure_message_carries_the_ffmpeg_reason_only_when_set():
    from localsr.protocol.messages import MediaProbeFailed

    plain = json.loads(MediaProbeFailed("a.mp4", "Truncated file").to_json())
    assert plain["data"] == {"media_path": "a.mp4", "error_message": "Truncated file"}
    needs = json.loads(
        MediaProbeFailed(
            "b.mp4",
            media_codecs.UNDECODABLE_VIDEO_MESSAGE,
            reason=media_codecs.EXTERNAL_FFMPEG_REQUIRED,
        ).to_json()
    )
    assert needs["data"]["reason"] == "external_ffmpeg_required"


def test_h264_source_needs_user_ffmpeg_then_converts_losslessly(
    tmp_path, user_ffmpeg, clean_runtime
):
    source = make_h264_aac(tmp_path / "phone.mp4", user_ffmpeg)
    assert plan_source(str(source)) == plan_source(str(source), "mkv")
    # Parameter copying accepts AAC in both MP4 and Matroska without a decoder.
    assert plan_source(str(source), "mp4") == SourcePlan(False, False)
    assert plan_source(str(source), "mkv") == SourcePlan(False, False)
    with pytest.raises(
        media_codecs.UndecodableVideoError, match="patent-licensed format"
    ) as refused:
        probe_video_preview(str(source))
    assert refused.value.reason == media_codecs.EXTERNAL_FFMPEG_REQUIRED
    with pytest.raises(ValueError, match="patent-licensed format"):
        run_standard(source, tmp_path / "refused.mp4")
    assert not (tmp_path / "refused.mp4").exists()

    probe, jpeg = probe_video_preview(str(source), external_ffmpeg=user_ffmpeg)
    assert (probe.width, probe.height, probe.codec) == (64, 48, "external")
    assert probe.frame_count == 12 and jpeg.startswith(b"\xff\xd8")

    output = tmp_path / "enhanced.mp4"
    run_video = run_standard(
        source,
        output,
        external_ffmpeg=user_ffmpeg,
        temporary_directory=str(tmp_path),
    )
    assert run_video.frames_processed == 12
    assert not list(tmp_path.glob("localsr-external-*"))
    with av.open(str(output)) as result:
        assert result.streams.video[0].codec_context.name == "libdav1d"
        packets = [bytes(p) for p in result.demux(result.streams.audio[0]) if p.dts is not None]
    assert (
        next(s for s in ffprobe_streams(output) if s["codec_type"] == "audio")["codec_name"]
        == "aac"
    )
    with av.open(str(source)) as original:
        assert packets and packets == [
            bytes(p) for p in original.demux(original.streams.audio[0]) if p.dts is not None
        ]
    assert len(timestamps(output)) == 12


@pytest.mark.parametrize("codec,container", [("h264", "mp4"), ("hevc", "mkv")])
def test_h264_and_hevc_exports_are_written_by_user_ffmpeg(tmp_path, user_ffmpeg, codec, container):
    # x265 4.1 crashes on frames under 64 px.
    source = make_vfr(tmp_path / "source.mp4", width=64, height=64)
    frames = list(decode_timed_frames(str(source)))
    output = tmp_path / f"export.{container}"
    with pytest.raises(VideoStageError, match="FFmpeg installed on this computer"):
        encode_video(
            iter(frames),
            str(output),
            fps=25,
            width=64,
            height=64,
            video_codec=codec,
            container_format=container,
        )
    stages = []
    encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=64,
        height=64,
        video_codec=codec,
        container_format=container,
        external_ffmpeg=user_ffmpeg,
        stage_callback=stages.append,
    )
    assert stages == ["external_encode"]
    assert not list(tmp_path.glob(".export.*.tmp"))
    video = next(stream for stream in ffprobe_streams(output) if stream["codec_type"] == "video")
    assert video["codec_name"] == codec
    assert int(video["nb_frames"] if "nb_frames" in video else len(frames)) == len(frames)


def test_hevc_hdr_source_and_export_through_user_ffmpeg(tmp_path, user_ffmpeg, clean_runtime):
    source = make_hdr(tmp_path / "camera.mp4", 18, codec="libx265", audio="aac")
    with pytest.raises(ValueError, match="patent-licensed format"):
        probe_video(str(source))
    assert probe_video(str(source), user_ffmpeg, str(tmp_path)).hdr_format == "HLG"
    with decodable_source(str(source), ffmpeg=user_ffmpeg, temporary_directory=str(tmp_path)) as (
        frames_path,
        _audio,
    ):
        frames = list(decode_timed_frames(frames_path, 0, 2, hdr_mode="preserve"))
    output = tmp_path / "hdr.mp4"
    encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=64,
        height=64,
        video_codec="hevc",
        hdr_format="HLG",
        external_ffmpeg=user_ffmpeg,
    )
    video = next(stream for stream in ffprobe_streams(output) if stream["codec_type"] == "video")
    assert (video["codec_name"], video["pix_fmt"], video["color_transfer"]) == (
        "hevc",
        "yuv420p10le",
        "arib-std-b67",
    )


def test_playback_copy_of_h264_source_is_royalty_free_webm(tmp_path, user_ffmpeg, clean_runtime):
    source = make_h264_aac(tmp_path / "phone.mp4", user_ffmpeg)
    output = tmp_path / "preview.webm"
    with pytest.raises(ValueError, match="patent-licensed format"):
        prepare_playback(source, output)
    events = []
    prepare_playback(source, output, progress=events.append, external_ffmpeg=user_ffmpeg)
    assert events[0]["stage"] == "Converting the source video"
    with av.open(str(output)) as result:
        assert result.format.name.startswith("matroska")
        assert result.streams.video[0].codec_context.name == "vp9"
        assert result.streams.audio[0].codec_context.name == "opus"
    assert len(list(decode_timed_frames(str(output)))) == 12


def test_user_ffmpeg_selection_is_validated(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCALSR_EXTERNAL_FFMPEG", raising=False)
    assert load_external_ffmpeg("") is None
    with pytest.raises(ExternalFFmpegError, match="not an executable"):
        load_external_ffmpeg(str(tmp_path / "missing"))
    # Windows runs a batch file directly but not a shell script.
    if os.name == "nt":
        impostor = tmp_path / "ffmpeg.cmd"
        impostor.write_text("@echo hello\r\n")
    else:
        impostor = tmp_path / "ffmpeg"
        impostor.write_text("#!/bin/sh\necho hello\n")
        impostor.chmod(0o755)
    with pytest.raises(ExternalFFmpegError, match="does not identify as FFmpeg"):
        load_external_ffmpeg(str(impostor))


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script stands in for FFmpeg")
def test_an_ffmpeg_that_does_not_start_is_refused_with_the_reason(tmp_path, monkeypatch):
    # #264: "does not identify as FFmpeg" left the user nothing to act on. What the dynamic
    # loader printed when Fedora 45's FFmpeg got the 0.7.4 AppImage's libraries:
    monkeypatch.delenv("LOCALSR_EXTERNAL_FFMPEG", raising=False)
    calls = tmp_path / "calls.txt"
    fake = tmp_path / "my tools" / "ffmpeg"
    fake.parent.mkdir()
    fake.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{calls}"\n'
        "m=/tmp/.mount_LocalSbPhbGN/usr/lib\n"
        'echo "$0: $m/LocalSR/engine/_internal/libstdc++.so.6: version'
        " \\`CXXABI_1.3.15' not found (required by /lib64/libopenal.so.1)\" >&2\n"
        "echo \"$0: $m/libgnutls.so.30: version \\`GNUTLS_3_7_7' not found"
        ' (required by /home/someone/.local/lib/libsamba-hostconfig.so.0)" >&2\n'
        "echo >&2\n"
        "exit 1\n"
    )
    fake.chmod(0o755)
    with pytest.raises(ExternalFFmpegError) as refused:
        load_external_ffmpeg(str(fake))
    assert str(refused.value) == (
        f"The selected FFmpeg could not run ({fake}, exit code 1): libgnutls.so.30: version "
        "`GNUTLS_3_7_7' not found (required by libsamba-hostconfig.so.0)"
    )
    # It is not asked for its encoders once it has failed to start.
    assert calls.read_text().splitlines() == ["-hide_banner -version"]

    fake.write_text(f"#!/bin/sh\necho '{'x' * 2000}' >&2\nkill -SEGV $$\n")
    with pytest.raises(ExternalFFmpegError) as crashed:
        load_external_ffmpeg(str(fake))
    message = str(crashed.value)
    assert message.startswith(f"The selected FFmpeg could not run ({fake}, signal 11): xxx")
    detail = message.split("): ", 1)[1]
    assert len(detail) == 200 and detail.endswith("…")


@pytest.fixture
def frozen_engine_library_path(tmp_path, monkeypatch):
    """A frozen Linux engine: PyInstaller put the bundle's own libraries on LD_LIBRARY_PATH."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path / "_internal"))
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    monkeypatch.delenv("LOCALSR_EXTERNAL_FFMPEG", raising=False)


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script stands in for FFmpeg")
def test_the_user_ffmpeg_starts_without_the_engine_libraries(tmp_path, frozen_engine_library_path):
    # With the bundle's older libstdc++ on its library path, Fedora 45's FFmpeg does not
    # start, and "use the FFmpeg installed on this computer" refused it (0.7.4 on ddp).
    marker = tmp_path / "library-paths.txt"
    fake = tmp_path / "ffmpeg"
    fake.write_text(
        "#!/bin/sh\n"
        f'echo "${{LD_LIBRARY_PATH}}" >> "{marker}"\n'
        '[ -n "$LD_LIBRARY_PATH" ] && exit 127\n'
        'case "$*" in\n'
        '  *-version*) echo "ffmpeg version 9.9-test" ;;\n'
        '  *-encoders*) echo " V....D libx264 H.264" ;;\n'
        '  *-i*) echo "  Stream #0:1: Audio: aac" >&2 ;;\n'
        "esac\n"
    )
    fake.chmod(0o755)
    ffmpeg = load_external_ffmpeg(str(fake))
    assert ffmpeg is not None and ffmpeg.version == "9.9-test"
    assert "libx264" in ffmpeg.encoders
    assert external_has_audio(ffmpeg, str(tmp_path / "clip.mp4"))
    external_timing(ffmpeg, str(tmp_path / "clip.mp4"))
    external_ffmpeg._run(ffmpeg, ["-version"], cancel_event=None, stage="test")
    assert marker.read_text().splitlines() == [""] * 5


def test_conversion_cancel_watcher_stops_the_child_tree(monkeypatch):
    cancel = threading.Event()
    cancel.set()
    caller = threading.current_thread()
    stopped_by_watcher = []
    started = []
    start = external_ffmpeg.start_child
    stop = external_ffmpeg.stop_child

    def launch(_command, **options):
        process = start([sys.executable, "-c", "import time; time.sleep(10)"], **options)
        started.append(process)
        return process

    def record_stop(process):
        if threading.current_thread() is not caller:
            stopped_by_watcher.append(process)
        stop(process)

    monkeypatch.setattr(external_ffmpeg, "start_child", launch)
    monkeypatch.setattr(external_ffmpeg, "stop_child", record_stop)
    ffmpeg = ExternalFFmpeg("ffmpeg", "test", frozenset())
    try:
        with pytest.raises(InterruptedError, match="video job cancelled"):
            external_ffmpeg._run(ffmpeg, [], cancel_event=cancel, stage="test")
        assert len(started) == 1
        assert stopped_by_watcher == started
        assert started[0].poll() is not None
    finally:
        for process in started:
            stop(process)
            process.stdout.close()


def test_cancelled_conversion_leaves_no_intermediate(tmp_path, user_ffmpeg, clean_runtime):
    source = make_h264_aac(tmp_path / "phone.mp4", user_ffmpeg, frames=240)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        with decodable_source(
            str(source),
            ffmpeg=user_ffmpeg,
            temporary_directory=str(tmp_path),
            cancel_event=cancel,
        ):
            pass
    assert not list(tmp_path.glob("localsr-external-*"))


def test_audio_that_cannot_be_copied_becomes_opus(tmp_path):
    source = tmp_path / "pcm.mkv"
    with av.open(str(source), "w") as container:
        video = container.add_stream("ffv1", rate=10)
        video.width, video.height, video.pix_fmt = 32, 24, "yuv420p"
        audio = container.add_stream("pcm_s16le", rate=48000)
        audio.layout = "stereo"
        for index in range(10):
            frame = av.VideoFrame.from_ndarray(np.full((24, 32, 3), index, np.uint8), "rgb24")
            for packet in video.encode(frame):
                container.mux(packet)
            samples = np.zeros((1, 9600), np.int16)
            sound = av.AudioFrame.from_ndarray(samples, format="s16", layout="stereo")
            sound.sample_rate = 48000
            for packet in audio.encode(sound):
                container.mux(packet)
        for stream in (video, audio):
            for packet in stream.encode():
                container.mux(packet)
    output = tmp_path / "out.mp4"
    messages = []
    encode_video(
        decode_timed_frames(str(source)),
        str(output),
        fps=10,
        width=32,
        height=24,
        audio_source=str(source),
        warning_callback=messages.append,
    )
    assert any("converted to Opus" in message for message in messages)
    with av.open(str(output)) as result:
        assert result.streams.audio[0].codec_context.name == "opus"


@pytest.mark.parametrize("name", ["concat:a.mkv|b.mkv", "http:clip.mkv", "clip|copy.mkv"])
def test_every_local_path_reaches_the_user_ffmpeg_through_its_file_protocol(
    tmp_path, monkeypatch, name
):
    commands: list[list[str]] = []

    class Finished:
        stderr = ""

    def run(command, **_options):
        commands.append(command)
        return Finished()

    monkeypatch.setattr(external_ffmpeg, "_run", lambda _ffmpeg, arguments, **_: run(arguments))
    monkeypatch.setattr(external_ffmpeg.subprocess, "run", run)
    monkeypatch.setattr(external_ffmpeg, "plan_source", lambda *_, **__: SourcePlan(False, True))
    ffmpeg = ExternalFFmpeg("ffmpeg", "7.0", frozenset({"libx264"}))

    with decodable_source(name, ffmpeg=ffmpeg, temporary_directory=str(tmp_path)):
        pass
    with first_frame_source(name, ffmpeg=ffmpeg, temporary_directory=str(tmp_path)):
        pass
    external_timing(ffmpeg, name)
    external_has_audio(ffmpeg, name)
    transcode_output(
        ffmpeg,
        tmp_path / name,
        tmp_path / f"out {name}",
        video_codec="h264",
        container="mp4",
        crf=20,
    )

    assert len(commands) == 5
    for command in commands:
        source = command[command.index("-i") + 1]
        assert source.startswith("file:") and source.endswith(name), command
    for written in (commands[0], commands[1], commands[4]):
        assert written[-1].startswith("file:"), written
    assert commands[4][-1] == "file:" + str(tmp_path / f"out {name}")


def test_every_user_ffmpeg_input_may_only_open_local_files_and_pipes(tmp_path, monkeypatch):
    """A playlist dressed up as a video (HLS text saved as .mp4) must not make an older
    user FFmpeg (before the CVE-2023-6601 fix) fetch a URL: every ``-i`` carries the
    file,pipe protocol whitelist, whichever way LocalSR starts the program."""
    from types import SimpleNamespace

    from PIL import Image

    from localsr.core import child_processes, sequence_proxy
    from localsr.core.image_sequence import open_sequence

    commands: list[list[str]] = []

    def launch(command, **options):
        commands.append(list(command))
        # Stands in for FFmpeg: reads whatever it is fed, writes nothing, succeeds.
        return child_processes.start(
            [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"], **options
        )

    def run(command, **options):
        commands.append(list(command))
        return SimpleNamespace(returncode=0, stdout=b"" if "input" in options else "", stderr="")

    monkeypatch.setattr(external_ffmpeg, "start_child", launch)
    monkeypatch.setattr(sequence_proxy, "start_child", launch)
    monkeypatch.setattr(external_ffmpeg.subprocess, "run", run)
    monkeypatch.setattr(external_ffmpeg, "plan_source", lambda *_, **__: SourcePlan(False, True))
    ffmpeg = ExternalFFmpeg("ffmpeg", "7.0", frozenset({"libx264", "h264_videotoolbox"}))
    source = str(tmp_path / "clip.mp4")

    with decodable_source(source, ffmpeg=ffmpeg, temporary_directory=str(tmp_path)):
        pass
    with first_frame_source(source, ffmpeg=ffmpeg, temporary_directory=str(tmp_path)):
        pass
    external_timing(ffmpeg, source)
    external_has_audio(ffmpeg, source)
    transcode_output(
        ffmpeg, Path(source), tmp_path / "out.mp4", video_codec="h264", container="mp4", crf=20
    )
    external_ffmpeg._probe_hardware_encoder(ffmpeg, "h264_videotoolbox", False)
    external_ffmpeg._run_frame_pipe(
        ffmpeg,
        ["-f", "nut", "-i", "pipe:0", "-c:v", "libx264", "file:" + str(tmp_path / "s.mp4")],
        [],
        lambda _stdin, frames: list(frames),
        encoder="libx264",
        cancel_event=None,
        paths=(),
    )
    frames = tmp_path / "frames"
    frames.mkdir()
    for index in (1, 2):
        Image.new("RGB", (16, 16)).save(frames / f"shot_{index:04d}.png")
    sequence_proxy._encode_via_ffmpeg_image2(
        ffmpeg,
        "libx264",
        open_sequence(frames / "shot_0001.png"),
        tmp_path / "proxy.mp4",
        width=16,
        height=16,
        crf=20,
        progress=None,
        cancel_event=None,
    )

    assert len(commands) >= 8, commands
    for command in commands:
        inputs = [index for index, argument in enumerate(command) if argument == "-i"]
        assert inputs, command
        for index in inputs:
            assert command[index - 2 : index] == ["-protocol_whitelist", "file,pipe"], command


@pytest.mark.parametrize(
    "text",
    [
        b"#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/a.ts\n",
        b"\xef\xbb\xbf  #EXTM3U\n#EXTINF:1,\n/home/user/other.ts\n",
        b"ffconcat version 1.0\nfile '/home/user/other.mp4'\n",
        b'<?xml version="1.0"?><MPD><Period><BaseURL>http://x/</BaseURL></Period></MPD>',
    ],
)
def test_a_playlist_saved_as_a_video_never_reaches_the_user_ffmpeg(tmp_path, monkeypatch, text):
    """Older FFmpeg builds follow a playlist to URLs or other local files (CVE-2023-6601)."""
    started: list[list[str]] = []
    monkeypatch.setattr(external_ffmpeg.subprocess, "run", lambda c, **_: started.append(c))
    monkeypatch.setattr(external_ffmpeg, "start_child", lambda c, **_: started.append(c))
    source = tmp_path / "clip.mp4"
    source.write_bytes(text)
    ffmpeg = ExternalFFmpeg("ffmpeg", "5.1", frozenset({"libx264"}))

    with pytest.raises(ExternalFFmpegError, match="clip.mp4 is a playlist"):
        external_timing(ffmpeg, str(source))
    with pytest.raises(ExternalFFmpegError, match="clip.mp4 is a playlist"):
        arguments = external_ffmpeg._intermediate_arguments(
            str(source), tmp_path / "o.mkv", video=False
        )[0]
        external_ffmpeg._run(ffmpeg, arguments, cancel_event=None, stage="test")
    assert started == []

    video = tmp_path / "real.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(64))
    assert external_ffmpeg.local_inputs_only(["ffmpeg", "-i", "file:" + str(video)])[1:3] == [
        "-protocol_whitelist",
        "file,pipe",
    ]


@pytest.mark.skipif(os.name == "nt", reason="Windows file names cannot hold ':' or '|'")
def test_a_source_named_like_a_concat_list_is_converted_as_that_file(
    tmp_path, monkeypatch, user_ffmpeg
):
    monkeypatch.chdir(tmp_path)
    name = "concat:first.mp4|second.mp4"
    make_h264_aac(tmp_path / name, user_ffmpeg)
    with decodable_source(name, ffmpeg=user_ffmpeg, temporary_directory=str(tmp_path)) as (
        frames,
        _audio,
    ):
        with av.open(frames) as converted:
            assert converted.streams.video[0].codec_context.name == "ffv1"


@pytest.mark.parametrize("codec", ["h264", "hevc"])
def test_h264_and_hevc_refuse_odd_dimensions_before_loading_models(tmp_path, codec):
    from types import SimpleNamespace

    from localsr.core.media_bridge import validate_export
    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    ext_ff = ExternalFFmpeg("ffmpeg", "7.0", frozenset({"libx264", "libx265"}))
    # Even dimensions pass validate_export; odd dimensions fail upfront.
    validate_export(ext_ff, codec, "mp4", size=(128, 72))
    with pytest.raises(ValueError, match="even width and height"):
        validate_export(ext_ff, codec, "mp4", size=(127, 71))

    # Full run_video_job must refuse BEFORE loading any model.
    src = tmp_path / "odd.mkv"
    with av.open(str(src), mode="w", format="matroska") as container:
        stream = container.add_stream("ffv1", rate=12)
        stream.width, stream.height, stream.pix_fmt = 127, 71, "yuv420p"
        for i in range(2):
            f = av.VideoFrame.from_ndarray(
                np.full((71, 127, 3), 100 + i * 20, dtype=np.uint8), format="rgb24"
            )
            for pkt in stream.encode(f):
                container.mux(pkt)
        for pkt in stream.encode(None):
            container.mux(pkt)

    loaded = []

    class _SpyEngine:
        def load_model(self, *args, **kwargs):
            loaded.append(args)

    info = SimpleNamespace(architecture="Dummy", scale=1, in_channels=3, out_channels=3)
    cfg = VideoJobConfig(
        video_path=str(src),
        model_path="dummy.pth",
        output_video_path=str(tmp_path / f"out_{codec}.mp4"),
        model_info=info,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mp4",
        video_codec=codec,
        output_scale=1,
        external_ffmpeg=ext_ff,
    )
    with pytest.raises(ValueError, match="even width and height"):
        run_video_job(cfg, _SpyEngine(), threading.Event())
    assert loaded == []

    # Direct encode_video must refuse BEFORE consuming frames or encoding an FFV1 master.
    def _must_not_run():
        raise AssertionError("frames must not be consumed for invalid odd H.264/HEVC size")
        yield

    with pytest.raises(ValueError, match="even width and height"):
        encode_video(
            _must_not_run(),
            str(tmp_path / f"direct_{codec}.mp4"),
            fps=12.0,
            container_format="mp4",
            video_codec=codec,
            width=127,
            height=71,
            external_ffmpeg=ext_ff,
        )


def test_transcode_output_falls_back_to_fallback_audio_without_subtitles(
    tmp_path, monkeypatch, user_ffmpeg
):
    """When both preferred audio and subtitle muxing fail, try fallback audio with -sn."""
    import subprocess

    srt = tmp_path / "subs.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,400\nHello\n", encoding="utf-8")
    source = tmp_path / "master.mkv"
    subprocess.run(
        [
            user_ffmpeg.path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x64:rate=12:duration=0.4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=0.4",
            "-i",
            str(srt),
            "-c:v",
            "ffv1",
            "-c:a",
            "flac",
            "-c:s",
            "subrip",
            str(source),
        ],
        check=True,
    )

    attempts: list[list[str]] = []

    def fail_preferred_audio_and_subtitles(_ffmpeg, arguments, **_options):
        attempts.append(list(arguments))
        uses_preferred_aac = "-c:a" in arguments and arguments[arguments.index("-c:a") + 1] == "aac"
        uses_subtitles = "-sn" not in arguments
        if uses_preferred_aac or uses_subtitles:
            raise ExternalFFmpegError("simulated preferred audio + subtitle failure")

    monkeypatch.setattr(external_ffmpeg, "_run", fail_preferred_audio_and_subtitles)
    notes: list[str] = []
    warnings: list[str] = []
    transcode_output(
        ExternalFFmpeg("ffmpeg", "7.0", frozenset({"libx264"})),
        source,
        tmp_path / "out.mp4",
        video_codec="h264",
        container="mp4",
        crf=20,
        note_callback=notes.append,
        warning_callback=warnings.append,
    )

    assert len(attempts) == 4
    assert "-sn" in attempts[3]
    assert attempts[3][attempts[3].index("-c:a") + 1] == "copy"
    assert notes and "subtitle" in notes[0].lower()
    assert warnings == notes


def test_tiny_32x32_hevc_export_succeeds_with_plain_note(tmp_path, user_ffmpeg):
    """Tiny (< 64 px) HEVC exports fall back cleanly with a plain user-facing note."""
    source = make_vfr(tmp_path / "tiny.mp4", width=32, height=32)
    frames = list(decode_timed_frames(str(source)))
    output = tmp_path / "tiny_hevc.mp4"
    notes: list[str] = []
    warnings: list[str] = []
    encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=32,
        height=32,
        video_codec="hevc",
        container_format="mp4",
        external_ffmpeg=user_ffmpeg,
        note_callback=notes.append,
        warning_callback=warnings.append,
    )
    assert output.is_file() and output.stat().st_size > 0
    video = next(stream for stream in ffprobe_streams(output) if stream["codec_type"] == "video")
    assert video["codec_name"] in {"h264", "hevc"}
    assert int(video.get("nb_frames", len(frames))) == len(frames)
    assert notes, "expected a plain user-facing note for < 64 px HEVC fallback"
    assert "64" in notes[0]
    assert warnings == notes


def test_hevc_export_probes_missing_dimensions_from_the_master(tmp_path, monkeypatch):
    source = make_vfr(tmp_path / "tiny.mp4", width=32, height=48)
    output = tmp_path / "hevc.mp4"
    commands: list[list[str]] = []
    monkeypatch.setattr(
        external_ffmpeg,
        "_run",
        lambda _ffmpeg, arguments, **_: commands.append(list(arguments)),
    )
    transcode_output(
        ExternalFFmpeg("ffmpeg", "7.0", frozenset({"libx265"})),
        source,
        output,
        video_codec="hevc",
        container="mp4",
        crf=18,
        video_bit_depth=10,
    )

    assert len(commands) == 1
    command = commands[0]
    assert command[command.index("-vf") + 1] == "pad=64:64:0:0:color=black"


def test_ten_bit_hevc_with_hevc_nvenc_only_succeeds_without_libx265(tmp_path, monkeypatch):
    """External FFmpeg with hevc_nvenc (no libx265) encodes 10-bit HEVC instead of failing."""
    commands: list[list[str]] = []
    monkeypatch.setattr(
        external_ffmpeg,
        "_run",
        lambda _ffmpeg, arguments, **_: commands.append(list(arguments)),
    )
    nvenc_only = ExternalFFmpeg("ffmpeg", "7.0", frozenset({"hevc_nvenc"}))
    assert nvenc_only.encoder_for("hevc", video_bit_depth=10) == "hevc_nvenc"
    assert nvenc_only.encoder_for("hevc", hdr=True) == "hevc_nvenc"

    transcode_output(
        nvenc_only,
        tmp_path / "master.mkv",
        tmp_path / "out.mp4",
        video_codec="hevc",
        container="mp4",
        crf=18,
        width=128,
        height=72,
        fps=24.0,
        video_bit_depth=10,
    )
    assert len(commands) == 1
    cmd = commands[0]
    assert cmd[cmd.index("-c:v") + 1] == "hevc_nvenc"
    assert cmd[cmd.index("-profile:v") + 1] == "main10"
    assert cmd[cmd.index("-pix_fmt") + 1] == "p010le"
    assert "-x265-params" not in cmd


def test_hdr_preserve_ignores_stale_ten_bit_sdr_setting(tmp_path, monkeypatch):
    """When HDR preservation is active, a stale stored video_bit_depth=10 is ignored cleanly."""
    from dataclasses import replace
    from types import SimpleNamespace

    from localsr.core import video_pipeline
    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    source = tmp_path / "hdr.mp4"
    with av.open(str(source), mode="w", format="mp4") as container:
        stream = container.add_stream("libvpx-vp9", rate=12)
        stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
        rgb = np.zeros((64, 64, 3), dtype=np.uint8)
        for packet in stream.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)

    real_probe = video_pipeline.probe_video
    monkeypatch.setattr(
        video_pipeline,
        "probe_video",
        lambda path, *args, **kwargs: replace(real_probe(path), hdr_format="PQ"),
    )
    monkeypatch.setattr(video_pipeline, "validate_hdr_encoder", lambda *args: None)

    config = VideoJobConfig(
        video_path=str(source),
        model_path="hat.pth",
        output_video_path=str(tmp_path / "out.mkv"),
        model_info=SimpleNamespace(architecture="HAT", scale=2, in_channels=3, out_channels=3),
        device_str="cpu",
        precision_str="fp16",
        tile_size=64,
        halo=0,
        safe_memory=False,
        deflicker=True,
        hdr_mode="preserve",
        video_bit_depth=10,
    )
    # Must hit the HDR preservation guard rather than the 10-bit SDR high-depth guard.
    with pytest.raises(ValueError, match="De-flicker is not yet supported with HDR"):
        run_video_job(config, SimpleNamespace(), threading.Event())  # type: ignore[arg-type]


def test_tiny_hevc_pads_when_h264_fallback_unavailable(tmp_path, monkeypatch):
    """When H.264 fallback cannot apply (10-bit HEVC or no H.264 encoder), pad cleanly to 64x64."""
    commands: list[list[str]] = []
    monkeypatch.setattr(
        external_ffmpeg,
        "_run",
        lambda _ffmpeg, arguments, **_: commands.append(list(arguments)),
    )
    x265_only = ExternalFFmpeg("ffmpeg", "7.0", frozenset({"libx265"}))
    notes: list[str] = []
    warnings: list[str] = []
    transcode_output(
        x265_only,
        tmp_path / "master.mkv",
        tmp_path / "out.mp4",
        video_codec="hevc",
        container="mp4",
        crf=18,
        width=32,
        height=48,
        fps=24.0,
        video_bit_depth=10,
        note_callback=notes.append,
        warning_callback=warnings.append,
    )
    assert len(commands) == 1
    cmd = commands[0]
    assert cmd[cmd.index("-c:v") + 1] == "libx265"
    assert cmd[cmd.index("-vf") + 1] == "pad=64:64:0:0:color=black"
    assert notes and "64×64" in notes[0] and "padded" in notes[0]
    assert warnings == notes


def test_ten_bit_hevc_nvenc_runtime_failure_falls_back_for_sdr_only(tmp_path, monkeypatch):
    """If 10-bit hevc_nvenc fails at runtime, SDR falls back to 8-bit with a note; HDR raises."""
    attempts: list[list[str]] = []

    def fail_10bit(_ffmpeg, arguments, **_options):
        attempts.append(list(arguments))
        if "-profile:v" in arguments and arguments[arguments.index("-profile:v") + 1] == "main10":
            raise ExternalFFmpegError("simulated 10-bit NVENC unsupported")

    monkeypatch.setattr(external_ffmpeg, "_run", fail_10bit)
    nvenc_only = ExternalFFmpeg("ffmpeg", "7.0", frozenset({"hevc_nvenc"}))
    notes: list[str] = []
    warnings: list[str] = []
    transcode_output(
        nvenc_only,
        tmp_path / "master.mkv",
        tmp_path / "sdr.mp4",
        video_codec="hevc",
        container="mp4",
        crf=18,
        width=128,
        height=72,
        fps=24.0,
        video_bit_depth=10,
        note_callback=notes.append,
        warning_callback=warnings.append,
    )
    assert any(
        "-pix_fmt" in cmd and cmd[cmd.index("-pix_fmt") + 1] == "yuv420p" for cmd in attempts
    )
    assert notes and "8-bit HEVC" in notes[0]
    assert warnings == notes

    # HDR must never silently downgrade to 8-bit.
    with pytest.raises(ExternalFFmpegError, match="simulated 10-bit NVENC unsupported"):
        transcode_output(
            nvenc_only,
            tmp_path / "master.mkv",
            tmp_path / "hdr.mp4",
            video_codec="hevc",
            container="mp4",
            crf=18,
            hdr_format="PQ",
            width=128,
            height=72,
            fps=24.0,
            video_bit_depth=10,
        )


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script stands in for FFmpeg")
def test_load_external_ffmpeg_checks_hevc_10bit_pixel_format_capability(tmp_path):
    """load_external_ffmpeg detects 10-bit capability on hevc_nvenc and reports clearly when absent."""
    capable = tmp_path / "ffmpeg-10bit"
    capable.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *-version*) echo "ffmpeg version 7.1-test" ;;\n'
        '  *-encoders*) echo " V....D hevc_nvenc NVIDIA NVENC hevc encoder" ;;\n'
        '  *encoder=hevc_nvenc*) echo "    Supported pixel formats: yuv420p nv12 p010le" ;;\n'
        "esac\n"
    )
    capable.chmod(0o755)
    ff_ok = load_external_ffmpeg(str(capable))
    assert ff_ok is not None
    assert ff_ok.encoder_for("hevc", video_bit_depth=10) == "hevc_nvenc"

    eight_only = tmp_path / "ffmpeg-8bit"
    eight_only.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *-version*) echo "ffmpeg version 7.1-test" ;;\n'
        '  *-encoders*) echo " V....D hevc_nvenc NVIDIA NVENC hevc encoder" ;;\n'
        '  *encoder=hevc_nvenc*) echo "    Supported pixel formats: yuv420p nv12" ;;\n'
        "esac\n"
    )
    eight_only.chmod(0o755)
    ff_8 = load_external_ffmpeg(str(eight_only))
    assert ff_8 is not None
    assert ff_8.encoder_for("hevc", video_bit_depth=8) == "hevc_nvenc"
    with pytest.raises(ExternalFFmpegError, match="none support 10-bit HEVC"):
        ff_8.encoder_for("hevc", video_bit_depth=10)


def test_preview_external_decode_limits_intermediate_to_pts_window(
    tmp_path, user_ffmpeg, monkeypatch
):
    source = tmp_path / "source.mp4"
    subprocess.run(
        [
            user_ffmpeg.path,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x48:rate=12:duration=30",
            "-c:v",
            "libx264",
            str(source),
        ],
        check=True,
    )
    # Exercise the same provider path when the shipped PyAV lacks H.264.
    monkeypatch.setattr(external_ffmpeg, "plan_source", lambda *_a, **_kw: SourcePlan(False, False))
    with decodable_source(
        str(source), ffmpeg=user_ffmpeg, temporary_directory=str(tmp_path), time_window=(20, 10)
    ) as (picture_path, _):
        frames = list(decode_timed_frames(picture_path))
        assert len(frames) == 120
        assert float(frames[0].timestamp) == pytest.approx(20, abs=0.002)
        assert float(frames[-1].timestamp) == pytest.approx(30 - 1 / 12, abs=0.002)
    assert not list(tmp_path.glob("localsr-external-*"))


def test_whole_user_clip_streams_without_master(tmp_path, user_ffmpeg, monkeypatch):
    from localsr.core import video_io

    source = make_vfr(tmp_path / "source.mp4", width=128, height=128)
    output = tmp_path / "output.mp4"

    def observe_master(*args, **kwargs):
        pytest.fail("a whole user-FFmpeg clip wrote an FFV1 master")

    monkeypatch.setattr(video_io, "_master_export", observe_master)
    stages = []
    encode_video(
        decode_timed_frames(str(source)),
        str(output),
        fps=25,
        width=128,
        height=128,
        external_ffmpeg=user_ffmpeg,
        video_codec="h264",
        stream_to_system=True,
        stage_callback=stages.append,
    )
    assert output.is_file()
    assert stages == ["external_encode"]


def test_hardware_encoder_is_preferred_and_probed_once(monkeypatch):
    calls = []

    def probe(*args):
        calls.append(args)
        return "quality" if args[1] == "h264_qsv" else None

    monkeypatch.setattr(external_ffmpeg, "_probe_hardware_encoder", probe, raising=False)
    ffmpeg = ExternalFFmpeg(
        "test-preference", "1", frozenset({"libx264", "h264_nvenc", "h264_qsv"})
    )
    assert ffmpeg.encoder_for("h264") == "h264_qsv"
    assert ffmpeg.encoder_for("h264") == "h264_qsv"
    assert len(calls) == 2


@pytest.mark.parametrize("container", ["mp4", "mkv"])
@pytest.mark.parametrize("overlong", [False, True])
@pytest.mark.parametrize("separate", [False, True])
def test_streamed_user_audio_subtitles_and_colours_match_master(
    tmp_path, user_ffmpeg, container, overlong, separate, monkeypatch
):
    from localsr.core.video_io import SDR_BT709, VideoColor

    srt = tmp_path / "subs.srt"
    caption_end = "00:00:01,500" if overlong else "00:00:00,800"
    srt.write_text(f"1\n00:00:00,100 --> {caption_end}\nHello\n", encoding="utf-8")
    source = tmp_path / "source.mkv"
    subprocess.run(
        [
            user_ffmpeg.path,
            "-v",
            "error",
            *(["-itsoffset", "0.2"] if separate else []),
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=25:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-i",
            str(srt),
            "-c:v",
            "ffv1",
            "-c:a",
            "flac",
            "-c:s",
            "srt",
            str(source),
        ],
        check=True,
    )
    audio_source = source
    if separate:
        audio_source = tmp_path / "cleaned.mkv"
        subprocess.run(
            [
                user_ffmpeg.path,
                "-v",
                "error",
                "-i",
                str(source),
                "-map",
                "0:a",
                "-map",
                "0:a",
                "-c",
                "copy",
                str(audio_source),
            ],
            check=True,
        )
    software = ExternalFFmpeg(
        user_ffmpeg.path, user_ffmpeg.version, frozenset({"libx264", "aac", "mov_text"})
    )
    launched = []
    start = external_ffmpeg.start_child

    def launch(command, **kwargs):
        launched.append(command)
        return start(command, **kwargs)

    monkeypatch.setattr(external_ffmpeg, "start_child", launch)
    paths = [tmp_path / f"master.{container}", tmp_path / f"stream.{container}"]
    for streamed, output in zip((False, True), paths, strict=True):
        encode_video(
            decode_timed_frames(str(source)),
            str(output),
            fps=25,
            width=128,
            height=96,
            audio_source=str(audio_source),
            subtitle_source=str(source) if separate else None,
            reencode_audio=separate,
            external_ffmpeg=software,
            video_codec="h264",
            container_format=container,
            stream_to_system=streamed,
            sdr_color=VideoColor(SDR_BT709.primaries, SDR_BT709.transfer, SDR_BT709.matrix, 2),
        )

    assert len(launched) == (3 if overlong else 2)
    assert "pipe:0" in launched[1]

    def packets(path, kind):
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                kind,
                "-show_packets",
                "-show_entries",
                "packet=pts_time,duration_time,size",
                "-of",
                "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(result.stdout)["packets"]

    for kind in ("v", "a", "s"):
        assert packets(paths[0], kind) == packets(paths[1], kind)
    for path in paths:
        stream = ffprobe_streams(path)[0]
        assert stream["color_range"] == "pc"
        assert stream["color_space"] == "bt709"

    # Compare decoded pixel contents, not container or encoder metadata.
    def decoded_hash(path):
        return subprocess.run(
            [
                user_ffmpeg.path,
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v",
                "-f",
                "hash",
                "-hash",
                "md5",
                "-",
            ],
            check=True,
            capture_output=True,
        ).stdout

    assert decoded_hash(paths[0]) == decoded_hash(paths[1])


@pytest.mark.parametrize("keep_partial", [False, True])
def test_streamed_external_cancel_discards_like_master(tmp_path, user_ffmpeg, keep_partial):
    source = make_vfr(tmp_path / "source.mp4", width=128, height=96)
    cancel = threading.Event()

    def cancelled_frames():
        for index, frame in enumerate(decode_timed_frames(str(source))):
            if index == 3:
                cancel.set()
                raise InterruptedError("video job cancelled")
            yield frame

    with pytest.raises(InterruptedError):
        encode_video(
            cancelled_frames(),
            str(tmp_path / "output.mp4"),
            fps=25,
            width=128,
            height=96,
            external_ffmpeg=user_ffmpeg,
            video_codec="h264",
            stream_to_system=True,
            cancel_event=cancel,
            keep_partial=keep_partial,
        )
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize(
    ("options", "streamed"),
    [
        ({"whole_clip": False}, True),
        ({"hdr_format": "PQ"}, True),
        ({"video_bit_depth": 10}, True),
        ({"width": 127}, False),
        ({"height": 32}, False),
    ],
)
def test_user_streaming_eligibility(options, streamed):
    from localsr.core.video_io import streams_to_user

    settings = dict(
        external_ffmpeg=ExternalFFmpeg("ffmpeg", "7", frozenset({"libx265"})),
        video_codec="hevc",
        container="mp4",
        hdr_format="",
        video_bit_depth=8,
        width=128,
        height=96,
        whole_clip=True,
    )
    settings.update(options)
    assert streams_to_user(**settings) is streamed


@pytest.mark.parametrize(
    ("encoder", "args"),
    [
        ("h264_nvenc", ["-rc", "vbr", "-cq", "18", "-b:v", "0", "-preset", "p5"]),
        ("hevc_qsv", ["-global_quality", "18"]),
        ("h264_amf", ["-rc", "cqp", "-qp_i", "18", "-qp_p", "18"]),
        ("hevc_videotoolbox", ["-q:v", "68", "-allow_sw", "0"]),
        ("h264_mf", ["-rate_control", "quality", "-quality", "68", "-hw_encoding", "1"]),
        ("libx264", ["-crf", "18", "-preset", "medium"]),
    ],
)
def test_external_constant_quality_args(encoder, args):
    assert external_ffmpeg._quality_args(encoder, 18) == args


def test_streamed_external_process_dies_and_scrubs_paths(tmp_path, monkeypatch):
    from localsr.core import child_processes

    source = make_vfr(tmp_path / "source.mp4", width=128, height=96)
    software = ExternalFFmpeg(sys.executable, "7", frozenset({"libx264"}))
    secret = tmp_path / "private-video.mp4"

    def die(_command, **options):
        return child_processes.start(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdin.buffer.read(50000); "
                "sys.stderr.write('Failed reading ' + sys.argv[1]); sys.exit(2)",
                str(secret),
            ],
            **options,
        )

    monkeypatch.setattr(external_ffmpeg, "start_child", die)
    with pytest.raises(VideoStageError, match="External FFmpeg failed") as failure:
        encode_video(
            decode_timed_frames(str(source)),
            str(tmp_path / "output.mp4"),
            fps=25,
            width=128,
            height=96,
            video_codec="h264",
            external_ffmpeg=software,
            stream_to_system=True,
        )
    assert str(tmp_path) not in str(failure.value)
    assert "private-video.mp4" in str(failure.value)
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize(
    "overrides", [{}, {"start_frame": 2, "end_frame": 6}, {"fps_override": 48.0}]
)
def test_user_route_disk_check_matches_actual_master_use(
    tmp_path, user_ffmpeg, monkeypatch, overrides
):
    from localsr.core import video_io, video_pipeline

    source = make_vfr(tmp_path / "source.mp4", width=128, height=96)
    master_calls = []
    original = video_io._master_export

    def observe(*args, **kwargs):
        master_calls.append(True)
        return original(*args, **kwargs)

    reserved = []
    monkeypatch.setattr(video_io, "_master_export", observe)
    monkeypatch.setattr(
        video_pipeline,
        "require_video_room",
        lambda *args, master, **kwargs: reserved.append(master),
    )
    software = ExternalFFmpeg(user_ffmpeg.path, user_ffmpeg.version, frozenset({"libx264"}))
    result = run_standard(
        source,
        tmp_path / "output.mp4",
        video_codec="h264",
        external_ffmpeg=software,
        **overrides,
    )
    assert Path(result.output_path).is_file()
    assert reserved == [False]
    assert not master_calls


def test_sdr_to_pq_job_streams_and_reserves_no_master(tmp_path, user_ffmpeg, monkeypatch):
    """SDR-to-PQ measures MaxCLL/MaxFALL while rendering: the job streams the picture,
    reserves no master, and the output still carries the measured light levels."""
    from localsr.core import video_io, video_pipeline

    source = make_vfr(tmp_path / "source.mp4", width=128, height=96)
    master_calls = []
    original = video_io._master_export

    def observe(*args, **kwargs):
        master_calls.append(True)
        return original(*args, **kwargs)

    reserved = []
    monkeypatch.setattr(video_io, "_master_export", observe)
    monkeypatch.setattr(
        video_pipeline,
        "require_video_room",
        lambda *args, master, **kwargs: reserved.append(master),
    )
    software = ExternalFFmpeg(user_ffmpeg.path, user_ffmpeg.version, frozenset({"libx265"}))
    result = run_standard(
        source,
        tmp_path / "output.mp4",
        video_codec="hevc",
        external_ffmpeg=software,
        sdr_to_hdr={"format": "pq"},
    )
    assert reserved == [False]
    assert not master_calls
    frames = _probe_json(result.output_path, "-show_frames", "-show_entries", "frame_side_data")[
        "frames"
    ]
    side_data = {item["side_data_type"]: item for item in frames[0]["side_data_list"]}
    light = side_data["Content light level metadata"]
    assert 0 < light["max_average"] <= light["max_content"] < 65535


def test_streaming_hardware_failure_restarts_pipeline_with_software(
    tmp_path, user_ffmpeg, monkeypatch
):
    from test_video_timing import IdentityEngine

    from localsr.core import child_processes

    source = make_vfr(tmp_path / "source.mp4", width=256, height=256)
    # Force a fresh probe key, and emulate a working NVENC probe followed by an
    # actual process failure after pipe data was received.
    ffmpeg = ExternalFFmpeg(
        user_ffmpeg.path, "test-runtime-fallback", frozenset({"libx264", "h264_nvenc"})
    )
    monkeypatch.setattr(external_ffmpeg, "_probe_hardware_encoder", lambda *args: "quality")
    launched = []

    def start(command, **options):
        encoder = command[command.index("-c:v") + 1]
        launched.append(encoder)
        if encoder == "h264_nvenc":
            return child_processes.start(
                [
                    sys.executable,
                    "-c",
                    "import sys; sys.stdin.buffer.read(50000); "
                    "sys.stderr.write('NVENC encoder initialization failed'); sys.exit(1)",
                ],
                **options,
            )
        return child_processes.start(command, **options)

    monkeypatch.setattr(external_ffmpeg, "start_child", start)
    notes = []
    monkeypatch.setattr(
        IdentityEngine, "add_note", lambda self, note: notes.append(note), raising=False
    )
    result = run_standard(
        source,
        tmp_path / "output.mp4",
        video_codec="h264",
        external_ffmpeg=ffmpeg,
    )
    assert launched == ["h264_nvenc", "libx264"]
    assert result.frames_processed == 10
    assert notes == [external_ffmpeg._HARDWARE_FALLBACK_NOTE]
    assert Path(result.output_path).is_file()
    assert ffmpeg.encoder_for("h264") == "h264_nvenc"
    assert {path.name for path in tmp_path.iterdir()} == {"source.mp4", "output.mp4"}


def test_cancel_unblocks_a_full_frame_pipe(tmp_path, monkeypatch):
    from localsr.core import child_processes

    # The encoder never reads stdin. The bounded queue must stop the producer
    # with only the active write, one pending frame and one waiting to enqueue.
    cancel = threading.Event()
    ffmpeg = ExternalFFmpeg(sys.executable, "test-blocked-pipe", frozenset({"libx264"}))
    child = []

    def start(_command, **options):
        child.append(
            child_processes.start([sys.executable, "-c", "import time; time.sleep(60)"], **options)
        )
        return child[-1]

    monkeypatch.setattr(external_ffmpeg, "start_child", start)
    produced = []

    def frames():
        for index in range(100):
            produced.append(index)
            yield np.zeros((512, 512, 3), dtype=np.uint8)

    timer = threading.Timer(0.4, cancel.set)
    timer.start()
    try:
        with pytest.raises(InterruptedError):
            encode_video(
                frames(),
                str(tmp_path / "out.mp4"),
                fps=25,
                width=512,
                height=512,
                video_codec="h264",
                external_ffmpeg=ffmpeg,
                stream_to_system=True,
                cancel_event=cancel,
            )
    finally:
        timer.cancel()
        timer.join()
    assert 1 <= len(produced) <= 3
    assert child[0].poll() is not None
    assert not list(tmp_path.iterdir())


def test_hardware_probe_cache_is_specific_to_binary_device_and_bit_depth(monkeypatch):
    from types import SimpleNamespace

    calls = []

    def encode_probe(command, **options):
        calls.append((command, len(options["input"])))
        main10 = "main10" in command
        visible = os.environ.get("CUDA_VISIBLE_DEVICES")
        # This device can encode 8 bit only, and the alternate GPU cannot encode at all.
        return SimpleNamespace(returncode=int(main10 or visible == "1"), stdout=b"picture")

    monkeypatch.setattr(external_ffmpeg.subprocess, "run", encode_probe)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    ffmpeg = ExternalFFmpeg("cache-test-ffmpeg", "9.1", frozenset({"hevc_nvenc", "libx265"}))
    assert ffmpeg.encoder_for("hevc") == "hevc_nvenc"
    assert ffmpeg.encoder_for("hevc") == "hevc_nvenc"
    assert ffmpeg.encoder_for("hevc", video_bit_depth=10) == "libx265"
    assert ffmpeg.encoder_for("hevc", video_bit_depth=10) == "libx265"
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1")
    assert ffmpeg.encoder_for("hevc") == "libx265"
    other = ExternalFFmpeg("cache-test-ffmpeg2", "9.1", ffmpeg.encoders)
    assert other.encoder_for("hevc") == "libx265"
    assert len(calls) == 4
    assert calls[0][0][calls[0][0].index("-video_size") + 1] == "256x256"
    assert calls[0][1] == 256 * 256 * 3
    assert calls[1][1] == 256 * 256 * 6


def test_hardware_selection_preserves_software_only_lossless_crf(monkeypatch):
    ffmpeg = ExternalFFmpeg("lossless-test", "9.1", frozenset({"libx264", "h264_nvenc"}))
    monkeypatch.setattr(external_ffmpeg, "_probe_hardware_encoder", lambda *args: "quality")
    assert external_ffmpeg._encoder_plans(ffmpeg, "h264", "", 8, None, 0) == ("libx264",)


def test_media_foundation_can_use_bitrate_when_quality_mode_is_unavailable(monkeypatch, tmp_path):
    from types import SimpleNamespace

    probes = []

    def probe(command, **_kwargs):
        probes.append(command)
        if "-quality" in command:
            return SimpleNamespace(returncode=1, stdout=b"")
        return SimpleNamespace(returncode=0, stdout=b"picture")

    monkeypatch.setattr(external_ffmpeg.subprocess, "run", probe)
    ffmpeg = ExternalFFmpeg("test-mf", "9.1", frozenset({"libx264", "h264_mf"}))
    assert ffmpeg.encoder_for("h264") == "h264_mf"
    assert ffmpeg.encoder_for("h264") == "h264_mf"
    assert len(probes) == 2
    launches = []
    monkeypatch.setattr(external_ffmpeg, "_run", lambda _, args, **kw: launches.append(args))
    for crf in (18, 24):
        transcode_output(
            ffmpeg,
            tmp_path / "master.mkv",
            tmp_path / "out.mp4",
            video_codec="h264",
            container="mp4",
            crf=crf,
            width=1920,
            height=1080,
            fps=30,
        )
    assert len(probes) == 2
    assert all("-hw_encoding" in cmd and "-quality" not in cmd for cmd in launches)
    bitrate = [int(cmd[cmd.index("-b:v") + 1]) for cmd in launches]
    assert bitrate[0] == 2 * bitrate[1]


def test_master_runtime_failure_retries_software_with_note(tmp_path, monkeypatch):
    ffmpeg = ExternalFFmpeg("test-master-retry", "9.1", frozenset({"h264_nvenc", "libx264"}))
    monkeypatch.setattr(external_ffmpeg, "_probe_hardware_encoder", lambda *args: "quality")
    encoders = []

    def transcode(_, arguments, **_kwargs):
        encoder = arguments[arguments.index("-c:v") + 1]
        encoders.append(encoder)
        if encoder == "h264_nvenc":
            raise ExternalFFmpegError("NVENC encoder failed")

    monkeypatch.setattr(external_ffmpeg, "_run", transcode)
    notes, warnings = [], []
    transcode_output(
        ffmpeg,
        tmp_path / "master.mkv",
        tmp_path / "output.mp4",
        video_codec="h264",
        container="mp4",
        crf=18,
        width=1920,
        height=1080,
        note_callback=notes.append,
        warning_callback=warnings.append,
    )
    assert encoders == ["h264_nvenc"] * 4 + ["libx264"]
    assert notes == warnings == [external_ffmpeg._HARDWARE_FALLBACK_NOTE]


def test_nvenc_probe_does_not_force_an_unsupported_tiny_output(monkeypatch):
    ffmpeg = ExternalFFmpeg("test-nvenc-size", "9.1", frozenset({"libx264", "h264_nvenc"}))
    monkeypatch.setattr(external_ffmpeg, "_probe_hardware_encoder", lambda *args: "quality")
    assert ffmpeg.encoder_for("h264") == "h264_nvenc"
    assert external_ffmpeg._encoder_plans(ffmpeg, "h264", "", 8, None, 18, size=(128, 128)) == (
        "libx264",
    )
    assert external_ffmpeg._encoder_plans(ffmpeg, "h264", "", 8, None, 18, size=(1920, 1080)) == (
        "h264_nvenc",
        "libx264",
    )


@pytest.mark.parametrize(
    ("codec", "container", "depth", "hdr", "preserve_timing"),
    [
        ("hevc", "mp4", 10, "", True),
        ("hevc", "mp4", 8, "PQ", True),
        ("hevc", "mp4", 8, "HLG", True),
        ("prores_hq", "mov", 10, "", True),
        ("h264", "mp4", 8, "", False),
        ("hevc", "mp4", 10, "", False),
    ],
)
def test_streamed_depth_hdr_and_rate_match_master(
    tmp_path, user_ffmpeg, monkeypatch, codec, container, depth, hdr, preserve_timing
):
    from fractions import Fraction

    from localsr.core import video_io
    from localsr.core.sdr_to_hdr import ContentLight, HdrMetadata
    from localsr.core.video_io import TimedVideoFrame

    software = ExternalFFmpeg(
        user_ffmpeg.path, user_ffmpeg.version, frozenset({"libx264", "libx265", "prores_ks"})
    )
    rng = np.random.default_rng(383)
    frames = [
        TimedVideoFrame(
            i,
            rng.random((96, 128, 3), dtype=np.float32),
            Fraction(200 + stamp, 1000),
            Fraction(duration, 1000),
            Fraction(1, 1000),
        )
        for i, (stamp, duration) in enumerate([(0, 40), (40, 80), (120, 40), (160, 120)])
    ]
    metadata = HdrMetadata(ContentLight(max_cll=600, max_fall=120), light_known_upfront=True)
    options = dict(
        fps=25 if preserve_timing else 24000 / 1001,
        width=128,
        height=96,
        video_codec=codec,
        container_format=container,
        video_bit_depth=depth,
        hdr_format=hdr,
        hdr_metadata=metadata if hdr == "PQ" else None,
        preserve_timing=preserve_timing,
        external_ffmpeg=software,
    )
    master = tmp_path / f"master.{container}"
    streamed = tmp_path / f"streamed.{container}"
    encode_video(iter(frames), str(master), **options)

    def reject_master(*args, **kwargs):
        pytest.fail("compatible export wrote an FFV1 master")

    monkeypatch.setattr(video_io, "_master_export", reject_master)
    encode_video(iter(frames), str(streamed), stream_to_system=True, **options)

    def decoded(path):
        return subprocess.run(
            [
                user_ffmpeg.path,
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v",
                "-f",
                "framemd5",
                "-",
            ],
            capture_output=True,
            check=True,
            text=True,
        ).stdout

    assert decoded(master) == decoded(streamed)
    tags = ("pix_fmt", "color_range", "color_space", "color_transfer", "color_primaries")
    master_video, streamed_video = (ffprobe_streams(path)[0] for path in (master, streamed))
    assert {tag: master_video.get(tag) for tag in tags} == {
        tag: streamed_video.get(tag) for tag in tags
    }
    assert master_video["pix_fmt"] == streamed_video["pix_fmt"]
    assert master_video["nb_frames"] == streamed_video["nb_frames"] == "4"

    def frame_info(path):
        return json.loads(
            subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_frames",
                    "-show_entries",
                    "frame=pts_time,duration_time:frame_side_data",
                    "-of",
                    "json",
                    str(path),
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )["frames"]

    def packet_timing(path):
        return json.loads(
            subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_packets",
                    "-show_entries",
                    "packet=pts_time,duration_time",
                    "-of",
                    "json",
                    str(path),
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )["packets"]

    old_frames, new_frames = (frame_info(path) for path in (master, streamed))
    expected_pts = [0, 0.04, 0.12, 0.16] if preserve_timing else [0, 0.042, 0.083, 0.125]
    assert [float(frame["pts_time"]) for frame in new_frames] == pytest.approx(
        expected_pts, abs=0.001
    )

    # The master is Matroska at 1 ms. A frame whose length equals the track's
    # DefaultDuration carries no BlockDuration, so the user's FFmpeg derives it from the
    # nanosecond DefaultDuration: 9.1 rounds 41.708 ms to 42 ms (matroskadec.c
    # av_rescale_q), 9.0.1 truncates it to 41 ms (`default_duration * laces /
    # time_scale`). MP4 takes every other length from the next timestamp, so only the
    # last packet in decode order (and the frame it decodes to) may be one master tick
    # shorter than the streamed pipe's, which states every length.
    def tick_apart(old_duration, new_duration):
        return 0 < float(new_duration) - float(old_duration) <= 0.001 + 1e-9

    frame_gaps = []
    for old, new in zip(old_frames, new_frames, strict=True):
        assert old["pts_time"] == new["pts_time"]
        if old.get("duration_time") != new.get("duration_time"):
            assert tick_apart(old["duration_time"], new["duration_time"]), (old, new)
            frame_gaps.append(new["pts_time"])
    old_packets, new_packets = (packet_timing(path) for path in (master, streamed))
    assert old_packets[:-1] == new_packets[:-1]
    assert old_packets[-1]["pts_time"] == new_packets[-1]["pts_time"]
    if old_packets[-1].get("duration_time") == new_packets[-1].get("duration_time"):
        assert frame_gaps == []
    else:
        assert tick_apart(old_packets[-1]["duration_time"], new_packets[-1]["duration_time"])
        assert frame_gaps == [new_packets[-1]["pts_time"]]
    if hdr == "PQ":
        side_data = {item["side_data_type"]: item for item in new_frames[0]["side_data_list"]}
        assert side_data["Content light level metadata"]["max_content"] == 600
        assert side_data["Content light level metadata"]["max_average"] == 120
        assert (
            side_data["Mastering display metadata"]
            == {item["side_data_type"]: item for item in old_frames[0]["side_data_list"]}[
                "Mastering display metadata"
            ]
        )


@pytest.mark.parametrize(
    ("codec", "container", "depth"),
    [
        ("h264", "mp4", 8),
        ("hevc", "mp4", 10),
        ("hevc", "mkv", 10),
        ("prores_hq", "mov", 10),
    ],
)
def test_trimmed_user_stream_audio_and_subtitles_match_master(
    tmp_path, user_ffmpeg, monkeypatch, codec, container, depth
):
    from localsr.core import video_io

    srt = tmp_path / "sub.srt"
    srt.write_text("1\n00:00:00,120 --> 00:00:01,500\nCaption\n")
    source = tmp_path / "source.mkv"
    subprocess.run(
        [
            user_ffmpeg.path,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=25:duration=1",
            "-itsoffset",
            "0.24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-i",
            str(srt),
            "-c:v",
            "ffv1",
            "-c:a",
            "flac",
            "-c:s",
            "srt",
            str(source),
        ],
        check=True,
    )
    software = ExternalFFmpeg(
        user_ffmpeg.path,
        user_ffmpeg.version,
        frozenset({"libx264", "libx265", "prores_ks", "aac", "mov_text"}),
    )
    options = dict(
        fps=25,
        width=128,
        height=96,
        audio_source=str(source),
        video_codec=codec,
        container_format=container,
        external_ffmpeg=software,
        video_bit_depth=depth,
    )
    master = tmp_path / f"master.{container}"
    stream = tmp_path / f"stream.{container}"
    frames = list(decode_timed_frames(str(source)))[4:16]
    if codec == "prores_hq":
        from dataclasses import replace
        from fractions import Fraction

        frames[-1] = replace(frames[-1], duration=Fraction(120, 1000))
    encode_video(iter(frames), str(master), **options)

    def reject_master(*args, **kwargs):
        pytest.fail("trimmed clip wrote an FFV1 master")

    monkeypatch.setattr(video_io, "_master_export", reject_master)
    encode_video(iter(frames), str(stream), stream_to_system=True, whole_clip=False, **options)

    def packets(path, kind):
        return json.loads(
            subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    kind,
                    "-show_packets",
                    "-show_entries",
                    "packet=pts_time,duration_time,size",
                    "-of",
                    "json",
                    str(path),
                ],
                capture_output=True,
                check=True,
                text=True,
            ).stdout
        )["packets"]

    for kind in ("v", "a", "s"):
        assert packets(master, kind) == packets(stream, kind), kind
    assert float(packets(stream, "a")[0]["pts_time"]) == pytest.approx(0.08, abs=0.025)


def test_high_depth_stream_with_no_auxiliary_packets(tmp_path, user_ffmpeg):
    source = tmp_path / "late-audio.mkv"
    subprocess.run(
        [
            user_ffmpeg.path,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=25:duration=1",
            "-itsoffset",
            "0.8",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=1",
            "-c:v",
            "ffv1",
            "-c:a",
            "flac",
            str(source),
        ],
        check=True,
    )
    software = ExternalFFmpeg(user_ffmpeg.path, user_ffmpeg.version, frozenset({"libx265", "aac"}))
    output = tmp_path / "stream.mp4"
    frames = list(decode_timed_frames(str(source)))[:4]
    encode_video(
        frames,
        str(output),
        fps=25,
        width=128,
        height=96,
        video_codec="hevc",
        video_bit_depth=10,
        audio_source=str(source),
        external_ffmpeg=software,
        stream_to_system=True,
        whole_clip=False,
    )
    assert [stream["codec_type"] for stream in ffprobe_streams(output)] == ["video"]


def _prores_vfr_source(tmp_path, user_ffmpeg, subtitles):
    srt = tmp_path / "sub.srt"
    srt.write_text("1\n00:00:00,100 --> 00:00:00,600\nCaption\n")
    source = tmp_path / "source.mkv"
    subprocess.run(
        [
            user_ffmpeg.path,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=25:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1",
            *(["-i", str(srt)] if subtitles else []),
            "-c:v",
            "ffv1",
            "-c:a",
            "pcm_s16le",
            *(["-c:s", "srt"] if subtitles else []),
            str(source),
        ],
        check=True,
    )
    from dataclasses import replace
    from fractions import Fraction

    frames = list(decode_timed_frames(str(source)))[:12]
    # A phone clip that holds its last frame: the ProRes encode needs its duration restored.
    frames[-1] = replace(frames[-1], duration=Fraction(200, 1000))
    return source, frames


@pytest.mark.parametrize("subtitles", [False, True])
def test_sdr_prores_hq_at_the_8_bit_setting_keeps_audio_and_subtitles(
    tmp_path, user_ffmpeg, subtitles
):
    # The window sends video_bit_depth 8 for ProRes HQ (10-bit is implied). The stream
    # route writes 10-bit 4:2:2 for it, so its source tracks must take the separate
    # Matroska file as at 10-bit: in the NUT pipe the audio was lost when the last frame's
    # duration was restored, and SRT subtitles failed the export.
    from localsr.core import video_io

    source, frames = _prores_vfr_source(tmp_path, user_ffmpeg, subtitles)
    software = ExternalFFmpeg(
        user_ffmpeg.path, user_ffmpeg.version, frozenset({"prores_ks", "mov_text"})
    )
    output = tmp_path / "stream.mov"
    video_io._user_stream_export(
        iter(frames),
        output,
        ffmpeg=software,
        video_codec="prores_hq",
        container_format="mov",
        crf=18,
        fps=25,
        width=128,
        height=96,
        audio_source=str(source),
        subtitle_source=str(source) if subtitles else None,
        temporary_directory=str(tmp_path),
        cancel_event=None,
        stage_callback=None,
        sdr_bt709=True,
        sdr_color=None,
        source_start_seconds=0.0,
        warning_callback=None,
        note_callback=None,
        hdr_format="",
        hdr_metadata=None,
        video_bit_depth=8,
        preserve_timing=True,
    )
    kinds = [stream["codec_type"] for stream in ffprobe_streams(output)]
    assert kinds == ["video", "audio", *(["subtitle"] if subtitles else [])]

    # The full export, with the stored 8-bit value, keeps them too.
    exported = tmp_path / "export.mov"
    encode_video(
        iter(frames),
        str(exported),
        fps=25,
        width=128,
        height=96,
        audio_source=str(source),
        subtitle_source=str(source) if subtitles else None,
        video_codec="prores_hq",
        container_format="mov",
        external_ffmpeg=software,
        video_bit_depth=8,
        stream_to_system=True,
    )
    assert [stream["codec_type"] for stream in ffprobe_streams(exported)] == kinds


def _late_light_frames(levels):
    """SDR-to-PQ frames whose MaxCLL/MaxFALL grow while they are produced, as the
    conversion measures them; ``levels`` holds the running values after each frame."""
    from localsr.core.sdr_to_hdr import ContentLight, HdrMetadata

    light = ContentLight()
    metadata = HdrMetadata(light)
    rng = np.random.default_rng(394)
    pictures = [rng.random((96, 128, 3), dtype=np.float32) * 0.6 for _ in levels]

    def frames():
        for picture, (cll, fall) in zip(pictures, levels, strict=True):
            light.max_cll = max(light.max_cll, cll)
            light.max_fall = max(light.max_fall, fall)
            yield picture

    return frames(), metadata


def _probe_json(path, *arguments):
    return json.loads(
        subprocess.run(
            ["ffprobe", "-v", "error", *arguments, "-of", "json", str(path)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )


@pytest.mark.parametrize(
    ("container", "levels"),
    [
        ("mp4", [(200, 100), (620, 150), (300, 90)]),
        ("mkv", [(200, 100), (620, 150), (300, 90)]),
        ("mov", [(9000, 4000), (12345, 6789), (100, 90)]),
        ("mp4", [(0, 0), (0, 0)]),
    ],
)
def test_late_measured_pq_stream_matches_master(
    tmp_path, user_ffmpeg, monkeypatch, container, levels
):
    """SDR-to-PQ MaxCLL/MaxFALL are only known after the last frame; the streamed export
    must still carry exactly the master route's static metadata, packets and pictures."""
    from localsr.core import video_io

    software = ExternalFFmpeg(user_ffmpeg.path, user_ffmpeg.version, frozenset({"libx265"}))
    options = dict(
        fps=25,
        width=128,
        height=96,
        video_codec="hevc",
        container_format=container,
        hdr_format="PQ",
        external_ffmpeg=software,
    )
    master = tmp_path / f"master.{container}"
    streamed = tmp_path / f"streamed.{container}"
    frames, metadata = _late_light_frames(levels)
    encode_video(frames, str(master), hdr_metadata=metadata, **options)

    def reject_master(*args, **kwargs):
        pytest.fail("a late-measured PQ export wrote an FFV1 master")

    monkeypatch.setattr(video_io, "_master_export", reject_master)
    frames, metadata = _late_light_frames(levels)
    encode_video(frames, str(streamed), hdr_metadata=metadata, stream_to_system=True, **options)

    def decoded(path):
        return subprocess.run(
            [
                user_ffmpeg.path,
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v",
                "-f",
                "framemd5",
                "-",
            ],
            capture_output=True,
            check=True,
            text=True,
        ).stdout

    assert decoded(master) == decoded(streamed)
    packet_fields = "packet=pts,dts,duration,size,flags,data_hash"
    old_packets, new_packets = (
        _probe_json(path, "-show_data_hash", "MD5", "-show_packets", "-show_entries", packet_fields)
        for path in (master, streamed)
    )
    assert old_packets == new_packets
    old_streams, new_streams = (
        _probe_json(path, "-show_data_hash", "MD5", "-show_streams")["streams"]
        for path in (master, streamed)
    )
    assert old_streams == new_streams
    old_frames, new_frames = (
        _probe_json(path, "-show_frames", "-show_entries", "frame=pts:frame_side_data")["frames"]
        for path in (master, streamed)
    )
    assert old_frames == new_frames
    side_data = {item["side_data_type"]: item for item in new_frames[0]["side_data_list"]}
    expected = (max(c for c, _ in levels), max(f for _, f in levels))
    light = side_data["Content light level metadata"]
    assert (light["max_content"], light["max_average"]) == expected
    assert "Mastering display metadata" in side_data
    text = streamed.read_bytes()
    assert b"cll=%d,%d" % expected in text
    assert b"cll=65535" not in text


def test_late_measured_pq_stream_muxes_its_tracks_into_a_reserved_name(
    tmp_path, user_ffmpeg, monkeypatch
):
    # After the light levels are written, the first encode's file is deleted. The muxing of
    # the source tracks must then get a newly reserved name, not that deleted one.
    from localsr.core import external_ffmpeg as user_ffmpeg_module

    source = make_h264_aac(tmp_path / "source.mp4", user_ffmpeg)
    software = ExternalFFmpeg(user_ffmpeg.path, user_ffmpeg.version, frozenset({"libx265", "aac"}))
    original = user_ffmpeg_module.mux_streamed_auxiliary
    targets = []

    def observe(ffmpeg, video, auxiliary, output, **kwargs):
        targets.append(Path(output).exists())
        return original(ffmpeg, video, auxiliary, output, **kwargs)

    monkeypatch.setattr(user_ffmpeg_module, "mux_streamed_auxiliary", observe)
    frames, metadata = _late_light_frames([(200, 100), (620, 150), (300, 90)])
    output = tmp_path / "streamed.mp4"
    encode_video(
        frames,
        str(output),
        fps=25,
        width=128,
        height=96,
        video_codec="hevc",
        container_format="mp4",
        hdr_format="PQ",
        hdr_metadata=metadata,
        audio_source=str(source),
        external_ffmpeg=software,
        stream_to_system=True,
    )
    assert targets == [True]
    assert [stream["codec_type"] for stream in ffprobe_streams(output)] == ["video", "audio"]


def test_stream_request_preserves_late_measured_pq_metadata(tmp_path, user_ffmpeg, monkeypatch):
    from localsr.core import video_io
    from localsr.core.sdr_to_hdr import ContentLight, HdrMetadata

    software = ExternalFFmpeg(user_ffmpeg.path, user_ffmpeg.version, frozenset({"libx265"}))
    light = ContentLight()
    metadata = HdrMetadata(light)

    def frames():
        light.max_cll = 200
        light.max_fall = 100
        yield np.full((96, 128, 3), 0.4, np.float32)
        light.max_cll = 620
        light.max_fall = 150
        yield np.full((96, 128, 3), 0.6, np.float32)

    streamed = []
    original = video_io._user_stream_export

    def observe(*args, **kwargs):
        # The encoder starts before the peak is known; the stream route writes it after.
        streamed.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(video_io, "_user_stream_export", observe)
    output = tmp_path / "measured.mp4"
    encode_video(
        frames(),
        str(output),
        fps=25,
        width=128,
        height=96,
        video_codec="hevc",
        hdr_format="PQ",
        hdr_metadata=metadata,
        external_ffmpeg=software,
        stream_to_system=True,
    )
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_frames",
            "-show_entries",
            "frame_side_data",
            "-of",
            "json",
            str(output),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    side_data = json.loads(result.stdout)["frames"][0]["side_data_list"]
    light_data = next(
        item for item in side_data if item["side_data_type"] == "Content light level metadata"
    )
    assert (light_data["max_content"], light_data["max_average"]) == (620, 150)
    assert streamed == [True]


# A gyan, BtbN or Debian build lists nvenc, qsv, amf and mf whether or not the GPU exists.
_LISTS_EVERY_HARDWARE_ENCODER = frozenset(
    {"libx264", "libx265", "h264_nvenc", "h264_qsv", "h264_amf", "h264_mf", "aac"}
)


def test_master_export_skips_unlisted_hardware_without_a_fallback_note(tmp_path, monkeypatch):
    ffmpeg = ExternalFFmpeg("test-no-gpu-master", "7.1", _LISTS_EVERY_HARDWARE_ENCODER)
    monkeypatch.setattr(external_ffmpeg, "_probe_hardware_encoder", lambda *args: None)
    encoders = []
    monkeypatch.setattr(
        external_ffmpeg,
        "_run",
        lambda _, arguments, **_kw: encoders.append(arguments[arguments.index("-c:v") + 1]),
    )
    notes = []
    transcode_output(
        ffmpeg,
        tmp_path / "master.mkv",
        tmp_path / "output.mp4",
        video_codec="h264",
        container="mp4",
        crf=18,
        width=1920,
        height=1080,
        fps=30,
        note_callback=notes.append,
    )
    assert encoders == ["libx264"]
    assert notes == []


def test_streamed_export_skips_unlisted_hardware_without_a_fallback_note(monkeypatch):
    ffmpeg = ExternalFFmpeg("test-no-gpu-stream", "7.1", _LISTS_EVERY_HARDWARE_ENCODER)
    monkeypatch.setattr(external_ffmpeg, "_probe_hardware_encoder", lambda *args: None)
    encoders = []
    monkeypatch.setattr(
        external_ffmpeg,
        "_run_frame_pipe",
        lambda _, arguments, *_args, **_kw: encoders.append(arguments[arguments.index("-c:v") + 1]),
    )
    notes = []
    external_ffmpeg.stream_output(
        ffmpeg,
        Path("output.mp4"),
        iter(()),
        lambda *_args: None,
        video_codec="h264",
        container="mp4",
        crf=18,
        width=1920,
        height=1080,
        fps=30,
        sdr_tags=("bt709", "bt709", "bt709", "tv"),
        cancel_event=threading.Event(),
        note_callback=notes.append,
    )
    assert encoders == ["libx264"]
    assert notes == []


def test_ten_bit_sdr_hevc_with_only_hardware_ten_bit_keeps_the_master_route(monkeypatch):
    # x265 is 8-bit only, so a run-time failure of the one 10-bit hardware encoder can
    # only be saved as 8-bit HEVC, which only the master route's fallback does.
    from localsr.core.video_io import streams_to_user

    ffmpeg = ExternalFFmpeg(
        "test-8bit-x265",
        "7.1",
        frozenset({"libx265", "hevc_nvenc"}),
        ten_bit_encoders=frozenset({"hevc_nvenc"}),
    )
    monkeypatch.setattr(external_ffmpeg, "_probe_hardware_encoder", lambda *args: "quality")
    settings = dict(
        external_ffmpeg=ffmpeg,
        video_codec="hevc",
        container="mkv",
        hdr_format="",
        width=1920,
        height=1080,
        whole_clip=True,
    )
    assert streams_to_user(**settings, video_bit_depth=8) is True
    assert streams_to_user(**settings, video_bit_depth=10) is False


def test_ten_bit_sdr_hevc_with_ten_bit_x265_still_streams(monkeypatch):
    from localsr.core.video_io import streams_to_user

    ffmpeg = ExternalFFmpeg(
        "test-10bit-x265",
        "7.1",
        frozenset({"libx265", "hevc_nvenc"}),
        ten_bit_encoders=frozenset({"libx265", "hevc_nvenc"}),
    )
    monkeypatch.setattr(external_ffmpeg, "_probe_hardware_encoder", lambda *args: "quality")
    assert streams_to_user(ffmpeg, "hevc", "mkv", "", 10, 1920, 1080, True) is True


@pytest.mark.parametrize("stream_to_system", [True, False])
@pytest.mark.parametrize("container", ["mp4", "mkv"])
def test_user_ffmpeg_export_keeps_mp4_timed_text_captions(
    tmp_path, user_ffmpeg, container, stream_to_system
):
    # Bug hunt V5: the Matroska pipe to the user's FFmpeg cannot hold mov_text, so MP4
    # captions were dropped with a false "Subtitles incompatible with MP4" note.
    source = make_mov_text_mp4(tmp_path / "captions.mp4")
    frames = list(decode_timed_frames(str(source)))
    output = tmp_path / f"out.{container}"
    notes = []
    encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=64,
        height=64,
        video_codec="hevc",
        container_format=container,
        audio_source=str(source),
        external_ffmpeg=user_ffmpeg,
        stream_to_system=stream_to_system,
        note_callback=notes.append,
    )
    assert caption_cues(output) == [(1.0, "first"), (1.6, "second")]
    assert not [n for n in notes if "Subtitles" in n], notes


def test_load_external_ffmpeg_rejects_nonzero_encoders_exit(tmp_path, monkeypatch):
    fake_ffmpeg = tmp_path / "ffmpeg"
    fake_ffmpeg.write_bytes(b"#!/bin/sh\n")
    fake_ffmpeg.chmod(0o755)

    def fake_run(args, **_kwargs):
        if "-version" in args:
            return subprocess.CompletedProcess(args, 0, stdout="ffmpeg version 7.1\n", stderr="")
        return subprocess.CompletedProcess(
            args, 1, stdout=" V....D libx264 H.264\n", stderr="encoder query failed\n"
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ExternalFFmpegError, match="encoder query failed"):
        load_external_ffmpeg(str(fake_ffmpeg))
    checked = external_ffmpeg.check_ffmpeg(str(fake_ffmpeg))
    assert checked["ok"] is False
    assert checked["version"] == ""
    assert "encoder query failed" in checked["error"]


def test_load_external_ffmpeg_explains_winerror_193(tmp_path, monkeypatch):
    fake_video = tmp_path / "clip.mp4"
    fake_video.write_bytes(b"not an exe")
    fake_video.chmod(0o755)

    def raise_winerror_193(*_args, **_kwargs):
        err = OSError(8, "%1 is not a valid Win32 application")
        err.winerror = 193
        raise err

    monkeypatch.setattr(subprocess, "run", raise_winerror_193)
    with pytest.raises(ExternalFFmpegError) as exc_info:
        load_external_ffmpeg(str(fake_video))
    message = str(exc_info.value)
    assert "not a valid Windows FFmpeg program" in message
    assert str(fake_video) in message
    assert "Find installed" in message
