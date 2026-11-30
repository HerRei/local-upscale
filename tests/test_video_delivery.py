"""Regression coverage for precision and image-sequence delivery."""

import json
import subprocess
import threading
from fractions import Fraction

import av
import numpy as np
import pytest
from PIL import Image

from localsr.core.video_io import decode_timed_frames, encode_video, probe_video_preview
from localsr.core.video_pipeline import VideoJobConfig, run_video_job


def gradient():
    ramp = np.rint(np.linspace(0, 65535, 1024)).astype(np.uint16)
    return np.repeat(np.tile(ramp.reshape(16, 64), (4, 1))[..., None], 3, axis=2)


def probe_stream(path):
    return json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_streams",
                "-of",
                "json",
                str(path),
            ]
        )
    )["streams"][0]


def luma_codes(path):
    with av.open(str(path)) as container:
        frame = next(container.decode(video=0))
        dtype = np.dtype("<u2") if frame.format.components[0].bits > 8 else np.uint8
        plane = frame.planes[0]
        return np.unique(np.frombuffer(plane, dtype).reshape(64, -1)[:, :64]).size


def test_sdr_gradient_preserves_pipeline_precision(tmp_path):
    import tifffile

    source = tmp_path / "source"
    source.mkdir()
    tifffile.imwrite(source / "frame0001.tiff", gradient(), photometric="rgb")
    for depth in (8, 10):
        path = tmp_path / f"ramp-{depth}.mkv"
        run_video_job(
            VideoJobConfig(
                video_path=str(source),
                output_video_path=str(path),
                model_path="",
                model_info=None,
                device_str="cpu",
                precision_str="fp32",
                tile_size=64,
                halo=0,
                safe_memory=True,
                video_codec="ffv1",
                container="mkv",
                video_bit_depth=depth,
            ),
            object(),
            threading.Event(),
        )
    old_count = luma_codes(tmp_path / "ramp-8.mkv")
    new_count = luma_codes(tmp_path / "ramp-10.mkv")
    print(f"gradient decoded luma codes: 8-bit={old_count}, 10-bit={new_count}")
    assert old_count <= 256
    assert new_count > 800
    stream = probe_stream(tmp_path / "ramp-10.mkv")
    assert stream["pix_fmt"] == "yuv444p10le"
    assert stream["bits_per_raw_sample"] == "10"
    assert [stream[key] for key in ("color_space", "color_transfer", "color_primaries")] == [
        "bt709"
    ] * 3
    assert stream["color_range"] == "tv"


def test_av1_sdr_10_bit_tags_and_decode(tmp_path):
    path = tmp_path / "delivery.mp4"
    encode_video(
        [gradient()] * 2,
        str(path),
        fps=24,
        width=64,
        height=64,
        video_codec="av1",
        video_bit_depth=10,
        encoder_threads=2,
    )
    stream = probe_stream(path)
    assert stream["pix_fmt"] == "yuv420p10le"
    assert [stream[key] for key in ("color_space", "color_transfer", "color_primaries")] == [
        "bt709"
    ] * 3
    assert stream["color_range"] == "tv"
    assert len(list(decode_timed_frames(str(path), high_depth=True))) == 2


