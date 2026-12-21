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
    # AAC travels into MP4 by its codec parameters without a decoder; Matroska refuses
    # its MP4 tag, which only a codec context lets PyAV reset.
    assert plan_source(str(source), "mp4") == SourcePlan(False, False)
    assert plan_source(str(source), "mkv") == SourcePlan(False, True)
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
        assert result.streams.audio[0].codec_context.name == "flac"
        assert len(list(result.decode(audio=0))) > 0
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
