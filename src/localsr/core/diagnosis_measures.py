"""The pixel measures of the photo check (candidate R) and where its crops go.

Pure array code, no files: `diagnosis.py` decodes the photo and calls these.

- **Where to look** (`place_crops`): a 3 x 3 grid of square crops at the photo's own pixels.
  Each crop starts at the centre of its cell and moves, within the cell, only when the
  centre is clipped (more than `CLIPPED_SHARE` of its pixels at the ends of the range) or flat
  (its brightness varies by less than `FLAT_STD` at the scale of 8 px), to the nearest place
  that is neither.
- **JPEG** (`grid_steps`): the brightness step across each 8-pixel block boundary against the
  steps just beside it, per phase of the 8-pixel grid, so a cropped or turned JPEG whose grid
  does not start at 0 is still found. The phase is chosen once for all crops together.
- **Noise** (`noise_sigma`): the residual of a 3 x 3 high-pass filter that removes flat areas
  and straight ramps, in the flattest tenth of the crop's 8 x 8 blocks (aligned to the JPEG
  grid, so no block edge is counted as noise), as a robust mean absolute deviation, per
  channel, at full size and at half size (camera noise is smoother than one pixel).
  The half-size reading over the full-size one is `texture_ratio`: about 0.5 for noise that
  changes from pixel to pixel, near 1 or above for texture, which keeps its detail when halved.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# A crop is clipped when more than this share of its pixels is within 2 levels of black or
# white, and flat when its brightness, averaged over 8 x 8 px, varies by less than this.
CLIPPED_SHARE = 0.25
FLAT_STD = 1.0
CLIP_LOW, CLIP_HIGH = 2, 253
# The reduced copy that decides where crops go: one value per 8 x 8 px.
MAP_FACTOR = 8
# Candidate places per cell: every quarter crop.
PLACE_STEP_DIVISOR = 4

# The high-pass filter: zero on flat areas and straight ramps. For white noise of standard
# deviation sigma its output has standard deviation 6 sigma (the root of the sum of squares).
_KERNEL_NORM = 6.0
# The residual is read as the mean of its absolute values below their 90th percentile (edges
# and specks left out). For |N(0, 1)| that trimmed mean is 2 (phi(0) - phi(1.6449)) / 0.9.
# A median would do the same, but on 8-bit pictures the filter's output is whole numbers and
# the median moves in steps of a quarter level; on camera noise, which is smoother than white
# noise, those steps hid most of it (PolyU pairs: AUROC 0.86 with the median, 0.92 trimmed).
_TRIM = 0.9
_TRIMMED_MEAN = 0.6573469
# The share of 8 x 8 blocks, flattest first, the noise is read from; at least this many.
FLAT_BLOCK_SHARE = 0.10
MIN_FLAT_BLOCKS = 4
LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)


@dataclass(frozen=True, slots=True)
class Crop:
    """A square place, in the coordinates of the photo as shown (orientation applied)."""

    x: int
    y: int
    size: int


def cell_order(count: int) -> list[int]:
    """Which of the nine cells (row-major) to use when fewer than nine crops are asked for:
    the centre, then the middles of the sides, then the corners."""
    order = [4, 1, 3, 5, 7, 0, 2, 6, 8]
    return sorted(order[: max(1, min(9, count))])


def _window_sums(values: np.ndarray, size: int) -> np.ndarray:
    """Sum of every size x size window of a 2-D array (top-left index), via an integral image."""
    padded = np.zeros((values.shape[0] + 1, values.shape[1] + 1), dtype=np.float64)
    padded[1:, 1:] = np.cumsum(np.cumsum(values, axis=0, dtype=np.float64), axis=1)
    return (
        padded[size:, size:]
        - padded[:-size, size:]
        - padded[size:, :-size]
        + padded[:-size, :-size]
    )


def place_crops(
    luma_map: np.ndarray,
    clipped_map: np.ndarray,
    width: int,
    height: int,
    *,
    crop: int = 224,
    count: int = 9,
) -> list[Crop]:
    """The crops of the 3 x 3 grid, moved off flat and clipped areas.

    ``luma_map`` and ``clipped_map`` are the photo reduced by `MAP_FACTOR` (mean brightness,
    and the share of clipped pixels, 0..1), in the orientation the photo is shown in.
    Identical places (a photo too small for nine different crops) are given once.
    """
    size = min(crop, width, height)
    factor = MAP_FACTOR
    window = max(1, round(size / factor))
    map_h, map_w = luma_map.shape
    window = min(window, map_h, map_w)
    luma = luma_map.astype(np.float64)
    n = float(window * window)
    sums = _window_sums(luma, window)
    squares = _window_sums(luma * luma, window)
    std = np.sqrt(np.maximum(squares / n - (sums / n) ** 2, 0.0))
    clipped = _window_sums(clipped_map.astype(np.float64), window) / n

    def scores(x: int, y: int) -> tuple[float, float]:
        mx = min(max(0, round(x / factor)), std.shape[1] - 1)
        my = min(max(0, round(y / factor)), std.shape[0] - 1)
        return float(clipped[my, mx]), float(std[my, mx])

    places: list[Crop] = []
    step = max(1, size // PLACE_STEP_DIVISOR)
    for cell in cell_order(count):
        row, column = divmod(cell, 3)
        left, right = column * width // 3, (column + 1) * width // 3
        top, bottom = row * height // 3, (row + 1) * height // 3
        centre_x, centre_y = (left + right) / 2, (top + bottom) / 2
        # Every place whose crop stays inside the cell, or the centred one if none does.
        xs = _positions(left, right, size, width, step)
        ys = _positions(top, bottom, size, height, step)
        candidates = []
        for y in ys:
            for x in xs:
                share, spread = scores(x, y)
                distance = (x + size / 2 - centre_x) ** 2 + (y + size / 2 - centre_y) ** 2
                usable = share <= CLIPPED_SHARE and spread >= FLAT_STD
                # Usable first and nearest the centre; else least clipped, most varied.
                key = (0, distance, 0.0, 0.0) if usable else (1, share, -spread, distance)
                candidates.append((key, y, x))
        _, y, x = min(candidates)
        place = Crop(int(x), int(y), size)
        if place not in places:
            places.append(place)
    return places


def _positions(start: int, end: int, size: int, limit: int, step: int) -> list[int]:
    """Left (or top) edges for a crop of ``size`` inside [start, end), else the centred one."""
    if end - start >= size:
        positions = list(range(start, end - size + 1, step))
        if positions[-1] != end - size:
            positions.append(end - size)
        return positions
    centred = round((start + end) / 2 - size / 2)
    return [min(max(0, centred), limit - size)]


# The grid ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GridProfile:
    """Per phase of the 8 px grid (0..7): the mean step across that boundary column (or row)
    minus the mean of the steps beside it, horizontal and vertical, in levels of 0..255."""

    horizontal: np.ndarray  # shape (8,)
    vertical: np.ndarray  # shape (8,)


def luma_of(rgb: np.ndarray) -> np.ndarray:
    """Brightness (Rec. 601 weights, as JPEG uses) of an 8-bit RGB crop, as float32."""
    return rgb.astype(np.float32) @ LUMA


def _axis_excess(steps: np.ndarray, start: int) -> np.ndarray:
    """``steps``: |difference| between neighbouring columns, rows x (columns - 1). Column j is
    the step between photo columns start + j and start + j + 1; it sits on a boundary of
    phase p when (start + j + 1) % 8 == p."""
    columns = steps.mean(axis=0, dtype=np.float64)
    excess = np.zeros(8, dtype=np.float64)
    for phase in range(8):
        j = np.arange(columns.size)
        on = j[((start + j + 1) % 8 == phase) & (j >= 1) & (j <= columns.size - 2)]
        if on.size:
            beside = (columns[on - 1] + columns[on + 1]) / 2.0
            excess[phase] = float(np.mean(columns[on] - beside))
    return excess


def grid_profile(luma: np.ndarray, x: int, y: int) -> GridProfile:
    """The step excess of one crop for each grid phase; ``x``, ``y`` are its place in the photo."""
    horizontal = np.abs(np.diff(luma, axis=1))
    vertical = np.abs(np.diff(luma, axis=0)).T
    return GridProfile(_axis_excess(horizontal, x), _axis_excess(vertical, y))


def grid_phase(profiles: list[GridProfile]) -> tuple[int, int]:
    """The grid phase (horizontal, vertical) with the largest step excess over all crops."""
    horizontal = np.sum([p.horizontal for p in profiles], axis=0)
    vertical = np.sum([p.vertical for p in profiles], axis=0)
    return int(np.argmax(horizontal)), int(np.argmax(vertical))


def grid_step(profile: GridProfile, phase: tuple[int, int]) -> float:
    """How much brighter-or-darker the steps on the grid are than those beside them, in levels:
    the mean of the horizontal and vertical excess at the chosen phase."""
    return float((profile.horizontal[phase[0]] + profile.vertical[phase[1]]) / 2.0)


# Noise ------------------------------------------------------------------------------------


def _highpass(plane: np.ndarray) -> np.ndarray:
    """[[1,-2,1],[-2,4,-2],[1,-2,1]] over the inside of a plane: output (h - 2, w - 2)."""
    p = plane
    return (
        p[:-2, :-2]
        - 2 * p[:-2, 1:-1]
        + p[:-2, 2:]
        - 2 * p[1:-1, :-2]
        + 4 * p[1:-1, 1:-1]
        - 2 * p[1:-1, 2:]
        + p[2:, :-2]
        - 2 * p[2:, 1:-1]
        + p[2:, 2:]
    )


def _box(plane: np.ndarray, radius: int) -> np.ndarray:
    """Mean over a (2 radius + 1) square, edges repeated, same shape."""
    size = 2 * radius + 1
    padded = np.pad(plane, radius, mode="edge")
    return _window_sums(padded, size) / float(size * size)


@dataclass(frozen=True, slots=True)
class NoiseReading:
    sigma: tuple[float, float, float]  # per channel R, G, B, in levels of 0..255
    texture_ratio: float  # the same measure on the crop halved, over sigma; about 0.5 for noise

    @property
    def mean_sigma(self) -> float:
        return float(np.mean(self.sigma))


def _flat_block_sigma(
    rgb: np.ndarray, offset: tuple[int, int], block: int
) -> tuple[float, float, float]:
    """Sigma per channel from the flattest blocks."""
    planes = rgb.astype(np.float32)
    height, width = planes.shape[:2]
    luma = planes @ LUMA
    smooth = _box(luma, 2)
    gradient = np.zeros_like(smooth)
    gradient[:, 1:-1] += np.abs(smooth[:, 2:] - smooth[:, :-2])
    gradient[1:-1, :] += np.abs(smooth[2:, :] - smooth[:-2, :])
    clipped = ((rgb <= CLIP_LOW) | (rgb >= CLIP_HIGH)).any(axis=2)
    ox, oy = offset
    blocks = []
    for top in range(oy, height - block + 1, block):
        for left in range(ox, width - block + 1, block):
            if clipped[top : top + block, left : left + block].any():
                continue
            structure = float(gradient[top : top + block, left : left + block].mean())
            blocks.append((structure, top, left))
    if not blocks:
        return (0.0, 0.0, 0.0)
    blocks.sort()
    keep = blocks[: max(MIN_FLAT_BLOCKS, int(len(blocks) * FLAT_BLOCK_SHARE))]
    # Inside each block only: the filter's 3 x 3 support never crosses a block edge.
    mask = np.zeros((height - 2, width - 2), dtype=bool)
    for _, top, left in keep:
        mask[top : top + block - 2, left : left + block - 2] = True
    sigma = []
    for channel in range(3):
        residual = np.abs(_highpass(planes[..., channel]))[mask]
        kept = residual[residual <= np.quantile(residual, _TRIM)]
        sigma.append(float(kept.mean()) / (_TRIMMED_MEAN * _KERNEL_NORM))
    return (sigma[0], sigma[1], sigma[2])


def _halved(rgb: np.ndarray) -> np.ndarray:
    """The crop at half size: each 2 x 2 square averaged."""
    height, width = rgb.shape[:2]
    quads = rgb[: height // 2 * 2, : width // 2 * 2].astype(np.float32)
    return np.rint(quads.reshape(height // 2, 2, width // 2, 2, 3).mean(axis=(1, 3))).astype(
        np.uint8
    )


def noise_sigma(rgb: np.ndarray, grid_offset: tuple[int, int] = (0, 0)) -> NoiseReading:
    """Noise of an 8-bit RGB crop. ``grid_offset`` is where the first whole 8 x 8 JPEG block
    starts inside the crop (0..7, horizontal and vertical).

    Read at full size and at half size; per channel the larger of the two counts, the half-size
    one doubled (halving divides white noise by two). White noise reads the same at both sizes;
    camera noise, which demosaicing and the camera's own processing make smoother than one
    pixel, shows mainly at half size."""
    full = _flat_block_sigma(rgb, grid_offset, 8)
    half = _flat_block_sigma(_halved(rgb), (0, 0), 8)
    sigma = tuple(max(f, 2.0 * h) for f, h in zip(full, half, strict=True))
    full_mean = float(np.mean(full))
    ratio = float(np.mean(half)) / full_mean if full_mean > 0.05 else 1.0
    return NoiseReading((sigma[0], sigma[1], sigma[2]), ratio)


# Orientation ------------------------------------------------------------------------------


def oriented_size(width: int, height: int, orientation: int) -> tuple[int, int]:
    """The size of a stored picture once its EXIF orientation is applied."""
    return (height, width) if orientation in (5, 6, 7, 8) else (width, height)


def stored_box(
    box: tuple[int, int, int, int], width: int, height: int, orientation: int
) -> tuple[int, int, int, int]:
    """The stored-pixel box (left, top, right, bottom) that shows as ``box`` once the EXIF
    ``orientation`` is applied. ``width``, ``height``: the stored size."""
    left, top, right, bottom = box

    def back(x: float, y: float) -> tuple[float, float]:
        if orientation == 2:
            return width - x, y
        if orientation == 3:
            return width - x, height - y
        if orientation == 4:
            return x, height - y
        if orientation == 5:
            return y, x
        if orientation == 6:
            return y, height - x
        if orientation == 7:
            return width - y, height - x
        if orientation == 8:
            return width - y, x
        return x, y

    corners = [back(left, top), back(right, bottom)]
    xs = sorted(c[0] for c in corners)
    ys = sorted(c[1] for c in corners)
    return int(xs[0]), int(ys[0]), int(xs[1]), int(ys[1])
