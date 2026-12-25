"""The Apple silicon release venv must hold exactly uv.lock for this Mac (DEFERRED T22).

The Intel script checks its venv against requirements/locks/macos-x86_64-cpu.txt with
scripts/check_locked_environment.py. Apple silicon resolves through uv.lock, so the arm64
script exports uv.lock for the release extras and runs the same checker on the export, which
carries PEP 508 markers for the other platforms.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def _checker():
    spec = importlib.util.spec_from_file_location(
        "check_locked_environment", SCRIPTS / "check_locked_environment.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# What `uv export --no-hashes --no-emit-project` writes from uv.lock (lines copied from it).
_EXPORT = """altgraph==0.17.5
colorama==0.4.6 ; sys_platform == 'win32'
mlx==0.32.5 ; platform_machine == 'arm64' and sys_platform == 'darwin'
numpy==1.26.4 ; python_full_version < '3.13'
numpy==2.5.5 ; python_full_version >= '3.13'
nvidia-cublas==13.4.1.3 ; sys_platform == 'linux'
pillow==13.0.0
"""


def _environment(**overrides: str) -> dict[str, str]:
    base = {
        "sys_platform": "darwin",
        "platform_machine": "arm64",
        "python_full_version": "3.11.16",
        "python_version": "3.11",
    }
    return {**base, **overrides}


def test_locked_versions_keeps_only_the_lines_whose_markers_hold_here() -> None:
    checker = _checker()
    assert checker.locked_versions(_EXPORT, _environment()) == {
        "altgraph": "0.17.5",
        "mlx": "0.32.5",
        "numpy": "1.26.4",
        "pillow": "13.0.0",
    }
    linux = checker.locked_versions(
        _EXPORT,
        _environment(sys_platform="linux", platform_machine="x86_64", python_full_version="3.13.2"),
    )
    assert linux == {
        "altgraph": "0.17.5",
        "numpy": "2.5.5",
        "nvidia-cublas": "13.4.1.3",
        "pillow": "13.0.0",
    }


def test_locked_versions_without_an_environment_uses_the_running_interpreter() -> None:
    checker = _checker()
    locked = checker.locked_versions(_EXPORT)
    assert ("colorama" in locked) == (sys.platform == "win32")
    assert ("nvidia-cublas" in locked) == sys.platform.startswith("linux")
    expected_numpy = "1.26.4" if sys.version_info < (3, 13) else "2.5.5"
    assert locked["numpy"] == expected_numpy


def test_two_versions_of_one_package_that_both_apply_are_refused() -> None:
    checker = _checker()
    both = "numpy==1.26.4 ; sys_platform == 'darwin'\nnumpy==2.5.5\n"
    try:
        checker.locked_versions(both, _environment())
    except ValueError as error:
        assert "numpy" in str(error)
    else:
        raise AssertionError("two applicable pins of numpy were accepted")


def test_freeze_accepts_the_licensing_clean_media_wheels_of_this_checkout(
    tmp_path: Path,
) -> None:
    """install_media_runtime.py installs PyAV and OpenCV from wheels it builds under
    build/lgpl-media; `uv pip freeze` lists them as file URLs. They count at the wheel's
    version, which must still be the locked one. Any other file or URL install is refused."""
    checker = _checker()
    project = tmp_path / "checkout"
    av = project / "build/lgpl-media/dist/av-18.1.1-cp311-abi3-macosx_12_0_arm64.whl"
    cv = (
        project / "build/lgpl-media/opencv/wheels/"
        "opencv_python_headless-4.10.0.84-cp311-cp311-macosx_14_0_arm64.whl"
    )
    elsewhere = tmp_path / "Downloads/av-18.1.1-cp311-abi3-macosx_12_0_arm64.whl"
    freeze = (
        f"av @ {av.as_uri()}\n"
        f"opencv-python-headless @ {cv.as_uri()}\n"
        f"-e {project.as_uri()}\n"
        "pillow==13.0.0\n"
    )
    installed, refused = checker.frozen_versions(freeze, project)
    assert refused == []
    assert installed == {
        "av": "18.1.1",
        "opencv-python-headless": "4.10.0.84",
        "pillow": "13.0.0",
    }
    installed, refused = checker.frozen_versions(f"av @ {elsewhere.as_uri()}\n", project)
    assert installed == {}
    assert len(refused) == 1 and "not installed from a pinned release" in refused[0]


def _code(script: str) -> str:
    return "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))


def test_arm64_release_checks_the_whole_lock_before_building_and_on_the_freeze() -> None:
    code = _code((SCRIPTS / "release_macos_beta.sh").read_text(encoding="utf-8"))
    # The old check compared only torch and torchvision with uv.lock.
    assert '{"torch", "torchvision"}' not in code
    export = re.search(r"uv export [^\n]*(?:\\\n[^\n]*)*", code)
    assert export is not None, "the script no longer exports uv.lock"
    export_line = export.group(0)
    assert "--frozen" in export_line and "--no-emit-project" in export_line
    extras = set(re.findall(r"--extra (\S+)", export_line))

    # The extras are the ones docs/releasing.md installs the release venv with.
    docs = (ROOT / "docs/releasing.md").read_text(encoding="utf-8")
    installs = set(re.findall(r"-e '\.\[([a-z,-]+)\]'", docs))
    assert installs, "docs/releasing.md no longer shows the release venv install"
    for install in installs:
        assert set(install.split(",")) == extras, (install, extras)

    checks = [line for line in code.splitlines() if "scripts/check_locked_environment.py" in line]
    assert len(checks) == 2, checks
    assert all('--lock "$LOCK_FILE"' in line and "--allow localsr" in line for line in checks)
    assert "--freeze" not in checks[0]
    assert '--freeze "$OUT/mac-environment.txt"' in checks[1]
    # Both run before anything is built or signed.
    build = code.index("scripts/build_tauri_preview.py")
    assert code.index(checks[0]) < code.index('uv pip freeze --python "$(command -v python)"')
    assert code.index(checks[1]) < build
