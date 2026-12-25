"""Sound and captions on the system-codec helper routes (lane 499: T23, T26, WP-25b).

The helper encodes the picture and takes the sound as PCM WAV; captions and copied sound
are added by LocalSR's own remux afterwards. These tests drive that Python side with a
stand-in helper, so they run anywhere; ``test_system_codecs.py`` runs the real macOS
helper and ``test_windows_media_helper_protocol.py`` the real Windows one.
"""

from __future__ import annotations

import io
import struct
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest
from test_video_delivery import (
    _decode_audio_mapping,
    _write_flac_audio_mkv,
    _write_surround_audio_mkv,
    caption_cues,
    make_mov_text_mp4,
)

from localsr.core.system_codecs import SystemCodecs, downmix_note

SRT = (
    b"1\n00:00:00,200 --> 00:00:00,600\n<i>First</i> cue\n\n"
    b"2\n00:00:00,700 --> 00:00:01,000\nSecond\nline\n"
)
ASS = b"""[Script Info]
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.20,0:00:00.60,Default,,0,0,0,,{\\i1}First{\\i0} cue
Dialogue: 0,0:00:00.70,0:00:01.00,Default,,0,0,0,,Second\\Nline
"""
CUES = [(0.2, "First cue"), (0.7, "Second\nline")]


def write_picture(path: Path, *, seconds: float = 1.2, audio_language: str | None = None) -> Path:
    """A small real video (MPEG-4 Part 2) where the helper would have written its picture,
    with an optional mono FLAC track standing in for the helper's AAC."""
    fps = 25
    with av.open(str(path), "w", format="mov" if path.suffix == ".mov" else "mp4") as output:
        video = output.add_stream("mpeg4", rate=fps)
        video.width = video.height = 64
        video.pix_fmt = "yuv420p"
        audio = None
        if audio_language is not None:
            audio = output.add_stream("alac" if path.suffix == ".mov" else "flac", rate=48000)
            audio.layout = "mono"
        for index in range(int(seconds * fps)):
            frame = av.VideoFrame.from_ndarray(
                np.full((64, 64, 3), index * 4 % 250, np.uint8), format="rgb24"
            )
            frame.pts = index
            for packet in video.encode(frame):
                output.mux(packet)
        for packet in video.encode():
            output.mux(packet)
        if audio is not None:
            samples = np.zeros((1, int(seconds * 48000)), np.int16)
            for start in range(0, samples.shape[1], 4096):
                chunk = av.AudioFrame.from_ndarray(
                    samples[:, start : start + 4096], format="s16", layout="mono"
                )
                chunk.sample_rate = 48000
                chunk.pts = start
                for packet in audio.encode(chunk):
                    output.mux(packet)
            for packet in audio.encode():
                output.mux(packet)
    return path


