"""Video frames are converted by one swscale context per stream, not one per frame.

A frame's own ``to_ndarray(format=...)`` or ``reformat(...)`` builds a new swscale
context, which starts one thread per CPU and stops them again with the frame: on a
24-core PC that was 48 thread starts per video frame.
"""

import os
from fractions import Fraction

import av
import numpy as np
import pytest

from localsr.core import video_io
from localsr.core.video_io import decode_timed_frames, encode_video


def write_clip(path, frames=8, width=96, height=64):
    rng = np.random.default_rng(5)
    with av.open(str(path), "w", format="matroska") as container:
        stream = container.add_stream("ffv1", rate=Fraction(24, 1))
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        for index in range(frames):
            rgb = rng.integers(0, 255, (height, width, 3), dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(format="yuv420p")
            frame.pts = index
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


@pytest.fixture
def counting(monkeypatch):
    """Counts the reformatters video_io makes; each is a real one."""
    made = []
    real = av.video.reformatter.VideoReformatter

    def reformatter():
        made.append(real())
        return made[-1]

    monkeypatch.setattr(video_io, "VideoReformatter", reformatter)
    return made


def test_decoding_converts_every_frame_with_one_reformatter(tmp_path, counting):
    clip = write_clip(tmp_path / "in.mkv")
    frames = list(decode_timed_frames(str(clip)))
    assert len(frames) == 8
    assert len(counting) == 1
    # Same pixels as converting each frame by itself, as before.
    with av.open(str(clip)) as container:
        stream = container.streams.video[0]
        tags = video_io._capture_stream_color(stream)
        direct = [
            video_io._frame_rgb(stream, frame, "reject", stream_tags=tags)
            for frame in container.decode(stream)
        ]
    for timed, expected in zip(frames, direct, strict=True):
        np.testing.assert_array_equal(timed.rgb, expected)


def test_encoding_converts_every_frame_with_one_reformatter(tmp_path, counting):
    rng = np.random.default_rng(6)
    pictures = [rng.integers(0, 255, (64, 96, 3), dtype=np.uint8) for _ in range(8)]
    output = encode_video(
        iter(pictures),
        str(tmp_path / "out.mkv"),
        fps=24,
        container_format="mkv",
        video_codec="ffv1",
        width=96,
        height=64,
    )
    # One for HDR frames and one for SDR frames, made once for the whole stream.
    assert len(counting) == 2
    with av.open(output) as container:
        assert sum(1 for _ in container.decode(video=0)) == 8


@pytest.mark.skipif(not os.path.isdir("/proc/self/task"), reason="reads Linux /proc")
@pytest.mark.skipif(
    len(getattr(os, "sched_getaffinity", lambda _: [0])(0)) < 2,
    reason="swscale starts no threads on one CPU",
)
def test_decoding_starts_no_threads_per_frame(tmp_path):
    clip = write_clip(tmp_path / "in.mkv", frames=10)
    seen = []
    for _ in decode_timed_frames(str(clip)):
        seen.append(set(os.listdir("/proc/self/task")))
    settled = set().union(*seen[:3])
    assert not set().union(*seen[3:]) - settled
