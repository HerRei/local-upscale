"""Media-contract regressions: timestamps, transforms, motion and temporal routing."""

import shutil
import struct
import subprocess
import threading
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest

from localsr.core.video_io import decode_timed_frames, encode_video, probe_video
from localsr.core.video_pipeline import VideoJobConfig, _deflicker_frames, run_video_job
from localsr.worker.server import WorkerServer


def make_vfr(
    path,
    times=(0, 40, 80, 120, 480, 840, 1200, 1560, 1920, 2280),
    transfer=2,
    width=48,
    height=32,
):
    with av.open(str(path), "w") as container:
        # Lossless VP9 is royalty-free and bundled; no reordering keeps VFR exact.
        stream = container.add_stream("libvpx-vp9", rate=25)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.codec_context.time_base = Fraction(1, 1000)
        stream.codec_context.color_trc = transfer
        stream.options = {"lossless": "1", "lag-in-frames": "0"}
        for index, stamp in enumerate(times):
            rgb = np.full((height, width, 3), index % 10 * 20, dtype=np.uint8)
            rgb[:12, :16] = [240, 40, 20]
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts, frame.time_base = stamp, Fraction(1, 1000)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


class IdentityEngine:
    def load_model(self, *_args):
        pass

    def process_frame(self, *, img_tensor, **kwargs):
        return (img_tensor * 255).round().byte().numpy()

    def process_frames(self, frames, **kwargs):
        return frames


def run_standard(source, destination, **options):
    return run_video_job(
        VideoJobConfig(
            str(source),
            "test",
            str(destination),
            SimpleNamespace(scale=1),
            "cpu",
            "fp32",
            64,
            4,
            False,
            **options,
        ),
        IdentityEngine(),
        threading.Event(),
    )


def timestamps(path):
    return [float(frame.timestamp) for frame in decode_timed_frames(str(path))]


def test_source_preview_is_the_current_decoded_frame_before_inference(tmp_path):
    source = make_vfr(tmp_path / "source.mp4")
    events = []
    originals = [frame.rgb for frame in decode_timed_frames(str(source), 2, 5)]

    class ObservedEngine(IdentityEngine):
        def process_frame(self, *, img_tensor, **kwargs):
            events.append("model")
            return super().process_frame(img_tensor=img_tensor, **kwargs)

    def preview(index, total, rgb):
        assert total == 4
        np.testing.assert_array_equal(rgb, originals[index])
        events.append(f"source-{index}")

    run_video_job(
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
            start_frame=2,
            end_frame=5,
        ),
        ObservedEngine(),
        threading.Event(),
        source_frame_cb=preview,
    )
    assert events == [
        "source-0",
        "model",
        "source-1",
        "model",
        "source-2",
        "model",
        "source-3",
        "model",
    ]


def test_temporal_source_preview_advances_with_each_model_window(tmp_path, monkeypatch):
    source = make_vfr(tmp_path / "source.mp4")
    originals = [frame.rgb for frame in decode_timed_frames(str(source))]
    packets = []

    class Encoder:
        def __init__(self, *args, **kwargs):
            self.enabled = True

        def submit(self, **packet):
            packets.append(packet)

        def close(self):
            pass

    monkeypatch.setattr("localsr.worker.server.LatestPreviewEncoder", Encoder)
    monkeypatch.setattr("localsr.worker.server.send_message", lambda _: None)
    engine = IdentityEngine()
    engine.max_temporal_window = 5
    WorkerServer._run_temporal_video_job(
        SimpleNamespace(cancel_event=threading.Event(), _emit_live_preview=lambda _: None),
        "source-test",
        {"video_path": str(source), "output_video_path": str(tmp_path / "output.mp4")},
        lambda *_: engine,
    )
    sources = [packet for packet in packets if packet["preview_kind"] == "source_video"]
    assert [packet["frame_index"] for packet in sources] == [0, 5, 8]
    for packet in sources:
        np.testing.assert_array_equal(packet["pixels"], originals[packet["frame_index"]])


@pytest.mark.parametrize("trim", [False, True])
@pytest.mark.parametrize("deflicker", [False, True])
def test_standard_preserves_vfr_and_selected_duration(tmp_path, trim, deflicker):
    source = make_vfr(tmp_path / "vfr.mp4")
    output = tmp_path / "output.mp4"
    options = dict(start_frame=2, end_frame=6) if trim else {}
    run_standard(source, output, deflicker=deflicker, **options)
    selected = list(decode_timed_frames(str(source), **options))
    expected = [float(frame.timestamp - selected[0].timestamp) for frame in selected]
    assert timestamps(output) == pytest.approx(expected, abs=0.001)
    assert probe_video(str(output)).duration_seconds == pytest.approx(
        float(selected[-1].timestamp + selected[-1].duration - selected[0].timestamp), abs=0.002
    )


