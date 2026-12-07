"""A video or image sequence with transparency says that its output is opaque."""

import av
import numpy as np
import pytest
from PIL import Image

from localsr.core.video_io import source_has_alpha


def _write_video(path, codec, pix_fmt, frame_format, channels, **options):
    with av.open(str(path), "w") as container:
        stream = container.add_stream(codec, rate=12, options=options)
        stream.width, stream.height, stream.pix_fmt = 32, 16, pix_fmt
        for index in range(3):
            pixels = np.full((16, 32, channels), 40 * index, dtype=np.uint8)
            if channels == 4:
                pixels[..., 3] = 0
                pixels[:, :16, 3] = 255
            frame = av.VideoFrame.from_ndarray(pixels, format=frame_format)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def test_a_video_with_an_alpha_plane_is_noticed_and_an_opaque_one_is_not(tmp_path):
    transparent = tmp_path / "cut-out.mov"
    _write_video(transparent, "png", "rgba", "rgba", 4)
    opaque = tmp_path / "plain.mov"
    _write_video(opaque, "png", "rgb24", "rgb24", 3)

    assert source_has_alpha(str(transparent))
    assert not source_has_alpha(str(opaque))


def test_a_webm_with_its_alpha_side_channel_is_noticed(tmp_path):
    # VP9 keeps the alpha in a side channel: the decoded stream reads yuv420p, and only
    # the stream's alpha_mode tag tells.
    path = tmp_path / "cut-out.webm"
    try:
        _write_video(path, "libvpx-vp9", "yuva420p", "rgba", 4)
    except (av.error.FFmpegError, ValueError) as error:
        pytest.skip(f"no VP9 encoder with alpha here: {error}")
    with av.open(str(path)) as container:
        if container.streams.video[0].metadata.get("alpha_mode") != "1":
            pytest.skip("this FFmpeg did not write the alpha side channel")
    assert source_has_alpha(str(path))


def test_an_image_sequence_is_judged_by_its_first_frame(tmp_path):
    transparent = tmp_path / "transparent"
    opaque = tmp_path / "opaque"
    for folder, mode in ((transparent, "RGBA"), (opaque, "RGB")):
        folder.mkdir()
        for index in range(3):
            Image.new(mode, (16, 8), (10, 20, 30, 0)[: len(mode)]).save(
                folder / f"frame_{index:03d}.png"
            )
    assert source_has_alpha(str(transparent), image_sequence=True)
    assert source_has_alpha(str(transparent))
    assert not source_has_alpha(str(opaque), image_sequence=True)


def test_a_file_that_cannot_be_read_is_never_a_reason_to_fail(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video")
    assert not source_has_alpha(str(broken))
    assert not source_has_alpha(str(tmp_path / "missing.mov"))
