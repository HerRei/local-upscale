"""Tests for scripts/check_release_has_no_devdiag.py across window, host, and engine artifacts."""

from __future__ import annotations

import importlib.util
import marshal
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "check_release_has_no_devdiag.py"
SPEC = importlib.util.spec_from_file_location("check_release_has_no_devdiag", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
scanner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scanner)


def _write_fake_pyz(path: Path, modules: list[str]) -> None:
    toc = {name: (0, 0, 0) for name in modules}
    with path.open("wb") as stream:
        stream.write(b"PYZ\0")
        stream.write(b"\x00\x00\x00\x00")
        toc_offset = 12 + len(b"payload")
        stream.write(struct.pack("!i", toc_offset))
        stream.write(b"payload")
        marshal.dump(toc, stream)


def _write_fake_carchive(path: Path, inner_pyz_modules: list[str]) -> None:
    pyz_tmp = path.with_suffix(".tmp.pyz")
    _write_fake_pyz(pyz_tmp, inner_pyz_modules)
    pyz_bytes = pyz_tmp.read_bytes()
    pyz_tmp.unlink()

    entry_name = b"PYZ.pyz\x00"
    pad = (16 - ((scanner._CARCHIVE_TOC_SIZE + len(entry_name)) % 16)) % 16
    padded_name = entry_name + (b"\x00" * pad)
    entry_len = scanner._CARCHIVE_TOC_SIZE + len(padded_name)
    toc_entry = (
        struct.pack(
            scanner._CARCHIVE_TOC_FORMAT,
            entry_len,
            0,
            len(pyz_bytes),
            len(pyz_bytes),
            0,
            b"z",
        )
        + padded_name
    )

    toc_offset = len(pyz_bytes)
    toc_length = len(toc_entry)
    pkg_length = toc_offset + toc_length + scanner._CARCHIVE_COOKIE_SIZE
    cookie = struct.pack(
        scanner._CARCHIVE_COOKIE_FORMAT,
        scanner._CARCHIVE_COOKIE_MAGIC,
        pkg_length,
        toc_offset,
        toc_length,
        311,
        b"libpython3.11.so",
    )
    path.write_bytes(b"FAKEELF\0" * 2 + pyz_bytes + toc_entry + cookie)


def test_host_scanner_passes_clean_and_catches_marker(tmp_path: Path):
    clean = tmp_path / "localsr-next"
    clean.write_bytes(b"\x7fELF" + b"\x00" * 2048 + b"normal-release-binary")
    dirty = tmp_path / "localsr-next-devdiag"
    dirty.write_bytes(b"\x7fELF" + b"\x00" * 1024 + b"__LOCALSR_DEVDIAG__" + b"\x00" * 1024)

    assert scanner.main(["host", str(clean)]) == 0
    assert scanner.main(["host", str(clean), "--expect-present"]) == 1
    assert scanner.main(["host", str(dirty)]) == 1
    assert scanner.main(["host", str(dirty), "--expect-present"]) == 0


def test_engine_scanner_checks_pyz_carchive_and_folder(tmp_path: Path):
    clean_dir = tmp_path / "engine-clean"
    clean_dir.mkdir()
    _write_fake_pyz(clean_dir / "PYZ.pyz", ["localsr.worker.server", "localsr.core.pipeline"])
    _write_fake_carchive(clean_dir / "localsr-worker", ["localsr.worker.cli"])

    assert scanner.scan_engine(clean_dir, use_pyinstaller=True) == []
    assert scanner.scan_engine(clean_dir, use_pyinstaller=False) == []
    assert scanner.main(["engine", str(clean_dir)]) == 0
    assert scanner.main(["engine", str(clean_dir), "--expect-present"]) == 1

    dirty_pyz_dir = tmp_path / "engine-dirty-pyz"
    dirty_pyz_dir.mkdir()
    _write_fake_pyz(
        dirty_pyz_dir / "PYZ.pyz",
        ["localsr.worker.server", "localsr.devdiag"],
    )
    assert scanner.scan_engine(dirty_pyz_dir, use_pyinstaller=True)
    assert scanner.scan_engine(dirty_pyz_dir, use_pyinstaller=False)
    assert scanner.main(["engine", str(dirty_pyz_dir)]) == 1
    assert scanner.main(["engine", str(dirty_pyz_dir), "--expect-present"]) == 0

    dirty_carchive = tmp_path / "localsr-worker-dirty"
    _write_fake_carchive(dirty_carchive, ["localsr.worker.cli", "localsr.devdiag"])
    assert scanner.scan_engine(dirty_carchive, use_pyinstaller=True)
    assert scanner.scan_engine(dirty_carchive, use_pyinstaller=False)
    assert scanner.main(["engine", str(dirty_carchive)]) == 1
    assert scanner.main(["engine", str(dirty_carchive), "--expect-present"]) == 0

    dirty_zip_dir = tmp_path / "engine-dirty-zip"
    dirty_zip_dir.mkdir()
    with zipfile.ZipFile(dirty_zip_dir / "base_library.zip", "w") as zf:
        zf.writestr("localsr/devdiag.pyc", b"fake")
    assert scanner.main(["engine", str(dirty_zip_dir)]) == 1


