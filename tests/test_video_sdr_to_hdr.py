"""The SDR to HDR video step: the job, its encoders and the HDR10 metadata they write."""

import shutil
import struct
import subprocess
import sys
from pathlib import Path

import av
import numpy as np
import pytest
import torch
from test_video_interpolation import make_cfr

import localsr.worker.server as server_module
from localsr.core import sdr_to_hdr as s
from localsr.core.hdr import hdr_to_linear_nits
from localsr.core.steps import STEPS_BY_ID, validate_step_params
from localsr.core.video_io import decode_timed_frames, encode_video
from localsr.worker.server import WorkerServer


def run_job(source, output, codec, container, *, params=None, **extra):
    messages = []
    server_module.send_message = messages.append
    WorkerServer()._run_video_job(
        "hdr",
        {
            "video_path": str(source),
            "model_path": "",
            "output_video_path": str(output),
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 64,
            "halo": 4,
            "safe_memory": False,
            "output_scale": 1,
            "video_codec": codec,
            "container": container,
            "stages": [{"step": "sdr_to_hdr", "params": params or {"format": "pq"}}],
            **extra,
        },
    )
    return messages


@pytest.fixture(autouse=True)
def quiet_worker(monkeypatch):
    monkeypatch.setattr(server_module, "send_message", lambda message: None)


def side_data(path):
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        frame = next(container.decode(stream))
        found = {}
        # PyAV builds iterate side data as its types or as the entries themselves.
        for item in frame.side_data:
            entry = item if hasattr(item, "type") else frame.side_data[item]
            found[entry.type.name] = bytes(entry)
        return stream.codec_context, frame, found


def mastering_peak(raw: bytes) -> float:
    """max_luminance of FFmpeg's AVMasteringDisplayMetadata (an AVRational at byte 72)."""
    numerator, denominator = struct.unpack("<ii", raw[72:80])
    return numerator / denominator


def test_the_step_is_a_video_grade_step_with_a_listed_feature():
    step = STEPS_BY_ID["sdr_to_hdr"]
    assert step.media == ("video",) and step.phase == "grade" and not step.needs_model
    validate_step_params(step, {"format": "hlg", "strength": 1.0})
    for bad in ({"format": "dolby"}, {"strength": 1.5}):
        with pytest.raises(ValueError):
            validate_step_params(step, bad)
    assert "video_sdr_to_hdr" in server_module._engine_features([])


def test_pq_to_av1_is_ten_bit_bt2020_pq_with_the_mastering_display(tmp_path):
    source = make_cfr(tmp_path / "in.webm", frames=6, fps=24, width=64, height=48)
    output = tmp_path / "out.mkv"
    run_job(source, output, "av1", "mkv")
    context, frame, found = side_data(output)
    assert frame.format.name == "yuv420p10le"
    assert (context.color_primaries, context.color_trc, context.colorspace) == (9, 16, 9)
    assert mastering_peak(found["MASTERING_DISPLAY_METADATA"]) == pytest.approx(1000)
    # SVT-AV1 starts before the last frame, so MaxCLL is left unknown rather than guessed.
    assert "CONTENT_LIGHT_LEVEL" not in found


@pytest.mark.parametrize("transfer,code", [("pq", 16), ("hlg", 18)])
def test_lossless_output_decodes_to_the_converted_light(tmp_path, transfer, code):
    source = make_cfr(tmp_path / "in.webm", frames=4, fps=24)
    output = tmp_path / "out.mkv"
    run_job(source, output, "ffv1", "mkv", params={"format": transfer, "strength": 0.5})
    context, _, found = side_data(output)
    assert (context.color_primaries, context.color_trc) == (9, code)
    assert "MASTERING_DISPLAY_METADATA" not in found
    converter = s.SdrToHdr(transfer, 0.5)
    source_frames = list(decode_timed_frames(str(source)))
    with av.open(str(output)) as container:
        frames = list(container.decode(container.streams.video[0]))
    assert len(frames) == len(source_frames)
    for original, written in zip(source_frames, frames, strict=True):
        signal = written.to_ndarray(
            format="gbrpf32le", src_colorspace="BT2020", dst_colorspace="BT2020"
        )
        rgb = np.stack([signal[2], signal[0], signal[1]], axis=-1)
        decoded = hdr_to_linear_nits(rgb, code).mean(axis=(0, 1))
        expected = converter.display_light(original.rgb).double().numpy().mean(axis=(0, 1))
        np.testing.assert_allclose(decoded, expected, rtol=0.02, atol=0.05)


