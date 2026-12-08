"""Seeded film grain for the model-less ``grain`` step, for photos and for video frames.

A photo gets one grain pattern, fixed by its seed. A video frame gets its own: the generator is
seeded by the seed and the frame's number, so no two frames share a pattern (a pattern that
stays put reads as dirt on the screen) while every frame has the same strength and the same
statistics (white or, with a size above 1, softened noise rescaled to the same standard
deviation). The same pixels, parameters, seed and frame number always give the same result.
"""

from __future__ import annotations

from functools import lru_cache

import cv2
import numpy as np
import torch

# Standard deviation of the grain at strength 100, in units of the full 0..1 range.
MAX_GRAIN_SIGMA = 0.1
# Grain is drawn a band of rows at a time, so an upscaled photo never needs a second
# full-size noise buffer next to its pixels.
_BAND_ROWS = 256
# Soft grain (size above 1) is white noise blurred with a Gaussian of `sigma = (size - 1) / 2`,
# so it grows smoothly from the one-value-per-pixel grain of size 1, and rescaled to unit
# standard deviation. The noise is drawn this many sigmas beyond each edge, as wide as the
# blur kernel reaches, so the edges have the statistics of the middle.
_BLUR_RADIUS_FACTOR = 4.0


def _generator(seed: int, frame: int | None) -> np.random.Generator:
    # `None` keeps a photo's pattern exactly what it was before video grain existed.
    return np.random.default_rng(seed if frame is None else [seed, frame])


@lru_cache(maxsize=16)
def _soft_norm(size: float) -> float:
    """1 / standard deviation of unit white noise after the size-``size`` blur."""
    sigma = _blur_sigma(size)
    # The kernel cv2.GaussianBlur picks for float images when it is given no size.
    kernel = cv2.getGaussianKernel(int(round(sigma * 8 + 1)) | 1, sigma)
    return float(1.0 / np.sum(kernel**2))


def _blur_sigma(size: float) -> float:
    return (size - 1.0) / 2.0


def _noise(
    generator: np.random.Generator, height: int, width: int, channels: int, size: float
) -> np.ndarray:
    """Unit-variance grain, (channels, height, width) float32."""
    if size <= 1.0:
        return generator.standard_normal((channels, height, width), dtype=np.float32)
    sigma = _blur_sigma(size)
    margin = int(np.ceil(_BLUR_RADIUS_FACTOR * sigma))
    white = generator.standard_normal(
        (channels, height + 2 * margin, width + 2 * margin), dtype=np.float32
    )
    norm = np.float32(_soft_norm(size))
    out = np.empty((channels, height, width), dtype=np.float32)
    for index in range(channels):
        blurred = cv2.GaussianBlur(white[index], (0, 0), sigma, borderType=cv2.BORDER_REFLECT)
        out[index] = blurred[margin : margin + height, margin : margin + width] * norm
    return out


def _add_soft_grain(
    grained: torch.Tensor,
    generator: np.random.Generator,
    sigma: float,
    size: float,
    colour: bool,
) -> None:
    """Add size > 1 grain in row bands, keeping the same RNG stream and blur result as ``_noise``."""
    channels, height, width = grained.shape
    blur_sigma = _blur_sigma(size)
    margin = int(np.ceil(_BLUR_RADIUS_FACTOR * blur_sigma))
    norm = np.float32(_soft_norm(size))
    padded_width = width + 2 * margin
    noise_channels = channels if colour else 1
    for index in range(noise_channels):
        target = grained[index : index + 1] if colour else grained
        overlap: np.ndarray | None = None
        for top in range(0, height, _BAND_ROWS):
            rows = min(_BAND_ROWS, height - top)
            if overlap is None:
                white_band = generator.standard_normal(
                    (rows + 2 * margin, padded_width), dtype=np.float32
                )
            else:
                fresh = generator.standard_normal((rows, padded_width), dtype=np.float32)
                white_band = np.concatenate((overlap, fresh), axis=0)
            overlap = white_band[rows:].copy()
            blurred = cv2.GaussianBlur(
                white_band, (0, 0), blur_sigma, borderType=cv2.BORDER_REFLECT
            )
            cropped = np.ascontiguousarray(
                blurred[margin : margin + rows, margin : margin + width] * norm
            )
            noise = torch.from_numpy(cropped)
            band = target[:, top : top + rows, :]
            band.add_(noise.mul_(sigma)).clamp_(0.0, 1.0)


def add_grain(
    pixels: torch.Tensor,
    *,
    strength: int,
    seed: int,
    size: float = 1.0,
    colour: bool = False,
    frame: int | None = None,
) -> torch.Tensor:
    """Return ``pixels`` (C, H, W, values 0..1) with Gaussian grain.

    The same pixels, parameters, seed and frame give the same result on every run; strength 0
    returns an unchanged copy. ``pixels`` itself is not modified. Mono grain (the default) adds
    the same value to every channel; colour grain draws each channel on its own. ``frame`` is
    a video frame's number: each number has its own pattern.
    """
    grained = pixels.detach().to(dtype=torch.float32, copy=True)
    if strength <= 0:
        return grained
    sigma = MAX_GRAIN_SIGMA * strength / 100.0
    generator = _generator(seed, frame)
    channels, height, width = grained.shape
    if size > 1.0:
        _add_soft_grain(grained, generator, sigma, size, colour)
        return grained
    if frame is not None:
        noise_channels = channels if colour else 1
        for index in range(noise_channels):
            target = grained[index : index + 1] if colour else grained
            for top in range(0, height, _BAND_ROWS):
                rows = min(_BAND_ROWS, height - top)
                noise = torch.from_numpy(generator.standard_normal((rows, width), dtype=np.float32))
                band = target[:, top : top + rows, :]
                band.add_(noise.mul_(sigma)).clamp_(0.0, 1.0)
        return grained
    for top in range(0, height, _BAND_ROWS):
        rows = min(_BAND_ROWS, height - top)
        shape = (channels, rows, width) if colour else (rows, width)
        noise = torch.from_numpy(generator.standard_normal(shape, dtype=np.float32))
        band = grained[:, top : top + rows, :]
        band.add_(noise.mul_(sigma)).clamp_(0.0, 1.0)
    return grained


def add_grain_to_frame(
    rgb: np.ndarray,
    *,
    strength: int,
    seed: int,
    frame: int,
    size: float = 1.0,
    colour: bool = False,
) -> np.ndarray:
    """A video frame (H, W, 3; uint8, uint16 or float32 0..1) with the grain of frame ``frame``.

    The result has the input's dtype; 8 and 16 bit values are rounded, so the grain also acts as
    dither. Strength 0 returns the frame itself.
    """
    if strength <= 0:
        return rgb
    height, width, channels = rgb.shape
    top = {np.dtype(np.uint8): 255.0, np.dtype(np.uint16): 65535.0}.get(rgb.dtype, 1.0)
    noise = _noise(_generator(seed, frame), height, width, channels if colour else 1, size)
    noise *= np.float32(MAX_GRAIN_SIGMA * strength / 100.0 * top)
    grained = rgb.astype(np.float32)
    grained += noise.transpose(1, 2, 0)
    np.clip(grained, 0.0, top, out=grained)
    if rgb.dtype == np.float32:
        return grained
    return np.rint(grained).astype(rgb.dtype)
