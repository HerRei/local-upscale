"""Regression coverage for precision and image-sequence delivery."""

import json
import shutil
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
    binary = shutil.which("ffprobe")
    if binary is None:
        with av.open(str(path)) as container:
            context = container.streams.video[0].codec_context
            frame = next(container.decode(video=0))
            return {
                "profile": context.profile,
                "pix_fmt": frame.format.name,
                "width": frame.width,
                "height": frame.height,
                "bits_per_raw_sample": str(frame.format.components[0].bits),
                "color_space": "bt709" if frame.colorspace == 1 else None,
                "color_transfer": "bt709" if frame.color_trc == 1 else None,
                "color_primaries": "bt709" if frame.color_primaries == 1 else None,
                "color_range": "tv" if frame.color_range == 1 else None,
            }
    return json.loads(
        subprocess.check_output(
            [
                binary,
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
    source = tmp_path / "source.mkv"
    # Supply a 10-bit SDR video even on a checkout whose pipeline can only export bytes.
    with av.open(str(source), "w", format="matroska") as output:
        stream = output.add_stream("ffv1", rate=24)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv444p10le"
        context = stream.codec_context
        context.color_primaries = context.color_trc = context.colorspace = context.color_range = 1
        frame = av.VideoFrame.from_ndarray(gradient(), format="rgb48le").reformat(
            format=stream.pix_fmt, dst_colorspace="ITU709", src_color_range=2, dst_color_range=1
        )
        frame.pts = 0
        for packet in [*stream.encode(frame), *stream.encode()]:
            output.mux(packet)
    source_count = luma_codes(source)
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
    print(
        f"gradient decoded luma codes: source={source_count}, 8-bit={old_count}, 10-bit={new_count}"
    )
    assert old_count <= 256
    assert new_count >= source_count - 5 > 800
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


@pytest.mark.parametrize("extension", ["png", "tiff"])
def test_sequence_import_default_override_and_gap(tmp_path, extension):
    for number in (3, 4):
        Image.new("RGB", (64, 64), (17, 31, 53)).save(tmp_path / f"take.{number:04}.{extension}")
    first = tmp_path / f"take.0003.{extension}"
    assert probe_video_preview(str(tmp_path))[0].fps == 24
    frames = list(decode_timed_frames(str(first), image_sequence=True, sequence_fps=30))
    assert len(frames) == 2 and frames[1].timestamp == Fraction(1, 30)
    assert frames[0].rgb[0, 0].tolist() == [17, 31, 53]
    (tmp_path / f"take.0004.{extension}").rename(tmp_path / f"take.0005.{extension}")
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
    from localsr.core.external_ffmpeg import load_external_ffmpeg

    binary = shutil.which("ffmpeg")
    if binary is None:
        pytest.skip("needs a user-installed FFmpeg")
    external = load_external_ffmpeg(binary)
    assert external is not None
    required = "libx265" if codec == "hevc" else "prores_ks"
    if required not in external.encoders:
        pytest.skip(f"installed FFmpeg lacks {required}")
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
    assert_main10_or_prores(path, profile, pix_fmt)


def test_automatic_sdr_main10_avoids_an_old_macos_helper():
    from localsr.core.media_bridge import MediaBridge, automatic_video_codec
    from localsr.core.system_codecs import SystemCodecs

    old_helper = MediaBridge(system=SystemCodecs("/unused", 1))
    new_helper = MediaBridge(system=SystemCodecs("/unused", 2))
    assert automatic_video_codec(old_helper, "mp4", "tone_map", 8) == "hevc"
    assert automatic_video_codec(old_helper, "mp4", "tone_map", 10) == "av1"
    assert automatic_video_codec(new_helper, "mp4", "tone_map", 10) == "hevc"


def assert_main10_or_prores(path, profile, pix_fmt):
    stream = probe_stream(path)
    assert stream["profile"] == profile
    assert stream["pix_fmt"] == pix_fmt
    assert [stream[key] for key in ("color_space", "color_transfer", "color_primaries")] == [
        "bt709"
    ] * 3
    if profile == "HQ":
        # ProRes carries limited range without a flag: FFmpeg 6.1's ffprobe reports no
        # color_range for it (the PyAV fallback reports "tv"); what it must never say is full.
        assert stream.get("color_range") in {"tv", None}
    else:
        assert stream["color_range"] == "tv"
    binary = shutil.which("ffmpeg")
    if binary is None:
        assert len(list(decode_timed_frames(str(path), high_depth=True))) == 2
        assert luma_codes(path) > 256
        return
    raw = subprocess.check_output(
        [binary, "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", pix_fmt, "-"]
    )
    samples_per_frame = 64 * 64 * (3 if pix_fmt == "yuv420p10le" else 4) // 2
    assert len(raw) == 2 * samples_per_frame * np.dtype("<u2").itemsize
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
            interrupted(),
            str(destination),
            fps=24,
            width=64,
            height=64,
            video_codec="png16",
            container_format="sequence",
            cancel_event=cancel,
        )
    assert not destination.exists()
    assert list(tmp_path.iterdir()) == []

    encode_video(
        [gradient()] * 2,
        str(destination),
        fps=24,
        width=64,
        height=64,
        video_codec="tiff16",
        container_format="sequence",
    )
    (destination / "frame_000002.tiff").unlink()
    with pytest.raises(ValueError, match="missing frame 000002"):
        probe_video_preview(str(destination))


def test_sequence_manifest_detects_missing_first_frame(tmp_path):
    destination = tmp_path / "delivery.frames"
    encode_video(
        [gradient()] * 2,
        str(destination),
        fps=24,
        width=64,
        height=64,
        video_codec="png16",
        container_format="sequence",
    )
    (destination / "frame_000001.png").unlink()
    for source in (destination, destination / "frame_000002.png"):
        with pytest.raises(ValueError, match="missing the first frame"):
            probe_video_preview(str(source), image_sequence=True)


def test_sequence_request_and_cli_options_accept_delivery_fields(tmp_path):
    from localsr.automation import (
        _processing_kwargs,
        _validate_automation_args,
        build_automation_parser,
    )
    from localsr.protocol.messages import MediaProbeRequest
    from localsr.worker.request_validation import InvalidRequest, validate_probe

    arguments = build_automation_parser().parse_args(
        [
            "process",
            str(tmp_path),
            "--output",
            str(tmp_path / "exports"),
            "--image-sequence",
            "--sequence-fps",
            "25",
            "--video-container",
            "sequence",
            "--video-codec",
            "tiff16",
            "--video-bit-depth",
            "10",
        ]
    )
    _validate_automation_args(arguments)
    options = _processing_kwargs(arguments, "cpu")
    assert options["image_sequence"] and options["sequence_fps"] == 25
    assert options["video_codec"] == "tiff16" and options["video_bit_depth"] == 10
    probe = json.loads(
        MediaProbeRequest(str(tmp_path), image_sequence=True, sequence_fps=25).to_json()
    )
    validate_probe(probe["data"])
    with pytest.raises(InvalidRequest):
        validate_probe({**probe["data"], "sequence_fps": 0})


def test_worker_probes_sequence_and_exports_trim_with_its_source_rate(
    tmp_path, monkeypatch, capsys
):
    from localsr.protocol.messages import MediaProbeRequest, VideoJobRequest
    from localsr.worker.request_validation import validate_video_job
    from localsr.worker.server import WorkerServer

    source = tmp_path / "source"
    source.mkdir()
    for number in (1, 2):
        Image.new("RGB", (64, 64), (number, 31, 53)).save(source / f"shot{number:04d}.png")
    selected = str(source / "shot0001.png")
    worker = WorkerServer()
    destination = tmp_path / "export.frames"
    request = VideoJobRequest(
        job_id="sequence-export",
        model_path="",
        video_path=selected,
        output_video_path=str(destination),
        device="cpu",
        precision="fp32",
        tile_size=64,
        halo=0,
        container="sequence",
        crf=18,
        video_codec="png16",
        fps=None,
        safe_memory=True,
        preview_enabled=False,
        output_scale=1,
        stages=[{"step": "deinterlace", "params": {"mode": "detect"}}],
        image_sequence=True,
        sequence_fps=30,
        start_frame=1,
        end_frame=1,
    )
    monkeypatch.setattr(worker, "reader_thread_func", lambda: None)
    worker.message_queue.put(
        json.loads(MediaProbeRequest(selected, image_sequence=True, sequence_fps=30).to_json())
    )
    worker.message_queue.put({"type": "shutdown_request", "data": {}})
    worker.run()
    responses = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    media = next(message["data"] for message in responses if message["type"] == "media_info")
    assert (media["media_kind"], media["frame_count"], media["fps"]) == ("video", 2, 30)
    data = json.loads(request.to_json())["data"]
    validate_video_job(data)
    WorkerServer()._run_video_job(request.job_id, data)
    exported = list(decode_timed_frames(str(destination)))
    assert len(exported) == 1 and exported[0].duration == Fraction(1, 30)
    assert exported[0].rgb[0, 0].tolist() == [2, 31, 53]


def test_the_engine_names_its_video_delivery_features():
    """The window gates 10-bit SDR, sequence export and sequence import on these names."""
    from localsr.worker.server import _engine_features

    features = _engine_features([])
    for name in ("video_high_depth_sdr", "video_sequence_output", "video_sequence_input"):
        assert name in features
    assert len(features) == len(set(features))
