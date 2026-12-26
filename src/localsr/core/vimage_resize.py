"""macOS Accelerate vImage 8-bit Lanczos resizing with seamless Pillow fallback."""

from __future__ import annotations

import ctypes
import sys
import threading
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image

_ACCELERATE_PATH = "/System/Library/Frameworks/Accelerate.framework/Accelerate"
_KV_IMAGE_NO_FLAGS = 0
_KV_IMAGE_HIGH_QUALITY_RESAMPLING = 32  # Lanczos resampling kernel in vImage


class _VImageBuffer(ctypes.Structure):
    """ctypes layout of Accelerate's ``vImage_Buffer`` struct on LP64 macOS."""

    _fields_ = [
        ("data", ctypes.c_void_p),
        ("height", ctypes.c_ulong),
        ("width", ctypes.c_ulong),
        ("rowBytes", ctypes.c_size_t),
    ]


@dataclass(frozen=True)
class _AccelerateBindings:
    scale_argb8888: Any
    convert_rgb888_to_argb8888: Any
    convert_argb8888_to_rgb888: Any
    premultiply_rgba8888: Any
    unpremultiply_rgba8888: Any
    scale_planar8: Any
    convert_planar8_to_rgb888: Any


_LOAD_LOCK = threading.Lock()
_cache_loaded = False
_cached_bindings: _AccelerateBindings | None = None


def _bind_accelerate() -> _AccelerateBindings | None:
    try:
        lib = ctypes.CDLL(_ACCELERATE_PATH)
        buf_ptr = ctypes.POINTER(_VImageBuffer)

        scale_argb8888 = lib.vImageScale_ARGB8888
        scale_argb8888.argtypes = [buf_ptr, buf_ptr, ctypes.c_void_p, ctypes.c_uint32]
        scale_argb8888.restype = ctypes.c_ssize_t

        convert_rgb888_to_argb8888 = lib.vImageConvert_RGB888toARGB8888
        convert_rgb888_to_argb8888.argtypes = [
            buf_ptr,
            buf_ptr,
            ctypes.c_uint8,
            buf_ptr,
            ctypes.c_bool,
            ctypes.c_uint32,
        ]
        convert_rgb888_to_argb8888.restype = ctypes.c_ssize_t

        convert_argb8888_to_rgb888 = lib.vImageConvert_ARGB8888toRGB888
        convert_argb8888_to_rgb888.argtypes = [buf_ptr, buf_ptr, ctypes.c_uint32]
        convert_argb8888_to_rgb888.restype = ctypes.c_ssize_t

        premultiply_rgba8888 = lib.vImagePremultiplyData_RGBA8888
        premultiply_rgba8888.argtypes = [buf_ptr, buf_ptr, ctypes.c_uint32]
        premultiply_rgba8888.restype = ctypes.c_ssize_t

        unpremultiply_rgba8888 = lib.vImageUnpremultiplyData_RGBA8888
        unpremultiply_rgba8888.argtypes = [buf_ptr, buf_ptr, ctypes.c_uint32]
        unpremultiply_rgba8888.restype = ctypes.c_ssize_t

        scale_planar8 = lib.vImageScale_Planar8
        scale_planar8.argtypes = [buf_ptr, buf_ptr, ctypes.c_void_p, ctypes.c_uint32]
        scale_planar8.restype = ctypes.c_ssize_t

        convert_planar8_to_rgb888 = lib.vImageConvert_Planar8toRGB888
        convert_planar8_to_rgb888.argtypes = [
            buf_ptr,
            buf_ptr,
            buf_ptr,
            buf_ptr,
            ctypes.c_uint32,
        ]
        convert_planar8_to_rgb888.restype = ctypes.c_ssize_t
    except (OSError, AttributeError):
        return None
    return _AccelerateBindings(
        scale_argb8888=scale_argb8888,
        convert_rgb888_to_argb8888=convert_rgb888_to_argb8888,
        convert_argb8888_to_rgb888=convert_argb8888_to_rgb888,
        premultiply_rgba8888=premultiply_rgba8888,
        unpremultiply_rgba8888=unpremultiply_rgba8888,
        scale_planar8=scale_planar8,
        convert_planar8_to_rgb888=convert_planar8_to_rgb888,
    )


def _get_accelerate() -> _AccelerateBindings | None:
    global _cache_loaded, _cached_bindings
    if sys.platform != "darwin":
        return None
    if _cache_loaded:
        return _cached_bindings
    with _LOAD_LOCK:
        if not _cache_loaded:
            _cached_bindings = _bind_accelerate()
            _cache_loaded = True
        return _cached_bindings


def is_vimage_available() -> bool:
    """Whether Apple's Accelerate vImage resampler is available on this host."""
    return _get_accelerate() is not None


