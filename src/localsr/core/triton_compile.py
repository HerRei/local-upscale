"""Runtime Triton/Inductor capability probing, disk caching, and safe compile fallback.

Linux CUDA and ROCm PyTorch wheels ship Triton, whereas Windows CUDA wheels typically do not.
This module provides:
- A fast runtime capability probe (env off-switch, Triton importability, GPU architecture
  floor: NVIDIA sm_80+ for Triton 3.3+/3.7 and ROCm non-gfx906 AOTriton-class arches, plus
  a host C compiler for Triton's launcher stub).
- Persistent on-disk Inductor FX graph and Triton cache configuration keyed by runtime.
- Prepare-time trial compilation that catches Dynamo/Inductor/Triton failures (such as
  Dynamo guard AssertionErrors on GGUF buffers or aten.convolution multiple-dispatch
  TypeErrors on ROCm), falls back to eager without failing the user job, and caches the
  per-(model, device, torch, triton, driver) verdict on disk.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import os
import shutil
import sys
import time
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cuda_policy import TRITON_MIN_CUDA_CAPABILITY
from .rocm_env import DEFAULT_AOTRITON_ARCHES, GFX906_ARCH, arch_in_aotriton_set, rocm_gfx_arch

logger = logging.getLogger(__name__)

DISABLE_COMPILE_ENV = "LOCALSR_DISABLE_COMPILE"
ENABLE_COMPILE_ENV = "LOCALSR_TRITON_COMPILE"
VERDICT_SCHEMA_VERSION = 1

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"", "0", "false", "no", "off"})


@dataclass(frozen=True)
class TritonCapability:
    eligible: bool
    reason: str
    backend: str
    arch: str | None
    triton_version: str | None
    compiler: str | None


@dataclass(frozen=True)
class CompileOutcome:
    module: Any
    compiled: bool
    status: str
    reason: str
    cached: bool
    compile_seconds: float


def _installed_triton_version() -> str | None:
    for dist in (
        "triton",
        "triton-rocm",
        "pytorch-triton",
        "pytorch-triton-rocm",
        "triton-windows",
    ):
        try:
            return importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            continue
    return None


def find_c_compiler(env: Mapping[str, str] | None = None) -> str | None:
    """Locate a host C compiler needed by Triton to build its C launcher stub."""
    source = os.environ if env is None else env
    explicit = source.get("CC", "").strip()
    if explicit:
        found = shutil.which(explicit)
        if found:
            return found
        if Path(explicit).is_file():
            return explicit
    for candidate in ("cc", "gcc", "clang"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _compile_disabled_by_env(env: Mapping[str, str]) -> str | None:
    raw_disable = env.get(DISABLE_COMPILE_ENV)
    if raw_disable is not None and raw_disable.strip().lower() in _TRUTHY:
        return f"disabled_by_{DISABLE_COMPILE_ENV}"
    raw_enable = env.get(ENABLE_COMPILE_ENV)
    if raw_enable is not None and raw_enable.strip().lower() in _FALSY:
        return f"disabled_by_{ENABLE_COMPILE_ENV}"
    return None


def probe_triton_capability(
    device_type: str,
    device_index: int | None = None,
    *,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
    torch_module: Any = None,
    triton_importable: bool | None = None,
    triton_version: str | None = None,
    compiler: str | None = ...,  # type: ignore[assignment]
) -> TritonCapability:
    """Determine whether Triton/Inductor compilation is eligible for ``device_type``."""
    target_env = os.environ if env is None else env
    plat = sys.platform if platform_name is None else platform_name
    disabled = _compile_disabled_by_env(target_env)
    if disabled is not None:
        return TritonCapability(False, disabled, device_type, None, None, None)

    if device_type != "cuda":
        return TritonCapability(
            False, f"unsupported_backend:{device_type}", device_type, None, None, None
        )

    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is None:
        try:
            import torch as mod  # type: ignore[no-redef]
        except ImportError:
            return TritonCapability(False, "torch_unavailable", "cuda", None, None, None)

    is_rocm = bool(getattr(getattr(mod, "version", None), "hip", None))
    backend = "rocm" if is_rocm else "cuda"

    has_triton = (
        importlib.util.find_spec("triton") is not None
        if triton_importable is None
        else triton_importable
    )
    if not has_triton:
        return TritonCapability(False, "triton_unavailable", backend, None, None, None)

    version_str = _installed_triton_version() if triton_version is None else triton_version

    if is_rocm:
        arch = rocm_gfx_arch(device_index, torch_module=mod)
        if arch is None:
            return TritonCapability(False, "rocm_arch_unknown", backend, None, version_str, None)
        if arch == GFX906_ARCH or not arch_in_aotriton_set(arch, DEFAULT_AOTRITON_ARCHES):
            return TritonCapability(
                False, f"arch_unsupported:{arch}", backend, arch, version_str, None
            )
    else:
        try:
            idx = mod.cuda.current_device() if device_index is None else device_index
            cc = tuple(mod.cuda.get_device_capability(idx))
        except (RuntimeError, AssertionError, AttributeError):
            return TritonCapability(False, "cuda_arch_unknown", backend, None, version_str, None)
        arch = f"sm_{cc[0]}{cc[1]}"
        if cc < TRITON_MIN_CUDA_CAPABILITY:
            return TritonCapability(
                False, f"arch_unsupported:{arch}", backend, arch, version_str, None
            )

    if plat != "linux":
        # Non-Linux platforms with an explicit Triton install still require a compiler.
        cc_path = find_c_compiler(target_env) if compiler is ... else compiler
        if not cc_path:
            return TritonCapability(False, "c_compiler_missing", backend, arch, version_str, None)
        return TritonCapability(True, "ok", backend, arch, version_str, cc_path)

    cc_path = find_c_compiler(target_env) if compiler is ... else compiler
    if not cc_path:
        return TritonCapability(False, "c_compiler_missing", backend, arch, version_str, None)

    return TritonCapability(True, "ok", backend, arch, version_str, cc_path)


def compile_cache_key(
    *,
    torch_version: str,
    triton_version: str | None,
    backend: str,
    arch: str | None,
    driver_version: str | None = None,
) -> str:
    """Stable on-disk cache key scoped to runtime, driver, backend, and GPU arch."""
    payload = "|".join(
        (
            f"v{VERDICT_SCHEMA_VERSION}",
            torch_version,
            triton_version or "none",
            backend,
            arch or "unknown",
            driver_version or "unknown",
        )
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    slug = f"{backend}-{arch or 'unknown'}".replace("/", "_")
    return f"{slug}-{digest}"


def configure_compile_caches(
    cache_root: Path,
    key: str,
    *,
    env: MutableMapping[str, str] | None = None,
) -> dict[str, str]:
    """Configure persistent Inductor FX graph and Triton caches without clobbering user env."""
    target_env = os.environ if env is None else env
    base = Path(cache_root) / key
    inductor_dir = base / "inductor"
    triton_dir = base / "triton"
    inductor_dir.mkdir(parents=True, exist_ok=True)
    triton_dir.mkdir(parents=True, exist_ok=True)

    desired = {
        "TORCHINDUCTOR_FX_GRAPH_CACHE": "1",
        "TORCHINDUCTOR_CACHE_DIR": str(inductor_dir),
        "TRITON_CACHE_DIR": str(triton_dir),
    }
    applied: dict[str, str] = {}
    for var, value in desired.items():
        if var not in target_env:
            target_env[var] = value
            applied[var] = value
    return applied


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
    except Exception as error:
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


def safe_compile_module(
    module: Any,
    sample_fn: Callable[[Any], Any],
    *,
    model_key: str,
    device_key: str,
    cache_root: Path,
    capability: TritonCapability | None = None,
    mode: str = "default",
    regional_blocks: Any = None,
    compile_fn: Callable[..., Any] | None = None,
    env: Mapping[str, str] | None = None,
    torch_version: str | None = None,
    driver_version: str | None = None,
) -> CompileOutcome:
    """Trial-compile ``module`` (or ``regional_blocks``) with automatic eager fallback.

    Runs ``sample_fn`` once inside ``torch.inference_mode()`` to surface Dynamo guard
    errors, dispatch failures, and Triton backend errors at prepare time rather than
    mid-job. Persists the pass/fail verdict under ``cache_root / "verdicts"`` keyed by
    ``(model_key, device_key, torch_version, triton_version, driver_version, mode)``.
    """
    import torch

    target_env = os.environ if env is None else env
    disabled = _compile_disabled_by_env(target_env)
    if disabled is not None:
        return CompileOutcome(module, False, "ineligible", disabled, False, 0.0)

    cap = capability
    if cap is None:
        device_type = device_key.split("-", 1)[0]
        if device_type == "rocm":
            device_type = "cuda"
        cap = probe_triton_capability(device_type, env=target_env)
    if not cap.eligible:
        return CompileOutcome(module, False, "ineligible", cap.reason, False, 0.0)

    t_ver = str(torch.__version__) if torch_version is None else torch_version
    regional = regional_blocks is not None
    verdict_file = _verdict_path(
        cache_root,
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
    compile_mode = "default" if mode == "regional" else mode
    started = time.perf_counter()
    saved_blocks: list[Any] | None = None
    try:
        if regional_blocks is not None:
            saved_blocks = list(regional_blocks)
            for idx, block in enumerate(saved_blocks):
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
    except Exception as error:
        elapsed = time.perf_counter() - started
        if saved_blocks is not None:
            for idx, block in enumerate(saved_blocks):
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
