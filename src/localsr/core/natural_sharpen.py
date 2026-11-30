"""Natural sharpen: bring back the crispness a photo or a video frame lost to a soft lens, a
small sensor or a light resize, without halos and without lifting the noise.

Unsharp masking on the luma plane (the colour is left alone, see `luma_ops`) with two guards:

* The noise guard. The detail layer (luma minus its Gaussian blur) is cored by the picture's own
  noise level (`luma_ops.noise_sigma`, one figure for the whole picture so a video does not
  flicker): detail weaker than `CORE_SIGMAS` noise deviations is not boosted, and the rest is
  reduced by that amount, so grain and sensor noise stay as they were.
* The halo guard. The sharpened luma may not leave the range of the original luma within
  `GUARD_RADIUS` pixels, widened by `OVERSHOOT` of that range. A sharpened edge becomes steeper,
  but it does not get the bright and dark rim that plain unsharp masking draws beside it.

``amount`` is the weight of the detail layer; the step's strength (0 to 1) blends the result with
the input afterwards, so the strength of a photo or a frame follows one rule for every fix.
The detail's radius follows the picture's size (`default_radius`) unless the caller gives one.
The reach of a pixel is a few radii, so a crop with `reach(radius)` pixels of margin gives the
same pixels as the whole picture, except for the noise figure, which belongs to the whole
picture (callers that need the equality pass it as ``noise``).
"""

from __future__ import annotations

import math

import numpy as np

from .luma_ops import LUMA_WEIGHTS, gaussian, local_range, luma, noise_sigma, with_luma

# Detail weaker than this many noise deviations is left as it is.
CORE_SIGMAS = 2.0
# The halo guard's window, and how far past the original range the result may go (a share of it).
# The window follows the radius: a wider detail layer belongs to a softer edge, which the result
# may restore over a wider band.
GUARD_RADII = 1.5
MIN_GUARD = 2
OVERSHOOT = 0.05
# Weight of the detail layer at strength 1.
DEFAULT_AMOUNT = 2.0

MIN_RADIUS = 0.4
MAX_RADIUS = 6.0


def default_radius(width: int, height: int) -> float:
    """The radius of the detail layer: the blur of a lens and a sensor is about a pixel up to
    full HD and grows with the number of pixels across the picture."""
    return float(min(MAX_RADIUS, max(1.0, max(width, height) / 3500.0)))


def reach(radius: float) -> int:
    """How many pixels around a pixel decide its result."""
    return int(math.ceil(3.0 * radius)) + max(MIN_GUARD, int(round(GUARD_RADII * radius))) + 2


def natural_sharpen(
    rgb: np.ndarray,
    *,
    radius: float | None = None,
    amount: float = DEFAULT_AMOUNT,
    noise: float | None = None,
    weights: tuple[float, float, float] = LUMA_WEIGHTS,
) -> np.ndarray:
    """``rgb`` (height x width x 3, 0..1) sharpened; ``noise`` is the picture's noise level when
    the caller knows it (see `luma_ops.noise_sigma`)."""
    pixels = np.asarray(rgb, dtype=np.float32)
    height, width = pixels.shape[:2]
    sigma = float(
        np.clip(default_radius(width, height) if radius is None else radius, MIN_RADIUS, MAX_RADIUS)
    )
    plane = luma(pixels, weights)
    detail = plane - gaussian(plane, sigma)
    level = noise_sigma(plane) if noise is None else float(noise)
    core = np.float32(CORE_SIGMAS * level)
    cored = np.sign(detail) * np.maximum(np.abs(detail) - core, 0.0)
    sharpened = plane + np.float32(amount) * cored
    lowest, highest = local_range(plane, max(MIN_GUARD, int(round(GUARD_RADII * sigma))))
    room = np.float32(OVERSHOOT) * (highest - lowest)
    guarded = np.clip(sharpened, lowest - room, highest + room)
    return with_luma(pixels, guarded, original_luma=plane)
