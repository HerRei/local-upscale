"""Unified Linux CUDA/ROCm Triton capability probing, persistent caches, and safe compilation.

Standard library only at import time so worker startup can configure persistent
``TRITON_CACHE_DIR`` and ``TORCHINDUCTOR_CACHE_DIR`` paths before ``torch`` or
``triton`` load, matching :mod:`localsr.core.rocm_env`.

Design rules:
- Off switches: ``LOCALSR_DISABLE_TRITON=1`` disables all Triton kernels and
  Inductor/Triton compilation everywhere; ``LOCALSR_DISABLE_COMPILE=1`` and
  ``LOCALSR_TRITON_COMPILE=0`` disable compilation, falling back to eager.
- Capability probe: requires Triton importable, a supported GPU architecture
  (NVIDIA ``sm_80+`` per Triton 3.3+/3.7's Ampere+ floor; ROCm RDNA2/3/3.5/4
  and CDNA2/3/4, explicitly excluding ``gfx906``), and either a host C compiler
  (for Triton's launcher stub) or an explicitly provided pre-populated cache
  directory (``LOCALSR_PREPOPULATED_TRITON_CACHE``).
- Persistent cache: keyed by ``(torch, triton, driver/HIP/CUDA, GPU arch)`` so
  compile costs are paid at most once per software/hardware configuration.
  Explicit user ``TRITON_CACHE_DIR`` / ``TORCHINDUCTOR_CACHE_DIR`` settings
  always win.
- Prepare-time trial compile: ``safe_compile_module`` catches Dynamo guard
  ``AssertionError``s, ROCm ``aten.convolution`` ``TypeError``s, Inductor
  ``CantSplit`` errors, and non-finite outputs, restores eager state, never
  fails a user job, and caches the per-model verdict on disk.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass, replace
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, distributions, version
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from localsr.core.cuda_policy import TRITON_MIN_CUDA_CAPABILITY
from localsr.core.rocm_env import (
    GFX906_ARCH,
    kfd_visible_rocm_arches,
    normalize_rocm_arch,
    rocm_gfx_arch,
)

logger = logging.getLogger(__name__)

DISABLE_TRITON_ENV = "LOCALSR_DISABLE_TRITON"
DISABLE_COMPILE_ENV = "LOCALSR_DISABLE_COMPILE"
ENABLE_COMPILE_ENV = "LOCALSR_TRITON_COMPILE"
ENABLE_TRITON_KERNELS_ENV = "LOCALSR_ENABLE_TRITON_KERNELS"
TRITON_CACHE_ROOT_ENV = "LOCALSR_TRITON_CACHE_ROOT"
PREPOPULATED_CACHE_ENV = "LOCALSR_PREPOPULATED_TRITON_CACHE"
EXTERNAL_RUNTIME_ENV = "LOCALSR_TRITON_RUNTIME_DIR"

TRITON_CACHE_DIR_ENV = "TRITON_CACHE_DIR"
INDUCTOR_CACHE_DIR_ENV = "TORCHINDUCTOR_CACHE_DIR"
INDUCTOR_FX_GRAPH_CACHE_ENV = "TORCHINDUCTOR_FX_GRAPH_CACHE"
INDUCTOR_AUTOGRAD_CACHE_ENV = "TORCHINDUCTOR_AUTOGRAD_CACHE"

VERDICT_SCHEMA_VERSION = 1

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
MIN_CUDA_COMPUTE_CAPABILITY: tuple[int, int] = TRITON_MIN_CUDA_CAPABILITY

_TRUTHY_ENV_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY_ENV_VALUES: frozenset[str] = frozenset({"", "0", "false", "no", "off"})
_SAFE_TOKEN_RE = re.compile(r"[^a-z0-9._-]+")


@dataclass(frozen=True)
class TritonCapability:
    """Result of probing whether Triton kernels/Inductor can compile and run on a device."""

    usable: bool
    reason: str
    backend: str
    arch: str | None = None
    triton_version: str | None = None
    compiler: str | None = None
    precompiled_cache: str | None = None


@dataclass(frozen=True)
class CompileOutcome:
    """Outcome of a prepare-time trial compilation attempt."""

    module: Any
    compiled: bool
    status: str
    reason: str
    cached: bool
    compile_seconds: float


def log_cuda_path(model_logger: logging.Logger, message: str, *args: str) -> None:
    """Emit a support diagnostic even in the frozen worker without INFO logging configured."""
    if model_logger.isEnabledFor(logging.INFO) and model_logger.hasHandlers():
        model_logger.info(message, *args)
    else:
        print(message % args, file=sys.stderr, flush=True)


def is_triton_disabled(env: Mapping[str, str] | None = None) -> bool:
    """Return True when ``LOCALSR_DISABLE_TRITON`` explicitly disables Triton."""
    target_env = os.environ if env is None else env
    raw = target_env.get(DISABLE_TRITON_ENV, "").strip().lower()
    return raw in _TRUTHY_ENV_VALUES


def compile_disabled_reason(env: Mapping[str, str] | None = None) -> str | None:
    """Return a non-empty reason string when env switches disable Triton/Inductor compile."""
    target_env = os.environ if env is None else env
    if is_triton_disabled(target_env):
        return "disabled_by_env"
    raw_disable = target_env.get(DISABLE_COMPILE_ENV)
    if raw_disable is not None and raw_disable.strip().lower() in _TRUTHY_ENV_VALUES:
        return f"disabled_by_{DISABLE_COMPILE_ENV}"
    raw_enable = target_env.get(ENABLE_COMPILE_ENV)
    if raw_enable is not None and raw_enable.strip().lower() in _FALSY_ENV_VALUES:
        return f"disabled_by_{ENABLE_COMPILE_ENV}"
    return None


def triton_kernels_opted_in(env: Mapping[str, str] | None = None) -> bool:
    """Return whether custom Triton fused kernels are enabled in production paths.

    Custom Triton kernels stay opt-in (``LOCALSR_ENABLE_TRITON_KERNELS=1``)
    until real-weight GPU measurements confirm wins, while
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
    for dist_name in (
        "triton",
        "triton-rocm",
        "pytorch-triton",
        "pytorch-triton-rocm",
        "triton-windows",
    ):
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


