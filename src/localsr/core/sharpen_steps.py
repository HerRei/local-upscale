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

import io
import struct
from collections.abc import Mapping
from typing import Any

import cv2
import numpy as np
import torch
from PIL import ImageCms

from .dehalo import dehalo
from .luma_ops import LUMA_WEIGHTS, chw_to_hwc, hwc_to_chw, luma, noise_sigma
from .natural_sharpen import DEFAULT_AMOUNT, natural_sharpen
from .steps import parameter_for

SHARPENING_STEPS = ("dehalo", "sharpen")

# Weight of the newest frame in a video's noise figure.
NOISE_SMOOTHING = 0.15


def _linear_curve(curve: bytes) -> bool:
    if curve[:4] == b"curv":
        count = struct.unpack_from(">I", curve, 8)[0]
        return count == 0 or (count == 1 and struct.unpack_from(">H", curve, 12)[0] == 256)
    if curve[:4] == b"para":
        function, gamma = struct.unpack_from(">H2xi", curve, 8)
        return function == 0 and gamma == 65536
    return False


def photo_luma_weights(profile: bytes | None) -> tuple[float, float, float]:
    """Use native luminance for linear matrix RGB profiles retained by 16-bit loading."""
    if not profile:
        return LUMA_WEIGHTS
    try:
        count = struct.unpack_from(">I", profile, 128)[0]
        tags = {
            name: profile[offset : offset + length]
            for name, offset, length in struct.iter_unpack(">4sII", profile[132 : 132 + 12 * count])
            if name in (b"rTRC", b"gTRC", b"bTRC")
        }
        if not all(_linear_curve(tags[name]) for name in (b"rTRC", b"gTRC", b"bTRC")):
            return LUMA_WEIGHTS
        cms = ImageCms.getOpenProfile(io.BytesIO(profile)).profile
        if not cms.is_matrix_shaper or cms.xcolor_space.strip() != "RGB":
            return LUMA_WEIGHTS
        matrix = np.column_stack([cms.red_colorant[0], cms.green_colorant[0], cms.blue_colorant[0]])
        adaptation = cms.chromatic_adaptation
        if adaptation is not None:
            # Matrix colorants are stored in the D50 profile connection space.
            matrix = np.linalg.solve(adaptation[0], matrix)
        native_luminance = matrix[1]
        total = native_luminance.sum()
        if total > 0 and (native_luminance >= 0).all() and np.isfinite(total):
            red, green, blue = native_luminance / total
            return float(red), float(green), float(blue)
    except (
        ImageCms.PyCMSError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        struct.error,
        np.linalg.LinAlgError,
    ):
        pass
    return LUMA_WEIGHTS


def _extend_visible(
    rgb: np.ndarray, alpha: np.ndarray | None
) -> tuple[np.ndarray, np.ndarray | None]:
    if alpha is None:
        return rgb, None
    hidden = alpha <= 0
    if not hidden.any() or hidden.all():
        return rgb, None
    _, labels = cv2.distanceTransformWithLabels(
        hidden.astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_5, labelType=cv2.DIST_LABEL_PIXEL
    )
    extended = rgb.copy()
    extended[hidden] = rgb[~hidden][labels[hidden] - 1]
    return extended, hidden


def photo_noise(
    tensor: torch.Tensor, alpha: np.ndarray | None, weights: tuple[float, float, float]
) -> float:
    rgb, _ = _extend_visible(chw_to_hwc(tensor), alpha)
    return noise_sigma(luma(rgb, weights))


def _apply_skip_mask(result: np.ndarray, original: np.ndarray, skip_mask: np.ndarray) -> np.ndarray:
    """Leave pixels where ``skip_mask`` (height x width, 0..1) is 1 at ``original``, blended
    linearly across its soft edge."""
    keep = np.asarray(skip_mask, dtype=np.float32)
    if keep.ndim != 2:
        raise ValueError("skip_mask must be a 2D array.")
    if keep.size == 0 or not keep.any():
        return result
    height, width = original.shape[:2]
    if keep.shape != (height, width):
        keep = cv2.resize(keep, (width, height), interpolation=cv2.INTER_LINEAR)
    keep = np.clip(keep, 0.0, 1.0)[..., None]
    diff = original - result
    diff *= keep
    result += diff
    np.copyto(result, original, where=keep >= 1.0)
    return result


def run_on_tensor(
    step_id: str,
    tensor: torch.Tensor,
    scale: float = 1.0,
    *,
    radius: float | None = None,
    noise: float | None = None,
    alpha: np.ndarray | None = None,
    weights: tuple[float, float, float] = LUMA_WEIGHTS,
    skip_mask: np.ndarray | None = None,
) -> torch.Tensor:
    """The whole effect of the step on a channel-first picture (0..1, one or three channels);
    ``scale`` is how many times the job enlarged the picture. Pixels where ``skip_mask`` (2D,
    0..1) is 1 stay untouched, fading into the step's result across its soft edge."""
    original = chw_to_hwc(tensor)
    rgb, hidden = _extend_visible(original, alpha)
    if step_id == "dehalo":
        result = dehalo(rgb, scale=scale, weights=weights)
    elif step_id == "sharpen":
        result = natural_sharpen(rgb, radius=radius, noise=noise, weights=weights)
    else:
        raise ValueError(f"{step_id!r} is not a sharpening step.")
    if hidden is not None:
        np.copyto(result, original, where=hidden[..., None])
    if skip_mask is not None:
        result = _apply_skip_mask(result, original, skip_mask)
    picture = hwc_to_chw(result)
    return picture[:1] if tensor.shape[0] == 1 else picture


class FrameFilter:
    """One step applied to the frames of a video, in order."""

    def __init__(self, step_id: str, params: Mapping[str, Any], scale: float = 1.0) -> None:
        if step_id not in SHARPENING_STEPS:
            raise ValueError(f"{step_id!r} is not a sharpening step.")
        self.step_id = step_id
        self.scale = float(scale)
        self.strength = float(params.get("strength", parameter_for(step_id, "strength").default))
        self._noise: float | None = None
        self._previous_scene: np.ndarray | None = None

    def _noise_level(self, rgb: np.ndarray) -> float:
        plane = luma(rgb)
        scene = cv2.resize(plane, (32, 32), interpolation=cv2.INTER_AREA)
        if self._previous_scene is not None and np.mean(np.abs(scene - self._previous_scene)) > 0.2:
            self._noise = None
        self._previous_scene = scene
        measured = noise_sigma(plane)
        if self._noise is None:
            self._noise = measured
        else:
            self._noise += NOISE_SMOOTHING * (measured - self._noise)
        return self._noise

    def __call__(self, frame: np.ndarray) -> np.ndarray:
        """``frame`` (height x width x 3, uint8 or float 0..1) with the step applied."""
        if frame.dtype != np.uint8 and not np.issubdtype(frame.dtype, np.floating):
            raise ValueError("Sharpening requires an SDR uint8 or float frame.")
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
