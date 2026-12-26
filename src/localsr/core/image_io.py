import errno
import io
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import warnings
import zlib
from collections.abc import Callable
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
import torch
from PIL import Image, ImageCms, ImageOps, TiffImagePlugin, UnidentifiedImageError

from localsr.core import macos_imageio, png_writer
from localsr.core import raw_denoise as raw_denoise_module
from localsr.core.disk_space import available_bytes
from localsr.core.dng_output import write_raw_dng
from localsr.core.fits_io import (
    auto_stretch,
    filter_fits_header_cards,
    fits_display_rgb,
    fits_probe_metadata,
    read_fits,
    read_fits_header,
    write_fits,
)
from localsr.core.image_formats import (
    PILLOW_INPUT_FORMATS,
    is_fits_input,
    is_raw_input,
    is_system_decoded,
    needs_raw_grey_tiff_decode,
    require_dng_source,
    require_ordinary_source,
)
from localsr.core.image_formats import (
    oriented_pillow_size as _oriented_pillow_size,
)
from localsr.core.image_io_16bit import (
    apply_exif_orientation,
    read_png_16,
    read_tiff_16,
    tiff_requires_bigtiff,
    write_png_16,
    write_png_16_strips,
    write_tiff_16,
    write_tiff_strips,
)
from localsr.core.output_publish import (
    file_identity_of_open_file,
    open_owned_temporary_verified,
    open_verified_source_bytes,
    owned_temporary,
    publish_output,
    unlink_verified_child,
)
from localsr.core.pixel_budget import MAX_INPUT_PIXELS as MAX_INPUT_PIXELS
from localsr.core.pixel_budget import TOO_LARGE_MESSAGE, require_pixel_budget
from localsr.core.raw_metadata import clean_text, read_raw_metadata
from localsr.core.vimage_resize import (
    resize_image,
    resize_rgb_chw_to_chw,
    resize_rgb_chw_to_hwc,
)


class UnreadableImageError(OSError):
    """A source LocalSR cannot read; the message is a sentence for the person who added it."""


def _unreadable(path: str | Path) -> UnreadableImageError:
    return UnreadableImageError(
        f"{Path(path).name} is damaged or is not a picture format LocalSR can read."
    )


def _is_decode_failure(error: BaseException) -> bool:
    """Whether a library raised ``error`` for bytes it could not make sense of.

    A real input/output failure (no permission, no such file, a full disk) carries an
    errno and keeps its own message; the libraries' decode failures carry none.
    """
    if isinstance(error, OSError):
        # A stop (RAW denoise checks for one between windows) is not a damaged file.
        return error.errno is None and not isinstance(
            error, (UnreadableImageError, PermissionError, InterruptedError)
        )
    return isinstance(error, (SyntaxError, EOFError, zlib.error, struct.error))


SAFE_EXIF_TAGS = frozenset({306, 315, 33432})
# Formats whose extra frames are animation frames or pages, not another view of the picture
# (a phone's JPEG also lists its depth map or gain map as a second frame).
ANIMATED_OR_PAGED_FORMATS = frozenset({"GIF", "WEBP", "PNG", "TIFF"})
# What a JPEG's single EXIF segment can hold, header included.
JPEG_EXIF_LIMIT = 65_533
_EXIF_TAG_NAMES = {306: "date", 315: "artist", 33432: "copyright"}
# 16-bit grey PNG and TIFF scans open as I;16, and some files as 32-bit I. Pillow
# converts those to 8 bits by clipping, not scaling.
WIDE_GREY_MODES = frozenset({"I;16", "I;16L", "I;16B", "I;16N", "I"})
# Pillow modes without colour.
GREY_MODES = frozenset({"1", "L", "LA", "La"}) | WIDE_GREY_MODES


def _narrow_wide_grey(
    image: Image.Image, sample_bits: int = 16, *, in_strips: bool = False
) -> Image.Image:
    """Scale 16- and 32-bit grey to 8 bits.

    Pillow's own conversion clips every value above 255, so a 16-bit scan turned
    white apart from its blackest pixels. A 32-bit I image holding only 8-bit
    values is taken as it is.
    """
    source = np.asarray(image)
    scale = 255.0 / ((1 << sample_bits) - 1) if image.mode != "I" or source.max() > 255 else 1.0
    if in_strips:
        result = np.empty(source.shape, dtype=np.uint8)
        for top in range(0, source.shape[0], 256):
            values = source[top : top + 256].astype(np.float64) * scale
            result[top : top + 256] = np.clip(np.rint(values), 0, 255).astype(np.uint8)
    else:
        values = source.astype(np.float64) * scale
        result = np.clip(np.rint(values), 0, 255).astype(np.uint8)
    narrowed = Image.fromarray(result)
    narrowed.info.update(image.info)
    return narrowed


def _extend_transparent_colours(pixels: np.ndarray, alpha: Image.Image) -> np.ndarray:
    """Fill invisible RGB from nearby visible pixels before a model can mix them into edges."""
    import cv2

    plane = np.asarray(alpha)
    if plane.min() != 0:
        return pixels
    # Keep the distance transform bounded even for large photos. A halo covers
    # the model's neighbourhood; the remaining invisible interior is immaterial.
    tile, halo = 512, 128
    height, width = plane.shape
    pixels = pixels.copy()
    for top in range(0, height, tile):
        for left in range(0, width, tile):
            bottom, right = min(top + tile, height), min(left + tile, width)
            transparent = plane[top:bottom, left:right] == 0
            if not transparent.any():
                continue
            y0, x0 = max(0, top - halo), max(0, left - halo)
            y1, x1 = min(height, bottom + halo), min(width, right + halo)
            visible = plane[y0:y1, x0:x1] != 0
            target = pixels[top:bottom, left:right]
            if not visible.any():
                target[transparent] = 0
                continue
            _, labels = cv2.distanceTransformWithLabels(
                (~visible).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL
            )
            colours = pixels[y0:y1, x0:x1][visible]
            local = labels[top - y0 : bottom - y0, left - x0 : right - x0]
            target[transparent] = colours[local[transparent] - 1]
    return pixels


_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
# Adam7 passes: first column, first row, column step, row step.
_ADAM7 = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)