def test_explicit_fps_override_changes_speed(tmp_path):
    source = make_vfr(tmp_path / "vfr.mp4")
    output = tmp_path / "retimed.mp4"
    run_standard(source, output, fps_override=10)
    assert timestamps(output) == pytest.approx([index / 10 for index in range(10)], abs=0.001)


@pytest.mark.parametrize("cancel", [False, True])
def test_early_decode_exit_can_reopen_the_same_video(tmp_path, cancel):
    source = make_vfr(tmp_path / "early-exit.mp4")
    for _ in range(10):
        event = threading.Event()
        decoded = decode_timed_frames(str(source), cancel_event=event)
        try:
            assert next(decoded).index == 0
            if cancel:
                event.set()
                with pytest.raises(InterruptedError, match="cancelled"):
                    next(decoded)
        finally:
            decoded.close()
    assert timestamps(source) == pytest.approx(
        [0, 0.04, 0.08, 0.12, 0.48, 0.84, 1.2, 1.56, 1.92, 2.28], abs=0.001
    )


@pytest.mark.parametrize("transfer", [16, 18])
def test_hdr_is_rejected_before_silent_sdr_export(tmp_path, transfer):
    source = make_vfr(tmp_path / "hdr.mp4", transfer=transfer)
    output = tmp_path / "output.mp4"
    with pytest.raises(ValueError, match="HDR.*SDR"):
        list(decode_timed_frames(str(source)))
    with pytest.raises(RuntimeError, match="HDR.*SDR"):
        run_standard(source, output)
    assert not output.exists()
    assert not list(tmp_path.glob(".localsr-*.tmp"))


def ffmpeg(*args):
    binary = shutil.which("ffmpeg")
    if not binary:
        pytest.skip("FFmpeg needed to create display-matrix/audio fixture")
    subprocess.run([binary, "-hide_banner", "-loglevel", "error", *map(str, args)], check=True)


@pytest.mark.parametrize("translated", [False, True])
@pytest.mark.parametrize(
    "angle,flip", [(90, False), (180, False), (270, False), (0, True), (90, True)]
)
def test_display_transform_matches_ffmpeg_autorotate(tmp_path, angle, flip, translated):
    source = make_vfr(tmp_path / "source.mp4")
    rotated = tmp_path / "rotated.mp4"
    args = ["-display_rotation", str(angle)]
    if flip:
        args += ["-display_hflip"]
    ffmpeg(*args, "-i", source, "-c", "copy", rotated)
    if translated:
        # A camera MOV rebases rotated track bounds with a bottom-row x/y
        # translation. FFmpeg's rotation flag alone leaves these fields zero.
        data = bytearray(rotated.read_bytes())
        atom = data.index(b"tkhd")
        assert data[atom + 4] == 0  # version-0 track header
        offset = atom + 44
        matrix = list(struct.unpack_from(">9i", data, offset))
        basis = np.array([[matrix[0], matrix[1]], [matrix[3], matrix[4]]]) / 65536
        corners = np.array([[0, 0], [48, 0], [0, 32], [48, 32]]) @ basis
        translation = -corners.min(axis=0)
        matrix[6:8] = [int(value * 65536) for value in translation]
        struct.pack_into(">9i", data, offset, *matrix)
        rotated.write_bytes(data)
    expected = tmp_path / "expected.png"
    ffmpeg("-i", rotated, "-frames:v", "1", expected)
    from PIL import Image

    reference = np.asarray(Image.open(expected).convert("RGB"))
    decoded = next(decode_timed_frames(str(rotated))).rgb
    assert decoded.shape == reference.shape
    assert np.abs(decoded.astype(int) - reference.astype(int)).mean() < 2
    output = tmp_path / "enhanced.mp4"
    run_standard(rotated, output)
    assert (probe_video(str(output)).height, probe_video(str(output)).width) == reference.shape[:2]


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_non_square_pixels_and_rotation_match_preview_and_output(tmp_path, angle):
    source = make_vfr(tmp_path / "source.mp4")
    anamorphic = tmp_path / "anamorphic.mp4"
    ffmpeg("-i", source, "-vf", "setsar=2/1", "-c:v", "libx264", "-crf", "0", "-an", anamorphic)
    rotated = tmp_path / "rotated.mp4"
    ffmpeg("-display_rotation", str(angle), "-i", anamorphic, "-c", "copy", rotated)
    frame = next(decode_timed_frames(str(rotated))).rgb
    expected_shape = (32, 96, 3) if angle in (0, 180) else (96, 32, 3)
    assert frame.shape == expected_shape
    probe = probe_video(str(rotated))
    assert (probe.height, probe.width) == expected_shape[:2]
    output = tmp_path / "output.mp4"
    run_standard(rotated, output)
    saved = next(decode_timed_frames(str(output))).rgb
    assert saved.shape == expected_shape
    assert np.abs(saved.astype(float) - frame.astype(float)).mean() < 8