def write_source(
    path: Path,
    *,
    subtitles: str | None = None,
    surround: str | None = None,
    language: str = "deu",
) -> Path:
    """A VP9 Matroska source with optional captions (srt, ass, pgs or dvb) and an
    optional 5.1 track (ac3, flac)."""
    fps = 25
    caption_input = None
    if subtitles in {"srt", "ass"}:
        caption_input = av.open(io.BytesIO(SRT if subtitles == "srt" else ASS), format=subtitles)
    with av.open(str(path), "w", format="matroska") as output:
        video = output.add_stream("libvpx-vp9", rate=fps)
        video.width = video.height = 64
        video.pix_fmt = "yuv420p"
        caption = None
        if caption_input is not None:
            caption = output.add_stream_from_template(caption_input.streams.subtitles[0])
        elif subtitles == "pgs":
            caption = output.add_mux_stream("hdmv_pgs_subtitle", time_base=Fraction(1, 1000))
        elif subtitles == "dvb":
            caption = output.add_stream("dvbsub")
            caption.time_base = Fraction(1, 1000)
            caption.codec_context.time_base = Fraction(1, 1000)
            caption.codec_context.open()
        if caption is not None:
            caption.metadata["language"] = language
            caption.metadata["title"] = "Captions"
        sound = None
        if surround is not None:
            sound = output.add_stream(surround, rate=48000)
            sound.layout = "5.1(side)" if surround == "ac3" else "5.1"
            sound.metadata["language"] = "fra"
        for index in range(30):
            frame = av.VideoFrame.from_ndarray(
                np.full((64, 64, 3), index * 8 % 250, np.uint8), format="rgb24"
            )
            frame.pts = index
            for packet in video.encode(frame):
                output.mux(packet)
        for packet in video.encode():
            output.mux(packet)
        if sound is not None:
            frame_size = sound.codec_context.frame_size or 1536
            tone = (np.sin(np.arange(48000) * 2 * np.pi * 440 / 48000) * 8000).astype(np.int16)
            fmt = sound.codec_context.format.name
            for start in range(0, 48000 - frame_size + 1, frame_size):
                block = np.repeat(tone[None, start : start + frame_size], 6, axis=0)
                if fmt == "fltp":
                    chunk = av.AudioFrame.from_ndarray(
                        block.astype(np.float32) / 32768, format="fltp", layout=sound.layout.name
                    )
                else:
                    chunk = av.AudioFrame.from_ndarray(
                        block.T.reshape(1, -1).copy(), format="s16", layout=sound.layout.name
                    )
                chunk.sample_rate = 48000
                chunk.pts = start
                for packet in sound.encode(chunk):
                    output.mux(packet)
            for packet in sound.encode():
                output.mux(packet)
        if caption_input is not None:
            for packet in caption_input.demux(caption_input.streams.subtitles[0]):
                if packet.dts is None and packet.pts is None:
                    continue
                packet.stream = caption
                output.mux(packet)
            caption_input.close()
        elif subtitles == "pgs":
            # A presentation composition segment with no objects, then the end segment.
            packet = av.Packet(
                bytes([0x16, 0, 11, 0, 64, 0, 64, 0x10, 0, 0, 0x80, 0, 0, 0, 0x80, 0, 0])
            )
            packet.stream = caption
            packet.pts = packet.dts = 200
            packet.duration = 400
            packet.time_base = Fraction(1, 1000)
            output.mux(packet)
        elif subtitles == "dvb":
            packet = av.Packet(b"\x20\x00\x0f\x80\x00\x01\x00\x00\xff")
            packet.stream = caption
            packet.pts = packet.dts = 200
            packet.duration = 400
            packet.time_base = Fraction(1, 1000)
            output.mux(packet)
    return path


def caption_texts(path: Path) -> tuple[str, list[tuple[float, str]], dict]:
    with av.open(str(path)) as container:
        stream = container.streams.subtitles[0]
        name, metadata = stream.codec_context.name, dict(stream.metadata)
        cues = []
        for packet in container.demux(stream):
            if packet.pts is None or not packet.size:
                continue
            for item in packet.decode():
                text = getattr(item, "dialogue", b"").decode()
                if text:
                    cues.append((round(float(packet.pts * packet.time_base), 2), text))
    return name, cues, metadata


class FakeHelper(SystemCodecs):
    """The macOS helper's Python face: ``mux_soundtracks`` writes the picture with a
    stand-in track for the WAVs it gets; the AAC encoder takes 1, 2, 6 or 8 channels."""

    def can_encode_audio(self, sample_rate: int, channels: int = 2) -> bool:
        return channels in (1, 2, 6, 8)

    def mux_soundtracks(self, video, wavs, output, *, container, cancel_event):
        self.muxed.append([wav_format(wav) for wav in wavs])
        temporary = output.with_suffix(f".tmp{output.suffix}")
        write_picture(temporary, audio_language="und")
        temporary.replace(output)


def fake_helper() -> FakeHelper:
    helper = FakeHelper("/nonexistent-fake", 5)
    object.__setattr__(helper, "muxed", [])
    return helper


def helper_taking(channels: tuple[int, ...], *, label: str = "macOS", version: int = 5):
    class Helper(SystemCodecs):
        def can_encode_audio(self, sample_rate: int, count: int = 2) -> bool:
            return count in channels

    return Helper(f"/nonexistent-{label}-{version}", version, label=label)


