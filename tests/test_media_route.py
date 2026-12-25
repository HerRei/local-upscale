"""A video job logs one line naming the decoder and encoder it used (lane 464/475)."""

from fractions import Fraction

import av
import numpy as np
import pytest

import localsr.worker.server as server_module
from localsr.core.media_route import collected_routes, note_route, route_line
from localsr.worker.server import WorkerServer


def _clip(path, frames=12):
    with av.open(str(path), "w") as container:
        stream = container.add_stream("ffv1", rate=25)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        for index in range(frames):
            pixels = np.full((48, 64, 3), (index * 20) % 256, np.uint8)
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            frame.pts, frame.time_base = index, Fraction(1, 25)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def test_the_last_note_of_a_kind_wins_and_the_line_lists_them_in_order():
    with collected_routes() as routes:
        note_route("encode", "libsvtav1, software")
        note_route("decode", "av1, hardware (d3d11va)")
        note_route("decode", "libdav1d, software (hardware av1 on d3d11va failed: probe)")
    note_route("decode", "outside any job")
    assert route_line(routes) == (
        "Video route: decode libdav1d, software (hardware av1 on d3d11va failed: probe); "
        "encode libsvtav1, software"
    )
    assert route_line({}) == ""


@pytest.mark.parametrize("codec,encoder", [("ffv1", "ffv1"), ("av1", "libsvtav1")])
def test_a_video_job_logs_its_decoder_and_encoder_once(tmp_path, monkeypatch, codec, encoder):
    if codec == "av1" and "libsvtav1" not in av.codecs_available:
        pytest.skip("no AV1 encoder")
    monkeypatch.delenv("LOCALSR_HW_DECODE", raising=False)
    monkeypatch.delenv("LOCALSR_HW_AV1_ENCODE", raising=False)
    messages = []
    monkeypatch.setattr(server_module, "send_message", messages.append)
    WorkerServer()._run_video_job(
        "route",
        {
            "video_path": str(_clip(tmp_path / "in.mkv")),
            "model_path": "",
            "output_video_path": str(tmp_path / f"out.{'mkv' if codec == 'ffv1' else 'mp4'}"),
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 64,
            "halo": 4,
            "safe_memory": False,
            "output_scale": 1,
            "video_codec": codec,
            "container": "mkv" if codec == "ffv1" else "mp4",
            "stages": [{"step": "deinterlace", "params": {"mode": "frame"}}],
        },
    )
    assert [type(m).__name__ for m in messages if type(m).__name__ == "VideoJobCompleted"]
    lines = [
        m.message
        for m in messages
        if type(m).__name__ == "LogMessage" and m.message.startswith("Video route:")
    ]
    assert lines == [f"Video route: decode ffv1, software; encode {encoder}, software"]
    assert all(m.level == "info" for m in messages if getattr(m, "message", "") in lines)
