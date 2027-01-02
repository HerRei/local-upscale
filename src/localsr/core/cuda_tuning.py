"""Per-model NVIDIA CUDA and AMD ROCm tuning tables, VRAM/arch rules, and off-switches.

NVIDIA defaults come from paired PyTorch 2.15 measurements on NVIDIA T4 (``sm_75``) and
L4 (``sm_89``) that passed the benchmark kit's quality gate, and FlashVSR's ``lq_conv2d`` from
an H200 (``sm_90``). AMD ROCm defaults come from
real-weight PyTorch 2.13 + ROCm 7.2 measurements (the shipped Linux ROCm release stack) on
RX 9060 XT (``gfx1200``) and Radeon VII (``gfx906``). Non-GPU devices (CPU, MPS, DirectML,
OpenVINO, QNN) are never altered here. Every win has an individual environment switch to
turn it off, plus master switches ``LOCALSR_DISABLE_CUDA_TUNING=1`` and
``LOCALSR_DISABLE_ROCM_TUNING=1``.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import torch

from .cuda_policy import fp16_is_fast
from .triton_runtime import log_cuda_path

logger = logging.getLogger(__name__)

MIB = 1024**2
GIB = 1024**3

# Master kill switches and per-setting switches. Setting any per-setting switch to "0",
# "false", "no", or "off" disables that win; setting LOCALSR_DISABLE_CUDA_TUNING=1
# disables all wins in this module, and LOCALSR_DISABLE_ROCM_TUNING=1 disables ROCm wins.
DISABLE_CUDA_TUNING_ENV = "LOCALSR_DISABLE_CUDA_TUNING"
DISABLE_ROCM_TUNING_ENV = "LOCALSR_DISABLE_ROCM_TUNING"
ROCM_AUTO_FP16_SWITCH = "LOCALSR_ROCM_AUTO_FP16"
ROCM_TILE_SIZE_SWITCH = "LOCALSR_ROCM_TILE_SIZE"
FLASHVSR_TCD_DTYPE_ENV = "LOCALSR_FLASHVSR_TCD_DTYPE"
IMAGESR_STREAM_Q8_SWITCH = "LOCALSR_CUDA_IMAGESR_STREAM_Q8"
SEEDVR2_FP8_RESIDENT_SWITCH = "LOCALSR_CUDA_SEEDVR2_FP8_RESIDENT"
FLASHVSR_FP16_SWITCH = "LOCALSR_FLASHVSR_CUDA_FP16"
FLASHVSR_FLEX_SWITCH = "LOCALSR_FLASHVSR_CUDA_FLEX"
FLASHVSR_LQ_BATCHED_SWITCH = "LOCALSR_FLASHVSR_LQ_BATCHED"
FLASHVSR_LQ_CONV2D_SWITCH = "LOCALSR_FLASHVSR_LQ_CONV2D"
RIFE_FP32_SWITCH = "LOCALSR_CUDA_RIFE_FP32"
FACES_BATCH_SWITCH = "LOCALSR_CUDA_FACES_BATCH"
RESTORE_TILE_SWITCH = "LOCALSR_CUDA_RESTORE_TILE"
DISABLE_CUDA_RESTORE_DEFAULTS_ENV = "LOCALSR_DISABLE_CUDA_RESTORE_DEFAULTS"
HAT_TILE_SWITCH = "LOCALSR_CUDA_HAT_TILE"
VIDEO_TILE_SWITCH = "LOCALSR_CUDA_VIDEO_TILE"
GPU_QUEUE_CUDA_SWITCH = "LOCALSR_GPU_QUEUE_CUDA"
PINNED_TRANSFER_SWITCH = "LOCALSR_CUDA_PINNED_TRANSFER"
SPAN_ORT_SWITCH = "LOCALSR_CUDA_SPAN_ORT"
FIXED_TILE_COMPILE_SWITCH = "LOCALSR_CUDA_FIXED_TILE_COMPILE"

_DEFAULT_TILE_SIZE = 128
_ROCM_DEFAULT_TILE_SIZE = 256
_ROCM_TILE_MIN_VRAM_BYTES = 2 * GIB
_ROCM_TILE_SAFE_ARCHS = frozenset({"PULSE", "SPAN"})
_IMAGESR_STREAM_MIN_HOST_BYTES = int(7.5 * GIB)
_HAT_TILE_256_MIN_VRAM_BYTES = 5 * GIB

_SM80_PLUS = frozenset({"ampere", "ada", "hopper_blackwell"})

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True)
class CudaDeviceInfo:
    """Detected NVIDIA CUDA architecture class and free VRAM reading."""

    capability: tuple[int, int] | None
    arch_class: str
    free_vram_bytes: int | None
    total_vram_bytes: int | None
    device_index: int = 0


@dataclass(frozen=True)
class CudaTransferPlan:
    """Host-to-device and device-to-host staging settings for CUDA tile/frame transfers."""

    pinned: bool = False
    streams: int = 1


@dataclass(frozen=True)
class CudaTuningRule:
    """Declarative metadata for one measured NVIDIA CUDA default."""

    model: str
    setting: str
    value: Any
    arch_classes: tuple[str, ...]
    min_free_vram_mib: int
    switch: str
    measured_gain: str


CUDA_TUNING_TABLE: tuple[CudaTuningRule, ...] = (
    CudaTuningRule(
        model="kandinsky_imagesr_2_q8",
        setting="memory_plan",
        value="whole_vae",
        arch_classes=("ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=3584,
        switch=IMAGESR_STREAM_Q8_SWITCH,
        measured_gain="L4 2.15 +5.63% [+4.65, +6.60], -4782 MiB, bit-identical",
    ),
    CudaTuningRule(
        model="seedvr2_3b_fp8",
        setting="resident",
        value=True,
        arch_classes=("ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=8192,
        switch=SEEDVR2_FP8_RESIDENT_SWITCH,
        measured_gain="L4 2.15 +31.98% [+30.60, +33.33], +3270 MiB, bit-identical",
    ),
    CudaTuningRule(
        model="flashvsr_v11",
        setting="precision",
        value="fp16",
        arch_classes=("turing",),
        min_free_vram_mib=0,
        switch=FLASHVSR_FP16_SWITCH,
        measured_gain="T4 2.15 R3 +79.77% [+79.08, +80.44], -1050 MiB, GT +0.0050 dB",
    ),
    CudaTuningRule(
        model="flashvsr_v11",
        setting="sparse_attention",
        value="flex",
        arch_classes=("ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=0,
        switch=FLASHVSR_FLEX_SWITCH,
        measured_gain="L4 2.15 +21.59% [+20.56, +22.60], -188 MiB, 47.2 dB",
    ),
    CudaTuningRule(
        model="flashvsr_v11",
        setting="lq_batched",
        value=True,
        arch_classes=("ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=5120,
        switch=FLASHVSR_LQ_BATCHED_SWITCH,
        measured_gain="L4 2.15 +10.17% [+9.32, +11.02], +94 MiB, 48.2 dB",
    ),
    # Not for every card: cuDNN 9.10 has a 3D kernel for these shapes on a GTX 1080 Ti. As conv2d
    # the projection of a 1280x768 tile takes 18 % longer there and 3.4 GiB more (FP16). Memory was
    # not measured on the H200, so 12 and 16 GB cards are left out.
    CudaTuningRule(
        model="flashvsr_v11",
        setting="lq_conv2d",
        value=True,
        arch_classes=("hopper_blackwell",),
        min_free_vram_mib=16384,
        switch=FLASHVSR_LQ_CONV2D_SWITCH,
        measured_gain="H200 2.15 BF16 conv1 197 to 8 ms, conv2 399 to 18 ms, 48.6 dB",
    ),
    CudaTuningRule(
        model="rife_4_26",
        setting="precision",
        value="fp32",
        arch_classes=("ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=512,
        switch=RIFE_FP32_SWITCH,
        measured_gain="L4 2.15 +16.30% [+11.13, +21.16], +42 MiB, 58.3 dB",
    ),
    CudaTuningRule(
        model="localsr_faces_x1",
        setting="batch",
        value=2,
        arch_classes=("ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=0,
        switch=FACES_BATCH_SWITCH,
        measured_gain="L4 2.15 +15.89% [+15.23, +16.54], -782 MiB, 92.3 dB",
    ),
    CudaTuningRule(
        model="NAFNet",
        setting="tile_size",
        value=192,
        arch_classes=("turing", "ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=2560,
        switch=RESTORE_TILE_SWITCH,
        measured_gain="L4 2.15 +56.81% SIDD; T4 2.15 +45.22% SIDD, +46.76% deblur",
    ),
    CudaTuningRule(
        model="FBCNN",
        setting="tile_size",
        value=(256, 192),
        arch_classes=("turing", "ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=1536,
        switch=RESTORE_TILE_SWITCH,
        measured_gain="256 px: L4 2.15 +54.8%; T4 2.15 +37.4%. 192 px: L4 2.15 +59.26% [+52.08, +65.36]; T4 2.15 +36.59% [+32.72, +40.23]",
    ),
    CudaTuningRule(
        model="HAT",
        setting="tile_size",
        value=(256, 192),
        arch_classes=("turing", "ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=4096,
        switch=HAT_TILE_SWITCH,
        measured_gain="L4 2.15 tile-256 +16.32% / tile-192 +8.45%; T4 2.15 tile-256 +10.41%",
    ),
    CudaTuningRule(
        model="SPAN (video)",
        setting="tile_size",
        value=192,
        arch_classes=("turing", "ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=1536,
        switch=VIDEO_TILE_SWITCH,
        measured_gain="L4 2.15 +18.18% [+12.68, +23.33]; T4 2.15 +6.08% [+0.03, +11.77]",
    ),
    CudaTuningRule(
        model="tiled_gpu_queue",
        setting="queue_tiles",
        value=True,
        arch_classes=("turing", "ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=0,
        switch=GPU_QUEUE_CUDA_SWITCH,
        measured_gain="L4 2.15 +8.29%; T4 2.15 +11.97% video / +12.94% photo, bit-identical",
    ),
    CudaTuningRule(
        model="frame_transfer",
        setting="pinned_streams",
        value=(True, 2),
        arch_classes=("turing", "ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=512,
        switch=PINNED_TRANSFER_SWITCH,
        measured_gain="T4 2.15 R3 +76.28% / R3b +78.33% (T4 only), +20 MiB, bit-identical",
    ),
    CudaTuningRule(
        model="SPAN",
        setting="onnx_provider",
        value="CUDAExecutionProvider",
        arch_classes=("turing", "ampere", "ada", "hopper_blackwell"),
        min_free_vram_mib=0,
        switch=SPAN_ORT_SWITCH,
        measured_gain="L4 2.15 +73.78% (+79.53% binding), later max-error failure; T4 +35.63%, confirmation pending",
    ),
)


@dataclass(frozen=True)
class RocmDeviceInfo:
    """Detected AMD ROCm architecture (e.g. ``gfx1200``, ``gfx906``) and free VRAM reading."""

    arch: str
    free_vram_bytes: int | None
    total_vram_bytes: int | None
    device_index: int = 0


@dataclass(frozen=True)
class RocmTuningRule:
    """Declarative metadata for one measured AMD ROCm default."""

    model: str
    setting: str
    value: Any
    arches: tuple[str, ...]
    min_free_vram_mib: int
    switch: str
    measured_gain: str


# RDNA3 (gfx1100-1102), RDNA3.5 APUs (gfx1150/1151) and RDNA4 (gfx1200/1201): the gfx11 and
# gfx12 cards the Linux ROCm engine runs on (rocm_env.ROCM_ENGINE_ARCHES). Only rules whose
# output is bit-identical by construction may use this family list (OD-4); FP16 and other
# output-changing rules stay keyed to the card they were measured on.
ROCM_RDNA3_RDNA4_ARCHES: tuple[str, ...] = (
    "gfx1100",
    "gfx1101",
    "gfx1102",
    "gfx1150",
    "gfx1151",
    "gfx1200",
    "gfx1201",
)

ROCM_TUNING_TABLE: tuple[RocmTuningRule, ...] = (
    RocmTuningRule(
        model="PULSE",
        setting="tile_size",
        value=384,
        arches=("gfx906",),
        min_free_vram_mib=2048,
        switch=ROCM_TILE_SIZE_SWITCH,
        measured_gain="VII 2.13+rocm7.2 PULSE-S 1.20x / PULSE-M 1.17x, bit-identical",
    ),
    RocmTuningRule(
        model="SPAN",
        setting="tile_size",
        value=384,
        arches=("gfx906",),
        min_free_vram_mib=2048,
        switch=ROCM_TILE_SIZE_SWITCH,
        measured_gain="VII 2.13+rocm7.2 real photo 1.13x, 103.9 dB, max_abs 1, 948 MiB reserved",
    ),
    RocmTuningRule(
        model="tiled_gpu_queue",
        setting="queue_tiles",
        value=True,
        # Measured on gfx906 and gfx1200. The queue only overlaps the next tile's upload with
        # this tile's compute, so its output is bit-identical on any card; it is extended to
        # the RDNA3/3.5/4 siblings the engine runs on (OD-4, PA-16: the RX 9070 is gfx1201).
        # The speed gain there is not measured.
        arches=("gfx906", *ROCM_RDNA3_RDNA4_ARCHES),
        min_free_vram_mib=0,
        switch=GPU_QUEUE_CUDA_SWITCH,
        measured_gain=(
            "VII 2.13+rocm7.2 PULSE-S 720p 1.09x / 1080p 1.06x, bit-identical; RX9060 "
            "2.13+rocm7.2 (lane 410, FIND_MODE=FAST, real 2.4/9.8 MP photos, 4 paired runs) "
            "PULSE 1.19-1.47x, SPAN 1.13-1.73x, bit-identical, +12 MiB peak"
        ),
    ),
    RocmTuningRule(
        model="flashvsr_v11",
        setting="tcd_dtype",
        value="float16",
        # RX 9060 XT (gfx1200), lane 410 real-weight run: two real 1080p clips (29 frames,
        # 10 GiB card) against an FP32 TCDecoder, the FP16 decoder is closer to FP32 than the
        # BF16 one it replaces (60.0 / 61.8 dB, max 2 / 5 vs 52.9 / 55.1 dB, max 15 / 21),
        # ground-truth PSNR unchanged (+/-0.002 dB), peak +0.03 GiB.
        arches=("gfx1200",),
        min_free_vram_mib=0,
        switch=FLASHVSR_TCD_DTYPE_ENV,
        measured_gain=(
            "RX9060 2.13+rocm7.2 real 1080p: TCDecoder 0.421->0.197 s/f (2.1x), whole clip "
            "1.47->1.31 s/f (1.12x); 60.0/61.8 dB vs FP32 decoder (BF16: 52.9/55.1 dB)"
        ),
    ),
)


def _env_flag(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None:
        return None
    normalized = raw.strip().lower()
    if normalized in _TRUTHY:
        return True
    if normalized in _FALSY:
        return False
    return None


def cuda_tuning_disabled() -> bool:
    return _env_flag(DISABLE_CUDA_TUNING_ENV) is True


def rocm_tuning_disabled() -> bool:
    return cuda_tuning_disabled() or _env_flag(DISABLE_ROCM_TUNING_ENV) is True


def rocm_auto_fp16_enabled() -> bool:
    """Whether committed AMD ROCm entries in ``fp16_gate.json`` may be used by ``auto``."""
    if rocm_tuning_disabled():
        return False
    return _env_flag(ROCM_AUTO_FP16_SWITCH) is not False


def _rocm_switch_enabled(switch: str) -> bool:
    if rocm_tuning_disabled():
        return False
    return _env_flag(switch) is not False


def _switch_enabled(switch: str, *, also_disable_envs: tuple[str, ...] = ()) -> bool:
    if cuda_tuning_disabled():
        return False
    for disable_env in also_disable_envs:
        if _env_flag(disable_env) is True:
            return False
    return _env_flag(switch) is not False


def classify_cuda_arch(capability: tuple[int, int] | None) -> str:
    """Map an NVIDIA compute capability ``(major, minor)`` to a tuning architecture class."""
    if capability is None:
        return "unknown"
    major, minor = int(capability[0]), int(capability[1])
    if (major, minor) < (7, 5):
        return "older"
    if (major, minor) == (7, 5):
        return "turing"
    if (8, 0) <= (major, minor) < (8, 9):
        return "ampere"
    if (major, minor) == (8, 9):
        return "ada"
    if (major, minor) >= (9, 0):
        return "hopper_blackwell"
    return "older"


def _parse_cuda_device(device: torch.device | str | None) -> tuple[bool, int | None]:
    if device is None:
        return False, None
    if isinstance(device, torch.device):
        return device.type == "cuda", device.index
    kind, _, rest = str(device).strip().lower().partition(":")
    if kind != "cuda":
        return False, None
    if not rest:
        return True, None
    try:
        return True, int(rest)
    except ValueError:
        return True, None


def detect_cuda_device_info(
    device: torch.device | str | None,
    *,
    capability: tuple[int, int] | None = None,
    free_vram_bytes: int | None = None,
    total_vram_bytes: int | None = None,
) -> CudaDeviceInfo | None:
    """Inspect an NVIDIA CUDA device; returns ``None`` for non-CUDA and AMD ROCm."""
    is_cuda, index = _parse_cuda_device(device)
    if not is_cuda or getattr(torch.version, "hip", None):
        return None
    if index is None:
        try:
            index = int(torch.cuda.current_device())
        except (AssertionError, AttributeError, RuntimeError):
            index = 0
    if capability is None:
        try:
            cap = torch.cuda.get_device_capability(index)
            capability = (int(cap[0]), int(cap[1]))
        except (AssertionError, AttributeError, RuntimeError, TypeError, ValueError):
            capability = None
    if free_vram_bytes is None or total_vram_bytes is None:
        try:
            free_info, total_info = torch.cuda.mem_get_info(index)
            if free_vram_bytes is None:
                free_vram_bytes = int(free_info)
            if total_vram_bytes is None:
                total_vram_bytes = int(total_info)
        except (AssertionError, AttributeError, RuntimeError, TypeError, ValueError):
            pass
    return CudaDeviceInfo(
        capability=capability,
        arch_class=classify_cuda_arch(capability),
        free_vram_bytes=free_vram_bytes,
        total_vram_bytes=total_vram_bytes,
        device_index=index,
    )


def detect_rocm_device_info(
    device: torch.device | str | None,
    *,
    arch: str | None = None,
    free_vram_bytes: int | None = None,
    total_vram_bytes: int | None = None,
) -> RocmDeviceInfo | None:
    """Inspect an AMD ROCm HIP device; returns ``None`` for non-CUDA and NVIDIA CUDA."""
    is_cuda, index = _parse_cuda_device(device)
    if not is_cuda or not getattr(torch.version, "hip", None):
        return None
    if index is None:
        try:
            index = int(torch.cuda.current_device())
        except (AssertionError, AttributeError, RuntimeError):
            index = 0
    if arch is None:
        from .rocm_env import rocm_gfx_arch

        arch = rocm_gfx_arch(index, torch_module=torch)
    else:
        from .rocm_env import normalize_rocm_arch

        arch = normalize_rocm_arch(arch)
    if arch is None:
        return None
    if free_vram_bytes is None or total_vram_bytes is None:
        try:
            free_info, total_info = torch.cuda.mem_get_info(index)
            if free_vram_bytes is None:
                free_vram_bytes = int(free_info)
            if total_vram_bytes is None:
                total_vram_bytes = int(total_info)
        except (AssertionError, AttributeError, RuntimeError, TypeError, ValueError):
            pass
    return RocmDeviceInfo(
        arch=arch,
        free_vram_bytes=free_vram_bytes,
        total_vram_bytes=total_vram_bytes,
        device_index=index,
    )


def _resolve_rocm_info(
    device: torch.device | str | None,
    rocm_info: RocmDeviceInfo | None,
) -> RocmDeviceInfo | None:
    if rocm_info is not None:
        return rocm_info
    return detect_rocm_device_info(device)


def _rocm_rule_matches(rule: RocmTuningRule, info: RocmDeviceInfo | None) -> bool:
    if info is None or info.arch not in rule.arches:
        return False
    if not _rocm_switch_enabled(rule.switch):
        return False
    if rule.min_free_vram_mib > 0:
        if info.free_vram_bytes is None or info.free_vram_bytes < rule.min_free_vram_mib * MIB:
            return False
    return True


def _find_rocm_rule(model: str, setting: str) -> RocmTuningRule:
    for rule in ROCM_TUNING_TABLE:
        if rule.model == model and rule.setting == setting:
            return rule
    raise KeyError(f"Unknown ROCm tuning rule: {model}/{setting}")


def _log_rocm_rule(rule: RocmTuningRule, info: RocmDeviceInfo) -> None:
    logger.debug(
        "ROCm tuning %s %s=%r on %s (%s)",
        rule.model,
        rule.setting,
        rule.value,
        info.arch,
        rule.measured_gain,
    )


def _resolve_info(
    device: torch.device | str | None,
    info: CudaDeviceInfo | None,
) -> CudaDeviceInfo | None:
    if info is not None:
        return info
    return detect_cuda_device_info(device)


def _rule_matches(
    rule: CudaTuningRule,
    info: CudaDeviceInfo | None,
    *,
    also_disable_envs: tuple[str, ...] = (),
) -> bool:
    if info is None or info.arch_class not in rule.arch_classes:
        return False
    if not _switch_enabled(rule.switch, also_disable_envs=also_disable_envs):
        return False
    if rule.min_free_vram_mib > 0:
        if info.free_vram_bytes is None or info.free_vram_bytes < rule.min_free_vram_mib * MIB:
            return False
    return True


def _find_rule(model: str, setting: str) -> CudaTuningRule:
    for rule in CUDA_TUNING_TABLE:
        if rule.model == model and rule.setting == setting:
            return rule
    raise KeyError(f"Unknown CUDA tuning rule: {model}/{setting}")


def _log_rule(rule: CudaTuningRule, info: CudaDeviceInfo) -> None:
    logger.debug(
        "CUDA tuning %s %s=%r on %s (%s)",
        rule.model,
        rule.setting,
        rule.value,
        info.arch_class,
        rule.measured_gain,
    )


def select_cuda_imagesr_prefer_stream_q8(
    device: torch.device | str | None = None,
    *,
    quantized: bool,
    free_host_bytes: int | None = None,
    info: CudaDeviceInfo | None = None,
) -> bool:
    """Whether Kandinsky ImageSR Q8 should prefer the streamed direct-Q8 ``whole_vae`` plan.

    On L4 (PyTorch 2.15), the 4096 MiB plan (``stream,attn:1024,direct``) is +5.63% faster
    and saves 4.7 GiB of reserved VRAM with bit-identical output. Requires enough host RAM
    for pinned blocks (>= 7.5 GiB) so resident-capable machines with tight host RAM never
    get refused.
    """
    if not quantized:
        return False
    rule = _find_rule("kandinsky_imagesr_2_q8", "memory_plan")
    resolved = _resolve_info(device, info)
    if not _rule_matches(rule, resolved):
        return False
    if free_host_bytes is None or free_host_bytes < _IMAGESR_STREAM_MIN_HOST_BYTES:
        return False
    assert resolved is not None
    _log_rule(rule, resolved)
    return True


def select_cuda_seedvr2_resident(
    model_or_filename: str,
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> bool:
    """Whether SeedVR2 3B FP8 should stay resident on CUDA instead of CPU block-swapping."""
    if "fp8" not in model_or_filename.lower():
        return False
    rule = _find_rule("seedvr2_3b_fp8", "resident")
    resolved = _resolve_info(device, info)
    if not _rule_matches(rule, resolved):
        return False
    assert resolved is not None
    _log_rule(rule, resolved)
    return True


def _older_capability(info: CudaDeviceInfo | None) -> tuple[int, int] | None:
    """The compute capability of a card older than Turing (Pascal, Volta), else None."""
    if info is None or info.capability is None or info.arch_class != "older":
        return None
    return (int(info.capability[0]), int(info.capability[1]))


def select_cuda_flashvsr_dtype(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> torch.dtype:
    """Select FlashVSR v1.1 CUDA dtype: FP16 on Turing (sm_75, +80%), BF16 on sm_80+.

    Pascal and Volta (the CUDA 12 edition) have no BF16: FP16 where it is fast (Tesla P100
    sm_60, Volta sm_70) and FP32 on a GeForce GTX 10xx (sm_61), whose FP16 rate is 1/64."""
    rule = _find_rule("flashvsr_v11", "precision")
    resolved = _resolve_info(device, info)
    if _rule_matches(rule, resolved):
        assert resolved is not None
        _log_rule(rule, resolved)
        return torch.float16
    if _older_capability(resolved) is not None:
        return torch.float16 if fp16_is_fast(_older_capability(resolved)) else torch.float32
    return torch.bfloat16


def select_cuda_flashvsr_sparse_attention(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> str:
    """Select the measured CUDA attention policy before FlashVSR checks runtime eligibility."""
    explicit = os.environ.get("FLASHVSR_ATTENTION", "").strip()
    if explicit and explicit != "auto":
        return explicit
    rule = _find_rule("flashvsr_v11", "sparse_attention")
    resolved = _resolve_info(device, info)
    if _rule_matches(rule, resolved):
        assert resolved is not None
        _log_rule(rule, resolved)
        return str(rule.value)
    return "gather"


def select_cuda_flashvsr_lq_batched(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> bool:
    """Whether FlashVSR should batch LQ projection clips on CUDA sm_80+ (+10.2% on L4 2.15)."""
    rule = _find_rule("flashvsr_v11", "lq_batched")
    resolved = _resolve_info(device, info)
    if not _rule_matches(rule, resolved):
        return False
    assert resolved is not None
    _log_rule(rule, resolved)
    return True


def select_cuda_flashvsr_lq_conv2d(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> bool:
    """Whether FlashVSR's BF16 LQ projection should run its conv3d layers as conv2d (sm_90+)."""
    rule = _find_rule("flashvsr_v11", "lq_conv2d")
    resolved = _resolve_info(device, info)
    if not _rule_matches(rule, resolved):
        return False
    assert resolved is not None
    _log_rule(rule, resolved)
    return True


