from __future__ import annotations

import importlib.util
import plistlib
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify_package = _load_script("verify_tauri_release_package")

MACHO_CPUS = {
    "x86_64": 0x01000007,
    "arm64": 0x0100000C,
}


def _write_thin_macho(path: Path, arch: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = b"\xcf\xfa\xed\xfe" + struct.pack("<II", MACHO_CPUS[arch], 0) + bytes(20)
    path.write_bytes(header)
    path.chmod(0o755)


def _stage_macos_dmg_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    arch: str = "x86_64",
    deflate_arch: str | None = None,
) -> tuple[Path, list[list[str]]]:
    dmg = tmp_path / f"LocalSR-{arch}.dmg"
    dmg.parent.mkdir(parents=True, exist_ok=True)
    trailer = bytearray(512)
    trailer[:4] = b"koly"
    dmg.write_bytes(bytes(128) + bytes(trailer))

    mount = tmp_path / "mnt"
    app = mount / "LocalSR.app"
    info_plist = app / "Contents" / "Info.plist"
    info_plist.parent.mkdir(parents=True, exist_ok=True)
    info_plist.write_bytes(plistlib.dumps({"CFBundleExecutable": "localsr-next"}))

    _write_thin_macho(app / "Contents" / "MacOS" / "localsr-next", arch)
    engine = app / "Contents" / "Resources" / "engine"
    _write_thin_macho(engine / "localsr-worker", arch)
    (engine / "_internal" / "base_library.zip").parent.mkdir(parents=True, exist_ok=True)
    (engine / "_internal" / "base_library.zip").write_bytes(b"PK\x05\x06" + bytes(18))
    if deflate_arch is not None:
        _write_thin_macho(engine / "_internal" / "deflate" / "_deflate.abi3.so", deflate_arch)

    detached: list[list[str]] = []
    monkeypatch.setattr(verify_package, "mount_dmg", lambda _path: (mount, "/dev/disk99"))

    def fake_run(cmd: list[str], **_kwargs):
        detached.append([str(part) for part in cmd])
        return None

    monkeypatch.setattr(verify_package.subprocess, "run", fake_run)
    return dmg, detached


def test_verify_macos_requires_deflate_extension_in_frozen_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dmg, detached = _stage_macos_dmg_fixture(
        tmp_path, monkeypatch, arch="x86_64", deflate_arch=None
    )

    with pytest.raises(ValueError, match="without the deflate wheel"):
        verify_package.verify(dmg, "macos", "x86_64")
    assert detached == [["hdiutil", "detach", "/dev/disk99"]]


def test_verify_macos_records_deflate_extension_and_checks_its_macho_slice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dmg, detached = _stage_macos_dmg_fixture(
        tmp_path, monkeypatch, arch="x86_64", deflate_arch="x86_64"
    )
    report = verify_package.verify(dmg, "macos", "x86_64")
    assert report["result"] == "PASS"
    assert report["deflate_extension"] == [
        "Contents/Resources/engine/_internal/deflate/_deflate.abi3.so"
    ]
    assert detached == [["hdiutil", "detach", "/dev/disk99"]]

    bad_dmg, bad_detached = _stage_macos_dmg_fixture(
        tmp_path / "wrong-slice", monkeypatch, arch="x86_64", deflate_arch="arm64"
    )
    with pytest.raises(ValueError, match="Mach-O verification failed"):
        verify_package.verify(bad_dmg, "macos", "x86_64")
    assert bad_detached == [["hdiutil", "detach", "/dev/disk99"]]
