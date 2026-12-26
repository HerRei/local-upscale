"""Tests for P6: MLX on-demand runtime component on macOS and graceful MPS fallback."""

from __future__ import annotations

import ast
import hashlib
import importlib
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import test_kandinsky_memory_plan as memory_plan_tests
from test_kandinsky_memory_plan import admission, make_engine
from test_kandinsky_sr import GIB, Q8

ROOT = Path(__file__).resolve().parents[1]
bundles_fixture = memory_plan_tests.bundles


def test_mlx_runtime_reports_unavailable_cleanly_when_absent(monkeypatch):
    from localsr.core import mlx_runtime

    monkeypatch.delenv(mlx_runtime.MLX_DIR_ENV, raising=False)
    monkeypatch.delitem(sys.modules, "mlx", raising=False)
    monkeypatch.delitem(sys.modules, "mlx.core", raising=False)
    monkeypatch.setattr(mlx_runtime, "find_spec", lambda name: None)

    assert mlx_runtime.mlx_component_dir() is None
    assert mlx_runtime.configure_mlx_runtime() is None
    assert mlx_runtime.is_mlx_available() is False
    status = mlx_runtime.describe_mlx_runtime()
    assert status["available"] is False
    assert status["source"] == "missing"
    assert status["component_dir"] is None


def test_mlx_runtime_discovers_and_loads_mock_component_dir(tmp_path: Path):
    component_dir = tmp_path / "mlx-component"
    mlx_pkg = component_dir / "mlx"
    lib_dir = mlx_pkg / "lib"
    lib_dir.mkdir(parents=True)
    (mlx_pkg / "__init__.py").write_text("", encoding="utf-8")
    (mlx_pkg / "core.py").write_text(
        "MOCK_COMPONENT = True\ndef is_available(_dev=None):\n    return True\ngpu = 'gpu'\n",
        encoding="utf-8",
    )
    (lib_dir / "libmlx.dylib").write_bytes(b"mock-libmlx")
    (lib_dir / "mlx.metallib").write_bytes(b"mock-metallib")

    # Run in an isolated subprocess with site-packages' mlx hidden behind sys.path ordering
    # and verify LOCALSR_MLX_DIR is discovered, added to sys.path, and loaded.
    code = f"""
import importlib.abc, json, os, sys
from pathlib import Path

component_root = Path({str(component_dir)!r}).resolve()
# Block any non-component mlx (such as .venv's mlx) so only LOCALSR_MLX_DIR can satisfy it.
class BlockBundledMlx(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "mlx" or fullname.startswith("mlx."):
            if str(component_root) not in sys.path:
                raise ModuleNotFoundError("bundled mlx absent")
        return None

sys.meta_path.insert(0, BlockBundledMlx())

from localsr.core import mlx_runtime
before = mlx_runtime.describe_mlx_runtime()
os.environ["LOCALSR_MLX_DIR"] = str(component_root)
activated = mlx_runtime.configure_mlx_runtime()
after = mlx_runtime.describe_mlx_runtime()
import mlx.core as mx
print(json.dumps({{
    "before_available": before["available"],
    "activated": str(activated) if activated else None,
    "in_sys_path": str(component_root) in sys.path,
    "after": after,
    "loaded_file": str(Path(mx.__file__).resolve()),
    "mock_flag": getattr(mx, "MOCK_COMPONENT", False),
    "dyld": os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", ""),
}}))
"""
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
    env.pop("LOCALSR_MLX_DIR", None)
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["before_available"] is False
    assert payload["activated"] == str(component_dir.resolve())
    assert payload["in_sys_path"] is True
    assert payload["after"]["available"] is True
    assert payload["after"]["source"] == "component"
    assert payload["after"]["has_metallib"] is True
    assert payload["after"]["has_dylib"] is True
    assert payload["loaded_file"] == str((mlx_pkg / "core.py").resolve())
    assert payload["mock_flag"] is True
    if sys.platform == "darwin":
        assert str(lib_dir.resolve()) in payload["dyld"].split(":")


