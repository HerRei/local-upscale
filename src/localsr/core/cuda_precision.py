"""Shared CUDA/ROCm native BF16 detection, per-engine fallback policy, and output guards.

PyTorch's ``torch.cuda.is_bf16_supported()`` defaults to ``including_emulation=True``, so it
returns ``True`` on NVIDIA Turing cards (``sm_75``: T4, RTX 20xx, GTX 16xx) where BF16 GEMMs
are software-emulated at ~2.5 TFLOPS vs ~24.9 TFLOPS FP16. On ROCm/HIP builds,
``torch.cuda.is_bf16_supported(including_emulation=False)`` unconditionally returns ``True``
without checking the architecture, even on Vega 20 (``gfx906`` / Radeon VII) and RDNA1/2
(``gfx101x`` / ``gfx103x``), which lack native BF16 matrix instructions.

This module provides:
- ``rocm_arch_has_native_bf16`` / ``cuda_supports_native_bf16``: hardware BF16 detection;
- ``choose_cuda_bf16_dtype``: per-engine CUDA/ROCm dtype choice, restricting FP16 fallback to
  models verified safe in FP16 with real weights and exposing env switches for PyTorch 2.15
  re-measurement;
- ``validate_model_output``: rejects non-finite (NaN/Inf) or collapsed constant outputs.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from typing import Any

from localsr.core import rocm_env

NON_NATIVE_BF16_ENV = "LOCALSR_CUDA_NON_NATIVE_BF16"

# CDNA (gfx908 MI100, gfx90a MI200, gfx94x MI300, gfx95x CDNA4) has native BF16 MFMA.
# RDNA3/3.5/4 (gfx11xx, gfx12xx, and future >=11xx) has native BF16 WMMA.
# Vega (gfx900/906 Radeon VII), Polaris (gfx8xx), and RDNA1/2 (gfx101x/103x) do not.
_ROCM_CDNA_BF16_EXACT = frozenset({"gfx908", "gfx90a"})
_ROCM_CDNA_BF16_RE = re.compile(r"^gfx9[4-9][0-9a-f]$")
_ROCM_TWO_DIGIT_MAJOR_RE = re.compile(r"^gfx(\d{2})[0-9a-f]{2}$")


def rocm_arch_has_native_bf16(arch: str | None) -> bool | None:
    """Whether a ROCm ``gfx*`` architecture has native hardware BF16 matrix instructions.

    Returns ``None`` when ``arch`` is missing or unrecognised so callers can fall back to
    PyTorch's capability query.
    """
    norm = rocm_env.normalize_rocm_arch(arch)
    if norm is None:
        return None
    if norm in _ROCM_CDNA_BF16_EXACT or _ROCM_CDNA_BF16_RE.fullmatch(norm):
        return True
    match = _ROCM_TWO_DIGIT_MAJOR_RE.fullmatch(norm)
    if match is not None:
        return int(match.group(1)) >= 11
    return False


def _torch_mod(torch_module: Any = None) -> Any:
    if torch_module is not None:
        return torch_module
    loaded = sys.modules.get("torch")
    if loaded is not None:
        return loaded
    import torch

    return torch


def _is_hip(mod: Any) -> bool:
    return bool(getattr(getattr(mod, "version", None), "hip", None))


def _call_is_bf16_supported(mod: Any, *, including_emulation: bool) -> bool:
    try:
        return bool(mod.cuda.is_bf16_supported(including_emulation=including_emulation))
    except TypeError:
        # Older PyTorch or zero-arg test stubs that do not accept including_emulation.
        raw = bool(mod.cuda.is_bf16_supported())
        if not raw or including_emulation:
            return raw
        if not _is_hip(mod):
            try:
                if mod.cuda.is_available():
                    props = mod.cuda.get_device_properties(mod.cuda.current_device())
                    return int(getattr(props, "major", 0)) >= 8
            except (RuntimeError, AssertionError, AttributeError):
                pass
        return raw


def _cuda_device_context(mod: Any, dev: Any):
    """Select ``dev`` when an explicit CUDA device index is given; no-op on ROCm or default index."""
    import contextlib

    if _is_hip(mod) or dev.index is None:
        return contextlib.nullcontext()
    return mod.cuda.device(dev)


def _is_gfx906(mod: Any, dev: Any) -> bool:
    return (
        _is_hip(mod) and rocm_env.rocm_gfx_arch(dev.index, torch_module=mod) == rocm_env.GFX906_ARCH
    )


def _native_bf16_on_current_device(mod: Any, dev: Any) -> bool:
    if _is_hip(mod):
        arch = rocm_env.rocm_gfx_arch(dev.index, torch_module=mod)
        arch_native = rocm_arch_has_native_bf16(arch)
        if arch_native is False:
            return False
        return _call_is_bf16_supported(mod, including_emulation=False)
    return _call_is_bf16_supported(mod, including_emulation=False)


def cuda_supports_native_bf16(
    device: str | Any = "cuda",
    *,
    torch_module: Any = None,
) -> bool:
    """Whether ``device`` (CUDA or ROCm) has native hardware BF16 (excluding emulation)."""
    mod = _torch_mod(torch_module)
    dev = mod.device(device)
    if dev.type != "cuda":
        return False
    with _cuda_device_context(mod, dev):
        return _native_bf16_on_current_device(mod, dev)


def _parse_dtype_override(
    raw: str,
    *,
    source_name: str,
    fp16_safe: bool,
    mod: Any,
    allow_emulated_token: bool = False,
) -> Any | None:
    token = raw.strip().lower()
    if not token or token == "auto":
        return None
    if token in {"fp16", "float16"}:
        if not fp16_safe:
            raise ValueError(
                f"{source_name}={raw!r} requested float16, which is not safe in float16 for this model."
            )
        return mod.float16
    if token in {"fp32", "float32"}:
        return mod.float32
    if token in {"bf16", "bfloat16"} or (allow_emulated_token and token == "emulated"):
        return mod.bfloat16
    raise ValueError(f"Unrecognised dtype override {source_name}={raw!r}.")


def choose_cuda_bf16_dtype(
    device: str | Any = "cuda",
    *,
    fp16_safe: bool,
    allow_emulated_bf16: bool = False,
    env_var: str | None = None,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
) -> Any:
    """Choose the CUDA/ROCm compute dtype for a BF16-native model.

    Rules:
    - Devices with native hardware BF16 (NVIDIA ``sm_80+``; ROCm CDNA ``gfx908``/``gfx90a``/
      ``gfx94x``/``gfx95x`` and RDNA3/4 ``gfx11xx``/``gfx12xx``) run ``torch.bfloat16``.
    - Devices without native BF16 (NVIDIA Turing/Volta/Pascal ``sm < 8.0``; ROCm ``gfx906``
      Radeon VII and RDNA1/2 ``gfx101x``/``gfx103x``):
      - ``fp16_safe=True`` (proven safe with real weights): ``torch.float16``.
      - ``fp16_safe=False`` (overflows or unproven in FP16): never ``torch.float16``. Uses
        ``torch.float32`` by default, or emulated ``torch.bfloat16`` when
        ``allow_emulated_bf16=True`` and the device supports BF16 emulation (never on ROCm
        ``gfx906``, where emulated BF16 is 8-85x slower and broken, and falling back to
        ``torch.float32`` on devices with no BF16 support at all, e.g. Pascal ``sm_61``).
    - ``env_var`` (per-engine override, e.g. ``LOCALSR_FLASHVSR_TORCH_DTYPE``) and
      ``LOCALSR_CUDA_NON_NATIVE_BF16`` (global fallback switch: ``auto`` / ``emulated`` /
      ``fp32``) let callers flip defaults without code edits.
    """
    mod = _torch_mod(torch_module)
    dev = mod.device(device)
    if dev.type != "cuda":
        raise ValueError(f"choose_cuda_bf16_dtype expects a CUDA/ROCm device, got {device!r}.")

    target_env = os.environ if env is None else env
    if env_var:
        raw_engine = target_env.get(env_var)
        if raw_engine is not None:
            forced = _parse_dtype_override(
                raw_engine,
                source_name=env_var,
                fp16_safe=fp16_safe,
                mod=mod,
                allow_emulated_token=True,
            )
            if forced is not None:
                return forced

    if cuda_supports_native_bf16(dev, torch_module=mod):
        return mod.bfloat16

    raw_global = target_env.get(NON_NATIVE_BF16_ENV)
    if raw_global is not None:
        override = _parse_dtype_override(
            raw_global,
            source_name=NON_NATIVE_BF16_ENV,
            fp16_safe=fp16_safe,
            mod=mod,
            allow_emulated_token=True,
        )
        if override is not None:
            if override == mod.bfloat16:
                with _cuda_device_context(mod, dev):
                    if not _call_is_bf16_supported(mod, including_emulation=True):
                        return mod.float32
            return override

    if fp16_safe:
        return mod.float16
    if allow_emulated_bf16 and not _is_gfx906(mod, dev):
        with _cuda_device_context(mod, dev):
            if _call_is_bf16_supported(mod, including_emulation=True):
                return mod.bfloat16
    return mod.float32


def _min_max_and_size(value: Any) -> tuple[float, float, int]:
    """Return ``(min, max, numel)`` for a torch Tensor, numpy ndarray, or PIL Image."""
    if hasattr(value, "numel") and hasattr(value, "min"):
        count = int(value.numel())
        if count == 0:
            return 0.0, 0.0, 0
        return float(value.min().item()), float(value.max().item()), count
    import numpy as np

    arr = np.asarray(value)
    if arr.size == 0:
        return 0.0, 0.0, 0
    return float(arr.min()), float(arr.max()), int(arr.size)


def validate_model_output(
    output: Any,
    *,
    source: Any = None,
    label: str = "Model",
) -> None:
    """Raise ``RuntimeError`` when ``output`` contains NaN/Inf or collapsed to a constant image.

    Non-finite values are always rejected. Constant outputs (every element identical) are
    rejected whenever ``source`` is omitted, ``source`` has non-zero pixel variance, or a
    non-black constant input collapsed to all-zero output (the FP16 overflow failure mode).
    """
    if hasattr(output, "numel") and hasattr(output, "min"):
        mod = _torch_mod()
        if not bool(mod.isfinite(output).all().item()):
            raise RuntimeError(
                f"{label} produced non-finite output (NaN or Inf), likely due to numerical overflow."
            )
        out_min, out_max, count = _min_max_and_size(output)
    else:
        import numpy as np

        arr = np.asarray(output)
        if not bool(np.isfinite(arr).all()):
            raise RuntimeError(
                f"{label} produced non-finite output (NaN or Inf), likely due to numerical overflow."
            )
        out_min, out_max, count = _min_max_and_size(arr)

    if count <= 1 or out_min != out_max:
        return

    if source is None:
        raise RuntimeError(
            f"{label} produced a constant output (all pixels equal to {out_min:g}), "
            "likely due to numerical overflow."
        )

    src_min, src_max, src_count = _min_max_and_size(source)
    if src_count <= 1 or src_min != src_max or (out_min == 0.0 and src_max > 0.0):
        raise RuntimeError(
            f"{label} produced a constant output (all pixels equal to {out_min:g}), "
            "likely due to numerical overflow."
        )
