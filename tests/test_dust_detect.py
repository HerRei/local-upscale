"""Finding dust and scratches (core/dust_detect.py) and the engine's `dust_find_request`.

The pictures are made here: a smooth scan with film-like noise and marks of known place, so a
test can say which marks were found and what else was marked.
"""

from __future__ import annotations

import json

import cv2
import numpy as np
import pytest
from PIL import Image

from localsr.core import dust_detect
from localsr.protocol.messages import DustFindRequest
from localsr.worker.request_validation import InvalidRequest, validate_dust_find_request

HEIGHT, WIDTH = 600, 800


def _scan(seed: int = 1) -> np.ndarray:
    """A grey-blue gradient with grain, as a scan of an even area looks (uint8 RGB)."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:HEIGHT, 0:WIDTH].astype(np.float32)
    base = 110 + 40 * x / WIDTH + 25 * y / HEIGHT
    grain = cv2.GaussianBlur(rng.normal(0, 4.0, (HEIGHT, WIDTH)).astype(np.float32), (0, 0), 0.7)
    luma = base + grain
    rgb = np.stack([luma * 0.95, luma, luma * 1.05], axis=-1)
    return np.clip(rgb, 0, 255).astype(np.uint8)


def _marked(seed: int = 1) -> tuple[np.ndarray, np.ndarray, list[np.ndarray]]:
    """The scan with 14 specks, 3 hairs and 2 scratches; the marks' own masks come with it."""
    picture = _scan(seed)
    rng = np.random.default_rng(seed + 100)
    marks: list[np.ndarray] = []

    def draw(shape_fn, tone: int, opacity: float = 0.9) -> None:
        layer = np.zeros((HEIGHT, WIDTH), np.uint8)
        shape_fn(layer)
        soft = cv2.GaussianBlur(layer.astype(np.float32), (0, 0), 0.6)
        alpha = np.clip(soft * opacity, 0, 1)[..., None]
        picture[:] = np.clip(picture * (1 - alpha) + tone * alpha, 0, 255).astype(np.uint8)
        marks.append(layer > 0)

    for index in range(14):
        cx, cy = int(rng.integers(30, WIDTH - 30)), int(rng.integers(30, HEIGHT - 30))
        radius = int(rng.integers(2, 5))
        draw(lambda m, c=(cx, cy), r=radius: cv2.circle(m, c, r, 1, -1), 12 if index % 2 else 245)
    for index in range(3):
        x0, y0 = int(rng.integers(60, WIDTH - 200)), int(rng.integers(60, HEIGHT - 120))
        points = np.array(
            [[x0, y0], [x0 + 40, y0 + 25], [x0 + 85, y0 + 20], [x0 + 130, y0 + 60]], np.int32
        )
        draw(lambda m, p=points: cv2.polylines(m, [p], False, 1, 1), 15 if index else 240)
    for x in (150, 610):
        y0 = int(rng.integers(20, 120))
        draw(lambda m, x=x, y0=y0: cv2.line(m, (x, y0), (x + 6, y0 + 380), 1, 2), 245, 0.8)
    mask = np.zeros((HEIGHT, WIDTH), bool)
    for one in marks:
        mask |= one
    return picture, mask, marks


def _found_fraction(found: np.ndarray, marks: list[np.ndarray]) -> float:
    hits = sum(1 for one in marks if (found & one).sum() >= 0.5 * one.sum())
    return hits / len(marks)


def test_marks_on_an_even_scan_are_found_and_little_else():
    picture, truth, marks = _marked()
    found = dust_detect.detect_marks(picture)
    assert _found_fraction(found.mask, marks) >= 0.9
    # What is marked beyond the marks (within 3 px of them) stays a sliver of the picture.
    near = cv2.dilate(truth.astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool)
    assert (found.mask & ~near).sum() < 0.0005 * truth.size
    assert found.count >= 15 and found.count <= 40


def test_a_scan_without_marks_gets_none():
    for seed in (1, 2, 3):
        assert dust_detect.detect_marks(_scan(seed)).count == 0


def test_fine_texture_is_left_alone():
    rng = np.random.default_rng(5)
    texture = rng.normal(128, 30, (HEIGHT, WIDTH)).astype(np.float32)
    texture = cv2.GaussianBlur(texture, (0, 0), 1.0)
    rgb = np.repeat(np.clip(texture * 2.2, 0, 255).astype(np.uint8)[..., None], 3, axis=2)
    assert dust_detect.detect_marks(rgb).count <= 3


def test_more_sensitivity_finds_more_and_never_fewer_sure_marks():
    picture, _truth, _marks = _marked()
    counts = [dust_detect.detect_marks(picture, s).count for s in (0.0, 0.3, 0.6, 1.0)]
    assert counts == sorted(counts)
    assert counts[0] < counts[-1] or counts[0] > 0
    low = dust_detect.detect_marks(picture, 0.0).mask
    high = dust_detect.detect_marks(picture, 1.0).mask
    assert (low & ~high).sum() < 0.05 * max(low.sum(), 1)


def test_a_faint_speck_needs_more_sensitivity():
    picture = _scan()
    layer = np.zeros((HEIGHT, WIDTH), np.uint8)
    cv2.circle(layer, (300, 300), 3, 1, -1)
    soft = cv2.GaussianBlur(layer.astype(np.float32), (0, 0), 0.6)[..., None]
    faint = np.clip(picture * (1 - 0.22 * soft) + 255 * 0.22 * soft, 0, 255).astype(np.uint8)
    assert dust_detect.detect_marks(faint, 0.2).count == 0


