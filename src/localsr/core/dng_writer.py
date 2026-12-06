"""Write a Linear DNG: a demosaiced, 16-bit photo that RAW editors keep editing as a RAW file.

The file is plain TIFF structure (TIFF 6.0 with the Digital Negative 1.4 tags). The 32-bit
offsets limit it to 4 GB, about 700 megapixels: LibRaw, and so most open RAW programs, cannot
read the 64-bit form that the specification allows above that.

- IFD 0 holds a small 8-bit preview, the camera's description (make, model, colour matrix,
  as-shot white balance, baseline exposure) and pointers to the Exif IFD and the SubIFD;
- the SubIFD holds the photo: PhotometricInterpretation 34892 (LinearRaw), three 16-bit
  samples per pixel, uncompressed, in strips of about a megabyte.

Only LocalSR's own code writes it; Adobe's DNG SDK is not used. The reference is Adobe's
Digital Negative specification, version 1.7.1.0 (September 2023).

This product includes DNG technology under license by Adobe.
"""

from __future__ import annotations

import math
import re
import struct
import threading
import unicodedata
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import BinaryIO
from xml.sax.saxutils import escape

import numpy as np

from localsr.core.raw_colour import RawColour, decode_gamma_table

# TIFF field types.
_BYTE, _ASCII, _SHORT, _LONG, _RATIONAL = 1, 2, 3, 4, 5
_UNDEFINED, _SLONG, _SRATIONAL = 7, 9, 10

# The most pixel bytes a DNG holds (the offsets are 32 bits), leaving room for the tags.
MAX_PIXEL_BYTES = 4 * 1024**3 - (64 << 20)
MAX_PIXELS = MAX_PIXEL_BYTES // 6
TOO_LARGE_MESSAGE = (
    "This photo is too large for a DNG file, which holds at most 4 GB (about 700 megapixels). "
    "Choose a smaller output size or another format."
)
_STRIP_BYTES = 1 << 20
_PREVIEW_LONG_EDGE = 256
# The version of the specification the tags follow, and the oldest reader that can read the
# file (ActiveArea needs 1.1); both as Adobe's own DNG Converter writes them.
_DNG_VERSION = (1, 4, 0, 0)
_DNG_BACKWARD_VERSION = (1, 1, 0, 0)
_D65 = 21  # CalibrationIlluminant: D65 daylight.


class DngWriteError(OSError):
    """The DNG could not be written; the message is a sentence for the person who saved it."""


@dataclass(frozen=True)
class DngMetadata:
    """The descriptive tags a DNG carries from the source photo; every field may be empty."""

    make: str = ""
    model: str = ""
    lens_model: str = ""
    date_time: str = ""  # "YYYY:MM:DD HH:MM:SS"
    artist: str = ""
    copyright: str = ""
    iso: int | None = None
    exposure_time: float | None = None
    f_number: float | None = None
    focal_length: float | None = None


@dataclass(frozen=True)
class _Entry:
    tag: int
    kind: int
    values: Sequence | str | bytes

    def payload(self) -> bytes:
        kind, values = self.kind, self.values
        if kind == _ASCII:
            return ascii_text(str(values)).encode("ascii") + b"\x00"
        if kind == _UNDEFINED:
            return bytes(values)  # type: ignore[arg-type]
        if kind in (_RATIONAL, _SRATIONAL):
            code = "<II" if kind == _RATIONAL else "<ii"
            return b"".join(struct.pack(code, *_ratio(v)) for v in values)
        code = {_BYTE: "<B", _SHORT: "<H", _LONG: "<I", _SLONG: "<i"}[kind]
        return b"".join(struct.pack(code, int(v)) for v in values)

    @property
    def count(self) -> int:
        if self.kind in (_ASCII, _UNDEFINED):
            return len(self.payload())
        return len(self.values)  # type: ignore[arg-type]


