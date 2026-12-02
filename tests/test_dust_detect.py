"""Finding dust and scratches (core/dust_detect.py) and the engine's `dust_find_request`.

The pictures are made here: a smooth scan with film-like noise and marks of known place, so a
test can say which marks were found and what else was marked.
"""

from __future__ import annotations

import json
import time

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


def _textured_bottom(sigma: float = 30.0) -> np.ndarray:
    """A clean scan (grain 1) over a heavily textured half, with 16 dark and light specks in the
    textured half."""
    rng = np.random.default_rng(1)

    def noise(level: float) -> np.ndarray:
        field = rng.normal(0, level, (400, 800)).astype(np.float32)
        return cv2.GaussianBlur(field, (0, 0), 0.7)

    picture = 120 + np.concatenate([noise(1.0), noise(sigma)])
    for index in range(16):
        cx, cy = int(rng.integers(30, 770)), int(rng.integers(430, 770))
        layer = np.zeros((800, 800), np.float32)
        cv2.circle(layer, (cx, cy), 3, 1, -1)
        alpha = np.clip(cv2.GaussianBlur(layer, (0, 0), 0.6) * 0.9, 0, 1)
        picture = picture * (1 - alpha) + (250 if index % 2 else 5) * alpha
    grey = np.clip(picture, 0, 255).astype(np.uint8)
    return np.repeat(grey[..., None], 3, axis=2)


def test_every_band_is_judged_by_the_whole_pictures_calm(monkeypatch):
    # The upper half is clean, the lower one heavy texture. Judged against its own band, the
    # textured band looked calm to itself and its specks were marked; against the picture's
    # calm areas they are texture, as in the picture cut into no bands at all.
    picture = _textured_bottom()
    whole = dust_detect.detect_marks(picture)
    monkeypatch.setattr(dust_detect, "BAND_ROWS", 200)
    monkeypatch.setattr(dust_detect, "BAND_HALO", 160)
    banded = dust_detect.detect_marks(picture)
    assert banded.count == whole.count
    assert (whole.mask ^ banded.mask).sum() <= 0.01 * max(whole.mask.sum(), 100)


