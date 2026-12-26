"""How a developed camera RAW photo maps back to the camera's own colours.

LocalSR develops a RAW photo with LibRaw: black level removed, the camera's white balance
applied, a 3 x 3 matrix to linear sRGB, a brightening scale chosen by LibRaw's automatic
brightness, then the BT.709 curve (LibRaw's default gamma 2.222 / 4.5). The restoration
steps work on that picture. To save the result as a Linear DNG that a RAW editor can keep
editing, this module recovers the pieces of that development that a DNG needs:

- ``P``, the 3 x 3 matrix that turns the camera's linear values (black level removed,
  before white balance) into linear sRGB, white balance included;
- ``k``, LibRaw's brightening scale, which is part of the picture's brightness;
- the camera's own white balance and colour matrix, where LibRaw knows them.

They are measured on the photo itself: LibRaw develops it again, once as linear sRGB and
once as the camera's raw RGB, and the two are fitted. The fit does not depend on how LibRaw
reaches its numbers, so it holds for every camera LibRaw reads (about 1e-5 of the range).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# Keep these with ``_develop_raw``: the curve and the white balance the pictures are made with.
_GAMMA_POWER = 1.0 / 2.222
_GAMMA_SLOPE = 4.5
_TOE = 0.018
_LINEAR = {"gamma": (1, 1), "no_auto_bright": True}
# About this many pixels are enough to fit nine numbers.
_SAMPLE_PIXELS = 50_000
_MIN_SAMPLES = 2000
# The camera's own matrix is used when it agrees with the fitted one this closely.
_MATRIX_TOLERANCE = 0.02

# sRGB primaries, D65: linear sRGB to CIE XYZ.
_SRGB_TO_XYZ = np.array(
    [
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ]
)
# CIE XYZ of the D65 white at Y = 1.
_D65_WHITE_XYZ = _SRGB_TO_XYZ @ np.ones(3)


def decode_gamma(encoded: np.ndarray) -> np.ndarray:
    """Linear 0..1 from the encoded picture: the inverse of LibRaw's default curve (BT.709)."""
    encoded = np.clip(encoded, 0.0, 1.0)
    power = np.power((encoded + 0.099) / 1.099, 1.0 / _GAMMA_POWER)
    return np.where(encoded <= _GAMMA_SLOPE * _TOE, encoded / _GAMMA_SLOPE, power)


def decode_gamma_table() -> np.ndarray:
    """``decode_gamma`` of every 16-bit code, as float32, for ``np.take``."""
    return decode_gamma(np.arange(65536, dtype=np.float64) / 65535.0).astype(np.float32)


class RawColourError(ValueError):
    """The photo's colour cannot be measured; the message says why, as a sentence."""


@dataclass(frozen=True)
class RawColour:
    """What a Linear DNG needs to know about the RAW photo that was developed."""

    # Linear sRGB = ``to_srgb`` @ camera values. White balance and the camera's matrix are in it.
    to_srgb: np.ndarray
    # LibRaw's brightening scale: the picture is the BT.709 curve of ``scale * linear``.
    exposure_scale: float
    # XYZ (D65) to the camera's values in the DNG data's units, and the camera's white balance
    # as a neutral (the camera's response to a white scene, green = 1).
    color_matrix: np.ndarray
    as_shot_neutral: tuple[float, float, float]
    # Whether ``color_matrix`` is the camera's own (so a RAW editor may use its own profile
    # for the model) or the picture's colours with the white balance folded in.
    camera_matrix: bool
    # The camera maker's default crop inside the developed photo, as (left, top, width,
    # height), and the size of the developed photo it refers to; None when LibRaw has none.
    default_crop: tuple[int, int, int, int] | None = None
    developed_size: tuple[int, int] = (0, 0)

    @property
    def camera_from_srgb(self) -> np.ndarray:
        """Camera values (white balance undone) from linear sRGB."""
        return np.linalg.inv(self.to_srgb)


def _develop(raw, **options):
    import rawpy

    return raw.postprocess(
        output_bps=16,
        output_color=options.pop("output_color", rawpy.ColorSpace.sRGB),
        **options,
    )


def _samples(rgb: np.ndarray) -> np.ndarray:
    step = max(1, round(math.sqrt(rgb.shape[0] * rgb.shape[1] / _SAMPLE_PIXELS)))
    return np.ascontiguousarray(rgb[::step, ::step]).reshape(-1, 3)


def _default_crop(raw, path: str | Path) -> tuple[int, int, int, int] | None:
    """The maker's default crop inside the developed photo, or None.

    LibRaw develops the whole visible area, which for some cameras is a few pixels larger than
    the crop the maker and RAW editors use. Its crop is given in the sensor's coordinates, so the
    developed photo's own margin comes off the origin. A DNG source's crop is not read this
    way (its active area and crop disagree with that rule on the one sample tried), and a photo
    LibRaw turns (portrait shots) is not cropped either.
    """
    from localsr.core.image_formats import is_raw_input

    sizes = raw.sizes
    if sizes.crop_width <= 0 or sizes.crop_height <= 0 or sizes.flip != 0:
        return None
    if str(path).lower().endswith(".dng") or not is_raw_input(path):
        return None
    left = sizes.crop_left_margin - sizes.left_margin
    top = sizes.crop_top_margin - sizes.top_margin
    width, height = sizes.crop_width, sizes.crop_height
    if left < 0 or top < 0 or left + width > sizes.width or top + height > sizes.height:
        return None
    if (left, top, width, height) == (0, 0, sizes.width, sizes.height):
        return None
    return left, top, width, height


