"""Regressions for 0.8.1 video subtitles, surround audio, and 10-bit lossless audio copy."""

from __future__ import annotations

import io
import struct
import threading
from contextlib import ExitStack
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest
from test_helper_route_tracks import (
    CUES,
    SRT,
    caption_texts,
    wav_format,
    write_picture,
    write_source,
)
from test_video_delivery import make_mov_text_mp4
from test_windows_media_helper import (
    _audio_codec_names,
    _audio_packet_bytes,
    _ebml_elem,
    _ebml_uint,
    _encoded_audio_container,
    _MuxRecordingSystem,
    _timed_frames,
)

import localsr
from localsr.core import media_bridge, media_codecs, system_codecs, video_audio, video_io
from localsr.core.media_bridge import MediaBridge
from localsr.core.system_codecs import SystemCodecsError
from localsr.core.video_io import TimedVideoFrame, _MasterSoundtrack, encode_video
from localsr.core.video_pipeline import VideoJobConfig, run_video_job


def test_tested_package_comes_from_this_worktree():
    assert Path(localsr.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1])


class _IdentityEngine:
    def __init__(self) -> None:
        self.notes: list[str] = []

    def add_note(self, text: str) -> None:
        self.notes.append(text)

    def load_model(self, *_args, **_kwargs) -> None:
        return None

    def release_model(self, *_args, **_kwargs) -> None:
        return None

    def process_frame(self, tensor, *_args, **_kwargs):
        return tensor


def _sub_ebml(codec_id: str, payload: bytes = b"\x00\x01") -> bytes:
    header = _ebml_elem(
        b"\x1a\x45\xdf\xa3",
        _ebml_elem(b"\x42\x82", b"matroska")
        + _ebml_elem(b"\x42\x87", b"\x04")
        + _ebml_elem(b"\x42\x85", b"\x02"),
    )
    info = _ebml_elem(b"\x15\x49\xa9\x66", _ebml_elem(b"\x2a\xd7\xb1", _ebml_uint(1_000_000)))
    entry = (
        _ebml_elem(b"\xd7", b"\x01")
        + _ebml_elem(b"\x73\xc5", b"\x01")
        + _ebml_elem(b"\x83", b"\x11")
        + _ebml_elem(b"\x86", codec_id.encode())
    )
    tracks = _ebml_elem(b"\x16\x54\xae\x6b", _ebml_elem(b"\xae", entry))
    block = _ebml_elem(b"\xa3", b"\x81" + struct.pack(">h", 0) + b"\x80" + payload)
    cluster = _ebml_elem(b"\x1f\x43\xb6\x75", _ebml_elem(b"\xe7", b"\x00") + block)
    return header + _ebml_elem(b"\x18\x53\x80\x67", info + tracks + cluster)


def _vp9_picture(path: Path, *, fmt: str = "webm", seconds: float = 1.2) -> Path:
    fps = 25
    with av.open(str(path), "w", format=fmt) as out:
        video = out.add_stream("libvpx-vp9", rate=fps)
        video.width = video.height = 64
        video.pix_fmt = "yuv420p"
        video.options = {"deadline": "realtime", "cpu-used": "8", "lag-in-frames": "0"}
        for index in range(int(round(seconds * fps))):
            frame = av.VideoFrame.from_ndarray(
                np.full((64, 64, 3), 40 + (index % 50), np.uint8), format="rgb24"
            )
            frame.pts = index
            for pkt in video.encode(frame):
                out.mux(pkt)
        for pkt in video.encode():
            out.mux(pkt)
    return path


