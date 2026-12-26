"""How much disk a job needs on its output's volume, and how much must stay free.

A job writes an output memmap and an encoded temporary file beside the result; the
final name is a hard link to (or a rename of) that temporary, so it is not counted
twice. A job whose files do not fit into the free space minus a reserve must not
start, and a write that still hits a full disk reads as a sentence, not an errno.

The desktop host mirrors ``image_need`` and ``reserve_for`` in
``desktop/src-tauri/src/disk_room.rs`` to refuse early; both are checked against
``tests/fixtures/disk_estimate_cases.json``. This module decides for the engine.
"""

from __future__ import annotations

import errno
import os
import shutil
import sys
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from localsr.core.batch_scheduler import max_open_photos
from localsr.core.target_size import (
    MAX_EDGE,
    MAX_OUTPUT_PIXELS,
    TargetSizeError,
    require_format_edges,
)

# Keep the measured swap headroom on non-Windows systems: a 12 MP photo at 4x peaks near
# 5.8 GB of memory, the desktop app about 1 GB more, and macOS pages memory out to this volume.
SYSTEM_RESERVE = 8_000_000_000
# On Windows, leave 1 GB for the OS plus 2 GB for page-file growth (RAM / 8 on a 16 GB PC).
# https://learn.microsoft.com/en-us/troubleshoot/windows-client/performance/how-to-determine-the-appropriate-page-file-size-for-64-bit-versions-of-windows#system-managed-page-files
WINDOWS_SYSTEM_RESERVE = 3_000_000_000
OTHER_RESERVE = 1_000_000_000
#: A data volume (a USB stick, an SD card, a second drive) keeps only what a job's own
#: files need around them: a quarter of the job's bytes, at least this and at most
#: ``OTHER_RESERVE``. The system volume keeps its full reserve for swap and the OS.
OTHER_MIN_RESERVE = 16_000_000
# Headers, an ICC profile and EXIF around the pixels.
_SLACK = 1 << 20
# The output memmap holds uint8 or uint16 samples.
_MEMMAP_CHANNELS = 3

_ORIG_DISK_USAGE = shutil.disk_usage
disk_usage = shutil.disk_usage

_CF_LOCK = threading.Lock()
_CF_STATE: tuple[Any, Any] | None | bool = False


def _corefoundation_important_usage_lookup() -> tuple[Any, Any] | None:
    """Load CoreFoundation's important-usage volume key once, or None when unavailable."""
    global _CF_STATE
    if _CF_STATE is not False:
        return _CF_STATE if _CF_STATE else None
    with _CF_LOCK:
        if _CF_STATE is not False:
            return _CF_STATE if _CF_STATE else None
        try:
            import ctypes

            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            cf.CFURLCreateFromFileSystemRepresentation.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.c_ssize_t,
                ctypes.c_bool,
            ]
            cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
            cf.CFURLCopyResourcePropertyForKey.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            cf.CFURLCopyResourcePropertyForKey.restype = ctypes.c_bool
            cf.CFNumberGetValue.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
            ]
            cf.CFNumberGetValue.restype = ctypes.c_bool
            cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
            cf.CFGetTypeID.restype = ctypes.c_ulong
            cf.CFNumberGetTypeID.argtypes = []
            cf.CFNumberGetTypeID.restype = ctypes.c_ulong
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            cf.CFRelease.restype = None
            key = ctypes.c_void_p.in_dll(cf, "kCFURLVolumeAvailableCapacityForImportantUsageKey")
            _CF_STATE = (cf, key)
        except Exception:  # noqa: BLE001
            _CF_STATE = None
        return _CF_STATE if _CF_STATE else None


