"""Regression coverage for precision and image-sequence delivery."""

import json
import shutil
import subprocess
import threading
from fractions import Fraction
from pathlib import Path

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


def _write_flac_audio_mkv(path, *, tracks: int = 2, duration_seconds: float = 1.2) -> None:
    rate = 48000
    chunk = 1024
    total_samples = int(rate * duration_seconds)
    with av.open(str(path), mode="w", format="matroska") as container:
        streams = []
        for idx in range(tracks):
            layout = "mono" if idx == 0 else "stereo"
            stream = container.add_stream("flac", rate=rate)
            stream.layout = layout
            streams.append((stream, 1 if layout == "mono" else 2, 440.0 * (idx + 1)))
        for start in range(0, total_samples, chunk):
            count = min(chunk, total_samples - start)
            t = (np.arange(start, start + count, dtype=np.float32)) / rate
            for stream, channels, freq in streams:
                wave = (0.2 * np.sin(2 * np.pi * freq * t) * 32767).astype(np.int16)
                samples = wave[None, :] if channels == 1 else np.repeat(wave[None, :], 2, axis=0)
                frame = av.AudioFrame.from_ndarray(
                    samples,
                    format="s16p" if channels > 1 else "s16",
                    layout="mono" if channels == 1 else "stereo",
                )
                frame.sample_rate = rate
                frame.pts = start
                frame.time_base = Fraction(1, rate)
                for packet in stream.encode(frame):
                    container.mux(packet)
        for stream, _, _ in streams:
            for packet in stream.encode():
                container.mux(packet)


def _write_video_with_index1_srt_mkv(path, *, duration_seconds: float = 1.2) -> None:
    import io

    srt = (
        b"1\n00:00:00,000 --> 00:00:00,450\nHello index 1\n\n"
        b"2\n00:00:00,600 --> 00:00:01,000\nSecond cue\n"
    )
    fps = 10
    frame_count = int(round(duration_seconds * fps))
    with (
        av.open(io.BytesIO(srt), format="srt") as sub_in,
        av.open(str(path), mode="w", format="matroska") as out,
    ):
        v_stream = out.add_stream("libvpx-vp9", rate=fps)
        v_stream.width = v_stream.height = 64
        v_stream.pix_fmt = "yuv420p"
        s_in = sub_in.streams.subtitles[0]
        s_out = out.add_stream_from_template(s_in)
        s_out.metadata["language"] = "eng"
        a_stream = out.add_stream("libopus", rate=48000)
        a_stream.layout = "mono"
        for idx in range(frame_count):
            frame = av.VideoFrame.from_ndarray(
                np.full((64, 64, 3), (idx * 20) % 255, dtype=np.uint8), format="rgb24"
            )
            frame.pts = idx
            for packet in v_stream.encode(frame):
                out.mux(packet)
        for packet in v_stream.encode():
            out.mux(packet)
        for packet in sub_in.demux(s_in):
            if packet.pts is not None or packet.dts is not None:
                packet.stream = s_out
                out.mux(packet)
        samples = np.zeros((1, int(48000 * duration_seconds)), dtype=np.float32)
        for start in range(0, samples.shape[1], 960):
            af = av.AudioFrame.from_ndarray(
                samples[:, start : start + 960], format="flt", layout="mono"
            )
            af.sample_rate = 48000
            af.pts = start
            af.time_base = Fraction(1, 48000)
            for packet in a_stream.encode(af):
                out.mux(packet)
        for packet in a_stream.encode():
            out.mux(packet)


def _decode_subtitle_dialogues(path) -> list[tuple[float, str]]:
    with av.open(str(path)) as container:
        sub = container.streams.subtitles[0]
        results = []
        for packet in container.demux(sub):
            if packet.pts is None and packet.dts is None:
                continue
            pts_sec = float(packet.pts * packet.time_base) if packet.pts is not None else 0.0
            for item in packet.decode():
                dialogue = getattr(item, "dialogue", b"")
                if dialogue:
                    results.append((pts_sec, dialogue.decode("utf-8", errors="ignore")))
        return results


