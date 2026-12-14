"""ROCm MIOpen environment safeguards for gfx906 (AMD Radeon VII / Vega 20).

On ROCm 7.2 / PyTorch 2.13, MIOpen's GEMM convolution path segfaults on gfx906
during 1x1 convolutions on 1x1 feature maps (NAFNet's channel attention in SIDD,
GoPro, REDS and LocalSR Faces). Setting ``MIOPEN_DEBUG_CONV_GEMM=0`` before
torch/MIOpen initialises avoids the crash while matching CPU output within +-1
level. Other ROCm architectures (gfx11xx, gfx12xx, ...), CUDA, MPS and any
value the user already set are left untouched.

Standard library only so worker startup can run this before ``torch`` is
imported.
"""

from __future__ import annotations

import ast
import os
import sys
from collections.abc import Mapping, MutableMapping
from importlib.util import find_spec
from pathlib import Path
from typing import Any

MIOPEN_GEMM_ENV = "MIOPEN_DEBUG_CONV_GEMM"
GFX906_ARCH = "gfx906"
_DEFAULT_KFD_ROOT = Path("/sys/class/kfd")
_DEFAULT_PLATFORM: str | None = None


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


def configure_rocm_miopen_for_device(
    device_type: str,
    device_index: int | None = None,
    *,
    env: MutableMapping[str, str] | None = None,
    torch_module: Any = None,
) -> bool:
    """Set ``MIOPEN_DEBUG_CONV_GEMM=0`` when ``device_type``/``device_index`` is ROCm gfx906.

    Leaves other architectures, CUDA/MPS/CPU, and any explicit user setting untouched.
    """
    target_env = os.environ if env is None else env
    if MIOPEN_GEMM_ENV in target_env:
        return False
    if device_type != "cuda":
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
) -> bool:
    """Set ``MIOPEN_DEBUG_CONV_GEMM=0`` before torch/MIOpen load when only gfx906 is visible.

    When ``torch`` is not yet imported, checks whether the installed build is ROCm and reads
    visible Linux KFD GPU nodes without importing ``torch``. When ``torch`` is already loaded,
    inspects ``torch.version.hip`` and ``gcnArchName``. On a mixed-architecture host (e.g.
    gfx1200 + gfx906 both visible), leaves the process env unset at startup so non-gfx906 jobs
    are unaffected; ``configure_rocm_miopen_for_device`` still guards a gfx906 target.
    """
    target_env = os.environ if env is None else env
    if MIOPEN_GEMM_ENV in target_env:
        return False

    mod = torch_module if torch_module is not None else sys.modules.get("torch")
    if mod is not None and kfd_root is None and rocm_installed is None:
        if not getattr(getattr(mod, "version", None), "hip", None):
            return False
        try:
            if not mod.cuda.is_available():
                return False
            count = int(mod.cuda.device_count())
        except (RuntimeError, AssertionError, AttributeError):
            return False
        if count <= 0:
            return False
        arches = [rocm_gfx_arch(i, torch_module=mod) for i in range(count)]
        if all(arch == GFX906_ARCH for arch in arches):
            target_env[MIOPEN_GEMM_ENV] = "0"
            return True
        return False

    effective_platform = platform or _DEFAULT_PLATFORM or sys.platform
    if effective_platform != "linux":
        return False
    is_rocm = _is_rocm_torch_installed() if rocm_installed is None else rocm_installed
    if not is_rocm:
        return False
    arches = kfd_visible_rocm_arches(kfd_root=kfd_root, env=target_env)
    if arches and set(arches) == {GFX906_ARCH}:
        target_env[MIOPEN_GEMM_ENV] = "0"
        return True
    return False