def add_soundtrack(tmp_path, source, container, helper=None, **options):
    from localsr.core.video_io import _MasterSoundtrack

    picture = write_picture(tmp_path / f"picture.{container}")
    destination = tmp_path / f"out.{container}"
    notes, warnings = [], []
    helper = helper or fake_helper()
    added = _MasterSoundtrack(
        audio_source=str(source),
        subtitle_source=None,
        copy_audio=False,
        reencode_audio=False,
        source_start_seconds=0.0,
        warning_callback=warnings.append,
        note_callback=notes.append,
    ).add_to(
        helper,
        picture,
        destination,
        schedule=[(0, 40), (1160, 40)],
        start_seconds=options.get("start_seconds", 0.0),
        container_format=container,
        cancel_event=None,
        temporary_directory=str(tmp_path),
    )
    return added, destination, notes, warnings, helper


# T23: captions on the native picture route.


@pytest.mark.parametrize(
    ("subtitles", "container"), [("srt", "mp4"), ("srt", "mov"), ("ass", "mp4"), ("ass", "mov")]
)
def test_native_picture_route_keeps_text_captions_as_mp4_timed_text(tmp_path, subtitles, container):
    source = write_source(tmp_path / "source.mkv", subtitles=subtitles)
    added, destination, notes, warnings, _ = add_soundtrack(tmp_path, source, container)
    assert added
    name, cues, metadata = caption_texts(destination)
    assert name == "mov_text"
    assert cues == CUES
    assert (
        metadata.get("language") == "deu"
        and metadata.get("title", metadata.get("name")) == "Captions"
    )
    assert notes == warnings == []


def test_native_picture_route_takes_captions_from_a_separate_file(tmp_path):
    # The sound comes from one file (cleaned audio) and the captions from the source.
    from localsr.core.video_io import _MasterSoundtrack

    audio = tmp_path / "audio.mkv"
    _write_flac_audio_mkv(audio, tracks=1)
    captions = write_source(tmp_path / "captions.mkv", subtitles="srt")
    destination = tmp_path / "out.mov"
    notes: list[str] = []
    helper = fake_helper()
    assert _MasterSoundtrack(
        audio_source=str(audio),
        subtitle_source=str(captions),
        copy_audio=False,
        reencode_audio=True,
        source_start_seconds=0.0,
        warning_callback=notes.append,
        note_callback=notes.append,
    ).add_to(
        helper,
        write_picture(tmp_path / "picture.mov"),
        destination,
        schedule=[(0, 40), (1160, 40)],
        start_seconds=0.0,
        container_format="mov",
        cancel_event=None,
        temporary_directory=str(tmp_path),
    )
    assert len(helper.muxed) == 1
    name, cues, metadata = caption_texts(destination)
    assert (name, cues, metadata.get("language")) == ("mov_text", CUES, "deu")
    with av.open(str(destination)) as result:
        assert len(result.streams.audio) == 1
    assert notes == []


def test_native_picture_route_copies_mp4_timed_text(tmp_path):
    # Bug hunt V15 named MKV for an MP4 export; now the captions are simply kept.
    source = make_mov_text_mp4(tmp_path / "captions.mp4")
    added, destination, notes, warnings, _ = add_soundtrack(tmp_path, source, "mp4")
    assert added
    # The picture is 1.2 s long: the second cue (1.6 s) lies after it.
    assert caption_cues(destination) == [(1.0, "first")]
    assert notes == warnings == []


def test_converted_timed_text_has_the_sample_description_apple_players_need(tmp_path):
    # Without the tx3g display flags, style record and font table AVFoundation drops the
    # whole caption track (checked with AVURLAsset on macOS 27); FFmpeg reads it either way.
    source = write_source(tmp_path / "source.mkv", subtitles="srt")
    _, destination, _, _, _ = add_soundtrack(tmp_path, source, "mp4")
    with av.open(str(destination)) as container:
        extradata = container.streams.subtitles[0].codec_context.extradata or b""
    assert len(extradata) >= 38 and b"ftab" in extradata