def test_cleaned_audio_and_subtitle_index_collision_remux(tmp_path):
    """ENG-06 & ENG-12: two cleaned FLAC tracks colliding with subtitle index 1 across
    streamed MP4/MOV and bundled MP4/MKV exports."""
    from localsr.core.media_bridge import MediaBridge
    from localsr.core.video_io import TimedVideoFrame

    original = tmp_path / "original.mkv"
    cleaned = tmp_path / "cleaned_audio.mkv"
    _write_video_with_index1_srt_mkv(original)
    _write_flac_audio_mkv(cleaned, tracks=2)

    with av.open(str(original)) as orig_c, av.open(str(cleaned)) as clean_c:
        assert [s.index for s in orig_c.streams.subtitles] == [1]
        assert [s.index for s in clean_c.streams.audio] == [0, 1]
        assert [s.codec_context.name for s in clean_c.streams.audio] == ["flac", "flac"]

    class StubSystem:
        def encoder_for(self, codec, *, container="mp4", **_kw):
            if (codec, container) in {("hevc", "mp4"), ("hevc", "mov")}:
                return "stub"
            raise RuntimeError(f"unsupported {(codec, container)}")

        def encode_frames(self, frames, final, *, container, audio=None, **_kw):
            assert audio is None
            items = list(frames)
            with av.open(str(final), mode="w", format="mov" if container == "mov" else "mp4") as c:
                stream = c.add_stream("mpeg4", rate=10)
                stream.width = stream.height = 64
                stream.pix_fmt = "yuv420p"
                origin = items[0].timestamp
                for item in items:
                    vf = av.VideoFrame.from_ndarray(item.rgb, format="rgb24")
                    vf.pts = int(round((item.timestamp - origin) * 10))
                    vf.time_base = Fraction(1, 10)
                    for pkt in stream.encode(vf):
                        c.mux(pkt)
                for pkt in stream.encode():
                    c.mux(pkt)
            return len(items)

    def make_frames(start_index: int = 0, count: int = 12):
        rgb = np.full((64, 64, 3), 80, dtype=np.uint8)
        return [
            TimedVideoFrame(i, rgb, Fraction(start_index + i, 10), Fraction(1, 10), Fraction(1, 10))
            for i in range(count)
        ]

    bridge = MediaBridge(system=StubSystem())

    # 1. Streamed system MP4 with keep_partial=True and reencode_audio=True:
    #    must forward reencode_audio (Opus, not raw FLAC), convert index-1 SRT to mov_text,
    #    and keep exactly the 2 cleaned tracks without duplicates.
    streamed_mp4 = tmp_path / "streamed.mp4"
    encode_video(
        iter(make_frames()),
        str(streamed_mp4),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        container_format="mp4",
        audio_source=str(cleaned),
        subtitle_source=str(original),
        reencode_audio=True,
        external_ffmpeg=bridge,
        stream_to_system=True,
        keep_partial=True,
    )
    with av.open(str(streamed_mp4)) as out:
        assert len(out.streams.video) == 1
        assert [s.codec_context.name for s in out.streams.audio] == ["opus", "opus"]
        assert len(out.streams.subtitles) == 1
        assert out.streams.subtitles[0].codec_context.name == "mov_text"
        assert out.streams.subtitles[0].metadata.get("language") == "eng"
    assert [text for _, text in _decode_subtitle_dialogues(streamed_mp4)] == [
        "Hello index 1",
        "Second cue",
    ]

    # 2. Streamed system MOV with keep_partial=True and reencode_audio=True:
    #    MOV destination policy converts cleaned FLAC to pcm_s16le and SRT to mov_text.
    streamed_mov = tmp_path / "streamed.mov"
    encode_video(
        iter(make_frames()),
        str(streamed_mov),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        container_format="mov",
        audio_source=str(cleaned),
        subtitle_source=str(original),
        reencode_audio=True,
        external_ffmpeg=bridge,
        stream_to_system=True,
        keep_partial=True,
    )
    with av.open(str(streamed_mov)) as out:
        assert len(out.streams.video) == 1
        assert [s.codec_context.name for s in out.streams.audio] == ["pcm_s16le", "pcm_s16le"]
        assert len(out.streams.subtitles) == 1
        assert out.streams.subtitles[0].codec_context.name == "mov_text"
    assert [text for _, text in _decode_subtitle_dialogues(streamed_mov)] == [
        "Hello index 1",
        "Second cue",
    ]

    # 3. Bundled trimmed MP4 (starting at 0.5s): verifies collision fix AND trim alignment.
    trimmed_mp4 = tmp_path / "trimmed.mp4"
    encode_video(
        iter(make_frames(start_index=5, count=7)),
        str(trimmed_mp4),
        fps=10.0,
        width=64,
        height=64,
        video_codec="vp9",
        container_format="mp4",
        audio_source=str(cleaned),
        subtitle_source=str(original),
        reencode_audio=True,
    )
    with av.open(str(trimmed_mp4)) as out:
        assert len(out.streams.video) == 1
        assert [s.codec_context.name for s in out.streams.audio] == ["opus", "opus"]
        assert len(out.streams.subtitles) == 1
        assert out.streams.subtitles[0].codec_context.name == "mov_text"
    trimmed_cues = _decode_subtitle_dialogues(trimmed_mp4)
    assert [text for _, text in trimmed_cues] == ["Second cue"]
    assert abs(trimmed_cues[0][0] - 0.1) < 0.05

    # 4. Bundled MKV with reencode_audio=True: MKV keeps both cleaned FLAC tracks losslessly
    #    and preserves the subtitle stream without duplicates.
    bundled_mkv = tmp_path / "bundled.mkv"
    encode_video(
        iter(make_frames()),
        str(bundled_mkv),
        fps=10.0,
        width=64,
        height=64,
        video_codec="vp9",
        container_format="mkv",
        audio_source=str(cleaned),
        subtitle_source=str(original),
        reencode_audio=True,
    )
    with av.open(str(bundled_mkv)) as out:
        assert len(out.streams.video) == 1
        assert [s.codec_context.name for s in out.streams.audio] == ["flac", "flac"]
        assert len(out.streams.subtitles) == 1
        assert out.streams.subtitles[0].codec_context.name in {"srt", "subrip"}
    assert [text for _, text in _decode_subtitle_dialogues(bundled_mkv)] == [
        "Hello index 1",
        "Second cue",
    ]