def _macos_important_usage_bytes(path: str | os.PathLike) -> int | None:
    """Return macOS available capacity for important usage, or None on any failure."""
    if sys.platform != "darwin":
        return None
    loaded = _corefoundation_important_usage_lookup()
    if loaded is None:
        return None
    cf, key = loaded
    import ctypes

    url = None
    value = ctypes.c_void_p()
    error = ctypes.c_void_p()
    try:
        encoded = os.fsencode(path)
        url = cf.CFURLCreateFromFileSystemRepresentation(
            None, encoded, len(encoded), os.path.isdir(path)
        )
        if not url:
            return None
        ok = cf.CFURLCopyResourcePropertyForKey(url, key, ctypes.byref(value), ctypes.byref(error))
        if not ok or not value.value:
            return None
        if cf.CFGetTypeID(value) != cf.CFNumberGetTypeID():
            return None
        number = ctypes.c_int64()
        k_cf_number_sint64_type = 4
        if not cf.CFNumberGetValue(value, k_cf_number_sint64_type, ctypes.byref(number)):
            return None
        result = int(number.value)
        return result if result > 0 else None
    except Exception:  # noqa: BLE001
        return None
    finally:
        if value.value:
            cf.CFRelease(value)
        if error.value:
            cf.CFRelease(error)
        if url:
            cf.CFRelease(url)


_ORIG_IMPORTANT_USAGE = _macos_important_usage_bytes
_important_usage_bytes: Callable[[str | os.PathLike], int | None] = _macos_important_usage_bytes


def _disk_usage_fn() -> Callable[[str | os.PathLike], Any]:
    return disk_usage if disk_usage is not _ORIG_DISK_USAGE else shutil.disk_usage


def available_bytes(path: str | os.PathLike) -> int:
    """Free bytes on the volume holding ``path``.

    On macOS, returns ``kCFURLVolumeAvailableCapacityForImportantUsageKey`` when
    available and larger than ``statvfs``, falling back to ``disk_usage(path).free``
    on any error, missing/non-positive result, or smaller value (and when tests
    monkeypatch ``disk_usage`` without patching the CoreFoundation lookup).
    """
    usage_fn = _disk_usage_fn()
    statvfs_free = int(usage_fn(path).free)
    if sys.platform != "darwin":
        return statvfs_free
    if usage_fn is not _ORIG_DISK_USAGE and _important_usage_bytes is _ORIG_IMPORTANT_USAGE:
        return statvfs_free
    try:
        important = _important_usage_bytes(path)
    except Exception:  # noqa: BLE001
        return statvfs_free
    if (
        isinstance(important, int)
        and not isinstance(important, bool)
        and important > 0
        and important > statvfs_free
    ):
        return important
    return statvfs_free


@dataclass(frozen=True)
class Volume:
    device: int
    free: int
    total: int
    system: bool


def _existing(folder: str | os.PathLike) -> Path:
    """The nearest folder that exists: a work or output folder may not be made yet."""
    path = Path(folder)
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _system_devices() -> set[int]:
    roots = [os.path.abspath(os.sep)]
    if sys.platform == "win32":
        roots.append(os.environ.get("SystemDrive", "C:") + "\\")
    try:
        roots.append(str(Path.home()))
    except RuntimeError:  # no home folder is known
        pass
    devices = set()
    for root in roots:
        try:
            devices.add(os.stat(root).st_dev)
        except OSError:
            continue
    return devices


def volume_of(folder: str | os.PathLike) -> Volume:
    path = _existing(folder)
    total = int(_disk_usage_fn()(path).total)
    free = available_bytes(path)
    device = os.stat(path).st_dev
    return Volume(device, free, total, device in _system_devices())


