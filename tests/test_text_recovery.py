"""Text recovery: the detector's boxes, the mask and its edit, the windows, and the blend.

A stand-in session replaces ONNX Runtime: it answers with a probability map that is high where
the picture is dark, so the geometry can be checked without the detector's weights.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
from pathlib import Path

import cv2
import numpy as np
import pytest

from localsr.core import text_recovery as text
from localsr.core.model_catalog import TEXT_DETECTOR_MODEL, ModelStore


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


def test_the_vertical_line_gets_a_feather_by_its_short_side() -> None:
    # 20 px wide and 200 px tall: its height as a line is 20 px, so the feather is 6 px, not the
    # 24 px cap that the 200 px side would give.
    box = text.TextBox(((100.0, 50.0), (120.0, 50.0), (120.0, 250.0), (100.0, 250.0)), 0.9)
    mask = text.boxes_mask([box], 300, 300, grow=0)
    assert mask[150, 110] == pytest.approx(1.0, abs=1e-3)
    assert mask[150, 120 + 15] < 0.02
    flat = text.TextBox(((50.0, 100.0), (250.0, 100.0), (250.0, 120.0), (50.0, 120.0)), 0.9)
    across = text.boxes_mask([flat], 300, 300, grow=0)
    assert across[120 + 15, 150] < 0.02  # the same line turned a quarter: the same edge


def test_each_line_has_the_feather_of_its_own_height() -> None:
    small = text.TextBox(((20.0, 40.0), (120.0, 40.0), (120.0, 52.0), (20.0, 52.0)), 0.9)
    banner = text.TextBox(((20.0, 200.0), (400.0, 200.0), (400.0, 280.0), (20.0, 280.0)), 0.9)
    both = text.boxes_mask([small, banner], 400, 450, grow=0)
    alone = text.boxes_mask([small], 400, 450, grow=0)
    # The small line's edge is the same beside a banner as without it (a global median
    # feather would have widened it to the banner's, 24 px).
    assert np.allclose(both[:110], alone[:110], atol=1e-3)
    assert both[46, 120 + 10] < 0.05
    # The banner's edge is wider: still partly there 10 px out.
    assert both[240, 400 + 10] > 0.3


def test_neighbouring_lines_do_not_lose_each_others_mask() -> None:
    a = text.TextBox(((20.0, 20.0), (200.0, 20.0), (200.0, 44.0), (20.0, 44.0)), 0.9)
    b = text.TextBox(((20.0, 50.0), (200.0, 50.0), (200.0, 74.0), (20.0, 74.0)), 0.9)
    mask = text.boxes_mask([a, b], 100, 240, grow=0)
    assert mask[32, 100] == pytest.approx(1.0, abs=1e-3) and mask[62, 100] == pytest.approx(
        1.0, abs=1e-3
    )
    assert mask[47, 100] > 0.9  # the gap between them stays in the mask


def test_the_tile_starts_cover_the_whole_side_with_the_overlap() -> None:
    assert text._tile_starts(1500, 1920, 256) == [0]
    for size in (1921, 2600, 4000, 6000, 8000, 12000):
        starts = text._tile_starts(size, 1920, 256)
        assert starts[0] == 0 and starts[-1] + 1920 == size
        for a, b in zip(starts, starts[1:], strict=False):
            assert a + 1920 - b >= 256


class _Recorder(DarkIsText):
    """Dark is text; remembers the size of each input the detector got."""


class _NativeOnly(DarkIsText):
    """Dark is text, but only in an input that was not shrunk: a stand-in for lettering too small
    to be seen when the photo is brought down to the detector's size."""

    def run(self, outputs, feeds):
        (probability,) = super().run(outputs, feeds)
        if feeds["x"].shape[2:] != (text.TILE_SIZE, text.TILE_SIZE):
            probability = np.zeros_like(probability)
        return [probability]


def test_a_large_photo_is_read_at_its_own_resolution_in_tiles() -> None:
    page = np.full((3000, 4000, 3), 255, dtype=np.uint8)
    session = _Recorder()
    text.detect_text(session, page)
    sizes = {shape[2:] for shape in session.shapes}
    assert (text.TILE_SIZE, text.TILE_SIZE) in sizes  # a tile at native size, no shrinking
    # The whole photo is still seen at the usual size, for lettering larger than a tile.
    assert any(max(size) <= text.DETECT_LONG_SIDE and size != (1920, 1920) for size in sizes)
    assert len(session.shapes) == 1 + 3 * 2  # 4000 x 3000: three tile columns, two rows
    small = _Recorder()
    text.detect_text(small, np.full((1500, 2000, 3), 255, np.uint8))
    assert len(small.shapes) == 1  # not above the tile limit: one pass, as before