def test_worker_starts_cleanly_without_mlx_and_kandinsky_uses_mps_fallback(
    bundles_fixture, monkeypatch
):
    from localsr.core import kandinsky_sr, mlx_runtime, video_engines

    monkeypatch.delenv(mlx_runtime.MLX_DIR_ENV, raising=False)
    monkeypatch.delitem(sys.modules, "mlx", raising=False)
    monkeypatch.delitem(sys.modules, "mlx.core", raising=False)
    monkeypatch.setattr(mlx_runtime, "find_spec", lambda name: None)
    monkeypatch.setattr(video_engines, "find_spec", lambda name: None)
    monkeypatch.setattr(kandinsky_sr, "_apple_silicon", lambda: True)
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "1")

    messages: list[str] = []
    pipeline = kandinsky_sr.load(
        make_engine(),
        Q8,
        bundles_fixture.directory,
        admission("mps"),
        memory_budget=12 * GIB,
        log=messages.append,
    )
    assert pipeline is not None
    assert not getattr(pipeline, "uses_mlx", False)
    assert len(bundles_fixture.calls) == 1
    assert not any("MLX could not start" in msg for msg in messages)

    # Also verify a real worker subprocess starts, answers handshake/capabilities, and exits 0
    # when mlx is absent (find_spec("mlx") is None and no LOCALSR_MLX_DIR).
    driver = """
import importlib.abc, sys
class HideMlx(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "mlx" or fullname.startswith("mlx."):
            return None
        return None

# Strip site-packages mlx by blocking it from all finders.
class BlockMlx(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "mlx" or fullname.startswith("mlx."):
            raise ModuleNotFoundError("mlx absent")
        return None

# Override importlib.util.find_spec cleanly for mlx while letting everything else load.
import importlib.util as _iu
_orig_find_spec = _iu.find_spec
def _no_mlx_find_spec(name, package=None):
    if name == "mlx" or name.startswith("mlx."):
        return None
    return _orig_find_spec(name, package)
_iu.find_spec = _no_mlx_find_spec
sys.meta_path.insert(0, BlockMlx())

from localsr.worker.cli import main
main()
"""
    requests = "\n".join(
        (
            json.dumps({"type": "handshake_request", "data": {"protocol_version": 1}}),
            json.dumps({"type": "capabilities_request", "data": {}}),
            json.dumps({"type": "shutdown_request", "data": {}}),
            "",
        )
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
    env.pop("LOCALSR_MLX_DIR", None)
    completed = subprocess.run(
        [sys.executable, "-c", driver],
        input=requests,
        text=True,
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    parsed = []
    for line in completed.stdout.splitlines():
        try:
            parsed.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    types = {msg.get("type") for msg in parsed if isinstance(msg, dict)}
    assert {"worker_ready", "engine_info", "capabilities_info"} <= types
    engine_info = next(msg["data"] for msg in parsed if msg.get("type") == "engine_info")
    if sys.platform == "darwin":
        assert "flashvsr" not in engine_info.get("video_engines", [])
        assert "video_flashvsr" not in engine_info.get("features", [])


def test_tauri_worker_spec_supports_separate_mlx_packaging():
    spec_path = ROOT / "packaging" / "tauri_worker.spec"
    spec_text = spec_path.read_text(encoding="utf-8")
    assert "LOCALSR_SEPARATE_MLX" in spec_text
    # Ensure AST excludes list stays valid for existing bundle-trim tests.
    tree = ast.parse(spec_text)
    analysis_call = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Analysis"
    )
    excludes_kw = next(kw for kw in analysis_call.keywords if kw.arg == "excludes")
    assert isinstance(excludes_kw.value, ast.List)


def test_build_tauri_preview_builds_verifiable_mlx_component_archive(tmp_path: Path):
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location(
        "build_tauri_preview", ROOT / "scripts" / "build_tauri_preview.py"
    )
    assert spec and spec.loader
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)

    # Create a mock site-packages directory holding mlx + dist-info + excluded dev files.
    site_packages = tmp_path / "site-packages"
    mlx_dir = site_packages / "mlx"
    (mlx_dir / "lib").mkdir(parents=True)
    (mlx_dir / "include").mkdir(parents=True)
    (mlx_dir / "lib" / "cmake").mkdir(parents=True)
    (mlx_dir / "share").mkdir(parents=True)
    (mlx_dir / "__pycache__").mkdir(parents=True)
    (mlx_dir / "core.cpython-311-darwin.so").write_bytes(b"fake-core-so")
    (mlx_dir / "lib" / "libmlx.dylib").write_bytes(b"fake-libmlx-dylib")
    (mlx_dir / "lib" / "libjaccl.dylib").write_bytes(b"fake-libjaccl-dylib")
    (mlx_dir / "lib" / "mlx.metallib").write_bytes(b"MTLBfake-metallib")
    (mlx_dir / "utils.py").write_text("VALUE = 1\n", encoding="utf-8")
    (mlx_dir / "include" / "header.h").write_text("// excluded", encoding="utf-8")
    (mlx_dir / "lib" / "cmake" / "MLXConfig.cmake").write_text("# excluded", encoding="utf-8")
    (mlx_dir / "share" / "readme.txt").write_text("excluded", encoding="utf-8")
    (mlx_dir / "__pycache__" / "utils.cpython-311.pyc").write_bytes(b"pyc")
    dist_info = site_packages / "mlx-0.32.4.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Name: mlx\nVersion: 0.32.4\n", encoding="utf-8")
    metal_dist = site_packages / "mlx_metal-0.32.4.dist-info"
    metal_dist.mkdir()
    (metal_dist / "METADATA").write_text("Name: mlx-metal\nVersion: 0.32.4\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    manifest_path = build.build_mlx_component_archive(
        out_dir,
        prefix="LocalSR-v0.8.0-macOS-arm64-mlx",
        mlx_package_dir=mlx_dir,
        dist_info_dirs=[dist_info, metal_dist],
        version="0.8.0",
        mlx_version="0.32.4",
        python_abi="cp311",
        protocol_version=1,
        signing_identity=None,
        verify_deployment=False,
    )
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert manifest["component"] == "mlx"
    assert manifest["format"] == "tar.gz"
    assert manifest["os"] == "macos"
    assert manifest["arch"] == "aarch64"
    assert manifest["mlx_version"] == "0.32.4"
    archive_path = out_dir / manifest["archive"]["filename"]
    assert archive_path.is_file()
    assert archive_path.stat().st_size == manifest["archive"]["size"]
    assert hashlib.sha256(archive_path.read_bytes()).hexdigest() == manifest["archive"]["sha256"]

    with tarfile.open(archive_path, "r:gz") as tar:
        names = {member.name for member in tar.getmembers()}
    assert "mlx/core.cpython-311-darwin.so" in names
    assert "mlx/lib/libmlx.dylib" in names
    assert "mlx/lib/mlx.metallib" in names
    assert "mlx/utils.py" in names
    assert "mlx-0.32.4.dist-info/METADATA" in names
    assert not any(n.startswith(("mlx/include/", "mlx/lib/cmake/", "mlx/share/")) for n in names)
    assert not any("__pycache__" in n for n in names)
    assert len(manifest["files"]) == manifest["file_count"] == len(names)
    assert sum(f["size"] for f in manifest["files"]) == manifest["unpacked_bytes"]