def reserve_for(volume: Volume, need: int | None = None) -> int:
    """What must stay free: the system volume keeps 3 GB on Windows, otherwise 8 GB.

    Any other volume keeps a quarter of ``need`` (the bytes the jobs will write there),
    between 16 MB and 1 GB; without a ``need`` it keeps 1 GB.

    ``LOCALSR_DISK_RESERVE_BYTES`` replaces the rule; the test suite sets it to 0, so that
    its small jobs do not depend on the free space of the machine that runs them.
    """
    override = os.environ.get("LOCALSR_DISK_RESERVE_BYTES", "")
    if override.isdecimal():
        return int(override)
    if not volume.system:
        if need is None:
            return OTHER_RESERVE
        return min(OTHER_RESERVE, max(OTHER_MIN_RESERVE, max(need, 0) // 4))
    if sys.platform == "win32":
        return WINDOWS_SYSTEM_RESERVE
    return SYSTEM_RESERVE


def format_size(nbytes: int) -> str:
    """Decimal units, as the app's other size messages."""
    if nbytes >= 1_000_000_000:
        return f"{nbytes / 1e9:.1f} GB"
    if nbytes >= 1_000_000:
        return f"{nbytes / 1e6:.0f} MB"
    return f"{max(nbytes, 0) / 1e3:.0f} KB"


def _shown(folder: str | os.PathLike) -> Path:
    """The output folder, not the hidden per-job folder the host makes inside it."""
    path = Path(folder)
    return path.parent if path.name.startswith(".localsr-job-") else path


class DiskFullError(Exception):
    """The disk cannot take a job's files; the message is the sentence the user reads."""


def _refusal(folder: str | os.PathLike, need: int, volume: Volume) -> DiskFullError:
    return DiskFullError(
        f'Not enough free disk space in "{_shown(folder)}": about {format_size(need)} is '
        f"needed, but only {format_size(volume.free)} is free, and "
        f"{format_size(reserve_for(volume, need))} must stay free so the computer keeps working."
    )


def require_room(
    claims: Iterable[tuple[str | os.PathLike, int]],
    *,
    lookup: Callable[[str | os.PathLike], Volume] | None = None,
) -> None:
    """Refuse when the bytes wanted in each folder do not fit its volume minus the reserve.

    Folders on one volume add up; the claims of different volumes are separate.
    """
    wanted: dict[int, list[Any]] = {}
    for folder, nbytes in claims:
        volume = (lookup or volume_of)(folder)
        entry = wanted.setdefault(volume.device, [volume, 0, folder])
        entry[1] += nbytes
    for volume, need, folder in wanted.values():
        if volume.free - reserve_for(volume, need) < need:
            raise _refusal(folder, need, volume)


def low_step_room(
    folder: str | os.PathLike,
    *,
    lookup: Callable[[str | os.PathLike], Volume] | None = None,
) -> bool:
    """Whether ``folder``'s volume has less than ``OTHER_RESERVE`` (1 GB) above its reserve."""
    try:
        volume = (lookup or volume_of)(folder)
    except OSError:
        return False
    return volume.free - reserve_for(volume) < OTHER_RESERVE


def encoded_bound(
    fmt: str, width: int, height: int, alpha: bool = False, bit_depth: int = 8
) -> int:
    """At most this many bytes for a ``width`` x ``height`` picture in ``fmt``.

    PNG and TIFF (deflate) never exceed the raw samples by more than their framing;
    the lossy formats are bounds for noisy pictures at the highest quality offered,
    not predictions.
    """
    pixels = width * height
    bytes_per_sample = 2 if bit_depth == 16 else 1
    name = fmt.lower()
    if name in ("jpg", "jpeg"):
        return 2 * pixels + _SLACK
    if name == "heic":
        return pixels + _SLACK
    if name == "webp":
        return (3 if alpha else 2) * pixels + _SLACK
    if name == "fits":
        return 12 * pixels + _SLACK
    raw = (4 if alpha else 3) * bytes_per_sample * pixels
    return raw + raw // 256 + height + _SLACK


@dataclass(frozen=True)
class ImageNeed:
    scratch: int  # the output memmap, at the model's native scale
    encoded: int  # the encoded temporary; the final name links to it

    @property
    def total(self) -> int:
        return self.scratch + self.encoded

    def in_flight(self, jobs: int) -> int:
        return jobs * self.total


def image_need(
    width: int,
    height: int,
    scale: int,
    output_scale: int | None,
    fmt: str,
    alpha: bool = False,
    bit_depth: int = 8,
    target_pixels: tuple[int, int] | None = None,
) -> ImageNeed:
    """Peak bytes one photo of ``width`` x ``height`` needs: its memmap and its encoded file.

    ``target_pixels`` is the exact size a target size asks for, which replaces the output scale."""
    final = int(output_scale or scale)
    bytes_per_sample = 2 if bit_depth == 16 else 1
    out_width, out_height = target_pixels or (round(width * final), round(height * final))
    return ImageNeed(
        scratch=_MEMMAP_CHANNELS * bytes_per_sample * width * scale * height * scale,
        encoded=encoded_bound(fmt, out_width, out_height, alpha, bit_depth),
    )


def job_folders(data: Mapping[str, Any]) -> tuple[Path, Path]:
    """Where an image job's memmap and its encoded temporary go."""
    from localsr.core.output_writer import default_work_directory

    scratch = Path(data["scratch_directory"]) if data.get("scratch_directory") else None
    temporary = data.get("output_temporary_directory") or Path(data["output_path"]).parent
    return scratch or default_work_directory(), Path(temporary)


def image_claims(data: Mapping[str, Any], need: ImageNeed, encoders: int = 0) -> list:
    """The folders a photo, or a batch with ``encoders`` encoder threads, writes into."""
    memmap_folder, temporary_folder = job_folders(data)
    if not encoders:
        return [(memmap_folder, need.scratch), (temporary_folder, need.encoded)]
    return [
        (memmap_folder, max_open_photos(encoders) * need.scratch),
        (temporary_folder, encoders * need.encoded),
    ]


# What one save holds in memory, in bytes per pixel, measured on a 27 MP picture saved at
# 61 MP (peak resident memory beyond the memmap, rounded up by 3 to 9 %): 8-bit PNG, JPEG and
# TIFF 8.2 per output pixel (WebP 13.8, alpha 8.5), 16-bit PNG 44.7 (TIFF 37.3, alpha 51.6),
# and the same save at the model's own size 4.5 (8-bit) and 14.3 (16-bit PNG).
_SAVE_NATIVE = {8: 5, 16: 15}  # the picture at the model's size
_SAVE_RESIZED = {8: 7, 16: 40}  # the copies of a resize and the encoder, per output pixel
_SAVE_WEBP = 6
_SAVE_ALPHA = {8: 1, 16: 8}
# FITS saves convert source planes to float32 (up to 8 B/px for conversion/resize per native
# pixel) and simultaneously hold the float32 RGB array (12 B/px), contiguous big-endian >f4
# buffer (12 B/px) and serialized bytes (12 B/px) per output pixel.
_SAVE_FITS_NATIVE = 8
_SAVE_FITS_SERIALIZE = 36
# A save may hold this share of the computer's memory; beyond it the computer swaps for
# minutes or runs out after the whole model run.
_SAVE_MEMORY_SHARE = 0.7


def save_memory_bytes(
    native_pixels: int, out_pixels: int, fmt: str, alpha: bool = False, bit_depth: int = 8
) -> int:
    """The memory one photo's save holds at its peak (an estimate that errs high).

    ``native_pixels`` is the picture the model made, ``out_pixels`` the file's."""
    if fmt.lower() == "fits":
        return _SAVE_FITS_NATIVE * native_pixels + _SAVE_FITS_SERIALIZE * out_pixels
    depth = 16 if bit_depth == 16 else 8
    total = _SAVE_NATIVE[depth] * native_pixels
    if out_pixels != native_pixels:
        total += _SAVE_RESIZED[depth] * out_pixels
    if depth == 8 and fmt.lower() == "webp":
        total += _SAVE_WEBP * out_pixels
    if alpha:
        total += _SAVE_ALPHA[depth] * out_pixels
    return total


def require_save_memory(
    fmt: str,
    native_pixels: int,
    out_width: int,
    out_height: int,
    alpha: bool = False,
    bit_depth: int = 8,
    total_memory: int | None = None,
) -> None:
    """Refuse, before any inference, a save this computer's memory cannot hold."""
    if total_memory is None:
        from localsr.core.system_memory import total_memory_bytes

        # A cgroup cap (a container, Flatpak, systemd's MemoryMax) counts: the kernel kills
        # a save above it, after the whole model run.
        total_memory = total_memory_bytes()
    need = save_memory_bytes(native_pixels, out_width * out_height, fmt, alpha, bit_depth)
    if need > _SAVE_MEMORY_SHARE * total_memory:
        gib = 1024**3
        advice = (
            " or save it as 8-bit" if bit_depth == 16 and fmt.lower() not in ("fits", "dng") else ""
        )
        raise ValueError(
            f"Saving a {out_width} \N{MULTIPLICATION SIGN} {out_height} px picture "
            f"({bit_depth}-bit {fmt.upper()}) needs about {need / gib:.0f} GB of memory, and "
            f"this computer has {total_memory / gib:.0f} GB. Choose a smaller size{advice}."
        )


def require_image_room(
    data: Mapping[str, Any], width: int, height: int, scale: int, alpha: bool = False
) -> None:
    final = int(data.get("output_scale") or scale)
    target = tuple(data["target_pixels"]) if data.get("target_pixels") else None
    out_width, out_height = target or (round(width * final), round(height * final))
    if str(data["output_format"]).lower() == "dng":
        from localsr.core.dng_writer import MAX_PIXELS, TOO_LARGE_MESSAGE

        if out_width * out_height > MAX_PIXELS:
            raise ValueError(TOO_LARGE_MESSAGE)
    require_format_edges(data["output_format"], out_width, out_height)
    fmt = str(data["output_format"]).lower()
    bit_depth = int(data.get("output_bit_depth") or 8)
    if fmt in ("tif", "tiff") and bit_depth == 8:
        from localsr.core import png_writer

        if not png_writer.fast_export_enabled("LOCALSR_TIFF_FAST"):
            from localsr.core.image_io_16bit import tiff_requires_bigtiff

            channels = 4 if alpha else 3
            rowsperstrip = max(1, 65_536 // max(1, out_width * channels))
            if tiff_requires_bigtiff(
                out_width, out_height, channels, "uint8", rowsperstrip=rowsperstrip
            ):
                raise ValueError(
                    f"A {out_width} \N{MULTIPLICATION SIGN} {out_height} px TIFF needs BigTIFF, "
                    "which the fallback TIFF writer cannot produce. Choose a smaller size "
                    "or enable the fast TIFF writer."
                )
    if out_width > MAX_EDGE or out_height > MAX_EDGE or out_width * out_height > MAX_OUTPUT_PIXELS:
        raise TargetSizeError(
            f"A photo of {width} \N{MULTIPLICATION SIGN} {height} px at "
            f"{out_width} \N{MULTIPLICATION SIGN} {out_height} px is larger than LocalSR writes."
        )
    require_save_memory(
        fmt,
        width * scale * height * scale,
        out_width,
        out_height,
        alpha,
        bit_depth,
    )
    need = image_need(
        width,
        height,
        scale,
        data.get("output_scale"),
        str(data["output_format"]),
        alpha,
        bit_depth=int(data.get("output_bit_depth") or 8),
        target_pixels=tuple(data["target_pixels"]) if data.get("target_pixels") else None,
    )
    require_room(image_claims(data, need))


# Video temporaries: the encoded video and the muxed file exist together.
_VIDEO_BYTES_PER_PIXEL_FRAME = 20


def video_bytes(width: int, height: int, frames: int, master: bool = False) -> int:
    """At most this much for an output video: two encoded files, and a lossless master
    (about 0.9 byte per pixel and frame) when a program outside LocalSR encodes the result."""
    encoded = width * height * max(frames, 1) // _VIDEO_BYTES_PER_PIXEL_FRAME + _SLACK
    lossless = int(width * height * max(frames, 1) * 0.9) if master else 0
    return 2 * encoded + lossless


def require_video_room(
    data: Mapping[str, Any], width: int, height: int, frames: int, master: bool = False
) -> None:
    destination = Path(data["output_video_path"]).parent
    scratch = (
        data.get("temporary_directory")
        or data.get("output_temporary_directory")
        or data.get("scratch_directory")
    )
    folder = scratch or destination
    if data.get("container") == "sequence":
        # Each picture may approach the uncompressed size. Allow row overhead,
        # per-image headers and the sidecar; scratch sits beside the result.
        require_room([(folder, (6 * width * height + 2 * height + 4096) * max(frames, 1))])
        return
    if data.get("video_codec") == "ffv1" and not master:
        # Lossless FFV1 is nowhere near the lossy 1/20 byte per pixel: reserve what a
        # lossless master takes (0.9 byte per pixel and frame at 8 bits, a quarter more
        # above), once for the encoded file and once for the final mux (GUI test R2 B2-06).
        per_copy = 0.9 * (1.25 if int(data.get("video_bit_depth") or 8) > 8 else 1.0)
        require_room([(folder, 2 * int(width * height * max(frames, 1) * per_copy) + 2 * _SLACK)])
        return
    if data.get("video_codec") == "prores_hq" and not master:
        # ProRes HQ needs a much larger compressed-output allowance than inter-frame
        # video. Two half-byte-per-pixel encodes can coexist during the final mux.
        require_room([(folder, width * height * max(frames, 1) + 2 * _SLACK)])
        return
    require_room([(folder, video_bytes(width, height, frames, master))])


def edit_bytes(max_dimension: int) -> int:
    """The edit's reference and result pictures, both PNG at most ``max_dimension`` square."""
    return 2 * encoded_bound("png", max_dimension, max_dimension)


_FULL = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}
_SUBPROCESS_FULL_PHRASES = (
    "no space left on device",
    "disk quota exceeded",
    "disc quota exceeded",
    "volume is out of space",
    "not enough space on the disk",
)
_READ_ONLY_FS = {code for code in (getattr(errno, "EROFS", None),) if code is not None}
_PERMISSION_DENIED = {errno.EACCES, errno.EPERM}
_MISSING_PATH = {errno.ENOENT, errno.ENOTDIR}
_LOST_DRIVE = {code for code in (errno.EIO, getattr(errno, "ENXIO", None)) if code is not None}


def _full_sentence(where: str | os.PathLike | None) -> DiskFullError:
    if where is None:
        return DiskFullError("No space was left on the disk to finish writing.")
    shown = _shown(where)
    try:
        free = f" ({format_size(volume_of(shown).free)} free)"
    except OSError:
        free = ""
    return DiskFullError(f'No space was left on the disk to write in "{shown}"{free}.')


def disk_full_from(error: BaseException, folder: str | os.PathLike | None) -> DiskFullError | None:
    """The sentence for an error that is, or was caused by, a full disk; None for any other."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, DiskFullError):
            return current
        if isinstance(current, OSError) and current.errno in _FULL:
            where = folder or (Path(current.filename).parent if current.filename else None)
            return _full_sentence(where)
        if not isinstance(current, OSError):
            lowered = str(current).lower()
            if any(phrase in lowered for phrase in _SUBPROCESS_FULL_PHRASES):
                return _full_sentence(folder)
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


def _path_is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _filesystem_failure_message(
    error: BaseException, output_path: str | os.PathLike | None
) -> str | None:
    """Plain sentence for an output-folder or missing-input OS error; None for any other."""
    output = Path(output_path) if output_path else None
    out_folder = _shown(output.parent) if output is not None else None
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, OSError) and current.errno is not None:
            raw_target = getattr(current, "filename2", None) or current.filename
            target = Path(raw_target) if raw_target else None
            in_output = (
                out_folder is not None
                and target is not None
                and (
                    _path_is_within(target, out_folder) or (output is not None and target == output)
                )
            )
            if in_output:
                if current.errno in _READ_ONLY_FS:
                    return (
                        f'LocalSR cannot write in "{out_folder}" because that disk is read-only. '
                        "Choose another output folder."
                    )
                if current.errno in _PERMISSION_DENIED:
                    return (
                        f'LocalSR cannot write in "{out_folder}": permission was denied. '
                        "Choose another output folder or make this one writable."
                    )
                if current.errno in _MISSING_PATH:
                    return (
                        f'The output folder "{out_folder}" could not be found '
                        "(it may have been moved, renamed or ejected)."
                    )
                if current.errno in _LOST_DRIVE:
                    return (
                        f'LocalSR lost access to "{out_folder}" while saving '
                        "(the drive may have been disconnected)."
                    )
            elif target is not None and current.errno == errno.ENOENT:
                return (
                    f'The file "{target.name or target}" could not be found '
                    "(it may have been moved, renamed or ejected)."
                )
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


def failure_fields(
    error: BaseException,
    output_path: str | os.PathLike | None,
    *,
    video_request: Mapping[str, Any] | None = None,
    edit_request: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``job_failed`` fields for ``error``: the full-disk sentence and flag, a plain
    sentence for full graphics memory or an unavailable folder, or the error's text.

    ``video_request`` (a video job's request) words the memory advice for video.
    """
    from localsr.core.sleep_recovery import SleepRecoveryError

    if isinstance(error, SleepRecoveryError):
        return {"error_message": str(error)}
    full = disk_full_from(error, Path(output_path).parent if output_path else None)
    if full is not None:
        return {"error_message": str(full), "disk_full": True}
    from localsr.core.memory_errors import memory_failure_message

    memory = memory_failure_message(
        error,
        video=video_request is not None,
        interpolating_after_upscale=video_request is not None
        and str(video_request.get("interpolation") or "off") != "off"
        and str(video_request.get("interpolation_order") or "after_upscale") == "after_upscale",
        edit=edit_request is not None,
    )
    if memory:
        return {"error_message": memory}
    fs_message = _filesystem_failure_message(error, output_path)
    return {"error_message": fs_message or str(error)}
