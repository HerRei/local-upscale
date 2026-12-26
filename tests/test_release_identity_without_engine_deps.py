"""The release workflows' "Validate release identity" step runs in a fresh, empty venv.

Linux AppImages, Windows installers, the Tauri preview and the macOS release scripts run
these checks before any engine dependency is installed, so they may import the standard
library and LocalSR's own modules only. RC2's linux-appimages run 51261602945 failed here
when the catalog export reached numpy through coreml_runtime.
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Installs an import hook that refuses every top-level module outside the standard library,
# LocalSR and the script's sibling scripts (check_release_version imports check_public_beta),
# then runs the script as `python <script> <args>` would.
_RUNNER = r"""
import importlib.abc
import pathlib
import runpy
import sys

SCRIPT_DIR = pathlib.Path(sys.argv[1]).resolve().parent
ALLOWED = set(sys.stdlib_module_names) | {"localsr"} | {p.stem for p in SCRIPT_DIR.glob("*.py")}


class RefuseThirdParty(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        top = name.partition(".")[0]
        if top not in ALLOWED and top not in sys.builtin_module_names:
            raise ImportError(f"{name} is not installed in the release-identity venv")
        return None


for loaded in [name for name in sys.modules if name.partition(".")[0] not in ALLOWED]:
    if loaded.partition(".")[0] not in sys.builtin_module_names:
        del sys.modules[loaded]
sys.meta_path.insert(0, RefuseThirdParty())
script, *args = sys.argv[1:]
sys.argv = [script, *args]
sys.path.insert(0, str(SCRIPT_DIR))
runpy.run_path(script, run_name="__main__")
"""


@pytest.mark.parametrize(
    "command",
    [
        ("scripts/check_release_version.py",),
        ("scripts/export_desktop_catalog.py", "--check"),
        ("scripts/check_desktop_architecture.py",),
    ],
    ids=lambda command: command[0].rsplit("/", 1)[-1],
)
def test_release_identity_checks_run_without_third_party_packages(command):
    result = subprocess.run(
        [sys.executable, "-c", _RUNNER, *command],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_hook_refuses_numpy(tmp_path):
    """The guard itself works: a script that imports numpy fails under it."""
    script = tmp_path / "uses_numpy.py"
    script.write_text("import numpy\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", _RUNNER, str(script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "numpy is not installed in the release-identity venv" in result.stderr
