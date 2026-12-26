"""Packet-level regressions for external FFmpeg audio delivery."""

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import av
import pytest
from test_external_ffmpeg import ffprobe_streams, user_ffmpeg

import localsr
from localsr.core import external_ffmpeg as external
from localsr.core import media_codecs
from localsr.core.video_io import _user_stream_export, decode_timed_frames, encode_video


def test_tested_package_comes_from_this_worktree():
    assert Path(localsr.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1])


@pytest.fixture(scope="module")
def encoder():
    binary = shutil.which("ffmpeg")
    if not binary:
        return user_ffmpeg.__wrapped__()
    return external.load_external_ffmpeg(binary)


def make_source(folder, encoder, video="libx264", audio="aac", ext="mp4"):
    source = folder / f"source.{ext}"
    subprocess.run(
        [
            encoder.path,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=25:duration=1.2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=731:sample_rate=48000:duration=1.2",
            "-c:v",
            video,
            "-c:a",
            audio,
            "-b:a",
            "128k",
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    return source


def packets(path, index=0, *, drop_priming: bool = False):
    with av.open(str(path)) as c:
        return [
            bytes(p)
            for p in c.demux(c.streams.audio[index])
            if p.dts is not None and (not drop_priming or p.pts is None or p.pts >= 0)
        ]


def codecs(path):
    return [s["codec_name"] for s in ffprobe_streams(path) if s["codec_type"] == "audio"]


def codec(path):
    return codecs(path)[0]


def export(
    source, encoder, container, route, *, trimmed=False, hdr="", cleanup=False, decode=False
):
    output = source.parent / f"output.{container}"
    with external.decodable_source(
        str(source), ffmpeg=encoder, output_container=container, decode_audio=decode
    ) as (video, audio):
        if decode:
            assert codec(audio) == "flac"
        frames = list(decode_timed_frames(video))
        if hdr:
            frames = [f.with_pixels(f.rgb.astype("float32") / 255) for f in frames]
        # On macOS the bridge reserves 8-bit MOV for the system encoder.
        if container == "mov" and route == "stream":
            _user_stream_export(
                iter(frames),
                output,
                ffmpeg=encoder,
                video_codec="hevc",
                container_format="mov",
                crf=18,
                fps=25,
                width=128,
                height=96,
                audio_source=audio,
                subtitle_source=None,
                temporary_directory=None,
                cancel_event=None,
                stage_callback=None,
                sdr_bt709=False,
                sdr_color=None,
                source_start_seconds=0,
                warning_callback=None,
                note_callback=None,
                hdr_format="",
                hdr_metadata=None,
                video_bit_depth=8,
                preserve_timing=True,
                reencode_audio=cleanup,
            )
            return output
        if container == "mov" and route == "master":
            route = "master10"
        encode_video(
            iter(frames[5:20] if trimmed else frames),
            str(output),
            width=128,
            height=96,
            fps=25,
            container_format=container,
            video_codec="hevc" if container == "mov" or "10" in route else "h264",
            video_bit_depth=10 if "10" in route else 8,
            hdr_format=hdr,
            audio_source=audio,
            external_ffmpeg=encoder,
            stream_to_system=route.startswith("stream"),
            whole_clip=not trimmed,
            reencode_audio=cleanup,
        )
    return output


@pytest.mark.parametrize("route", ["stream", "master"])
@pytest.mark.parametrize("trimmed", [False, True])
def test_aac_packets(tmp_path, encoder, route, trimmed):
    source = make_source(tmp_path, encoder)
    original = packets(source, drop_priming=not trimmed)
    actual = packets(export(source, encoder, "mp4", route, trimmed=trimmed))
    assert len(actual) >= 10
    if trimmed:
        start = original.index(actual[0])
        assert start > 0 and actual == original[start : start + len(actual)]
    else:
        assert actual == original


@pytest.mark.parametrize("route", ["stream10", "master10"])
@pytest.mark.parametrize("container", ["mp4", "mov"])
@pytest.mark.parametrize("hdr", ["", "HLG"])
def test_hevc_aac(tmp_path, encoder, route, container, hdr):
    source = make_source(tmp_path, encoder, "libx265", ext=container)
    output = export(source, encoder, container, route, hdr=hdr)
    assert codec(output) == "aac"
    assert packets(output) == packets(source, drop_priming=True)


@pytest.mark.parametrize("container", ["mov", "mp4"])
def test_pcm_depth(tmp_path, encoder, container):
    source = make_source(tmp_path, encoder, "libx265", "pcm_s24le", "mov")
    output = export(source, encoder, container, "stream10")
    if container == "mov":
        assert codec(output) == "pcm_s24le"
        assert b"".join(packets(output)) == b"".join(packets(source))
    else:
        assert codec(output) == "aac"


@pytest.mark.parametrize("route", ["stream", "stream10", "master"])
@pytest.mark.parametrize("container", ["mp4", "mov"])
@pytest.mark.parametrize(
    "video,audio",
    [(v, a) for v in ("libx264", "ffv1") for a in ("flac", "libopus")] + [("wmv2", "wmav2")],
)
def test_native_delivery(tmp_path, encoder, video, audio, container, route):
    source = make_source(tmp_path, encoder, video, audio, "wmv" if video == "wmv2" else "mkv")
    output = export(source, encoder, container, route)
    assert codec(output) == ("aac" if container == "mp4" else "pcm_s16le")


@pytest.mark.parametrize("route", ["stream", "stream10", "master"])
@pytest.mark.parametrize("container", ["mp4", "mov"])
@pytest.mark.parametrize("audio", ["aac", "flac"])
def test_cleanup(tmp_path, encoder, route, container, audio):
    source = make_source(tmp_path, encoder, audio=audio, ext="mp4" if audio == "aac" else "mkv")
    output = export(source, encoder, container, route, cleanup=True)
    assert codec(output) == ("aac" if container == "mp4" else "pcm_s16le")
    assert packets(output) != packets(source)


@pytest.mark.parametrize("container", ["mp4", "mov"])
def test_direct_master_cleanup(tmp_path, encoder, container):
    source = make_source(tmp_path, encoder, "ffv1", "aac", "mkv")
    output = tmp_path / f"out.{container}"
    external.transcode_output(
        encoder,
        source,
        output,
        video_codec="hevc",
        container=container,
        crf=18,
        reencode_audio=True,
    )
    assert codec(output) == ("aac" if container == "mp4" else "pcm_s16le")
    assert packets(output) != packets(source)


def test_intermediate(tmp_path, encoder):
    source = make_source(tmp_path, encoder)
    assert external._intermediate_audio_copyable(source, "mp4")
    output = tmp_path / "intermediate.mkv"
    attempts = external._intermediate_arguments(str(source), output, video=True, copy_audio=True)
    assert [(a[a.index("-c:a") + 1], "-sn" in a) for a in attempts] == [
        ("copy", False),
        ("copy", True),
        ("flac", False),
        ("flac", True),
    ]
    # The packaged runtime needs a FLAC intermediate for audio cleanup.
    if "aac" not in av.codecs_available:
        export(source, encoder, "mp4", "stream", cleanup=True, decode=True)
    else:
        args = external._intermediate_arguments(str(source), output, video=True)
        subprocess.run([encoder.path, "-v", "error", *args[0]], check=True)
        assert codec(output) == "flac"


def test_native_policy(monkeypatch):
    allowed = {"aac", "eac3", "ac3", "alac", "mp3", "mp3float"}
    pcm = {"pcm_s16le", "pcm_f32le", "pcm_f32be", "pcm_f64le"}
    for name in allowed | pcm | {"flac", "opus", "vorbis", "wmav2"}:
        for decodable in (True, False):
            stream = SimpleNamespace(
                type="audio", codec_context=SimpleNamespace(name=name) if decodable else None
            )
            # MOV accepts foreign WMA tags. For unknown codecs only the two mux probes are available.
            supported = {"mov", "mkv"}
            if name != "wmav2":
                supported.add("mp4")
            monkeypatch.setattr(
                media_codecs, "stream_copy_supported", lambda s, c, muxers=supported: c in muxers
            )
            for container in ("mp4", "mov", "mkv", "webm", "sequence"):
                native = name in allowed or (container == "mov" and name in pcm)
                expected = container == "mkv" or (
                    container in ("mp4", "mov") and (native if decodable else "mp4" in supported)
                )
                assert (
                    media_codecs.native_player_audio_copy_supported(stream, container) == expected
                )
    assert not media_codecs.native_player_audio_copy_supported(SimpleNamespace(type="video"), "mkv")


@pytest.mark.parametrize("container", ["mp4", "mov"])
@pytest.mark.parametrize("cleanup", [False, True])
def test_auxiliary_aac(tmp_path, encoder, container, cleanup):
    # The packaged runtime lacks a NUT writer. Exercise the final mux independently.
    source = make_source(tmp_path, encoder)
    output = tmp_path / f"mux.{container}"
    with external.decodable_source(str(source), ffmpeg=encoder, output_container=container) as (
        _,
        audio,
    ):
        external.mux_streamed_auxiliary(
            encoder,
            source,
            audio,
            output,
            container=container,
            cancel_event=None,
            reencode_audio=cleanup,
        )
    assert codec(output) == ("pcm_s16le" if cleanup and container == "mov" else "aac")
    assert (packets(output) == packets(source)) == (not cleanup)


def test_mixed_tracks_require_conversion(tmp_path, encoder):
    source = make_source(tmp_path, encoder)
    mixed = tmp_path / "mixed.mkv"
    subprocess.run(
        [
            encoder.path,
            "-v",
            "error",
            "-i",
            str(source),
            "-map",
            "0:a",
            "-map",
            "0:a",
            "-c:a:0",
            "copy",
            "-c:a:1",
            "flac",
            str(mixed),
        ],
        check=True,
    )
    assert not external._intermediate_audio_copyable(mixed, "mp4")
    assert not external._container_audio_copyable(mixed, "mov")


def test_avi_adpcm_keeps_bundled_plan_and_converts_for_external_mp4(tmp_path, encoder):
    source = make_source(tmp_path, encoder, "mjpeg", "adpcm_ima_wav", "avi")
    assert external.plan_source(str(source), "mp4") == external.SourcePlan(True, False)
    output = export(source, encoder, "mp4", "stream")
    assert codec(output) == "aac"


@pytest.mark.parametrize("route", ["stream", "stream10", "master"])
@pytest.mark.parametrize("container", ["mp4", "mov"])
@pytest.mark.parametrize("non_native", ["flac", "libopus"])
def test_mixed_multitrack_copies_native_track_and_transcodes_non_native_track(
    tmp_path, encoder, route, container, non_native
):
    """W2-S14: multi-track external FFmpeg exports emit per-stream -c:a:<idx> so a native
    track stays bit-exact copy while a non-native sibling transcodes cleanly."""
    mixed = tmp_path / f"mixed_{non_native}.mp4"
    subprocess.run(
        [
            encoder.path,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=25:duration=1.2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=731:sample_rate=48000:duration=1.2",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-c:a:0",
            "aac",
            "-b:a:0",
            "128k",
            "-c:a:1",
            non_native,
            str(mixed),
        ],
        check=True,
    )
    output = export(mixed, encoder, container, route)
    assert codecs(output) == ["aac", "aac" if container == "mp4" else "pcm_s16le"]
    assert packets(output, 0) == packets(mixed, 0, drop_priming=True)