def _as_hwc_buffer(pixels: np.ndarray, channels: int) -> tuple[np.ndarray, _VImageBuffer]:
    height, width = pixels.shape[0], pixels.shape[1]
    row_stride, col_stride, ch_stride = pixels.strides
    if (
        col_stride == channels
        and ch_stride == 1
        and row_stride >= width * channels
        and pixels.ctypes.data != 0
    ):
        arr = pixels
    else:
        arr = np.ascontiguousarray(pixels)
        row_stride = arr.strides[0]
    return arr, _VImageBuffer(arr.ctypes.data, height, width, row_stride)


def _as_planar_buffer(plane: np.ndarray) -> tuple[np.ndarray, _VImageBuffer]:
    height, width = plane.shape
    row_stride, col_stride = plane.strides
    if col_stride == 1 and row_stride >= width and plane.ctypes.data != 0:
        arr = plane
    else:
        arr = np.ascontiguousarray(plane)
        row_stride = arr.strides[0]
    return arr, _VImageBuffer(arr.ctypes.data, height, width, row_stride)


def _pillow_resize_array(pixels: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    contiguous = np.ascontiguousarray(pixels)
    if contiguous.ndim == 3 and contiguous.dtype == np.uint8:
        if contiguous.shape[2] == 3:
            mode = "RGB"
        elif contiguous.shape[2] == 4:
            mode = "RGBA"
        else:
            mode = None
        img = Image.fromarray(contiguous, mode=mode) if mode else Image.fromarray(contiguous)
    else:
        img = Image.fromarray(contiguous)
    return np.array(img.resize(size, Image.Resampling.LANCZOS), dtype=pixels.dtype)


def _scale_rgb_hwc(
    bindings: _AccelerateBindings, pixels: np.ndarray, dst_w: int, dst_h: int
) -> np.ndarray | None:
    src_h, src_w = pixels.shape[0], pixels.shape[1]
    src_ref, src_buf = _as_hwc_buffer(pixels, 3)

    src_argb = np.empty((src_h, src_w, 4), dtype=np.uint8)
    src_argb_buf = _VImageBuffer(src_argb.ctypes.data, src_h, src_w, src_argb.strides[0])
    err = bindings.convert_rgb888_to_argb8888(
        ctypes.byref(src_buf),
        None,
        255,
        ctypes.byref(src_argb_buf),
        False,
        _KV_IMAGE_NO_FLAGS,
    )
    del src_ref
    if err != 0:
        return None

    dst_argb = np.empty((dst_h, dst_w, 4), dtype=np.uint8)
    dst_argb_buf = _VImageBuffer(dst_argb.ctypes.data, dst_h, dst_w, dst_argb.strides[0])
    err = bindings.scale_argb8888(
        ctypes.byref(src_argb_buf),
        ctypes.byref(dst_argb_buf),
        None,
        _KV_IMAGE_HIGH_QUALITY_RESAMPLING,
    )
    del src_argb
    if err != 0:
        return None

    dst_rgb = np.empty((dst_h, dst_w, 3), dtype=np.uint8)
    dst_rgb_buf = _VImageBuffer(dst_rgb.ctypes.data, dst_h, dst_w, dst_rgb.strides[0])
    err = bindings.convert_argb8888_to_rgb888(
        ctypes.byref(dst_argb_buf),
        ctypes.byref(dst_rgb_buf),
        _KV_IMAGE_NO_FLAGS,
    )
    del dst_argb
    if err != 0:
        return None
    return dst_rgb


def _scale_rgba_hwc(
    bindings: _AccelerateBindings, pixels: np.ndarray, dst_w: int, dst_h: int
) -> np.ndarray | None:
    src_h, src_w = pixels.shape[0], pixels.shape[1]
    src_ref, src_buf = _as_hwc_buffer(pixels, 4)

    premul_src = np.empty((src_h, src_w, 4), dtype=np.uint8)
    premul_src_buf = _VImageBuffer(premul_src.ctypes.data, src_h, src_w, premul_src.strides[0])
    err = bindings.premultiply_rgba8888(
        ctypes.byref(src_buf),
        ctypes.byref(premul_src_buf),
        _KV_IMAGE_NO_FLAGS,
    )
    del src_ref
    if err != 0:
        return None

    premul_dst = np.empty((dst_h, dst_w, 4), dtype=np.uint8)
    premul_dst_buf = _VImageBuffer(premul_dst.ctypes.data, dst_h, dst_w, premul_dst.strides[0])
    err = bindings.scale_argb8888(
        ctypes.byref(premul_src_buf),
        ctypes.byref(premul_dst_buf),
        None,
        _KV_IMAGE_HIGH_QUALITY_RESAMPLING,
    )
    del premul_src
    if err != 0:
        return None

    dst_rgba = np.empty((dst_h, dst_w, 4), dtype=np.uint8)
    dst_rgba_buf = _VImageBuffer(dst_rgba.ctypes.data, dst_h, dst_w, dst_rgba.strides[0])
    err = bindings.unpremultiply_rgba8888(
        ctypes.byref(premul_dst_buf),
        ctypes.byref(dst_rgba_buf),
        _KV_IMAGE_NO_FLAGS,
    )
    del premul_dst
    if err != 0:
        return None
    return dst_rgba


def resize_array(pixels: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Resize an 8-bit HWC RGB/RGBA array via vImage on macOS, or Pillow Lanczos elsewhere."""
    dst_w, dst_h = int(size[0]), int(size[1])
    if (
        pixels.ndim != 3
        or pixels.dtype != np.uint8
        or pixels.shape[2] not in (3, 4)
        or pixels.shape[0] <= 0
        or pixels.shape[1] <= 0
        or dst_w <= 0
        or dst_h <= 0
    ):
        return _pillow_resize_array(pixels, (dst_w, dst_h))

    src_h, src_w, channels = pixels.shape
    if (src_w, src_h) == (dst_w, dst_h):
        return np.array(pixels, copy=True, order="C")

    bindings = _get_accelerate()
    if bindings is not None:
        result = (
            _scale_rgb_hwc(bindings, pixels, dst_w, dst_h)
            if channels == 3
            else _scale_rgba_hwc(bindings, pixels, dst_w, dst_h)
        )
        if result is not None:
            return result
    return _pillow_resize_array(pixels, (dst_w, dst_h))


def resize_image(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Resize an 8-bit RGB/RGBA Pillow image via vImage on macOS, else Pillow Lanczos."""
    dst_w, dst_h = int(size[0]), int(size[1])
    if (
        image.mode not in ("RGB", "RGBA")
        or image.width <= 0
        or image.height <= 0
        or dst_w <= 0
        or dst_h <= 0
        or not is_vimage_available()
    ):
        return image.resize((dst_w, dst_h), Image.Resampling.LANCZOS)
    if image.size == (dst_w, dst_h):
        return image.copy()
    resized = resize_array(np.asarray(image), (dst_w, dst_h))
    return Image.fromarray(resized, mode=image.mode)


def _scale_planar_rgb(
    bindings: _AccelerateBindings, planes: np.ndarray, dst_w: int, dst_h: int
) -> np.ndarray | None:
    out = np.empty((3, dst_h, dst_w), dtype=np.uint8)
    for channel in range(3):
        src_ref, src_buf = _as_planar_buffer(planes[channel])
        dst_buf = _VImageBuffer(out[channel].ctypes.data, dst_h, dst_w, out[channel].strides[0])
        err = bindings.scale_planar8(
            ctypes.byref(src_buf),
            ctypes.byref(dst_buf),
            None,
            _KV_IMAGE_HIGH_QUALITY_RESAMPLING,
        )
        del src_ref
        if err != 0:
            return None
    return out


def _chw_to_pil_rgb(planes: np.ndarray) -> Image.Image:
    channels, height, width = planes.shape
    picture = Image.new("RGB", (width, height))
    if planes.dtype == np.uint8 and (channels == 1 or channels >= 3):
        for top in range(0, height, 256):
            bottom = top + 256
            if channels == 1:
                band = Image.fromarray(np.ascontiguousarray(planes[0, top:bottom, :]), mode="L")
                picture.paste(Image.merge("RGB", (band, band, band)), (0, top))
            else:
                bands = [
                    Image.fromarray(np.ascontiguousarray(planes[c, top:bottom, :]), mode="L")
                    for c in range(3)
                ]
                picture.paste(Image.merge("RGB", bands), (0, top))
        return picture
    rgb_planes = np.repeat(planes, 3, axis=0) if channels == 1 else planes[:3]
    for top in range(0, height, 256):
        strip = np.ascontiguousarray(np.transpose(rgb_planes[:, top : top + 256, :], (1, 2, 0)))
        picture.paste(Image.fromarray(strip, mode="RGB"), (0, top))
    return picture


def resize_rgb_chw_to_chw(planes: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Resize an 8-bit (3, H, W) array directly to (3, dst_h, dst_w) via vImage or Pillow."""
    dst_w, dst_h = int(size[0]), int(size[1])
    if (
        planes.ndim == 3
        and planes.shape[0] == 3
        and planes.dtype == np.uint8
        and planes.shape[1] > 0
        and planes.shape[2] > 0
        and dst_w > 0
        and dst_h > 0
    ):
        if (planes.shape[2], planes.shape[1]) == (dst_w, dst_h):
            return np.array(planes, copy=True, order="C")
        bindings = _get_accelerate()
        if bindings is not None:
            scaled = _scale_planar_rgb(bindings, planes, dst_w, dst_h)
            if scaled is not None:
                return scaled

    picture = _chw_to_pil_rgb(planes).resize((dst_w, dst_h), Image.Resampling.LANCZOS)
    return np.stack([np.asarray(band) for band in picture.split()])


def resize_rgb_chw_to_hwc(planes: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Resize an 8-bit (C, H, W) RGB array directly to (dst_h, dst_w, 3) HWC via vImage or Pillow."""
    dst_w, dst_h = int(size[0]), int(size[1])
    if (
        planes.ndim == 3
        and planes.dtype == np.uint8
        and (planes.shape[0] == 1 or planes.shape[0] >= 3)
        and planes.shape[1] > 0
        and planes.shape[2] > 0
        and dst_w > 0
        and dst_h > 0
    ):
        bindings = _get_accelerate()
        if bindings is not None:
            channels, src_h, src_w = planes.shape
            if (src_w, src_h) == (dst_w, dst_h):
                if channels == 1:
                    p_ref, p_buf = _as_planar_buffer(planes[0])
                    out = np.empty((dst_h, dst_w, 3), dtype=np.uint8)
                    out_buf = _VImageBuffer(out.ctypes.data, dst_h, dst_w, out.strides[0])
                    err = bindings.convert_planar8_to_rgb888(
                        ctypes.byref(p_buf),
                        ctypes.byref(p_buf),
                        ctypes.byref(p_buf),
                        ctypes.byref(out_buf),
                        _KV_IMAGE_NO_FLAGS,
                    )
                    del p_ref
                    if err == 0:
                        return out
                else:
                    r_ref, r_buf = _as_planar_buffer(planes[0])
                    g_ref, g_buf = _as_planar_buffer(planes[1])
                    b_ref, b_buf = _as_planar_buffer(planes[2])
                    out = np.empty((dst_h, dst_w, 3), dtype=np.uint8)
                    out_buf = _VImageBuffer(out.ctypes.data, dst_h, dst_w, out.strides[0])
                    err = bindings.convert_planar8_to_rgb888(
                        ctypes.byref(r_buf),
                        ctypes.byref(g_buf),
                        ctypes.byref(b_buf),
                        ctypes.byref(out_buf),
                        _KV_IMAGE_NO_FLAGS,
                    )
                    del r_ref, g_ref, b_ref
                    if err == 0:
                        return out
            elif channels == 1:
                src_ref, src_buf = _as_planar_buffer(planes[0])
                scaled_plane = np.empty((dst_h, dst_w), dtype=np.uint8)
                scaled_buf = _VImageBuffer(
                    scaled_plane.ctypes.data, dst_h, dst_w, scaled_plane.strides[0]
                )
                err = bindings.scale_planar8(
                    ctypes.byref(src_buf),
                    ctypes.byref(scaled_buf),
                    None,
                    _KV_IMAGE_HIGH_QUALITY_RESAMPLING,
                )
                del src_ref
                if err == 0:
                    out = np.empty((dst_h, dst_w, 3), dtype=np.uint8)
                    out_buf = _VImageBuffer(out.ctypes.data, dst_h, dst_w, out.strides[0])
                    err = bindings.convert_planar8_to_rgb888(
                        ctypes.byref(scaled_buf),
                        ctypes.byref(scaled_buf),
                        ctypes.byref(scaled_buf),
                        ctypes.byref(out_buf),
                        _KV_IMAGE_NO_FLAGS,
                    )
                    del scaled_plane
                    if err == 0:
                        return out
            else:
                scaled = _scale_planar_rgb(bindings, planes, dst_w, dst_h)
                if scaled is not None:
                    r_buf = _VImageBuffer(scaled[0].ctypes.data, dst_h, dst_w, scaled[0].strides[0])
                    g_buf = _VImageBuffer(scaled[1].ctypes.data, dst_h, dst_w, scaled[1].strides[0])
                    b_buf = _VImageBuffer(scaled[2].ctypes.data, dst_h, dst_w, scaled[2].strides[0])
                    out = np.empty((dst_h, dst_w, 3), dtype=np.uint8)
                    out_buf = _VImageBuffer(out.ctypes.data, dst_h, dst_w, out.strides[0])
                    err = bindings.convert_planar8_to_rgb888(
                        ctypes.byref(r_buf),
                        ctypes.byref(g_buf),
                        ctypes.byref(b_buf),
                        ctypes.byref(out_buf),
                        _KV_IMAGE_NO_FLAGS,
                    )
                    del scaled
                    if err == 0:
                        return out

    picture = _chw_to_pil_rgb(planes)
    return np.array(picture.resize((dst_w, dst_h), Image.Resampling.LANCZOS), dtype=np.uint8)
