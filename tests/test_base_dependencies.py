"""Verify top-level third-party imports in src/localsr match pyproject.toml base dependencies."""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src"
PACKAGE_ROOT = SRC_ROOT / "localsr"
STDLIB_MODULES = sys.stdlib_module_names | {"__future__"}

# Distribution names in pyproject.toml whose top-level import name differs from the
# normalized distribution name (hyphens replaced with underscores).
DIST_TO_IMPORTS: dict[str, tuple[str, ...]] = {
    "opencv-python-headless": ("cv2",),
    "pillow": ("PIL",),
    "pyobjc-framework-coreml": ("CoreML",),
}

# Optional, lazily imported model subpackages that rely on optional extras ([video], MLX,
# or transitive model dependencies) and are never imported at top level by core/worker code.
OPTIONAL_LAZY_SUBPACKAGES: tuple[str, ...] = (
    "localsr.image_models.kandinsky_i2i",
    "localsr.image_models.kandinsky_sr",
    "localsr.image_models.steppe",
    "localsr.video_models.flashvsr.mlx_flashvsr",
    "localsr.video_models.flashvsr.torch_flashvsr",
    "localsr.video_models.seedvr2.vendor",
)

# Lazily imported optional engine packages whose submodules may import OPTIONAL_LAZY_SUBPACKAGES
# at top level, because the engines themselves are only imported lazily when invoked.
OPTIONAL_ENGINE_PACKAGES: tuple[str, ...] = (
    "localsr.image_models.vosr",
    "localsr.video_models.flashvsr",
    "localsr.video_models.kandinsky_vsr",
    "localsr.video_models.seedvr2",
)

# Apple Silicon implementation modules loaded only after their engine selects MLX.
OPTIONAL_MLX_MODULES = (
    "localsr.image_models.vosr.mlx_models",
    "localsr.video_models.kandinsky_vsr.mlx_dit",
    "localsr.video_models.kandinsky_vsr.mlx_kvae",
    "localsr.video_models.kandinsky_vsr.mlx_nabla_attn",
    "localsr.video_models.rife.mlx_rife",
    "localsr.video_models.seedvr2.mlx_dit",
    "localsr.video_models.seedvr2.mlx_vae",
)


SUPPORTED_ENVIRONMENTS: tuple[dict[str, str], ...] = tuple(
    {
        "sys_platform": sys_platform,
        "os_name": os_name,
        "platform_system": platform_system,
        "platform_machine": machine,
        "python_version": py_ver,
        "python_full_version": f"{py_ver}.0",
        "implementation_name": "cpython",
    }
    for sys_platform, os_name, platform_system, machines in (
        ("linux", "posix", "Linux", ("x86_64", "aarch64")),
        ("darwin", "posix", "Darwin", ("x86_64", "arm64")),
        ("win32", "nt", "Windows", ("AMD64", "ARM64")),
    )
    for machine in machines
    for py_ver in ("3.11", "3.12", "3.13", "3.14")
)


def _dist_name(requirement: str) -> str:
    return re.split(r"[<>=!~;\s\[]", requirement, maxsplit=1)[0].strip().lower().replace("_", "-")


def _classify_dependency_imports(requirements: list[str]) -> tuple[set[str], set[str]]:
    by_dist: dict[str, list[Requirement]] = {}
    for raw in requirements:
        req = Requirement(raw)
        dist = _dist_name(req.name)
        by_dist.setdefault(dist, []).append(req)

    unconditional: set[str] = set()
    marker_gated: set[str] = set()
    for dist, reqs in by_dist.items():
        imports = DIST_TO_IMPORTS.get(dist, (dist.replace("-", "_"),))
        covers_all = all(
            any(req.marker is None or req.marker.evaluate(env) for req in reqs)
            for env in SUPPORTED_ENVIRONMENTS
        )
        target = unconditional if covers_all else marker_gated
        target.update(imports)
    return unconditional, marker_gated