def _write_surround_audio_mkv(
    path, layout_name: str, *, rate: int = 48000, duration_seconds: float = 0.6, codec: str = "flac"
) -> tuple[list[str], list[int]]:
    layout = av.AudioLayout(layout_name)
    names = [channel.name for channel in layout.channels]
    channels = len(names)
    total_samples = int(round(rate * duration_seconds))
    spacing = max(960, (total_samples - 2400) // max(1, channels))
    impulses = [1200 + idx * spacing for idx in range(channels)]
    interleaved = np.zeros((1, total_samples * channels), dtype=np.float32)
    burst_len = 96
    t = np.arange(burst_len, dtype=np.float32) / rate
    burst = 0.6 * np.sin(2.0 * np.pi * 1000.0 * t)
    for ch, pos in enumerate(impulses):
        channel_burst = burst
        if layout_name in ("6.1", "7 channels") and ch == 3:
            # Opus surround mapping family 1 band-limits the LFE channel.
            lfe_t = np.arange(rate // 100, dtype=np.float32) / rate
            channel_burst = 0.6 * np.sin(2.0 * np.pi * 100.0 * lfe_t)
        stop = (pos + len(channel_burst)) * channels + ch
        interleaved[0, pos * channels + ch : stop : channels] = channel_burst
    if codec == "pcm_s16le":
        pcm = (interleaved * (2**15)).astype(np.int16)
        sample_format = "s16"
    else:
        pcm = (interleaved * (2**30)).astype(np.int32)
        sample_format = "s32"
    with av.open(str(path), mode="w", format="matroska") as container:
        stream = container.add_stream(codec, rate=rate)
        stream.layout = layout_name
        stream.format = sample_format
        frame = av.AudioFrame.from_ndarray(pcm, format=sample_format, layout=layout_name)
        frame.sample_rate = rate
        frame.pts = 0
        frame.time_base = Fraction(1, rate)
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return names, impulses


def _decode_audio_mapping(
    path,
    src_names: list[str],
    impulses: list[int],
    *,
    threshold: float = 0.08,
) -> tuple[str, str, float, dict[str, list[str]]]:
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        codec_name = stream.codec_context.name
        layout_name = stream.codec_context.layout.name
        dst_names = [channel.name for channel in stream.codec_context.layout.channels]
        n_dst = len(dst_names)
        chunks = []
        rate = stream.codec_context.sample_rate
        for frame in container.decode(stream):
            arr = frame.to_ndarray()
            if frame.format.is_planar:
                arr = arr.T
            else:
                arr = arr.reshape(-1, n_dst)
            chunks.append(arr.astype(np.float32))
        pcm = np.concatenate(chunks, axis=0)
        if chunks and pcm.dtype == np.float32 and np.max(np.abs(pcm)) > 2.0:
            pcm = pcm / 32768.0
        duration = (
            float(stream.duration * stream.time_base)
            if stream.duration is not None and stream.time_base is not None
            else len(pcm) / rate
        )
        mapping: dict[str, list[str]] = {}
        for ch, pos in enumerate(impulses):
            window = np.abs(pcm[pos : pos + 1000])
            peaks = np.max(window, axis=0)
            mapping[src_names[ch]] = [dst_names[i] for i in range(n_dst) if peaks[i] > threshold]
        return codec_name, layout_name, duration, mapping


def _tiny_rgb_frames(count: int = 6, fps: int = 10):
    from localsr.core.video_io import TimedVideoFrame

    rgb = np.full((64, 64, 3), 80, dtype=np.uint8)
    return [
        TimedVideoFrame(i, rgb, Fraction(i, fps), Fraction(1, fps), Fraction(1, fps))
        for i in range(count)
    ]


@pytest.mark.parametrize(
    ("src_layout", "expected_layout", "expected_mapping", "expect_note"),
    [
        (
            "5.0",
            "5.0",
            {name: [name] for name in ("FL", "FR", "FC", "BL", "BR")},
            False,
        ),
        (
            "6.1",
            "6.1",
            {name: [name] for name in ("FL", "FR", "FC", "LFE", "BC", "SL", "SR")},
            False,
        ),
        (
            "5 channels",
            "5.0",
            {name: [name] for name in ("FL", "FR", "FC", "BL", "BR")},
            False,
        ),
        (
            "7 channels",
            "6.1",
            {name: [name] for name in ("FL", "FR", "FC", "LFE", "BC", "SL", "SR")},
            False,
        ),
        (
            "5.1(side)",
            "5.1",
            {
                "FL": ["FL"],
                "FR": ["FR"],
                "FC": ["FC"],
                "LFE": ["LFE"],
                "SL": ["BL"],
                "SR": ["BR"],
            },
            False,
        ),
        (
            "quad(side)",
            "quad",
            {"FL": ["FL"], "FR": ["FR"], "SL": ["BL"], "SR": ["BR"]},
            False,
        ),
        (
            "2.1",
            "stereo",
            {"FL": ["FL"], "FR": ["FR"], "LFE": []},
            True,
        ),
        (
            "3.1",
            "stereo",
            {"FL": ["FL"], "FR": ["FR"], "FC": ["FL", "FR"], "LFE": []},
            True,
        ),
        (
            "4.0",
            "stereo",
            {"FL": ["FL"], "FR": ["FR"], "FC": ["FL", "FR"], "BC": ["FL", "FR"]},
            True,
        ),
        (
            "5.0(side)",
            "stereo",
            {
                "FL": ["FL"],
                "FR": ["FR"],
                "FC": ["FL", "FR"],
                "SL": ["FL"],
                "SR": ["FR"],
            },
            True,
        ),
    ],
)
def test_opus_normalizes_equivalent_and_downmixes_unsupported_surround_layouts(
    tmp_path, src_layout, expected_layout, expected_mapping, expect_note
):
    """ENG-09: libopus rejects layouts like 5.1(side), 3.1, 4.0 and 2.1 with EINVAL."""
    duration_seconds = 0.6
    source = tmp_path / f"src_{src_layout}.mkv"
    unnamed = src_layout.endswith(" channels")
    src_names, impulses = _write_surround_audio_mkv(
        source,
        src_layout,
        duration_seconds=duration_seconds,
        codec="pcm_s16le" if unnamed else "flac",
    )
    if unnamed:
        with av.open(str(source)) as container:
            assert container.streams.audio[0].layout.name == src_layout
        # Unnamed layouts use the canonical Opus layout's channel order by count.
        src_names = [channel.name for channel in av.AudioLayout(expected_layout).channels]
    output = tmp_path / f"out_{src_layout}.mp4"
    notes: list[str] = []
    encode_video(
        iter(_tiny_rgb_frames(count=6, fps=10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="vp9",
        container_format="mp4",
        audio_source=str(source),
        reencode_audio=True,
        note_callback=notes.append,
    )
    codec_name, layout_name, duration, mapping = _decode_audio_mapping(output, src_names, impulses)
    assert codec_name == "opus"
    assert layout_name == expected_layout
    assert duration == pytest.approx(duration_seconds, abs=0.08)
    assert mapping == expected_mapping
    if expect_note:
        assert any(src_layout in note and "stereo" in note.lower() for note in notes), notes
    else:
        assert notes == []


@pytest.mark.parametrize(
    ("container", "expected_codec"),
    [("mov", "pcm_s16le"), ("mkv", "flac")],
)
@pytest.mark.parametrize("src_layout", ["5.1(side)", "3.1"])
def test_pcm_and_stream_copy_preserve_surround_layouts(
    tmp_path, container, expected_codec, src_layout
):
    from localsr.core.media_bridge import MediaBridge

    duration_seconds = 0.6
    source = tmp_path / f"src_{src_layout}.mkv"
    src_names, impulses = _write_surround_audio_mkv(
        source, src_layout, duration_seconds=duration_seconds
    )
    output = tmp_path / f"out_{src_layout}.{container}"
    notes: list[str] = []
    extra = {}
    if container == "mov":

        class StubSystem:
            def encoder_for(self, codec, *, container="mov", **_kw):
                return "stub"

            def encode_frames(self, frames, final, *, container, audio=None, **_kw):
                items = list(frames)
                with av.open(str(final), mode="w", format="mov") as c:
                    stream = c.add_stream("mpeg4", rate=10)
                    stream.width = stream.height = 64
                    stream.pix_fmt = "yuv420p"
                    for item in items:
                        vf = av.VideoFrame.from_ndarray(item.rgb, format="rgb24")
                        vf.pts = item.index
                        vf.time_base = Fraction(1, 10)
                        for pkt in stream.encode(vf):
                            c.mux(pkt)
                    for pkt in stream.encode():
                        c.mux(pkt)
                return len(items)

        extra = {
            "video_codec": "hevc",
            "external_ffmpeg": MediaBridge(system=StubSystem()),
            "stream_to_system": True,
            "keep_partial": True,
        }
    else:
        extra = {"video_codec": "vp9"}
    encode_video(
        iter(_tiny_rgb_frames(count=6, fps=10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        container_format=container,
        audio_source=str(source),
        reencode_audio=True,
        note_callback=notes.append,
        **extra,
    )
    codec_name, layout_name, duration, mapping = _decode_audio_mapping(output, src_names, impulses)
    assert codec_name == expected_codec
    assert layout_name == src_layout
    assert duration == pytest.approx(duration_seconds, abs=0.05)
    assert mapping == {name: [name] for name in src_names}
    assert notes == []


def test_opus_does_not_relabel_unspecified_channel_count(tmp_path):
    from types import SimpleNamespace

    from localsr.core.video_audio import add_opus_stream

    source_stream = SimpleNamespace(
        codec_context=SimpleNamespace(channels=6, layout=av.AudioLayout("6 channels")),
        metadata={},
    )
    with av.open(str(tmp_path / "out.mkv"), mode="w", format="matroska") as out:
        converted = add_opus_stream(out, source_stream)
        assert converted.layout.name == "6 channels"


@pytest.mark.parametrize("separate_audio", [True, False])
def test_native_picture_route_says_when_it_leaves_subtitles_out(tmp_path, separate_audio):
    # The native helper adds only the decoded sound to its picture; the source's subtitles
    # are left out, and the user is told, as the other routes tell them.
    from localsr.core.video_io import _MasterSoundtrack

    subtitles = tmp_path / "subtitles.mkv"
    _write_video_with_index1_srt_mkv(subtitles)
    audio = tmp_path / "audio.mkv"
    _write_flac_audio_mkv(audio, tracks=1)
    picture = tmp_path / "picture.mov"
    picture.write_bytes(b"picture")
    destination = tmp_path / "muxed.mov"

    class FakeHelper:
        label = "macOS"

        def _master_audios(self, tracks, wav, cancel_event, *, windows):
            with av.open(str(tracks)) as container:
                if not container.streams.audio:
                    return []
            wav.write_bytes(b"wav")
            return [wav]

        def mux_soundtracks(self, video, wavs, output, *, container, cancel_event):
            output.write_bytes(video.read_bytes())

    notes, warnings = [], []
    added = _MasterSoundtrack(
        audio_source=str(audio) if separate_audio else None,
        subtitle_source=str(subtitles),
        copy_audio=True,
        reencode_audio=False,
        source_start_seconds=0.0,
        warning_callback=warnings.append,
        note_callback=notes.append,
    ).add_to(
        FakeHelper(),
        picture,
        destination,
        schedule=[(0, 100), (1100, 100)],
        start_seconds=0.0,
        container_format="mov",
        cancel_event=None,
        temporary_directory=str(tmp_path),
    )
    assert added  # the sound is added (the subtitle file has an audio track too)
    assert notes == warnings == ["Subtitles incompatible with MOV were omitted."]


def test_native_picture_route_is_quiet_without_subtitles(tmp_path):
    from localsr.core.video_io import _MasterSoundtrack

    audio = tmp_path / "audio.mkv"
    _write_flac_audio_mkv(audio, tracks=1)
    picture = tmp_path / "picture.mov"
    picture.write_bytes(b"picture")

    class FakeHelper:
        label = "macOS"

        def _master_audios(self, tracks, wav, cancel_event, *, windows):
            wav.write_bytes(b"wav")
            return [wav]

        def mux_soundtracks(self, video, wavs, output, *, container, cancel_event):
            output.write_bytes(video.read_bytes())

    notes = []
    assert _MasterSoundtrack(
        audio_source=str(audio),
        subtitle_source=None,
        copy_audio=True,
        reencode_audio=False,
        source_start_seconds=0.0,
        warning_callback=notes.append,
        note_callback=notes.append,
    ).add_to(
        FakeHelper(),
        picture,
        tmp_path / "muxed.mov",
        schedule=[(0, 100), (1100, 100)],
        start_seconds=0.0,
        container_format="mov",
        cancel_event=None,
        temporary_directory=str(tmp_path),
    )
    assert notes == []


def make_mov_text_mp4(path: Path, *, frames: int = 50, size: int = 64) -> Path:
    """A 25 fps VP9 MP4 with MP4 timed text captions "first" at 1.0-1.5 s and "second" at
    1.6-1.9 s, written as raw ``mov_text`` samples (no subtitle encoder needed)."""
    with av.open(str(path), mode="w", format="mp4") as container:
        video = container.add_stream("libvpx-vp9", rate=25)
        video.width = video.height = size
        video.pix_fmt = "yuv420p"
        captions = container.add_mux_stream("mov_text", time_base=Fraction(1, 1000))
        cues = [(0, 1000, b""), (1000, 500, b"first"), (1500, 100, b""), (1600, 300, b"second")]
        for index in range(frames):
            rgb = np.full((size, size, 3), (index * 5) % 250, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = index
            for packet in video.encode(frame):
                container.mux(packet)
            while cues and cues[0][0] <= index * 40:
                start, length, text = cues.pop(0)
                sample = av.Packet(len(text).to_bytes(2, "big") + text)
                sample.stream = captions
                sample.pts = sample.dts = start
                sample.duration = length
                sample.time_base = Fraction(1, 1000)
                container.mux(sample)
        for packet in video.encode():
            container.mux(packet)
    return path


def caption_cues(path: Path) -> list[tuple[float, str]]:
    """(start seconds, text) of each non-empty caption in ``path``'s first subtitle track."""
    from localsr.core.media_codecs import is_mov_text, mov_text_to_subrip

    with av.open(str(path)) as container:
        if not container.streams.subtitles:
            return []
        stream = container.streams.subtitles[0]
        cues = []
        for packet in container.demux(stream):
            if packet.pts is None or not bytes(packet):
                continue
            payload = bytes(packet)
            text = mov_text_to_subrip(payload) if is_mov_text(stream) else payload
            if text:
                cues.append((round(float(packet.pts * packet.time_base), 3), text.decode()))
        return cues


def test_mov_text_samples_read_as_subrip_text():
    from localsr.core.media_codecs import mov_text_to_subrip

    styled = (5).to_bytes(2, "big") + b"hello" + b"\x00\x00\x00\x0cstyl\x00\x00\x00\x00"
    assert mov_text_to_subrip(styled) == b"hello"
    assert mov_text_to_subrip((0).to_bytes(2, "big")) is None
    assert mov_text_to_subrip(b"") is None


def test_mkv_export_keeps_mp4_timed_text_captions_as_subrip(tmp_path):
    # Bug hunt V5: Matroska cannot hold mov_text, so MP4 captions were dropped from an
    # MKV export with "Subtitles incompatible with MKV were omitted."
    source = make_mov_text_mp4(tmp_path / "captions.mp4")
    frames = list(decode_timed_frames(str(source)))
    output = tmp_path / "out.mkv"
    notes, warned = [], []
    encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=64,
        height=64,
        video_codec="av1",
        container_format="mkv",
        audio_source=str(source),
        note_callback=notes.append,
        warning_callback=warned.append,
    )
    with av.open(str(output)) as result:
        assert result.streams.subtitles[0].codec_context.name in {"subrip", "srt"}
    assert caption_cues(output) == [(1.0, "first"), (1.6, "second")]
    assert not [n for n in notes + warned if "Subtitles" in n], notes + warned


def test_native_picture_route_names_the_export_container_for_mp4_captions(tmp_path):
    # Bug hunt V15: the Matroska stand-in remux also warned "incompatible with MKV" on an
    # MP4 export; only the export's own container is named now.
    from localsr.core.video_io import _MasterSoundtrack

    source = make_mov_text_mp4(tmp_path / "captions.mp4")
    picture = tmp_path / "picture.mp4"
    picture.write_bytes(b"picture")

    class FakeHelper:
        label = "macOS"

        def _master_audios(self, tracks, wav, cancel_event, *, windows):
            wav.write_bytes(b"wav")
            return [wav]

        def mux_soundtracks(self, video, wavs, output, *, container, cancel_event):
            output.write_bytes(video.read_bytes())

    notes, warned = [], []
    _MasterSoundtrack(
        audio_source=str(source),
        subtitle_source=None,
        copy_audio=True,
        reencode_audio=False,
        source_start_seconds=0.0,
        warning_callback=warned.append,
        note_callback=notes.append,
    ).add_to(
        FakeHelper(),
        picture,
        tmp_path / "muxed.mp4",
        schedule=[(0, 40), (1960, 40)],
        start_seconds=0.0,
        container_format="mp4",
        cancel_event=None,
        temporary_directory=str(tmp_path),
    )
    assert notes == warned == ["Subtitles incompatible with MP4 were omitted."]


def _write_surround_flac_mkv(path, channels: int) -> None:
    rate = 48000
    layout = {6: "5.1", 8: "7.1"}[channels]
    with av.open(str(path), mode="w", format="matroska") as container:
        stream = container.add_stream("flac", rate=rate)
        stream.layout = layout
        for start in range(0, rate, 1024):
            frame = av.AudioFrame.from_ndarray(
                np.zeros((channels, 1024), dtype=np.int16), format="s16p", layout=layout
            )
            frame.sample_rate = rate
            frame.pts = start
            frame.time_base = Fraction(1, rate)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


@pytest.mark.parametrize("channels", [6, 8])
def test_native_picture_route_says_when_it_mixes_surround_down_to_stereo(tmp_path, channels):
    # The helper takes the soundtrack as a stereo WAV (bug hunt V3): say so.
    from localsr.core.video_io import _MasterSoundtrack

    audio = tmp_path / "surround.mkv"
    _write_surround_flac_mkv(audio, channels)
    picture = tmp_path / "picture.mov"
    picture.write_bytes(b"picture")

    class FakeHelper:
        label = "macOS"

        def _master_audios(self, tracks, wav, cancel_event, *, windows):
            wav.write_bytes(b"wav")
            return [wav]

        def mux_soundtracks(self, video, wavs, output, *, container, cancel_event):
            output.write_bytes(video.read_bytes())

    notes = []
    assert _MasterSoundtrack(
        audio_source=str(audio),
        subtitle_source=None,
        copy_audio=True,
        reencode_audio=False,
        source_start_seconds=0.0,
        warning_callback=None,
        note_callback=notes.append,
    ).add_to(
        FakeHelper(),
        picture,
        tmp_path / "muxed.mp4",
        schedule=[(0, 100), (900, 100)],
        start_seconds=0.0,
        container_format="mp4",
        cancel_event=None,
        temporary_directory=str(tmp_path),
    )
    assert notes == [f"The {channels}-channel audio was mixed down to stereo on this export route."]


def test_downmix_note_is_quiet_for_stereo_and_mono(tmp_path):
    from localsr.core.system_codecs import downmix_note

    audio = tmp_path / "audio.mkv"
    _write_flac_audio_mkv(audio, tracks=2)
    assert downmix_note(audio) is None
    assert downmix_note(tmp_path / "missing.mkv") is None


@pytest.mark.parametrize("container", ["mkv", "mp4"])
def test_export_keeps_stream_language_tags(tmp_path, container):
    # GUI test R2 B2-05: the caption track lost "eng" (none in MKV, "und" in MP4) and MP4
    # audio and video became "und", so players could no longer pick the track themselves.
    from test_video_timing import ffmpeg

    captions = tmp_path / "captions.srt"
    captions.write_text("1\n00:00:00,200 --> 00:00:00,800\nHello\n", encoding="utf-8")
    source = tmp_path / "source.mkv"
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=25:duration=1",
        "-f", "lavfi", "-i", "sine=duration=1",
        "-i", captions,
        "-map", "0", "-map", "1", "-map", "2",
        "-c:v", "libvpx-vp9", "-c:a", "libopus", "-c:s", "srt",
        "-metadata:s:v:0", "language=deu",
        "-metadata:s:a:0", "language=fra",
        "-metadata:s:s:0", "language=eng",
        source,
    )  # fmt: skip
    frames = list(decode_timed_frames(str(source)))
    output = tmp_path / f"out.{container}"
    encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=64,
        height=48,
        video_codec="av1",
        container_format=container,
        audio_source=str(source),
    )
    with av.open(str(output)) as result:
        languages = {stream.type: stream.metadata.get("language") for stream in result.streams}
    assert languages == {"video": "deu", "audio": "fra", "subtitle": "eng"}


def test_full_disk_at_the_final_mux_keeps_the_encoded_video(tmp_path, monkeypatch):
    # GUI test R2 B2-06: 240 FFV1 frames were encoded, then the mux that adds the sound and
    # captions ran out of room and the whole job was thrown away. The encoded video is kept
    # now, and the note says what is missing and how much room adding it takes.
    import errno

    from test_video_timing import ffmpeg

    from localsr.core import video_io

    source = tmp_path / "source.mkv"
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=25:duration=0.4",
        "-f", "lavfi", "-i", "sine=duration=0.4",
        "-c:v", "libvpx-vp9", "-c:a", "libopus", source,
    )  # fmt: skip
    frames = list(decode_timed_frames(str(source)))

    def full_disk(*_args, **_kwargs):
        try:
            raise OSError(errno.ENOSPC, "No space left on device")
        except OSError as error:
            raise video_io.VideoStageError("audio/subtitle remux", str(error)) from error

    monkeypatch.setattr(video_io, "_remux_source_streams", full_disk)
    notes = []
    output = tmp_path / "out.mkv"
    written = encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=64,
        height=48,
        video_codec="ffv1",
        container_format="mkv",
        audio_source=str(source),
        note_callback=notes.append,
    )
    assert written == str(output) and output.is_file()
    with av.open(str(output)) as result:
        assert len(result.streams.video) == 1 and not result.streams.audio
        assert sum(1 for _ in result.demux(result.streams.video[0])) >= len(frames)
    assert len(notes) == 1
    assert notes[0].startswith("The disk ran out of room while the sound and captions were added")
    assert "more free space" in notes[0]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out.mkv", "source.mkv"]