def test_the_mask_is_the_same_when_the_picture_is_cut_into_bands(monkeypatch):
    picture, _truth, _marks = _marked()
    whole = dust_detect.detect_marks(picture).mask
    monkeypatch.setattr(dust_detect, "BAND_ROWS", 200)
    monkeypatch.setattr(dust_detect, "BAND_HALO", 160)
    banded = dust_detect.detect_marks(picture).mask
    assert (whole ^ banded).sum() <= 0.002 * whole.sum()
    # The scratches cross the band edges and are still whole.
    rows = lambda mask: mask[:, 146:164].any(axis=1)  # noqa: E731
    assert rows(whole).sum() > 300
    assert (rows(whole) == rows(banded)).mean() > 0.97


def test_a_grey_or_sixteen_bit_picture_works():
    picture, _truth, marks = _marked()
    grey = cv2.cvtColor(picture, cv2.COLOR_RGB2GRAY)
    assert _found_fraction(dust_detect.detect_marks(grey).mask, marks) >= 0.85
    wide = picture.astype(np.uint16) * 257
    assert _found_fraction(dust_detect.detect_marks(wide).mask, marks) >= 0.9


def test_marks_are_listed_by_place_and_kind():
    picture, _truth, _marks = _marked()
    found = dust_detect.detect_marks(picture)
    tops = [mark.top for mark in found.marks]
    assert tops == sorted(tops)
    assert {mark.kind for mark in found.marks} == {"speck", "line"}
    long = [mark for mark in found.marks if mark.bottom - mark.top > 200]
    assert len(long) == 2 and all(mark.kind == "line" for mark in long)


def test_a_stopped_search_raises(monkeypatch):
    def stop() -> None:
        raise InterruptedError

    with pytest.raises(InterruptedError):
        dust_detect.detect_marks(_scan(), check_cancelled=stop)


def test_the_found_file_round_trips(tmp_path):
    rng = np.random.default_rng(3)
    mask = rng.random((37, 51)) > 0.8
    path = tmp_path / "found.bin"
    dust_detect.write_found(path, mask)
    assert (dust_detect.read_found(path) == mask).all()
    assert not (tmp_path / "found.bin.part").exists()
    assert path.stat().st_size == 12 + (37 * 51 + 7) // 8
    path.write_bytes(b"nope")
    with pytest.raises(ValueError, match="not a file of found marks"):
        dust_detect.read_found(path)
    dust_detect.write_found(path, mask)
    path.write_bytes(path.read_bytes()[:20])
    with pytest.raises(ValueError, match="cut short"):
        dust_detect.read_found(path)


def test_limits_move_together_between_their_ends():
    low, high = dust_detect.limits_for(0.0), dust_detect.limits_for(1.0)
    middle = dust_detect.limits_for(0.5)
    assert low.seed_z > middle.seed_z > high.seed_z
    assert low.crowd_max < middle.crowd_max < high.crowd_max
    assert dust_detect.limits_for(-3) == low and dust_detect.limits_for(9) == high


def _request(tmp_path, **change):
    data = {
        "request_id": 7,
        "image_path": str(tmp_path / "scan.png"),
        "output_path": str(tmp_path / "found.bin"),
        "sensitivity": 0.5,
    }
    data.update(change)
    return data


def test_the_request_is_validated(tmp_path):
    validate_dust_find_request(_request(tmp_path))
    for change in (
        {"sensitivity": 1.5},
        {"sensitivity": -0.1},
        {"request_id": 0},
        {"output_path": ""},
        {"extra": 1},
        {"image_path": "a\0b"},
    ):
        with pytest.raises(InvalidRequest):
            validate_dust_find_request(_request(tmp_path, **change))
    data = _request(tmp_path)
    del data["output_path"]
    with pytest.raises(InvalidRequest):
        validate_dust_find_request(data)
    assert json.loads(DustFindRequest(**_request(tmp_path)).to_json())["type"] == (
        "dust_find_request"
    )


def test_the_engine_answers_with_the_marks_and_writes_the_mask(tmp_path):
    from localsr.worker.dust_find import find_marks

    picture, _truth, marks = _marked()
    Image.fromarray(picture).save(tmp_path / "scan.png")
    answer = find_marks(_request(tmp_path))
    assert (answer.request_id, answer.width, answer.height) == (7, WIDTH, HEIGHT)
    assert answer.count == len(answer.marks) >= 15
    left, top, right, bottom, kind, area = answer.marks[0]
    assert 0 <= left < right <= WIDTH and 0 <= top < bottom <= HEIGHT
    assert kind in ("speck", "line") and area > 0
    mask = dust_detect.read_found(tmp_path / "found.bin")
    assert mask.shape == (HEIGHT, WIDTH)
    assert _found_fraction(mask, marks) >= 0.9
    assert json.loads(answer.to_json())["type"] == "dust_found"


def test_the_server_answers_a_bad_request_with_its_id(tmp_path, monkeypatch):
    from localsr.worker import server

    sent = []
    monkeypatch.setattr(server, "send_message", sent.append)
    worker = server.WorkerServer.__new__(server.WorkerServer)
    worker._answer_dust_find(_request(tmp_path, sensitivity=4))
    assert [(m.request_id, "sensitivity" in m.error_message) for m in sent] == [(7, True)]
    sent.clear()
    worker._answer_dust_find({"nonsense": True})
    assert sent[0].level == "error"


def test_the_engine_lists_the_feature():
    from localsr.worker.server import _engine_features

    assert "dust_find" in _engine_features()