def test_the_mask_of_the_wider_scales_lines_up_to_the_last_column():
    # The mean error of a mark's place stays under half a pixel for widths that are not
    # multiples of 4 (the quartered picture used to be stretched back by a rounded factor).
    errors = []
    for width, height in ((801, 603), (803, 601), (802, 602)):
        rng = np.random.default_rng(1)
        y, x = np.mgrid[0:height, 0:width].astype(np.float32)
        luma = 110 + 40 * x / width + 25 * y / height
        luma += cv2.GaussianBlur(
            rng.normal(0, 4.0, (height, width)).astype(np.float32), (0, 0), 0.7
        )
        picture = np.clip(np.stack([luma * 0.95, luma, luma * 1.05], -1), 0, 255).astype(np.uint8)
        spots = [(60, 60), (width // 2, height // 2), (width - 60, height - 60), (60, height - 60)]
        truth = np.zeros((height, width), bool)
        for cx, cy in spots:
            truth[cy - 8 : cy + 8, cx - 8 : cx + 8] = True
        picture[truth] = (picture[truth] * 0.15).astype(np.uint8)
        found = dust_detect.detect_marks(picture).mask
        for cx, cy in spots:
            near = np.zeros_like(truth)
            near[cy - 20 : cy + 20, cx - 20 : cx + 20] = True
            ys, xs = np.nonzero(found & near)
            assert len(xs), (width, height, cx, cy)
            errors += [abs(xs.mean() - (cx - 0.5)), abs(ys.mean() - (cy - 0.5))]
    assert max(errors) < 0.5, max(errors)


@pytest.mark.parametrize("size", [(1, 1), (5, 300), (300, 5), (7, 7), (8, 200), (13, 13), (33, 17)])
def test_tiny_and_odd_pictures_give_an_empty_mask_of_their_size(size):
    height, width = size
    rng = np.random.default_rng(2)
    picture = rng.integers(90, 110, (height, width, 3)).astype(np.uint8)
    found = dust_detect.detect_marks(picture)
    assert found.mask.shape == (height, width) and found.count == 0
    assert found.marks_per_megapixel == 0 and not found.many


def _stars(count: int, height: int = 1000, width: int = 1000, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    sky = 12 + cv2.GaussianBlur(rng.normal(0, 1.5, (height, width)).astype(np.float32), (0, 0), 0.7)
    for _ in range(count):
        cx, cy = int(rng.integers(20, width - 20)), int(rng.integers(20, height - 20))
        radius, peak = rng.uniform(0.8, 2.2), rng.uniform(100, 255)
        ys, xs = np.ogrid[cy - 6 : cy + 7, cx - 6 : cx + 7]
        patch = peak * np.exp(-((xs - cx) ** 2 + (ys - cy) ** 2) / (2 * radius**2))
        sky[cy - 6 : cy + 7, cx - 6 : cx + 7] = np.maximum(
            sky[cy - 6 : cy + 7, cx - 6 : cx + 7], patch
        )
    return np.repeat(np.clip(sky, 0, 255).astype(np.uint8)[..., None], 3, axis=2)


def test_stars_are_marked_like_dust_and_the_search_says_there_are_many():
    # A known limit (docs/dust-detection.md): a star is a light speck. What the search can do
    # is say that the marks are many for the size of the picture, so the window can show
    # them before the step fills them.
    found = dust_detect.detect_marks(_stars(80))
    assert found.count >= 70
    assert found.marks_per_megapixel > dust_detect.MANY_MARKS_PER_MEGAPIXEL
    assert found.many
    # A scan with a few real marks is not "many", and neither is a clean one.
    picture, _truth, _marks = _marked()
    assert not dust_detect.detect_marks(picture).many
    assert not dust_detect.detect_marks(_scan()).many
    # Twenty marks on a picture of 0.05 megapixels is a rate, not a verdict: too few to say.
    assert not dust_detect.Detection(mask=np.zeros((200, 250), bool), marks=(), count=19).many


def test_small_text_is_marked_only_at_the_higher_stops():
    rng = np.random.default_rng(3)
    page = np.full((600, 900), 235, np.uint8)
    for row in range(16):
        cv2.putText(
            page,
            "Hello World 1925 i j ; : . , dust",
            (20, 30 + row * 36),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            20,
            1,
            cv2.LINE_AA,
        )
    page = np.clip(page + rng.normal(0, 2, page.shape), 0, 255).astype(np.uint8)
    picture = np.repeat(page[..., None], 3, axis=2)
    counts = [dust_detect.detect_marks(picture, s).count for s in (0.15, 0.35, 0.6)]
    assert counts[0] <= counts[1] <= counts[2]
    # Careful marks hardly anything of it; the highest stop marks i-dots and punctuation.
    assert counts[0] <= 2 and counts[2] > 2 * counts[1] > 0


def test_the_photo_is_read_as_a_job_reads_it(tmp_path):
    from localsr.worker.dust_find import photo_pixels

    # EXIF orientation 6 turns a 300 x 200 file into a 200 wide, 300 high picture.
    rotated = Image.fromarray(np.full((200, 300, 3), 120, np.uint8))
    exif = Image.Exif()
    exif[0x0112] = 6
    rotated.save(tmp_path / "rotated.jpg", exif=exif)
    assert photo_pixels(str(tmp_path / "rotated.jpg")).shape == (300, 200, 3)
    # Alpha and grey files give three colour planes, the size of the file.
    Image.fromarray(np.full((40, 60, 4), 200, np.uint8), "RGBA").save(tmp_path / "alpha.png")
    assert photo_pixels(str(tmp_path / "alpha.png")).shape == (40, 60, 3)
    Image.fromarray(np.full((40, 60), 90, np.uint8), "L").save(tmp_path / "grey.png")
    assert photo_pixels(str(tmp_path / "grey.png")).shape == (40, 60, 3)
    Image.fromarray(np.full((40, 60), 9000, np.uint16)).save(tmp_path / "deep.png")
    assert photo_pixels(str(tmp_path / "deep.png")).shape == (40, 60, 3)
    # The mask of any of them has the size the host knows the photo by.
    assert dust_detect.detect_marks(photo_pixels(str(tmp_path / "rotated.jpg"))).mask.shape == (
        300,
        200,
    )


def test_the_answer_carries_the_rate_and_the_verdict(tmp_path):
    from localsr.worker.dust_find import find_marks

    Image.fromarray(_stars(80)).save(tmp_path / "scan.png")
    answer = find_marks(_request(tmp_path))
    assert answer.many and answer.marks_per_megapixel > 50
    payload = json.loads(answer.to_json())["data"]
    assert payload["many"] is True and payload["marks_per_megapixel"] == answer.marks_per_megapixel


def _searches(sent):
    from localsr.worker.dust_find import DustSearches

    return DustSearches(sent.append)


def test_a_search_runs_off_the_engines_main_loop(tmp_path, monkeypatch):
    import threading

    from localsr.worker import dust_find, server

    gate, entered = threading.Event(), threading.Event()
    sent = []

    def slow_search(data, *, check_cancelled):
        entered.set()
        gate.wait(10)
        check_cancelled()
        return "answer"

    monkeypatch.setattr(dust_find, "find_marks", slow_search)
    monkeypatch.setattr(server, "send_message", sent.append)
    worker = server.WorkerServer.__new__(server.WorkerServer)
    worker.dust_searches = _searches(sent)
    handled = threading.Thread(target=worker._answer_dust_find, args=(_request(tmp_path),))
    handled.start()
    try:
        # The request is handed over at once; the engine is free while the search runs.
        handled.join(2)
        assert not handled.is_alive(), "the request holds up the engine until the search is done"
        assert entered.wait(2)
        assert sent == []
    finally:
        gate.set()
    worker.dust_searches.threads[0].join(5)
    assert sent == ["answer"]


def test_a_cancel_request_stops_a_waiting_and_a_running_search(tmp_path, monkeypatch):
    import threading

    from localsr.worker import dust_find

    started = threading.Event()
    sent = []

    def search(data, *, check_cancelled):
        started.set()
        while True:
            check_cancelled()
            time.sleep(0.01)

    monkeypatch.setattr(dust_find, "find_marks", search)
    searches = _searches(sent)
    first = searches.start(_request(tmp_path, request_id=1))
    assert started.wait(2)
    # The second waits for the first (one search at a time); both are stopped by their ids.
    second = searches.start(_request(tmp_path, request_id=2))
    assert searches.cancel("dust:2") and searches.cancel("dust:1")
    assert (
        not searches.cancel("job-7")
        and not searches.cancel("dust:")
        and not searches.cancel("dust:x")
    )
    first.join(5)
    second.join(5)
    assert sorted((m.request_id, m.error_message) for m in sent) == [
        (1, "Stopped."),
        (2, "Stopped."),
    ]
    assert searches._cancelled == set()


def test_the_engine_shutting_down_ends_a_search_and_an_error_is_answered(tmp_path, monkeypatch):
    import threading

    from localsr.worker import dust_find

    sent = []
    shutdown = threading.Event()
    monkeypatch.setattr(
        dust_find,
        "find_marks",
        lambda data, *, check_cancelled: (shutdown.set(), check_cancelled())[1],
    )
    searches = dust_find.DustSearches(sent.append, shutdown)
    searches.start(_request(tmp_path, request_id=3)).join(5)
    assert [(m.request_id, m.error_message) for m in sent] == [(3, "Stopped.")]
    sent.clear()
    monkeypatch.setattr(dust_find, "find_marks", lambda data, *, check_cancelled: 1 / 0)
    dust_find.DustSearches(sent.append).start(_request(tmp_path, request_id=4)).join(5)
    assert [m.request_id for m in sent] == [4] and "division" in sent[0].error_message


def test_photo_pixels_and_find_marks_skip_the_float_tensor_and_keep_the_same_marks(
    tmp_path, monkeypatch
):
    from localsr.core.image_io import ImageManager
    from localsr.worker.dust_find import find_marks, photo_pixels

    picture, _truth, _marks = _marked()
    path = tmp_path / "scan.png"
    Image.fromarray(picture).save(path)

    tensor = ImageManager().load(str(path))["tensor"]
    planes = tensor.detach().cpu().clamp(0, 1).mul(255).round().byte().numpy()
    expected_pixels = np.ascontiguousarray(planes[:3].transpose(1, 2, 0))
    expected_detection = dust_detect.detect_marks(expected_pixels, 0.5)

    def fail_tensor_load(*_args, **_kwargs):
        raise AssertionError("dust search loaded a float32 tensor")

    monkeypatch.setattr(ImageManager, "load", fail_tensor_load)
    assert np.array_equal(photo_pixels(str(path)), expected_pixels)

    answer = find_marks(_request(tmp_path))
    expected_marks = [
        [m.left, m.top, m.right, m.bottom, m.kind, m.area] for m in expected_detection.marks
    ]
    assert answer.marks == expected_marks
    assert answer.count == expected_detection.count
    assert np.array_equal(dust_detect.read_found(tmp_path / "found.bin"), expected_detection.mask)


def test_banded_detection_and_16bit_luminance_match_the_reference(monkeypatch):
    picture, _truth, _marks = _marked()
    monkeypatch.setattr(dust_detect, "BAND_ROWS", 200)
    monkeypatch.setattr(dust_detect, "BAND_HALO", 160)
    found = dust_detect.detect_marks(picture, 0.35)
    assert found.count >= 15 and found.count <= 40
    assert found.mask.dtype == bool

    wide = picture.astype(np.uint16) * 257
    expected_8 = np.clip(np.rint(wide.astype(np.float32) / 257.0), 0, 255).astype(np.uint8)
    expected_luma = cv2.cvtColor(expected_8, cv2.COLOR_RGB2GRAY)
    assert np.array_equal(dust_detect.luminance(wide), expected_luma)
