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

from .model_catalog import TEXT_DETECTOR_MODEL, ModelStore, download_model

# The detector sees the photo with its long side at most this many pixels, in multiples of 32.
DETECT_LONG_SIDE = 1920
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


def detect_text(
    session: Any,
    rgb: np.ndarray,
    *,
    long_side: int = DETECT_LONG_SIDE,
    min_short_side: int = DETECT_MIN_SHORT_SIDE,
    binary_threshold: float = BINARY_THRESHOLD,
    box_threshold: float = BOX_THRESHOLD,
    unclip_ratio: float = UNCLIP_RATIO,
) -> list[TextBox]:
    """The lines of text in ``rgb`` (uint8, height x width x 3), in the photo's pixels."""
    height, width = int(rgb.shape[0]), int(rgb.shape[1])
    prob = probability_map(session, rgb, long_side=long_side, min_short_side=min_short_side)
    return (
        boxes_from_probability(
            prob,
            binary_threshold=binary_threshold,
            box_threshold=box_threshold,
            unclip_ratio=unclip_ratio,
        )
        if prob.shape == (height, width)
        else []
    )


# --- the mask -------------------------------------------------------------------------------

# The soft edge of the mask is this fraction of the lines' median height, kept between the bounds.
FEATHER_RATIO = 0.3
FEATHER_MIN, FEATHER_MAX = 2.0, 24.0


def boxes_mask(boxes: list[TextBox], height: int, width: int, *, grow: int = 0) -> np.ndarray:
    """The boxes as a soft mask (float32, height x width, 0..1): 1 inside each box grown by
    ``grow`` pixels, falling to 0 over a feather that follows the lines' height."""
    import cv2

    hard = np.zeros((height, width), dtype=np.uint8)
    heights: list[float] = []
    for box in boxes:
        corners = np.array(box.corners, dtype=np.float32)
        cv2.fillPoly(hard, [np.rint(corners).astype(np.int32)], 1)
        heights.append(
            float(
                min(
                    np.linalg.norm(corners[0] - corners[3]), np.linalg.norm(corners[1] - corners[2])
                )
            )
        )
    if not boxes:
        return hard.astype(np.float32)
    feather = float(np.clip(FEATHER_RATIO * float(np.median(heights)), FEATHER_MIN, FEATHER_MAX))
    reach = int(grow) + int(round(feather))
    if reach > 0:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1, 2 * reach + 1))
        hard = cv2.dilate(hard, kernel)
    soft = cv2.GaussianBlur(hard.astype(np.float32), (0, 0), sigmaX=feather / 2.0)
    return np.clip(soft * 1.0, 0.0, 1.0).astype(np.float32, copy=False)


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


def blend_window(
    output: np.ndarray,
    window: Window,
    scale: int,
    result: np.ndarray,
    mask: np.ndarray,
    strength: float,
) -> None:
    """Mix a window's faithful ``result`` into ``output`` in place, by the mask and strength.

    ``output`` is float, channels x height x width at ``scale`` times the photo; ``result`` is
    float, channels x window height x window width at the same ``scale``; ``mask`` is the
    whole photo's mask at the photo's size.
    """
    import cv2

    top, left = window.top * scale, window.left * scale
    height, width = window.height * scale, window.width * scale
    part = np.ascontiguousarray(mask[window.top : window.bottom, window.left : window.right])
    weight = cv2.resize(part, (width, height), interpolation=cv2.INTER_LINEAR) * float(strength)
    target = output[:, top : top + height, left : left + width]
    target += weight[None] * (result - target)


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