@pytest.mark.parametrize("change", [(0, 2, 1), (1, 2, 1), (2, 2, 0), (0, 0, 2 << 16)])
def test_display_transform_rejects_perspective_and_scaling(change):
    from localsr.core.video_io import _display_transform

    matrix = np.diag([1 << 16, 1 << 16, 1 << 30]).astype(np.int32)
    row, col, value = change
    matrix[row, col] = value
    frame = SimpleNamespace(side_data={"DISPLAYMATRIX": matrix.tobytes()})
    with pytest.raises(ValueError, match="display transform"):
        _display_transform(frame)


def test_motion_and_hard_cuts_survive_deflicker():
    frames = []
    for index in range(7):
        rgb = np.zeros((20, 50, 3), dtype=np.uint8)
        rgb[8:11, 2 + index * 6 : 5 + index * 6] = 255
        frames.append(rgb)
    for actual, expected in zip(
        _deflicker_frames(iter(frames), 3, threading.Event()), frames, strict=True
    ):
        np.testing.assert_array_equal(actual, expected)
    cut = [np.full((8, 8, 3), value, dtype=np.uint8) for value in (0, 0, 255, 255)]
    for actual, expected in zip(
        _deflicker_frames(iter(cut), 3, threading.Event()), cut, strict=True
    ):
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("start,end", [(2, 4), (None, 3), (3, None)])
def test_temporal_worker_preserves_vfr_trim_and_audio(tmp_path, monkeypatch, start, end):
    video = make_vfr(tmp_path / "vfr.mp4")
    source, output = tmp_path / "audio.mp4", tmp_path / "out.mp4"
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
        "libopus",
        "-shortest",
        source,
    )
    messages = []
    monkeypatch.setattr("localsr.worker.server.send_message", messages.append)
    worker = SimpleNamespace(cancel_event=threading.Event(), _emit_live_preview=lambda _: None)
    WorkerServer._run_temporal_video_job(
        worker,
        "test",
        {
            "video_path": str(source),
            "output_video_path": str(output),
            "start_frame": start,
            "end_frame": end,
            "preview_enabled": False,
        },
        lambda *_: IdentityEngine(),
    )
    selected = list(decode_timed_frames(str(source), start, end))
    assert timestamps(output) == pytest.approx(
        [float(frame.timestamp - selected[0].timestamp) for frame in selected], abs=0.001
    )
    with av.open(str(output)) as container:
        assert len(container.streams.audio) == 1
        audio = container.streams.audio[0]
        assert abs(float(audio.start_time * audio.time_base)) < 0.03
    completed = [message for message in messages if type(message).__name__ == "VideoJobCompleted"]
    assert completed[0].frames_processed == len(selected)


def test_temporal_multiple_chunks_and_short_tail(tmp_path, monkeypatch):
    source = make_vfr(tmp_path / "long.mp4", tuple(index * 40 for index in range(73)))
    output = tmp_path / "out.mp4"
    monkeypatch.setattr("localsr.worker.server.send_message", lambda _: None)
    calls = []

    class Engine(IdentityEngine):
        def process_frames(self, frames, **kwargs):
            calls.append((len(frames), kwargs["temporal_overlap"]))
            return frames

    worker = SimpleNamespace(cancel_event=threading.Event(), _emit_live_preview=lambda _: None)
    WorkerServer._run_temporal_video_job(
        worker,
        "test",
        {
            "video_path": str(source),
            "output_video_path": str(output),
            "preview_enabled": False,
        },
        lambda *_: Engine(),
    )
    assert max(count for count, _ in calls) == 9  # one model window, including context
    assert calls[-1] == (9, 8)  # one fresh frame backfilled with eight frames of context
    assert sum(count - ctx for count, ctx in calls) == 73
    assert timestamps(output) == pytest.approx(timestamps(source), abs=0.001)