def test_automatic_format_picks_an_hdr_export(tmp_path):
    source = make_cfr(tmp_path / "in.webm", frames=3, fps=24, width=64, height=48)
    output = tmp_path / "out.mp4"
    run_job(source, output, "auto", "mp4")
    context, frame, _ = side_data(output)
    assert frame.format.name == "yuv420p10le" and context.color_trc == 16


@pytest.mark.parametrize("codec,container", [("h264", "mp4"), ("prores", "mov")])
def test_an_eight_bit_format_is_refused_before_any_frame(tmp_path, codec, container):
    source = make_cfr(tmp_path / "in.webm", frames=3, fps=24)
    with pytest.raises(ValueError, match="SDR to HDR writes 10-bit HDR"):
        run_job(source, tmp_path / f"out.{container}", codec, container)
    assert not (tmp_path / f"out.{container}").exists()


def test_de_flicker_runs_on_the_sdr_frames_before_the_conversion(tmp_path, monkeypatch):
    from localsr.core import video_pipeline

    deflickered, converted = [], []
    real_deflicker = video_pipeline._deflicker_frames
    real_convert = s.SdrToHdr.__call__

    def record_deflicker(*args, **kwargs):
        for frame in real_deflicker(*args, **kwargs):
            deflickered.append(frame.rgb)
            yield frame

    def record_convert(self, rgb):
        converted.append(rgb)
        return real_convert(self, rgb)

    monkeypatch.setattr(video_pipeline, "_deflicker_frames", record_deflicker)
    monkeypatch.setattr(s.SdrToHdr, "__call__", record_convert)
    source = make_cfr(tmp_path / "in.webm", frames=6, fps=24)
    output = tmp_path / "out.mkv"
    run_job(source, output, "ffv1", "mkv", deflicker=True)
    context, _, _ = side_data(output)
    assert context.color_trc == 16
    # De-flicker saw the 8-bit SDR frames, and the conversion took exactly what it gave out.
    assert len(deflickered) == len(converted) == 6
    assert all(frame.dtype == np.uint8 for frame in deflickered)
    assert all(a is b for a, b in zip(deflickered, converted, strict=True))


@pytest.mark.parametrize(
    "hdr_mode,note",
    [
        ("preserve", "Already HDR · kept as it is"),
        ("tone_map", "Already HDR · SDR to HDR skipped, saved as SDR as set"),
    ],
)
def test_an_hdr_source_is_noted_as_what_is_written(hdr_mode, note):
    from types import SimpleNamespace

    from localsr.core import video_pipeline

    notes = []
    engine = SimpleNamespace(add_note=notes.append)
    config = SimpleNamespace(
        sdr_to_hdr={"format": "pq"},
        video_codec="av1",
        external_ffmpeg=None,
        container="mkv",
        device_str="cpu",
        hdr_mode=hdr_mode,
    )
    sdr = SimpleNamespace(hdr_format="")
    assert isinstance(video_pipeline._sdr_to_hdr_converter(config, sdr, engine), s.SdrToHdr)
    assert notes == []
    hdr = SimpleNamespace(hdr_format="HLG")
    assert video_pipeline._sdr_to_hdr_converter(config, hdr, engine) is None
    assert notes == [note]


@pytest.mark.parametrize(
    "source_hdr,hdr_mode,expected",
    [
        ("", "tone_map", "preserve"),
        ("HLG", "tone_map", "tone_map"),
        ("PQ", "preserve", "preserve"),
    ],
)
def test_automatic_picks_for_what_is_written(monkeypatch, source_hdr, hdr_mode, expected):
    from types import SimpleNamespace

    from localsr.core import video_pipeline

    monkeypatch.setattr(
        video_pipeline,
        "probe_video",
        lambda *args, **kwargs: SimpleNamespace(hdr_format=source_hdr),
    )
    assert video_pipeline.export_hdr_mode("clip.mkv", None, hdr_mode, True) == expected
    assert video_pipeline.export_hdr_mode("clip.mkv", None, hdr_mode, False) == hdr_mode


def test_a_stage_named_by_kind_counts_as_sdr_to_hdr():
    from localsr.worker.server import _converts_to_hdr

    assert _converts_to_hdr([{"kind": "sdr_to_hdr"}])
    assert _converts_to_hdr([{"step": "sdr_to_hdr"}])
    assert not _converts_to_hdr([{"kind": "upscale"}, {"step": "deinterlace"}])
    assert not _converts_to_hdr("not a list")


