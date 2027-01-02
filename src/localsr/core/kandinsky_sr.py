"""Kandinsky ImageSR 2.0 (Labs) as a photo job's main model.

The bundle is checked against the catalog, admitted for the job's device from the memory it
was measured to need, loaded once and kept in the engine's model cache, and run over the
photo in its own 1024 px output tiles; finished rows go straight into the job's output file.
The model itself lives in ``localsr.image_models.kandinsky_sr``.
"""

from __future__ import annotations

import gc
import os
import platform
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any

from localsr.core.disk_space import DiskFullError

if TYPE_CHECKING:
    import numpy as np
from localsr.core.memory_errors import Refusal
from localsr.core.model_catalog import (
    PHOTO_CATALOG_BY_ID,
    CatalogPhotoModel,
    ModelStore,
    default_model_directory,
)
from localsr.core.preparation import PreparationTimeout, bounded_preparation

FEATURE = "image_kandinsky_sr"
# The engine runs Kandinsky ImageSR 2.0 Flash (Labs). The host lists it to the window only while
# the user's switch in Settings > Labs is on, and a marker that the switch can be offered.
FLASH_FEATURE = "image_kandinsky_sr_flash"
# What a result says when a whole tile did not fit and the VAE worked in its own tiles.
VAE_TILES_NOTE = (
    "Kandinsky ImageSR ran its VAE in 512-pixel parts because a whole tile did not fit in "
    "memory; the result can differ slightly where those parts meet."
)
CREATIVITY_PARAM = "creativity"
FAST_PREVIEW_DECODER_PARAM = "fast_preview_decoder"
_taef1_download_lock = threading.Lock()
GIB = 1024**3
# Hashing a 4-8 GB bundle is local disk work; the limits only catch a drive that stopped
# answering (the worker's BUNDLE_CHECK_SECONDS and BUNDLE_LOAD_SECONDS).
CHECK_SECONDS = 600.0
LOAD_SECONDS = 900.0
# Devices whose PyTorch backend the model runs on; ROCm is PyTorch's CUDA device.
SUPPORTED_DEVICES = ("mps", "cuda", "cpu")
# Apple GPUs: the release's BF16 (docs/models/kandinsky-imagesr.md has the measurements).
MPS_DTYPE = "bf16"
MLX_MIN_BYTES = 8 * GIB
# Unmeasured host-RAM floor for streamed Kandinsky ImageSR Q8 on CUDA/ROCm, pending the
# coordinator's 4 GiB-cap AMD RX 9060 XT host-RSS measurement: 4,047 MiB of pinned Q8
# transformer blocks (lowmem._TRANSFORMER_MIB[True]) plus ~3.55 GiB for Python/PyTorch/driver
# non-block peak and allocator margin (7.5 GiB total). Keeps 8 GB-RAM PCs (5.6 GiB at 70% free)
# out of speculative streaming while admitting 16 GB-RAM PCs (11.2 GiB free). Replace this one
# constant once the AMD measurement lands.
STREAM_Q8_HOST_RAM_BYTES = int(7.5 * GIB)
# Kandinsky ImageSR 2.0 Flash holds the whole photo as one latent, so its memory grows with
# the result. The release card (https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash,
# one H100, PyTorch 2.10, BF16, x4, Creativity 4) gives peak PyTorch allocations of 8.38 GiB at
# 4096x4096, 13.81 GiB at 6144x6144 and 21.41 GiB at 8192x8192: a straight line of 4.04 GiB
# (weights and VAE) plus 0.259 GiB per million result pixels (278 bytes per pixel). LocalSR's Q8
# bundle is charged the BF16 figures, plus 1.5 GiB for the CUDA context, the allocator's
# reserve and the fallback's score batches (flash.SCORE_BUDGET).
# LocalSR's real-weight run (lane 491, Radeon VII 16 GB, ROCm 7.2, GEMM=0; per-process KFD peaks):
# - BF16 Q8 at 4096x4096 peaked at 9.11 GiB, under the line's 9.88 GiB charge.
# - A result of 1024 px or less is decoded in one VAE pass, and that pass, not the transformer,
#   sets the peak: 6.38 GiB at 1024x1024 against the line's 5.81 GiB. FP16 (cards without
#   native BF16, charged as BF16) peaked at 6.49 GiB there on the VII (FP32 encoder, FP16
#   decoder) and 6.48 GiB on a T4 (FP16 VAE), 4.93 / 9.18 GiB on the VII at 2048 / 4096 px.
#   The per-pixel part is therefore charged at least FLASH_VAE_PASS_BYTES (up to results of
#   about 4.8 MP), so the smallest result needs about 6.8 GiB and still fits an 8 GB card's
#   usual 7.5 GiB free.
# - In FP32 (the precision setting) only the fixed part doubles: the peaks rise by about
#   276 bytes per pixel, as in BF16, from about 6.8 GiB (11.15 GiB at 4096x4096, 7.1 GiB at
#   1024x1024). Charged 2 x 4.04 GiB fixed, the smallest result needs about 10.8 GiB there.
FLASH_FIXED_BYTES = int(4.04 * GIB)
FLASH_BYTES_PER_OUTPUT_PIXEL = 278
FLASH_VAE_PASS_BYTES = int(1.25 * GIB)
FLASH_MARGIN_BYTES = int(1.5 * GIB)
# T38 stopped Flash at 14.83 GiB DRM during a 1024 px decode. Cap both VAE passes at 512 px
# even on 16 GB cards. Scaling the 4.50 GiB workspace and ~2.45 GiB live activations by area
# leaves ~9.62 GiB if the rest stays fixed. Round up for planning until measured on hardware.
FLASH_ROCM_IM2COL_FLOOR = int(9.75 * GIB)
# On a Mac the CPU side shares the memory: the bicubic reference, the decoded result and its
# wavelet correction (FP32 RGB) and the output buffer, about 64 bytes per result pixel.
FLASH_MAC_HOST_BYTES_PER_PIXEL = 64
# The size bundle_peak_bytes quotes for Flash: the card's smallest measured result.
FLASH_REFERENCE_SHAPE = (4096, 4096)
_UNSET: Any = object()

_stores: dict[str, ModelStore] = {}
_stores_lock = threading.Lock()


class KandinskyRefused(Refusal, ValueError):
    """The job cannot run here; the message says why and what to change."""


def photo_model(model_id: str) -> CatalogPhotoModel | None:
    """The catalog's Kandinsky ImageSR variant named ``model_id``, or None."""
    model = PHOTO_CATALOG_BY_ID.get(model_id)
    return model if model is not None and model.engine_kind == "kandinsky_sr" else None


# The 2B Flash release (image_models/kandinsky_sr/flash.py) installs into its own directory.
FLASH_FAMILY = "kandinsky_imagesr_2_flash"


def is_flash(model: CatalogPhotoModel) -> bool:
    """Whether ``model`` is a Flash variant: one shared latent, per-block widths."""
    return model.family == FLASH_FAMILY


def shown_name(model: CatalogPhotoModel) -> str:
    """The variant's name in a sentence: without the library's " — Labs"."""
    return model.name.split(" — ", 1)[0]


def resident_only(model: CatalogPhotoModel) -> bool:
    """The INT8 ConvRot bundle (a quantized bundle whose transformer is a Safetensors file)
    keeps its int8 layers on the device: it has the resident plan only, no streamed plans."""
    return model.quantized and any(
        file.role == "transformer" and file.filename.lower().endswith(".safetensors")
        for file in model.files
    )


def backend_name(kind: str) -> str:
    """The catalog's backend name of a PyTorch device kind: AMD GPUs are "rocm", as in the
    window's device list, although PyTorch calls them "cuda"."""
    if kind == "cuda":
        import torch

        return "rocm" if getattr(torch.version, "hip", None) else "cuda"
    return kind


def unsupported_backend(model: CatalogPhotoModel, kind: str) -> bool:
    """Whether the catalog says ``model`` cannot run on this kind of device."""
    return bool(model.unsupported_backends) and backend_name(kind) in model.unsupported_backends


def _unsupported_backend_refusal(model: CatalogPhotoModel) -> str:
    if {"mps", "cuda"} <= set(model.unsupported_backends):
        return (
            f"{shown_name(model)} runs on supported AMD graphics cards with ROCm only. "
            "Use Kandinsky ImageSR 2.0 Q8 on this device."
        )
    return f"{shown_name(model)} does not run on this device. Use Kandinsky ImageSR 2.0 Q8."


def _version(distribution: str) -> tuple[int, int] | None:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return tuple(int(part) for part in version(distribution).split(".")[:2])  # type: ignore[return-value]
    except (PackageNotFoundError, ValueError):
        return None


def runtime_issue() -> str | None:
    """Why this engine cannot run Kandinsky ImageSR, or None when it can. Reads installed
    versions only, so listing the engine's features imports neither PyTorch nor Diffusers."""
    for module in ("gguf", "safetensors"):
        if find_spec(module) is None:
            return f"Kandinsky ImageSR needs {module}, which this engine does not include."
    torch_version = _version("torch")
    if torch_version is None or torch_version < (2, 5):
        # The Intel Mac engine pins PyTorch 2.2.2 (the last with Intel Mac wheels), which
        # modern Diffusers cannot run on.
        return "Kandinsky ImageSR needs PyTorch 2.5 or newer in the engine."
    diffusers_version = _version("diffusers")
    if diffusers_version is None or diffusers_version < (0, 38):
        # Diffusers 0.38 brings the Kandinsky 5 blocks the model is built from.
        return "Kandinsky ImageSR needs Diffusers 0.38 or newer in the engine."
    return None


@dataclass(frozen=True)
class Admission:
    """Where and how the job runs: the device, the compute and VAE dtypes."""

    device: Any
    compute_dtype: Any
    vae_dtype: Any
    backend_id: str

    @property
    def dtype_name(self) -> str:
        return str(self.compute_dtype).removeprefix("torch.")


def _dtypes(kind: str, precision: str, quantized: bool) -> tuple[str, str]:
    """(compute, VAE) dtype names for a device kind and the job's precision setting."""
    if kind == "cpu":
        # BF16 weights stay BF16 (twice the memory in FP32); Q8_0 expands to FP32 per layer.
        return ("bf16", "fp32") if not quantized else ("fp32", "fp32")
    if precision in ("fp16", "bf16"):
        return precision, precision
    return (MPS_DTYPE, MPS_DTYPE) if kind == "mps" else ("bf16", "bf16")


