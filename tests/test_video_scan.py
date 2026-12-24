"""Inverse telecine (the Deinterlace step's film mode) and the scan check, on clips made here
with a known 3:2 pulldown, known interlacing or none, and no flags saying so."""

import json
import os
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import cv2
import numpy as np
import pytest

import localsr.worker.server as server_module
from localsr.core.steps import STEPS_BY_ID, validate_step_params
from localsr.core.video_io import check_video_scan, decode_timed_frames, probe_video
from localsr.core.video_normalization import (
    Deinterlace,
    check_scan,
    display_frames,
    inverse_telecine_available,
)
from localsr.worker.server import WorkerServer

pytestmark = pytest.mark.skipif(
    not inverse_telecine_available(),
    reason="this media runtime lacks fieldmatch/decimate/idet/copy",
)

NTSC = Fraction(30000, 1001)


def scene(count, step=6, height=144, width=192):
    """Smooth texture panning sideways: every frame a new moment, like film."""
    rng = np.random.default_rng(3)
    texture = rng.integers(0, 256, (height, width + step * count + 8, 3)).astype(np.float32)
    texture = cv2.GaussianBlur(texture, (0, 0), 4.0)
    texture = (texture - texture.min()) / (texture.max() - texture.min()) * 255
    return [
        np.ascontiguousarray(texture[:, i * step : i * step + width]).astype(np.uint8)
        for i in range(count)
    ]


def weave(top, bottom):
    """A frame of two fields: even rows from ``top``, odd rows from ``bottom``."""
    frame = top.copy()
    frame[1::2] = bottom[1::2]
    return frame


def pulldown(film, top_first=True):
    """The 2:3 pulldown: film frames A B C D become A B (B|C) (C|D) D."""
    out = []
    for i in range(0, len(film) - 3, 4):
        a, b, c, d = film[i : i + 4]
        mixed = [weave(b, c), weave(c, d)] if top_first else [weave(c, b), weave(d, c)]
        out += [a, b, *mixed, d]
    return out


def interlace(moments, top_first=True):
    """Video interlaced field by field: each field its own moment."""
    return [
        weave(moments[i], moments[i + 1]) if top_first else weave(moments[i + 1], moments[i])
        for i in range(0, len(moments) - 1, 2)
    ]


def write(path, frames, rate=NTSC):
    """Lossless 4:4:4 FFV1 without interlace flags, as many converted files are."""
    with av.open(str(path), "w") as container:
        stream = container.add_stream("ffv1", rate=rate)
        stream.width, stream.height, stream.pix_fmt = (
            frames[0].shape[1],
            frames[0].shape[0],
            "yuv444p",
        )
        for index, pixels in enumerate(frames):
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            frame.pts, frame.time_base = index, 1 / Fraction(rate)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


FILM = scene(100)


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    folder = tmp_path_factory.mktemp("scan")
    return {
        "film": write(folder / "film.mkv", pulldown(FILM)),
        "film_bff": write(folder / "film_bff.mkv", pulldown(FILM, top_first=False)),
        "interlaced": write(folder / "interlaced.mkv", interlace(scene(240, step=3))),
        "interlaced_bff": write(
            folder / "interlaced_bff.mkv", interlace(scene(240, step=3), top_first=False), 25
        ),
        "progressive": write(folder / "progressive.mkv", FILM),
        "still": write(folder / "still.mkv", [FILM[0]] * 40),
    }


@pytest.fixture(autouse=True)
def quiet_worker(monkeypatch):
    monkeypatch.setattr(server_module, "send_message", lambda message: None)


@pytest.mark.parametrize(
    "clip,kind,order",
    [
        ("film", "film", "tff"),
        ("film_bff", "film", "bff"),
        ("interlaced", "interlaced", "tff"),
        ("interlaced_bff", "interlaced", "bff"),
        ("progressive", "progressive", ""),
        ("still", "unknown", ""),
    ],
)
def test_the_scan_check_tells_film_from_interlaced_without_flags(clips, clip, kind, order):
    assert probe_video(str(clips[clip])).field_order != "tff"
    found = check_video_scan(str(clips[clip]))
    assert (found.kind, found.field_order) == (kind, order)
    if kind == "film":
        assert found.residual < 0.05
    if kind == "interlaced":
        assert found.residual > 0.5


