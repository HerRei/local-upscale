"""Verify bundle-trim rules in packaging/tauri_worker.spec and dependency hygiene."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _spec_excludes(spec_path: Path) -> set[str]:
    tree = ast.parse(spec_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Analysis":
            for keyword in node.keywords:
                if keyword.arg == "excludes" and isinstance(keyword.value, (ast.List, ast.Tuple)):
                    return {
                        elt.value
                        for elt in keyword.value.elts
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                    }
    raise AssertionError("Analysis(..., excludes=[...]) not found in tauri_worker.spec")


def test_tauri_worker_spec_excludes_unused_bundle_bloat():
    spec_path = ROOT / "packaging" / "tauri_worker.spec"
    spec_text = spec_path.read_text(encoding="utf-8")
    excludes = _spec_excludes(spec_path)

    assert "hf_xet" in excludes
    assert "coremltools.test" in excludes
    # torch/bin/protoc* is a C++ build tool (8 MB) never called at runtime; torch_shm_manager stays.
    assert "torch/bin/protoc" in spec_text
    # macOS .dSYM relocation bundles (e.g. pyobjc-core) are debug metadata, never loaded at runtime.
    assert ".dsym" in spec_text.lower()


def test_runtime_imports_succeed_without_excluded_bundle_packages():
    """Verify diffusers, huggingface_hub, and coremltools (when installed) import cleanly
    when hf_xet and coremltools tests are absent from both sys.meta_path and package metadata."""
    code = r"""
import importlib.abc
import importlib.metadata as md
import importlib.util
import json
import sys

orig_dist = md.distribution
def fake_dist(name):
    if name.lower().replace("_", "-") == "hf-xet":
        raise md.PackageNotFoundError(name)
    return orig_dist(name)
md.distribution = fake_dist

class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "hf_xet" or fullname.startswith("hf_xet."):
            raise ModuleNotFoundError(f"Blocked: {fullname}")
        if fullname == "coremltools.test" or fullname.startswith("coremltools.test."):
            raise ModuleNotFoundError(f"Blocked: {fullname}")
        if fullname.startswith("coremltools.") and (".tests." in fullname or fullname.endswith(".tests")):
            raise ModuleNotFoundError(f"Blocked: {fullname}")
        return None

sys.meta_path.insert(0, Blocker())

checked = []
if importlib.util.find_spec("diffusers") is not None:
    import diffusers  # noqa: F401
    from diffusers.models.autoencoders.autoencoder_kl import AutoencoderKL  # noqa: F401
    from diffusers.models.transformers.transformer_kandinsky import (  # noqa: F401
        Kandinsky5Attention,
        Kandinsky5RoPE3D,
    )
    import huggingface_hub  # noqa: F401
    checked.append("diffusers")
if importlib.util.find_spec("coremltools") is not None:
    import coremltools  # noqa: F401
    import coremltools.converters.mil  # noqa: F401
    import coremltools.models  # noqa: F401
    checked.append("coremltools")
print(json.dumps({"checked": checked}))
"""
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["checked"], "Expected at least one optional runtime package to be checked"


def _dist_name(requirement: str) -> str:
    return re.split(r"[<>=!~;\s\[]", requirement, maxsplit=1)[0].strip().lower().replace("_", "-")


def test_pyproject_optional_dependencies_do_not_duplicate_core():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    core = {_dist_name(req) for req in data["project"]["dependencies"]}
    duplicates: dict[str, list[str]] = {}
    for extra, reqs in data["project"].get("optional-dependencies", {}).items():
        overlap = sorted(core & {_dist_name(req) for req in reqs})
        if overlap:
            duplicates[extra] = overlap
    assert duplicates == {}, f"Optional extras duplicate core dependencies: {duplicates}"


def _unused_bundle_entry_rule():
    spec_text = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    start = spec_text.index("def _is_unused_bundle_entry(")
    end = spec_text.index("\n\n\n", start)
    namespace = {"Path": Path, "separate_mlx": False}
    exec(spec_text[start:end], namespace)
    return namespace["_is_unused_bundle_entry"]


def test_cuda_bundle_drops_the_nvshmem_network_transports_but_keeps_nvshmem():
    # torch 2.15's CUDA wheels bring NVSHMEM's multi-node transport plugins. The libfabric one
    # links libfabric.so.1, which no desktop has, so linuxdeploy refused the Linux CUDA AppImage.
    unused = _unused_bundle_entry_rule()
    for name in ("libfabric", "ibrc", "ibgda", "ibdevx", "ucx"):
        assert unused(f"nvidia/nvshmem/lib/nvshmem_transport_{name}.so.6")
    # Its bootstrap plugins for MPI, PMIx and OpenSHMEM link cluster libraries the same way.
    for name in ("mpi", "pmix", "shmem", "pmi", "pmi2", "uid"):
        assert unused(f"nvidia/nvshmem/lib/nvshmem_bootstrap_{name}.so.3")
    assert not unused("nvidia/nvshmem/lib/libnvshmem_host.so.3")
    assert not unused("nvidia/cudnn/lib/libcudnn_ops.so.9")