def _release_cuda_cache(device: str) -> None:
    """Hand the allocator's unused blocks of a CUDA or ROCm GPU back to the driver.

    The driver counts the blocks PyTorch keeps after a released model as used, so the check
    that reads the free memory would refuse a job that fits (a second job after one that ran
    another model, on a 16 GB card, saw about 7 GiB free of the 11.5 GiB it needs).
    """
    import torch

    gc.collect()
    index = torch.device(device).index
    if index is None:
        torch.cuda.empty_cache()
    else:
        with torch.cuda.device(index):
            torch.cuda.empty_cache()


def _cuda_index(device: str) -> int:
    import torch

    index = torch.device(device).index
    return torch.cuda.current_device() if index is None else index


# Per-engine CUDA/ROCm non-native BF16 override (default: FP32 on non-native-BF16 CUDA for the
# 4B, FP16 for Flash on NVIDIA; ROCm keeps its existing policy; the 4B never runs FP16 because
# it overflows there).
KANDINSKY_SR_CUDA_DTYPE_ENV = "LOCALSR_KANDINSKY_SR_CUDA_DTYPE"


def _is_rocm() -> bool:
    import torch

    return bool(getattr(torch.version, "hip", None))


def _resolve_dtypes(
    kind: str,
    device: str,
    precision: str,
    quantized: bool,
    *,
    cuda_bf16: bool | None = None,
    flash: bool = False,
) -> tuple[str, str]:
    if kind != "cuda":
        return _dtypes(kind, precision, quantized)
    if precision == "fp32":
        return ("fp32", "fp32")
    # The 4B overflows to constant black in FP16 (measured on T4 sm_75, 15 Dec 2026): its
    # residual stream is rounded to the compute dtype after every block. On CUDA GPUs without
    # native BF16 (Turing sm_75, Volta, Pascal), emulated BF16 loses fused SDPA and uses 3 GiB
    # more VRAM while running 1.6x slower than FP32 on T4, so the 4B defaults to FP32 (bf16
    # still selectable via env). Flash keeps its residual stream in FP32 (flash.py), and on a
    # T4 (lane 491, 8 GD-0 photos at x2 and x4, results up to 4096 px) FP16 with an FP16 VAE
    # gave 40.6-53 dB against FP32 with the same LPIPS and DISTS, no overflow, 2.4x the speed
    # and peaks under the BF16 charge; an overflow still falls back to FP32 (flash.py).
    # On ROCm cards without native BF16 Flash computes in FP16 too, but its VAE stays FP32 and
    # only the decoder is lowered to FP16 (flash.py): on the Radeon VII (lane 491, 24 Dec 2026)
    # an FP16 encoder moved the latent enough to give 39 dB against FP32, the FP32 encoder with
    # the FP16 decoder 60+ dB, 1.4x the speed. Flash never takes emulated BF16 there (RDNA1/2):
    # on the T4 it was 2x slower than FP32 and peaked 1.7x over the BF16 charge.
    if cuda_bf16 is not None:
        if cuda_bf16:
            return ("bf16", "bf16")
        if flash:
            return ("fp16", "fp32" if _is_rocm() else "fp16")
        return ("fp32", "fp32")
    import torch

    from localsr.core.cuda_precision import choose_cuda_bf16_dtype

    is_rocm = _is_rocm()
    chosen = choose_cuda_bf16_dtype(
        device,
        fp16_safe=flash,
        allow_emulated_bf16=is_rocm and not flash,
        env_var=KANDINSKY_SR_CUDA_DTYPE_ENV,
    )
    name = {torch.bfloat16: "bf16", torch.float16: "fp16"}.get(chosen, "fp32")
    if name == "fp16" and is_rocm:
        return ("fp16", "fp32")
    return (name, name)


def _resolve_cuda_sdpa_kind(
    kind: str,
    device: str,
    compute_dtype: object,
    *,
    cuda_bf16: bool | None = None,
) -> str | None:
    if kind != "cuda" or cuda_bf16 is True:
        return None
    import torch

    from localsr.core.cuda_precision import normalize_compute_dtype, resolve_cuda_sdpa_backend
    from localsr.image_models.kandinsky_sr.engine import COMPUTE_DTYPES

    dtype = COMPUTE_DTYPES.get(normalize_compute_dtype(compute_dtype), torch.bfloat16)
    backend = resolve_cuda_sdpa_backend(torch.device(device), dtype, use_flash_attention=None)
    return None if backend == "auto" else backend


def empty_device_cache(device: str) -> None:
    """Collect unreachable Python objects and flush PyTorch's allocator cache for ``device``."""
    import torch

    from localsr.core.hardware import mps_usable

    gc.collect()
    kind = device.split(":", 1)[0]
    if kind == "cuda" and torch.cuda.is_available():
        _release_cuda_cache(device)
    elif kind == "mps" and mps_usable():
        torch.mps.empty_cache()
    elif kind == "xpu":
        xpu = getattr(torch, "xpu", None)
        if xpu is not None and xpu.is_available():
            xpu.empty_cache()


def bundle_weights_bytes(model: CatalogPhotoModel) -> int:
    """On-disk weight bytes of ``model`` (matches its resident footprint in memory)."""
    return sum(file.size_bytes for file in model.files)


def bundle_peak_bytes(
    model: CatalogPhotoModel,
    device_kind: str,
    *,
    compute_dtype: object = None,
    sdpa_kind: str | None = None,
    device_index: int | None = None,
) -> int:
    """Resident peak estimate, using the reference result size for Flash."""
    from localsr.image_models.kandinsky_sr.lowmem import _parse_cuda_device

    device_kind, device_index = _parse_cuda_device(device_kind, device_index)
    if is_flash(model):
        return _flash_resident_need(
            model,
            device_kind,
            compute_dtype,
            FLASH_REFERENCE_SHAPE,
            device_index=device_index,
        )
    if device_kind == "cuda":
        from localsr.image_models.kandinsky_sr.lowmem import (
            LowMemoryPlan,
            _resident_need_bytes,
            _rocm_bf16_im2col_active,
        )

        if compute_dtype is None and not _rocm_bf16_im2col_active(
            device_kind, "bf16", device_index
        ):
            return model.peak_vram_bytes
        return _resident_need_bytes(
            LowMemoryPlan(),
            "resident",
            quantized=model.quantized,
            resident_peak_bytes=model.peak_vram_bytes,
            device_kind="cuda",
            compute_dtype=compute_dtype,
            sdpa_kind=sdpa_kind,
            device_index=device_index,
        )
    return model.peak_vram_bytes if device_kind == "cuda" else model.peak_memory_bytes


def can_keep_resident(
    model: CatalogPhotoModel,
    device: str,
    precision: str,
    *,
    loaded_device: Any,
    loaded_compute_dtype: Any = None,
    loaded_vae_dtype: Any = None,
    preprocess_peak_bytes: int = 0,
    safe_memory: bool = True,
    free_memory: int | None = None,
    mps_cap_bytes: int | None = None,
    cuda_bf16: bool | None = None,
    empty_cache: Callable[[str], None] | None = None,
) -> bool:
    """Whether an already-loaded bundle may stay resident while preprocess fix stages run.

    Flushes the device allocator cache before reading free memory, then checks that free
    memory covers at least the larger of the bundle's peak headroom above its resident
    weights (``bundle_peak - bundle_weights``) and the fix step's peak, and on Apple GPUs
    that the resident bundle plus the fix fit inside the Spandrel Metal cap.
    """
    import psutil
    import torch

    from localsr.core.edit_memory import read_host_memory
    from localsr.core.hardware import mps_usable
    from localsr.core.inference import mps_memory_fraction
    from localsr.image_models.kandinsky_sr.engine import COMPUTE_DTYPES

    kind = device.split(":", 1)[0]
    if kind not in SUPPORTED_DEVICES or (kind == "cpu" and model.gpu_only):
        return False
    target_device = torch.device(device)
    if loaded_device != target_device:
        return False
    compute_name, vae_name = _resolve_dtypes(
        kind, device, precision, model.quantized, cuda_bf16=cuda_bf16, flash=is_flash(model)
    )
    if loaded_compute_dtype is not None and loaded_compute_dtype != COMPUTE_DTYPES[compute_name]:
        return False
    if loaded_vae_dtype is not None and loaded_vae_dtype != COMPUTE_DTYPES[vae_name]:
        return False

    (empty_cache or empty_device_cache)(device)

    if free_memory is None:
        if kind == "cuda":
            from localsr.core.video_memory import cuda_effective_mem_get_info

            free_memory = int(cuda_effective_mem_get_info(_cuda_index(device))[0])
        elif kind == "mps":
            host_memory = read_host_memory(unified=True)
            if host_memory.pressure == "critical":
                return False
            free_memory = host_memory.free_ram
        else:
            free_memory = int(psutil.virtual_memory().available)

    resident = bundle_weights_bytes(model)
    sdpa_kind = _resolve_cuda_sdpa_kind(kind, device, compute_name, cuda_bf16=cuda_bf16)
    peak = bundle_peak_bytes(
        model,
        kind,
        compute_dtype=compute_name,
        sdpa_kind=sdpa_kind,
        device_index=target_device.index,
    )
    required_free = max(max(0, peak - resident), max(0, int(preprocess_peak_bytes)))
    if free_memory < required_free:
        return False

    if kind == "mps" and preprocess_peak_bytes > 0:
        if mps_cap_bytes is None and mps_usable():
            recommended: Callable[[], int] | None = getattr(
                torch.mps, "recommended_max_memory", None
            )
            if callable(recommended):
                mps_cap_bytes = int(int(recommended()) * mps_memory_fraction(safe_memory))
        if mps_cap_bytes is not None and resident + preprocess_peak_bytes > mps_cap_bytes:
            return False

    return True


def stream_host_need_bytes(*, quantized: bool) -> int:
    """Free host RAM required for a streamed CUDA/ROCm plan (pinned transformer blocks plus
    non-block peak and allocator margin). BF16 adds only the extra pinned block bytes over Q8."""
    from localsr.image_models.kandinsky_sr.lowmem import _MIB, _TRANSFORMER_MIB

    if quantized:
        return STREAM_Q8_HOST_RAM_BYTES
    extra_blocks = (_TRANSFORMER_MIB[False] - _TRANSFORMER_MIB[True]) * _MIB
    return STREAM_Q8_HOST_RAM_BYTES + int(extra_blocks)


