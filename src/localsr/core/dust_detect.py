"""Find dust, hairs, fibres and scratches in a scan, so the person need not paint each one.

The result is a mask of the specks and a list of the marks, for the Dust & scratches step
(core/repair.py fills the masked pixels; the host keeps the detected marks apart from the
person's own strokes). No model is involved: the detection is a classical, measured rule set.

How a mark is found (every number below was set from measurements on photos with composited
marks, see docs/dust-detection.md):

1. The picture's luminance (8 bits) is compared with its 7 x 7 median, which removes anything
   narrower than about 3 pixels, so a mark leaves a residual of its own. The same is done on the
   picture halved and quartered (box average), where wider marks are as narrow as the median
   wants. A mark is looked for in one of these three scales; sizes below are full-size pixels.
2. The residual is divided by the local scatter of the residual (a clipped mean of its size over
   31 x 31 pixels, so the grain of a film scan and the detail of a textured area raise the bar).
   Pixels above 2.5 times that scatter form regions of one sign (darker or lighter than the
   median); a region is a candidate when it also reaches the seed level.
3. A candidate is kept when it is
   - a speck (up to `MAX_SPECK_AREA` pixels and `MAX_SPECK_LENGTH` long) or a line (at least
     `MIN_LINE_LENGTH` long, at most `MAX_LINE_WIDTH` wide; this covers hairs, fibres and
     scratches of any direction),
   - strong enough: its peak, in z-scores, in grey levels and relative to the local brightness,
   - not inside texture: the local scatter is at most `texture_max` times the picture's calm
     areas' (its 20th percentile), and fewer than `crowd_max`
     other candidates lie within about 40 pixels (dust is rare around a mark, the detail of
     foliage, fabric or skin pores is not).
4. The kept regions grow by one pixel, because a mark's soft edge is part of the mark.

`sensitivity` (0 to 1) moves the five limits of step 3 together; `PARAMETERS` has the ends.

Limits that follow from the method: a mark that is as strong as the picture's own texture cannot
be told from it (foliage, fabric and similar get few or no detections), a star in a night sky is
a light speck like any other, and a mark broader than about 20 pixels is left to the person.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

# Median window (pixels) and the scales it is applied at (1 = full size).
MEDIAN = 7
SCALES = (1, 2, 4)
# Region grow level and window of the local scatter.
GROW_Z = 2.5
SCATTER_WINDOW = 31
# Candidates are counted in cells of this size and the 3 x 3 cells around: about 72 x 72 pixels.
CROWD_CELL = 24
# Permissive level for the crowd count and for the candidate list.
CROWD_Z = 3.5
CROWD_PEAK = 8
MAX_SPECK_AREA = 300
MAX_SPECK_LENGTH = 40.0
MIN_LINE_LENGTH = 12.0
MAX_LINE_WIDTH = 4.5
# The picture's own calm and noise are read from up to this many strips of this many rows
# spread over the picture (all rows when it is short), so every band is judged by the same
# numbers whatever the band boundaries are.
STATS_STRIPS = 6
STATS_STRIP_ROWS = 256
# Rows of a band processed at once, and the rows shared with the next band; the largest scatter
# window at the quartered scale reaches 4 * 31 / 2 rows from a pixel.
BAND_ROWS = 1536
BAND_HALO = 160
# The picture's own edges are not marks: a region is skipped when more than `EDGE_SHARE` of it
# lies within 4 pixels of a place where a wider median (`EDGE_MEDIAN`, which no mark of this
# size moves) changes faster than `EDGE_GRADIENT` grey levels per pixel.
EDGE_MEDIAN = 15
EDGE_GRADIENT = 4.0
EDGE_SHARE = 0.1
EDGE_REACH = 9
# A brightness floor for the relative strength (very dark areas must not need a tiny peak).
LUMA_FLOOR = 40.0
# The most marks listed for the person; the mask always holds all of them.
MAX_LISTED = 5000

# (at sensitivity 0, at sensitivity 1); between them the limits move in a straight line.
PARAMETERS: dict[str, tuple[float, float]] = {
    "seed_z": (11.0, 5.5),
    "min_peak": (24.0, 14.0),
    "min_relative": (0.30, 0.05),
    "texture_max": (2.0, 12.0),
    "crowd_max": (12.0, 64.0),
}
# A search that marks more than this many marks per megapixel is "many": measured at the default
# on clean photos it is 0 to 12 (sand, with 55, and a night sky, with 25 to 66, are the high
# ones) and on real scans 2 to 69 (the dustiest), see docs/dust-detection.md.
MANY_MARKS_PER_MEGAPIXEL = 50.0
# A handful of marks on a small picture is not "many" whatever the rate.
MANY_MIN_MARKS = 20
# What a search uses unless the person moves the control (the stops are 0.15, 0.35 and 0.6).
DEFAULT_SENSITIVITY = 0.35


@dataclass(frozen=True, slots=True)
class Limits:
    seed_z: float
    min_peak: float
    min_relative: float
    texture_max: float
    crowd_max: float


def limits_for(sensitivity: float) -> Limits:
    """The step-3 limits at a sensitivity from 0 (few, sure marks) to 1 (many, some doubtful)."""
    s = float(np.clip(sensitivity, 0.0, 1.0))
    values = {name: low + (high - low) * s for name, (low, high) in PARAMETERS.items()}
    return Limits(**values)


@dataclass(frozen=True, slots=True)
class Mark:
    left: int
    top: int
    right: int  # exclusive
    bottom: int
    kind: str  # "speck" or "line"
    area: int


@dataclass(frozen=True, slots=True)
class Detection:
    mask: np.ndarray  # bool, height x width
    marks: tuple[Mark, ...]
    count: int  # every mark, also those past MAX_LISTED
    candidates: int = 0  # regions looked at before the rules

    @property
    def marks_per_megapixel(self) -> float:
        height, width = self.mask.shape
        return self.count / max(height * width / 1e6, 1e-6)

    @property
    def many(self) -> bool:
        """So many marks that some are probably stars, glints, sand or text, not dust."""
        return self.count >= MANY_MIN_MARKS and self.marks_per_megapixel > MANY_MARKS_PER_MEGAPIXEL


FOUND_MAGIC = b"LSRD"


def write_found(path: str | os.PathLike, mask: np.ndarray) -> None:
    """The mask as the host keeps it: "LSRD", width and height (32-bit little endian), then the
    mask's bits row by row, most significant bit first. Written whole beside its name and
    renamed, so a reader never sees half a file."""
    height, width = mask.shape
    header = FOUND_MAGIC + int(width).to_bytes(4, "little") + int(height).to_bytes(4, "little")
    partial = f"{os.fspath(path)}.part"
    with open(partial, "wb") as handle:
        handle.write(header)
        handle.write(np.packbits(mask.reshape(-1)).tobytes())
    os.replace(partial, path)


def read_found(path: str | os.PathLike) -> np.ndarray:
    """The mask `write_found` wrote (bool, height x width)."""
    with open(path, "rb") as handle:
        blob = handle.read()
    if len(blob) < 12 or blob[:4] != FOUND_MAGIC:
        raise ValueError("This is not a file of found marks.")
    width = int.from_bytes(blob[4:8], "little")
    height = int.from_bytes(blob[8:12], "little")
    bits = np.unpackbits(np.frombuffer(blob, dtype=np.uint8, offset=12))
    if width < 1 or height < 1 or len(bits) < width * height:
        raise ValueError("The file of found marks is cut short.")
    return bits[: width * height].reshape(height, width).astype(bool)


def luminance(pixels: np.ndarray) -> np.ndarray:
    """8-bit luminance of an 8-bit grey (h, w) or RGB (h, w, 3) picture; 16-bit is rounded down."""
    import cv2

    if pixels.dtype != np.uint8:
        height, width = pixels.shape[:2]
        out = np.empty((height, width), dtype=np.uint8)
        for top in range(0, height, 256):
            strip = np.clip(
                np.rint(pixels[top : top + 256].astype(np.float32) / 257.0), 0, 255
            ).astype(np.uint8)
            if strip.ndim == 2:
                out[top : top + 256] = strip
            elif strip.shape[2] == 1:
                out[top : top + 256] = strip[..., 0]
            else:
                out[top : top + 256] = cv2.cvtColor(
                    np.ascontiguousarray(strip[..., :3]), cv2.COLOR_RGB2GRAY
                )
        return out
    if pixels.ndim == 2:
        return pixels
    if pixels.shape[2] == 1:
        return np.ascontiguousarray(pixels[..., 0])
    return cv2.cvtColor(np.ascontiguousarray(pixels[..., :3]), cv2.COLOR_RGB2GRAY)


def _scaled(grey: np.ndarray, scale: int) -> np.ndarray:
    """``grey`` at 1/``scale`` size, as a box average. The edge pixels are repeated to a multiple
    of ``scale`` first, so pixel (x, y) of the result is the block (x * scale, y * scale) of the
    picture and a mask made at this scale lines up with the picture to the last column."""
    import cv2

    if scale == 1:
        return grey
    height, width = grey.shape
    pad_y, pad_x = -height % scale, -width % scale
    if pad_y or pad_x:
        grey = cv2.copyMakeBorder(grey, 0, pad_y, 0, pad_x, cv2.BORDER_REPLICATE)
    return cv2.resize(
        grey,
        (grey.shape[1] // scale, grey.shape[0] // scale),
        interpolation=cv2.INTER_AREA,
    )


def _median_and_size(small: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The 7 x 7 median and the uint8 absolute residual."""
    import cv2

    background = cv2.medianBlur(small, MEDIAN)
    return background, cv2.absdiff(small, background)


