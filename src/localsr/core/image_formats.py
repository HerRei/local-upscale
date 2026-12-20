import os
import stat
import sys
from pathlib import Path
from typing import Any

PILLOW_INPUT_FORMATS = ("JPEG", "PNG", "WEBP", "TIFF", "AVIF", "GIF", "JPEG2000", "BMP")

# Camera RAW files, developed by LibRaw (rawpy), which LocalSR ships with its
# corresponding source.
RAW_INPUT_EXTENSIONS = frozenset(
    {
        ".dng",  # Adobe, Apple ProRAW, Leica, Pentax, Ricoh and many phones
        ".cr2",
        ".cr3",  # Canon
        ".nef",
        ".nrw",  # Nikon
        ".arw",
        ".srf",
        ".sr2",  # Sony
        ".raf",  # Fujifilm
        ".orf",  # OM System / Olympus
        ".rw2",  # Panasonic
        ".pef",  # Pentax
        ".srw",  # Samsung
        ".3fr",  # Hasselblad
        ".iiq",  # Phase One
        ".erf",  # Epson
        ".rwl",  # Leica
        ".mrw",  # Konica Minolta
        ".mef",  # Mamiya
        ".mos",  # Leaf
        ".dcr",
        ".kdc",  # Kodak
    }
)
# Decoded by Pillow, whose AVIF (libavif) and JPEG 2000 (OpenJPEG) decoders are
# already part of the app. None of these formats needs a patent licence: AV1 is
# royalty-free, JPEG 2000 Part 1 is royalty-free and GIF's LZW patents expired
# in 2004.
RASTER_INPUT_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp", ".gif", ".avif", ".jp2", ".j2k"}
)
FITS_FEATURE = "image_fits"
FITS_INPUT_EXTENSIONS = frozenset({".fits", ".fit", ".fts"})
# Decoded by macOS (ImageIO): HEIC/HEIF carry HEVC, a patent-pooled codec that
# Apple licenses for apps using its public API, so LocalSR ships no decoder of
# its own and offers these formats on macOS only (as it does HEVC video).
# JPEG XL is royalty-free; macOS 14 and later decode it. .hif is the HEIF
# extension Fujifilm and Canon cameras use.
SYSTEM_IMAGE_EXTENSIONS = (
    frozenset({".heic", ".heif", ".hif", ".jxl"}) if sys.platform == "darwin" else frozenset()
)
VIDEO_INPUT_EXTENSIONS = frozenset(
    {
        ".mp4",
        ".mov",
        ".m4v",
        ".mkv",
        ".webm",
        ".avi",
        ".mpg",
        ".mpeg",
        ".mpe",
        ".vob",
        ".ts",
        ".mts",
        ".m2ts",
        ".wmv",
        ".asf",
        ".flv",
        ".f4v",
        ".3gp",
        ".3g2",
        ".ogv",
        ".divx",
    }
)
SUPPORTED_INPUT_EXTENSIONS = (
    RAW_INPUT_EXTENSIONS
    | RASTER_INPUT_EXTENSIONS
    | FITS_INPUT_EXTENSIONS
    | SYSTEM_IMAGE_EXTENSIONS
    | VIDEO_INPUT_EXTENSIONS
)


def system_image_output_formats() -> list[str]:
    """Still-image formats this computer writes with its own codecs (HEIC on macOS, via sips)."""
    if sys.platform == "darwin" and os.access("/usr/bin/sips", os.X_OK):
        return ["heic"]
    return []


def is_raw_input(path: str | Path) -> bool:
    return Path(path).suffix.lower() in RAW_INPUT_EXTENSIONS


DNG_SOURCE_MESSAGE = (
    "DNG output needs a camera RAW photo, which holds the camera's own colours. "
    "Choose another format for this photo."
)


def require_dng_source(source: str | Path | None) -> None:
    """Refuse a source a DNG cannot be made from: only a camera RAW file has camera colours."""
    if source is None or not is_raw_input(source):
        raise ValueError(DNG_SOURCE_MESSAGE)


def is_fits_input(path: str | Path) -> bool:
    return Path(path).suffix.lower() in FITS_INPUT_EXTENSIONS


FITS_SOURCE_MESSAGE = "FITS output needs a FITS photo. Choose another format for this photo."


def require_fits_source(source: str | Path | None) -> None:
    """Refuse a source a FITS output cannot preserve headers from."""
    if source is None or not is_fits_input(source):
        raise ValueError(FITS_SOURCE_MESSAGE)


def is_system_decoded(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SYSTEM_IMAGE_EXTENSIONS


def is_video_input(path: str | Path) -> bool:
    return Path(path).suffix.lower() in VIDEO_INPUT_EXTENSIONS


def require_ordinary_source(path: str | os.PathLike) -> None:
    """Refuse a pipe, device or socket as a source, before anything opens it.

    Opening a pipe waits for a writer that may never come, and no cancel can end that
    wait. A missing file or a folder is left for the caller's own, clear error.
    """
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return
    if stat.S_ISFIFO(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISSOCK(mode):
        raise ValueError(
            f"{Path(path).name} is a pipe, device or socket, not a file. "
            "LocalSR reads only ordinary files."
        )


def oriented_pillow_size(image: Any, orientation: int) -> tuple[int, int]:
    """Oriented ``(width, height)`` of an opened Pillow image without double-swapping TIFFs.

    Pillow's ``TiffImageFile._setup`` already swaps ``image.size`` when TIFF IFD0 tag 274
    is in ``(5, 6, 7, 8)``; other formats keep stored dimensions until ``exif_transpose``.
    """
    width, height = image.size
    if orientation in (5, 6, 7, 8):
        already_swapped = image.format == "TIFF" and getattr(image, "tag_v2", {}).get(274) in (
            5,
            6,
            7,
            8,
        )
        if not already_swapped:
            width, height = height, width
    return width, height


def needs_raw_grey_tiff_decode(image: Any, orientation: int) -> bool:
    """Pillow's raw TIFF decoder scrambles 8-bit grey strips when axes are swapped."""
    if image.format != "TIFF" or image.mode != "L" or orientation not in (5, 6, 7, 8):
        return False
    tags = image.tag_v2
    return tags.get(259, 1) == 1 and tags.get(262) in (0, 1) and tags.get(258, (8,)) in (8, (8,))