def test_an_empty_input_is_unknown():
    assert check_scan(iter(())).kind == "unknown"


@pytest.mark.parametrize("clip,parity", [("film", "tff"), ("film_bff", "bff")])
def test_film_mode_gives_back_every_film_frame_in_order(clips, clip, parity):
    with av.open(str(clips[clip])) as container:
        stream = container.streams.video[0]
        out = list(display_frames(container, stream, deinterlace=Deinterlace("film", parity)))
    assert len(out) == len(FILM)
    for index, frame in enumerate(out):
        pixels = frame.to_ndarray(format="rgb24").astype(int)
        errors = [np.abs(pixels - original.astype(int)).mean() for original in FILM]
        assert int(np.argmin(errors)) == index
        assert min(errors) < 1.0  # 4:4:4 YUV rounding only
    times = [frame.pts * frame.time_base for frame in out]
    assert all(b - a == Fraction(1001, 24000) for a, b in zip(times, times[1:], strict=False))


def test_film_mode_runs_wherever_the_flags_point(clips):
    assert Deinterlace("film").frames_per_source_frame == Fraction(4, 5)
    with av.open(str(clips["film"])) as container:
        stream = container.streams.video[0]
        first = next(container.decode(stream))
        chain = Deinterlace("film").filter_chain(stream, first)
    assert [name for name, _ in chain] == ["fieldmatch", "bwdif", "decimate"]
    assert "order=auto" in chain[0][1]


def job(source, output, params, **extra):
    messages = []
    server_module.send_message = messages.append
    WorkerServer()._run_video_job(
        "scan",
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
            "video_codec": "ffv1",
            "container": "mkv",
            "stages": [{"step": "deinterlace", "params": params}],
            **extra,
        },
    )
    completed = [m for m in messages if type(m).__name__ == "VideoJobCompleted"]
    return completed[0].notes if completed else ""


def test_a_film_job_writes_23_976_fps_with_the_film_frames(clips, tmp_path):
    output = tmp_path / "out.mkv"
    job(clips["film"], output, {"mode": "film", "parity": "tff"})
    probe = probe_video(str(output))
    assert probe.fps == pytest.approx(24000 / 1001)
    frames = list(decode_timed_frames(str(output)))
    assert len(frames) == len(FILM)
    # Matroska keeps milliseconds.
    span = float(frames[-1].timestamp - frames[0].timestamp)
    assert span == pytest.approx(1001 / 24000 * (len(FILM) - 1), abs=0.001)
    # The job writes 4:2:0, so colour edges differ by a few levels; a neighbouring film
    # frame differs by tens.
    for index, frame in enumerate(frames):
        errors = [np.abs(frame.rgb.astype(int) - o.astype(int)).mean() for o in FILM]
        assert int(np.argmin(errors)) == index and min(errors) < 4.0


@pytest.mark.parametrize(
    "clip,note,frames",
    [
        ("film", "Film found · back to 23.976 fps", 100),
        ("interlaced", "Interlaced found · deinterlaced", 120),
        ("progressive", "Not interlaced · kept as it is", 100),
    ],
)
def test_detect_picks_film_deinterlace_or_nothing(clips, tmp_path, clip, note, frames):
    output = tmp_path / "out.mkv"
    notes = job(clips[clip], output, {"mode": "detect"})
    assert note in notes
    written = list(decode_timed_frames(str(output)))
    assert len(written) == frames
    if clip == "progressive":
        for original, kept in zip(FILM, written, strict=True):
            assert np.abs(kept.rgb.astype(int) - original.astype(int)).mean() < 4.0


def test_film_and_detect_need_the_filters(clips, tmp_path, monkeypatch):
    from localsr.core import video_pipeline

    monkeypatch.setattr(video_pipeline, "inverse_telecine_available", lambda: False)
    for mode in ("film", "detect"):
        with pytest.raises(ValueError, match="cannot undo a pulldown"):
            job(clips["film"], tmp_path / f"{mode}.mkv", {"mode": mode})