def select_cuda_rife_half(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> bool:
    """Return ``False`` (FP32) for RIFE 4.26 on CUDA sm_80+ (+16.3% on L4 2.15), ``True`` else.

    A GeForce GTX 10xx (Pascal sm_61, FP16 at 1/64 of FP32) also runs FP32."""
    rule = _find_rule("rife_4_26", "precision")
    resolved = _resolve_info(device, info)
    if _rule_matches(rule, resolved):
        assert resolved is not None
        _log_rule(rule, resolved)
        return False
    older = _older_capability(resolved)
    return older is None or fp16_is_fast(older)


def select_cuda_face_batch(
    device: torch.device | str | None = None,
    *,
    default_batch: int = 4,
    info: CudaDeviceInfo | None = None,
) -> int:
    """Select aligned face restoration batch size on CUDA (2 on sm_80+, 4 on sm_75)."""
    if default_batch != 4:
        return default_batch
    rule = _find_rule("localsr_faces_x1", "batch")
    resolved = _resolve_info(device, info)
    if _rule_matches(rule, resolved):
        assert resolved is not None
        _log_rule(rule, resolved)
        return int(rule.value)
    return default_batch


def select_rocm_flashvsr_tcd_dtype(
    device: torch.device | str | None = None,
    *,
    dit_dtype: torch.dtype | None = None,
    rocm_info: RocmDeviceInfo | None = None,
) -> torch.dtype | None:
    """Resolve ``LOCALSR_FLASHVSR_TCD_DTYPE`` for FlashVSR's Torch TCDecoder.

    Accepts ``auto`` (default), ``same``, ``float16``, or ``bfloat16``. Under ``auto``, an
    architecture listed in the ``tcd_dtype`` rule selects ``torch.float16`` when DiT runs in
    ``torch.bfloat16`` (the RX 9060 XT, gfx1200, measured in lane 410). Returns ``None`` when
    TCDecoder should stay in ``dit_dtype``.
    """
    raw = os.environ.get(FLASHVSR_TCD_DTYPE_ENV, "auto").strip().lower()
    if raw == "same":
        return None
    if raw in ("float16", "bfloat16"):
        return getattr(torch, raw)
    if raw not in ("", "auto"):
        raise ValueError(
            f"{FLASHVSR_TCD_DTYPE_ENV} must be 'auto', 'same', 'float16', or 'bfloat16', "
            f"got {raw!r}"
        )
    if rocm_tuning_disabled():
        return None
    if dit_dtype is not None and dit_dtype != torch.bfloat16:
        return None
    resolved = _resolve_rocm_info(device, rocm_info)
    rule = _find_rocm_rule("flashvsr_v11", "tcd_dtype")
    if resolved is not None and resolved.arch in rule.arches:
        _log_rocm_rule(rule, resolved)
        return getattr(torch, str(rule.value))
    return None


def select_cuda_tile_size(
    architecture: str,
    requested_tile_size: int,
    device: torch.device | str | None = None,
    *,
    workload: str = "photo",
    max_tile_size: int | None = None,
    safe_memory: bool = False,
    info: CudaDeviceInfo | None = None,
    rocm_info: RocmDeviceInfo | None = None,
) -> int:
    """Select VRAM-bounded CUDA/ROCm tile size when the caller uses the default tile size.

    On NVIDIA CUDA, only promotes the 128 px restoration/video default; never overrides an
    explicit non-128 user tile size. On AMD ROCm, only promotes the 256 px default for
    verified lightweight CNNs (PULSE/SPAN) when ``safe_memory`` is false; never overrides
    explicit non-256 tile sizes and never exceeds ``max_tile_size``.
    """
    resolved = _resolve_info(device, info) if rocm_info is None else None
    if resolved is not None:
        if requested_tile_size > 0 and requested_tile_size != _DEFAULT_TILE_SIZE:
            return requested_tile_size
        fallback = requested_tile_size if requested_tile_size > 0 else _DEFAULT_TILE_SIZE
        if resolved.free_vram_bytes is None:
            return fallback

        free = resolved.free_vram_bytes
        arch = architecture.strip().upper()
        chosen = fallback
        if arch in {"NAFNET", "FBCNN"}:
            from .inference import select_cuda_restoration_tile_size

            rule = _find_rule("NAFNet" if arch == "NAFNET" else "FBCNN", "tile_size")
            if _rule_matches(
                rule, resolved, also_disable_envs=(DISABLE_CUDA_RESTORE_DEFAULTS_ENV,)
            ):
                chosen = select_cuda_restoration_tile_size(
                    architecture,
                    torch.device("cuda", resolved.device_index),
                    requested_tile_size,
                    free_vram_bytes=free,
                )
                _log_rule(rule, resolved)
        elif arch == "HAT":
            rule = _find_rule("HAT", "tile_size")
            if _rule_matches(rule, resolved):
                chosen = 256 if free >= _HAT_TILE_256_MIN_VRAM_BYTES else 192
                _log_rule(rule, resolved)
        elif arch == "SPAN" and workload == "video":
            rule = _find_rule("SPAN (video)", "tile_size")
            if _rule_matches(rule, resolved):
                chosen = int(rule.value)
                _log_rule(rule, resolved)

        if max_tile_size is not None and max_tile_size > 0:
            chosen = min(chosen, max_tile_size)
        return chosen

    rocm_resolved = _resolve_rocm_info(device, rocm_info)
    if rocm_resolved is None:
        return requested_tile_size if requested_tile_size > 0 else _DEFAULT_TILE_SIZE
    if safe_memory or (requested_tile_size > 0 and requested_tile_size != _ROCM_DEFAULT_TILE_SIZE):
        return requested_tile_size
    fallback = requested_tile_size if requested_tile_size > 0 else _ROCM_DEFAULT_TILE_SIZE
    if rocm_resolved.free_vram_bytes is None or rocm_tuning_disabled():
        return fallback

    arch = architecture.strip().upper()
    chosen = fallback
    raw_override = os.environ.get(ROCM_TILE_SIZE_SWITCH)
    if raw_override is not None:
        normalized = raw_override.strip().lower()
        if normalized in _FALSY:
            return fallback
        if normalized.isdigit():
            override_tile = int(normalized)
            if (
                override_tile > 0
                and arch in _ROCM_TILE_SAFE_ARCHS
                and rocm_resolved.free_vram_bytes >= _ROCM_TILE_MIN_VRAM_BYTES
            ):
                chosen = override_tile
    elif arch in _ROCM_TILE_SAFE_ARCHS:
        rule = _find_rocm_rule(arch, "tile_size")
        if _rocm_rule_matches(rule, rocm_resolved):
            chosen = int(rule.value)
            _log_rocm_rule(rule, rocm_resolved)

    if max_tile_size is not None and max_tile_size > 0:
        chosen = min(chosen, max_tile_size)
    return chosen


def select_cuda_tile_queue(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
    rocm_info: RocmDeviceInfo | None = None,
) -> bool:
    """Whether tiled GPU ahead-of-time queueing is enabled on CUDA/ROCm.

    Explicit ``LOCALSR_GPU_QUEUE_CUDA=0`` always turns it off and ``=1`` always turns it
    on (including ROCm). When unset, NVIDIA CUDA sm_75+ (+8.3% L4 / +12% T4), AMD Radeon VII
    ``gfx906`` (1.06-1.09x) and the RDNA3/4 family (``ROCM_RDNA3_RDNA4_ARCHES``; RX 9060 XT
    ``gfx1200`` 1.13-1.73x, the others by family, unmeasured) default on unless disabled via
    ``LOCALSR_DISABLE_CUDA_TUNING=1`` or ``LOCALSR_DISABLE_ROCM_TUNING=1``. The output is
    bit-identical either way.
    """
    explicit = _env_flag(GPU_QUEUE_CUDA_SWITCH)
    if explicit is not None:
        return explicit
    if rocm_info is None:
        rule = _find_rule("tiled_gpu_queue", "queue_tiles")
        resolved = _resolve_info(device, info)
        if _rule_matches(rule, resolved):
            assert resolved is not None
            _log_rule(rule, resolved)
            return True
    rocm_resolved = _resolve_rocm_info(device, rocm_info)
    rocm_rule = _find_rocm_rule("tiled_gpu_queue", "queue_tiles")
    if _rocm_rule_matches(rocm_rule, rocm_resolved):
        assert rocm_resolved is not None
        _log_rocm_rule(rocm_rule, rocm_resolved)
        return True
    return False


def select_cuda_frame_transfer(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> CudaTransferPlan:
    """Select pinned host staging and transfer stream count on CUDA.

    Measured on T4 (PyTorch 2.15 R3/R3b): ``pinned-2`` is +76-78% faster (+20 MiB) with
    bit-identical output; measured on T4 only.
    """
    rule = _find_rule("frame_transfer", "pinned_streams")
    resolved = _resolve_info(device, info)
    if _rule_matches(rule, resolved):
        assert resolved is not None
        _log_rule(rule, resolved)
        pinned, streams = rule.value
        return CudaTransferPlan(pinned=bool(pinned), streams=int(streams))
    return CudaTransferPlan(pinned=False, streams=1)


def select_cuda_onnx_provider(
    architecture: str,
    device: torch.device | str | None = None,
    *,
    precision: str = "auto",
    info: CudaDeviceInfo | None = None,
    ort_cuda_available: bool | None = None,
) -> str | None:
    """Select ONNX Runtime ``CUDAExecutionProvider`` for SPAN when ``onnxruntime-gpu`` is present.

    Requires explicit opt-in until the packaged real-photo quality and speed gate passes.
    PULSE stays on PyTorch (ORT CUDA was a -22.6% loss on L4); unavailable CUDA EP also
    keeps SPAN on PyTorch CUDA.
    """
    if architecture.strip().upper() != "SPAN" or _env_flag(SPAN_ORT_SWITCH) is not True:
        return None
    if precision.strip().lower() not in {"auto", "fp32", "float32"}:
        return None
    rule = _find_rule("SPAN", "onnx_provider")
    resolved = _resolve_info(device, info)
    if not _rule_matches(rule, resolved):
        return None
    assert resolved is not None
    if ort_cuda_available is None:
        from .onnx_runtime import cuda_ep_available

        ort_cuda_available = cuda_ep_available(resolved.device_index)
    if ort_cuda_available:
        _log_rule(rule, resolved)
        return str(rule.value)
    return None


def select_cuda_compile_mode(
    architecture: str,
    device: torch.device | str | None = None,
    *,
    fixed_shape: bool = False,
    expected_calls: int = 1,
    min_amortize_calls: int = 8,
    info: CudaDeviceInfo | None = None,
) -> str | None:
    """Select opt-in fixed-tile ``torch.compile`` mode on CUDA.

    Defaults to ``None`` (eager): PyTorch 2.15 eager sped up by +11.8% on Real-ESRGAN and
    beat both ``default`` and ``reduce-overhead`` compile modes. Opt in explicitly with
    ``LOCALSR_CUDA_FIXED_TILE_COMPILE=reduce-overhead`` (or ``default``) when inputs have
    a fixed shape and enough calls to amortise warm-up on ``sm_80+``.
    """
    if cuda_tuning_disabled() or _env_flag("LOCALSR_DISABLE_COMPILE") is True:
        return None
    requested = os.environ.get(FIXED_TILE_COMPILE_SWITCH, "").strip().lower()
    if requested not in {"reduce-overhead", "default"}:
        if device is not None and not getattr(torch.version, "hip", None):
            log_cuda_path(
                logger, "CUDA %s fixed-tile compile: eager (default policy)", architecture
            )
        return None
    if not fixed_shape or expected_calls < min_amortize_calls:
        return None
    from .triton_runtime import gfx906_blocks_torch_compile, torch_compile_supported_for_device

    if device is not None and gfx906_blocks_torch_compile(device, torch_module=torch):
        return None
    resolved = _resolve_info(device, info)
    if resolved is None or resolved.arch_class not in _SM80_PLUS:
        return None
    supported, reason, _ = torch_compile_supported_for_device(
        device if device is not None else f"cuda:{resolved.device_index}",
        require_nvidia_cuda=True,
    )
    if not supported:
        log_cuda_path(logger, "CUDA %s fixed-tile compile: eager (%s)", architecture, reason)
        return None
    return requested


def safe_compile_fixed_tile(
    module: Any,
    *,
    device: torch.device | str | None = None,
    info: CudaDeviceInfo | None = None,
    fixed_shape: bool = False,
    expected_calls: int = 1,
    min_amortize_calls: int = 8,
    mode: str = "reduce-overhead",
    sample_input: torch.Tensor | None = None,
    model_key: str | None = None,
    cache_root: Path | None = None,
) -> tuple[Any, bool]:
    """Compile a fixed-shape CUDA module with clean fallback to eager on any error.

    Reuses lane 153's ``localsr.core.triton_runtime.safe_compile_module`` when present;
    otherwise applies a minimal ``sm_80+`` + fixed-shape + warm-up amortisation guard.
    """
    if (
        cuda_tuning_disabled()
        or _env_flag("LOCALSR_DISABLE_COMPILE") is True
        or not fixed_shape
        or expected_calls < min_amortize_calls
        or mode not in {"reduce-overhead", "default"}
    ):
        return module, False
    from .triton_runtime import gfx906_blocks_torch_compile, torch_compile_supported_for_device

    if device is not None and gfx906_blocks_torch_compile(device, torch_module=torch):
        return module, False
    resolved = _resolve_info(device, info)
    if resolved is None or resolved.arch_class not in _SM80_PLUS:
        return module, False
    supported, reason, _ = torch_compile_supported_for_device(
        device if device is not None else f"cuda:{resolved.device_index}",
        require_nvidia_cuda=True,
    )
    if not supported:
        log_cuda_path(logger, "CUDA fixed-tile compile: eager (%s)", reason)
        return module, False

    try:
        from localsr.core.triton_runtime import safe_compile_module  # type: ignore[import-not-found]
    except ImportError:
        safe_compile_module = None

    if callable(safe_compile_module) and model_key is not None and cache_root is not None:
        try:
            outcome = safe_compile_module(
                module,
                (lambda fn: fn(sample_input)) if sample_input is not None else (lambda fn: fn),
                model_key=model_key,
                device_key=f"cuda:{resolved.device_index}",
                cache_root=cache_root,
                mode=mode,
            )
            if getattr(outcome, "compiled", False):
                return outcome.module, True
            return module, False
        except Exception as error:  # noqa: BLE001
            logger.warning("CUDA fixed-tile compile fallback via safe_compile_module: %s", error)
            return module, False

    try:
        compiled = torch.compile(module, mode=mode, dynamic=False)
        if sample_input is not None:
            with torch.inference_mode():
                compiled(sample_input)
        log_cuda_path(logger, "CUDA fixed-tile compile: %s (explicit opt-in)", mode)
        return compiled, True
    except Exception as error:  # noqa: BLE001
        logger.warning("CUDA fixed-tile compile (%s) failed; using eager: %s", mode, error)
        return module, False
