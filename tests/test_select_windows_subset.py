"""The Windows subset a merge train runs before it lands (scripts/select_windows_subset.py)."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "select_windows_subset", ROOT / "scripts" / "select_windows_subset.py"
)
subset = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subset)


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def tree(tmp_path: Path) -> Path:
    write(
        tmp_path,
        "tests/test_marks.py",
        "import os, sys, pytest\n"
        "@pytest.mark.skipif(sys.platform != 'win32', reason='Windows only')\n"
        "def test_on_windows():\n    pass\n\n"
        "@pytest.mark.skipif(os.name == 'nt', reason='POSIX only')\n"
        "def test_posix():\n    pass\n\n"
        "def test_skip_call():\n"
        "    if sys.platform.startswith('win'):\n        pytest.skip('no')\n\n"
        "def test_registry():\n    import winreg  # noqa: F401\n\n"
        "class TestGroup:\n"
        "    @pytest.mark.xfail(os.name == 'nt', reason='x')\n"
        "    def test_in_class(self):\n        pass\n\n"
        "def test_plain():\n    assert 1\n",
    )
    write(
        tmp_path,
        "tests/test_whole.py",
        "import sys, pytest\n"
        "pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Windows only')\n"
        "def test_a():\n    pass\n",
    )
    write(
        tmp_path,
        "tests/test_timing.py",
        "import time\n"
        "def run():\n    return 1, 0.5\n\n"
        "def test_ratio():\n"
        "    t0 = time.perf_counter()\n    fast = time.perf_counter() - t0\n"
        "    _x, slow_seconds = run()\n"
        "    assert fast < slow_seconds * 0.6\n\n"
        "def test_single_bound():\n"
        "    t0 = time.perf_counter()\n    took = time.perf_counter() - t0\n"
        "    assert took < 5\n",
    )
    write(tmp_path, "tests/test_windows_paths.py", "def test_known():\n    pass\n")
    write(
        tmp_path, "tests/test_engine.py", "from localsr.core import engine\n\ndef test_e(): pass\n"
    )
    write(
        tmp_path,
        "tests/test_engine_dotted.py",
        "import localsr.core.engine as e\n\ndef test_d(): pass\n",
    )
    write(
        tmp_path, "tests/test_other.py", "from localsr.core import enginex\n\ndef test_o(): pass\n"
    )
    write(
        tmp_path,
        "tests/test_script.py",
        "SCRIPT = 'scripts/build_thing.py'\n\ndef test_s(): pass\n",
    )
    return tmp_path


def test_platform_marks_skip_calls_and_windows_apis_are_selected(tmp_path):
    ids = subset.select(tree(tmp_path), [])["ids"]
    assert "tests/test_marks.py::test_on_windows" in ids
    assert "tests/test_marks.py::test_posix" in ids
    assert "tests/test_marks.py::test_skip_call" in ids
    assert "tests/test_marks.py::test_registry" in ids
    assert "tests/test_marks.py::TestGroup::test_in_class" in ids
    assert "tests/test_marks.py::test_plain" not in ids
    # A module-level platform mark selects the whole file, and its tests are not repeated.
    assert "tests/test_whole.py" in ids
    assert not [i for i in ids if i.startswith("tests/test_whole.py::")]


def test_known_files_and_timing_ratios_are_selected(tmp_path):
    ids = subset.select(tree(tmp_path), [])["ids"]
    assert "tests/test_windows_paths.py" in ids
    assert "tests/test_timing.py::test_ratio" in ids
    assert "tests/test_timing.py::test_single_bound" not in ids


def test_changed_tests_and_tests_of_changed_modules_are_selected(tmp_path):
    root = tree(tmp_path)
    write(root, "src/localsr/core/engine.py", "")
    write(root, "scripts/build_thing.py", "")
    ids = subset.select(
        root,
        [
            "src/localsr/core/engine.py",
            "scripts/build_thing.py",
            "tests/test_other.py",
            "tests/test_deleted.py",
            "docs/notes.md",
        ],
    )["ids"]
    assert {"tests/test_engine.py", "tests/test_engine_dotted.py", "tests/test_script.py"} <= set(
        ids
    )
    assert "tests/test_other.py" in ids  # changed itself
    assert "tests/test_deleted.py" not in ids  # deleted by the change
    # enginex is another module; only the changed file's importers count.
    nothing = subset.select(root, ["src/localsr/core/engine.py"])["ids"]
    assert "tests/test_other.py" not in nothing


def test_changed_files_come_from_the_merge_base(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q", "-b", "base")
    write(tmp_path, "a.txt", "1\n")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("checkout", "-qb", "train")
    write(tmp_path, "tests/test_new.py", "def test_n(): pass\n")
    git("add", "-A")
    git("commit", "-qm", "train")
    git("checkout", "-q", "base")
    write(tmp_path, "b.txt", "later on the base\n")
    git("add", "-A")
    git("commit", "-qm", "base moved")
    assert subset.changed_files(tmp_path, "base", "train") == ["tests/test_new.py"]


def test_serial_files_are_written_apart(tmp_path):
    root = tree(tmp_path)
    out, alone = tmp_path / "ids.txt", tmp_path / "serial.txt"
    rc = subset.main(
        [
            "--root",
            str(root),
            "--changed",
            "tests/test_other.py",
            "--serial",
            "tests/test_other.py",
            "--out",
            str(out),
            "--serial-out",
            str(alone),
        ]
    )
    assert rc == 0
    assert alone.read_text() == "tests/test_other.py\n"
    assert "tests/test_other.py" not in out.read_text().splitlines()
    assert "tests/test_windows_paths.py" in out.read_text().splitlines()


def test_a_widely_imported_module_selects_only_its_own_test_files(tmp_path):
    root = tree(tmp_path)
    write(root, "src/localsr/core/image_io.py", "")
    write(root, "tests/test_image_io.py", "def test_own(): pass\n")
    write(root, "tests/test_image_io_heif.py", "def test_own_too(): pass\n")
    for n in range(subset.MAX_IMPORTERS + 1):
        write(
            root,
            f"tests/test_user_{n}.py",
            "from localsr.core import image_io\n\ndef test_u(): pass\n",
        )
    ids = subset.select(root, ["src/localsr/core/image_io.py"])["ids"]
    assert {"tests/test_image_io.py", "tests/test_image_io_heif.py"} <= set(ids)
    assert not [i for i in ids if i.startswith("tests/test_user_")]
