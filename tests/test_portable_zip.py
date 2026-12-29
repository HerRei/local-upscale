"""The portable zips (scripts/make_portable_zip.py, #200)."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import make_portable_zip as portable  # noqa: E402
import release_targets  # noqa: E402

RUST = (ROOT / "desktop/src-tauri/src/portable_copy.rs").read_text(encoding="utf-8")


def rust_constant(name: str) -> str:
    match = re.search(rf'pub\(crate\) const {name}: &str = "([^"]+)";', RUST)
    assert match, name
    return match.group(1)


def test_the_names_are_the_hosts_and_the_download_pages() -> None:
    assert portable.MARKER_FILE == rust_constant("MARKER_FILE") == "LocalSR-portable.txt"
    assert portable.DATA_FOLDER == rust_constant("DATA_FOLDER") == "LocalSR-Data"
    names = {
        target["id"]: portable.zip_name(target["id"], "0.7.0-beta")
        for target in release_targets.targets()
        if target.get("portable_zip")
    }
    assert names == {
        "windows-x86_64-cpu": "LocalSR-v0.7.0-beta-Windows-CPU-x86_64-portable.zip",
        "windows-x86_64-directml": "LocalSR-v0.7.0-beta-Windows-DirectML-x86_64-portable.zip",
        "windows-x86_64-cuda": "LocalSR-v0.7.0-beta-Windows-CUDA-x86_64-portable.zip",
        "windows-x86_64-rocm": "LocalSR-v0.7.0-beta-Windows-ROCm-x86_64-portable.zip",
        "windows-x86_64-xpu": "LocalSR-v0.7.0-beta-Windows-XPU-x86_64-portable.zip",
        "linux-x86_64-cpu": "LocalSR-v0.7.0-beta-Linux-CPU-x86_64-portable.zip",
        "macos-arm64-mps": "LocalSR-v0.7.0-beta-macOS-arm64-portable.zip",
    }


def test_only_a_native_edition_can_have_a_portable_zip(tmp_path, monkeypatch) -> None:
    registry = json.loads(release_targets.REGISTRY.read_text())
    deb = next(t for t in registry["targets"] if t["update"]["kind"] == "deb")
    deb["portable_zip"] = True
    path = tmp_path / "targets.json"
    path.write_text(json.dumps(registry))
    monkeypatch.setattr(release_targets, "REGISTRY", path)
    with pytest.raises(ValueError, match="portable zip"):
        release_targets.targets()


def windows_build(tmp_path: Path, *, engine: bool) -> Path:
    host = tmp_path / "localsr-next.exe"
    host.write_bytes(b"MZ host")
    folder = tmp_path / "stage" / "LocalSR-v1-Windows-CPU-x86_64-portable"
    engine_dir = None
    if engine:
        engine_dir = tmp_path / "engine"
        (engine_dir / "_internal").mkdir(parents=True)
        (engine_dir / "localsr-worker.exe").write_bytes(b"MZ worker")
        (engine_dir / "_internal" / "torch.dll").write_bytes(b"library")
    portable.stage("windows", folder, host=host, engine=engine_dir)
    archive = tmp_path / "out.zip"
    portable.zip_folder(folder, archive, "windows")
    return archive


def test_a_windows_zip_has_one_folder_with_the_app_its_resources_marker_and_readme(
    tmp_path,
) -> None:
    archive = windows_build(tmp_path, engine=True)
    shape = portable.check(archive)
    top = "LocalSR-v1-Windows-CPU-x86_64-portable"
    assert shape["top_folder"] == top
    assert shape["app"] == f"{top}/LocalSR.exe"
    assert shape["engine_inside"]
    with zipfile.ZipFile(archive) as source:
        names = set(source.namelist())
        marker = source.read(f"{top}/LocalSR-portable.txt").decode()
        readme = source.read(f"{top}/README-portable.txt").decode()
    for name in (
        "engine/localsr-worker.exe",
        "LICENSE",
        "LICENSE-EXCEPTIONS",
        "THIRD_PARTY_NOTICES.md",
        "RUST_CRATES_NOTICES.md",
    ):
        assert f"{top}/{name}" in names
    assert "LocalSR-Data" in marker and "Delete this file" in marker
    assert "SmartScreen" in readme and "exFAT" in readme
    assert "carries no engine" not in readme
    # The download's checksum file, in the form `sha256sum -c` reads.
    checksum = portable.write_checksum(archive)
    assert checksum.read_text() == f"{portable.sha256(archive)}  out.zip\n"


def test_the_cuda_zip_holds_the_app_without_its_engine_and_says_where_it_comes_from(
    tmp_path,
) -> None:
    archive = windows_build(tmp_path, engine=False)
    shape = portable.check(archive)
    assert not shape["engine_inside"]
    with zipfile.ZipFile(archive) as source:
        names = set(source.namelist())
        readme = source.read(f"{shape['top_folder']}/README-portable.txt").decode()
    assert f"{shape['top_folder']}/RUST_CRATES_NOTICES.md" in names
    assert "carries no engine" in readme and "Import engine from" in readme
    assert "Settings > Performance > Engine > Change..." in readme


def linux_build(tmp_path: Path, script: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    image = tmp_path / "LocalSR-v1-Linux-CPU-x86_64.AppImage"
    image.write_text(script)
    image.chmod(0o644)
    folder = tmp_path / "stage" / "LocalSR-v1-Linux-CPU-x86_64-portable"
    portable.stage("linux", folder, appimage=image)
    archive = tmp_path / "linux.zip"
    portable.zip_folder(folder, archive, "linux")
    return archive


def test_a_linux_zip_keeps_the_appimage_executable(tmp_path) -> None:
    archive = linux_build(tmp_path, "#!/bin/sh\n")
    shape = portable.check(archive)
    assert shape["app"].endswith(".AppImage")
    with zipfile.ZipFile(archive) as source:
        info = source.getinfo(shape["app"])
    assert stat.S_IMODE(info.external_attr >> 16) & 0o111
    if os.name != "nt":  # Windows file systems keep no executable bit
        unpacked = tmp_path / "unpacked"
        portable.unpack(archive, unpacked)
        assert (unpacked / shape["app"]).stat().st_mode & 0o111


@pytest.mark.parametrize(
    "names, message",
    [
        (["a/LocalSR.exe", "a/LocalSR-portable.txt", "a/README-portable.txt", "b/x"], "one top"),
        (["a/LocalSR.exe", "a/README-portable.txt"], "LocalSR-portable.txt"),
        (
            ["a/LocalSR.exe", "a/LocalSR-portable.txt", "a/README-portable.txt", "a/._x"],
            "Finder metadata",
        ),
        (
            [
                "a/LocalSR.exe",
                "a/LocalSR-portable.txt",
                "a/README-portable.txt",
                "a/LocalSR-Data/next/settings.json",
            ],
            "must not ship",
        ),
        (["a/LocalSR-portable.txt", "a/README-portable.txt"], "one app"),
    ],
)
def test_a_zip_of_another_shape_is_refused(tmp_path, names, message) -> None:
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as output:
        for name in names:
            output.writestr(name, b"x")
    with pytest.raises(SystemExit, match=message):
        portable.check(archive)


FAKE_HOST = """#!/bin/sh
# The host's headless smoke test, as far as the portable copy goes.
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$here/LocalSR-Data/next"
{write}
printf '{{"worker": "ready", "portable_copy": {{"data_directory": "%s", "folder_name": "LocalSR-Data", "free_bytes": 1}}}}' "$here/LocalSR-Data" > "$LOCALSR_SMOKE_REPORT"
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the fake host is a shell script")
def test_the_smoke_test_passes_when_the_copy_keeps_to_its_folder(tmp_path, monkeypatch) -> None:
    account = tmp_path / "account" / "LocalSR"
    account.mkdir(parents=True)
    (account / "settings.json").write_text("{}")
    monkeypatch.setattr(portable, "account_folders", lambda: [account])
    archive = linux_build(tmp_path, FAKE_HOST.format(write=":"))
    outcome = portable.smoke(archive, tmp_path / "report.json", engine_expected=True, timeout=60)
    assert outcome["passed"] and outcome["data_folder_entries"] == ["next"]
    assert json.loads((tmp_path / "report.json").read_text())["passed"]


