"""Verification for every export setting recommended in docs/video-round-trip.md."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import threading
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest

from localsr.core import system_codecs
from localsr.core.external_ffmpeg import load_external_ffmpeg
from localsr.core.inference import InferenceEngine
from localsr.core.media_bridge import MediaBridge
from localsr.core.system_codecs import SystemCodecsError
from localsr.core.video_io import VideoStageError
from localsr.core.video_pipeline import VideoJobConfig, run_video_job

ROOT = Path(__file__).resolve().parents[1]
FRAME_COUNT = 6
WIDTH = 64
HEIGHT = 64
FPS_FRACTION = Fraction(24000, 1001)
SAMPLE_RATE = 48000


def _ffprobe(path: Path) -> dict:
    binary = shutil.which("ffprobe")
    if binary is None:
        pytest.skip("needs ffprobe to verify exported stream metadata")
    output = subprocess.check_output(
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
    return json.loads(output)


def _stream_of(info: dict, codec_type: str) -> dict:
    for stream in info["streams"]:
        if stream.get("codec_type") == codec_type:
            return stream
    raise AssertionError(f"Missing {codec_type} stream in {info}")


def _write_pcm_audio(container, audio_stream, frame_count: int, rate: Fraction) -> None:
    total_samples = round(float(frame_count / rate) * SAMPLE_RATE)
    chunk_size = 1024
    written = 0
    while written < total_samples:
        count = min(chunk_size, total_samples - written)
        indices = np.arange(written, written + count, dtype=np.float64)
        samples = np.rint(np.sin(2.0 * math.pi * 440.0 * indices / SAMPLE_RATE) * 12000).astype(
            "<i2"
        )
        frame = av.AudioFrame.from_ndarray(samples[None, :], format="s16", layout="mono")
        frame.sample_rate = SAMPLE_RATE
        frame.pts = written
        frame.time_base = Fraction(1, SAMPLE_RATE)
        for packet in audio_stream.encode(frame):
            container.mux(packet)
        written += count
    for packet in audio_stream.encode(None):
        container.mux(packet)


def _make_synthetic_sdr_clip(path: Path, frame_count: int = FRAME_COUNT) -> Path:
    ramp = np.rint(np.linspace(0, 65535, WIDTH, dtype=np.float64)).astype(np.uint16)
    rgb16 = np.repeat(np.broadcast_to(ramp[None, :, None], (HEIGHT, WIDTH, 3)).copy(), 1, axis=0)
    with av.open(str(path), "w", format="matroska") as container:
        video = container.add_stream("ffv1", rate=FPS_FRACTION)
        video.width = WIDTH
        video.height = HEIGHT
        video.pix_fmt = "yuv444p10le"
        context = video.codec_context
        context.color_primaries = 1
        context.color_trc = 1
        context.colorspace = 1
        context.color_range = 1
        audio = container.add_stream("pcm_s16le", rate=SAMPLE_RATE, layout="mono")
        for index in range(frame_count):
            frame = av.VideoFrame.from_ndarray(rgb16, format="rgb48le").reformat(
                format="yuv444p10le",
                src_colorspace="ITU709",
                dst_colorspace="ITU709",
                src_color_range=2,
                dst_color_range=1,
            )
            frame.pts = round(index * float(1 / FPS_FRACTION) * 1000)
            frame.time_base = Fraction(1, 1000)
            for packet in video.encode(frame):
                container.mux(packet)
        for packet in video.encode(None):
            container.mux(packet)
        _write_pcm_audio(container, audio, frame_count, FPS_FRACTION)
    return path


def _make_synthetic_hdr_clip(
    path: Path, transfer_code: int, frame_count: int = FRAME_COUNT
) -> Path:
    rgb_f32 = np.full((HEIGHT, WIDTH, 3), 0.5, dtype=np.float32)
    with av.open(str(path), "w", format="matroska") as container:
        video = container.add_stream("ffv1", rate=FPS_FRACTION)
        video.width = WIDTH
        video.height = HEIGHT
        video.pix_fmt = "yuv420p10le"
        context = video.codec_context
        context.color_primaries = 9
        context.color_trc = transfer_code
        context.colorspace = 9
        context.color_range = 1
        audio = container.add_stream("pcm_s16le", rate=SAMPLE_RATE, layout="mono")
        for index in range(frame_count):
            frame = av.VideoFrame.from_ndarray(rgb_f32, format="gbrpf32le").reformat(
                format="yuv420p10le",
                src_colorspace="BT2020",
                dst_colorspace="BT2020",
                src_color_range=2,
                dst_color_range=1,
            )
            frame.color_primaries = 9
            frame.color_trc = transfer_code
            frame.colorspace = 9
            frame.color_range = 1
            frame.pts = round(index * float(1 / FPS_FRACTION) * 1000)
            frame.time_base = Fraction(1, 1000)
            for packet in video.encode(frame):
                container.mux(packet)
        for packet in video.encode(None):
            container.mux(packet)
        _write_pcm_audio(container, audio, frame_count, FPS_FRACTION)
    return path


def _run_round_trip(
    source: Path,
    destination: Path,
    *,
    container: str,
    video_codec: str,
    video_bit_depth: int = 8,
    hdr_mode: str = "tone_map",
    sdr_to_hdr: dict[str, object] | None = None,
    external_ffmpeg: MediaBridge | None = None,
) -> Path:
    result = run_video_job(
        VideoJobConfig(
            video_path=str(source),
            output_video_path=str(destination),
            model_path="",
            model_info=None,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=0,
            safe_memory=True,
            output_scale=1,
            container=container,
            video_codec=video_codec,
            video_bit_depth=video_bit_depth,
            hdr_mode=hdr_mode,
            sdr_to_hdr=sdr_to_hdr,
            external_ffmpeg=external_ffmpeg,
            temporary_directory=str(destination.parent),
        ),
        InferenceEngine(None),
        threading.Event(),
    )
    assert result.frames_processed == FRAME_COUNT
    return Path(result.output_path)


def _run_macos_round_trip(
    source: Path,
    destination: Path,
    *,
    container: str,
    video_codec: str,
    video_bit_depth: int,
    macos_bridge: MediaBridge,
    hdr_mode: str = "tone_map",
) -> Path:
    try:
        return _run_round_trip(
            source,
            destination,
            container=container,
            video_codec=video_codec,
            video_bit_depth=video_bit_depth,
            hdr_mode=hdr_mode,
            external_ffmpeg=macos_bridge,
        )
    except (SystemCodecsError, VideoStageError) as error:
        cause = error if isinstance(error, SystemCodecsError) else error.__cause__
        if isinstance(cause, SystemCodecsError) and "cannot encode" in str(cause):
            pytest.skip(f"this Mac has no usable encoder: {cause}")
        raise


def _assert_bt709_limited(video_stream: dict, *, allow_missing_range: bool = False) -> None:
    assert video_stream.get("color_primaries") == "bt709"
    assert video_stream.get("color_transfer") == "bt709"
    assert video_stream.get("color_space") == "bt709"
    allowed_ranges = {"tv", None} if allow_missing_range else {"tv"}
    assert video_stream.get("color_range") in allowed_ranges


def _assert_bt2020_hdr(video_stream: dict, expected_transfer: str) -> None:
    assert video_stream.get("color_primaries") == "bt2020"
    assert video_stream.get("color_transfer") == expected_transfer
    assert video_stream.get("color_space") == "bt2020nc"
    assert video_stream.get("color_range") == "tv"


def _assert_frame_count(video_stream: dict, expected: int = FRAME_COUNT) -> None:
    if "nb_frames" in video_stream:
        assert int(video_stream["nb_frames"]) == expected


@pytest.fixture
def external_bridge() -> MediaBridge:
    binary = shutil.which("ffmpeg")
    if binary is None:
        pytest.skip("needs a user-installed ffmpeg")
    loaded = load_external_ffmpeg(binary)
    assert loaded is not None
    return MediaBridge(user=loaded)


@pytest.fixture(scope="module")
def macos_bridge() -> MediaBridge:
    if sys.platform != "darwin":
        pytest.skip("localsr-media exists on macOS only")
    if shutil.which("swiftc") is None:
        pytest.skip("needs swiftc to build localsr-media")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build_media_helper.py")], check=True)
    helper = system_codecs.detect_system_codecs(refresh=True)
    assert helper is not None
    return MediaBridge(system=helper)


@pytest.mark.parametrize(
    ("codec", "extension", "expected_codec", "expected_pix_fmt"),
    [
        ("tiff16", "tiff", "tiff", "rgb48le"),
        ("png16", "png", "png", "rgb48be"),
    ],
)
def test_round_trip_image_sequence_exports(
    tmp_path: Path, codec: str, extension: str, expected_codec: str, expected_pix_fmt: str
):
    source = _make_synthetic_sdr_clip(tmp_path / "source.mkv")
    output = _run_round_trip(
        source,
        tmp_path / f"out_{codec}.frames",
        container="sequence",
        video_codec=codec,
    )
    frame_files = sorted(output.glob(f"frame_*.{extension}"))
    assert [file.name for file in frame_files] == [
        f"frame_{index:06d}.{extension}" for index in range(1, FRAME_COUNT + 1)
    ]
    sidecar = json.loads((output / "sequence.json").read_text(encoding="utf-8"))
    assert sidecar["frame_count"] == FRAME_COUNT
    assert sidecar["frame_rate"] == "24000/1001"
    assert sidecar["color"] == {
        "primaries": "bt709",
        "transfer": "bt709",
        "matrix": "rgb",
        "range": "full",
    }
    assert sidecar["audio"] == ["audio.wav"]

    frame_stream = _stream_of(_ffprobe(frame_files[0]), "video")
    assert frame_stream["codec_name"] == expected_codec
    assert frame_stream["pix_fmt"] == expected_pix_fmt
    assert (frame_stream["width"], frame_stream["height"]) == (WIDTH, HEIGHT)

    audio_stream = _stream_of(_ffprobe(output / "audio.wav"), "audio")
    assert audio_stream["codec_name"] == "pcm_s16le"
    assert audio_stream["sample_rate"] == str(SAMPLE_RATE)
    assert audio_stream["channels"] == 1


def test_round_trip_av1_10bit_sdr_mp4(tmp_path: Path):
    source = _make_synthetic_sdr_clip(tmp_path / "source.mkv")
    output = _run_round_trip(
        source,
        tmp_path / "av1_10bit.mp4",
        container="mp4",
        video_codec="av1",
        video_bit_depth=10,
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "av1"
    assert video["codec_tag_string"] == "av01"
    assert video["profile"] == "Main"
    assert video["pix_fmt"] == "yuv420p10le"
    _assert_bt709_limited(video)
    _assert_frame_count(video)

    audio = _stream_of(info, "audio")
    assert audio["codec_name"] == "opus"
    assert audio["sample_rate"] == str(SAMPLE_RATE)
    assert audio["channels"] == 1


@pytest.mark.parametrize(
    ("transfer_code", "expected_transfer"),
    [(18, "arib-std-b67"), (16, "smpte2084")],
)
def test_round_trip_av1_10bit_hdr_mp4(tmp_path: Path, transfer_code: int, expected_transfer: str):
    source = _make_synthetic_hdr_clip(tmp_path / "hdr.mkv", transfer_code)
    output = _run_round_trip(
        source,
        tmp_path / f"av1_{expected_transfer}.mp4",
        container="mp4",
        video_codec="av1",
        video_bit_depth=10,
        hdr_mode="preserve",
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "av1"
    assert video["pix_fmt"] == "yuv420p10le"
    _assert_bt2020_hdr(video, expected_transfer)
    _assert_frame_count(video)
    audio = _stream_of(info, "audio")
    assert audio["codec_name"] == "opus"
    assert audio["sample_rate"] == str(SAMPLE_RATE)


@pytest.mark.parametrize(
    ("hdr_format", "expected_transfer"),
    [("hlg", "arib-std-b67"), ("pq", "smpte2084")],
)
def test_round_trip_av1_sdr_to_hdr_mp4(tmp_path: Path, hdr_format: str, expected_transfer: str):
    source = _make_synthetic_sdr_clip(tmp_path / "sdr.mkv")
    output = _run_round_trip(
        source,
        tmp_path / f"av1_sdr_to_{hdr_format}.mp4",
        container="mp4",
        video_codec="av1",
        video_bit_depth=10,
        sdr_to_hdr={"format": hdr_format, "strength": 0.5},
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "av1"
    assert video["pix_fmt"] == "yuv420p10le"
    _assert_bt2020_hdr(video, expected_transfer)
    _assert_frame_count(video)
    audio = _stream_of(info, "audio")
    assert audio["codec_name"] == "opus"


def test_round_trip_external_ffmpeg_prores_hq_mov(tmp_path: Path, external_bridge: MediaBridge):
    assert external_bridge.user is not None
    if "prores_ks" not in external_bridge.user.encoders:
        pytest.skip("installed FFmpeg lacks prores_ks")
    source = _make_synthetic_sdr_clip(tmp_path / "source.mkv")
    output = _run_round_trip(
        source,
        tmp_path / "prores_hq.mov",
        container="mov",
        video_codec="prores_hq",
        video_bit_depth=10,
        external_ffmpeg=external_bridge,
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "prores"
    assert video["codec_tag_string"] == "apch"
    assert video["profile"] == "HQ"
    assert video["pix_fmt"] == "yuv422p10le"
    _assert_bt709_limited(video, allow_missing_range=True)
    _assert_frame_count(video)

    audio = _stream_of(info, "audio")
    assert audio["codec_name"] == "pcm_s16le"
    assert audio["sample_rate"] == str(SAMPLE_RATE)
    assert audio["channels"] == 1


@pytest.mark.parametrize(
    ("container", "expected_audio"),
    [("mp4", "aac"), ("mov", "pcm_s16le")],
)
def test_round_trip_external_ffmpeg_hevc_10bit_sdr(
    tmp_path: Path, external_bridge: MediaBridge, container: str, expected_audio: str
):
    assert external_bridge.user is not None
    if "libx265" not in external_bridge.user.encoders:
        pytest.skip("installed FFmpeg lacks libx265")
    source = _make_synthetic_sdr_clip(tmp_path / "source.mkv")
    output = _run_round_trip(
        source,
        tmp_path / f"hevc10.{container}",
        container=container,
        video_codec="hevc",
        video_bit_depth=10,
        external_ffmpeg=external_bridge,
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "hevc"
    assert video["codec_tag_string"] == "hvc1"
    assert video["profile"] == "Main 10"
    assert video["pix_fmt"] == "yuv420p10le"
    _assert_bt709_limited(video)
    _assert_frame_count(video)

    audio = _stream_of(info, "audio")
    assert audio["codec_name"] == expected_audio
    assert audio["sample_rate"] == str(SAMPLE_RATE)


@pytest.mark.parametrize("container", ["mp4", "mov"])
@pytest.mark.parametrize(
    ("transfer_code", "expected_transfer"),
    [(18, "arib-std-b67"), (16, "smpte2084")],
)
def test_round_trip_external_ffmpeg_hevc_10bit_hdr(
    tmp_path: Path,
    external_bridge: MediaBridge,
    container: str,
    transfer_code: int,
    expected_transfer: str,
):
    assert external_bridge.user is not None
    if "libx265" not in external_bridge.user.encoders:
        pytest.skip("installed FFmpeg lacks libx265")
    source = _make_synthetic_hdr_clip(tmp_path / "hdr.mkv", transfer_code)
    output = _run_round_trip(
        source,
        tmp_path / f"hevc_hdr_{expected_transfer}.{container}",
        container=container,
        video_codec="hevc",
        video_bit_depth=10,
        hdr_mode="preserve",
        external_ffmpeg=external_bridge,
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "hevc"
    assert video["codec_tag_string"] == "hvc1"
    assert video["profile"] == "Main 10"
    assert video["pix_fmt"] == "yuv420p10le"
    _assert_bt2020_hdr(video, expected_transfer)
    _assert_frame_count(video)

    audio = _stream_of(info, "audio")
    assert audio["codec_name"] == ("pcm_s16le" if container == "mov" else "aac")
    assert audio["sample_rate"] == str(SAMPLE_RATE)


def test_round_trip_external_ffmpeg_h264_8bit_mp4(tmp_path: Path, external_bridge: MediaBridge):
    assert external_bridge.user is not None
    if "libx264" not in external_bridge.user.encoders:
        pytest.skip("installed FFmpeg lacks libx264")
    source = _make_synthetic_sdr_clip(tmp_path / "source.mkv")
    output = _run_round_trip(
        source,
        tmp_path / "h264_8bit.mp4",
        container="mp4",
        video_codec="h264",
        video_bit_depth=8,
        external_ffmpeg=external_bridge,
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "h264"
    assert video["codec_tag_string"] == "avc1"
    assert video["pix_fmt"] == "yuv420p"
    _assert_frame_count(video)

    audio = _stream_of(info, "audio")
    assert audio["codec_name"] == "aac"
    assert audio["sample_rate"] == str(SAMPLE_RATE)


def test_round_trip_macos_prores_hq_and_prores_422_mov(tmp_path: Path, macos_bridge: MediaBridge):
    assert macos_bridge.system is not None
    source = _make_synthetic_sdr_clip(tmp_path / "source.mkv")

    if not macos_bridge.system.can_encode("prores_hq", WIDTH, HEIGHT, fps=float(FPS_FRACTION)):
        pytest.skip("this Mac cannot encode ProRes 422 HQ at 64x64")
    hq = _run_macos_round_trip(
        source,
        tmp_path / "macos_hq.mov",
        container="mov",
        video_codec="prores_hq",
        video_bit_depth=10,
        macos_bridge=macos_bridge,
    )
    hq_info = _ffprobe(hq)
    hq_video = _stream_of(hq_info, "video")
    assert hq_video["codec_name"] == "prores"
    assert hq_video["codec_tag_string"] == "apch"
    assert hq_video["profile"] == "HQ"
    assert hq_video["pix_fmt"] == "yuv422p10le"
    _assert_bt709_limited(hq_video, allow_missing_range=True)
    _assert_frame_count(hq_video)
    hq_audio = _stream_of(hq_info, "audio")
    # ProRes HQ MOV copies native MOV PCM unchanged (native_player_audio_copy_supported).
    assert hq_audio["codec_name"] == "pcm_s16le"
    assert hq_audio["sample_rate"] == str(SAMPLE_RATE)

    if not macos_bridge.system.can_encode("prores", WIDTH, HEIGHT, fps=float(FPS_FRACTION)):
        pytest.skip("this Mac cannot encode ProRes 422 at 64x64")
    std = _run_macos_round_trip(
        source,
        tmp_path / "macos_422.mov",
        container="mov",
        video_codec="prores",
        video_bit_depth=8,
        macos_bridge=macos_bridge,
    )
    std_info = _ffprobe(std)
    std_video = _stream_of(std_info, "video")
    assert std_video["codec_name"] == "prores"
    assert std_video["codec_tag_string"] == "apcn"
    assert std_video["profile"] == "Standard"
    assert std_video["pix_fmt"] == "yuv422p10le"
    _assert_bt709_limited(std_video, allow_missing_range=True)
    _assert_frame_count(std_video)
    std_audio = _stream_of(std_info, "audio")
    # Whole-clip macOS streamed ProRes copies native MOV PCM unchanged via PyAV remux
    # (native_player_audio_copy_supported), matching external FFmpeg MOV exports.
    assert std_audio["codec_name"] == "pcm_s16le"
    assert std_audio["sample_rate"] == str(SAMPLE_RATE)


@pytest.mark.parametrize("container", ["mp4", "mov"])
def test_round_trip_macos_hevc_10bit_sdr(tmp_path: Path, macos_bridge: MediaBridge, container: str):
    source = _make_synthetic_sdr_clip(tmp_path / "source.mkv")
    output = _run_macos_round_trip(
        source,
        tmp_path / f"macos_hevc10.{container}",
        container=container,
        video_codec="hevc",
        video_bit_depth=10,
        macos_bridge=macos_bridge,
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "hevc"
    assert video["codec_tag_string"] == "hvc1"
    assert video["profile"] == "Main 10"
    assert video["pix_fmt"] == "yuv420p10le"
    _assert_bt709_limited(video)
    _assert_frame_count(video)
    audio = _stream_of(info, "audio")
    assert audio["codec_name"] == ("pcm_s16le" if container == "mov" else "aac")
    assert audio["sample_rate"] == str(SAMPLE_RATE)


@pytest.mark.parametrize("container", ["mp4", "mov"])
@pytest.mark.parametrize(
    ("transfer_code", "expected_transfer"),
    [(18, "arib-std-b67"), (16, "smpte2084")],
)
def test_round_trip_macos_hevc_10bit_hdr(
    tmp_path: Path,
    macos_bridge: MediaBridge,
    container: str,
    transfer_code: int,
    expected_transfer: str,
):
    source = _make_synthetic_hdr_clip(tmp_path / "hdr.mkv", transfer_code)
    output = _run_macos_round_trip(
        source,
        tmp_path / f"macos_hevc_hdr_{expected_transfer}.{container}",
        container=container,
        video_codec="hevc",
        video_bit_depth=10,
        hdr_mode="preserve",
        macos_bridge=macos_bridge,
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "hevc"
    assert video["codec_tag_string"] == "hvc1"
    assert video["profile"] == "Main 10"
    assert video["pix_fmt"] == "yuv420p10le"
    _assert_bt2020_hdr(video, expected_transfer)
    _assert_frame_count(video)
    audio = _stream_of(info, "audio")
    assert audio["codec_name"] == ("pcm_s16le" if container == "mov" else "aac")
    assert audio["sample_rate"] == str(SAMPLE_RATE)


def test_round_trip_macos_h264_8bit_mp4(tmp_path: Path, macos_bridge: MediaBridge):
    source = _make_synthetic_sdr_clip(tmp_path / "source.mkv")
    output = _run_macos_round_trip(
        source,
        tmp_path / "macos_h264.mp4",
        container="mp4",
        video_codec="h264",
        video_bit_depth=8,
        macos_bridge=macos_bridge,
    )
    info = _ffprobe(output)
    video = _stream_of(info, "video")
    assert video["codec_name"] == "h264"
    assert video["codec_tag_string"] == "avc1"
    assert video["pix_fmt"] == "yuv420p"
    _assert_frame_count(video)
    audio = _stream_of(info, "audio")
    # Whole-clip macOS streamed H.264 with keep_partial=True muxes PCM to AAC via the helper
    # (v4+), or remuxes via PyAV to Opus in MP4 on older helpers without mux support.
    expected_audio = (
        "aac" if macos_bridge.system and macos_bridge.system.muxes_soundtracks else "opus"
    )
    assert audio["codec_name"] == expected_audio
    assert audio["sample_rate"] == str(SAMPLE_RATE)


def test_8bit_sdr_bt709_source_preserves_matrix_and_tags_every_route(tmp_path: Path):
    from localsr.core.video_io import decode_timed_frames, encode_video

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("needs ffmpeg")
    ext_ff = load_external_ffmpeg(ffmpeg)

    src = tmp_path / "src_bt709.mkv"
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
            "testsrc2=size=160x90:rate=30:duration=0.1",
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
            str(src),
        ],
        check=True,
    )
    frames = list(decode_timed_frames(str(src)))
    ref_rgb = frames[0].rgb

    for label, cont, codec, eff in [
        ("av1", "mp4", "av1", None),
        ("vp9", "mkv", "vp9", None),
        ("h264", "mp4", "h264", ext_ff),
        ("hevc", "mp4", "hevc", ext_ff),
    ]:
        dst = tmp_path / f"bt709_{label}.{cont}"
        encode_video(
            frames,
            str(dst),
            fps=30.0,
            container_format=cont,
            video_codec=codec,
            width=160,
            height=90,
            external_ffmpeg=eff,
        )
        video = _stream_of(_ffprobe(dst), "video")
        assert video.get("color_primaries") == "bt709", f"{label}: {video}"
        assert video.get("color_transfer") == "bt709", f"{label}: {video}"
        assert video.get("color_space") == "bt709", f"{label}: {video}"
        assert video.get("color_range") == "tv", f"{label}: {video}"
        with av.open(str(dst)) as c:
            decoded_frame = next(c.decode(video=0))
            out_rgb_709 = decoded_frame.reformat(
                format="rgb24", src_colorspace="ITU709", dst_color_range=2
            ).to_ndarray()
            out_rgb_601 = decoded_frame.reformat(
                format="rgb24", src_colorspace="ITU601", dst_color_range=2
            ).to_ndarray()
        err_709 = float(np.abs(ref_rgb.astype(float) - out_rgb_709.astype(float)).mean())
        err_601 = float(np.abs(ref_rgb.astype(float) - out_rgb_601.astype(float)).mean())
        assert err_709 < 4.0, f"{label} shifted colours under BT.709 (err_709={err_709:.2f})"
        assert err_709 < err_601 / 2.0, (
            f"{label} did not encode with BT.709 (err_709={err_709:.2f}, err_601={err_601:.2f})"
        )


def test_8bit_sdr_full_range_and_untagged_hd_tags(tmp_path: Path):
    from localsr.core.video_io import decode_timed_frames, encode_video

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("needs ffmpeg")
    ext_ff = load_external_ffmpeg(ffmpeg)

    # 1. Full-range (yuvj420p / pc) source keeps full range and explicit tags.
    src_full = tmp_path / "src_full.mp4"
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
            "testsrc2=size=160x90:rate=30:duration=0.1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuvj420p",
            str(src_full),
        ],
        check=True,
    )
    full_frames = list(decode_timed_frames(str(src_full)))
    for label, codec, eff in [("av1", "av1", None), ("h264", "h264", ext_ff)]:
        dst = tmp_path / f"full_{label}.mp4"
        encode_video(
            full_frames,
            str(dst),
            fps=30.0,
            container_format="mp4",
            video_codec=codec,
            width=160,
            height=90,
            external_ffmpeg=eff,
        )
        video = _stream_of(_ffprobe(dst), "video")
        assert video.get("color_range") == "pc", f"{label}: {video}"
        assert video.get("color_space") not in (None, "", "unknown"), f"{label}: {video}"
        assert video.get("color_primaries") not in (None, "", "unknown"), f"{label}: {video}"
        assert video.get("color_transfer") not in (None, "", "unknown"), f"{label}: {video}"

    # 2. Untagged HD (1280x720) defaults to BT.709 and tags every route.
    src_hd = tmp_path / "src_untagged_hd.mkv"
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
            "testsrc2=size=1280x720:rate=30:duration=0.07",
            "-vf",
            "scale=out_color_matrix=bt709:out_range=tv",
            "-c:v",
            "ffv1",
            "-pix_fmt",
            "yuv420p",
            str(src_hd),
        ],
        check=True,
    )
    hd_frames = list(decode_timed_frames(str(src_hd)))
    for label, codec, eff in [("av1", "av1", None), ("h264", "h264", ext_ff)]:
        dst = tmp_path / f"hd_{label}.mp4"
        encode_video(
            hd_frames,
            str(dst),
            fps=30.0,
            container_format="mp4",
            video_codec=codec,
            width=1280,
            height=720,
            external_ffmpeg=eff,
        )
        video = _stream_of(_ffprobe(dst), "video")
        assert video.get("color_primaries") == "bt709", f"{label}: {video}"
        assert video.get("color_transfer") == "bt709", f"{label}: {video}"
        assert video.get("color_space") == "bt709", f"{label}: {video}"
        assert video.get("color_range") == "tv", f"{label}: {video}"
