"""A PNG writer for large 8-bit RGB results, on several cores and without a full-size copy.

Pillow writes a PNG on one core, from a full-size picture (4 bytes a pixel): for a photo of
12 MP enlarged 4x (192 MP), about 11 s and 768 MB on an M1 Pro. This writer reads the
result's planes in strips of rows, filters each row as Pillow does, and deflates the strips
on several cores into one zlib stream, each strip primed with the 32 KB of filtered rows
before it, as pigz does, so the file stays about as small as Pillow's. Deflate runs in the
zlib-ng library Pillow itself writes PNGs with when it is a library of its own (macOS;
Pillow 13 links it into its module on Linux and Windows), else in the zlib-ng binding (the
``zlib-ng`` wheel, Linux and Windows) at level 5 at most (ZLIB_NG_MAX_LEVEL), else in
Python's zlib at level 4 at most (CLASSIC_ZLIB_MAX_LEVEL). The chunks around the pixels (ICC profile, density, EXIF) are
Pillow's own, taken from a one-pixel picture saved with the same options.

The file is written to an open handle; making it visible under its final name stays with
the caller (output_publish), after this returns.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import glob
import io
import os
import struct
import sys
import threading
import zlib
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, BinaryIO

import numpy as np
from PIL import Image

# Rows per strip: about 3 MB of a 16,000 px wide picture, enough for deflate to stream well.
STRIP_ROWS = 64
# The window deflate looks back over; a strip is primed with this much before it.
WINDOW = 32 * 1024
# Pillow writes IDAT chunks of this size; the reader does not care, it keeps the file tidy.
IDAT_BYTES = 1 << 20
# Below this many pixels, Pillow's own writer is fast enough and this one adds nothing.
MIN_PIXELS = 2_000_000
LEGACY_MIN_PIXELS = 16_000_000
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_COLOR_CHANNELS = {0: 1, 2: 3, 6: 4}
_PNG_PIL_MODE = {0: "L", 2: "RGB", 6: "RGBA"}
_FALSE_ENV = frozenset({"0", "false", "no", "off"})


def fast_export_enabled(override_env: str | None = None) -> bool:
    """Whether the fast export defaults are enabled.

    ``LOCALSR_FAST_EXPORT=0`` disables every fast export default at once; an optional
    per-path environment variable (e.g. ``LOCALSR_PNG_FAST``) overrides it when set.
    """
    if override_env:
        specific = os.environ.get(override_env)
        if specific is not None and specific.strip() != "":
            return specific.strip().lower() not in _FALSE_ENV
    master = os.environ.get("LOCALSR_FAST_EXPORT")
    if master is not None and master.strip() != "":
        return master.strip().lower() not in _FALSE_ENV
    return True


def effective_min_pixels() -> int:
    """Pixel threshold for multi-threaded PNG strip encoding, respecting test overrides."""
    if MIN_PIXELS != 2_000_000:
        return MIN_PIXELS
    return MIN_PIXELS if fast_export_enabled("LOCALSR_PNG_FAST") else LEGACY_MIN_PIXELS


def overlap_export_enabled() -> bool:
    """Whether completed tile row-bands pre-compress PNG/TIFF strips while later tiles run."""
    return fast_export_enabled("LOCALSR_OVERLAP_EXPORT")


def workers() -> int:
    """The strips deflated at once: the performance cores, as the other work then waits."""
    return max(1, min(8, (os.cpu_count() or 2) - 2))


class _ZStream(ctypes.Structure):
    """zlib's z_stream (zlib-ng keeps it in its zlib-compatible build)."""

    _fields_ = [
        ("next_in", ctypes.c_void_p),
        ("avail_in", ctypes.c_uint),
        ("total_in", ctypes.c_ulong),
        ("next_out", ctypes.c_void_p),
        ("avail_out", ctypes.c_uint),
        ("total_out", ctypes.c_ulong),
        ("msg", ctypes.c_char_p),
        ("state", ctypes.c_void_p),
        ("zalloc", ctypes.c_void_p),
        ("zfree", ctypes.c_void_p),
        ("opaque", ctypes.c_void_p),
        ("data_type", ctypes.c_int),
        ("adler", ctypes.c_ulong),
        ("reserved", ctypes.c_ulong),
    ]


def _pillow_zlib() -> ctypes.CDLL | None:
    """The zlib-ng library beside Pillow's own modules, if it is a library of its own.

    A packaged engine (PyInstaller) keeps Pillow's libraries in its own folder, not in
    PIL/.dylibs or pillow.libs, beside a plain zlib it must not take for zlib-ng."""
    import PIL

    folder = os.path.dirname(PIL.__file__)
    patterns = (
        [os.path.join(folder, ".dylibs", "libz*.dylib")]
        if sys.platform == "darwin"
        else [os.path.join(os.path.dirname(folder), "pillow.libs", "libz*.so*")]
    )
    bundle = getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) else None
    if bundle:
        suffix = {"darwin": ".dylib", "win32": ".dll"}.get(sys.platform, ".so*")
        for place in (bundle, os.path.join(bundle, "pillow.libs")):
            patterns.append(os.path.join(place, f"libz*zlib-ng*{suffix}"))
            # Linux wheels name it libz-<hash>.so.1.3.1.zlib-ng.
            patterns.append(os.path.join(place, "libz*.so*zlib-ng"))
    for pattern in patterns:
        for path in sorted(glob.glob(pattern)):
            try:
                library = ctypes.CDLL(path)
                library.zlibVersion.restype = ctypes.c_char_p
                if not library.zlibVersion().startswith(b"1."):
                    continue
                library.deflateInit2_.argtypes = [
                    ctypes.POINTER(_ZStream),
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_int,
                ]
                library.deflateSetDictionary.argtypes = [
                    ctypes.POINTER(_ZStream),
                    ctypes.c_char_p,
                    ctypes.c_uint,
                ]
                library.deflate.argtypes = [ctypes.POINTER(_ZStream), ctypes.c_int]
                library.deflateEnd.argtypes = [ctypes.POINTER(_ZStream)]
                library.deflateBound.argtypes = [ctypes.POINTER(_ZStream), ctypes.c_ulong]
                library.deflateBound.restype = ctypes.c_ulong
                return library
            except (OSError, AttributeError):
                continue
    return None