@pytest.mark.parametrize(
    ("codec", "extension", "pixel_format"),
    [("png16", "png", "rgb48be"), ("tiff16", "tiff", "rgb48le")],
)
def test_sequence_delivery_round_trip(tmp_path, codec, extension, pixel_format):
    path = tmp_path / "delivery.frames"
    original = gradient()
    encode_video(
        [original, original],
        str(path),
        fps=24000 / 1001,
        width=64,
        height=64,
        container_format="sequence",
        video_codec=codec,
    )
    first = path / f"frame_000001.{extension}"
    second = path / f"frame_000002.{extension}"
    assert first.is_file() and second.is_file()
    assert probe_stream(first)["pix_fmt"] == pixel_format
    sidecar = json.loads((path / "sequence.json").read_text())
    assert sidecar["frame_rate"] == "24000/1001"
    assert sidecar["color"] == {
        "primaries": "bt709",
        "transfer": "bt709",
        "matrix": "rgb",
        "range": "full",
    }
    probe, preview = probe_video_preview(str(first), image_sequence=True)
    assert probe.frame_count == 2 and probe.fps == pytest.approx(24000 / 1001)
    assert preview.startswith(b"\xff\xd8")
    frames = list(decode_timed_frames(str(path), high_depth=True))
    assert frames[1].timestamp == Fraction(1001, 24000)
    np.testing.assert_array_equal(np.rint(frames[0].rgb * 65535).astype(np.uint16), original)
    with pytest.raises(FileExistsError):
        encode_video(
            [original],
            str(path),
            fps=24,
            width=64,
            height=64,
            container_format="sequence",
            video_codec=codec,
        )
    assert second.is_file()


def test_sequence_import_default_override_and_gap(tmp_path):
    for number in (3, 4):
        Image.new("RGB", (64, 64), (17, 31, 53)).save(tmp_path / f"take.{number:04}.png")
    first = tmp_path / "take.0003.png"
    assert probe_video_preview(str(tmp_path))[0].fps == 24
    frames = list(decode_timed_frames(str(first), image_sequence=True, sequence_fps=30))
    assert len(frames) == 2 and frames[1].timestamp == Fraction(1, 30)
    assert frames[0].rgb[0, 0].tolist() == [17, 31, 53]
    (tmp_path / "take.0004.png").rename(tmp_path / "take.0005.png")
    with pytest.raises(ValueError, match=r"missing frame 0004"):
        probe_video_preview(str(first), image_sequence=True)


@pytest.mark.parametrize(
    ("codec", "container", "profile", "pix_fmt"),
    [
        ("hevc", "mp4", "Main 10", "yuv420p10le"),
        ("prores_hq", "mov", "HQ", "yuv422p10le"),
    ],
)
def test_external_intermediate_profiles_and_decode(tmp_path, codec, container, profile, pix_fmt):
    import shutil

    from localsr.core.external_ffmpeg import load_external_ffmpeg

    external = load_external_ffmpeg(shutil.which("ffmpeg"))
    assert external is not None
    path = tmp_path / f"external.{container}"
    encode_video(
        [gradient()] * 2,
        str(path),
        fps=24,
        width=64,
        height=64,
        video_codec=codec,
        video_bit_depth=10,
        container_format=container,
        external_ffmpeg=external,
    )
    stream = probe_stream(path)
    assert stream["profile"] == profile
    assert stream["pix_fmt"] == pix_fmt
    assert [stream[key] for key in ("color_space", "color_transfer", "color_primaries")] == [
        "bt709"
    ] * 3
    assert stream["color_range"] == "tv"
    raw = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", pix_fmt, "-"]
    )
    samples = 64 * 64 * (3 if pix_fmt == "yuv420p10le" else 4)
    assert len(raw) == samples * 2
    assert np.unique(np.frombuffer(raw, "<u2")[: 64 * 64]).size > 256


def test_sequence_wav_is_trimmed_and_exact_video_intervals_round_trip(tmp_path):
    import wave

    from localsr.core.video_io import TimedVideoFrame

    source = tmp_path / "source.wav"
    samples = np.arange(12000, dtype="<i2")
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        wav.writeframes(samples.tobytes())
    path = tmp_path / "delivery.frames"
    time_base = Fraction(1, 40)
    frames = [
        TimedVideoFrame(0, gradient(), 2 * time_base, time_base, time_base),
        TimedVideoFrame(1, gradient(), 3 * time_base, 2 * time_base, time_base),
    ]
    encode_video(
        frames,
        str(path),
        fps=24,
        width=64,
        height=64,
        video_codec="png16",
        container_format="sequence",
        audio_source=str(source),
    )
    decoded = list(decode_timed_frames(str(path)))
    assert [frame.timestamp for frame in decoded] == [Fraction(0), time_base]
    assert [frame.duration for frame in decoded] == [time_base, 2 * time_base]
    with wave.open(str(path / "audio.wav"), "rb") as wav:
        assert wav.getframerate() == 48000
        np.testing.assert_array_equal(
            np.frombuffer(wav.readframes(10000), "<i2"), samples[2400:6000]
        )
    with av.open(str(path / "audio.wav")) as wav:
        assert sum(frame.samples for frame in wav.decode(audio=0)) == 3600


