"""Classify detected text lines as corner date stamps or general text (Contract C13).

Built on top of the PP-OCRv4 text detector (`core/text_recovery.py`). Short digit-heavy lines
near photo corners or edges are tagged ``kind="date"``; other detected lines are tagged
``kind="text"``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

    from localsr.core.text_recovery import TextBox

STAMP_KINDS: frozenset[str] = frozenset({"text", "date"})


@dataclass(frozen=True, slots=True)
class StampRegion:
    """One detected text or date-stamp region with four ordered corners."""

    kind: str  # "date" or "text"
    corners: tuple[tuple[float, float], ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "corners": [round(float(coord), 2) for x, y in self.corners for coord in (x, y)],
        }


def _foreground_mask(crop: np.ndarray) -> np.ndarray | None:
    """Segment character strokes from the crop background using luminance or warm-chroma contrast."""
    import cv2
    import numpy as np

    if crop.size == 0 or min(crop.shape[:2]) < 6:
        return None
    rgb = crop.astype(np.float32)
    luma = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    # Quartz camera date stamps are often orange/red/amber on mid-tone backgrounds; check
    # warm-chroma contrast alongside luminance and use whichever separates strokes better.
    warm = rgb[..., 0] - 0.5 * (rgb[..., 1] + rgb[..., 2])
    candidates = [luma]
    if float(warm.std()) > float(luma.std()) * 1.15:
        candidates.insert(0, warm)

    for channel in candidates:
        lo, hi = float(channel.min()), float(channel.max())
        if hi - lo < 12.0:
            continue
        scaled = np.clip((channel - lo) * (255.0 / (hi - lo)), 0, 255).astype(np.uint8)
        _thresh, binary = cv2.threshold(scaled, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        # Estimate background polarity from the 1-pixel border around the crop.
        border = np.concatenate([binary[0, :], binary[-1, :], binary[:, 0], binary[:, -1]])
        fg = (binary == 0) if float((border > 0).mean()) >= 0.5 else (binary > 0)
        fill = float(fg.mean())
        if 0.03 <= fill <= 0.65:
            return fg.astype(np.uint8)
    return None


def _looks_like_date_glyphs(crop: np.ndarray) -> bool:
    """Return True when the crop holds a short sequence of uniform-height digit-like glyphs."""
    import cv2
    import numpy as np

    fg = _foreground_mask(crop)
    if fg is None:
        return False
    ch, cw = fg.shape
    num_labels, _labels, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if num_labels <= 1:
        return False

    min_area = max(4, int(round(0.0015 * ch * cw)))
    components: list[tuple[int, int, int, int, int]] = []
    for idx in range(1, num_labels):
        x, y, w, h, area = (int(v) for v in stats[idx])
        if area < min_area:
            continue
        # Ignore full-width border artefacts.
        if w >= cw - 1 and h <= max(2, int(0.2 * ch)):
            continue
        components.append((x, y, w, h, area))
    if not components:
        return False

    max_h = max(c[3] for c in components)
    if max_h < 5:
        return False

    # Full-height glyphs (digits and uppercase/slash characters) vs short punctuation ('.', "'").
    full = [c for c in components if c[3] >= 0.52 * max_h]
    short_non_punct = [c for c in components if 0.30 * max_h <= c[3] < 0.52 * max_h and c[2] >= 3]
    # Mixed-case words have many lowercase letters sitting in the 0.30..0.75 band; tabular digits
    # share one uniform height.
    if not full or len(short_non_punct) > max(2, len(full) // 2):
        return False

    heights = np.array([c[3] for c in full], dtype=np.float32)
    widths = np.array([c[2] for c in full], dtype=np.float32)
    median_h = float(np.median(heights))
    if median_h < 5.0:
        return False
    # Digits share a tight uniform cap height.
    if float(heights.std()) / median_h > 0.22:
        return False

    # Estimate character count, allowing pairs of touching digits in small fonts to count as ~2.
    char_w = max(2.0, 0.58 * median_h)
    effective_count = 0
    for _x, _y, w, h, _area in full:
        ratio = w / max(h, 1)
        if ratio > 2.4:
            # One wide merged bar is not individual digits.
            return False
        effective_count += max(1, int(round(w / char_w))) if ratio > 1.05 else 1

    if not (4 <= effective_count <= 14):
        return False

    # Require at least 3 distinct connected components (or 4 column runs in small fonts) so solid
    # decorative bars or icons are never tagged as date stamps.
    col_runs = 0
    active = fg.sum(axis=0) > 0
    in_run = False
    for flag in active:
        if flag and not in_run:
            col_runs += 1
            in_run = True
        elif not flag:
            in_run = False
    if len(full) < 3 and col_runs < 4:
        return False

    median_ratio = float(np.median(widths / np.maximum(heights, 1.0)))
    return 0.20 <= median_ratio <= 1.25


def is_date_stamp(box: TextBox, pixels: np.ndarray, width: int, height: int) -> bool:
    """Classify a detected text box as a camera date stamp (short, digit-heavy, near a corner)."""
    if width <= 0 or height <= 0 or len(box.corners) < 4:
        return False
    xs = [float(p[0]) for p in box.corners]
    ys = [float(p[1]) for p in box.corners]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)

    p0, p1, p2 = box.corners[0], box.corners[1], box.corners[2]
    e0 = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
    e1 = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    long_side = max(e0, e1)
    short_side = min(e0, e1)
    if short_side < 4.0:
        return False

    # Approximately axis-aligned (within ~10 degrees of horizontal or vertical).
    dx, dy = (p1[0] - p0[0], p1[1] - p0[1]) if e0 >= e1 else (p2[0] - p1[0], p2[1] - p1[1])
    norm2 = dx * dx + dy * dy
    if norm2 > 0.0 and abs(2.0 * dx * dy) / norm2 > 0.35:
        return False

    # Short line near a corner or edge.
    if long_side / float(max(width, height)) > 0.42:
        return False
    rel_h = short_side / float(min(width, height))
    if not (0.008 <= rel_h <= 0.16):
        return False
    aspect = long_side / short_side
    if not (1.5 <= aspect <= 12.0):
        return False

    near_y = (
        cy / height <= 0.22 or cy / height >= 0.78 or y0 / height <= 0.14 or y1 / height >= 0.86
    )
    near_x = cx / width <= 0.35 or cx / width >= 0.65 or x0 / width <= 0.20 or x1 / width >= 0.80
    if not (near_x and near_y):
        return False

    ix0 = max(0, int(math.floor(x0)))
    iy0 = max(0, int(math.floor(y0)))
    ix1 = min(width, int(math.ceil(x1)))
    iy1 = min(height, int(math.ceil(y1)))
    if ix1 - ix0 < 6 or iy1 - iy0 < 6:
        return False
    crop = pixels[iy0:iy1, ix0:ix1]
    if crop.shape[0] > crop.shape[1]:
        crop = crop.transpose(1, 0, 2)
    return _looks_like_date_glyphs(crop)


def classify_stamp_regions(
    boxes: Sequence[TextBox],
    pixels: np.ndarray,
    *,
    kinds: Sequence[str] = ("date", "text"),
) -> list[StampRegion]:
    """Classify detected boxes as ``date`` or ``text``, filter by ``kinds``, sort top-to-bottom."""
    wanted = set(kinds)
    unknown = wanted - STAMP_KINDS
    if unknown:
        raise ValueError(f"Unsupported stamp kind: {sorted(unknown)[0]!r}.")
    height, width = int(pixels.shape[0]), int(pixels.shape[1])
    ordered = sorted(
        boxes,
        key=lambda item: (min(y for _, y in item.corners), min(x for x, _ in item.corners)),
    )
    regions: list[StampRegion] = []
    for box in ordered:
        kind = "date" if is_date_stamp(box, pixels, width, height) else "text"
        if kind in wanted:
            regions.append(StampRegion(kind=kind, corners=box.corners))
    return regions