def _base_import_names(pyproject_path: Path) -> tuple[set[str], set[str]]:
    """Return (unconditional_imports, marker_gated_imports) declared in [project].dependencies."""
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    return _classify_dependency_imports(data["project"]["dependencies"])


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(SRC_ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _in_packages(module: str, prefixes: tuple[str, ...]) -> bool:
    return any(module == prefix or module.startswith(f"{prefix}.") for prefix in prefixes)


def _catches_import_error(handlers: list[ast.ExceptHandler]) -> bool:
    for handler in handlers:
        if handler.type is None:
            return True
        caught = ast.unparse(handler.type)
        if any(name in caught for name in ("ImportError", "ModuleNotFoundError", "Exception")):
            return True
    return False


def top_level_third_party_imports(source: str) -> list[tuple[int, str, bool]]:
    """Return (lineno, top_level_module, platform_guarded) for unguarded top-level imports.

    Skips imports inside functions/methods, ``if TYPE_CHECKING:`` blocks, ``try`` blocks that
    catch ``ImportError``/``ModuleNotFoundError``, stdlib modules, and ``localsr`` imports.
    """
    tree = ast.parse(source)
    found: list[tuple[int, str, bool]] = []

    def visit(
        statements: list[ast.stmt],
        *,
        platform_guarded: bool = False,
        import_guarded: bool = False,
        type_checking: bool = False,
    ) -> None:
        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if isinstance(node, ast.Import):
                if not import_guarded and not type_checking:
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        if top and top not in STDLIB_MODULES and top != "localsr":
                            found.append((node.lineno, top, platform_guarded))
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and not import_guarded and not type_checking:
                    top = (node.module or "").split(".", 1)[0]
                    if top and top not in STDLIB_MODULES and top != "localsr":
                        found.append((node.lineno, top, platform_guarded))
            elif isinstance(node, ast.If):
                condition = ast.unparse(node.test)
                is_type_checking = "TYPE_CHECKING" in condition
                is_platform = any(
                    token in condition for token in ("sys.platform", "os.name", "platform.")
                )
                visit(
                    node.body,
                    platform_guarded=platform_guarded or is_platform,
                    import_guarded=import_guarded,
                    type_checking=type_checking or is_type_checking,
                )
                visit(
                    node.orelse,
                    platform_guarded=platform_guarded or is_platform,
                    import_guarded=import_guarded,
                    type_checking=type_checking,
                )
            elif isinstance(node, (ast.Try, ast.TryStar)):
                catches = _catches_import_error(node.handlers)
                visit(
                    node.body,
                    platform_guarded=platform_guarded,
                    import_guarded=import_guarded or catches,
                    type_checking=type_checking,
                )
                for handler in node.handlers:
                    visit(
                        handler.body,
                        platform_guarded=platform_guarded,
                        import_guarded=import_guarded,
                        type_checking=type_checking,
                    )
                visit(
                    node.orelse,
                    platform_guarded=platform_guarded,
                    import_guarded=import_guarded,
                    type_checking=type_checking,
                )
                visit(
                    node.finalbody,
                    platform_guarded=platform_guarded,
                    import_guarded=import_guarded,
                    type_checking=type_checking,
                )
            elif isinstance(node, ast.Match):
                for case in node.cases:
                    visit(
                        case.body,
                        platform_guarded=platform_guarded,
                        import_guarded=import_guarded,
                        type_checking=type_checking,
                    )
            elif isinstance(node, (ast.ClassDef, ast.With, ast.AsyncWith, ast.For, ast.While)):
                visit(
                    node.body,
                    platform_guarded=platform_guarded,
                    import_guarded=import_guarded,
                    type_checking=type_checking,
                )
                if hasattr(node, "orelse"):
                    visit(
                        node.orelse,
                        platform_guarded=platform_guarded,
                        import_guarded=import_guarded,
                        type_checking=type_checking,
                    )

    visit(tree.body)
    return found


def _top_level_internal_imports(path: Path) -> list[tuple[int, str]]:
    """Return (lineno, dotted_target) for non-TYPE_CHECKING top-level localsr imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[int, str]] = []

    def visit(statements: list[ast.stmt], *, type_checking: bool = False) -> None:
        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if isinstance(node, ast.Import) and not type_checking:
                for alias in node.names:
                    if alias.name == "localsr" or alias.name.startswith("localsr."):
                        found.append((node.lineno, alias.name))
            elif isinstance(node, ast.ImportFrom) and not type_checking:
                if node.level > 0:
                    parts = list(path.relative_to(SRC_ROOT).parts[:-1])
                    if node.level > 1:
                        parts = parts[: -(node.level - 1)]
                    base = ".".join(parts + ([node.module] if node.module else []))
                    found.append((node.lineno, base))
                    for alias in node.names:
                        found.append((node.lineno, f"{base}.{alias.name}"))
                elif node.module and (
                    node.module == "localsr" or node.module.startswith("localsr.")
                ):
                    found.append((node.lineno, node.module))
                    for alias in node.names:
                        found.append((node.lineno, f"{node.module}.{alias.name}"))
            elif isinstance(node, ast.If):
                is_type_checking = "TYPE_CHECKING" in ast.unparse(node.test)
                visit(node.body, type_checking=type_checking or is_type_checking)
                visit(node.orelse, type_checking=type_checking)
            elif isinstance(node, (ast.Try, ast.TryStar)):
                visit(node.body, type_checking=type_checking)
                for handler in node.handlers:
                    visit(handler.body, type_checking=type_checking)
                visit(node.orelse, type_checking=type_checking)
                visit(node.finalbody, type_checking=type_checking)
            elif isinstance(node, (ast.ClassDef, ast.With, ast.AsyncWith)):
                visit(node.body, type_checking=type_checking)

    visit(tree.body)
    return found


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import cv2\n", [(1, "cv2", False)]),
        ("from einops import rearrange\n", [(1, "einops", False)]),
        ("import os\nfrom pathlib import Path\n", []),
        ("from localsr.core import pipeline\nfrom . import grain\n", []),
        ("def f():\n    import diffusers\n", []),
        ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import diffusers\n", []),
        ("try:\n    import flash_attn\nexcept ImportError:\n    flash_attn = None\n", []),
        ("if sys.platform == 'darwin':\n    import coremltools\n", [(2, "coremltools", True)]),
    ],
)
def test_ast_scanner_examples(source: str, expected: list[tuple[int, str, bool]]) -> None:
    assert top_level_third_party_imports(source) == expected


def test_classify_dependency_imports_handles_complementary_python_markers() -> None:
    unconditional, marker_gated = _classify_dependency_imports(
        [
            "opencv-python-headless==4.10.0.84",
            "numpy>=1.24.0,<2.0; python_version < '3.13'",
            "numpy>=2.1.0,<3.0; python_version >= '3.13'",
            "tomli>=2.0; python_version < '3.12'",
            "coremltools>=9.0,<10; sys_platform == 'darwin' and platform_machine == 'arm64'",
        ]
    )
    assert unconditional == {"cv2", "numpy"}
    assert marker_gated == {"tomli", "coremltools"}


def test_top_level_third_party_imports_are_base_dependencies() -> None:
    pyproject = ROOT / "pyproject.toml"
    unconditional, marker_gated = _base_import_names(pyproject)
    all_base = unconditional | marker_gated
    with pyproject.open("rb") as file:
        video = tomllib.load(file)["project"]["optional-dependencies"]["video"]
    _, video_marker_gated = _classify_dependency_imports(video)
    violations: list[str] = []

    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        module = _module_name(path)
        if _in_packages(module, OPTIONAL_LAZY_SUBPACKAGES):
            continue
        rel = path.relative_to(ROOT).as_posix()
        for lineno, imported, platform_guarded in top_level_third_party_imports(
            path.read_text(encoding="utf-8")
        ):
            allowed = all_base if platform_guarded else unconditional
            if (
                imported == "mlx"
                and module in OPTIONAL_MLX_MODULES
                and imported in video_marker_gated
            ):
                continue
            if imported not in allowed:
                violations.append(
                    f"{rel}:{lineno} imports {imported!r} at module top level, "
                    "which is not in [project].dependencies"
                )

    assert not violations, "\n".join(violations)


def test_optional_lazy_subpackages_are_not_imported_at_top_level_by_core() -> None:
    optional_all = OPTIONAL_LAZY_SUBPACKAGES + OPTIONAL_ENGINE_PACKAGES
    violations: list[str] = []

    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        module = _module_name(path)
        if module in OPTIONAL_MLX_MODULES:
            continue
        forbidden = OPTIONAL_MLX_MODULES
        if not _in_packages(module, optional_all):
            forbidden += optional_all
        rel = path.relative_to(ROOT).as_posix()
        for lineno, target in _top_level_internal_imports(path):
            if _in_packages(target, forbidden):
                violations.append(
                    f"{rel}:{lineno} imports optional subpackage {target!r} at module top level"
                )

    assert not violations, "\n".join(violations)


def test_opencv_pin_is_consistent_and_headless_only() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    base_deps = pyproject["project"]["dependencies"]
    opencv_reqs = [req for req in base_deps if _dist_name(req).startswith("opencv")]
    assert opencv_reqs == ["opencv-python-headless==4.10.0.84"]

    all_extras = pyproject["project"].get("optional-dependencies", {})
    for extra, reqs in all_extras.items():
        extra_opencv = [req for req in reqs if _dist_name(req).startswith("opencv")]
        assert extra_opencv == [], f"extra {extra!r} should not pin OpenCV: {extra_opencv}"

    for lock_path in sorted((ROOT / "requirements" / "locks").glob("*.txt")):
        lines = [
            line.strip()
            for line in lock_path.read_text(encoding="utf-8").splitlines()
            if line.strip().lower().startswith("opencv")
        ]
        assert lines == ["opencv-python-headless==4.10.0.84 \\"], (
            f"{lock_path.relative_to(ROOT)} has unexpected OpenCV pins: {lines}"
        )

    for req_in in sorted((ROOT / "requirements").glob("*.in")):
        text = req_in.read_text(encoding="utf-8").lower()
        assert "opencv" not in text, f"{req_in.relative_to(ROOT)} pins an OpenCV variant"

    install_media = (ROOT / "packaging" / "ffmpeg" / "install_media_runtime.py").read_text(
        encoding="utf-8"
    )
    assert 'OPENCV_SDIST = "opencv-python-headless-4.10.0.84.tar.gz"' in install_media

    build_opencv = (ROOT / "scripts" / "build_macos_face_runtime.py").read_text(encoding="utf-8")
    assert 'SOURCE_DIRECTORY = "opencv-python-headless-4.10.0.84"' in build_opencv
