"""scripts/fetch_rocblas_gfx906.py: the gfx906 rocBLAS Tensile library the ROCm engine ships."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import lzma
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _module():
    spec = importlib.util.spec_from_file_location(
        "fetch_rocblas_gfx906", ROOT / "scripts" / "fetch_rocblas_gfx906.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetch = _module()


def _cpio_member(name: str, data: bytes, mode: int) -> bytes:
    encoded = name.encode() + b"\0"
    fields = [0, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(encoded), 0]
    header = b"070701" + b"".join(f"{value:08x}".encode() for value in fields)
    out = header + encoded
    out += b"\0" * ((4 - len(out) % 4) % 4)
    out += data + b"\0" * ((4 - len(data) % 4) % 4)
    return out


def _rpm(path: Path, members: dict[str, bytes | None], compressor: bytes = b"xz") -> Path:
    archive = b""
    for name, data in members.items():
        if data is None:
            archive += _cpio_member(name, b"", 0o040755)
        else:
            archive += _cpio_member(name, data, 0o100644)
    archive += _cpio_member("TRAILER!!!", b"", 0)
    lead = b"\xed\xab\xee\xdb" + b"\0" * 92
    signature = b"\x8e\xad\xe8\x01" + b"\0" * 4 + struct.pack(">II", 0, 0)
    data = compressor + b"\0"
    index = struct.pack(">IIII", 1125, 6, 0, 1)
    header = b"\x8e\xad\xe8\x01" + b"\0" * 4 + struct.pack(">II", 1, len(data)) + index + data
    path.write_bytes(lead + signature + header + lzma.compress(archive))
    return path


LIB = "./usr/lib64/rocblas/library/"
MEMBERS: dict[str, bytes | None] = {
    "./usr/lib64/rocblas/library": None,
    LIB + "TensileLibrary_lazy_gfx906.dat": b"gfx906 master",
    LIB + "TensileLibrary_Type_SS_Contraction_l_Ailk_Bljk_Cijk_Dijk_gfx906.co": b"\x7fELF" * 9,
    LIB + "TensileLibrary_Type_SS_Contraction_l_Ailk_Bljk_Cijk_Dijk_fallback.dat": b"fallback",
    LIB + "TensileLibrary_lazy_gfx1200.dat": b"not ours",
    LIB + "Kernels.so-000-gfx1010.hsaco": b"not ours either",
    "./usr/lib64/librocblas.so.5.1": b"host library, not shipped",
    "./usr/share/licenses/rocblas/LICENSE.md": b"MIT License\n",
}


def _pin_for(members: dict[str, bytes | None]) -> dict:
    kept = {
        name[len(LIB) :]: data
        for name, data in members.items()
        if name.startswith(LIB) and data is not None and fetch.selected(name[len(LIB) :])
    }
    entries = {name: hashlib.sha256(data).hexdigest() for name, data in kept.items()}
    return {
        "files": len(kept),
        "bytes": sum(len(data) for data in kept.values()),
        "tree_sha256": fetch.tree_digest(entries),
        "licence_sha256": hashlib.sha256(b"MIT License\n").hexdigest(),
    }


def test_only_the_gfx906_files_and_the_fallback_indexes_are_taken(tmp_path):
    rpm = _rpm(tmp_path / "rocblas.rpm", MEMBERS)
    pin = _pin_for(MEMBERS)
    found = fetch.extract(rpm, tmp_path / "out", pin)
    assert sorted(found) == [
        "TensileLibrary_Type_SS_Contraction_l_Ailk_Bljk_Cijk_Dijk_fallback.dat",
        "TensileLibrary_Type_SS_Contraction_l_Ailk_Bljk_Cijk_Dijk_gfx906.co",
        "TensileLibrary_lazy_gfx906.dat",
    ]
    assert (tmp_path / "out" / "LICENSE.md").read_bytes() == b"MIT License\n"
    assert (tmp_path / "out" / "library" / "TensileLibrary_lazy_gfx906.dat").read_bytes() == (
        b"gfx906 master"
    )
    fetch.check(tmp_path / "out", pin)


def test_a_changed_or_extra_file_fails_the_check(tmp_path):
    rpm = _rpm(tmp_path / "rocblas.rpm", MEMBERS)
    pin = _pin_for(MEMBERS)
    fetch.extract(rpm, tmp_path / "out", pin)
    library = tmp_path / "out" / "library"
    (library / "TensileLibrary_lazy_gfx906.dat").write_bytes(b"gfx906 mastEr")
    with pytest.raises(SystemExit, match="tree digest"):
        fetch.check(tmp_path / "out", pin)
    (library / "TensileLibrary_lazy_gfx906.dat").write_bytes(b"gfx906 master")
    (library / "extra.dat").write_bytes(b"")
    with pytest.raises(SystemExit, match="files"):
        fetch.check(tmp_path / "out", pin)


def test_a_payload_that_is_not_xz_is_refused(tmp_path):
    rpm = _rpm(tmp_path / "rocblas.rpm", MEMBERS, compressor=b"zstd")
    with pytest.raises(ValueError, match="zstd"):
        fetch.extract(rpm, tmp_path / "out", _pin_for(MEMBERS))


def test_the_download_is_checked_by_sha256_before_anything_is_written(tmp_path, monkeypatch):
    rpm = _rpm(tmp_path / "rocblas.rpm", MEMBERS)
    pin = {**_pin_for(MEMBERS), "sha256": "0" * 64}
    with pytest.raises(SystemExit, match="SHA-256"):
        fetch.fetch(tmp_path / "out", rpm, pin)
    assert not (tmp_path / "out" / "library").exists()
    pin["sha256"] = hashlib.sha256(rpm.read_bytes()).hexdigest()
    fetch.fetch(tmp_path / "out", rpm, pin)
    fetch.check(tmp_path / "out", pin)


def test_the_pin_names_fedoras_build_and_its_licence():
    pin = json.loads((ROOT / "packaging/linux/rocblas-gfx906.json").read_text(encoding="utf-8"))
    assert pin["url"].startswith(
        "https://kojipkgs.fedoraproject.org/packages/rocblas/7.1.1/7.fc44/"
    )
    assert pin["url"].endswith(pin["rpm"])
    assert pin["licence"] == "MIT AND BSD-3-Clause"
    assert len(pin["sha256"]) == 64 and len(pin["tree_sha256"]) == 64
    assert pin["files"] == 211 and pin["bytes"] == 47019271
    # The engine looks for the library where tauri_worker.spec puts it.
    from localsr.core.rocm_env import GFX906_TENSILE_SUBDIR

    spec = (ROOT / "packaging/tauri_worker.spec").read_text(encoding="utf-8")
    assert f'"{GFX906_TENSILE_SUBDIR}"' in spec
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert pin["sha256"] in notices and pin["version"] in notices