def configure_external_triton_runtime() -> bool:
    """Opt in to a separately installed matching Triton wheel for a frozen CUDA worker.

    The application never downloads or redistributes the external wheel or its
    compiler tools. Append only the explicitly supplied directory, before Torch
    is imported, so packaged dependencies retain priority.
    """
    raw = os.environ.get(EXTERNAL_RUNTIME_ENV, "").strip()
    if (
        not raw
        or not getattr(sys, "frozen", False)
        or sys.platform not in ("linux", "win32")
        or _installed_torch_version() != "2.15.0+cu132"
        or compile_disabled_reason() is not None
    ):
        return False
    root = Path(raw).expanduser()
    if not root.is_absolute() or not (root / "triton" / "__init__.py").is_file():
        logger.warning("External Triton runtime is missing: %s", root)
        return False
    package, expected = (
        ("triton-windows", "3.9.0.post30") if sys.platform == "win32" else ("triton", "3.9.0")
    )
    root = root.resolve()
    if not any(
        (dist.metadata.get("Name") or "").lower().replace("_", "-") == package
        and dist.version == expected
        for dist in distributions(path=[str(root)])
    ):
        logger.warning("External Triton runtime needs %s==%s", package, expected)
        return False
    if str(root) not in sys.path:
        sys.path.append(str(root))
    # Inductor's compile workers run Python subprocesses. The frozen executable
    # is the LocalSR worker, not a general Python interpreter.
    os.environ.setdefault("TORCHINDUCTOR_COMPILE_THREADS", "1")
    log_cuda_path(logger, "External CUDA Triton runtime: %s", f"{package}=={expected}")
    return True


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
    """Return True for CUDA compute capabilities supported by Triton 3.3+ (>= sm_80)."""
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
        # A Windows compiler path commonly contains spaces and backslashes.
        if Path(cc_env.strip('"')).is_file():
            return cc_env.strip('"')
        try:
            parts = shlex.split(cc_env)
        except ValueError:
            parts = cc_env.split()
        if parts:
            candidates.append(parts[0])
    candidates.extend(("cc", "gcc", "clang"))
    if sys.platform == "win32":
        candidates.extend(("cl", "tcc", "clang-cl"))
    for name in candidates:
        resolved = which(name)
        if resolved:
            return resolved
        if name == cc_env and Path(name).is_file():
            return name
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
    allow_cuda_turing: bool = False,
) -> TritonCapability:
    """Pure capability probe deciding whether Triton can run on the target device.

    FlashVSR's direct sparse kernel is the only caller allowed to opt into sm_75;
    the general Inductor compile policy keeps its sm_80 floor.
    """
    target_env = os.environ if env is None else env
    eff_platform = platform or sys.platform
    eff_backend = (backend or device_type).strip().lower()

    disabled = compile_disabled_reason(target_env)
    if disabled is not None:
        return TritonCapability(False, disabled, eff_backend)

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
        if not cuda_capability_supports_triton(cuda_capability) and not (
            allow_cuda_turing and cuda_capability == (7, 5)
        ):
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
    triton_version: str | None = ...,  # type: ignore[assignment]
    compiler: str | None = ...,  # type: ignore[assignment]
    platform: str | None = None,
    allow_cuda_turing: bool = False,
) -> TritonCapability:
    """Inspect a live ``torch.device`` (or device string) and runtime env for Triton usability."""
    target_env = os.environ if env is None else env
    if isinstance(device, str):
        parts = device.split(":", 1)
        device_type = parts[0]
        device_index: int | None = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else None
    else:
        device_type = getattr(device, "type", str(device).split(":", 1)[0])
        device_index = getattr(device, "index", None)

    if device_type != "cuda":
        return probe_triton_capability(device_type=device_type, env=target_env, platform=platform)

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

    t_ver = installed_triton_version() if triton_version is ... else triton_version
    cc_path = find_c_compiler(env=target_env, which=which) if compiler is ... else compiler
    cap = probe_triton_capability(
        device_type="cuda",
        backend=backend,
        rocm_arch=rocm_arch,
        cuda_capability=cuda_cap,
        triton_version=t_ver,
        compiler=cc_path,
        precompiled_cache=_prepopulated_cache_dir(target_env),
        env=target_env,
        platform=platform,
        allow_cuda_turing=allow_cuda_turing,
    )
    # A discoverable package alone does not guarantee a working Inductor GPU backend.
    # Keep the ROCm probe and explicitly supplied capability inputs as before.
    if cap.usable and backend == "cuda" and triton_version is ...:
        try:
            from torch.utils._triton import has_triton

            available = has_triton()
        except (ImportError, OSError, RuntimeError, AttributeError, AssertionError):
            available = False
        if not available:
            return replace(cap, usable=False, reason="triton_gpu_backend_unavailable")
    return cap


