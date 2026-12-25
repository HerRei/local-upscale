"""A file that is no video at all is called damaged, not a format FFmpeg would open (R2-03)."""

from __future__ import annotations

import random

import pytest

from localsr.core.media_codecs import EXTERNAL_FFMPEG_REQUIRED, UndecodableVideoError
from localsr.core.video_io import probe_video, probe_video_preview
from localsr.worker.server import _probe_error_message


def test_random_bytes_named_mp4_are_damaged_not_a_job_for_ffmpeg(tmp_path):
    garbage = tmp_path / "garbage.mp4"
    garbage.write_bytes(random.Random(3).randbytes(3000))
    for probe in (probe_video_preview, probe_video):
        with pytest.raises(ValueError) as caught:
            probe(str(garbage))
        assert not isinstance(caught.value, UndecodableVideoError)
        assert getattr(caught.value, "reason", "") != EXTERNAL_FFMPEG_REQUIRED
        assert _probe_error_message(caught.value, str(garbage)) == (
            "garbage.mp4 is damaged or is not a video format LocalSR can read."
        )


def test_a_container_this_build_cannot_open_still_asks_for_ffmpeg(tmp_path):
    # An ASF (WMV) header with a broken body: a user's FFmpeg may still read such a file.
    asf = tmp_path / "clip.wmv"
    header = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
    asf.write_bytes(header + random.Random(4).randbytes(3000))
    with pytest.raises(UndecodableVideoError):
        probe_video_preview(str(asf))
