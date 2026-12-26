"""Pure-Python/NumPy FITS 2D/3D image codec and linear MTF auto-stretch."""

from __future__ import annotations

import io
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np

from localsr.core.image_formats import FITS_FEATURE as FITS_FEATURE
from localsr.core.pixel_budget import require_pixel_budget

FITS_BLOCK_SIZE = 2880
FITS_CARD_SIZE = 80

_BITPIX_DTYPES: dict[int, np.dtype] = {
    8: np.dtype(">u1"),
    16: np.dtype(">i2"),
    32: np.dtype(">i4"),
    -32: np.dtype(">f4"),
    -64: np.dtype(">f8"),
}

_STRUCTURAL_KEYWORDS = frozenset(
    {
        "SIMPLE",
        "XTENSION",
        "BITPIX",
        "NAXIS",
        "NAXIS1",
        "NAXIS2",
        "NAXIS3",
        "NAXIS4",
        "NAXIS5",
        "NAXIS6",
        "NAXIS7",
        "NAXIS8",
        "NAXIS9",
        "PCOUNT",
        "GCOUNT",
        "EXTEND",
        "BZERO",
        "BSCALE",
        "END",
        "DATASUM",
        "CHECKSUM",
    }
)

_INTERLEAVED_LAYOUT_KEYWORDS = frozenset(
    {"INTERLEV", "PLANAR", "BANDORDR", "INTERLEAVE", "AXISORDR"}
)

_SAFE_OBSERVATIONAL_KEYWORDS = frozenset(
    {
        # Target and observer-independent celestial frame
        "OBJECT",
        "RA",
        "DEC",
        "OBJCTRA",
        "OBJCTDEC",
        "EQUINOX",
        "EPOCH",
        "RADESYS",
        "RADECSYS",
        "IMAGETYP",
        "FRAME",
        # Observation timestamps
        "DATE",
        "DATE-OBS",
        "DATE-BEG",
        "DATE-END",
        "DATE-AVG",
        "TIME-OBS",
        "UT",
        "UTC",
        "TIMESYS",
        "MJD-OBS",
        "MJD-BEG",
        "MJD-END",
        "MJD-AVG",
        "JD",
        "JD-OBS",
        "HJD",
        "BJD",
        # Exposure and stacking
        "EXPTIME",
        "EXPOSURE",
        "EXP",
        "EXPTIME0",
        "DARKTIME",
        "LIVETIME",
        "ONTIME",
        "TOTALEXP",
        "STACKCNT",
        "NCOMBINE",
        "NSUBEXP",
        # Optics, filter, and instrument model (never serial numbers or locations)
        "TELESCOP",
        "INSTRUME",
        "DETECTOR",
        "CAMERA",
        "FILTER",
        "FILTER1",
        "FILTER2",
        "INSFILT",
        "FWHEEL",
        "FOCALLEN",
        "APTDIA",
        "APTAREA",
        "FOCRATIO",
        "FRATIO",
        "FLENGTH",
        # Sensor readout and photometry
        "GAIN",
        "EGAIN",
        "OFFSET",
        "BLKLEVEL",
        "PEDESTAL",
        "RDNOISE",
        "READOUTM",
        "ISO",
        "ISOSPEED",
        "CCD-TEMP",
        "SET-TEMP",
        "TEMPERAT",
        "SENSORTP",
        "XBINNING",
        "YBINNING",
        "BUNIT",
        "COLORSPC",
        "SATURATE",
        "PIERSIDE",
    }
)

_WCS_EXACT_KEYWORDS = frozenset(
    {
        "WCSDIM",
        "PLTSOLVD",
        "PLTSCALE",
        "PIXSCALE",
        "SECPIX",
        "SCALE",
        "XPIXSZ",
        "YPIXSZ",
        "PIXSIZE1",
        "PIXSIZE2",
        "XPIXELSZ",
        "YPIXELSZ",
        "ASTROMET",
    }
)

