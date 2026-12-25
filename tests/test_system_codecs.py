"""The system-codec route: macOS decodes and encodes H.264/HEVC/AAC through localsr-media."""

from __future__ import annotations

import shutil
import struct
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest
from test_hdr import make_hdr
from test_video_timing import make_vfr, run_standard, timestamps

from localsr.core import media_bridge, system_codecs
from localsr.core.external_ffmpeg import ExternalFFmpegError
from localsr.core.media_bridge import MediaBridge, decodable_source, load_media_bridge
from localsr.core.media_codecs import audio_copy_allowed, muxer_format, validate_output
from localsr.core.system_codecs import (
    FRAME_HEADER,
    STREAM_TAG,
    SystemCodecs,
    SystemCodecsError,
    frame_from_payload,
    payload_from_frame,
    rotate_planar,
)
from localsr.core.video_io import (
    decode_timed_frames,
    encode_video,
    probe_video,
    probe_video_preview,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def helper() -> SystemCodecs:
    """The real helper, built on demand; the tests need macOS and its Swift compiler."""
    if sys.platform != "darwin":
        pytest.skip("the system-codec helper exists on macOS only")
    if shutil.which("swiftc") is None:
        pytest.skip("needs swiftc to build localsr-media")
    sys.path.insert(0, str(ROOT / "scripts"))
    from build_media_helper import build

    build()
    found = system_codecs.detect_system_codecs(refresh=True)
    assert found is not None, "localsr-media was built but did not identify itself"
    return found


@pytest.fixture
def bridge(helper) -> MediaBridge:
    return MediaBridge(system=helper)


def encoder_or_skip(error: SystemCodecsError) -> None:
    if "cannot encode" in str(error):
        pytest.skip(f"this Mac has no usable encoder: {error}")
    raise error


def source_frames(path: Path):
    return [frame for frame in decode_timed_frames(str(path))]


def clean_runtime_only(codec: str) -> None:
    """The conversion route exists for the licensing-clean runtime, not PyPI's PyAV."""
    if codec in av.codecs_available:
        pytest.skip(
            f"PyPI's PyAV decodes {codec} itself; run packaging/ffmpeg/install_media_runtime.py"
        )


def test_payloads_pack_and_unpack_rows_including_odd_sizes():
    rgb = np.random.default_rng(1).integers(0, 255, (33, 35, 3), dtype=np.uint8)
    frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
    payload = payload_from_frame(frame, "nv12")
    assert len(payload) == 35 * 33 + 36 * 17
    rebuilt = frame_from_payload(payload, 35, 33, "nv12")
    assert rebuilt.format.name == "nv12" and (rebuilt.width, rebuilt.height) == (35, 33)
    assert payload_from_frame(rebuilt, "nv12") == payload
    ten_bit = frame.reformat(format="yuv420p10le")
    payload = payload_from_frame(ten_bit, "p010le")
    assert len(payload) == (35 * 33 + 36 * 17) * 2
    back = frame_from_payload(payload, 35, 33, "p010le")
    assert payload_from_frame(back, "p010le") == payload
    with pytest.raises(SystemCodecsError, match="expected"):
        frame_from_payload(payload[:-1], 35, 33, "p010le")


def test_rotation_matches_the_display_matrix_rule():
    rgb = np.zeros((8, 12, 3), dtype=np.uint8)
    rgb[:4, :6] = 200
    frame = av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(format="yuv420p")
    rotated = rotate_planar(frame, 1, False)
    assert (rotated.width, rotated.height) == (8, 12)
    luma = rotated.to_ndarray()[:12]
    assert luma[8:, :4].mean() > 150 and luma[:8, 4:].mean() < 40
    mirrored = rotate_planar(frame, 0, True)
    assert mirrored.to_ndarray()[:8][:4, 6:].mean() > 150
    assert rotate_planar(frame, 0, False) is frame


def test_quality_scale_and_encoder_names():
    assert system_codecs._quality(0) == 1.0
    assert 0.6 < system_codecs._quality(18) < 0.75
    assert system_codecs._quality(51) == pytest.approx(0.1)
    helper = SystemCodecs("/nonexistent", 1)
    assert helper.encoder_for("h264") == "h264_videotoolbox"
    assert helper.encoder_for("hevc", hdr=True) == "hevc_videotoolbox"
    with pytest.raises(SystemCodecsError, match="MP4"):
        helper.encoder_for("h264", container="mkv")
    with pytest.raises(SystemCodecsError, match="HEVC"):
        helper.encoder_for("h264", hdr=True)


def test_bridge_prefers_the_system_and_falls_back_to_the_user(monkeypatch, tmp_path):
    calls = []

    class FakeSystem(SystemCodecs):
        def readable(self, path, *, audio_only=False):
            calls.append(("readable", Path(path).name, audio_only))
            return Path(path).name.startswith("phone")

    class FakeFFmpeg:
        path = "/usr/bin/ffmpeg"
        version = "7"

        def encoder_for(self, codec, *, hdr=False):
            return "libx264"

    system = FakeSystem("/fake", 1)
    both = MediaBridge(system=system, user=FakeFFmpeg())  # type: ignore[arg-type]
    assert both.source_provider(str(tmp_path / "phone.mp4")) is system
    assert isinstance(both.source_provider(str(tmp_path / "old.wmv")), FakeFFmpeg)
    assert both.export_provider("h264", container="mp4") is system
    assert isinstance(both.export_provider("h264", container="mkv"), FakeFFmpeg)
    assert both.converter_label(str(tmp_path / "phone.mp4")) == "macOS"
    assert both.converter_label(str(tmp_path / "old.wmv")) == "your FFmpeg"
    alone = MediaBridge(system=system)
    with pytest.raises(media_bridge.ExternalFFmpegError, match="MP4"):
        alone.export_provider("hevc", container="mkv")
    assert alone.source_provider(str(tmp_path / "old.wmv")) is None
    assert "macOS" in media_bridge.undecodable_message(alone)
    with pytest.raises(ValueError, match="MP4"):
        media_bridge.validate_export(alone, "hevc", "mkv")
    media_bridge.validate_export(alone, "av1", "mkv")
    with pytest.raises(ValueError, match="FFmpeg installed on this computer"):
        media_bridge.validate_export(None, "h264", "mp4")


def test_capabilities_and_bridge_loading(monkeypatch):
    fake = SystemCodecs("/fake", 1)
    monkeypatch.setattr(media_bridge, "detect_system_codecs", lambda: fake)
    monkeypatch.setattr(media_bridge, "implicit_user_ffmpeg", lambda: None)
    report = media_bridge.media_capabilities()
    assert report["system_codecs"]["label"] == "macOS"
    assert "h264" in report["system_codecs"]["encode"]
    assert report["external_ffmpeg"]["detected"] == []
    loaded = load_media_bridge(None)
    assert loaded is not None and loaded.system is fake and loaded.user is None
    monkeypatch.setattr(media_bridge, "detect_system_codecs", lambda: None)
    assert load_media_bridge(None) is None


def test_helper_identifies_itself(helper):
    result = subprocess.run([helper.path, "version"], capture_output=True, text=True, check=True)
    assert f'"stream":"{STREAM_TAG}"'.replace("/", "\\/") in result.stdout.replace(" ", "")
    assert helper.name == "macOS system codecs"


def test_macos_helper_probes_actual_video_encoder(helper):
    assert helper.version >= 3
    assert helper.can_encode("h264", 320, 240, fps=30)
    assert helper.can_encode("hevc", 320, 240, fps=30)
    assert not helper.can_encode("h264", 0, 0, fps=30)


@pytest.mark.parametrize(
    ("codec", "container", "profile", "pixel_format"),
    [
        ("hevc", "mp4", "Main 10", "yuv420p10le"),
        ("prores_hq", "mov", "HQ", "yuv422p10le"),
    ],
)
def test_system_sdr_10bit_profiles_and_tags(
    tmp_path, bridge, codec, container, profile, pixel_format
):
    from test_video_delivery import assert_main10_or_prores, gradient

    if codec == "prores_hq" and not bridge.system.can_encode(codec, 64, 64, fps=24):
        # A virtual machine has no ProRes encoder, or refuses small frames; the helper
        # accepts every size from 16 x 16 up on a real Mac (probed on an M1 Pro, macOS 27).
        pytest.skip("this Mac (a virtual machine, perhaps) cannot encode Apple ProRes at 64x64")
    path = tmp_path / f"system.{container}"
    encode_video(
        [gradient()] * 2,
        str(path),
        fps=24,
        width=64,
        height=64,
        video_codec=codec,
        video_bit_depth=10,
        container_format=container,
        external_ffmpeg=bridge,
    )
    assert_main10_or_prores(path, profile, pixel_format)


def test_h264_round_trip_keeps_timing_pixels_and_audio(tmp_path, bridge):
    source = make_vfr(tmp_path / "source.mp4")
    frames = source_frames(source)
    exported = tmp_path / "phone.mp4"
    stages = []
    try:
        encode_video(
            iter(frames),
            str(exported),
            fps=25,
            width=48,
            height=32,
            video_codec="h264",
            container_format="mp4",
            crf=4,
            external_ffmpeg=bridge,
            stage_callback=stages.append,
        )
    except Exception as error:  # noqa: BLE001
        if isinstance(error.__cause__, SystemCodecsError):
            encoder_or_skip(error.__cause__)
        raise
    assert stages == ["external_encode"]
    info = bridge.system.probe(str(exported))
    assert info["video"]["codec"] == "avc1" and info["video"]["decodable"]
    assert bridge.system.readable(str(exported))

    # The bundled runtime cannot open it; the system codecs can.
    clean_runtime_only("h264")
    with pytest.raises(media_bridge.UndecodableVideoError, match="patent-licensed"):
        probe_video_preview(str(exported))
    probe, jpeg = probe_video_preview(str(exported), external_ffmpeg=bridge)
    assert (probe.width, probe.height, probe.codec) == (48, 32, "external")
    assert probe.frame_count == len(frames) and jpeg.startswith(b"\xff\xd8")

    with decodable_source(str(exported), ffmpeg=bridge, temporary_directory=str(tmp_path)) as (
        frame_path,
        audio_path,
    ):
        assert frame_path == audio_path and frame_path.endswith("source.mkv")
        with av.open(frame_path) as intermediate:
            assert intermediate.streams.video[0].codec_context.name == "ffv1"
            assert not intermediate.streams.audio
        back = source_frames(Path(frame_path))
        assert [float(f.timestamp) for f in back] == pytest.approx(timestamps(source), abs=0.002)
        for original, decoded in zip(frames, back, strict=True):
            assert np.abs(original.rgb.astype(int) - decoded.rgb.astype(int)).mean() < 12
    assert not list(tmp_path.glob("localsr-media-*"))


def test_whole_clips_stream_straight_into_the_system_encoder(tmp_path, bridge):
    source = make_vfr(tmp_path / "source.mp4")
    frames = source_frames(source)
    make_tone(tmp_path / "tone.mkv")
    exported = tmp_path / "streamed.mp4"
    stages = []
    try:
        encode_video(
            iter(frames),
            str(exported),
            fps=25,
            width=48,
            height=32,
            video_codec="h264",
            container_format="mp4",
            crf=4,
            audio_source=str(tmp_path / "tone.mkv"),
            external_ffmpeg=bridge,
            stage_callback=stages.append,
            stream_to_system=True,
        )
    except SystemCodecsError as error:
        encoder_or_skip(error)
    # No lossless master and no separate encoding stage: frames went straight in.
    assert stages == []
    info = bridge.system.probe(str(exported))
    assert info["video"]["codec"] == "avc1" and info["audio"]["codec"] == "aac"
    with decodable_source(str(exported), ffmpeg=bridge, temporary_directory=str(tmp_path)) as (
        frame_path,
        _audio_path,
    ):
        back = source_frames(Path(frame_path))
        assert [float(f.timestamp) for f in back] == pytest.approx(timestamps(source), abs=0.002)
        for original, decoded in zip(frames, back, strict=True):
            assert np.abs(original.rgb.astype(int) - decoded.rgb.astype(int)).mean() < 12
    assert not list(tmp_path.glob("localsr-media-*"))
    assert not list(tmp_path.glob("*.external*"))


def test_aac_audio_travels_through_the_system_codecs(tmp_path, bridge):
    source = make_vfr(tmp_path / "source.mp4")
    frames = source_frames(source)
    make_tone(tmp_path / "tone.mkv")
    exported = tmp_path / "with-audio.mp4"
    try:
        encode_video(
            iter(frames),
            str(exported),
            fps=25,
            width=48,
            height=32,
            video_codec="h264",
            container_format="mp4",
            audio_source=str(tmp_path / "tone.mkv"),
            external_ffmpeg=bridge,
        )
    except Exception as error:  # noqa: BLE001
        if isinstance(error.__cause__, SystemCodecsError):
            encoder_or_skip(error.__cause__)
        raise
    info = bridge.system.probe(str(exported))
    assert info["audio"]["codec"] == "aac" and info["audio"]["channels"] == 1
    clean_runtime_only("aac")
    with decodable_source(str(exported), ffmpeg=bridge, temporary_directory=str(tmp_path)) as (
        frame_path,
        audio_path,
    ):
        with av.open(audio_path) as intermediate:
            audio = intermediate.streams.audio[0]
            assert audio.codec_context.name == "flac" and audio.rate == 48000
            samples = sum(frame.samples for frame in intermediate.decode(audio))
        # Two seconds of tone under 2.28 seconds of video.
        assert 1.8 * 48000 < samples <= 2.4 * 48000
    output = tmp_path / "enhanced.mp4"
    run_video = run_standard(
        exported, output, external_ffmpeg=bridge, temporary_directory=str(tmp_path)
    )
    assert run_video.frames_processed == len(frames)
    with av.open(str(output)) as result:
        assert result.streams.video[0].codec_context.name == "libdav1d"
        assert result.streams.audio[0].codec_context.name == "flac"


def make_tone(path: Path) -> Path:
    """A two-second 440 Hz mono track in a lossless container the runtime can read."""
    with av.open(str(path), "w", format="matroska") as container:
        stream = container.add_stream("flac", rate=48000)
        stream.codec_context.layout = "mono"
        samples = (np.sin(np.arange(96000) * 2 * np.pi * 440 / 48000) * 12000).astype(np.int16)
        for start in range(0, len(samples), 4096):
            frame = av.AudioFrame.from_ndarray(
                samples[None, start : start + 4096], format="s16", layout="mono"
            )
            frame.sample_rate = 48000
            frame.pts = start
            frame.time_base = Fraction(1, 48000)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def test_rotated_recordings_come_out_in_display_orientation(tmp_path, bridge):
    source = make_vfr(tmp_path / "source.mp4")
    frames = source_frames(source)
    rotated = tmp_path / "portrait.mp4"
    stream = [payload_from_frame(frame_for(frame), "nv12") for frame in frames]
    header = {
        "stream": STREAM_TAG,
        "width": 48,
        "height": 32,
        "format": "nv12",
        "timescale": 1000,
        "full_range": False,
        "color": {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"},
        "fps": 25.0,
    }
    import json

    payload = json.dumps(header).encode() + b"\n"
    for frame, packed in zip(frames, stream, strict=True):
        payload += FRAME_HEADER.pack(int(frame.timestamp * 1000), 0, len(packed)) + packed
    result = subprocess.run(
        [
            bridge.system.path,
            "encode",
            "--output",
            str(rotated),
            "--codec",
            "h264",
            "--rotation",
            "90",
        ],
        input=payload,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0 and b"cannot encode" in result.stderr:
        pytest.skip(result.stderr.decode())
    assert result.returncode == 0, result.stderr.decode()
    info = bridge.system.probe(str(rotated))
    assert info["video"]["rotation"] == 90 and info["video"]["transform"] == [0, 1, -1, 0]

    probe = probe_video(str(rotated), bridge, str(tmp_path))
    assert (probe.width, probe.height) == (32, 48)
    with decodable_source(str(rotated), ffmpeg=bridge, temporary_directory=str(tmp_path)) as (
        frame_path,
        _,
    ):
        decoded = source_frames(Path(frame_path))
    assert decoded[0].rgb.shape == (48, 32, 3)
    # FFmpeg's own reading of the same file agrees on the orientation.
    user = shutil.which("ffmpeg")
    if user:
        with decodable_source(
            str(rotated),
            ffmpeg=media_bridge.user_ffmpeg.load_external_ffmpeg(user),
            temporary_directory=str(tmp_path),
        ) as (reference_path, _):
            expected = source_frames(Path(reference_path))
        assert expected[0].rgb.shape == decoded[0].rgb.shape
        assert np.abs(expected[0].rgb.astype(int) - decoded[0].rgb.astype(int)).mean() < 6


def frame_for(timed) -> av.VideoFrame:
    return av.VideoFrame.from_ndarray(timed.rgb, format="rgb24")


def test_hlg_hevc_round_trip_keeps_ten_bit_tags(tmp_path, bridge):
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg to build the HLG source")
    source = make_hdr(tmp_path / "hlg.mp4", 18)
    frames = list(decode_timed_frames(str(source), hdr_mode="preserve"))
    exported = tmp_path / "hlg-hevc.mp4"
    try:
        encode_video(
            iter(frames),
            str(exported),
            fps=25,
            width=64,
            height=64,
            video_codec="hevc",
            container_format="mp4",
            hdr_format="HLG",
            external_ffmpeg=bridge,
        )
    except Exception as error:  # noqa: BLE001
        if isinstance(error.__cause__, SystemCodecsError):
            encoder_or_skip(error.__cause__)
        raise
    info = bridge.system.probe(str(exported))
    assert info["video"]["codec"] == "hvc1"
    assert info["video"]["hdr"] == "HLG" and info["video"]["bit_depth"] == 10
    assert probe_video(str(exported), bridge, str(tmp_path)).hdr_format == "HLG"
    with decodable_source(str(exported), ffmpeg=bridge, temporary_directory=str(tmp_path)) as (
        frame_path,
        _,
    ):
        with av.open(frame_path) as intermediate:
            context = intermediate.streams.video[0].codec_context
            assert context.pix_fmt == "yuv420p10le"
            assert (
                int(context.color_primaries),
                int(context.color_trc),
                int(context.colorspace),
            ) == (9, 18, 9)
        back = list(decode_timed_frames(frame_path, hdr_mode="preserve"))
    assert len(back) == len(frames)


def test_undecodable_container_reports_what_was_tried(tmp_path, bridge):
    bogus = tmp_path / "old.wmv"
    bogus.write_bytes(b"\x30\x26\xb2\x75" + bytes(2048))
    assert not bridge.system.readable(str(bogus))
    with pytest.raises(media_bridge.UndecodableVideoError, match="neither LocalSR nor macOS"):
        probe_video_preview(str(bogus), external_ffmpeg=bridge)


def test_cancellation_stops_a_conversion(tmp_path, bridge):
    import threading

    clean_runtime_only("h264")
    source = make_vfr(tmp_path / "source.mp4")
    exported = tmp_path / "phone.mp4"
    try:
        encode_video(
            iter(source_frames(source)),
            str(exported),
            fps=25,
            width=48,
            height=32,
            video_codec="h264",
            container_format="mp4",
            external_ffmpeg=bridge,
        )
    except Exception as error:  # noqa: BLE001
        if isinstance(error.__cause__, SystemCodecsError):
            encoder_or_skip(error.__cause__)
        raise
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(InterruptedError):
        with decodable_source(
            str(exported), ffmpeg=bridge, temporary_directory=str(tmp_path), cancel_event=cancelled
        ):
            pass
    assert not list(tmp_path.glob("localsr-media-*"))


def test_frame_header_layout_is_stable():
    assert FRAME_HEADER.size == 16
    assert FRAME_HEADER.pack(-5, 7, 9) == struct.pack("<qiI", -5, 7, 9)


def test_encode_frames_sends_scheduled_durations(monkeypatch, tmp_path):
    import io
    from contextlib import contextmanager
    from types import SimpleNamespace

    from localsr.core.video_io import TimedVideoFrame

    class Capture(io.BytesIO):
        def close(self):
            pass

    output = Capture()
    commands = []
    process = SimpleNamespace(stdin=output, returncode=0)

    @contextmanager
    def fake_process(self, arguments, *, stdin=False):
        commands.append(arguments)
        yield process

    monkeypatch.setattr(SystemCodecs, "_process", fake_process)
    monkeypatch.setattr(SystemCodecs, "_wait", lambda *args: None)
    rgb = np.zeros((4, 4, 3), dtype=np.uint8)
    frames = [
        TimedVideoFrame(0, rgb, Fraction(0), Fraction(1, 96), Fraction(1, 96)),
        TimedVideoFrame(1, rgb, Fraction(1, 96), Fraction(1, 24), Fraction(1, 96)),
    ]
    SystemCodecs("helper", 1).encode_frames(
        frames, tmp_path / "out.mp4", fps=96, video_codec="hevc", container="mp4", crf=18
    )
    assert "--no-reordering" in commands[0]
    data = output.getvalue().split(b"\n", 1)[1]
    pts, duration, length = FRAME_HEADER.unpack_from(data)
    assert (pts, duration) == (0, 1)
    pts, duration, _ = FRAME_HEADER.unpack_from(data, FRAME_HEADER.size + length)
    assert (pts, duration) == (1, 4)


def test_encode_frames_writes_color_tags_and_full_range_header(tmp_path, monkeypatch):
    import io
    import json
    from contextlib import contextmanager
    from types import SimpleNamespace

    from localsr.core.video_io import TimedVideoFrame

    class Capture(io.BytesIO):
        def close(self):
            pass

    output = Capture()
    process = SimpleNamespace(stdin=output, returncode=0)

    @contextmanager
    def fake_process(self, arguments, *, stdin=False):
        yield process

    monkeypatch.setattr(SystemCodecs, "_process", fake_process)
    monkeypatch.setattr(SystemCodecs, "_wait", lambda *args: None)
    rgb = np.full((16, 16, 3), [0, 255, 0], dtype=np.uint8)
    frames = [TimedVideoFrame(0, rgb, Fraction(0), Fraction(1, 30), Fraction(1, 30))]
    SystemCodecs("helper", 1).encode_frames(
        frames,
        tmp_path / "out.mp4",
        fps=30,
        video_codec="h264",
        container="mp4",
        crf=18,
        color={"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"},
        full_range=True,
    )
    header_line, payload_bytes = output.getvalue().split(b"\n", 1)
    header = json.loads(header_line.decode("utf-8"))
    assert header["full_range"] is True
    assert header["color"] == {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"}
    _, _, length = FRAME_HEADER.unpack_from(payload_bytes)
    y_plane = np.frombuffer(
        payload_bytes[FRAME_HEADER.size : FRAME_HEADER.size + 16 * 16], dtype=np.uint8
    )
    # Full-range BT.709 pure green (0,255,0) has Y ≈ 0.7152 * 255 ≈ 182 (vs BT.601 limited Y ≈ 145).
    assert int(y_plane.mean()) > 175


def test_mov_codec_validation():
    from localsr.core.media_codecs import validate_output

    for codec in ("hevc", "prores"):
        validate_output(codec, "mov")
    for codec, container in (("h264", "mov"), ("av1", "mov"), ("prores", "mp4")):
        with pytest.raises(ValueError):
            validate_output(codec, container)
    # A source whose audio only the system decodes is planned against the output container.
    assert muxer_format("mov") == "mov" and audio_copy_allowed("aac", "mov")
    helper = SystemCodecs("/nonexistent", 1)
    assert helper.encoder_for("prores", container="mov")
    with pytest.raises(SystemCodecsError):
        helper.encoder_for("prores", container="mp4")


def prores_or_skip(
    helper: SystemCodecs, width: int = 48, height: int = 32, fps: float = 25
) -> None:
    if not helper.can_encode("prores", width, height, fps=fps):
        pytest.skip(
            f"this Mac (a virtual machine, perhaps) cannot encode Apple ProRes at {width}x{height}"
        )


@pytest.mark.parametrize("codec,fourcc", [("hevc", "hvc1"), ("prores", "apcn")])
def test_mov_system_export_with_audio(tmp_path, bridge, codec, fourcc):
    if codec == "prores":
        prores_or_skip(bridge.system)
    source = make_vfr(tmp_path / "source.mp4")
    frames = source_frames(source)
    tone = tmp_path / "tone.mkv"
    make_tone(tone)
    output = tmp_path / f"{codec}.mov"
    encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=48,
        height=32,
        video_codec=codec,
        container_format="mov",
        audio_source=str(tone),
        external_ffmpeg=bridge,
        stream_to_system=True,
    )
    info = bridge.system.probe(str(output))
    assert info["video"]["codec"] == fourcc
    assert info["audio"]["codec"] == "aac"
    expected_duration = float(frames[-1].timestamp + frames[-1].duration - frames[0].timestamp)
    assert info["video"]["duration"] == pytest.approx(expected_duration, abs=0.05)
    with decodable_source(str(output), ffmpeg=bridge, temporary_directory=str(tmp_path)) as (
        frame_path,
        _,
    ):
        assert len(source_frames(Path(frame_path))) == len(frames)


def test_mov_and_prores_exports_need_the_system_codecs(monkeypatch):
    class FakeFFmpeg:
        path = "/usr/bin/ffmpeg"
        version = "7"

        def encoder_for(self, codec, *, hdr=False):
            return "libx265"

    user_only = MediaBridge(user=FakeFFmpeg())
    for codec in ("hevc", "prores"):
        with pytest.raises(ValueError, match="codecs of macOS"):
            media_bridge.validate_export(user_only, codec, "mov")
        with pytest.raises(ValueError, match="codecs of macOS"):
            media_bridge.validate_export(None, codec, "mov")
    with pytest.raises(ValueError, match="codecs of macOS"):
        media_bridge.validate_export(user_only, "prores", "mp4")
    with pytest.raises(ExternalFFmpegError, match="codecs of macOS"):
        user_only.export_provider("hevc", container="mov")
    both = MediaBridge(system=SystemCodecs("/nonexistent", 1), user=FakeFFmpeg())
    media_bridge.validate_export(both, "prores", "mov")
    media_bridge.validate_export(both, "hevc", "mov")
    assert isinstance(both.export_provider("hevc", container="mov"), SystemCodecs)
    # An FFmpeg the user installed still writes HEVC into MKV, never ProRes or MOV.
    assert both.export_provider("hevc", container="mkv") is both.user
    with pytest.raises(ValueError, match="SDR"):
        validate_output("prores", "mov", hdr=True)
    fake = SystemCodecs("/fake", 1)
    monkeypatch.setattr(media_bridge, "detect_system_codecs", lambda: fake)
    monkeypatch.setattr(media_bridge, "implicit_user_ffmpeg", lambda: None)
    report = media_bridge.media_capabilities()["system_codecs"]
    assert "prores" in report["encode"] and "mov" in report["containers"]


@pytest.mark.parametrize("available", [True, False])
def test_prores_is_offered_only_when_the_system_can_encode_it(monkeypatch, available):
    fake = SystemCodecs("/fake-prores-probe", 1)
    monkeypatch.setattr(system_codecs, "_encode_probe", {})
    monkeypatch.setattr(fake.__class__, "_run", lambda self, args, timeout: {"prores": available})
    assert fake.can_encode("prores", 48, 32) is available
    assert fake.can_encode("prores") is available
    monkeypatch.setattr(media_bridge, "detect_system_codecs", lambda: fake)
    monkeypatch.setattr(media_bridge, "implicit_user_ffmpeg", lambda: None)
    encode = media_bridge.media_capabilities()["system_codecs"]["encode"]
    assert ("prores" in encode) is available
    assert {"h264", "hevc", "aac"} <= set(encode)


def test_mov_export_through_the_lossless_master(tmp_path, bridge):
    """Odd sizes cannot stream to the encoder: the FFV1 master route writes MOV as well."""
    prores_or_skip(bridge.system)
    source = make_vfr(tmp_path / "source.mp4")
    frames = source_frames(source)
    output = tmp_path / "master.mov"
    encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=48,
        height=32,
        video_codec="prores",
        container_format="mov",
        external_ffmpeg=bridge,
        stream_to_system=False,
    )
    info = bridge.system.probe(str(output))
    assert info["video"]["codec"] == "apcn"
    assert output.read_bytes()[4:12] == b"ftypqt  "


class _SidecarSystem:
    """A stand-in helper that, like macOS, leaves a `.sb-` sibling of its output."""

    def __init__(self, fail=False):
        self.fail = fail

    def source_audio(self, *_args):
        return None

    def encode_frames(self, frames, final, **_options):
        final.write_bytes(b"video")
        final.with_name(final.name + ".sb-df5fe11b-AbCdEf").write_bytes(b"x" * 64)
        if self.fail:
            raise InterruptedError("video job cancelled")


@pytest.mark.parametrize("fail", [False, True])
def test_system_export_leaves_nothing_but_the_output(tmp_path, fail):
    from localsr.core.video_io import _system_stream_export

    keep = tmp_path / ".unrelated.sb-keep"
    keep.write_bytes(b"mine")
    destination = tmp_path / "out.mp4"
    call = {
        "system": _SidecarSystem(fail),
        "video_codec": "hevc",
        "container_format": "mp4",
        "crf": 18,
        "fps": 24.0,
        "audio_source": None,
        "cancel_event": None,
        "temporary_directory": None,
    }
    if fail:
        with pytest.raises(InterruptedError):
            _system_stream_export(iter(()), destination, **call)
    else:
        _system_stream_export(iter(()), destination, **call)
    expected = {keep.name} | (set() if fail else {destination.name})
    assert {path.name for path in tmp_path.iterdir()} == expected


# What LocalSR's own runtime cannot decode and the system codecs write or read.
SHIPPED_UNDECODABLE = frozenset({"h264", "hevc", "prores", "aac"})


class _TemplateRefusingOutput:
    """An output container that refuses a template stream without a decoder, as PyAV does
    for a stream it opened without a codec context."""

    def __init__(self, container, decodable):
        self._container = container
        self._decodable = decodable

    def __getattr__(self, name):
        return getattr(self._container, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return self._container.__exit__(*exc_info)

    def add_stream_from_template(self, template, *args, **kwargs):
        if not self._decodable(template):
            raise ValueError(f"template stream of type {template.type} has no codec context")
        return self._container.add_stream_from_template(template, *args, **kwargs)


@pytest.fixture(params=["installed", "no decoders"])
def runtime(request, monkeypatch) -> str:
    """The installed PyAV, and the same acting out the runtime LocalSR ships, which has no
    decoder for H.264, HEVC, ProRes or AAC. PyPI's PyAV, which CI installs, decodes them
    all, so without this CI never takes the shipped route (bug hunt 11-28)."""
    if request.param == "no decoders":
        from localsr.core import media_codecs, video_audio, video_io

        installed = media_codecs.stream_decodable

        def decodable(stream) -> bool:
            return (
                installed(stream)
                and stream.codec_context.codec.canonical_name not in SHIPPED_UNDECODABLE
            )

        for module in (media_codecs, video_audio, video_io, system_codecs):
            monkeypatch.setattr(module, "stream_decodable", decodable)
        open_container = av.open

        def refusing_open(*args, **kwargs):
            container = open_container(*args, **kwargs)
            mode = kwargs.get("mode", args[1] if len(args) > 1 else None)
            return _TemplateRefusingOutput(container, decodable) if mode == "w" else container

        monkeypatch.setattr(av, "open", refusing_open)
    return request.param


def aac_tone(path: Path, seconds: float = 3) -> Path:
    """An 800 Hz AAC track, which only the system codecs decode on the shipped runtime."""
    from test_video_timing import ffmpeg

    ffmpeg("-f", "lavfi", "-i", f"sine=frequency=800:duration={seconds}", "-c:a", "aac", path)
    return path


def packet_bytes(path: Path, kind: str) -> list[bytes]:
    with av.open(str(path)) as container:
        stream = getattr(container.streams, kind)[0]
        return [bytes(packet) for packet in container.demux(stream) if packet.size]


def stream_seconds(stream) -> float:
    if stream.duration is not None:
        return float(stream.duration * stream.time_base)
    # Matroska keeps no per-stream duration: the last packet's end is the track's length.
    container = stream.container
    container.seek(0)
    ends = [
        float((packet.pts + (packet.duration or 0)) * packet.time_base)
        for packet in container.demux(stream)
        if packet.pts is not None
    ]
    start = float(stream.start_time * stream.time_base) if stream.start_time else 0.0
    return max(ends, default=0.0) - start


@pytest.mark.parametrize("container", ["mp4", "mov", "mkv"])
@pytest.mark.parametrize("stopped", [False, True])
def test_remux_copies_streams_the_runtime_cannot_decode(tmp_path, runtime, container, stopped):
    from test_video_timing import ffmpeg

    from localsr.core import media_codecs
    from localsr.core.video_io import _remux_source_streams

    encoded = tmp_path / f"encoded.{container}"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=25:duration=1.2",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        encoded,
    )
    source = aac_tone(tmp_path / "source.mp4")
    output = tmp_path / f"output.{container}"
    assert _remux_source_streams(
        encoded,
        source,
        output,
        container_format=container,
        force_audio_transcode=stopped,
        cut_packet_durations=stopped,
    )
    with av.open(str(source)) as original:
        copied = not stopped or not media_codecs.stream_decodable(original.streams.audio[0])
    assert packet_bytes(output, "video") == packet_bytes(encoded, "video")
    if copied:
        # Unchanged packets: the remux needed no decoder for them.
        audio = packet_bytes(output, "audio")
        assert audio and set(audio) <= set(packet_bytes(source, "audio"))
    with av.open(str(output)) as result:
        video_seconds = stream_seconds(result.streams.video[0])
        assert video_seconds == pytest.approx(1.2, abs=0.01)
        # A stop cuts copied audio inside its last packet; a whole clip keeps that packet.
        # Matroska stores no shortened duration for a copied AAC block, so there the
        # stopped clip's sound may run up to one packet past the picture as well.
        exact = stopped and not (container == "mkv" and copied)
        tolerance = 0.002 if exact else 1024 / 48000 + 0.002
        assert stream_seconds(result.streams.audio[0]) == pytest.approx(
            video_seconds, abs=tolerance
        )


def worker_export(tmp_path, bridge, codec, container, audio_source, frames, *, stop_after=0):
    """encode_video as the worker calls it: keep_partial is a callable, so the soundtrack is
    always remuxed into the system encoder's file."""
    import threading

    def stopped_frames():
        yield from frames[:stop_after]
        raise InterruptedError("stopped")

    return encode_video(
        stopped_frames() if stop_after else iter(frames),
        str(tmp_path / f"output.{container}"),
        fps=25,
        width=frames[0].rgb.shape[1],
        height=frames[0].rgb.shape[0],
        video_codec=codec,
        container_format=container,
        external_ffmpeg=bridge,
        stream_to_system=True,
        audio_source=str(audio_source),
        cancel_event=threading.Event(),
        keep_partial=lambda: bool(stop_after),
    )


def system_decoded_frames(path: str, bridge, tmp_path) -> int:
    """Frames macOS itself decodes from ``path``: what a player on the Mac shows."""
    with decodable_source(path, ffmpeg=bridge, temporary_directory=str(tmp_path)) as (
        frame_path,
        _,
    ):
        return len(source_frames(Path(frame_path)))


@pytest.mark.parametrize(
    ("codec", "container", "fourcc"),
    [("hevc", "mp4", "hvc1"), ("h264", "mp4", "avc1"), ("hevc", "mov", "hvc1")]
    + [("prores", "mov", "apcn")],
)
# FLAC is the soundtrack of every source the system codecs decode; AAC comes unchanged
# from a source LocalSR decodes itself.
@pytest.mark.parametrize("sound", ["flac", "aac"])
def test_system_export_keeps_the_soundtrack_as_the_worker_runs_it(
    tmp_path, bridge, runtime, codec, container, fourcc, sound
):
    if codec == "prores":
        prores_or_skip(bridge.system)
    frames = source_frames(make_vfr(tmp_path / "source.mp4"))
    tone = make_tone(tmp_path / "tone.mkv") if sound == "flac" else aac_tone(tmp_path / "t.mp4")
    output = worker_export(tmp_path, bridge, codec, container, tone, frames)
    assert "_partial_" not in output
    info = bridge.system.probe(output)
    # Apple players refuse HEVC tagged hev1, the tag a remux from a codec context writes.
    assert info["video"]["codec"] == fourcc
    # AAC is copied unchanged; FLAC (from a system-decoded source) goes to the helper's
    # AAC encoder via ``mux`` instead of being remuxed as FLAC-in-MP4 or LPCM-in-MOV.
    expected = (
        "aac"
        if sound == "aac" or bridge.system.muxes_soundtracks
        else "lpcm"
        if container == "mov"
        else "flac"
    )
    assert info["audio"]["codec"] == expected and info["audio"]["decodable"]
    video_end = float(frames[-1].timestamp + frames[-1].duration - frames[0].timestamp)
    with av.open(output) as result:
        assert len(result.streams.audio) == 1
        # A remux keeps the encoder's end, not one frame longer.
        assert stream_seconds(result.streams.video[0]) == pytest.approx(video_end, abs=0.002)
        audio_seconds = stream_seconds(result.streams.audio[0])
    # The two-second FLAC tone ends first; the AAC tone is cut where the video ends.
    assert audio_seconds == pytest.approx(min(video_end, 2.0 if sound == "flac" else 3.0), abs=0.03)
    assert system_decoded_frames(output, bridge, tmp_path) == len(frames)


def test_the_shipped_runtime_remuxes_system_exports_without_decoders(tmp_path, bridge):
    """The real thing, where it is installed: run this file with the licensing-clean runtime
    (packaging/ffmpeg/install_media_runtime.py, or its PyAV on PYTHONPATH)."""
    for codec in sorted(SHIPPED_UNDECODABLE):
        clean_runtime_only(codec)
    frames = source_frames(make_vfr(tmp_path / "source.mp4"))
    tone = aac_tone(tmp_path / "tone.mp4")
    for stop_after in (0, 3):
        output = worker_export(tmp_path, bridge, "hevc", "mp4", tone, frames, stop_after=stop_after)
        with av.open(output) as result:
            video, audio = result.streams.video[0], result.streams.audio[0]
            # Neither stream has a decoder here, so the remux used none.
            assert video.codec_context is None and audio.codec_context is None
            assert stream_seconds(audio) == pytest.approx(stream_seconds(video), abs=0.03)
        assert system_decoded_frames(output, bridge, tmp_path) == (stop_after or len(frames))
        Path(output).unlink()


@pytest.mark.parametrize(("codec", "container"), [("hevc", "mp4"), ("prores", "mov")])
def test_a_stopped_system_export_job_reports_its_kept_part(
    tmp_path, bridge, runtime, codec, container
):
    """The job measures what it kept without decoding it: LocalSR's runtime cannot decode
    the system encoder's video, so the stop was reported as a failure (bug hunt 11-28)."""
    import threading
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine, ffmpeg

    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    if codec == "prores":
        prores_or_skip(bridge.system)
    source = tmp_path / "source.mkv"
    tone = aac_tone(tmp_path / "tone.mp4")
    ffmpeg("-i", make_vfr(tmp_path / "video.mp4"), "-i", tone, "-c", "copy", "-shortest", source)
    stop = threading.Event()
    result = run_video_job(
        VideoJobConfig(
            str(source),
            "test",
            str(tmp_path / f"output.{container}"),
            SimpleNamespace(scale=1),
            "cpu",
            "fp32",
            64,
            4,
            False,
            container=container,
            video_codec=codec,
            external_ffmpeg=bridge,
            temporary_directory=str(tmp_path),
        ),
        IdentityEngine(),
        stop,
        frame_completed_cb=lambda index, total, preview: index == 2 and stop.set(),
        keep_partial=lambda: True,
    )
    assert result.partial and "_partial_" in result.output_path
    assert result.kept_frames == system_decoded_frames(result.output_path, bridge, tmp_path)
    assert 0 < result.kept_frames < 10
    with av.open(result.output_path) as kept:
        assert result.kept_seconds == pytest.approx(stream_seconds(kept.streams.video[0]))
        assert stream_seconds(kept.streams.audio[0]) == pytest.approx(
            stream_seconds(kept.streams.video[0]), abs=0.03
        )


@pytest.mark.parametrize(
    ("codec", "container"),
    # .mov cannot carry Opus: a kept part of a QuickTime export gets PCM (bug hunt 11-23).
    [("hevc", "mp4"), ("hevc", "mov"), ("prores", "mov")],
)
def test_stopped_streamed_system_export_keeps_playable_video_and_trimmed_audio(
    tmp_path, bridge, runtime, codec, container
):
    import threading

    from test_video_timing import ffmpeg

    from localsr.core import media_codecs

    video = make_vfr(tmp_path / "video.mp4")
    source = tmp_path / "source.mp4"
    ffmpeg(
        "-i",
        video,
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=800:duration=3",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-shortest",
        source,
    )
    frames = source_frames(source)

    def stopped_frames():
        yield from frames[:3]
        raise InterruptedError("stopped")

    output = encode_video(
        stopped_frames(),
        str(tmp_path / f"output.{container}"),
        fps=25,
        width=frames[0].rgb.shape[1],
        height=frames[0].rgb.shape[0],
        video_codec=codec,
        container_format=container,
        external_ffmpeg=bridge,
        stream_to_system=True,
        audio_source=str(source),
        cancel_event=threading.Event(),
        keep_partial=True,
    )
    assert "_partial_" in output
    with av.open(output) as container:
        assert len(container.streams.audio) == 1
        video_stream = container.streams.video[0]
        audio_stream = container.streams.audio[0]
        assert (
            abs(
                float(audio_stream.duration * audio_stream.time_base)
                - float(video_stream.duration * video_stream.time_base)
            )
            < 0.06
        )
        if media_codecs.stream_decodable(video_stream):
            assert len(list(container.decode(video=0))) == 3
    assert system_decoded_frames(output, bridge, tmp_path) == 3


def force_system_route(monkeypatch) -> None:
    """Route H.264/HEVC through the system codecs as the shipped runtime does, also where
    PyPI's PyAV could decode it itself."""
    from localsr.core.external_ffmpeg import SourcePlan

    monkeypatch.setattr(
        media_bridge, "plan_source", lambda *args, **kwargs: SourcePlan(False, True)
    )


def timed(frames) -> list:
    return [
        (
            f.index,
            f.timestamp,
            f.duration,
            f.time_base,
            f.rgb.dtype.str,
            f.rgb.shape,
            f.rgb.tobytes(),
        )
        for f in frames
    ]


def audio_packets(path: str) -> list:
    with av.open(path) as container:
        if not container.streams.audio:
            return []
        stream = container.streams.audio[0]
        return [(packet.pts, bytes(packet)) for packet in container.demux(stream) if packet.size]


def system_export(bridge, destination: Path, frames, **options) -> Path:
    try:
        encode_video(iter(frames), str(destination), external_ffmpeg=bridge, **options)
    except Exception as error:  # noqa: BLE001
        cause = error if isinstance(error, SystemCodecsError) else error.__cause__
        if isinstance(cause, SystemCodecsError):
            encoder_or_skip(cause)
        raise
    return destination


def streamed_sources(tmp_path, bridge, kind: str) -> tuple[Path, str]:
    """A source only the system decodes, and the HDR mode to read it with."""
    if kind == "hlg":
        if shutil.which("ffmpeg") is None:
            pytest.skip("needs ffmpeg to build the HLG source")
        frames = list(
            decode_timed_frames(str(make_hdr(tmp_path / "hlg.mp4", 18)), hdr_mode="preserve")
        )
        options = {"width": 64, "height": 64, "video_codec": "hevc", "hdr_format": "HLG"}
        return system_export(
            bridge, tmp_path / "hlg-hevc.mp4", frames, fps=25, **options
        ), "preserve"
    frames = source_frames(make_vfr(tmp_path / "source.mp4"))
    tone = make_tone(tmp_path / "tone.mkv")
    if kind == "vfr":
        exported = system_export(
            bridge,
            tmp_path / "phone.mp4",
            frames,
            fps=25,
            width=48,
            height=32,
            video_codec="h264",
            container_format="mp4",
            audio_source=str(tone),
        )
        return exported, "reject"
    import json

    header = {
        "stream": STREAM_TAG,
        "width": 48,
        "height": 32,
        "format": "nv12",
        # 90 kHz ticks whose milliseconds round up and down, as phone clips have.
        "timescale": 90000,
        "full_range": False,
        "color": {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"},
        "fps": 25.0,
    }
    payload = json.dumps(header).encode() + b"\n"
    for index, frame in enumerate(frames):
        packed = payload_from_frame(frame_for(frame), "nv12")
        payload += FRAME_HEADER.pack(
            int(frame.timestamp * 90000) + 45 * (index % 2), 0, len(packed)
        )
        payload += packed
    rotated = tmp_path / "portrait.mp4"
    result = subprocess.run(
        [
            bridge.system.path,
            "encode",
            "--output",
            str(rotated),
            "--codec",
            "h264",
            "--rotation",
            "90",
        ],
        input=payload,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0 and b"cannot encode" in result.stderr:
        pytest.skip(result.stderr.decode())
    assert result.returncode == 0, result.stderr.decode()
    return rotated, "reject"


@pytest.mark.parametrize("kind", ["vfr", "rotated", "hlg"])
def test_streamed_source_matches_the_lossless_copy_frame_for_frame(
    tmp_path, bridge, monkeypatch, kind
):
    from localsr.core.video_io import StreamedVideo, count_video_frames

    source, hdr_mode = streamed_sources(tmp_path, bridge, kind)
    force_system_route(monkeypatch)
    trims = [(None, None), (2, 5), (0, 0)]
    work = tmp_path / "work"
    work.mkdir()
    with decodable_source(str(source), ffmpeg=bridge, temporary_directory=str(work)) as (
        copy,
        copy_audio,
    ):
        assert isinstance(copy, str)
        expected_probe = probe_video(copy)
        expected = {
            trim: timed(decode_timed_frames(copy, *trim, hdr_mode=hdr_mode)) for trim in trims
        }
        expected_audio = audio_packets(copy_audio)
    with decodable_source(
        str(source), ffmpeg=bridge, temporary_directory=str(work), stream_video=True
    ) as (streamed, audio):
        assert isinstance(streamed, StreamedVideo)
        # Only the first frame is copied; the rest comes from the helper as it decodes.
        assert count_video_frames(audio) == 1
        assert [path.name for path in Path(audio).parent.iterdir()] == ["source.mkv"]
        probe = probe_video(streamed)
        # Estimates for progress: the copy ends one nominal frame after its last frame.
        assert probe.frame_count == pytest.approx(expected_probe.frame_count, abs=1)
        assert probe.duration_seconds == pytest.approx(
            expected_probe.duration_seconds, abs=1 / expected_probe.fps
        )
        same = ("frame_count", "duration_seconds")
        assert {k: v for k, v in vars(probe).items() if k not in same} == {
            k: v for k, v in vars(expected_probe).items() if k not in same
        }
        for trim in trims:
            assert timed(decode_timed_frames(streamed, *trim, hdr_mode=hdr_mode)) == expected[trim]
        assert audio_packets(audio) == expected_audio
    assert expected[(None, None)]
    assert bool(expected_audio) == (kind == "vfr")
    assert not list(work.iterdir())


def _large_phone_clip(tmp_path, bridge) -> Path:
    """Frames far larger than a pipe's buffer, so the helper cannot run ahead and finish."""
    frames = source_frames(
        make_vfr(tmp_path / "large.mp4", times=tuple(range(0, 480, 40)), width=640, height=360)
    )
    return system_export(
        bridge,
        tmp_path / "large-phone.mp4",
        frames,
        fps=25,
        width=640,
        height=360,
        video_codec="h264",
        container_format="mp4",
    )


def _started_processes(monkeypatch) -> list:
    started = []
    original = system_codecs.start_child

    def record(*args, **kwargs):
        process = original(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(system_codecs, "start_child", record)
    return started


def test_streamed_frames_arrive_while_the_helper_still_decodes(tmp_path, bridge, monkeypatch):
    source = _large_phone_clip(tmp_path, bridge)
    force_system_route(monkeypatch)
    started = _started_processes(monkeypatch)
    with decodable_source(
        str(source), ffmpeg=bridge, temporary_directory=str(tmp_path), stream_video=True
    ) as (streamed, _audio):
        started.clear()
        frames = decode_timed_frames(streamed)
        first = next(frames)
        (decoder,) = started
        assert first.index == 0 and decoder.poll() is None
        assert len(list(frames)) == 11
        assert decoder.returncode == 0
    assert not list(tmp_path.glob("localsr-media-*"))


def test_cancelling_a_streamed_source_stops_its_helper(tmp_path, bridge, monkeypatch):
    import threading
    import time

    source = _large_phone_clip(tmp_path, bridge)
    force_system_route(monkeypatch)
    started = _started_processes(monkeypatch)
    cancel = threading.Event()
    with pytest.raises(InterruptedError):
        with decodable_source(
            str(source),
            ffmpeg=bridge,
            temporary_directory=str(tmp_path),
            cancel_event=cancel,
            stream_video=True,
        ) as (streamed, _audio):
            started.clear()
            frames = decode_timed_frames(streamed, cancel_event=cancel)
            next(frames)
            (decoder,) = started
            assert decoder.poll() is None
            # The helper stops on the cancel itself, while the job is not reading.
            cancel.set()
            deadline = time.monotonic() + 5
            while decoder.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert decoder.poll() is not None
            next(frames)
    assert not list(tmp_path.glob("localsr-media-*"))


def test_video_jobs_read_a_system_decoded_source_as_it_decodes(tmp_path, bridge, monkeypatch):
    """A whole job gives the same video and audio whether it streams or reads a copy."""
    import threading
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine

    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    source, _ = streamed_sources(tmp_path, bridge, "vfr")
    force_system_route(monkeypatch)
    reads = []
    streaming = media_bridge.decodable_source

    def copy_only(*args, **kwargs):
        kwargs["stream_video"] = False
        return streaming(*args, **kwargs)

    original = SystemCodecs.decoded_frames

    def counted(self, *args, **kwargs):
        reads.append(mode)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SystemCodecs, "decoded_frames", counted)
    outputs = {}
    for mode in ("copy", "stream"):
        monkeypatch.setattr(
            media_bridge, "decodable_source", copy_only if mode == "copy" else streaming
        )
        stages = []
        output = tmp_path / f"{mode}.mkv"
        result = run_video_job(
            VideoJobConfig(
                str(source),
                "test",
                str(output),
                SimpleNamespace(scale=1),
                "cpu",
                "fp32",
                64,
                4,
                False,
                container="mkv",
                video_codec="ffv1",
                external_ffmpeg=bridge,
                temporary_directory=str(tmp_path),
            ),
            IdentityEngine(),
            threading.Event(),
            stage_cb=lambda stage, *_, seen=stages: seen.append(stage),
        )
        assert result.output_path == str(output) and "external_decode" in stages
        with av.open(str(output)) as container:
            video = [
                (frame.pts, frame.to_ndarray().tobytes())
                for frame in container.decode(container.streams.video[0])
            ]
        outputs[mode] = (video, audio_packets(str(output)))
    assert reads == ["stream"]
    assert outputs["stream"] == outputs["copy"]
    assert len(outputs["stream"][0]) == 10 and outputs["stream"][1]
    assert not list(tmp_path.glob("localsr-media-*"))


def test_timestamps_are_rounded_as_the_muxer_rounds_them(tmp_path):
    from localsr.core.system_codecs import _rescale

    for timescale, stamps in (
        (90000, [0, 45, 135, 3003, 6006, 9054, 12010, 90045]),
        (600, [0, 1, 20, 41, 61, 599]),
        (30000, [0, 1001, 2002, 3003, 4004, 30030]),
    ):
        path = tmp_path / f"{timescale}.mkv"
        with av.open(str(path), "w", format="matroska") as container:
            stream = container.add_stream("ffv1", rate=25)
            stream.width, stream.height, stream.pix_fmt = 16, 16, "yuv420p"
            stream.codec_context.time_base = Fraction(1, timescale)
            for stamp in stamps:
                frame = av.VideoFrame(16, 16, "yuv420p")
                frame.pts, frame.time_base = stamp, Fraction(1, timescale)
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
        with av.open(str(path)) as container:
            stored = [frame.pts for frame in container.decode(video=0)]
            base = container.streams.video[0].time_base
        assert stored == [_rescale(stamp, Fraction(1, timescale), base) for stamp in stamps]
    assert _rescale(-45, Fraction(1, 90000), Fraction(1, 1000)) == -1


def _fake_decoder(monkeypatch, stdout: bytes, returncode: int, errors: str = ""):
    import io
    from contextlib import contextmanager
    from types import SimpleNamespace

    process = SimpleNamespace(
        stdout=io.BytesIO(stdout),
        returncode=returncode,
        error_log=io.StringIO(errors),
        poll=lambda: returncode,
        terminate=lambda: None,
    )

    @contextmanager
    def fake_process(self, arguments, *, stdin=False, cancel_event=None):
        yield process

    monkeypatch.setattr(SystemCodecs, "_process", fake_process)
    monkeypatch.setattr(SystemCodecs, "_wait", staticmethod(lambda *args: None))


def _stream_bytes(frames: int, *, cut: bool = False) -> bytes:
    import json

    header = {"stream": STREAM_TAG, "video": True, "width": 4, "height": 2, "format": "nv12"}
    data = json.dumps({**header, "timescale": 90000, "transform": [1, 0, 0, 1]}).encode() + b"\n"
    payload = bytes(4 * 2 + 4 * 1)
    for index in range(frames):
        data += FRAME_HEADER.pack(index * 3003, 0, len(payload)) + payload
    return data + (FRAME_HEADER.pack(9, 0, len(payload)) + payload[:3] if cut else b"")


def _template() -> av.VideoFrame:
    template = av.VideoFrame(4, 2, "yuv420p")
    template.pts, template.time_base, template.duration = 0, Fraction(1, 1000), 33
    template.color_range, template.colorspace = 1, 1
    return template


def test_streamed_frames_take_the_intermediate_timing(monkeypatch):
    _fake_decoder(monkeypatch, _stream_bytes(3), 0)
    frames = list(SystemCodecs("helper", 1).decoded_frames("clip.mov", _template()))
    assert [frame.pts for frame in frames] == [0, 33, 67]
    assert {(frame.time_base, frame.duration, frame.format.name) for frame in frames} == {
        (Fraction(1, 1000), 33, "yuv420p")
    }
    assert {(int(frame.color_range), int(frame.colorspace)) for frame in frames} == {(1, 1)}


@pytest.mark.parametrize("cut", [False, True])
def test_a_source_that_stops_decoding_part_way_is_not_an_encoder_failure(monkeypatch, cut):
    from localsr.core.video_codec_recovery import automatic_export, system_export_failure
    from localsr.core.video_io import SourceDecodeError

    _fake_decoder(monkeypatch, _stream_bytes(2, cut=cut), 0 if cut else 1, "video decode failed")
    decoded = SystemCodecs("helper", 1).decoded_frames("clip.mov", _template())
    frames = (frame.to_ndarray(format="rgb24") for frame in decoded)
    exports = []

    def export(replay, codec):
        exports.append(codec)
        for _frame in replay:
            pass
        return "published"

    with pytest.raises(SourceDecodeError, match="decode") as raised:
        automatic_export(
            frames,
            "out.mp4",
            export=export,
            cancel_event=None,
            temporary_directory=None,
            note_callback=None,
            warning_callback=None,
        )
    # No second encoder publishes the frames that arrived before the failure.
    assert exports == ["hevc"]
    assert not isinstance(raised.value, SystemCodecsError)
    assert raised.value.__context__ is None
    wrapped = SourceDecodeError("decode", "stopped")
    wrapped.__context__ = SystemCodecsError("helper failed")
    assert not system_export_failure(wrapped)
    assert system_export_failure(SystemCodecsError("encoder failed"))


def test_temporal_jobs_read_a_system_decoded_source_as_it_decodes(tmp_path, bridge, monkeypatch):
    import threading
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine

    from localsr.worker.server import WorkerServer

    source, _ = streamed_sources(tmp_path, bridge, "vfr")
    force_system_route(monkeypatch)
    monkeypatch.setattr("localsr.worker.server.send_message", lambda _: None)
    streaming = media_bridge.decodable_source
    reads = []
    original = SystemCodecs.decoded_frames

    def counted(self, *args, **kwargs):
        reads.append(mode)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SystemCodecs, "decoded_frames", counted)
    outputs = {}
    for mode in ("copy", "stream"):

        def copy_only(*args, **kwargs):
            kwargs["stream_video"] = False
            return streaming(*args, **kwargs)

        monkeypatch.setattr(
            media_bridge, "decodable_source", copy_only if mode == "copy" else streaming
        )
        engine = IdentityEngine()
        engine.max_temporal_window = 5
        output = tmp_path / f"temporal-{mode}.mkv"
        WorkerServer._run_temporal_video_job(
            SimpleNamespace(cancel_event=threading.Event(), _emit_live_preview=lambda _: None),
            f"temporal-{mode}",
            {
                "video_path": str(source),
                "output_video_path": str(output),
                "container": "mkv",
                "video_codec": "ffv1",
                "temporary_directory": str(tmp_path),
            },
            lambda *_, ready=engine: ready,
        )
        with av.open(str(output)) as container:
            video = [
                (frame.pts, frame.to_ndarray().tobytes())
                for frame in container.decode(container.streams.video[0])
            ]
        outputs[mode] = (video, audio_packets(str(output)))
    assert reads == ["stream"]
    assert outputs["stream"] == outputs["copy"]
    assert len(outputs["stream"][0]) == 10 and outputs["stream"][1]
    assert not list(tmp_path.glob("localsr-media-*"))


# The source's audio follows the route an export takes (bug hunt 11-29): it is copied
# where the file that route remuxes it into takes it unchanged, and converted first, as
# 0.6.3 did, where that file refuses it or the system encoder decodes it.
VFR_TIMES_MS = (0, 40, 80, 120, 480, 840, 1200, 1560, 1920, 2280)
ROUTES = {
    # name: (video codec, the converter the export uses, stream_to_system, keep_partial)
    "bundled": ("av1", None, False, True),
    # A whole clip as the worker runs it: the soundtrack is remuxed into the file.
    "stream": ("hevc", "system", True, True),
    # The same with keep_partial off, as an API caller may run it: the helper takes PCM.
    "stream-cli": ("hevc", "system", True, False),
    # Trimmed, HDR and odd-size exports on a Mac: the system encoder decodes the master.
    "master-system": ("hevc", "system", False, True),
    # H.264/HEVC on Windows and Linux: the user's FFmpeg reads the Matroska master.
    "master-user": ("h264", "user", False, True),
}


def route_bridge(request, kind: str | None) -> MediaBridge | None:
    if kind == "system":
        return MediaBridge(system=request.getfixturevalue("helper"))
    if kind == "user":
        from localsr.core.external_ffmpeg import load_external_ffmpeg

        binary = shutil.which("ffmpeg")
        if not binary:
            pytest.skip("needs a user-installed ffmpeg")
        return MediaBridge(user=load_external_ffmpeg(binary))
    return None


def tone_source(tmp_path: Path, audio: str, size: tuple[int, int] = (48, 32)) -> Path:
    """A VP9 clip with ``aac-mp4`` (AAC in MP4, which Matroska refuses by its MP4 tag),
    ``aac-mkv`` (AAC in Matroska, which the system codecs cannot read) or ``aac+opus`` (a
    44.1 kHz AAC main track, then a 48 kHz Opus track). LocalSR's runtime decodes no AAC."""
    from test_video_timing import ffmpeg

    video = make_vfr(tmp_path / "video.mp4", width=size[0], height=size[1])
    tone = aac_tone(tmp_path / "tone.mp4")
    source = tmp_path / ("source.mkv" if audio == "aac-mkv" else "source.mp4")
    if audio == "aac+opus":
        second = ["-f", "lavfi", "-i", "sine=frequency=300:duration=3:sample_rate=48000"]
        ffmpeg(
            "-i", video, "-i", tone, *second, "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-c:v", "copy", "-c:a:0", "copy", "-c:a:1", "libopus", "-shortest", source,
        )  # fmt: skip
    else:
        ffmpeg("-i", video, "-i", tone, "-map", "0:v", "-map", "1:a", "-c", "copy", source)
    return source


def audio_tracks(path) -> list[tuple[str, int]]:
    """Codec and rate of each audio track, read by FFprobe: PyAV reports neither for AAC
    on LocalSR's runtime."""
    import json

    binary = shutil.which("ffprobe")
    if not binary:
        pytest.skip("needs ffprobe to inspect the export's audio")
    result = subprocess.run(
        [binary, "-v", "error", "-select_streams", "a", "-show_entries"]
        + ["stream=codec_name,sample_rate", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    streams = json.loads(result.stdout)["streams"]
    return [(stream["codec_name"], int(stream["sample_rate"])) for stream in streams]


def aac_decodable(source: Path) -> bool:
    from localsr.core import media_codecs

    with av.open(str(source)) as original:
        return media_codecs.stream_decodable(original.streams.audio[0])


def route_export(request, tmp_path, route, container, source, warnings) -> str:
    import threading

    codec, kind, streamed, keep = ROUTES[route]
    frames = source_frames(source)
    return encode_video(
        iter(frames),
        str(tmp_path / f"output.{container}"),
        fps=25,
        width=frames[0].rgb.shape[1],
        height=frames[0].rgb.shape[0],
        video_codec=codec,
        container_format=container,
        external_ffmpeg=route_bridge(request, kind),
        stream_to_system=streamed,
        audio_source=str(source),
        cancel_event=threading.Event(),
        keep_partial=(lambda: False) if keep else False,
        warning_callback=warnings.append,
    )


def warned_no_sound(warnings) -> bool:
    return any("will have no sound" in warning for warning in warnings)


@pytest.mark.parametrize(
    ("route", "container"),
    [("bundled", "mp4"), ("bundled", "mkv"), ("stream", "mp4"), ("stream", "mov")]
    + [("stream-cli", "mp4"), ("master-system", "mp4"), ("master-system", "mov")]
    + [("master-user", "mp4"), ("master-user", "mkv")],
)
@pytest.mark.parametrize("audio", ["aac-mp4", "aac-mkv"])
def test_plan_matches_route(request, tmp_path, runtime, audio, route, container):
    source = tone_source(tmp_path, audio)
    warnings: list[str] = []
    output = route_export(request, tmp_path, route, container, source, warnings)
    # Only a track no program of the route can keep is left out: the system codecs cannot
    # read Matroska. The bundled and streamed-system routes copy AAC into the output
    # container without decoding it (stream-cli copies native MP4/MOV audio losslessly).
    lost = not aac_decodable(source) and route == "master-system" and audio == "aac-mkv"
    tracks = audio_tracks(output)
    if lost:
        assert tracks == [] and warned_no_sound(warnings)
    else:
        assert [rate for _, rate in tracks] == [44100], tracks
        assert not warned_no_sound(warnings)


@pytest.mark.parametrize(("kind", "trimmed"), [("user", False), ("system", True)])
def test_master_route_keeps_copyable_audio(request, tmp_path, runtime, kind, trimmed):
    """AAC that MP4 takes unchanged, through the lossless Matroska master, which refuses it
    by its MP4 tag: every H.264/HEVC export with the user's FFmpeg, and a Mac's trimmed, HDR
    and odd-size ones. It is converted first instead of left out of the master."""
    import threading
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine

    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    # libx265 3.5 (Ubuntu 24.04's FFmpeg) aborts on about half of its runs with frames
    # smaller than one 64 px coding block; none at 64 x 64.
    source = tone_source(tmp_path, "aac-mp4", size=(64, 64))
    warnings: list[str] = []
    result = run_video_job(
        VideoJobConfig(
            str(source),
            "test",
            str(tmp_path / "output.mp4"),
            SimpleNamespace(scale=1),
            "cpu",
            "fp32",
            64,
            4,
            False,
            container="mp4",
            video_codec="hevc",
            external_ffmpeg=route_bridge(request, kind),
            temporary_directory=str(tmp_path),
            start_frame=1 if trimmed else None,
            end_frame=8 if trimmed else None,
        ),
        IdentityEngine(),
        threading.Event(),
        warning_callback=warnings.append,
    )
    assert [rate for _, rate in audio_tracks(result.output_path)] == [44100]
    assert not warned_no_sound(warnings)
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(
        ["output.mp4", "source.mp4", "tone.mp4", "video.mp4"]
    )


@pytest.mark.parametrize("tracks", [["aac"], ["aac", "flac"]])
def test_system_master_audio_without_decoder(tmp_path, runtime, tracks):
    """The system encoder takes the master's first track LocalSR can decode, and no
    soundtrack when there is none, instead of failing at the end of an export on a track
    without a codec context (AAC in Matroska, which the system codecs cannot convert)."""
    import wave

    from test_video_timing import ffmpeg

    flac = make_tone(tmp_path / "flac.mkv")
    master = tmp_path / "master.mkv"
    inputs = ["-i", make_vfr(tmp_path / "video.mp4"), "-i", aac_tone(tmp_path / "tone.mp4")]
    if tracks == ["aac", "flac"]:
        inputs += ["-i", flac]
    maps = [part for index in range(len(tracks) + 1) for part in ("-map", str(index))]
    ffmpeg(*inputs, *maps, "-c", "copy", master)
    decodable = aac_decodable(master)
    wav = SystemCodecs._master_audio(master, tmp_path / "audio.wav", None)
    if decodable:
        expected = 44100
    elif tracks == ["aac", "flac"]:
        expected = 48000
    else:
        assert wav is None
        return
    assert wav is not None
    with wave.open(str(wav)) as written:
        assert written.getframerate() == expected and written.getnframes() > 0


@pytest.mark.parametrize("route", ["bundled", "stream", "master-system", "master-user"])
def test_track_order_preserved(request, tmp_path, runtime, route):
    """The main soundtrack stays first, and stays, when a later track is one the route
    copies: it was dropped and the second track became the only one."""
    source = tone_source(tmp_path, "aac+opus")
    warnings: list[str] = []
    output = route_export(request, tmp_path, route, "mp4", source, warnings)
    rates = [rate for _, rate in audio_tracks(output)]
    assert rates == [44100, 48000]


@pytest.mark.parametrize("container", ["mkv", "mp4"])
def test_kept_seconds_is_video_length(tmp_path, runtime, container):
    """A stopped export reports how much picture it kept. Audio copied without a decoder
    ends inside the packet the video ends in, which can make the file itself longer."""
    import threading
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine

    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    source = tone_source(tmp_path, "aac-mkv")
    stop = threading.Event()
    result = run_video_job(
        VideoJobConfig(
            str(source),
            "test",
            str(tmp_path / f"output.{container}"),
            SimpleNamespace(scale=1),
            "cpu",
            "fp32",
            64,
            4,
            False,
            container=container,
            video_codec="av1",
            temporary_directory=str(tmp_path),
        ),
        IdentityEngine(),
        stop,
        frame_completed_cb=lambda index, total, preview: index == 2 and stop.set(),
        keep_partial=lambda: True,
    )
    assert result.partial and 0 < result.kept_frames < len(VFR_TIMES_MS)
    # Each frame lasts until the next one starts.
    assert result.kept_seconds == pytest.approx(VFR_TIMES_MS[result.kept_frames] / 1000, abs=0.002)
    assert audio_tracks(result.output_path)


def _offset_av_clip(
    path: Path,
    *,
    video_start_ms: int,
    video_frames: int,
    audio_start_samples: int,
    tone_window_samples: tuple[int, int],
    total_audio_samples: int,
    rate: int = 48000,
) -> Path:
    """Lossless Matroska clip whose video and PCM audio start at chosen timestamps."""
    with av.open(str(path), "w", format="matroska") as container:
        video = container.add_stream("ffv1", rate=25)
        video.width, video.height, video.pix_fmt = 32, 32, "yuv420p"
        video.options = {"level": "3", "g": "1"}
        video.codec_context.time_base = Fraction(1, 1000)
        audio = container.add_stream("pcm_s16le", rate=rate)
        audio.layout = "mono"
        audio.time_base = Fraction(1, rate)

        samples = np.zeros(total_audio_samples, dtype=np.int16)
        tone_lo, tone_hi = tone_window_samples
        t = np.arange(tone_hi - tone_lo)
        samples[tone_lo:tone_hi] = (np.sin(t * 2 * np.pi * 440 / rate) * 12000).astype(np.int16)

        for start in range(0, total_audio_samples, 4096):
            chunk = samples[None, start : start + 4096]
            aframe = av.AudioFrame.from_ndarray(chunk, format="s16", layout="mono")
            aframe.sample_rate = rate
            aframe.pts = audio_start_samples + start
            aframe.time_base = Fraction(1, rate)
            for packet in audio.encode(aframe):
                container.mux(packet)
        for packet in audio.encode():
            container.mux(packet)

        for idx in range(video_frames):
            vframe = av.VideoFrame(32, 32, "yuv420p")
            vframe.pts = video_start_ms + idx * 40
            vframe.time_base = Fraction(1, 1000)
            for packet in video.encode(vframe):
                container.mux(packet)
        for packet in video.encode():
            container.mux(packet)
    return path


def test_master_audio_trims_samples_before_video_start(tmp_path):
    """Audio starting before the video is trimmed at the video's start instead of
    playing late and padding the WAV length."""
    import wave

    rate = 48000
    # Video runs 1.0 s .. 4.0 s (3.0 s); audio runs 0.0 s .. 4.0 s with tone in 1.0 s .. 2.0 s.
    early = _offset_av_clip(
        tmp_path / "early.mkv",
        video_start_ms=1000,
        video_frames=75,
        audio_start_samples=0,
        tone_window_samples=(rate, 2 * rate),
        total_audio_samples=4 * rate,
        rate=rate,
    )
    wav = SystemCodecs._master_audio(early, tmp_path / "early.wav", None)
    assert wav is not None
    with wave.open(str(wav), "rb") as reader:
        assert reader.getframerate() == rate
        pcm = np.frombuffer(reader.readframes(reader.getnframes()), dtype=np.int16)
    assert len(pcm) == 3 * rate
    active = np.flatnonzero(np.abs(pcm) > 1000)
    assert int(active[0]) < 48
    assert int(active[-1]) == pytest.approx(rate - 1, abs=48)
    assert int(np.abs(pcm[rate + 48 :]).max()) == 0

    # Audio that finishes completely before the video starts leaves no empty WAV.
    finished_before = _offset_av_clip(
        tmp_path / "before.mkv",
        video_start_ms=1000,
        video_frames=25,
        audio_start_samples=0,
        tone_window_samples=(0, rate // 4),
        total_audio_samples=rate // 2,
        rate=rate,
    )
    empty_wav = tmp_path / "before.wav"
    assert SystemCodecs._master_audio(finished_before, empty_wav, None) is None
    assert not empty_wav.exists()


def _clicked_flac(path: Path, *, click_seconds: float, seconds: float = 2.0, rate=48000) -> Path:
    """Matroska with FLAC audio in 4608-sample blocks (96 ms) and one click."""
    with av.open(str(path), "w", format="matroska") as container:
        audio = container.add_stream("flac", rate=rate)
        audio.layout = "mono"
        block = 4608
        total = int(seconds * rate)
        samples = np.zeros(total, dtype=np.int16)
        start = int(click_seconds * rate)
        samples[start : start + rate // 50] = 20000
        for offset in range(0, total, block):
            chunk = samples[offset : offset + block]
            frame = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = rate
            frame.pts = offset
            frame.time_base = Fraction(1, rate)
            for packet in audio.encode(frame):
                container.mux(packet)
        for packet in audio.encode():
            container.mux(packet)
    return path


@pytest.mark.parametrize("start_seconds", [0.28, 0.44])
def test_trimmed_master_audio_keeps_lip_sync_inside_a_long_block(tmp_path, start_seconds):
    """A trim start inside a 96 ms FLAC block: the block's part before the start is
    dropped, not played at the start, so the sound is not late (bug hunt V2)."""
    import wave

    from localsr.core.video_io import _remux_source_streams, _write_timing_stand_in

    rate = 48000
    source = _clicked_flac(tmp_path / "source.mkv", click_seconds=1.0)
    timing = tmp_path / "timing.mkv"
    _write_timing_stand_in(timing, [(0, 40), (1000, 40)])
    tracks = tmp_path / "tracks.mkv"
    assert _remux_source_streams(
        timing,
        source,
        tracks,
        container_format="mkv",
        source_start_seconds=start_seconds,
    )
    wav = SystemCodecs._master_audio(tracks, tmp_path / "audio.wav", None)
    assert wav is not None
    with wave.open(str(wav), "rb") as reader:
        pcm = np.frombuffer(reader.readframes(reader.getnframes()), dtype=np.int16)
    onset = int(np.flatnonzero(np.abs(pcm) > 1000)[0])
    assert onset / rate == pytest.approx(1.0 - start_seconds, abs=0.002)


def test_anamorphic_sar_is_preserved_across_system_probe_decode_and_export(
    tmp_path, bridge, runtime
):
    """Anamorphic 120x90 SAR 4:3 expands to 160x90 square pixels through the macOS
    probe/decode/pipeline route, matching PyAV/FFmpeg, and the system encoder also
    carries explicit non-square SAR when transcoding an anamorphic master."""
    import threading
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine, ffmpeg

    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    source = tmp_path / "anamorphic_sar43.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=120x90:rate=25:duration=0.24",
        "-vf",
        "setsar=4/3",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        source,
    )

    info = bridge.system.probe(str(source))
    assert (info["video"]["width"], info["video"]["height"]) == (120, 90)
    assert info["video"]["sar"] == [4, 3]

    probe, preview = probe_video_preview(
        str(source), external_ffmpeg=bridge, temporary_directory=str(tmp_path)
    )
    assert (probe.width, probe.height) == (160, 90)
    from io import BytesIO

    from PIL import Image

    with Image.open(BytesIO(preview)) as thumb:
        assert thumb.size == (160, 90)

    for stream_video in (False, True):
        with decodable_source(
            str(source),
            ffmpeg=bridge,
            temporary_directory=str(tmp_path),
            stream_video=stream_video,
        ) as (frame_src, _):
            decoded = list(decode_timed_frames(frame_src))
            assert len(decoded) == 6
            assert decoded[0].rgb.shape == (90, 160, 3)

    job_out = tmp_path / "enhanced.mp4"
    result = run_video_job(
        VideoJobConfig(
            str(source),
            "test",
            str(job_out),
            SimpleNamespace(scale=1),
            "cpu",
            "fp32",
            64,
            4,
            False,
            container="mp4",
            video_codec="hevc",
            external_ffmpeg=bridge,
            temporary_directory=str(tmp_path),
        ),
        IdentityEngine(),
        threading.Event(),
    )
    out_info = bridge.system.probe(result.output_path)
    assert (out_info["video"]["width"], out_info["video"]["height"]) == (160, 90)
    assert out_info["video"]["sar"] == [1, 1]

    # Direct master transcode also carries non-square SAR from an FFV1 master, matching FFmpeg.
    anamorphic_master = tmp_path / "anamorphic_master.mkv"
    ffmpeg("-i", source, "-c:v", "ffv1", "-level", "3", "-g", "1", anamorphic_master)
    transcoded = tmp_path / "transcoded_sar43.mp4"
    bridge.system.transcode_output(
        anamorphic_master,
        transcoded,
        video_codec="hevc",
        container="mp4",
        crf=18,
    )
    tr_info = bridge.system.probe(str(transcoded))
    assert (tr_info["video"]["width"], tr_info["video"]["height"]) == (120, 90)
    assert tr_info["video"]["sar"] == [4, 3]
    with av.open(str(transcoded)) as check:
        assert check.streams.video[0].sample_aspect_ratio == Fraction(4, 3)


def test_system_route_keeps_multiple_audio_tracks(tmp_path, bridge, runtime):
    """Multi-audio MP4/MOV sources keep all decodable audio tracks in order across
    macOS decode intermediates, streamed exports, CLI exports, and master exports."""
    import threading
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine, ffmpeg

    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    source = tmp_path / "dual_aac.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=25:duration=0.4",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=800:duration=0.4:sample_rate=44100",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=300:duration=0.4:sample_rate=48000",
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-map",
        "2:a",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a:0",
        "aac",
        "-c:a:1",
        "aac",
        source,
    )

    info = bridge.system.probe(str(source))
    assert info["audio"]["sample_rate"] == 44100
    assert [int(t["sample_rate"]) for t in info["audio_tracks"]] == [44100, 48000]

    for stream_video in (False, True):
        with decodable_source(
            str(source),
            ffmpeg=bridge,
            temporary_directory=str(tmp_path),
            stream_video=stream_video,
        ) as (frame_src, audio_src):
            assert [rate for _, rate in audio_tracks(audio_src)] == [44100, 48000]
            frames = list(decode_timed_frames(frame_src))

    for container, keep in (("mp4", True), ("mp4", False), ("mov", False)):
        out = tmp_path / f"stream_{container}_{int(keep)}.{container}"
        encode_video(
            iter(frames),
            str(out),
            fps=25,
            width=64,
            height=48,
            video_codec="hevc",
            container_format=container,
            external_ffmpeg=bridge,
            stream_to_system=True,
            audio_source=str(source),
            keep_partial=(lambda: False) if keep else False,
        )
        assert [rate for _, rate in audio_tracks(out)] == [44100, 48000]

    trimmed_out = tmp_path / "trimmed_dual.mp4"
    run_video_job(
        VideoJobConfig(
            str(source),
            "test",
            str(trimmed_out),
            SimpleNamespace(scale=1),
            "cpu",
            "fp32",
            64,
            4,
            False,
            container="mp4",
            video_codec="hevc",
            external_ffmpeg=bridge,
            temporary_directory=str(tmp_path),
            start_frame=1,
            end_frame=8,
        ),
        IdentityEngine(),
        threading.Event(),
    )
    assert [rate for _, rate in audio_tracks(trimmed_out)] == [44100, 48000]
    # The real release PyAV has no AAC decoder. Decode the two soundtracks
    # via the system helper in that case, and verify their frequencies just as
    # on the development runtime (including the simulated missing-decoder case).
    check_path = trimmed_out
    if "aac" not in av.codecs_available:
        check_path = tmp_path / "trimmed_audio.mkv"
        bridge.system.convert_source(str(trimmed_out), check_path, video=False)
    peaks = []
    for audio_index in range(2):
        with av.open(str(check_path)) as check:
            stream = check.streams.audio[audio_index]
            chunks = [f.to_ndarray().ravel() for f in check.decode(stream)]
            signal = np.concatenate(chunks)
            freqs = np.fft.rfftfreq(len(signal), d=1.0 / int(stream.rate))
            peaks.append(float(freqs[int(np.argmax(np.abs(np.fft.rfft(signal))))]))
    assert peaks[0] == pytest.approx(800.0, abs=25.0)
    assert peaks[1] == pytest.approx(300.0, abs=25.0)


def _ffprobe_json(path: Path) -> dict:
    import json

    binary = shutil.which("ffprobe")
    if binary is None:
        pytest.skip("needs ffprobe to inspect exported stream metadata")
    raw = subprocess.check_output(
        [
            binary,
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        text=True,
    )
    return json.loads(raw)


def _ffprobe_stream(path: Path, codec_type: str) -> dict:
    info = _ffprobe_json(path)
    for stream in info["streams"]:
        if stream.get("codec_type") == codec_type:
            return stream
    raise AssertionError(f"Missing {codec_type} stream in {path}: {info}")


def test_system_hevc_preserves_sd_bt601_and_hd_bt709_colour_tags(tmp_path, bridge):
    """NTSC-tagged, PAL-tagged, and untagged SD sources exported through macOS system
    HEVC keep BT.601 matrix and SMPTE-C/EBU primaries with a valid transfer tag, while
    HD/BT.709 sources keep BT.709 tags. A partial-unknown transfer (gamma28) still keeps
    the primaries and matrix tags that AVFoundation knows instead of dropping all three."""
    import threading
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine, ffmpeg

    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    sources: list[tuple[str, list[str], set[str], set[str], set[str] | None]] = [
        (
            "ntsc",
            [
                "-f",
                "lavfi",
                "-i",
                "smptebars=size=320x240:rate=24:duration=0.25",
                "-c:v",
                "ffv1",
                "-pix_fmt",
                "yuv420p",
                "-color_primaries",
                "smpte170m",
                "-color_trc",
                "smpte170m",
                "-colorspace",
                "smpte170m",
                "-color_range",
                "tv",
            ],
            {"smpte170m", "bt470bg"},
            {"smpte170m"},
            {"smpte170m", "bt709"},
        ),
        (
            "pal_bt601",
            [
                "-f",
                "lavfi",
                "-i",
                "smptebars=size=320x240:rate=24:duration=0.25",
                "-c:v",
                "ffv1",
                "-pix_fmt",
                "yuv420p",
                "-color_primaries",
                "bt470bg",
                "-color_trc",
                "smpte170m",
                "-colorspace",
                "bt470bg",
                "-color_range",
                "tv",
            ],
            {"smpte170m", "bt470bg"},
            {"bt470bg"},
            {"smpte170m", "bt709"},
        ),
        (
            "pal_gamma28",
            [
                "-f",
                "lavfi",
                "-i",
                "smptebars=size=320x240:rate=24:duration=0.25",
                "-c:v",
                "ffv1",
                "-pix_fmt",
                "yuv420p",
                "-color_primaries",
                "bt470bg",
                "-color_trc",
                "gamma28",
                "-colorspace",
                "bt470bg",
                "-color_range",
                "tv",
            ],
            {"smpte170m", "bt470bg"},
            {"bt470bg"},
            None,
        ),
        (
            "sd_untagged",
            [
                "-f",
                "lavfi",
                "-i",
                "smptebars=size=320x240:rate=24:duration=0.25",
                "-c:v",
                "ffv1",
                "-pix_fmt",
                "yuv420p",
            ],
            {"smpte170m", "bt470bg"},
            {"smpte170m", "bt470bg"},
            {"smpte170m", "bt709"},
        ),
        (
            "hd_bt709",
            [
                "-f",
                "lavfi",
                "-i",
                "smptebars=size=1280x720:rate=24:duration=0.25",
                "-vf",
                "scale=out_color_matrix=bt709:out_range=tv",
                "-c:v",
                "ffv1",
                "-pix_fmt",
                "yuv420p",
                "-color_primaries",
                "bt709",
                "-color_trc",
                "bt709",
                "-colorspace",
                "bt709",
                "-color_range",
                "tv",
            ],
            {"bt709"},
            {"bt709"},
            {"bt709"},
        ),
    ]

    for label, ff_args, expected_matrix, expected_primaries, expected_transfer in sources:
        src = tmp_path / f"{label}.mkv"
        ffmpeg(*ff_args, src)
        dst = tmp_path / f"{label}_hevc.mp4"
        run_video_job(
            VideoJobConfig(
                str(src),
                "test",
                str(dst),
                SimpleNamespace(scale=1),
                "cpu",
                "fp32",
                512,
                0,
                False,
                container="mp4",
                video_codec="hevc",
                external_ffmpeg=bridge,
                temporary_directory=str(tmp_path),
            ),
            IdentityEngine(),
            threading.Event(),
        )
        video = _ffprobe_stream(dst, "video")
        assert video.get("color_space") in expected_matrix, f"{label}: {video}"
        assert video.get("color_primaries") in expected_primaries, f"{label}: {video}"
        if expected_transfer is not None:
            assert video.get("color_transfer") in expected_transfer, f"{label}: {video}"
            assert video.get("color_transfer") not in (None, "", "unknown"), f"{label}: {video}"
        assert video.get("color_range") == "tv", f"{label}: {video}"

    # Also check 8-bit H.264 (streamed), 8-bit HEVC section (FFV1 master -> transcode_output),
    # and ProRes 422 MOV on NTSC SD.
    ntsc_src = tmp_path / "ntsc.mkv"
    extra_routes: list[tuple[str, str, str, dict]] = [
        ("ntsc_h264", "h264", "mp4", {}),
        ("ntsc_hevc_section", "hevc", "mp4", {"start_frame": 0, "end_frame": 4}),
    ]
    if bridge.system.can_encode("prores", 320, 240, fps=24.0):
        extra_routes.append(("ntsc_prores", "prores", "mov", {}))
    for label, codec, container, extra in extra_routes:
        dst = tmp_path / f"{label}.{container}"
        run_video_job(
            VideoJobConfig(
                str(ntsc_src),
                "test",
                str(dst),
                SimpleNamespace(scale=1),
                "cpu",
                "fp32",
                512,
                0,
                False,
                container=container,
                video_codec=codec,
                external_ffmpeg=bridge,
                temporary_directory=str(tmp_path),
                **extra,
            ),
            IdentityEngine(),
            threading.Event(),
        )
        video = _ffprobe_stream(dst, "video")
        assert video.get("color_space") in {"smpte170m", "bt470bg"}, f"{label}: {video}"
        assert video.get("color_primaries") == "smpte170m", f"{label}: {video}"
        assert video.get("color_transfer") in {"smpte170m", "bt709"}, f"{label}: {video}"
        if codec != "prores":
            assert video.get("color_range") == "tv", f"{label}: {video}"


def test_system_export_handles_hires_88200_and_96000_audio(tmp_path, bridge):
    """88.2 kHz and 96 kHz sources export through macOS ProRes HQ MOV and 10-bit HEVC
    as 48 kHz AAC matching the 48 kHz control's duration, while rates <= 48 kHz stay
    unchanged. The helper itself also resamples a >48 kHz WAV passed directly."""
    import threading
    import wave
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine, ffmpeg

    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    clips: dict[int, Path] = {}
    for rate in (48000, 88200, 96000, 44100):
        src = tmp_path / f"pcm_{rate}.mov"
        ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=96x64:r=24:d=1",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate={rate}:duration=1",
            "-c:v",
            "ffv1",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "pcm_s24le",
            src,
        )
        clips[rate] = src

    routes: list[tuple[str, str, int]] = [("hevc", "mp4", 10)]
    if bridge.system.can_encode("prores_hq", 96, 64, fps=24.0):
        routes.append(("prores_hq", "mov", 10))

    for codec, container, bit_depth in routes:
        control_dst = tmp_path / f"out_{codec}_48000.{container}"
        run_video_job(
            VideoJobConfig(
                str(clips[48000]),
                "test",
                str(control_dst),
                SimpleNamespace(scale=1),
                "cpu",
                "fp32",
                64,
                0,
                False,
                container=container,
                video_codec=codec,
                video_bit_depth=bit_depth,
                external_ffmpeg=bridge,
                temporary_directory=str(tmp_path),
            ),
            IdentityEngine(),
            threading.Event(),
        )
        control_audio = _ffprobe_stream(control_dst, "audio")
        assert control_audio["codec_name"] == "aac"
        assert int(control_audio["sample_rate"]) == 48000
        control_duration = float(control_audio["duration"])

        for rate in (88200, 96000):
            dst = tmp_path / f"out_{codec}_{rate}.{container}"
            run_video_job(
                VideoJobConfig(
                    str(clips[rate]),
                    "test",
                    str(dst),
                    SimpleNamespace(scale=1),
                    "cpu",
                    "fp32",
                    64,
                    0,
                    False,
                    container=container,
                    video_codec=codec,
                    video_bit_depth=bit_depth,
                    external_ffmpeg=bridge,
                    temporary_directory=str(tmp_path),
                ),
                IdentityEngine(),
                threading.Event(),
            )
            audio = _ffprobe_stream(dst, "audio")
            assert audio["codec_name"] == "aac", f"{codec} {rate}: {audio}"
            assert int(audio["sample_rate"]) == 48000, f"{codec} {rate}: {audio}"
            assert float(audio["duration"]) == pytest.approx(control_duration, abs=0.05), (
                f"{codec} {rate}: got {audio['duration']} vs control {control_duration}"
            )

        # Confirm <=48 kHz (44.1 kHz) stays unchanged through the same AAC route.
        dst_441 = tmp_path / f"out_{codec}_44100.{container}"
        run_video_job(
            VideoJobConfig(
                str(clips[44100]),
                "test",
                str(dst_441),
                SimpleNamespace(scale=1),
                "cpu",
                "fp32",
                64,
                0,
                False,
                container=container,
                video_codec=codec,
                video_bit_depth=bit_depth,
                external_ffmpeg=bridge,
                temporary_directory=str(tmp_path),
            ),
            IdentityEngine(),
            threading.Event(),
        )
        audio_441 = _ffprobe_stream(dst_441, "audio")
        assert audio_441["codec_name"] == "aac"
        assert int(audio_441["sample_rate"]) == 44100

    # Direct WAV extraction clamps >48 kHz to 48 kHz and leaves <=48 kHz unchanged.
    for rate, expected_rate in ((96000, 48000), (88200, 48000), (48000, 48000), (44100, 44100)):
        wav = SystemCodecs._master_audio(clips[rate], tmp_path / f"wav_{rate}.wav", None)
        assert wav is not None
        with wave.open(str(wav), "rb") as reader:
            assert reader.getframerate() == expected_rate

    # Even if a raw 96 kHz WAV is fed directly to localsr-media encode, AudioFeeder resamples it.
    raw_96k_wav = tmp_path / "raw_96k.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=96000:duration=0.5", raw_96k_wav)
    direct_out = tmp_path / "direct_96k.mp4"
    frames = list(decode_timed_frames(str(clips[96000])))[:12]
    bridge.system.encode_frames(
        iter(frames),
        direct_out,
        video_codec="hevc",
        container="mp4",
        crf=18,
        fps=24.0,
        audio=raw_96k_wav,
    )
    direct_audio = _ffprobe_stream(direct_out, "audio")
    assert direct_audio["codec_name"] == "aac"
    assert int(direct_audio["sample_rate"]) == 48000


def test_system_audio_validation_fails_before_inference(tmp_path, bridge, monkeypatch):
    """If the system AAC encoder rejects the soundtrack, the job fails before inference
    processes a single frame instead of after all frames are upscaled."""
    import threading
    from types import SimpleNamespace

    from test_video_timing import IdentityEngine, ffmpeg

    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    src = tmp_path / "pcm_96k.mov"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=64x64:r=24:d=0.25",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=96000:duration=0.25",
        "-c:v",
        "ffv1",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "pcm_s24le",
        src,
    )
    assert bridge.system.can_encode_audio(96000, 1) is True
    assert bridge.system.can_encode_audio(88200, 2) is True

    calls = 0

    class CountingEngine(IdentityEngine):
        def process_frame(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            return super().process_frame(*args, **kwargs)

    monkeypatch.setattr(SystemCodecs, "can_encode_audio", lambda self, rate, channels=2: False)
    with pytest.raises(ValueError, match="cannot encode the video's 96000 Hz audio as AAC"):
        run_video_job(
            VideoJobConfig(
                str(src),
                "test",
                str(tmp_path / "should_not_exist.mp4"),
                SimpleNamespace(scale=1),
                "cpu",
                "fp32",
                64,
                0,
                False,
                container="mp4",
                video_codec="hevc",
                video_bit_depth=10,
                external_ffmpeg=bridge,
                temporary_directory=str(tmp_path),
            ),
            CountingEngine(),
            threading.Event(),
        )
    assert calls == 0


def test_system_preview_decodes_only_requested_pts_window(tmp_path, helper):
    from test_video_compare_playback import _make_solid_clip

    # Native H.264 output, via the same hardware encoder used on macOS.
    clip = _make_solid_clip(tmp_path / "source.webm", width=32, height=32, fps=10, frames=300)
    output = tmp_path / "source.mp4"
    encode_video(
        decode_timed_frames(str(clip)),
        str(output),
        fps=10,
        width=32,
        height=32,
        video_codec="h264",
        container_format="mp4",
        external_ffmpeg=MediaBridge(system=helper),
    )
    intermediate = tmp_path / "window.mkv"
    helper.convert_source(str(output), intermediate, time_window=(20, 10))
    # AVAssetReader may return the frame that overlaps the padded start of
    # the range. The preview decoder discards this single preroll frame.
    intermediate_frames = list(decode_timed_frames(str(intermediate)))
    assert 100 <= len(intermediate_frames) <= 101
    frames = list(decode_timed_frames(str(intermediate), time_window=(20, 10)))
    assert len(frames) == 100
    assert float(frames[0].timestamp) == pytest.approx(20, abs=0.002)
    assert float(frames[-1].timestamp) == pytest.approx(29.9, abs=0.002)


@pytest.mark.parametrize(
    ("codec", "container", "depth", "hdr", "preserve_timing"),
    [
        ("hevc", "mp4", 10, "", True),
        ("hevc", "mp4", 8, "PQ", True),
        ("hevc", "mp4", 8, "HLG", True),
        ("prores_hq", "mov", 10, "", True),
        ("h264", "mp4", 8, "", False),
        ("h264", "mp4", 8, "", True),
    ],
)
def test_native_extended_stream_matches_master(
    tmp_path, bridge, monkeypatch, codec, container, depth, hdr, preserve_timing
):
    if codec.startswith("prores"):
        prores_or_skip(bridge.system, 128, 96, fps=25)
    from test_external_ffmpeg import ffprobe_streams

    from localsr.core import video_io
    from localsr.core.sdr_to_hdr import ContentLight, HdrMetadata
    from localsr.core.video_io import TimedVideoFrame

    frames = []
    for i, stamp in enumerate((0, 40, 120, 160)):
        rgb = np.broadcast_to(
            np.linspace(0.1, 0.7, 128, dtype=np.float32)[None, :, None], (96, 128, 3)
        ).copy()
        rgb[:, :, i % 3] += 0.1
        frames.append(
            TimedVideoFrame(
                i,
                rgb,
                Fraction(200 + stamp, 1000),
                Fraction(40 if i != 1 else 80, 1000),
                Fraction(1, 1000),
            )
        )
    metadata = HdrMetadata(ContentLight(max_cll=600, max_fall=120), light_known_upfront=True)
    options = dict(
        fps=25,
        width=128,
        height=96,
        video_codec=codec,
        container_format=container,
        video_bit_depth=depth,
        hdr_format=hdr,
        hdr_metadata=metadata if hdr == "PQ" else None,
        preserve_timing=preserve_timing,
        external_ffmpeg=bridge,
    )
    master = tmp_path / f"master.{container}"
    stream = tmp_path / f"stream.{container}"
    encode_video(iter(frames), str(master), **options)

    def reject_master(*args, **kwargs):
        pytest.fail("compatible native export wrote an FFV1 master")

    monkeypatch.setattr(video_io, "_master_export", reject_master)
    encode_video(iter(frames), str(stream), stream_to_system=True, whole_clip=False, **options)
    tags = ("pix_fmt", "color_range", "color_space", "color_transfer", "color_primaries")
    master_video, stream_video = (ffprobe_streams(path)[0] for path in (master, stream))
    assert {tag: master_video.get(tag) for tag in tags} == {
        tag: stream_video.get(tag) for tag in tags
    }
    assert master_video["nb_frames"] == stream_video["nb_frames"] == "4"

    def read(path):
        decoded = tmp_path / f"{path.stem}-decoded.mkv"
        bridge.system.convert_source(str(path), decoded, audio=False)
        with av.open(str(decoded)) as source:
            return [
                (float(frame.pts * frame.time_base), frame.to_ndarray(format="rgb48le"))
                for frame in source.decode(video=0)
            ]

    old, new = read(master), read(stream)
    assert [pts for pts, _ in old] == pytest.approx([pts for pts, _ in new], abs=0.002)
    for (_, expected), (_, actual) in zip(old, new, strict=True):
        assert np.abs(expected.astype(float) - actual).mean() / 65535 < 0.015


@pytest.mark.parametrize(
    ("container", "levels"),
    [
        ("mp4", [(200, 100), (620, 150), (300, 90)]),
        ("mov", [(9000, 4000), (12345, 6789), (100, 90)]),
        ("mp4", [(0, 0), (0, 0)]),
    ],
)
def test_native_late_measured_pq_stream_matches_master(
    tmp_path, bridge, monkeypatch, container, levels
):
    """SDR-to-PQ MaxCLL/MaxFALL measured while rendering: the native stream route must
    write the same content light level (or none) as the native master route."""
    import json

    from test_external_ffmpeg import _late_light_frames

    from localsr.core import video_io

    if shutil.which("ffprobe") is None:
        pytest.skip("needs ffprobe to read the static HDR metadata")
    options = dict(
        fps=25,
        width=128,
        height=96,
        video_codec="hevc",
        container_format=container,
        hdr_format="PQ",
        external_ffmpeg=bridge,
    )
    master = tmp_path / f"master.{container}"
    stream = tmp_path / f"stream.{container}"
    frames, metadata = _late_light_frames(levels)
    encode_video(frames, str(master), hdr_metadata=metadata, **options)

    def reject_master(*args, **kwargs):
        pytest.fail("a late-measured native PQ export wrote an FFV1 master")

    monkeypatch.setattr(video_io, "_master_export", reject_master)
    frames, metadata = _late_light_frames(levels)
    encode_video(frames, str(stream), hdr_metadata=metadata, stream_to_system=True, **options)

    def probe(path, *arguments):
        return json.loads(
            subprocess.run(
                ["ffprobe", "-v", "error", *arguments, "-of", "json", str(path)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )

    def static_metadata(path):
        stream_info = probe(path, "-show_streams")["streams"][0]
        frames_info = probe(path, "-show_frames", "-show_entries", "frame_side_data")["frames"]
        return stream_info.get("side_data_list"), [
            frame.get("side_data_list") for frame in frames_info
        ]

    assert static_metadata(master) == static_metadata(stream)
    side_data = {
        item["side_data_type"]: item
        for item in probe(stream, "-show_streams")["streams"][0]["side_data_list"]
    }
    expected = (max(c for c, _ in levels), max(f for _, f in levels))
    if expected[0]:
        light = side_data["Content light level metadata"]
        assert (light["max_content"], light["max_average"]) == expected
    else:
        assert "Content light level metadata" not in side_data
    assert "Mastering display metadata" in side_data
    packet_fields = "packet=pts,dts,duration,size,flags"
    assert probe(master, "-show_packets", "-show_entries", packet_fields) == probe(
        stream, "-show_packets", "-show_entries", packet_fields
    )


@pytest.mark.parametrize(
    ("codec", "container", "depth", "hdr", "trim"),
    [
        ("hevc", "mp4", 10, "", True),
        ("h264", "mp4", 8, "", True),
        ("prores_hq", "mov", 10, "", True),
        ("hevc", "mov", 8, "PQ", False),
    ],
)
def test_native_stream_with_sound_and_captions_matches_master(
    tmp_path, bridge, monkeypatch, codec, container, depth, hdr, trim
):
    """The native stream route adds the soundtrack after the picture: the same trimmed
    sound window (sample for sample), captions and picture as the native master route."""
    import json
    from dataclasses import replace

    from localsr.core import video_io
    from localsr.core.sdr_to_hdr import ContentLight, HdrMetadata

    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("needs ffmpeg to build the source and ffprobe to compare the outputs")
    if codec.startswith("prores"):
        prores_or_skip(bridge.system, 128, 96, fps=25)
    srt = tmp_path / "sub.srt"
    srt.write_text("1\n00:00:00,120 --> 00:00:01,500\nCaption\n")
    source = tmp_path / "source.mkv"
    subprocess.run(
        [
            "ffmpeg",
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
    decoded = list(decode_timed_frames(str(source)))
    selected = decoded[4:16] if trim else decoded
    if hdr:
        selected = [replace(frame, rgb=frame.rgb.astype(np.float32) / 255) for frame in selected]

    def frames():
        light = ContentLight()
        metadata = HdrMetadata(light) if hdr else None

        def produce():
            for index, frame in enumerate(selected):
                light.max_cll = max(light.max_cll, 100 + 10 * index)
                light.max_fall = max(light.max_fall, 50 + index)
                yield frame

        return produce(), metadata

    options = dict(
        fps=25,
        width=128,
        height=96,
        video_codec=codec,
        container_format=container,
        video_bit_depth=depth,
        hdr_format=hdr,
        audio_source=str(source),
        external_ffmpeg=bridge,
        whole_clip=not trim,
    )
    master = tmp_path / f"master.{container}"
    stream = tmp_path / f"stream.{container}"
    pictures, metadata = frames()
    encode_video(pictures, str(master), hdr_metadata=metadata, **options)

    def reject_master(*args, **kwargs):
        pytest.fail("a native export with sound wrote an FFV1 master")

    monkeypatch.setattr(video_io, "_master_export", reject_master)
    pictures, metadata = frames()
    encode_video(pictures, str(stream), hdr_metadata=metadata, stream_to_system=True, **options)

    def probe(path, *arguments):
        return json.loads(
            subprocess.run(
                ["ffprobe", "-v", "error", *arguments, "-of", "json", str(path)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )

    def kinds(path):
        return [item["codec_type"] for item in probe(path, "-show_streams")["streams"]]

    assert kinds(master) == kinds(stream)
    assert "audio" in kinds(stream)
    # Both routes keep the captions as MP4 timed text now (T23).
    assert "subtitle" in kinds(stream)
    fields = "packet=pts,dts,duration,size,flags"
    for selector in ("v", "a"):
        assert probe(
            master, "-select_streams", selector, "-show_packets", "-show_entries", fields
        ) == probe(stream, "-select_streams", selector, "-show_packets", "-show_entries", fields)
    audio = "-select_streams", "a", "-show_data_hash", "MD5", "-show_packets"
    assert probe(master, *audio, "-show_entries", "packet=data_hash") == probe(
        stream, *audio, "-show_entries", "packet=data_hash"
    )

    def samples(path):
        with av.open(str(path)) as container_file:
            return sum(frame.samples for frame in container_file.decode(audio=0))

    assert samples(master) == samples(stream)
    video_info = ("-select_streams", "v", "-show_streams")
    assert probe(master, *video_info)["streams"][0].get("side_data_list") == probe(
        stream, *video_info
    )["streams"][0].get("side_data_list")


def test_native_high_depth_trim_with_sound_keeps_master_audio_window(tmp_path, bridge, monkeypatch):
    import wave

    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg to build the source with sound")

    from localsr.core import video_io

    source = tmp_path / "source.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=25:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:v",
            "ffv1",
            "-c:a",
            "flac",
            str(source),
        ],
        check=True,
    )
    wav = bridge.system.source_audio(source, tmp_path / "whole.wav", None)
    with wave.open(str(wav), "rb") as audio:
        assert audio.getnframes() / audio.getframerate() == pytest.approx(2, abs=0.01)

    master_calls = []
    original = video_io._master_export

    def observe(*args, **kwargs):
        master_calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(video_io, "_master_export", observe)
    frames = list(decode_timed_frames(str(source)))[4:8]
    output = tmp_path / "trim.mp4"
    encode_video(
        frames,
        str(output),
        fps=25,
        width=128,
        height=96,
        video_codec="hevc",
        video_bit_depth=10,
        audio_source=str(source),
        external_ffmpeg=bridge,
        stream_to_system=True,
        whole_clip=False,
    )
    # The helper adds the trimmed sound after the streamed picture; no master is written.
    assert master_calls == []
    with av.open(str(output)) as result:
        video, audio = result.streams.video[0], result.streams.audio[0]
        assert float(video.duration * video.time_base) == pytest.approx(0.16, abs=0.002)
        assert float(audio.duration * audio.time_base) == pytest.approx(0.16, abs=0.03)


def test_remux_notes_a_soundtrack_it_has_to_leave_out(tmp_path, monkeypatch):
    # GUI test R2 B2-03: an MKV export left out an MP4's AAC with no word on screen. The
    # warning only went to the log; the job's notes now say the video has no sound.
    from test_video_timing import ffmpeg

    from localsr.core import video_io

    encoded = tmp_path / "encoded.mkv"
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=25:duration=0.4",
        "-c:v", "libvpx-vp9", encoded,
    )  # fmt: skip
    source = aac_tone(tmp_path / "source.mp4", seconds=0.4)
    monkeypatch.setattr(video_io, "audio_stream_usable", lambda stream, container: False)
    notes, warned = [], []
    assert not video_io._remux_source_streams(
        encoded,
        source,
        tmp_path / "output.mkv",
        container_format="mkv",
        warning_callback=warned.append,
        note_callback=notes.append,
    )
    assert len(notes) == 1 and notes[0].startswith("This video's audio uses a format LocalSR")
    assert warned == notes


def surround_flac(path: Path, layout: str, seconds: float = 1.0) -> list[int]:
    """A FLAC track in ``layout`` with one burst per channel at its own time: 1 kHz, and
    80 Hz for the LFE, which AAC low-passes. Returns where each burst starts."""
    channels = len(av.AudioLayout(layout).channels)
    rate = 48000
    starts = [2400 + index * 5400 for index in range(channels)]
    data = np.zeros((channels, int(rate * seconds)), np.int16)
    for index, start in enumerate(starts):
        names = [channel.name for channel in av.AudioLayout(layout).channels]
        frequency = 80 if names[index] == "LFE" else 1000
        t = np.arange(rate // 25) / rate
        data[index, start : start + len(t)] = (np.sin(2 * np.pi * frequency * t) * 16000).astype(
            np.int16
        )
    with av.open(str(path), "w", format="matroska") as container:
        stream = container.add_stream("flac", rate=rate)
        stream.layout = layout
        stream.metadata["language"] = "fra"
        frame = av.AudioFrame.from_ndarray(data, format="s16p", layout=layout)
        frame.sample_rate = rate
        frame.pts = 0
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return starts


def burst_channels(path: Path, starts: list[int]) -> tuple[str, list[str]]:
    """The decoded layout, and for each burst the channel it is loudest on."""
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


@pytest.mark.parametrize(("layout", "expected"), [("5.1", "5.1"), ("5.1(side)", "5.1")])
def test_system_aac_keeps_surround_channels(tmp_path, bridge, layout, expected):
    """T26: the helper writes 5.1 AAC from LocalSR's 5.1 WAV, each channel in place."""
    from test_video_delivery import _tiny_rgb_frames

    source = tmp_path / "surround.mkv"
    starts = surround_flac(source, layout)
    helper = bridge.system
    assert helper.can_encode_audio(48000, 6)
    wav = helper.source_audio(source, tmp_path / "audio.wav", None)
    output = tmp_path / "out.mp4"
    helper.encode_frames(
        iter(_tiny_rgb_frames(count=10, fps=10)),
        output,
        video_codec="h264",
        container="mp4",
        crf=23,
        fps=10,
        audio=wav,
    )
    decoded, channels = burst_channels(output, starts)
    side_to_back = {"SL": "BL", "SR": "BR"}
    assert decoded == expected
    assert channels == [
        side_to_back.get(channel.name, channel.name) for channel in av.AudioLayout(layout).channels
    ]
    assert system_codecs.downmix_note(source, helper) is None


def test_system_aac_takes_7_1_as_5_1_and_says_so(tmp_path, bridge):
    # Apple's AAC encoder dropped the rear pair of 7.1 (AAC_7_1_B) or refused it
    # (MPEG_7_1_C) when lane 499 measured it, so 7.1 goes in as 5.1, with a note.
    source = tmp_path / "surround.mkv"
    surround_flac(source, "7.1")
    helper = bridge.system
    assert not helper.can_encode_audio(48000, 8)
    assert helper.wav_layout(48000, 8) == "5.1"
    assert system_codecs.downmix_note(source, helper) == (
        "The 8-channel audio was mixed down to 5.1 on this export route."
    )


@pytest.mark.parametrize("layout", ["5.1", "7.1"])
def test_helper_decode_keeps_surround(tmp_path, bridge, layout):
    """T26: a source only the helper decodes keeps its channels in LocalSR's lossless copy."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg to make the AAC source")
    from test_video_timing import ffmpeg

    lossless = tmp_path / "surround.mkv"
    starts = surround_flac(lossless, layout)
    source = tmp_path / "surround.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=10:duration=1",
        "-i",
        lossless,
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-b:a",
        "640k",
        source,
    )
    converted = tmp_path / "converted.mkv"
    bridge.system.convert_source(str(source), converted, video=False)
    decoded, channels = burst_channels(converted, starts)
    assert decoded == layout
    assert channels == [channel.name for channel in av.AudioLayout(layout).channels]


def test_native_picture_route_keeps_surround_and_language(tmp_path, bridge):
    """T26 + PA-30 through encode_video: a trimmed 10-bit HEVC export (the native picture
    route) keeps 5.1 and the track's language."""
    from test_video_timing import ffmpeg

    sound = tmp_path / "sound.mkv"
    starts = surround_flac(sound, "5.1", seconds=2.0)
    source = tmp_path / "source.mkv"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=128x96:rate=25:duration=2",
        "-i",
        sound,
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-c:v",
        "ffv1",
        "-c:a",
        "copy",
        source,
    )
    frames = list(decode_timed_frames(str(source)))
    notes: list[str] = []
    output = tmp_path / "out.mp4"
    encode_video(
        frames,
        str(output),
        fps=25,
        width=128,
        height=96,
        video_codec="hevc",
        video_bit_depth=10,
        audio_source=str(source),
        external_ffmpeg=bridge,
        stream_to_system=True,
        whole_clip=True,
        note_callback=notes.append,
    )
    with av.open(str(output)) as result:
        audio = result.streams.audio[0]
        assert audio.codec_context.name == "aac" and audio.codec_context.channels == 6
        assert audio.metadata.get("language") == "fra"
    assert burst_channels(output, starts)[1] == [
        channel.name for channel in av.AudioLayout("5.1").channels
    ]
    assert notes == []


def test_macos_stream_export_mixed_aac_and_flac_keeps_aac_and_muxes_flac(tmp_path, bridge, runtime):
    """W2-S04 / W2-S13 / W2-S15 end-to-end on the real macOS helper (both installed and
    no-decoders runtimes): Track 0 AAC stays bit-exact (including priming packets) while
    Track 1 FLAC is encoded to AAC by localsr-media with both languages preserved."""
    from test_video_timing import ffmpeg

    assert bridge.system.muxes_soundtracks
    frames = source_frames(make_vfr(tmp_path / "source.mp4"))
    aac_src = aac_tone(tmp_path / "track0.mp4", seconds=2.5)
    flac_src = make_tone(tmp_path / "track1.mkv")
    mixed = tmp_path / "mixed.mkv"
    ffmpeg(
        "-i",
        aac_src,
        "-i",
        flac_src,
        "-map",
        "0:a:0",
        "-map",
        "1:a:0",
        "-c:a",
        "copy",
        "-metadata:s:a:0",
        "language=eng",
        "-metadata:s:a:1",
        "language=deu",
        mixed,
    )
    with av.open(str(mixed)) as src:
        orig_aac = [bytes(p) for p in src.demux(src.streams.audio[0]) if p.dts is not None]

    output = worker_export(tmp_path, bridge, "hevc", "mp4", mixed, frames)
    with av.open(output) as result:
        assert len(result.streams.audio) == 2
        assert [s.metadata.get("language") for s in result.streams.audio] == ["eng", "deu"]
        out_aac = [bytes(p) for p in result.demux(result.streams.audio[0]) if p.dts is not None]
        # Track 0 AAC packets are copied verbatim from source without re-encoding.
        assert out_aac and out_aac == orig_aac[: len(out_aac)]
        if result.streams.audio[1].codec_context is not None:
            assert result.streams.audio[1].codec_context.name == "aac"
    info = bridge.system.probe(output)
    assert info["video"]["codec"] == "hvc1"
    assert info["audio"]["codec"] == "aac" and info["audio"]["decodable"]