def _surround_burst_mkv(path: Path, layout: str, *, seconds: float = 1.0) -> list[int]:
    channels = len(av.AudioLayout(layout).channels)
    rate = 48000
    starts = [2400 + index * 5000 for index in range(channels)]
    data = np.zeros((channels, int(rate * seconds)), np.int16)
    names = [channel.name for channel in av.AudioLayout(layout).channels]
    for index, start in enumerate(starts):
        frequency = 80 if names[index] == "LFE" else 1000
        t = np.arange(rate // 25) / rate
        data[index, start : start + len(t)] = (np.sin(2 * np.pi * frequency * t) * 16000).astype(
            np.int16
        )
    with av.open(str(path), "w", format="matroska") as container:
        video = container.add_stream("ffv1", rate=10)
        video.width = video.height = 64
        video.pix_fmt = "yuv420p"
        stream = container.add_stream("flac", rate=rate)
        stream.layout = layout
        stream.metadata["language"] = "fra"
        for i in range(int(round(seconds * 10))):
            vf = av.VideoFrame.from_ndarray(np.full((64, 64, 3), 80, np.uint8), format="rgb24")
            vf.pts = i
            for pkt in video.encode(vf):
                container.mux(pkt)
        for pkt in video.encode():
            container.mux(pkt)
        frame = av.AudioFrame.from_ndarray(data, format="s16p", layout=layout)
        frame.sample_rate = rate
        frame.pts = 0
        for pkt in stream.encode(frame):
            container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    return starts


def _burst_loudest_channels(path: Path, starts: list[int]) -> tuple[str, list[str]]:
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        names = [channel.name for channel in stream.codec_context.layout.channels]
        pcm = np.concatenate(
            [
                frame.to_ndarray().astype(np.float32).reshape(len(names), -1)
                if frame.format.is_planar
                else frame.to_ndarray().astype(np.float32).reshape(-1, len(names)).T
                for frame in container.decode(stream)
            ],
            axis=1,
        )
        return stream.codec_context.layout.name, [
            names[int(np.argmax(np.abs(pcm[:, start : start + 3000]).max(axis=1)))]
            for start in starts
        ]


# T23: subtitles across master, native-picture, system-decoded, and WebM routes.


@pytest.mark.parametrize("subtitles", ["srt", "ass", "mov_text"])
def test_t23_webm_remux_converts_text_subtitles_to_webvtt(tmp_path, subtitles):
    picture = _vp9_picture(tmp_path / "picture.webm", fmt="webm", seconds=1.8)
    if subtitles == "mov_text":
        source = make_mov_text_mp4(tmp_path / "source.mp4")
        expected_cues = [(1.0, "first"), (1.6, "second")]
    else:
        source = write_source(tmp_path / "source.mkv", subtitles=subtitles, language="deu")
        expected_cues = CUES
    destination = tmp_path / "out.webm"
    notes: list[str] = []
    copied = video_io._remux_source_streams(
        picture,
        source,
        destination,
        container_format="webm",
        note_callback=notes.append,
    )
    assert copied
    assert notes == []
    name, cues, metadata = caption_texts(destination)
    assert name == "webvtt"
    assert cues == expected_cues
    if subtitles != "mov_text":
        assert metadata.get("language") == "deu"


@pytest.mark.parametrize("container", ["mp4", "mov", "webm", "mkv"])
def test_t23_exotic_unknown_subtitle_stream_omits_gracefully_without_failing_export(
    tmp_path, container
):
    fmt = "matroska" if container == "mkv" else container
    picture = (
        _vp9_picture(tmp_path / f"pic.{container}", fmt=fmt, seconds=0.4)
        if container in {"webm", "mkv"}
        else write_picture(tmp_path / f"pic.{container}", seconds=0.4)
    )
    exotic = tmp_path / "kate.mkv"
    exotic.write_bytes(_sub_ebml("S_KATE"))
    destination = tmp_path / f"out.{container}"
    notes: list[str] = []
    warnings: list[str] = []
    copied = video_io._remux_source_streams(
        picture,
        exotic,
        destination,
        container_format=container,
        note_callback=notes.append,
        warning_callback=warnings.append,
    )
    assert copied is False
    expected_label = "WebM" if container == "webm" else container.upper()
    assert notes == [f"Subtitles incompatible with {expected_label} were omitted."]
    assert warnings == notes


@pytest.mark.parametrize("codec_id", ["S_HDMV/PGS", "S_VOBSUB", "S_DVBSUB"])
@pytest.mark.parametrize("container", ["mp4", "mov", "webm"])
def test_t23_clean_runtime_undecodable_bitmap_subtitles_report_bitmap_note(
    tmp_path, monkeypatch, codec_id, container
):
    """When Clean PyAV has no pgssub/dvdsub/dvbsub decoder (stream.codec is None), bitmap
    subtitles are still recognized via EBML CodecID and omitted with the bitmap note."""
    picture = (
        _vp9_picture(tmp_path / "pic.webm", fmt="webm", seconds=0.4)
        if container == "webm"
        else write_picture(tmp_path / f"pic.{container}", seconds=0.4)
    )
    bitmap_src = tmp_path / "bitmap.mkv"
    bitmap_src.write_bytes(_sub_ebml(codec_id))
    real_decodable = media_codecs.stream_decodable
    monkeypatch.setattr(
        media_codecs,
        "stream_decodable",
        lambda s: False if s.type == "subtitle" else real_decodable(s),
    )
    monkeypatch.setattr(video_io, "stream_decodable", media_codecs.stream_decodable)
    # Simulate stream.codec returning None when the decoder is compiled out of FFmpeg.
    with av.open(str(bitmap_src)) as probe:
        sub_stream = probe.streams.subtitles[0]
        assert media_codecs._undecodable_matroska_codec_id(sub_stream) == codec_id
        fake_stream = SimpleNamespace(type="subtitle", codec_context=None, codec=None)
        monkeypatch.setattr(
            media_codecs,
            "_undecodable_matroska_codec_id",
            lambda s: codec_id if s is fake_stream or s.type == "subtitle" else None,
        )
        assert media_codecs.subtitle_is_bitmap(fake_stream) is True

    notes: list[str] = []
    copied = video_io._remux_source_streams(
        picture,
        bitmap_src,
        tmp_path / f"out.{container}",
        container_format=container,
        note_callback=notes.append,
    )
    assert copied is False
    expected_label = "WebM" if container == "webm" else container.upper()
    assert notes == [f"Bitmap subtitles cannot be stored in {expected_label} and were omitted."]


@pytest.mark.parametrize("container", ["mp4", "mov"])
def test_t23_native_picture_route_names_delivery_container_not_mkv_on_incompatible_subtitles(
    tmp_path, container
):
    audio = _encoded_audio_container(
        tmp_path / "flac.mkv",
        fmt="matroska",
        tracks=(("flac", 48000, "stereo", "eng", 0.0, 0.4),),
    )
    exotic_subs = tmp_path / "kate.mkv"
    exotic_subs.write_bytes(_sub_ebml("S_KATE"))
    picture = write_picture(tmp_path / f"picture.{container}", seconds=0.4)
    system = _MuxRecordingSystem(version=5 if container == "mov" else 3, label="macOS")
    notes: list[str] = []
    warnings: list[str] = []
    added = _MasterSoundtrack(
        audio_source=str(audio),
        subtitle_source=str(exotic_subs),
        copy_audio=False,
        reencode_audio=False,
        source_start_seconds=0.0,
        warning_callback=warnings.append,
        note_callback=notes.append,
    ).add_to(
        system,
        picture,
        tmp_path / f"out.{container}",
        schedule=[(0, 40), (360, 40)],
        start_seconds=0.0,
        container_format=container,
        cancel_event=None,
        temporary_directory=str(tmp_path),
    )
    assert added is True
    assert notes == [f"Subtitles incompatible with {container.upper()} were omitted."]
    assert warnings == notes


def test_t23_reduced_ffmpeg_without_mov_text_encoder_emits_encoder_note_not_mov_blame(tmp_path):
    source = write_source(tmp_path / "source.mkv", subtitles="srt")
    notes: list[str] = []
    warnings: list[str] = []
    with ExitStack() as stack:
        tracks = video_io._stream_auxiliary_tracks(
            stack,
            str(source),
            None,
            "mov",
            frozenset({"libx265", "pcm_s16le"}),  # lacks mov_text encoder
            warnings.append,
            notes.append,
        )
        assert [stream.type for _, stream in tracks] == []
    assert notes == [
        "Subtitles could not be encoded by the selected video encoder and were omitted."
    ]
    assert warnings == notes


def test_t23_system_decoded_video_job_preserves_trimmed_subtitles_and_reports_closed_captions(
    tmp_path, monkeypatch
):
    """When SystemCodecs decodes a source whose video bundled PyAV cannot decode, subtitles
    in the original container survive into the exported file (trimmed to the section), and
    system-only closed captions (reported only by SystemCodecs.probe) emit an accurate note."""
    source = tmp_path / "system_input.mkv"
    with (
        av.open(io.BytesIO(SRT), format="srt") as sub_in,
        av.open(str(source), "w", format="matroska") as out,
    ):
        v = out.add_stream("libvpx-vp9", rate=10)
        v.width = v.height = 64
        v.pix_fmt = "yuv420p"
        v.options = {"deadline": "realtime", "cpu-used": "8", "lag-in-frames": "0"}
        sub = out.add_stream_from_template(sub_in.streams.subtitles[0])
        sub.metadata["language"] = "deu"
        for i in range(12):
            vf = av.VideoFrame.from_ndarray(np.full((64, 64, 3), 60 + i, np.uint8), format="rgb24")
            vf.pts = i
            for pkt in v.encode(vf):
                out.mux(pkt)
        for pkt in v.encode():
            out.mux(pkt)
        for pkt in sub_in.demux(sub_in.streams.subtitles[0]):
            if pkt.dts is not None or pkt.pts is not None:
                pkt.stream = sub
                out.mux(pkt)

    class _DecodingSystem(_MuxRecordingSystem):
        def __init__(self, *, closed_captions: int = 0) -> None:
            super().__init__(version=5, label="macOS", aac_channels={1, 2, 6})
            self.closed_captions = closed_captions

        def probe(self, path: str) -> dict:
            return {
                "readable": True,
                "duration": 1.2,
                "subtitle_tracks": self.closed_captions,
                "video": {
                    "codec": "h264",
                    "width": 64,
                    "height": 64,
                    "nominal_fps": 10.0,
                    "duration": 1.2,
                    "decodable": True,
                },
                "audio": None,
                "audio_tracks": [],
            }

        def readable(self, path: str, *, audio_only: bool = False) -> bool:
            return not audio_only

        def convert_source(self, path: str, destination, *, frames: int = 0, **_kwargs) -> None:
            # Like localsr-media decode, writes only FFV1 video (and FLAC audio), never subtitles.
            limit = frames or 12
            with av.open(str(destination), "w", format="matroska") as out:
                v = out.add_stream("ffv1", rate=10)
                v.width = v.height = 64
                v.pix_fmt = "yuv420p"
                for idx in range(limit):
                    vf = av.VideoFrame.from_ndarray(
                        np.full((64, 64, 3), 60 + idx, np.uint8), format="rgb24"
                    )
                    vf.pts = idx * 100
                    vf.time_base = Fraction(1, 1000)
                    for pkt in v.encode(vf):
                        out.mux(pkt)
                for pkt in v.encode():
                    out.mux(pkt)

        def decoded_frames(self, path: str, template, *, cancel_event=None, limit: int = 0):
            count = min(12, limit) if limit else 12
            for idx in range(count):
                vf = av.VideoFrame.from_ndarray(
                    np.full((64, 64, 3), 60 + idx, np.uint8), format="rgb24"
                ).reformat(format=template.format.name)
                vf.pts = idx * 100
                vf.time_base = template.time_base
                vf.duration = template.duration
                yield vf

        def encode_frames(self, frames, destination, **kwargs) -> int:
            def _u8():
                for item in frames:
                    rgb = (
                        (np.clip(item.rgb, 0.0, 1.0) * 255.0).round().astype(np.uint8)
                        if item.rgb.dtype != np.uint8
                        else item.rgb
                    )
                    yield TimedVideoFrame(
                        item.index, rgb, item.timestamp, item.duration, item.time_base
                    )

            return super().encode_frames(_u8(), destination, **kwargs)

    monkeypatch.setattr(media_codecs, "video_stream_decodable", lambda _s: False)
    from localsr.core import external_ffmpeg as ext_ff

    monkeypatch.setattr(ext_ff, "video_stream_decodable", lambda _s: False)

    system = _DecodingSystem()
    engine = _IdentityEngine()
    out_mp4 = tmp_path / "trimmed.mp4"
    run_video_job(
        VideoJobConfig(
            video_path=str(source),
            model_path="",
            output_video_path=str(out_mp4),
            model_info=None,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=0,
            safe_memory=False,
            output_scale=1,
            container="mp4",
            video_codec="hevc",
            video_bit_depth=10,
            start_frame=7,
            end_frame=11,
            external_ffmpeg=MediaBridge(system=system),
            temporary_directory=str(tmp_path),
        ),
        engine,
        threading.Event(),
    )
    name, cues, metadata = caption_texts(out_mp4)
    assert name == "mov_text"
    # First cue (0.2..0.6 s) ends before 0.7 s trim start; second cue at 0.7 s shifts to 0.0 s.
    assert cues == [(0.0, "Second\nline")]
    assert metadata.get("language") == "deu"
    assert engine.notes == []

    # Source with system-only closed captions (0 PyAV subtitle streams, helper reports 1):
    no_pyav_subs = _vp9_picture(tmp_path / "cc_only.webm", fmt="webm", seconds=0.5)
    cc_system = _DecodingSystem(closed_captions=1)
    cc_engine = _IdentityEngine()
    run_video_job(
        VideoJobConfig(
            video_path=str(no_pyav_subs),
            model_path="",
            output_video_path=str(tmp_path / "cc_out.mp4"),
            model_info=None,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=0,
            safe_memory=False,
            output_scale=1,
            container="mp4",
            video_codec="hevc",
            video_bit_depth=10,
            external_ffmpeg=MediaBridge(system=cc_system),
            temporary_directory=str(tmp_path),
        ),
        cc_engine,
        threading.Event(),
    )
    assert cc_engine.notes == [
        "Subtitles could not be carried on this system-codec export route and were omitted."
    ]


# T26: surround 5.1 / 7.1 preservation and runtime encoder-rejection fallback.


@pytest.mark.parametrize("route", ["stream", "native_picture", "master"])
def test_t26_mov_helper_routes_preserve_7_1_surround_as_lossless_pcm(tmp_path, route):
    """When exporting MOV on macOS (whose system AAC encoder caps at 5.1), 7.1 non-native
    audio (FLAC) is converted to lossless 8-channel 7.1 PCM instead of downmixing to 5.1."""
    source = tmp_path / "surround71.mkv"
    starts = _surround_burst_mkv(source, "7.1", seconds=1.0)

    class _MovHelperSystem(_MuxRecordingSystem):
        def transcode_output(self, src: Path, dst: Path, **kwargs) -> None:
            write_picture(Path(dst), seconds=1.0)

    system = _MovHelperSystem(version=5, label="macOS", aac_channels={1, 2, 6})
    notes: list[str] = []
    output = tmp_path / f"out_{route}.mov"

    if route == "master":
        media_bridge.transcode_output(
            MediaBridge(system=system),
            source,
            output,
            video_codec="hevc",
            container="mov",
            crf=18,
            width=64,
            height=64,
            fps=10.0,
            video_bit_depth=10,
            note_callback=notes.append,
        )
    else:
        encode_video(
            iter(_timed_frames(10, fps=10)),
            str(output),
            fps=10.0,
            width=64,
            height=64,
            video_codec="hevc",
            container_format="mov",
            video_bit_depth=10 if route == "native_picture" else 8,
            audio_source=str(source),
            external_ffmpeg=MediaBridge(system=system),
            stream_to_system=True,
            whole_clip=True,
            keep_partial=False,
            note_callback=notes.append,
        )

    assert system.mux_calls == []
    assert notes == []
    with av.open(str(output)) as result:
        audio = result.streams.audio[0]
        assert audio.codec_context.name == "pcm_s16le"
        assert audio.codec_context.channels == 8
        assert audio.metadata.get("language") == "fra"
    decoded_layout, channels = _burst_loudest_channels(output, starts)
    assert decoded_layout == "7.1"
    assert channels == [ch.name for ch in av.AudioLayout("7.1").channels]


@pytest.mark.parametrize("route", ["stream", "native_picture", "master"])
def test_t26_helper_runtime_surround_rejection_falls_back_to_stereo_with_note(tmp_path, route):
    """If the helper's probe claimed 5.1 AAC support, but mux/encode rejects the 6-channel
    layout at runtime, LocalSR falls back to stereo + job note instead of failing the export."""
    source = tmp_path / "surround51.mkv"
    _surround_burst_mkv(source, "5.1", seconds=1.0)

    class _RejectingSurroundSystem(_MuxRecordingSystem):
        def __init__(self) -> None:
            super().__init__(version=5, label="Windows", aac_channels={1, 2, 6})
            self.rejected_six = 0

        def mux_soundtracks(self, video: Path, audio, destination: Path, **kwargs) -> None:
            for item in audio:
                if wav_format(Path(item))[1] > 2:
                    self.rejected_six += 1
                    raise SystemCodecsError("Windows' AAC encoder rejected 6-channel layout")
            return super().mux_soundtracks(video, audio, destination, **kwargs)

        def transcode_output(self, src: Path, dst: Path, **kwargs) -> None:
            if kwargs.get("soundtrack", True):
                self.rejected_six += 1
                raise SystemCodecsError("Windows' AAC encoder rejected 6-channel layout")
            write_picture(Path(dst), seconds=1.0)

    system = _RejectingSurroundSystem()
    notes: list[str] = []
    output = tmp_path / f"fallback_{route}.mp4"

    if route == "master":
        media_bridge.transcode_output(
            MediaBridge(system=system),
            source,
            output,
            video_codec="hevc",
            container="mp4",
            crf=18,
            width=64,
            height=64,
            fps=10.0,
            video_bit_depth=10,
            note_callback=notes.append,
        )
    else:
        encode_video(
            iter(_timed_frames(10, fps=10)),
            str(output),
            fps=10.0,
            width=64,
            height=64,
            video_codec="hevc",
            container_format="mp4",
            video_bit_depth=10 if route == "native_picture" else 8,
            audio_source=str(source),
            external_ffmpeg=MediaBridge(system=system),
            stream_to_system=True,
            whole_clip=True,
            keep_partial=lambda: False,
            note_callback=notes.append,
        )

    assert system.rejected_six >= 1
    assert output.is_file()
    assert notes == ["The 6-channel audio was mixed down to stereo on this export route."]
    with av.open(str(output)) as result:
        assert len(result.streams.audio) == 1
        assert result.streams.audio[0].codec_context.channels == 2


# T53 follow-up: 10-bit HEVC pictures-streamed (_MasterSoundtrack) lossless passthrough.


def test_t53_10bit_native_picture_stream_copies_all_aac_packets_including_priming(
    tmp_path, monkeypatch
):
    """10-bit HEVC pictures-streamed (_MasterSoundtrack) untrimmed export with audio_denoise
    off copies all 58 compressed AAC packets byte-exact (including negative-PTS priming
    packet 0 and 1/48000 timestamps) on both decodable and Clean-PyAV runtimes."""
    source = _encoded_audio_container(
        tmp_path / "single_aac.mp4",
        fmt="mp4",
        tracks=(("aac", 48000, "stereo", "eng", 0.0, 1.22),),
    )
    original_packets = _audio_packet_bytes(source, 0)
    assert len(original_packets) == 58  # 1 priming packet at pts=-1024 + 57 frames

    real_decodable = media_codecs.stream_decodable

    def shipped_decodable(stream) -> bool:
        return real_decodable(stream) and stream.codec_context.codec.canonical_name != "aac"

    for module in (media_codecs, video_audio, video_io, system_codecs):
        monkeypatch.setattr(module, "stream_decodable", shipped_decodable)

    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2, 6})
    output = tmp_path / "hevc10_single.mp4"
    notes: list[str] = []

    encode_video(
        iter(_timed_frames(12, fps=10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        video_bit_depth=10,
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        whole_clip=True,
        reencode_audio=False,
        keep_partial=lambda: False,
        note_callback=notes.append,
    )

    assert system.mux_calls == []
    assert notes == []
    assert _audio_codec_names(output) == ["aac"]
    assert _audio_packet_bytes(output, 0) == original_packets
    with av.open(str(output)) as result:
        assert result.streams.audio[0].metadata.get("language") == "eng"
        assert result.streams.audio[0].time_base == Fraction(1, 48000)


def test_t53_10bit_native_picture_stream_mixed_aac_and_flac_copies_all_58_aac_packets(
    tmp_path, monkeypatch
):
    """Mixed AAC + FLAC on 10-bit HEVC pictures-streamed (_MasterSoundtrack) copies Track 0
    AAC byte-exact (all 58 packets incl. priming) and encodes Track 1 FLAC via helper (PA-19)."""
    source = _encoded_audio_container(
        tmp_path / "mixed_aac_flac.mp4",
        fmt="mp4",
        tracks=(
            ("aac", 48000, "stereo", "eng", 0.0, 1.22),
            ("flac", 48000, "stereo", "deu", 0.0, 1.22),
        ),
    )
    original_aac = _audio_packet_bytes(source, 0)
    assert len(original_aac) == 58

    real_decodable = media_codecs.stream_decodable

    def shipped_decodable(stream) -> bool:
        return real_decodable(stream) and stream.codec_context.codec.canonical_name != "aac"

    for module in (media_codecs, video_audio, video_io, system_codecs):
        monkeypatch.setattr(module, "stream_decodable", shipped_decodable)

    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2, 6})
    output = tmp_path / "hevc10_mixed.mp4"

    encode_video(
        iter(_timed_frames(12, fps=10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        video_bit_depth=10,
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        whole_clip=True,
        reencode_audio=False,
        keep_partial=lambda: False,
    )

    assert len(system.mux_calls) == 1
    assert len(system.mux_calls[0]["tracks"]) == 1
    expected_second = "aac" if media_codecs.encoder_available("aac") else "opus"
    assert _audio_codec_names(output) == ["aac", expected_second]
    assert _audio_packet_bytes(output, 0) == original_aac
    with av.open(str(output)) as result:
        assert [s.metadata.get("language") for s in result.streams.audio] == ["eng", "deu"]


def test_t53_10bit_native_picture_stream_preserves_mov_big_endian_pcm(tmp_path):
    """Big-endian 24-bit PCM in MOV (which Matroska cannot mux) travels unchanged on 10-bit
    HEVC / ProRes HQ MOV pictures-streamed exports without re-encoding to AAC."""
    pcm_samples = (np.arange(4800 * 3, dtype=np.uint8) % 251).tobytes()
    header = _ebml_elem(
        b"\x1a\x45\xdf\xa3",
        _ebml_elem(b"\x42\x82", b"matroska")
        + _ebml_elem(b"\x42\x87", b"\x04")
        + _ebml_elem(b"\x42\x85", b"\x02"),
    )
    info = _ebml_elem(b"\x15\x49\xa9\x66", _ebml_elem(b"\x2a\xd7\xb1", _ebml_uint(1_000_000)))
    audio_elem = _ebml_elem(
        b"\xe1",
        _ebml_elem(b"\xb5", struct.pack(">f", 48000.0))
        + _ebml_elem(b"\x9f", _ebml_uint(1))
        + _ebml_elem(b"\x62\x64", _ebml_uint(24)),
    )
    entry = (
        _ebml_elem(b"\xd7", b"\x01")
        + _ebml_elem(b"\x73\xc5", b"\x01")
        + _ebml_elem(b"\x83", b"\x02")
        + _ebml_elem(b"\x86", b"A_PCM/INT/BIG")
        + audio_elem
    )
    tracks = _ebml_elem(b"\x16\x54\xae\x6b", _ebml_elem(b"\xae", entry))
    block = _ebml_elem(b"\xa3", b"\x81" + struct.pack(">h", 0) + b"\x80" + pcm_samples)
    cluster = _ebml_elem(b"\x1f\x43\xb6\x75", _ebml_elem(b"\xe7", b"\x00") + block)
    ebml_pcm = header + _ebml_elem(b"\x18\x53\x80\x67", info + tracks + cluster)

    source = tmp_path / "be24.mov"
    with (
        av.open(io.BytesIO(ebml_pcm), format="matroska") as tpl,
        av.open(str(source), "w", format="mov") as out,
    ):
        a = media_codecs.add_copied_stream(out, tpl.streams.audio[0])
        a.time_base = Fraction(1, 48000)
        a.metadata["language"] = "jpn"
        pkt = av.Packet(pcm_samples)
        pkt.stream = a
        pkt.pts = pkt.dts = 0
        pkt.duration = 4800
        pkt.time_base = Fraction(1, 48000)
        out.mux(pkt)

    system = _MuxRecordingSystem(version=5, label="macOS", aac_channels={1, 2, 6})
    output = tmp_path / "out_be24.mov"

    encode_video(
        iter(_timed_frames(5, fps=10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        video_bit_depth=10,
        container_format="mov",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        whole_clip=True,
        reencode_audio=False,
    )

    assert system.mux_calls == []
    with av.open(str(output)) as result:
        audio = result.streams.audio[0]
        assert audio.codec_context.name == "pcm_s24be"
        assert audio.metadata.get("language") == "jpn"
        assert b"".join(_audio_packet_bytes(output, 0)) == pcm_samples


def test_t53_system_decoded_video_job_10bit_hevc_copies_all_58_aac_packets_end_to_end(
    tmp_path, monkeypatch
):
    """End-to-end WIN-LAPTOP-RC2-1225 repro: when SystemCodecs decodes an H.264/HEVC MP4
    with 58 compressed AAC packets (single-track and mixed AAC+FLAC) and exports 10-bit
    HEVC MP4 (pictures streamed / _MasterSoundtrack) with audio_denoise=False, Track 0's
    58 AAC packets are copied byte-exact instead of decoded to FLAC and re-encoded to 192k AAC."""
    single_audio = _encoded_audio_container(
        tmp_path / "audio_only.mp4",
        fmt="mp4",
        tracks=(("aac", 48000, "stereo", "eng", 0.0, 1.22),),
    )
    source = tmp_path / "hevc_single_aac.mp4"
    with (
        av.open(str(single_audio)) as a_in,
        av.open(str(source), "w", format="mp4") as out,
    ):
        v = out.add_stream("libvpx-vp9", rate=10)
        v.width = v.height = 64
        v.pix_fmt = "yuv420p"
        v.options = {"deadline": "realtime", "cpu-used": "8", "lag-in-frames": "0"}
        a_out = media_codecs.add_copied_stream(out, a_in.streams.audio[0])
        for i in range(12):
            vf = av.VideoFrame.from_ndarray(np.full((64, 64, 3), 80, np.uint8), format="rgb24")
            vf.pts = i
            for pkt in v.encode(vf):
                out.mux(pkt)
        for pkt in v.encode():
            out.mux(pkt)
        for pkt in a_in.demux(a_in.streams.audio[0]):
            if pkt.dts is not None:
                pkt.stream = a_out
                out.mux(pkt)

    original_packets = _audio_packet_bytes(source, 0)
    assert len(original_packets) == 58

    real_decodable = media_codecs.stream_decodable

    def shipped_decodable(stream) -> bool:
        if stream.type == "video":
            return bool(
                stream.codec_context and stream.codec_context.codec.canonical_name == "ffv1"
            )
        return real_decodable(stream) and stream.codec_context.codec.canonical_name != "aac"

    for module in (media_codecs, video_audio, video_io, system_codecs):
        monkeypatch.setattr(module, "stream_decodable", shipped_decodable)
    monkeypatch.setattr(media_codecs, "video_stream_decodable", shipped_decodable)
    from localsr.core import external_ffmpeg as ext_ff

    monkeypatch.setattr(ext_ff, "video_stream_decodable", shipped_decodable)

    class _WindowsSystem(_MuxRecordingSystem):
        def __init__(self, *, extra_flac: bool = False) -> None:
            super().__init__(version=3, label="Windows", aac_channels={1, 2, 6})
            self.convert_audio_calls: list[bool] = []
            self.extra_flac = extra_flac

        def probe(self, path: str) -> dict:
            tracks = [{"codec": "aac", "sample_rate": 48000, "channels": 2, "decodable": True}]
            if self.extra_flac:
                tracks.append(
                    {"codec": "flac", "sample_rate": 48000, "channels": 2, "decodable": True}
                )
            return {
                "readable": True,
                "duration": 1.2,
                "subtitle_tracks": 0,
                "video": {
                    "codec": "hevc",
                    "width": 64,
                    "height": 64,
                    "nominal_fps": 10.0,
                    "duration": 1.2,
                    "decodable": True,
                },
                "audio": tracks[0],
                "audio_tracks": tracks,
            }

        def readable(self, path: str, *, audio_only: bool = False) -> bool:
            return True

        def convert_source(
            self, path: str, destination, *, frames: int = 0, audio: bool | None = None, **_kw
        ) -> None:
            with_audio = not frames if audio is None else audio
            self.convert_audio_calls.append(bool(with_audio))
            with av.open(str(destination), "w", format="matroska") as out:
                v = out.add_stream("ffv1", rate=10)
                v.width = v.height = 64
                v.pix_fmt = "yuv420p"
                for idx in range(frames or 12):
                    vf = av.VideoFrame.from_ndarray(
                        np.full((64, 64, 3), 80, np.uint8), format="rgb24"
                    )
                    vf.pts = idx * 100
                    vf.time_base = Fraction(1, 1000)
                    for pkt in v.encode(vf):
                        out.mux(pkt)
                for pkt in v.encode():
                    out.mux(pkt)
                if with_audio:
                    a = out.add_stream("flac", rate=48000)
                    a.layout = "stereo"
                    af = av.AudioFrame.from_ndarray(
                        np.zeros((2, 4800), np.int16), format="s16p", layout="stereo"
                    )
                    af.sample_rate = 48000
                    af.pts = 0
                    for pkt in a.encode(af):
                        out.mux(pkt)
                    for pkt in a.encode():
                        out.mux(pkt)

        def decoded_frames(self, path: str, template, *, cancel_event=None, limit: int = 0):
            count = min(12, limit) if limit else 12
            for idx in range(count):
                vf = av.VideoFrame.from_ndarray(
                    np.full((64, 64, 3), 80, np.uint8), format="rgb24"
                ).reformat(format=template.format.name)
                vf.pts = idx * 100
                vf.time_base = template.time_base
                vf.duration = template.duration
                yield vf

        def encode_frames(self, frames, destination, **kwargs) -> int:
            def _u8():
                for item in frames:
                    rgb = (
                        (np.clip(item.rgb, 0.0, 1.0) * 255.0).round().astype(np.uint8)
                        if item.rgb.dtype != np.uint8
                        else item.rgb
                    )
                    yield TimedVideoFrame(
                        item.index, rgb, item.timestamp, item.duration, item.time_base
                    )

            return super().encode_frames(_u8(), destination, **kwargs)

    system = _WindowsSystem()
    output = tmp_path / "win_hevc10_out.mp4"
    run_video_job(
        VideoJobConfig(
            video_path=str(source),
            model_path="",
            output_video_path=str(output),
            model_info=None,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=0,
            safe_memory=False,
            output_scale=1,
            container="mp4",
            video_codec="hevc",
            video_bit_depth=10,
            audio_denoise=False,
            external_ffmpeg=MediaBridge(system=system),
            temporary_directory=str(tmp_path),
        ),
        _IdentityEngine(),
        threading.Event(),
    )

    assert system.convert_audio_calls == [False]
    assert system.mux_calls == []
    assert _audio_codec_names(output) == ["aac"]
    assert _audio_packet_bytes(output, 0) == original_packets

    # Also verify mixed AAC + FLAC on a system-decoded 10-bit HEVC MP4 job:
    mixed_audio = _encoded_audio_container(
        tmp_path / "mixed_only.mp4",
        fmt="mp4",
        tracks=(
            ("aac", 48000, "stereo", "eng", 0.0, 1.22),
            ("flac", 48000, "stereo", "deu", 0.0, 1.22),
        ),
    )
    mixed_source = tmp_path / "hevc_mixed_aac_flac.mp4"
    with (
        av.open(str(mixed_audio)) as a_in,
        av.open(str(mixed_source), "w", format="mp4") as out,
    ):
        v = out.add_stream("libvpx-vp9", rate=10)
        v.width = v.height = 64
        v.pix_fmt = "yuv420p"
        v.options = {"deadline": "realtime", "cpu-used": "8", "lag-in-frames": "0"}
        a0 = media_codecs.add_copied_stream(out, a_in.streams.audio[0])
        a1 = media_codecs.add_copied_stream(out, a_in.streams.audio[1])
        for i in range(12):
            vf = av.VideoFrame.from_ndarray(np.full((64, 64, 3), 80, np.uint8), format="rgb24")
            vf.pts = i
            for pkt in v.encode(vf):
                out.mux(pkt)
        for pkt in v.encode():
            out.mux(pkt)
        in0, in1 = a_in.streams.audio[0], a_in.streams.audio[1]
        for pkt in a_in.demux(in0, in1):
            if pkt.dts is not None:
                pkt.stream = a0 if pkt.stream.index == in0.index else a1
                out.mux(pkt)

    mixed_system = _WindowsSystem(extra_flac=True)
    mixed_out = tmp_path / "win_hevc10_mixed_out.mp4"
    run_video_job(
        VideoJobConfig(
            video_path=str(mixed_source),
            model_path="",
            output_video_path=str(mixed_out),
            model_info=None,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=0,
            safe_memory=False,
            output_scale=1,
            container="mp4",
            video_codec="hevc",
            video_bit_depth=10,
            audio_denoise=False,
            external_ffmpeg=MediaBridge(system=mixed_system),
            temporary_directory=str(tmp_path),
        ),
        _IdentityEngine(),
        threading.Event(),
    )
    assert mixed_system.convert_audio_calls == [False]
    assert len(mixed_system.mux_calls) == 1
    assert len(mixed_system.mux_calls[0]["tracks"]) == 1
    expected_second = "aac" if media_codecs.encoder_available("aac") else "opus"
    assert _audio_codec_names(mixed_out) == ["aac", expected_second]
    assert _audio_packet_bytes(mixed_out, 0) == _audio_packet_bytes(mixed_source, 0)


def test_t26_windows_media_helper_negotiates_multichannel_aac_bitrate():
    """Windows Media Foundation's 5.1 AAC encoder requires >= 320 kbps (40000..72000 B/s);
    verify AudioFeed negotiates supported_aac_bytes_per_second and probe_aac sets 0x3F mask."""
    cpp = (
        Path(__file__).resolve().parents[1] / "packaging/windows/media-helper/src/main.cpp"
    ).read_text(encoding="utf-8")
    assert "supported_aac_bytes_per_second(aac_bitrate, reader_.rate, reader_.channels" in cpp
    assert "{40000u, 48000u, 56000u, 64000u, 72000u}" in cpp
    assert "WavWriter pcm(wav.utf8(), rate, channels, channels == 6 ? 0x3Fu : 0u);" in cpp