def test_cancel_during_remux_preserves_existing_destination(tmp_path):
    source = make_vfr(tmp_path / "source.mp4")
    audio = tmp_path / "audio.mp4"
    ffmpeg(
        "-i",
        source,
        "-f",
        "lavfi",
        "-i",
        "sine=duration=3",
        "-c:v",
        "copy",
        "-c:a",
        "libopus",
        "-shortest",
        audio,
    )
    output = tmp_path / "out.mp4"
    output.write_bytes(b"existing user output")
    cancel = threading.Event()

    def frames():
        yield from decode_timed_frames(str(source))
        cancel.set()

    with pytest.raises(InterruptedError):
        encode_video(
            frames(),
            str(output),
            fps=25,
            width=48,
            height=32,
            audio_source=str(audio),
            cancel_event=cancel,
        )
    assert output.read_bytes() == b"existing user output"
    assert not list(tmp_path.glob(".localsr-*.tmp"))


def _write_non_monotonic_vp9_mp4(
    path,
    pts_ticks=(0, 1001, 1001, 3003, 2900, 5005, 6006, 7007),
    dts_ticks=(0, 500, 1001, 2002, 2900, 5005, 6006, 7007),
):
    with av.open(str(path), "w") as container:
        stream = container.add_stream("libvpx-vp9", rate=Fraction(30000, 1001))
        stream.width, stream.height, stream.pix_fmt = 48, 32, "yuv420p"
        stream.time_base = Fraction(1, 30000)
        stream.codec_context.time_base = Fraction(1, 30000)
        stream.options = {"lossless": "1", "lag-in-frames": "0"}
        for index, (pts, dts) in enumerate(zip(pts_ticks, dts_ticks, strict=True)):
            rgb = np.full((32, 48, 3), (index * 30) % 256, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts, frame.time_base = index * 1001, Fraction(1, 30000)
            for packet in stream.encode(frame):
                packet.pts = pts
                packet.dts = dts
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def _write_non_monotonic_h264_mp4(path):
    raw = path.with_name(f"{path.stem}-raw{path.suffix}")
    ffmpeg(
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=30000/1001,trim=end_frame=8",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=0.4",
        "-c:v",
        "libx264",
        "-bf",
        "0",
        "-video_track_timescale",
        "30000",
        "-c:a",
        "aac",
        "-shortest",
        raw,
    )
    ffmpeg(
        "-y",
        "-i",
        raw,
        "-c:v",
        "copy",
        "-bsf:v",
        r"setts=pts=if(eq(N\,2)\,1001\,if(eq(N\,4)\,2900\,PTS)):dts=N*100",
        "-c:a",
        "copy",
        path,
    )
    raw.unlink()
    return path


def test_non_monotonic_source_pts_encode_succeeds_without_drift(tmp_path, caplog):
    source = _write_non_monotonic_vp9_mp4(tmp_path / "non-monotonic.mp4")
    output = tmp_path / "output.mp4"
    with caplog.at_level("INFO", logger="localsr.core.video_io"):
        result = run_standard(source, output)
    assert result.frames_processed == 8
    out_times = timestamps(output)
    assert len(out_times) == 8
    assert all(left < right for left, right in zip(out_times, out_times[1:], strict=False))
    # Subsequent well-formed frames keep their source timestamps instead of drifting.
    assert out_times[5:] == pytest.approx([5005 / 30000, 6006 / 30000, 7007 / 30000], abs=0.001)
    assert any("Retimed 2" in record.message for record in caplog.records)


def test_h264_non_monotonic_pts_end_to_end_with_audio(tmp_path):
    from localsr.core.external_ffmpeg import load_external_ffmpeg

    binary = shutil.which("ffmpeg")
    if not binary:
        pytest.skip("FFmpeg needed to create H.264 MP4 fixture")
    source = _write_non_monotonic_h264_mp4(tmp_path / "h264-non-monotonic.mp4")
    output = tmp_path / "output.mp4"
    result = run_standard(
        source,
        output,
        external_ffmpeg=load_external_ffmpeg(binary),
        temporary_directory=str(tmp_path),
    )
    assert result.frames_processed == 8
    out_times = timestamps(output)
    assert len(out_times) == 8
    assert all(left < right for left, right in zip(out_times, out_times[1:], strict=False))
    assert out_times[5:] == pytest.approx([5005 / 30000, 6006 / 30000, 7007 / 30000], abs=0.002)
    with av.open(str(output)) as container:
        assert len(container.streams.audio) == 1


@pytest.mark.parametrize("target", ["x2", "fps60"])
def test_non_monotonic_source_pts_works_with_interpolation(tmp_path, target):
    from test_frame_interpolation import RecordingSynthesizer

    source = _write_non_monotonic_vp9_mp4(tmp_path / f"non-monotonic-{target}.mp4")
    output = tmp_path / f"interp-{target}.mp4"
    run_video_job(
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
            interpolation=target,
        ),
        IdentityEngine(),
        threading.Event(),
        synthesizer=RecordingSynthesizer(),
    )
    out_times = timestamps(output)
    assert len(out_times) >= 8
    assert all(left < right for left, right in zip(out_times, out_times[1:], strict=False))