def _ceil_tenths_gb(value: int) -> str:
    """Round memory needs UP to tenths of a GiB."""
    import math

    tenths = math.ceil(max(0, value) * 10 / GIB)
    return f"{tenths / 10:.1f}"


def _floor_tenths_gb(value: int) -> str:
    """Round available memory DOWN to tenths of a GiB."""
    import math

    tenths = math.floor(max(0, value) * 10 / GIB)
    return f"{tenths / 10:.1f}"


def _smallest_cuda_plan_need_bytes(
    model: CatalogPhotoModel,
    compute_dtype: object,
    sdpa_kind: str | None,
    *,
    device_index: int | None = None,
) -> int:
    from localsr.image_models.kandinsky_sr.lowmem import (
        _resident_need_bytes,
        plan_ladder,
        plan_need_bytes,
    )

    if is_flash(model):
        return _flash_resident_need(model, "cuda", compute_dtype, device_index=device_index)
    if resident_only(model):
        return _resident_need_bytes(
            *plan_ladder("cuda", quantized=True)[0],
            quantized=True,
            resident_peak_bytes=model.peak_vram_bytes,
            device_kind="cuda",
            compute_dtype=compute_dtype,
            sdpa_kind=sdpa_kind,
            device_index=device_index,
        )
    plan, activations = plan_ladder("cuda", quantized=model.quantized)[-1]
    return plan_need_bytes(
        plan,
        activations,
        quantized=model.quantized,
        device_kind="cuda",
        compute_dtype=compute_dtype,
        sdpa_kind=sdpa_kind,
        device_index=device_index,
    )


def admit(
    model: CatalogPhotoModel,
    device: str,
    precision: str,
    *,
    loaded_on: Any = None,
    total_ram: int | None = None,
    cuda_free: int | None = None,
    cuda_total: int | None = None,
    cuda_bf16: bool | None = None,
    ram_free: int | None = None,
    mps_free: Any = _UNSET,
    held_host: int = 0,
    output_shape: tuple[int, int] | None = None,
) -> Admission:
    """Admit a job for ``device`` from the memory ``model`` needs there.

    Apple GPUs share the Mac's memory: the Mac must have ``min_unified_memory_gb`` and enough
    live memory (min of Metal working set and available RAM) for at least the smallest plan.
    A CUDA or ROCm GPU needs ``min_vram_gb`` (when total VRAM is known), room for a plan in
    free VRAM, and host RAM for pinned blocks when the chosen plan streams (resident jobs do
    not pay the stream host-RAM charge), unless the engine already holds the model there
    (``loaded_on``): ``load`` then rechecks with the cached bundle's reusable bytes. The CPU
    needs the measured peak in RAM. Flash's need grows with the result: ``output_shape``
    (height, width) sizes it, and without one the smallest result is checked. Test kwargs
    replace hardware readings deterministically.
    """
    import psutil
    import torch

    from localsr.image_models.kandinsky_sr.engine import COMPUTE_DTYPES

    kind = device.split(":", 1)[0]
    if kind not in SUPPORTED_DEVICES:
        # A GPU-only size is refused on the CPU just below, so it is not pointed there.
        where = "" if model.gpu_only else " or on the CPU"
        raise KandinskyRefused(
            f"{shown_name(model)} runs on Apple, NVIDIA and AMD graphics{where}. "
            "Choose one of those devices, or another model."
        )
    if kind == "cpu" and model.gpu_only:
        raise KandinskyRefused(
            f"{shown_name(model)} is too slow on the CPU to run there: one 1024-pixel tile took "
            "minutes on a fast CPU. Choose an Apple, NVIDIA or AMD graphics device."
        )
    if unsupported_backend(model, kind):
        raise KandinskyRefused(_unsupported_backend_refusal(model))
    ram = int(psutil.virtual_memory().total) if total_ram is None else int(total_ram)
    resolved_dtypes: tuple[str, str] | None = None
    if kind == "mps":
        from localsr.core.edition import (
            LEGACY_APPLE_SILICON_MACOS_REASON,
            is_legacy_apple_silicon_macos,
        )

        if is_legacy_apple_silicon_macos():
            raise KandinskyRefused(LEGACY_APPLE_SILICON_MACOS_REASON)
        # A Mac sold as 16 GB reports 16 GiB.
        if ram < model.min_unified_memory_gb * GIB:
            raise KandinskyRefused(
                f"{shown_name(model)} needs a Mac with at least {model.min_unified_memory_gb} GB of "
                f"memory; this one has {ram / GIB:.0f} GB."
            )
        if loaded_on != torch.device(device):
            if mps_free is _UNSET:
                budget, reason = memory_reading(device)
            elif mps_free is None:
                budget, reason = None, "mps did not say how much memory is free"
            else:
                budget = int(mps_free)
                reason = f"{budget / GIB:.1f} GB free on mps"
            choose_memory_plan(model, device, budget, reason, output_shape=output_shape)
    elif kind == "cuda" and loaded_on != torch.device(device):
        total_vram: int | None = None if cuda_total is None else int(cuda_total)
        if cuda_free is None:
            from localsr.core.video_memory import cuda_effective_mem_get_info

            _release_cuda_cache(device)
            try:
                free_info, total_info = cuda_effective_mem_get_info(_cuda_index(device))
            except (AssertionError, AttributeError, RuntimeError) as error:
                budget = None
                reason = f"{device} did not say how much memory is free ({error})"
            else:
                budget = int(free_info)
                if total_vram is None:
                    total_vram = int(total_info)
                reason = f"{budget / GIB:.1f} GB free on {device}"
        else:
            budget = int(cuda_free)
            reason = f"{budget / GIB:.1f} GB free on {device}"
        if (
            total_vram is not None
            and total_vram > 0
            and model.min_vram_gb > 0
            and round(total_vram / GIB) < model.min_vram_gb
        ):
            raise KandinskyRefused(
                f"{shown_name(model)} needs {model.min_vram_gb} GB of GPU memory. "
                f"This card has {round(total_vram / GIB)} GB. {_small_card_advice(model)}"
            )
        available_host = (
            int(psutil.virtual_memory().available) + max(0, int(held_host))
            if ram_free is None
            else int(ram_free)
        )
        resolved_dtypes = _resolve_dtypes(
            kind, device, precision, model.quantized, cuda_bf16=cuda_bf16, flash=is_flash(model)
        )
        sdpa_kind = _resolve_cuda_sdpa_kind(kind, device, resolved_dtypes[0], cuda_bf16=cuda_bf16)
        smallest_need = _smallest_cuda_plan_need_bytes(
            model,
            resolved_dtypes[0],
            sdpa_kind,
            device_index=torch.device(device).index,
        )
        if total_vram is not None and total_vram > 0 and total_vram < smallest_need:
            raise KandinskyRefused(
                f"{shown_name(model)} needs {_ceil_tenths_gb(smallest_need)} GB of GPU memory. "
                f"This card has {round(total_vram / GIB)} GB. {_small_card_advice(model)}"
            )
        choose_memory_plan(
            model,
            device,
            budget,
            reason,
            host_free=available_host,
            compute_dtype=resolved_dtypes[0],
            sdpa_kind=sdpa_kind,
            output_shape=output_shape,
        )
    elif kind == "cpu" and ram < model.peak_memory_bytes + 2 * GIB:
        raise KandinskyRefused(
            f"{shown_name(model)} needs about {(model.peak_memory_bytes + 2 * GIB) / GIB:.0f} GB of "
            f"memory on the CPU; this computer has {ram / GIB:.0f} GB."
        )
    compute, vae = resolved_dtypes or _resolve_dtypes(
        kind, device, precision, model.quantized, cuda_bf16=cuda_bf16, flash=is_flash(model)
    )
    return Admission(
        device=torch.device(device),
        compute_dtype=COMPUTE_DTYPES[compute],
        vae_dtype=COMPUTE_DTYPES[vae],
        backend_id=f"kandinsky-{kind}",
    )


# Flash keeps the transformer resident. The 4B Q8 can stream its blocks and work in tiles
# on cards and Macs too small for Flash.
FLASH_SMALLER_ADVICE = "Choose a smaller scale or Kandinsky ImageSR 2.0 Q8, which works in tiles."
FLASH_SMALL_CARD_ADVICE = "Choose Kandinsky ImageSR 2.0 Q8, which works in tiles."


def _small_card_advice(model: CatalogPhotoModel) -> str:
    """What to choose instead on a card too small for ``model`` whatever the photo."""
    return FLASH_SMALL_CARD_ADVICE if is_flash(model) else "Use Faithful."


def _graphics_memory_refusal(
    model: CatalogPhotoModel, need: int, free: int, *, at_floor: bool = False
) -> str:
    if is_flash(model):
        advice = f". {FLASH_SMALL_CARD_ADVICE if at_floor else FLASH_SMALLER_ADVICE}"
    elif not model.quantized:
        advice = ", or choose the Q8 variant. Use Faithful."
    else:
        advice = ". Use Faithful."
    return (
        f"{shown_name(model)} needs about {need / GIB:.1f} GB of free graphics memory; "
        f"{free / GIB:.1f} GB is free on this GPU. Close other programs that use it" + advice
    )


def _mac_memory_refusal(model: CatalogPhotoModel, need: int, free: int) -> str:
    if is_flash(model):
        advice = FLASH_SMALLER_ADVICE
    else:
        alternative = "Kandinsky ImageSR 2.0 Q8 or Faithful" if not model.quantized else "Faithful"
        advice = f"Use {alternative}."
    return (
        f"{shown_name(model)} needs {_ceil_tenths_gb(need)} GB of free memory on this Mac. "
        f"{_floor_tenths_gb(free)} GB is free now. {advice}"
    )


def _host_memory_refusal(model: CatalogPhotoModel, need: int, free: int) -> str:
    return (
        f"{shown_name(model)} needs {_ceil_tenths_gb(need)} GB of free RAM. "
        f"{_floor_tenths_gb(free)} GB is free now. Use Faithful."
    )


def _unreadable_memory_refusal(model: CatalogPhotoModel, device: str, reason: str) -> str:
    return (
        f"{shown_name(model)} could not check free memory on {device} ({reason}). "
        "Try again or use Faithful."
    )


