"""Per-model NVIDIA CUDA tuning table, VRAM/architecture rules, and off-switches.

Every default in this table comes from paired PyTorch 2.15 measurements on NVIDIA T4
(``sm_75``) and L4 (``sm_89``) that passed the benchmark kit's quality gate. Non-CUDA
devices (CPU, MPS, DirectML, OpenVINO, QNN) and AMD ROCm (``torch.version.hip``) are
never altered here. Every win has an individual environment switch to turn it off, plus
the master switch ``LOCALSR_DISABLE_CUDA_TUNING=1``.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import torch

from .triton_runtime import log_cuda_path

logger = logging.getLogger(__name__)

MIB = 1024**2
GIB = 1024**3

# Master kill switch and per-setting switches. Setting any per-setting switch to "0",
# "false", "no", or "off" disables that win; setting LOCALSR_DISABLE_CUDA_TUNING=1
# disables all wins in this table.
DISABLE_CUDA_TUNING_ENV = "LOCALSR_DISABLE_CUDA_TUNING"
IMAGESR_STREAM_Q8_SWITCH = "LOCALSR_CUDA_IMAGESR_STREAM_Q8"
SEEDVR2_FP8_RESIDENT_SWITCH = "LOCALSR_CUDA_SEEDVR2_FP8_RESIDENT"
FLASHVSR_FP16_SWITCH = "LOCALSR_FLASHVSR_CUDA_FP16"
FLASHVSR_FLEX_SWITCH = "LOCALSR_FLASHVSR_CUDA_FLEX"
FLASHVSR_LQ_BATCHED_SWITCH = "LOCALSR_FLASHVSR_LQ_BATCHED"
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


def select_cuda_flashvsr_dtype(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> torch.dtype:
    """Select FlashVSR v1.1 CUDA dtype: FP16 on Turing (sm_75, +80%), BF16 on sm_80+."""
    rule = _find_rule("flashvsr_v11", "precision")
    resolved = _resolve_info(device, info)
    if _rule_matches(rule, resolved):
        assert resolved is not None
        _log_rule(rule, resolved)
        return torch.float16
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


def select_cuda_rife_half(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> bool:
    """Return ``False`` (FP32) for RIFE 4.26 on CUDA sm_80+ (+16.3% on L4 2.15), ``True`` else."""
    rule = _find_rule("rife_4_26", "precision")
    resolved = _resolve_info(device, info)
    if _rule_matches(rule, resolved):
        assert resolved is not None
        _log_rule(rule, resolved)
        return False
    return True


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


def select_cuda_tile_size(
    architecture: str,
    requested_tile_size: int,
    device: torch.device | str | None = None,
    *,
    workload: str = "photo",
    max_tile_size: int | None = None,
    info: CudaDeviceInfo | None = None,
) -> int:
    """Select VRAM-bounded CUDA tile size when the caller uses the 128 px default.

    Never overrides an explicit non-128 user tile size and never exceeds ``max_tile_size``
    when the memory planner supplies a ceiling.
    """
    if requested_tile_size > 0 and requested_tile_size != _DEFAULT_TILE_SIZE:
        return requested_tile_size
    fallback = requested_tile_size if requested_tile_size > 0 else _DEFAULT_TILE_SIZE
    resolved = _resolve_info(device, info)
    if resolved is None or resolved.free_vram_bytes is None:
        return fallback

    free = resolved.free_vram_bytes
    arch = architecture.strip().upper()
    chosen = fallback
    if arch in {"NAFNET", "FBCNN"}:
        from .inference import select_cuda_restoration_tile_size

        rule = _find_rule("NAFNet" if arch == "NAFNET" else "FBCNN", "tile_size")
        if _rule_matches(rule, resolved, also_disable_envs=(DISABLE_CUDA_RESTORE_DEFAULTS_ENV,)):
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


def select_cuda_tile_queue(
    device: torch.device | str | None = None,
    *,
    info: CudaDeviceInfo | None = None,
) -> bool:
    """Whether tiled GPU ahead-of-time queueing is enabled on CUDA/ROCm.

    Explicit ``LOCALSR_GPU_QUEUE_CUDA=0`` always turns it off and ``=1`` always turns it
    on (including ROCm). When unset, NVIDIA CUDA sm_75+ defaults on (+8.3% L4 / +12% T4,
    bit-identical) unless ``LOCALSR_DISABLE_CUDA_TUNING=1`` is set.
    """
    explicit = _env_flag(GPU_QUEUE_CUDA_SWITCH)
    if explicit is not None:
        return explicit
    rule = _find_rule("tiled_gpu_queue", "queue_tiles")
    resolved = _resolve_info(device, info)
    if _rule_matches(rule, resolved):
        assert resolved is not None
        _log_rule(rule, resolved)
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