def _ratio(value: float | Fraction) -> tuple[int, int]:
    fraction = Fraction(value).limit_denominator(1_000_000)
    return fraction.numerator, fraction.denominator


# Letters and signs that Unicode does not decompose into an ASCII letter and an accent.
_ASCII_FORMS = {
    "©": "(c)",
    "®": "(R)",
    "™": "(TM)",
    "ß": "ss",
    "æ": "ae",
    "Æ": "AE",
    "œ": "oe",
    "Œ": "OE",
    "ø": "o",
    "Ø": "O",
    "đ": "d",
    "Đ": "D",
    "ð": "d",
    "Ð": "D",
    "ł": "l",
    "Ł": "L",
    "þ": "th",
    "Þ": "Th",
    "–": "-",
    "—": "-",
    "‘": "'",
    "’": "'",
    "“": '"',
    "”": '"',
    "…": "...",
}


def ascii_text(text: str) -> str:
    """``text`` for a TIFF/Exif ASCII tag, which holds 7-bit characters only: © becomes (c),
    accented letters lose the accent, and what has no ASCII form becomes "?". The whole text
    goes into the XMP packet beside it (:func:`xmp_packet`)."""
    out = []
    for char in text:
        if char.isascii():
            out.append(char)
        elif char in _ASCII_FORMS:
            out.append(_ASCII_FORMS[char])
        else:
            plain = unicodedata.normalize("NFKD", char)
            plain = "".join(c for c in plain if not unicodedata.combining(c))
            out.append(plain if plain and plain.isascii() else "?")
    return "".join(out)


def xmp_packet(metadata: DngMetadata) -> bytes:
    """An XMP packet with the author, the copyright and the lens as UTF-8 text, or empty bytes
    when all of them are plain ASCII (the Exif tags then say everything)."""
    texts = (metadata.artist, metadata.copyright, metadata.lens_model)
    if all(text.isascii() for text in texts):
        return b""
    lines = []
    if metadata.artist:
        lines.append(
            f"<dc:creator><rdf:Seq><rdf:li>{escape(metadata.artist)}</rdf:li></rdf:Seq></dc:creator>"
        )
    if metadata.copyright:
        lines.append(
            "<dc:rights><rdf:Alt>"
            f'<rdf:li xml:lang="x-default">{escape(metadata.copyright)}</rdf:li>'
            "</rdf:Alt></dc:rights>"
        )
    if metadata.lens_model:
        lines.append(f"<aux:Lens>{escape(metadata.lens_model)}</aux:Lens>")
    # Control characters are not valid in XML 1.0.
    body = re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f]", "", "".join(lines))
    packet = (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:aux="http://ns.adobe.com/exif/1.0/aux/">'
        f"{body}</rdf:Description></rdf:RDF></x:xmpmeta>"
        '<?xpacket end="r"?>'
    )
    return packet.encode("utf-8")


def _ascii(tag: int, text: str) -> _Entry:
    return _Entry(tag, _ASCII, text)


class _Layout:
    """TIFF structure for entries whose values longer than four bytes are written after them."""

    inline = 4
    _entry = 12

    def ifd_size(self, entries: Sequence[_Entry]) -> int:
        return 2 + len(entries) * self._entry + self.inline

    def values_size(self, entries: Sequence[_Entry]) -> int:
        total = 0
        for entry in entries:
            size = len(entry.payload())
            if size > self.inline:
                total += size + (size & 1)
        return total

    def build(self, entries: Sequence[_Entry], offset: int) -> bytes:
        """The IFD at ``offset`` and, right after it, the values that do not fit in an entry."""
        ordered = sorted(entries, key=lambda entry: entry.tag)
        out = bytearray(struct.pack("<H", len(ordered)))
        values = bytearray()
        values_at = offset + self.ifd_size(ordered)
        for entry in ordered:
            data = entry.payload()
            out += struct.pack("<HHI", entry.tag, entry.kind, entry.count)
            if len(data) <= self.inline:
                out += data.ljust(self.inline, b"\x00")
            else:
                out += struct.pack("<I", values_at + len(values))
                values += data
                if len(data) & 1:
                    values += b"\x00"
        out += b"\x00" * self.inline  # no next IFD
        return bytes(out) + bytes(values)