_WCS_KEYWORD_RE = re.compile(
    r"^(?:"
    r"(?:WCSAXES|WCSNAME|LONPOLE|LATPOLE)[A-Z]?"
    r"|(?:CTYPE|CUNIT|CRPIX|CRVAL|CDELT|CNAME|CRDER|CSYER)[1-9][A-Z]?"
    r"|(?:PC|CD)[1-9]_[1-9][A-Z]?"
    r"|(?:PC|CD)00[1-9]00[1-9]"
    r"|CROTA[1-9]"
    r"|(?:PV|PS)[1-9]_[0-9]+[A-Z]?"
    r"|PROJP[0-9]+"
    r"|(?:EQUINOX|RADESYS)[A-Z]"
    r"|(?:MJDREF|JDREF|RESTFRQ|RESTWAV|SPECSYS|SSYSOBS|VELOSYS|ZSOURCE|VELANGL)[A-Z]?"
    r"|(?:A|B|AP|BP)_(?:ORDER|DMAX|[0-9]+_[0-9]+)"
    r"|(?:CPDIS|CQDIS|CPERR|CQERR|DP|DQ)[1-9][A-Z]?"
    r"|D2IM(?:DIS[1-9]|ERR[1-9]|[1-9]|EXT|VER)"
    r"|LTV[1-9]"
    r"|LTM[1-9]_[1-9]"
    r"|CNPIX[1-9]"
    r"|PPO[1-6]"
    r"|AMD[XY][0-9]{1,2}"
    r"|TR[1-9]_[0-9]{1,2}"
    r")$"
)

_LOOKUP_DISTORTION_KEYWORD_RE = re.compile(
    r"^(?:(?:CPDIS|CQDIS)[1-9][A-Z]?|D2IM(?:DIS[1-9]|[1-9]|EXT|VER))$"
)

_TABLE_XTENSIONS = frozenset({"TABLE", "BINTABLE", "A3DTABLE"})


class FitsTableOrCubeError(ValueError):
    """A FITS file holds a table or multi-slice cube instead of one 2D/RGB picture."""


class FitsFormatError(OSError):
    """Bytes that are not a valid or complete FITS image."""


def fits_table_or_cube_message(path: str | Path) -> str:
    """Exact plain error sentence for FITS tables and non-image cubes (docs/design/080-ui.md:401)."""
    name = Path(path).name or str(path)
    return f"{name} is a FITS table or cube, not one picture."


@dataclass(frozen=True)
class FitsHeaderInfo:
    width: int
    height: int
    bitpix: int
    bits: int
    mono: bool
    interleaved: bool
    bscale: float
    bzero: float
    row_order: str
    cards: tuple[bytes, ...]
    data_offset: int
    data_bytes: int


@dataclass
class FitsImage:
    data: np.ndarray
    value_offset: float
    value_scale: float
    header: FitsHeaderInfo
    linear: bool
    mono: bool
    bits: int


def _bits_for_bitpix(bitpix: int) -> int:
    if bitpix == 8:
        return 8
    if bitpix == 16:
        return 16
    return 32


def _parse_card_value(card: bytes) -> tuple[str, Any] | None:
    """Parse one 80-byte FITS header card into ``(keyword, value)``, or None for commentary."""
    keyword = card[:8].decode("ascii", errors="replace").strip()
    if not keyword or keyword in ("COMMENT", "HISTORY", "END") or card[8:10] != b"= ":
        return None
    raw = card[10:80].decode("ascii", errors="replace").lstrip()
    if not raw:
        return keyword, ""
    if raw.startswith("'"):
        # FITS string: single quotes escaped as doubled '' inside the quoted literal.
        chars: list[str] = []
        idx = 1
        while idx < len(raw):
            ch = raw[idx]
            if ch == "'":
                if idx + 1 < len(raw) and raw[idx + 1] == "'":
                    chars.append("'")
                    idx += 2
                    continue
                break
            chars.append(ch)
            idx += 1
        return keyword, "".join(chars).rstrip(" ")
    token = raw.split("/", 1)[0].strip()
    if token == "T":
        return keyword, True
    if token == "F":
        return keyword, False
    try:
        return keyword, int(token)
    except ValueError:
        pass
    try:
        return keyword, float(token.replace("D", "E").replace("d", "e"))
    except ValueError:
        return keyword, token


def _read_hdu_header(stream: BinaryIO) -> tuple[list[bytes], dict[str, Any]] | None:
    """Read one FITS HDU header (one or more 2880-byte blocks ending at END)."""
    cards: list[bytes] = []
    values: dict[str, Any] = {}
    while True:
        block = stream.read(FITS_BLOCK_SIZE)
        if not block:
            if not cards:
                return None
            raise FitsFormatError("Truncated FITS header block.")
        if len(block) < FITS_BLOCK_SIZE:
            raise FitsFormatError("Incomplete 2880-byte FITS header block.")
        for offset in range(0, FITS_BLOCK_SIZE, FITS_CARD_SIZE):
            card = block[offset : offset + FITS_CARD_SIZE]
            keyword = card[:8].decode("ascii", errors="replace").strip()
            if keyword == "END":
                return cards, values
            cards.append(card)
            parsed = _parse_card_value(card)
            if parsed is not None:
                key, val = parsed
                values[key] = val


