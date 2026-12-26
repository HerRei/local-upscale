"""Runtime discovery for the on-demand macOS MLX component (LOCALSR_MLX_DIR).

The default macOS installer omits the ~238 MB MLX runtime (mlx/, libmlx.dylib,
mlx.metallib) and downloads it as a signed component when the user installs or
uses FlashVSR or opts into Kandinsky ImageSR MLX acceleration. When the host
sets LOCALSR_MLX_DIR to a verified component folder, this helper wires it into
sys.path and the macOS library fallback path without importing mlx eagerly.
"""

from __future__ import annotations

import importlib
import os
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Any

MLX_DIR_ENV = "LOCALSR_MLX_DIR"
_DYLD_FALLBACK_ENV = "DYLD_FALLBACK_LIBRARY_PATH"


def _has_mlx_payload(directory: Path) -> bool:
    return (directory / "mlx").is_dir() or (directory / "mlx.py").is_file()


def mlx_component_dir() -> Path | None:
    """Return the resolved LOCALSR_MLX_DIR path when configured and present, else None."""
    raw = os.environ.get(MLX_DIR_ENV, "").strip()
    if not raw:
        return None
    try:
        candidate = Path(raw).expanduser().resolve(strict=True)
    except OSError:
        return None
    if not candidate.is_dir():
        return None
    return candidate


def _prepend_sys_path(directory: Path) -> bool:
    target_str = str(directory)
    for entry in sys.path:
        if entry == target_str:
            return False
        if entry:
            try:
                if Path(entry).resolve() == directory:
                    return False
            except OSError:
                continue
    sys.path.insert(0, target_str)
    importlib.invalidate_caches()
    return True


def _prepend_dyld_fallback(directories: list[Path]) -> None:
    if sys.platform != "darwin":
        return
    existing = [item for item in os.environ.get(_DYLD_FALLBACK_ENV, "").split(":") if item]
    additions: list[str] = []
    for directory in directories:
        text = str(directory)
        if text not in existing and text not in additions:
            additions.append(text)
    if additions:
        os.environ[_DYLD_FALLBACK_ENV] = ":".join([*additions, *existing])


def configure_mlx_runtime(component_dir: str | os.PathLike[str] | None = None) -> Path | None:
    """Activate an on-demand MLX component folder on sys.path and library search paths.

    Returns the resolved component directory when activated, or None when absent
    or incomplete. Never imports mlx and never raises on missing directories.
    """
    if component_dir is not None:
        try:
            target = Path(component_dir).expanduser().resolve(strict=True)
        except OSError:
            return None
        if not target.is_dir():
            return None
    else:
        target = mlx_component_dir()
        if target is None:
            return None

    if not _has_mlx_payload(target):
        return None

    _prepend_sys_path(target)

    lib_dirs: list[Path] = []
    mlx_lib = target / "mlx" / "lib"
    if mlx_lib.is_dir():
        lib_dirs.append(mlx_lib)
    if any(target.glob("*.dylib")):
        lib_dirs.append(target)
    if lib_dirs:
        _prepend_dyld_fallback(lib_dirs)
    return target


def _safe_find_mlx_spec():
    try:
        return find_spec("mlx")
    except (ImportError, ValueError, OSError):
        return None


def _spec_directories(spec: Any) -> list[Path]:
    directories: list[Path] = []
    locations = getattr(spec, "submodule_search_locations", None)
    if locations:
        for loc in locations:
            try:
                directories.append(Path(loc).resolve())
            except OSError:
                continue
    origin = getattr(spec, "origin", None)
    if origin and origin != "namespace":
        try:
            directories.append(Path(origin).resolve().parent)
        except OSError:
            pass
    return directories


def is_mlx_available(*, probe: bool = False) -> bool:
    """Return whether MLX is discoverable (and optionally passes the child Metal probe)."""
    configure_mlx_runtime()
    if "mlx.core" in sys.modules:
        return sys.modules["mlx.core"] is not None
    if _safe_find_mlx_spec() is None:
        return False
    if probe:
        from localsr.core.video_engines import mlx_usable

        return mlx_usable()
    return True


def describe_mlx_runtime() -> dict[str, Any]:
    """Report MLX runtime availability and asset presence without importing mlx."""
    activated = configure_mlx_runtime()
    if "mlx.core" in sys.modules and sys.modules["mlx.core"] is None:
        return {
            "available": False,
            "source": "missing",
            "component_dir": str(activated) if activated is not None else None,
            "has_metallib": False,
            "has_dylib": False,
        }

    spec = _safe_find_mlx_spec()
    if spec is None:
        return {
            "available": False,
            "source": "missing",
            "component_dir": str(activated) if activated is not None else None,
            "has_metallib": False,
            "has_dylib": False,
        }

    spec_dirs = _spec_directories(spec)
    from_component = activated is not None and any(
        directory == activated or activated in directory.parents for directory in spec_dirs
    )

    search_dirs: list[Path] = []
    for directory in spec_dirs:
        search_dirs.extend([directory / "lib", directory, directory.parent])
    if activated is not None:
        search_dirs.extend([activated / "mlx" / "lib", activated])

    has_metallib = any((directory / "mlx.metallib").is_file() for directory in search_dirs)
    has_dylib = any((directory / "libmlx.dylib").is_file() for directory in search_dirs)

    return {
        "available": True,
        "source": "component" if from_component else "bundled",
        "component_dir": str(activated) if activated is not None else None,
        "has_metallib": has_metallib,
        "has_dylib": has_dylib,
    }