def test_non_monotonic_source_pts_partial_result_and_compare_pairing(tmp_path, caplog):
    source = _write_non_monotonic_vp9_mp4(tmp_path / "non-monotonic-partial.mp4")
    output = tmp_path / "output.mp4"
    cancel = threading.Event()
    paired_sources = []
    paired_enhanced = []

    class CancellingEngine(IdentityEngine):
        def process_frame(self, *, img_tensor, **kwargs):
            if len(paired_enhanced) == 4:
                cancel.set()
                raise InterruptedError("cancelled mid-job")
            return super().process_frame(img_tensor=img_tensor, **kwargs)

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
            keep_partial=True,
        ),
        CancellingEngine(),
        cancel,
        source_frame_cb=lambda idx, total, rgb: paired_sources.append((idx, total, rgb.shape)),
        enhanced_frame_cb=lambda idx, total, rgb: paired_enhanced.append((idx, total, rgb.shape)),
    )
    assert result.partial is True
    assert result.kept_frames >= 1
    assert result.kept_seconds > 0.0
    assert [item[0] for item in paired_enhanced] == list(range(len(paired_enhanced)))
    assert paired_sources[: len(paired_enhanced)] == paired_enhanced
    partial_times = timestamps(result.output_path)
    assert all(left < right for left, right in zip(partial_times, partial_times[1:], strict=False))

    # Trimming before an out-of-range non-increasing frame does not log a retime.
    caplog.clear()
    with caplog.at_level("INFO", logger="localsr.core.video_io"):
        trimmed = list(decode_timed_frames(str(source), start_frame=0, end_frame=1))
    assert len(trimmed) == 2
    assert trimmed[1].duration > 0
    assert not [r for r in caplog.records if "Retimed" in r.message]


@pytest.mark.parametrize("video_codec", ["h264", "hevc"])
def test_external_ffmpeg_preserves_vfr_timestamps(tmp_path, video_codec):
    from localsr.core.external_ffmpeg import _intermediate_arguments, _run, load_external_ffmpeg
    from localsr.core.media_bridge import MediaBridge

    binary = shutil.which("ffmpeg")
    if not binary:
        pytest.skip("FFmpeg needed for external FFmpeg VFR test")
    # Average rate (~23.8 fps) is lower than the 30 fps bursts (33 ms gaps), which
    # causes FFmpeg's default 1/framerate encoder time base to collapse adjacent frames.
    vfr_ms = (
        0,
        33,
        100,
        133,
        200,
        233,
        267,
        333,
        367,
        400,
        433,
        467,
        500,
        567,
        600,
        633,
        700,
        733,
        800,
        833,
    )
    # 128 x 96, not the helper's 48 x 32: Ubuntu 24.04's x265 3.5 corrupts its heap on frames
    # under 64 px (18 of 20 runs abort there, none from 64 x 64 up), and LocalSR never
    # exports a video that small.
    source = make_vfr(tmp_path / f"vfr_{video_codec}.mp4", times=vfr_ms, width=128, height=96)
    source_times = timestamps(source)
    output = tmp_path / f"out_{video_codec}.mp4"
    ffmpeg = load_external_ffmpeg(binary)
    assert ffmpeg is not None
    run_standard(
        source,
        output,
        video_codec=video_codec,
        container="mp4",
        external_ffmpeg=MediaBridge(user=ffmpeg),
        temporary_directory=str(tmp_path),
    )
    with av.open(str(output)) as container:
        out_times = [float(frame.pts * frame.time_base) for frame in container.decode(video=0)]
    assert len(out_times) == len(source_times)
    assert all(left < right for left, right in zip(out_times, out_times[1:], strict=False))
    assert out_times == pytest.approx(source_times, abs=0.001)

    # Converting a VFR source into the lossless FFV1 intermediate must keep its timestamps too.
    intermediate = tmp_path / f"inter_{video_codec}.mkv"
    _run(
        ffmpeg,
        _intermediate_arguments(str(output), intermediate, video=True)[0],
        cancel_event=None,
        stage="test",
    )
    inter_times = timestamps(intermediate)
    assert len(inter_times) == len(source_times)
    assert all(left < right for left, right in zip(inter_times, inter_times[1:], strict=False))
    assert inter_times == pytest.approx(source_times, abs=0.001)


