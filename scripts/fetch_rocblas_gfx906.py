#!/usr/bin/env python3
"""Fetch the gfx906 (Radeon VII, MI50/60) rocBLAS Tensile library the Linux ROCm engine ships.

    scripts/fetch_rocblas_gfx906.py fetch OUT [--rpm FILE]   download the pinned Fedora RPM (or read FILE),
                                                            check it by SHA-256, and write OUT/library/
                                                            (the pinned files only) and OUT/LICENSE.md
    scripts/fetch_rocblas_gfx906.py check OUT               OUT holds exactly the pinned files and licence

Why: the torch 2.13.0+rocm7.2 wheel's rocBLAS has no Tensile GEMM library for gfx906, so the
first matrix product on a Radeon VII aborts the whole engine (SIGABRT; lane 502 repro on ddp).
Fedora builds rocBLAS from AMD's MIT sources for gfx906 too. packaging/linux/rocblas-gfx906.json
pins Fedora 44's rocblas-7.1.1-7.fc44.x86_64.rpm by SHA-256, and this script takes from its
/usr/lib64/rocblas/library only the gfx906 files and the architecture-independent fallback
indexes (211 files, 46 MB), checked by a digest over their names and SHA-256s. Every Radeon VII
run in 0.8.0 used this same library (byte-identical, ~/piano/rocblas-f44-lib on ddp).
tauri_worker.spec puts OUT/library at rocblas-gfx906/library in the ROCm worker when
LOCALSR_ROCBLAS_GFX906 names OUT, with the licence beside it; the engine points
ROCBLAS_TENSILE_LIBPATH there when every visible GPU is gfx906 (core/rocm_env.py).

Standard library only (the RPM payload is an xz cpio archive).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import re
import shutil
import struct
import sys
import tempfile
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / "packaging" / "linux" / "rocblas-gfx906.json"
LIBRARY_PREFIX = "usr/lib64/rocblas/library/"
LICENCE_PATH = "usr/share/licenses/rocblas/LICENSE.md"
_ARCH_NAME = re.compile(r"gfx[0-9]")
_RPM_LEAD = 96
_HEADER_MAGIC = b"\x8e\xad\xe8\x01"
_TAG_PAYLOADCOMPRESSOR = 1125


def load_pin(path: Path = PIN) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def selected(name: str, arch: str = "gfx906") -> bool:
    """The library files the engine needs: ``arch``'s own, and the fallback indexes that
    name no architecture (they list the fallback kernels of every architecture)."""
    return arch in name or not _ARCH_NAME.search(name)


def tree_digest(entries: dict[str, str]) -> str:
    """SHA-256 over "<sha256>  <name>" lines sorted by name, like sha256sum's output."""
    text = "".join(f"{entries[name]}  {name}\n" for name in sorted(entries))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_header(stream: BinaryIO, *, pad: bool) -> tuple[dict[int, int], bytes]:
    """An RPM header's tag -> data offset index and its data block."""
    head = stream.read(16)
    if len(head) != 16 or head[:4] != _HEADER_MAGIC:
        raise ValueError("not an RPM header")
    count, size = struct.unpack(">II", head[8:16])
    index = stream.read(16 * count)
    data = stream.read(size)
    if pad and size % 8:
        stream.read(8 - size % 8)
    offsets = {}
    for position in range(0, len(index), 16):
        tag, _kind, start, _count = struct.unpack(">IIII", index[position : position + 16])
        offsets[tag] = start
    return offsets, data


def _payload(stream: BinaryIO) -> BinaryIO:
    """``stream`` positioned after an RPM's lead and headers, as a decompressed stream."""
    lead = stream.read(_RPM_LEAD)
    if lead[:4] != b"\xed\xab\xee\xdb":
        raise ValueError("not an RPM file")
    _read_header(stream, pad=True)  # the signature header
    offsets, data = _read_header(stream, pad=False)
    compressor = "gzip"
    if _TAG_PAYLOADCOMPRESSOR in offsets:
        start = offsets[_TAG_PAYLOADCOMPRESSOR]
        compressor = data[start : data.index(b"\0", start)].decode("ascii")
    if compressor != "xz":
        raise ValueError(f"unsupported RPM payload compressor {compressor!r}")
    return lzma.open(stream)  # type: ignore[return-value]


