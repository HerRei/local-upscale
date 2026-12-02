"""Text recovery: find the lettering of a photo, and keep it faithful.

Detection runs a small DBNet text detector (PP-OCRv4 mobile, Apache-2.0) on ONNX Runtime's CPU. The
network's probability map is turned into boxes by the published DB post-processing, written out
here: threshold, contours, a rotated rectangle per contour, a score filter, and the unclip
step that grows each rectangle by ``area * ratio / perimeter`` on every side.
"""

from __future__ import annotations

import importlib.util
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .model_catalog import (
    TEXT_DETECTOR_MODEL,
    ModelDownloadCancelled,
    ModelStore,
    download_model,
)

# The detector sees the photo with its long side at most this many pixels, in multiples of 32.
DETECT_LONG_SIDE = 1920
# A photo whose long side is above this is also read at its own resolution, in tiles of
# ``TILE_SIZE`` pixels that overlap by ``TILE_OVERLAP`` (more than a line is high, so a line on a
# tile's border lies whole in the next tile). Shrunk to ``DETECT_LONG_SIDE``, the small lettering
# of a 24 to 48 MP photo is a few pixels high and goes unseen.
TILE_ABOVE = 2500
TILE_SIZE = 1920
TILE_OVERLAP = 256
# What the tiles add is the small lettering: at its own resolution a texture (gravel, sand, a
# knitted cloth) is also read as large, squarish "lines". So of the boxes the tiles find only
# those up to ``TILE_MAX_SHORT`` pixels high and ``TILE_MIN_ASPECT`` times longer than high are
# kept, and a box that a whole-photo box already covers is not counted twice. Larger lettering is
# the whole-photo pass's.
TILE_MAX_SHORT = 60.0
TILE_MIN_ASPECT = 1.5
# A photo whose short side is smaller than this is enlarged for the detector, so small lettering
# is not lost in a small picture.
DETECT_MIN_SHORT_SIDE = 1280
# DB post-processing, the values of PP-OCR's own configuration.
BINARY_THRESHOLD = 0.2
BOX_THRESHOLD = 0.5
UNCLIP_RATIO = 1.5
MIN_BOX_SIDE = 3.0
MAX_CANDIDATES = 2000
# The PP-OCRv4 detector's normalisation (RapidOCR's configuration for its ONNX file): (x - 0.5) / 0.5
# on a BGR picture.
_MEAN = np.array([0.5, 0.5, 0.5], dtype=np.float32)
_STD = np.array([0.5, 0.5, 0.5], dtype=np.float32)
DETECTOR_THREADS = 4


@dataclass(frozen=True, slots=True)
class TextBox:
    """One line of text: its four corners (x, y) in the photo's pixels, and the detector's score."""

    corners: tuple[tuple[float, float], ...]
    score: float


def has_onnxruntime() -> bool:
    return importlib.util.find_spec("onnxruntime") is not None


class TextDetectionUnavailable(RuntimeError):
    """The text detector cannot be had: it is not installed and could not be fetched."""


_download_lock = threading.Lock()
# The detector is a small file; a job does not wait the download's usual half hour for it.
DOWNLOAD_SECONDS = 120.0


def detector_file(
    *,
    store: ModelStore | None = None,
    cancel_event: threading.Event | None = None,
    log: Callable[[str], None] = lambda _message: None,
) -> Path:
    """The verified text detector on disk, fetched first when it is not installed."""
    model_store = store or ModelStore()
    path = model_store.path_for(TEXT_DETECTOR_MODEL)
    if model_store.is_installed(TEXT_DETECTOR_MODEL):
        return path
    with _download_lock:
        if not model_store.is_installed(TEXT_DETECTOR_MODEL):
            log("Fetching the text detector (4.7 MB)...")
            try:
                download_model(
                    TEXT_DETECTOR_MODEL,
                    path,
                    cancel_event=cancel_event,
                    max_seconds=DOWNLOAD_SECONDS,
                )
            except InterruptedError:
                raise
            except ModelDownloadCancelled as error:
                # A stop is not a failure: the job ends as cancelled, the partial file stays.
                raise InterruptedError(str(error)) from error
            except Exception as error:  # noqa: BLE001 - keep the cause for the user
                raise TextDetectionUnavailable(
                    f"The text detector could not be installed: {error} Connect once to fetch "
                    "it, or turn Text off."
                ) from error
    if not model_store.is_installed(TEXT_DETECTOR_MODEL):
        raise TextDetectionUnavailable("The text detector was fetched but failed verification.")
    return path