# ----- the memory plan ------------------------------------------------------------------------


@dataclass(frozen=True)
class MemoryChoice:
    """The memory plan (lowmem.LowMemoryPlan) a load uses, what it needs and why."""

    plan: Any
    need_bytes: int
    resident_need_bytes: int
    reason: str
    # No plan fit: the smallest runs anyway, and its VAE falls back to tiles if it must.
    short: bool = False

    def sentence(self, model: CatalogPhotoModel) -> str:
        """The job log's line."""
        resident = (
            ""
            if self.plan.is_resident or is_flash(model)
            else f"; resident needs about {self.resident_need_bytes / GIB:.1f} GB"
        )
        short = (
            "; no plan fits, so the smallest runs and its VAE may work in parts"
            if self.short
            else ""
        )
        return (
            f"{shown_name(model)} memory plan: {self.plan} (needs about "
            f"{self.need_bytes / GIB:.1f} GB; {self.reason}{resident}{short})."
        )


def memory_reading(device: str, *, held_bytes: int = 0) -> tuple[int | None, str]:
    """The memory a Kandinsky load may use on ``device`` and what that number is, or None
    when the backend cannot say. ``held_bytes`` (the loaded bundle's own tensors there) count
    as reusable without duplicate credit: they are what the plan decides about.

    CUDA and ROCm: the selected GPU's free memory once PyTorch's cache went back to the
    driver. Apple GPUs: the smaller of Metal's recommended working set (less what this process
    holds there plus reusable model bytes) and available unified RAM (with reusable model bytes
    credited once). The CPU: the available RAM.
    """
    import psutil
    import torch

    from localsr.core.hardware import mps_usable

    kind = device.split(":", 1)[0]
    empty_device_cache(device)
    reusable = max(0, int(held_bytes))
    try:
        if kind == "cuda":
            from localsr.core.video_memory import cuda_effective_mem_get_info

            free = max(0, int(cuda_effective_mem_get_info(_cuda_index(device))[0]) + reusable)
            where = f"free on {device}"
        elif kind == "mps":
            if not mps_usable():
                return None, "mps is not usable on this Mac"
            recommended = int(torch.mps.recommended_max_memory())
            allocated = int(torch.mps.driver_allocated_memory())
            # Credit reusable bytes only up to what Metal actually holds (no duplicate credit).
            reusable_metal = min(reusable, max(0, allocated))
            metal_free = max(0, recommended - allocated + reusable_metal)
            vm = psutil.virtual_memory()
            available = int(vm.available)
            total = int(vm.total)
            # Unified RAM: the cached model's Metal buffers are already deducted from vm.available;
            # credit them once, bounded by currently used RAM.
            reusable_ram = (
                min(reusable_metal, max(0, total - available)) if total > 0 else reusable_metal
            )
            ram_free = max(0, available + reusable_ram)
            if ram_free < metal_free:
                free = ram_free
                where = "of RAM available"
            else:
                free = metal_free
                where = "of the GPU's working set free on mps"
        else:
            free = max(0, int(psutil.virtual_memory().available) + reusable)
            where = "of RAM available"
    except (AssertionError, AttributeError, RuntimeError) as error:
        return None, f"{device} did not say how much memory is free ({error})"
    return free, f"{free / GIB:.1f} GB {where}"


def held_device_bytes(pipeline: Any, device: Any) -> int:
    """Bytes of ``pipeline``'s tensors on ``device`` (a streamed bundle's host blocks are
    plain attributes, not counted)."""
    held: dict[int, int] = {}
    for tensor in list(pipeline.parameters()) + list(pipeline.buffers()):
        where = tensor.device
        if where.type == device.type and device.index in (None, where.index):
            held[id(tensor)] = tensor.numel() * tensor.element_size()
    return sum(held.values())


def held_host_bytes(pipeline: Any) -> int:
    """Pinned host block bytes held by a cached streamed pipeline (reusable by the next
    job's plan). Memory-mapped MPS views are not pinned and are not credited here."""
    from localsr.image_models.kandinsky_sr.lowmem import StreamedBlocks

    held: dict[int, int] = {}
    modules = getattr(pipeline, "modules", None)
    if not callable(modules):
        return 0
    for module in modules():
        if not isinstance(module, StreamedBlocks):
            continue
        for block in getattr(module, "_host", ()):
            for tensor in block.values():
                is_pinned = getattr(tensor, "is_pinned", None)
                if callable(is_pinned) and is_pinned():
                    held[id(tensor)] = tensor.numel() * tensor.element_size()
    return sum(held.values())


def _resident_peak(model: CatalogPhotoModel, kind: str) -> int | None:
    """The catalog's measured peak where it bounds what ``memory_reading`` reads: a CUDA or
    ROCm GPU's memory, the CPU's RAM. On Apple GPUs ``peak_memory_bytes`` is the Mac's whole
    footprint, not the Metal working set: lowmem.py's Metal measurement decides there."""
    if kind == "cuda":
        return model.peak_vram_bytes
    if kind == "cpu":
        return model.peak_memory_bytes
    return None


def _choose_plan(
    model: CatalogPhotoModel,
    budget: int,
    kind: str,
    *,
    peak: int | None,
    compute_dtype: object,
    sdpa_kind: str | None,
    device_index: int | None = None,
):
    """lowmem.choose_plan over the device's ladder, or the resident plan alone for a bundle
    that has no other plans (``resident_only``): ``(plan or None, need)``."""
    from localsr.image_models.kandinsky_sr.lowmem import (
        _resident_need_bytes,
        choose_plan,
        plan_ladder,
    )

    if not resident_only(model):
        return choose_plan(
            budget,
            quantized=model.quantized,
            resident_peak_bytes=peak,
            device_kind=kind,
            compute_dtype=compute_dtype,
            sdpa_kind=sdpa_kind,
            device_index=device_index,
        )
    plan, activations = plan_ladder(kind, quantized=True)[0]
    need = _resident_need_bytes(
        plan,
        activations,
        quantized=True,
        resident_peak_bytes=peak,
        device_kind=kind,
        compute_dtype=compute_dtype,
        sdpa_kind=sdpa_kind,
        device_index=device_index,
    )
    return (plan if budget >= need else None), need


def flash_output_pixels(output_shape: tuple[int, int] | None) -> int:
    """Pixels of Flash's padded result for ``output_shape`` (height, width); without a shape,
    the smallest picture the release pads to (flash.MIN_SIDE square)."""
    from localsr.image_models.kandinsky_sr.flash import plan_flash

    if output_shape is None:
        height = width = 1
    else:
        height, width = max(1, int(output_shape[0])), max(1, int(output_shape[1]))
    plan = plan_flash(height, width, 1)
    return plan.padded_height * plan.padded_width


def _flash_resident_need(
    model: CatalogPhotoModel,
    kind: str,
    compute_dtype: object,
    output_shape: tuple[int, int] | None = None,
    *,
    device_index: int | None = None,
) -> int:
    """Memory a Flash job needs on ``kind`` for a result of ``output_shape`` (height, width):
    Flash holds the whole photo as one latent, so unlike the 4B's fixed tiles its working set
    grows with the result. Without a shape, the need of the smallest result (the floor)."""
    return _flash_plan(kind, compute_dtype, output_shape, device_index=device_index)[1]


def _flash_plan(
    kind: str,
    compute_dtype: object,
    output_shape: tuple[int, int] | None,
    *,
    device_index: int | None = None,
):
    """Choose the VAE patch size and charge the larger of the VAE and transformer peaks."""
    from localsr.core.cuda_precision import normalize_compute_dtype
    from localsr.image_models.kandinsky_sr.lowmem import (
        LowMemoryPlan,
        _parse_cuda_device,
        _rocm_im2col_active,
    )

    kind, device_index = _parse_cuda_device(kind, device_index)
    im2col = _rocm_im2col_active(kind, device_index)
    plan = LowMemoryPlan(vae_tile=512 if im2col else None)
    pixels = flash_output_pixels(output_shape)
    fixed = FLASH_FIXED_BYTES
    dtype = normalize_compute_dtype(compute_dtype)
    # On ROCm with GEMM, FP16 uses an FP32 encoder and can retry the whole photo in FP32.
    if kind == "cuda" and (dtype == "fp32" or (im2col and dtype == "fp16")):
        fixed *= 2
    # The transformer's per-pixel working set or, for a small result, its one VAE pass.
    need = fixed + max(FLASH_BYTES_PER_OUTPUT_PIXEL * pixels, FLASH_VAE_PASS_BYTES)
    need += FLASH_MARGIN_BYTES
    if im2col:
        need = max(need, FLASH_ROCM_IM2COL_FLOOR + fixed - FLASH_FIXED_BYTES)
    if kind == "mps":
        # The Mac's memory also holds what the CPU side keeps of the whole result.
        need += FLASH_MAC_HOST_BYTES_PER_PIXEL * pixels
    return plan, need