def test_the_modes_are_in_the_registry_and_the_feature_follows_the_runtime(monkeypatch):
    step = STEPS_BY_ID["deinterlace"]
    for mode in ("film", "detect"):
        validate_step_params(step, {"mode": mode, "parity": "auto"})
    with pytest.raises(ValueError):
        validate_step_params(step, {"mode": "pulldown"})
    assert "video_inverse_telecine" in server_module._engine_features([])
    from localsr.core import media_features, video_normalization

    monkeypatch.setattr(video_normalization.av.filter, "filters_available", {"bwdif"})
    # The answer is kept for a build of the media runtime; another build is asked again.
    monkeypatch.setattr(media_features, "_media_runtime_key", lambda: "another build")
    assert "video_inverse_telecine" not in server_module._engine_features([])


def test_the_frame_chain_refuses_film_frames_it_did_not_decode():
    from localsr.core.video_chain import VIDEO_STEP_HANDLERS, StreamFrame, VideoStepContext
    from localsr.core.video_io import TimedVideoFrame
    from localsr.core.video_pipeline import VideoFixStage

    shared = SimpleNamespace(check_cancelled=lambda: None, field_order="unknown")
    stage = VideoFixStage("", None, step_id="deinterlace", params={"mode": "film"})
    run = VIDEO_STEP_HANDLERS["deinterlace"](stage, VideoStepContext(shared, 0, False, False))
    frame = TimedVideoFrame(0, FILM[0], Fraction(0), Fraction(1, 30), Fraction(1, 30))
    with pytest.raises(ValueError, match="where the video is decoded"):
        list(run(iter([StreamFrame(frame)])))
    decoded = StreamFrame(
        TimedVideoFrame(0, FILM[0], Fraction(0), Fraction(1, 30), Fraction(1, 30), True)
    )
    assert len(list(run(iter([decoded])))) == 1


def test_the_worker_answers_a_scan_check(clips, monkeypatch):
    messages = []
    monkeypatch.setattr(server_module, "send_message", messages.append)
    server = WorkerServer()
    server._answer_scan_check({"request_id": 7, "media_path": str(clips["film_bff"])})
    answer = messages[-1]
    assert type(answer).__name__ == "ScanCheckInfo"
    assert (answer.request_id, answer.scan, answer.field_order) == (7, "film", "bff")
    assert json.loads(answer.to_json())["type"] == "scan_check"
    server._answer_scan_check({"request_id": 8})
    assert (messages[-1].request_id, messages[-1].scan) == (8, "unknown")
    assert messages[-1].reason


def test_a_video_the_runtime_cannot_decode_is_checked_on_its_first_frames_only(
    clips, tmp_path, monkeypatch
):
    from contextlib import contextmanager

    from localsr.core import external_ffmpeg, media_bridge

    path = tmp_path / "clip.ts"
    path.write_bytes(b"0" * 64)
    asked = {}

    @contextmanager
    def first_frames(source, **options):
        asked.update(options, source=source)
        yield str(clips["film"])

    monkeypatch.setattr(
        external_ffmpeg, "plan_source", lambda *a, **k: SimpleNamespace(video_decodable=False)
    )
    monkeypatch.setattr(media_bridge, "load_media_bridge", lambda _path: object())
    monkeypatch.setattr(media_bridge, "first_frame_source", first_frames)
    messages = []
    monkeypatch.setattr(server_module, "send_message", messages.append)
    WorkerServer()._answer_scan_check({"request_id": 3, "media_path": str(path)})
    assert (messages[-1].scan, messages[-1].field_order) == ("film", "tff")
    # Only the frames the check reads are converted, without the soundtrack.
    assert asked["source"] == str(path) and asked["frames"] == 120
    assert asked["cancel_event"] is not None


def test_a_scan_check_that_takes_too_long_answers_unknown(clips, monkeypatch):
    import time

    from localsr.core import video_io

    def endless(path, cancel_event=None):
        while not cancel_event.is_set():
            time.sleep(0.01)
        raise InterruptedError("stopped")

    monkeypatch.setattr(server_module, "SCAN_CHECK_SECONDS", 0.2)
    monkeypatch.setattr(video_io, "check_video_scan", endless)
    messages = []
    monkeypatch.setattr(server_module, "send_message", messages.append)
    started = time.monotonic()
    WorkerServer()._answer_scan_check({"request_id": 4, "media_path": str(clips["film"])})
    assert time.monotonic() - started < 5
    assert (messages[-1].scan, messages[-1].reason) == ("unknown", "timed out")


