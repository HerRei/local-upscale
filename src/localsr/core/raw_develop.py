"""Read a camera RAW file as a normalised mosaic, and develop linear camera data to sRGB.

The two halves of the RAW-domain denoise step that do not depend on any model
(docs/design/raw-denoise.md):

* `read_raw` returns the sensor mosaic with the metadata a network or a developer
  needs (black and white level per photosite, the colour filter layout, the camera's
  white balance, the XYZ to camera matrix, the orientation).  `packed_bayer` and
  `unpack_bayer` turn a 2x2 Bayer mosaic into four half-resolution planes and back.
* `develop_linear` takes demosaiced linear camera RGB, scaled so that black is 0 and
  the sensor's white level is 1, and produces the picture `rawpy.postprocess` makes
  for the same file: camera white balance, camera to sRGB matrix, LibRaw's automatic
  brightness, the BT.709 tone curve.  Nothing here loads a model, so it is the same
  code for whichever network is cleared later.

LibRaw is imported inside the functions that need it, as everywhere else in LocalSR.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any

import numpy as np

# Linear sRGB (D65) primaries to XYZ, the matrix LibRaw builds its camera to sRGB matrix from.
_SRGB_TO_XYZ = np.array(
    [
        [0.412453, 0.357580, 0.180423],
        [0.212671, 0.715160, 0.072169],
        [0.019334, 0.119193, 0.950227],
    ],
    dtype=np.float64,
)

# rawpy's default output curve: gamma 2.222 with a toe of slope 4.5 (ITU-R BT.709).
BT709_GAMMA = (2.222, 4.5)

# LibRaw's default: this fraction of the pixels is allowed to clip when it sets the
# brightness (`auto_bright_thr`).
AUTO_BRIGHT_FRACTION = 0.01

_BAND_ROWS = 512


@dataclass(frozen=True)
class RawMeta:
    """What the file says about its sensor data; everything is for the visible area."""

    # "bayer" (a 2x2 repeat of R, G, G, B in some order), "xtrans" (6x6) or "other".
    cfa: str
    # LibRaw's colour index (0 R, 1 G, 2 B, 3 second G) at each site of the repeat.
    pattern: tuple[tuple[int, ...], ...]
    black: tuple[float, float, float, float]  # by colour index
    white: float
    # Camera white balance multipliers for R, G, B (green is 1).
    camera_wb: tuple[float, float, float]
    # LibRaw's matrix from camera RGB to linear sRGB, rows summing to 1.  Always present.
    camera_to_srgb: tuple[tuple[float, float, float], ...]
    # Adobe-style matrix from XYZ (D65) to camera RGB, or None for a file that only carries
    # the finished camera to sRGB matrix (a DNG of a camera LibRaw has no table for).
    xyz_to_camera: tuple[tuple[float, float, float], ...] | None
    flip: int  # LibRaw orientation: 0 none, 3 half turn, 5 and 6 quarter turns
    width: int
    height: int
    # Bayer only: the sites to drop on the top and left so the mosaic starts with R G / G B.
    bayer_offset: tuple[int, int] = (0, 0)


@dataclass(frozen=True)
class RawData:
    meta: RawMeta
    mosaic: np.ndarray  # uint16 (height, width), the visible area, as stored
    colours: np.ndarray  # uint8 (height, width), LibRaw colour index of every site


def _camera_wb(raw: Any) -> tuple[float, float, float]:
    """The shot's white balance as multipliers for R, G, B with green at 1."""
    raw_wb = list(raw.camera_whitebalance)
    red, green, blue = (float(raw_wb[0]), float(raw_wb[1]), float(raw_wb[2]))
    if green <= 0 or red <= 0 or blue <= 0:
        # Files without a recorded white balance: daylight, as LibRaw falls back to.
        daylight = list(raw.daylight_whitebalance)
        red, green, blue = (float(daylight[0]), float(daylight[1]), float(daylight[2]))
    return (red / green, 1.0, blue / green)


def _find_bayer_offset(pattern: np.ndarray) -> tuple[int, int] | None:
    """Rows and columns to drop so that the sites read R G / G B, or None if impossible."""
    for row in range(2):
        for col in range(2):
            shifted = np.roll(np.roll(pattern, -row, axis=0), -col, axis=1)
            if (
                shifted[0, 0] == 0
                and shifted[1, 1] == 2
                and {int(shifted[0, 1]), int(shifted[1, 0])} <= {1, 3}
            ):
                return (row, col)
    return None


