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


def _crop_shadow_noise(
    rgb: np.ndarray, grid_offset: tuple[int, int]
) -> tuple[float, float, float, float] | None:
    """Full-res sigma, effective sigma, half/full ratio and smoothness in dark flat blocks.

    sRGB gamma amplifies linear sensor noise in shadows and compresses it in highlights, so
    global flattest-block selection can land in bright smooth areas and miss shadow noise.
    Measuring full and halved residuals on the same dark blocks keeps the ratio faithful."""
    planes = rgb.astype(np.float32)
    height, width = planes.shape[:2]
    luma = planes @ LUMA
    smooth = _box(luma, 2)
    gradient = np.zeros_like(smooth)
    gradient[:, 1:-1] += np.abs(smooth[:, 2:] - smooth[:, :-2])
    gradient[1:-1, :] += np.abs(smooth[2:, :] - smooth[:-2, :])
    clipped = ((rgb <= CLIP_LOW) | (rgb >= CLIP_HIGH)).any(axis=2)
    ox, oy = grid_offset
    dark_blocks: list[tuple[float, int, int]] = []
    for top in range(oy, height - 8 + 1, 8):
        for left in range(ox, width - 8 + 1, 8):
            if clipped[top : top + 8, left : left + 8].any():
                continue
            if float(luma[top : top + 8, left : left + 8].mean()) <= 90.0:
                dark_blocks.append(
                    (float(gradient[top : top + 8, left : left + 8].mean()), top, left)
                )
    if len(dark_blocks) < MIN_FLAT_BLOCKS:
        return None
    dark_blocks.sort()
    keep = dark_blocks[: max(MIN_FLAT_BLOCKS, int(len(dark_blocks) * 0.25))]
    med_grad = float(np.median([b[0] for b in keep]))
    mask = np.zeros((height - 2, width - 2), dtype=bool)
    for _, top, left in keep:
        mask[top : top + 6, left : left + 6] = True
    full_channels = []
    for channel in range(3):
        residual = np.abs(_highpass(planes[..., channel]))[mask]
        kept = residual[residual <= np.quantile(residual, _TRIM)]
        full_channels.append(float(kept.mean()) / (_TRIMMED_MEAN * _KERNEL_NORM))
    full_sigma = float(np.mean(full_channels))

    halved_planes = _halved(rgb).astype(np.float32)
    hh, hw = halved_planes.shape[:2]
    hmask = np.zeros((hh - 2, hw - 2), dtype=bool)
    for _, top, left in keep:
        ht, hl = top // 2, left // 2
        if ht + 2 <= hh - 2 and hl + 2 <= hw - 2:
            hmask[ht : ht + 2, hl : hl + 2] = True
    if int(hmask.sum()) < 8:
        return None
    half_channels = []
    for channel in range(3):
        residual = np.abs(_highpass(halved_planes[..., channel]))[hmask]
        kept = residual[residual <= np.quantile(residual, _TRIM)]
        half_channels.append(float(kept.mean()) / (_TRIMMED_MEAN * _KERNEL_NORM))
    half_sigma = float(np.mean(half_channels))
    ratio = half_sigma / full_sigma if full_sigma > 0.05 else 1.0
    return full_sigma, max(full_sigma, 2.0 * half_sigma), ratio, med_grad


