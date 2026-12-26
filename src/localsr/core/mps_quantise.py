"""Round strided MPS tile cores to bytes without a float32 staging tensor."""

import functools
import logging
import os

import torch

logger = logging.getLogger(__name__)

DISABLE_ENV = "LOCALSR_DISABLE_MPS_QUANTISE"

_SOURCE = """
#include <metal_stdlib>
using namespace metal;

template <typename T>
inline void quantise(device const T* source, device uchar* target,
                         long width, long height, long depth_stride,
                         long row_stride, long column_stride, uint3 index) {
    long input = index.z * depth_stride + index.y * row_stride + index.x * column_stride;
    long output = (index.z * height + index.y) * width + index.x;
    target[output] = uchar(rint(clamp(float(source[input]), 0.0f, 1.0f) * 255.0f));
}

kernel void quant_half(device const half* source, device uchar* target,
                       constant long& width, constant long& height,
                       constant long& depth_stride, constant long& row_stride,
                       constant long& column_stride, uint3 index [[thread_position_in_grid]]) {
    quantise(source, target, width, height, depth_stride, row_stride, column_stride, index);
}

kernel void quant_float(device const float* source, device uchar* target,
                        constant long& width, constant long& height,
                        constant long& depth_stride, constant long& row_stride,
                        constant long& column_stride, uint3 index [[thread_position_in_grid]]) {
    quantise(source, target, width, height, depth_stride, row_stride, column_stride, index);
}

template <typename T>
inline void quantise_hwc(device const T* source, device uchar* target,
                         long width, long height, long depth_stride,
                         long row_stride, long column_stride, uint2 index) {
    if (long(index.x) >= width || long(index.y) >= height) return;
    long base = long(index.y) * row_stride + long(index.x) * column_stride;
    long out = (long(index.y) * width + long(index.x)) * 3;
    target[out]     = uchar(rint(clamp(float(source[base]), 0.0f, 1.0f) * 255.0f));
    target[out + 1] = uchar(rint(clamp(float(source[base + depth_stride]), 0.0f, 1.0f) * 255.0f));
    target[out + 2] = uchar(rint(clamp(float(source[base + 2 * depth_stride]), 0.0f, 1.0f) * 255.0f));
}

kernel void quant_hwc_half(device const half* source, device uchar* target,
                           constant long& width, constant long& height,
                           constant long& depth_stride, constant long& row_stride,
                           constant long& column_stride, uint2 index [[thread_position_in_grid]]) {
    quantise_hwc(source, target, width, height, depth_stride, row_stride, column_stride, index);
}

kernel void quant_hwc_float(device const float* source, device uchar* target,
                            constant long& width, constant long& height,
                            constant long& depth_stride, constant long& row_stride,
                            constant long& column_stride, uint2 index [[thread_position_in_grid]]) {
    quantise_hwc(source, target, width, height, depth_stride, row_stride, column_stride, index);
}
"""


@functools.lru_cache(maxsize=1)
def _library():
    try:
        return torch.mps.compile_shader(_SOURCE)
    except (AttributeError, RuntimeError):
        logger.debug("Metal tile quantization is unavailable.", exc_info=True)
        return None


def quantise_core(values: torch.Tensor) -> torch.Tensor | None:
    """Use one runtime-compiled Metal dispatch for a strided FP16 or FP32 core."""
    if (
        values.dtype not in (torch.float16, torch.float32)
        or not values.numel()
        or os.environ.get(DISABLE_ENV) == "1"
    ):
        return None
    library = _library()
    if library is None:
        return None
    channels, height, width = values.shape
    output = torch.empty(values.shape, dtype=torch.uint8, device=values.device)
    kernel = library.quant_half if values.dtype == torch.float16 else library.quant_float
    kernel(values, output, width, height, *values.stride(), threads=(width, height, channels))
    return output


def quantise_core_hwc(values: torch.Tensor) -> torch.Tensor | None:
    """Quantise a strided 3-channel MPS core directly into contiguous (H, W, 3) uint8."""
    if (
        values.ndim != 3
        or values.shape[0] != 3
        or values.dtype not in (torch.float16, torch.float32)
        or not values.numel()
        or os.environ.get(DISABLE_ENV) == "1"
    ):
        return None
    library = _library()
    if library is None:
        return None
    _, height, width = values.shape
    output = torch.empty((height, width, 3), dtype=torch.uint8, device=values.device)
    kernel = library.quant_hwc_half if values.dtype == torch.float16 else library.quant_hwc_float
    kernel(values, output, width, height, *values.stride(), threads=(width, height))
    return output