def test_film_runs_only_on_29_97_or_30_fps(tmp_path):
    pal = write(tmp_path / "pal.mkv", pulldown(FILM), Fraction(25))
    with pytest.raises(ValueError, match="29.97 or 30 fps"):
        job(pal, tmp_path / "out.mkv", {"mode": "film"})
    # The scan check may find fields that pair, but at 25 fps nothing is decimated.
    notes = job(pal, tmp_path / "detect.mkv", {"mode": "detect"})
    assert "back to" not in notes
    assert len(list(decode_timed_frames(str(tmp_path / "detect.mkv")))) == 125


def test_film_refuses_frames_already_at_the_film_cadence(tmp_path):
    """Frames 1/23.976 s apart in a stream that says 29.97 fps: nothing to drop."""
    path = tmp_path / "cadence.mkv"
    with av.open(str(path), "w") as container:
        stream = container.add_stream("ffv1", rate=NTSC)
        stream.width, stream.height, stream.pix_fmt = 192, 144, "yuv444p"
        stream.time_base = Fraction(1, 24000)
        for index, pixels in enumerate(FILM[:60]):
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            frame.pts, frame.time_base = index * 1001, Fraction(1, 24000)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    with pytest.raises(ValueError, match="29.97 or 30 fps"):
        job(path, tmp_path / "out.mkv", {"mode": "film"})


def flagged(path, frames, order="tff"):
    """MPEG-2 with every frame flagged interlaced (``order`` first), whatever it shows."""
    with av.open(str(path), "w", format="matroska") as output:
        stream = output.add_stream("mpeg2video", rate=NTSC)
        stream.width, stream.height, stream.pix_fmt = 192, 144, "yuv420p"
        stream.codec_context.options = {"flags": "+ilme+ildct", "qscale": "2"}
        graph = av.filter.Graph()
        source = graph.add_buffer(width=192, height=144, format="yuv420p", time_base=1 / NTSC)
        setfield = graph.add("setfield", order)
        sink = graph.add("buffersink")
        source.link_to(setfield)
        setfield.link_to(sink)
        graph.configure()
        for index, pixels in enumerate(frames):
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24").reformat(format="yuv420p")
            frame.pts, frame.time_base = index, 1 / NTSC
            graph.push(frame)
            for packet in stream.encode(graph.pull()):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
    return path


def luma(rgb):
    return rgb.astype(float) @ np.array([0.299, 0.587, 0.114])


def through_420(path, frames):
    """``frames`` (RGB) as the job writes them: lossless FFV1 in 4:2:0, decoded again.

    The 4:2:0 rounding of RGB differs a little between platforms' scalers, so the written
    clip is compared with the same frames through the same conversion, not with the
    unconverted decode.
    """
    with av.open(str(path), "w") as container:
        stream = container.add_stream("ffv1", rate=NTSC)
        stream.width, stream.height, stream.pix_fmt = 192, 144, "yuv420p"
        for index, pixels in enumerate(frames):
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24").reformat(format="yuv420p")
            frame.pts, frame.time_base = index, 1 / NTSC
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return [luma(f.rgb) for f in decode_timed_frames(str(path))]


def test_detect_passes_flagged_progressive_frames_through(tmp_path):
    source = flagged(tmp_path / "psf.mkv", FILM[:60])
    with av.open(str(source)) as container:
        assert all(frame.interlaced_frame for frame in container.decode(container.streams.video[0]))
    # Decoding as the file is, with no bwdif on the flagged frames.
    kept = [f.rgb for f in decode_timed_frames(str(source), deinterlace=Deinterlace("keep"))]
    output = tmp_path / "out.mkv"
    assert "Not interlaced · kept as it is" in job(source, output, {"mode": "detect"})
    written = [luma(f.rgb) for f in decode_timed_frames(str(output))]
    assert len(written) == len(kept)

    def distance(a, b):
        return max(np.abs(x - y).mean() for x, y in zip(a, b, strict=True))

    # Written exactly as the kept frames are (0.0 on macOS and Linux)...
    assert distance(written, through_420(tmp_path / "kept.mkv", kept)) < 0.05
    # ...while the default bwdif would have rebuilt every other row (1.0 levels away).
    rebuilt = [f.rgb for f in decode_timed_frames(str(source))]
    assert distance(written, through_420(tmp_path / "rebuilt.mkv", rebuilt)) > 0.6