def _cpio(stream: BinaryIO) -> Iterator[tuple[str, int, BinaryIO]]:
    """Members of a newc cpio archive: (name, size, stream positioned at its data)."""
    while True:
        header = stream.read(110)
        if len(header) != 110 or header[:6] not in {b"070701", b"070702"}:
            raise ValueError("bad cpio header")
        fields = [int(header[6 + 8 * i : 14 + 8 * i], 16) for i in range(13)]
        mode, size, namesize = fields[1], fields[6], fields[11]
        name = stream.read(namesize)[:-1].decode("utf-8")
        stream.read((4 - (110 + namesize) % 4) % 4)
        if name == "TRAILER!!!":
            return
        start = stream.tell()
        yield name.removeprefix("./"), size if mode & 0o170000 == 0o100000 else 0, stream
        if stream.tell() != start + size:
            stream.seek(start + size)
        stream.read((4 - size % 4) % 4)


def extract(rpm: Path, out: Path, pin: dict) -> dict[str, str]:
    """Write the pinned library files and the licence from ``rpm`` into ``out``."""
    library = out / "library"
    library.mkdir(parents=True, exist_ok=True)
    found: dict[str, str] = {}
    with rpm.open("rb") as raw, _payload(raw) as payload:
        for name, size, stream in _cpio(payload):
            if name.startswith(LIBRARY_PREFIX) and selected(name[len(LIBRARY_PREFIX) :]):
                target = library / name[len(LIBRARY_PREFIX) :]
            elif name == LICENCE_PATH:
                target = out / "LICENSE.md"
            else:
                continue
            digest = hashlib.sha256()
            with target.open("wb") as handle:
                left = size
                while left:
                    chunk = stream.read(min(left, 1 << 20))
                    if not chunk:
                        raise ValueError(f"{name}: archive ends early")
                    handle.write(chunk)
                    digest.update(chunk)
                    left -= len(chunk)
            if target.parent == library:
                found[target.name] = digest.hexdigest()
    check(out, pin)
    return found


def check(out: Path, pin: dict) -> None:
    """``out`` holds exactly the pinned library files and licence, or this raises."""
    library = out / "library"
    entries = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(library.iterdir())
        if path.is_file()
    }
    if len(entries) != pin["files"]:
        raise SystemExit(f"{library}: {len(entries)} files, the pin has {pin['files']}")
    total = sum((library / name).stat().st_size for name in entries)
    if total != pin["bytes"]:
        raise SystemExit(f"{library}: {total} bytes, the pin has {pin['bytes']}")
    if tree_digest(entries) != pin["tree_sha256"]:
        raise SystemExit(f"{library}: the files differ from the pin's tree digest")
    if "TensileLibrary_lazy_gfx906.dat" not in entries:
        raise SystemExit(f"{library}: no TensileLibrary_lazy_gfx906.dat")
    licence = out / "LICENSE.md"
    if hashlib.sha256(licence.read_bytes()).hexdigest() != pin["licence_sha256"]:
        raise SystemExit(f"{licence}: not the pinned rocBLAS licence")


def fetch(out: Path, rpm: Path | None, pin: dict) -> None:
    if out.exists():
        shutil.rmtree(out)
    with tempfile.TemporaryDirectory(prefix="rocblas-gfx906-") as scratch:
        if rpm is None:
            rpm = Path(scratch) / pin["rpm"]
            request = urllib.request.Request(pin["url"], headers={"User-Agent": "LocalSR-CI"})
            with urllib.request.urlopen(request, timeout=600) as response, rpm.open("wb") as fh:
                shutil.copyfileobj(response, fh, 1 << 20)
        digest = hashlib.sha256()
        with rpm.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() != pin["sha256"]:
            raise SystemExit(f"{rpm}: SHA-256 {digest.hexdigest()}, the pin has {pin['sha256']}")
        extract(rpm, out, pin)
    print(f"rocBLAS gfx906 library: {pin['files']} files, {pin['bytes']} bytes in {out}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    fetch_parser = sub.add_parser("fetch")
    fetch_parser.add_argument("out", type=Path)
    fetch_parser.add_argument("--rpm", type=Path)
    check_parser = sub.add_parser("check")
    check_parser.add_argument("out", type=Path)
    args = parser.parse_args(argv)
    pin = load_pin()
    if args.command == "fetch":
        fetch(args.out, args.rpm, pin)
    else:
        check(args.out, pin)
        print(f"{args.out}: the pinned rocBLAS gfx906 library")
    return 0


if __name__ == "__main__":
    sys.exit(main())
