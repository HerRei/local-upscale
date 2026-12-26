"""ROCm environment configuration for AOTriton flash attention, MIOpen and rocBLAS.

Four worker environment defaults are managed on AMD ROCm (Linux / HIP builds only;
never on CUDA, MPS, DirectML, XPU or CPU, and an explicit user setting always wins):

- ``TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL=1``: enables AOTriton flash/memory-efficient
  SDPA on ROCm architectures shipped by the torch wheel's ``torch/lib/aotriton.images/``
  (3.6x faster Kandinsky ImageSR tiles on RX 9060 XT gfx1200; never on gfx906).
- ``MIOPEN_FIND_MODE=FAST``: skips multi-minute first-run MIOpen kernel benchmarking on
  unseen convolution shapes (524 s -> 1.2-1.4 s on gfx1200 with unchanged steady state).
- ``MIOPEN_DEBUG_CONV_GEMM=0``: set ONLY on ``gfx906`` (AMD Radeon VII / Vega 20) for
  models not in ``GFX906_GEMM_SAFE_MODELS``. On ROCm 7.2 / PyTorch 2.13 (16 Dec 2026 VII
  measurements), NAFNet-SIDD, NAFNet-GoPro and LocalSR Faces segfault (rc 139, 4/4 each)
  with GEMM unset, while FlashVSR (~6x faster) and SeedVR2 (~8.5x faster) are stable with
  GEMM unset. BiRefNet was on the list until lane 514: at its 1024 px it segfaults with GEMM
  unset in the 1x1 convolution after the ASPP's global pooling (a 1x1 map), as NAFNet does.
- ``ROCBLAS_TENSILE_LIBPATH``: set to the engine's own gfx906 Tensile library when every
  visible GPU is gfx906. The torch wheel's rocBLAS has no gfx906 GEMM kernels and aborts the
  engine at the first matrix product without it (lane 502, RC2 engine on ddp's Radeon VII).

Standard library only so worker startup can run this before ``torch`` is imported.
"""

from __future__ import annotations

import ast
import os
import re
import sys
from collections.abc import Iterable, Mapping, MutableMapping
from importlib.util import find_spec
from pathlib import Path
from typing import Any

MIOPEN_GEMM_ENV = "MIOPEN_DEBUG_CONV_GEMM"
MIOPEN_FIND_MODE_ENV = "MIOPEN_FIND_MODE"
DEFAULT_ROCM_MIOPEN_FIND_MODE = "FAST"
ROCM_AOTRITON_ENV = "TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL"
GFX906_ARCH = "gfx906"
ROCBLAS_TENSILE_ENV = "ROCBLAS_TENSILE_LIBPATH"
# Where the Linux ROCm engine carries the gfx906 Tensile library (inside the bundle root).
GFX906_TENSILE_SUBDIR = "rocblas-gfx906/library"
# GPU architectures the Linux ROCm engine runs on: the torch 2.13.0+rocm7.2 wheel's arch list
# that also has a rocBLAS Tensile library (the wheel's own, or for gfx906 the shipped one).
# Read on ddp from the RC2 engine (Notes/080-work/queue/502-rocm-gates). The host's
# gpu_notice.rs keeps the same list (ROCM_ENGINE_ARCHES); tests/test_rocm_arch_gate.py checks
# that they match. Anything else (RDNA1 gfx1010/1012, Polaris gfx803, Vega 10 gfx900, APUs,
# gfx1031/1032 without HSA_OVERRIDE_GFX_VERSION) runs on the CPU.
ROCM_ENGINE_ARCHES: frozenset[str] = frozenset(
    {
        "gfx906",
        "gfx908",
        "gfx90a",
        "gfx942",
        "gfx950",
        "gfx1030",
        "gfx1100",
        "gfx1101",
        "gfx1102",
        "gfx1150",
        "gfx1151",
        "gfx1200",
        "gfx1201",
    }
)
_DEFAULT_KFD_ROOT = Path("/sys/class/kfd")
_DEFAULT_PLATFORM: str | None = None

# Per-architecture default for MIOPEN_FIND_MODE when unset by the user.
# - gfx1200 (RDNA4): MUST stay FAST because torch's ROCm wheel ships no gfx12 find-db
#   (NORMAL causes 6-87 s CNN and 492-524 s Kandinsky first-run stalls).
# - gfx906 (Radeon VII): stays FAST until HYBRID (mode 3) is confirmed across real-weight
#   CNN/restoration/video models (so far measured on one random-weight PULSE-M run only).
ROCM_MIOPEN_FIND_MODE_BY_ARCH: dict[str, str] = {
    "gfx1200": "FAST",
    "gfx906": "FAST",
}