def test_keep_decodes_flagged_frames_exactly_as_they_are(tmp_path):
    from localsr.core.video_io import _frame_rgb

    source = flagged(tmp_path / "psf.mkv", FILM[:20])
    with av.open(str(source)) as container:
        stream = container.streams.video[0]
        plain = [_frame_rgb(stream, frame, "reject") for frame in container.decode(stream)]
    kept = [f.rgb for f in decode_timed_frames(str(source), deinterlace=Deinterlace("keep"))]
    assert len(kept) == len(plain)
    for a, b in zip(kept, plain, strict=True):
        np.testing.assert_array_equal(a, b)


def duplicated_cadence(film):
    """29.97p of 23.976 film whose pulldown was already field-matched: every fifth frame
    repeats the one before it (A B C D D)."""
    out = []
    for i in range(0, len(film) - 3, 4):
        a, b, c, d = film[i : i + 4]
        out += [a, b, c, d, d.copy()]
    return out


def test_detect_finds_film_in_a_duplicated_frame_cadence(tmp_path):
    source = write(tmp_path / "dups.mkv", duplicated_cadence(FILM))
    found = check_video_scan(str(source))
    assert (found.kind, found.duplicates) == ("film", True)
    output = tmp_path / "out.mkv"
    assert "Film found · back to 23.976 fps" in job(source, output, {"mode": "detect"})
    frames = list(decode_timed_frames(str(output)))
    assert len(frames) == len(FILM)
    for index, frame in enumerate(frames):
        errors = [np.abs(frame.rgb.astype(int) - o.astype(int)).mean() for o in FILM]
        assert int(np.argmin(errors)) == index


def test_a_deinterlaced_double_rate_intermediate_passes_through(tmp_path):
    """Progressive 59.94p made from interlaced video (as QTGMC leaves it): untouched."""
    source = write(tmp_path / "double.mkv", scene(120, step=3), Fraction(60000, 1001))
    assert check_video_scan(str(source)).kind == "progressive"
    output = tmp_path / "out.mkv"
    assert "Not interlaced · kept as it is" in job(source, output, {"mode": "detect"})
    assert len(list(decode_timed_frames(str(output)))) == 120


def test_the_shipped_media_runtime_policy_lists_the_filters():
    root = Path(__file__).resolve().parents[1]
    policy = json.loads((root / "packaging/ffmpeg/codec-policy.json").read_text())
    assert {"fieldmatch", "decimate", "idet", "copy"} <= set(policy["filters"])


def test_a_scan_check_that_cannot_read_the_frames_keeps_the_video(clips, tmp_path, monkeypatch):
    from localsr.core import video_pipeline

    def unreadable(*_args):
        raise ValueError("fieldmatch cannot read this picture format")

    monkeypatch.setattr(video_pipeline, "check_video_scan", unreadable)
    output = tmp_path / "out.mkv"
    assert "Scan unclear · kept as it is" in job(clips["film"], output, {"mode": "detect"})
    assert len(list(decode_timed_frames(str(output)))) == 125


def test_the_film_rate_is_read_from_reordered_timestamps_too(tmp_path):
    """B-frames reach the demuxer ahead of their place; the rate must not drift for that."""
    from localsr.core.video_io import frame_rate_from_timestamps

    path = tmp_path / "bframes.mkv"
    with av.open(str(path), "w", format="matroska") as output:
        stream = output.add_stream("mpeg2video", rate=NTSC)
        stream.width, stream.height, stream.pix_fmt = 192, 144, "yuv420p"
        stream.codec_context.options = {"bf": "2", "qscale": "2"}
        for index, pixels in enumerate(duplicated_cadence(FILM)):
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24").reformat(format="yuv420p")
            frame.pts, frame.time_base = index, 1 / NTSC
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
    assert frame_rate_from_timestamps(str(path)) == pytest.approx(30000 / 1001, rel=0.001)
    assert "Film found · back to 23.976 fps" in job(path, tmp_path / "out.mkv", {"mode": "detect"})


def _comb_excess(rgb_frames):
    values = []
    for rgb in rgb_frames:
        y = luma(rgb)
        inter = np.abs(y[1:-1] - 0.5 * (y[:-2] + y[2:]))
        intra = 0.5 * np.abs(y[2:] - y[:-2])
        values.append(float((inter - intra).mean()))
    return float(np.mean(values))


