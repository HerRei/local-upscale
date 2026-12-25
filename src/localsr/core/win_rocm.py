"""Disabled-by-default Windows AMD ROCm detection and fallback policy stub.

This module implements the detection, per-architecture gating, and fallback ladder
(``ROCm Windows -> DirectML -> CPU``) designed in ``155-win-amd/DESIGN.md``, for the
measurement script ``scripts/probe_win_rocm.py``. It is strictly disabled by default and
makes no changes to existing runtime selection unless ``LOCALSR_EXPERIMENTAL_WIN_ROCM=1``
is set explicitly. The shipped Windows ROCm edition (windows-x86_64-rocm) does not use it:
its GPU targets and DirectML fallback are in ``windows_rocm.py``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .rocm_env import normalize_rocm_arch

WIN_ROCM_ENABLE_ENV = "LOCALSR_EXPERIMENTAL_WIN_ROCM"

_TRUTHY_ENV_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})

# Release-ready consumer/workstation RDNA2-RDNA4 architectures on Windows per
# ROCm/TheRock SUPPORTED_GPUS.md (checked 2026-12-16) and stable.repo.amd.com/rocm/whl-next/.
_RDNA4_ARCHES: frozenset[str] = frozenset({"gfx1200", "gfx1201"})
_RDNA3_5_ARCHES: frozenset[str] = frozenset({"gfx1150", "gfx1151", "gfx1152", "gfx1153"})
_RDNA3_ARCHES: frozenset[str] = frozenset({"gfx1100", "gfx1101", "gfx1102", "gfx1103"})
_RDNA2_ARCHES: frozenset[str] = frozenset(
    {"gfx1030", "gfx1031", "gfx1032", "gfx1033", "gfx1034", "gfx1035", "gfx1036"}
)
_RDNA1_ARCHES: frozenset[str] = frozenset({"gfx1010", "gfx1011", "gfx1012"})
_GCN_CDNA_BLOCKED_ARCHES: frozenset[str] = frozenset(
    {"gfx900", "gfx906", "gfx90c", "gfx908", "gfx90a"}
)

WIN_ROCM_RELEASE_READY_ARCHES: frozenset[str] = (
    _RDNA4_ARCHES | _RDNA3_5_ARCHES | _RDNA3_ARCHES | _RDNA2_ARCHES
)
WIN_ROCM_BLOCKED_ARCHES: frozenset[str] = _RDNA1_ARCHES | _GCN_CDNA_BLOCKED_ARCHES | {"gfx117x"}

# Models that have a DirectML/ONNX fallback path on Windows.
DIRECTML_MODEL_KINDS: frozenset[str] = frozenset(
    {
        "spandrel_image",
        "photo_sr",
        "span",
        "pulse",
        "esrgan",
        "fbcnn",
        "nafnet",
        "nerve",
        "heart",
    }
)


@dataclass(frozen=True)
class WinRocmArchStatus:
    """Windows ROCm eligibility and AOTriton status for one normalized ``gfx*`` target."""

    arch: str | None
    family: str
    release_ready: bool
    aotriton_supported: bool
    reason: str


@dataclass(frozen=True)
class WinRocmDevice:
    """One ROCm GPU reported by ``torch.cuda`` with its Windows eligibility classification."""

    index: int
    device_id: str
    name: str
    raw_arch: str
    arch: str | None
    total_memory: int
    free_memory: int
    is_integrated: bool
    status: WinRocmArchStatus


@dataclass(frozen=True)
class WinAmdDecision:
    """Resolved backend on Windows AMD along the ``ROCm -> DirectML -> CPU`` ladder."""

    backend: str
    device_id: str
    arch: str | None
    reason: str
    fallback_chain: tuple[str, ...]


def win_rocm_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Whether the experimental Windows ROCm stub is explicitly opted into."""
    target_env = os.environ if env is None else env
    raw = target_env.get(WIN_ROCM_ENABLE_ENV)
    if raw is None:
        return False
    return raw.strip().lower() in _TRUTHY_ENV_VALUES