_NATIVE: ctypes.CDLL | None | bool = False


def _native() -> ctypes.CDLL | None:
    global _NATIVE
    if _NATIVE is False:
        _NATIVE = _pillow_zlib()
    return _NATIVE or None


# The highest level Python's zlib deflates PNG strips at. Pillow links its zlib-ng into its
# own module on Linux and Windows, so without the zlib-ng binding the strips go to Python's
# (classic) zlib, whose level 6 took 4.3-5x the time of its level 4 on 12-48 MP results (lane
# 451: 1.30 s against 0.30 s for 12 MP on two cores) for files 5-7 % smaller.
# LOCALSR_PNG_FAST=0 keeps the level given, for both caps.
CLASSIC_ZLIB_MAX_LEVEL = 4
# The highest level the zlib-ng binding deflates PNG strips at. On 12-48 MP results (lane 453,
# ddp, two cores) its level 5 took 0.21 s / 0.80 s against classic level 4's 0.31 s / 1.20 s,
# for files 3.5-4.6 % smaller; its level 6 took 0.36 s / 1.60 s for 1.8-2.8 % less again.
ZLIB_NG_MAX_LEVEL = 5

_ZLIB_NG: Any = False


def _zlib_ng() -> Any:
    """The zlib-ng binding's zlib-compatible module (the ``zlib-ng`` wheel), or None.

    It carries zlib-ng linked into its own extension, for Linux and Windows, where Pillow
    keeps its zlib-ng inside its module. ``LOCALSR_ZLIB_NG=0`` (or ``LOCALSR_FAST_EXPORT=0``)
    leaves the strips to Python's zlib."""
    global _ZLIB_NG
    if _ZLIB_NG is False:
        try:
            from zlib_ng import zlib_ng
        except ImportError:
            _ZLIB_NG = None
        else:
            _ZLIB_NG = zlib_ng
    if _ZLIB_NG is None or not fast_export_enabled("LOCALSR_ZLIB_NG"):
        return None
    return _ZLIB_NG


def _python_deflate(lines: bytes, prime: bytes, last: bool, level: int) -> bytes:
    """Deflate a strip in the zlib-ng binding, else in Python's zlib, each at its level cap."""
    module = _zlib_ng()
    cap = ZLIB_NG_MAX_LEVEL
    if module is None:
        module, cap = zlib, CLASSIC_ZLIB_MAX_LEVEL
    if level > cap and fast_export_enabled("LOCALSR_PNG_FAST"):
        level = cap
    compressor = (
        module.compressobj(level, module.DEFLATED, -15, zdict=prime)
        if prime
        else module.compressobj(level, module.DEFLATED, -15)
    )
    return compressor.compress(lines) + compressor.flush(
        module.Z_FINISH if last else module.Z_SYNC_FLUSH
    )


def _without_native(lines: bytes, prime: bytes, last: bool, level: int) -> bytes:
    """A library that will not start (memory, a version it refuses) is not used again: this
    strip and the rest go to the zlib-ng binding or Python's zlib, whose strips join the
    others' unchanged (each ends on a byte boundary)."""
    global _NATIVE
    _NATIVE = None
    return _python_deflate(lines, prime, last, level)


_UINT32_MAX = 0xFFFF_FFFF


def _raw_deflate(lines: bytes, prime: bytes, last: bool, level: int) -> bytes:
    """Raw deflate of ``lines`` with ``prime`` as the window before it, ended with a sync
    flush, or as the end of the stream when ``last``."""
    if len(lines) > _UINT32_MAX:
        return _python_deflate(lines, prime, last, level)
    library = _native()
    if library is None:
        return _python_deflate(lines, prime, last, level)
    stream = _ZStream()
    version = library.zlibVersion()
    if library.deflateInit2_(
        ctypes.byref(stream), level, 8, -15, 8, 0, version, ctypes.sizeof(_ZStream)
    ):
        return _without_native(lines, prime, last, level)
    try:
        if prime and library.deflateSetDictionary(ctypes.byref(stream), prime, len(prime)):
            return _without_native(lines, prime, last, level)
        capacity = int(library.deflateBound(ctypes.byref(stream), len(lines))) + 64
        if capacity > _UINT32_MAX:
            return _python_deflate(lines, prime, last, level)
        output = ctypes.create_string_buffer(capacity)
        source = ctypes.c_char_p(lines)
        stream.next_in = ctypes.cast(source, ctypes.c_void_p)
        stream.avail_in = len(lines)
        stream.next_out = ctypes.cast(output, ctypes.c_void_p)
        stream.avail_out = capacity
        # Z_FINISH ends with Z_STREAM_END (1) once all is written; Z_SYNC_FLUSH (2) with Z_OK
        # (0), which a full buffer also returns with output still pending.
        status = library.deflate(ctypes.byref(stream), 4 if last else 2)
        if status != (1 if last else 0) or stream.avail_in or (not last and not stream.avail_out):
            raise OSError("The PNG encoder failed.")
        return output.raw[: capacity - stream.avail_out]
    finally:
        library.deflateEnd(ctypes.byref(stream))


