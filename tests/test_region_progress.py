"""The squares of steps that work on regions of their own (Dust & scratches, Remove objects, Faces,
Low light, Reflections): `ImageJobProgress.region`, the pixels it hands the live preview, and
the protocol fields that tell the viewer not to draw a regular grid for them."""

from __future__ import annotations

import base64
import io
import json

import numpy as np
import pytest
from PIL import Image

from localsr.core.live_preview import LatestPreviewEncoder, encode_preview_jpeg
from localsr.core.pipeline import PipelineStage
from localsr.protocol.messages import BenchmarkTile, LivePreviewFrame, TileUpdate
from localsr.worker import patch_preview
from localsr.worker.job_progress import ImageJobProgress, region_pixels


class Preview:
    """A live preview that takes frames while ``open`` and records what it was given."""

    def __init__(self, open_: bool = True) -> None:
        self.open = open_
        self.asked: list[bool] = []
        self.frames: list[dict] = []

    def accepts(self, force: bool = False) -> bool:
        self.asked.append(force)
        return self.open or force

    def submit(self, **kwargs) -> bool:
        self.frames.append(kwargs)
        return True


def _progress(preview=None):
    sent: list = []
    pipeline = type(
        "P",
        (),
        {"stages": [PipelineStage("repair", "repair", "")], "primary_index": None, "primary": None},
    )()
    progress = ImageJobProgress("job", pipeline, "cpu", sent.append, preview or Preview())
    progress.start(0, pipeline.stages[0])
    sent.clear()
    return progress, sent


# ----- the pixels ----------------------------------------------------------------------------


def test_region_pixels_are_8_bit_three_channels_first_and_a_copy():
    floats = np.linspace(0.0, 1.0, 3 * 4 * 5, dtype=np.float32).reshape(3, 4, 5)
    shown = region_pixels(floats)
    assert shown.dtype == np.uint8 and shown.shape == (3, 4, 5)
    assert shown.min() == 0 and shown.max() == 255
    np.testing.assert_array_equal(
        region_pixels(floats.transpose(1, 2, 0), channels_last=True), shown
    )
    eight = np.arange(3 * 2 * 2, dtype=np.uint8).reshape(3, 2, 2)
    copy = region_pixels(eight)
    eight[:] = 0
    assert copy.max() == 11  # taken before the picture changed
    # 16-bit levels keep their top byte; out-of-range and NaN floats are bounded.
    assert region_pixels(np.full((3, 1, 1), 65535, np.uint16)).max() == 255
    assert region_pixels(np.full((3, 1, 1), 0x4000, np.uint16)).max() == 0x40
    odd = region_pixels(np.array([[[-0.5]], [[1.5]], [[np.nan]]], np.float32))
    assert odd.reshape(3).tolist() == [0, 255, 0]


def test_a_grey_picture_is_repeated_and_alpha_is_left_out():
    grey = np.full((1, 2, 3), 0.5, np.float32)
    shown = region_pixels(grey)
    assert shown.shape == (3, 2, 3) and (shown == shown[0]).all()
    rgba = np.zeros((4, 2, 3), np.float32)
    rgba[3] = 1.0
    assert region_pixels(rgba).max() == 0


@pytest.mark.parametrize("shape", [(40, 1), (1, 40), (1, 1)])
def test_a_one_pixel_wide_region_survives_the_preview_encoder(shape):
    height, width = shape
    pixels = region_pixels(np.random.default_rng(1).random((3, height, width)).astype(np.float32))
    encoded = encode_preview_jpeg(pixels, 1280, 80)
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
        assert image.size == (width, height)


def test_a_region_larger_than_the_preview_is_reduced_to_it():
    pixels = region_pixels(np.zeros((3, 2000, 3000), np.float32))
    encoded = encode_preview_jpeg(pixels, 1280, 80)
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
        assert max(image.size) == 1280


# ----- ImageJobProgress.region ---------------------------------------------------------------


def test_a_started_region_is_an_outline_with_no_pixels_and_no_grid():
    preview = Preview()
    progress, sent = _progress(preview)
    progress.region("started", (30, 40, 256, 128), None, 0, 5, 900, 300)
    (update,) = sent
    assert type(update).__name__ == "TileUpdate" and update.regions is True
    assert (update.output_x, update.output_y, update.output_width, update.output_height) == (
        30,
        40,
        256,
        128,
    )
    assert (update.image_width, update.image_height, update.phase) == (900, 300, "started")
    assert (update.completed_tiles, update.total_tiles, update.stage_index) == (0, 5, 0)
    assert update.jpeg_base64 == "" and preview.frames == []


def test_a_completed_region_sends_its_pixels_and_geometry_to_the_preview():
    preview = Preview()
    progress, sent = _progress(preview)
    pixels = region_pixels(np.full((3, 128, 256), 0.5, np.float32))
    progress.region("completed", (30, 40, 256, 128), pixels, 5, 5, 900, 300)
    (frame,) = preview.frames
    assert (
        frame["preview_kind"] == "tile" and frame["force"] is True
    )  # the last one is never dropped
    assert frame["pixels"] is pixels and frame["regions"] == 1 and frame["stage_index"] == 0
    assert (
        frame["output_x"],
        frame["output_y"],
        frame["output_width"],
        frame["output_height"],
    ) == (30, 40, 256, 128)
    assert (frame["image_width"], frame["image_height"], frame["active_tile_size"]) == (
        900,
        300,
        256,
    )
    (update,) = sent
    assert update.phase == "completed" and update.regions is True and update.completed_tiles == 5