def classify_win_rocm_arch(raw_arch: str | None) -> WinRocmArchStatus:
    """Classify a HIP ``gcnArchName`` string for Windows ROCm eligibility."""
    arch = normalize_rocm_arch(raw_arch)
    if arch is None:
        return WinRocmArchStatus(
            arch=None,
            family="unknown",
            release_ready=False,
            aotriton_supported=False,
            reason="unknown_arch",
        )
    if arch in _RDNA4_ARCHES:
        return WinRocmArchStatus(
            arch=arch,
            family="rdna4",
            release_ready=True,
            aotriton_supported=True,
            reason="release_ready",
        )
    if arch in _RDNA3_5_ARCHES:
        return WinRocmArchStatus(
            arch=arch,
            family="rdna3_5",
            release_ready=True,
            aotriton_supported=True,
            reason="release_ready",
        )
    if arch in _RDNA3_ARCHES:
        return WinRocmArchStatus(
            arch=arch,
            family="rdna3",
            release_ready=True,
            aotriton_supported=True,
            reason="release_ready",
        )
    if arch in _RDNA2_ARCHES:
        return WinRocmArchStatus(
            arch=arch,
            family="rdna2",
            release_ready=True,
            aotriton_supported=False,
            reason="release_ready_no_aotriton",
        )
    if arch == "gfx906":
        return WinRocmArchStatus(
            arch=arch,
            family="gcn5_1",
            release_ready=False,
            aotriton_supported=False,
            reason="gfx906_not_release_ready_windows",
        )
    if arch in _RDNA1_ARCHES:
        return WinRocmArchStatus(
            arch=arch,
            family="rdna1",
            release_ready=False,
            aotriton_supported=False,
            reason="rdna1_not_enabled_windows",
        )
    if arch in _GCN_CDNA_BLOCKED_ARCHES or arch in WIN_ROCM_BLOCKED_ARCHES:
        return WinRocmArchStatus(
            arch=arch,
            family="gcn_cdna",
            release_ready=False,
            aotriton_supported=False,
            reason="arch_not_supported_windows",
        )
    return WinRocmArchStatus(
        arch=arch,
        family="unknown",
        release_ready=False,
        aotriton_supported=False,
        reason="unlisted_arch",
    )


def detect_win_rocm_devices(
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
    allow_when_disabled: bool = False,
    allow_non_windows: bool = False,
) -> list[WinRocmDevice]:
    """Detect ROCm GPUs via ``torch.cuda.get_device_properties(i).gcnArchName``.

    Returns an empty list without importing ``torch`` unless ``LOCALSR_EXPERIMENTAL_WIN_ROCM=1``
    is set or ``allow_when_disabled=True`` is explicitly passed (used by the probe script).
    """
    if not allow_when_disabled and not win_rocm_enabled(env):
        return []
    effective_platform = sys.platform if platform is None else platform
    if not allow_non_windows and effective_platform != "win32":
        return []

    if torch_module is None:
        try:
            import torch as mod
        except ImportError:
            return []
    else:
        mod = torch_module

    if not getattr(getattr(mod, "version", None), "hip", None):
        return []
    try:
        if not mod.cuda.is_available():
            return []
        count = int(mod.cuda.device_count())
    except (RuntimeError, AssertionError, AttributeError, OSError):
        return []

    devices: list[WinRocmDevice] = []
    for index in range(max(0, count)):
        try:
            props = mod.cuda.get_device_properties(index)
            free_mem, total_mem = mod.cuda.mem_get_info(index)
        except (RuntimeError, AssertionError, AttributeError, OSError):
            continue
        raw_arch = str(getattr(props, "gcnArchName", "") or "")
        status = classify_win_rocm_arch(raw_arch)
        devices.append(
            WinRocmDevice(
                index=index,
                device_id=f"cuda:{index}",
                name=str(getattr(props, "name", f"ROCm Device {index}") or f"ROCm Device {index}"),
                raw_arch=raw_arch,
                arch=status.arch,
                total_memory=int(total_mem or getattr(props, "total_memory", 0) or 0),
                free_memory=int(free_mem or 0),
                is_integrated=bool(getattr(props, "is_integrated", False)),
                status=status,
            )
        )
    return devices


def resolve_win_amd_backend(
    *,
    model_kind: str,
    rocm_devices: Sequence[WinRocmDevice],
    directml_available: bool,
    directml_device_index: int = 0,
    env: Mapping[str, str] | None = None,
    allow_when_disabled: bool = False,
) -> WinAmdDecision:
    """Resolve ``ROCm Windows -> DirectML -> CPU`` for one model kind and device list."""
    enabled = allow_when_disabled or win_rocm_enabled(env)
    rejected_arch: str | None = None
    skip_reason = "win_rocm_disabled"

    if enabled:
        for device in rocm_devices:
            if device.status.release_ready:
                return WinAmdDecision(
                    backend="rocm",
                    device_id=device.device_id,
                    arch=device.arch,
                    reason="rocm_windows_eligible",
                    fallback_chain=("rocm", "directml", "cpu"),
                )
        if rocm_devices:
            rejected_arch = rocm_devices[0].arch
            skip_reason = rocm_devices[0].status.reason
        else:
            skip_reason = "no_rocm_device"

    if directml_available and model_kind.strip().lower() in DIRECTML_MODEL_KINDS:
        return WinAmdDecision(
            backend="directml",
            device_id=f"directml:{directml_device_index}",
            arch=rejected_arch,
            reason=f"fallback_directml:{skip_reason}",
            fallback_chain=("directml", "cpu"),
        )
    return WinAmdDecision(
        backend="cpu",
        device_id="cpu",
        arch=rejected_arch,
        reason=f"fallback_cpu:{skip_reason}",
        fallback_chain=("cpu",),
    )
