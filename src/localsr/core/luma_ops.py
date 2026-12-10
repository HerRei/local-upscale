"""Shared pieces of the model-less sharpening steps (lens blur, natural sharpen, dehalo).

All three work on the picture's brightness and leave its colour alone: the change made to the
luma is added to the three channels, limited to keep all channels in range. Pictures here are
height x width x 3 float arrays with values 0..1; callers with a channel-first tensor use
`chw_to_hwc` and `hwc_to_chw`.
"""

from __future__ import annotations

import cv2
import numpy as np
import torch

# Rec. 709 luma weights; they sum to 1, which `with_luma` relies on.
LUMA_WEIGHTS = (0.2126, 0.7152, 0.0722)


def luma(rgb: np.ndarray, weights: tuple[float, float, float] = LUMA_WEIGHTS) -> np.ndarray:
    """The luma plane (height x width, float32) of a height x width x 3 picture."""
    pixels = np.asarray(rgb, dtype=np.float32)
    return (
        pixels[..., 0] * np.float32(weights[0])
        + pixels[..., 1] * np.float32(weights[1])
        + pixels[..., 2] * np.float32(weights[2])
    )


def with_luma(
    rgb: np.ndarray, new_luma: np.ndarray, *, original_luma: np.ndarray | None = None
) -> np.ndarray:
    """``rgb`` with the change from its own luma to ``new_luma`` added to every channel."""
    pixels = np.asarray(rgb, dtype=np.float32)
    delta = new_luma - (luma(pixels) if original_luma is None else original_luma)
    lowest = np.minimum(np.minimum(pixels[..., 0], pixels[..., 1]), pixels[..., 2])
    highest = np.maximum(np.maximum(pixels[..., 0], pixels[..., 1]), pixels[..., 2])
    delta = np.clip(delta, -lowest, 1.0 - highest)
    return pixels + delta[..., None]


def gaussian_radius(sigma: float) -> int:
    """OpenCV's automatic float32 Gaussian kernel radius."""
    return (round(sigma * 8.0 + 1.0) | 1) // 2


def gaussian(plane: np.ndarray, sigma: float) -> np.ndarray:
    """A Gaussian blur of a plane; the picture edge is mirrored."""
    if sigma <= 0:
        return plane.copy()
    size = 2 * gaussian_radius(sigma) + 1
    return cv2.GaussianBlur(plane, (size, size), sigma, sigma, borderType=cv2.BORDER_REFLECT)


def local_range(plane: np.ndarray, radius: int) -> tuple[np.ndarray, np.ndarray]:
    """The lowest and the highest value within a square of ``radius`` pixels around every pixel
    (a square window keeps the filter's time independent of the radius)."""
    size = 2 * max(1, int(radius)) + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (size, size))
    lowest = cv2.erode(plane, kernel, borderType=cv2.BORDER_REFLECT)
    highest = cv2.dilate(plane, kernel, borderType=cv2.BORDER_REFLECT)
    return lowest, highest


def smoothstep(values: np.ndarray, low: float, high: float) -> np.ndarray:
    """0 below ``low``, 1 above ``high`` and a smooth ramp between."""
    span = max(high - low, 1e-9)
    ramp = np.clip((values - low) / span, 0.0, 1.0)
    return ramp * ramp * (3.0 - 2.0 * ramp)


def noise_sigma(plane: np.ndarray) -> float:
    """The picture's noise level (standard deviation, in 0..1 units), from the median response
    of a Laplacian-difference mask that a step edge or a smooth gradient does not excite.

    The median makes the figure follow the flat parts of the picture, so texture and edges lift
    it little. It is a figure for the whole picture, which keeps it steady from one video frame
    to the next.
    """
    mask = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], dtype=np.float32)
    response = cv2.filter2D(plane, cv2.CV_32F, mask, borderType=cv2.BORDER_REFLECT)
    # The mask's response to white noise has a standard deviation of 6 sigma.
    return float(1.4826 * np.median(np.abs(response)) / 6.0)


def chw_to_hwc(tensor: torch.Tensor) -> np.ndarray:
    """A channel-first tensor as a height x width x 3 float32 array (one channel is repeated)."""
    array = tensor.detach().cpu().float().numpy()
    if array.shape[0] == 1:
        array = np.repeat(array, 3, axis=0)
    return np.ascontiguousarray(array[:3].transpose(1, 2, 0))


def hwc_to_chw(array: np.ndarray) -> torch.Tensor:
    """A height x width x 3 float array as a channel-first float32 tensor."""
    return torch.from_numpy(np.ascontiguousarray(array.transpose(2, 0, 1), dtype=np.float32))