def torch_compile_supported_for_device(
    device: Any,
    *,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
    which: Callable[[str], str | None] = shutil.which,
    triton_version: str | None = ...,  # type: ignore[assignment]
    compiler: str | None = ...,  # type: ignore[assignment]
    platform: str | None = None,
    require_nvidia_cuda: bool = False,
) -> tuple[bool, str, TritonCapability]:
    """Single device-support choke point for ``torch.compile`` across engines.

    Excludes CPU/MPS, ROCm ``gfx906`` (Radeon VII), NVIDIA ``< sm_80``
    (Pascal/Volta/Turing), missing Triton/C compiler, and env off-switches.
    When ``require_nvidia_cuda=True``, also excludes ROCm backends so NVIDIA-only
    compile policies stay off on AMD until measured.
    """
    cap = probe_triton_for_device(
        device,
        env=env,
        torch_module=torch_module,
        which=which,
        triton_version=triton_version,
        compiler=compiler,
        platform=platform,
    )
    if not cap.usable:
        return False, cap.reason, cap
    if require_nvidia_cuda and cap.backend != "cuda":
        return False, f"non_nvidia_backend:{cap.backend}", cap
    return True, "ok", cap


@lru_cache(maxsize=8)
def _cached_triton_usable(device_str: str, env_key: tuple[str, str, str, str, str]) -> bool:
    import torch

    return probe_triton_for_device(torch.device(device_str), torch_module=torch).usable