def test_small_lettering_that_only_the_tiles_see_is_found_even_across_their_borders() -> None:
    page = np.full((3000, 4000, 3), 255, dtype=np.uint8)
    # Tiles start at x = 0, 1040 and 2080 (and end at 1920, 2960 and 4000): this short bar lies
    # across the borders at 1920 and 2080, and the long one spans all three tiles.
    page[1400:1416, 1800:2200] = 0
    page[2200:2216, 200:3800] = 0
    assert text.detect_text(_NativeOnly(), page, tile_above=None) == []  # the shrunk view is blind
    boxes = text.detect_text(_NativeOnly(), page)
    assert len(boxes) == 2
    short, long = sorted((_bounds(box) for box in boxes), key=lambda b: b[2] - b[0])
    assert short[0] <= 1800 and short[2] >= 2200 and 1380 <= short[1] <= 1420
    assert long[0] <= 200 and long[2] >= 3800 and 2180 <= long[1] <= 2220


def test_what_the_tiles_find_that_is_large_or_squarish_is_left_to_the_whole_photo_pass() -> None:
    page = np.full((3000, 4000, 3), 255, dtype=np.uint8)
    page[1000:1016, 300:800] = 0  # a small line: kept
    page[1500:1700, 300:700] = 0  # a block of texture, 200 px high: not a line of small text
    page[2200:2290, 1000:1300] = 0  # 90 px high: large lettering, the whole-photo pass's
    boxes = text.detect_text(_NativeOnly(), page)
    assert len(boxes) == 1 and _bounds(boxes[0])[1] < 1100


def test_a_line_that_the_whole_photo_pass_found_is_not_counted_again() -> None:
    page = np.full((3000, 4000, 3), 255, dtype=np.uint8)
    page[1400:1416, 1000:1800] = 0
    assert len(text.detect_text(DarkIsText(), page)) == 1  # both passes see it
    assert len(text.detect_text(DarkIsText(), page, tile_above=None)) == 1


def test_the_tile_pass_can_be_switched_off() -> None:
    session = _Recorder()
    text.detect_text(session, np.full((3000, 4000, 3), 255, np.uint8), tile_above=None)
    assert len(session.shapes) == 1


class _Echo:
    """A session that records its input and answers with a fixed map."""

    class _Input:
        name = "x"

    def __init__(self, value: float) -> None:
        self.value = value
        self.batch: np.ndarray | None = None

    def get_inputs(self):
        return [self._Input()]

    def run(self, outputs, feeds):
        self.batch = feeds["x"]
        _, _, height, width = self.batch.shape
        return [np.full((1, 1, height, width), self.value, np.float32)]


def test_the_detector_gets_a_bgr_picture_scaled_to_minus_one_to_one_and_the_map_comes_back_full_size() -> (
    None
):
    page = np.zeros((100, 150, 3), np.uint8)
    page[:, :, 0] = 255  # red in RGB
    session = _Echo(0.7)
    prob = text.probability_map(session, page)
    batch = session.batch
    assert batch is not None and batch.shape[0:2] == (1, 3)
    assert batch.shape[2] % 32 == 0 and batch.shape[3] % 32 == 0
    assert batch.shape[2:] == text.detector_size(100, 150)
    # Channel 0 of the input is blue (-1 here), channel 2 is red (+1).
    assert np.allclose(batch[0, 0], -1.0) and np.allclose(batch[0, 2], 1.0)
    assert prob.shape == (100, 150) and prob.dtype == np.float32
    assert np.allclose(prob, 0.7)