def unique_camera_model(metadata: DngMetadata, colour: RawColour) -> str:
    """The name a RAW editor may look its own camera profile up by (UniqueCameraModel).

    The data is in the camera's own colours only when LibRaw's matrix for the camera agrees
    with the measured one; otherwise the name says it is not, so an editor does not swap in
    the real camera's matrix and misread the colours.
    """
    make, model = metadata.make.strip(), metadata.model.strip()
    first = make.split()[0].lower() if make else ""
    name = model if first and model.lower().startswith(first) else f"{make} {model}".strip()
    name = name or "Camera"
    return name if colour.camera_matrix else f"{name} (LocalSR)"


def camera_values(picture_rows: np.ndarray, table: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """The camera's linear 16-bit values for rows of the encoded picture (``(h, w, 3)`` uint16).

    ``table`` decodes a 16-bit code to linear sRGB divided by the brightening scale (so the
    values are the scene's own, and the DNG's baseline exposure puts the brightness back);
    ``matrix`` is linear sRGB to the camera's values. Results outside the camera's range,
    which the sRGB picture could not hold either, are clipped.
    """
    planes = [np.take(table, picture_rows[:, :, channel]) for channel in range(3)]
    out = np.empty(picture_rows.shape, dtype=np.uint16)
    for channel in range(3):
        row = matrix[channel]
        value = planes[0] * row[0]
        value += planes[1] * row[1]
        value += planes[2] * row[2]
        np.clip(value, 0.0, 1.0, out=value)
        value *= 65535.0
        np.rint(value, out=value)
        out[:, :, channel] = value
    return out


def _preview(picture: np.ndarray) -> np.ndarray:
    """A small 8-bit RGB version of the picture, for file browsers."""
    import cv2

    height, width = picture.shape[:2]
    scale = _PREVIEW_LONG_EDGE / max(height, width)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    sample = np.ascontiguousarray(
        picture[:: max(1, height // (size[1] * 4)), :: max(1, width // (size[0] * 4))]
    )
    small = cv2.resize(sample, size, interpolation=cv2.INTER_AREA)
    return np.clip(np.rint(small.astype(np.float32) / 257.0), 0, 255).astype(np.uint8)


def default_crop(colour: RawColour, width: int, height: int) -> tuple[int, int, int, int]:
    """DefaultCropOrigin and DefaultCropSize for a picture of ``width`` x ``height`` pixels: the
    maker's crop of the developed photo, scaled with the picture, or the whole picture."""
    crop = colour.default_crop
    developed_width, developed_height = colour.developed_size
    if crop is None or developed_width <= 0 or developed_height <= 0:
        return 0, 0, width, height
    scale_x, scale_y = width / developed_width, height / developed_height
    left, top = round(crop[0] * scale_x), round(crop[1] * scale_y)
    size_x = min(round(crop[2] * scale_x), width - left)
    size_y = min(round(crop[3] * scale_y), height - top)
    if size_x < 1 or size_y < 1:
        return 0, 0, width, height
    return left, top, size_x, size_y


def _photo_entries(
    width: int,
    height: int,
    rows_per_strip: int,
    offsets: list[int],
    counts: list[int],
    crop: tuple[int, int, int, int],
    ppi: int | None = None,
) -> list[_Entry]:
    entries = [
        _Entry(254, _LONG, [0]),
        _Entry(256, _LONG, [width]),
        _Entry(257, _LONG, [height]),
        _Entry(258, _SHORT, [16, 16, 16]),
        _Entry(259, _SHORT, [1]),
        _Entry(262, _SHORT, [34892]),
        _Entry(273, _LONG, offsets),
        _Entry(277, _SHORT, [3]),
        _Entry(278, _LONG, [rows_per_strip]),
        _Entry(279, _LONG, counts),
        _Entry(284, _SHORT, [1]),
        _Entry(339, _SHORT, [1, 1, 1]),
        _Entry(50713, _SHORT, [1, 1]),
        _Entry(50714, _SHORT, [0, 0, 0]),
        _Entry(50717, _SHORT, [65535, 65535, 65535]),
        _Entry(50718, _RATIONAL, [1, 1]),
        _Entry(50719, _LONG, [crop[0], crop[1]]),
        _Entry(50720, _LONG, [crop[2], crop[3]]),
        _Entry(50829, _LONG, [0, 0, height, width]),
    ]
    if ppi is not None and ppi > 0:
        entries.extend(
            [
                _Entry(282, _RATIONAL, [ppi]),
                _Entry(283, _RATIONAL, [ppi]),
                _Entry(296, _SHORT, [2]),
            ]
        )
    return entries


def _ifd0_entries(
    colour: RawColour,
    metadata: DngMetadata,
    preview_shape: tuple[int, ...],
    preview_offset: int,
    preview_bytes: int,
    ppi: int | None = None,
) -> list[_Entry]:
    entries = [
        _Entry(254, _LONG, [1]),
        _Entry(256, _LONG, [preview_shape[1]]),
        _Entry(257, _LONG, [preview_shape[0]]),
        _Entry(258, _SHORT, [8, 8, 8]),
        _Entry(259, _SHORT, [1]),
        _Entry(262, _SHORT, [2]),
        _Entry(273, _LONG, [preview_offset]),
        _Entry(274, _SHORT, [1]),
        _Entry(277, _SHORT, [3]),
        _Entry(278, _LONG, [preview_shape[0]]),
        _Entry(279, _LONG, [preview_bytes]),
        _Entry(284, _SHORT, [1]),
        _Entry(50706, _BYTE, _DNG_VERSION),
        # Deflate needs a reader of DNG 1.4 or later.
        _Entry(50707, _BYTE, _DNG_BACKWARD_VERSION),
        _ascii(50708, unique_camera_model(metadata, colour)),
        _Entry(50721, _SRATIONAL, [float(v) for v in colour.color_matrix.reshape(-1)]),
        _Entry(50728, _RATIONAL, [float(v) for v in colour.as_shot_neutral]),
        # The picture is brighter than the scene's linear values by LibRaw's scale.
        _Entry(50730, _SRATIONAL, [math.log2(colour.exposure_scale)]),
        _Entry(50778, _SHORT, [_D65]),
    ]
    if ppi is not None and ppi > 0:
        entries.extend(
            [
                _Entry(282, _RATIONAL, [ppi]),
                _Entry(283, _RATIONAL, [ppi]),
                _Entry(296, _SHORT, [2]),
            ]
        )
    for tag, text in (
        (271, metadata.make),
        (272, metadata.model),
        (306, metadata.date_time),
        (315, metadata.artist),
        (33432, metadata.copyright),
    ):
        if text:
            entries.append(_ascii(tag, text))
    xmp = xmp_packet(metadata)
    if xmp:
        entries.append(_Entry(700, _BYTE, xmp))
    return entries


def _exif_entries(metadata: DngMetadata) -> list[_Entry]:
    entries: list[_Entry] = [_Entry(36864, _UNDEFINED, b"0230")]
    if metadata.exposure_time:
        entries.append(_Entry(33434, _RATIONAL, [metadata.exposure_time]))
    if metadata.f_number:
        entries.append(_Entry(33437, _RATIONAL, [metadata.f_number]))
    if metadata.iso:
        entries.append(_Entry(34855, _SHORT, [min(int(metadata.iso), 65535)]))
    if metadata.date_time:
        entries.append(_ascii(36867, metadata.date_time))
        entries.append(_ascii(36868, metadata.date_time))
    if metadata.focal_length:
        entries.append(_Entry(37386, _RATIONAL, [metadata.focal_length]))
    if metadata.lens_model:
        entries.append(_ascii(42036, metadata.lens_model))
    return entries


def write_linear_dng(
    destination: str | Path | BinaryIO,
    picture: np.ndarray,
    colour: RawColour,
    metadata: DngMetadata,
    *,
    cancel_event: threading.Event | None = None,
    progress: Callable[[float], None] | None = None,
    ppi: int | None = None,
) -> None:
    """Write ``picture`` as a Linear DNG at ``destination``.

    ``picture`` is the finished ``(height, width, 3)`` uint16 picture as LocalSR saves it
    (LibRaw's BT.709 curve over linear sRGB, white balanced). It is converted back to the
    camera's colours one strip at a time, so memory stays a few megabytes beyond the
    picture itself.
    """
    if picture.ndim != 3 or picture.shape[2] != 3 or picture.dtype != np.uint16:
        raise DngWriteError("A DNG is written from a 16-bit colour picture.")
    height, width = int(picture.shape[0]), int(picture.shape[1])
    if height < 1 or width < 1:
        raise DngWriteError("A DNG needs a picture with pixels.")
    if height * width > MAX_PIXELS:
        raise DngWriteError(TOO_LARGE_MESSAGE)
    layout = _Layout()
    table = (decode_gamma_table() / np.float32(colour.exposure_scale)).astype(np.float32)
    matrix = colour.camera_from_srgb.astype(np.float32)
    rows_per_strip = max(1, _STRIP_BYTES // (width * 6))
    strips = -(-height // rows_per_strip)

    target_cm = (
        nullcontext(destination) if hasattr(destination, "write") else open(destination, "wb")
    )
    with target_cm as out:
        out.write(b"II" + struct.pack("<HI", 42, 0))
        preview = np.ascontiguousarray(_preview(picture))
        preview_offset = out.tell()
        out.write(preview.tobytes())

        offsets: list[int] = []
        counts: list[int] = []
        for strip in range(strips):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled while writing the DNG.")
            top = strip * rows_per_strip
            rows = np.ascontiguousarray(picture[top : top + rows_per_strip])
            data = camera_values(rows, table, matrix).astype("<u2", copy=False).tobytes()
            offsets.append(out.tell())
            counts.append(len(data))
            out.write(data)
            if progress is not None:
                progress((strip + 1) / strips)

        ifd0 = _ifd0_entries(
            colour, metadata, preview.shape, preview_offset, preview.nbytes, ppi=ppi
        )
        photo = _photo_entries(
            width,
            height,
            rows_per_strip,
            offsets,
            counts,
            default_crop(colour, width, height),
            ppi=ppi,
        )
        exif = _exif_entries(metadata)
        position = out.tell()
        # IFD 0 (with the two pointers), the Exif IFD, then the SubIFD, each with its values.
        placeholder = [_Entry(34665, _LONG, [0]), _Entry(330, _LONG, [0])]
        ifd0_total = layout.ifd_size(ifd0 + placeholder) + layout.values_size(ifd0 + placeholder)
        exif_at = position + ifd0_total
        sub_at = exif_at + layout.ifd_size(exif) + layout.values_size(exif)
        ifd0 += [_Entry(34665, _LONG, [exif_at]), _Entry(330, _LONG, [sub_at])]
        out.write(layout.build(ifd0, position))
        out.write(layout.build(exif, exif_at))
        out.write(layout.build(photo, sub_at))
        out.seek(4)
        out.write(struct.pack("<I", position))


__all__ = [
    "MAX_PIXELS",
    "TOO_LARGE_MESSAGE",
    "DngMetadata",
    "DngWriteError",
    "camera_values",
    "ascii_text",
    "default_crop",
    "unique_camera_model",
    "write_linear_dng",
    "xmp_packet",
]