def _is_interleaved_header(values: dict[str, Any]) -> bool:
    interlev = values.get("INTERLEV")
    if interlev is True or (
        isinstance(interlev, str)
        and interlev.strip().upper() in ("T", "TRUE", "YES", "INTERLEAVED")
    ):
        return True
    if values.get("PLANAR") is False:
        return True
    for key in ("BANDORDR", "INTERLEAVE", "AXISORDR"):
        raw = values.get(key)
        if isinstance(raw, str) and raw.strip().upper() in ("BIP", "PIXEL", "INTERLEAVED"):
            return True
    ctype1 = values.get("CTYPE1")
    if isinstance(ctype1, str):
        upper = ctype1.strip().upper()
        if any(token in upper for token in ("RGB", "COLOR", "COLOUR", "BAND", "CHANNEL")):
            return True
    return False


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _hdu_data_size(values: dict[str, Any]) -> int:
    bitpix = values.get("BITPIX")
    naxis = values.get("NAXIS")
    if not _is_int(bitpix) or not _is_int(naxis) or naxis < 0:
        raise FitsFormatError("Missing or invalid BITPIX/NAXIS in FITS header.")
    if naxis == 0:
        elements = 0
    else:
        elements = 1
        for axis in range(1, naxis + 1):
            dim = values.get(f"NAXIS{axis}")
            if not _is_int(dim) or dim < 0:
                raise FitsFormatError(f"Missing or invalid NAXIS{axis} in FITS header.")
            elements *= dim
    pcount = values.get("PCOUNT", 0)
    gcount = values.get("GCOUNT", 1)
    if not _is_int(pcount) or pcount < 0:
        pcount = 0
    if not _is_int(gcount) or gcount < 1:
        gcount = 1
    return (abs(bitpix) // 8) * gcount * (pcount + elements)


def _parse_image_hdu(
    cards: list[bytes],
    values: dict[str, Any],
    data_offset: int,
    file_size: int,
    label: str,
) -> FitsHeaderInfo:
    bitpix = values.get("BITPIX")
    naxis = values.get("NAXIS")
    if not _is_int(bitpix) or bitpix not in _BITPIX_DTYPES:
        raise FitsFormatError(f"Unsupported FITS BITPIX: {bitpix!r}")
    if not _is_int(naxis):
        raise FitsFormatError("Missing NAXIS in FITS header.")

    if naxis == 2:
        width = values.get("NAXIS1")
        height = values.get("NAXIS2")
        if not _is_int(width) or not _is_int(height) or width <= 0 or height <= 0:
            raise FitsFormatError("Invalid 2D FITS image dimensions.")
        mono = True
        interleaved = False
    elif naxis == 3:
        n1 = values.get("NAXIS1")
        n2 = values.get("NAXIS2")
        n3 = values.get("NAXIS3")
        if not _is_int(n1) or not _is_int(n2) or not _is_int(n3) or n1 <= 0 or n2 <= 0 or n3 <= 0:
            raise FitsFormatError("Invalid 3D FITS dimensions.")
        flagged_interleaved = _is_interleaved_header(values)
        if flagged_interleaved and n1 == 3:
            width, height = n2, n3
            mono = False
            interleaved = True
        elif n3 == 3:
            width, height = n1, n2
            mono = False
            interleaved = False
        else:
            raise FitsTableOrCubeError(fits_table_or_cube_message(label))
    else:
        raise FitsTableOrCubeError(fits_table_or_cube_message(label))

    require_pixel_budget(width, height)
    channels = 1 if mono else 3
    data_bytes = width * height * channels * (abs(bitpix) // 8)
    if data_offset + data_bytes > file_size:
        raise FitsFormatError("Truncated FITS image data.")

    bscale_raw = values.get("BSCALE", 1.0)
    bzero_raw = values.get("BZERO", 0.0)
    bscale = float(bscale_raw) if isinstance(bscale_raw, (int, float)) else 1.0
    bzero = float(bzero_raw) if isinstance(bzero_raw, (int, float)) else 0.0
    if not (math.isfinite(bscale) and math.isfinite(bzero)) or bscale == 0.0:
        bscale, bzero = 1.0, 0.0

    row_order_raw = values.get("ROWORDER", "")
    row_order = str(row_order_raw).strip().upper() if isinstance(row_order_raw, str) else ""

    return FitsHeaderInfo(
        width=width,
        height=height,
        bitpix=bitpix,
        bits=_bits_for_bitpix(bitpix),
        mono=mono,
        interleaved=interleaved,
        bscale=bscale,
        bzero=bzero,
        row_order=row_order,
        cards=tuple(cards),
        data_offset=data_offset,
        data_bytes=data_bytes,
    )


def _open_stream(source: str | Path | bytes, name: str) -> tuple[BinaryIO, int, str]:
    if isinstance(source, bytes):
        label = name or "image.fits"
        return io.BytesIO(source), len(source), label
    path = Path(source)
    label = name or path.name
    handle = open(path, "rb")
    handle.seek(0, io.SEEK_END)
    size = handle.tell()
    handle.seek(0)
    return handle, size, label


def read_fits_header(source: str | Path | bytes, *, name: str = "") -> FitsHeaderInfo:
    """Read and validate the primary or first image HDU header without decoding pixels."""
    stream, file_size, label = _open_stream(source, name)
    with stream:
        return _read_fits_header_from_stream(stream, file_size, label)


def _read_fits_header_from_stream(stream: BinaryIO, file_size: int, label: str) -> FitsHeaderInfo:
    primary = _read_hdu_header(stream)
    if primary is None:
        raise FitsFormatError("Empty FITS file.")
    cards, values = primary
    if values.get("SIMPLE") is not True:
        raise FitsFormatError("FITS primary header is missing SIMPLE = T.")
    naxis = values.get("NAXIS")
    if not _is_int(naxis) or naxis < 0:
        raise FitsFormatError("Invalid NAXIS in FITS primary header.")
    if naxis > 0:
        return _parse_image_hdu(cards, values, stream.tell(), file_size, label)

    # Multi-extension FITS with empty primary HDU: scan extensions for an IMAGE HDU.
    saw_table_or_cube = False
    primary_cards = list(cards)
    while stream.tell() < file_size:
        ext = _read_hdu_header(stream)
        if ext is None:
            break
        ext_cards, ext_values = ext
        xtension = str(ext_values.get("XTENSION", "")).strip().upper()
        data_offset = stream.tell()
        data_bytes = _hdu_data_size(ext_values)
        padded = ((data_bytes + FITS_BLOCK_SIZE - 1) // FITS_BLOCK_SIZE) * FITS_BLOCK_SIZE
        if xtension in _TABLE_XTENSIONS:
            saw_table_or_cube = True
            if data_offset + padded > file_size:
                break
            stream.seek(data_offset + padded)
            continue
        if xtension == "IMAGE":
            ext_naxis = ext_values.get("NAXIS", 0)
            if _is_int(ext_naxis) and ext_naxis > 0:
                merged_cards = _merge_primary_and_ext_cards(primary_cards, ext_cards)
                return _parse_image_hdu(merged_cards, ext_values, data_offset, file_size, label)
            saw_table_or_cube = True
            if data_offset + padded > file_size:
                break
            stream.seek(data_offset + padded)
            continue
        saw_table_or_cube = True
        if data_offset + padded > file_size:
            break
        stream.seek(data_offset + padded)

    if saw_table_or_cube or naxis == 0:
        raise FitsTableOrCubeError(fits_table_or_cube_message(label))
    raise FitsFormatError("No image HDU found in FITS file.")


def _merge_primary_and_ext_cards(primary_cards: list[bytes], ext_cards: list[bytes]) -> list[bytes]:
    """Keep extension metadata and add non-structural primary cards not already present."""
    ext_keys = {card[:8].decode("ascii", errors="replace").strip() for card in ext_cards}
    merged = list(ext_cards)
    for card in primary_cards:
        key = card[:8].decode("ascii", errors="replace").strip()
        if key in _STRUCTURAL_KEYWORDS or key in ext_keys:
            continue
        merged.append(card)
    return merged


def _normalize_physical(
    physical: np.ndarray, bitpix: int, bscale: float, bzero: float
) -> tuple[np.ndarray, float, float]:
    """Map physical FITS samples to normalized float32 ``[0, 1]`` plus ``(offset, scale)``."""
    finite_mask = np.isfinite(physical)
    has_nonfinite = not bool(finite_mask.all())
    finite_vals = physical[finite_mask] if has_nonfinite else physical
    if finite_vals.size > 0:
        finite_min = float(finite_vals.min())
        finite_max = float(finite_vals.max())
    else:
        finite_min, finite_max = 0.0, 1.0

    if bitpix == 8:
        if bscale == 1.0 and bzero == 0.0:
            offset, scale = 0.0, 255.0
        else:
            r0, r1 = bzero, 255.0 * bscale + bzero
            offset, scale = min(r0, r1), abs(r1 - r0) or 1.0
    elif bitpix == 16:
        if bscale == 1.0 and bzero == 32768.0:
            offset, scale = 0.0, 65535.0
        elif bscale == 1.0 and bzero == 0.0:
            if finite_min >= 0.0:
                offset, scale = 0.0, 32767.0
            else:
                offset, scale = -32768.0, 65535.0
        else:
            r0, r1 = -32768.0 * bscale + bzero, 32767.0 * bscale + bzero
            offset, scale = min(r0, r1), abs(r1 - r0) or 1.0
    elif bitpix == 32:
        if bscale == 1.0 and bzero == 2147483648.0:
            offset, scale = 0.0, 4294967295.0
        elif bscale == 1.0 and bzero == 0.0:
            if finite_min >= 0.0:
                offset, scale = 0.0, 2147483647.0
            else:
                offset, scale = -2147483648.0, 4294967295.0
        else:
            r0, r1 = -2147483648.0 * bscale + bzero, 2147483647.0 * bscale + bzero
            offset, scale = min(r0, r1), abs(r1 - r0) or 1.0
    elif finite_vals.size == 0:
        offset, scale = 0.0, 1.0
    else:
        lo = finite_min
        hi = finite_max
        if lo >= 0.0 and hi <= 1.0:
            offset, scale = 0.0, 1.0
        elif lo >= -0.05 and hi <= 1.05:
            offset = min(lo, 0.0)
            scale = max(hi, 1.0) - offset
        elif lo >= 0.0 and hi <= 65535.0:
            offset, scale = 0.0, 65535.0
        elif hi > lo:
            offset, scale = lo, hi - lo
        else:
            offset, scale = lo, 1.0

    if has_nonfinite:
        pos_inf_mask = np.isposinf(physical)
        safe_physical = np.where(finite_mask, physical, offset)
        normalized = np.clip((safe_physical - offset) / scale, 0.0, 1.0).astype(np.float32)
        if pos_inf_mask.any():
            normalized[pos_inf_mask] = np.float32(1.0)
    else:
        normalized = np.clip((physical - offset) / scale, 0.0, 1.0).astype(np.float32)
    return normalized, offset, scale


def _luma_sample(data: np.ndarray, max_samples: int = 250_000) -> np.ndarray:
    """Bounded 1D float32 luminance sample for linear detection and STF estimation."""
    if data.ndim == 3:
        h, w, _ = data.shape
        step = max(1, int(math.sqrt((h * w) / max_samples)))
        sub = data[::step, ::step, :]
        luma = 0.299 * sub[..., 0] + 0.587 * sub[..., 1] + 0.114 * sub[..., 2]
    else:
        h, w = data.shape
        step = max(1, int(math.sqrt((h * w) / max_samples)))
        luma = data[::step, ::step]
    flat = np.asarray(luma, dtype=np.float32).ravel()
    finite = flat[np.isfinite(flat)]
    return finite if finite.size else np.zeros(1, dtype=np.float32)


def detect_linear(data: np.ndarray) -> bool:
    """Heuristic for whether a normalized ``[0, 1]`` FITS image is unstretched linear data."""
    sample = _luma_sample(data)
    p01, p25, med, p75, p90, p99 = (
        float(v) for v in np.percentile(sample, [1.0, 25.0, 50.0, 75.0, 90.0, 99.0])
    )
    if p99 - p01 < 1e-6:
        return False
    if med < 0.08 and p90 < 0.35:
        return True
    iqr = p75 - p25
    if med < 0.12 and iqr < 0.05 and (p99 - med) > 3.0 * max(med - p01, 1e-4):
        return True
    return False


def mtf(x: np.ndarray | float, m: float) -> np.ndarray:
    """Midtones Transfer Function: maps ``0 -> 0``, ``m -> 0.5``, ``1 -> 1``."""
    arr = np.asarray(x, dtype=np.float32)
    if m <= 0.0:
        return np.where(arr > 0.0, np.float32(1.0), np.float32(0.0))
    if m >= 1.0:
        return np.where(arr >= 1.0, np.float32(1.0), np.float32(0.0))
    m32 = np.float32(m)
    clipped = np.clip(arr, np.float32(0.0), np.float32(1.0))
    num = (m32 - np.float32(1.0)) * clipped
    den = (np.float32(2.0) * m32 - np.float32(1.0)) * clipped - m32
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(den != 0.0, num / den, np.float32(0.0))
    return np.clip(out, np.float32(0.0), np.float32(1.0))


def _mtf_scalar(x: float, m: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    if m <= 0.0:
        return 1.0
    if m >= 1.0:
        return 0.0
    den = (2.0 * m - 1.0) * x - m
    if den == 0.0:
        return 0.0
    return max(0.0, min(1.0, ((m - 1.0) * x) / den))


def auto_stretch_params(
    data: np.ndarray, *, target_bg: float = 0.25, shadows_clip: float = -2.8
) -> tuple[float, float, float]:
    """Compute linked STF ``(shadows, highlights, midtones)`` from normalized ``[0, 1]`` data."""
    sample = _luma_sample(data)
    med = float(np.median(sample))
    mad = 1.4826 * float(np.median(np.abs(sample - med)))

    if med <= 0.5:
        if mad > 1e-7:
            c0 = max(0.0, min(1.0, med + shadows_clip * mad))
        else:
            p05 = float(np.percentile(sample, 0.5))
            c0 = max(0.0, min(p05, med * 0.5))
        c1 = 1.0
        span = c1 - c0
        if span <= 1e-7:
            return 0.0, 1.0, 0.5
        med_u = (med - c0) / span
        if med_u <= 1e-6:
            p90 = float(np.percentile(sample, 90.0))
            med_u = max((p90 - c0) / span, 1e-4)
        mid = _mtf_scalar(med_u, target_bg)
    else:
        c0 = 0.0
        if mad > 1e-7:
            c1 = max(0.0, min(1.0, med - shadows_clip * mad))
        else:
            c1 = 1.0
        span = c1 - c0
        if span <= 1e-7:
            return 0.0, 1.0, 0.5
        med_u = (med - c0) / span
        mid = _mtf_scalar(target_bg, med_u)

    mid = max(1e-5, min(0.99999, mid))
    return c0, c1, mid


def auto_stretch(
    data: np.ndarray, *, target_bg: float = 0.25, shadows_clip: float = -2.8
) -> np.ndarray:
    """Apply linked PixInsight-style MTF auto-stretch to normalized ``[0, 1]`` float32 data."""
    c0, c1, mid = auto_stretch_params(data, target_bg=target_bg, shadows_clip=shadows_clip)
    span = max(c1 - c0, 1e-7)
    scaled = np.clip(
        (np.asarray(data, dtype=np.float32) - np.float32(c0)) / np.float32(span), 0.0, 1.0
    )
    return mtf(scaled, mid)


def read_fits(source: str | Path | bytes, *, name: str = "") -> FitsImage:
    """Decode a 2D mono or 3-channel RGB FITS image into normalized ``[0, 1]`` float32."""
    stream, file_size, label = _open_stream(source, name)
    with stream:
        header = _read_fits_header_from_stream(stream, file_size, label)
        stream.seek(header.data_offset)
        raw_bytes = stream.read(header.data_bytes)
        if len(raw_bytes) < header.data_bytes:
            raise FitsFormatError("Truncated FITS image data.")

    dtype = _BITPIX_DTYPES[header.bitpix]
    raw = np.frombuffer(raw_bytes, dtype=dtype)
    if header.mono:
        pixels = raw.reshape((header.height, header.width))
    elif header.interleaved:
        pixels = raw.reshape((header.height, header.width, 3))
    else:
        pixels = raw.reshape((3, header.height, header.width)).transpose(1, 2, 0)

    if header.row_order == "BOTTOM-UP":
        pixels = pixels[::-1]

    if header.bscale == 1.0 and header.bzero == 0.0:
        physical = pixels.astype(np.float64)
    else:
        physical = pixels.astype(np.float64) * header.bscale + header.bzero

    normalized, offset, scale = _normalize_physical(
        physical, header.bitpix, header.bscale, header.bzero
    )
    normalized = np.ascontiguousarray(normalized, dtype=np.float32)
    return FitsImage(
        data=normalized,
        value_offset=offset,
        value_scale=scale,
        header=header,
        linear=detect_linear(normalized),
        mono=header.mono,
        bits=header.bits,
    )


def fits_display_rgb(image: FitsImage, *, stretch: str = "auto") -> np.ndarray:
    """Build an 8-bit ``(H, W, 3)`` RGB display copy of a FITS image."""
    if stretch == "auto" and image.linear:
        shown = auto_stretch(image.data)
    else:
        shown = np.clip(image.data, 0.0, 1.0)
    if shown.ndim == 2:
        shown = np.repeat(shown[..., None], 3, axis=-1)
    return np.ascontiguousarray(np.clip(np.rint(shown * 255.0), 0, 255).astype(np.uint8))


def fits_probe_metadata(image: FitsImage) -> dict[str, Any]:
    """C4 metadata dictionary for a probed FITS image."""
    return {
        "source_format": "fits",
        "bits": image.bits,
        "fits": {"linear": image.linear, "mono": image.mono},
    }


def _format_card(keyword: str, value: bool | int | str, comment: str = "") -> bytes:
    key = keyword.ljust(8)[:8]
    if isinstance(value, bool):
        val = "T" if value else "F"
        body = f"{key}= {val:>20s}"
    elif isinstance(value, int):
        body = f"{key}= {value:>20d}"
    else:
        escaped = value.replace("'", "''")
        quoted = f"'{escaped:<8s}'" if len(escaped) < 8 else f"'{escaped}'"
        body = f"{key}= {quoted:<20s}"
    if comment:
        body = f"{body} / {comment}"
    return body.encode("ascii").ljust(FITS_CARD_SIZE, b" ")[:FITS_CARD_SIZE]


def _clean_card(card: bytes) -> bytes:
    raw = card[:FITS_CARD_SIZE]
    if len(raw) < FITS_CARD_SIZE:
        raw = raw.ljust(FITS_CARD_SIZE, b" ")
    return raw


def _without_card_comment(card: bytes) -> bytes:
    """Keep the original value bytes, removing any trailing comment or post-quote text."""
    cleaned = _clean_card(card)
    start = 10
    while start < FITS_CARD_SIZE and cleaned[start] == ord(" "):
        start += 1
    if start >= FITS_CARD_SIZE:
        return cleaned
    if cleaned[start] == ord("'"):
        idx = start + 1
        while idx < FITS_CARD_SIZE:
            if cleaned[idx] == ord("'"):
                if idx + 1 < FITS_CARD_SIZE and cleaned[idx + 1] == ord("'"):
                    idx += 2
                    continue
                return cleaned[: idx + 1].ljust(FITS_CARD_SIZE, b" ")
            idx += 1
        return cleaned
    slash = cleaned.find(b"/", 10)
    if slash != -1:
        return cleaned[:slash].ljust(FITS_CARD_SIZE, b" ")
    return cleaned


def is_wcs_keyword(keyword: str) -> bool:
    """Whether ``keyword`` belongs to a FITS WCS, distortion, or pixel-scale solution."""
    return keyword in _WCS_EXACT_KEYWORDS or _WCS_KEYWORD_RE.match(keyword) is not None


def _references_distortion_table(card: bytes) -> bool:
    parsed = _parse_card_value(card)
    if parsed is None:
        return False
    key, value = parsed
    return _LOOKUP_DISTORTION_KEYWORD_RE.fullmatch(key) is not None and (
        key.startswith("D2IM") or str(value).strip().upper() == "LOOKUP"
    )


def _is_interleaved_ctype1_card(card: bytes) -> bool:
    parsed = _parse_card_value(card)
    if parsed is None:
        return False
    key, val = parsed
    if key != "CTYPE1" or not isinstance(val, str):
        return False
    upper = val.strip().upper()
    return any(token in upper for token in ("RGB", "COLOR", "COLOUR", "BAND", "CHANNEL"))


def filter_fits_header_cards(
    header_cards: Sequence[bytes] | None,
    *,
    preserve_metadata: bool = True,
    strip_wcs: bool = False,
) -> tuple[list[bytes], bool]:
    """Filter source FITS header cards through the privacy allowlist.

    Returns ``(kept_cards, stripped_wcs)`` where ``stripped_wcs`` is True when WCS or
    spatial-calibration cards were dropped due to ``strip_wcs`` or lookup distortions
    that require additional HDUs. Only the values of retained cards are copied.
    """
    if not preserve_metadata or not header_cards:
        return [], False

    # The writer emits one image HDU. A lookup-backed solution would be incomplete.
    strip_wcs = strip_wcs or any(_references_distortion_table(card) for card in header_cards)
    skip = _STRUCTURAL_KEYWORDS | _INTERLEAVED_LAYOUT_KEYWORDS | {"ROWORDER"}
    kept: list[bytes] = []
    stripped_wcs = False
    for raw_card in header_cards:
        card = _clean_card(raw_card)
        if card[8:10] != b"= ":
            continue
        key = card[:8].decode("ascii", errors="replace").strip()
        if not key or key in skip:
            continue
        if is_wcs_keyword(key):
            if strip_wcs:
                stripped_wcs = True
                continue
            kept.append(_without_card_comment(card))
            continue
        if key in _SAFE_OBSERVATIONAL_KEYWORDS:
            kept.append(_without_card_comment(card))
    return kept, stripped_wcs


def write_fits(
    destination: str | Path | BinaryIO,
    pixels: np.ndarray,
    *,
    header_cards: Sequence[bytes] | None = None,
    mono: bool = False,
    row_order: str = "",
    preserve_metadata: bool = True,
    strip_wcs: bool = False,
) -> None:
    """Write a 32-bit IEEE float FITS image (``BITPIX = -32``), keeping only safe cards."""
    arr = np.asarray(pixels, dtype=np.float32)
    if mono and arr.ndim == 3 and arr.shape[2] == 3:
        arr = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]).astype(np.float32)
    if arr.ndim == 2:
        height, width = int(arr.shape[0]), int(arr.shape[1])
        is_mono = True
    elif arr.ndim == 3 and arr.shape[2] == 3:
        height, width = int(arr.shape[0]), int(arr.shape[1])
        is_mono = False
    else:
        raise ValueError(f"Unsupported FITS output array shape: {arr.shape}")

    row_order_norm = row_order.strip().upper()
    if row_order_norm == "BOTTOM-UP":
        arr = arr[::-1]

    cards: list[bytes] = [
        _format_card("SIMPLE", True, "conforms to FITS standard"),
        _format_card("BITPIX", -32, "32-bit IEEE floating point"),
        _format_card("NAXIS", 2 if is_mono else 3, "number of array dimensions"),
        _format_card("NAXIS1", width),
        _format_card("NAXIS2", height),
    ]
    if not is_mono:
        cards.append(_format_card("NAXIS3", 3))
    cards.append(_format_card("EXTEND", True))
    if row_order_norm in ("BOTTOM-UP", "TOP-DOWN"):
        cards.append(_format_card("ROWORDER", row_order_norm))

    kept_cards, _ = filter_fits_header_cards(
        header_cards,
        preserve_metadata=preserve_metadata,
        strip_wcs=strip_wcs,
    )
    if not is_mono:
        kept_cards = [card for card in kept_cards if not _is_interleaved_ctype1_card(card)]
    cards.extend(kept_cards)

    cards.append(b"END".ljust(FITS_CARD_SIZE, b" "))
    header_bytes = b"".join(cards)
    header_rem = len(header_bytes) % FITS_BLOCK_SIZE
    if header_rem:
        header_bytes += b" " * (FITS_BLOCK_SIZE - header_rem)

    payload = arr if is_mono else np.transpose(arr, (2, 0, 1))
    data_bytes = np.ascontiguousarray(payload, dtype=">f4").tobytes()
    data_rem = len(data_bytes) % FITS_BLOCK_SIZE
    if data_rem:
        data_bytes += b"\x00" * (FITS_BLOCK_SIZE - data_rem)

    def _emit(handle: BinaryIO) -> None:
        handle.write(header_bytes)
        handle.write(data_bytes)

    if hasattr(destination, "write"):
        _emit(destination)  # type: ignore[arg-type]
        return
    with open(destination, "wb") as handle:
        _emit(handle)
