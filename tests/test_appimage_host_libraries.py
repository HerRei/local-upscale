from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "verify_appimage_host_libraries", ROOT / "scripts/verify_appimage_host_libraries.py"
)
verify = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify)


def tree(tmp_path: Path, *libraries: str) -> Path:
    root = tmp_path / "squashfs-root"
    (root / "usr/lib").mkdir(parents=True)
    (root / "usr/lib/libapp.so").write_text("app")
    for library in libraries:
        (root / "usr/lib" / library).write_text("lib")
    return root


def test_clean_appimage_passes(tmp_path):
    root = tree(tmp_path)
    assert verify.bundled_host_libraries(root) == []


def test_bundled_ncurses_and_tinfo_fail(tmp_path, monkeypatch, capsys):
    root = tree(tmp_path, "libncursesw.so.6", "libtinfo.so.6")
    (root / "usr/lib/libncurses.so.6").symlink_to("libncursesw.so.6")
    assert verify.bundled_host_libraries(root) == [
        "usr/lib/libncurses.so.6",
        "usr/lib/libncursesw.so.6",
        "usr/lib/libtinfo.so.6",
    ]
    monkeypatch.setattr(verify.sys, "argv", ["verify", str(root)])
    assert verify.main() == 1
    assert "libtinfo.so.6" in capsys.readouterr().err


def test_a_clean_tree_exits_zero_and_a_non_appimage_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(verify.sys, "argv", ["verify", str(tree(tmp_path))])
    assert verify.main() == 0
    monkeypatch.setattr(verify.sys, "argv", ["verify", str(tmp_path / "missing")])
    assert verify.main() == 2


def test_the_engines_own_copies_are_not_the_apps(tmp_path):
    root = tree(tmp_path, "libtinfo.so.6")
    torch_lib = root / "usr/lib/LocalSR/engine/_internal/torch/lib"
    torch_lib.mkdir(parents=True)
    (torch_lib / "libtinfo.so.6").write_text("lib")
    (root / "usr/lib/LocalSR/libtinfo.so.6").write_text("lib")
    assert verify.bundled_host_libraries(root) == [
        "usr/lib/LocalSR/libtinfo.so.6",
        "usr/lib/libtinfo.so.6",
    ]
