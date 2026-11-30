"""The model-less sharpening steps (`sharpen`, `dehalo`) as the photo and video runners call them.

A photo's step is one call on its tensor. A video's step is one `FrameFilter` per job, called
for every frame in order; it keeps what must not jump from frame to frame (the noise figure of
`sharpen`) as a slowly moving average, so a still scene gives the same pixels in every frame.

Both steps run after the main model, on the picture at its final size. A step's strength is the
caller's blend with its input (the photo runner blends every step stage that declares
`strength`, `FrameFilter` blends a video frame itself), so the functions here always compute the
whole effect.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np
import torch

from .dehalo import dehalo
from .luma_ops import chw_to_hwc, hwc_to_chw, luma, noise_sigma
from .natural_sharpen import DEFAULT_AMOUNT, natural_sharpen

SHARPENING_STEPS = ("dehalo", "sharpen")

# Weight of the newest frame in a video's noise figure.
NOISE_SMOOTHING = 0.15


def run_on_tensor(step_id: str, tensor: torch.Tensor, scale: float = 1.0) -> torch.Tensor:
    """The whole effect of the step on a channel-first picture (0..1, one or three channels);
    ``scale`` is how many times the job enlarged the picture."""
    rgb = chw_to_hwc(tensor)
    if step_id == "dehalo":
        result = dehalo(rgb, scale=scale)
    elif step_id == "sharpen":
        result = natural_sharpen(rgb, amount=DEFAULT_AMOUNT)
    else:
        raise ValueError(f"{step_id!r} is not a sharpening step.")
    picture = hwc_to_chw(result)
    return picture[:1] if tensor.shape[0] == 1 else picture


class FrameFilter:
    """One step applied to the frames of a video, in order."""

    def __init__(self, step_id: str, params: Mapping[str, Any], scale: float = 1.0) -> None:
        if step_id not in SHARPENING_STEPS:
            raise ValueError(f"{step_id!r} is not a sharpening step.")
        self.step_id = step_id
        self.scale = float(scale)
        self.strength = float(params.get("strength", 1.0))
        self._noise: float | None = None

    def _noise_level(self, rgb: np.ndarray) -> float:
        measured = noise_sigma(luma(rgb))
        if self._noise is None:
            self._noise = measured
        else:
            self._noise += NOISE_SMOOTHING * (measured - self._noise)
        return self._noise

    def __call__(self, frame: np.ndarray) -> np.ndarray:
        """``frame`` (height x width x 3, uint8 or float 0..1) with the step applied."""
        if self.strength <= 0:
            return frame
        integer = frame.dtype == np.uint8
        rgb = frame.astype(np.float32) / 255.0 if integer else frame.astype(np.float32)
        if self.step_id == "dehalo":
            result = dehalo(rgb, scale=self.scale)
        else:
            result = natural_sharpen(rgb, amount=DEFAULT_AMOUNT, noise=self._noise_level(rgb))
        if self.strength < 1.0:
            result = rgb + np.float32(self.strength) * (result - rgb)
        if integer:
            return np.clip(np.rint(result * 255.0), 0, 255).astype(np.uint8)
        return np.clip(result, 0.0, 1.0)
