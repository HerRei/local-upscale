"""Linux CUDA/ROCm Triton capability probing and persistent on-disk compile caches.

Standard library only at import time so worker startup can configure persistent
``TRITON_CACHE_DIR`` and ``TORCHINDUCTOR_CACHE_DIR`` paths before ``torch`` or
``triton`` load, matching :mod:`localsr.core.rocm_env`.

Design rules:
- Off switch: ``LOCALSR_DISABLE_TRITON=1`` disables all Triton kernels and Inductor/Triton
  compilation everywhere, falling back automatically to the eager PyTorch path.
- Capability probe: requires Triton importable, a supported GPU architecture (no ROCm
  ``gfx906`` / pre-RDNA2; no CUDA compute capability < 7.0 such as ``sm_60`` Pascal), and
  either a usable host C compiler (for Triton's launcher stub) or an explicitly provided
  pre-populated cache directory (``LOCALSR_PREPOPULATED_TRITON_CACHE``).
- Persistent cache: keyed by ``(torch, triton, driver/HIP/CUDA, GPU arch)`` so first-job
  compile costs are paid at most once per software/hardware configuration. Explicit user
  ``TRITON_CACHE_DIR`` / ``TORCHINDUCTOR_CACHE_DIR`` settings always win.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import sys
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from localsr.core.rocm_env import (
    GFX906_ARCH,
    kfd_visible_rocm_arches,
    normalize_rocm_arch,
    rocm_gfx_arch,
)

DISABLE_TRITON_ENV = "LOCALSR_DISABLE_TRITON"
ENABLE_TRITON_KERNELS_ENV = "LOCALSR_ENABLE_TRITON_KERNELS"
TRITON_CACHE_ROOT_ENV = "LOCALSR_TRITON_CACHE_ROOT"
PREPOPULATED_CACHE_ENV = "LOCALSR_PREPOPULATED_TRITON_CACHE"

TRITON_CACHE_DIR_ENV = "TRITON_CACHE_DIR"
INDUCTOR_CACHE_DIR_ENV = "TORCHINDUCTOR_CACHE_DIR"
INDUCTOR_FX_GRAPH_CACHE_ENV = "TORCHINDUCTOR_FX_GRAPH_CACHE"
INDUCTOR_AUTOGRAD_CACHE_ENV = "TORCHINDUCTOR_AUTOGRAD_CACHE"

# ROCm architectures supported by Triton 3.x (RDNA2/3/3.5/4 and CDNA2/3/4).
# gfx906 (Radeon VII / Vega 20) is explicitly excluded: Triton/Inductor LLVM passes fail on it.
SUPPORTED_ROCM_TRITON_ARCHES: tuple[str, ...] = (
    "gfx90a",
    "gfx942",
    "gfx950",
    "gfx103x",
    "gfx110x",
    "gfx115x",
    "gfx120x",
)
MIN_CUDA_COMPUTE_CAPABILITY: tuple[int, int] = (7, 0)

_TRUTHY_ENV_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY_ENV_VALUES: frozenset[str] = frozenset({"0", "false", "no", "off"})
_SAFE_TOKEN_RE = re.compile(r"[^a-z0-9._-]+")


@dataclass(frozen=True)
class TritonCapability:
    """Result of probing whether Triton kernels can compile and run on a target device."""

    usable: bool
    reason: str
    backend: str
    arch: str | None = None
    triton_version: str | None = None
    compiler: str | None = None
    precompiled_cache: str | None = None


def is_triton_disabled(env: Mapping[str, str] | None = None) -> bool:
    """Return True when ``LOCALSR_DISABLE_TRITON`` explicitly disables Triton."""
    target_env = os.environ if env is None else env
    raw = target_env.get(DISABLE_TRITON_ENV, "").strip().lower()
    return raw in _TRUTHY_ENV_VALUES


def triton_kernels_opted_in(env: Mapping[str, str] | None = None) -> bool:
    """Return whether custom Triton fused kernels are enabled in production paths.

    Phase 1 keeps custom Triton kernels opt-in (``LOCALSR_ENABLE_TRITON_KERNELS=1``)
    until Phase 2 AMD/CUDA measurements confirm wins on real weights, while
    ``LOCALSR_DISABLE_TRITON=1`` always forces them off.
    """
    target_env = os.environ if env is None else env
    if is_triton_disabled(target_env):
        return False
    raw = target_env.get(ENABLE_TRITON_KERNELS_ENV, "").strip().lower()
    return raw in _TRUTHY_ENV_VALUES


def installed_triton_version() -> str | None:
    """Return installed Triton version without importing ``triton``, or None if absent."""
    if "triton" in sys.modules:
        mod = sys.modules["triton"]
        if mod is None:
            return None
        ver = getattr(mod, "__version__", None)
        if ver:
            return str(ver)
    if find_spec("triton") is None:
        return None
    for dist_name in ("triton", "triton-rocm", "pytorch-triton", "pytorch-triton-rocm"):
        try:
            return version(dist_name)
        except PackageNotFoundError:
            continue
    return "installed"


def _installed_torch_version(torch_module: Any = None) -> str:
    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is not None:
        ver = getattr(mod, "__version__", None)
        if ver:
            return str(ver)
    try:
        return version("torch")
    except PackageNotFoundError:
        return "unknown"


def rocm_arch_supports_triton(arch: str | None) -> bool:
    """Return True when a ROCm ``gfx*`` architecture is supported by Triton 3.x."""
    norm = normalize_rocm_arch(arch)
    if norm is None or norm == GFX906_ARCH:
        return False
    for pattern in SUPPORTED_ROCM_TRITON_ARCHES:
        if pattern == norm:
            return True
        if (
            pattern.endswith("x")
            and len(norm) == len(pattern)
            and norm[:-1] == pattern[:-1]
            and norm[-1] in "0123456789abcdef"
        ):
            return True
    return False


def cuda_capability_supports_triton(capability: tuple[int, int] | None) -> bool:
    """Return True for CUDA compute capabilities supported reliably by Triton (>= sm_70)."""
    if capability is None:
        return False
    major, minor = capability
    return (int(major), int(minor)) >= MIN_CUDA_COMPUTE_CAPABILITY


def find_c_compiler(
    *,
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """Locate a C compiler that Triton can invoke to compile its launcher stub."""
    target_env = os.environ if env is None else env
    cc_env = target_env.get("CC", "").strip()
    candidates: list[str] = []
    if cc_env:
        try:
            parts = shlex.split(cc_env)
        except ValueError:
            parts = cc_env.split()
        if parts:
            candidates.append(parts[0])
    candidates.extend(("cc", "gcc", "clang"))
    for name in candidates:
        resolved = which(name)
        if resolved:
            return resolved
    return None


def _prepopulated_cache_dir(env: Mapping[str, str] | None = None) -> str | None:
    target_env = os.environ if env is None else env
    raw = target_env.get(PREPOPULATED_CACHE_ENV, "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    return str(candidate) if candidate.is_dir() else None


def probe_triton_capability(
    *,
    device_type: str,
    backend: str | None = None,
    rocm_arch: str | None = None,
    cuda_capability: tuple[int, int] | None = None,
    triton_version: str | None = None,
    compiler: str | None = None,
    precompiled_cache: str | None = None,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> TritonCapability:
    """Pure capability probe deciding whether Triton can run on the target device."""
    target_env = os.environ if env is None else env
    eff_platform = platform or sys.platform
    eff_backend = (backend or device_type).strip().lower()

    if is_triton_disabled(target_env):
        return TritonCapability(False, "disabled_by_env", eff_backend)

    if device_type != "cuda":
        return TritonCapability(False, "unsupported_device", eff_backend)

    if not triton_version:
        return TritonCapability(False, "triton_not_installed", eff_backend)

    if eff_backend == "rocm":
        norm_arch = normalize_rocm_arch(rocm_arch)
        if not rocm_arch_supports_triton(norm_arch):
            return TritonCapability(
                False,
                "unsupported_rocm_arch",
                eff_backend,
                arch=norm_arch,
                triton_version=triton_version,
            )
        arch_label = norm_arch
    elif eff_backend == "cuda":
        arch_label = (
            f"sm_{cuda_capability[0]}{cuda_capability[1]}" if cuda_capability is not None else None
        )
        if not cuda_capability_supports_triton(cuda_capability):
            return TritonCapability(
                False,
                "unsupported_cuda_arch",
                eff_backend,
                arch=arch_label,
                triton_version=triton_version,
            )
    else:
        return TritonCapability(
            False, "unsupported_backend", eff_backend, triton_version=triton_version
        )

    if not compiler and not precompiled_cache:
        reason = "no_c_compiler" if eff_platform == "linux" else "no_compiler_or_cache"
        return TritonCapability(
            False,
            reason,
            eff_backend,
            arch=arch_label,
            triton_version=triton_version,
        )

    return TritonCapability(
        True,
        "ok",
        eff_backend,
        arch=arch_label,
        triton_version=triton_version,
        compiler=compiler,
        precompiled_cache=precompiled_cache,
    )


def probe_triton_for_device(
    device: Any,
    *,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
    which: Callable[[str], str | None] = shutil.which,
) -> TritonCapability:
    """Inspect a live ``torch.device`` and runtime environment for Triton usability."""
    target_env = os.environ if env is None else env
    device_type = getattr(device, "type", str(device).split(":", 1)[0])
    device_index = getattr(device, "index", None)
    if device_type != "cuda":
        return probe_triton_capability(device_type=device_type, env=target_env)

    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is None:
        return TritonCapability(False, "torch_not_loaded", "cuda")

    is_rocm = bool(getattr(getattr(mod, "version", None), "hip", None))
    backend = "rocm" if is_rocm else "cuda"
    rocm_arch = None
    cuda_cap = None
    try:
        idx = mod.cuda.current_device() if device_index is None else int(device_index)
        if is_rocm:
            rocm_arch = rocm_gfx_arch(idx, torch_module=mod)
        else:
            cuda_cap = tuple(int(v) for v in mod.cuda.get_device_capability(idx))
    except (RuntimeError, AssertionError, AttributeError, ValueError):
        return TritonCapability(False, "device_probe_failed", backend)

    return probe_triton_capability(
        device_type="cuda",
        backend=backend,
        rocm_arch=rocm_arch,
        cuda_capability=cuda_cap,
        triton_version=installed_triton_version(),
        compiler=find_c_compiler(env=target_env, which=which),
        precompiled_cache=_prepopulated_cache_dir(target_env),
        env=target_env,
    )


@lru_cache(maxsize=8)
def _cached_triton_usable(device_str: str, env_key: tuple[str, str, str]) -> bool:
    import torch

    return probe_triton_for_device(torch.device(device_str), torch_module=torch).usable


def is_triton_usable_for_device(device: Any) -> bool:
    """Fast cached capability check for hot kernel dispatch paths."""
    env_key = (
        os.environ.get(DISABLE_TRITON_ENV, ""),
        os.environ.get("CC", ""),
        os.environ.get(PREPOPULATED_CACHE_ENV, ""),
    )
    return _cached_triton_usable(str(device), env_key)


def _sanitize_token(raw: str) -> str:
    cleaned = _SAFE_TOKEN_RE.sub("-", raw.strip().lower()).strip("-")
    return cleaned or "unknown"


def cache_fingerprint(
    *,
    torch_version: str,
    triton_version: str,
    driver_version: str,
    arch: str,
) -> str:
    """Build a filesystem-safe cache directory key from torch/triton/driver/GPU versions."""
    return "-".join(
        (
            f"pt{_sanitize_token(torch_version)}",
            f"tr{_sanitize_token(triton_version)}",
            f"drv{_sanitize_token(driver_version)}",
            _sanitize_token(arch),
        )
    )


def default_triton_cache_root(
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> Path | None:
    """Resolve the persistent cache root on Linux (or when ``LOCALSR_TRITON_CACHE_ROOT`` is set)."""
    target_env = os.environ if env is None else env
    override = target_env.get(TRITON_CACHE_ROOT_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    eff_platform = platform or sys.platform
    if eff_platform != "linux":
        return None
    xdg = target_env.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "localsr" / "triton-cache"


def triton_cache_decisions(
    *,
    cache_root: Path | None,
    fingerprint: str,
    user_env: Mapping[str, str] | None = None,
    triton_version: str | None = None,
) -> dict[str, str]:
    """Pure decision returning persistent Triton/Inductor cache env vars to set."""
    existing = {} if user_env is None else user_env
    if is_triton_disabled(existing) or not triton_version or cache_root is None:
        return {}
    keyed = cache_root / fingerprint
    updates: dict[str, str] = {}
    if TRITON_CACHE_DIR_ENV not in existing:
        updates[TRITON_CACHE_DIR_ENV] = str(keyed / "triton")
    if INDUCTOR_CACHE_DIR_ENV not in existing:
        updates[INDUCTOR_CACHE_DIR_ENV] = str(keyed / "inductor")
    if INDUCTOR_FX_GRAPH_CACHE_ENV not in existing:
        updates[INDUCTOR_FX_GRAPH_CACHE_ENV] = "1"
    if INDUCTOR_AUTOGRAD_CACHE_ENV not in existing:
        updates[INDUCTOR_AUTOGRAD_CACHE_ENV] = "1"
    return updates


def configure_triton_cache(
    *,
    env: MutableMapping[str, str] | None = None,
    platform: str | None = None,
    kfd_root: Path | None = None,
    torch_module: Any = None,
    triton_version: str | None = None,
    arch: str | None = None,
    driver_version: str | None = None,
) -> dict[str, str]:
    """Configure persistent Triton and TorchInductor on-disk caches on Linux without importing torch.

    Returns the mapping of newly set environment variables. Never overwrites explicit user
    settings and never touches caches on macOS/Windows unless ``LOCALSR_TRITON_CACHE_ROOT`` is set.
    """
    target_env = os.environ if env is None else env
    eff_platform = platform or sys.platform
    cache_root = default_triton_cache_root(env=target_env, platform=eff_platform)
    if cache_root is None:
        return {}
    t_ver = triton_version if triton_version is not None else installed_triton_version()
    if not t_ver:
        return {}
    pt_ver = _installed_torch_version(torch_module)

    eff_arch = arch
    if eff_arch is None and eff_platform == "linux":
        arches = kfd_visible_rocm_arches(kfd_root=kfd_root, env=target_env)
        if arches:
            eff_arch = "_".join(sorted(set(arches)))
    if eff_arch is None:
        eff_arch = "gpu"

    eff_driver = driver_version
    if eff_driver is None:
        local_tag = pt_ver.partition("+")[2]
        eff_driver = local_tag if local_tag else "default"

    fp = cache_fingerprint(
        torch_version=pt_ver,
        triton_version=t_ver,
        driver_version=eff_driver,
        arch=eff_arch,
    )
    decisions = triton_cache_decisions(
        cache_root=cache_root,
        fingerprint=fp,
        user_env=target_env,
        triton_version=t_ver,
    )
    for key, val in decisions.items():
        target_env[key] = val
    return decisions


def torch_compile_supported_for_device(device: Any, *, torch_module: Any = None) -> bool:
    """Whether ``torch.compile`` / Inductor may be attempted on ``device``.

    Returns ``False`` up front on ROCm ``gfx906`` (Radeon VII / Vega 20), where Inductor
    fails for every tested model (16 Dec 2026 measurements), avoiding per-job compile
    attempts and fallbacks. Leaves all other GPUs unchanged.
    """
    if isinstance(device, str):
        device_type, _, rest = device.strip().lower().partition(":")
        try:
            device_index: int | None = int(rest) if rest else None
        except ValueError:
            device_index = None
    else:
        device_type = str(getattr(device, "type", "")).strip().lower()
        raw_index = getattr(device, "index", None)
        device_index = raw_index if isinstance(raw_index, int) else None
    if device_type != "cuda":
        return True
    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is None or not getattr(getattr(mod, "version", None), "hip", None):
        return True
    return rocm_gfx_arch(device_index, torch_module=mod) != GFX906_ARCH


def _warmup_dtype(cap: TritonCapability, *, torch_module: Any = None) -> Any:
    """Choose half-precision warmup dtype for Triton kernels without picking BF16 on gfx906."""
    mod = torch_module
    if mod is None:
        import torch as mod

    if cap.backend == "rocm":
        return mod.float16 if cap.arch == GFX906_ARCH else mod.bfloat16
    return mod.float16 if cap.arch == "sm_70" else mod.bfloat16


def warmup_triton_kernels(device: Any, *, stop_event: Any = None) -> bool:
    """Compile LocalSR's tiny fused Triton kernels into the persistent cache during idle/prepare.

    Runs only when Triton is usable for ``device`` and ``stop_event`` is not set.
    Returns True if warmup compiled/loaded kernels, False if skipped or failed cleanly.
    """
    if stop_event is not None and stop_event.is_set():
        return False
    cap = probe_triton_for_device(device)
    if not cap.usable:
        return False
    try:
        import torch

        from localsr.core.triton_kernels import (
            triton_group_silu,
            triton_rms_silu,
            triton_rmsnorm_lastdim,
        )

        with torch.inference_mode():
            if stop_event is not None and stop_event.is_set():
                return False
            x_rms = torch.zeros((1, 96, 8, 8), device=device, dtype=torch.float32)
            g_rms = torch.ones((96, 1, 1), device=device, dtype=torch.float32)
            triton_rms_silu(x_rms, g_rms, 96**0.5, force=True)

            if stop_event is not None and stop_event.is_set():
                return False
            dtype = _warmup_dtype(cap, torch_module=torch)
            x_gn = torch.zeros((1, 128, 8, 8), device=device, dtype=dtype)
            w_gn = torch.ones((128,), device=device, dtype=dtype)
            b_gn = torch.zeros((128,), device=device, dtype=dtype)
            triton_group_silu(x_gn, w_gn, b_gn, 32, 1e-6, force=True)

            if stop_event is not None and stop_event.is_set():
                return False
            x_ld = torch.zeros((1, 8, 64), device=device, dtype=dtype)
            w_ld = torch.ones((64,), device=device, dtype=dtype)
            triton_rmsnorm_lastdim(x_ld, w_ld, 1e-6, force=True)
        return True
    except Exception:  # noqa: BLE001
        return False