def _cfa_kind(
    pattern: np.ndarray,
    *,
    num_colors: int = 3,
    color_desc: bytes | str = b"RGBG",
) -> str:
    """ "bayer" for a 2x2 repeat of one red, two green and one blue site (a monochrome or
    four-colour sensor is "other"), "xtrans" for the 6x6 repeat, else "other"."""
    desc = (
        color_desc.decode("ascii", errors="ignore")
        if isinstance(color_desc, bytes | bytearray)
        else str(color_desc)
    ).rstrip("\x00")
    if num_colors != 3 or desc not in ("RGBG", "RGB"):
        return "other"
    if pattern.shape == (2, 2):
        colours = sorted(int(value) for value in pattern.flatten())
        if colours in ([0, 1, 1, 2], [0, 1, 2, 3]) and _find_bayer_offset(pattern) is not None:
            return "bayer"
        return "other"
    if pattern.shape == (6, 6):
        return "xtrans"
    return "other"


def _bayer_offset(pattern: np.ndarray) -> tuple[int, int]:
    """Rows and columns to drop so that the sites read R G / G B, or (0, 0) if impossible."""
    return _find_bayer_offset(pattern) or (0, 0)


def _raw_source(path: str, source_bytes: bytes | None) -> str | io.BytesIO:
    """What LibRaw opens: the bytes the caller already checked against the file, else the path."""
    return io.BytesIO(source_bytes) if source_bytes is not None else path


def read_raw(path: str, *, source_bytes: bytes | None = None) -> RawData:
    """Unpack a RAW file with LibRaw and return the visible mosaic with its metadata."""
    import rawpy

    from .pixel_budget import require_pixel_budget

    with rawpy.imread(_raw_source(path, source_bytes)) as raw:
        sizes = raw.sizes
        require_pixel_budget(sizes.raw_width, sizes.raw_height)
        raw_pattern = raw.raw_pattern
        if raw_pattern is None:
            raise ValueError("This file is a linear DNG without a sensor mosaic.")
        try:
            mosaic = np.array(raw.raw_image_visible, dtype=np.uint16, copy=True)
            colours = np.array(raw.raw_colors_visible, dtype=np.uint8, copy=True)
        except RuntimeError as error:
            raise ValueError(
                "This file does not contain a single-channel sensor mosaic."
            ) from error
        pattern = np.asarray(raw_pattern)
        if pattern.ndim != 2:
            raise ValueError("This file has no 2D colour filter pattern.")
        black = [float(value) for value in raw.black_level_per_channel][:4]
        black += [black[-1]] * (4 - len(black))
        xyz_matrix = np.asarray(raw.rgb_xyz_matrix, dtype=np.float64)[:3]
        if np.abs(xyz_matrix).sum() > 0:
            xyz_to_camera = tuple(tuple(float(v) for v in row) for row in xyz_matrix)
            to_srgb = camera_to_srgb_matrix(xyz_matrix)
        else:
            to_srgb = np.asarray(raw.color_matrix, dtype=np.float64)[:3, :3]
            xyz_to_camera = None
            if np.abs(to_srgb).sum() == 0:
                raise ValueError("This RAW file has no colour matrix.")
        cfa = _cfa_kind(
            pattern,
            num_colors=int(raw.num_colors),
            color_desc=raw.color_desc,
        )
        meta = RawMeta(
            cfa=cfa,
            pattern=tuple(tuple(int(v) for v in row) for row in pattern),
            black=(black[0], black[1], black[2], black[3]),
            white=float(raw.white_level),
            camera_wb=_camera_wb(raw),
            camera_to_srgb=tuple(tuple(float(v) for v in row) for row in to_srgb),
            xyz_to_camera=xyz_to_camera,
            flip=int(sizes.flip),
            width=int(mosaic.shape[1]),
            height=int(mosaic.shape[0]),
            bayer_offset=_bayer_offset(pattern) if cfa == "bayer" else (0, 0),
        )
    return RawData(meta=meta, mosaic=mosaic, colours=colours)


def normalise_mosaic(data: RawData) -> np.ndarray:
    """The mosaic as float32 with every site's own black level removed and white at 1.

    Values are not clipped: noise below black stays negative so the mean of a dark
    patch is not biased, which a denoiser needs.
    """
    meta = data.meta
    black = np.asarray(meta.black, dtype=np.float32)
    if int(data.colours.max(initial=0)) >= len(black):
        raise ValueError(
            "This RAW file uses colour indices outside the four-channel black level table."
        )
    span = np.maximum(meta.white - black, 1.0).astype(np.float32)
    # Both lookups are indexed by colour index; fancy indexing keeps this one pass per band.
    result = np.empty(data.mosaic.shape, dtype=np.float32)
    for top in range(0, result.shape[0], _BAND_ROWS):
        band = slice(top, top + _BAND_ROWS)
        index = data.colours[band]
        result[band] = (data.mosaic[band].astype(np.float32) - black[index]) / span[index]
    return result