def test_cuda_seedvr2_worker_uses_the_planned_temporal_window(tmp_path, monkeypatch):
    source = make_vfr(tmp_path / "source.mp4")
    received = []

    class PlannedEngine(IdentityEngine):
        max_temporal_window = 9
        adaptive_temporal_window = True

        def process_frames(self, frames, **kwargs):
            received.append((len(frames), kwargs["batch_size"], kwargs["temporal_overlap"]))
            return super().process_frames(frames, **kwargs)

    def build(*_args, **options):
        assert options.get("total_frames") == 10
        return PlannedEngine()

    monkeypatch.setattr("localsr.worker.server.send_message", lambda _: None)
    WorkerServer._run_temporal_video_job(
        SimpleNamespace(cancel_event=threading.Event(), _emit_live_preview=lambda _: None),
        "cuda-plan",
        {
            "video_path": str(source),
            "output_video_path": str(tmp_path / "output.mp4"),
            "device": "cuda:0",
            "model_kind": "seedvr2",
            "temporal_window": 5,
            "temporal_overlap": 0,
        },
        build,
    )
    assert received == [(9, 9, 0), (9, 9, 8)]


def _write_timed_png_sequence(folder, intervals, *, nominal_fps="24", size=(64, 48)):
    import json

    from PIL import Image

    folder.mkdir(parents=True, exist_ok=True)
    width, height = size
    for idx in range(len(intervals)):
        rgb = np.full((height, width, 3), (idx * 37 + 20) % 256, dtype=np.uint8)
        Image.fromarray(rgb).save(folder / f"frame_{idx + 1:04d}.png")
    metadata = {
        "version": 1,
        "first_frame": "frame_0001.png",
        "frame_rate": nominal_fps,
        "frame_count": len(intervals),
        "frame_durations": [str(value) for value in intervals],
    }
    (folder / "sequence.json").write_text(json.dumps(metadata), encoding="utf-8")
    return folder / "frame_0001.png"