@pytest.mark.parametrize("subtitles", ["pgs", "dvb"])
def test_native_picture_route_names_bitmap_captions_mp4_cannot_hold(tmp_path, subtitles):
    source = write_source(tmp_path / "source.mkv", subtitles=subtitles)
    added, destination, notes, warnings, _ = add_soundtrack(tmp_path, source, "mp4")
    # Without sound or captions to add, the export keeps the helper's picture as it is.
    assert not added and not destination.exists()
    assert notes == warnings == ["Bitmap subtitles cannot be stored in MP4 and were omitted."]


def test_master_route_keeps_captions_after_the_helper_encodes(tmp_path, monkeypatch):
    from localsr.core import media_bridge
    from localsr.core.media_bridge import MediaBridge

    master = write_source(tmp_path / "master.mkv", subtitles="srt")
    received: list[dict] = []

    class MasterHelper(SystemCodecs):
        def transcode_output(self, source, destination, **kwargs):
            received.append(kwargs)
            write_picture(Path(destination), audio_language="und")

    helper = MasterHelper("/nonexistent", 5)
    monkeypatch.setattr(MediaBridge, "export_provider", lambda self, *a, **k: helper)
    destination = tmp_path / "out.mp4"
    notes: list[str] = []
    media_bridge.transcode_output(
        MediaBridge(system=helper),
        master,
        destination,
        video_codec="hevc",
        container="mp4",
        crf=20,
        note_callback=notes.append,
    )
    name, cues, metadata = caption_texts(destination)
    assert name == "mov_text" and cues == CUES and metadata.get("language") == "deu"
    with av.open(str(destination)) as result:
        assert len(result.streams.audio) == 1  # the helper's soundtrack stays
    assert notes == []


# T26: surround on the helper routes.


def wav_format(path: Path) -> tuple[int, int, int]:
    """(format tag, channels, channel mask) of a WAV file's fmt chunk."""
    data = path.read_bytes()
    offset = 12
    while offset < len(data):
        kind, size = (
            data[offset : offset + 4],
            struct.unpack("<I", data[offset + 4 : offset + 8])[0],
        )
        if kind == b"fmt ":
            tag, channels = struct.unpack("<HH", data[offset + 8 : offset + 12])
            mask = struct.unpack("<I", data[offset + 28 : offset + 32])[0] if size >= 40 else 0
            return tag, channels, mask
        offset += 8 + size + (size & 1)
    raise AssertionError("no fmt chunk")


@pytest.mark.parametrize(
    ("layout", "expected", "mask"),
    [("5.1", "5.1", 0x3F), ("5.1(side)", "5.1", 0x3F), ("7.1", "7.1", 0x63F)],
)
def test_helper_wav_keeps_surround_the_helper_can_encode(tmp_path, layout, expected, mask):
    source = tmp_path / "surround.mkv"
    names, impulses = _write_surround_audio_mkv(source, layout)
    helper = helper_taking((1, 2, 6, 8))
    wav = helper.source_audio(source, tmp_path / "audio.wav", None)
    assert wav_format(wav) == (0xFFFE, len(av.AudioLayout(expected).channels), mask)
    _, decoded_layout, _, mapping = _decode_audio_mapping(wav, names, impulses)
    assert decoded_layout == expected
    side_to_back = {"SL": "BL", "SR": "BR"} if layout == "5.1(side)" else {}
    assert mapping == {name: [side_to_back.get(name, name)] for name in names}
    assert downmix_note(source, helper) is None


def test_windows_helper_gets_7_1_as_5_1_with_a_note(tmp_path):
    # Windows' AAC encoder takes 1, 2 or 6 channels (canencode, main.cpp).
    source = tmp_path / "surround.mkv"
    _write_surround_audio_mkv(source, "7.1")
    helper = helper_taking((1, 2, 6), label="Windows", version=2)
    wav = helper.source_audio(source, tmp_path / "audio.wav", None)
    assert wav_format(wav) == (0xFFFE, 6, 0x3F)
    assert downmix_note(source, helper) == (
        "The 8-channel audio was mixed down to 5.1 on this export route."
    )