# Models proven stable on AMD Radeon VII (gfx906, ROCm 7.2, PyTorch 2.13) with
# MIOPEN_DEBUG_CONV_GEMM unset (16 Dec 2026 measurements):
# - FlashVSR (~6x faster than with GEMM=0)
# - SeedVR2 (~8.5x faster than with GEMM=0)
# BiRefNet was listed (0.38 s, no crash) but at the 1024 px of Remove background it segfaults with
# GEMM unset in squeeze_module.0.dec_att.global_avg_pool.1, a 1x1 conv on the pooled 1x1 map, and
# runs with GEMM=0 (lane 514, RC2 engine and its torch 2.13.0+rocm7.2 on ddp's VII, 25 Dec 2026).
# NAFNet-SIDD, NAFNet-GoPro and LocalSR Faces segfault (rc 139, 4/4 attempts each) when
# GEMM is unset, so every other or unknown model keeps MIOPEN_DEBUG_CONV_GEMM=0 on gfx906.
# Add models here only after Radeon VII verification.
GFX906_GEMM_SAFE_MODELS: frozenset[str] = frozenset(
    {
        "flashvsr",
        "seedvr2",
    }
)
_MODEL_TOKEN_SEP_RE = re.compile(r"[^a-z0-9]+")
_CHECKPOINT_SUFFIXES = (".safetensors", ".pth", ".pt", ".ckpt", ".gguf")

# Fallback when torch/lib/aotriton.images/ is not exposed by the installed build.
# Measured from ROCm 7.2 torch 2.13.0+rocm7.2 wheel's torch/lib/aotriton.images/
# (Notes/080-work/queue/40-kvsr/kbench-findings.md, "ImageSR ROCm speed"):
# amd-gfx110x, gfx115x, gfx120x, gfx90a, gfx942, gfx950. gfx906 (Radeon VII) is absent.
DEFAULT_AOTRITON_ARCHES: tuple[str, ...] = (
    "gfx110x",
    "gfx115x",
    "gfx120x",
    "gfx90a",
    "gfx942",
    "gfx950",
)

_AOTRITON_ARCH_RE = re.compile(r"^gfx[0-9a-fx]+$")


def normalize_rocm_arch(raw: str | None) -> str | None:
    """Normalise a HIP ``gcnArchName`` such as ``gfx906:sramecc+:xnack-`` to ``gfx906``."""
    if not raw:
        return None
    arch = str(raw).split(":", 1)[0].strip().lower()
    return arch if arch.startswith("gfx") else None