def hdr_master(tmp_path, metadata):
    """A lossless HDR10 master, as the export routes write it for HEVC.

    64x48, not 48x32: the libx265 of Ubuntu 24.04's FFmpeg 6.1 crashes (SIGSEGV or abort)
    on every picture 48 pixels wide, with or without HDR options.
    """
    frames = [np.full((48, 64, 3), value, np.float32) for value in (0.2, 0.5, 0.7)]
    master = tmp_path / "master.mkv"
    encode_video(
        iter(frames),
        str(master),
        fps=24,
        container_format="mkv",
        video_codec="ffv1",
        width=64,
        height=48,
        hdr_format="PQ",
        hdr_metadata=metadata,
    )
    return master


def measured_metadata():
    return s.HdrMetadata(s.ContentLight(max_cll=576.4, max_fall=40.2))


def _ffmpeg_with_x265():
    from localsr.core.external_ffmpeg import load_external_ffmpeg

    path = shutil.which("ffmpeg")
    if path is None:
        return None
    ffmpeg = load_external_ffmpeg(path)
    try:
        if ffmpeg is None or ffmpeg.encoder_for("hevc", hdr=True) != "libx265":
            return None
    except Exception:  # noqa: BLE001 - any FFmpeg without x265 skips
        return None
    return ffmpeg


def _can_decode_hevc():
    try:
        av.Codec("hevc", "r")
    except Exception:  # noqa: BLE001
        return False
    return True


@pytest.mark.skipif(not _can_decode_hevc(), reason="this PyAV has no HEVC decoder")
def test_x265_writes_mastering_display_and_measured_light_levels(tmp_path):
    from localsr.core.external_ffmpeg import transcode_output

    ffmpeg = _ffmpeg_with_x265()
    if ffmpeg is None:
        pytest.skip("no FFmpeg with libx265 on this computer")
    output = tmp_path / "out.mkv"
    transcode_output(
        ffmpeg,
        hdr_master(tmp_path, None),
        output,
        video_codec="hevc",
        container="mkv",
        crf=20,
        hdr_format="PQ",
        hdr_metadata=measured_metadata(),
    )
    _, _, found = side_data(output)
    assert mastering_peak(found["MASTERING_DISPLAY_METADATA"]) == pytest.approx(1000)
    assert struct.unpack("<II", found["CONTENT_LIGHT_LEVEL"]) == (577, 41)


@pytest.mark.skipif(sys.platform != "darwin", reason="VideoToolbox is macOS only")
@pytest.mark.skipif(not _can_decode_hevc(), reason="this PyAV has no HEVC decoder")
def test_videotoolbox_writes_mastering_display_and_measured_light_levels(tmp_path):
    from localsr.core.system_codecs import detect_system_codecs

    system = detect_system_codecs(refresh=True)
    if system is None:
        pytest.skip("the media helper is not built (scripts/build_media_helper.py)")
    help_text = subprocess.run(
        ["strings", system.path], capture_output=True, text=True, check=False
    ).stdout
    if "mastering-display" not in help_text:
        pytest.skip("the built media helper predates the HDR10 metadata options")
    output = tmp_path / "out.mp4"
    system.transcode_output(
        hdr_master(tmp_path, None),
        output,
        video_codec="hevc",
        container="mp4",
        crf=20,
        hdr_format="PQ",
        hdr_metadata=measured_metadata(),
    )
    _, frame, found = side_data(output)
    assert frame.format.name == "yuv420p10le"
    assert mastering_peak(found["MASTERING_DISPLAY_METADATA"]) == pytest.approx(1000)
    assert struct.unpack("<II", found["CONTENT_LIGHT_LEVEL"]) == (577, 41)


def test_the_master_route_hands_the_metadata_to_the_encoder(tmp_path, monkeypatch):
    """HDR HEVC is written from a lossless master, so MaxCLL is measured by then."""
    from localsr.core import media_bridge

    seen = {}

    def fake_transcode(ffmpeg, source, destination, **options):
        seen.update(options)
        Path(destination).write_bytes(Path(source).read_bytes())

    monkeypatch.setattr(media_bridge, "transcode_output", fake_transcode)
    light = s.ContentLight()

    def frames():
        for value in (0.3, 0.6):
            light.add(torch.tensor([[value * 1000]]))
            yield np.full((32, 48, 3), value, np.float32)

    metadata = s.HdrMetadata(light)
    from localsr.core.video_io import _master_export

    _master_export(
        frames(),
        tmp_path / "out.mkv",
        video_codec="hevc",
        container_format="mkv",
        crf=20,
        external_ffmpeg=object(),
        stage_callback=None,
        hdr_format="PQ",
        width=48,
        height=32,
        fps=24,
        cancel_event=None,
        temporary_directory=str(tmp_path),
        hdr_metadata=metadata,
    )
    assert seen["hdr_metadata"] is metadata
    assert seen["hdr_metadata"].light_levels() == (600, 600)