def shadow_noise_reading(
    crops: list[np.ndarray], grid_offsets: list[tuple[int, int]]
) -> list[float] | None:
    """Per-crop effective shadow noise sigma when smooth dark blocks carry pixel-scale noise."""
    if not crops:
        return None
    stats = [
        _crop_shadow_noise(crop, offset) for crop, offset in zip(crops, grid_offsets, strict=True)
    ]
    valid = [s for s in stats if s is not None]
    if len(valid) < max(1, (len(crops) + 1) // 2):
        return None
    med_full = float(np.median([s[0] for s in valid]))
    med_ratio = float(np.median([s[2] for s in valid]))
    med_grad = float(np.median([s[3] for s in valid]))
    # Require calibrated slight-level pixel noise, pixel-scale (non-texture) halving ratio,
    # and genuinely flat shadow blocks.
    if med_full < 3.22 or med_ratio > 0.80 or med_grad > 8.0:
        return None
    return [s[1] if s is not None else 0.0 for s in stats]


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


# Extended scene, quality and domain signals (0.7.0) ---------------------------------------

_BOUNDARIES = (("slight", 0.20), ("clear", 0.45), ("strong", 0.70))


def level_for(severity: float) -> str:
    level = "none"
    for name, threshold in _BOUNDARIES:
        if severity >= threshold:
            level = name
    return level


def _interp_clamped(value: float, knots: list[tuple[float, float]]) -> float:
    return round(
        float(np.clip(np.interp(value, [k[0] for k in knots], [k[1] for k in knots]), 0.0, 1.0)),
        3,
    )


def _away_from_boundary(severity: float, margin: float = 0.04) -> bool:
    return all(abs(severity - threshold) >= margin for _, threshold in _BOUNDARIES)


@dataclass(frozen=True, slots=True)
class BlurReading:
    severity: float
    level: str
    sure: bool
    kind: str  # "none", "defocus", or "motion"
    sharp_crops: int
    blurred_crops: int


def _crop_sharpness_and_anisotropy(
    rgb: np.ndarray, noise_floor: float, *, quadrature: bool = False
) -> tuple[float, float, float] | None:
    """Return ``(sharp_ratio, anisotropy, angle)`` on crops with real coarse edges, else None."""
    from .luma_ops import gaussian

    plane = luma_of(rgb)
    if min(plane.shape) < 24:
        return None
    fine_s = gaussian(plane, 0.65)
    coarse_s = gaussian(plane, 2.5)

    # Both spans are centred on interior pixel (y, x) in [4:-4, 4:-4]: 2 px fine vs 8 px coarse.
    fx = fine_s[4:-4, 5:-3] - fine_s[4:-4, 3:-5]
    fy = fine_s[5:-3, 4:-4] - fine_s[3:-5, 4:-4]
    g_fine = np.hypot(fx, fy)

    cx = coarse_s[4:-4, 8:] - coarse_s[4:-4, :-8]
    cy = coarse_s[8:, 4:-4] - coarse_s[:-8, 4:-4]
    g_coarse = np.hypot(cx, cy)

    p98_coarse = float(np.quantile(g_coarse, 0.985))
    if p98_coarse < 8.0:
        return None
    edge_mask = g_coarse >= max(8.0, float(np.quantile(g_coarse, 0.97)))
    if int(edge_mask.sum()) < 16:
        return None

    floor = max(0.0, noise_floor)
    if quadrature:
        # Independent pixel noise adds to true edge gradients in quadrature (RMS gain ~0.85 for
        # gaussian(0.65) + 2 px central difference), so linear subtraction over-penalises sharp
        # noisy edges.
        fine_edge = np.sqrt(np.maximum(g_fine[edge_mask] ** 2 - (0.85 * floor) ** 2, 0.0))
    else:
        fine_edge = np.maximum(g_fine[edge_mask] - 1.15 * floor, 0.0)
    coarse_edge = g_coarse[edge_mask]
    sharp_ratio = float(np.quantile(fine_edge, 0.85)) / max(
        float(np.quantile(coarse_edge, 0.85)), 1e-3
    )

    # Gradient structure tensor on coarse edges: motion blur wipes gradients along the smear axis
    # while preserving gradients perpendicular to it, yielding high eigenvalue anisotropy when
    # the crop as a whole has diverse coarse orientations on the finer vs coarser scales.
    jxx = float(np.mean(fx[edge_mask] * fx[edge_mask]))
    jyy = float(np.mean(fy[edge_mask] * fy[edge_mask]))
    jxy = float(np.mean(fx[edge_mask] * fy[edge_mask]))
    trace = jxx + jyy
    if trace <= 1e-6:
        return sharp_ratio, 0.0, 0.0
    diff = float(np.hypot(jxx - jyy, 2.0 * jxy))
    # Compare fine orientation concentration to coarse orientation concentration so a crop that
    # genuinely contains only parallel lines is not mistaken for directional motion blur.
    cxx = float(np.mean(cx[edge_mask] * cx[edge_mask]))
    cyy = float(np.mean(cy[edge_mask] * cy[edge_mask]))
    cxy = float(np.mean(cx[edge_mask] * cy[edge_mask]))
    c_trace = max(cxx + cyy, 1e-6)
    c_aniso = float(np.hypot(cxx - cyy, 2.0 * cxy)) / c_trace
    fine_aniso = diff / trace
    excess_aniso = max(0.0, fine_aniso - 0.65 * c_aniso)
    angle = 0.5 * float(np.arctan2(2.0 * jxy, jxx - jyy))
    return sharp_ratio, excess_aniso, angle


def blur_reading(
    crops: list[np.ndarray],
    noise_sigmas: list[float] | None = None,
    *,
    quadrature_noise: list[bool] | None = None,
) -> BlurReading:
    """Read defocus or motion blur across structured crops, guarding deliberate bokeh."""
    measured: list[tuple[float, float, float]] = []
    for idx, crop in enumerate(crops):
        floor = float(noise_sigmas[idx]) if noise_sigmas and idx < len(noise_sigmas) else 0.0
        quad = (
            bool(quadrature_noise[idx])
            if quadrature_noise and idx < len(quadrature_noise)
            else False
        )
        item = _crop_sharpness_and_anisotropy(crop, floor, quadrature=quad)
        if item is not None:
            measured.append(item)
    if not measured:
        return BlurReading(0.0, "none", False, "none", 0, 0)

    ratios = [m[0] for m in measured]
    sharp_crops = sum(1 for r in ratios if r >= 0.52)
    blurred_crops = sum(1 for r in ratios if r < 0.43)
    median_ratio = float(np.median(ratios))

    # Selective focus / portrait bokeh: any tack-sharp crop (>= 0.58) or two sharp crops (>= 0.52)
    # alongside soft crops means the camera was in focus on a subject with shallow depth of field.
    if sharp_crops >= 2 or max(ratios) >= 0.58:
        return BlurReading(0.0, "none", True, "none", sharp_crops, blurred_crops)

    # Sharp step/natural edges sit at >= 0.54; soft defocus ~0.35..0.44; heavy blur <= 0.30.
    blur_raw = max(0.0, 0.54 - median_ratio)
    severity = _interp_clamped(
        blur_raw,
        [(0.0, 0.0), (0.06, 0.20), (0.12, 0.45), (0.20, 0.70), (0.28, 1.0)],
    )
    level = level_for(severity)
    bokeh_ambiguous = sharp_crops == 1 and blurred_crops >= 2
    spread = (
        float(np.percentile(ratios, 75) - np.percentile(ratios, 25)) if len(ratios) >= 2 else 0.0
    )
    sure = (
        _away_from_boundary(severity)
        and not bokeh_ambiguous
        and spread <= 0.24
        and (level == "none" or len(measured) >= 2)
    )
    if level == "none":
        kind = "none"
    else:
        anisos = [m[1] for m in measured if m[0] < 0.45]
        angles = [m[2] for m in measured if m[0] < 0.45]
        mean_vec = (
            float(np.abs(np.mean(np.exp(2j * np.asarray(angles))))) if len(angles) >= 2 else 1.0
        )
        kind = (
            "motion"
            if anisos and float(np.median(anisos)) >= 0.32 and mean_vec >= 0.65
            else "defocus"
        )
    return BlurReading(severity, level, bool(sure), kind, sharp_crops, blurred_crops)


@dataclass(frozen=True, slots=True)
class LowlightReading:
    severity: float
    level: str
    sure: bool
    median_luma: float
    dark_share: float


def lowlight_reading(luma_map: np.ndarray) -> LowlightReading:
    """Detect genuinely underexposed photos without flagging high-contrast night highlights."""
    if luma_map.size == 0:
        return LowlightReading(0.0, "none", False, 128.0, 0.0)
    p10, p50, p90, p98 = (float(v) for v in np.percentile(luma_map, [10, 50, 90, 98]))
    dark_share = float((luma_map < 42.0).mean())
    bright_share = float((luma_map > 205.0).mean())

    if p50 >= 68.0 or p90 >= 195.0:
        return LowlightReading(0.0, "none", True, round(p50, 1), round(dark_share, 3))

    darkness = max(0.0, 68.0 - p50) * (1.0 if p90 < 155.0 else 0.55)
    severity = _interp_clamped(
        darkness,
        [(0.0, 0.0), (10.0, 0.20), (22.0, 0.45), (36.0, 0.70), (50.0, 1.0)],
    )
    level = level_for(severity)
    # High-contrast night / stage scenes with bright lights should not be auto-brightened blindly.
    night_highlights = (p98 >= 225.0 and bright_share >= 0.03) or p90 >= 175.0
    sure = _away_from_boundary(severity) and (level == "none" or not night_highlights)
    return LowlightReading(severity, level, bool(sure), round(p50, 1), round(dark_share, 3))


@dataclass(frozen=True, slots=True)
class HaloReading:
    severity: float
    level: str
    sure: bool
    overshoot: float
    rim_crops: int


def halo_reading(crops: list[np.ndarray], noise_sigmas: list[float] | None = None) -> HaloReading:
    """Measure bright and dark edge-overshoot rims using `dehalo.py`'s plateau model."""
    from .dehalo import CAP, STEP_HIGH, STEP_LOW, STEP_SMOOTHING, WINDOW_RADII
    from .luma_ops import gaussian, local_range, smoothstep

    sigma = 1.5
    window = int(np.ceil(WINDOW_RADII * sigma))
    scores: list[float] = []
    for idx, crop in enumerate(crops):
        if min(crop.shape[:2]) < 32:
            continue
        plane = luma_of(crop) / 255.0
        smooth = gaussian(plane, sigma)
        lowest, highest = local_range(smooth, window)
        step = highest - lowest
        wide_low, wide_high = local_range(gaussian(plane, STEP_SMOOTHING * sigma), window)
        weight = smoothstep(wide_high - wide_low, STEP_LOW, STEP_HIGH)
        edge_mask = weight >= 0.35
        if int(edge_mask.sum()) < 24:
            continue
        cap = CAP * step
        over = np.minimum(np.maximum(plane - highest, 0.0), cap)
        under = np.minimum(np.maximum(lowest - plane, 0.0), cap)
        noise_unit = (
            float(noise_sigmas[idx]) / 255.0 if noise_sigmas and idx < len(noise_sigmas) else 0.0
        )
        rim = np.maximum(weight * (over + under) - max(0.008, 1.9 * noise_unit), 0.0)
        edge_rim = rim[edge_mask]
        edge_step = np.maximum(step[edge_mask], 0.08)
        scores.append(float(np.quantile(edge_rim / edge_step, 0.92)))

    if not scores:
        return HaloReading(0.0, "none", True, 0.0, 0)

    median_score = float(np.median(scores))
    rim_crops = sum(1 for s in scores if s >= 0.045)
    severity = _interp_clamped(
        median_score,
        [(0.0, 0.0), (0.032, 0.20), (0.068, 0.45), (0.115, 0.70), (0.18, 1.0)],
    )
    level = level_for(severity)
    sure = _away_from_boundary(severity) and (
        level == "none" or rim_crops >= max(1, len(scores) // 2)
    )
    return HaloReading(severity, level, bool(sure), round(median_score, 4), rim_crops)


@dataclass(frozen=True, slots=True)
class UpscaleReading:
    severity: float
    level: str
    sure: bool
    recommended_scale: int  # 1, 2, or 4
    reason: str
    already_upscaled: bool
    megapixels: float
    hf_ratio: float


def _high_freq_detail_ratio(
    crops: list[np.ndarray], noise_sigmas: list[float] | None = None
) -> float:
    """High-to-mid spatial-frequency energy ratio at real edges; < 0.14 indicates a prior upscale."""
    ratios: list[float] = []
    for idx, crop in enumerate(crops):
        side = (min(crop.shape[:2]) // 2) * 2
        if side < 64:
            continue
        noise_floor = float(noise_sigmas[idx]) if noise_sigmas and idx < len(noise_sigmas) else 0.0
        if noise_floor >= 4.5:
            continue
        patch = luma_of(crop[:side, :side]).astype(np.float64)
        # Only measure crops containing genuine contrast steps, not 8-bit ramp stairsteps.
        span8 = np.hypot(patch[4:-4, 8:] - patch[4:-4, :-8], patch[8:, 4:-4] - patch[:-8, 4:-4])
        if float(np.quantile(span8, 0.985)) < 14.0:
            continue
        win = np.outer(np.hanning(side), np.hanning(side))
        power = np.abs(np.fft.fftshift(np.fft.fft2((patch - patch.mean()) * win))) ** 2
        half = side // 2
        yy, xx = np.ogrid[:side, :side]
        freq = np.hypot(yy - half, xx - half) / float(half)
        mid = (freq >= 0.06) & (freq < 0.24)
        high = (freq >= 0.30) & (freq <= 0.92)
        mid_sum = float(power[mid].sum())
        if mid_sum > 1e5:
            ratios.append(float(power[high].sum()) / mid_sum)
    return float(np.median(ratios)) if ratios else 0.55


def upscale_reading(
    crops: list[np.ndarray],
    width: int,
    height: int,
    *,
    is_video: bool = False,
    noise_sigmas: list[float] | None = None,
) -> UpscaleReading:
    """Decide whether to keep original size (`1`), double (`2`), or quadruple (`4`)."""
    mp = (float(width) * float(height)) / 1_000_000.0
    long_side = max(width, height)
    short_side = min(width, height)
    hf = _high_freq_detail_ratio(crops, noise_sigmas)
    mean_noise = float(np.median(noise_sigmas)) if noise_sigmas else 0.0
    already_upscaled = hf < 0.14 and mean_noise < 4.5

    if is_video:
        if short_side >= 1440 or long_side >= 2560:
            scale, reason, sev = 1, "high_res", 0.0
        elif already_upscaled and short_side >= 720:
            scale, reason, sev = 1, "already_upscaled", 0.0
        elif short_side <= 576 and long_side <= 1024:
            scale, reason, sev = (
                (2, "already_upscaled_sd", 0.55) if already_upscaled else (4, "sd", 0.80)
            )
        else:
            scale, reason, sev = 2, "hd", 0.55
    else:
        if mp >= 8.0 or long_side >= 3600:
            scale, reason, sev = 1, "high_res", 0.0
        elif already_upscaled and mp >= 2.0:
            scale, reason, sev = 1, "already_upscaled", 0.0
        elif mp < 2.0 and long_side <= 1920:
            scale, reason, sev = (
                (2, "already_upscaled_small", 0.55) if already_upscaled else (4, "small", 0.80)
            )
        else:
            scale, reason, sev = 2, "medium", 0.55

    return UpscaleReading(
        severity=sev,
        level=level_for(sev),
        sure=True,
        recommended_scale=scale,
        reason=reason,
        already_upscaled=bool(already_upscaled),
        megapixels=round(mp, 2),
        hf_ratio=round(hf, 3),
    )


@dataclass(frozen=True, slots=True)
class ContentReading:
    severity: float
    level: str
    sure: bool
    kind: str  # "photo", "illustration", "film", or "old_video"
    subkind: str  # "", "anime", "telecine", "interlaced", "vhs_sd", "old_scan"
    monochrome: bool
    tone: str  # "colour", "bw", or "tinted"
    film_grain: bool


def _monochrome_and_tone(view_rgb: np.ndarray) -> tuple[bool, str]:
    rgb_f = view_rgb.astype(np.float32)
    span = rgb_f.max(axis=2) - rgb_f.min(axis=2)
    p95 = float(np.percentile(span, 95))
    if p95 <= 7.0:
        return True, "bw"
    if p95 <= 26.0:
        # Uniform sepia tint: warm ordering R >= G >= B holds across the whole tonal range
        # without crossing sign between shadows and highlights.
        r_ge_g = float((rgb_f[..., 0] >= rgb_f[..., 1] - 1.5).mean())
        g_ge_b = float((rgb_f[..., 1] >= rgb_f[..., 2] - 1.5).mean())
        active = span > 4.0
        if r_ge_g >= 0.97 and g_ge_b >= 0.97 and int(active.sum()) >= 32:
            rg = rgb_f[..., 0][active] - rgb_f[..., 1][active]
            gb = rgb_f[..., 1][active] - rgb_f[..., 2][active]
            pts = np.stack([rg - rg.mean(), gb - gb.mean()], axis=1)
            cov = (pts.T @ pts) / max(1, len(pts))
            eigvals = np.linalg.eigvalsh(cov)
            total = float(eigvals.sum())
            if total <= 2.5 or float(eigvals[-1]) / total >= 0.98:
                return True, "tinted"
    return False, "colour"


def _halftone_peak_ratio(luma_view: np.ndarray) -> float:
    """Off-axis 2-D FFT spectral peak ratio for print halftone dot screens.

    Compares peaks against their same-radius annular median and local 2-D surround so smooth
    blur/upscale rolloff never inflates the ratio, and requires both non-trivial luma amplitude
    and a 2-D lattice companion peak (90 deg square or 60 deg hexagonal screen) to reject 1-D
    stripes and soft noise floors."""
    h, w = luma_view.shape
    side = min(256, (min(h, w) // 2) * 2)
    if side < 96:
        return 1.0
    y0, x0 = (h - side) // 2, (w - side) // 2
    patch = luma_view[y0 : y0 + side, x0 : x0 + side].astype(np.float64)
    patch = patch - patch.mean()
    window = np.outer(np.hanning(side), np.hanning(side))
    w_sum = max(float(window.sum()), 1.0)
    spec = np.abs(np.fft.fftshift(np.fft.fft2(patch * window)))
    cy, cx = side // 2, side // 2
    yy, xx = np.ogrid[:side, :side]
    radius = np.hypot(yy - cy, xx - cx)
    # Halftone dots sit at mid-to-high spatial frequencies and off the H/V JPEG axes.
    off_axis = (np.abs(yy - cy) >= 5) & (np.abs(xx - cx) >= 5)
    ring = (radius >= side * 0.14) & (radius <= side * 0.44) & off_axis
    if not ring.any():
        return 1.0

    r_int = np.rint(radius).astype(np.int32)
    ann_med = np.full_like(spec, np.inf)
    r_lo = int(np.floor(side * 0.14))
    r_hi = int(np.ceil(side * 0.44))
    for rb in range(r_lo, r_hi + 1):
        band = (np.abs(r_int - rb) <= 2) & off_axis
        if band.any():
            ann_med[r_int == rb] = max(float(np.median(spec[band])), 1e-6)

    ann_map = np.where(ring, spec / ann_med, 0.0)
    work = ann_map.copy()
    best = 1.0
    for _ in range(3):
        py, px = (int(v) for v in np.unravel_index(int(np.argmax(work)), work.shape))
        ann_ratio = float(work[py, px])
        if ann_ratio < 5.0:
            break
        work[max(0, py - 4) : min(side, py + 5), max(0, px - 4) : min(side, px + 5)] = 0.0
        peak_val = float(spec[py, px])
        peak_amp = 2.0 * peak_val / w_sum
        if peak_amp < 2.0:
            continue

        y1, y2 = max(0, py - 10), min(side, py + 11)
        x1, x2 = max(0, px - 10), min(side, px + 11)
        sub = spec[y1:y2, x1:x2]
        sy, sx = np.ogrid[y1:y2, x1:x2]
        hollow = np.maximum(np.abs(sy - py), np.abs(sx - px)) >= 4
        if not hollow.any():
            continue
        local_ratio = peak_val / max(float(np.median(sub[hollow])), 1e-6)

        du, dv = float(py - cy), float(px - cx)
        comp_best = 0.0
        comp_amp = 0.0
        for deg in (90.0, 60.0, -60.0):
            th = np.deg2rad(deg)
            cu = int(round(cy + du * np.cos(th) - dv * np.sin(th)))
            cv = int(round(cx + du * np.sin(th) + dv * np.cos(th)))
            if 3 <= cu < side - 3 and 3 <= cv < side - 3:
                c_ann = float(ann_map[cu - 3 : cu + 4, cv - 3 : cv + 4].max())
                if c_ann > comp_best:
                    comp_best = c_ann
                    comp_amp = 2.0 * float(spec[cu - 3 : cu + 4, cv - 3 : cv + 4].max()) / w_sum
        if comp_amp >= 1.5:
            best = max(best, min(ann_ratio, local_ratio, comp_best))
    return float(best)


def _ink_illustration_score(iluma: np.ndarray, igrad: np.ndarray) -> float:
    """Score B&W/low-chroma ink linework and woodcut engravings (0..1) when hatching breaks flat fills."""
    ih2, iw2 = (iluma.shape[0] // 2) * 2, (iluma.shape[1] // 2) * 2
    ih8, iw8 = (iluma.shape[0] // 8) * 8, (iluma.shape[1] // 8) * 8
    if min(ih2, iw2, ih8, iw8) < 16:
        return 0.0
    sm = iluma[:ih2, :iw2].reshape(ih2 // 2, 2, iw2 // 2, 2).mean(axis=(1, 3))
    g2 = np.hypot(sm[1:, 1:] - sm[1:, :-1], sm[1:, 1:] - sm[:-1, 1:])
    # Independent pixel noise halves in gradient energy under 2x2 averaging; ink strokes stay coherent.
    coherence = float(np.percentile(g2, 95.0)) / max(float(np.percentile(igrad, 95.0)), 1.0)
    g2_e50 = float((g2 >= 50.0).mean())
    g2_99 = float(np.percentile(g2, 99.0))
    blk = iluma[:ih8, :iw8].reshape(ih8 // 8, 8, iw8 // 8, 8)
    rng8 = blk.max(axis=(1, 3)) - blk.min(axis=(1, 3))
    ink100 = float((rng8 >= 100.0).mean())
    p75_rng8 = float(np.percentile(rng8, 75.0))
    if coherence < 0.72 or g2_e50 < 0.14 or g2_99 < 124.0 or ink100 < 0.38 or p75_rng8 < 140.0:
        return 0.0
    return float(
        np.clip(
            0.45 * np.clip((g2_e50 - 0.10) / 0.08, 0.0, 1.0)
            + 0.30 * np.clip((g2_99 - 115.0) / 55.0, 0.0, 1.0)
            + 0.25 * np.clip((ink100 - 0.35) / 0.25, 0.0, 1.0),
            0.0,
            0.95,
        )
    )


def _illustration_score(view_rgb: np.ndarray, crops: list[np.ndarray]) -> float:
    """Score cel-shaded anime, digital illustration, cartoons, prints and vector graphics (0..1)."""
    rgb_f = view_rgb.astype(np.float32)
    h, w = rgb_f.shape[:2]
    if min(h, w) < 48:
        return 0.0
    # 1. Flat fills: exact or <= 1-level steps across all 3 channels simultaneously,
    #    plus 4 x 4 blocks with near-zero internal variance.
    dx = np.abs(rgb_f[:, 1:, :] - rgb_f[:, :-1, :]).max(axis=2)
    dy = np.abs(rgb_f[1:, :, :] - rgb_f[:-1, :, :]).max(axis=2)
    flat_step_share = 0.5 * (float((dx <= 1.0).mean()) + float((dy <= 1.0).mean()))

    h4, w4 = (h // 4) * 4, (w // 4) * 4
    luma = luma_of(view_rgb[:h4, :w4])
    block_std = luma.reshape(h4 // 4, 4, w4 // 4, 4).std(axis=(1, 3))
    flat_block_share = float((block_std <= 0.65).mean())

    # 2. Crisp ink / cel step boundaries on the interior (skip 4% scan/frame borders).
    mh = h4 // 25 if min(h4, w4) >= 64 else 0
    mw = w4 // 25 if min(h4, w4) >= 64 else 0
    iluma = luma[mh : h4 - mh, mw : w4 - mw] if (mh > 0 and mw > 0) else luma
    igrad = np.hypot(iluma[1:, 1:] - iluma[1:, :-1], iluma[1:, 1:] - iluma[:-1, 1:])
    p995_grad = float(np.percentile(igrad, 99.5))

    # 3. Compact palette: 5-bit RGB has only ~32 diagonal bins for B&W/monochrome scans,
    #    which gives a false 1.0 on continuous-tone B&W photos; check 5-bit luma instead.
    mono, _tone = _monochrome_and_tone(view_rgb)
    cspread = float(np.std(rgb_f[..., 0] - rgb_f[..., 1]) + np.std(rgb_f[..., 1] - rgb_f[..., 2]))
    low_chroma = mono or cspread < 16.0
    if low_chroma:
        luma_bins = (np.clip(np.rint(luma), 0, 255).astype(np.int32) >> 3).ravel()
        counts = np.bincount(luma_bins, minlength=32)
        top_luma_share = float(np.sort(counts)[-4:].sum()) / float(luma_bins.size)
        palette_term = float(np.clip((top_luma_share - 0.50) / 0.22, 0.0, 1.0))
    else:
        quant = (
            ((view_rgb[..., 0].astype(np.int32) >> 3) << 10)
            | ((view_rgb[..., 1].astype(np.int32) >> 3) << 5)
            | (view_rgb[..., 2].astype(np.int32) >> 3)
        )
        counts = np.bincount(quant.ravel(), minlength=32768)
        top32_share = float(np.sort(counts)[-32:].sum()) / float(quant.size)
        palette_term = float(np.clip((top32_share - 0.55) / 0.30, 0.0, 1.0))

    # Also verify fine pixel noise in flat blocks of full-res crops is very low (no sensor grain).
    crop_flat_shares = []
    for crop in crops[:5]:
        ch, cw = (crop.shape[0] // 4) * 4, (crop.shape[1] // 4) * 4
        if min(ch, cw) >= 32:
            cl = luma_of(crop[:ch, :cw])
            cs = cl.reshape(ch // 4, 4, cw // 4, 4).std(axis=(1, 3))
            crop_flat_shares.append(float((cs <= 0.75).mean()))
    native_flat = float(np.median(crop_flat_shares)) if crop_flat_shares else flat_block_share

    flat_score = 0.0
    if p995_grad >= 48.0 and native_flat >= 0.22:
        flat_score = (
            0.38 * float(np.clip((native_flat - 0.20) / 0.35, 0.0, 1.0))
            + 0.27 * float(np.clip((flat_step_share - 0.32) / 0.35, 0.0, 1.0))
            + 0.20 * palette_term
            + 0.15 * float(np.clip((p995_grad - 55.0) / 70.0, 0.0, 1.0))
        )
        # Smooth continuous-tone studio/bokeh photos lack both crisp ink edges and compact tones.
        if palette_term < 0.15 and p995_grad < 105.0:
            flat_score *= 0.55

    ink_score = _ink_illustration_score(iluma, igrad) if low_chroma else 0.0
    return float(np.clip(max(flat_score, ink_score), 0.0, 1.0))


def _film_grain_signature(
    crops: list[np.ndarray],
    noise_readings: list[NoiseReading] | None,
    jpeg_steps: list[float] | None,
    iso: int | None,
) -> tuple[bool, float]:
    """Detect organic spatially correlated midtone film grain vs i.i.d. digital sensor noise."""
    if iso is not None and iso >= 1000:
        return False, 0.0
    if not crops:
        return False, 0.0
    readings = noise_readings or [noise_sigma(c) for c in crops]
    mean_sigmas = [r.mean_sigma for r in readings]
    tex_ratios = [r.texture_ratio for r in readings if r.mean_sigma >= 1.8]
    if not tex_ratios:
        return False, 0.0
    med_sigma = float(np.median(mean_sigmas))
    med_tex = float(np.median(tex_ratios))
    med_jpeg = float(np.median(jpeg_steps)) if jpeg_steps else 0.0
    if med_sigma < 2.2 or med_jpeg >= 1.45:
        return False, 0.0
    # White pixel noise sits around texture_ratio 0.42..0.60. Spatially correlated film dye-cloud
    # or silver-halide grain (clumps 1.5-3 px across) cancels partially in the 1 px Laplacian and
    # peaks at half resolution (texture_ratio ~0.64..2.85), while moving RGB luminance together.
    if not 0.64 <= med_tex <= 2.85:
        return False, 0.0

    luma_over_chroma: list[float] = []
    midtone_bias: list[float] = []
    for crop in crops[:6]:
        rgb_f = crop.astype(np.float32)
        luma = rgb_f @ LUMA
        chroma = rgb_f[..., 0] - rgb_f[..., 2]
        hp_y = np.abs(_highpass(luma))
        hp_c = np.abs(_highpass(chroma)) * 0.5
        inner_y = luma[1:-1, 1:-1]
        grad = np.zeros_like(inner_y)
        grad[:, 1:-1] += np.abs(inner_y[:, 2:] - inner_y[:, :-2])
        grad[1:-1, :] += np.abs(inner_y[2:, :] - inner_y[:-2, :])
        flat = grad <= max(6.0, float(np.quantile(grad, 0.35)))
        if int(flat.sum()) >= 64:
            luma_over_chroma.append(
                float(np.median(hp_y[flat])) / max(float(np.median(hp_c[flat])), 0.25)
            )
        mid = flat & (inner_y >= 65.0) & (inner_y <= 185.0)
        dark = flat & (inner_y >= 10.0) & (inner_y < 52.0)
        if int(mid.sum()) >= 32 and int(dark.sum()) >= 32:
            midtone_bias.append(
                float(np.median(hp_y[mid])) / max(float(np.median(hp_y[dark])), 0.25)
            )

    loc_ratio = float(np.median(luma_over_chroma)) if luma_over_chroma else 1.0
    # Digital white RGB noise has hp_y / (0.5 * hp_{R-B}) ~= 0.92; monochrome/dye-coupled film
    # grain has correlated RGB luminance movement with ratio >= 1.25.
    if loc_ratio < 1.22:
        return False, 0.0
    if midtone_bias and float(np.median(midtone_bias)) < 1.02:
        return False, 0.0

    strength = float(
        np.clip(
            0.55 * np.clip((med_sigma - 2.0) / 6.0, 0.0, 1.0)
            + 0.45 * np.clip((loc_ratio - 1.20) / 0.80, 0.0, 1.0),
            0.48,
            0.92,
        )
    )
    return True, round(strength, 3)


def _chroma_bleed_ratio(view_rgb: np.ndarray) -> float:
    """Horizontal chroma sharpness relative to luma sharpness; VHS/composite tape is < 0.42."""
    rgb_f = view_rgb.astype(np.float32)
    luma = rgb_f @ LUMA
    cr = rgb_f[..., 0] - luma
    cb = rgb_f[..., 2] - luma
    ly = np.abs(luma[:, 2:] - luma[:, :-2])
    cy = 0.5 * (np.abs(cr[:, 2:] - cr[:, :-2]) + np.abs(cb[:, 2:] - cb[:, :-2]))
    active = ly >= max(8.0, float(np.percentile(ly, 90)))
    if int(active.sum()) < 24:
        return 1.0
    return float(np.median(cy[active])) / max(float(np.median(ly[active])), 1e-3)


def content_reading(
    view_rgb: np.ndarray,
    crops: list[np.ndarray],
    *,
    is_video: bool = False,
    iso: int | None = None,
    jpeg_steps: list[float] | None = None,
    noise_readings: list[NoiseReading] | None = None,
    scan_kind: str = "",
    fps: float = 0.0,
    width: int = 0,
    height: int = 0,
) -> ContentReading:
    """Guess `Content` (`photo`, `illustration`, `film`, `old_video`) and monochrome/scan traits."""
    monochrome, tone = _monochrome_and_tone(view_rgb)
    film_grain, grain_score = _film_grain_signature(crops, noise_readings, jpeg_steps, iso)
    illus = 0.0 if iso else _illustration_score(view_rgb, crops)

    short_side = min(width or view_rgb.shape[1], height or view_rgb.shape[0])
    long_side = max(width or view_rgb.shape[1], height or view_rgb.shape[0])
    med_jpeg = float(np.median(jpeg_steps)) if jpeg_steps else 0.0
    med_noise = float(np.median([r.mean_sigma for r in noise_readings])) if noise_readings else 0.0

    # 1. Video scan & tape/broadcast signals take top priority when unambiguous.
    if is_video and scan_kind == "interlaced":
        return ContentReading(
            0.85, "strong", True, "old_video", "interlaced", monochrome, tone, False
        )
    if is_video and scan_kind == "film":
        return ContentReading(
            0.85, "strong", True, "film", "telecine", monochrome, tone, film_grain
        )

    halftone = not is_video and _halftone_peak_ratio(luma_of(view_rgb)) >= 15.0

    # 2. Cel / digital illustration / anime (skip B&W halftone dot screens, whose dot contrast
    #    otherwise looks like ink hatching to `_ink_illustration_score`).
    if illus >= 0.56 and not halftone:
        sev = round(float(np.clip(0.45 + 0.55 * (illus - 0.56) / 0.34, 0.48, 0.95)), 3)
        return ContentReading(
            sev, level_for(sev), True, "illustration", "anime", monochrome, tone, False
        )

    # 3. Old SD video (VHS / DV / early web/broadcast SD with chroma bleed or macroblocking).
    if is_video and short_side <= 576 and long_side <= 864:
        bleed = _chroma_bleed_ratio(view_rgb)
        if (not monochrome and bleed < 0.38) or med_jpeg >= 1.35 or med_noise >= 4.5:
            return ContentReading(
                0.72, "strong", True, "old_video", "vhs_sd", monochrome, tone, False
            )

    # 4. Film scan / 8 mm / 16 mm / 35 mm still or clip.
    film_fps = is_video and any(abs(fps - r) <= 0.15 for r in (16.0, 18.0, 23.976, 24.0))
    if not halftone and (film_grain or (film_fps and med_noise >= 2.6 and med_jpeg < 1.2)):
        sev = max(grain_score, 0.62 if film_fps else 0.56)
        return ContentReading(
            round(sev, 3), level_for(sev), True, "film", "grain", monochrome, tone, True
        )

    # 5. Halftone print scan on photos: keep `photo` upscaler while surfacing `old_scan` note.
    if halftone:
        return ContentReading(0.0, "none", True, "photo", "old_scan", monochrome, tone, False)

    sure = illus < 0.42
    return ContentReading(0.0, "none", bool(sure), "photo", "", monochrome, tone, False)


@dataclass(frozen=True, slots=True)
class TextReading:
    severity: float
    level: str
    sure: bool
    line_count: int
    source: str  # "dbnet" or "strokes"


def text_stroke_reading(view_rgb: np.ndarray) -> TextReading:
    """Conservative zero-model stroke-band detector for clear high-contrast lettering."""
    luma = luma_of(view_rgb)
    h, w = luma.shape
    if min(h, w) < 80:
        return TextReading(0.0, "none", True, 0, "strokes")
    # Horizontal stroke transitions: dense alternating + / - horizontal edges within narrow rows
    # against a locally bimodal background (dark ink on light ground or light text on dark UI).
    dx = luma[:, 1:] - luma[:, :-1]
    pos = dx >= 38.0
    neg = dx <= -38.0
    # Count rows where rapid + and - stroke edges alternate closely across a horizontal band.
    band_h = max(8, min(24, h // 24))
    band_w = max(24, min(96, w // 8))
    lines = 0
    for top in range(0, h - band_h + 1, band_h):
        row_pos = pos[top : top + band_h, :]
        row_neg = neg[top : top + band_h, :]
        for left in range(0, w - 1 - band_w + 1, band_w // 2):
            p_cnt = int(row_pos[:, left : left + band_w].sum())
            n_cnt = int(row_neg[:, left : left + band_w].sum())
            area = float(band_h * band_w)
            if p_cnt / area < 0.075 or n_cnt / area < 0.075:
                continue
            balance = min(p_cnt, n_cnt) / max(p_cnt, n_cnt)
            if balance < 0.72:
                continue
            patch = luma[top : top + band_h, left : left + band_w]
            # Bimodal ink/ground check: middle quartile gap is wide while extreme deciles are crisp,
            # and vertical stroke variance is much lower than horizontal stroke alternation.
            p10, p25, p75, p90 = (float(v) for v in np.percentile(patch, [10, 25, 75, 90]))
            dy_mean = float(np.abs(patch[1:, :] - patch[:-1, :]).mean())
            dx_mean = float(np.abs(patch[:, 1:] - patch[:, :-1]).mean())
            if p90 - p10 >= 115.0 and (p75 - p25) >= 55.0 and dx_mean >= 1.35 * max(dy_mean, 1.0):
                lines += 1
    if lines >= 3:
        sev = _interp_clamped(float(lines), [(2.0, 0.45), (5.0, 0.72), (10.0, 0.92)])
        return TextReading(sev, level_for(sev), True, lines, "strokes")
    return TextReading(0.0, "none", True, 0, "strokes")


@dataclass(frozen=True, slots=True)
class FlickerReading:
    severity: float
    level: str
    sure: bool
    step_log: float


def flicker_reading(small_lumas: list[np.ndarray]) -> FlickerReading:
    """Measure frame-to-frame brightness oscillation on static blocks within a video shot."""
    if len(small_lumas) < 5:
        return FlickerReading(0.0, "none", False, 0.0)
    gains: list[float] = []
    for prev, curr in zip(small_lumas, small_lumas[1:], strict=False):
        if prev.shape != curr.shape:
            break
        prev_m = float(prev.mean()) + 1.0
        curr_m = float(curr.mean()) + 1.0
        comp = curr * (prev_m / curr_m)
        # Scene cut: stop at shot boundary.
        if float(np.abs(prev - comp).mean()) > 22.0:
            break
        valid = (prev > 16.0) & (prev < 240.0) & (curr > 16.0) & (curr < 240.0)
        static = valid & (np.abs(prev - comp) < 5.0)
        if int(static.sum()) < max(32, prev.size // 10):
            continue
        gains.append(float(np.median(np.log(curr[static] + 1.0) - np.log(prev[static] + 1.0))))

    if len(gains) < 4:
        return FlickerReading(0.0, "none", True, 0.0)
    # True flicker alternates sign frame-to-frame rather than drifting smoothly during a fade.
    diffs = np.asarray(gains, dtype=np.float64)
    alternating = [
        0.5 * (abs(diffs[i]) + abs(diffs[i + 1]))
        for i in range(len(diffs) - 1)
        if diffs[i] * diffs[i + 1] < 0
    ]
    osc = float(np.median(alternating)) if len(alternating) >= max(2, len(diffs) // 3) else 0.0
    severity = _interp_clamped(
        osc,
        [(0.0, 0.0), (0.009, 0.20), (0.017, 0.45), (0.030, 0.70), (0.050, 1.0)],
    )
    level = level_for(severity)
    return FlickerReading(severity, level, _away_from_boundary(severity), round(osc, 4))