def test_an_old_mac_helper_still_gets_stereo(tmp_path):
    source = tmp_path / "surround.mkv"
    _write_surround_audio_mkv(source, "5.1")
    helper = SystemCodecs("/nonexistent", 4)
    wav = helper.source_audio(source, tmp_path / "audio.wav", None)
    assert wav_format(wav)[1] == 2
    assert downmix_note(source, helper) == (
        "The 6-channel audio was mixed down to stereo on this export route."
    )


def test_mono_goes_to_a_helper_that_refuses_mono_as_stereo(tmp_path):
    # PA-19: a Windows AAC encoder that refuses 44.1 kHz mono still takes it as two
    # channels, instead of the export falling back to FLAC.
    from test_system_codecs import make_tone

    source = make_tone(tmp_path / "mono.mkv")
    helper = helper_taking((2,), label="Windows", version=2)
    wav = helper.source_audio(source, tmp_path / "audio.wav", None)
    assert wav_format(wav)[:2] == (1, 2)


def test_old_mac_helper_is_not_asked_about_surround(monkeypatch):
    asked = []

    def run(self, arguments, *, timeout):
        asked.append(arguments)
        return {"aac": True}

    monkeypatch.setattr(SystemCodecs, "_run", run)
    assert not SystemCodecs("/nonexistent-old", 4).can_encode_audio(48000, 6)
    assert asked == []
    assert SystemCodecs("/nonexistent-new", 5).can_encode_audio(48000, 6)
    assert asked[-1][-1] == "6"


@pytest.mark.parametrize("codec", ["ac3", "aac"])
def test_native_picture_route_copies_compressed_surround(tmp_path, codec):
    source = write_source(tmp_path / "source.mkv", surround=codec, subtitles="srt")
    added, destination, notes, warnings, helper = add_soundtrack(tmp_path, source, "mp4")
    assert added and helper.muxed == []  # the helper re-encodes nothing
    with av.open(str(destination)) as result, av.open(str(source)) as original:
        audio = result.streams.audio[0]
        assert audio.codec_context.name == codec and audio.codec_context.channels == 6
        assert audio.metadata.get("language") == "fra"
        copied = [bytes(p) for p in result.demux(audio) if p.size]
        assert copied and set(copied) <= {
            bytes(p) for p in original.demux(original.streams.audio[0])
        }
        assert result.streams.subtitles[0].codec_context.name == "mov_text"
    assert notes == warnings == []


def test_native_picture_route_hands_decoded_surround_to_the_helper(tmp_path):
    source = tmp_path / "surround.mkv"
    _write_surround_audio_mkv(source, "5.1")
    added, destination, notes, _, helper = add_soundtrack(tmp_path, source, "mov")
    assert added and len(helper.muxed) == 1
    assert helper.muxed[0][0][1] == 6
    assert notes == []


def test_helper_tracks_get_the_source_language(tmp_path):
    # PA-30: the helper writes its AAC tracks as "und"; the source's language is kept.
    source = tmp_path / "tone.mkv"
    from test_system_codecs import make_tone

    make_tone(source)
    with av.open(str(source)) as original, av.open(str(tmp_path / "tagged.mkv"), "w") as tagged:
        stream = tagged.add_stream_from_template(original.streams.audio[0])
        stream.metadata["language"] = "ita"
        for packet in original.demux(original.streams.audio[0]):
            if packet.dts is not None:
                packet.stream = stream
                tagged.mux(packet)
    added, destination, _, _, _ = add_soundtrack(tmp_path, tmp_path / "tagged.mkv", "mp4")
    with av.open(str(destination)) as result:
        assert result.streams.audio[0].metadata.get("language") == "ita"


def test_mp4_track_languages_are_patched_in_place(tmp_path):
    from localsr.core.mp4_language import set_audio_languages

    for suffix in ("mp4", "mov"):
        path = write_picture(tmp_path / f"p.{suffix}", audio_language="und")
        size = path.stat().st_size
        assert set_audio_languages(path, ["eng"]) == 1
        assert path.stat().st_size == size
        with av.open(str(path)) as result:
            assert result.streams.audio[0].metadata.get("language") == "eng"
        assert set_audio_languages(path, [None]) == 0