@pytest.mark.skipif(sys.platform == "win32", reason="the fake host is a shell script")
def test_the_smoke_test_fails_when_the_copy_writes_to_the_account(tmp_path, monkeypatch) -> None:
    account = tmp_path / "account" / "LocalSR"
    account.mkdir(parents=True)
    monkeypatch.setattr(portable, "account_folders", lambda: [account])
    archive = linux_build(tmp_path, FAKE_HOST.format(write=f"echo x > '{account}/queue.sqlite3'"))
    with pytest.raises(SystemExit, match="account's LocalSR folders changed"):
        portable.smoke(archive, tmp_path / "report.json", engine_expected=True, timeout=60)
    report = json.loads((tmp_path / "report.json").read_text())
    assert not report["passed"]
    # And an edition without an engine must not report one as started.
    with pytest.raises(SystemExit, match="without an engine"):
        portable.smoke(
            linux_build(tmp_path / "second", FAKE_HOST.format(write=":")),
            tmp_path / "second.json",
            engine_expected=False,
            timeout=60,
        )


def test_the_smoke_check_matches_the_data_folder_however_it_is_spelled(tmp_path) -> None:
    data = tmp_path / "LocalSR-Data"
    data.mkdir()
    assert portable.same_folder(str(data), data)
    assert portable.same_folder("\\\\?\\" + str(data), data)
    assert portable.same_folder(str(tmp_path / "." / "LocalSR-Data"), data)
    assert not portable.same_folder("", data)
    assert not portable.same_folder(str(tmp_path / "other"), data)