def test_pixels_are_made_only_when_the_preview_would_take_them():
    preview = Preview(open_=False)
    progress, sent = _progress(preview)
    made: list[int] = []

    def pixels():
        made.append(1)
        return region_pixels(np.zeros((3, 8, 8), np.float32))

    for number in range(300):  # a step with hundreds of windows
        progress.region("completed", (0, 0, 8, 8), pixels, number + 1, 301, 64, 64)
    assert made == [] and preview.frames == [] and len(sent) == 300
    progress.region("completed", (0, 0, 8, 8), pixels, 301, 301, 64, 64)  # the last is forced
    assert made == [1] and len(preview.frames) == 1


def test_a_region_is_no_work_done_and_no_speed_measured():
    progress, _sent = _progress()
    before = (
        progress.stage_pixels_done,
        progress.stage_pixels_total,
        progress.done_tiles,
        progress.done_pixels,
        progress.inference_started_at,
        progress.first_started_at,
        progress.measurable,
    )
    progress.region("started", (0, 0, 8, 8), None, 0, 2, 64, 64)
    progress.region(
        "completed", (0, 0, 8, 8), region_pixels(np.zeros((3, 8, 8), np.float32)), 1, 2, 64, 64
    )
    assert before == (
        progress.stage_pixels_done,
        progress.stage_pixels_total,
        progress.done_tiles,
        progress.done_pixels,
        progress.inference_started_at,
        progress.first_started_at,
        progress.measurable,
    )


def test_a_region_at_the_edge_or_one_pixel_wide_keeps_its_exact_box():
    preview = Preview()
    progress, sent = _progress(preview)
    pixels = region_pixels(np.zeros((3, 300, 1), np.float32))
    progress.region("completed", (899, 0, 1, 300), pixels, 1, 1, 900, 300)
    update = sent[-1]
    assert (update.output_x, update.output_width, update.output_height) == (899, 1, 300)
    assert preview.frames[-1]["pixels"] is pixels


def test_a_box_beyond_the_picture_is_cut_and_shows_no_pixels_that_would_not_fit():
    preview = Preview()
    progress, sent = _progress(preview)
    progress.region(
        "completed",
        (800, 250, 256, 256),
        region_pixels(np.zeros((3, 256, 256), np.float32)),
        1,
        2,
        900,
        300,
    )
    update = sent[-1]
    assert (update.output_x, update.output_y, update.output_width, update.output_height) == (
        800,
        250,
        100,
        50,
    )
    assert preview.frames == []
    sent.clear()
    progress.region("started", (900, 0, 10, 10), None, 0, 1, 900, 300)  # wholly outside
    progress.region("started", (0, 0, 0, 10), None, 0, 1, 900, 300)  # empty
    assert sent == []


# ----- the wire ------------------------------------------------------------------------------


def test_the_regions_field_is_sent_only_when_true():
    base = ("job", "started", 0, 1, 0, 0, 8, 8, 64, 64, 8)
    plain = json.loads(TileUpdate(*base).to_json())
    assert "regions" not in plain["data"]
    assert json.loads(TileUpdate(*base, regions=True).to_json())["data"]["regions"] is True
    frame = ("job", 1, "tile", "")
    assert "regions" not in json.loads(LivePreviewFrame(*frame).to_json())["data"]
    assert json.loads(LivePreviewFrame(*frame, regions=True).to_json())["data"]["regions"] is True
    assert "regions" not in json.loads(BenchmarkTile(*base).to_json())["data"]


# ----- the sampler and the patch preview ------------------------------------------------------


def test_the_sampler_says_ahead_whether_it_will_take_a_frame():
    now = [0.0]
    encoder = LatestPreviewEncoder(lambda _packet: None, clock=lambda: now[0], max_fps=2.0)
    try:
        assert encoder.accepts() is True
        encoder.submit(job_id="j", preview_kind="tile", pixels=np.zeros((3, 4, 4), np.uint8))
        assert encoder.accepts() is False and encoder.accepts(force=True) is True
        now[0] = 0.6
        assert encoder.accepts() is True
    finally:
        encoder.close()
    assert LatestPreviewEncoder(lambda _packet: None, enabled=False).accepts(force=True) is False


def test_the_patch_preview_takes_region_reports_and_sends_nothing_for_them():
    progress = patch_preview._NullProgress("patch")
    assert progress.region("completed", (0, 0, 8, 8), lambda: 1 / 0, 1, 1, 64, 64) is None
    sent: list = []
    stage = patch_preview._StageProgress("patch", 0, 1, sent.append)
    stage.region("started", (0, 0, 8, 8), None, 0, 1, 64, 64)
    assert sent == []