def test_high_depth_restoration_requests_float_and_survives_resize(tmp_path):
    from types import SimpleNamespace

    class IdentityUpscaler:
        def load_model(self, *args):
            assert args[2] == "fp32"

        def process_frame(self, *, img_tensor, float_output, **_):
            assert float_output
            assert np.unique(img_tensor[0].numpy()).size > 256
            return np.repeat(np.repeat(img_tensor.numpy(), 4, axis=1), 4, axis=2)

    source = tmp_path / "source.frames"
    encode_video(
        [gradient()],
        str(source),
        fps=24,
        width=64,
        height=64,
        video_codec="png16",
        container_format="sequence",
    )
    path = tmp_path / "restored.mkv"
    run_video_job(
        VideoJobConfig(
            video_path=str(source),
            output_video_path=str(path),
            model_path="unused",
            model_info=SimpleNamespace(scale=4, architecture="HAT"),
            device_str="cpu",
            precision_str="fp16",
            tile_size=64,
            halo=0,
            safe_memory=True,
            video_codec="ffv1",
            container="mkv",
            video_bit_depth=10,
            output_scale=2,
        ),
        IdentityUpscaler(),
        threading.Event(),
    )
    stream = probe_stream(path)
    assert (stream["width"], stream["height"], stream["pix_fmt"]) == (128, 128, "yuv444p10le")
    with av.open(str(path)) as result:
        frame = next(result.decode(video=0))
        assert np.unique(frame.to_ndarray(format="rgb48le")[..., 0]).size > 800


def test_numbered_frames_discard_on_cancel_and_detect_missing_tail(tmp_path):
    cancel = threading.Event()
    destination = tmp_path / "cancelled.frames"

    def interrupted():
        yield gradient()
        cancel.set()
        yield gradient()

    with pytest.raises(InterruptedError):
        encode_video(
            interrupted(), str(destination), fps=24, width=64, height=64,
            video_codec="png16", container_format="sequence", cancel_event=cancel,
        )
    assert not destination.exists()
    assert list(tmp_path.iterdir()) == []

    encode_video(
        [gradient()] * 2, str(destination), fps=24, width=64, height=64,
        video_codec="tiff16", container_format="sequence",
    )
    (destination / "frame_000002.tiff").unlink()
    with pytest.raises(ValueError, match="missing frame 000002"):
        probe_video_preview(str(destination))


def test_sequence_request_and_cli_options_accept_delivery_fields(tmp_path):
    from localsr.automation import _processing_kwargs, _validate_automation_args, build_parser
    from localsr.protocol.messages import MediaProbeRequest
    from localsr.worker.request_validation import InvalidRequest, validate_probe

    arguments = build_parser().parse_args([
        "process", str(tmp_path), "--output", str(tmp_path / "exports"),
        "--image-sequence", "--sequence-fps", "25", "--video-container", "sequence",
        "--video-codec", "tiff16", "--video-bit-depth", "10",
    ])
    _validate_automation_args(arguments)
    options = _processing_kwargs(arguments, "cpu")
    assert options["image_sequence"] and options["sequence_fps"] == 25
    assert options["video_codec"] == "tiff16" and options["video_bit_depth"] == 10
    probe = json.loads(MediaProbeRequest(str(tmp_path), image_sequence=True, sequence_fps=25).to_json())
    validate_probe(probe["data"])
    with pytest.raises(InvalidRequest):
        validate_probe({**probe["data"], "sequence_fps": 0})