def _noise_level(size: np.ndarray) -> float:
    """The spread of the residual's size, from its median (robust against the marks)."""
    h, w = size.shape
    step_y, step_x = max(1, h // 512), max(1, w // 512)
    return float(np.median(size[::step_y, ::step_x])) * 1.4826 + 0.5


def _scatter(size: np.ndarray, global_sigma: float) -> np.ndarray:
    import cv2

    capped = np.minimum(size, 4.0 * global_sigma + 2.0)
    blurred = cv2.blur(capped, (SCATTER_WINDOW, SCATTER_WINDOW))
    del capped
    blurred *= 1.25
    np.maximum(blurred, max(0.8 * global_sigma, 1.5), out=blurred)
    return blurred


def _edge_structure(small: np.ndarray) -> np.ndarray:
    import cv2

    wide = cv2.medianBlur(small, EDGE_MEDIAN)
    sx = cv2.Sobel(wide, cv2.CV_32F, 1, 0, ksize=3)
    sy = cv2.Sobel(wide, cv2.CV_32F, 0, 1, ksize=3)
    del wide
    np.hypot(sx, sy, out=sx)
    del sy
    edges = (sx > EDGE_GRADIENT * 8.0).astype(np.uint8)
    del sx
    return cv2.dilate(edges, np.ones((EDGE_REACH, EDGE_REACH), np.uint8))


def picture_statistics(grey: np.ndarray) -> dict[int, tuple[float, float]] | None:
    """The noise level and the calm (20th percentile of the scatter) of the whole picture at each
    scale, read from strips spread over it. ``None`` when the picture is one band, which then
    reads them from itself."""
    height = grey.shape[0]
    if height <= BAND_ROWS + BAND_HALO:
        return None
    if height <= STATS_STRIPS * STATS_STRIP_ROWS:
        count = -(-height // STATS_STRIP_ROWS)
        edges = np.linspace(0, height, count + 1).astype(int)
        spans = list(zip(edges[:-1], edges[1:], strict=True))
    else:
        starts = np.linspace(0, height - STATS_STRIP_ROWS, STATS_STRIPS).astype(int)
        spans = [(start, start + STATS_STRIP_ROWS) for start in starts]
    result: dict[int, tuple[float, float]] = {}
    for scale in SCALES:
        sizes = [
            _median_and_size(small)[1].astype(np.float32)
            for small in (_scaled(np.ascontiguousarray(grey[a:b]), scale) for a, b in spans)
            if min(small.shape) >= MEDIAN
        ]
        if not sizes:
            continue
        samples = [
            size[:: max(1, size.shape[0] // 512), :: max(1, size.shape[1] // 512)].ravel()
            for size in sizes
        ]
        sigma = float(np.median(np.concatenate(samples))) * 1.4826 + 0.5
        scatter = np.concatenate([_scatter(size, sigma)[::4, ::4].ravel() for size in sizes])
        result[scale] = (sigma, max(float(np.percentile(scatter, 20)), 1.0))
    return result


def _scale_candidates(
    grey: np.ndarray, scale: int, statistics: tuple[float, float] | None = None
) -> tuple[list[dict[str, Any]], list[Any]]:
    """Candidate regions of one scale of a band: feature arrays (full-size units) per sign, and
    for each the label image and the indices of its candidates. ``statistics`` is the picture's
    (noise level, calm) at this scale; without it the band's own are used."""
    import cv2

    small = _scaled(grey, scale)
    h, w = small.shape
    if min(h, w) < MEDIAN:
        return [], []
    structure = _edge_structure(small)
    background, abs_diff = _median_and_size(small)
    size = abs_diff.astype(np.float32)
    global_sigma = statistics[0] if statistics else _noise_level(size)
    scatter = _scatter(size, global_sigma)
    np.divide(size, scatter, out=size)
    calm = statistics[1] if statistics else max(float(np.percentile(scatter[::4, ::4], 20)), 1.0)
    above = size > GROW_Z
    del size
    out: list[dict[str, Any]] = []
    labelled: list[Any] = []
    for sign in (-1, 1):
        sign_mask = small < background if sign < 0 else small > background
        grown = (above & sign_mask).astype(np.uint8)
        del sign_mask
        count, labels, _stats, centres = cv2.connectedComponentsWithStats(grown, connectivity=8)
        del grown
        if count <= 1:
            continue
        ys, xs = np.nonzero(labels)
        ids = labels[ys, xs]
        pixels = np.bincount(ids, minlength=count).astype(np.float64)
        n = np.maximum(pixels, 1.0)
        dx = xs - centres[ids, 0]
        dy = ys - centres[ids, 1]
        sxx = np.bincount(ids, dx * dx, count) / n
        syy = np.bincount(ids, dy * dy, count) / n
        sxy = np.bincount(ids, dx * dy, count) / n
        trace = sxx + syy
        spread = np.sqrt(np.maximum(trace * trace / 4.0 - (sxx * syy - sxy * sxy), 0.0))
        length = 4.0 * np.sqrt(trace / 2.0 + spread) + 1.0
        size_vals = abs_diff[ys, xs].astype(np.float32)
        zmax = np.zeros(count)
        np.maximum.at(zmax, ids, size_vals / scatter[ys, xs])
        peak = np.zeros(count)
        np.maximum.at(peak, ids, size_vals)
        brightness = np.bincount(ids, background[ys, xs].astype(np.float64), count) / n
        local = np.bincount(ids, scatter[ys, xs].astype(np.float64), count) / n / calm
        on_edge = np.bincount(ids, structure[ys, xs].astype(np.float64), count) / n
        keep = (zmax >= CROWD_Z) & (peak >= CROWD_PEAK)
        keep[0] = False
        index = np.nonzero(keep)[0]
        if not len(index):
            continue
        # Only candidates passing the permissive floor can ever be drawn into the band mask, so
        # shrink the label array to those IDs instead of holding full-band int32 maps per scale.
        if len(index) < 256:
            remap = np.zeros(count, dtype=np.uint8)
            remap[index] = np.arange(1, len(index) + 1, dtype=np.uint8)
            labels = remap[labels]
            stored_index = np.arange(1, len(index) + 1)
        elif len(index) < 65536:
            remap = np.zeros(count, dtype=np.uint16)
            remap[index] = np.arange(1, len(index) + 1, dtype=np.uint16)
            labels = remap[labels]
            stored_index = np.arange(1, len(index) + 1)
        else:
            stored_index = index
        out.append(
            {
                "area": pixels[index] * scale * scale,
                "length": length[index] * scale,
                "width": np.maximum(pixels[index] / length[index], 1.0) * scale,
                "zmax": zmax[index],
                "peak": peak[index],
                "brightness": brightness[index],
                "texture": local[index],
                "edge": on_edge[index],
                "cx": centres[index, 0] * scale,
                "cy": centres[index, 1] * scale,
                "label_index": len(labelled),
                "index": stored_index,
                "scale": scale,
            }
        )
        labelled.append((scale, labels))
    return out, labelled


def _crowd(cx: np.ndarray, cy: np.ndarray, height: int, width: int) -> np.ndarray:
    """For each candidate, how many others lie in its cell and the eight cells around it."""
    if not len(cx):
        return np.zeros(0)
    gx = np.clip((cx // CROWD_CELL).astype(np.int64), 0, None)
    gy = np.clip((cy // CROWD_CELL).astype(np.int64), 0, None)
    columns, rows = int(gx.max()) + 3, int(gy.max()) + 3
    grid = np.zeros((rows, columns), dtype=np.float32)
    np.add.at(grid, (gy + 1, gx + 1), 1.0)
    import cv2

    around = cv2.boxFilter(grid, -1, (3, 3), normalize=False, borderType=cv2.BORDER_CONSTANT)
    return around[gy + 1, gx + 1] - 1.0


@dataclass(slots=True)
class BandCandidates:
    """The candidate regions of one band, before the rules of a sensitivity are applied."""

    shape: tuple[int, int]
    pieces: list[dict[str, Any]]
    labelled: list[Any]
    features: dict[str, np.ndarray]
    crowd: np.ndarray

    @property
    def count(self) -> int:
        return len(self.crowd)

    def keep(self, limits: Limits) -> np.ndarray:
        cat = self.features
        speck = (cat["area"] <= MAX_SPECK_AREA) & (cat["length"] <= MAX_SPECK_LENGTH)
        line = (cat["length"] >= MIN_LINE_LENGTH) & (cat["width"] <= MAX_LINE_WIDTH)
        return (
            (cat["zmax"] >= limits.seed_z)
            & (cat["peak"] >= limits.min_peak)
            & (cat["peak"] >= limits.min_relative * np.maximum(cat["brightness"], LUMA_FLOOR))
            & (cat["texture"] <= limits.texture_max)
            & (cat["edge"] <= EDGE_SHARE)
            & (self.crowd <= limits.crowd_max)
            & (speck | line)
        )

    def mask(self, limits: Limits) -> np.ndarray:
        """The kept regions as a uint8 mask (before growing)."""
        import cv2

        height, width = self.shape
        mask = np.zeros((height, width), dtype=np.uint8)
        if not self.count:
            return mask
        keep = self.keep(limits)
        refs = np.concatenate([np.full(len(p["area"]), p["label_index"]) for p in self.pieces])
        members = np.concatenate([p["index"] for p in self.pieces])
        for number, (scale, labels) in enumerate(self.labelled):
            chosen = keep & (refs == number)
            if not chosen.any():
                continue
            table = np.zeros(int(labels.max()) + 1, dtype=bool)
            table[members[chosen]] = True
            region = table[labels].astype(np.uint8)
            if scale != 1:
                region = cv2.resize(
                    region,
                    (region.shape[1] * scale, region.shape[0] * scale),
                    interpolation=cv2.INTER_NEAREST,
                )[:height, :width]
            mask |= region
        return mask


def band_candidates(
    grey: np.ndarray,
    check_cancelled: Callable[[], None] = lambda: None,
    statistics: dict[int, tuple[float, float]] | None = None,
) -> BandCandidates:
    """Every candidate region of one band (8-bit luminance), with its features;
    ``statistics`` are the picture's (`picture_statistics`)."""
    height, width = grey.shape
    pieces: list[dict[str, Any]] = []
    labelled: list[Any] = []
    for scale in SCALES:
        check_cancelled()
        found, labels = _scale_candidates(grey, scale, (statistics or {}).get(scale))
        for piece in found:
            piece["label_index"] += len(labelled)
        pieces += found
        labelled += labels
    names = ("area", "length", "width", "zmax", "peak", "brightness", "texture", "edge", "cx", "cy")
    if not pieces:
        empty = {name: np.zeros(0) for name in names}
        return BandCandidates((height, width), pieces, labelled, empty, np.zeros(0))
    features = {name: np.concatenate([p[name] for p in pieces]) for name in names}
    crowd = _crowd(features["cx"], features["cy"], height, width)
    return BandCandidates((height, width), pieces, labelled, features, crowd)


def _band_mask(
    grey: np.ndarray,
    limits: Limits,
    check_cancelled: Callable[[], None],
    statistics: dict[int, tuple[float, float]] | None = None,
) -> tuple[np.ndarray, int]:
    """The kept regions of one band as a uint8 mask (before growing), and how many candidates."""
    found = band_candidates(grey, check_cancelled, statistics)
    return found.mask(limits), found.count


def detect_marks(
    pixels: np.ndarray,
    sensitivity: float = DEFAULT_SENSITIVITY,
    *,
    check_cancelled: Callable[[], None] = lambda: None,
) -> Detection:
    """Find the dust and scratches in ``pixels`` (uint8 or uint16, height x width [x 3])."""
    import cv2

    grey = luminance(pixels)
    height, width = grey.shape
    limits = limits_for(sensitivity)
    mask = np.zeros((height, width), dtype=np.uint8)
    statistics = picture_statistics(grey)
    candidates = 0
    top = 0
    while top < height:
        bottom = min(top + BAND_ROWS, height)
        lo, hi = max(top - BAND_HALO, 0), min(bottom + BAND_HALO, height)
        band, found = _band_mask(
            np.ascontiguousarray(grey[lo:hi]), limits, check_cancelled, statistics
        )
        mask[top:bottom] |= band[top - lo : top - lo + (bottom - top)]
        candidates += found
        top = bottom
    cv2.dilate(mask, np.ones((3, 3), np.uint8), dst=mask)
    count, _labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    del _labels
    marks: list[Mark] = []
    for index in range(1, count):
        left, top_, w, h, area = (int(v) for v in stats[index])
        long_side, short_side = max(w, h), max(min(w, h), 1)
        stretched = long_side >= 3 * short_side or area < 0.4 * w * h
        kind = "line" if long_side >= 14 and stretched else "speck"
        marks.append(Mark(left, top_, left + w, top_ + h, kind, area))
    marks.sort(key=lambda mark: (mark.top, mark.left))
    return Detection(
        mask=mask.view(bool),
        marks=tuple(marks[:MAX_LISTED]),
        count=count - 1,
        candidates=candidates,
    )
