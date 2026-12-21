"""16-bit PNG/TIFF codecs and EXIF orientation for ImageManager."""

from __future__ import annotations

import io
import struct
import warnings
import zlib
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, BinaryIO

import cv2
import numpy as np
import tifffile
from PIL import Image, ImageOps, TiffImagePlugin

from localsr.core import png_writer

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}
# 8-byte PNG signature + 4-byte length + 4-byte "IHDR" + 13-byte body + 4-byte CRC.
_IHDR_END = 33


def apply_exif_orientation(arr: np.ndarray, orientation: int) -> np.ndarray:
    """Apply EXIF orientation 1..8 to an ``(H, W)`` or ``(H, W, C)`` array."""
    if orientation == 2:
        return np.ascontiguousarray(arr[:, ::-1])
    if orientation == 3:
        return np.ascontiguousarray(arr[::-1, ::-1])
    if orientation == 4:
        return np.ascontiguousarray(arr[::-1, :])
    if orientation == 5:
        return np.ascontiguousarray(np.swapaxes(arr, 0, 1))
    if orientation == 6:
        return np.ascontiguousarray(np.rot90(arr, k=3))
    if orientation == 7:
        return np.ascontiguousarray(np.swapaxes(arr[::-1, ::-1], 0, 1))
    if orientation == 8:
        return np.ascontiguousarray(np.rot90(arr, k=1))
    return arr


def read_png_16(source: str | Path | bytes) -> tuple[np.ndarray, int] | None:
    """Decode a 16-bit PNG (grey, RGB, grey+alpha, or RGBA) without 8-bit truncation.

    Returns ``(pixels_uint16, colour_type)`` or ``None`` when the file is not a 16-bit PNG
    of one of those colour types (letting Pillow handle 8-bit and indexed PNGs).
    """
    if isinstance(source, bytes):
        header = source[:29]
    else:
        with open(source, "rb") as file:
            header = file.read(29)
    if len(header) < 29 or header[:8] != _PNG_SIG:
        return None
    length, kind = struct.unpack(">I4s", header[8:16])
    if kind != b"IHDR" or length < 13:
        return None
    _, _, depth, colour, comp, filt, interlace = struct.unpack(">IIBBBBB", header[16:29])
    if (
        depth != 16
        or colour not in _PNG_CHANNELS
        or comp != 0
        or filt != 0
        or interlace not in (0, 1)
    ):
        return None

    # Use np.frombuffer for pre-verified bytes or np.fromfile for non-ASCII Windows paths.
    raw = (
        np.frombuffer(source, dtype=np.uint8)
        if isinstance(source, bytes)
        else np.fromfile(source, dtype=np.uint8)
    )
    decoded = cv2.imdecode(raw, cv2.IMREAD_UNCHANGED)
    if decoded is None:
        raise OSError("OpenCV could not decode 16-bit PNG.")
    if decoded.dtype != np.uint16:
        raise OSError(f"Expected 16-bit PNG pixels, got {decoded.dtype}.")

    if colour == 0:
        if decoded.ndim == 3 and decoded.shape[2] == 1:
            decoded = decoded[:, :, 0]
        if decoded.ndim != 2:
            raise OSError(f"Unexpected shape for 16-bit grey PNG: {decoded.shape}")
        # OpenCV expands RGB tRNS to BGRA, but leaves a grey tRNS image as
        # a single plane. Recover its key while samples are still 16-bit.
        offset = _IHDR_END
        while offset + 12 <= raw.size:
            length = struct.unpack_from(">I", raw, offset)[0]
            end = offset + 12 + length
            if end > raw.size:
                break
            kind = bytes(raw[offset + 4 : offset + 8])
            if kind == b"tRNS" and length == 2:
                key = struct.unpack_from(">H", raw, offset + 8)[0]
                alpha = np.where(decoded == key, 0, 65535).astype(np.uint16)
                return np.ascontiguousarray(np.stack((decoded, alpha), axis=-1)), 4
            if kind == b"IDAT":
                break
            offset = end
        return np.ascontiguousarray(decoded), 0
    if colour == 2:
        if decoded.ndim == 3 and decoded.shape[2] == 4:
            return np.ascontiguousarray(cv2.cvtColor(decoded, cv2.COLOR_BGRA2RGBA)), 6
        if decoded.ndim != 3 or decoded.shape[2] != 3:
            raise OSError(f"Unexpected shape for 16-bit RGB PNG: {decoded.shape}")
        return np.ascontiguousarray(cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB)), 2
    if colour == 4:
        # OpenCV expands PNG grey+alpha (colour type 4) to 4-channel BGRA [G, G, G, A].
        if decoded.ndim == 3 and decoded.shape[2] == 4:
            return np.ascontiguousarray(np.stack((decoded[:, :, 0], decoded[:, :, 3]), axis=-1)), 4
        if decoded.ndim == 3 and decoded.shape[2] == 2:
            return np.ascontiguousarray(decoded), 4
        raise OSError(f"Unexpected shape for 16-bit grey+alpha PNG: {decoded.shape}")
    if decoded.ndim != 3 or decoded.shape[2] != 4:
        raise OSError(f"Unexpected shape for 16-bit RGBA PNG: {decoded.shape}")
    return np.ascontiguousarray(cv2.cvtColor(decoded, cv2.COLOR_BGRA2RGBA)), 6


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + tag
        + payload
        + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
    )