@pytest.mark.parametrize(
    "intervals",
    [
        (Fraction("0.5"), Fraction("0.5")),
        (
            Fraction("0.5"),
            Fraction("0.125"),
            Fraction("0.375"),
            Fraction("0.25"),
            Fraction("0.1"),
            Fraction("0.65"),
        ),
        (Fraction(1, 3), Fraction(2, 3), Fraction(1, 6), Fraction(5, 6)),
        tuple(Fraction(n, 10) for n in (1, 5, 2, 1, 4, 1, 3, 2, 1, 7)),
        (Fraction("0.0416667"), Fraction("0.0833333"), Fraction("0.5")),
    ],
    ids=[
        "pye09-two-frame",
        "unequal-with-bframes",
        "rational-thirds",
        "ten-frame-delayed-tail",
        "high-denominator-capped",
    ],
)
def test_sequence_proxy_preserves_variable_frame_timing(tmp_path, intervals, proxy_codec_inventory):
    from localsr.core.sequence_proxy import make_sequence_proxy

    first = _write_timed_png_sequence(tmp_path / "seq", intervals, nominal_fps="24")
    proxy = tmp_path / "cache" / "proxy.mp4"
    result = make_sequence_proxy(first, proxy, max_dimension=128)
    if proxy_codec_inventory == "release":
        proxy = proxy.with_suffix(".webm")
    assert Path(result.output_path) == proxy

    expected_pts = []
    cumulative = Fraction(0)
    for interval in intervals:
        expected_pts.append(float(cumulative))
        cumulative += interval
    expected_duration = float(cumulative)

    assert result.frame_count == len(intervals)
    assert result.duration_seconds == pytest.approx(expected_duration, abs=0.002)

    out_times = timestamps(proxy)
    assert len(out_times) == len(intervals)
    assert out_times == pytest.approx(expected_pts, abs=0.001)

    # Inspect the container's sample durations directly. FFmpeg's parser can replace
    # the packet durations with a guessed constant rate even when mux timing is correct.
    with av.open(str(proxy), options={"fflags": "+noparse+nofillin"}) as container:
        stream = container.streams.video[0]
        if proxy_codec_inventory == "release":
            # The WebM track default duration must also match the last frame:
            # WebKit uses it to estimate the end of variable-rate playback.
            assert float(1 / stream.average_rate) == pytest.approx(float(intervals[-1]), abs=0.001)
        packets = [
            pkt
            for pkt in container.demux(stream)
            if pkt.size > 0 and pkt.pts is not None and pkt.time_base is not None
        ]
        assert len(packets) == len(intervals)
        packets_by_pts = sorted(packets, key=lambda pkt: float(pkt.pts * pkt.time_base))
        packet_durations = [float((pkt.duration or 0) * pkt.time_base) for pkt in packets_by_pts]
        packet_ends = [
            float((pkt.pts + (pkt.duration or 0)) * pkt.time_base) for pkt in packets_by_pts
        ]
        last_packet_duration = packet_durations[-1]
        stream_duration = float(stream.duration * stream.time_base) if stream.duration else 0.0
        container_duration = float(container.duration) / 1_000_000.0 if container.duration else 0.0

    assert packet_durations == pytest.approx([float(v) for v in intervals], abs=0.002)
    assert last_packet_duration == pytest.approx(float(intervals[-1]), abs=0.002)
    assert packet_ends[-1] == pytest.approx(expected_duration, abs=0.002)
    assert stream_duration == pytest.approx(expected_duration, abs=0.002)
    assert container_duration == pytest.approx(expected_duration, abs=0.002)
    assert probe_video(str(proxy)).duration_seconds == pytest.approx(expected_duration, abs=0.002)


def test_sequence_proxy_variable_timing_bypasses_ffmpeg_image2(
    tmp_path, monkeypatch, proxy_codec_inventory
):
    from localsr.core import sequence_proxy
    from localsr.core.external_ffmpeg import ExternalFFmpeg
    from localsr.worker.sequence_proxy import run_sequence_proxy

    fake = ExternalFFmpeg(
        path="/nonexistent/ffmpeg",
        version="7.0",
        encoders=frozenset({"libx264"}),
    )
    monkeypatch.setattr(sequence_proxy, "_resolve_h264_ffmpeg", lambda _ext: (fake, "libx264"))

    def forbid_image2(*_args, **_kwargs):
        raise AssertionError("FFmpeg image2 path must not run for variable-interval sequences")

    monkeypatch.setattr(sequence_proxy, "_encode_via_ffmpeg_image2", forbid_image2)

    intervals = (Fraction("0.5"), Fraction("0.125"), Fraction("0.375"))
    first = _write_timed_png_sequence(tmp_path / "seq", intervals, nominal_fps="24")
    proxy = tmp_path / "cache" / "proxy_pyav.mp4"
    result = run_sequence_proxy(
        {
            "request_id": 1,
            "media_path": str(first),
            "output_path": str(proxy),
            "external_ffmpeg": fake.path,
            "max_dimension": 128,
        },
        send=lambda _message: None,
    )
    if proxy_codec_inventory == "release":
        proxy = proxy.with_suffix(".webm")
    assert Path(result.output_path) == proxy
    assert result.duration_seconds == pytest.approx(1.0, abs=0.002)
    assert timestamps(proxy) == pytest.approx([0.0, 0.5, 0.625], abs=0.001)
    assert probe_video(str(proxy)).duration_seconds == pytest.approx(1.0, abs=0.002)
    if proxy_codec_inventory == "release":
        with av.open(str(proxy)) as container:
            assert container.streams.video[0].average_rate == Fraction(8, 3)