def _camera_matrix(raw, to_srgb: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """The camera's own XYZ-to-camera matrix and white balance, when LibRaw has them and they
    agree with the fitted ``to_srgb``; the matrix is scaled so green is 1 for a D65 white."""
    if raw.num_colors != 3:
        return None
    matrix = np.asarray(raw.rgb_xyz_matrix, dtype=np.float64)[:3]
    balance = np.asarray(raw.camera_whitebalance, dtype=np.float64)[:3]
    if not np.all(np.isfinite(matrix)) or not np.any(matrix) or np.any(balance <= 0):
        return None
    camera_to_srgb = _libraw_camera_to_srgb(matrix)
    if camera_to_srgb is None:
        return None
    balanced = camera_to_srgb @ np.diag(balance / balance[1])
    if np.max(np.abs(balanced - to_srgb)) > _MATRIX_TOLERANCE:
        return None
    response = matrix @ _D65_WHITE_XYZ
    if response[1] <= 0:
        return None
    return matrix / response[1], balance / balance[1]


def _libraw_camera_to_srgb(matrix: np.ndarray) -> np.ndarray | None:
    """LibRaw's camera-to-sRGB matrix for an XYZ-to-camera ``matrix``: rows normalised so a
    D65 white is equal in all three channels, then inverted."""
    product = matrix @ _SRGB_TO_XYZ
    sums = product.sum(axis=1, keepdims=True)
    if np.any(np.abs(sums) < 1e-9):
        return None
    product = product / sums
    if abs(np.linalg.det(product)) < 1e-9:
        return None
    return np.linalg.inv(product)


def measure_raw_colour(path: str | Path) -> RawColour:
    """Measure how LocalSR's development of the RAW photo at ``path`` maps to camera values.

    Raises :class:`RawColourError` when the photo has too few usable pixels to measure
    (an all-black or all-white frame).
    """
    import rawpy

    with rawpy.imread(str(path)) as raw:
        if raw.num_colors != 3:
            raise RawColourError("Linear DNG output requires a three-colour RGB RAW photo.")
        # The matrix: half-size renders bin four photosites into one pixel with no demosaicing,
        # so the camera's values and linear sRGB differ by exactly a matrix. A demosaiced pair
        # does not (the interpolation sees different values), and fits worse.
        srgb = _samples(_develop(raw, half_size=True, use_camera_wb=True, **_LINEAR))
        camera = _samples(
            _develop(
                raw,
                half_size=True,
                use_camera_wb=False,
                user_wb=[1, 1, 1, 1],
                output_color=rawpy.ColorSpace.raw,
                **_LINEAR,
            )
        )
        srgb = srgb.astype(np.float64) / 65535.0
        camera = camera.astype(np.float64) / 65535.0
        usable = (
            (srgb.max(axis=1) < 0.95)
            & (srgb.min(axis=1) > 0.004)
            & (camera.max(axis=1) < 0.98)
            & (camera.min(axis=1) > 0.001)
        )
        if int(usable.sum()) < _MIN_SAMPLES:
            raise RawColourError(
                "This photo has too few mid-tone pixels to measure its colours for DNG output."
            )
        fitted, *_ = np.linalg.lstsq(camera[usable], srgb[usable], rcond=None)
        to_srgb = fitted.T
        # The brightening scale, from the picture itself (full size: LibRaw chooses it from the
        # histogram of the whole developed photo) against the same photo developed linearly.
        picture = _samples(_develop(raw, use_camera_wb=True)).astype(np.float64) / 65535.0
        linear = _samples(_develop(raw, use_camera_wb=True, **_LINEAR)).astype(np.float64) / 65535.0
        scaled = (linear.max(axis=1) < 0.95) & (linear.min(axis=1) > 0.004)
        scaled &= picture.max(axis=1) < 0.98
        if int(scaled.sum()) < _MIN_SAMPLES:
            raise RawColourError(
                "This photo has too few mid-tone pixels to measure its colours for DNG output."
            )
        scale = float(
            np.median(
                decode_gamma(picture[scaled]).ravel() / np.maximum(linear[scaled].ravel(), 1e-6)
            )
        )
        if not np.all(np.isfinite(to_srgb)) or abs(np.linalg.det(to_srgb)) < 1e-6 or scale <= 0:
            raise RawColourError("The colours of this photo could not be measured for DNG output.")

        known = _camera_matrix(raw, to_srgb)
        white_response = np.linalg.inv(to_srgb) @ np.ones(3)
        if known is not None:
            color_matrix, balance = known
            neutral = 1.0 / balance
            camera_matrix = True
        else:
            # The picture's own colours: camera values -> XYZ with the white balance folded in,
            # so a white scene is the neutral and reads as D65.
            color_matrix = np.linalg.inv(_SRGB_TO_XYZ @ to_srgb)
            neutral = white_response
            camera_matrix = False
        crop = _default_crop(raw, path)
        developed = (int(raw.sizes.width), int(raw.sizes.height))
    return RawColour(
        to_srgb=to_srgb,
        exposure_scale=scale,
        color_matrix=color_matrix,
        as_shot_neutral=(float(neutral[0]), float(neutral[1]), float(neutral[2])),
        camera_matrix=camera_matrix,
        default_crop=crop,
        developed_size=developed,
    )