def choose_memory_plan(
    model: CatalogPhotoModel,
    device: str,
    budget: int | None,
    reason: str,
    *,
    host_free: int | None = None,
    compute_dtype: object = "bf16",
    sdpa_kind: str | None = None,
    output_shape: tuple[int, int] | None = None,
) -> MemoryChoice:
    """The first plan of the device's ladder (lowmem.py) that fits ``budget`` bytes and, for
    streamed CUDA/ROCm plans, host RAM. Refuses when telemetry is unavailable (``budget is None``)
    or when no plan fits (no forced smallest plan and no missing-reading resident assumption).
    ``output_shape`` (height, width of the result) sizes Flash's need, which grows with it."""
    import psutil

    from localsr.image_models.kandinsky_sr.lowmem import (
        _parse_cuda_device,
        _resident_need_bytes,
        plan_ladder,
        plan_need_bytes,
    )

    kind, device_index = _parse_cuda_device(device)
    if is_flash(model):
        plan, need = _flash_plan(kind, compute_dtype, output_shape, device_index=device_index)
        if budget is None:
            raise KandinskyRefused(_unreadable_memory_refusal(model, device, reason))
        if budget < need:
            if kind == "cuda" and plan.vae_tile:
                floor = _flash_resident_need(model, kind, compute_dtype, device_index=device_index)
                raise KandinskyRefused(
                    _graphics_memory_refusal(model, need, budget, at_floor=need == floor)
                )
            refusal = {
                "cuda": _graphics_memory_refusal,
                "mps": _mac_memory_refusal,
                "cpu": _host_memory_refusal,
            }[kind]
            raise KandinskyRefused(refusal(model, need, budget))
        return MemoryChoice(plan, need, need, reason)
    peak = _resident_peak(model, kind)
    ladder = plan_ladder(kind, quantized=model.quantized)
    resident_need = _resident_need_bytes(
        *ladder[0],
        quantized=model.quantized,
        resident_peak_bytes=peak,
        device_kind=kind,
        compute_dtype=compute_dtype,
        sdpa_kind=sdpa_kind,
        device_index=device_index,
    )
    if budget is None:
        raise KandinskyRefused(_unreadable_memory_refusal(model, device, reason))
    if kind == "cuda" and model.quantized and not resident_only(model):
        from localsr.core.cuda_tuning import select_cuda_imagesr_prefer_stream_q8

        available_host = (
            int(psutil.virtual_memory().available) if host_free is None else int(host_free)
        )
        if select_cuda_imagesr_prefer_stream_q8(
            device, quantized=True, free_host_bytes=available_host
        ):
            for candidate, activations in ladder:
                if (
                    candidate.stream_blocks
                    and candidate.direct_q8
                    and candidate.vae_band_rows is None
                ):
                    stream_need = plan_need_bytes(
                        candidate,
                        activations,
                        quantized=True,
                        device_kind=kind,
                        compute_dtype=compute_dtype,
                        sdpa_kind=sdpa_kind,
                        device_index=device_index,
                    )
                    if budget >= stream_need and available_host >= stream_host_need_bytes(
                        quantized=True
                    ):
                        return MemoryChoice(candidate, stream_need, resident_need, reason)
                    break
    plan, need = _choose_plan(
        model,
        budget,
        kind,
        peak=peak,
        compute_dtype=compute_dtype,
        sdpa_kind=sdpa_kind,
        device_index=device_index,
    )
    if plan is None:
        if kind == "cuda":
            raise KandinskyRefused(_graphics_memory_refusal(model, need, budget))
        if kind == "mps":
            raise KandinskyRefused(_mac_memory_refusal(model, need, budget))
        raise KandinskyRefused(_host_memory_refusal(model, need, budget))
    if kind == "cuda" and plan.stream_blocks:
        host_need = stream_host_need_bytes(quantized=model.quantized)
        available_host = (
            int(psutil.virtual_memory().available) if host_free is None else int(host_free)
        )
        if available_host < host_need:
            raise KandinskyRefused(_host_memory_refusal(model, host_need, available_host))
    return MemoryChoice(plan, need, resident_need, reason)


def _cached_photo_held(engine: Any, model: CatalogPhotoModel, device: str) -> tuple[int, int]:
    """(device_bytes, host_bytes) held by ``engine`` on ``device`` that ``model`` can reuse."""
    if engine is None:
        return 0, 0
    loaded_entry = getattr(engine, "loaded_entry", None)
    if not callable(loaded_entry):
        return 0, 0
    import torch

    target = torch.device(device)
    try:
        resolved_dir = str(_store().bundle_dir_for(model).resolve())
    except OSError:
        resolved_dir = ""
    if model.engine_kind == "steppe" and resolved_dir:
        key = f"{resolved_dir}:{model.model_id}"
    else:
        key = resolved_dir
    cached = loaded_entry(key) if key else None
    if cached is None:
        loaded_models = getattr(engine, "_loaded_models", None)
        backend_ids = getattr(engine, "_loaded_backend_ids", None)
        if isinstance(loaded_models, dict) and isinstance(backend_ids, dict):
            for entry_key, entry in loaded_models.items():
                if not str(backend_ids.get(entry_key, "")).startswith("seedvr2-"):
                    continue
                if entry[1] != target:
                    continue
                held_fn = getattr(entry[0], "held_bytes", None)
                if callable(held_fn):
                    from localsr.core import seedvr2_photo

                    return int(held_fn(device, seedvr2_photo.backend_for(device))), 0
        return 0, 0
    if cached[1] != target:
        return 0, 0
    pipeline = cached[0]
    held_fn = getattr(pipeline, "held_bytes", None)
    if callable(held_fn):
        from localsr.core import seedvr2_photo

        return int(held_fn(device, seedvr2_photo.backend_for(device))), 0
    dev_bytes = held_device_bytes(pipeline, target)
    if model.engine_kind == "vosr":
        host_bytes = held_device_bytes(pipeline, torch.device("cpu")) + int(
            getattr(pipeline, "host_block_bytes", 0)
        )
    elif model.engine_kind == "steppe":
        host_bytes = held_device_bytes(pipeline, torch.device("cpu"))
    else:
        host_bytes = held_host_bytes(pipeline)
    return dev_bytes, host_bytes


def _preview_entry(
    model_id: str,
    *,
    admitted: bool,
    execution_unit: str = "",
    plan: str = "",
    runs_in_parts: bool = False,
    uses_host_ram: bool = False,
    may_change_seams: bool = False,
    reason_code: str = "",
    pool: str = "",
    required_bytes: int = 0,
    available_bytes: int = 0,
    host_required_bytes: int = 0,
    host_available_bytes: int = 0,
) -> dict[str, Any]:
    return {
        "model_id": model_id,
        "admitted": admitted,
        "execution_unit": execution_unit,
        "plan": plan,
        "runs_in_parts": runs_in_parts,
        "uses_host_ram": uses_host_ram,
        "may_change_seams": may_change_seams,
        "reason_code": reason_code,
        "pool": pool,
        "required_bytes": int(required_bytes),
        "available_bytes": int(available_bytes),
        "host_required_bytes": int(host_required_bytes),
        "host_available_bytes": int(host_available_bytes),
    }


def _vosr_host_need_bytes(vosr_sr: Any, kind: str, output_shape: tuple[int, int]) -> int:
    pixels = max(1, int(output_shape[0])) * max(1, int(output_shape[1]))
    if kind == "mps":
        return int(vosr_sr.MPS_OFFLOAD_RAM) + 80 * pixels
    return int(vosr_sr.OFFLOAD_RAM) + 80 * max(0, pixels - int(vosr_sr.ACCOUNTED_PIXELS))


def _preview_vosr_model(
    model: CatalogPhotoModel,
    device: str,
    kind: str,
    *,
    budget: int,
    host_free: int,
    total_ram: int,
    output_shape: tuple[int, int],
) -> dict[str, Any]:
    from localsr.core import vosr_sr

    resolved_backend = vosr_sr.backend_for(device)
    host_need = _vosr_host_need_bytes(vosr_sr, kind, output_shape)
    try:
        plan = vosr_sr.choose_plan(
            device,
            budget,
            host_free,
            total_ram=total_ram,
            min_unified_memory_gb=model.min_unified_memory_gb,
            output_shape=output_shape,
            backend=resolved_backend,
        )
    except vosr_sr.VosrRefused:
        ladder = vosr_sr.plan_ladder(output_shape=output_shape, backend=resolved_backend)
        min_need = min(item.need_bytes for item in ladder)
        if kind == "mps":
            min_need = vosr_sr.minimum_unified_need(ladder, host_need)
            available = min(budget, host_free)
            return _preview_entry(
                model.model_id,
                admitted=False,
                execution_unit=kind,
                reason_code="busy_mac",
                pool="unified",
                required_bytes=min_need,
                available_bytes=available,
                host_required_bytes=min_need,
                host_available_bytes=host_free,
            )
        if budget < min_need:
            return _preview_entry(
                model.model_id,
                admitted=False,
                execution_unit=kind,
                reason_code="busy_gpu",
                pool="gpu",
                required_bytes=min_need,
                available_bytes=budget,
                host_available_bytes=host_free,
            )
        return _preview_entry(
            model.model_id,
            admitted=False,
            execution_unit=kind,
            reason_code="host_shortage",
            pool="host",
            required_bytes=host_need,
            available_bytes=host_free,
            host_required_bytes=host_need,
            host_available_bytes=host_free,
        )
    uses_host_ram = bool(kind == "cuda" and plan.offload)
    runs_in_parts = bool(plan.stream_blocks or plan.offload or plan.stage_from_disk)
    may_change_seams = bool(
        not plan.lossless or (plan.vae_tile and plan.vae_tile < vosr_sr.DEFAULT_VAE_TILE)
    )
    return _preview_entry(
        model.model_id,
        admitted=True,
        execution_unit=kind,
        plan=plan.name,
        runs_in_parts=runs_in_parts,
        uses_host_ram=uses_host_ram,
        may_change_seams=may_change_seams,
        required_bytes=plan.need_bytes,
        available_bytes=min(budget, host_free) if kind == "mps" else budget,
        host_required_bytes=plan.need_bytes
        if plan.stage_from_disk
        else (host_need if plan.offload else 0),
        host_available_bytes=host_free,
    )


def _preview_steppe_model(
    model: CatalogPhotoModel,
    device: str,
    kind: str,
    *,
    budget: int,
    host_free: int,
    total_ram: int,
    total_vram: int | None,
    output_shape: tuple[int, int],
) -> dict[str, Any]:
    from localsr.core import steppe_sr

    resolved_backend = steppe_sr.backend_for(device)
    host_need = steppe_sr.host_need_bytes(kind, output_shape)
    resident_host_need = steppe_sr.resident_host_need_bytes(kind, output_shape)
    try:
        plan = steppe_sr.choose_plan(
            device,
            budget,
            host_free,
            model_id=model.model_id,
            total_ram=total_ram,
            total_vram=total_vram,
            min_unified_memory_gb=model.min_unified_memory_gb,
            min_vram_gb=model.min_vram_gb,
            output_shape=output_shape,
            backend=resolved_backend,
        )
    except steppe_sr.SteppeRefused:
        ladder = steppe_sr.plan_ladder(
            model.model_id, output_shape=output_shape, backend=resolved_backend
        )
        min_need = min(item.need_bytes for item in ladder)
        if kind == "mps":
            min_need = steppe_sr.minimum_unified_need(ladder, host_need)
            available = min(budget, host_free)
            return _preview_entry(
                model.model_id,
                admitted=False,
                execution_unit=kind,
                reason_code="busy_mac",
                pool="unified",
                required_bytes=min_need,
                available_bytes=available,
                host_required_bytes=min_need,
                host_available_bytes=host_free,
            )
        if budget < min_need:
            return _preview_entry(
                model.model_id,
                admitted=False,
                execution_unit=kind,
                reason_code="busy_gpu",
                pool="gpu",
                required_bytes=min_need,
                available_bytes=budget,
                host_available_bytes=host_free,
            )
        fitting_gpu = [item for item in ladder if item.need_bytes <= budget]
        needed_ram = (
            min(host_need if item.offload else resident_host_need for item in fitting_gpu)
            if fitting_gpu
            else host_need
        )
        return _preview_entry(
            model.model_id,
            admitted=False,
            execution_unit=kind,
            reason_code="host_shortage",
            pool="host",
            required_bytes=needed_ram,
            available_bytes=host_free,
            host_required_bytes=needed_ram,
            host_available_bytes=host_free,
        )
    oversized = max(int(output_shape[0]), int(output_shape[1])) > 4096
    plan_host_need = host_need if plan.offload else resident_host_need
    uses_host_ram = bool(kind == "cuda" and plan_host_need > 0)
    runs_in_parts = bool(plan.offload or oversized)
    may_change_seams = bool(oversized)
    return _preview_entry(
        model.model_id,
        admitted=True,
        execution_unit=kind,
        plan=plan.name,
        runs_in_parts=runs_in_parts,
        uses_host_ram=uses_host_ram,
        may_change_seams=may_change_seams,
        required_bytes=plan.need_bytes,
        available_bytes=min(budget, host_free) if kind == "mps" else budget,
        host_required_bytes=plan_host_need,
        host_available_bytes=host_free,
    )