_LIBDEFLATE: ctypes.CDLL | None | bool = False
_LIBDEFLATE_TLS = threading.local()


class _LibdeflateHandle:
    """Thread-local libdeflate compressor wrapper that frees its native state on exit."""

    def __init__(self, library: ctypes.CDLL, level: int) -> None:
        self._library = library
        self.ptr = library.libdeflate_alloc_compressor(level)

    def __del__(self) -> None:
        ptr = getattr(self, "ptr", None)
        if ptr:
            self.ptr = None
            try:
                self._library.libdeflate_free_compressor(ptr)
            except Exception:  # noqa: BLE001 - interpreter teardown
                pass


def _load_libdeflate() -> ctypes.CDLL | None:
    """Locate libdeflate if bundled or installed on the host, binding its zlib C API."""
    candidates: list[str] = []
    frozen = bool(getattr(sys, "frozen", False))
    bundle = getattr(sys, "_MEIPASS", None) if frozen else None
    if bundle:
        suffix = {"darwin": ".dylib", "win32": ".dll"}.get(sys.platform, ".so*")
        candidates.extend(sorted(glob.glob(os.path.join(bundle, f"*deflate*{suffix}"))))
    if not frozen:
        # Development runs only: a packaged app never loads a host library (an unrelated
        # libdeflate in a user-writable folder or on the DLL search path is not ours).
        if sys.platform == "darwin":
            candidates.extend(
                [
                    "/opt/homebrew/lib/libdeflate.0.dylib",
                    "/usr/local/lib/libdeflate.0.dylib",
                    "libdeflate.0.dylib",
                    "libdeflate.dylib",
                ]
            )
        elif sys.platform == "win32":
            candidates.extend(["libdeflate.dll", "deflate.dll"])
        else:
            candidates.extend(["libdeflate.so.0", "libdeflate.so"])
        found = ctypes.util.find_library("deflate")
        if found:
            candidates.append(found)

    seen: set[str] = set()
    for path in candidates:
        if not path or path in seen:
            continue
        seen.add(path)
        try:
            library = ctypes.CDLL(path)
            library.libdeflate_alloc_compressor.argtypes = [ctypes.c_int]
            library.libdeflate_alloc_compressor.restype = ctypes.c_void_p
            library.libdeflate_free_compressor.argtypes = [ctypes.c_void_p]
            library.libdeflate_free_compressor.restype = None
            library.libdeflate_zlib_compress.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_void_p,
                ctypes.c_size_t,
            ]
            library.libdeflate_zlib_compress.restype = ctypes.c_size_t
            library.libdeflate_zlib_compress_bound.argtypes = [
                ctypes.c_void_p,
                ctypes.c_size_t,
            ]
            library.libdeflate_zlib_compress_bound.restype = ctypes.c_size_t
            return library
        except (OSError, AttributeError):
            continue
    return None


def _libdeflate() -> ctypes.CDLL | None:
    global _LIBDEFLATE
    if _LIBDEFLATE is False:
        _LIBDEFLATE = _load_libdeflate()
    return _LIBDEFLATE or None


_DEFLATE_MODULE: Any = False


def _deflate_module() -> Any:
    """The ``deflate`` wheel (libdeflate statically linked, MIT), or None without it.

    Every packaged build ships this wheel, so this is the path a release takes; the ctypes
    loader above stays for development hosts that have a system libdeflate instead.
    """
    global _DEFLATE_MODULE
    if _DEFLATE_MODULE is False:
        try:
            import deflate

            _DEFLATE_MODULE = deflate if hasattr(deflate, "zlib_compress") else None
        except ImportError:
            _DEFLATE_MODULE = None
    return _DEFLATE_MODULE


def libdeflate_available() -> bool:
    """Whether libdeflate is loadable for single-shot zlib strip compression (TIFF)."""
    return _deflate_module() is not None or _libdeflate() is not None


def _libdeflate_zlib_compress(data: bytes, level: int) -> bytes:
    library = _libdeflate()
    if library is None:
        raise OSError("libdeflate is unavailable.")
    cache: dict[int, _LibdeflateHandle] | None = getattr(_LIBDEFLATE_TLS, "handles", None)
    if cache is None:
        cache = {}
        _LIBDEFLATE_TLS.handles = cache
    handle = cache.get(level)
    if handle is None or not handle.ptr or handle._library is not library:
        handle = _LibdeflateHandle(library, level)
        if not handle.ptr:
            raise OSError("libdeflate_alloc_compressor failed.")
        cache[level] = handle
    bound = int(library.libdeflate_zlib_compress_bound(handle.ptr, len(data)))
    output = ctypes.create_string_buffer(bound)
    written = int(library.libdeflate_zlib_compress(handle.ptr, data, len(data), output, bound))
    if written <= 0:
        raise OSError("libdeflate_zlib_compress failed.")
    return output.raw[:written]