def _build_png_ancillary_chunks(
    icc_profile: bytes | None = None,
    exif_bytes: bytes | None = None,
    ppi: int | None = None,
) -> bytes:
    extra = bytearray()
    if ppi is not None:
        # Pixels per metre; the unit byte 1 says so.
        per_metre = round(ppi / 0.0254)
        extra.extend(_png_chunk(b"pHYs", struct.pack(">IIB", per_metre, per_metre, 1)))
    if icc_profile:
        extra.extend(_png_chunk(b"iCCP", b"ICC Profile\x00\x00" + zlib.compress(icc_profile)))
    if exif_bytes:
        raw_exif = exif_bytes[6:] if exif_bytes.startswith(b"Exif\x00\x00") else exif_bytes
        if raw_exif:
            extra.extend(_png_chunk(b"eXIf", raw_exif))
    return bytes(extra)


def write_png_16_strips(
    destination: Path | BinaryIO,
    size: tuple[int, int],
    rows: Callable[[int, int], np.ndarray],
    *,
    color_type: int,
    icc_profile: bytes | None = None,
    exif_bytes: bytes | None = None,
    ppi: int | None = None,
    level: int = 2,
    cancelled: Callable[[], bool] | None = None,
    precompressed: png_writer.StripPrecompressor | None = None,
) -> None:
    """Write a 16-bit PNG in strips on several cores with Pillow's zlib-ng (or Python zlib)."""
    extra = _build_png_ancillary_chunks(icc_profile=icc_profile, exif_bytes=exif_bytes, ppi=ppi)

    def _emit(file_obj: BinaryIO) -> None:
        png_writer.write_png(
            file_obj,
            size,
            rows,
            level=level,
            bit_depth=16,
            color_type=color_type,
            filter_mode="sub",
            raw_chunks=extra,
            cancelled=cancelled,
            precompressed=precompressed,
        )

    if hasattr(destination, "write"):
        _emit(destination)
        return
    with open(destination, "wb") as file:
        _emit(file)