def test_linux_sequence_proxy_is_vp9_webm_even_with_a_user_ffmpeg(tmp_path, monkeypatch):
    """PA-13: on Linux the playback copy is always the bundled VP9 WebM. The AppImage's
    GStreamer has no H.264 decoder (and a .deb without gst-libav neither), so the H.264 MP4 a
    user's FFmpeg (or a PyAV build with libx264) writes would not play in the window."""
    import sys

    from PIL import Image

    from localsr.core import sequence_proxy
    from localsr.core.external_ffmpeg import ExternalFFmpeg

    fake = ExternalFFmpeg(
        path="/nonexistent/ffmpeg",
        version="7.0",
        encoders=frozenset({"libx264"}),
    )
    monkeypatch.setattr(sequence_proxy, "_resolve_h264_ffmpeg", lambda _ext: (fake, "libx264"))

    def forbid_image2(*_args, **_kwargs):
        raise AssertionError("Linux playback copies must not go through the user's FFmpeg")

    monkeypatch.setattr(sequence_proxy, "_encode_via_ffmpeg_image2", forbid_image2)
    folder = tmp_path / "seq"
    folder.mkdir()
    for idx in range(4):
        rgb = np.full((48, 64, 3), idx * 50 + 20, dtype=np.uint8)
        Image.fromarray(rgb).save(folder / f"frame_{idx + 1:04d}.png")
    monkeypatch.setattr(sys, "platform", "linux")

    result = sequence_proxy.make_sequence_proxy(
        folder / "frame_0001.png",
        tmp_path / "cache" / "proxy.mp4",
        fps=24.0,
        max_dimension=128,
        external_ffmpeg=fake.path,
    )
    assert Path(result.output_path) == tmp_path / "cache" / "proxy.webm"
    with av.open(result.output_path) as container:
        assert container.streams.video[0].codec_context.name in {"vp9", "libvpx-vp9"}
        assert sum(1 for _ in container.decode(video=0)) == 4


def test_sequence_proxy_variable_timing_mpeg4_time_base_cap(tmp_path, monkeypatch):
    from localsr.core import sequence_proxy

    if "mpeg4" not in av.codecs_available:
        pytest.skip("mpeg4 encoder unavailable")

    real_codecs = av.codecs_available
    monkeypatch.setattr(av, "codecs_available", real_codecs - {"libx264", "h264"})
    # The MPEG-4 fallback is the Mac/Windows route; Linux always writes VP9 WebM (PA-13).
    monkeypatch.setattr(sequence_proxy, "_webkitgtk_playback", lambda: False)

    intervals = (Fraction("0.0416667"), Fraction("0.0833333"), Fraction("0.5"))
    assert sequence_proxy._variable_time_base(intervals, "mpeg4") == Fraction(1, 65_535)
    assert sequence_proxy._variable_time_base(intervals, "libx264") == Fraction(1, 1_000_000)

    first = _write_timed_png_sequence(tmp_path / "seq", intervals, nominal_fps="24")
    proxy = tmp_path / "cache" / "proxy_mpeg4.mp4"
    result = sequence_proxy.make_sequence_proxy(first, proxy, max_dimension=128)
    expected_duration = float(sum(intervals))
    assert result.duration_seconds == pytest.approx(expected_duration, abs=0.002)
    assert timestamps(proxy) == pytest.approx([0.0, 0.0416667, 0.125], abs=0.001)
    assert probe_video(str(proxy)).duration_seconds == pytest.approx(expected_duration, abs=0.002)


def test_sequence_proxy_explicit_fps_override_uses_constant_rate(
    tmp_path, monkeypatch, proxy_codec_inventory
):
    from localsr.core import sequence_proxy

    if proxy_codec_inventory == "release":
        monkeypatch.setattr(sequence_proxy, "_resolve_h264_ffmpeg", lambda _ext: None)
    intervals = (
        Fraction("0.5"),
        Fraction("0.125"),
        Fraction("0.375"),
        Fraction("0.25"),
    )
    first = _write_timed_png_sequence(tmp_path / "seq", intervals, nominal_fps="24")
    proxy = tmp_path / "cache" / "proxy_cfr.mp4"
    result = sequence_proxy.make_sequence_proxy(first, proxy, fps=10.0, max_dimension=128)
    if proxy_codec_inventory == "release":
        proxy = proxy.with_suffix(".webm")
    assert Path(result.output_path) == proxy

    expected_duration = len(intervals) / 10.0
    assert result.fps == pytest.approx(10.0)
    assert result.duration_seconds == pytest.approx(expected_duration, abs=0.002)
    assert timestamps(proxy) == pytest.approx([i / 10.0 for i in range(len(intervals))], abs=0.001)
    assert probe_video(str(proxy)).duration_seconds == pytest.approx(expected_duration, abs=0.002)