def parse_gfx_target_version(version_code: int) -> str | None:
    """Decode Linux KFD ``gfx_target_version`` (e.g. ``90006`` -> ``gfx906``)."""
    if version_code <= 0:
        return None
    major = version_code // 10_000
    minor = (version_code // 100) % 100
    stepping = version_code % 100
    if major <= 0 or minor >= 16 or stepping >= 16:
        return None
    return f"gfx{major}{minor:x}{stepping:x}"


def parse_hsa_override_gfx_version(raw: str | None) -> str | None:
    """Parse ``HSA_OVERRIDE_GFX_VERSION`` (e.g. ``9.0.6`` -> ``gfx906``)."""
    if not raw:
        return None
    parts = raw.strip().split(".")
    if len(parts) != 3:
        return None
    try:
        major, minor, stepping = (int(part) for part in parts)
    except ValueError:
        return None
    if major <= 0 or not (0 <= minor < 16) or not (0 <= stepping < 16):
        return None
    return f"gfx{major}{minor:x}{stepping:x}"


def discover_torch_aotriton_arches(
    *,
    torch_lib_dir: Path | None = None,
    torch_module: Any = None,
) -> tuple[str, ...] | None:
    """Read supported AOTriton ``gfx*`` patterns from ``torch/lib/aotriton.images/`` without
    importing ``torch``, or return ``None`` when the directory is not present."""
    candidates: list[Path] = []
    if torch_lib_dir is not None:
        if torch_lib_dir.name == "aotriton.images":
            candidates.append(torch_lib_dir)
        else:
            candidates.append(torch_lib_dir / "aotriton.images")
    else:
        mod = torch_module if torch_module is not None else sys.modules.get("torch")
        mod_file = getattr(mod, "__file__", None) if mod is not None else None
        if mod_file:
            candidates.append(Path(mod_file).parent / "lib" / "aotriton.images")
        else:
            spec = find_spec("torch")
            locations = spec.submodule_search_locations if spec is not None else None
            for location in locations or ():
                candidates.append(Path(location) / "lib" / "aotriton.images")

    for images_dir in candidates:
        if not images_dir.is_dir():
            continue
        found: set[str] = set()
        try:
            for entry in images_dir.iterdir():
                name = entry.name.lower()
                if not name.startswith(("amd-gfx", "gfx")):
                    continue
                stem = name.removeprefix("amd-").partition(".")[0]
                if _AOTRITON_ARCH_RE.fullmatch(stem):
                    found.add(stem)
        except OSError:
            continue
        if found:
            return tuple(sorted(found))
    return None


def arch_in_aotriton_set(
    arch: str | None,
    supported: Iterable[str] | None = None,
) -> bool:
    """Whether ``arch`` matches a pattern in the AOTriton arch set (never ``gfx906``)."""
    norm = normalize_rocm_arch(arch)
    if norm is None or norm == GFX906_ARCH:
        return False
    patterns = DEFAULT_AOTRITON_ARCHES if supported is None else supported
    for raw_pattern in patterns:
        pattern = str(raw_pattern).strip().lower()
        if not pattern:
            continue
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


def should_enable_rocm_aotriton(
    arch: str | None,
    backend: str,
    user_value: str | None = None,
    *,
    supported_arches: Iterable[str] | None = None,
) -> bool:
    """Pure decision: whether to set ``TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL=1``.

    True only when ``backend`` is ROCm, ``user_value`` is ``None`` (unset by the user),
    and ``arch`` is in the AOTriton set (never ``gfx906``, CUDA, MPS, DirectML, XPU or CPU).
    """
    if user_value is not None:
        return False
    if backend.strip().lower() != "rocm":
        return False
    return arch_in_aotriton_set(arch, supported_arches)


_FALSY_ENV_VALUES: frozenset[str] = frozenset({"", "0", "false", "no", "off"})


def should_use_rocm_flash_attention(
    arch: str | None,
    backend: str,
    user_value: str | None = None,
    *,
    supported_arches: Iterable[str] | None = None,
) -> bool:
    """Pure decision: whether ROCm AOTriton flash attention should be active.

    Delegates the default to ``should_enable_rocm_aotriton`` (ROCm AOTriton arches -> True;
    ``gfx906``, unsupported ROCm arches, CUDA, MPS, DirectML, XPU and CPU -> False).
    On ROCm, an explicit user value for ``TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL`` wins in
    both directions (``"0"``/``""`` forces math on an AOTriton arch; ``"1"`` enables flash
    even when the default is math). Non-ROCm backends always return ``False``.
    """
    if backend.strip().lower() != "rocm":
        return False
    if user_value is not None:
        return user_value.strip().lower() not in _FALSY_ENV_VALUES
    return should_enable_rocm_aotriton(
        arch,
        "rocm",
        None,
        supported_arches=supported_arches,
    )


def _normalize_model_token(model: str | None) -> str:
    if not model:
        return ""
    raw = str(model).strip()
    if not raw:
        return ""
    if "/" in raw or "\\" in raw:
        raw = Path(raw).name
    lower = raw.lower()
    for suffix in _CHECKPOINT_SUFFIXES:
        if lower.endswith(suffix):
            raw = raw[: -len(suffix)]
            break
    return _MODEL_TOKEN_SEP_RE.sub("_", raw.lower()).strip("_")


def model_allows_gfx906_gemm(model: str | None) -> bool:
    """Whether ``model`` is allowlisted to leave ``MIOPEN_DEBUG_CONV_GEMM`` unset on gfx906."""
    token = _normalize_model_token(model)
    if not token:
        return False
    if token in GFX906_GEMM_SAFE_MODELS:
        return True
    return any(token.startswith(f"{allowed}_") for allowed in GFX906_GEMM_SAFE_MODELS)


def should_disable_gfx906_miopen_gemm(
    arch: str | None,
    backend: str,
    user_value: str | None = None,
    *,
    model: str | None = None,
) -> bool:
    """Pure decision: whether to set ``MIOPEN_DEBUG_CONV_GEMM=0`` on gfx906 for ``model``."""
    if user_value is not None:
        return False
    if backend.strip().lower() != "rocm":
        return False
    if normalize_rocm_arch(arch) != GFX906_ARCH:
        return False
    return not model_allows_gfx906_gemm(model)


def select_rocm_miopen_find_mode(
    arch: str | None,
    backend: str,
    user_value: str | None = None,
) -> str | None:
    """Pure decision for per-architecture ``MIOPEN_FIND_MODE`` default on ROCm.

    Returns ``None`` when ``user_value`` is already set or ``backend`` is not ROCm.
    """
    if user_value is not None:
        return None
    if backend.strip().lower() != "rocm":
        return None
    norm = normalize_rocm_arch(arch)
    if norm is not None and norm in ROCM_MIOPEN_FIND_MODE_BY_ARCH:
        return ROCM_MIOPEN_FIND_MODE_BY_ARCH[norm]
    return DEFAULT_ROCM_MIOPEN_FIND_MODE


def rocm_env_decisions(
    arch: str | None,
    backend: str,
    user_env: Mapping[str, str] | None = None,
    *,
    supported_aotriton_arches: Iterable[str] | None = None,
    model: str | None = None,
) -> dict[str, str]:
    """Pure decision for worker ROCm env defaults from ``(arch, backend, user_env, model)``.

    Returns only variables that should be set (never overwriting an existing key in
    ``user_env``, even if its value is empty). Non-ROCm backends always return ``{}``.
    """
    if backend.strip().lower() != "rocm":
        return {}
    existing = {} if user_env is None else user_env
    updates: dict[str, str] = {}
    norm_arch = normalize_rocm_arch(arch)
    find_mode = select_rocm_miopen_find_mode(
        norm_arch,
        "rocm",
        existing.get(MIOPEN_FIND_MODE_ENV),
    )
    if find_mode is not None:
        updates[MIOPEN_FIND_MODE_ENV] = find_mode
    if should_disable_gfx906_miopen_gemm(
        norm_arch,
        "rocm",
        existing.get(MIOPEN_GEMM_ENV),
        model=model,
    ):
        updates[MIOPEN_GEMM_ENV] = "0"
    if should_enable_rocm_aotriton(
        norm_arch,
        "rocm",
        existing.get(ROCM_AOTRITON_ENV),
        supported_arches=supported_aotriton_arches,
    ):
        updates[ROCM_AOTRITON_ENV] = "1"
    return updates


def _resolve_aotriton_arches(
    *,
    supported_aotriton_arches: Iterable[str] | None = None,
    torch_lib_dir: Path | None = None,
    torch_module: Any = None,
) -> tuple[str, ...]:
    if supported_aotriton_arches is not None:
        return tuple(supported_aotriton_arches)
    discovered = discover_torch_aotriton_arches(
        torch_lib_dir=torch_lib_dir, torch_module=torch_module
    )
    return discovered if discovered is not None else DEFAULT_AOTRITON_ARCHES


def _torch_version_file_has_hip() -> bool:
    """Read ``hip`` from ``torch/version.py`` without importing ``torch``."""
    spec = find_spec("torch")
    locations = spec.submodule_search_locations if spec is not None else None
    for location in locations or ():
        version_path = Path(location) / "version.py"
        if not version_path.is_file():
            continue
        try:
            tree = ast.parse(version_path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            return False
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                name, value_node = node.targets[0].id, node.value
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.value is not None
            ):
                name, value_node = node.target.id, node.value
            else:
                continue
            if (
                name == "hip"
                and isinstance(value_node, ast.Constant)
                and (value_node.value is None or isinstance(value_node.value, str))
            ):
                return bool(value_node.value)
        return False
    return False


def _is_rocm_torch_installed() -> bool:
    """Whether the installed PyTorch is a ROCm/HIP build, without importing ``torch``."""
    if "torch" in sys.modules:
        torch_module = sys.modules["torch"]
        if torch_module is None:
            return False
        return bool(getattr(getattr(torch_module, "version", None), "hip", None))
    from importlib.metadata import PackageNotFoundError, version

    try:
        torch_ver = version("torch")
    except PackageNotFoundError:
        return False
    local = torch_ver.partition("+")[2].lower()
    if local.startswith("rocm"):
        return True
    if local.startswith(("cu", "cpu", "xpu")):
        return False
    return _torch_version_file_has_hip()


def _apply_visible_filter(arches: list[str], raw_filter: str) -> list[str] | None:
    """Filter GPU architecture list by a comma-separated index list (e.g. ``HIP_VISIBLE_DEVICES``).

    Returns ``None`` when the filter uses non-integer tokens (such as UUIDs) so callers
    do not guess.
    """
    stripped = raw_filter.strip()
    if not stripped:
        return []
    selected: list[str] = []
    for token in stripped.split(","):
        item = token.strip()
        if not item:
            continue
        try:
            index = int(item)
        except ValueError:
            return None
        if index < 0 or index >= len(arches):
            return None
        selected.append(arches[index])
    return selected


def kfd_visible_rocm_arches(
    *,
    kfd_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> list[str] | None:
    """Return visible ROCm gfx architectures from Linux KFD topology, or ``None`` if unknown."""
    target_env = os.environ if env is None else env
    nodes_dir = (kfd_root or _DEFAULT_KFD_ROOT) / "kfd" / "topology" / "nodes"
    if not nodes_dir.is_dir():
        return None
    numeric_nodes: list[tuple[int, Path]] = []
    try:
        for entry in nodes_dir.iterdir():
            if entry.is_dir() and entry.name.isdigit():
                numeric_nodes.append((int(entry.name), entry))
    except OSError:
        return None
    numeric_nodes.sort(key=lambda pair: pair[0])

    arches: list[str] = []
    for _, node_dir in numeric_nodes:
        try:
            gpu_id = (node_dir / "gpu_id").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not gpu_id or gpu_id == "0":
            continue
        target_arch: str | None = None
        try:
            for line in (node_dir / "properties").read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0] == "gfx_target_version":
                    target_arch = parse_gfx_target_version(int(parts[1]))
                    break
        except (OSError, ValueError):
            return None
        if target_arch is None:
            return None
        arches.append(target_arch)

    if "ROCR_VISIBLE_DEVICES" in target_env:
        filtered = _apply_visible_filter(arches, target_env["ROCR_VISIBLE_DEVICES"])
        if filtered is None:
            return None
        arches = filtered

    hip_filter = target_env.get("HIP_VISIBLE_DEVICES")
    if hip_filter is None and "CUDA_VISIBLE_DEVICES" in target_env:
        hip_filter = target_env["CUDA_VISIBLE_DEVICES"]
    if hip_filter is not None:
        filtered = _apply_visible_filter(arches, hip_filter)
        if filtered is None:
            return None
        arches = filtered

    override_raw = target_env.get("HSA_OVERRIDE_GFX_VERSION")
    if override_raw:
        override = parse_hsa_override_gfx_version(override_raw)
        if override is None:
            return None
        arches = [override for _ in arches]

    return arches


def rocm_gfx_arch(device_index: int | None = None, *, torch_module: Any = None) -> str | None:
    """Read the ROCm ``gfx*`` architecture via ``torch.version.hip`` and ``gcnArchName``.

    Returns ``None`` on CUDA, MPS, XPU, CPU or when torch is not loaded.
    """
    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is None:
        return None
    if not getattr(getattr(mod, "version", None), "hip", None):
        return None
    try:
        index = mod.cuda.current_device() if device_index is None else device_index
        properties = mod.cuda.get_device_properties(index)
    except (RuntimeError, AssertionError, AttributeError):
        return None
    return normalize_rocm_arch(getattr(properties, "gcnArchName", ""))


def _visible_rocm_arches(
    *,
    env: Mapping[str, str],
    kfd_root: Path | None = None,
    platform: str | None = None,
    torch_module: Any = None,
    rocm_installed: bool | None = None,
) -> list[str | None] | None:
    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is not None and kfd_root is None and rocm_installed is None:
        if not getattr(getattr(mod, "version", None), "hip", None):
            return None
        try:
            if not mod.cuda.is_available():
                return None
            count = int(mod.cuda.device_count())
        except (RuntimeError, AssertionError, AttributeError):
            return None
        if count <= 0:
            return None
        return [rocm_gfx_arch(i, torch_module=mod) for i in range(count)]

    effective_platform = platform or _DEFAULT_PLATFORM or sys.platform
    if effective_platform != "linux":
        return None
    is_rocm = _is_rocm_torch_installed() if rocm_installed is None else rocm_installed
    if not is_rocm:
        return None
    arches = kfd_visible_rocm_arches(kfd_root=kfd_root, env=env)
    return list(arches) if arches is not None else None


def is_rocm_gfx906(
    device_type: str,
    device_index: int | None = None,
    *,
    torch_module: Any = None,
) -> bool:
    """Whether ``(device_type, device_index)`` resolves to a ROCm ``gfx906`` GPU."""
    if device_type != "cuda":
        return False
    return rocm_gfx_arch(device_index, torch_module=torch_module) == GFX906_ARCH


def target_device_is_gfx906(
    device: str | Any | None,
    *,
    env: Mapping[str, str] | None = None,
    kfd_root: Path | None = None,
    platform: str | None = None,
    torch_module: Any = None,
    rocm_installed: bool | None = None,
) -> bool:
    """Whether a request's ``device`` string (e.g. ``cuda``, ``cuda:0``, ``auto``) targets gfx906."""
    if device is None:
        return False
    if hasattr(device, "type"):
        kind = str(device.type).strip().lower()
        index = getattr(device, "index", None)
    else:
        raw = str(device).strip().lower()
        kind, sep, rest = raw.partition(":")
        index = None
        if sep and rest:
            try:
                index = int(rest)
            except ValueError:
                return False
    if kind not in {"cuda", "auto"}:
        return False
    target_env = os.environ if env is None else env
    arches = _visible_rocm_arches(
        env=target_env,
        kfd_root=kfd_root,
        platform=platform,
        torch_module=torch_module,
        rocm_installed=rocm_installed,
    )
    if not arches:
        return False
    if index is not None:
        return 0 <= index < len(arches) and arches[index] == GFX906_ARCH
    return arches[0] == GFX906_ARCH


def configure_rocm_miopen_for_device(
    device_type: str,
    device_index: int | None = None,
    *,
    env: MutableMapping[str, str] | None = None,
    torch_module: Any = None,
    model: str | None = None,
) -> bool:
    """Set ``MIOPEN_DEBUG_CONV_GEMM=0`` when ``device_type``/``device_index`` is ROCm gfx906
    and ``model`` is not in ``GFX906_GEMM_SAFE_MODELS``.

    Leaves allowlisted models, other architectures, CUDA/MPS/CPU, and any explicit user setting
    untouched.
    """
    target_env = os.environ if env is None else env
    if MIOPEN_GEMM_ENV in target_env:
        return False
    if device_type != "cuda":
        return False
    if model_allows_gfx906_gemm(model):
        return False
    if rocm_gfx_arch(device_index, torch_module=torch_module) == GFX906_ARCH:
        target_env[MIOPEN_GEMM_ENV] = "0"
        return True
    return False


def configure_rocm_miopen_env(
    *,
    env: MutableMapping[str, str] | None = None,
    kfd_root: Path | None = None,
    platform: str | None = None,
    torch_module: Any = None,
    rocm_installed: bool | None = None,
    model: str | None = None,
) -> bool:
    """Set ``MIOPEN_DEBUG_CONV_GEMM=0`` before torch/MIOpen load when only gfx906 is visible
    and ``model`` is not allowlisted.

    When ``torch`` is not yet imported, checks whether the installed build is ROCm and reads
    visible Linux KFD GPU nodes without importing ``torch``. When ``torch`` is already loaded,
    inspects ``torch.version.hip`` and ``gcnArchName``. On a mixed-architecture host (e.g.
    gfx1200 + gfx906 both visible), leaves the process env unset at startup so non-gfx906 jobs
    are unaffected; ``configure_rocm_miopen_for_device`` still guards a gfx906 target.
    """
    target_env = os.environ if env is None else env
    if MIOPEN_GEMM_ENV in target_env or model_allows_gfx906_gemm(model):
        return False
    arches = _visible_rocm_arches(
        env=target_env,
        kfd_root=kfd_root,
        platform=platform,
        torch_module=torch_module,
        rocm_installed=rocm_installed,
    )
    if arches and all(arch == GFX906_ARCH for arch in arches):
        target_env[MIOPEN_GEMM_ENV] = "0"
        return True
    return False


def _torch_lib_dirs(torch_lib_dir: Path | None, torch_module: Any) -> list[Path]:
    """Candidate ``torch/lib`` directories, without importing ``torch``."""
    if torch_lib_dir is not None:
        return [torch_lib_dir]
    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    mod_file = getattr(mod, "__file__", None) if mod is not None else None
    if mod_file:
        return [Path(mod_file).parent / "lib"]
    spec = find_spec("torch")
    locations = spec.submodule_search_locations if spec is not None else None
    return [Path(location) / "lib" for location in locations or ()]


def torch_rocblas_library_dir(
    *, torch_lib_dir: Path | None = None, torch_module: Any = None
) -> Path | None:
    """The ROCm torch wheel's own Tensile library (``torch/lib/rocblas/library``), or None."""
    for lib_dir in _torch_lib_dirs(torch_lib_dir, torch_module):
        candidate = lib_dir / "rocblas" / "library"
        if candidate.is_dir():
            return candidate
    return None


def tensile_library_has_arch(directory: Path | str | None, arch: str | None) -> bool:
    """Whether a rocBLAS Tensile library directory holds GEMM kernels for ``arch``."""
    norm = normalize_rocm_arch(arch)
    if directory is None or norm is None:
        return False
    root = Path(directory)
    return (root / f"TensileLibrary_lazy_{norm}.dat").is_file() or (
        root / f"TensileLibrary_{norm}.dat"
    ).is_file()


def bundled_gfx906_tensile_dir(bundle_root: Path | str | None = None) -> Path | None:
    """The gfx906 Tensile library the Linux ROCm engine ships, or None (other builds).

    The ROCm torch wheel has no rocBLAS GEMM kernels for gfx906 (Radeon VII, MI50/60), so
    the engine carries Fedora 44's (rocblas 7.1.1-7.fc44, MIT AND BSD-3-Clause, gfx906
    files only; packaging/linux/rocblas-gfx906.json) under ``rocblas-gfx906/library``.
    """
    if bundle_root is None:
        meipass = getattr(sys, "_MEIPASS", None)
        if not getattr(sys, "frozen", False) or not meipass:
            return None
        bundle_root = meipass
    candidate = Path(bundle_root) / GFX906_TENSILE_SUBDIR
    return candidate if tensile_library_has_arch(candidate, GFX906_ARCH) else None


def active_rocblas_library_dir(
    env: Mapping[str, str] | None = None,
    *,
    torch_lib_dir: Path | None = None,
    torch_module: Any = None,
) -> Path | None:
    """Where rocBLAS reads its Tensile library in this process: ``ROCBLAS_TENSILE_LIBPATH``
    when set (it then reads only there), else the torch wheel's own, or None when unknown."""
    target_env = os.environ if env is None else env
    explicit = target_env.get(ROCBLAS_TENSILE_ENV)
    if explicit:
        return Path(explicit)
    return torch_rocblas_library_dir(torch_lib_dir=torch_lib_dir, torch_module=torch_module)


def select_rocblas_tensile_libpath(
    arches: Iterable[str | None] | None,
    user_value: str | None,
    bundled_dir: Path | None,
) -> str | None:
    """Pure decision: the ``ROCBLAS_TENSILE_LIBPATH`` to set before rocBLAS loads, or None.

    Only when the user has not set it, the engine ships the gfx906 library, and every visible
    GPU is gfx906. rocBLAS 7.2 then reads only that directory, which has no kernels for any
    other architecture, so a host that also shows another card keeps the wheel's library
    (and its gfx906 card is left out of the GPU list by ``rocm_device_unsupported_reason``).
    """
    if user_value is not None or bundled_dir is None:
        return None
    visible = [normalize_rocm_arch(arch) for arch in arches or ()]
    if not visible or any(arch != GFX906_ARCH for arch in visible):
        return None
    return str(bundled_dir)


def rocm_device_unsupported_reason(
    arch: str | None,
    torch_arches: Iterable[str] | None,
    rocblas_dir: Path | None,
) -> str | None:
    """Why the ROCm engine cannot run on a card of ``arch``, or None when it can (or unknown).

    - ``"torch"``: the torch build has no code for the card (RDNA1 gfx1010/1012, Polaris
      gfx803, Vega 10 gfx900, gfx1031/1032 without ``HSA_OVERRIDE_GFX_VERSION``, most APUs).
      Every kernel launch would fail with "invalid device function".
    - ``"rocblas"``: rocBLAS has no Tensile GEMM library for it, so the first matrix product
      aborts the whole engine (SIGABRT, no Python error to catch): gfx906 when the shipped
      gfx906 library is not active.
    An unreadable architecture or arch list, or no known library directory, means unknown.
    """
    norm = normalize_rocm_arch(arch)
    if norm is None:
        return None
    if torch_arches is not None:
        built = {normalize_rocm_arch(entry) for entry in torch_arches}
        built.discard(None)
        if built and norm not in built:
            return "torch"
    if rocblas_dir is not None and rocblas_dir.is_dir():
        if not tensile_library_has_arch(rocblas_dir, norm):
            return "rocblas"
    return None


def rocm_engine_supports_arch(arch: str | None) -> bool:
    """Whether the Linux ROCm engine LocalSR ships runs on ``arch`` (for advice without it)."""
    return normalize_rocm_arch(arch) in ROCM_ENGINE_ARCHES


def gfx906_blas_missing(
    device: str | Any | None,
    *,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
    torch_lib_dir: Path | None = None,
) -> bool:
    """Whether ``device`` is a gfx906 GPU whose rocBLAS GEMM would abort the engine.

    True when the target is gfx906 and the Tensile library rocBLAS reads in this process
    has no gfx906 kernels (or is unknown): the gfx906 library is not shipped, or the host
    shows another card so it was not switched on.
    """
    target_env = os.environ if env is None else env
    if not target_device_is_gfx906(device, env=target_env, torch_module=torch_module):
        return False
    library = active_rocblas_library_dir(
        target_env, torch_lib_dir=torch_lib_dir, torch_module=torch_module
    )
    return not tensile_library_has_arch(library, GFX906_ARCH)


def configure_rocm_env(
    *,
    env: MutableMapping[str, str] | None = None,
    kfd_root: Path | None = None,
    platform: str | None = None,
    torch_module: Any = None,
    rocm_installed: bool | None = None,
    supported_aotriton_arches: Iterable[str] | None = None,
    torch_lib_dir: Path | None = None,
    model: str | None = None,
    set_miopen_gemm: bool = True,
    bundled_tensile_dir: Path | None = None,
) -> dict[str, str]:
    """Configure ROCm worker env vars before ``torch`` / MIOpen / AOTriton initialise.

    Sets (when unset by the user, on ROCm builds with visible AMD GPUs):
    - ``ROCBLAS_TENSILE_LIBPATH`` to the shipped gfx906 Tensile library when every visible
      GPU is gfx906 (``select_rocblas_tensile_libpath``);
    - ``MIOPEN_FIND_MODE=FAST`` on ROCm;
    - ``MIOPEN_DEBUG_CONV_GEMM=0`` when ``set_miopen_gemm`` is true, all visible GPUs are
      ``gfx906``, and ``model`` is not in ``GFX906_GEMM_SAFE_MODELS``;
    - ``TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL=1`` when all visible GPUs are in torch's
      AOTriton arch set (never ``gfx906``).

    Long-lived workers pass ``set_miopen_gemm=False`` at startup so the first requested model
    decides whether ``MIOPEN_DEBUG_CONV_GEMM`` stays unset (allowlisted) or is set to ``"0"``.
    Returns the mapping of variables newly set.
    """
    target_env = os.environ if env is None else env
    updates: dict[str, str] = {}
    if ROCBLAS_TENSILE_ENV not in target_env:
        bundled = (
            bundled_tensile_dir
            if bundled_tensile_dir is not None
            else (bundled_gfx906_tensile_dir())
        )
        if bundled is not None:
            libpath = select_rocblas_tensile_libpath(
                _visible_rocm_arches(
                    env=target_env,
                    kfd_root=kfd_root,
                    platform=platform,
                    torch_module=torch_module,
                    rocm_installed=rocm_installed,
                ),
                None,
                bundled,
            )
            if libpath is not None:
                target_env[ROCBLAS_TENSILE_ENV] = libpath
                updates[ROCBLAS_TENSILE_ENV] = libpath
    if set_miopen_gemm and configure_rocm_miopen_env(
        env=target_env,
        kfd_root=kfd_root,
        platform=platform,
        torch_module=torch_module,
        rocm_installed=rocm_installed,
        model=model,
    ):
        updates[MIOPEN_GEMM_ENV] = "0"

    arches = _visible_rocm_arches(
        env=target_env,
        kfd_root=kfd_root,
        platform=platform,
        torch_module=torch_module,
        rocm_installed=rocm_installed,
    )
    if not arches:
        return updates

    if MIOPEN_FIND_MODE_ENV not in target_env:
        modes = {select_rocm_miopen_find_mode(arch, "rocm") for arch in arches}
        chosen_mode = next(iter(modes)) if len(modes) == 1 else DEFAULT_ROCM_MIOPEN_FIND_MODE
        assert chosen_mode is not None
        target_env[MIOPEN_FIND_MODE_ENV] = chosen_mode
        updates[MIOPEN_FIND_MODE_ENV] = chosen_mode

    supported = _resolve_aotriton_arches(
        supported_aotriton_arches=supported_aotriton_arches,
        torch_lib_dir=torch_lib_dir,
        torch_module=torch_module,
    )
    if ROCM_AOTRITON_ENV not in target_env and all(
        arch_in_aotriton_set(arch, supported) for arch in arches
    ):
        target_env[ROCM_AOTRITON_ENV] = "1"
        updates[ROCM_AOTRITON_ENV] = "1"

    return updates


def configure_rocm_env_for_device(
    device_type: str,
    device_index: int | None = None,
    *,
    env: MutableMapping[str, str] | None = None,
    torch_module: Any = None,
    supported_aotriton_arches: Iterable[str] | None = None,
    torch_lib_dir: Path | None = None,
    model: str | None = None,
) -> dict[str, str]:
    """Configure ROCm env vars for a resolved torch device.

    Returns the mapping of newly set variables; leaves non-ROCm backends, allowlisted
    gfx906 models' GEMM setting, and any explicit user setting untouched.
    """
    target_env = os.environ if env is None else env
    if device_type != "cuda":
        return {}
    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is None or not getattr(getattr(mod, "version", None), "hip", None):
        return {}
    updates: dict[str, str] = {}
    if configure_rocm_miopen_for_device(
        device_type, device_index, env=target_env, torch_module=mod, model=model
    ):
        updates[MIOPEN_GEMM_ENV] = "0"
    arch = rocm_gfx_arch(device_index, torch_module=mod)
    supported = _resolve_aotriton_arches(
        supported_aotriton_arches=supported_aotriton_arches,
        torch_lib_dir=torch_lib_dir,
        torch_module=mod,
    )
    decisions = rocm_env_decisions(
        arch,
        "rocm",
        target_env,
        supported_aotriton_arches=supported,
        model=model,
    )
    for key, val in decisions.items():
        target_env[key] = val
        updates[key] = val
    return updates


def rocm_sdpa_kernel_name(
    device_type: str,
    device_index: int | None = None,
    *,
    force_math: bool = False,
    uses_mlx: bool = False,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
    supported_aotriton_arches: Iterable[str] | None = None,
) -> str:
    """Describe the SDPA attention kernel active for ``device_type``/``device_index``."""
    if uses_mlx:
        return "mlx"
    if force_math:
        return "math (fallback)"
    if device_type != "cuda":
        return f"{device_type}-sdpa"
    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is None or not getattr(getattr(mod, "version", None), "hip", None):
        return "cuda-sdpa"
    target_env = os.environ if env is None else env
    arch = rocm_gfx_arch(device_index, torch_module=mod)
    supported = _resolve_aotriton_arches(
        supported_aotriton_arches=supported_aotriton_arches, torch_module=mod
    )
    exp_val = target_env.get(ROCM_AOTRITON_ENV, "0")
    if arch_in_aotriton_set(arch, supported) and exp_val not in ("", "0"):
        return f"rocm-aotriton-flash ({arch})"
    return f"rocm-math ({arch})" if arch else "rocm-math"