def _zlib_ng_or_zlib(data: bytes, level: int) -> bytes:
    """One zlib stream in the zlib-ng binding (Linux and Windows, where Pillow keeps its own
    zlib-ng inside its module), else in Python's classic zlib."""
    module = _zlib_ng()
    if module is not None:
        return module.compress(data, level)
    return zlib.compress(data, level)


def zlib_compress(data: bytes, level: int = 6) -> bytes:
    """Standard zlib-wrapped deflate using libdeflate (when available for TIFF strips),
    falling back to Pillow's zlib-ng library, then the zlib-ng binding and then Python's
    stdlib zlib."""
    if len(data) > _UINT32_MAX:
        return _zlib_ng_or_zlib(data, level)
    if fast_export_enabled("LOCALSR_LIBDEFLATE") and libdeflate_available():
        # libdeflate level 1 matches zlib-ng level 2-3 file sizes at 1.58-2.14x higher speed
        # on 8-bit and 16-bit predictor=2 TIFF strips.
        ld_level = 1 if level <= 3 else min(12, max(1, int(level)))
        module = _deflate_module()
        if module is not None:
            try:
                return bytes(module.zlib_compress(data, ld_level))
            except MemoryError:
                raise
            except Exception:  # noqa: BLE001 - fall back to the other encoders
                global _DEFLATE_MODULE
                _DEFLATE_MODULE = None
        try:
            if _libdeflate() is not None:
                return _libdeflate_zlib_compress(data, ld_level)
        except OSError:
            global _LIBDEFLATE
            _LIBDEFLATE = None
    library = _native()
    if library is None:
        return _zlib_ng_or_zlib(data, level)
    stream = _ZStream()
    version = library.zlibVersion()
    if library.deflateInit2_(
        ctypes.byref(stream), level, 8, 15, 8, 0, version, ctypes.sizeof(_ZStream)
    ):
        global _NATIVE
        _NATIVE = None
        return _zlib_ng_or_zlib(data, level)
    try:
        capacity = int(library.deflateBound(ctypes.byref(stream), len(data))) + 64
        if capacity > _UINT32_MAX:
            return _zlib_ng_or_zlib(data, level)
        output = ctypes.create_string_buffer(capacity)
        source = ctypes.c_char_p(data)
        stream.next_in = ctypes.cast(source, ctypes.c_void_p)
        stream.avail_in = len(data)
        stream.next_out = ctypes.cast(output, ctypes.c_void_p)
        stream.avail_out = capacity
        status = library.deflate(ctypes.byref(stream), 4)
        if status != 1 or stream.avail_in:
            raise OSError("The zlib encoder failed.")
        return output.raw[: capacity - stream.avail_out]
    finally:
        library.deflateEnd(ctypes.byref(stream))


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _chunks(encoded: bytes) -> list[tuple[bytes, bytes]]:
    position, found = len(_PNG_SIGNATURE), []
    while position < len(encoded):
        (length,) = struct.unpack(">I", encoded[position : position + 4])
        kind = encoded[position + 4 : position + 8]
        found.append((kind, encoded[position + 8 : position + 8 + length]))
        position += 12 + length
    return found


def _pillow_chunks(mode: str, options: dict[str, Any]) -> tuple[list, list]:
    """The chunks Pillow writes before and after the pixels for these save options."""
    encoded = io.BytesIO()
    Image.new(mode, (1, 1)).save(encoded, format="PNG", **options)
    chunks = _chunks(encoded.getvalue())
    kinds = [kind for kind, _ in chunks]
    first, last = kinds.index(b"IDAT"), len(kinds) - 1 - kinds[::-1].index(b"IDAT")
    before = chunks[1:first]
    after = [chunk for chunk in chunks[last + 1 :] if chunk[0] != b"IEND"]
    return before, after


# What a filtered byte costs in the filter choice: its distance from zero as a signed byte.
_COST = np.minimum(np.arange(256), 256 - np.arange(256)).astype(np.uint8)


# Pillow tries the filters in this order and keeps an earlier one on a tie (Average only
# when asked to optimise, which LocalSR does not).
_FILTER_ORDER = np.array([0, 2, 1, 4], dtype=np.uint8)

# Rows are filtered in parts of about this many bytes: the filter choice needs some 30 bytes
# of scratch a byte, and several strips are filtered at once.
FILTER_BYTES = 256 * 1024


