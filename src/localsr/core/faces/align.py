"""Aligned face crops and the way back into the photo.

The face model takes a 512 px square in which the five points of the face sit on a fixed template
(eyes, nose tip, mouth corners); it was trained on crops made exactly this way, so the transform,
the template and the border colour are the training's: a similarity transform fitted to the five
points with OpenCV's LMEDS estimator, cubic resampling when the face is enlarged, a pre-shrink
with area averaging when it is more than 1.5 times the template, and a grey border.

The way back pastes only what the model *changed*: the restored crop minus the crop it was given,
masked to the face and feathered, resampled into the photo and added to it. A model that returns
its input therefore returns the photo bit for bit, a face larger than the crop keeps the detail
the 512 px crop cannot hold, and no seam can show where the model changed nothing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

SIZE = 512
TEMPLATE = np.array(
    [
        [192.98138, 239.94708],
        [318.90277, 240.1936],
        [256.63416, 314.01935],
        [201.26117, 371.41043],
        [313.08905, 371.15118],
    ],
    dtype=np.float32,
)
TEMPLATE_EYE_DISTANCE = float(np.linalg.norm(TEMPLATE[1] - TEMPLATE[0]))
BORDER = (135 / 255.0, 133 / 255.0, 132 / 255.0)
# Faces larger than this many times the template are shrunk by area averaging before the warp.
SHRINK_ABOVE = 1.5


@dataclass(frozen=True)
class AlignedFace:
    """A 512 px crop and the 2x3 matrix that maps photo pixels to crop pixels."""

    crop: np.ndarray  # (512, 512, 3) float32
    matrix: np.ndarray  # (2, 3) float64, photo -> crop

    @property
    def photo_per_crop(self) -> float:
        """Photo pixels covered by one crop pixel (above 1 for a face larger than the template)."""
        return 1.0 / math.sqrt(abs(float(np.linalg.det(self.matrix[:, :2]))))


def _compose(first: np.ndarray, second: np.ndarray) -> np.ndarray:
    """The 2x3 matrix of ``second`` after ``first``."""
    a = np.vstack([first, [0.0, 0.0, 1.0]])
    b = np.vstack([second, [0.0, 0.0, 1.0]])
    return (b @ a)[:2]


def _similarity(src: np.ndarray, dst: np.ndarray) -> np.ndarray | None:
    """The least-squares similarity transform (2x3) taking ``src`` points onto ``dst``."""
    sc, dc = src.mean(axis=0), dst.mean(axis=0)
    s, d = src - sc, dst - dc
    denom = float((s * s).sum())
    if denom <= 1e-12:
        return None
    a = float((s[:, 0] * d[:, 0] + s[:, 1] * d[:, 1]).sum()) / denom
    b = float((s[:, 0] * d[:, 1] - s[:, 1] * d[:, 0]).sum()) / denom
    matrix = np.array([[a, -b, 0.0], [b, a, 0.0]])
    matrix[:, 2] = dc - matrix[:, :2] @ sc
    return matrix


def estimate_matrix(five: np.ndarray, *, size: int = SIZE) -> np.ndarray | None:
    """The similarity transform from the photo's five points to the template, fitted as OpenCV's
    ``estimateAffinePartial2D`` with LMEDS does (the training's alignment): every pair of points
    gives a candidate, the one with the smallest median error wins, and the points it explains are
    fitted again together. It is written out here because the OpenCV that macOS 12 builds omit
    the module that function lives in."""
    from itertools import combinations

    src = np.asarray(five, dtype=np.float64)
    dst = TEMPLATE.astype(np.float64) * (size / SIZE)
    count = len(src)
    best: tuple[float, np.ndarray] | None = None
    for first, second in combinations(range(count), 2):
        candidate = _similarity(src[[first, second]], dst[[first, second]])
        if candidate is None:
            continue
        error = ((src @ candidate[:, :2].T + candidate[:, 2] - dst) ** 2).sum(axis=1)
        median = float(np.median(error))
        if best is None or median < best[0]:
            best = (median, candidate)
    if best is None:
        return None
    median, candidate = best
    # OpenCV's inlier rule for LMEDS: 2.5 robust standard deviations of the median error.
    sigma = 1.4826 * (1.0 + 5.0 / (count - 2)) * np.sqrt(median)
    error = np.sqrt(((src @ candidate[:, :2].T + candidate[:, 2] - dst) ** 2).sum(axis=1))
    inliers = error <= max(2.5 * sigma, 1e-9)
    if inliers.sum() >= 2:
        refined = _similarity(src[inliers], dst[inliers])
        if refined is not None:
            return refined
    return candidate


def _footprint(matrix: np.ndarray, size: int, width: int, height: int) -> tuple[int, int, int, int]:
    """The photo rectangle (x0, y0, x1, y1), clamped to the photo, that the crop covers."""
    import cv2

    inverse = cv2.invertAffineTransform(matrix)
    corners = np.array([[0, 0, 1], [size, 0, 1], [size, size, 1], [0, size, 1]], dtype=np.float64)
    points = corners @ inverse.T
    x0 = int(math.floor(points[:, 0].min())) - 2
    y0 = int(math.floor(points[:, 1].min())) - 2
    x1 = int(math.ceil(points[:, 0].max())) + 2
    y1 = int(math.ceil(points[:, 1].max())) + 2
    return max(0, x0), max(0, y0), min(width, x1), min(height, y1)


def source_landmarks(
    five: np.ndarray,
    photo_shape: tuple[int, int],
    source_shape: tuple[int, int],
) -> np.ndarray:
    """Map five landmarks from ``photo_shape`` (height, width) to ``source_shape`` pixel centres."""
    if photo_shape == source_shape:
        return np.asarray(five, dtype=np.float32)
    out_h, out_w = photo_shape
    src_h, src_w = source_shape
    pts = np.asarray(five, dtype=np.float64)
    scale = np.array([src_w / out_w, src_h / out_h], dtype=np.float64)
    return ((pts + 0.5) * scale - 0.5).astype(np.float32)


def source_eye_distance(
    five: np.ndarray,
    photo_shape: tuple[int, int],
    source_shape: tuple[int, int] | None = None,
) -> float:
    """Eye distance in ``source_shape`` pixels (or ``photo_shape`` when no source size differs)."""
    pts = (
        np.asarray(five, dtype=np.float32)
        if source_shape is None or source_shape == photo_shape
        else source_landmarks(five, photo_shape, source_shape)
    )
    return float(np.linalg.norm(pts[1] - pts[0]))


def align_face(
    photo: np.ndarray,
    five: np.ndarray,
    *,
    size: int = SIZE,
    centred_shrink: bool = False,
) -> AlignedFace | None:
    """The 512 px crop of a face in a float32 RGB photo (0..1), or None when the five points
    cannot be fitted."""
    import cv2

    height, width = photo.shape[:2]
    matrix = estimate_matrix(five, size=size)
    if matrix is None:
        return None
    scale = float(np.linalg.norm(five[1] - five[0])) / TEMPLATE_EYE_DISTANCE
    # Only the part of the photo the crop reads is resampled, so a huge photo costs no more
    # than a small one.
    x0, y0, x1, y1 = _footprint(matrix, size, width, height)
    if x1 <= x0 or y1 <= y0:
        return AlignedFace(crop=np.full((size, size, 3), BORDER, dtype=np.float32), matrix=matrix)
    region = np.ascontiguousarray(photo[y0:y1, x0:x1], dtype=np.float32)
    to_region = np.array([[1.0, 0.0, -x0], [0.0, 1.0, -y0]])
    if scale > SHRINK_ABOVE:
        new_w = max(1, round(region.shape[1] / scale))
        new_h = max(1, round(region.shape[0] / scale))
        region = cv2.resize(region, (new_w, new_h), interpolation=cv2.INTER_AREA)
        kx = new_w / (x1 - x0)
        ky = new_h / (y1 - y0)
        ox = 0.5 * kx - 0.5 if centred_shrink else 0.0
        oy = 0.5 * ky - 0.5 if centred_shrink else 0.0
        # The same shrink as a similarity transform of the photo.
        to_region = _compose(
            to_region,
            np.array([[kx, 0.0, ox], [0.0, ky, oy]], dtype=np.float64),
        )
    # photo -> crop, seen from the (shrunk) region.
    matrix_region = _compose(cv2.invertAffineTransform(to_region), matrix)
    crop = cv2.warpAffine(
        region,
        matrix_region,
        (size, size),
        flags=cv2.INTER_CUBIC if scale < 1.0 else cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=BORDER,
    )
    # Cubic resampling overshoots at hard edges; the training's 8-bit crops saturated there.
    return AlignedFace(crop=np.clip(crop, 0.0, 1.0).astype(np.float32, copy=False), matrix=matrix)