def test_build_command_uses_short_inner_folder_on_windows_only(tmp_path, monkeypatch) -> None:
    host = tmp_path / "localsr-next.exe"
    host.write_bytes(b"MZ host")
    engine_dir = tmp_path / "engine"
    (engine_dir / "_internal").mkdir(parents=True)
    (engine_dir / "localsr-worker.exe").write_bytes(b"MZ worker")
    appimage = tmp_path / "LocalSR-v0.8.2-beta-Linux-CPU-x86_64.AppImage"
    appimage.write_text("#!/bin/sh\n", encoding="utf-8")

    out = tmp_path / "out"
    for target_id, extra in (
        ("windows-x86_64-cpu", ["--host", str(host), "--engine", str(engine_dir)]),
        ("windows-x86_64-cuda", ["--host", str(host)]),
    ):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "make_portable_zip.py",
                "build",
                "--target",
                target_id,
                "--version",
                "0.8.2-beta",
                "--out",
                str(out),
                *extra,
            ],
        )
        assert portable.main() == 0
        archive = out / portable.zip_name(target_id, "0.8.2-beta")
        shape = portable.check(archive)
        assert shape["top_folder"] == "LocalSR"
        assert shape["app"] == "LocalSR/LocalSR.exe"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "make_portable_zip.py",
            "build",
            "--target",
            "linux-x86_64-cpu",
            "--version",
            "0.8.2-beta",
            "--out",
            str(out),
            "--appimage",
            str(appimage),
        ],
    )
    assert portable.main() == 0
    linux_archive = out / portable.zip_name("linux-x86_64-cpu", "0.8.2-beta")
    assert (
        portable.check(linux_archive)["top_folder"]
        == "LocalSR-v0.8.2-beta-Linux-CPU-x86_64-portable"
    )