def filter_rows(rows: np.ndarray, prior: np.ndarray | None, channels: int) -> bytes:
    """PNG scanlines of ``rows`` (height x width*channels bytes), ``prior`` being the row
    above the first. Each row takes the filter whose bytes lie closest to zero, as Pillow
    (after libpng) chooses it among None, Up, Sub and Paeth."""
    height, span = rows.shape
    lines = np.empty((height, span + 1), dtype=np.uint8)
    step = max(1, FILTER_BYTES // max(1, span))
    for top in range(0, height, step):
        bottom = min(height, top + step)
        above_first = prior if top == 0 else rows[top - 1]
        _filter_into(rows[top:bottom], above_first, channels, lines[top:bottom])
    return lines.tobytes()


def _filter_into(
    rows: np.ndarray, prior: np.ndarray | None, channels: int, lines: np.ndarray
) -> None:
    height, span = rows.shape
    above = np.empty_like(rows)
    above[1:] = rows[:-1]
    above[0] = 0 if prior is None else prior
    left = np.zeros_like(rows)
    left[:, channels:] = rows[:, :-channels]
    upper_left = np.zeros_like(rows)
    upper_left[:, channels:] = above[:, :-channels]
    a, b, c = (part.astype(np.int16) for part in (left, above, upper_left))
    pa = np.abs(b - c)
    pb = np.abs(a - c)
    pc = np.abs(a + b - 2 * c)
    paeth = np.where((pa <= pb) & (pa <= pc), left, np.where(pb <= pc, above, upper_left))
    del a, b, c, pa, pb, pc
    candidates = np.empty((4, height, span), dtype=np.uint8)
    candidates[0] = rows
    np.subtract(rows, above, out=candidates[1])
    np.subtract(rows, left, out=candidates[2])
    np.subtract(rows, paeth, out=candidates[3])
    costs = np.empty((4, height), dtype=np.uint64)
    for index in range(4):
        _COST[candidates[index]].sum(axis=1, dtype=np.uint64, out=costs[index])
    chosen = np.argmin(costs, axis=0)
    lines[:, 0] = _FILTER_ORDER[chosen]
    lines[:, 1:] = candidates[chosen, np.arange(height)]


def filter_rows_average(rows: np.ndarray, prior: np.ndarray | None, bpp: int) -> bytes:
    """PNG scanlines using filter type 3 (Average): ``floor((a + b) / 2)`` in pure uint8.

    Uses the overflow-free bit identity ``(a & b) + ((a ^ b) >> 1)`` so no int16 widening or
    four-candidate scoring is needed. Decodes bit-identically with every PNG reader.
    """
    height, span = rows.shape
    lines = np.empty((height, span + 1), dtype=np.uint8)
    lines[:, 0] = 3
    step = max(1, FILTER_BYTES // max(1, span))
    for top in range(0, height, step):
        bottom = min(height, top + step)
        chunk = rows[top:bottom]
        above = np.empty_like(chunk)
        above[1:] = chunk[:-1]
        above_first = prior if top == 0 else rows[top - 1]
        above[0] = 0 if above_first is None else above_first
        out = lines[top:bottom, 1:]
        np.subtract(chunk[:, :bpp], above[:, :bpp] >> 1, out=out[:, :bpp])
        if span > bpp:
            a = chunk[:, :-bpp]
            b = above[:, bpp:]
            avg = (a & b) + ((a ^ b) >> 1)
            np.subtract(chunk[:, bpp:], avg, out=out[:, bpp:])
    return lines.tobytes()


def filter_rows_sub(rows: np.ndarray, bpp: int) -> bytes:
    """PNG scanlines using filter type 1 (Sub): horizontal byte difference by ``bpp``."""
    height, span = rows.shape
    lines = np.empty((height, span + 1), dtype=np.uint8)
    lines[:, 0] = 1
    lines[:, 1 : 1 + bpp] = rows[:, :bpp]
    if span > bpp:
        np.subtract(rows[:, bpp:], rows[:, :-bpp], out=lines[:, 1 + bpp :])
    return lines.tobytes()


def adler32_combine(first: int, second: int, second_length: int) -> int:
    """The Adler-32 of two byte strings one after the other, from theirs (zlib's own sum)."""
    base = 65521
    remainder = second_length % base
    sum1 = first & 0xFFFF
    sum2 = (remainder * sum1) % base
    sum1 += (second & 0xFFFF) + base - 1
    sum2 += ((first >> 16) & 0xFFFF) + ((second >> 16) & 0xFFFF) + base - remainder
    if sum1 >= base:
        sum1 -= base
    if sum1 >= base:
        sum1 -= base
    if sum2 >= base << 1:
        sum2 -= base << 1
    if sum2 >= base:
        sum2 -= base
    return sum1 | (sum2 << 16)


def _strip(
    rows: Callable[[int, int], np.ndarray],
    top: int,
    bottom: int,
    width: int,
    level: int,
    last: bool,
    *,
    bit_depth: int = 8,
    channels: int = 3,
    filter_mode: str = "adaptive",
) -> tuple[bytes, int, int]:
    """Filter and deflate rows ``top`` to ``bottom``, primed with the filtered rows before."""
    bytes_per_sample = 2 if bit_depth == 16 else 1
    bpp = channels * bytes_per_sample
    row_bytes = width * bpp
    span = row_bytes + 1
    start = max(0, top - -(-WINDOW // span))
    needs_prior = filter_mode != "sub"
    read_from = max(0, start - 1) if needs_prior else start
    raw_block = rows(read_from, bottom)
    if bit_depth == 16:
        block_u16 = np.ascontiguousarray(raw_block, dtype=">u2")
        expected_shape = (
            (bottom - read_from, width) if channels == 1 else (bottom - read_from, width, channels)
        )
        if block_u16.shape != expected_shape:
            raise ValueError("The picture's rows do not match its size.")
        block = block_u16.view(np.uint8).reshape(bottom - read_from, row_bytes)
    else:
        block_u8 = np.ascontiguousarray(raw_block, dtype=np.uint8)
        expected_shape = (
            (bottom - read_from, width) if channels == 1 else (bottom - read_from, width, channels)
        )
        if block_u8.shape != expected_shape:
            raise ValueError("The picture's rows do not match its size.")
        block = block_u8.reshape(bottom - read_from, row_bytes)
    prior = None
    if needs_prior and read_from < start:
        prior, block = block[0], block[1:]
    if filter_mode == "average":
        lines = filter_rows_average(block, prior, bpp)
    elif filter_mode == "sub":
        lines = filter_rows_sub(block, bpp)
    elif filter_mode == "adaptive":
        lines = filter_rows(block, prior, bpp)
    else:
        raise ValueError(f"Unsupported PNG filter_mode: {filter_mode!r}")
    cut = (top - start) * span
    prime, lines = lines[:cut][-WINDOW:], lines[cut:]
    return _raw_deflate(lines, prime, last, level), zlib.adler32(lines), len(lines)


def write_png(
    handle: BinaryIO,
    size: tuple[int, int],
    rows: Callable[[int, int], np.ndarray],
    *,
    options: dict[str, Any] | None = None,
    level: int = 6,
    strip_rows: int = STRIP_ROWS,
    threads: int | None = None,
    cancelled: Callable[[], bool] | None = None,
    bit_depth: int = 8,
    color_type: int = 2,
    filter_mode: str = "adaptive",
    raw_chunks: bytes = b"",
    precompressed: StripPrecompressor | None = None,
) -> None:
    """Write an 8- or 16-bit PNG of ``size`` whose rows ``rows(top, bottom)`` gives as an
    array of ``bottom - top`` rows; it may be called from several threads at once. ``options``
    are the ones Pillow's PNG save takes for metadata (icc_profile, exif, dpi); ``raw_chunks``
    carries pre-built ancillary chunks (used by 16-bit PNG)."""
    if bit_depth not in (8, 16):
        raise ValueError(f"Unsupported PNG bit_depth: {bit_depth}")
    channels = _PNG_COLOR_CHANNELS.get(color_type)
    if channels is None:
        raise ValueError(f"Unsupported PNG color_type: {color_type}")
    width, height = size
    threads = threads or workers()
    if raw_chunks:
        before: list[tuple[bytes, bytes]] = []
        after: list[tuple[bytes, bytes]] = []
    elif bit_depth == 8:
        before, after = _pillow_chunks(_PNG_PIL_MODE[color_type], dict(options or {}))
    else:
        before, after = [], []
    handle.write(_PNG_SIGNATURE)
    handle.write(
        _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, 0))
    )
    if raw_chunks:
        handle.write(raw_chunks)
    for kind, data in before:
        handle.write(_chunk(kind, data))
    pending = bytearray(zlib.compress(b"", level)[:2])
    checksum = 1
    tops = list(range(0, height, strip_rows))
    in_flight: deque = deque()

    def write_idat(final: bool) -> None:
        while len(pending) >= IDAT_BYTES or (final and pending):
            handle.write(_chunk(b"IDAT", bytes(pending[:IDAT_BYTES])))
            del pending[:IDAT_BYTES]

    def emit_strip(body: bytes, strip_sum: int, length: int) -> None:
        nonlocal checksum
        checksum = adler32_combine(checksum, strip_sum, length)
        pending.extend(body)
        write_idat(False)

    def collect() -> None:
        emit_strip(*in_flight.popleft().result())

    try:
        if len(tops) <= 1 or threads <= 1:
            for index, top in enumerate(tops):
                if cancelled is not None and cancelled():
                    raise InterruptedError("Cancelled during image export.")
                pre = precompressed.take_future(index) if precompressed is not None else None
                if pre is not None:
                    emit_strip(*pre.result())
                    continue
                bottom = min(height, top + strip_rows)
                last = index == len(tops) - 1
                emit_strip(
                    *_strip(
                        rows,
                        top,
                        bottom,
                        width,
                        level,
                        last,
                        bit_depth=bit_depth,
                        channels=channels,
                        filter_mode=filter_mode,
                    )
                )
        else:
            with ThreadPoolExecutor(max_workers=threads, thread_name_prefix="png") as pool:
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
                            bottom = min(height, top + strip_rows)
                            last = index == len(tops) - 1
                            in_flight.append(
                                pool.submit(
                                    _strip,
                                    rows,
                                    top,
                                    bottom,
                                    width,
                                    level,
                                    last,
                                    bit_depth=bit_depth,
                                    channels=channels,
                                    filter_mode=filter_mode,
                                )
                            )
                        while len(in_flight) > 2 * threads:
                            collect()
                    while in_flight:
                        collect()
                finally:
                    for future in in_flight:
                        future.cancel()
    finally:
        if precompressed is not None:
            precompressed.close(cancel=True)
    pending.extend(struct.pack(">I", checksum))
    write_idat(True)
    for kind, data in after:
        handle.write(_chunk(kind, data))
    handle.write(_chunk(b"IEND", b""))


# Cap how much raw strip data can be pre-compressed ahead of save_from_writer so huge
# panoramas stay memory-bounded while 12-48 MP photos overlap most or all strips.
OVERLAP_MAX_BUFFERED_BYTES = 192 * 1024 * 1024


class StripPrecompressor:
    """Pre-compresses completed PNG/TIFF strip bands in the background while later GPU tiles run.

    Because ``generate_tiles`` iterates row-major, once a tile reaches ``out_width`` every row
    up to ``tile.out_y + tile.out_h`` is immutable in ``OutputWriter.mmap``. Any strip whose
    bottom lies within that completed band is filtered and deflated immediately on CPU worker
    threads, producing byte-identical strips ready for ``write_png`` / ``write_tiff_strips``.
    """

    def __init__(
        self,
        *,
        fmt: str,
        size: tuple[int, int],
        bit_depth: int,
        channels: int = 3,
        grayscale: bool = False,
        filter_mode: str = "average",
        level: int = 6,
        strip_rows: int = STRIP_ROWS,
        predictor: int | None = 2,
        max_workers: int | None = None,
        max_buffered_bytes: int = OVERLAP_MAX_BUFFERED_BYTES,
    ) -> None:
        self.fmt = "tiff" if fmt.lower() in ("tif", "tiff") else fmt.lower()
        self.size = (int(size[0]), int(size[1]))
        self.bit_depth = int(bit_depth)
        self.channels = int(channels)
        self.grayscale = bool(grayscale)
        self.filter_mode = filter_mode
        self.level = int(level)
        self.strip_rows = int(strip_rows)
        self.predictor = predictor
        self._max_workers = max(1, min(4, max_workers or workers()))
        self._max_buffered_bytes = int(max_buffered_bytes)
        self._tops = list(range(0, self.size[1], self.strip_rows))
        self._pool: ThreadPoolExecutor | None = None
        self._futures: dict[int, Any] = {}
        self._completed_rows = 0
        self._next_strip_idx = 0
        self._buffered_bytes = 0
        self._rows_fn: Callable[[int, int], np.ndarray] | None = None
        self._planes_ref: Any = None
        self._closed = False

    @property
    def submitted_strips(self) -> int:
        return self._next_strip_idx

    @property
    def closed(self) -> bool:
        return self._closed

    def matches(
        self,
        *,
        fmt: str,
        size: tuple[int, int],
        bit_depth: int,
        channels: int,
        grayscale: bool,
        filter_mode: str = "",
        level: int = 0,
        strip_rows: int = STRIP_ROWS,
    ) -> bool:
        norm_fmt = "tiff" if fmt.lower() in ("tif", "tiff") else fmt.lower()
        return (
            not self._closed
            and self.fmt == norm_fmt
            and self.size == (int(size[0]), int(size[1]))
            and self.bit_depth == int(bit_depth)
            and self.channels == int(channels)
            and self.grayscale == bool(grayscale)
            and self.filter_mode == filter_mode
            and self.level == int(level)
            and self.strip_rows == int(strip_rows)
        )

    def _build_rows_fn(self, planes: np.ndarray) -> Callable[[int, int], np.ndarray]:
        if self.bit_depth == 8:
            return PlanesPicture(planes, grayscale=self.grayscale).rows
        width = self.size[0]
        is_u16 = planes.dtype == np.uint16

        def _rows16(top: int, bottom: int) -> np.ndarray:
            strip = np.empty((bottom - top, width, 3), dtype=np.uint16)
            for ch in range(3):
                plane = np.asarray(planes[ch, top:bottom, :])
                strip[:, :, ch] = plane if is_u16 else plane.astype(np.uint16) * 257
            return strip

        return _rows16

    def on_tile_completed(
        self, planes: np.ndarray, tile: Any, out_width: int, out_height: int
    ) -> None:
        """Advance the completed-row watermark and submit newly ready strips."""
        if self._closed or planes is None:
            return
        if (out_width, out_height) != self.size:
            return
        if tile.out_x + tile.out_w < out_width or tile.out_y > self._completed_rows:
            return
        new_rows = min(out_height, tile.out_y + tile.out_h)
        if new_rows <= self._completed_rows:
            return
        self._completed_rows = new_rows
        if self._planes_ref is not planes:
            self._planes_ref = planes
            self._rows_fn = self._build_rows_fn(planes)
        assert self._rows_fn is not None
        if self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=self._max_workers, thread_name_prefix="strip-pre"
            )

        width, height = self.size
        bytes_per_pixel = self.channels * (2 if self.bit_depth == 16 else 1)
        while self._next_strip_idx < len(self._tops):
            idx = self._next_strip_idx
            top = self._tops[idx]
            bottom = min(height, top + self.strip_rows)
            if bottom > self._completed_rows:
                break
            strip_raw_bytes = (bottom - top) * width * bytes_per_pixel
            if self._buffered_bytes + strip_raw_bytes > self._max_buffered_bytes:
                break
            if self.fmt == "png":
                last = idx == len(self._tops) - 1
                future = self._pool.submit(
                    _strip,
                    self._rows_fn,
                    top,
                    bottom,
                    width,
                    self.level,
                    last,
                    bit_depth=self.bit_depth,
                    channels=self.channels,
                    filter_mode=self.filter_mode,
                )
            else:
                from localsr.core.image_io_16bit import _tiff_compress_strip

                dtype = np.uint16 if self.bit_depth == 16 else np.uint8
                future = self._pool.submit(
                    _tiff_compress_strip,
                    self._rows_fn,
                    top,
                    bottom,
                    dtype,
                    self.predictor,
                    self.level,
                )
            self._futures[idx] = future
            self._buffered_bytes += strip_raw_bytes
            self._next_strip_idx += 1

    def take_future(self, strip_index: int) -> Any | None:
        if self.submitted_strips == 0:
            return None
        return self._futures.pop(strip_index, None)

    def reset(self) -> None:
        """Discard in-flight strips (e.g. on OOM tile-size retry) and prepare for a new grid."""
        for future in self._futures.values():
            future.cancel()
        self._futures.clear()
        if self._pool is not None:
            # Wait for the strips already running: the caller unmaps the writer next.
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None
        self._completed_rows = 0
        self._next_strip_idx = 0
        self._buffered_bytes = 0
        self._rows_fn = None
        self._planes_ref = None

    def close(self, *, cancel: bool = False) -> None:
        self._closed = True
        if cancel:
            for future in self._futures.values():
                future.cancel()
        self._futures.clear()
        pool = self._pool
        self._pool = None
        if pool is not None:
            # Also on cancel: a strip still reading the memmap after the caller unmaps it
            # would crash the process. Only the at most four running strips are waited for.
            pool.shutdown(wait=True, cancel_futures=cancel)
        self._rows_fn = None
        self._planes_ref = None


def precompressor_for(
    fmt: str, size: tuple[int, int], bit_depth: int, grayscale: bool
) -> StripPrecompressor | None:
    """The strip pre-compressor save_from_writer takes for an RGB result of ``size`` saved at
    its full size in ``fmt``, or None when that save does not write in strips (or overlap
    export is off). Its settings are the ones the save checks with ``matches``."""
    if not overlap_export_enabled():
        return None
    width, height = int(size[0]), int(size[1])
    fmt_lower = fmt.lower()
    if bit_depth == 8:
        if fmt_lower == "png":
            if width * height < effective_min_pixels():
                return None
            return StripPrecompressor(
                fmt="png",
                size=(width, height),
                bit_depth=8,
                channels=3,
                grayscale=grayscale,
                filter_mode="average" if fast_export_enabled("LOCALSR_PNG_FAST") else "adaptive",
                level=6,
            )
        if fmt_lower in ("tif", "tiff") and fast_export_enabled("LOCALSR_TIFF_FAST"):
            return StripPrecompressor(
                fmt="tiff",
                size=(width, height),
                bit_depth=8,
                channels=3,
                grayscale=grayscale,
                filter_mode="",
                level=3,
            )
        return None
    if bit_depth == 16 and not grayscale:
        if fmt_lower == "png" and fast_export_enabled("LOCALSR_PNG16_FAST"):
            return StripPrecompressor(
                fmt="png",
                size=(width, height),
                bit_depth=16,
                channels=3,
                grayscale=False,
                filter_mode="sub",
                level=2,
            )
        if fmt_lower in ("tif", "tiff") and fast_export_enabled("LOCALSR_TIFF_FAST"):
            return StripPrecompressor(
                fmt="tiff",
                size=(width, height),
                bit_depth=16,
                channels=3,
                grayscale=False,
                filter_mode="",
                level=2,
            )
    return None


class PlanesPicture:
    """An 8-bit RGB result read from its (3, height, width) planes in strips of rows, without
    a full-size copy. ``grayscale`` keeps only the luma, as Pillow's convert("L") makes it."""

    mode = "RGB"

    def __init__(self, planes: np.ndarray, grayscale: bool = False) -> None:
        self.planes = planes
        self.grayscale = grayscale
        self.size = (int(planes.shape[2]), int(planes.shape[1]))
        self.width, self.height = self.size

    def _strip_image(self, top: int, bottom: int) -> Image.Image:
        bands = [
            Image.fromarray(np.ascontiguousarray(self.planes[c, top:bottom, :]), mode="L")
            for c in range(3)
        ]
        rgb = Image.merge("RGB", bands)
        if not self.grayscale:
            return rgb
        luma = rgb.convert("L")
        return Image.merge("RGB", (luma, luma, luma))

    def _can_merge(self) -> bool:
        return (
            self.planes.ndim == 3
            and self.planes.shape[0] == 3
            and self.planes.dtype == np.uint8
            and self.width > 0
        )

    def rows(self, top: int, bottom: int) -> np.ndarray:
        if self._can_merge() and bottom > top:
            return np.asarray(self._strip_image(top, bottom))
        strip = np.ascontiguousarray(np.transpose(self.planes[:, top:bottom, :], (1, 2, 0)))
        if not self.grayscale:
            return strip
        luma = np.asarray(Image.fromarray(strip, mode="RGB").convert("L"))
        return np.repeat(luma[:, :, None], 3, axis=2)

    def getexif(self) -> Image.Exif:
        return Image.Exif()

    def reduced(self, size: tuple[int, int]) -> Image.Image:
        """``resize(size, LANCZOS, reducing_gap=2.0)`` of the picture, as Pillow makes it:
        reduced by whole factors first (strip by strip here), then resampled."""
        width, height = self.size
        factor_x = int(width / size[0] / 2.0) or 1
        factor_y = int(height / size[1] / 2.0) or 1
        direct_strip = self._can_merge() and type(self).rows is PlanesPicture.rows
        if factor_x == 1 and factor_y == 1:
            whole = (
                self._strip_image(0, height)
                if direct_strip
                else Image.fromarray(self.rows(0, height), mode="RGB")
            )
            return whole.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
        reduced = Image.new("RGB", (-(-width // factor_x), -(-height // factor_y)))
        step = factor_y * max(1, 256 // factor_y)
        for top in range(0, height, step):
            bottom = min(height, top + step)
            strip = (
                self._strip_image(top, bottom)
                if direct_strip
                else Image.fromarray(self.rows(top, bottom), mode="RGB")
            )
            reduced.paste(strip.reduce((factor_x, factor_y)), (0, top // factor_y))
        box = (0, 0, width / factor_x, height / factor_y)
        return reduced.resize(size, Image.Resampling.LANCZOS, box=box)