def test_window_scanner_passes_release_build_and_fails_devdiag_build(tmp_path: Path):
    desktop_dir = ROOT / "desktop"
    if not (desktop_dir / "node_modules").is_dir():
        pytest.skip("desktop/node_modules is not installed")
    npx = shutil.which("npx")
    if npx is None:
        pytest.skip("npx is not available")

    release_dist = tmp_path / "dist-release"
    devdiag_dist = tmp_path / "dist-devdiag"
    env = os.environ.copy()
    env.pop("VITE_LOCALSR_DEVDIAG", None)

    subprocess.run(
        [npx, "vite", "build", "--outDir", str(release_dist)],
        cwd=desktop_dir,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [npx, "vite", "build", "--mode", "devdiag", "--outDir", str(devdiag_dist)],
        cwd=desktop_dir,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert scanner.main(["window", str(release_dist)]) == 0
    assert scanner.main(["window", str(release_dist), "--expect-present"]) == 1
    assert scanner.main(["window", str(devdiag_dist)]) == 1
    assert scanner.main(["window", str(devdiag_dist), "--expect-present"]) == 0


def test_release_window_build_emits_es_module_chunks_and_no_devdiag(tmp_path: Path):
    desktop_dir = ROOT / "desktop"
    if not (desktop_dir / "node_modules").is_dir():
        pytest.skip("desktop/node_modules is not installed")
    npx = shutil.which("npx")
    if npx is None:
        pytest.skip("npx is not available")

    release_dist = tmp_path / "dist-release"
    env = os.environ.copy()
    env.pop("VITE_LOCALSR_DEVDIAG", None)

    subprocess.run(
        [npx, "vite", "build", "--outDir", str(release_dist)],
        cwd=desktop_dir,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    index_html = (release_dist / "index.html").read_text(encoding="utf-8")
    assert '<script type="module"' in index_html
    assert "<script defer" not in index_html
    assert '<link rel="stylesheet"' in index_html
    assert "modulepreload" not in index_html.lower()

    assets_dir = release_dist / "assets"
    js_files = sorted(path.name for path in assets_dir.glob("*.js"))
    css_files = sorted(path.name for path in assets_dir.glob("*.css"))
    assert len(js_files) > 1, f"expected split ES module chunks, got {js_files}"
    assert css_files, "expected split CSS asset in dist/assets/"

    entry_matches = re.findall(r'src="/assets/(index-[^"]+\.js)"', index_html)
    assert len(entry_matches) == 1, f"expected entry module script in index.html, got {index_html}"
    entry_js = (assets_dir / entry_matches[0]).read_text(encoding="utf-8")

    for dialog in ("ModelLibrary", "SettingsSheet", "PerformanceDialog", "RecipesLibrary"):
        chunk_matches = [name for name in js_files if name.startswith(f"{dialog}-")]
        assert len(chunk_matches) == 1, f"missing lazy chunk for {dialog} in {js_files}"
        chunk_name = chunk_matches[0]
        assert f'import("./{chunk_name}")' in entry_js, f"missing dynamic import for {chunk_name}"
        assert not re.search(
            rf'(?:from|(?<![.\w$])import)\s*["\']\./{re.escape(chunk_name)}["\']',
            entry_js,
        ), f"entry chunk statically imports {chunk_name}"

    assert not any("devdiag" in name.lower() for name in js_files)
    assert scanner.scan_window(release_dist) == []


def test_scanner_cli_subprocess_and_missing_paths(tmp_path: Path):
    missing = tmp_path / "does-not-exist"
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "host", str(missing)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