def preview_photo_plans(
    device: str,
    *,
    precision: str = "auto",
    output_shape: tuple[int, int] = (4096, 4096),
    model_ids: tuple[str, ...] | list[str] | None = None,
    engine: Any = None,
    busy_job: bool = False,
    total_ram: int | None = None,
    ram_free: int | None = None,
    device_total: int | None = None,
    device_free: Any = _UNSET,
) -> list[dict[str, Any]]:
    """Weight-free admission preview for photo generative bundles using the exact planners
    the worker invokes at load. Returns one verdict dict per available catalog photo bundle."""
    import psutil

    from localsr.core import seedvr2_photo, steppe_sr, vosr_sr
    from localsr.core.model_catalog import PHOTO_MODEL_CATALOG
    from localsr.core.video_memory import cuda_effective_mem_get_info
    from localsr.image_models.kandinsky_sr.lowmem import _parse_cuda_device

    kind, device_index = _parse_cuda_device(device)
    vm = None if (total_ram is not None and ram_free is not None) else psutil.virtual_memory()
    resolved_total_ram = int(vm.total) if total_ram is None else int(total_ram)
    resolved_ram_free = int(vm.available) if ram_free is None else int(ram_free)

    resolved_device_total: int | None = None if device_total is None else int(device_total)
    if resolved_device_total is None and kind == "cuda" and not busy_job:
        try:
            import torch

            if torch.cuda.is_available():
                resolved_device_total = int(cuda_effective_mem_get_info(_cuda_index(device))[1])
        except (AssertionError, AttributeError, RuntimeError):
            resolved_device_total = None

    wanted = set(model_ids) if model_ids is not None else None
    candidates = [
        model
        for model in PHOTO_MODEL_CATALOG
        if model.availability != "coming_soon" and (wanted is None or model.model_id in wanted)
    ]

    results: list[dict[str, Any]] = []
    cached_reading: dict[int, tuple[int | None, str]] = {}

    for model in candidates:
        is_vosr = model.engine_kind == "vosr"
        is_steppe = model.engine_kind == steppe_sr.ENGINE_KIND
        is_recover = model.engine_kind == seedvr2_photo.ENGINE_KIND
        # VOSR, Steppe and Recover plan with their own gates, not Kandinsky's plan ladder.
        own_gate = is_vosr or is_steppe or is_recover
        issue = (
            vosr_sr.runtime_issue()
            if is_vosr
            else steppe_sr.runtime_issue()
            if is_steppe
            else seedvr2_photo.runtime_issue()
            if is_recover
            else runtime_issue()
        )
        if issue is not None:
            results.append(
                _preview_entry(model.model_id, admitted=False, reason_code="runtime_unavailable")
            )
            continue
        if kind == "cpu" and model.gpu_only:
            results.append(
                _preview_entry(model.model_id, admitted=False, reason_code="unsupported_cpu")
            )
            continue
        if unsupported_backend(model, kind):
            results.append(
                _preview_entry(model.model_id, admitted=False, reason_code="unsupported_backend")
            )
            continue
        if kind not in ("cuda", "mps") and (own_gate or kind not in SUPPORTED_DEVICES):
            results.append(
                _preview_entry(model.model_id, admitted=False, reason_code="unsupported_device")
            )
            continue
        compute_name = ""
        sdpa_kind: str | None = None
        if not own_gate:
            if kind == "cuda":
                import torch

                if torch.cuda.is_available():
                    compute_name, _ = _resolve_dtypes(
                        kind, device, precision, model.quantized, flash=is_flash(model)
                    )
                else:
                    compute_name, _ = _dtypes(kind, precision, model.quantized)
            else:
                compute_name, _ = _dtypes(kind, precision, model.quantized)
            sdpa_kind = _resolve_cuda_sdpa_kind(kind, device, compute_name)
        if kind == "mps":
            installed_mac_gb = round(resolved_total_ram / GIB) if resolved_total_ram > 0 else 0
            if installed_mac_gb > 0 and installed_mac_gb < model.min_unified_memory_gb:
                results.append(
                    _preview_entry(
                        model.model_id,
                        admitted=False,
                        execution_unit=kind,
                        reason_code="installed_mac_too_small",
                        pool="unified",
                        required_bytes=model.min_unified_memory_gb * GIB,
                        available_bytes=resolved_total_ram,
                    )
                )
                continue
        elif kind == "cuda" and resolved_device_total is not None and resolved_device_total > 0:
            installed_gpu_gb = round(resolved_device_total / GIB)
            if model.min_vram_gb > 0 and installed_gpu_gb < model.min_vram_gb:
                results.append(
                    _preview_entry(
                        model.model_id,
                        admitted=False,
                        execution_unit=kind,
                        reason_code="installed_gpu_too_small",
                        pool="gpu",
                        required_bytes=model.min_vram_gb * GIB,
                        available_bytes=resolved_device_total,
                    )
                )
                continue
            if not own_gate:
                smallest_need = _smallest_cuda_plan_need_bytes(
                    model, compute_name, sdpa_kind, device_index=device_index
                )
                if resolved_device_total < smallest_need:
                    results.append(
                        _preview_entry(
                            model.model_id,
                            admitted=False,
                            execution_unit=kind,
                            reason_code="installed_gpu_too_small",
                            pool="gpu",
                            required_bytes=smallest_need,
                            available_bytes=resolved_device_total,
                        )
                    )
                    continue
        if busy_job:
            results.append(
                _preview_entry(
                    model.model_id,
                    admitted=True,
                    execution_unit=kind,
                    reason_code="device_busy_job",
                )
            )
            continue

        held_dev, held_host = _cached_photo_held(engine, model, device)
        host_free_now = max(0, resolved_ram_free + held_host)
        if device_free is _UNSET:
            if held_dev not in cached_reading:
                cached_reading[held_dev] = memory_reading(device, held_bytes=held_dev)
            budget, _ = cached_reading[held_dev]
        elif device_free is None:
            budget = None
        else:
            budget = max(0, int(device_free) + held_dev)
            if kind == "mps":
                budget = min(budget, host_free_now)

        if budget is None:
            results.append(
                _preview_entry(
                    model.model_id,
                    admitted=False,
                    execution_unit=kind,
                    reason_code="telemetry_unavailable",
                )
            )
            continue

        if is_recover:
            if kind == "mps" and device_free is _UNSET and ram_free is None:
                # A live reading: the same figure the job's gate reads (seedvr2_photo).
                total_mps, free_mps = seedvr2_photo.device_memory(device)
                budget = (
                    min(total_mps, free_mps + held_dev) if total_mps > 0 else free_mps + held_dev
                )
            results.append(
                seedvr2_photo.preview_entry(
                    model,
                    device,
                    budget=budget,
                    total_bytes=resolved_total_ram if kind == "mps" else resolved_device_total or 0,
                    output_shape=output_shape,
                    entry=_preview_entry,
                )
            )
            continue
        if is_vosr:
            results.append(
                _preview_vosr_model(
                    model,
                    device,
                    kind,
                    budget=budget,
                    host_free=host_free_now,
                    total_ram=resolved_total_ram,
                    output_shape=output_shape,
                )
            )
            continue
        if is_steppe:
            results.append(
                _preview_steppe_model(
                    model,
                    device,
                    kind,
                    budget=budget,
                    host_free=host_free_now,
                    total_ram=resolved_total_ram,
                    total_vram=resolved_device_total,
                    output_shape=output_shape,
                )
            )
            continue

        if is_flash(model):
            plan, need = _flash_plan(kind, compute_name, output_shape, device_index=device_index)
            if budget < need:
                plan = None
        else:
            peak = _resident_peak(model, kind)
            plan, need = _choose_plan(
                model,
                budget,
                kind,
                peak=peak,
                compute_dtype=compute_name,
                sdpa_kind=sdpa_kind,
                device_index=device_index,
            )
        if plan is None:
            reason_code = (
                "busy_gpu" if kind == "cuda" else "busy_mac" if kind == "mps" else "host_shortage"
            )
            pool = "gpu" if kind == "cuda" else "unified" if kind == "mps" else "host"
            results.append(
                _preview_entry(
                    model.model_id,
                    admitted=False,
                    execution_unit=kind,
                    reason_code=reason_code,
                    pool=pool,
                    required_bytes=need,
                    available_bytes=budget,
                    host_available_bytes=host_free_now,
                )
            )
            continue
        if kind == "cuda" and plan.stream_blocks:
            host_need = stream_host_need_bytes(quantized=model.quantized)
            if host_free_now < host_need:
                results.append(
                    _preview_entry(
                        model.model_id,
                        admitted=False,
                        execution_unit=kind,
                        reason_code="host_shortage",
                        pool="host",
                        required_bytes=host_need,
                        available_bytes=host_free_now,
                        host_required_bytes=host_need,
                        host_available_bytes=host_free_now,
                    )
                )
                continue
        use_mlx = compute_name == "bf16" and _use_mlx(model, device, budget)
        uses_host_ram = bool(kind == "cuda" and plan.stream_blocks)
        vae_tiles = plan.vae_tile and (not is_flash(model) or max(output_shape) > plan.vae_tile)
        runs_in_parts = bool(
            (plan.stream_blocks or (is_flash(model) and vae_tiles)) and not use_mlx
        )
        may_change_seams = bool(
            (plan.vae_band_rows or plan.vae_decode_band_rows or vae_tiles) and not use_mlx
        )
        host_req = stream_host_need_bytes(quantized=model.quantized) if uses_host_ram else 0
        results.append(
            _preview_entry(
                model.model_id,
                admitted=True,
                execution_unit="mlx" if use_mlx else kind,
                plan="mlx" if use_mlx else str(plan),
                runs_in_parts=runs_in_parts,
                uses_host_ram=uses_host_ram,
                may_change_seams=may_change_seams,
                required_bytes=need,
                available_bytes=budget,
                host_required_bytes=host_req,
                host_available_bytes=host_free_now,
            )
        )
    return results