def open_detector(path: str | Path) -> Any:
    """An ONNX Runtime session of the text detector, on the CPU."""
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = DETECTOR_THREADS
    options.log_severity_level = 3
    return ort.InferenceSession(
        os.fspath(path), sess_options=options, providers=["CPUExecutionProvider"]
    )


def detector_size(
    height: int,
    width: int,
    *,
    long_side: int = DETECT_LONG_SIDE,
    min_short_side: int = DETECT_MIN_SHORT_SIDE,
) -> tuple[int, int]:
    """The (height, width) the detector runs at: the photo scaled so its long side is at most
    ``long_side`` and its short side at least ``min_short_side`` (the long side wins), rounded to
    multiples of 32."""
    scale = 1.0
    if min(height, width) < min_short_side:
        scale = min_short_side / min(height, width)
    if max(height, width) * scale > long_side:
        scale = long_side / max(height, width)
    new_height = max(32, int(round(height * scale / 32.0)) * 32)
    new_width = max(32, int(round(width * scale / 32.0)) * 32)
    return new_height, new_width


def probability_map(
    session: Any,
    rgb: np.ndarray,
    *,
    long_side: int = DETECT_LONG_SIDE,
    min_short_side: int = DETECT_MIN_SHORT_SIDE,
    mean: np.ndarray = _MEAN,
    std: np.ndarray = _STD,
) -> np.ndarray:
    """The detector's text probability for each pixel of the photo (float32, height x width).

    ``rgb`` is uint8, height x width x 3. The map is made at the detector's size and resized back.
    """
    import cv2

    height, width = int(rgb.shape[0]), int(rgb.shape[1])
    run_height, run_width = detector_size(
        height, width, long_side=long_side, min_short_side=min_short_side
    )
    shrinking = run_height * run_width < height * width
    resized = cv2.resize(
        rgb, (run_width, run_height), interpolation=cv2.INTER_AREA if shrinking else cv2.INTER_CUBIC
    )
    bgr = resized[:, :, ::-1].astype(np.float32) / 255.0
    batch = ((bgr - mean) / std).transpose(2, 0, 1)[None].astype(np.float32, copy=False)
    name = session.get_inputs()[0].name
    output = session.run(None, {name: np.ascontiguousarray(batch)})[0]
    prob = np.asarray(output, dtype=np.float32).reshape(run_height, run_width)
    if (run_height, run_width) != (height, width):
        prob = cv2.resize(prob, (width, height), interpolation=cv2.INTER_LINEAR)
    return prob


