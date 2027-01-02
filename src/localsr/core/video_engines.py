"""Registry seam for temporal video engines.

The frame-by-frame path (model_kind "spandrel_image") runs through the
existing InferenceEngine and needs no entry here. Every other kind names
vendored engine code that loads a downloaded bundle and processes clips.
Resolution failures raise TemporalEngineUnavailable with a message fit for
the status bar, so an engine missing from a build degrades gracefully.
"""

from __future__ import annotations

import ast
import functools
import json
import logging
import os
import platform
import subprocess
import sys
import threading
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path

SPANDREL_IMAGE_KIND = "spandrel_image"
MLX_PROBE_ARGUMENT = "--mlx-probe"
MLX_PROBE_SECONDS = 60
MLX_PROBE_CACHE_ENV = "LOCALSR_MLX_PROBE_CACHE"
_MLX_PROBE_DISABLED = frozenset({"0", "false", "no", "off"})

logger = logging.getLogger(__name__)


class TemporalEngineUnavailable(RuntimeError):
    pass


def seedvr2_runtime_issue() -> str | None:
    """The Intel Mac engine's PyTorch 2.2 cannot register modern Diffusers custom ops."""
    from localsr.core.edition import (
        LEGACY_APPLE_SILICON_MACOS_REASON,
        is_legacy_apple_silicon_macos,
    )

    if is_legacy_apple_silicon_macos():
        return LEGACY_APPLE_SILICON_MACOS_REASON
    try:
        torch_version = tuple(int(part) for part in version("torch").split(".")[:2])
        diffusers_version = tuple(int(part) for part in version("diffusers").split(".")[:2])
    except PackageNotFoundError:
        return (
            "SeedVR2 requires the optional video runtime. Frame-by-frame video remains available."
        )
    if torch_version < (2, 5) and diffusers_version >= (0, 38):
        return (
            "SeedVR2 is unavailable with this engine's PyTorch version. "
            "Use a compatible CUDA, ROCm or Metal engine for SeedVR2. "
            "Frame-by-frame video remains available."
        )
    return None


LIVE_NOT_APPLE_SILICON = "Live ×2 runs on the Neural Engine of Apple silicon Macs only."
LIVE_NO_CORE_ML = (
    "Live ×2 needs Core ML, which this build of LocalSR cannot load. Choose another video model."
)


def live_runtime_issue() -> str | None:
    """Live ×2 (Labs) runs on the Neural Engine of Apple silicon Macs, through Core ML."""
    from localsr.core.edition import (
        LEGACY_APPLE_SILICON_MACOS_REASON,
        is_legacy_apple_silicon_macos,
    )

    if sys.platform != "darwin" or platform.machine().lower() != "arm64":
        return LIVE_NOT_APPLE_SILICON
    if is_legacy_apple_silicon_macos():
        return LEGACY_APPLE_SILICON_MACOS_REASON
    # coreml_runtime.coreml_available without importing that module (and PyTorch with it) at
    # the engine's handshake: coremltools' native module is there.
    spec = find_spec("coremltools")
    locations = spec.submodule_search_locations if spec is not None else None
    if not any(any(Path(place).glob("libcoremlpython*.so")) for place in (locations or ())):
        return LIVE_NO_CORE_ML
    if os.environ.get("LOCALSR_DISABLE_COREML", "").strip().lower() in {"1", "true", "yes", "on"}:
        return LIVE_NO_CORE_ML
    return None


def kandinsky_vsr_runtime_issue() -> str | None:
    """Kandinsky VSR 2.0 needs Diffusers 0.42, PyTorch 2.5 and gguf."""
    from localsr.core.edition import (
        LEGACY_APPLE_SILICON_MACOS_REASON,
        is_legacy_apple_silicon_macos,
    )

    if is_legacy_apple_silicon_macos():
        return LEGACY_APPLE_SILICON_MACOS_REASON
    missing = (
        "Kandinsky VSR 2.0 requires the optional video runtime. "
        "Frame-by-frame video remains available."
    )
    try:
        torch_version = tuple(int(part) for part in version("torch").split(".")[:2])
        diffusers_version = tuple(int(part) for part in version("diffusers").split(".")[:2])
    except (PackageNotFoundError, ValueError):
        return missing
    if torch_version < (2, 5) or diffusers_version < (0, 42):
        return (
            "Kandinsky VSR 2.0 is unavailable with this engine's PyTorch or Diffusers version. "
            "Use a CUDA, ROCm or Metal engine for it. Frame-by-frame video remains available."
        )
    try:
        version("gguf")
    except PackageNotFoundError:
        return missing
    return None


