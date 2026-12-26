"""Direct macOS ImageIO HEIC encoding via CoreGraphics/ImageIO ctypes bindings.

Avoids writing an uncompressed intermediate TIFF and spawning ``/usr/bin/sips``.
Uses Apple's public ImageIO framework directly; callers fall back to ``sips`` when
bindings are unavailable or on non-macOS platforms.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from PIL import Image

_CF_PATH = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_CG_PATH = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
_IIO_PATH = "/System/Library/Frameworks/ImageIO.framework/ImageIO"

_CF_STRING_ENCODING_UTF8 = 0x0800_0100
_CF_NUMBER_SINT32_TYPE = 3
_CF_NUMBER_FLOAT64_TYPE = 13
_CG_IMAGE_ALPHA_LAST = 3  # straight RGBA
_CG_IMAGE_ALPHA_NONE_SKIP_LAST = 5  # opaque RGBX


@dataclass(frozen=True)
class _ImageIOBindings:
    cf: ctypes.CDLL
    cg: ctypes.CDLL
    iio: ctypes.CDLL
    allocator_null: ctypes.c_void_p
    key_callbacks: ctypes.c_void_p
    value_callbacks: ctypes.c_void_p
    srgb_name: ctypes.c_void_p
    k_quality: ctypes.c_void_p
    k_tiff_dict: ctypes.c_void_p
    k_exif_dict: ctypes.c_void_p
    k_tiff_datetime: ctypes.c_void_p
    k_tiff_artist: ctypes.c_void_p
    k_tiff_copyright: ctypes.c_void_p
    k_orientation: ctypes.c_void_p
    k_dpi_width: ctypes.c_void_p
    k_dpi_height: ctypes.c_void_p
    k_exif_pixel_x: ctypes.c_void_p
    k_exif_pixel_y: ctypes.c_void_p


_LOCK = threading.Lock()
_LOADED = False
_BINDINGS: _ImageIOBindings | None = None


def _load_bindings() -> _ImageIOBindings | None:
    try:
        cf = ctypes.CDLL(_CF_PATH)
        cg = ctypes.CDLL(_CG_PATH)
        iio = ctypes.CDLL(_IIO_PATH)

        vp = ctypes.c_void_p
        sz = ctypes.c_size_t

        cf.CFDataCreateWithBytesNoCopy.argtypes = [vp, vp, ctypes.c_long, vp]
        cf.CFDataCreateWithBytesNoCopy.restype = vp
        cf.CFDataCreate.argtypes = [vp, vp, ctypes.c_long]
        cf.CFDataCreate.restype = vp
        cf.CFDataCreateMutable.argtypes = [vp, ctypes.c_long]
        cf.CFDataCreateMutable.restype = vp
        cf.CFDataGetLength.argtypes = [vp]
        cf.CFDataGetLength.restype = ctypes.c_long
        cf.CFDataGetBytePtr.argtypes = [vp]
        cf.CFDataGetBytePtr.restype = vp
        cf.CFStringCreateWithCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = vp
        cf.CFNumberCreate.argtypes = [vp, ctypes.c_long, vp]
        cf.CFNumberCreate.restype = vp
        cf.CFDictionaryCreateMutable.argtypes = [vp, ctypes.c_long, vp, vp]
        cf.CFDictionaryCreateMutable.restype = vp
        cf.CFDictionarySetValue.argtypes = [vp, vp, vp]
        cf.CFDictionarySetValue.restype = None
        cf.CFRelease.argtypes = [vp]
        cf.CFRelease.restype = None

        cg.CGDataProviderCreateWithCFData.argtypes = [vp]
        cg.CGDataProviderCreateWithCFData.restype = vp
        cg.CGColorSpaceCreateWithICCData.argtypes = [vp]
        cg.CGColorSpaceCreateWithICCData.restype = vp
        cg.CGColorSpaceCreateWithName.argtypes = [vp]
        cg.CGColorSpaceCreateWithName.restype = vp
        cg.CGImageCreate.argtypes = [
            sz,
            sz,
            sz,
            sz,
            sz,
            vp,
            ctypes.c_uint32,
            vp,
            vp,
            ctypes.c_bool,
            ctypes.c_int,
        ]
        cg.CGImageCreate.restype = vp

        iio.CGImageDestinationCreateWithData.argtypes = [vp, vp, sz, vp]
        iio.CGImageDestinationCreateWithData.restype = vp
        iio.CGImageDestinationAddImage.argtypes = [vp, vp, vp]
        iio.CGImageDestinationAddImage.restype = None
        iio.CGImageDestinationFinalize.argtypes = [vp]
        iio.CGImageDestinationFinalize.restype = ctypes.c_bool

        return _ImageIOBindings(
            cf=cf,
            cg=cg,
            iio=iio,
            allocator_null=vp.in_dll(cf, "kCFAllocatorNull"),
            key_callbacks=vp.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"),
            value_callbacks=vp.in_dll(cf, "kCFTypeDictionaryValueCallBacks"),
            srgb_name=vp.in_dll(cg, "kCGColorSpaceSRGB"),
            k_quality=vp.in_dll(iio, "kCGImageDestinationLossyCompressionQuality"),
            k_tiff_dict=vp.in_dll(iio, "kCGImagePropertyTIFFDictionary"),
            k_exif_dict=vp.in_dll(iio, "kCGImagePropertyExifDictionary"),
            k_tiff_datetime=vp.in_dll(iio, "kCGImagePropertyTIFFDateTime"),
            k_tiff_artist=vp.in_dll(iio, "kCGImagePropertyTIFFArtist"),
            k_tiff_copyright=vp.in_dll(iio, "kCGImagePropertyTIFFCopyright"),
            k_orientation=vp.in_dll(iio, "kCGImagePropertyOrientation"),
            k_dpi_width=vp.in_dll(iio, "kCGImagePropertyDPIWidth"),
            k_dpi_height=vp.in_dll(iio, "kCGImagePropertyDPIHeight"),
            k_exif_pixel_x=vp.in_dll(iio, "kCGImagePropertyExifPixelXDimension"),
            k_exif_pixel_y=vp.in_dll(iio, "kCGImagePropertyExifPixelYDimension"),
        )
    except (OSError, AttributeError, ValueError):
        return None


def _get_bindings() -> _ImageIOBindings | None:
    global _LOADED, _BINDINGS
    if sys.platform != "darwin":
        return None
    if _LOADED:
        return _BINDINGS
    with _LOCK:
        if not _LOADED:
            _BINDINGS = _load_bindings()
            _LOADED = True
        return _BINDINGS


def encode_heic(
    image: Image.Image,
    destination: Path | BinaryIO,
    quality: int,
    *,
    icc_profile: bytes | None = None,
    exif: Any = None,
    dpi: tuple[int, int] | None = None,
) -> bool:
    """Encode an 8-bit RGB/RGBA Pillow image to HEIC via macOS ImageIO.

    Returns ``True`` if the encoded HEIC was written to ``destination``, or ``False`` when
    ImageIO is unavailable or refuses the image (signalling the caller to fall back to sips).
    Write errors to ``destination`` (such as ENOSPC) propagate as ``OSError``.
    """
    b = _get_bindings()
    if b is None:
        return False
    width, height = image.size
    if width <= 0 or height <= 0:
        return False

    has_alpha = image.mode in ("RGBA", "LA", "PA") or (
        image.mode == "P" and "transparency" in image.info
    )
    if has_alpha:
        raw_bytes = (
            image.tobytes("raw", "RGBA")
            if image.mode == "RGBA"
            else image.convert("RGBA").tobytes("raw", "RGBA")
        )
        alpha_info = _CG_IMAGE_ALPHA_LAST
    elif image.mode == "RGB":
        raw_bytes = image.tobytes("raw", "RGBX")
        alpha_info = _CG_IMAGE_ALPHA_NONE_SKIP_LAST
    else:
        raw_bytes = image.convert("RGB").tobytes("raw", "RGBX")
        alpha_info = _CG_IMAGE_ALPHA_NONE_SKIP_LAST
    raw_buf = ctypes.c_char_p(raw_bytes)
    raw_ptr = ctypes.cast(raw_buf, ctypes.c_void_p)
    raw_len = len(raw_bytes)

    cf = b.cf
    cg = b.cg
    iio = b.iio
    refs: list[Any] = []

    def track(obj: Any) -> Any:
        if obj:
            refs.append(obj)
        return obj

    def cfstr(text: str) -> Any:
        return track(
            cf.CFStringCreateWithCString(None, text.encode("utf-8"), _CF_STRING_ENCODING_UTF8)
        )

    def cfint(value: int) -> Any:
        raw = ctypes.c_int(int(value))
        return track(cf.CFNumberCreate(None, _CF_NUMBER_SINT32_TYPE, ctypes.byref(raw)))

    try:
        cf_pix = track(cf.CFDataCreateWithBytesNoCopy(None, raw_ptr, raw_len, b.allocator_null))
        provider = track(cg.CGDataProviderCreateWithCFData(cf_pix))
        if not provider:
            return False

        if icc_profile:
            cf_icc = track(cf.CFDataCreate(None, icc_profile, len(icc_profile)))
            color_space = track(cg.CGColorSpaceCreateWithICCData(cf_icc))
        else:
            color_space = None
        if not color_space:
            color_space = track(cg.CGColorSpaceCreateWithName(b.srgb_name))
        if not color_space:
            return False

        cg_image = track(
            cg.CGImageCreate(
                width, height, 8, 32, width * 4, color_space, alpha_info, provider, None, False, 0
            )
        )
        if not cg_image:
            return False

        out_data = track(cf.CFDataCreateMutable(None, 0))
        uti = cfstr("public.heic")
        dest = track(iio.CGImageDestinationCreateWithData(out_data, uti, 1, None))
        if not dest:
            return False

        props = track(
            cf.CFDictionaryCreateMutable(
                None, 0, ctypes.byref(b.key_callbacks), ctypes.byref(b.value_callbacks)
            )
        )
        q_val = ctypes.c_double(max(1, min(100, int(quality))) / 100.0)
        cf_q = track(cf.CFNumberCreate(None, _CF_NUMBER_FLOAT64_TYPE, ctypes.byref(q_val)))
        cf.CFDictionarySetValue(props, b.k_quality, cf_q)

        if dpi is not None:
            cf.CFDictionarySetValue(props, b.k_dpi_width, cfint(dpi[0]))
            cf.CFDictionarySetValue(props, b.k_dpi_height, cfint(dpi[1]))

        if exif:
            tiff_dict = track(
                cf.CFDictionaryCreateMutable(
                    None, 0, ctypes.byref(b.key_callbacks), ctypes.byref(b.value_callbacks)
                )
            )
            exif_dict = track(
                cf.CFDictionaryCreateMutable(
                    None, 0, ctypes.byref(b.key_callbacks), ctypes.byref(b.value_callbacks)
                )
            )
            has_tiff = False
            has_exif = False
            for tag, key in (
                (306, b.k_tiff_datetime),
                (315, b.k_tiff_artist),
                (33432, b.k_tiff_copyright),
            ):
                val = exif.get(tag)
                if val is not None:
                    cf.CFDictionarySetValue(tiff_dict, key, cfstr(str(val)))
                    has_tiff = True
            if 274 in exif:
                cf.CFDictionarySetValue(props, b.k_orientation, cfint(int(exif[274])))
            for tag, key in ((40962, b.k_exif_pixel_x), (40963, b.k_exif_pixel_y)):
                val = exif.get(tag)
                if val is not None:
                    cf.CFDictionarySetValue(exif_dict, key, cfint(int(val)))
                    has_exif = True
            if has_tiff:
                cf.CFDictionarySetValue(props, b.k_tiff_dict, tiff_dict)
            if has_exif:
                cf.CFDictionarySetValue(props, b.k_exif_dict, exif_dict)

        iio.CGImageDestinationAddImage(dest, cg_image, props)
        if not iio.CGImageDestinationFinalize(dest):
            return False

        length = cf.CFDataGetLength(out_data)
        ptr = cf.CFDataGetBytePtr(out_data)
        if length <= 0 or not ptr:
            return False
        encoded = ctypes.string_at(ptr, length)
    finally:
        for obj in reversed(refs):
            cf.CFRelease(obj)

    if hasattr(destination, "write"):
        destination.write(encoded)
    else:
        with open(destination, "wb") as handle:
            handle.write(encoded)
    return True