def _psnr_y(a_frames, b_frames):
    scores = []
    for a, b in zip(a_frames, b_frames, strict=True):
        mse = float(np.mean((luma(a) - luma(b)) ** 2))
        scores.append(99.0 if mse <= 1e-12 else float(10.0 * np.log10(255.0 * 255.0 / mse)))
    return float(np.mean(scores))


def _write_unflagged_420(path, frames, rate=NTSC):
    with av.open(str(path), "w") as container:
        stream = container.add_stream("ffv1", rate=rate)
        stream.width, stream.height, stream.pix_fmt = (
            frames[0].shape[1],
            frames[0].shape[0],
            "yuv420p",
        )
        stream.codec_context.field_order = 1  # AV_FIELD_PROGRESSIVE (bad rip)
        for index, pixels in enumerate(frames):
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24").reformat(format="yuv420p")
            frame.pts, frame.time_base = index, 1 / Fraction(rate)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def _auto_job(source, output):
    import threading

    from localsr.core.inference import InferenceEngine
    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    engine = InferenceEngine(SimpleNamespace(load=lambda *a: None, release=lambda: None))
    config = VideoJobConfig(
        str(source),
        "",
        str(output),
        None,
        "cpu",
        "fp32",
        64,
        4,
        False,
        output_scale=1,
        video_codec="ffv1",
        container="mkv",
        preprocess_stages=(),
    )
    run_video_job(config, engine, threading.Event())
    return " · ".join(engine.take_notes())


def test_auto_deinterlaces_unflagged_combed_video(tmp_path):
    moments = scene(120, step=3)
    woven = interlace(moments, top_first=True)
    gt_even = [moments[2 * i] for i in range(len(woven))]
    source = _write_unflagged_420(tmp_path / "il_noflag.mkv", woven)
    assert probe_video(str(source)).field_order == "progressive"

    out_auto = tmp_path / "auto.mkv"
    out_detect = tmp_path / "detect.mkv"
    _auto_job(source, out_auto)
    job(source, out_detect, {"mode": "detect"})

    auto_frames = [f.rgb for f in decode_timed_frames(str(out_auto))]
    detect_frames = [f.rgb for f in decode_timed_frames(str(out_detect))]
    assert len(auto_frames) == len(woven)
    assert _comb_excess(auto_frames) < _comb_excess(woven) * 0.25
    assert _psnr_y(auto_frames, gt_even) >= _psnr_y(detect_frames, gt_even) - 0.5


def test_auto_corrects_wrong_field_order_flag(tmp_path):
    moments = scene(120, step=3)
    woven_tff = interlace(moments, top_first=True)
    gt_even = [moments[2 * i] for i in range(len(woven_tff))]
    # Content is TFF, but bitstream flags claim BFF.
    source = flagged(tmp_path / "wrong_flag_bff.mkv", woven_tff, order="bff")
    assert probe_video(str(source)).field_order == "bff"

    out_auto = tmp_path / "auto.mkv"
    out_wrong = tmp_path / "wrong.mkv"
    _auto_job(source, out_auto)
    job(source, out_wrong, {"mode": "frame", "parity": "bff"})

    auto_frames = [f.rgb for f in decode_timed_frames(str(out_auto))]
    wrong_frames = [f.rgb for f in decode_timed_frames(str(out_wrong))]
    assert _psnr_y(auto_frames, gt_even) > _psnr_y(wrong_frames, gt_even) + 3.0


@pytest.mark.parametrize("top_first", [True, False])
def test_field_auto_picks_order_from_unflagged_combed_content(tmp_path, top_first):
    from test_video_deinterlace import BAR_SPEED, bar_positions, moving_bar

    moments = [moving_bar(m, 320, 128) for m in range(48)]
    woven = interlace(moments, top_first=top_first)
    source = _write_unflagged_420(
        tmp_path / f"unflagged_{'tff' if top_first else 'bff'}.mkv", woven, Fraction(25)
    )
    assert probe_video(str(source)).field_order == "progressive"

    output = tmp_path / f"field_{'tff' if top_first else 'bff'}.mkv"
    notes = job(source, output, {"mode": "field", "parity": "auto"})
    assert "Already progressive" not in notes
    out_frames = list(decode_timed_frames(str(output)))
    assert len(out_frames) == len(moments)
    steps = np.diff(bar_positions(out_frames))
    assert (steps > BAR_SPEED / 2).all(), steps.round(1).tolist()