_FLASHVSR_TORCH_ISSUE = (
    "FlashVSR requires Apple Silicon (macOS arm64), NVIDIA CUDA, or AMD ROCm. "
    "Frame-by-frame video remains available."
)


def _torch_version_file_has_cuda_or_hip() -> bool:
    """Read ``cuda`` and ``hip`` from ``torch/version.py`` without importing ``torch``."""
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
        values: dict[str, str | None] = {}
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                name = node.targets[0].id
                value_node = node.value
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.value is not None
            ):
                name = node.target.id
                value_node = node.value
            else:
                continue
            if (
                name in {"cuda", "hip"}
                and isinstance(value_node, ast.Constant)
                and (value_node.value is None or isinstance(value_node.value, str))
            ):
                values[name] = value_node.value
        return bool(values.get("hip") or values.get("cuda"))
    return False


def _torch_supports_flashvsr() -> bool:
    if "torch" in sys.modules:
        torch_module = sys.modules["torch"]
        if torch_module is None:
            return False
        torch_version = getattr(torch_module, "version", None)
        return bool(getattr(torch_version, "hip", None) or getattr(torch_version, "cuda", None))
    try:
        torch_ver = version("torch")
    except PackageNotFoundError:
        return False
    local = torch_ver.partition("+")[2].lower()
    if local.startswith(("cu", "rocm")):
        return True
    if local.startswith(("cpu", "xpu")):
        return False
    return _torch_version_file_has_cuda_or_hip()


def flashvsr_runtime_issue() -> str | None:
    """FlashVSR runs on Apple Silicon via MLX or on NVIDIA CUDA / AMD ROCm via PyTorch."""
    from localsr.core.edition import (
        LEGACY_APPLE_SILICON_MACOS_REASON,
        is_legacy_apple_silicon_macos,
    )

    if sys.platform == "darwin" and platform.machine().lower() == "arm64":
        if is_legacy_apple_silicon_macos():
            return LEGACY_APPLE_SILICON_MACOS_REASON
        if not mlx_installed():
            return (
                "FlashVSR requires MLX on Apple Silicon, which is not installed in this build. "
                "Frame-by-frame video remains available."
            )
        if not mlx_usable():
            return (
                "FlashVSR could not start MLX on this Mac. Frame-by-frame video remains available."
            )
        return None
    if _torch_supports_flashvsr():
        return None
    return _FLASHVSR_TORCH_ISSUE


def mlx_installed() -> bool:
    from localsr.core.mlx_runtime import configure_mlx_runtime

    configure_mlx_runtime()
    if "mlx.core" in sys.modules:
        return sys.modules["mlx.core"] is not None
    try:
        return find_spec("mlx") is not None
    except (ImportError, ValueError, OSError):
        return False


def mlx_probe_main() -> int:
    """Child side of ``mlx_usable``: load MLX and run one tiny Metal computation."""
    from localsr.core.edition import is_legacy_apple_silicon_macos

    if is_legacy_apple_silicon_macos():
        return 1
    import mlx.core as mx

    mx.eval(mx.zeros(4) + 1)
    return 0


def mlx_usable() -> bool:
    """Whether MLX loads and computes on this Mac, checked in a child process.

    MLX ends the process with a trap, not an exception, when its Metal library does not
    load (0.6.0 on macOS 14 and 15, issue #183). Importing it in the engine itself would
    take the whole engine down at the handshake, so only a child ever tries first.
    """
    from localsr.core.edition import is_legacy_apple_silicon_macos

    if is_legacy_apple_silicon_macos():
        return False
    if sys.modules.get("mlx.core") is not None:
        return True
    with _MLX_CHECK_LOCK:
        return _mlx_child_check()


_MLX_CHECK_LOCK = threading.Lock()


def start_mlx_check() -> None:
    """Start the MLX check in the background where FlashVSR would use it, so the handshake
    finds its answer (mlx_usable waits for a check under way rather than starting another)."""
    from localsr.core.edition import is_legacy_apple_silicon_macos

    if (
        sys.platform == "darwin"
        and platform.machine().lower() == "arm64"
        and not is_legacy_apple_silicon_macos()
        and mlx_installed()
    ):
        threading.Thread(target=mlx_usable, name="mlx-check", daemon=True).start()