def test_the_post_processing_finds_the_lines_of_a_recorded_probability_map() -> None:
    """A probability map the real detector made of two lines (one turned by 10 degrees), kept as
    8-bit values, so that the post-processing is tested without the detector's file."""
    prob = np.load(Path(__file__).parent / "fixtures" / "text_detector_probability.npz")["prob"]
    assert prob.shape == (200, 480)
    boxes = text.boxes_from_probability(prob.astype(np.float32) / 255.0)
    assert len(boxes) == 2
    flat, turned = sorted(boxes, key=lambda box: _bounds(box)[1])
    # The ink of "PLATFORM 4" is x 24-289, y 29-62; the box is it grown by the unclip step.
    fx0, fy0, fx1, fy1 = _bounds(flat)
    assert 10 <= fx0 <= 26 and 285 <= fx1 <= 310 and 15 <= fy0 <= 32 and 60 <= fy1 <= 78
    assert flat.score > 0.8
    # The turned line is a rotated rectangle: its top edge rises to the right by about 10 degrees.
    (x0, y0), (x1, y1) = turned.corners[0], turned.corners[1]
    angle = np.degrees(np.arctan2(y1 - y0, x1 - x0))
    assert -14 <= angle <= -6
    tx0, ty0, tx1, ty1 = _bounds(turned)
    assert tx0 <= 164 and tx1 >= 363 and ty0 <= 132 and ty1 >= 185
    for box in boxes:
        assert all(0 <= x <= 479 and 0 <= y <= 199 for x, y in box.corners)
    # A threshold above the map's values finds nothing; a noisy floor is not text.
    assert text.boxes_from_probability(prob.astype(np.float32) / 255.0 * 0.1) == []
    assert text.boxes_from_probability(np.full((200, 480), 0.1, np.float32)) == []


def test_only_the_first_candidates_of_a_crowded_map_are_kept() -> None:
    prob = np.zeros((400, 3000), np.float32)
    for index in range(2500):
        row, column = divmod(index, 250)
        prob[10 + row * 38 : 10 + row * 38 + 12, 10 + column * 12 : 10 + column * 12 + 9] = 0.9
    assert len(text.boxes_from_probability(prob)) <= text.MAX_CANDIDATES


def _model_with(content: bytes):
    return dataclasses.replace(
        TEXT_DETECTOR_MODEL, size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest()
    )


def _serving(content: bytes, requests: list):
    def opener(request, timeout):
        requests.append(request.full_url)
        return io.BytesIO(content)

    return opener


def _patched_download(monkeypatch, model, opener):
    """``detector_file`` with the real download, size and hash check, its network replaced."""
    real = text.download_model
    monkeypatch.setattr(text, "TEXT_DETECTOR_MODEL", model)
    monkeypatch.setattr(
        text, "download_model", lambda *args, **kw: real(*args, **kw, opener=opener, max_attempts=1)
    )


def test_the_pinned_detector_is_a_hashed_https_file_at_a_fixed_commit() -> None:
    model = TEXT_DETECTOR_MODEL
    assert model.download_url.startswith("https://")
    assert "/resolve/main/" not in model.download_url
    assert len(model.sha256) == 64 and int(model.sha256, 16)
    assert model.size_bytes == 4_745_517
    assert model.license_name == "Apache-2.0"


def test_the_detector_is_fetched_verified_and_kept(tmp_path, monkeypatch) -> None:
    content = b"detector weights" * 50
    requests: list[str] = []
    _patched_download(monkeypatch, _model_with(content), _serving(content, requests))
    store = ModelStore(tmp_path)
    log: list[str] = []
    path = text.detector_file(store=store, log=log.append)
    assert path.read_bytes() == content and len(requests) == 1
    assert log and "4.7 MB" in log[0]
    # Installed: the second call asks for nothing.
    assert text.detector_file(store=store) == path and len(requests) == 1


def test_a_download_that_fails_the_pinned_check_is_refused_and_leaves_no_file(
    tmp_path, monkeypatch
) -> None:
    # The real pinned size and hash: anything else the server sends is refused.
    for wrong in (b"x" * TEXT_DETECTOR_MODEL.size_bytes, b"short", b"x" * 5_000_000):
        requests: list[str] = []
        _patched_download(monkeypatch, TEXT_DETECTOR_MODEL, _serving(wrong, requests))
        store = ModelStore(tmp_path)
        with pytest.raises(text.TextDetectionUnavailable, match="could not be installed"):
            text.detector_file(store=store)
        assert not store.path_for(TEXT_DETECTOR_MODEL).exists()
        assert not store.is_installed(TEXT_DETECTOR_MODEL)


def test_an_unreachable_server_is_the_users_to_fix_with_a_reason(tmp_path, monkeypatch) -> None:
    def offline(request, timeout):
        raise OSError("Network is unreachable")

    _patched_download(monkeypatch, _model_with(b"abc"), offline)
    with pytest.raises(text.TextDetectionUnavailable, match="Connect once"):
        text.detector_file(store=ModelStore(tmp_path))


def test_a_cancel_during_the_download_is_not_turned_into_a_failure(tmp_path, monkeypatch) -> None:
    import threading

    stop = threading.Event()
    stop.set()
    _patched_download(monkeypatch, _model_with(b"abc"), _serving(b"abc", []))
    with pytest.raises(InterruptedError):
        text.detector_file(store=ModelStore(tmp_path), cancel_event=stop)


