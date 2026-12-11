#!/usr/bin/env python3
"""Verify that release artifacts contain no devdiag instrumentation.

Subcommands:
  window <dist_dir>     Check a built frontend dist/ folder (chunks, sourcemaps, marker).
  host <binary_path>    Check a compiled Tauri host binary (or macOS .app) for the marker.
  engine <path>         Check a frozen engine directory or PyInstaller archive for localsr.devdiag.

Pass --expect-present for the positive control (succeeds only when devdiag IS found).
"""

from __future__ import annotations

import argparse
import json
import marshal
import re
import struct
import sys
import zipfile
from pathlib import Path

MARKER_TEXT = "__LOCALSR_DEVDIAG__"
MARKER_BYTES = MARKER_TEXT.encode("ascii")
ENGINE_MODULE = "localsr.devdiag"
_DEVDIAG_SOURCE_RE = re.compile(r"(^|[\\/])devdiag([\\/.]|$)")

_CARCHIVE_COOKIE_MAGIC = b"MEI\014\013\012\013\016"
_CARCHIVE_COOKIE_FORMAT = "!8sIIII64s"
_CARCHIVE_COOKIE_SIZE = struct.calcsize(_CARCHIVE_COOKIE_FORMAT)
_CARCHIVE_TOC_FORMAT = "!IIIIBc"
_CARCHIVE_TOC_SIZE = struct.calcsize(_CARCHIVE_TOC_FORMAT)
_PYZ_MAGIC = b"PYZ\0"


def _file_contains_bytes(path: Path, needle: bytes) -> bool:
    chunk_size = 1024 * 1024
    overlap = max(0, len(needle) - 1)
    tail = b""
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                return False
            data = tail + chunk
            if needle in data:
                return True
            tail = data[-overlap:] if overlap else b""