def mlx_probe_cache_path() -> Path | None:
    """Where a positive MLX child-probe verdict is cached per build and macOS version."""
    override = os.environ.get(MLX_PROBE_CACHE_ENV)
    if override is not None:
        cleaned = override.strip()
        if cleaned.lower() in _MLX_PROBE_DISABLED:
            return None
        if cleaned:
            return Path(cleaned)
    from localsr.core.media_features import probe_cache_path

    return probe_cache_path().with_name("mlx-probe.json")


def _mlx_probe_key() -> str | None:
    """Build + macOS + MLX package stamp; any app/OS/MLX update forces a fresh child probe."""
    paths = [sys.executable]
    if not getattr(sys, "frozen", False):
        spec = find_spec("mlx")
        if spec is None:
            return None
        origin = getattr(spec, "origin", None)
        locations = getattr(spec, "submodule_search_locations", None)
        if not origin and locations:
            origin = str(next(iter(locations)))
        if not origin:
            return None
        paths.append(origin)
    parts = [platform.mac_ver()[0]]
    for path in paths:
        try:
            stat = os.stat(path)
        except OSError:
            return None
        parts.append(f"{os.path.realpath(path)}:{stat.st_size}:{stat.st_mtime_ns}")
    try:
        parts.append(version("mlx"))
    except PackageNotFoundError:
        parts.append("")
    return "|".join(parts)


@functools.cache
def _mlx_child_check() -> bool:
    cache_path = mlx_probe_cache_path()
    key = _mlx_probe_key() if cache_path is not None else None
    if cache_path is not None and key is not None:
        try:
            kept = json.loads(cache_path.read_text(encoding="utf-8"))
            if kept.get("key") == key and kept.get("usable") is True:
                return True
        except (OSError, ValueError, AttributeError):
            pass
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command += ["-m", "localsr.worker"]
    try:
        completed = subprocess.run(
            [*command, MLX_PROBE_ARGUMENT],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=MLX_PROBE_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.warning("The MLX check could not run: %s", error)
        return False
    if completed.returncode != 0:
        tail = completed.stderr.decode("utf-8", "replace").splitlines()[-8:]
        logger.warning(
            "MLX is not usable on this Mac (exit %s); FlashVSR is off:\n%s",
            completed.returncode,
            "\n".join(tail),
        )
        return False
    if cache_path is not None and key is not None:
        temporary = cache_path.with_name(
            f".{cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps({"key": key, "usable": True}), encoding="utf-8")
            os.replace(temporary, cache_path)
        except OSError:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return True


def resolve_video_engine(kind: str):
    """Return the engine factory for a temporal model kind.

    Returns None for the frame-by-frame kind. Raises
    TemporalEngineUnavailable for kinds this build cannot serve.
    """
    if kind == SPANDREL_IMAGE_KIND:
        return None
    if kind == "seedvr2":
        from localsr.core.edition import (
            LEGACY_APPLE_SILICON_MACOS_REASON,
            is_legacy_apple_silicon_macos,
        )

        if is_legacy_apple_silicon_macos():
            raise TemporalEngineUnavailable(LEGACY_APPLE_SILICON_MACOS_REASON)
        try:
            from localsr.video_models.seedvr2.engine import SeedVR2Engine
        except ImportError as error:
            raise TemporalEngineUnavailable(
                "The SeedVR2 temporal engine is not installed in this build. "
                "Frame-by-frame video upscaling remains available."
            ) from error
        return SeedVR2Engine
    if kind == "flashvsr":
        if issue := flashvsr_runtime_issue():
            raise TemporalEngineUnavailable(issue)
        try:
            from localsr.video_models.flashvsr.engine import FlashVSREngine
        except ImportError as error:
            raise TemporalEngineUnavailable(
                "The FlashVSR temporal engine is not installed in this build. "
                "Frame-by-frame video upscaling remains available."
            ) from error
        return FlashVSREngine
    if kind == "kandinsky_vsr":
        if issue := kandinsky_vsr_runtime_issue():
            raise TemporalEngineUnavailable(issue)
        try:
            from localsr.video_models.kandinsky_vsr.engine import KandinskyVSREngine
        except ImportError as error:
            raise TemporalEngineUnavailable(
                "The Kandinsky VSR temporal engine is not installed in this build. "
                "Frame-by-frame video upscaling remains available."
            ) from error
        return KandinskyVSREngine
    if kind == "live_ane":
        from localsr.core.live_video import LiveEngine, runtime_issue

        if issue := runtime_issue():
            raise TemporalEngineUnavailable(issue)
        return LiveEngine
    raise TemporalEngineUnavailable(
        f"Unknown video engine '{kind}'. Frame-by-frame video upscaling remains available."
    )
