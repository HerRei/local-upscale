"""Text recovery: the detector's boxes, the mask and its edit, the windows, and the blend.

A stand-in session replaces ONNX Runtime: it answers with a probability map that is high where
the picture is dark, so the geometry can be checked without the detector's weights.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from localsr.core import text_recovery as text


class DarkIsText:
    """A detector session whose probability map is 0.95 where the input is dark."""

    class _Input:
        name = "x"

    def __init__(self) -> None:
        self.shapes: list[tuple[int, ...]] = []

    def get_inputs(self):
        return [self._Input()]

    def run(self, outputs, feeds):
        batch = feeds["x"]
        assert batch.dtype == np.float32 and batch.shape[:2] == (1, 3)
        self.shapes.append(batch.shape)
        # The input is normalised to -1..1: white is 1 and black is -1 on the first channel.
        dark = batch[0, 0] < -0.5
        return [np.where(dark, 0.95, 0.02).astype(np.float32)[None, None]]


def _bounds(box: text.TextBox) -> tuple[float, float, float, float]:
    xs = [x for x, _ in box.corners]
    ys = [y for _, y in box.corners]
    return min(xs), min(ys), max(xs), max(ys)


def _page(height: int = 480, width: int = 640) -> np.ndarray:
    """A white photo with two dark bars standing for lines of text."""
    page = np.full((height, width, 3), 255, dtype=np.uint8)
    page[100:130, 80:400] = 0
    page[300:340, 200:560] = 0
    return page


def test_detector_size_is_a_multiple_of_32_and_follows_the_bounds() -> None:
    assert text.detector_size(1088, 1920) == (1088, 1920)
    # A small picture is enlarged so its short side reaches the minimum.
    assert text.detector_size(240, 320) == (1280, 1696)
    # A large one is brought down to the long side.
    height, width = text.detector_size(3000, 4000)
    assert max(height, width) <= text.DETECT_LONG_SIDE and height % 32 == 0 and width % 32 == 0
    # The long side wins over the short side's minimum.
    assert text.detector_size(300, 4000)[1] <= text.DETECT_LONG_SIDE


def test_boxes_are_found_in_photo_pixels_whatever_size_the_detector_ran_at() -> None:
    session = DarkIsText()
    boxes = text.detect_text(session, _page())
    assert len(boxes) == 2
    left_top = sorted(boxes, key=lambda box: _bounds(box)[1])
    x0, y0, x1, y1 = _bounds(left_top[0])
    # The first bar is 320 x 30 px at (80, 100); the box is that grown a little (unclip).
    assert 50 <= x0 <= 70 and 410 <= x1 <= 430
    assert 70 <= y0 <= 90 and 140 <= y1 <= 158
    # A picture at half the size gives the same boxes in its own pixels.
    small = cv2.resize(_page(), (320, 240), interpolation=cv2.INTER_AREA)
    halved = text.detect_text(DarkIsText(), small)
    assert len(halved) == 2
    sx0, _sy0, sx1, _sy1 = _bounds(sorted(halved, key=lambda box: _bounds(box)[1])[0])
    assert 20 <= sx0 <= 36 and 200 <= sx1 <= 220


def test_the_boxes_do_not_reach_outside_the_picture() -> None:
    page = np.full((200, 300, 3), 255, dtype=np.uint8)
    page[0:30, 0:300] = 0
    for box in text.detect_text(DarkIsText(), page):
        for x, y in box.corners:
            assert 0 <= x <= 299 and 0 <= y <= 199


def test_a_blank_photo_has_no_text() -> None:
    assert text.detect_text(DarkIsText(), np.full((240, 320, 3), 255, np.uint8)) == []


def test_sensitivity_moves_both_thresholds_the_same_way() -> None:
    assert text.thresholds(0.5) == (text.BINARY_THRESHOLD, text.BOX_THRESHOLD)
    strict, eager = text.thresholds(0.0), text.thresholds(1.0)
    assert strict[0] > eager[0] and strict[1] > eager[1]
    assert text.thresholds(7.0) == eager and text.thresholds(-3.0) == strict


def test_mask_is_one_inside_the_boxes_and_falls_off_outside() -> None:
    box = text.TextBox(((100.0, 100.0), (300.0, 100.0), (300.0, 130.0), (100.0, 130.0)), 0.9)
    mask = text.boxes_mask([box], 300, 500, grow=0)
    assert mask.shape == (300, 500) and mask.dtype == np.float32
    assert mask[115, 200] == pytest.approx(1.0, abs=1e-3)
    assert mask[200, 400] == 0.0
    assert 0.0 < mask[115, 308] < 1.0  # in the feather beside the box
    grown = text.boxes_mask([box], 300, 500, grow=10)
    assert grown[115, 312] > mask[115, 312]
    assert text.boxes_mask([], 30, 40).max() == 0.0


def test_the_edit_mask_adds_and_removes_text_and_leaves_the_rest() -> None:
    auto = np.zeros((10, 20), np.float32)
    auto[:, :10] = 1.0
    edit = np.full((10, 20), 0.5, np.float32)
    assert np.array_equal(text.merge_edit(auto, edit), auto)
    assert text.merge_edit(auto, None) is auto
    edit[:, 15:] = 1.0  # painted in where the detector found nothing
    edit[:, :4] = 0.0  # taken out where it found text
    merged = text.merge_edit(auto, edit)
    assert np.all(merged[:, 15:] == 1.0) and np.all(merged[:, :4] == 0.0)
    assert np.all(merged[:, 4:10] == 1.0) and np.all(merged[:, 10:15] == 0.0)
    # A half-way edit is half-way: it stays smooth when the mask was resized.
    edit[:, 10:15] = 0.75
    assert np.allclose(text.merge_edit(auto, edit)[:, 10:15], 0.5)
    edit[:, 4:10] = 0.25
    assert np.allclose(text.merge_edit(auto, edit)[:, 4:10], 0.5)


def test_windows_group_nearby_text_and_keep_far_text_apart() -> None:
    mask = np.zeros((400, 600), np.float32)
    mask[50:70, 50:200] = 1.0
    mask[80:100, 60:210] = 1.0  # 10 px below: the same window
    mask[300:320, 400:560] = 1.0
    windows = text.plan_windows(mask)
    assert len(windows) == 2
    first, second = windows
    assert (first.top, first.left) < (second.top, second.left)
    assert first.top <= 50 and first.bottom >= 100 and first.left <= 50 and first.right >= 210
    assert second.left <= 400 and second.right >= 560
    # Every window stays inside the picture and keeps clear of the other's text.
    for window in windows:
        assert 0 <= window.left < window.right <= 600 and 0 <= window.top < window.bottom <= 400
    assert text.plan_windows(np.zeros((40, 40), np.float32)) == ()


def test_windows_at_the_border_are_cut_to_the_picture() -> None:
    mask = np.zeros((100, 100), np.float32)
    mask[0:10, 0:100] = 1.0
    (window,) = text.plan_windows(mask)
    assert (window.left, window.top, window.right) == (0, 0, 100)
    assert window.bottom <= 30


def test_blend_window_mixes_by_mask_and_strength_and_touches_nothing_else() -> None:
    scale = 2
    output = np.zeros((3, 40 * scale, 60 * scale), np.float32)
    mask = np.zeros((40, 60), np.float32)
    mask[10:20, 10:30] = 1.0
    mask[10:20, 30:40] = 0.5
    window = text.Window(5, 5, 45, 25)
    result = np.ones((3, window.height * scale, window.width * scale), np.float32)
    text.blend_window(output, window, scale, result, mask, 0.8)
    assert output[0, 30, 40] == pytest.approx(0.8)  # photo (15, 20): mask 1, strength 0.8
    assert output[0, 30, 70] == pytest.approx(0.4)  # photo (15, 35): mask 0.5
    assert output[0, 2, 2] == 0.0 and output[0, 70, 100] == 0.0
    before = output.copy()
    text.blend_window(output, window, scale, result, mask, 0.0)
    assert np.array_equal(output, before)


def test_remake_window_enlarges_by_bicubic_resampling() -> None:
    rng = np.random.default_rng(1)
    crop = rng.random((3, 10, 20), dtype=np.float32)
    assert text.remake_window(crop, 1).shape == (3, 10, 20)
    assert np.array_equal(text.remake_window(crop, 1), crop)
    big = text.remake_window(crop, 4)
    assert big.shape == (3, 40, 80) and big.dtype == np.float32
    assert 0.0 <= big.min() and big.max() <= 1.0
    # A flat window stays flat, a ramp stays a ramp: nothing is invented.
    flat = np.full((3, 8, 8), 0.4, np.float32)
    assert np.allclose(text.remake_window(flat, 3), 0.4, atol=1e-5)
    ramp = np.tile(np.linspace(0.2, 0.8, 16, dtype=np.float32), (3, 8, 1))
    assert np.all(np.diff(text.remake_window(ramp, 2)[0, 8]) >= -1e-5)


def test_photo_mask_applies_the_edit_last() -> None:
    session = DarkIsText()
    page = _page()
    mask, boxes = text.photo_mask(session, page)
    assert len(boxes) == 2 and mask[115, 200] == pytest.approx(1.0, abs=1e-3)
    edit = np.full(page.shape[:2], 0.5, np.float32)
    edit[90:140, :] = 0.0  # the first line is not text after all
    edit[400:440, 100:200] = 1.0  # and this blank place is
    edited, _ = text.photo_mask(DarkIsText(), page, edit=edit)
    assert edited[115, 200] == 0.0
    assert edited[420, 150] == 1.0
    assert edited[320, 300] == pytest.approx(1.0, abs=1e-3)


REAL_DETECTOR = Path(__file__).resolve().parents[1] / ".cache/textdet/ch_PP-OCRv4_det_infer.onnx"


def _lettering(width: int, height: int, scale: float) -> np.ndarray:
    page = np.full((height, width, 3), 235, dtype=np.uint8)
    cv2.putText(
        page, "PLATFORM 4 DEPARTURES", (int(60 * scale), int(180 * scale)),
        cv2.FONT_HERSHEY_SIMPLEX, 1.6 * scale, (20, 20, 20), max(1, round(3 * scale)),
    )  # fmt: skip
    return page


@pytest.mark.skipif(not REAL_DETECTOR.exists(), reason="the detector file is not on this computer")
def test_the_real_detector_finds_lettering_at_two_sizes_and_in_the_right_place() -> None:
    session = text.open_detector(REAL_DETECTOR)
    for scale in (1.0, 0.5):
        page = _lettering(int(900 * scale), int(300 * scale), scale)
        mask, boxes = text.photo_mask(session, page)
        assert boxes, scale
        # The line sits at y 130-190 and x 60-860 of the full-size page.
        ys, xs = np.nonzero(mask > 0.5)
        assert ys.min() >= 100 * scale and ys.max() <= 230 * scale, scale
        assert xs.min() >= 30 * scale and xs.max() <= 890 * scale, scale
        assert mask[int(160 * scale), int(400 * scale)] > 0.9, scale
        assert mask[int(20 * scale), int(400 * scale)] == 0.0, scale
    blank, none = text.photo_mask(session, np.full((300, 900, 3), 235, np.uint8))
    assert none == [] and blank.max() == 0.0