def _png_scanline_bytes(source: str | Path | bytes) -> tuple[int, int] | None:
    """The bytes of scanline data a PNG's header promises, and what its IDAT chunks hold.

    Pillow reads a PNG whose compressed data ends after too few rows without an error and
    leaves the missing rows black. Returns None when the file is not one this can follow;
    the decoder then reports its own problem.
    """
    try:
        cm = io.BytesIO(source) if isinstance(source, bytes) else open(source, "rb")
        with cm as file:
            if file.read(8) != b"\x89PNG\r\n\x1a\n":
                return None
            length, kind = struct.unpack(">I4s", file.read(8))
            if kind != b"IHDR" or length < 13:
                return None
            width, height, depth, colour, _, _, interlace = struct.unpack(">IIBBBBB", file.read(13))
            file.seek(length - 13 + 4, os.SEEK_CUR)
            channels = _PNG_CHANNELS.get(colour)
            if channels is None or interlace not in (0, 1):
                return None
            bits = channels * depth
            passes = _ADAM7 if interlace else ((0, 0, 1, 1),)
            expected = 0
            for x0, y0, dx, dy in passes:
                columns, rows = -(-(width - x0) // dx), -(-(height - y0) // dy)
                if columns > 0 and rows > 0:
                    expected += rows * (1 + -(-columns * bits // 8))
            size = len(source) if isinstance(source, bytes) else os.fstat(file.fileno()).st_size
            inflated, decoder = 0, zlib.decompressobj()
            while inflated < expected:
                header = file.read(8)
                if len(header) < 8:
                    break
                length, kind = struct.unpack(">I4s", header)
                if kind == b"IEND":
                    break
                if kind != b"IDAT":
                    file.seek(length + 4, os.SEEK_CUR)
                    continue
                # The length comes from the file: read it in pieces, and never past its end.
                if length + 4 > size - file.tell():
                    break
                left = length
                while left and inflated < expected:
                    pending = file.read(min(left, 1 << 20))
                    if not pending:
                        break
                    left -= len(pending)
                    while pending and inflated < expected:
                        inflated += len(decoder.decompress(pending, 1 << 20))
                        pending = decoder.unconsumed_tail
                file.seek(left + 4, os.SEEK_CUR)
            if inflated < expected:
                inflated += len(decoder.flush())
            return expected, inflated
    except zlib.error:
        return expected, -1
    except (OSError, struct.error):
        return None


def _float_grey_to_16_bit(
    image: Image.Image, *, in_strips: bool = False
) -> tuple[Image.Image, int | None]:
    """Take a 32-bit float grey image to 16 bits, and say which range it was read as.

    Pillow's own conversion keeps float values as they are and clips them to 0..255, so
    every pixel of a 0..1 image became black. The three common conventions are told apart
    by the largest value: up to 1 is 0..1, up to 255 is 0..255, up to 65535 is 0..65535.
    The second element is the upper end of the range when it is not 0..1, else None.
    Anything beyond that, below zero or not a number has no certain meaning and is refused.
    """
    step = 256 if in_strips else image.height
    peak = 0.0
    for top in range(0, image.height, step):
        values = np.asarray(image.crop((0, top, image.width, min(top + step, image.height))))
        if not np.isfinite(values).all() or values.min() < -0.001 or values.max() > 65535.0 + 0.001:
            raise ValueError(
                "This floating-point image holds negative values, values above 65535 or "
                "not-a-number values. Only floating-point images whose values run from 0 to 1, "
                "0 to 255 or 0 to 65535 are supported; save an 8-bit or 16-bit copy first."
            )
        peak = max(peak, float(values.max()))
    scale = None if peak <= 1.001 else 255 if peak <= 255.0 + 0.001 else 65535
    result = np.empty((image.height, image.width), dtype=np.uint16)
    for top in range(0, image.height, step):
        values = np.asarray(image.crop((0, top, image.width, min(top + step, image.height))))
        result[top : top + step] = np.rint(
            np.clip(values / (scale or 1), 0.0, 1.0) * 65535.0
        ).astype(np.uint16)
    wide = Image.fromarray(result)
    wide.info.update(image.info)
    return wide, scale


def _sample_format_values(raw_format: Any) -> tuple[int, ...]:
    if raw_format is None:
        return ()
    if isinstance(raw_format, tuple):
        return tuple(int(v) for v in raw_format if isinstance(v, int))
    if isinstance(raw_format, int):
        return (raw_format,)
    return ()


_TIFF_CLASSIC_MAGICS = (b"II*\x00", b"MM\x00*")
_TIFF_BIG_MAGICS = (b"II+\x00", b"MM\x00+")
_TIFF_MAGICS = _TIFF_CLASSIC_MAGICS + _TIFF_BIG_MAGICS


def _is_tiff_header(source: str | Path | bytes) -> bool:
    try:
        if isinstance(source, bytes):
            return source[:4] in _TIFF_MAGICS
        with open(source, "rb") as file:
            return file.read(4) in _TIFF_MAGICS
    except OSError:
        return False


def _tiff_sample_formats(source: str | Path | bytes) -> tuple[int, ...]:
    """SampleFormat (tag 339) values from the first IFD of a classic or BigTIFF, or empty."""
    try:
        cm = io.BytesIO(source) if isinstance(source, bytes) else open(source, "rb")
        with cm as file:
            header = file.read(8)
            if header[:4] in _TIFF_CLASSIC_MAGICS:
                directory = TiffImagePlugin.ImageFileDirectory_v2(header)
                file.seek(directory.next)
                directory.load(file)
                return _sample_format_values(directory.get(339))
            if header[:4] in _TIFF_BIG_MAGICS:
                import tifffile

                tiff_input = io.BytesIO(source) if isinstance(source, bytes) else source
                with tifffile.TiffFile(tiff_input) as tf:
                    page = tf.pages[0]
                    tag = page.tags.get(339)
                    if tag is not None:
                        return _sample_format_values(tag.value)
                    return (int(page.sampleformat),)
            return ()
    except (OSError, SyntaxError, ValueError, TypeError, EOFError, IndexError):
        return ()


def _open_tifffile_metadata(
    source: str | Path | bytes,
    *,
    note: Callable[[str], None] | None = None,
) -> Image.Image:
    """Decode an unsigned integer TIFF Pillow cannot open (e.g. 16-bit grey+alpha or 32-bit RGB)."""
    import tifffile

    tiff_input = io.BytesIO(source) if isinstance(source, bytes) else source
    with tifffile.TiffFile(tiff_input) as tf:
        page = tf.pages[0]
        if int(page.sampleformat) != 1 or int(page.photometric) not in (0, 1, 2):
            raise UnidentifiedImageError("Unsupported TIFF pixel layout.")
        require_pixel_budget(int(page.imagewidth), int(page.imagelength))
        page_bits = int(page.bitspersample)
        if page_bits < 1 or page_bits > 32:
            raise UnidentifiedImageError("Unsupported TIFF bit depth.")
        n_frames = len(tf.pages)
        orient_tag = page.tags.get(274)
        orientation = int(orient_tag.value) if orient_tag is not None else 1
        icc_tag = page.tags.get(34675)
        icc_bytes = bytes(icc_tag.value) if icc_tag is not None else None
        exif = Image.Exif()
        exif[274] = 1
        for tag_id in SAFE_EXIF_TAGS:
            tag = page.tags.get(tag_id)
            if tag is not None and isinstance(tag.value, str):
                exif[tag_id] = tag.value
    pixels16 = read_tiff_16(source, sample_bits=page_bits, note=note)
    oriented = apply_exif_orientation(pixels16, orientation)
    img = _uint16_array_to_pillow(oriented)
    img.format = "TIFF"
    img.info["_decoded_tiff16"] = oriented
    img.info["_decoded_tiff_bits"] = page_bits
    if n_frames > 1:
        img.n_frames = n_frames
    if icc_bytes:
        img.info["icc_profile"] = icc_bytes
    img.info["exif"] = exif.tobytes()
    return img


def _is_float_tiff(source: str | Path | bytes) -> bool:
    """Whether a file Pillow cannot identify is a TIFF with floating-point samples."""
    return 3 in _tiff_sample_formats(source)  # SampleFormat: IEEE floating point


def _is_signed_tiff(source: str | Path | bytes) -> bool:
    """Whether a file Pillow cannot identify is a TIFF with signed integer samples."""
    return 2 in _tiff_sample_formats(source)  # SampleFormat: signed integer


def _needs_tifffile_8bit_decode(
    metadata_img: Image.Image,
    *,
    path: str,
    orientation: int,
    raw_bits: Any,
    sample_bits: int,
) -> bool:
    """Whether an 8-bit/preview TIFF load must bypass Pillow's pixel decoder."""
    if (
        metadata_img.format != "TIFF"
        or metadata_img.mode == "F"
        or is_system_decoded(path)
        or "_decoded_tiff16" in metadata_img.info
    ):
        return False
    tags = getattr(metadata_img, "tag_v2", {})
    photometric = tags.get(262)
    if metadata_img.mode == "CMYK" or photometric not in (None, 0, 1, 2):
        return False
    if needs_raw_grey_tiff_decode(metadata_img, orientation):
        return True
    has_wide_samples = (isinstance(raw_bits, int) and raw_bits > 8) or (
        isinstance(raw_bits, tuple) and any(b > 8 for b in raw_bits)
    )
    if not has_wide_samples:
        return False
    if metadata_img.mode.startswith("I;16") and orientation in (5, 6, 7, 8):
        return True
    if tags.get(284) == 2:
        # Pillow misreads wide planar-separate TIFFs (garbling RGB bytes or failing on alpha).
        return True
    if sample_bits > 16:
        # Pillow opens unsigned 32-bit grayscale TIFFs as signed int32 ("I"), wrapping >= 2^31.
        return True
    return False


def _uint16_array_to_pillow(arr: np.ndarray) -> Image.Image:
    """Convert a uint16 array from read_tiff_16 into a Pillow image for the 8-bit path."""
    if arr.ndim == 2:
        return Image.fromarray(arr)
    narrowed = np.clip(np.rint(arr.astype(np.float64) * (255.0 / 65535.0)), 0, 255).astype(np.uint8)
    mode = {2: "LA", 3: "RGB", 4: "RGBA"}.get(arr.shape[2])
    if mode is None:
        raise OSError("Unsupported TIFF channel layout.")
    return Image.fromarray(narrowed, mode=mode)


@lru_cache(maxsize=1)
def _srgb_gray_profile_bytes() -> bytes:
    """Minimal ICC v2 Gray profile with the sRGB transfer curve and D50 PCS white point."""
    x = np.linspace(0.0, 1.0, 4096, dtype=np.float64)
    linear = np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)
    lut = np.clip(np.rint(linear * 65535.0), 0, 65535).astype(">u2").tobytes()
    ktrc = b"curv\0\0\0\0" + struct.pack(">I", 4096) + lut
    d50 = struct.pack(">3i", round(0.9642 * 65536), 65536, round(0.8249 * 65536))
    desc = b"desc\0\0\0\0" + struct.pack(">I", 10) + b"sRGB Gray\0" + b"\0" * 67
    tags = [(b"desc", desc), (b"wtpt", b"XYZ \0\0\0\0" + d50), (b"kTRC", ktrc)]
    offset = 128 + 4 + 12 * len(tags)
    table, body = struct.pack(">I", len(tags)), b""
    for signature, payload in tags:
        payload += b"\0" * (-len(payload) % 4)
        table += signature + struct.pack(">II", offset + len(body), len(payload))
        body += payload
    header = struct.pack(">I", offset + len(body)) + b"lcms" + bytes([2, 0x10, 0, 0])
    header += b"mntrGRAYXYZ " + struct.pack(">6H", 2026, 1, 1, 0, 0, 0) + b"acspAPPL"
    header += b"\0" * 24 + d50 + b"lcms" + b"\0" * 44
    return header + table + body


def _gray_icc_to_srgb_lut(source: ImageCms.ImageCmsProfile) -> np.ndarray:
    """65536-entry uint16 LUT mapping a GRAY ICC profile to 16-bit sRGB codes."""
    dst = ImageCms.ImageCmsProfile(io.BytesIO(_srgb_gray_profile_bytes()))
    transform = ImageCms.buildTransform(
        source, dst, "I;16", "I;16", flags=ImageCms.Flags.NOOPTIMIZE
    )
    ramp = np.arange(65536, dtype=np.uint16).reshape(1, 65536)
    return np.asarray(ImageCms.applyTransform(Image.fromarray(ramp), transform))[0]


def _to_srgb(
    image: Image.Image, source: ImageCms.ImageCmsProfile, srgb: ImageCms.ImageCmsProfile
) -> Image.Image:
    """Convert pixels through their embedded profile to sRGB.

    profileToProfile keeps the input mode unless told otherwise, and a grey,
    palette or CMYK image cannot hold sRGB: those transforms failed, and their
    profile was ignored. Such images now convert to RGB, keeping any alpha.
    """
    if image.mode in ("RGB", "RGBA"):
        return ImageCms.profileToProfile(image, source, srgb)
    alpha = None
    if image.mode in ("LA", "PA") or (image.mode == "P" and "transparency" in image.info):
        with_alpha = image.convert("LA" if image.mode == "LA" else "RGBA")
        alpha = with_alpha.getchannel("A")
        image = with_alpha.convert("L" if image.mode == "LA" else "RGB")
    elif image.mode == "P":
        image = image.convert("RGB")
    elif image.mode == "1":
        image = image.convert("L")
    converted = ImageCms.profileToProfile(image, source, srgb, outputMode="RGB")
    if alpha is not None:
        converted.putalpha(alpha)
    return converted


def _has_wide_tiff_bits(raw_bits: Any) -> bool:
    return (isinstance(raw_bits, int) and raw_bits > 8) or (
        isinstance(raw_bits, tuple) and any(isinstance(b, int) and b > 8 for b in raw_bits)
    )


def _decode_with_macos(
    path: str, *, bit_depth: int = 8, source_bytes: bytes | None = None
) -> Image.Image:
    """Decode HEIC/HEIF or JPEG XL with macOS (ImageIO, through /usr/bin/sips).

    LocalSR ships no HEVC decoder: Apple licenses its own for apps that use the
    system API. sips applies the orientation to the pixels and keeps the colour
    profile and the descriptive EXIF tags; a 10-bit photo arrives as a 16-bit
    TIFF that Pillow reads as 8-bit RGBA unless bit_depth=16 reads it via tifffile.
    When ``source_bytes`` is supplied, those already-verified bytes are staged into
    our private temporary directory so ``sips`` never reopens the caller's pathname.
    """
    with tempfile.TemporaryDirectory(prefix="localsr-decode-") as work:
        if source_bytes is not None:
            suffix = Path(path).suffix or ".heic"
            source_input = Path(work) / f"input{suffix}"
            source_input.write_bytes(source_bytes)
            sips_input = str(source_input)
        else:
            sips_input = str(Path(path).resolve())
        target = Path(work) / "decoded.tiff"
        try:
            result = subprocess.run(
                [
                    "/usr/bin/sips",
                    "-s",
                    "format",
                    "tiff",
                    sips_input,
                    "--out",
                    str(target),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=300,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise UnreadableImageError(
                f"macOS could not decode {Path(path).name}: {error}"
            ) from error
        if result.returncode != 0 or not target.is_file():
            # sips ends an error with a pointer to its manual, which says nothing.
            detail = [
                line
                for line in (result.stderr or result.stdout).strip().splitlines()
                if not line.startswith("Try '")
            ]
            raise UnreadableImageError(
                f"macOS could not decode {Path(path).name}"
                + (f": {detail[-1][:200]}" if detail else ".")
            )
        try:
            image = Image.open(io.BytesIO(target.read_bytes()), formats=("TIFF",))
            raw_orientation = int(image.getexif().get(274, 1) or 1)
            image.load()
            raw_bits = getattr(image, "tag_v2", {}).get(258)
            has_wide = _has_wide_tiff_bits(raw_bits) or image.mode in (
                "I;16",
                "I;16L",
                "I;16B",
                "I;16N",
            )
            image.info["_decoded_tiff_bits"] = 16 if has_wide else 8
            if bit_depth == 16 and has_wide:
                image.info["_decoded_tiff16"] = apply_exif_orientation(
                    read_tiff_16(target), raw_orientation
                )
        except (OSError, SyntaxError, EOFError, ValueError) as error:
            # sips reports success for some truncated files and writes a broken TIFF.
            raise UnreadableImageError(
                f"macOS could not decode {Path(path).name}: the file looks damaged."
            ) from error
    if image.mode == "RGBA" and image.getchannel("A").getextrema() == (255, 255):
        # sips always writes an alpha channel; an opaque one is not transparency.
        icc, exif = image.info.get("icc_profile"), image.getexif()
        raw16 = image.info.pop("_decoded_tiff16", None)
        decoded_bits = image.info.get("_decoded_tiff_bits")
        image = image.convert("RGB")
        if icc:
            image.info["icc_profile"] = icc
        if decoded_bits is not None:
            image.info["_decoded_tiff_bits"] = decoded_bits
        if raw16 is not None and raw16.ndim == 3 and raw16.shape[2] == 4:
            image.info["_decoded_tiff16"] = np.ascontiguousarray(raw16[:, :, :3])
        elif raw16 is not None:
            image.info["_decoded_tiff16"] = raw16
        image.getexif().update(exif)
    return image


def _preview_size(width: int, height: int, maximum: int) -> tuple[int, int]:
    if max(width, height) <= maximum:
        return width, height
    aspect = width / height
    if width <= height:
        target = maximum * aspect
        return max(
            min(math.floor(target), math.ceil(target), key=lambda n: abs(aspect - n / maximum)), 1
        ), maximum
    target = maximum / aspect
    return maximum, max(
        min(
            math.floor(target),
            math.ceil(target),
            key=lambda n: abs(aspect - maximum / n) if n else float("inf"),
        ),
        1,
    )


def _png_header_bits(source: str | Path | bytes) -> int:
    """Bit depth per sample from a PNG's IHDR chunk (8 or 16)."""
    try:
        if isinstance(source, bytes):
            header = source[:29]
        else:
            with open(source, "rb") as file:
                header = file.read(29)
        if len(header) >= 29 and header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR":
            depth = header[24]
            if depth == 16:
                return 16
    except OSError:
        pass
    return 8


def _avif_sample_bits(source: str | Path | bytes) -> int:
    """The bits per sample an AVIF's `pixi` box names, 8 when it names none. The box sits in
    the file's `meta` box near its start; Pillow's AVIF decoder always delivers 8 bits."""
    try:
        if isinstance(source, bytes):
            head = source[: 1 << 20]
        else:
            with open(source, "rb") as file:
                head = file.read(1 << 20)
    except OSError:
        return 8
    at = head.find(b"pixi")
    if at < 0 or len(head) <= at + 9:
        return 8
    channels = head[at + 8]
    bits = [b for b in head[at + 9 : at + 9 + channels] if 0 < b <= 16]
    return max(bits) if bits else 8


def _avif_nclx_profile(source: str | Path | bytes) -> bytes | None:
    """The ICC profile an AVIF without one implies by its `colr nclx` box (Display P3 or
    BT.2020), ``None`` for sRGB-like, HDR or unnamed colours. Pillow ignores the box."""
    from .nclx_profile import avif_nclx, nclx_profile

    try:
        if isinstance(source, bytes):
            head = source[: 1 << 20]
        else:
            with open(source, "rb") as file:
                head = file.read(1 << 20)
    except OSError:
        return None
    named = avif_nclx(head)
    return nclx_profile(*named) if named else None


def _read_avif_wide(source: str | Path | bytes, width: int, height: int) -> np.ndarray | None:
    """A high-bit-depth AVIF as float32 RGB in 0..1, through the AV1 decoder LocalSR ships for
    video, in the colours its video frames get. None when this way does not fit the file (an
    alpha or grid image, HDR, another size than Pillow reads): the 8-bit decode then stays."""
    import av

    from .video_io import _frame_rgb

    options = {"max_pixels": str(MAX_INPUT_PIXELS)}
    try:
        if isinstance(source, bytes):
            # FFmpeg reads AVIF (an ISO-BMFF HEIF file) with its mov/mp4 demuxer; "avif" is
            # only a muxer, and the bundled FFmpeg has no format of that name at all (PA-05).
            opened = av.open(io.BytesIO(source), format="mov", options=options)
        else:
            opened = av.open(str(source), options={**options, "protocol_whitelist": "file"})
    except (av.FFmpegError, OSError, ValueError):
        return None
    with opened as container:
        streams = container.streams.video
        if len(streams) != 1:
            return None
        stream = streams[0]
        if getattr(stream.codec_context, "color_trc", None) in (16, 18):
            return None
        try:
            frame = next(container.decode(stream))
            # FFmpeg turns the AVIF's irot/imir boxes into a display matrix and would rotate
            # the frame; Pillow reports the same boxes as the EXIF orientation the caller
            # applies, so the frame is taken as stored.
            rgb = _frame_rgb(
                stream, frame, "tone_map", high_depth=True, display_transform=(0, False)
            )
        except (StopIteration, av.FFmpegError, ValueError):
            return None
    if rgb.ndim != 3 or rgb.shape[:2] != (height, width) or rgb.shape[2] != 3:
        return None
    return np.clip(rgb, 0.0, 1.0).astype(np.float32, copy=False)


def _detect_source_format_and_bits(
    path: str | Path,
    metadata_img: Image.Image | None,
    *,
    is_raw: bool,
    raw_bits: Any,
    verified_bytes: bytes | None = None,
) -> tuple[str, int]:
    """Return ``(source_format, bits)`` (8, 16, or 32) for C4 probe metadata."""
    if is_raw:
        return "raw", 16
    if is_system_decoded(path):
        fmt = "jxl" if Path(path).suffix.lower() == ".jxl" else "heic"
        decoded_bits = (
            metadata_img.info.get("_decoded_tiff_bits") if metadata_img is not None else None
        )
        if isinstance(decoded_bits, int):
            return fmt, 16 if decoded_bits > 8 else 8
        has_wide = _has_wide_tiff_bits(raw_bits)
        return fmt, 16 if has_wide else 8
    if metadata_img is None:
        return Path(path).suffix.lstrip(".").lower() or "image", 8
    fmt = (metadata_img.format or Path(path).suffix.lstrip(".") or "image").lower()
    if fmt == "png":
        return "png", _png_header_bits(verified_bytes if verified_bytes is not None else path)
    if fmt == "avif":
        return "avif", _avif_sample_bits(verified_bytes if verified_bytes is not None else path)
    if fmt == "tiff":
        max_bits = 0
        if isinstance(raw_bits, tuple) and raw_bits:
            max_bits = max(int(b) for b in raw_bits if isinstance(b, int))
        elif isinstance(raw_bits, int):
            max_bits = raw_bits
        if metadata_img.mode in ("F", "I") or max_bits >= 32:
            return "tiff", 32
        if max_bits > 8 or metadata_img.mode in ("I;16", "I;16L", "I;16B", "I;16N"):
            return "tiff", 16
        return "tiff", 8
    if metadata_img.mode in ("F", "I"):
        return fmt, 32
    if metadata_img.mode in ("I;16", "I;16L", "I;16B", "I;16N"):
        return fmt, 16
    return fmt, 8


def probe_source_bits(
    path: str | Path,
    *,
    expected_source_file_identity: dict[str, int] | None = None,
) -> int:
    """Source sample bit depth (8, 16, or 32) for resolving ``photo_bit_depth='auto'``."""
    if is_raw_input(path):
        return 16
    verified_bytes = (
        open_verified_source_bytes(path, expected_source_file_identity)
        if expected_source_file_identity is not None
        else None
    )
    if is_fits_input(path):
        source: str | Path | bytes = verified_bytes if verified_bytes is not None else path
        return read_fits_header(source, name=Path(path).name).bits
    if is_system_decoded(path):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                if verified_bytes is not None:
                    img = _decode_with_macos(str(path), source_bytes=verified_bytes)
                else:
                    require_ordinary_source(path)
                    img = open_image(path)
                with img:
                    raw_bits = getattr(img, "tag_v2", {}).get(258)
                    return _detect_source_format_and_bits(
                        path,
                        img,
                        is_raw=False,
                        raw_bits=raw_bits,
                        verified_bytes=verified_bytes,
                    )[1]
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            return 8
    source_obj: str | Path | bytes = verified_bytes if verified_bytes is not None else path
    if Path(path).suffix.lower() == ".png":
        return _png_header_bits(source_obj)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            if verified_bytes is not None:
                with Image.open(io.BytesIO(verified_bytes), formats=PILLOW_INPUT_FORMATS) as img:
                    raw_bits = getattr(img, "tag_v2", {}).get(258)
                    return _detect_source_format_and_bits(
                        path, img, is_raw=False, raw_bits=raw_bits, verified_bytes=verified_bytes
                    )[1]
            with Image.open(path, formats=PILLOW_INPUT_FORMATS) as img:
                raw_bits = getattr(img, "tag_v2", {}).get(258)
                return _detect_source_format_and_bits(path, img, is_raw=False, raw_bits=raw_bits)[1]
    except UnidentifiedImageError:
        if _is_tiff_header(source_obj):
            try:
                import tifffile

                tiff_input = io.BytesIO(source_obj) if isinstance(source_obj, bytes) else source_obj
                with tifffile.TiffFile(tiff_input) as tf:
                    bits = int(tf.pages[0].bitspersample)
                    return 32 if bits >= 32 else 16 if bits > 8 else 8
            except Exception:  # noqa: BLE001
                return 8
        return 8
    except (OSError, SyntaxError, ValueError):
        return 8


def resolve_output_bit_depth(
    output_format: str,
    *,
    output_bit_depth: int | None = None,
    photo_bit_depth: str | None = None,
    source_path: str | Path | None = None,
    source_bits: int | None = None,
    expected_source_file_identity: dict[str, int] | None = None,
) -> int:
    """Resolve effective pipeline/output bit depth (8 or 16) from C6 settings."""
    fmt = output_format.lower()
    if fmt == "dng":
        return 16
    if fmt == "fits":
        return 16
    if fmt not in ("png", "tif", "tiff"):
        if output_bit_depth is not None:
            return int(output_bit_depth)
        if photo_bit_depth == "16":
            return 16
        return 8
    if photo_bit_depth is None:
        return int(output_bit_depth) if output_bit_depth is not None else 8
    if photo_bit_depth == "16":
        return 16
    if photo_bit_depth == "8":
        return 8
    if photo_bit_depth == "auto":
        bits = source_bits
        if bits is None and source_path is not None:
            bits = probe_source_bits(
                source_path, expected_source_file_identity=expected_source_file_identity
            )
        # A 10- or 12-bit source (AVIF) is high bit depth too.
        return 16 if (bits or 8) > 8 else 8
    raise ValueError("photo_bit_depth must be 'auto', '8' or '16'.")


def load_preview(
    path: str,
    max_dimension: int,
    *,
    expected_source_file_identity: dict[str, int] | None = None,
    fits_stretch: str = "auto",
) -> tuple[np.ndarray, int, int]:
    """Decode a bounded RGB preview and return the oriented source dimensions."""
    maximum = max(64, min(2048, int(max_dimension)))
    manager = ImageManager()
    try:
        result = manager._load(
            path,
            preview_dimension=maximum,
            expected_source_file_identity=expected_source_file_identity,
            fits_stretch=fits_stretch,
        )
    except Exception as error:
        if _is_decode_failure(error):
            raise _unreadable(path) from error
        raise
    return result["pixels"], result["width"], result["height"]


def probe_image_preview(
    path: str,
    max_dimension: int,
    *,
    expected_source_file_identity: dict[str, int] | None = None,
    fits_stretch: str = "auto",
) -> dict[str, Any]:
    """Decode a bounded preview plus C4 photo metadata (``source_format``, ``bits``, ``fits``)."""
    maximum = max(64, min(2048, int(max_dimension)))
    manager = ImageManager()
    try:
        result = manager._load(
            path,
            preview_dimension=maximum,
            expected_source_file_identity=expected_source_file_identity,
            fits_stretch=fits_stretch,
        )
    except Exception as error:
        if _is_decode_failure(error):
            raise _unreadable(path) from error
        raise
    alpha = result.get("alpha")
    if alpha is not None and alpha.min() == 255:
        alpha = None
    probed: dict[str, Any] = {
        "pixels": result["pixels"],
        "alpha": alpha,
        "width": result["width"],
        "height": result["height"],
        "frame_count": int(result.get("frame_count", 1)),
        "source_format": result.get("source_format"),
        "bits": result.get("bits"),
    }
    if result.get("fits") is not None:
        probed["fits"] = result["fits"]
    return probed


def load_preview_probe(
    path: str,
    max_dimension: int,
    *,
    expected_source_file_identity: dict[str, int] | None = None,
    fits_stretch: str = "auto",
) -> tuple[np.ndarray, np.ndarray | None, int, int, int]:
    """`load_preview` with the preview's 8-bit alpha plane (height x width), or None when no
    pixel of the picture is transparent, and the frame or page count (1 for still images)."""
    probed = probe_image_preview(
        path,
        max_dimension,
        expected_source_file_identity=expected_source_file_identity,
        fits_stretch=fits_stretch,
    )
    return (
        probed["pixels"],
        probed["alpha"],
        probed["width"],
        probed["height"],
        probed["frame_count"],
    )


def source_size(path: str) -> tuple[int, int]:
    """The oriented pixel size of a photo, from its header where the format allows."""
    if is_fits_input(path):
        header = read_fits_header(path, name=Path(path).name)
        return header.width, header.height
    if not (is_raw_input(path) or is_system_decoded(path)):
        try:
            with warnings.catch_warnings():
                # Up to LocalSR's own limit (twice Pillow's warning size) a big photo opens.
                warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                with Image.open(path, formats=PILLOW_INPUT_FORMATS) as image:
                    orientation = int(image.getexif().get(274, 1) or 1)
                    width, height = _oriented_pillow_size(image, orientation)
            return width, height
        except Image.DecompressionBombError as error:
            raise ValueError(TOO_LARGE_MESSAGE) from error
        except (OSError, SyntaxError, ValueError):
            pass  # The full decoder says what is wrong with the file.
    if is_raw_input(path):
        return _raw_size(path)
    _, width, height = load_preview(path, 64)
    return width, height


def _raw_size(path: str) -> tuple[int, int]:
    """The oriented size LibRaw develops a RAW photo to, from the file's sizes (no development)."""
    import rawpy

    try:
        with rawpy.imread(path) as raw:
            width, height = raw.sizes.width, raw.sizes.height
            require_pixel_budget(width, height)
            require_pixel_budget(raw.sizes.raw_width, raw.sizes.raw_height)
            if raw.sizes.flip in (5, 6):
                width, height = height, width
            return width, height
    except Exception as error:
        if isinstance(error, getattr(rawpy, "LibRawError", ())):
            raise _unreadable(path) from error
        raise


def require_output_bit_depth(format: str, output_bit_depth: int) -> None:
    if output_bit_depth not in (8, 16):
        raise ValueError("Output bit depth must be 8 or 16.")
    fmt = format.lower()
    if fmt == "dng":
        if output_bit_depth != 16:
            raise ValueError("DNG output is always 16-bit.")
        return
    if fmt == "fits":
        return
    if output_bit_depth == 16 and fmt not in ("png", "tif", "tiff"):
        raise ValueError("16-bit output is only supported for PNG and TIFF images.")


def require_output_format(format: str, output_bit_depth: int = 8) -> None:
    """Fail before any inference when this computer cannot write ``format``."""
    require_output_bit_depth(format, output_bit_depth)
    if format.lower() == "heic" and sys.platform != "darwin":
        raise ValueError("HEIC output needs macOS, which provides the HEIC encoder.")


def _encode_with_macos(
    image: Image.Image, destination: Path | BinaryIO, quality: int, **kwargs: Any
) -> None:
    """Write HEIC with macOS ImageIO (in-process when available, else through /usr/bin/sips).

    LocalSR ships no HEVC encoder: Apple licenses its own for apps that use the system
    API. When the fast export path is enabled, CoreGraphics/ImageIO encodes directly from
    memory without writing an intermediate uncompressed TIFF or spawning ``sips``; otherwise
    (or if ImageIO declines the image) Pillow writes a lossless TIFF inside a private
    temporary directory and ``sips`` turns it into HEIC there.
    """
    require_output_format("heic")
    if png_writer.fast_export_enabled("LOCALSR_HEIC_IMAGEIO"):
        if macos_imageio.encode_heic(
            image,
            destination,
            quality,
            icc_profile=kwargs.get("icc_profile"),
            exif=kwargs.get("exif"),
            dpi=kwargs.get("dpi"),
        ):
            return
    with tempfile.TemporaryDirectory(prefix="localsr-encode-") as work:
        source = Path(work) / "source.tiff"
        streaming = hasattr(destination, "write")
        sips_out = Path(work) / "encoded.heic" if streaming else Path(destination)
        # Uncompressed: the file lives only until sips has read it, and deflate took
        # about 1.1 of 1.6 s for a 24 MP photo (sips also reads it twice as fast).
        image.save(source, format="TIFF", compression="raw", **kwargs)
        try:
            result = subprocess.run(
                [
                    "/usr/bin/sips",
                    "-s",
                    "format",
                    "heic",
                    "-s",
                    "formatOptions",
                    str(max(1, min(100, int(quality)))),
                    str(source),
                    "--out",
                    str(sips_out),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=300,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise OSError(f"macOS could not write the HEIC image: {error}") from error
        if result.returncode != 0 or not sips_out.is_file() or sips_out.stat().st_size == 0:
            if not streaming:
                sips_out.unlink(missing_ok=True)
            raw_output = (result.stderr or "") + "\n" + (result.stdout or "")
            lowered = raw_output.lower()
            if "no space left on device" in lowered or "out of space" in lowered:
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(sips_out))
            out_dir = Path(work) if streaming else Path(destination).parent
            probe_bytes = max(262_144, source.stat().st_size)
            try:
                should_probe = available_bytes(out_dir) < max(16 * 1024 * 1024, probe_bytes)
            except OSError:
                should_probe = False
            if should_probe:
                probe_fd: int | None = None
                probe_path: Path | None = None
                try:
                    probe_fd, raw_probe = tempfile.mkstemp(
                        prefix=".localsr-heic-probe-", suffix=".tmp", dir=out_dir
                    )
                    probe_path = Path(raw_probe)
                    chunk = b"\0" * min(262_144, probe_bytes)
                    remaining = probe_bytes
                    while remaining > 0:
                        step = min(len(chunk), remaining)
                        os.write(probe_fd, chunk[:step])
                        remaining -= step
                except OSError as probe_err:
                    if probe_err.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
                        raise OSError(
                            probe_err.errno, os.strerror(probe_err.errno), str(sips_out)
                        ) from None
                finally:
                    if probe_fd is not None:
                        try:
                            os.close(probe_fd)
                        except OSError:
                            pass
                    if probe_path is not None:
                        probe_path.unlink(missing_ok=True)
            detail = (result.stderr or result.stdout).strip().splitlines()
            raise OSError(
                "macOS could not write the HEIC image"
                + (f": {detail[-1][:200]}" if detail else ".")
            )
        if streaming:
            with open(sips_out, "rb") as src_f:
                shutil.copyfileobj(src_f, destination, length=1 << 20)


def open_image(
    path: str | Path,
    *,
    bit_depth: int = 8,
    expected_source_file_identity: dict[str, int] | None = None,
) -> Image.Image:
    """Open a still image: through macOS for HEIC/HEIF and JPEG XL, else Pillow."""
    verified_bytes = (
        open_verified_source_bytes(path, expected_source_file_identity)
        if expected_source_file_identity is not None
        else None
    )
    if is_system_decoded(path):
        kw: dict[str, Any] = {}
        if bit_depth == 16:
            kw["bit_depth"] = 16
        if verified_bytes is not None:
            kw["source_bytes"] = verified_bytes
        return _decode_with_macos(str(path), **kw)
    if verified_bytes is not None:
        return Image.open(io.BytesIO(verified_bytes), formats=PILLOW_INPUT_FORMATS)
    return Image.open(path, formats=PILLOW_INPUT_FORMATS)


def open_photo(
    path: str | Path,
    *,
    expected_source_file_identity: dict[str, int] | None = None,
    fits_stretch: str = "auto",
) -> Image.Image:
    """Open any supported still image as pixels: camera RAW is developed by LibRaw."""
    if is_fits_input(path):
        verified_bytes = (
            open_verified_source_bytes(path, expected_source_file_identity)
            if expected_source_file_identity is not None
            else None
        )
        fits_img = read_fits(
            verified_bytes if verified_bytes is not None else path, name=Path(path).name
        )
        return Image.fromarray(fits_display_rgb(fits_img, stretch=fits_stretch))
    if is_raw_input(path):
        verified_bytes = (
            open_verified_source_bytes(path, expected_source_file_identity)
            if expected_source_file_identity is not None
            else None
        )
        return Image.fromarray(_develop_raw(str(path), source_bytes=verified_bytes))
    return open_image(path, expected_source_file_identity=expected_source_file_identity)


def _develop_raw(
    path: str,
    output_bps: int = 8,
    *,
    preview_dimension: int | None = None,
    check_budget: bool = True,
    source_bytes: bytes | None = None,
    monochrome_out: list[bool] | None = None,
) -> Any:
    # Keep LibRaw out of the GUI process. ImageManager is instantiated by the
    # isolated worker for real jobs, and the import occurs only for RAW input.
    import rawpy

    raw_input: str | io.BytesIO = io.BytesIO(source_bytes) if source_bytes is not None else path
    try:
        with rawpy.imread(raw_input) as raw:
            if check_budget:
                require_pixel_budget(raw.sizes.width, raw.sizes.height)
                require_pixel_budget(raw.sizes.raw_width, raw.sizes.raw_height)
            options = {}
            if preview_dimension is not None:
                width, height = raw.sizes.width, raw.sizes.height
                if raw.sizes.flip in (5, 6):
                    width, height = height, width
                # Half size bins 2x2 photosites instead of demosaicing, which looks softer
                # than a developed image; only a further 2x reduction hides that, and a
                # softer original would flatter the upscaled result beside it.
                options["half_size"] = max(width, height) >= preview_dimension * 4
            pixels = raw.postprocess(
                **options,
                use_camera_wb=True,
                use_auto_wb=False,
                output_color=rawpy.ColorSpace.sRGB,
                output_bps=output_bps,
            )
            is_mono = (
                getattr(raw, "num_colors", 3) == 1
                or pixels.ndim == 2
                or (pixels.ndim == 3 and pixels.shape[2] == 1)
            )
            if pixels.ndim == 2:
                pixels = np.repeat(pixels[:, :, np.newaxis], 3, axis=2)
            elif pixels.ndim == 3 and pixels.shape[2] == 1:
                pixels = np.repeat(pixels, 3, axis=2)
            if monochrome_out is not None:
                monochrome_out.append(bool(is_mono))
            return (pixels, width, height) if preview_dimension is not None else pixels
    except Exception as error:
        # LibRaw's own errors are bytes such as b'Input/output error'.
        if isinstance(error, getattr(rawpy, "LibRawError", ())):
            raise _unreadable(path) from error
        raise


def open_dng_result(path: str | Path, *, max_dimension: int | None = None) -> Any:
    """A DNG that LocalSR saved, as the picture LibRaw develops from it.

    The DNG's own preview is a small thumbnail, so an export is developed like a RAW photo.
    With ``max_dimension`` it returns ``(pixels, width, height)``: a picture of about that
    size (LibRaw halves the sensor for a large result) and the full size of the result,
    with no pixel limit, since the result is a file LocalSR wrote. Without it, the full
    picture, as the source limit allows, for Compare.
    """
    if max_dimension is None:
        # Read the size from the file's tags first: LibRaw would load every pixel of a very
        # large result before the pixel limit could refuse it.
        pixels = _dng_pixel_count(path)
        if pixels is not None and pixels > MAX_INPUT_PIXELS:
            raise ValueError(
                f"This DNG has {round(pixels / 1_000_000)} megapixels, which is more than "
                f"Compare shows at full size ({round(MAX_INPUT_PIXELS / 1_000_000)}). "
                "The saved file is not affected: open it in a RAW editor."
            )
        return Image.fromarray(_develop_raw(str(path)))
    return _develop_raw(str(path), preview_dimension=max_dimension, check_budget=False)


def _dng_pixel_count(path: str | Path) -> int | None:
    """The pixel count of the photo in a DNG that LocalSR wrote (its SubIFD), from the tags."""
    import tifffile

    try:
        with tifffile.TiffFile(path) as tiff:
            first = tiff.pages[0]
            page = first.pages[0] if first.subifds else first
            return int(page.shape[0]) * int(page.shape[1])
    except Exception:
        return None


def _webp_method() -> int:
    """libwebp compression effort (0-6). Defaults to 4 (libwebp's default, ~2.4x faster than 6)."""
    override = os.environ.get("LOCALSR_WEBP_METHOD")
    if override is not None and override.strip() != "":
        try:
            return max(0, min(6, int(override.strip())))
        except ValueError:
            pass
    return 4 if png_writer.fast_export_enabled() else 6


def _save_png(
    picture: Any,
    target: BinaryIO | Path,
    options: dict,
    cancel_event,
    *,
    precompressed: png_writer.StripPrecompressor | None = None,
) -> None:
    """Write a PNG to an open file or a path: a PlanesPicture (or large RGB/RGBA picture when
    fast PNG export is enabled) with the strip writer, any other picture with Pillow."""
    cancelled = (lambda: cancel_event.is_set()) if cancel_event is not None else None
    fast_png = png_writer.fast_export_enabled("LOCALSR_PNG_FAST")
    filter_mode = "average" if fast_png else "adaptive"

    if isinstance(picture, png_writer.PlanesPicture):
        matched = (
            precompressed
            if precompressed is not None
            and precompressed.matches(
                fmt="png",
                size=picture.size,
                bit_depth=8,
                channels=3,
                grayscale=picture.grayscale,
                filter_mode=filter_mode,
                level=6,
            )
            else None
        )
        if precompressed is not None and matched is None:
            precompressed.close(cancel=True)
        if isinstance(target, Path):
            with open(target, "wb") as handle:
                png_writer.write_png(
                    handle,
                    picture.size,
                    picture.rows,
                    options=options,
                    filter_mode=filter_mode,
                    cancelled=cancelled,
                    precompressed=matched,
                )
            return
        png_writer.write_png(
            target,
            picture.size,
            picture.rows,
            options=options,
            filter_mode=filter_mode,
            cancelled=cancelled,
            precompressed=matched,
        )
        return

    if precompressed is not None:
        precompressed.close(cancel=True)

    if (
        fast_png
        and isinstance(picture, Image.Image)
        and picture.mode in ("RGB", "RGBA")
        and picture.width * picture.height >= png_writer.effective_min_pixels()
    ):
        arr = np.ascontiguousarray(picture, dtype=np.uint8)
        color_type = 6 if picture.mode == "RGBA" else 2
        if isinstance(target, Path):
            with open(target, "wb") as handle:
                png_writer.write_png(
                    handle,
                    picture.size,
                    lambda top, bottom: arr[top:bottom],
                    options=options,
                    color_type=color_type,
                    filter_mode=filter_mode,
                    cancelled=cancelled,
                )
            return
        png_writer.write_png(
            target,
            picture.size,
            lambda top, bottom: arr[top:bottom],
            options=options,
            color_type=color_type,
            filter_mode=filter_mode,
            cancelled=cancelled,
        )
        return

    picture.save(target, format="PNG", **options)


def _require_pillow_classic_tiff(
    width: int, height: int, channels: int, options: dict[str, Any], ppi: int | None
) -> None:
    """Reject deflated TIFFs requiring BigTIFF on Pillow's libtiff path (no BigTIFF output)."""
    exif = options.get("exif")
    exif_dict = dict(exif) if exif else None
    rowsperstrip = max(1, 65_536 // max(1, width * channels))
    if tiff_requires_bigtiff(
        width,
        height,
        channels,
        np.uint8,
        rowsperstrip=rowsperstrip,
        icc_profile=options.get("icc_profile"),
        exif_dict=exif_dict,
        ppi=ppi,
    ):
        raise ValueError(
            f"A {width} \N{MULTIPLICATION SIGN} {height} px TIFF needs BigTIFF, "
            "which the fallback TIFF writer cannot produce. Choose a smaller size "
            "or enable the fast TIFF writer."
        )


def _save_tiff_8bit(
    picture: Any,
    target: BinaryIO | Path,
    options: dict[str, Any],
    ppi: int | None,
    cancel_event: threading.Event | None,
    *,
    precompressed: png_writer.StripPrecompressor | None = None,
) -> None:
    """Write an 8-bit deflated TIFF using multi-threaded strips (or Pillow if disabled)."""
    if not png_writer.fast_export_enabled("LOCALSR_TIFF_FAST"):
        if precompressed is not None:
            precompressed.close(cancel=True)
        if isinstance(picture, png_writer.PlanesPicture):
            _require_pillow_classic_tiff(picture.size[0], picture.size[1], 3, options, ppi)
            picture = _picture_of_planes(picture.planes)
        else:
            _require_pillow_classic_tiff(
                picture.width, picture.height, len(picture.getbands()), options, ppi
            )
        picture.save(target, format="TIFF", compression="tiff_deflate", **options)
        return

    cancelled = (lambda: cancel_event.is_set()) if cancel_event is not None else None
    icc_profile = options.get("icc_profile")
    exif = options.get("exif")
    exif_dict = dict(exif) if exif else None
    if isinstance(picture, png_writer.PlanesPicture):
        matched = (
            precompressed
            if precompressed is not None
            and precompressed.matches(
                fmt="tiff",
                size=picture.size,
                bit_depth=8,
                channels=3,
                grayscale=picture.grayscale,
                filter_mode="",
                level=3,
            )
            else None
        )
        if precompressed is not None and matched is None:
            precompressed.close(cancel=True)
        write_tiff_strips(
            target,
            picture.size,
            3,
            np.uint8,
            picture.rows,
            icc_profile=icc_profile,
            exif_dict=exif_dict,
            ppi=ppi,
            level=3,
            predictor=2,
            rowsperstrip=64,
            cancelled=cancelled,
            precompressed=matched,
        )
        return
    if precompressed is not None:
        precompressed.close(cancel=True)

    if isinstance(picture, Image.Image) and picture.mode in ("RGB", "RGBA"):
        arr = np.ascontiguousarray(picture, dtype=np.uint8)
        channels = 4 if picture.mode == "RGBA" else 3
        write_tiff_strips(
            target,
            picture.size,
            channels,
            np.uint8,
            lambda top, bottom: arr[top:bottom],
            icc_profile=icc_profile,
            exif_dict=exif_dict,
            ppi=ppi,
            level=3,
            predictor=2,
            rowsperstrip=64,
            cancelled=cancelled,
        )
        return

    _require_pillow_classic_tiff(
        picture.width, picture.height, len(picture.getbands()), options, ppi
    )
    picture.save(target, format="TIFF", compression="tiff_deflate", **options)


# The formats whose 8-bit picture ImageManager.save_from_writer hands to on_picture.
PICTURE_FORMATS = frozenset({"jpg", "jpeg", "png", "tif", "tiff", "webp", "heic"})
RAW_DENOISE_NOT_RAW = (
    "RAW denoise applies to camera RAW files only; this photo was not changed by it."
)


def _exif_iso(exif: Any) -> int | None:
    """The ISO a photo's EXIF names (ISOSpeedRatings, in the Exif block), or None."""
    try:
        value = exif.get_ifd(0x8769).get(0x8827)
        if isinstance(value, tuple):
            value = value[0] if value else None
        iso = int(value) if value is not None else 0
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return iso if iso > 0 else None


def _picture_of_planes(planes: np.ndarray) -> Image.Image:
    """An RGB picture of a (3, H, W) result, copied in strips.

    Handing Pillow the whole transposed array first copies it to a contiguous one: with
    the picture itself, two full-size copies of a result that can be 600 MB.
    """
    _, height, width = planes.shape
    picture = Image.new("RGB", (width, height))
    if planes.ndim == 3 and planes.shape[0] == 3 and planes.dtype == np.uint8:
        for top in range(0, height, 256):
            bottom = top + 256
            bands = [
                Image.fromarray(np.ascontiguousarray(planes[c, top:bottom, :]), mode="L")
                for c in range(3)
            ]
            picture.paste(Image.merge("RGB", bands), (0, top))
        return picture
    for top in range(0, height, 256):
        strip = np.ascontiguousarray(np.transpose(planes[:, top : top + 256, :], (1, 2, 0)))
        picture.paste(Image.fromarray(strip, mode="RGB"), (0, top))
    return picture


def _resize_uint16_plane(plane: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Resize a uint16 plane via float32 Pillow 'F' mode LANCZOS and round/clip back."""
    resized = Image.fromarray(plane.astype(np.float32), mode="F").resize(
        size, Image.Resampling.LANCZOS
    )
    return np.clip(np.rint(np.asarray(resized, dtype=np.float32)), 0, 65535).astype(np.uint16)


def _resize_float32_plane(plane: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Resize a float32 plane via Pillow 'F' mode LANCZOS without quantizing."""
    resized = Image.fromarray(np.ascontiguousarray(plane, dtype=np.float32), mode="F").resize(
        size, Image.Resampling.LANCZOS
    )
    return np.ascontiguousarray(np.asarray(resized, dtype=np.float32))


def resize_rgb_planes(planes: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Resize a CHW writer at its existing bit depth, using the export resampler."""
    if planes.dtype == np.float32:
        return np.stack([_resize_float32_plane(plane, size) for plane in planes])
    if planes.dtype == np.uint16:
        return np.stack([_resize_uint16_plane(plane, size) for plane in planes])
    if planes.ndim == 3 and planes.shape[0] == 3 and planes.dtype == np.uint8:
        return resize_rgb_chw_to_chw(planes, size)
    picture = _picture_of_planes(planes).resize(size, Image.Resampling.LANCZOS)
    if picture.mode == "RGB":
        return np.stack([np.asarray(band) for band in picture.split()])
    return np.ascontiguousarray(np.asarray(picture).transpose(2, 0, 1))


class ImageManager:
    def __init__(self):
        self.last_published_ns: int | None = None
        self.original_mode = "RGB"
        # What loading and saving left out or changed that the user should know about.
        self.notes: list[str] = []
        self.frame_count = 1
        # RAW denoise's request for the next load, and the ISO the file's EXIF names.
        self._raw_denoise: raw_denoise_module.RawDenoiseRequest | None = None
        self._exif_iso: int | None = None
        self.alpha_channel = None
        # Fully transparent pixels take the nearest visible colour on load, so a model or a
        # resize cannot mix their hidden colour into the edges. A job that only replaces the
        # alpha keeps every colour as it was.
        self.fill_transparent = True
        # A grey source has no colour, so save() keeps only the luma a model returns.
        self.grayscale = False
        # Whether the last save_from_writer wrote its PNG in strips (png_writer).
        self.wrote_in_strips = False

    def _develop(self, path: str, output_bps: int = 8, *, source_bytes: bytes | None = None) -> Any:
        """A RAW photo as sRGB pixels: denoised in the RAW domain when the job asks for it and
        the photo allows it, else developed by LibRaw as before."""
        self._raw_monochrome = False
        request = self._raw_denoise
        if request is None:
            mono: list[bool] = []
            pixels = _develop_raw(path, output_bps, source_bytes=source_bytes, monochrome_out=mono)
            self._raw_monochrome = bool(mono and mono[-1])
            return pixels
        if request.iso is None and self._exif_iso is not None:
            request = replace(request, iso=self._exif_iso)
        try:
            return raw_denoise_module.develop(
                path, request, output_bps=output_bps, source_bytes=source_bytes
            )
        except raw_denoise_module.Unavailable as reason:
            self.notes.append(f"RAW denoise was not applied: {reason}")
        except InterruptedError:
            raise
        except (OSError, RuntimeError, ValueError, MemoryError) as error:
            first = str(error).split("\n", 1)[0][:200] or type(error).__name__
            self.notes.append(f"RAW denoise was not applied; it could not run: {first}")
        mono = []
        pixels = _develop_raw(path, output_bps, source_bytes=source_bytes, monochrome_out=mono)
        self._raw_monochrome = bool(mono and mono[-1])
        return pixels

    def load(
        self,
        path: str,
        *,
        bit_depth: int = 8,
        keep_pixels: bool = False,
        expected_source_file_identity: dict[str, int] | None = None,
        raw_denoise: raw_denoise_module.RawDenoiseRequest | None = None,
        fits_stretch: str = "auto",
    ) -> dict:
        """
        Loads an image safely.
        - Applies EXIF orientation.
        - Checks ICC profile. If present, converts to sRGB.
        - If RGBA, extracts alpha channel.
        - Returns a dict containing the tensor and metadata. With ``keep_pixels`` the dict also
          holds ``pixels``, the (height, width, 3) uint8 array the 8-bit tensor was made from
          (absent when the file was read at 16 bits).
        A file that cannot be decoded raises UnreadableImageError, whatever library it came
        from; the library's own message stays as the chained cause.
        A camera RAW file is developed by LibRaw, or, with ``raw_denoise``, denoised in the
        RAW domain first (core/raw_denoise.py); a file that step cannot take is developed the
        ordinary way and `notes` says why.
        """
        # Only this load runs the step: a later preview or pixel load develops as before.
        self._raw_denoise = raw_denoise
        self._exif_iso = None
        try:
            return self._load(
                path,
                bit_depth=bit_depth,
                keep_pixels=keep_pixels,
                expected_source_file_identity=expected_source_file_identity,
                fits_stretch=fits_stretch,
            )
        except Exception as error:
            if _is_decode_failure(error):
                raise _unreadable(path) from error
            raise
        finally:
            self._raw_denoise = None

    def load_pixels(self, path: str) -> np.ndarray:
        """Load an 8-bit sRGB picture as uint8 (height, width, 3) without building a float tensor."""
        try:
            return self._load(path, as_pixels=True)["pixels"]
        except Exception as error:
            if _is_decode_failure(error):
                raise _unreadable(path) from error
            raise

    def _load(
        self,
        path: str,
        *,
        bit_depth: int = 8,
        preview_dimension: int | None = None,
        as_pixels: bool = False,
        keep_pixels: bool = False,
        expected_source_file_identity: dict[str, int] | None = None,
        fits_stretch: str = "auto",
    ) -> dict:
        require_ordinary_source(path)
        self.notes = []
        self.alpha_channel = None
        self.grayscale = False
        is_raw = is_raw_input(path)
        verified_bytes: bytes | None = (
            open_verified_source_bytes(path, expected_source_file_identity)
            if expected_source_file_identity is not None
            else None
        )
        if self._raw_denoise is not None and not is_raw:
            self.notes.append(RAW_DENOISE_NOT_RAW)

        if is_fits_input(path):
            return self._load_fits(
                path,
                verified_bytes=verified_bytes,
                preview_dimension=preview_dimension,
                as_pixels=as_pixels,
                keep_pixels=keep_pixels,
                fits_stretch=fits_stretch,
            )

        # Pillow can read metadata from many DNG containers even though it cannot
        # reliably develop their sensor data. Metadata extraction therefore stays
        # separate from the LibRaw pixel decode below.
        metadata_img = None
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                if verified_bytes is not None:
                    if is_system_decoded(path):
                        metadata_img = _decode_with_macos(
                            path,
                            bit_depth=16 if bit_depth == 16 else 8,
                            source_bytes=verified_bytes,
                        )
                    else:
                        metadata_img = Image.open(
                            io.BytesIO(verified_bytes), formats=PILLOW_INPUT_FORMATS
                        )
                else:
                    metadata_img = (
                        open_image(path, bit_depth=16)
                        if bit_depth == 16 and is_system_decoded(path)
                        else open_image(path)
                    )
            # The size comes from the header; nothing has been decoded yet.
            if not is_raw:
                require_pixel_budget(metadata_img.width, metadata_img.height)
        except Image.DecompressionBombError as error:
            raise ValueError(TOO_LARGE_MESSAGE) from error
        except (OSError, SyntaxError, ValueError) as error:
            if not is_raw:
                tiff_source: str | bytes = verified_bytes if verified_bytes is not None else path
                if isinstance(error, UnidentifiedImageError):
                    if _is_float_tiff(tiff_source):
                        raise UnreadableImageError(
                            f"{Path(path).name} is a floating-point colour TIFF, which LocalSR cannot "
                            "read. Save an 8-bit or 16-bit copy and add that instead."
                        ) from error
                    if _is_signed_tiff(tiff_source):
                        raise UnreadableImageError(
                            f"{Path(path).name} uses signed integer TIFF samples, which LocalSR cannot "
                            "read. Save an unsigned 8-bit or 16-bit copy and add that instead."
                        ) from error
                    if _is_tiff_header(tiff_source):
                        metadata_img = _open_tifffile_metadata(tiff_source, note=self.notes.append)
                    else:
                        raise
                else:
                    raise
            else:
                # Pillow reads DNG's TIFF structure but not most other RAW containers;
                # their pixels still come from LibRaw below.
                warnings.warn(
                    f"Could not read RAW metadata: {error}",
                    RuntimeWarning,
                    stacklevel=2,
                )

        if metadata_img is not None and metadata_img.format == "PNG":
            png_source: str | bytes = verified_bytes if verified_bytes is not None else path
            counted = _png_scanline_bytes(png_source)
            if counted is not None and counted[1] < counted[0]:
                raise _unreadable(path)

        frames = getattr(metadata_img, "n_frames", 1)
        self.frame_count = (
            int(frames)
            if (
                frames > 1
                and metadata_img is not None
                and metadata_img.format in ANIMATED_OR_PAGED_FORMATS
            )
            else 1
        )
        if self.frame_count > 1:
            self.notes.append(
                f"{Path(path).name} has {self.frame_count} frames or pages; only the first one was used."
            )

        # Copy a deliberately small privacy allow-list. In particular, GPS,
        # camera serial/device identity, embedded thumbnails, software, and host
        # names never cross into an output file.
        safe_exif = {}
        orientation = 1
        try:
            exif_data = metadata_img.getexif() if metadata_img is not None else None
            if exif_data is not None:
                orientation = int(exif_data.get(274, 1) or 1)
                self._exif_iso = _exif_iso(exif_data)
                # 274 is Orientation.
                # Descriptive authorship/time tags only. Dimension and
                # orientation tags are regenerated from the actual output.
                for k, v in exif_data.items():
                    if k in SAFE_EXIF_TAGS:
                        safe_exif[k] = v
        except (OSError, SyntaxError, TypeError, ValueError) as error:
            if (
                metadata_img is not None
                and metadata_img.format == "PNG"
                and isinstance(error, OSError)
                and (
                    "broken data stream" in str(error).lower() or "truncated" in str(error).lower()
                )
            ):
                raise _unreadable(path) from error
            warnings.warn(
                f"Could not read image metadata: {error}",
                RuntimeWarning,
                stacklevel=2,
            )

        if is_raw and preview_dimension is None:
            # Pillow reads the TIFF structure of some RAW files only; LibRaw and the file's
            # preview JPEG give the date, author and copyright of all of them.
            raw_meta = read_raw_metadata(path)
            for tag, text in (
                (306, raw_meta.date_time),
                (315, raw_meta.artist),
                (33432, raw_meta.copyright),
            ):
                kept = clean_text(safe_exif.get(tag))
                if kept:
                    safe_exif[tag] = kept
                elif text:
                    safe_exif[tag] = text
                else:
                    safe_exif.pop(tag, None)

        if (
            not is_raw
            and metadata_img is not None
            and metadata_img.format == "TIFF"
            and 2 in _sample_format_values(getattr(metadata_img, "tag_v2", {}).get(339))
        ):
            raise UnreadableImageError(
                f"{Path(path).name} uses signed integer TIFF samples, which LocalSR cannot "
                "read. Save an unsigned 8-bit or 16-bit copy and add that instead."
            )

        if (
            metadata_img is not None
            and metadata_img.format == "AVIF"
            and not metadata_img.info.get("icc_profile")
            and (
                implied := _avif_nclx_profile(
                    verified_bytes if verified_bytes is not None else path
                )
            )
        ):
            # Its colours are named only by nclx code points: both load paths treat the
            # matching profile as an embedded one.
            metadata_img.info["icc_profile"] = implied

        sample_bits = 16
        raw_bits = (
            getattr(metadata_img, "tag_v2", {}).get(258) if metadata_img is not None else None
        )
        if raw_bits is None and metadata_img is not None:
            raw_bits = metadata_img.info.get("_decoded_tiff_bits")
        if raw_bits is not None:
            bits = raw_bits[0] if isinstance(raw_bits, tuple) and len(raw_bits) >= 1 else raw_bits
            if isinstance(bits, int) and 8 < bits <= 32:
                sample_bits = bits

        if bit_depth == 16:
            loaded_16 = self._try_load_16bit(
                path=path,
                is_raw=is_raw,
                metadata_img=metadata_img,
                orientation=orientation,
                raw_bits=raw_bits,
                sample_bits=sample_bits,
                safe_exif=safe_exif,
                verified_bytes=verified_bytes,
            )
            if loaded_16 is not None:
                return loaded_16

        if is_raw:
            try:
                if preview_dimension is not None:
                    rgb, full_width, full_height = _develop_raw(
                        path, preview_dimension=preview_dimension, source_bytes=verified_bytes
                    )
                else:
                    rgb = self._develop(path, source_bytes=verified_bytes)
                img = Image.fromarray(rgb)
                converted_icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            finally:
                if metadata_img is not None:
                    metadata_img.close()
        else:
            if metadata_img is None:  # pragma: no cover - guarded by the exception above
                raise OSError(f"Could not open {Path(path).name}.")
            is_miniswhite_tiff = (
                metadata_img.format == "TIFF" and getattr(metadata_img, "tag_v2", {}).get(262) == 0
            )
            full_width, full_height = _oriented_pillow_size(metadata_img, orientation)
            if preview_dimension is not None and metadata_img.format == "JPEG":
                scale = min(1.0, preview_dimension / max(full_width, full_height))
                target = (
                    max(1, round(metadata_img.width * scale)),
                    max(1, round(metadata_img.height * scale)),
                )
                metadata_img.draft("RGB", target)
            if _needs_tifffile_8bit_decode(
                metadata_img,
                path=path,
                orientation=orientation,
                raw_bits=raw_bits,
                sample_bits=sample_bits,
            ):
                # Bypass Pillow for rotated grey TIFFs, wide planar-separate TIFFs,
                # and unsigned >16-bit TIFFs (which Pillow misinterprets as signed int32).
                wide = read_tiff_16(verified_bytes if verified_bytes is not None else path)
                oriented = apply_exif_orientation(wide, orientation)
                if needs_raw_grey_tiff_decode(metadata_img, orientation):
                    img = Image.fromarray((oriented >> 8).astype(np.uint8))
                else:
                    img = _uint16_array_to_pillow(oriented)
                img.info.update(metadata_img.info)
                sample_bits = 16
                is_miniswhite_tiff = False  # read_tiff_16 has already inverted it
            else:
                img = ImageOps.exif_transpose(metadata_img)
            if is_miniswhite_tiff and img.mode in WIDE_GREY_MODES:
                source = np.asarray(img)
                maximum = (1 << sample_bits) - 1
                if img.mode == "I" and source.max() <= 255:
                    maximum = 255
                inverted = np.clip(maximum - source.astype(np.int64), 0, maximum).astype(
                    source.dtype
                )
                inv_img = Image.fromarray(inverted)
                inv_img.info.update(img.info)
                img = inv_img
            if img.mode == "F":
                img, float_range = _float_grey_to_16_bit(
                    img, in_strips=preview_dimension is not None or as_pixels
                )
                sample_bits = 16
                if is_miniswhite_tiff:
                    inverted = np.uint16(65535) - np.asarray(img, dtype=np.uint16)
                    inv_img = Image.fromarray(inverted)
                    inv_img.info.update(img.info)
                    img = inv_img
                    is_miniswhite_tiff = False
                if float_range is not None:
                    self.notes.append(
                        f"{Path(path).name} holds floating-point values up to "
                        f"{float_range}; they were read as a range from 0 to {float_range}."
                    )
            converted_icc = None

        # A 16-bit PNG transparency key must be compared before Pillow narrows
        # RGB samples (or clips grey samples) to eight bits.
        key_alpha = None
        if metadata_img is not None and metadata_img.format == "PNG" and "transparency" in img.info:
            decoded = read_png_16(verified_bytes if verified_bytes is not None else path)
            if decoded is not None and decoded[1] in (4, 6):
                alpha16 = apply_exif_orientation(decoded[0][..., -1], orientation)
                key_alpha = Image.fromarray((alpha16 >> 8).astype(np.uint8))

        self.original_mode = img.mode
        grey_source = img.mode in GREY_MODES
        # PNG can carry a transparent colour key without an alpha channel. Expand
        # it before colour conversion changes the values that identify the key.
        if key_alpha is None and img.mode in ("1", "L", "RGB") and "transparency" in img.info:
            img = img.convert("LA" if img.mode in ("1", "L") else "RGBA")
        icc_profile_bytes = None if is_raw else img.info.get("icc_profile")
        has_invalid_icc = False

        if icc_profile_bytes:
            profile_image = img
            try:
                f = io.BytesIO(icc_profile_bytes)
                src_profile = ImageCms.ImageCmsProfile(f)
                srgb_profile = ImageCms.createProfile("sRGB")
                if img.mode in WIDE_GREY_MODES:
                    source = np.asarray(img)
                    maximum = (1 << sample_bits) - 1
                    if img.mode == "I" and source.max() <= 255:
                        maximum = 255
                    step = 256 if (preview_dimension is not None or as_pixels) else img.height
                    wide = np.empty(source.shape, dtype=np.uint16)
                    for top in range(0, img.height, step):
                        values = source[top : top + step].astype(np.float64)
                        wide[top : top + step] = np.clip(
                            np.rint(values * (65535 / maximum)), 0, 65535
                        ).astype(np.uint16)
                    img = Image.fromarray(wide)
                img = _to_srgb(img, src_profile, srgb_profile)

                # Embed the output sRGB profile when saving.
                converted_icc = ImageCms.ImageCmsProfile(srgb_profile).tobytes()
            except (ImageCms.PyCMSError, OSError, ValueError) as e:
                img = profile_image
                has_invalid_icc = True
                warnings.warn(f"Invalid ICC profile: {e}", RuntimeWarning, stacklevel=2)

        if img.mode in WIDE_GREY_MODES:
            img = _narrow_wide_grey(
                img, sample_bits, in_strips=preview_dimension is not None or as_pixels
            )

        # Handle Alpha. Palette and grey images (GIF, PNG) keep their transparency.
        if img.mode in ("LA", "PA") or (img.mode == "P" and "transparency" in img.info):
            img = img.convert("RGBA")
        if img.mode == "RGBA":
            if not as_pixels:
                self.alpha_channel = img.getchannel("A")
            img = img.convert("RGB")
        elif img.mode != "RGB":
            img = img.convert("RGB")
        if key_alpha is not None and not as_pixels:
            self.alpha_channel = key_alpha

        if preview_dimension is not None:
            size = _preview_size(full_width, full_height, preview_dimension)
            if img.size != size:
                img = img.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
            source_format, source_bits = _detect_source_format_and_bits(
                path,
                metadata_img,
                is_raw=is_raw,
                raw_bits=raw_bits,
                verified_bytes=verified_bytes,
            )
            result = {
                "pixels": np.asarray(img),
                "width": full_width,
                "height": full_height,
                "frame_count": self.frame_count,
                "source_format": source_format,
                "bits": source_bits,
            }
            if self.alpha_channel is not None:
                plane = self.alpha_channel
                if plane.mode != "L":
                    plane = Image.fromarray(
                        (np.asarray(plane).astype(np.uint32) >> (8 if plane.mode == "I;16" else 0))
                        .clip(0, 255)
                        .astype(np.uint8)
                    )
                if plane.size != size:
                    plane = plane.resize(size, Image.Resampling.BILINEAR)
                result["alpha"] = np.asarray(plane)
            return result

        pixels = np.array(img)
        if as_pixels:
            img.close()
            if metadata_img is not None and metadata_img is not img:
                metadata_img.close()
            return {"pixels": pixels}
        if self.alpha_channel is not None and self.fill_transparent:
            pixels = _extend_transparent_colours(pixels, self.alpha_channel)
        # Grey modes, grey palettes and RGB files whose channels are all equal.
        self.grayscale = grey_source or bool(
            (pixels[..., 0] == pixels[..., 1]).all() and (pixels[..., 1] == pixels[..., 2]).all()
        )
        arr = pixels.astype(np.float32) / 255.0
        tensor = torch.from_numpy(arr).permute(2, 0, 1)

        loaded = {
            "tensor": tensor,
            "icc_profile": converted_icc,
            "safe_exif": safe_exif,
            "has_invalid_icc": has_invalid_icc,
            "original_mode": self.original_mode,
            "alpha_image": self.alpha_channel,
            "grayscale": self.grayscale,
        }
        if keep_pixels:
            loaded["pixels"] = pixels
        return loaded

    def _load_fits(
        self,
        path: str,
        *,
        verified_bytes: bytes | None = None,
        preview_dimension: int | None = None,
        as_pixels: bool = False,
        keep_pixels: bool = False,
        fits_stretch: str = "auto",
    ) -> dict:
        fits_img = read_fits(
            verified_bytes if verified_bytes is not None else path, name=Path(path).name
        )
        self.frame_count = 1
        self.grayscale = fits_img.mono
        self.original_mode = "F" if fits_img.bits == 32 else ("I;16" if fits_img.mono else "RGB")
        full_width, full_height = fits_img.header.width, fits_img.header.height

        if preview_dimension is not None:
            display = fits_display_rgb(fits_img, stretch=fits_stretch)
            img = Image.fromarray(display, mode="RGB")
            size = _preview_size(full_width, full_height, preview_dimension)
            if img.size != size:
                img = img.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
            meta = fits_probe_metadata(fits_img)
            return {
                "pixels": np.asarray(img),
                "width": full_width,
                "height": full_height,
                "frame_count": 1,
                **meta,
            }

        if as_pixels:
            return {"pixels": fits_display_rgb(fits_img, stretch=fits_stretch)}

        apply_stretch = fits_stretch == "auto" and fits_img.linear
        arr = auto_stretch(fits_img.data) if apply_stretch else np.clip(fits_img.data, 0.0, 1.0)
        if arr.ndim == 2:
            arr = np.repeat(arr[..., None], 3, axis=-1)
        arr = np.ascontiguousarray(arr, dtype=np.float32)
        tensor = torch.from_numpy(arr).permute(2, 0, 1)
        loaded: dict[str, Any] = {
            "tensor": tensor,
            "icc_profile": None,
            "safe_exif": {},
            "has_invalid_icc": False,
            "original_mode": self.original_mode,
            "alpha_image": None,
            "grayscale": self.grayscale,
            "fits_header": fits_img.header,
            "fits_mono": fits_img.mono,
            "fits_value_range": (fits_img.value_offset, fits_img.value_scale),
            "fits_linear": fits_img.linear,
            "fits_bits": fits_img.bits,
        }
        if keep_pixels:
            loaded["pixels"] = np.clip(np.rint(arr * 255.0), 0, 255).astype(np.uint8)
        return loaded

    def _try_load_16bit(
        self,
        *,
        path: str,
        is_raw: bool,
        metadata_img: Image.Image | None,
        orientation: int,
        raw_bits: Any,
        sample_bits: int,
        safe_exif: dict,
        verified_bytes: bytes | None = None,
    ) -> dict | None:
        """Load 16-bit RAW, PNG, TIFF, or float/wide grey without 8-bit truncation."""
        if is_raw:
            try:
                rgb = self._develop(path, output_bps=16, source_bytes=verified_bytes)
                converted_icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            finally:
                if metadata_img is not None:
                    metadata_img.close()
            is_mono = bool(getattr(self, "_raw_monochrome", False))
            if rgb.ndim == 2:
                rgb = np.repeat(rgb[:, :, np.newaxis], 3, axis=2)
                is_mono = True
            elif rgb.ndim == 3 and rgb.shape[2] == 1:
                rgb = np.repeat(rgb, 3, axis=2)
                is_mono = True
            self.original_mode = "I;16" if is_mono else "RGB"
            self.grayscale = is_mono
            divisor = 65535.0 if rgb.dtype == np.uint16 else 255.0
            arr = np.ascontiguousarray(rgb, dtype=np.float32) / divisor
            return {
                "tensor": torch.from_numpy(arr).permute(2, 0, 1),
                "icc_profile": converted_icc,
                "safe_exif": safe_exif,
                "has_invalid_icc": False,
                "original_mode": self.original_mode,
                "alpha_image": None,
                "grayscale": is_mono,
            }

        assert metadata_img is not None
        icc_profile_bytes = metadata_img.info.get("icc_profile")
        arr_float: np.ndarray | None = None
        grey_source = False

        if "_decoded_tiff16" in metadata_img.info:
            pixels16 = metadata_img.info.pop("_decoded_tiff16")
            channels = 1 if pixels16.ndim == 2 else pixels16.shape[2]
            self.original_mode = metadata_img.mode
            grey_source = channels in (1, 2)
            if channels in (2, 4):
                self.alpha_channel = Image.fromarray(np.ascontiguousarray(pixels16[..., -1]))
                pixels16 = np.ascontiguousarray(
                    pixels16[..., 0] if channels == 2 else pixels16[..., :3]
                )
            arr_float = pixels16.astype(np.float32) / 65535.0
        elif metadata_img.format == "PNG":
            png16 = read_png_16(verified_bytes if verified_bytes is not None else path)
            if png16 is not None:
                pixels16, colour = png16
                pixels16 = apply_exif_orientation(pixels16, orientation)
                self.original_mode = {0: "I;16", 2: "RGB", 4: "LA", 6: "RGBA"}[colour]
                grey_source = colour in (0, 4)
                if colour in (4, 6):
                    self.alpha_channel = Image.fromarray(np.ascontiguousarray(pixels16[..., -1]))
                    pixels16 = np.ascontiguousarray(
                        pixels16[..., 0] if colour == 4 else pixels16[..., :3]
                    )
                arr_float = pixels16.astype(np.float32) / 65535.0
        elif (
            metadata_img.format == "AVIF"
            and metadata_img.mode == "RGB"
            and _avif_sample_bits(verified_bytes if verified_bytes is not None else path) > 8
        ):
            wide = _read_avif_wide(
                verified_bytes if verified_bytes is not None else path,
                metadata_img.width,
                metadata_img.height,
            )
            if wide is not None:
                self.original_mode = "RGB"
                arr_float = apply_exif_orientation(wide, orientation)
        elif metadata_img.format == "TIFF" and metadata_img.mode != "F":
            photometric = getattr(metadata_img, "tag_v2", {}).get(262)
            has_wide_samples = (isinstance(raw_bits, int) and raw_bits > 8) or (
                isinstance(raw_bits, tuple) and any(b > 8 for b in raw_bits)
            )
            if has_wide_samples and metadata_img.mode != "CMYK" and photometric in (None, 0, 1, 2):
                pixels16 = apply_exif_orientation(
                    read_tiff_16(
                        verified_bytes if verified_bytes is not None else path,
                        sample_bits=sample_bits,
                        note=self.notes.append,
                    ),
                    orientation,
                )
                channels = 1 if pixels16.ndim == 2 else pixels16.shape[2]
                self.original_mode = {1: "I;16", 2: "LA", 3: "RGB", 4: "RGBA"}[channels]
                grey_source = channels in (1, 2)
                if channels in (2, 4):
                    self.alpha_channel = Image.fromarray(np.ascontiguousarray(pixels16[..., -1]))
                    pixels16 = np.ascontiguousarray(
                        pixels16[..., 0] if channels == 2 else pixels16[..., :3]
                    )
                arr_float = pixels16.astype(np.float32) / 65535.0
        elif metadata_img.mode == "F" or metadata_img.mode in WIDE_GREY_MODES:
            transposed = ImageOps.exif_transpose(metadata_img)
            self.original_mode = transposed.mode
            grey_source = True
            is_miniswhite_tiff = (
                metadata_img.format == "TIFF" and getattr(metadata_img, "tag_v2", {}).get(262) == 0
            )
            if transposed.mode == "F":
                wide, float_range = _float_grey_to_16_bit(transposed)
                if float_range is not None:
                    self.notes.append(
                        f"{Path(path).name} holds floating-point values up to "
                        f"{float_range}; they were read as a range from 0 to {float_range}."
                    )
                wide_arr = np.asarray(wide, dtype=np.uint16)
                if is_miniswhite_tiff:
                    wide_arr = np.uint16(65535) - wide_arr
                arr_float = wide_arr.astype(np.float32) / 65535.0
            else:
                values = np.asarray(transposed).astype(np.float64)
                maximum = (1 << sample_bits) - 1
                if transposed.mode == "I" and values.max() <= 255:
                    maximum = 255
                arr_float = np.clip(values / maximum, 0.0, 1.0).astype(np.float32)

        if arr_float is None:
            return None

        kept_icc: bytes | None = None
        has_invalid_icc = False
        if icc_profile_bytes:
            try:
                src_profile = ImageCms.ImageCmsProfile(io.BytesIO(icc_profile_bytes))
                srgb_profile = ImageCms.createProfile("sRGB")
                ImageCms.buildTransform(
                    src_profile, srgb_profile, "L" if grey_source else "RGB", "RGB"
                )
                if str(src_profile.profile.xcolor_space).strip() == "GRAY":
                    # A 16-bit output always has three RGB planes, so a GRAY profile cannot
                    # be embedded; convert to sRGB at 16-bit precision now, as 8-bit load does.
                    lut = _gray_icc_to_srgb_lut(src_profile)
                    codes = np.clip(np.rint(arr_float * 65535.0), 0, 65535).astype(np.uint16)
                    arr_float = lut[codes].astype(np.float32) / 65535.0
                    kept_icc = ImageCms.ImageCmsProfile(srgb_profile).tobytes()
                else:
                    kept_icc = icc_profile_bytes
            except (ImageCms.PyCMSError, OSError, ValueError) as e:
                has_invalid_icc = True
                warnings.warn(f"Invalid ICC profile: {e}", RuntimeWarning, stacklevel=2)

        if arr_float.ndim == 2:
            arr_float = np.repeat(arr_float[..., None], 3, axis=-1)
        if self.alpha_channel is not None and self.fill_transparent:
            arr_float = _extend_transparent_colours(arr_float, self.alpha_channel)
        arr_float = np.ascontiguousarray(arr_float, dtype=np.float32)
        self.grayscale = grey_source or bool(
            (arr_float[..., 0] == arr_float[..., 1]).all()
            and (arr_float[..., 1] == arr_float[..., 2]).all()
        )
        return {
            "tensor": torch.from_numpy(arr_float).permute(2, 0, 1),
            "icc_profile": kept_icc,
            "safe_exif": safe_exif,
            "has_invalid_icc": has_invalid_icc,
            "original_mode": self.original_mode,
            "alpha_image": self.alpha_channel,
            "grayscale": self.grayscale,
        }

    def save(
        self,
        output_writer: Any,
        destination_path: str,
        format: str,
        quality: int = 98,
        preserve_metadata: bool = True,
        icc_profile: bytes | None = None,
        safe_exif: dict | None = None,
        scale: int = 1,
        output_scale: int | None = None,
        temporary_directory: str | os.PathLike | None = None,
        cancel_event: threading.Event | None = None,
        output_bit_depth: int = 8,
        raw_source: str | os.PathLike | None = None,
        fits_source: str | os.PathLike | None = None,
        fits_header: Any = None,
        fits_mono: bool | None = None,
        fits_value_range: tuple[float, float] | None = None,
        target_pixels: tuple[int, int] | None = None,
        ppi: int | None = None,
        expected_dir_identity: dict[str, int] | None = None,
        expected_scratch_dir_identity: dict[str, int] | None = None,
        on_picture: Callable[[Image.Image, bytes | None], None] | None = None,
        strip_precompressor: png_writer.StripPrecompressor | None = None,
        composite_tag: bool = False,
    ):
        """
        Saves the memory-mapped numpy array to the final destination.
        Applies Alpha channel scaling if needed.
        Delegates to save_from_writer.
        """
        if safe_exif is None:
            safe_exif = {}
        writer_mmap = (
            output_writer.get_array() if hasattr(output_writer, "get_array") else output_writer
        )
        precompressed = getattr(output_writer, "strip_precompressor", None)
        if precompressed is not None:
            output_writer.strip_precompressor = None
        identity_kw: dict[str, Any] = {}
        if expected_dir_identity is not None:
            identity_kw["expected_dir_identity"] = expected_dir_identity
        if expected_scratch_dir_identity is not None:
            identity_kw["expected_scratch_dir_identity"] = expected_scratch_dir_identity
        # The save owns the precompressor now. A save that stops before it writes (a Stop,
        # a failed folder check) must still close it: its strips read the writer's memmap,
        # and the caller unmaps that next. close() can run twice.
        try:
            self.save_from_writer(
                writer_mmap=writer_mmap,
                destination_path=destination_path,
                format=format,
                quality=quality,
                preserve_metadata=preserve_metadata,
                icc_profile=icc_profile,
                safe_exif=safe_exif,
                scale=scale,
                output_scale=output_scale,
                temporary_directory=temporary_directory,
                cancel_event=cancel_event,
                **identity_kw,
                **({"output_bit_depth": output_bit_depth} if output_bit_depth != 8 else {}),
                **({"raw_source": raw_source} if raw_source is not None else {}),
                **({"fits_source": fits_source} if fits_source is not None else {}),
                **({"fits_header": fits_header} if fits_header is not None else {}),
                **({"fits_mono": fits_mono} if fits_mono is not None else {}),
                **({"fits_value_range": fits_value_range} if fits_value_range is not None else {}),
                **({"target_pixels": target_pixels} if target_pixels is not None else {}),
                **({"ppi": ppi} if ppi is not None else {}),
                **({"on_picture": on_picture} if on_picture is not None else {}),
                **({"strip_precompressor": precompressed} if precompressed is not None else {}),
                **({"composite_tag": True} if composite_tag else {}),
            )
        finally:
            if precompressed is not None:
                precompressed.close(cancel=True)

    def _alpha_at(self, size: tuple[int, int]) -> Image.Image:
        """The alpha channel as 8-bit, at `size`.

        The source's alpha is at the input size; a step after the upscaler sets one at the
        model's output size. Either follows the picture.
        """
        scaled_alpha = self.alpha_channel
        if scaled_alpha.mode != "L":
            alpha_arr = np.asarray(scaled_alpha)
            if alpha_arr.dtype == np.uint16:
                scaled_alpha = Image.fromarray(
                    np.clip(np.rint(alpha_arr.astype(np.float32) / 257.0), 0, 255).astype(np.uint8),
                    mode="L",
                )
            else:
                scaled_alpha = scaled_alpha.convert("L")
        if scaled_alpha.size != size:
            scaled_alpha = scaled_alpha.resize(size, Image.Resampling.LANCZOS)
        return scaled_alpha

    def _fit_jpeg_exif(self, exif: Image.Exif, copied: dict) -> None:
        """Leave the largest copied tags out until the EXIF block fits a JPEG.

        Encoding fails for a block over 64 KB, and a source tag can be that long. The
        tags LocalSR generates are small, so only copied ones are dropped.
        """
        dropped = []
        for tag in sorted(copied, key=lambda tag: len(str(copied[tag])), reverse=True):
            if len(exif.tobytes()) <= JPEG_EXIF_LIMIT:
                break
            del exif[tag]
            dropped.append(_EXIF_TAG_NAMES.get(tag, f"tag {tag}"))
        if dropped:
            self.notes.append(
                f"The photo's {', '.join(dropped)} text was too long to fit a JPEG file and "
                "was left out."
            )

    def _mark_composite(self, fmt: str, tmp_path: Path, tmp_handle: Any) -> None:
        """Embed the AI-composite marker in the staged file, before it gets its final name.

        ``tmp_handle`` is the open staged file (read and write) when the save writes through
        a verified handle; otherwise the staged file is opened by name, never through a link."""
        if not getattr(self, "_composite_tag", False):
            return
        from localsr.core.image_expand import embed_composite_tag

        if tmp_handle is not None:
            note = embed_composite_tag(tmp_handle, fmt)
        else:
            flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(tmp_path, flags), "r+b") as handle:
                note = embed_composite_tag(handle, fmt)
        if note:
            self.notes.append(note)

    def save_from_writer(
        self,
        writer_mmap: np.ndarray,
        destination_path: str,
        format: str,
        quality: int,
        preserve_metadata: bool,
        icc_profile: bytes | None,
        safe_exif: dict,
        scale: int,
        output_scale: int | None = None,
        temporary_directory: str | os.PathLike | None = None,
        cancel_event: threading.Event | None = None,
        output_bit_depth: int = 8,
        raw_source: str | os.PathLike | None = None,
        fits_source: str | os.PathLike | None = None,
        fits_header: Any = None,
        fits_mono: bool | None = None,
        fits_value_range: tuple[float, float] | None = None,
        target_pixels: tuple[int, int] | None = None,
        ppi: int | None = None,
        expected_dir_identity: dict[str, int] | None = None,
        expected_scratch_dir_identity: dict[str, int] | None = None,
        on_picture: Callable[[Image.Image, bytes | None], None] | None = None,
        strip_precompressor: png_writer.StripPrecompressor | None = None,
        composite_tag: bool = False,
    ):
        """Write the result. ``on_picture`` gets the 8-bit picture as it is about to be
        encoded (upright, RGB or RGBA) and the ICC profile written with it, and must not
        change it; the file is not complete or in place when it is called.

        ``composite_tag`` writes the AI-composite marker (XMP DigitalSourceType) into the
        staged file before it is published, or adds a note when the format cannot hold it."""
        self.last_published_sha256: str | None = None
        self._composite_tag = False
        if composite_tag:
            from localsr.core.image_expand import composite_tag_unsupported_note

            note = composite_tag_unsupported_note(format)
            if note:
                self.notes.append(note)
            else:
                self._composite_tag = True
        self.wrote_in_strips = False
        require_output_bit_depth(format, output_bit_depth)
        # A target size is exact pixels and replaces the output scale.
        final_scale = (
            scale if output_scale is None or target_pixels is not None else int(output_scale)
        )
        if final_scale < 1 or final_scale > scale:
            raise ValueError(
                f"Output scale must be between 1 and the model's native {scale}× scale."
            )
        if format.lower() == "dng":
            require_dng_source(raw_source)
        if format.lower() == "fits":
            if strip_precompressor is not None:
                strip_precompressor.close(cancel=True)
            self._save_fits_from_writer(
                writer_mmap=writer_mmap,
                destination_path=destination_path,
                preserve_metadata=preserve_metadata,
                scale=scale,
                final_scale=final_scale,
                temporary_directory=temporary_directory,
                cancel_event=cancel_event,
                fits_source=fits_source,
                fits_header=fits_header,
                fits_mono=fits_mono,
                fits_value_range=fits_value_range,
                target_pixels=target_pixels,
                expected_dir_identity=expected_dir_identity,
                expected_scratch_dir_identity=expected_scratch_dir_identity,
            )
            return
        if output_bit_depth == 16:
            self._save_16bit_from_writer(
                writer_mmap=writer_mmap,
                destination_path=destination_path,
                format=format,
                preserve_metadata=preserve_metadata,
                icc_profile=icc_profile,
                safe_exif=safe_exif,
                scale=scale,
                final_scale=final_scale,
                temporary_directory=temporary_directory,
                cancel_event=cancel_event,
                raw_source=raw_source,
                target_pixels=target_pixels,
                ppi=ppi,
                expected_dir_identity=expected_dir_identity,
                expected_scratch_dir_identity=expected_scratch_dir_identity,
                strip_precompressor=strip_precompressor,
            )
            return

        planes_size = (int(writer_mmap.shape[2]), int(writer_mmap.shape[1]))
        fmt_lower = format.lower()
        use_planes_png = (
            fmt_lower == "png"
            and self.alpha_channel is None
            and writer_mmap.dtype == np.uint8
            and writer_mmap.shape[0] == 3
            and final_scale == scale
            and (target_pixels is None or tuple(target_pixels) == planes_size)
            and planes_size[0] * planes_size[1] >= png_writer.effective_min_pixels()
        )
        use_planes_tiff = (
            fmt_lower in ("tif", "tiff")
            and png_writer.fast_export_enabled("LOCALSR_TIFF_FAST")
            and self.alpha_channel is None
            and writer_mmap.dtype == np.uint8
            and writer_mmap.shape[0] == 3
            and final_scale == scale
            and (target_pixels is None or tuple(target_pixels) == planes_size)
        )
        if use_planes_png or use_planes_tiff:
            # Written from the planes in strips on several cores, without a full-size copy;
            # the pixels are the ones Pillow would write.
            out_img: Any = png_writer.PlanesPicture(writer_mmap, grayscale=self.grayscale)
            self.wrote_in_strips = use_planes_png
        else:
            resize_target: tuple[int, int] | None = None
            if target_pixels is not None:
                if planes_size != tuple(target_pixels):
                    resize_target = tuple(target_pixels)
            elif final_scale != scale:
                resize_target = (
                    round(planes_size[0] * final_scale / scale),
                    round(planes_size[1] * final_scale / scale),
                )

            if (
                resize_target is not None
                and writer_mmap.ndim == 3
                and writer_mmap.shape[0] == 3
                and writer_mmap.dtype == np.uint8
            ):
                out_img = Image.fromarray(
                    resize_rgb_chw_to_hwc(writer_mmap, resize_target), mode="RGB"
                )
            else:
                out_img = _picture_of_planes(writer_mmap)
                if resize_target is not None:
                    out_img = resize_image(out_img, resize_target)

            if self.grayscale:
                # Colour-trained models add chroma to grey pages; a grey source
                # has none, so keep the model's luma only.
                luma = out_img.convert("L")
                out_img = Image.merge("RGB", (luma, luma, luma))

        if self.alpha_channel is not None and format.lower() in [
            "png",
            "tif",
            "tiff",
            "webp",
            "heic",
        ]:
            out_img.putalpha(self._alpha_at(out_img.size))
        elif self.alpha_channel is not None and format.lower() in ("jpg", "jpeg"):
            scaled_alpha = self._alpha_at(out_img.size)
            if scaled_alpha.getextrema() != (255, 255):
                # A JPEG holds no transparency. Without the alpha, the colour hidden under
                # the transparent parts would show, and half-transparent parts at full
                # strength; on white the file looks as the picture does on a page.
                flat = Image.new("RGB", out_img.size, (255, 255, 255))
                rgb_img = out_img if out_img.mode == "RGB" else out_img.convert("RGB")
                flat.paste(rgb_img, mask=scaled_alpha)
                out_img = flat
                self.notes.append(
                    "JPEG cannot store transparency: the transparent parts were saved on white."
                )

        kwargs = {}
        if preserve_metadata:
            if icc_profile:
                kwargs["icc_profile"] = icc_profile

            exif = out_img.getexif()
            for k, v in safe_exif.items():
                exif[k] = v
            # Enforce orientation and output dimensions even when the source
            # carried no other safe fields. These generated structural tags do
            # not reintroduce private camera or location metadata.
            exif[274] = 1
            exif[40962] = out_img.width
            exif[40963] = out_img.height
            if format.lower() in ("jpg", "jpeg"):
                self._fit_jpeg_exif(exif, safe_exif)
            kwargs["exif"] = exif

        if ppi is not None:
            # The density the job asked for is not private, so it is written whether or not the
            # source's metadata is kept: JFIF density, PNG pHYs or the TIFF resolution tags
            # through dpi, and the EXIF tags for the formats that carry those (JPEG, WebP,
            # PNG, TIFF, and the HEIC that macOS makes from the TIFF).
            kwargs["dpi"] = (ppi, ppi)
            resolution = kwargs.get("exif") or Image.Exif()
            resolution[282], resolution[283], resolution[296] = ppi, ppi, 2
            kwargs["exif"] = resolution

        fmt = format.lower()
        destination = Path(destination_path)
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Cancelled before image export.")
        if on_picture is not None and fmt in PICTURE_FORMATS:
            on_picture(out_img, kwargs.get("icc_profile"))
        # The native host provides a per-job directory on the output's
        # filesystem, so even a force-stopped encode can be cleaned up.
        stage_dir = temporary_directory or destination.parent
        stage_identity = (
            expected_scratch_dir_identity
            if temporary_directory is not None
            else expected_dir_identity
        )
        publish_kw: dict[str, Any] = {}
        if expected_dir_identity is not None:
            publish_kw["expected_dir_identity"] = expected_dir_identity
        if expected_scratch_dir_identity is not None and temporary_directory is not None:
            publish_kw["expected_scratch_dir_identity"] = expected_scratch_dir_identity
        staged_identity: dict[str, int] | None = None
        if stage_identity is not None:
            tmp_path, tmp_handle = open_owned_temporary_verified(
                stage_dir,
                "image",
                expected_dir_identity=stage_identity,
                mode="w+b" if getattr(self, "_composite_tag", False) else "wb",
            )
            staged_identity = file_identity_of_open_file(tmp_handle)
            if staged_identity is not None:
                publish_kw["expected_staged_file_identity"] = staged_identity
        else:
            tmp_path = owned_temporary(stage_dir, "image")
            tmp_handle = None
        try:
            if tmp_handle is not None:
                with tmp_handle:
                    try:
                        if fmt in ["jpg", "jpeg"]:
                            out_img.save(
                                tmp_handle,
                                format="JPEG",
                                quality=quality,
                                subsampling=0,
                                **kwargs,
                            )
                        elif fmt == "png":
                            _save_png(
                                out_img,
                                tmp_handle,
                                kwargs,
                                cancel_event,
                                precompressed=strip_precompressor,
                            )
                            strip_precompressor = None
                        elif fmt in ["tif", "tiff"]:
                            _save_tiff_8bit(
                                out_img,
                                tmp_handle,
                                kwargs,
                                ppi,
                                cancel_event,
                                precompressed=strip_precompressor,
                            )
                            strip_precompressor = None
                        elif fmt == "webp":
                            out_img.save(
                                tmp_handle,
                                format="WEBP",
                                quality=quality,
                                method=_webp_method(),
                                **kwargs,
                            )
                        elif fmt == "heic":
                            _encode_with_macos(out_img, tmp_handle, quality, **kwargs)
                        else:
                            out_img.save(tmp_handle, format=fmt, **kwargs)
                        tmp_handle.flush()
                        self._mark_composite(fmt, tmp_path, tmp_handle)
                    finally:
                        # FAT32 and exFAT number a file by its first cluster: refresh before close
                        # so cleanup on cancel/ENOSPC also sees the post-allocation inode.
                        refreshed = file_identity_of_open_file(tmp_handle)
                        if refreshed is not None:
                            staged_identity = refreshed
                            publish_kw["expected_staged_file_identity"] = refreshed
            else:
                if fmt in ["jpg", "jpeg"]:
                    out_img.save(tmp_path, format="JPEG", quality=quality, subsampling=0, **kwargs)
                elif fmt == "png":
                    _save_png(
                        out_img,
                        tmp_path,
                        kwargs,
                        cancel_event,
                        precompressed=strip_precompressor,
                    )
                    strip_precompressor = None
                elif fmt in ["tif", "tiff"]:
                    _save_tiff_8bit(
                        out_img,
                        tmp_path,
                        kwargs,
                        ppi,
                        cancel_event,
                        precompressed=strip_precompressor,
                    )
                    strip_precompressor = None
                elif fmt == "webp":
                    out_img.save(
                        tmp_path, format="WEBP", quality=quality, method=_webp_method(), **kwargs
                    )
                elif fmt == "heic":
                    _encode_with_macos(out_img, tmp_path, quality, **kwargs)
                else:
                    out_img.save(tmp_path, format=fmt, **kwargs)
                self._mark_composite(fmt, tmp_path, None)

            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled during image export.")
            self.last_published_sha256 = publish_output(tmp_path, destination, **publish_kw)
        except Exception:
            unlink_verified_child(
                stage_dir,
                tmp_path.name,
                expected_dir_identity=stage_identity,
                expected_file_identity=staged_identity,
            )
            raise
        finally:
            if strip_precompressor is not None:
                strip_precompressor.close(cancel=True)

    @staticmethod
    def _is_standard_srgb_profile(profile: ImageCms.ImageCmsProfile) -> bool:
        """Whether an RGB ICC profile transforms identically to standard gamma-encoded sRGB."""
        if str(profile.profile.xcolor_space).strip() != "RGB":
            return False
        levels = np.array([0, 32, 64, 128, 192, 255], dtype=np.uint8)
        r, g, b = np.meshgrid(levels, levels, levels, indexing="ij")
        grid = np.stack([r, g, b], axis=-1).reshape(len(levels), -1, 3)
        probe = Image.fromarray(grid, mode="RGB")
        converted = ImageCms.profileToProfile(
            probe, profile, ImageCms.createProfile("sRGB"), outputMode="RGB"
        )
        return int(np.abs(np.asarray(converted, dtype=np.int16) - grid.astype(np.int16)).max()) <= 1

    def _profile_for_16bit_output(
        self, icc_profile: bytes | None, preserve_metadata: bool
    ) -> bytes | None:
        """The colour profile a 16-bit output carries.

        A 16-bit photo keeps the colour space of its source (the 8-bit path converts to sRGB
        on load), so its numbers mean something only with the source's profile: it is
        embedded even when the metadata is not kept, unless the profile is sRGB, which an
        untagged picture already means. A grey profile cannot describe the RGB planes the
        output always has; embedding it made an invalid file, so it is left out and said.
        """
        if not icc_profile:
            return None
        try:
            profile = ImageCms.ImageCmsProfile(io.BytesIO(icc_profile))
            space = str(profile.profile.xcolor_space).strip()
            is_srgb = self._is_standard_srgb_profile(profile)
        except (ImageCms.PyCMSError, OSError, ValueError):
            return icc_profile if preserve_metadata else None
        if space == "GRAY":
            self.notes.append(
                "The grey colour profile of the source cannot describe a colour picture, so "
                "the 16-bit output has none."
            )
            return None
        if preserve_metadata or not is_srgb:
            return icc_profile
        return None

    def _save_16bit_from_writer(
        self,
        *,
        writer_mmap: np.ndarray,
        destination_path: str,
        format: str,
        preserve_metadata: bool,
        icc_profile: bytes | None,
        safe_exif: dict,
        scale: int,
        final_scale: int,
        temporary_directory: str | os.PathLike | None,
        cancel_event: threading.Event | None,
        raw_source: str | os.PathLike | None = None,
        target_pixels: tuple[int, int] | None = None,
        ppi: int | None = None,
        expected_dir_identity: dict[str, int] | None = None,
        expected_scratch_dir_identity: dict[str, int] | None = None,
        strip_precompressor: png_writer.StripPrecompressor | None = None,
    ) -> None:
        if self.alpha_channel is not None and format.lower() == "dng":
            raise ValueError(
                "A DNG cannot hold transparency. Choose PNG or TIFF for a photo with a cut-out."
            )
        _, height, width = writer_mmap.shape
        target_w, target_h = (
            tuple(target_pixels)
            if target_pixels is not None
            else (round(width * final_scale / scale), round(height * final_scale / scale))
            if final_scale != scale
            else (width, height)
        )
        fmt = format.lower()
        stream_16bit = (target_w, target_h) == (width, height) and (
            (fmt == "png" and png_writer.fast_export_enabled("LOCALSR_PNG16_FAST"))
            or (fmt in ("tif", "tiff") and png_writer.fast_export_enabled("LOCALSR_TIFF_FAST"))
        )
        gray_lut: np.ndarray | None = None
        if icc_profile:
            try:
                profile = ImageCms.ImageCmsProfile(io.BytesIO(icc_profile))
                if str(profile.profile.xcolor_space).strip() == "GRAY":
                    gray_lut = _gray_icc_to_srgb_lut(profile)
                    icc_profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            except (ImageCms.PyCMSError, OSError, ValueError):
                pass

        out_pixels: np.ndarray | None = None
        stream_rows: Callable[[int, int], np.ndarray] | None = None
        stream_channels = 3
        if stream_16bit:
            alpha16_plane: np.ndarray | None = None
            if self.alpha_channel is not None:
                alpha_arr = np.asarray(self.alpha_channel)
                if alpha_arr.dtype != np.uint16:
                    alpha_arr = alpha_arr.astype(np.uint16) * 257
                if self.alpha_channel.size != (target_w, target_h):
                    alpha_arr = _resize_uint16_plane(alpha_arr, (target_w, target_h))
                alpha16_plane = np.ascontiguousarray(alpha_arr, dtype=np.uint16)
                stream_channels = 4
            is_u16 = writer_mmap.dtype == np.uint16
            grayscale = self.grayscale

            def _rows16(top: int, bottom: int) -> np.ndarray:
                n = bottom - top
                strip = np.empty((n, target_w, stream_channels), dtype=np.uint16)
                for ch in range(3):
                    plane = np.asarray(writer_mmap[ch, top:bottom, :])
                    strip[:, :, ch] = plane if is_u16 else plane.astype(np.uint16) * 257
                if grayscale:
                    luma = (
                        np.rint(
                            0.299 * strip[:, :, 0].astype(np.float64)
                            + 0.587 * strip[:, :, 1].astype(np.float64)
                            + 0.114 * strip[:, :, 2].astype(np.float64)
                        )
                        .clip(0, 65535)
                        .astype(np.uint16)
                    )
                    strip[:, :, 0] = luma
                    strip[:, :, 1] = luma
                    strip[:, :, 2] = luma
                if gray_lut is not None:
                    strip[:, :, :3] = gray_lut[strip[:, :, :3]]
                if alpha16_plane is not None:
                    strip[:, :, 3] = alpha16_plane[top:bottom, :]
                return strip

            stream_rows = _rows16
        else:
            rgb16 = np.empty((target_h, target_w, 3), dtype=np.uint16)
            for ch in range(3):
                plane = np.asarray(writer_mmap[ch])
                if plane.dtype != np.uint16:
                    plane = plane.astype(np.uint16) * 257
                if (target_w, target_h) != (width, height):
                    plane = _resize_uint16_plane(plane, (target_w, target_h))
                rgb16[:, :, ch] = plane

            if self.grayscale:
                luma = (
                    np.rint(
                        0.299 * rgb16[:, :, 0].astype(np.float64)
                        + 0.587 * rgb16[:, :, 1].astype(np.float64)
                        + 0.114 * rgb16[:, :, 2].astype(np.float64)
                    )
                    .clip(0, 65535)
                    .astype(np.uint16)
                )
                rgb16[:, :, 0] = luma
                rgb16[:, :, 1] = luma
                rgb16[:, :, 2] = luma

            if gray_lut is not None:
                rgb16 = gray_lut[rgb16]

            out_pixels = rgb16
            if self.alpha_channel is not None:
                alpha_arr = np.asarray(self.alpha_channel)
                if alpha_arr.dtype != np.uint16:
                    alpha_arr = alpha_arr.astype(np.uint16) * 257
                if self.alpha_channel.size != (target_w, target_h):
                    alpha_arr = _resize_uint16_plane(alpha_arr, (target_w, target_h))
                out_pixels = np.dstack((rgb16, alpha_arr))

        exif_dict: dict[int, Any] | None = None
        exif_bytes: bytes | None = None
        icc = self._profile_for_16bit_output(icc_profile, preserve_metadata)
        if preserve_metadata or ppi is not None:
            # The density a job asked for is written whether or not the source's metadata is
            # kept (see save_from_writer).
            exif_dict = (
                {**safe_exif, 274: 1, 40962: target_w, 40963: target_h} if preserve_metadata else {}
            )
            if ppi is not None:
                exif_dict.update({282: ppi, 283: ppi, 296: 2})
            exif = Image.Exif()
            for k, v in exif_dict.items():
                exif[k] = v
            exif_bytes = exif.tobytes()

        destination = Path(destination_path)
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Cancelled before image export.")
        cancelled = (lambda: cancel_event.is_set()) if cancel_event is not None else None
        stage_dir = temporary_directory or destination.parent
        stage_identity = (
            expected_scratch_dir_identity
            if temporary_directory is not None
            else expected_dir_identity
        )
        publish_kw: dict[str, Any] = {}
        if expected_dir_identity is not None:
            publish_kw["expected_dir_identity"] = expected_dir_identity
        if expected_scratch_dir_identity is not None and temporary_directory is not None:
            publish_kw["expected_scratch_dir_identity"] = expected_scratch_dir_identity
        staged_identity: dict[str, int] | None = None
        if stage_identity is not None:
            tmp_path, tmp_handle = open_owned_temporary_verified(
                stage_dir,
                "image",
                expected_dir_identity=stage_identity,
                mode="w+b" if getattr(self, "_composite_tag", False) else "wb",
            )
            staged_identity = file_identity_of_open_file(tmp_handle)
            if staged_identity is not None:
                publish_kw["expected_staged_file_identity"] = staged_identity
        else:
            tmp_path = owned_temporary(stage_dir, "image")
            tmp_handle = None

        def _write_16bit_target(target_obj: Path | BinaryIO) -> None:
            nonlocal strip_precompressor
            if fmt == "png":
                if stream_rows is not None:
                    matched = (
                        strip_precompressor
                        if strip_precompressor is not None
                        and not self.grayscale
                        and gray_lut is None
                        and stream_channels == 3
                        and strip_precompressor.matches(
                            fmt="png",
                            size=(target_w, target_h),
                            bit_depth=16,
                            channels=3,
                            grayscale=False,
                            filter_mode="sub",
                            level=2,
                        )
                        else None
                    )
                    if strip_precompressor is not None and matched is None:
                        strip_precompressor.close(cancel=True)
                    strip_precompressor = None
                    write_png_16_strips(
                        target_obj,
                        (target_w, target_h),
                        stream_rows,
                        color_type=6 if stream_channels == 4 else 2,
                        icc_profile=icc,
                        exif_bytes=exif_bytes,
                        ppi=ppi,
                        cancelled=cancelled,
                        precompressed=matched,
                    )
                else:
                    if strip_precompressor is not None:
                        strip_precompressor.close(cancel=True)
                        strip_precompressor = None
                    assert out_pixels is not None
                    write_png_16(
                        target_obj,
                        out_pixels,
                        icc_profile=icc,
                        exif_bytes=exif_bytes,
                        ppi=ppi,
                        cancelled=cancelled,
                    )
            elif fmt == "dng":
                if strip_precompressor is not None:
                    strip_precompressor.close(cancel=True)
                    strip_precompressor = None
                assert raw_source is not None  # checked before the pixels were converted
                assert out_pixels is not None
                write_raw_dng(
                    target_obj,
                    out_pixels,
                    raw_source,
                    safe_exif=safe_exif,
                    preserve_metadata=preserve_metadata,
                    cancel_event=cancel_event,
                    ppi=ppi,
                )
            elif stream_rows is not None:
                matched = (
                    strip_precompressor
                    if strip_precompressor is not None
                    and not self.grayscale
                    and gray_lut is None
                    and stream_channels == 3
                    and strip_precompressor.matches(
                        fmt="tiff",
                        size=(target_w, target_h),
                        bit_depth=16,
                        channels=3,
                        grayscale=False,
                        filter_mode="",
                        level=2,
                    )
                    else None
                )
                if strip_precompressor is not None and matched is None:
                    strip_precompressor.close(cancel=True)
                strip_precompressor = None
                write_tiff_strips(
                    target_obj,
                    (target_w, target_h),
                    stream_channels,
                    np.uint16,
                    stream_rows,
                    icc_profile=icc,
                    exif_dict=exif_dict,
                    ppi=ppi,
                    level=2,
                    predictor=2,
                    rowsperstrip=64,
                    cancelled=cancelled,
                    precompressed=matched,
                )
            else:
                assert out_pixels is not None
                write_tiff_16(
                    target_obj,
                    out_pixels,
                    icc_profile=icc,
                    exif_dict=exif_dict,
                    ppi=ppi,
                    cancelled=cancelled,
                )

        try:
            if tmp_handle is not None:
                with tmp_handle:
                    try:
                        _write_16bit_target(tmp_handle)
                        tmp_handle.flush()
                        self._mark_composite(fmt, tmp_path, tmp_handle)
                    finally:
                        # FAT32 and exFAT number a file by its first cluster: refresh before close
                        # so cleanup on cancel/ENOSPC also sees the post-allocation inode.
                        refreshed = file_identity_of_open_file(tmp_handle)
                        if refreshed is not None:
                            staged_identity = refreshed
                            publish_kw["expected_staged_file_identity"] = refreshed
            else:
                _write_16bit_target(tmp_path)
                self._mark_composite(fmt, tmp_path, None)

            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled during image export.")
            self.last_published_sha256 = publish_output(tmp_path, destination, **publish_kw)
        except Exception:
            unlink_verified_child(
                stage_dir,
                tmp_path.name,
                expected_dir_identity=stage_identity,
                expected_file_identity=staged_identity,
            )
            raise

    def _save_fits_from_writer(
        self,
        *,
        writer_mmap: np.ndarray,
        destination_path: str,
        preserve_metadata: bool = True,
        scale: int,
        final_scale: int,
        temporary_directory: str | os.PathLike | None,
        cancel_event: threading.Event | None,
        fits_source: str | os.PathLike | None = None,
        fits_header: Any = None,
        fits_mono: bool | None = None,
        fits_value_range: tuple[float, float] | None = None,
        target_pixels: tuple[int, int] | None = None,
        expected_dir_identity: dict[str, int] | None = None,
        expected_scratch_dir_identity: dict[str, int] | None = None,
        strip_precompressor: png_writer.StripPrecompressor | None = None,
    ) -> None:
        if fits_header is None and fits_source is not None and is_fits_input(fits_source):
            fits_header = read_fits_header(fits_source, name=Path(fits_source).name)

        _, height, width = writer_mmap.shape
        target_w, target_h = (
            tuple(target_pixels)
            if target_pixels is not None
            else (round(width * final_scale / scale), round(height * final_scale / scale))
            if final_scale != scale
            else (width, height)
        )
        rgb = np.empty((target_h, target_w, 3), dtype=np.float32)
        for ch in range(3):
            plane = np.asarray(writer_mmap[ch])
            if plane.dtype == np.float32:
                fplane = np.ascontiguousarray(plane, dtype=np.float32)
            elif plane.dtype == np.uint16:
                fplane = plane.astype(np.float32) / np.float32(65535.0)
            else:
                fplane = plane.astype(np.float32) / np.float32(255.0)
            if (target_w, target_h) != (width, height):
                fplane = _resize_float32_plane(fplane, (target_w, target_h))
            rgb[:, :, ch] = fplane

        if fits_value_range is not None:
            offset, span = fits_value_range
            if offset != 0.0 or span != 1.0:
                f32_max = float(np.finfo(np.float32).max)
                rescaled = rgb.astype(np.float64) * float(span) + float(offset)
                rgb = np.clip(rescaled, -f32_max, f32_max).astype(np.float32)

        is_mono = (
            bool(fits_mono)
            if fits_mono is not None
            else (bool(fits_header.mono) if fits_header is not None else self.grayscale)
        )
        resized = fits_header is not None and (target_w, target_h) != (
            fits_header.width,
            fits_header.height,
        )
        layout_changed = fits_header is not None and bool(fits_header.interleaved)
        strip_wcs = resized or layout_changed
        raw_cards = fits_header.cards if (preserve_metadata and fits_header is not None) else None
        header_cards, stripped_wcs = filter_fits_header_cards(
            raw_cards,
            preserve_metadata=preserve_metadata,
            strip_wcs=strip_wcs,
        )
        row_order = fits_header.row_order if fits_header is not None else ""

        destination = Path(destination_path)
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Cancelled before image export.")
        stage_dir = temporary_directory or destination.parent
        stage_identity = (
            expected_scratch_dir_identity
            if temporary_directory is not None
            else expected_dir_identity
        )
        publish_kw: dict[str, Any] = {}
        if expected_dir_identity is not None:
            publish_kw["expected_dir_identity"] = expected_dir_identity
        if expected_scratch_dir_identity is not None and temporary_directory is not None:
            publish_kw["expected_scratch_dir_identity"] = expected_scratch_dir_identity
        staged_identity: dict[str, int] | None = None
        if stage_identity is not None:
            tmp_path, tmp_handle = open_owned_temporary_verified(
                stage_dir, "image", expected_dir_identity=stage_identity
            )
            staged_identity = file_identity_of_open_file(tmp_handle)
            if staged_identity is not None:
                publish_kw["expected_staged_file_identity"] = staged_identity
        else:
            tmp_path = owned_temporary(stage_dir, "image")
            tmp_handle = None
        try:
            if tmp_handle is not None:
                with tmp_handle:
                    try:
                        write_fits(
                            tmp_handle,
                            rgb,
                            header_cards=header_cards,
                            mono=is_mono,
                            row_order=row_order,
                            preserve_metadata=preserve_metadata,
                            strip_wcs=strip_wcs,
                        )
                        tmp_handle.flush()
                    finally:
                        refreshed = file_identity_of_open_file(tmp_handle)
                        if refreshed is not None:
                            staged_identity = refreshed
                            publish_kw["expected_staged_file_identity"] = refreshed
            else:
                write_fits(
                    tmp_path,
                    rgb,
                    header_cards=header_cards,
                    mono=is_mono,
                    row_order=row_order,
                    preserve_metadata=preserve_metadata,
                    strip_wcs=strip_wcs,
                )

            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled during image export.")
            self.last_published_sha256 = publish_output(tmp_path, destination, **publish_kw)
            if stripped_wcs:
                if resized:
                    self.notes.append(
                        "FITS WCS coordinates were omitted because the image size changed."
                    )
                elif layout_changed:
                    self.notes.append(
                        "FITS WCS coordinates were omitted because the image axis layout changed."
                    )
                else:
                    self.notes.append(
                        "FITS WCS coordinates were omitted because distortion lookup tables cannot be saved."
                    )
        except Exception:
            unlink_verified_child(
                stage_dir,
                tmp_path.name,
                expected_dir_identity=stage_identity,
                expected_file_identity=staged_identity,
            )
            raise