def _flat_animation(count=84, on_twos=False, width=320, height=180):
    frames = []
    for i in range(count):
        k = i // 2 if on_twos else i
        img = np.full((height, width, 3), (220, 230, 240), np.uint8)
        img[height // 2 :, :] = (160, 195, 140)
        cv2.line(img, (0, height // 2), (width, height // 2), (30, 30, 30), 2)
        cx = int(40 + k * 3.5) % (width - 40)
        cy = int(height * 0.45 + 12 * np.sin(k * 0.25))
        cv2.rectangle(img, (cx - 28, cy - 35), (cx + 28, cy + 35), (210, 90, 70), -1)
        cv2.rectangle(img, (cx - 28, cy - 35), (cx + 28, cy + 35), (20, 20, 20), 2)
        cv2.circle(img, (cx, cy - 45), 18, (245, 220, 190), -1)
        cv2.circle(img, (cx, cy - 45), 18, (20, 20, 20), 2)
        cv2.line(img, (cx - 10, cy - 48), (cx + 10, cy - 48), (20, 20, 20), 1)
        cv2.line(img, (cx - 20, cy), (cx + 20, cy), (20, 20, 20), 1)
        frames.append(img)
    return frames


@pytest.mark.parametrize("on_twos,top_first", [(False, True), (True, True), (False, False)])
def test_detect_finds_3_2_pulldown_on_flat_animation(tmp_path, on_twos, top_first):
    film = _flat_animation(84, on_twos=on_twos)
    tc_frames = pulldown(film, top_first=top_first)
    order = "tff" if top_first else "bff"
    source = _write_unflagged_420(
        tmp_path / f"anim_tc_{'2s' if on_twos else '1s'}_{order}.mkv", tc_frames
    )
    found = check_video_scan(str(source))
    assert (found.kind, found.field_order) == ("film", order)
    output = tmp_path / f"out_{'2s' if on_twos else '1s'}_{order}.mkv"
    notes = job(source, output, {"mode": "detect"})
    assert "Film found · back to 23.976 fps" in notes
    assert len(list(decode_timed_frames(str(output)))) == len(film)


def _scrolling_screen(count=120, width=1280, height=720):
    rng = np.random.default_rng(7)
    words = (
        "the of and restore video frame model noise film audio field scan light colour "
        "motion order step speed quality detail edge grain"
    ).split()
    page = np.full((2600, width, 3), 250, np.uint8)
    y = 40
    for _ in range(60):
        if y > page.shape[0] - 40:
            break
        txt = " ".join(words[rng.integers(len(words))] for _ in range(14))
        cv2.putText(
            page, txt, (60, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (40, 40, 40), 1, cv2.LINE_AA
        )
        y += 26
    off = np.zeros(count)
    t1 = np.arange(min(90, count - 30))
    off[30 : 30 + len(t1)] = (
        1400
        * (t1 - np.sin(2 * np.pi * t1 / max(1, len(t1) - 1)) * max(1, len(t1) - 1) / (2 * np.pi))
        / max(1, len(t1) - 1)
    )
    return [
        np.ascontiguousarray(page[int(round(off[t])) : int(round(off[t])) + height])
        for t in range(count)
    ]


def test_detect_keeps_progressive_60fps_scrolling_screen_recording(tmp_path):
    screen = _scrolling_screen(120, 1280, 720)
    source = _write_unflagged_420(tmp_path / "screen60.mkv", screen, Fraction(60))
    found = check_video_scan(str(source))
    assert found.kind == "progressive"
    output = tmp_path / "screen_detect.mkv"
    notes = job(source, output, {"mode": "detect"})
    assert "Not interlaced · kept as it is" in notes
    in_frames = [f.rgb for f in decode_timed_frames(str(source))]
    out_frames = [f.rgb for f in decode_timed_frames(str(output))]
    assert _psnr_y(in_frames, out_frames) > 45.0


def test_the_scan_check_of_a_small_vp9_video_keeps_the_process_alive(tmp_path):
    """G9: on Windows (PyAV 18.1.1) the scan check of a 64x64 VP9 file, its frames pushed into
    fieldmatch straight from the decoder, ended the process with an access violation. Run it
    in a child process so a crash fails this test instead of the test run."""
    clip = tmp_path / "small-vp9.mp4"
    with av.open(str(clip), mode="w", format="mp4") as container:
        stream = container.add_stream("libvpx-vp9", rate=25)
        stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
        rng = np.random.default_rng(42)
        for index in range(50):
            rgb = rng.integers(0, 255, (64, 64, 3), dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = index
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    code = (
        "import sys\n"
        "from localsr.core.video_io import check_video_scan\n"
        "print(check_video_scan(sys.argv[1]).frames)\n"
    )
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-c", code, str(clip)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert int(result.stdout.split()[-1]) > 0


def _small_av1(path, width, height, frames=60):
    """A small AV1 file, panning noise with two combed frames in five. dav1d hands out
    pictures with padded rows, so frames held by the decoder (wide rows) and frames copied
    by make_writable (narrow rows) reach the filters mixed."""
    rng = np.random.default_rng(7)
    texture = rng.integers(0, 256, (height, width + 4 * frames + 8, 3)).astype(np.uint8)
    with av.open(str(path), mode="w", format="mp4") as container:
        stream = container.add_stream("libsvtav1", rate=30)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        for index in range(frames):
            image = np.ascontiguousarray(texture[:, index * 4 : index * 4 + width])
            if index % 5 in (2, 3):
                image[1::2] = np.roll(image[1::2], 5, axis=1)
            for packet in stream.encode(av.VideoFrame.from_ndarray(image, format="rgb24")):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


@pytest.mark.skipif("libsvtav1" not in av.codecs_available, reason="no AV1 encoder")
def test_the_scan_check_gives_one_verdict_for_one_video(tmp_path):
    """G9 (lane 464/475): FFmpeg 8.1's idet reads the frames before and after the current one
    with the current frame's row stride (fixed upstream in 27f61c0ff5). Frames with other
    strides then read other rows, or past the end of the picture: an access violation on
    Windows, and a verdict that changes from run to run everywhere. Twenty checks of one file
    must agree, in a child process so a crash fails this test instead of the test run."""
    clips = [
        _small_av1(tmp_path / "av1-64.mp4", 64, 64),
        _small_av1(tmp_path / "av1.mp4", 320, 180),
    ]
    code = (
        "import sys\n"
        "from localsr.core.video_io import check_video_scan\n"
        "for path in sys.argv[1:]:\n"
        "    print(len({check_video_scan(path) for _ in range(20)}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-c", code, *map(str, clips)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.split() == ["1", "1"]


def test_the_scan_checks_graphs_run_side_by_side_with_the_serial_verdicts(clips, monkeypatch):
    # Every video job runs the scan check before its first frame; fieldmatch in both field
    # orders took ~2 x 23 ms a 1080p frame one after the other (7.5 s for 120 frames, lane 413).
    import threading
    from concurrent.futures import Future

    from localsr.core import video_normalization as normalization

    class OneAtATime:
        def __init__(self, *_args, **_kwargs):
            pass

        def submit(self, fn, *args):
            done = Future()
            done.set_result(fn(*args))
            return done

        def shutdown(self, *_args, **_kwargs):
            pass

    with monkeypatch.context() as serial:
        serial.setattr(normalization, "ThreadPoolExecutor", OneAtATime, raising=False)
        expected = {name: check_video_scan(str(path)) for name, path in clips.items()}

    pushed_from: set[int] = set()

    class Watched:
        def __init__(self, graph):
            self.graph = graph

        def push(self, frame):
            pushed_from.add(threading.get_ident())
            self.graph.push(frame)

        def pull(self):
            return self.graph.pull()

    single, chained = normalization._single_filter_graph, normalization._filter_graph_without_rate
    monkeypatch.setattr(normalization, "_single_filter_graph", lambda *a: Watched(single(*a)))
    monkeypatch.setattr(
        normalization, "_filter_graph_without_rate", lambda *a: Watched(chained(*a))
    )
    found = {name: check_video_scan(str(path)) for name, path in clips.items()}
    assert found == expected
    assert len(pushed_from - {threading.get_ident()}) >= 2
