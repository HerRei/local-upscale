"""Dehalo: take the bright and dark rims off the edges of a photo or a video frame.

A halo is the thin line of overshoot beside a strong edge that an over-sharpened source, an
edge-enhancing codec or a GAN upscaler leaves: the pixels next to a step are brighter than the
bright side of the step, or darker than the dark side. This is LocalSR's own implementation of
the usual classical idea (compare the picture with a smoothed copy of itself, and pull back only
the part that sticks out of the range the smoothed copy allows next to a strong edge), written
from the published descriptions of DeHalo_alpha and FineDehalo; it contains no code of either.

On the luma plane (the colour is left alone, see `luma_ops`):

1. ``smooth`` is the luma blurred with a Gaussian of ``radius`` pixels. A rim a pixel or two wide
   barely moves it, a step edge keeps its two plateaus.
2. ``lowest`` and ``highest`` are the smallest and largest value of ``smooth`` within a window of
   about 2.5 radii. Beside a step they are the two plateaus; a halo, being narrow, is not in them.
3. ``overshoot`` is how far the luma is above ``highest`` and ``undershoot`` how far below
   ``lowest``. Both are 0 on every pixel that lies between the plateaus.
4. The edge weight is a smooth step of the same range taken on a copy smoothed one and a half
   times as wide: a halo needs a real step beside it, and a step survives that much smoothing
   better than a thin bright line on a flat ground does, so the line is left as it is, and so is texture away
   from strong edges.
5. Each overshoot is capped at a quarter of the step beside it (a rim is a fraction of the step;
   anything larger is a real feature that merely sticks out) and taken off.

`dehalo` returns the cleaned picture; a strength below 1 is the caller's blend with the
input. The reach is a few radii, so a crop that includes `reach(radius)` pixels of margin gives
the same pixels as the whole picture.
"""

from __future__ import annotations

import math

import numpy as np

from .luma_ops import (
    LUMA_WEIGHTS,
    gaussian,
    gaussian_radius,
    local_range,
    luma,
    smoothstep,
    with_luma,
)

# The window the plateaus are taken from, in radii of the smoothing.
WINDOW_RADII = 2.5
# A step in the widely smoothed luma counts from `STEP_LOW` and is complete at `STEP_HIGH`
# (0..1 units), and the copy it is read on is `STEP_SMOOTHING` times as smooth as the first.
STEP_LOW = 0.06
STEP_HIGH = 0.16
STEP_SMOOTHING = 1.5
# The most of the step beside it that one pass takes off a pixel.
CAP = 0.25

MIN_RADIUS = 0.5
MAX_RADIUS = 6.0


def default_radius(scale: float = 1.0) -> float:
    """The halo width to look for, in pixels of the picture it is looked for in. A rim comes from
    the sharpening of a source or from an upscaler, and is about as wide as the source's pixels
    were: 1.5 px at the picture's own size and in proportion to how many times it was enlarged
    (measured on sharpened sources enlarged four times: 3 to 4 px found most of what 1.5 px
    did not)."""
    return float(min(MAX_RADIUS, max(1.5, 0.85 * scale)))


def reach(radius: float) -> int:
    """How many pixels around a pixel decide its result."""
    return gaussian_radius(STEP_SMOOTHING * radius) + int(math.ceil(WINDOW_RADII * radius))


def dehalo(
    rgb: np.ndarray,
    *,
    radius: float | None = None,
    scale: float = 1.0,
    weights: tuple[float, float, float] = LUMA_WEIGHTS,
) -> np.ndarray:
    """``rgb`` (height x width x 3, 0..1) with the halos taken off; ``scale`` is how many times
    the picture was enlarged, when it was (it sets the default radius)."""
    pixels = np.asarray(rgb, dtype=np.float32)
    sigma = float(
        np.clip(default_radius(scale) if radius is None else radius, MIN_RADIUS, MAX_RADIUS)
    )
    plane = luma(pixels, weights)
    smooth = gaussian(plane, sigma)
    window = int(math.ceil(WINDOW_RADII * sigma))
    lowest, highest = local_range(smooth, window)
    step = highest - lowest
    wide_low, wide_high = local_range(gaussian(plane, STEP_SMOOTHING * sigma), window)
    weight = smoothstep(wide_high - wide_low, STEP_LOW, STEP_HIGH)
    cap = CAP * step
    over = np.minimum(np.maximum(plane - highest, 0.0), cap)
    under = np.minimum(np.maximum(lowest - plane, 0.0), cap)
    cleaned = plane - weight * over + weight * under
    return with_luma(pixels, cleaned, original_luma=plane)