def _tile_starts(size: int, tile: int, overlap: int) -> list[int]:
    """Where tiles of ``tile`` pixels start along ``size`` pixels: evenly spread, the first at 0
    and the last ending at ``size``, neighbours overlapping by at least ``overlap``."""
    if size <= tile:
        return [0]
    count = -(-(size - overlap) // (tile - overlap))
    return sorted({int(round(start)) for start in np.linspace(0, size - tile, count)})


def tile_probability_map(
    session: Any,
    rgb: np.ndarray,
    *,
    tile: int = TILE_SIZE,
    overlap: int = TILE_OVERLAP,
    mean: np.ndarray = _MEAN,
    std: np.ndarray = _STD,
    check_cancelled: Callable[[], None] = lambda: None,
) -> np.ndarray:
    """The text probability of a large photo read at its own resolution (float32, height x
    width): overlapping tiles, each pixel keeping the largest of its values, so that a line
    across a tile's border is one region and not two."""
    height, width = int(rgb.shape[0]), int(rgb.shape[1])
    prob = np.zeros((height, width), dtype=np.float32)
    for top in _tile_starts(height, tile, overlap):
        for left in _tile_starts(width, tile, overlap):
            check_cancelled()
            crop = np.ascontiguousarray(rgb[top : top + tile, left : left + tile])
            part = probability_map(
                session, crop, long_side=tile, min_short_side=0, mean=mean, std=std
            )
            window = prob[top : top + crop.shape[0], left : left + crop.shape[1]]
            np.maximum(window, part, out=window)
    return prob


def _rect_score(prob: np.ndarray, contour: np.ndarray) -> float:
    """The mean probability inside a contour."""
    import cv2

    x, y, w, h = cv2.boundingRect(contour)
    if w <= 0 or h <= 0:
        return 0.0
    window = np.zeros((h, w), dtype=np.uint8)
    cv2.fillPoly(window, [(contour.reshape(-1, 2) - (x, y)).astype(np.int32)], 1)
    return float(cv2.mean(prob[y : y + h, x : x + w], window)[0])


def _ordered_corners(rect: tuple) -> list[tuple[float, float]]:
    import cv2

    points = cv2.boxPoints(rect)
    ordered = points[np.argsort(points[:, 0])]
    left, right = ordered[:2], ordered[2:]
    left = left[np.argsort(left[:, 1])]
    right = right[np.argsort(right[:, 1])]
    return [
        (float(left[0][0]), float(left[0][1])),
        (float(right[0][0]), float(right[0][1])),
        (float(right[1][0]), float(right[1][1])),
        (float(left[1][0]), float(left[1][1])),
    ]


def boxes_from_probability(
    prob: np.ndarray,
    *,
    binary_threshold: float = BINARY_THRESHOLD,
    box_threshold: float = BOX_THRESHOLD,
    unclip_ratio: float = UNCLIP_RATIO,
    dilate: bool = True,
) -> list[TextBox]:
    """The text boxes of a probability map (DB post-processing), in the map's pixels."""
    import cv2

    height, width = prob.shape
    binary = (prob > binary_threshold).astype(np.uint8)
    if dilate:
        binary = cv2.dilate(binary, np.ones((2, 2), np.uint8))
    contours, _ = cv2.findContours(binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    boxes: list[TextBox] = []
    for contour in contours[:MAX_CANDIDATES]:
        if len(contour) < 4:
            continue
        rect = cv2.minAreaRect(contour)
        (_, _), (rw, rh), _ = rect
        if min(rw, rh) < MIN_BOX_SIDE:
            continue
        score = _rect_score(prob, contour)
        if score < box_threshold:
            continue
        # Growing the rectangle by `distance` on every side is the polygon offset of the
        # reference implementation, for a rectangle.
        area, perimeter = rw * rh, 2.0 * (rw + rh)
        distance = area * unclip_ratio / perimeter if perimeter > 0 else 0.0
        grown = (rect[0], (rw + 2.0 * distance, rh + 2.0 * distance), rect[2])
        if min(grown[1]) < MIN_BOX_SIDE + 2.0:
            continue
        corners = _ordered_corners(grown)
        clipped = tuple(
            (min(max(x, 0.0), width - 1.0), min(max(y, 0.0), height - 1.0)) for x, y in corners
        )
        boxes.append(TextBox(clipped, score))
    return boxes


def _small_lines(boxes: list[TextBox]) -> list[TextBox]:
    """The boxes of the tile pass that are line-shaped and small (see ``TILE_MAX_SHORT``)."""
    kept: list[TextBox] = []
    for box in boxes:
        corners = np.array(box.corners, dtype=np.float32)
        short = _short_side(corners)
        long = float(
            max(np.linalg.norm(corners[0] - corners[1]), np.linalg.norm(corners[1] - corners[2]))
        )
        if short <= TILE_MAX_SHORT and long >= TILE_MIN_ASPECT * short:
            kept.append(box)
    return kept


def _not_yet_covered(
    boxes: list[TextBox], found: list[TextBox], height: int, width: int
) -> list[TextBox]:
    """The ``boxes`` that the ``found`` boxes do not already cover by half or more."""
    import cv2

    if not boxes or not found:
        return boxes
    covered = np.zeros((height, width), dtype=np.uint8)
    for box in found:
        cv2.fillPoly(covered, [np.rint(np.array(box.corners)).astype(np.int32)], 1)
    kept: list[TextBox] = []
    for box in boxes:
        corners = np.rint(np.array(box.corners)).astype(np.int32)
        left, top = corners.min(axis=0)
        right, bottom = corners.max(axis=0) + 1
        own = np.zeros((bottom - top, right - left), dtype=np.uint8)
        cv2.fillPoly(own, [corners - (left, top)], 1)
        inside = int((own & covered[top:bottom, left:right]).sum())
        if inside < 0.5 * max(1, int(own.sum())):
            kept.append(box)
    return kept


def detect_text(
    session: Any,
    rgb: np.ndarray,
    *,
    long_side: int = DETECT_LONG_SIDE,
    min_short_side: int = DETECT_MIN_SHORT_SIDE,
    binary_threshold: float = BINARY_THRESHOLD,
    box_threshold: float = BOX_THRESHOLD,
    unclip_ratio: float = UNCLIP_RATIO,
    tile_above: int | None = TILE_ABOVE,
    check_cancelled: Callable[[], None] = lambda: None,
) -> list[TextBox]:
    """The lines of text in ``rgb`` (uint8, height x width x 3), in the photo's pixels. A photo
    with a side above ``tile_above`` (None: never) is read a second time at its own resolution,
    in tiles, for the small lettering the shrunk view loses (see ``TILE_MAX_SHORT``)."""
    height, width = int(rgb.shape[0]), int(rgb.shape[1])
    post = {
        "binary_threshold": binary_threshold,
        "box_threshold": box_threshold,
        "unclip_ratio": unclip_ratio,
    }
    check_cancelled()
    prob = probability_map(session, rgb, long_side=long_side, min_short_side=min_short_side)
    boxes = boxes_from_probability(prob, **post) if prob.shape == (height, width) else []
    del prob
    if tile_above is not None and max(height, width) > tile_above:
        check_cancelled()
        tiled = boxes_from_probability(
            tile_probability_map(session, rgb, check_cancelled=check_cancelled), **post
        )
        boxes += _not_yet_covered(_small_lines(tiled), boxes, height, width)
    return boxes


# --- the mask -------------------------------------------------------------------------------

# The soft edge of a line's mask is this fraction of the line's short side (its height, whatever
# the line's direction), kept between the bounds.
FEATHER_RATIO = 0.3
FEATHER_MIN, FEATHER_MAX = 2.0, 24.0


def _short_side(corners: np.ndarray) -> float:
    """The height of a line: the shorter of a box's two sides, for a line in any direction."""
    return float(
        min(np.linalg.norm(corners[0] - corners[1]), np.linalg.norm(corners[1] - corners[2]))
    )


def boxes_mask(boxes: list[TextBox], height: int, width: int, *, grow: int = 0) -> np.ndarray:
    """The boxes as a soft mask (float32, height x width, 0..1): 1 inside each box grown by
    ``grow`` pixels, falling to 0 over a feather that follows that box's own height (small
    lettering gets a narrow edge, a banner a wide one)."""
    import cv2

    mask = np.zeros((height, width), dtype=np.float32)
    for box in boxes:
        corners = np.array(box.corners, dtype=np.float32)
        feather = float(np.clip(FEATHER_RATIO * _short_side(corners), FEATHER_MIN, FEATHER_MAX))
        reach = int(grow) + int(round(feather))
        # The part of the picture this box can touch: its corners, the reach, and the blur's tail.
        margin = reach + int(np.ceil(1.5 * feather)) + 1
        left = max(0, int(np.floor(corners[:, 0].min())) - margin)
        top = max(0, int(np.floor(corners[:, 1].min())) - margin)
        right = min(width, int(np.ceil(corners[:, 0].max())) + margin + 1)
        bottom = min(height, int(np.ceil(corners[:, 1].max())) + margin + 1)
        if right <= left or bottom <= top:
            continue
        hard = np.zeros((bottom - top, right - left), dtype=np.uint8)
        local = np.rint(corners - np.array([left, top], dtype=np.float32)).astype(np.int32)
        cv2.fillPoly(hard, [local], 1)
        if reach > 0:
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1, 2 * reach + 1))
            hard = cv2.dilate(hard, kernel)
        soft = cv2.GaussianBlur(hard.astype(np.float32), (0, 0), sigmaX=feather / 2.0)
        window = mask[top:bottom, left:right]
        # Where two lines' edges meet, 1 - (1 - a)(1 - b): a gap between lines stays in the mask.
        window += soft - window * soft
    return np.clip(mask, 0.0, 1.0, out=mask)


