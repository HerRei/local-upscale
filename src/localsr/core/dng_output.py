"""Save a developed RAW photo's result as a Linear DNG (the glue between LibRaw and the writer)."""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any, BinaryIO

import numpy as np

from localsr.core.dng_writer import DngMetadata, write_linear_dng
from localsr.core.image_formats import require_dng_source
from localsr.core.raw_colour import RawColour, RawColourError, measure_raw_colour
from localsr.core.raw_metadata import RawMetadata, clean_text, exif_date, read_raw_metadata

_MEASURED: OrderedDict[tuple, RawColour] = OrderedDict()
_MEASURED_LIMIT = 4
_MEASURED_LOCK = threading.Lock()


def raw_colour_of(source: str | os.PathLike) -> RawColour:
    """The measured colours of the RAW photo at ``source``, measured once per file.

    A job measures the photo before it starts (so one that cannot be saved as a DNG is
    refused before any inference) and again when it saves; the second call finds the first.
    """
    status = os.stat(source)
    key = (os.fspath(source), status.st_size, status.st_mtime_ns)
    with _MEASURED_LOCK:
        found = _MEASURED.get(key)
        if found is not None:
            _MEASURED.move_to_end(key)
            return found
    try:
        found = measure_raw_colour(source)
    except RawColourError as error:
        raise ValueError(str(error)) from error
    with _MEASURED_LOCK:
        _MEASURED[key] = found
        while len(_MEASURED) > _MEASURED_LIMIT:
            _MEASURED.popitem(last=False)
    return found


def prepare_dng_source(source: str | os.PathLike | None) -> None:
    """Refuse, in a sentence and before the photo is processed, a source a DNG cannot be made
    from: not a camera RAW file, or a photo whose colours cannot be measured."""
    require_dng_source(source)
    assert source is not None
    raw_colour_of(source)


def dng_metadata(
    source: RawMetadata, safe_exif: Mapping[int, Any] | None, *, preserve_metadata: bool
) -> DngMetadata:
    """The tags a DNG carries.

    The camera's make and model always: they name the colour profile of the camera, and a
    RAW editor needs them. The date, author, copyright, lens and exposure follow the
    "preserve metadata" setting, and the date, author and copyright that LocalSR already
    reads for every format are the ones it copies. GPS, serial numbers and the maker notes
    are never copied.
    """
    if not preserve_metadata:
        return DngMetadata(make=source.make, model=source.model)
    exif = safe_exif or {}
    return DngMetadata(
        make=source.make,
        model=source.model,
        lens_model=source.lens_model,
        date_time=exif_date(exif.get(306)) or source.date_time,
        artist=clean_text(exif.get(315)) or source.artist,
        copyright=clean_text(exif.get(33432)) or source.copyright,
        iso=source.iso,
        exposure_time=source.exposure_time,
        f_number=source.f_number,
        focal_length=source.focal_length,
    )


def write_raw_dng(
    destination: str | os.PathLike | BinaryIO,
    picture: np.ndarray,
    source: str | os.PathLike,
    *,
    safe_exif: Mapping[int, Any] | None,
    preserve_metadata: bool,
    cancel_event: threading.Event | None = None,
    ppi: int | None = None,
) -> None:
    """Write the finished ``(h, w, 3)`` uint16 ``picture`` as a Linear DNG in the camera colours
    of the RAW photo at ``source``, with that photo's metadata."""
    require_dng_source(source)
    colour = raw_colour_of(source)
    metadata = dng_metadata(
        read_raw_metadata(source), safe_exif, preserve_metadata=preserve_metadata
    )
    write_linear_dng(destination, picture, colour, metadata, cancel_event=cancel_event, ppi=ppi)
