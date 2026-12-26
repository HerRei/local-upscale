"""The descriptive metadata of a camera RAW photo: date, author, camera and exposure.

Pillow reads the TIFF structure of DNG and of some other RAW containers (NEF, CR2), but not
of the rest (CR3, ARW, RAF, ORF, RW2 ...), so those photos used to lose their date and
author. LibRaw reads the date, author and exposure of every RAW it supports, and the JPEG
preview inside the file carries the camera's make and model and its copyright text.
"""

from __future__ import annotations

import io
import re
import warnings
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

EXIF_DATE_FORMAT = "%Y:%m:%d %H:%M:%S"


@dataclass(frozen=True)
class RawMetadata:
    make: str = ""
    model: str = ""
    lens_model: str = ""
    date_time: str = ""
    artist: str = ""
    copyright: str = ""
    iso: int | None = None
    exposure_time: float | None = None
    f_number: float | None = None
    focal_length: float | None = None


def clean_text(value: Any) -> str:
    """A tag's text without the padding some cameras write (NUL bytes, trailing spaces)."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            value = value.decode("latin-1")
    return str(value).replace("\x00", "").strip()


_DATE_FORM = re.compile(r"(\d{4})[:\-/](\d{2})[:\-/](\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:[.,]\d+)?")


def exif_date(value: Any) -> str:
    """``value`` as an EXIF date and time ("YYYY:MM:DD HH:MM:SS"), or "" when it is not a real
    one. Dates written with dashes or a "T" are converted; a date without a time is dropped
    rather than given a made-up time."""
    match = _DATE_FORM.fullmatch(clean_text(value))
    if match is None:
        return ""
    year, month, day, hour, minute, second = (int(part) for part in match.groups())
    try:
        stamp = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return ""
    return stamp.strftime(EXIF_DATE_FORMAT)


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _preview_exif(raw: Any) -> dict[int, Any]:
    """The EXIF of the JPEG preview inside a RAW file, as tag -> value (both IFDs)."""
    import rawpy
    from PIL import Image

    try:
        thumbnail = raw.extract_thumb()
    except Exception:  # no preview, or one LibRaw cannot extract
        return {}
    if thumbnail.format != rawpy.ThumbFormat.JPEG:
        return {}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(io.BytesIO(thumbnail.data)) as preview:
                exif = preview.getexif()
                tags: dict[int, Any] = dict(exif)
                tags.update(exif.get_ifd(0x8769))
                return tags
    except Exception:
        return {}


def _container_exif(path: str | Path) -> dict[int, Any]:
    """The descriptive tags of the file's own TIFF structure (DNG, NEF, CR2 ...), if it has one."""
    import tifffile

    try:
        with tifffile.TiffFile(path) as tiff:
            tags = tiff.pages[0].tags
            return {
                code: tags[code].value
                for code in (271, 272, 306, 315, 33432)
                if code in tags and tags[code].value
            }
    except Exception:
        return {}


def read_raw_metadata(path: str | Path) -> RawMetadata:
    """The metadata LibRaw and the preview JPEG give for the RAW photo at ``path``.

    Anything missing stays empty; a file LibRaw cannot open gives an empty result (the
    caller's own decode reports that problem).
    """
    import rawpy

    try:
        with rawpy.imread(str(path)) as raw:
            other = getattr(raw, "other", None)
            lens = getattr(raw, "lens", None)
            tags = _preview_exif(raw)
            container = _container_exif(path)
            for tag in (271, 272, 315, 33432):
                if not clean_text(tags.get(tag)) and clean_text(container.get(tag)):
                    tags[tag] = container[tag]
            if other is None and not clean_text(tags.get(306)) and clean_text(container.get(306)):
                tags[306] = container[306]
            lens_model = clean_text(getattr(lens, "model", "")) or clean_text(tags.get(42036))
            stamp = getattr(other, "timestamp", None)
            date_time = stamp.strftime(EXIF_DATE_FORMAT) if isinstance(stamp, datetime) else ""
            if stamp is not None and stamp.year < 1990:
                date_time = ""  # LibRaw's "no date" is the epoch
            iso_speed = getattr(other, "iso_speed", None)
            return RawMetadata(
                make=clean_text(tags.get(271)),
                model=clean_text(tags.get(272)),
                lens_model=lens_model,
                date_time=date_time or exif_date(tags.get(306)),
                artist=clean_text(getattr(other, "artist", "")) or clean_text(tags.get(315)),
                copyright=clean_text(tags.get(33432)),
                iso=int(iso_speed) if _positive(iso_speed) else None,
                exposure_time=_positive(getattr(other, "shutter_speed", None)),
                f_number=_positive(getattr(other, "aperture", None)),
                focal_length=_positive(getattr(other, "focal_length", None)),
            )
    except Exception:
        return RawMetadata()