def write_png_16(
    destination: Path | BinaryIO,
    pixels: np.ndarray,
    *,
    icc_profile: bytes | None = None,
    exif_bytes: bytes | None = None,
    ppi: int | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> None:
    """Write a 16-bit PNG (grey, RGB, or RGBA) with optional iCCP, eXIf and pHYs."""
    arr = np.asarray(pixels, dtype=np.uint16)
    if arr.ndim == 2:
        color_type = 0
    elif arr.ndim == 3 and arr.shape[2] == 3:
        color_type = 2
    elif arr.ndim == 3 and arr.shape[2] == 4:
        color_type = 6
    else:
        raise ValueError(f"Unsupported 16-bit PNG array shape: {arr.shape}")

    if png_writer.fast_export_enabled("LOCALSR_PNG16_FAST"):
        height, width = int(arr.shape[0]), int(arr.shape[1])
        write_png_16_strips(
            destination,
            (width, height),
            lambda top, bottom: arr[top:bottom],
            color_type=color_type,
            icc_profile=icc_profile,
            exif_bytes=exif_bytes,
            ppi=ppi,
            cancelled=cancelled,
        )
        return

    if color_type == 0:
        encode_input = np.ascontiguousarray(arr)
    elif color_type == 2:
        encode_input = cv2.cvtColor(np.ascontiguousarray(arr), cv2.COLOR_RGB2BGR)
    else:
        encode_input = cv2.cvtColor(np.ascontiguousarray(arr), cv2.COLOR_RGBA2BGRA)

    ok, encoded = cv2.imencode(".png", encode_input)
    if not ok:
        raise OSError("OpenCV could not encode 16-bit PNG.")
    png_bytes = encoded.tobytes()

    extra = _build_png_ancillary_chunks(icc_profile=icc_profile, exif_bytes=exif_bytes, ppi=ppi)

    def _emit(file_obj) -> None:
        if extra:
            file_obj.write(png_bytes[:_IHDR_END])
            file_obj.write(extra)
            file_obj.write(png_bytes[_IHDR_END:])
        else:
            file_obj.write(png_bytes)

    if hasattr(destination, "write"):
        _emit(destination)
        return
    with open(destination, "wb") as file:
        _emit(file)


def _decode_lzw_strip(data: bytes, *, out: int) -> bytes:
    """Use Pillow's bundled libtiff to decode a TIFF LZW segment as raw bytes.

    The synthetic one-strip TIFF has no predictor, orientation, or colour conversion.
    LZW compresses bytes, so this preserves even 16-bit samples from colour and
    planar images. tifffile handles the original TIFF's sample layout and predictor.
    """
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags[TiffImagePlugin.IMAGEWIDTH] = out
    tags[TiffImagePlugin.IMAGELENGTH] = 1
    tags[TiffImagePlugin.BITSPERSAMPLE] = (8,)
    tags[TiffImagePlugin.COMPRESSION] = 5  # LZW
    tags[TiffImagePlugin.PHOTOMETRIC_INTERPRETATION] = 1  # minisblack
    tags[TiffImagePlugin.STRIPOFFSETS] = (0,)  # relative to end of directory
    tags[TiffImagePlugin.SAMPLESPERPIXEL] = 1
    tags[TiffImagePlugin.ROWSPERSTRIP] = 1
    tags[TiffImagePlugin.STRIPBYTECOUNTS] = (len(data),)
    with io.BytesIO() as stream:
        tags.save(stream)
        stream.write(data)
        stream.seek(0)
        # The segment size comes from tifffile's expected decoded byte count.
        # Open the synthetic TIFF directly, so Pillow's input-image pixel limit
        # is not applied to the byte count of an already-validated image.
        with TiffImagePlugin.TiffImageFile(stream) as strip:
            return strip.tobytes()


def _read_lzw_with_pillow(
    source: str | Path | bytes,
    photometric: int,
    extrasamples: tuple[int, ...],
    note: Callable[[str], None] | None,
) -> np.ndarray:
    """Last resort for a readable LZW TIFF whose full-width decode failed."""
    with Image.open(io.BytesIO(source) if isinstance(source, bytes) else source) as opened:
        orientation = int(opened.getexif().get(274, 1) or 1)
        image = ImageOps.exif_transpose(opened)
        if image.mode.startswith("I;16"):
            pixels = np.asarray(image, dtype=np.uint16)
            if photometric == 0:
                pixels = np.uint16(65535) - pixels
        else:
            # Pillow has already interpreted the photometric and associated alpha
            # tags. Preserve only the first ExtraSample if it is actual alpha.
            has_alpha = extrasamples[:1] in ((1,), (2,)) and bool(
                {"A", "a"}.intersection(image.getbands())
            )
            mode = (
                ("LA" if has_alpha else "L")
                if photometric in (0, 1)
                else ("RGBA" if has_alpha else "RGB")
            )
            pixels = np.asarray(image.convert(mode), dtype=np.uint16) * 257
            message = "The LZW TIFF was read at 8 bits."
            if note is not None:
                note(message)
            else:
                warnings.warn(message, RuntimeWarning, stacklevel=2)
    # The normal reader returns pixels in stored orientation. Pillow already
    # oriented them, so undo that here for the caller to apply orientation once.
    return apply_exif_orientation(pixels, {6: 8, 8: 6}.get(orientation, orientation))


def read_tiff_16(
    source: str | Path | bytes,
    sample_bits: int | None = None,
    *,
    note: Callable[[str], None] | None = None,
) -> np.ndarray:
    """Read the first page of a high-bit-depth unsigned integer TIFF via tifffile as uint16."""
    tiff_input = io.BytesIO(source) if isinstance(source, bytes) else source
    with tifffile.TiffFile(tiff_input) as tf:
        page = tf.pages[0]
        photometric = int(page.photometric)
        planarconfig = int(page.planarconfig)
        sampleformat = int(page.sampleformat)
        page_bits = int(page.bitspersample)
        extrasamples = tuple(int(v) for v in (page.extrasamples or ()))
        if sampleformat == 3:
            raise OSError("Floating-point colour TIFF is not supported.")
        if sampleformat == 2:
            raise OSError("Signed integer TIFF is not supported.")
        if sampleformat != 1:
            raise OSError(f"Unsupported TIFF sample format: {sampleformat}.")
        if page.compression == tifffile.COMPRESSION.LZW:
            codecs = tifffile.TIFF.DECOMPRESSORS
            try:
                codecs[5]
            except KeyError:
                # The pinned tifffile has no LZW decoder without imagecodecs.
                # Register once in its codec cache, before this page's decoder
                # is constructed. setdefault also permits concurrent readers.
                codecs._codecs.setdefault(5, _decode_lzw_strip)
        try:
            arr = page.asarray()
        except (OSError, ValueError, NotImplementedError, SyntaxError, OverflowError):
            if page.compression != tifffile.COMPRESSION.LZW or page_bits != 16:
                raise
            return _read_lzw_with_pillow(source, photometric, extrasamples, note)
    if arr.ndim == 3 and planarconfig == 2:
        arr = np.ascontiguousarray(np.moveaxis(arr, 0, -1))
    if arr.ndim not in (2, 3):
        raise OSError("Unsupported TIFF channel layout.")
    # ExtraSamples: 1 = associated alpha, 2 = unassociated alpha, 0 = unspecified
    # (e.g. an IR dust channel or saved selection). Keep only a real first alpha
    # sample and drop unspecified or further extra samples.
    first_extra = extrasamples[0] if extrasamples else None
    has_associated_alpha = False
    if arr.ndim == 3:
        if photometric in (0, 1):
            if arr.shape[2] < 1:
                raise OSError("Unsupported TIFF channel layout.")
            if arr.shape[2] >= 2 and first_extra in (1, 2):
                arr = np.ascontiguousarray(arr[:, :, :2])
                has_associated_alpha = first_extra == 1
            else:
                arr = np.ascontiguousarray(arr[:, :, 0])
        elif photometric == 2:
            if arr.shape[2] < 3:
                raise OSError("Unsupported TIFF channel layout.")
            if arr.shape[2] > 3 and first_extra in (1, 2):
                arr = np.ascontiguousarray(arr[:, :, :4])
                has_associated_alpha = first_extra == 1
            elif arr.shape[2] > 3:
                arr = np.ascontiguousarray(arr[:, :, :3])
        elif arr.shape[2] == 1:
            arr = arr[:, :, 0]
        elif arr.shape[2] not in (2, 3, 4):
            raise OSError("Unsupported TIFF channel layout.")
    if np.issubdtype(arr.dtype, np.floating):
        raise OSError("Floating-point colour TIFF is not supported.")
    if np.issubdtype(arr.dtype, np.signedinteger):
        raise OSError("Signed integer TIFF is not supported.")
    if not np.issubdtype(arr.dtype, np.unsignedinteger):
        raise OSError(f"Unsupported TIFF sample dtype: {arr.dtype}.")
    effective_bits = (
        page_bits
        if sample_bits is None
        else (max(sample_bits, page_bits) if page_bits > 16 else sample_bits)
    )
    if effective_bits < 1 or effective_bits > 32:
        raise OSError(f"Unsupported TIFF bit depth: {effective_bits}.")
    if arr.dtype != np.uint16 or effective_bits != 16:
        max_val = float((1 << effective_bits) - 1)
        scaled = np.clip(np.rint(arr.astype(np.float64) * (65535.0 / max_val)), 0, 65535)
        arr = scaled.astype(np.uint16)
    if photometric == 0:
        # MINISWHITE stores 0 as white and 65535 as black; invert luma only, not alpha.
        if arr.ndim == 2:
            arr = np.uint16(65535) - arr
        else:
            arr = arr.copy()
            arr[..., 0] = np.uint16(65535) - arr[..., 0]
    if has_associated_alpha and arr.ndim == 3 and arr.shape[2] in (2, 4):
        # Associated (premultiplied) alpha: unpremultiply so colour matches straight-alpha export.
        alpha = arr[..., -1]
        nonzero = alpha > 0
        if nonzero.any():
            arr = arr.copy()
            inv_alpha = 65535.0 / alpha[nonzero].astype(np.float64)
            for ch in range(arr.shape[2] - 1):
                plane = arr[..., ch]
                plane[nonzero] = np.clip(
                    np.rint(plane[nonzero].astype(np.float64) * inv_alpha), 0, 65535
                ).astype(np.uint16)
    return arr


def _tiff_extratags(
    exif_dict: dict[int, Any] | None,
) -> list[tuple[int, int | str, int, Any, bool]]:
    extratags: list[tuple[int, int | str, int, Any, bool]] = []
    if exif_dict:
        for tag, value in exif_dict.items():
            if tag == 274:
                extratags.append((274, "H", 1, int(value), False))
            elif tag in (40962, 40963):
                extratags.append((tag, "I", 1, int(value), False))
            elif tag in (306, 315, 33432):
                ascii_text = str(value).encode("ascii", "replace").decode("ascii")
                extratags.append((tag, "s", 0, ascii_text, False))
    return extratags


# tifffile disables automatic BigTIFF selection for compressed writes and uses
# 2**32 - 2**25 (32 MiB below classic TIFF's 32-bit offset limit) for raw ones.
CLASSIC_TIFF_LIMIT = 2**32 - 2**25


def _tiff_extratags_bytes(
    extratags: list[tuple[int, int | str, int, Any, bool]] | None,
) -> int:
    if not extratags:
        return 0
    total = 0
    for _code, dtype, count, value, _writeonce in extratags:
        total += 12
        if dtype == "s" and isinstance(value, (str, bytes)):
            total += len(value) + 1
        elif dtype == "H":
            total += 2 * max(1, count)
        elif dtype == "I":
            total += 4 * max(1, count)
        elif isinstance(value, (bytes, bytearray)):
            total += len(value)
        else:
            total += max(8, count * 8)
    return total


def tiff_encoded_size_bound(
    width: int,
    height: int,
    channels: int,
    dtype: Any,
    *,
    rowsperstrip: int | None = 64,
    icc_profile: bytes | None = None,
    extratags: list[tuple[int, int | str, int, Any, bool]] | None = None,
    exif_dict: dict[int, Any] | None = None,
    ppi: int | None = None,
) -> int:
    """Upper bound on a deflated TIFF's byte size, including strip and metadata overhead."""
    if width <= 0 or height <= 0 or channels <= 0:
        return 0
    itemsize = int(np.dtype(dtype).itemsize)
    row_bytes = width * channels * itemsize
    raw_bytes = row_bytes * height
    effective_rps = (
        max(1, 262_144 // max(1, row_bytes)) if rowsperstrip is None else max(1, int(rowsperstrip))
    )
    num_strips = (height + effective_rps - 1) // effective_rps
    deflate_overhead = (raw_bytes >> 12) + (raw_bytes >> 14) + (raw_bytes >> 25) + num_strips * 16
    strip_table_overhead = num_strips * 8
    tags = extratags if extratags is not None else _tiff_extratags(exif_dict)
    metadata_overhead = len(icc_profile or b"") + _tiff_extratags_bytes(tags)
    if ppi is not None:
        metadata_overhead += 48
    return 1024 + raw_bytes + deflate_overhead + strip_table_overhead + metadata_overhead


def tiff_requires_bigtiff(
    width: int,
    height: int,
    channels: int,
    dtype: Any,
    *,
    rowsperstrip: int | None = 64,
    icc_profile: bytes | None = None,
    extratags: list[tuple[int, int | str, int, Any, bool]] | None = None,
    exif_dict: dict[int, Any] | None = None,
    ppi: int | None = None,
) -> bool:
    """Whether a deflated TIFF needs BigTIFF to avoid classic TIFF's 32-bit offset limit."""
    return (
        tiff_encoded_size_bound(
            width,
            height,
            channels,
            dtype,
            rowsperstrip=rowsperstrip,
            icc_profile=icc_profile,
            extratags=extratags,
            exif_dict=exif_dict,
            ppi=ppi,
        )
        > CLASSIC_TIFF_LIMIT
    )


def _tiff_compress_strip(
    rows: Callable[[int, int], np.ndarray],
    top: int,
    bottom: int,
    dtype: Any,
    predictor: int | None,
    level: int,
) -> bytes:
    strip = np.ascontiguousarray(rows(top, bottom), dtype=dtype)
    if predictor == 2:
        diff = np.empty_like(strip)
        diff[:, 0] = strip[:, 0]
        if strip.shape[1] > 1:
            np.subtract(strip[:, 1:], strip[:, :-1], out=diff[:, 1:])
        raw = diff.tobytes()
    else:
        raw = strip.tobytes()
    return png_writer.zlib_compress(raw, level)


def write_tiff_strips(
    destination: Path | BinaryIO,
    size: tuple[int, int],
    channels: int,
    dtype: Any,
    rows: Callable[[int, int], np.ndarray],
    *,
    icc_profile: bytes | None = None,
    exif_dict: dict[int, Any] | None = None,
    ppi: int | None = None,
    level: int = 3,
    predictor: int | None = 2,
    rowsperstrip: int = 64,
    threads: int | None = None,
    cancelled: Callable[[], bool] | None = None,
    precompressed: png_writer.StripPrecompressor | None = None,
) -> None:
    """Write an 8- or 16-bit RGB/RGBA deflated TIFF in parallel strips."""
    width, height = size
    has_alpha = channels == 4
    extratags = _tiff_extratags(exif_dict)
    bigtiff = tiff_requires_bigtiff(
        width,
        height,
        channels,
        dtype,
        rowsperstrip=rowsperstrip,
        icc_profile=icc_profile,
        extratags=extratags,
        ppi=ppi,
    )
    # os.fdopen() handles from open_owned_temporary_verified have an int .name, which
    # tifffile's unnamed FileHandle passes to os.path.split().
    target: Path | str | tifffile.FileHandle = (
        tifffile.FileHandle(destination, mode="wb", name="image.tif")
        if hasattr(destination, "write") and not isinstance(destination, tifffile.FileHandle)
        else destination
    )
    tops = list(range(0, height, rowsperstrip))
    worker_count = threads or png_writer.workers()

    def _write_with_iter(strip_iter) -> None:
        tifffile.imwrite(
            target,
            strip_iter,
            shape=(height, width, channels),
            dtype=dtype,
            photometric="rgb",
            extrasamples=(["unassalpha"] if has_alpha else None),
            compression="adobe_deflate",
            predictor=predictor,
            rowsperstrip=rowsperstrip,
            metadata=None,
            software=False,
            bigtiff=bigtiff,
            iccprofile=icc_profile or None,
            extratags=extratags or None,
            **({"resolution": (ppi, ppi), "resolutionunit": "INCH"} if ppi is not None else {}),
        )

    try:
        if len(tops) <= 1 or worker_count <= 1:

            def _inline_strips():
                for index, top in enumerate(tops):
                    if cancelled is not None and cancelled():
                        raise InterruptedError("Cancelled during image export.")
                    pre = precompressed.take_future(index) if precompressed is not None else None
                    if pre is not None:
                        yield pre.result()
                        continue
                    yield _tiff_compress_strip(
                        rows, top, min(height, top + rowsperstrip), dtype, predictor, level
                    )

            _write_with_iter(_inline_strips())
            return

        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="tiff") as pool:
            in_flight: deque = deque()

            def _parallel_strips():
                try:
                    for index, top in enumerate(tops):
                        if cancelled is not None and cancelled():
                            raise InterruptedError("Cancelled during image export.")
                        pre = (
                            precompressed.take_future(index) if precompressed is not None else None
                        )
                        if pre is not None:
                            in_flight.append(pre)
                        else:
                            in_flight.append(
                                pool.submit(
                                    _tiff_compress_strip,
                                    rows,
                                    top,
                                    min(height, top + rowsperstrip),
                                    dtype,
                                    predictor,
                                    level,
                                )
                            )
                        while len(in_flight) > 2 * worker_count:
                            yield in_flight.popleft().result()
                    while in_flight:
                        yield in_flight.popleft().result()
                finally:
                    for future in in_flight:
                        future.cancel()

            _write_with_iter(_parallel_strips())
    finally:
        if precompressed is not None:
            precompressed.close(cancel=True)


def write_tiff_16(
    destination: Path | BinaryIO,
    pixels: np.ndarray,
    *,
    icc_profile: bytes | None = None,
    exif_dict: dict[int, Any] | None = None,
    ppi: int | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> None:
    """Write a 16-bit RGB or RGBA deflated TIFF with optional ICC, allow-listed EXIF and PPI."""
    arr = np.ascontiguousarray(pixels, dtype=np.uint16)
    has_alpha = arr.ndim == 3 and arr.shape[2] == 4
    if (
        png_writer.fast_export_enabled("LOCALSR_TIFF_FAST")
        and arr.ndim == 3
        and arr.shape[2] in (3, 4)
    ):
        height, width, channels = int(arr.shape[0]), int(arr.shape[1]), int(arr.shape[2])
        write_tiff_strips(
            destination,
            (width, height),
            channels,
            np.uint16,
            lambda top, bottom: arr[top:bottom],
            icc_profile=icc_profile,
            exif_dict=exif_dict,
            ppi=ppi,
            level=2,
            predictor=2,
            rowsperstrip=64,
            cancelled=cancelled,
        )
        return

    extratags = _tiff_extratags(exif_dict)
    height, width = int(arr.shape[0]), int(arr.shape[1])
    channels = int(arr.shape[2]) if arr.ndim == 3 else 1
    bigtiff = tiff_requires_bigtiff(
        width,
        height,
        channels,
        arr.dtype,
        rowsperstrip=None,
        icc_profile=icc_profile,
        extratags=extratags,
        ppi=ppi,
    )
    # os.fdopen() handles from open_owned_temporary_verified have an int .name, which
    # tifffile's unnamed FileHandle passes to os.path.split().
    target: Path | str | tifffile.FileHandle = (
        tifffile.FileHandle(destination, mode="wb", name="image.tif")
        if hasattr(destination, "write") and not isinstance(destination, tifffile.FileHandle)
        else destination
    )
    tifffile.imwrite(
        target,
        arr,
        photometric="rgb",
        extrasamples=(["unassalpha"] if has_alpha else None),
        compression="adobe_deflate",
        metadata=None,
        software=False,
        bigtiff=bigtiff,
        iccprofile=icc_profile or None,
        extratags=extratags or None,
        **({"resolution": (ppi, ppi), "resolutionunit": "INCH"} if ppi is not None else {}),
    )