def test_a_big_window_is_split_into_bands_that_cover_it_whole() -> None:
    window = text.Window(10, 100, 3010, 2100)
    bands = text.split_window(window, 4)
    assert len(bands) > 1
    assert bands[0][0].top == 100 and bands[-1][0].bottom == 2100
    for (band, _above, below), (following, _, _) in zip(
        bands, bands[1:] + [(None, 0, 0)], strict=True
    ):
        assert band.left == 10 and band.right == 3010
        assert band.height * band.width * 16 <= text.BAND_OUTPUT_PIXELS + band.width * 16
        if following is not None:
            assert band.bottom == following.top and below == text.BAND_PAD
    assert bands[0][1] == 0 and bands[-1][2] == 0
    assert all(above == text.BAND_PAD for _, above, _ in bands[1:])
    # A small window is one band without padding.
    assert text.split_window(text.Window(0, 0, 100, 60), 4) == [(text.Window(0, 0, 100, 60), 0, 0)]


def test_blend_window_into_the_integers_of_an_output_file() -> None:
    scale = 2
    mask = np.zeros((40, 60), np.float32)
    mask[10:20, 10:30] = 1.0
    window = text.Window(5, 5, 45, 25)
    result = np.full((3, window.height * scale, window.width * scale), 0.5, np.float32)
    for dtype, peak in ((np.uint8, 255.0), (np.uint16, 65535.0)):
        output = np.full((3, 40 * scale, 60 * scale), 0.2 * peak, dtype)
        outside = output.copy()
        text.blend_window(output, window, scale, result, mask, 1.0)
        assert output.dtype == dtype
        assert np.all(output[:, 30:38, 30:50] == round(0.5 * peak))
        inside_window = np.zeros(output.shape, bool)
        inside_window[:, 5 * scale : 25 * scale, 5 * scale : 45 * scale] = True
        assert np.array_equal(output[~inside_window], outside[~inside_window])
        # Where the mask is 0 nothing moved, not even by a rounding step.
        assert np.array_equal(output[:, 12:18, 12:18], outside[:, 12:18, 12:18])
        assert np.array_equal(output[:, :, 100:], outside[:, :, 100:])


def test_the_integer_blend_equals_the_float_blend_to_one_level() -> None:
    rng = np.random.default_rng(3)
    scale = 2
    mask = np.clip(rng.random((30, 50), dtype=np.float32) * 1.4 - 0.2, 0, 1)
    window = text.Window(4, 3, 44, 27)
    result = rng.random((3, window.height * scale, window.width * scale), dtype=np.float32)
    ints = rng.integers(0, 256, (3, 30 * scale, 50 * scale), dtype=np.uint8)
    as_float = ints.astype(np.float32) / 255.0
    text.blend_window(ints, window, scale, result, mask, 0.7)
    text.blend_window(as_float, window, scale, result, mask, 0.7)
    assert np.abs(ints.astype(np.float32) - np.rint(as_float * 255.0)).max() <= 1.0


def test_a_grey_photo_that_the_model_coloured_keeps_the_colour_under_the_text() -> None:
    scale = 1
    window = text.Window(0, 0, 20, 10)
    mask = np.ones((10, 20), np.float32)
    grey_source = np.full((3, 10, 20), 0.4, np.float32)
    coloured = np.stack(
        [np.full((10, 20), 0.55, np.float32), np.full((10, 20), 0.35, np.float32),
         np.full((10, 20), 0.25, np.float32)]
    )  # fmt: skip
    result = grey_source.copy()
    plain = coloured.copy()
    text.blend_window(plain, window, scale, result, mask, 1.0)
    assert np.allclose(plain, 0.4)  # a colour photo's text is replaced outright
    kept = coloured.copy()
    text.blend_window(kept, window, scale, result, mask, 1.0, source=grey_source)
    luma = 0.299 * kept[0] + 0.587 * kept[1] + 0.114 * kept[2]
    assert np.allclose(luma, 0.4, atol=1e-3)  # the brightness is the photo's own
    assert np.allclose(kept[0] - kept[2], 0.30, atol=1e-3)  # the model's colour stays
    # A grey output is the same either way.
    grey_out = np.full((3, 10, 20), 0.3, np.float32)
    a, b = grey_out.copy(), grey_out.copy()
    text.blend_window(a, window, scale, result, mask, 0.6)
    text.blend_window(b, window, scale, result, mask, 0.6, source=grey_source)
    assert np.allclose(a, b, atol=1e-6)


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