def _store() -> ModelStore:
    root = str(default_model_directory())
    with _stores_lock:
        store = _stores.get(root)
        if store is None:
            store = _stores[root] = ModelStore(root)
        return store


def _bounded(name: str, limit: float, work, cancel_event, status):
    try:
        return bounded_preparation(
            name,
            limit,
            work,
            fallback="the job stops",
            slot="kandinsky-bundle",
            cancel_event=cancel_event,
            status=status,
        )
    except PreparationTimeout as error:
        raise RuntimeError(
            f"{error}. LocalSR stopped the job; check that the drive holding the models "
            "is connected, then try again."
        ) from error


def fast_preview_decoder(pipeline, directory: Path, cancel_event: threading.Event | None):
    """Load the optional decoder for a preview, from a separately verified cache file."""
    from localsr.core.model_catalog import KANDINSKY_TAEF1, ModelDownloadCancelled, download_model
    from localsr.image_models.kandinsky_sr.engine import load_taef1

    store = ModelStore(directory.parent)
    path = store.path_for(KANDINSKY_TAEF1)
    with _taef1_download_lock:
        if not store.is_installed(KANDINSKY_TAEF1):
            try:
                download_model(
                    KANDINSKY_TAEF1, path, cancel_event=cancel_event, max_seconds=CHECK_SECONDS
                )
            except ModelDownloadCancelled as error:
                raise InterruptedError("Cancelled downloading TAEF1.") from error
        if not store.is_installed(KANDINSKY_TAEF1):
            raise ValueError("TAEF1 failed verification.")
    return load_taef1(path, pipeline.device, pipeline.vae_dtype)


def verify_bundle(
    model: CatalogPhotoModel,
    supplied: str,
    *,
    cancel_event: threading.Event | None = None,
    status: Callable[[str], None] | None = None,
    store: ModelStore | None = None,
) -> Path:
    """The bundle directory, after it matched the catalog's place and SHA-256 digests."""
    store = store or _store()
    try:
        directory = Path(supplied).resolve(strict=True)
        expected = store.bundle_dir_for(model).resolve(strict=True)
    except OSError as error:
        raise FileNotFoundError(
            f"{shown_name(model)} is not installed. Download it in the model library."
        ) from error
    if directory != expected:
        raise ValueError(f"The {shown_name(model)} path does not match the trusted catalog.")
    if not _bounded(
        f"Checking the {shown_name(model)} files",
        CHECK_SECONDS,
        lambda: store.is_bundle_installed(model),
        cancel_event,
        status,
    ):
        raise ValueError(
            f"{shown_name(model)} failed its catalog SHA-256 check. LocalSR refused to load it; "
            "remove it in the model library and download it again."
        )
    return directory


def bundle_files(model: CatalogPhotoModel, directory: Path) -> tuple[Path, Path]:
    """(transformer, VAE) paths of a verified bundle."""
    roles = {file.role: directory / file.filename for file in model.files}
    return roles["transformer"], roles["vae"]


def _apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def _mlx_available() -> bool:
    from localsr.core.mlx_runtime import is_mlx_available

    if not is_mlx_available(probe=True):
        return False
    try:
        from mlx import core as mx

        return mx.is_available(mx.gpu)
    except (ImportError, OSError, RuntimeError):
        return False


def _use_mlx(model: CatalogPhotoModel, device: str, budget: int | None) -> bool:
    return (
        device == "mps"
        and model.quantized
        and budget is not None
        and budget >= MLX_MIN_BYTES
        and os.getenv("LOCALSR_KANDINSKY_MLX", "1") == "1"
        and _apple_silicon()
        and _mlx_available()
    )


def next_oom_step_down_plan(
    model: CatalogPhotoModel,
    current_plan: Any,
    admission: Admission,
    *,
    host_free: int | None = None,
    cancel_event: threading.Event | None = None,
) -> Any | None:
    """Next lighter CUDA memory plan after an OOM on ``current_plan``, or ``None`` if unavailable."""
    if admission.device.type != "cuda" or resident_only(model) or is_flash(model):
        return None
    if cancel_event is not None and cancel_event.is_set():
        return None
    from localsr.image_models.kandinsky_sr.lowmem import LowMemoryPlan, next_smaller_plan

    active = LowMemoryPlan() if current_plan is None else current_plan
    candidate = next_smaller_plan(active, device_kind="cuda", quantized=model.quantized)
    if candidate is None:
        return None
    if candidate.stream_blocks:
        import psutil

        available_host = (
            int(psutil.virtual_memory().available) if host_free is None else int(host_free)
        )
        if available_host < stream_host_need_bytes(quantized=model.quantized):
            return None
    return candidate


def format_step_down_note(model: CatalogPhotoModel, step_downs: list[dict[str, str]]) -> str:
    """Job note summarising a CUDA OOM plan step-down chain."""
    chain = [str(step_downs[0].get("from_plan", ""))]
    chain.extend(str(entry.get("to_plan", "")) for entry in step_downs)
    return (
        f"{shown_name(model)} stepped down its memory plan ({' -> '.join(chain)}) "
        "to fit available graphics memory."
    )


def _choice_for_plan(
    model: CatalogPhotoModel,
    device: str,
    plan: Any,
    reason: str,
    *,
    compute_dtype: object,
    sdpa_kind: str | None,
) -> MemoryChoice:
    from localsr.image_models.kandinsky_sr.lowmem import (
        _parse_cuda_device,
        _resident_need_bytes,
        plan_ladder,
        plan_need_bytes,
    )

    kind, device_index = _parse_cuda_device(device)
    peak = _resident_peak(model, kind)
    ladder = plan_ladder(kind, quantized=model.quantized)
    resident_need = _resident_need_bytes(
        *ladder[0],
        quantized=model.quantized,
        resident_peak_bytes=peak,
        device_kind=kind,
        compute_dtype=compute_dtype,
        sdpa_kind=sdpa_kind,
        device_index=device_index,
    )
    if plan.is_resident:
        return MemoryChoice(plan, resident_need, resident_need, reason)
    activations = next((act for entry, act in ladder if entry == plan), "small")
    need = plan_need_bytes(
        plan,
        activations,
        quantized=model.quantized,
        device_kind=kind,
        compute_dtype=compute_dtype,
        sdpa_kind=sdpa_kind,
        device_index=device_index,
    )
    return MemoryChoice(plan, need, resident_need, reason)