def merge_edit(auto: np.ndarray, edit: np.ndarray | None) -> np.ndarray:
    """The detected mask with the user's edit applied.

    ``edit`` is a mask of the photo's size (0..1) where 0.5 leaves the detection alone, above
    0.5 adds text (1 is all the way in) and below 0.5 takes it out (0 is all the way out). It is
    continuous, so a mask that was resized stays smooth: ``max(auto, 2e - 1)`` for ``e`` above
    one half, ``min(auto, 2e)`` below.
    """
    if edit is None:
        return auto
    edit = np.asarray(edit, dtype=np.float32)
    return np.where(
        edit > 0.5, np.maximum(auto, 2.0 * edit - 1.0), np.minimum(auto, 2.0 * edit)
    ).astype(np.float32, copy=False)


# --- the windows the faithful model works on --------------------------------------------------

# Masks closer than this (pixels) share a window; each window gets this much of the photo around
# the mask, which is less than half the merge distance so that windows never reach another's mask.
MERGE_DISTANCE = 32
WINDOW_PAD = 12
# Mask values at or below this are not text.
MASK_FLOOR = 0.02


@dataclass(frozen=True, slots=True)
class Window:
    """A part of the photo (pixels, end exclusive)."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


def plan_windows(mask: np.ndarray) -> tuple[Window, ...]:
    """One window per group of nearby text in ``mask``, top to bottom."""
    import cv2

    height, width = mask.shape
    present = (mask > MASK_FLOOR).astype(np.uint8)
    if not present.any():
        return ()
    reach = MERGE_DISTANCE // 2
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1, 2 * reach + 1))
    count, _labels, stats, _ = cv2.connectedComponentsWithStats(
        cv2.dilate(present, kernel), connectivity=8
    )
    windows: list[Window] = []
    for index in range(1, count):
        x, y, w, h = (int(v) for v in stats[index, :4])
        # The grown group reaches `reach` beyond its text, except where the picture ends.
        left = 0 if x == 0 else max(0, x + reach - WINDOW_PAD)
        top = 0 if y == 0 else max(0, y + reach - WINDOW_PAD)
        right = width if x + w >= width else min(width, x + w - reach + WINDOW_PAD)
        bottom = height if y + h >= height else min(height, y + h - reach + WINDOW_PAD)
        if right > left and bottom > top:
            windows.append(Window(left, top, right, bottom))
    return tuple(sorted(windows, key=lambda win: (win.top, win.left)))


# A window of a page full of text can be the whole photo. It is worked on in bands of rows, each
# at most this many pixels at the output's size, so that the float copies a band needs (the remade
# lettering, the mask, the mix) stay near 100 MB each at any photo size.
BAND_OUTPUT_PIXELS = 8_000_000
# Source rows a band reads beyond its own (where the window goes on), so that the remade band is
# what the whole window's remake would be (the bicubic kernel reaches two pixels).
BAND_PAD = 4


def split_window(window: Window, scale: int) -> list[tuple[Window, int, int]]:
    """The rows of ``window`` in bands of at most ``BAND_OUTPUT_PIXELS`` pixels at ``scale``:
    each band with the rows of padding that the window has above and below it (at most
    ``BAND_PAD``), as (band, pad above, pad below)."""
    rows = max(16, BAND_OUTPUT_PIXELS // max(1, window.width * scale * scale))
    bands: list[tuple[Window, int, int]] = []
    for top in range(window.top, window.bottom, rows):
        bottom = min(window.bottom, top + rows)
        bands.append(
            (
                Window(window.left, top, window.right, bottom),
                min(BAND_PAD, top - window.top),
                min(BAND_PAD, window.bottom - bottom),
            )
        )
    return bands


# The lettering is made again by plain bicubic resampling of the photo as the main model
# received it. `REMAKE_SHARPEN` is the amount of unsharp masking added to that (0 is none).
REMAKE_SHARPEN = 0.0
REMAKE_SHARPEN_RADIUS = 3.0


def remake_window(crop: np.ndarray, scale: int) -> np.ndarray:
    """A window of the photo (float, channels x height x width, 0..1) enlarged ``scale`` times
    by bicubic resampling; the result is float, channels x height*scale x width*scale."""
    import cv2

    if scale == 1 and REMAKE_SHARPEN == 0.0:
        return np.ascontiguousarray(crop, dtype=np.float32)
    height, width = int(crop.shape[1]) * scale, int(crop.shape[2]) * scale
    planes = []
    for plane in crop:
        big = cv2.resize(
            np.ascontiguousarray(plane, dtype=np.float32),
            (width, height),
            interpolation=cv2.INTER_CUBIC,
        )
        if REMAKE_SHARPEN:
            blur = cv2.GaussianBlur(big, (0, 0), REMAKE_SHARPEN_RADIUS)
            big = big + REMAKE_SHARPEN * (big - blur)
        planes.append(big)
    return np.clip(np.stack(planes), 0.0, 1.0)


# Rec. 601 luma weights, the grey of a colour picture.
_LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)
# A window of the photo whose channels differ by no more than this (0..1) has no colour.
NEUTRAL_SPREAD = 2.0 / 255.0


def _is_neutral(crop: np.ndarray) -> bool:
    """Whether a window of the photo (float, channels x height x width) has no colour."""
    return crop.shape[0] < 3 or float(np.ptp(crop[:3], axis=0).max()) <= NEUTRAL_SPREAD


def blend_window(
    output: np.ndarray,
    window: Window,
    scale: int,
    result: np.ndarray,
    mask: np.ndarray,
    strength: float,
    *,
    source: np.ndarray | None = None,
) -> None:
    """Mix a window's faithful ``result`` into ``output`` in place, by the mask and strength.

    ``output`` is channels x height x width at ``scale`` times the photo: float (0..1), or the
    8 or 16 bit integers of an output file, which are changed only inside the window. ``result``
    is float, channels x window height x window width at the same ``scale``; ``mask`` is the
    whole photo's mask at the photo's size.

    ``source``, the window of the photo as the main model got it, tells whether the photo had
    no colour there. A model that colours it (Colour as the main step) gives an output with
    colour while ``result`` is grey, so only the brightness is mixed and the colour stays.
    """
    import cv2

    top, left = window.top * scale, window.left * scale
    height, width = window.height * scale, window.width * scale
    part = np.ascontiguousarray(mask[window.top : window.bottom, window.left : window.right])
    weight = cv2.resize(part, (width, height), interpolation=cv2.INTER_LINEAR) * float(strength)
    channels = min(int(output.shape[0]), 3)
    target = output[:channels, top : top + height, left : left + width]
    integer = np.issubdtype(output.dtype, np.integer)
    peak = float(np.iinfo(output.dtype).max) if integer else 1.0
    current = np.asarray(target, dtype=np.float32)
    if integer:
        current = current / peak
    made = result[:channels]
    if made.shape[0] != channels:
        made = np.repeat(made[:1], channels, axis=0)
    if channels == 3 and source is not None and _is_neutral(source):
        # Only the brightness: the same step in every channel keeps what the channels differ by.
        step = np.tensordot(_LUMA, made - current, axes=1)
        mixed = current + weight[None] * step[None]
    else:
        mixed = current + weight[None] * (made - current)
    np.clip(mixed, 0.0, 1.0, out=mixed)
    if integer:
        target[...] = np.rint(mixed * peak).astype(output.dtype)
    else:
        target[...] = mixed


# --- the step -------------------------------------------------------------------------------


# How sensitivity (0..1, 0.5 the default) moves the detector's two thresholds: a higher
# sensitivity finds fainter text and more that is not text.
def thresholds(sensitivity: float) -> tuple[float, float]:
    """The binary and the box threshold for a sensitivity."""
    s = min(1.0, max(0.0, float(sensitivity)))
    return BINARY_THRESHOLD + (0.5 - s) * 0.2, BOX_THRESHOLD + (0.5 - s) * 0.2


def photo_mask(
    session: Any,
    rgb: np.ndarray,
    *,
    sensitivity: float = 0.5,
    grow: int = 0,
    edit: np.ndarray | None = None,
) -> tuple[np.ndarray, list[TextBox]]:
    """The text mask of a photo (``rgb`` uint8, height x width x 3) and the boxes behind it.

    The detector finds the lines, the mask grows them by ``grow`` pixels and softens their
    edge, and the user's ``edit`` (see ``merge_edit``) is applied last, so a box the user took
    out stays out and text the detector missed can be added.
    """
    binary, box = thresholds(sensitivity)
    boxes = detect_text(session, rgb, binary_threshold=binary, box_threshold=box)
    height, width = int(rgb.shape[0]), int(rgb.shape[1])
    return merge_edit(boxes_mask(boxes, height, width, grow=grow), edit), boxes