def is_triton_usable_for_device(device: Any) -> bool:
    """Fast cached capability check for hot kernel dispatch paths."""
    env_key = (
        os.environ.get(DISABLE_TRITON_ENV, ""),
        os.environ.get(DISABLE_COMPILE_ENV, ""),
        os.environ.get(ENABLE_COMPILE_ENV, ""),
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
    """Resolve the persistent Triton/Inductor cache root inside LocalSR's app cache folder.

    Never writes into the user's home ``~/.triton`` or ``/tmp/torchinductor_*``:
    - Linux: ``$XDG_CACHE_HOME/LocalSR/triton-cache`` (or ``~/.cache/LocalSR/triton-cache``)
    - Windows: ``%LOCALAPPDATA%/LocalSR/triton-cache``
    - macOS: ``None`` (no CUDA/Triton backend; avoids touching ``~/Library/Caches/LocalSR``)
    """
    target_env = os.environ if env is None else env
    override = target_env.get(TRITON_CACHE_ROOT_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    eff_platform = platform or sys.platform
    if eff_platform == "linux":
        xdg = target_env.get("XDG_CACHE_HOME", "").strip()
        base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
        return base / "LocalSR" / "triton-cache"
    if eff_platform == "win32":
        local_app_data = target_env.get("LOCALAPPDATA", "").strip()
        base = (
            Path(local_app_data).expanduser()
            if local_app_data
            else Path.home() / "AppData" / "Local"
        )
        return base / "LocalSR" / "triton-cache"
    return None


def default_verdict_cache_root(
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> Path:
    """Return the persistent directory used to store per-model compile verdicts."""
    root = default_triton_cache_root(env=env, platform=platform)
    if root is not None:
        return root
    return Path(tempfile.gettempdir()) / "localsr-triton-cache"


def triton_cache_decisions(
    *,
    cache_root: Path | None,
    fingerprint: str,
    user_env: Mapping[str, str] | None = None,
    triton_version: str | None = None,
) -> dict[str, str]:
    """Pure decision returning persistent Triton/Inductor cache env vars to set."""
    existing = {} if user_env is None else user_env
    if compile_disabled_reason(existing) is not None or not triton_version or cache_root is None:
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
    torch_version: str | None = None,
    triton_version: str | None = None,
    arch: str | None = None,
    driver_version: str | None = None,
    cache_root: Path | None = None,
    mkdir: bool = False,
) -> dict[str, str]:
    """Configure persistent Triton and TorchInductor on-disk caches without importing torch.

    Returns the mapping of newly set environment variables. Never overwrites explicit user
    settings and never touches caches on macOS/Windows unless ``cache_root`` or
    ``LOCALSR_TRITON_CACHE_ROOT`` is provided.
    """
    target_env = os.environ if env is None else env
    eff_platform = platform or sys.platform
    eff_root = (
        Path(cache_root)
        if cache_root is not None
        else default_triton_cache_root(env=target_env, platform=eff_platform)
    )
    if eff_root is None:
        return {}
    t_ver = triton_version if triton_version is not None else installed_triton_version()
    if not t_ver:
        return {}
    pt_ver = torch_version if torch_version is not None else _installed_torch_version(torch_module)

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
        cache_root=eff_root,
        fingerprint=fp,
        user_env=target_env,
        triton_version=t_ver,
    )
    for key, val in decisions.items():
        target_env[key] = val
        if mkdir and key in (TRITON_CACHE_DIR_ENV, INDUCTOR_CACHE_DIR_ENV):
            Path(val).mkdir(parents=True, exist_ok=True)
    return decisions


def run_triton_smoke_test(
    device: Any,
    *,
    compile_fn: Callable[..., Any] | None = None,
) -> tuple[bool, float, str | None]:
    """Run a tiny Inductor/Triton compile smoke test (``F.silu(x) * x``) on ``device``."""
    import torch

    started = time.perf_counter()
    compiler = torch.compile if compile_fn is None else compile_fn
    try:
        fn = compiler(lambda x: torch.nn.functional.silu(x) * x)
        with torch.inference_mode():
            out = fn(torch.randn(64, 64, device=device))
            if getattr(device, "type", str(device)).startswith("cuda"):
                torch.cuda.synchronize(device)
            if not bool(torch.isfinite(out).all()):
                return False, time.perf_counter() - started, "NonFiniteOutput"
    except Exception as error:  # noqa: BLE001
        return False, time.perf_counter() - started, f"{type(error).__name__}: {error}"
    return True, time.perf_counter() - started, None


def _verdict_path(
    cache_root: Path,
    *,
    model_key: str,
    device_key: str,
    torch_version: str,
    triton_version: str | None,
    driver_version: str | None,
    mode: str,
    regional: bool,
) -> Path:
    payload = json.dumps(
        {
            "schema": VERDICT_SCHEMA_VERSION,
            "model": model_key,
            "device": device_key,
            "torch": torch_version,
            "triton": triton_version,
            "driver": driver_version,
            "mode": mode,
            "regional": regional,
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return Path(cache_root) / "verdicts" / f"{digest}.json"


def _write_verdict(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _all_finite_output(output: Any) -> bool:
    import torch

    if isinstance(output, torch.Tensor):
        return bool(torch.isfinite(output).all())
    if isinstance(output, (tuple, list)):
        return all(_all_finite_output(item) for item in output)
    if isinstance(output, dict):
        return all(_all_finite_output(item) for item in output.values())
    return True


def inductor_cache_is_warm(
    *,
    model_key: str,
    device_key: str,
    mode: str = "default",
    regional: bool = False,
    cache_root: Path | None = None,
    torch_version: str | None = None,
    triton_version: str | None = None,
    driver_version: str | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True when a passing compile verdict and non-empty Inductor cache exist on disk."""
    target_env = os.environ if env is None else env
    eff_root = (
        Path(cache_root) if cache_root is not None else default_verdict_cache_root(env=target_env)
    )
    pt_ver = torch_version if torch_version is not None else _installed_torch_version()
    t_ver = triton_version if triton_version is not None else installed_triton_version()
    verdict_file = _verdict_path(
        eff_root,
        model_key=model_key,
        device_key=device_key,
        torch_version=pt_ver,
        triton_version=t_ver,
        driver_version=driver_version,
        mode=mode,
        regional=regional,
    )
    if not verdict_file.is_file():
        return False
    try:
        saved = json.loads(verdict_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(saved, dict) or saved.get("status") != "ok":
        return False
    inductor_env = target_env.get(INDUCTOR_CACHE_DIR_ENV, "").strip()
    if inductor_env:
        inductor_dir = Path(inductor_env)
        return inductor_dir.is_dir() and any(inductor_dir.rglob("*"))
    return True


def safe_compile_module(
    module: Any,
    sample_fn: Callable[[Any], Any],
    *,
    model_key: str,
    device_key: str,
    cache_root: Path | None = None,
    capability: TritonCapability | None = None,
    mode: str = "default",
    regional_blocks: Any = None,
    compile_fn: Callable[..., Any] | None = None,
    env: Mapping[str, str] | None = None,
    torch_version: str | None = None,
    driver_version: str | None = None,
    known_unsupported_reason: str | None = None,
) -> CompileOutcome:
    """Trial-compile ``module`` (or ``regional_blocks``) with automatic eager fallback.

    Runs ``sample_fn`` once inside ``torch.inference_mode()`` to surface Dynamo guard
    errors, dispatch failures, and Triton backend errors at prepare time rather than
    mid-job. Persists the pass/fail verdict under ``cache_root / "verdicts"`` keyed by
    ``(model_key, device_key, torch_version, triton_version, driver_version, mode)``.
    """
    import torch

    target_env = os.environ if env is None else env
    disabled = compile_disabled_reason(target_env)
    if disabled is not None:
        return CompileOutcome(module, False, "ineligible", disabled, False, 0.0)

    if known_unsupported_reason:
        return CompileOutcome(module, False, "unsupported", known_unsupported_reason, False, 0.0)

    cap = capability
    if cap is None:
        device_type = device_key.split("-", 1)[0]
        if device_type == "rocm":
            device_type = "cuda"
        cap = probe_triton_for_device(device_type, env=target_env, torch_module=torch)
    if not cap.usable:
        return CompileOutcome(module, False, "ineligible", cap.reason, False, 0.0)

    eff_cache_root = (
        Path(cache_root) if cache_root is not None else default_verdict_cache_root(env=target_env)
    )
    t_ver = str(torch.__version__) if torch_version is None else torch_version
    regional = regional_blocks is not None
    verdict_file = _verdict_path(
        eff_cache_root,
        model_key=model_key,
        device_key=device_key,
        torch_version=t_ver,
        triton_version=cap.triton_version,
        driver_version=driver_version,
        mode=mode,
        regional=regional,
    )
    if verdict_file.is_file():
        try:
            saved = json.loads(verdict_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            saved = None
        if isinstance(saved, dict) and saved.get("status") == "failed":
            return CompileOutcome(
                module,
                False,
                "cached_skip",
                str(saved.get("reason", "cached_compile_failure")),
                True,
                0.0,
            )

    compiler = torch.compile if compile_fn is None else compile_fn
    if compile_fn is None and env is None:
        # Ensure live torch.compile writes Inductor/Triton caches into LocalSR's app cache
        # directory rather than ~/.triton or /tmp/torchinductor_*.
        configure_triton_cache(
            env=os.environ,
            torch_version=t_ver,
            triton_version=cap.triton_version,
            arch=cap.arch,
            driver_version=driver_version,
            cache_root=eff_cache_root,
            mkdir=True,
        )
    compile_mode = "default" if mode == "regional" else mode
    started = time.perf_counter()
    saved_blocks: list[tuple[Any, Any]] | None = None
    try:
        if regional_blocks is not None:
            saved_blocks = [
                (block, getattr(block, "_compiled_call_impl", None)) for block in regional_blocks
            ]
            for idx, (block, _prev) in enumerate(saved_blocks):
                if compile_fn is None and hasattr(block, "compile"):
                    block.compile(mode=compile_mode, dynamic=False)
                else:
                    regional_blocks[idx] = compiler(block, mode=compile_mode, dynamic=False)
            candidate = module
        else:
            candidate = compiler(module, mode=compile_mode, dynamic=False)
        with torch.inference_mode():
            out = sample_fn(candidate)
        if not _all_finite_output(out):
            raise RuntimeError("Compiled trial produced non-finite output")
    except Exception as error:  # noqa: BLE001
        elapsed = time.perf_counter() - started
        if saved_blocks is not None:
            for idx, (block, prev_impl) in enumerate(saved_blocks):
                if hasattr(block, "_compiled_call_impl"):
                    block._compiled_call_impl = prev_impl
                regional_blocks[idx] = block
        reason = f"{type(error).__name__}: {error}"
        logger.warning(
            "Falling back to eager execution for %s on %s after compile failure: %s",
            model_key,
            device_key,
            reason,
        )
        _write_verdict(
            verdict_file,
            {
                "schema": VERDICT_SCHEMA_VERSION,
                "status": "failed",
                "model": model_key,
                "device": device_key,
                "torch": t_ver,
                "triton": cap.triton_version,
                "driver": driver_version,
                "mode": mode,
                "regional": regional,
                "reason": reason,
            },
        )
        return CompileOutcome(module, False, "fallback_error", reason, False, elapsed)

    elapsed = time.perf_counter() - started
    _write_verdict(
        verdict_file,
        {
            "schema": VERDICT_SCHEMA_VERSION,
            "status": "ok",
            "model": model_key,
            "device": device_key,
            "torch": t_ver,
            "triton": cap.triton_version,
            "driver": driver_version,
            "mode": mode,
            "regional": regional,
            "compile_seconds": elapsed,
        },
    )
    return CompileOutcome(candidate, True, "compiled", "ok", False, elapsed)


def gfx906_blocks_torch_compile(device: Any, *, torch_module: Any = None) -> bool:
    """Whether ROCm gfx906 rules out compilation on the selected device.

    Returns ``True`` up front on ROCm ``gfx906`` (Radeon VII / Vega 20), where Inductor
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
        return False
    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is None or not getattr(getattr(mod, "version", None), "hip", None):
        return False
    return rocm_gfx_arch(device_index, torch_module=mod) == GFX906_ARCH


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