def load(
    engine: Any,
    model: CatalogPhotoModel,
    directory: Path,
    admission: Admission,
    *,
    cancel_event: threading.Event | None = None,
    status: Callable[[str], None] | None = None,
    memory_budget: int | None = None,
    log: Callable[[str], None] | None = None,
    forced_plan: Any = None,
    output_shape: tuple[int, int] | None = None,
):
    """The loaded bundle under the memory plan the device's memory allows (lowmem.py): the
    engine's cached one when it runs on the same device and dtype with that plan, else a fresh
    load that replaces it in the cache. Where the resident plan fits, the bundle loads exactly
    as before the plans existed. ``memory_budget`` (bytes) caps the device's reading, so tests
    can stand in for a smaller GPU; ``log`` gets the plan and why. ``output_shape`` (height,
    width of the result) sizes Flash's need, as in ``admit``."""
    import torch

    from localsr.core.memory_errors import is_out_of_memory
    from localsr.core.rocm_env import configure_rocm_env_for_device
    from localsr.image_models.kandinsky_sr.engine import load_bundle, load_mlx_bundle
    from localsr.image_models.kandinsky_sr.lowmem import LowMemoryPlan, _rocm_im2col_active

    configure_rocm_env_for_device(
        admission.device.type,
        getattr(admission.device, "index", None),
        torch_module=torch,
        model=model.model_id,
    )

    release_limit = getattr(engine, "release_gpu_memory_limit", None)
    if callable(release_limit):
        release_limit(admission.device)
    release_recover = getattr(engine, "release_recover_cache", None)
    if callable(release_recover):
        release_recover()
    key = str(directory)
    cached = engine.loaded_entry(key)
    if cached is not None and not (
        cached[1] == admission.device
        and cached[2] == admission.compute_dtype
        and getattr(cached[0], "vae_dtype", None) == admission.vae_dtype
    ):
        cached = None
        engine.release_model(key)
    device = str(admission.device)
    held = held_device_bytes(cached[0], admission.device) if cached is not None else 0
    budget, reason = memory_reading(device, held_bytes=held)
    if memory_budget is not None and (budget is None or memory_budget < budget):
        budget, reason = int(memory_budget), f"the memory budget of {memory_budget / GIB:.1f} GB"
    host_free: int | None = None
    if admission.device.type == "cuda":
        import psutil

        host_free = int(psutil.virtual_memory().available) + (
            held_host_bytes(cached[0]) if cached is not None else 0
        )
    sdpa_kind = _resolve_cuda_sdpa_kind(admission.device.type, device, admission.compute_dtype)
    # A forced resident plan must not restore 1024 px Flash patches on ROCm.
    if forced_plan is not None and not (
        is_flash(model)
        and _rocm_im2col_active(admission.device.type, getattr(admission.device, "index", None))
    ):
        choice = _choice_for_plan(
            model,
            device,
            forced_plan,
            reason,
            compute_dtype=admission.compute_dtype,
            sdpa_kind=sdpa_kind,
        )
    else:
        choice = choose_memory_plan(
            model,
            device,
            budget,
            reason,
            host_free=host_free,
            compute_dtype=admission.compute_dtype,
            sdpa_kind=sdpa_kind,
            output_shape=output_shape,
        )
    use_mlx = (
        forced_plan is None
        and admission.dtype_name == "bfloat16"
        and _use_mlx(model, device, budget)
    )
    if cached is not None:
        cached_mlx = getattr(cached[0], "uses_mlx", False)
        plan_matches = (getattr(cached[0], "low_memory", None) or LowMemoryPlan()) == choice.plan
        if use_mlx and cached_mlx:
            if log is not None:
                log(f"{shown_name(model)} uses the cached MLX ConvRot Q8 transformer on Apple GPU.")
            engine.keep_loaded(key, cached[0], cached[1], cached[2], "kandinsky-mlx")
            return cached[0]
        if not use_mlx and not cached_mlx and plan_matches:
            if log is not None:
                log(choice.sentence(model))
            engine.keep_loaded(key, cached[0], cached[1], cached[2], admission.backend_id)
            return cached[0]
        del cached
        engine.release_model(key)
        empty_device_cache(device)

    transformer_path, vae_path = bundle_files(model, directory)
    if use_mlx:
        # A cached MLX pipeline can be reused down to this budget on later jobs.
        fallback_plan = choose_memory_plan(model, device, MLX_MIN_BYTES, reason).plan
        try:
            pipeline = _bounded(
                "Preparing Kandinsky ImageSR MLX",
                LOAD_SECONDS,
                lambda: load_mlx_bundle(
                    transformer_path,
                    vae_path,
                    device=admission.device,
                    compute_dtype=admission.compute_dtype,
                    vae_dtype=admission.vae_dtype,
                    fallback_plan=fallback_plan,
                    cancel_event=cancel_event,
                    status=status,
                    flash=is_flash(model),
                ),
                cancel_event,
                status,
            )
        except InterruptedError:
            raise
        except (DiskFullError, ImportError, OSError, RuntimeError, ValueError) as error:
            if log is not None:
                log(f"Kandinsky ImageSR MLX could not start. Using PyTorch MPS. {error}")
        else:
            if log is not None:
                log(f"{shown_name(model)} uses the MLX ConvRot Q8 transformer on Apple GPU.")
            engine.keep_loaded(
                key, pipeline, admission.device, admission.compute_dtype, "kandinsky-mlx"
            )
            return pipeline

    step_downs: list[dict[str, str]] = []
    attempt_choice = choice
    while True:
        if log is not None:
            log(attempt_choice.sentence(model))
        next_plan = None
        try:
            pipeline = _bounded(
                f"Loading {shown_name(model)}",
                LOAD_SECONDS,
                lambda p=attempt_choice.plan: load_bundle(
                    transformer_path,
                    vae_path,
                    quantized=model.quantized,
                    device=admission.device,
                    compute_dtype=admission.compute_dtype,
                    vae_dtype=admission.vae_dtype,
                    cancel_event=cancel_event,
                    plan=None if p.is_resident else p,
                    flash=is_flash(model),
                ),
                cancel_event,
                status,
            )
            break
        except BaseException as error:
            if (
                forced_plan is not None
                or step_downs
                or not is_out_of_memory(error)
                or admission.device.type != "cuda"
            ):
                raise
            candidate = next_oom_step_down_plan(
                model,
                attempt_choice.plan,
                admission,
                host_free=host_free,
                cancel_event=cancel_event,
            )
            if candidate is None:
                raise
            next_plan = candidate
        # Outside the except block so error/__traceback__ frames cannot pin GPU tensors.
        assert next_plan is not None
        empty_device_cache(device)
        step_downs.append(
            {
                "from_plan": str(attempt_choice.plan),
                "to_plan": str(next_plan),
                "reason": "out_of_memory",
            }
        )
        if log is not None:
            log(
                f"Kandinsky ImageSR ran out of graphics memory on plan {attempt_choice.plan}; "
                f"stepping down to {next_plan} and retrying."
            )
        attempt_choice = _choice_for_plan(
            model,
            device,
            next_plan,
            reason,
            compute_dtype=admission.compute_dtype,
            sdpa_kind=sdpa_kind,
        )
    if step_downs:
        pipeline.step_downs = list(step_downs)
    engine.keep_loaded(
        key, pipeline, admission.device, admission.compute_dtype, admission.backend_id
    )
    if log is not None and admission.device.type == "cuda" and getattr(torch.version, "hip", None):
        log(f"{shown_name(model)} attention kernel: {pipeline.sdpa_kernel_name()}.")
    return pipeline


def creativity_of(params: Mapping[str, Any]) -> int:
    """The stage's creativity, the release default (4) when it names none."""
    from localsr.image_models.kandinsky_sr import DEFAULT_CREATIVITY

    value = params.get(CREATIVITY_PARAM, DEFAULT_CREATIVITY)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 8:
        raise ValueError(f"Creativity must be a whole number from 0 to 8, not {value!r}.")
    return value


@dataclass(frozen=True)
class _TileBox:
    """A finished tile in the progress messages' terms."""

    out_x: int
    out_y: int
    out_w: int
    out_h: int


def tile_work_scale(
    height: int,
    width: int,
    factor: int,
    tile_size: int,
    *,
    reduce_overlap: bool = False,
    pipeline: Any = None,
) -> float:
    """How much of the picture one pixel of a reported tile box is worth.

    Overlapping tile boxes add up to more than the output area. Scale their reported work
    to the output area so the progress bar reaches 100 % on the last tile.
    """
    from localsr.image_models.kandinsky_sr import plan_tiles

    if getattr(pipeline, "flash", False):
        plan = pipeline.plan(height, width, factor)
        out_width, out_height = plan.output_width, plan.output_height
        boxes = sum(
            (min(left + plan.patch_width, out_width) - left)
            * (min(top + plan.patch_height, out_height) - top)
            for top in plan.tops
            for left in plan.lefts
            if plan.visible(top, left)
        )
        return out_width * out_height / boxes if boxes else 1.0
    plan = plan_tiles(height, width, factor, tile_size=tile_size, reduce_overlap=reduce_overlap)
    out_width, out_height = plan.output_width, plan.output_height
    boxes = sum(
        (min(left * factor + tile_size, out_width) - min(left * factor, out_width))
        * (min(top * factor + tile_size, out_height) - min(top * factor, out_height))
        for top in plan.tops
        for left in plan.lefts
    )
    return out_width * out_height / boxes if boxes else 1.0


def _store_rows(target: np.ndarray, top: int, pixels: Any) -> None:
    """Write finished rows (3, n, W float 0..1) into an 8- or 16-bit output, rounded as every
    LocalSR output is."""
    import numpy as np
    import torch

    rows = pixels.clamp(0.0, 1.0)
    if target.dtype == np.uint16:
        values = rows.mul(65535.0).round().to(torch.int32).numpy()
        target[:, top : top + values.shape[1]] = values.astype(np.uint16, copy=False)
    else:
        target[:, top : top + rows.shape[1]] = rows.mul(255.0).round().byte().numpy()


def run_into(
    pipeline: Any,
    image: Any,
    factor: int,
    creativity: int,
    target: np.ndarray,
    *,
    on_tile_started: Callable[[int, int], None] | None = None,
    on_tile_done: Callable[[_TileBox, np.ndarray, int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[list[tuple[int, int, int, int]], int]:
    """Run ``pipeline`` over ``image`` (C, H, W float) into ``target`` (3, H*f, W*f).

    Returns the finished rows as (x, y, width, height) boxes and the tile count. A stop raises
    InterruptedError with ``finished`` and ``total`` attributes for a partial save. Each band
    of finished rows (one tile row's) comes as one box per tile column, so the boxes count the
    tiles that were kept, as every other tiled stop does.
    """
    from localsr.image_models.kandinsky_sr import plan_tiles

    height, width = int(image.shape[-2]), int(image.shape[-1])
    if getattr(pipeline, "flash", False):
        # One latent for the whole photo: its rows come at the end, one box per band.
        plan = pipeline.plan(height, width, factor)
        edges = [0, width * factor]
    else:
        plan = plan_tiles(
            height,
            width,
            factor,
            tile_size=pipeline.tile_size,
            reduce_overlap=getattr(pipeline, "uses_mlx", False),
        )
        edges = [min(left * factor, width * factor) for left in plan.lefts] + [width * factor]
    finished: list[tuple[int, int, int, int]] = []

    def rows(done) -> None:
        _store_rows(target, done.top, done.pixels)
        height_done = int(done.pixels.shape[1])
        for left, right in zip(edges, edges[1:], strict=False):
            if right > left:
                finished.append((left, done.top, right - left, height_done))

    def tile_done(done) -> None:
        if on_tile_done is None:
            return
        pixels = done.pixels.clamp(0.0, 1.0).mul(255.0).round().byte().numpy()
        box = _TileBox(done.x, done.y, done.width, done.height)
        on_tile_done(box, pixels, done.index, done.total)

    try:
        pipeline.run(
            image,
            factor,
            creativity,
            rows=rows,
            tile_done=tile_done,
            tile_started=on_tile_started,
            cancel_event=cancel_event,
        )
    except InterruptedError as error:
        error.finished = list(finished)  # type: ignore[attr-defined]
        error.total = plan.count  # type: ignore[attr-defined]
        raise
    return finished, plan.count


def out_of_memory_message(model: CatalogPhotoModel, device: str) -> str:
    """What a job that ran out of memory on one tile says: the tile cannot get smaller."""
    if device.startswith("mps"):
        where = "this Mac's memory"
    elif device.startswith("cuda"):
        where = "the GPU's memory"
    else:
        where = "the computer's memory"
    if is_flash(model):
        return (
            f"{shown_name(model)} works on the whole photo at once and it did not fit in "
            f"{where}. Close other programs, choose a smaller size, or use Kandinsky ImageSR "
            "2.0 Q8, which works in tiles."
        )
    advice = (
        "Close other programs and try again"
        if model.quantized
        else "Choose Kandinsky ImageSR 2.0 Q8, which needs about half the memory, or close "
        "other programs"
    )
    return (
        f"{shown_name(model)} works on fixed 1024-pixel tiles and one did not fit in {where}. "
        f"{advice}."
    )