def _has_pyz_magic(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            return stream.read(len(_PYZ_MAGIC)) == _PYZ_MAGIC
    except OSError:
        return False


def _has_carchive_cookie(path: Path) -> bool:
    try:
        size = path.stat().st_size
        if size < _CARCHIVE_COOKIE_SIZE:
            return False
        with path.open("rb") as stream:
            stream.seek(max(0, size - 8192))
            return _CARCHIVE_COOKIE_MAGIC in stream.read()
    except OSError:
        return False


def _read_pyz_toc_fallback(path: Path, offset: int = 0) -> list[str]:
    with path.open("rb") as stream:
        stream.seek(offset)
        if stream.read(len(_PYZ_MAGIC)) != _PYZ_MAGIC:
            return []
        stream.read(4)  # python bytecode magic
        raw_toc_offset = stream.read(4)
        if len(raw_toc_offset) < 4:
            return []
        (toc_offset,) = struct.unpack("!i", raw_toc_offset)
        stream.seek(offset + toc_offset)
        toc = marshal.load(stream)
    if isinstance(toc, dict):
        return [str(key) for key in toc.keys()]
    if isinstance(toc, (list, tuple)):
        return [str(item[0]) for item in toc if isinstance(item, (list, tuple)) and item]
    return []


def _read_carchive_toc_fallback(path: Path) -> list[str]:
    size = path.stat().st_size
    tail_start = max(0, size - 8192)
    with path.open("rb") as stream:
        stream.seek(tail_start)
        tail = stream.read()
        idx = tail.rfind(_CARCHIVE_COOKIE_MAGIC)
        if idx == -1:
            return []
        cookie_offset = tail_start + idx
        if cookie_offset + _CARCHIVE_COOKIE_SIZE > size:
            return []
        stream.seek(cookie_offset)
        cookie = stream.read(_CARCHIVE_COOKIE_SIZE)
        _, pkg_length, toc_offset, toc_length, _, _ = struct.unpack(_CARCHIVE_COOKIE_FORMAT, cookie)
        pkg_start = cookie_offset + _CARCHIVE_COOKIE_SIZE - pkg_length
        if pkg_start < 0:
            return []
        stream.seek(pkg_start + toc_offset)
        toc_data = stream.read(toc_length)

    entries: list[str] = []
    pos = 0
    while pos + _CARCHIVE_TOC_SIZE <= len(toc_data):
        entry_len, entry_offset, _, _, _, typecode = struct.unpack_from(
            _CARCHIVE_TOC_FORMAT, toc_data, pos
        )
        if entry_len < _CARCHIVE_TOC_SIZE or pos + entry_len > len(toc_data):
            break
        raw_name = toc_data[pos + _CARCHIVE_TOC_SIZE : pos + entry_len]
        name = raw_name.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        entries.append(name)
        if typecode == b"z":
            entries.extend(_read_pyz_toc_fallback(path, offset=pkg_start + entry_offset))
        pos += entry_len
    return entries


def _archive_entries(path: Path, *, use_pyinstaller: bool = True) -> list[str]:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            return archive.namelist()

    is_pyz = _has_pyz_magic(path)
    is_pkg = _has_carchive_cookie(path)

    if use_pyinstaller and (is_pyz or is_pkg):
        try:
            from PyInstaller.archive.readers import (
                ZlibArchiveReader,
                pkg_archive_contents,
            )

            if is_pyz:
                return [str(k) for k in ZlibArchiveReader(str(path)).toc.keys()]
            return [str(name) for name in pkg_archive_contents(str(path), recursive=True)]
        except ImportError:
            pass

    if is_pyz:
        return _read_pyz_toc_fallback(path)
    if is_pkg:
        return _read_carchive_toc_fallback(path)
    return []


def _matches_engine_module(entry: str) -> bool:
    normalized = entry.replace("\\", "/")
    if normalized == ENGINE_MODULE or normalized.startswith(f"{ENGINE_MODULE}."):
        return True
    if "localsr/devdiag" in normalized:
        return True
    return False


def scan_window(dist_dir: Path) -> list[str]:
    """Return devdiag findings in a built window dist/ directory."""
    if not dist_dir.is_dir():
        raise ValueError(f"window dist directory does not exist: {dist_dir}")
    files = sorted(path for path in dist_dir.rglob("*") if path.is_file())
    if not files:
        raise ValueError(f"window dist directory is empty: {dist_dir}")

    findings: list[str] = []
    for path in files:
        rel = path.relative_to(dist_dir).as_posix()
        if "devdiag" in path.name.lower() or "/devdiag/" in f"/{rel.lower()}":
            findings.append(f"{rel}: devdiag chunk or asset path")
        if _file_contains_bytes(path, MARKER_BYTES):
            findings.append(f"{rel}: contains {MARKER_TEXT}")
        if path.suffix == ".map":
            try:
                payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except json.JSONDecodeError:
                payload = None
            if isinstance(payload, dict):
                sources = payload.get("sources")
                if isinstance(sources, list):
                    for source in sources:
                        if isinstance(source, str) and _DEVDIAG_SOURCE_RE.search(source.lower()):
                            findings.append(f"{rel}: source map references {source}")
    return findings


def scan_host(binary_path: Path) -> list[str]:
    """Return devdiag marker findings in a host binary (or macOS .app bundle)."""
    targets: list[Path]
    if binary_path.is_dir() and binary_path.suffix == ".app":
        macos_dir = binary_path / "Contents" / "MacOS"
        targets = (
            sorted(path for path in macos_dir.iterdir() if path.is_file())
            if macos_dir.is_dir()
            else []
        )
        if not targets:
            raise ValueError(f"macOS app bundle has no executables: {binary_path}")
    elif binary_path.is_file():
        targets = [binary_path]
    else:
        raise ValueError(f"host binary does not exist: {binary_path}")

    findings: list[str] = []
    for target in targets:
        if _file_contains_bytes(target, MARKER_BYTES):
            findings.append(f"{target}: contains {MARKER_TEXT}")
    return findings


def scan_engine(target: Path, *, use_pyinstaller: bool = True) -> list[str]:
    """Return devdiag findings in a frozen engine directory or PyInstaller archive."""
    if not target.exists():
        raise ValueError(f"engine artifact does not exist: {target}")

    findings: list[str] = []
    if target.is_file():
        for entry in _archive_entries(target, use_pyinstaller=use_pyinstaller):
            if _matches_engine_module(entry):
                findings.append(f"{target.name}: archive contains {entry}")
        if _file_contains_bytes(target, MARKER_BYTES):
            findings.append(f"{target.name}: contains {MARKER_TEXT}")
        if _file_contains_bytes(target, ENGINE_MODULE.encode("ascii")):
            findings.append(f"{target.name}: contains {ENGINE_MODULE}")
        return findings

    if not target.is_dir():
        raise ValueError(f"engine artifact is neither a file nor a directory: {target}")
    files = sorted(path for path in target.rglob("*") if path.is_file())
    if not files:
        raise ValueError(f"engine directory is empty: {target}")

    for path in files:
        rel = path.relative_to(target).as_posix()
        if "localsr/devdiag" in rel.replace("\\", "/"):
            findings.append(f"{rel}: devdiag module file")
        if (
            path.suffix in {".pyz", ".pkg", ".zip"}
            or _has_pyz_magic(path)
            or _has_carchive_cookie(path)
        ):
            for entry in _archive_entries(path, use_pyinstaller=use_pyinstaller):
                if _matches_engine_module(entry):
                    findings.append(f"{rel}: archive contains {entry}")
        if path.suffix in {".py", ".pyc", ".pyz", ".pkg"} and _file_contains_bytes(
            path, MARKER_BYTES
        ):
            findings.append(f"{rel}: contains {MARKER_TEXT}")
    return findings


def _evaluate(kind: str, path: Path, *, expect_present: bool) -> int:
    try:
        if kind == "window":
            findings = scan_window(path)
        elif kind == "host":
            findings = scan_host(path)
        elif kind == "engine":
            findings = scan_engine(path)
        else:
            raise ValueError(f"unsupported artifact kind: {kind}")
    except ValueError as error:
        print(f"devdiag scan error ({kind}): {error}", file=sys.stderr)
        return 2

    if expect_present:
        if findings:
            print(f"PASS ({kind}, positive control): devdiag detected ({len(findings)} finding(s))")
            for item in findings:
                print(f"  - {item}")
            return 0
        print(
            f"FAIL ({kind}, positive control): expected devdiag in {path}, but none was found",
            file=sys.stderr,
        )
        return 1

    if findings:
        print(
            f"FAIL ({kind}): release artifact contains devdiag ({len(findings)} finding(s)):",
            file=sys.stderr,
        )
        for item in findings:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(f"PASS ({kind}): no devdiag found in {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--expect-present",
        action="store_true",
        help="Positive control: require devdiag to be present (fail if absent)",
    )

    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="kind", required=True)

    win = subparsers.add_parser("window", parents=[common], help="Scan a built window dist/ dir")
    win.add_argument("path", type=Path)

    host = subparsers.add_parser("host", parents=[common], help="Scan a host binary")
    host.add_argument("path", type=Path)

    eng = subparsers.add_parser(
        "engine", parents=[common], help="Scan a frozen engine folder or archive"
    )
    eng.add_argument("path", type=Path)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return _evaluate(args.kind, args.path, expect_present=args.expect_present)


if __name__ == "__main__":
    raise SystemExit(main())