def packed_bayer(data: RawData) -> np.ndarray:
    """Four half-resolution planes (R, G1, G2, B) of a Bayer file, black 0 and white 1.

    The mosaic is cropped by at most one row and column so its first 2x2 block reads
    R G / G B, then cut to even size.  Shape (4, H/2, W/2), float32.
    """
    if data.meta.cfa != "bayer":
        raise ValueError("Only a Bayer mosaic can be packed into four planes.")
    row, col = data.meta.bayer_offset
    plane = normalise_mosaic(data)[row:, col:]
    height, width = plane.shape[0] // 2 * 2, plane.shape[1] // 2 * 2
    plane = plane[:height, :width]
    packed = np.empty((4, height // 2, width // 2), dtype=np.float32)
    packed[0] = plane[0::2, 0::2]
    packed[1] = plane[0::2, 1::2]
    packed[2] = plane[1::2, 0::2]
    packed[3] = plane[1::2, 1::2]
    return packed


def unpack_bayer(packed: np.ndarray) -> np.ndarray:
    """The inverse of the planes of `packed_bayer`: one (H, W) mosaic."""
    _, half_height, half_width = packed.shape
    mosaic = np.empty((half_height * 2, half_width * 2), dtype=packed.dtype)
    mosaic[0::2, 0::2] = packed[0]
    mosaic[0::2, 1::2] = packed[1]
    mosaic[1::2, 0::2] = packed[2]
    mosaic[1::2, 1::2] = packed[3]
    return mosaic


def linear_camera_rgb(
    path: str, *, demosaic: str = "ahd", source_bytes: bytes | None = None
) -> tuple[np.ndarray, RawMeta]:
    """LibRaw's demosaiced linear camera RGB for any CFA (X-Trans too).

    float32 (height, width, 3), black 0 and the sensor's white level 1, no colour matrix,
    no curve, not rotated: the input of a network that works on demosaiced data and of
    `develop_linear`.  LibRaw demosaics the white-balanced mosaic, as it does for the
    ordinary develop, and the balance is divided out again, so a channel the sensor
    clipped sits at 1 divided by its multiplier and the result develops to the same
    highlights.
    """
    import rawpy

    from .pixel_budget import require_pixel_budget

    algorithms = {
        "ahd": rawpy.DemosaicAlgorithm.AHD,
        "dht": rawpy.DemosaicAlgorithm.DHT,
        "ppg": rawpy.DemosaicAlgorithm.PPG,
    }
    meta = read_raw(path, source_bytes=source_bytes).meta
    with rawpy.imread(_raw_source(path, source_bytes)) as raw:
        require_pixel_budget(raw.sizes.width, raw.sizes.height)
        picture = raw.postprocess(
            demosaic_algorithm=algorithms[demosaic],
            use_camera_wb=True,
            use_auto_wb=False,
            output_color=rawpy.ColorSpace.raw,
            output_bps=16,
            no_auto_bright=True,
            gamma=(1, 1),
            user_flip=0,
        )
    gains = np.asarray(meta.camera_wb, dtype=np.float32)
    gains = gains / gains.min()
    linear = picture.astype(np.float32)
    linear *= (1.0 / 65535.0) / gains
    return linear, meta


def camera_to_srgb_matrix(xyz_to_camera: np.ndarray) -> np.ndarray:
    """The 3x3 matrix from camera RGB to linear sRGB the way LibRaw builds it.

    Each row of camera-from-sRGB is scaled to sum to 1 (a white sRGB patch gives
    equal camera values), then inverted.
    """
    camera_from_srgb = np.asarray(xyz_to_camera, dtype=np.float64) @ _SRGB_TO_XYZ
    camera_from_srgb = camera_from_srgb / camera_from_srgb.sum(axis=1, keepdims=True)
    return np.linalg.inv(camera_from_srgb)


def tone_curve_table(gamma: tuple[float, float], white: float, size: int = 0x10000) -> np.ndarray:
    """Lookup table (uint16) of the display curve for 16-bit input, `white` mapping to 65535.

    A power law with a linear toe, joined so that value and slope are continuous
    (BT.709 for gamma (2.222, 4.5)).
    """
    power = 1.0 / gamma[0]
    slope = gamma[1]

    def residual(knee: float) -> float:
        # Value of the toe line minus the power segment at the knee, with the slope matched.
        offset = slope * knee * (1.0 / power - 1.0)
        return (1.0 + offset) * knee**power - offset - slope * knee

    low, high = 1e-9, 1.0
    for _ in range(60):
        middle = (low + high) / 2
        # residual is positive below the true knee and negative above it.
        if residual(middle) > 0:
            low = middle
        else:
            high = middle
    knee = (low + high) / 2
    offset = slope * knee * (1.0 / power - 1.0)
    ratio = np.arange(size, dtype=np.float64) / max(white, 1.0)
    curve = np.where(
        ratio < knee,
        ratio * slope,
        (1.0 + offset) * np.power(np.maximum(ratio, knee), power) - offset,
    )
    return np.clip(np.rint(curve * 65535.0), 0, 65535).astype(np.uint16)


def _rotate(picture: np.ndarray, flip: int) -> np.ndarray:
    if flip == 3:
        return np.rot90(picture, 2)
    if flip == 5:
        return np.rot90(picture, 1)
    if flip == 6:
        return np.rot90(picture, -1)
    return picture


def _balanced_srgb16(band: np.ndarray, gains: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """A band of linear camera RGB as clipped 16-bit-scale linear sRGB (float32).

    Each camera channel is clipped at the sensor's white after balancing, as LibRaw's
    16-bit scaling does, then converted and clipped again.
    """
    balanced = np.minimum(band * gains, 1.0)
    return np.clip((balanced @ matrix.T) * 65535.0, 0.0, 65535.0)


def _gains_and_matrix(meta: RawMeta) -> tuple[np.ndarray, np.ndarray]:
    multipliers = np.asarray(meta.camera_wb, dtype=np.float64)
    gains = (multipliers / multipliers.min()).astype(np.float32)
    return gains, np.asarray(meta.camera_to_srgb, dtype=np.float32)


def auto_white_point(linear: np.ndarray, meta: RawMeta) -> float:
    """The 16-bit linear sRGB value LibRaw's automatic brightness maps to white.

    The level at which `AUTO_BRIGHT_FRACTION` of the pixels would clip in the brightest
    channel.  Pass it to `develop_linear(white=...)` to give several versions of one
    photo, such as a noisy and a denoised one, exactly the same brightness.
    """
    gains, matrix = _gains_and_matrix(meta)
    height, width, _ = linear.shape
    histogram = np.zeros((3, 0x2000), dtype=np.int64)
    for top in range(0, height, _BAND_ROWS):
        band = _balanced_srgb16(linear[top : top + _BAND_ROWS], gains, matrix)
        bins = (band.astype(np.uint16) >> 3).reshape(-1, 3)
        for channel in range(3):
            histogram[channel] += np.bincount(bins[:, channel], minlength=0x2000)[:0x2000]
    threshold = width * height * AUTO_BRIGHT_FRACTION
    white_bin = 0
    for channel in range(3):
        total = 0
        for value in range(0x2000 - 1, 32, -1):
            total += int(histogram[channel, value])
            if total > threshold:
                white_bin = max(white_bin, value)
                break
    return float(white_bin << 3) or 65535.0


def develop_linear(
    linear: np.ndarray,
    meta: RawMeta,
    *,
    output_bps: int = 8,
    gamma: tuple[float, float] | None = BT709_GAMMA,
    white: float | None = None,
    auto_bright: bool = True,
    rotate: bool = True,
) -> np.ndarray:
    """Develop linear camera RGB (H, W, 3; black 0, white 1) into sRGB like rawpy does.

    Camera white balance is applied with the smallest multiplier at 1 so a channel
    that clipped in the sensor stays clipped (LibRaw's default of clipping highlights),
    then the camera to sRGB matrix, then the brightness LibRaw would choose (or `white`,
    the 16-bit value to map to white, when given), then the tone curve; `gamma=None`
    leaves the picture linear.  Returns uint8 or uint16 (H, W, 3), rotated to the
    camera's orientation unless `rotate` is false.
    """
    if linear.ndim != 3 or linear.shape[2] != 3:
        raise ValueError("develop_linear needs an (H, W, 3) array.")
    if output_bps not in (8, 16):
        raise ValueError("output_bps must be 8 or 16.")
    height, width, _ = linear.shape
    gains, matrix = _gains_and_matrix(meta)
    # Single pass for 16-bit auto-bright: reuse the output buffer to hold balanced 16-bit
    # linear sRGB while accumulating the histogram, avoiding a second full-image matrix pass.
    if white is None and auto_bright and output_bps == 16:
        histogram = np.zeros((3, 0x2000), dtype=np.int64)
        result = np.empty((height, width, 3), dtype=np.uint16)
        for top in range(0, height, _BAND_ROWS):
            band = _balanced_srgb16(linear[top : top + _BAND_ROWS], gains, matrix).astype(np.uint16)
            result[top : top + _BAND_ROWS] = band
            bins = (band >> 3).reshape(-1, 3)
            for channel in range(3):
                histogram[channel] += np.bincount(bins[:, channel], minlength=0x2000)[:0x2000]
        threshold = width * height * AUTO_BRIGHT_FRACTION
        white_bin = 0
        for channel in range(3):
            total = 0
            for value in range(0x2000 - 1, 32, -1):
                total += int(histogram[channel, value])
                if total > threshold:
                    white_bin = max(white_bin, value)
                    break
        white = float(white_bin << 3) or 65535.0
        table = (
            np.rint(np.minimum(np.arange(0x10000) * (65535.0 / white), 65535.0)).astype(np.uint16)
            if gamma is None
            else tone_curve_table(gamma, white)
        )
        for top in range(0, height, _BAND_ROWS):
            result[top : top + _BAND_ROWS] = table[result[top : top + _BAND_ROWS]]
        return np.ascontiguousarray(_rotate(result, meta.flip)) if rotate else result

    if white is None:
        white = auto_white_point(linear, meta) if auto_bright else 65535.0
    if gamma is None:
        table = np.rint(np.minimum(np.arange(0x10000) * (65535.0 / white), 65535.0)).astype(
            np.uint16
        )
    else:
        table = tone_curve_table(gamma, white)
    result = np.empty((height, width, 3), dtype=np.uint16 if output_bps == 16 else np.uint8)
    for top in range(0, height, _BAND_ROWS):
        band = _balanced_srgb16(linear[top : top + _BAND_ROWS], gains, matrix).astype(np.uint16)
        curved = table[band]
        result[top : top + _BAND_ROWS] = (
            curved if output_bps == 16 else (curved >> 8).astype(np.uint8)
        )
    return np.ascontiguousarray(_rotate(result, meta.flip)) if rotate else result


def apply_in_windows(
    image: np.ndarray,
    apply_window,
    *,
    window: int,
    halo: int,
    out_dtype=np.float32,
    progress=None,
    should_stop=None,
) -> np.ndarray:
    """Run a fixed-size model over a picture window by window, without seams.

    `image` is (H, W, C) float32.  `apply_window` gets a (window, window, C) array and returns one
    of the same shape (it may be a model that only accepts that size).  Each window's outer `halo`
    pixels are context and are discarded; the windows' centres tile the picture, so nothing
    is blended and every output pixel comes from exactly one window.  Windows that reach beyond
    the picture are padded by reflection.  `progress(done, total)` is called after every window;
    `should_stop()` is asked before every window and raises InterruptedError when it is true.
    """
    height, width, channels = image.shape
    core = window - 2 * halo
    if core <= 0:
        raise ValueError("The halo leaves no centre in the window.")
    rows = range(0, height, core)
    cols = range(0, width, core)
    total = len(rows) * len(cols)
    result = np.empty((height, width, channels), dtype=out_dtype)
    done = 0
    for top in rows:
        for left in cols:
            if should_stop is not None and should_stop():
                raise InterruptedError("Stopped.")
            y0, x0 = top - halo, left - halo
            piece = image[max(y0, 0) : y0 + window, max(x0, 0) : x0 + window]
            pad = (
                (max(-y0, 0), max(y0 + window - height, 0)),
                (max(-x0, 0), max(x0 + window - width, 0)),
                (0, 0),
            )
            if any(amount for side in pad for amount in side):
                piece = np.pad(piece, pad, mode="reflect")
            processed = np.asarray(apply_window(np.ascontiguousarray(piece)))
            if processed.shape != piece.shape:
                raise ValueError("The model returned a window of another size.")
            centre_h, centre_w = min(core, height - top), min(core, width - left)
            result[top : top + centre_h, left : left + centre_w] = processed[
                halo : halo + centre_h, halo : halo + centre_w
            ]
            done += 1
            if progress is not None:
                progress(done, total)
    return result
