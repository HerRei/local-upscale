from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tomllib
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify_package = load_script("verify_tauri_release_package")
smoke_installer = load_script("smoke_tauri_installer")


def write_pe(path: Path, machine: int) -> None:
    pe = bytearray(256)
    pe[:2] = b"MZ"
    struct.pack_into("<I", pe, 0x3C, 128)
    pe[128:132] = b"PE\0\0"
    struct.pack_into("<H", pe, 132, machine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pe)


def installed_smoke(version: str) -> dict[str, object]:
    return {
        "passed": True,
        "mode": "headless-installed-host",
        "version": version,
        "worker": "ready",
        "worker_path": "/installed/localsr-worker",
    }


def test_reads_x86_64_elf_and_pe_release_containers(tmp_path: Path) -> None:
    elf = bytearray(64)
    elf[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", elf, 18, 62)
    appimage = tmp_path / "LocalSR.AppImage"
    appimage.write_bytes(elf)

    installer = tmp_path / "LocalSR.exe"
    write_pe(installer, 0x8664)

    assert verify_package.read_elf_arch(appimage) == "x86_64"
    assert verify_package.read_pe_arch(installer) == "x86_64"


def test_verifies_x64_payload_inside_x86_nsis_bootstrap(tmp_path: Path) -> None:
    installer = tmp_path / "LocalSR-setup.exe"
    install_dir = tmp_path / "installed"
    host = install_dir / "localsr-next.exe"
    worker = install_dir / "engine" / "localsr-worker.exe"
    report = tmp_path / "package-smoke.json"
    write_pe(installer, 0x014C)
    write_pe(host, 0x8664)
    write_pe(worker, 0x8664)
    report.write_text(
        json.dumps({"passed": True, "worker": "ready", "worker_path": str(worker)}),
        encoding="utf-8",
    )

    smoke_installer.record_windows_payload_architectures(installer, install_dir, host, report)
    result = verify_package.verify(installer, "windows", "x86_64", report)

    assert result["result"] == "PASS"
    assert result["container_architecture"] == "x86"
    assert result["native_binary_count"] == 2
    assert {item["role"] for item in result["payloads"]} == {"host", "worker"}


def test_rejects_nsis_without_installed_payload_evidence(tmp_path: Path) -> None:
    installer = tmp_path / "LocalSR-setup.exe"
    report = tmp_path / "package-smoke.json"
    write_pe(installer, 0x014C)
    report.write_text(json.dumps({"passed": True, "worker": "ready"}), encoding="utf-8")

    with pytest.raises(ValueError, match="no NSIS payload architecture evidence"):
        verify_package.verify(installer, "windows", "x86_64", report)


def test_rejects_wrong_native_installer_architecture(tmp_path: Path) -> None:
    elf = bytearray(64)
    elf[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", elf, 18, 183)
    artifact = tmp_path / "wrong.AppImage"
    artifact.write_bytes(elf)

    with pytest.raises(ValueError, match="expected x86_64"):
        verify_package.verify(artifact, "linux", "x86_64")


def _write_x86_64_elf(path: Path) -> None:
    elf = bytearray(64)
    elf[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", elf, 18, 62)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(elf)
    path.chmod(0o755)


def test_verify_deb_tree_forbids_engine_chunks_and_checks_desktop_exec(tmp_path: Path) -> None:
    tree = tmp_path / "deb-tree"
    _write_x86_64_elf(tree / "usr/bin/localsr-next")
    desktop = tree / "usr/share/applications/LocalSR.desktop"
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text("[Desktop Entry]\nName=LocalSR\nExec=localsr-next %U\n", encoding="utf-8")

    report = verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")
    assert report["result"] == "PASS"
    assert report["main"]["path"] == "/usr/bin/localsr-next"

    # Shipping /usr/bin/engine-chunks must fail verification.
    engine_chunks = tree / "usr/bin/engine-chunks"
    _write_x86_64_elf(engine_chunks)
    with pytest.raises(ValueError, match="engine-chunks"):
        verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")
    engine_chunks.unlink()

    # A .desktop entry whose Exec= does not point at the host binary must fail.
    desktop.write_text("[Desktop Entry]\nName=LocalSR\nExec=engine-chunks\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Exec="):
        verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")

    # Missing Exec= must also fail.
    desktop.write_text("[Desktop Entry]\nName=LocalSR\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Exec="):
        verify_package.verify_deb_tree(tree, "x86_64", artifact_name="LocalSR.deb")


def test_engine_chunks_bin_is_gated_behind_release_tools_feature() -> None:
    cargo = tomllib.loads((ROOT / "desktop/src-tauri/Cargo.toml").read_text(encoding="utf-8"))
    assert "release-tools" in cargo.get("features", {})
    bins = {entry["name"]: entry for entry in cargo.get("bin", [])}
    assert bins["engine-chunks"].get("required-features") == ["release-tools"]
    assert "required-features" not in bins["localsr-next"]
    for rel in (
        ".github/workflows/linux-appimages.yml",
        ".github/workflows/windows-installers.yml",
        "scripts/release_macos_beta.sh",
        "scripts/upgrade_check.py",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "release-tools" in text, f"{rel} builds engine-chunks without release-tools feature"


# In-app updates on every edition: build identity, updater files and feed entries.

update_signing = load_script("beta_update_signing")
engine_payload = load_script("prepare_engine_payload")
release_targets = load_script("release_targets")
verify_prepared = load_script("verify_prepared_release")
COMMIT = "0123456789abcdef0123456789abcdef01234567"
UPDATE_TARGETS = {
    "macos-arm64-mps": "darwin-aarch64-mps-native",
    "windows-x86_64-cuda": "windows-x86_64-cuda-native",
    "windows-x86_64-cpu": "windows-x86_64-cpu-native",
    "windows-x86_64-directml": "windows-x86_64-directml-native",
    "windows-x86_64-rocm": "windows-x86_64-rocm-native",
    "linux-x86_64-cpu": "linux-x86_64-cpu-native",
    "linux-x86_64-cpu-deb": "linux-x86_64-cpu-deb",
    "linux-x86_64-cuda": "linux-x86_64-cuda-native",
    "linux-x86_64-rocm": "linux-x86_64-rocm-native",
    "linux-x86_64-xpu": "linux-x86_64-xpu-native",
    "linux-x86_64-cuda12-legacy": "linux-x86_64-cuda12-native",
    "windows-x86_64-xpu": "windows-x86_64-xpu-native",
    "macos-x86_64-cpu": "darwin-x86_64-cpu-native",
}


def test_every_edition_has_its_own_update_platform_key() -> None:
    # The key is what UpdateConfig::target() builds: <os>-<arch>-<backend>-<kind>.
    assert {
        target["id"]: release_targets.platform_key(target) for target in release_targets.targets()
    } == UPDATE_TARGETS
    assert [entry["update_target"] for entry in release_targets.artifact_entries("1-beta")] == list(
        UPDATE_TARGETS.values()
    )


def test_registry_rejects_a_missing_or_duplicate_update_identity(
    tmp_path: Path, monkeypatch
) -> None:
    registry = json.loads(release_targets.REGISTRY.read_text())
    path = tmp_path / "targets.json"
    monkeypatch.setattr(release_targets, "REGISTRY", path)
    for change, match in (
        (lambda targets: targets[1].pop("update"), "update identity"),
        (lambda targets: targets[1]["update"].update(kind="installer"), "update identity"),
        (lambda targets: targets[1]["update"].update(backend="CUDA"), "update identity"),
        (lambda targets: targets[2]["update"].update(backend="cuda"), "platform key"),
    ):
        broken = json.loads(json.dumps(registry))
        change(broken["targets"])
        path.write_text(json.dumps(broken))
        with pytest.raises(ValueError, match=match):
            release_targets.targets()


def test_ci_build_identity_uses_the_production_key_and_a_content_engine_id() -> None:
    environment = release_targets.update_environment("windows-x86_64-cuda", COMMIT)
    assert environment == {
        "LOCALSR_UPDATE_PUBLIC_KEY": (ROOT / "packaging/updates/production.pub")
        .read_text()
        .strip(),
        "LOCALSR_UPDATE_BACKEND": "cuda",
        "LOCALSR_UPDATE_KIND": "native",
        "LOCALSR_ENGINE_ID": release_targets.engine_id(
            release_targets.target("windows-x86_64-cuda"), COMMIT
        ),
    }
    with pytest.raises(ValueError, match="commit"):
        release_targets.update_environment("linux-x86_64-rocm", "HEAD")
    xpu_env = release_targets.update_environment("linux-x86_64-xpu", COMMIT)
    assert xpu_env["LOCALSR_UPDATE_BACKEND"] == "xpu"
    assert xpu_env["LOCALSR_UPDATE_KIND"] == "native"
    assert xpu_env["LOCALSR_BUILD_LABS"] == "1"
    assert xpu_env["LOCALSR_ENGINE_ID"].startswith("linux-x86_64-xpu-")
    legacy_env = release_targets.update_environment("linux-x86_64-cuda12-legacy", COMMIT)
    assert legacy_env["LOCALSR_UPDATE_BACKEND"] == "cuda12"
    assert legacy_env["LOCALSR_BUILD_LABS"] == "1"
    assert legacy_env["LOCALSR_ENGINE_ID"].startswith("linux-x86_64-cuda12-legacy-")
    with pytest.raises(ValueError, match="unknown release target"):
        release_targets.update_environment("windows-arm64-qnn", COMMIT)


def test_update_env_cli_writes_github_env_lines() -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/release_targets.py"),
            "--update-env",
            "linux-x86_64-rocm",
            "--commit",
            COMMIT,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    lines = result.stdout.splitlines()
    assert lines[1:] == [
        "LOCALSR_UPDATE_BACKEND=rocm",
        "LOCALSR_UPDATE_KIND=native",
        "LOCALSR_ENGINE_ID="
        + release_targets.engine_id(release_targets.target("linux-x86_64-rocm"), COMMIT),
    ]
    assert lines[0].startswith("LOCALSR_UPDATE_PUBLIC_KEY=") and "\n" not in lines[0]


def test_mac_release_script_agrees_with_the_registry_identity() -> None:
    script = (ROOT / "scripts/release_macos_beta.sh").read_text()
    mac = release_targets.target("macos-arm64-mps")
    assert f"LOCALSR_UPDATE_BACKEND={mac['update']['backend']}" in script
    assert f"LOCALSR_UPDATE_KIND={mac['update']['kind']}" in script
    assert "--update-env macos-arm64-mps" in script
    assert f'"{release_targets.platform_key(mac)}"' in script
    files = release_targets.update_files(mac, "1.2.3-beta")
    assert files["update_package"] == "LocalSR-v1.2.3-beta-macOS-arm64.app.tar.gz"
    assert files["engine_manifest"] == "LocalSR-v1.2.3-beta-macOS-arm64.engine-payload.json"


def test_updater_file_names_follow_the_published_package_names() -> None:
    cuda = release_targets.update_files(release_targets.target("windows-x86_64-cuda"), "1.2.3-beta")
    # The NSIS hook's adjacent parts and the updater's engine package are the same files.
    assert cuda == {
        "package": "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.exe",
        "update_package": "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.exe",
        "engine_prefix": "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.engine.tar.gz",
        "engine_manifest": "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.engine-payload.json",
        "engine_update_manifest": "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.engine-update.json",
        "engine_files": "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.engine-files.json",
        "engine_chunks": "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.engine-chunks.json.zst",
        "engine_chunks_pack_prefix": "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.engine-chunks.pack-",
        "payload_backend": "CUDA",
        "worker": "localsr-worker.exe",
        # Not an updater file: a portable copy only reports new versions.
        "portable_zip": "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64-portable.zip",
    }
    rocm = release_targets.update_files(release_targets.target("linux-x86_64-rocm"), "1.2.3-beta")
    assert "portable_zip" not in rocm
    assert rocm["update_package"] == "LocalSR-v1.2.3-beta-Linux-ROCm-x86_64.AppImage"
    assert rocm["payload_backend"] == "ROCM"
    assert rocm["worker"] == "localsr-worker"
    directml = release_targets.update_files(
        release_targets.target("windows-x86_64-directml"), "1.2.3-beta"
    )
    assert directml["payload_backend"] == "DIRECTML"


def fake_engine(root: Path, worker: str) -> Path:
    engine = root / "engine"
    (engine / "lib").mkdir(parents=True)
    (engine / worker).write_bytes(b"worker")
    (engine / "lib" / "model.bin").write_bytes(bytes(range(256)) * 8)
    return engine


def test_an_engine_package_lists_every_file_it_unpacks(tmp_path: Path) -> None:
    engine = fake_engine(tmp_path, "localsr-worker")
    output = tmp_path / "out"
    output.mkdir()
    manifest_path = engine_payload.prepare_for_target(
        "linux-x86_64-cpu", output, engine=engine, release_version="1.2.3-beta", commit=COMMIT
    )
    names = release_targets.update_files(release_targets.target("linux-x86_64-cpu"), "1.2.3-beta")
    listed = json.loads((output / names["engine_files"]).read_bytes())
    manifest = json.loads(manifest_path.read_bytes())
    assert listed == {
        "schema_version": 1,
        "engine_id": manifest["engine_id"],
        "version": "1.2.3-beta",
        "os": "linux",
        "arch": "x86_64",
        "backend": "CPU",
        "protocol_version": manifest["protocol_version"],
        "parts": manifest["parts"],
        "files": [
            {
                "path": "lib/model.bin",
                "size": 2048,
                "sha256": hashlib.sha256(bytes(range(256)) * 8).hexdigest(),
            },
            {"path": "localsr-worker", "size": 6, "sha256": hashlib.sha256(b"worker").hexdigest()},
        ],
    }
    # Adopting the same payload writes the same list, from the archive itself.
    reused = tmp_path / "reused"
    reused.mkdir()
    for part in manifest["parts"]:
        shutil.copyfile(output / part["filename"], reused / part["filename"])
    shutil.copyfile(manifest_path, reused / "engine-payload.json")
    engine_payload.prepare_for_target(
        "linux-x86_64-cpu",
        reused,
        reuse=reused / "engine-payload.json",
        release_version="1.2.3-beta",
        commit=COMMIT,
    )
    assert (reused / names["engine_files"]).read_bytes() == (
        output / names["engine_files"]
    ).read_bytes()


def test_the_feed_names_each_engine_file_list_and_the_check_refuses_a_changed_one(
    tmp_path: Path,
) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac, _ = mac_feed(tmp_path)
    signatures = update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    feed = json.loads(feed_path.read_text())
    for key, entry in feed["platforms"].items():
        listed = entry["localsr"]["engine"]["files"]
        assert listed["name"].endswith(".engine-files.json"), key
    cpu = feed["platforms"]["linux-x86_64-cpu-native"]["localsr"]["engine"]["files"]
    path = downloads / "linux-x86_64-cpu" / cpu["name"]
    assert path.with_name(path.name + ".sig") in signatures
    assert verify_prepared.minisign_verify(
        TEST_KEY.public_key, cpu["signature"], [path.read_bytes()]
    )
    verify_feed(feed_path, [downloads, mac])

    # A list that names other files, even signed and described by the feed, is refused.
    document = json.loads(path.read_bytes())
    document["files"][0]["sha256"] = "0" * 64
    path.write_bytes(json.dumps(document).encode())
    fake_sign(path)
    cpu.update(
        size=path.stat().st_size,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        signature=path.with_name(path.name + ".sig").read_text(),
    )
    feed_path.write_text(json.dumps(feed))
    with pytest.raises(ValueError, match="file list"):
        verify_feed(feed_path, [downloads, mac])
    # A feed without the list is refused as well.
    del feed["platforms"]["linux-x86_64-cpu-native"]["localsr"]["engine"]["files"]
    feed_path.write_text(json.dumps(feed))
    with pytest.raises(ValueError, match="file list"):
        verify_feed(feed_path, [downloads, mac])


def _change(path: str, data: bytes | None) -> Callable[[Path], None]:
    def change(engine: Path) -> None:
        if data is None:
            (engine / path).unlink()
        else:
            (engine / path).write_bytes(data)

    return change


def _link(engine: Path) -> None:
    (engine / "lib" / "model.bin").unlink()
    (engine / "lib" / "model.bin").symlink_to("../localsr-worker")


def _make_read_only(engine: Path) -> None:
    # A read-only file differs in its mode on every system; Windows has no execute bits,
    # so chmod(0o755) changes nothing there.
    (engine / "localsr-worker").chmod(0o444)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_change("lib/model.bin", bytes(range(256)) * 7 + bytes(255) + b"x"), "not the engine"),
        (_change("lib/model.bin", None), "not the engine"),
        (_change("lib/extra.dylib", b"extra"), "not the engine"),
        (_link, "link or special file"),
        (_make_read_only, "other file modes"),
    ],
    ids=["changed", "missing", "extra", "link", "mode"],
)
def test_the_feed_check_refuses_a_mac_app_archive_whose_engine_is_not_the_listed_one(
    tmp_path: Path, change: Callable[[Path], None], message: str
) -> None:
    """The app would take the parts then, which works, but every Mac update would download
    the engine twice: the release must not ship that."""
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac, _ = mac_feed(tmp_path, change_app_engine=change)
    update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    with pytest.raises(ValueError, match=message):
        verify_feed(feed_path, [downloads, mac])


def test_the_feed_check_reads_the_mac_app_archives_engine_as_the_app_does(tmp_path: Path) -> None:
    engine = fake_engine(tmp_path / "engine", "localsr-worker")
    archive = tmp_path / "app.tar.gz"
    write_app_archive(archive, engine)
    assert [file[:3] for file in verify_prepared.app_archive_engine(archive)] == [
        (
            "lib/model.bin",
            2048,
            hashlib.sha256(bytes(range(256)) * 8).hexdigest(),
        ),
        ("localsr-worker", 6, hashlib.sha256(b"worker").hexdigest()),
    ]
    assert [file[3] for file in verify_prepared.app_archive_engine(archive)] == [
        (engine / "lib" / "model.bin").stat().st_mode & 0o777,
        (engine / "localsr-worker").stat().st_mode & 0o777,
    ]

    def written(add: Callable[[tarfile.TarFile], None]) -> Path:
        path = tmp_path / "other.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            tar.add(str(engine), arcname="LocalSR.app/Contents/Resources/engine")
            add(tar)
        return path

    def hard_link(tar: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("LocalSR.app/Contents/Resources/engine/lib/copy.bin")
        info.type = tarfile.LNKTYPE
        info.linkname = "LocalSR.app/Contents/MacOS/LocalSR"
        tar.addfile(info)

    def second_bundle(tar: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("Other.app/Contents/Resources/engine/x")
        tar.addfile(info, io.BytesIO(b""))

    def twice(tar: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("LocalSR.app/Contents/Resources/engine/LIB/MODEL.BIN")
        tar.addfile(info, io.BytesIO(b""))

    def climbing(tar: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("LocalSR.app/Contents/Resources/engine/../engine/x")
        tar.addfile(info, io.BytesIO(b""))

    def parent_dir_case_alias(tar: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("LocalSR.app/Contents/Resources/engine/LIB/other.bin")
        tar.addfile(info, io.BytesIO(b""))

    def unicode_nfd_alias(tar: tarfile.TarFile) -> None:
        nfc = tarfile.TarInfo("LocalSR.app/Contents/Resources/engine/lib/caf\u00e9.bin")
        tar.addfile(nfc, io.BytesIO(b"a"))
        nfd = tarfile.TarInfo("LocalSR.app/Contents/Resources/engine/lib/cafe\u0301.bin")
        tar.addfile(nfd, io.BytesIO(b"b"))

    for add, message in [
        (hard_link, "link or special file"),
        (second_bundle, "more than one bundle"),
        (twice, "twice"),
        (climbing, "unsafe path"),
        (parent_dir_case_alias, "conflicting directory spellings"),
        (unicode_nfd_alias, "twice"),
    ]:
        with pytest.raises(ValueError, match=message):
            verify_prepared.app_archive_engine(written(add))


def _app_archive_with(tmp_path: Path, add: Callable[[tarfile.TarFile], None]) -> Path:
    engine = fake_engine(tmp_path / "engine", "localsr-worker")
    path = tmp_path / "other.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        tar.add(str(engine), arcname="LocalSR.app/Contents/Resources/engine")
        add(tar)
    return path


def _typed_entry(kind: bytes) -> Callable[[tarfile.TarFile], None]:
    def add(tar: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("LocalSR.app/Contents/Resources/engine/lib/other.bin")
        info.type = kind
        info.size = 4
        tar.addfile(info, io.BytesIO(b"data"))

    return add


def _pax_sparse_entry(tar: tarfile.TarFile) -> None:
    """What bsdtar writes for a sparse file by default (`--read-sparse`): a regular entry
    under a made-up name, whose PAX header gives the real name and the sparse map. Python
    decodes it to the real file; the app (tar crate) reads it under the made-up name."""
    prefix = "LocalSR.app/Contents/Resources/engine"
    info = tarfile.TarInfo(f"{prefix}/GNUSparseFile.0/sparse.bin")
    info.pax_headers = {
        "GNU.sparse.major": "1",
        "GNU.sparse.minor": "0",
        "GNU.sparse.name": f"{prefix}/lib/sparse.bin",
        "GNU.sparse.realsize": "4",
    }
    body = b"1\n0\n4\n".ljust(512, b"\0") + b"data"
    info.size = len(body)
    tar.addfile(info, io.BytesIO(body))


@pytest.mark.parametrize(
    "add",
    [_typed_entry(tarfile.CONTTYPE), _typed_entry(tarfile.GNUTYPE_SPARSE), _pax_sparse_entry],
    ids=["contiguous", "gnu-sparse", "pax-sparse"],
)
def test_the_feed_check_refuses_sparse_and_contiguous_engine_entries_as_the_app_does(
    tmp_path: Path, add: Callable[[tarfile.TarFile], None]
) -> None:
    """The app reads only plain regular files; Python's tarfile also takes these, so the
    gate would pass an archive from which every Mac update then downloads the engine twice."""
    with pytest.raises(ValueError, match="sparse or contiguous"):
        verify_prepared.app_archive_engine(_app_archive_with(tmp_path, add))


def test_the_release_script_writes_the_app_archive_without_sparse_entries() -> None:
    """bsdtar reads sparse files as sparse by default and writes them under a made-up name."""
    script = (ROOT / "scripts" / "release_macos_beta.sh").read_text()
    archives = [line for line in script.splitlines() if '-czf "$UPDATE"' in line]
    assert archives and all("--no-read-sparse" in line for line in archives)


@pytest.mark.parametrize("tag", ["v0.3.0-beta", *load_script("upgrade_check").OLDER_RELEASES])
def test_older_updaters_accept_the_engine_file_list_in_the_feed(tag: str) -> None:
    """The feed's engine object names the file list (`files`), which older updaters do not
    know: every released updater must read the feed types without refusing unknown fields."""
    shown = subprocess.run(
        ["git", "show", f"{tag}:desktop/src-tauri/src/updates.rs"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if shown.returncode:
        pytest.skip(f"{tag} is not in this clone")
    for name in ("DownloadFile", "EngineUpdate", "ReleaseContract"):
        found = re.search(rf"((?:#\[[^\n]*\]\s*)*)pub struct {name}\b", shown.stdout)
        if found is None:
            assert name == "EngineUpdate" and tag == "v0.3.0-beta", (tag, name)
            continue
        assert "deny_unknown_fields" not in found.group(1), (tag, name)


def test_engine_payload_cli_names_the_payload_for_its_edition(tmp_path: Path) -> None:
    engine = fake_engine(tmp_path, "localsr-worker.exe")
    output = tmp_path / "out"
    output.mkdir()
    manifest = engine_payload.prepare_for_target(
        "windows-x86_64-directml",
        output,
        engine=engine,
        release_version="1.2.3-beta",
        commit=COMMIT,
    )
    assert manifest.name == "LocalSR-v1.2.3-beta-Windows-DirectML-x86_64.engine-payload.json"
    data = json.loads(manifest.read_text())
    assert data["schema_version"] == 2
    assert data["backend"] == "DIRECTML"
    assert data["version"] == "1.2.3-beta"
    assert data["os"] == "windows"
    assert data["arch"] == "x86_64"
    assert data["protocol_version"] == release_targets.protocol_version()
    assert data["engine_id"] == release_targets.engine_id(
        release_targets.target("windows-x86_64-directml"), COMMIT
    )
    assert [part["filename"] for part in data["parts"]] == [
        "LocalSR-v1.2.3-beta-Windows-DirectML-x86_64.engine.tar.gz.part-0001"
    ]
    assert not (output / "engine-payload.json").exists()


def test_engine_payload_cli_reuses_the_cuda_installer_payload_only_when_it_matches(
    tmp_path: Path,
) -> None:
    built = tmp_path / "built"
    prefix = "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.engine.tar.gz"
    cuda_id = release_targets.engine_id(release_targets.target("windows-x86_64-cuda"), COMMIT)
    source = engine_payload.prepare(
        fake_engine(tmp_path, "localsr-worker.exe"),
        built,
        prefix,
        version="1.2.3-beta",
        os_name="windows",
        arch="x86_64",
        engine_id=cuda_id,
    )
    output = tmp_path / "out"
    output.mkdir()
    for part in built.glob("*.part-*"):
        (output / part.name).write_bytes(part.read_bytes())
    manifest = engine_payload.prepare_for_target(
        "windows-x86_64-cuda", output, reuse=source, release_version="1.2.3-beta", commit=COMMIT
    )
    assert manifest.read_bytes() == source.read_bytes()
    with pytest.raises(ValueError, match="invalid CUDA engine payload manifest"):
        engine_payload.prepare_for_target(
            "windows-x86_64-cuda", output, reuse=source, release_version="9.9.9-beta", commit=COMMIT
        )
    next(output.glob("*.part-0001")).write_bytes(b"truncated")
    with pytest.raises(ValueError, match="does not match"):
        engine_payload.prepare_for_target(
            "windows-x86_64-cuda", output, reuse=source, release_version="1.2.3-beta", commit=COMMIT
        )


def test_engine_payload_backends_cover_every_edition() -> None:
    for target in release_targets.targets():
        backend = release_targets.update_files(target, "1-beta")["payload_backend"]
        assert backend in engine_payload.BACKENDS
    rust = (ROOT / "desktop/src-tauri/src/engine_payload.rs").read_text()
    for backend in engine_payload.BACKENDS:
        assert f'"{backend}"' in rust


def update_smoke(target_id: str, release_version: str) -> dict[str, object]:
    target = release_targets.target(target_id)
    return installed_smoke(release_version) | {
        "update": release_targets.expected_update_identity(target, COMMIT),
        "commit": COMMIT,
    }


def test_installed_smoke_must_carry_the_build_update_identity() -> None:
    report = update_smoke("linux-x86_64-cuda", "1-beta")
    smoke_installer.check_update_identity(report, "linux-x86_64-cuda", COMMIT)
    assert report["update"] == {
        "enabled": True,
        "target": "linux-x86_64-cuda-native",
        "backend": "cuda",
        "kind": "native",
        "engine_id": release_targets.engine_id(release_targets.target("linux-x86_64-cuda"), COMMIT),
    }
    for change in (
        {"enabled": False},
        {"target": "linux-x86_64-cpu-native"},
        {"engine_id": "linux-x86_64-cuda-ffffffffffff"},
    ):
        broken = report | {"update": report["update"] | change}
        with pytest.raises(RuntimeError, match="update identity"):
            smoke_installer.check_update_identity(broken, "linux-x86_64-cuda", COMMIT)
    with pytest.raises(RuntimeError, match="update identity"):
        smoke_installer.check_update_identity(
            installed_smoke("1-beta"), "linux-x86_64-cuda", COMMIT
        )


# The disposable signer the upgrade check uses too (scripts/disposable_signing.py).
SigningKey = load_script("disposable_signing").SigningKey


TEST_KEY = SigningKey(b"\x01" * 32, b"localsr1")
OTHER_KEY = SigningKey(b"\x02" * 32, b"localsr1")


def fake_sign(path: Path) -> None:
    """Stand-in for the Keychain signer: a disposable key, the same signature format."""
    TEST_KEY.sign_file(path)


def test_the_feed_check_verifies_signatures_as_the_app_does() -> None:
    # Real tauri signer output from the app's test fixtures.
    fixtures = ROOT / "desktop/src-tauri/tests/fixtures"
    single = json.loads((fixtures / "update-signature.json").read_text())
    data = single["data"].encode()
    assert verify_prepared.minisign_verify(single["public_key"], single["signature"], [data])
    assert not verify_prepared.minisign_verify(
        single["public_key"], single["signature"], [data + b"x"]
    )
    split = json.loads((fixtures / "update-parts.json").read_text())
    parts = [part["data"].encode() for part in split["parts"]]
    assert verify_prepared.minisign_verify(split["public_key"], split["whole"]["signature"], parts)
    assert not verify_prepared.minisign_verify(
        single["public_key"], split["whole"]["signature"], parts
    )
    # The test signer writes the same format.
    assert verify_prepared.minisign_verify(TEST_KEY.public_key, TEST_KEY.signature(data), [data])
    assert not verify_prepared.minisign_verify(
        TEST_KEY.public_key, OTHER_KEY.signature(data), [data]
    )


def platform_downloads(tmp_path: Path, release_version: str = "1.2.3-beta") -> Path:
    """What `gh run download` leaves for the Windows and Linux runs: one folder per edition."""
    downloads = tmp_path / "downloads"
    for target in release_targets.feed_targets():
        if target["platform"] == "macos":
            continue
        directory = downloads / target["id"]
        directory.mkdir(parents=True)
        files = release_targets.update_files(target, release_version)
        name = files["package"]
        data = f"package {target['id']} ".encode() * 64
        if target["id"] in {"linux-x86_64-cuda", "linux-x86_64-rocm"}:
            # Larger than GitHub's limit in reality: CI keeps only 1,900 MiB parts.
            for index, start in enumerate(range(0, len(data), 1000), start=1):
                (directory / f"{name}.part-{index:04d}").write_bytes(data[start : start + 1000])
        else:
            (directory / name).write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        (directory / f"{name}.sha256").write_text(f"{digest}  {name}\n")
        engine = fake_engine(tmp_path / target["id"], files["worker"])
        manifest = engine_payload.prepare_for_target(
            target["id"],
            directory,
            engine=engine,
            release_version=release_version,
            commit=COMMIT,
        )
        smoke = update_smoke(target["id"], release_version)
        if target.get("external_engine"):
            # The Windows CUDA smoke test installs from this manifest and records it.
            smoke["engine_payload_sha256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
        (directory / f"{name}.smoke.json").write_text(json.dumps(smoke))
    return downloads


def write_app_archive(archive: Path, engine: Path) -> None:
    """The Mac app archive as release_macos_beta.sh writes it: the bundle, its host and the
    engine it was built with in Contents/Resources/engine."""
    with tarfile.open(archive, "w:gz") as tar:
        app = tar.gettarinfo(str(engine), arcname="LocalSR.app")
        tar.addfile(app)
        for folder in ("Contents", "Contents/MacOS", "Contents/Resources"):
            tar.addfile(tar.gettarinfo(str(engine), arcname=f"LocalSR.app/{folder}"))
        host = tarfile.TarInfo("LocalSR.app/Contents/MacOS/LocalSR")
        host.size = 4
        host.mode = 0o755
        tar.addfile(host, io.BytesIO(b"host"))
        plist = tarfile.TarInfo("LocalSR.app/Contents/Info.plist")
        plist_bytes = b"<plist/>"
        plist.size = len(plist_bytes)
        plist.mode = 0o644
        tar.addfile(plist, io.BytesIO(plist_bytes))
        tar.add(str(engine), arcname="LocalSR.app/Contents/Resources/engine")


def mac_feed(
    tmp_path: Path,
    release_version: str = "1.2.3-beta",
    change_app_engine: Callable[[Path], None] | None = None,
) -> tuple[Path, dict]:
    """The files and the feed release_macos_beta.sh writes, with its signed statement. With
    `change_app_engine`, the app archive holds a changed copy of the engine package's engine."""
    mac = tmp_path / "mac"
    mac.mkdir()
    base = f"https://github.com/HerRei/local-upscale/releases/download/v{release_version}"
    stem = f"LocalSR-v{release_version}-macOS-arm64"
    archive = mac / f"{stem}.app.tar.gz"
    engine = fake_engine(tmp_path / "mac-engine", "localsr-worker")
    app_engine = engine
    if change_app_engine:
        app_engine = tmp_path / "mac-app-engine"
        shutil.copytree(engine, app_engine, symlinks=True)
        change_app_engine(app_engine)
    write_app_archive(archive, app_engine)
    identity = release_targets.engine_id(release_targets.target("macos-arm64-mps"), COMMIT)
    written = engine_payload.prepare(
        engine,
        mac,
        f"{stem}.engine.tar.gz",
        backend="MPS",
        worker="localsr-worker",
        version=release_version,
        os_name="macos",
        arch="aarch64",
        engine_id=identity,
    )
    manifest = written.rename(mac / f"{stem}.engine-payload.json")
    listed = (mac / "engine-files.json").rename(mac / f"{stem}.engine-files.json")
    update = mac / f"{stem}.engine-update.json"
    update.write_bytes(engine_payload.legacy_update_manifest(json.loads(manifest.read_bytes())))
    for path in mac.iterdir():
        fake_sign(path)

    def file(path: Path) -> dict:
        return {
            "name": path.name,
            "url": f"{base}/{path.name}",
            "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "signature": path.with_name(path.name + ".sig").read_text(),
        }

    payload = json.loads(manifest.read_text())
    feed = {
        "version": release_version,
        "pub_date": "2026-11-09T12:00:00Z",
        "notes": "Notes.",
        "platforms": {
            "darwin-aarch64-mps-native": {
                "url": f"{base}/{archive.name}",
                "signature": archive.with_name(archive.name + ".sig").read_text(),
                "localsr": {
                    "channel": "beta",
                    "backend": "mps",
                    "kind": "native",
                    "protocol": 1,
                    "engine_id": identity,
                    "size": archive.stat().st_size,
                    "unpacked_size": 10 * archive.stat().st_size,
                    "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                    "engine": {
                        "id": identity,
                        "manifest": file(update),
                        "parts": [file(mac / part["filename"]) for part in payload["parts"]],
                        "files": file(listed),
                    },
                },
            }
        },
    }
    feed_path = tmp_path / "beta.json"
    feed_path.write_text(json.dumps(feed, indent=2) + "\n")
    assert update_signing.add_statements(feed_path, sign=fake_sign) == ["darwin-aarch64-mps-native"]
    assert update_signing.add_statements(feed_path, sign=fake_sign) == []
    return mac, json.loads(feed_path.read_text())


def _valid_previous_engine_files(folder: Path) -> Path:
    releases = ", ".join(r.removeprefix("v") for r in load_script("upgrade_check").OLDER_RELEASES)
    path = folder / "previous-engine-files.txt"
    path.write_text(
        f"# earlier releases\n# Releases: {releases}\nlocalsr-engine-id.txt\n",
        encoding="utf-8",
    )
    return path


def verify_feed(feed_path: Path, folders: list[Path], **options) -> None:
    if "previous_engine_files" not in options:
        options["previous_engine_files"] = _valid_previous_engine_files(feed_path.parent)
    verify_prepared.verify_feed(
        feed_path,
        COMMIT,
        files=folders,
        release_version="1.2.3-beta",
        public_key=TEST_KEY.public_key,
        **options,
    )


def test_platform_tool_signs_ci_artifacts_and_adds_their_feed_entries(tmp_path: Path) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac, original = mac_feed(tmp_path)
    signed: dict[str, str] = {}

    def recording(path: Path) -> None:
        # Only private copies are signed, never the downloaded files themselves.
        assert downloads not in path.parents
        signed[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        fake_sign(path)

    signatures = update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=recording
    )
    feed = json.loads(feed_path.read_text())
    # The .deb has no entry of its own: apt installs its updates. macOS Intel (Tier B Labs)
    # is merged separately by its Mac release step, not by Windows/Linux add_platforms.
    assert set(feed["platforms"]) == set(UPDATE_TARGETS.values()) - {
        "linux-x86_64-cpu-deb",
        "darwin-x86_64-cpu-native",
    }
    # The macOS entry and the release text are left exactly as the Mac build wrote them.
    assert (
        feed["platforms"]["darwin-aarch64-mps-native"]
        == (original["platforms"]["darwin-aarch64-mps-native"])
    )
    assert {key: feed[key] for key in ("version", "pub_date", "notes")} == {
        key: original[key] for key in ("version", "pub_date", "notes")
    }
    base = "https://github.com/HerRei/local-upscale/releases/download/v1.2.3-beta"
    cpu = feed["platforms"]["windows-x86_64-cpu-native"]
    package = downloads / "windows-x86_64-cpu" / "LocalSR-v1.2.3-beta-Windows-CPU-x86_64.exe"
    assert cpu["url"] == f"{base}/{package.name}"
    assert cpu["signature"] == package.with_name(package.name + ".sig").read_text()
    contract = cpu["localsr"]
    assert contract["backend"] == "cpu" and contract["kind"] == "native"
    assert (
        contract["engine_id"]
        == contract["engine"]["id"]
        == release_targets.engine_id(release_targets.target("windows-x86_64-cpu"), COMMIT)
    )
    assert contract["size"] == package.stat().st_size
    assert contract["sha256"] == hashlib.sha256(package.read_bytes()).hexdigest()
    assert "parts" not in contract
    manifest = contract["engine"]["manifest"]
    # The feed names the update form, which every updater since 0.4.0 reads.
    assert manifest["name"] == "LocalSR-v1.2.3-beta-Windows-CPU-x86_64.engine-update.json"
    engine = json.loads((package.parent / manifest["name"]).read_text())
    assert engine["schema_version"] == 1 and "arch" not in engine
    # A bundled engine is installed twice: in the package and as the versioned engine.
    assert contract["unpacked_size"] == contract["size"] + 2 * engine["unpacked_bytes"]
    statement = json.loads(base64.b64decode(contract["statement"]))
    assert statement == {
        "schema_version": 1,
        "version": "1.2.3-beta",
        "channel": "beta",
        "target": "windows-x86_64-cpu-native",
        "backend": "cpu",
        "kind": "native",
        "protocol": 1,
        "engine_id": release_targets.engine_id(
            release_targets.target("windows-x86_64-cpu"), COMMIT
        ),
        "unpacked_size": contract["unpacked_size"],
        "sha256": contract["sha256"],
        "engine_manifest_sha256": manifest["sha256"],
    }

    rocm = feed["platforms"]["linux-x86_64-rocm-native"]["localsr"]
    names = [part["name"] for part in rocm["parts"]]
    assert names[0].endswith(".AppImage.part-0001") and len(names) > 1
    assert feed["platforms"]["linux-x86_64-rocm-native"]["url"] == f"{base}/{names[0]}"
    assert sum(part["size"] for part in rocm["parts"]) == rocm["size"]
    directory = downloads / "linux-x86_64-rocm"
    whole = b"".join((directory / name).read_bytes() for name in names)
    assert rocm["sha256"] == hashlib.sha256(whole).hexdigest()
    # The whole AppImage was put together only to sign it; GitHub cannot host it.
    assert not (directory / "LocalSR-v1.2.3-beta-Linux-ROCm-x86_64.AppImage").exists()
    assert not [path for path in directory.iterdir() if path.name.startswith(".")]
    assert (directory / "LocalSR-v1.2.3-beta-Linux-ROCm-x86_64.AppImage.sig").is_file()
    assert all(path.is_file() and path.suffix == ".sig" for path in signatures)
    # Every signed copy had exactly the bytes the feed describes.
    for entry in feed["platforms"].values():
        contract = entry["localsr"]
        for item in [*contract.get("parts", []), contract["engine"]["manifest"]]:
            if item["name"] in signed:
                assert signed[item["name"]] == item["sha256"]
    verify_feed(feed_path, [downloads, mac])


@pytest.mark.parametrize("failure", ["checksum", "identity", "engine", "missing"])
def test_platform_tool_refuses_artifacts_it_cannot_vouch_for(tmp_path: Path, failure: str) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    _, original = mac_feed(tmp_path)
    directory = downloads / "linux-x86_64-cpu"
    name = "LocalSR-v1.2.3-beta-Linux-CPU-x86_64.AppImage"
    match = {
        "checksum": "checksum",
        "identity": "update identity",
        "engine": "engine payload",
        "missing": "linux-x86_64-cpu",
    }[failure]
    if failure == "checksum":
        (directory / name).write_bytes(b"substituted")
    elif failure == "identity":
        smoke = json.loads((directory / f"{name}.smoke.json").read_text())
        smoke["update"]["engine_id"] = "linux-x86_64-cpu-ffffffffffff"
        (directory / f"{name}.smoke.json").write_text(json.dumps(smoke))
    elif failure == "engine":
        next(directory.glob("*.engine.tar.gz.part-0001")).write_bytes(b"corrupt")
    else:
        shutil.rmtree(directory)
    with pytest.raises(ValueError, match=match):
        update_signing.add_platforms(
            downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
        )
    assert json.loads(feed_path.read_text()) == original


# A payload that cannot be installed or differs from the tested package stops signing.
@pytest.mark.parametrize(
    "failure",
    [
        "absolute",
        "traversal",
        "link",
        "no-files",
        "not-an-archive",
        "tested-engine",
        "missing-smoke",
        "null-smoke",
    ],
)
def test_platform_tool_signs_nothing_for_a_payload_it_cannot_vouch_for(
    tmp_path: Path, failure: str
) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    _, original = mac_feed(tmp_path)
    target = (
        "windows-x86_64-cuda"
        if failure in {"tested-engine", "missing-smoke", "null-smoke"}
        else "linux-x86_64-rocm"
    )
    directory = downloads / target
    manifest_path = next(directory.glob("*.engine-payload.json"))
    manifest = json.loads(manifest_path.read_text())
    part = directory / manifest["parts"][0]["filename"]
    outside = tmp_path / "outside" / part.name
    outside.parent.mkdir()
    if failure == "absolute":
        shutil.copyfile(part, outside)
        manifest["parts"][0]["filename"] = str(outside)
    elif failure == "traversal":
        shutil.copyfile(part, outside)
        manifest["parts"][0]["filename"] = f"{part.name}/../../../outside/{part.name}"
    elif failure == "link":
        part.rename(outside)
        part.symlink_to(outside)
    elif failure == "no-files":
        manifest["file_count"] = 0
    elif failure == "not-an-archive":
        part.write_bytes(b"not an engine archive" * 8)
        manifest["parts"][0].update(
            size=part.stat().st_size, sha256=hashlib.sha256(part.read_bytes()).hexdigest()
        )
    else:
        smoke_path = next(directory.glob("*.smoke.json"))
        smoke = json.loads(smoke_path.read_text())
        if failure == "missing-smoke":
            del smoke["engine_payload_sha256"]
        else:
            smoke["engine_payload_sha256"] = None if failure == "null-smoke" else "f" * 64
        smoke_path.write_text(json.dumps(smoke))
    manifest_path.write_text(json.dumps(manifest))
    signed: list[Path] = []
    with pytest.raises(ValueError):
        update_signing.add_platforms(
            downloads,
            feed_path,
            COMMIT,
            release_version="1.2.3-beta",
            sign=lambda path: (signed.append(path), fake_sign(path)),
        )
    assert signed == []
    assert json.loads(feed_path.read_text()) == original


@pytest.mark.parametrize("failure", ["traversal", "no-files", "not-an-archive"])
def test_engine_payload_reuse_refuses_what_the_installer_would_refuse(
    tmp_path: Path, failure: str
) -> None:
    built = tmp_path / "built"
    prefix = "LocalSR-v1.2.3-beta-Windows-CUDA-x86_64.engine.tar.gz"
    source = engine_payload.prepare(fake_engine(tmp_path, "localsr-worker.exe"), built, prefix)
    output = tmp_path / "out"
    output.mkdir()
    for part in built.glob("*.part-*"):
        (output / part.name).write_bytes(part.read_bytes())
    manifest = json.loads(source.read_text())
    if failure == "traversal":
        (tmp_path / "elsewhere").mkdir()
        shutil.copyfile(next(built.glob("*.part-*")), tmp_path / "elsewhere/x")
        manifest["parts"][0]["filename"] = f"{prefix}.part-0001/../../elsewhere/x"
    elif failure == "no-files":
        manifest["file_count"] = 0
    else:
        part = next(output.glob("*.part-*"))
        part.write_bytes(b"plain bytes")
        manifest["parts"][0].update(size=11, sha256=hashlib.sha256(b"plain bytes").hexdigest())
    source.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        engine_payload.prepare_for_target(
            "windows-x86_64-cuda", output, reuse=source, release_version="1.2.3-beta"
        )


# Files that change during signing are never signed as checked.
def test_platform_tool_signs_only_copies_of_what_it_checked(tmp_path: Path) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    _, original = mac_feed(tmp_path)
    later = downloads / "linux-x86_64-cpu" / "LocalSR-v1.2.3-beta-Linux-CPU-x86_64.AppImage"
    signed: list[Path] = []

    def swapping(path: Path) -> None:
        signed.append(path)
        if len(signed) == 1:
            later.write_bytes(b"replaced while the first file was being signed")
        fake_sign(path)

    with pytest.raises(ValueError, match="changed after it was checked"):
        update_signing.add_platforms(
            downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=swapping
        )
    assert later.name not in [path.name for path in signed]
    assert all(downloads not in path.parents for path in signed)
    assert json.loads(feed_path.read_text()) == original


def test_platform_tool_needs_the_mac_feed_of_the_same_release(tmp_path: Path) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    with pytest.raises(ValueError, match="release_macos_beta.sh"):
        update_signing.add_platforms(
            downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
        )
    mac_feed(tmp_path, "1.2.2-beta")
    with pytest.raises(ValueError, match="version"):
        update_signing.add_platforms(
            downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
        )


def feed_with_every_target(tmp_path: Path) -> tuple[Path, list[Path]]:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac, _ = mac_feed(tmp_path)
    update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    return feed_path, [downloads, mac]


@pytest.mark.parametrize(
    "failure",
    [
        "missing-target",
        "unknown-target",
        "backend",
        "engine-id",
        "no-engine",
        "part-sum",
        "oversized-file",
        "http",
        "unsigned",
        "statement",
        "unsigned-statement",
        "other-key",
        "other-bytes",
    ],
)
def test_feed_contract_enforces_every_edition(tmp_path: Path, failure: str) -> None:
    feed_path, folders = feed_with_every_target(tmp_path)
    feed = json.loads(feed_path.read_text())
    platforms = feed["platforms"]
    cpu = platforms["windows-x86_64-cpu-native"]
    rocm = platforms["linux-x86_64-rocm-native"]
    package = folders[0] / "windows-x86_64-cpu" / "LocalSR-v1.2.3-beta-Windows-CPU-x86_64.exe"
    if failure == "missing-target":
        del platforms["linux-x86_64-cuda-native"]
    elif failure == "unknown-target":
        platforms["windows-aarch64-qnn-native"] = cpu
    elif failure == "backend":
        cpu["localsr"]["backend"] = "cuda"
    elif failure == "engine-id":
        cpu["localsr"]["engine_id"] = cpu["localsr"]["engine"]["id"] = "windows-x86_64-cpu-old"
    elif failure == "no-engine":
        del cpu["localsr"]["engine"]
    elif failure == "part-sum":
        rocm["localsr"]["parts"][0]["size"] += 1
    elif failure == "oversized-file":
        cpu["localsr"]["size"] = cpu["localsr"]["unpacked_size"] = 3 * 1024**3
    elif failure == "http":
        cpu["url"] = cpu["url"].replace("https://", "http://")
    elif failure == "unsigned":
        cpu["signature"] = ""
    elif failure == "statement":
        # A relabelled package: well-formed, but not what the signed statement says.
        cpu["localsr"]["sha256"] = "f" * 64
    elif failure == "unsigned-statement":
        cpu["localsr"]["statement_signature"] = OTHER_KEY.signature(
            base64.b64decode(cpu["localsr"]["statement"])
        )
    elif failure == "other-key":
        cpu["signature"] = OTHER_KEY.signature(package.read_bytes(), package.name)
    else:
        package.write_bytes(b"other bytes of the same length".ljust(package.stat().st_size))
    match = {
        "missing-target": "missing",
        "unknown-target": "unknown",
        "backend": "cpu native build",
        "engine-id": "engine "
        + release_targets.engine_id(release_targets.target("windows-x86_64-cpu"), COMMIT),
        "no-engine": "no engine package",
        "part-sum": "add up",
        "oversized-file": "2 GiB",
        "http": "HTTPS",
        "unsigned": "signature",
        "statement": "statement does not match",
        "unsigned-statement": "signed release statement from the updater key",
        "other-key": "no valid signature from the updater key",
        "other-bytes": "does not match its feed entry",
    }[failure]
    feed_path.write_text(json.dumps(feed))
    with pytest.raises(ValueError, match=match):
        verify_feed(feed_path, folders)


def test_feed_contract_cli(tmp_path: Path) -> None:
    feed_path, folders = feed_with_every_target(tmp_path)
    key = tmp_path / "test.pub"
    key.write_text(TEST_KEY.public_key + "\n")
    prev_list = _valid_previous_engine_files(tmp_path)
    command = [
        sys.executable,
        str(ROOT / "scripts/verify_prepared_release.py"),
        "--feed",
        str(feed_path),
        "--commit",
        COMMIT,
        "--public-key",
        str(key),
        "--previous-engine-files",
        str(prev_list),
        *[argument for folder in folders for argument in ("--files", str(folder))],
        "--version",
        "1.2.3-beta",
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert (
        f"{len(release_targets.feed_targets())} update targets and their signatures"
        in result.stdout
    )
    for changed in (command[:-1] + ["1.2.4-beta"], command[:4] + command[-2:]):
        result = subprocess.run(changed, capture_output=True, text=True, check=False)
        assert result.returncode != 0
    # CLI must also fail when previous-engine-files.txt misses the last published release.
    stale_list = tmp_path / "stale-previous-engine-files.txt"
    stale_list.write_text("# earlier\n# Releases: 0.6.4-beta\nlocalsr-engine-id.txt\n")
    stale_cmd = [str(stale_list) if arg == str(prev_list) else arg for arg in command]
    stale_result = subprocess.run(stale_cmd, capture_output=True, text=True, check=False)
    assert stale_result.returncode != 0
    assert "stale-previous-engine-files.txt" in stale_result.stderr


@pytest.mark.parametrize("failure", ["duplicate", "case-collision", "crc", "trailer"])
def test_round2_signer_rejects_uninstallable_archives(tmp_path: Path, failure: str) -> None:
    import gzip
    import io
    import tarfile

    tar = io.BytesIO()
    names = [
        "localsr-worker",
        "LOCALSR-WORKER" if failure == "case-collision" else "localsr-worker",
    ]
    if failure in {"crc", "trailer"}:
        names = names[:1]
    with tarfile.open(fileobj=tar, mode="w") as archive:
        for name in names:
            info = tarfile.TarInfo(name)
            info.size = 3
            archive.addfile(info, io.BytesIO(b"abc"))
    data = gzip.compress(tar.getvalue(), mtime=0)
    if failure == "crc":
        data = data[:-8] + bytes([data[-8] ^ 1]) + data[-7:]
    elif failure == "trailer":
        data = data[:-8]
    name = "engine.part-0001"
    (tmp_path / name).write_bytes(data)
    manifest = {
        "schema_version": 2,
        "format": "tar.gz.parts",
        "backend": "CPU",
        "version": "1.2.3-beta",
        "os": "linux",
        "arch": "x86_64",
        "protocol_version": 1,
        "engine_id": "linux-x86_64-cpu-test",
        "file_count": len(names),
        "unpacked_bytes": 3 * len(names),
        "parts": [
            {"filename": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        ],
    }
    with pytest.raises(ValueError):
        engine_payload.inspect_payload(manifest, tmp_path, "engine", "CPU", "localsr-worker")


def test_round2_identity_key_cannot_forge_minisign() -> None:
    identity = b"\x01" + b"\x00" * 31
    raw = identity + b"\x00" * 32
    public = base64.b64encode(
        b"untrusted comment: weak key\n" + base64.b64encode(b"Edlocalsr1" + identity)
    ).decode()
    signature = base64.b64encode(
        b"untrusted comment: signature\n"
        + base64.b64encode(b"EDlocalsr1" + raw)
        + b"\ntrusted comment: forged\n"
        + base64.b64encode(raw)
    ).decode()
    for data in [b"arbitrary", b"another message"]:
        assert not verify_prepared.minisign_verify(public, signature, [data])


def test_round2_statement_authenticates_install_space() -> None:
    contract = {
        "channel": "beta",
        "backend": "cpu",
        "kind": "native",
        "protocol": 1,
        "engine_id": "engine",
        "sha256": "a" * 64,
        "unpacked_size": 1234,
    }
    statement = json.loads(update_signing.release_statement("1.2.3", "target", contract))
    assert statement["unpacked_size"] == 1234


def _statement_v2(entry: dict) -> dict:
    return json.loads(base64.b64decode(entry["localsr"]["statement_v2"]))


def test_statement_v2_signs_the_sizes_and_the_part_lists_and_v1_stays_for_old_clients(
    tmp_path: Path,
) -> None:
    feed_path, _ = feed_with_every_target(tmp_path)
    feed = json.loads(feed_path.read_text())
    rocm = feed["platforms"]["linux-x86_64-rocm-native"]
    contract = rocm["localsr"]
    listed = lambda files: [  # noqa: E731
        {"name": f["name"], "size": f["size"], "sha256": f["sha256"]} for f in files
    ]
    statement = _statement_v2(rocm)
    assert statement == {
        "schema_version": 2,
        "version": "1.2.3-beta",
        "channel": "beta",
        "target": "linux-x86_64-rocm-native",
        "backend": "rocm",
        "kind": "native",
        "protocol": 1,
        "engine_id": contract["engine_id"],
        "size": contract["size"],
        "unpacked_size": contract["unpacked_size"],
        "sha256": contract["sha256"],
        "parts": listed(contract["parts"]),
        "engine_manifest": listed([contract["engine"]["manifest"]])[0],
        "engine_parts": listed(contract["engine"]["parts"]),
    }
    assert len(statement["parts"]) > 1 and statement["engine_parts"]
    assert verify_prepared.minisign_verify(
        TEST_KEY.public_key,
        contract["statement_v2_signature"],
        [base64.b64decode(contract["statement_v2"])],
    )
    # Clients before the format change read the version 1 statement, which is unchanged.
    old = json.loads(base64.b64decode(contract["statement"]))
    assert old["schema_version"] == 1 and set(old) == {
        "schema_version",
        "version",
        "channel",
        "target",
        "backend",
        "kind",
        "protocol",
        "engine_id",
        "unpacked_size",
        "sha256",
        "engine_manifest_sha256",
    }
    # An entry without an application part list signs an empty one.
    cpu = feed["platforms"]["windows-x86_64-cpu-native"]
    assert _statement_v2(cpu)["parts"] == []


@pytest.mark.parametrize(
    "tamper",
    [
        "size",
        "part-name",
        "part-size",
        "part-digest",
        "part-added",
        "part-removed",
        "engine-manifest-name",
        "engine-manifest-size",
        "engine-part-name",
        "engine-part-size",
        "engine-part-digest",
        "engine-part-added",
        "engine-part-removed",
    ],
)
def test_the_feed_check_refuses_any_change_to_a_signed_size_or_part(
    tmp_path: Path, tamper: str
) -> None:
    feed_path, _ = feed_with_every_target(tmp_path)
    contract = json.loads(feed_path.read_text())["platforms"]["linux-x86_64-rocm-native"]["localsr"]
    verify_prepared._statement(
        "linux-x86_64-rocm-native", contract, "1.2.3-beta", "beta", TEST_KEY.public_key
    )
    engine = contract["engine"]
    if tamper == "size":
        contract["size"] += 1
    elif tamper == "part-name":
        contract["parts"][0]["name"] += "x"
    elif tamper == "part-size":
        contract["parts"][0]["size"] += 1
    elif tamper == "part-digest":
        contract["parts"][0]["sha256"] = "0" * 64
    elif tamper == "part-added":
        contract["parts"].append(dict(contract["parts"][-1]))
    elif tamper == "part-removed":
        contract["parts"].pop()
    elif tamper == "engine-manifest-name":
        engine["manifest"]["name"] += "x"
    elif tamper == "engine-manifest-size":
        engine["manifest"]["size"] += 1
    elif tamper == "engine-part-name":
        engine["parts"][0]["name"] += "x"
    elif tamper == "engine-part-size":
        engine["parts"][0]["size"] += 1
    elif tamper == "engine-part-digest":
        engine["parts"][0]["sha256"] = "0" * 64
    elif tamper == "engine-part-added":
        engine["parts"].append(dict(engine["parts"][-1]))
    else:
        engine["parts"].pop()
    with pytest.raises(ValueError, match="statement does not match"):
        verify_prepared._statement(
            "linux-x86_64-rocm-native", contract, "1.2.3-beta", "beta", TEST_KEY.public_key
        )


@pytest.mark.parametrize("field", ["statement_v2", "statement_v2_signature"])
def test_a_feed_without_the_version_2_statement_is_refused(tmp_path: Path, field: str) -> None:
    feed_path, folders = feed_with_every_target(tmp_path)
    feed = json.loads(feed_path.read_text())
    del feed["platforms"]["windows-x86_64-cpu-native"]["localsr"][field]
    feed_path.write_text(json.dumps(feed))
    with pytest.raises(ValueError, match="signed release statement"):
        verify_feed(feed_path, folders)


def test_add_statements_signs_both_formats_and_fills_in_what_an_older_feed_lacks(
    tmp_path: Path,
) -> None:
    _, feed = mac_feed(tmp_path)
    path = tmp_path / "old.json"
    contract = feed["platforms"]["darwin-aarch64-mps-native"]["localsr"]
    version_1 = (contract["statement"], contract["statement_signature"])
    contract.pop("statement_v2")
    contract.pop("statement_v2_signature")
    path.write_text(json.dumps(feed))
    assert update_signing.add_statements(path, sign=fake_sign) == ["darwin-aarch64-mps-native"]
    again = json.loads(path.read_text())["platforms"]["darwin-aarch64-mps-native"]["localsr"]
    assert (again["statement"], again["statement_signature"]) == version_1
    assert _statement_v2({"localsr": again})["schema_version"] == 2
    verify_prepared._statement(
        "darwin-aarch64-mps-native", again, "1.2.3-beta", "beta", TEST_KEY.public_key
    )
    # An entry with a statement but no signature for it is signed again, not skipped.
    for field in ("statement_signature", "statement_v2_signature"):
        entry = json.loads(path.read_text())
        entry["platforms"]["darwin-aarch64-mps-native"]["localsr"][field] = ""
        path.write_text(json.dumps(entry))
        assert update_signing.add_statements(path, sign=fake_sign) == ["darwin-aarch64-mps-native"]


# The updater's own tests (desktop/src-tauri/src/updates.rs) verify statements signed here,
# with the disposable key, so both implementations must agree on every byte.
RUST_FIXTURE = ROOT / "desktop/src-tauri/tests/fixtures/update-release.json"


def rust_fixture_statements(
    fixture: dict,
    *,
    target_key: str = "linux-x86_64-rocm-native",
    backend: str = "rocm",
    engine_id: str = "linux-x86_64-rocm-0123456789ab",
) -> dict:
    def file(name: str, size: int, digest: str) -> dict:
        return {"name": name, "url": f"https://example.test/{name}", "size": size, "sha256": digest}

    manifest = fixture["engine"]["manifest"].encode()
    engine = {
        "id": engine_id,
        "manifest": file(
            "engine-payload.json", len(manifest), hashlib.sha256(manifest).hexdigest()
        ),
        "parts": [
            file(
                part["name"],
                len(base64.b64decode(part["data"])),
                part["sha256"],
            )
            for part in fixture["engine"]["parts"]
        ],
    }
    contract = {
        "channel": "beta",
        "backend": backend,
        "kind": "native",
        "protocol": 1,
        "engine_id": engine["id"],
        "size": len(fixture["package"]["data"].encode()),
        "unpacked_size": 1024,
        "sha256": fixture["package"]["sha256"],
        "engine": engine,
    }
    split = {**contract, "parts": [dict(part) for part in fixture["split"]["parts"]]}
    out = {}
    for name, entry in (("single", contract), ("split", split)):
        data = update_signing.release_statement_v2("0.3.7-beta", target_key, entry)
        out[name] = (
            base64.b64encode(data).decode(),
            TEST_KEY.signature(data, f"{target_key}.statement-v2.json"),
        )
    # Signed by the right key but not format 2: the client must refuse them on their content.
    version_2 = json.loads(update_signing.release_statement_v2("0.3.7-beta", target_key, contract))
    for name, data in (
        ("format_1", update_signing.release_statement("0.3.7-beta", target_key, contract)),
        ("extra_field", update_signing._statement_bytes({**version_2, "extra": 1})),
        (
            "missing_parts",
            update_signing._statement_bytes({k: v for k, v in version_2.items() if k != "parts"}),
        ),
    ):
        out[name] = (base64.b64encode(data).decode(), TEST_KEY.signature(data, f"{name}.json"))
    return out


def test_the_updater_fixture_holds_the_statements_this_signer_writes() -> None:
    for path, target_key, backend, engine_id in (
        (
            RUST_FIXTURE,
            "linux-x86_64-rocm-native",
            "rocm",
            "linux-x86_64-rocm-0123456789ab",
        ),
        (
            ROOT / "desktop/src-tauri/tests/fixtures/update-release-windows.json",
            "windows-x86_64-cuda-native",
            "cuda",
            "windows-x86_64-cuda-0123456789ab",
        ),
    ):
        fixture = json.loads(path.read_text())
        assert fixture["public_key"] == TEST_KEY.public_key
        signed = rust_fixture_statements(
            fixture, target_key=target_key, backend=backend, engine_id=engine_id
        )
        assert (fixture["statement_v2"], fixture["statement_v2_signature"]) == signed["single"]
        assert (
            fixture["split"]["statement_v2"],
            fixture["split"]["statement_v2_signature"],
        ) == signed["split"]
        for name in ("format_1", "extra_field", "missing_parts"):
            assert (
                fixture["rejected"][name]["statement"],
                fixture["rejected"][name]["signature"],
            ) == signed[name]
        assert verify_prepared.minisign_verify(
            fixture["public_key"],
            fixture["statement_v2_signature"],
            [base64.b64decode(fixture["statement_v2"])],
        )
    for name in ("engine-schema2.json", "engine-schema2-windows.json"):
        schema2_fixture = json.loads((ROOT / "desktop/src-tauri/tests/fixtures" / name).read_text())
        assert schema2_fixture["public_key"] == TEST_KEY.public_key
        for case, entry in schema2_fixture["cases"].items():
            manifest = entry["manifest"].encode()
            assert verify_prepared.minisign_verify(
                TEST_KEY.public_key, entry["manifest_signature"], [manifest]
            ), (name, case)


def test_release_tools_reject_schema_1_or_mismatched_schema_2_engine_manifests(
    tmp_path: Path,
) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac, _ = mac_feed(tmp_path)
    update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    target = release_targets.target("linux-x86_64-rocm")
    files = release_targets.update_files(target, "1.2.3-beta")
    manifest_path = downloads / "linux-x86_64-rocm" / files["engine_manifest"]
    manifest = json.loads(manifest_path.read_text())

    # verify_prepared_release refuses a manifest with mismatched schema 2 fields.
    bad = manifest | {"os": "windows"}
    manifest_path.write_text(json.dumps(bad))
    with pytest.raises(ValueError, match="schema 2 metadata"):
        verify_feed(feed_path, [downloads, mac])

    # beta_update_signing refuses a schema 1 engine manifest.
    schema1 = {
        k: v
        for k, v in manifest.items()
        if k not in {"version", "os", "arch", "protocol_version", "engine_id"}
    } | {"schema_version": 1}
    manifest_path.write_text(json.dumps(schema1))
    with pytest.raises(ValueError, match="invalid ROCM engine payload manifest"):
        update_signing.add_platforms(
            downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
        )


@pytest.mark.parametrize("target_id", ["linux-x86_64-cpu", "macos-arm64-mps"])
def test_engine_identity_survives_app_releases_but_tracks_engine_inputs(
    tmp_path: Path, target_id: str
) -> None:
    target = release_targets.target(target_id)
    for directory in ["src/localsr", "packaging", "scripts", "requirements/locks"]:
        shutil.copytree(ROOT / directory, tmp_path / directory, dirs_exist_ok=True)
    shutil.copyfile(
        ROOT / "requirements/build-tools.txt", tmp_path / "requirements/build-tools.txt"
    )
    shutil.copyfile(ROOT / "uv.lock", tmp_path / "uv.lock")
    shutil.copyfile(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    before = release_targets.engine_id(target, COMMIT, root=tmp_path)
    (tmp_path / "desktop").mkdir()
    (tmp_path / "desktop/app.ts").write_text("app changed")
    init = tmp_path / "src/localsr/__init__.py"
    init.write_text(init.read_text().replace("0.3.5-beta", "0.3.7-beta"))
    assert release_targets.engine_id(target, "f" * 40, root=tmp_path) == before
    # Release tooling is not engine content: editing it must not force a new engine.
    tooling = tmp_path / "scripts/release_targets.py"
    tooling.write_text(tooling.read_text() + "\n# release tooling edit\n")
    assert release_targets.engine_id(target, COMMIT, root=tmp_path) == before
    recipe = [
        "src/localsr/worker/server.py",
        "packaging/tauri_worker.spec",
        "src/localsr/__init__.py",
        # Scripts the worker build runs choose the native executables it bundles.
        "scripts/build_edit_runtime.py",
        "packaging/patches/stable-diffusion-cpp-cond-file-one-step.patch",
        "scripts/build_media_helper.py",
        "scripts/thin_macho_binaries.py",
        "scripts/collapse_engine_links.py",
        "scripts/build_source_bundle.py",
    ]
    recipe.append(
        "requirements/locks/linux-x86_64-cpu.txt"
        if target_id.startswith("linux")
        else "packaging/macos/media-helper/main.swift"
    )
    for name in recipe:
        source = tmp_path / name
        original = source.read_text()
        source.write_text(original + "\nENGINE_CHANGED = True\n")
        assert release_targets.engine_id(target, COMMIT, root=tmp_path) != before, name
        source.write_text(original)


# Release signing checks.
def test_round3_signer_refuses_a_build_from_another_commit(tmp_path: Path) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac_feed(tmp_path)
    directory = downloads / "linux-x86_64-cpu"
    report = directory / "LocalSR-v1.2.3-beta-Linux-CPU-x86_64.AppImage.smoke.json"
    for commit in ("b" * 40, None):
        smoke = json.loads(report.read_text())
        smoke.pop("commit")
        if commit:
            smoke["commit"] = commit
        report.write_text(json.dumps(smoke))
        with pytest.raises(ValueError, match="commit"):
            update_signing.add_platforms(
                downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
            )


def test_round3_smoke_report_records_the_commit_it_was_taken_for(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    report.write_text(json.dumps(installed_smoke("1-beta")))
    smoke_installer.record_commit(report, COMMIT)
    assert json.loads(report.read_text())["commit"] == COMMIT


@pytest.mark.parametrize("failure", ["unpacked-too-small", "part-digest", "part-order"])
def test_round3_feed_check_compares_the_engine_manifest_with_the_feed(
    tmp_path: Path, failure: str
) -> None:
    feed_path, (downloads, mac) = feed_with_every_target(tmp_path)
    feed = json.loads(feed_path.read_text())
    contract = feed["platforms"]["darwin-aarch64-mps-native"]["localsr"]
    if failure == "unpacked-too-small":
        contract["unpacked_size"] = contract["size"]
    else:
        item = contract["engine"]["manifest"]
        manifest_path = mac / item["name"]
        payload = json.loads(manifest_path.read_text())
        if failure == "part-digest":
            payload["parts"][0]["sha256"] = "0" * 64
        else:
            payload["parts"][0]["filename"] = "other.part-0001"
        manifest_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        fake_sign(manifest_path)
        item.update(
            size=manifest_path.stat().st_size,
            sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            signature=manifest_path.with_name(manifest_path.name + ".sig").read_text(),
        )
    contract.pop("statement")
    contract.pop("statement_signature")
    feed_path.write_text(json.dumps(feed))
    update_signing.add_statements(feed_path, sign=fake_sign)
    with pytest.raises(ValueError, match="engine manifest|unpacked"):
        verify_feed(feed_path, [downloads, mac])


def test_round3_feed_check_does_not_adopt_the_feeds_own_download_host(tmp_path: Path) -> None:
    feed_path, folders = feed_with_every_target(tmp_path)
    official = "https://github.com/HerRei/local-upscale/releases/download/v1.2.3-beta"
    staging = "https://staging.example.org/files"
    feed_path.write_text(feed_path.read_text().replace(official, staging))
    with pytest.raises(ValueError, match="HTTPS"):
        verify_feed(feed_path, folders)
    verify_feed(feed_path, folders, host=staging)


def test_round3_stable_release_signs_the_stable_channel(tmp_path: Path) -> None:
    downloads = platform_downloads(tmp_path, "1.2.3")
    feed_path = tmp_path / "beta.json"
    mac_feed(tmp_path, "1.2.3")
    update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3", sign=fake_sign
    )
    feed = json.loads(feed_path.read_text())
    for key, entry in feed["platforms"].items():
        if key.startswith("darwin"):
            continue
        contract = entry["localsr"]
        assert contract["channel"] == "stable", key
        assert json.loads(base64.b64decode(contract["statement"]))["channel"] == "stable"


def test_round3_statements_are_signed_only_for_entries_with_an_engine_package(
    tmp_path: Path,
) -> None:
    _, feed = mac_feed(tmp_path)
    entry = feed["platforms"]["darwin-aarch64-mps-native"]["localsr"]
    entry.pop("statement")
    entry.pop("statement_signature")
    entry.pop("engine")
    path = tmp_path / "unsigned.json"
    path.write_text(json.dumps(feed))
    with pytest.raises(ValueError, match="engine"):
        update_signing.add_statements(path, sign=fake_sign)
    assert json.loads(path.read_text()) == feed


def test_round3_engine_id_ignores_finder_files_and_line_endings_but_not_missing_inputs(
    tmp_path: Path,
) -> None:
    target = release_targets.target("linux-x86_64-cpu")
    for directory in ["src/localsr", "packaging", "scripts", "requirements/locks"]:
        shutil.copytree(ROOT / directory, tmp_path / directory, dirs_exist_ok=True)
    shutil.copyfile(
        ROOT / "requirements/build-tools.txt", tmp_path / "requirements/build-tools.txt"
    )
    before = release_targets.engine_id(target, COMMIT, root=tmp_path)
    (tmp_path / "packaging/hooks/.DS_Store").write_bytes(b"finder")
    leftover = tmp_path / "packaging/macos/media-helper/.build"
    leftover.mkdir(parents=True)
    (leftover / "output.o").write_bytes(b"build output")
    assert release_targets.engine_id(target, COMMIT, root=tmp_path) == before
    script = tmp_path / "packaging/nvidia/extra.cmd"
    script.write_bytes(b"echo one\necho two\n")
    unix = release_targets.engine_id(target, COMMIT, root=tmp_path)
    script.write_bytes(b"echo one\r\necho two\r\n")
    assert release_targets.engine_id(target, COMMIT, root=tmp_path) == unix
    shutil.rmtree(tmp_path / "packaging/ffmpeg")
    with pytest.raises(ValueError, match="missing"):
        release_targets.engine_id(target, COMMIT, root=tmp_path)


def test_round3_hard_linked_engine_files_are_archived_whole(tmp_path: Path) -> None:
    import os

    engine = fake_engine(tmp_path, "localsr-worker")
    os.link(engine / "lib/model.bin", engine / "lib/model-copy.bin")
    output = tmp_path / "out"
    written = engine_payload.prepare(engine, output, "p", backend="CPU", worker="localsr-worker")
    manifest = json.loads(written.read_text())
    engine_payload.inspect_payload(manifest, output, "p", "CPU", "localsr-worker")


linux_symlinks = pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")


@linux_symlinks
def test_engine_payload_archives_an_internal_file_link_as_a_regular_file(tmp_path: Path) -> None:
    import tarfile

    engine = fake_engine(tmp_path, "localsr-worker")
    (engine / "lib/libfoo.so.1").write_bytes(b"shared-library")
    (engine / "lib/libfoo.so").symlink_to("libfoo.so.1")
    (engine / "lib/chain.so").symlink_to("libfoo.so")
    output = tmp_path / "out"
    written = engine_payload.prepare(engine, output, "p", backend="CPU", worker="localsr-worker")
    manifest = json.loads(written.read_text())
    _, unpacked = engine_payload.inspect_payload(manifest, output, "p", "CPU", "localsr-worker")
    # The list written while archiving names what the archive holds, links as their files.
    listed = json.loads((output / "engine-files.json").read_bytes())["files"]
    assert listed == unpacked
    assert {f["path"]: f["sha256"] for f in listed}["lib/libfoo.so"] == hashlib.sha256(
        b"shared-library"
    ).hexdigest()
    regular = [p for p in engine.rglob("*") if not p.is_dir()]
    assert manifest["file_count"] == len(regular)
    assert manifest["unpacked_bytes"] == sum(p.stat().st_size for p in regular)
    joined = b"".join((output / part["filename"]).read_bytes() for part in manifest["parts"])
    archive = tmp_path / "all.tar.gz"
    archive.write_bytes(joined)
    with tarfile.open(archive) as tar:
        for name in ("lib/libfoo.so", "lib/chain.so"):
            member = tar.getmember(name)
            assert member.isfile()
            assert tar.extractfile(member).read() == b"shared-library"


@linux_symlinks
@pytest.mark.parametrize("kind", ["external", "dangling", "loop", "directory", "outside-dir"])
def test_engine_payload_refuses_links_that_leave_dangle_or_point_at_directories(
    tmp_path: Path, kind: str
) -> None:
    engine = fake_engine(tmp_path, "localsr-worker")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"secret")
    (tmp_path / "outside-dir").mkdir()
    link = engine / "lib/bad"
    if kind == "external":
        link.symlink_to(outside)
    elif kind == "dangling":
        link.symlink_to("missing.so")
    elif kind == "loop":
        link.symlink_to("bad")
    elif kind == "directory":
        link.symlink_to(engine / "lib")
    else:
        link.symlink_to(tmp_path / "outside-dir")
    with pytest.raises(ValueError, match="link"):
        engine_payload.prepare(
            engine, tmp_path / "out", "p", backend="CPU", worker="localsr-worker"
        )


@pytest.mark.parametrize("failure", ["first-part-is-zero", "doubled-slash"])
def test_round3_engine_parts_are_numbered_from_one_and_names_are_canonical(
    tmp_path: Path, failure: str
) -> None:
    import gzip
    import io
    import tarfile

    tar = io.BytesIO()
    names = ["localsr-worker", "lib//model.bin" if failure == "doubled-slash" else "lib/model.bin"]
    with tarfile.open(fileobj=tar, mode="w") as archive:
        for name in names:
            info = tarfile.TarInfo(name)
            info.size = 3
            archive.addfile(info, io.BytesIO(b"abc"))
    data = gzip.compress(tar.getvalue(), mtime=0)
    name = "engine.part-0000" if failure == "first-part-is-zero" else "engine.part-0001"
    (tmp_path / name).write_bytes(data)
    manifest = {
        "schema_version": 2,
        "format": "tar.gz.parts",
        "backend": "CPU",
        "version": "1.2.3-beta",
        "os": "linux",
        "arch": "x86_64",
        "protocol_version": 1,
        "engine_id": "linux-x86_64-cpu-test",
        "file_count": 2,
        "unpacked_bytes": 6,
        "parts": [
            {"filename": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        ],
    }
    with pytest.raises(ValueError):
        engine_payload.inspect_payload(manifest, tmp_path, "engine", "CPU", "localsr-worker")


def test_round3_checksum_file_lines_are_unique_and_well_formed() -> None:
    digest = "a" * 64
    assert verify_prepared.parse_checksums([f"{digest}  one", f"{'b' * 64}  two"]) == {
        "one": digest,
        "two": "b" * 64,
    }
    for lines in (
        [f"{digest}  one", f"{'b' * 64}  one"],
        [f"{digest} one"],
        [f"{digest}  dir/one"],
        ["short  one"],
    ):
        with pytest.raises(ValueError, match="checksum"):
            verify_prepared.parse_checksums(lines)


@pytest.mark.skipif(os.name != "posix", reason="the signer runs on macOS and checks POSIX modes")
def test_round3_every_key_read_first_checks_the_key_folder_and_the_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import types

    folder = tmp_path / "keys"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    helper = folder / "update-keychain"
    monkeypatch.setattr(update_signing, "KEY_ROOT", folder)
    monkeypatch.setattr(update_signing, "HELPER", helper)
    calls: list[str] = []

    def run(command, **options):
        calls.append(command[0])
        return types.SimpleNamespace(returncode=44, stdout=b"")

    monkeypatch.setattr(update_signing.subprocess, "run", run)
    with pytest.raises(ValueError, match="private"):
        update_signing.load_identity()
    assert calls == []
    folder.chmod(0o700)
    assert update_signing.load_identity() is None
    assert calls == ["codesign", str(helper)]


def test_engine_input_order_is_identical_for_windows_and_posix_paths() -> None:
    names = ["a/b", "a-b/x", "A/z", "a/10", "a/2", "a/B", "a/b/c"]
    expected = ["A/z", "a/10", "a/2", "a/B", "a/b", "a/b/c", "a-b/x"]
    for path_type in (PureWindowsPath, PurePosixPath):
        root = path_type("root")
        paths = [root / name for name in names]
        ordered = sorted(paths, key=lambda path: release_targets._path_sort_key(path, root))
        assert [path.relative_to(root).as_posix() for path in ordered] == expected


def test_sign_retries_missing_timestamp(monkeypatch, tmp_path: Path) -> None:
    signer = load_script("sign_macos_keychain")
    calls = []

    def run(command):
        calls.append(command)
        if len(calls) == 1:
            raise subprocess.CalledProcessError(
                1, command, stderr="A timestamp was expected but was not found"
            )

    monkeypatch.setattr(signer, "run", run)
    monkeypatch.setattr(signer.time, "sleep", lambda _: None)
    signer.sign(tmp_path / "app", "identity")
    assert len(calls) == 2


def test_draft_release_lookup_retries_until_visible(monkeypatch):
    lookup = load_script("release_asset_lookup")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        data = (
            []
            if len(calls) == 1
            else [
                {
                    "tag_name": "v1",
                    "draft": True,
                    "assets": [{"name": "a", "digest": "sha256:abc", "state": "uploaded"}],
                }
            ]
        )
        return subprocess.CompletedProcess(command, 0, json.dumps(data), "")

    monkeypatch.setattr(lookup.subprocess, "run", run)
    monkeypatch.setattr(lookup.time, "sleep", lambda _: None)
    assert lookup.release_assets("owner/repo", "v1") == [
        {"name": "a", "digest": "sha256:abc", "state": "uploaded"}
    ]
    assert len(calls) == 2


def test_split_signing_does_not_keep_whole_and_part_copy_at_once(tmp_path: Path) -> None:
    downloads = platform_downloads(tmp_path)
    mac_feed(tmp_path)
    feed = tmp_path / "beta.json"
    observed = []

    def sign(path):
        if ".part-" in path.name and ".engine." not in path.name:
            observed.append(path.name)
            whole = path.with_name(path.name.split(".part-")[0])
            assert not whole.exists()
        fake_sign(path)

    update_signing.add_platforms(downloads, feed, COMMIT, release_version="1.2.3-beta", sign=sign)
    assert observed


def test_deb_release_identity_reuses_cpu_engine_without_feed_entry() -> None:
    deb = release_targets.target("linux-x86_64-cpu-deb")
    cpu = release_targets.target("linux-x86_64-cpu")
    commit = "a" * 40
    assert release_targets.platform_key(deb) == "linux-x86_64-cpu-deb"
    # It ships the CPU AppImage's worker, so the installed engine has the same identity.
    assert release_targets.engine_id(deb, commit) == release_targets.engine_id(cpu, commit)
    assert release_targets.update_environment("linux-x86_64-cpu-deb", commit) == {
        **release_targets.update_environment("linux-x86_64-cpu", commit),
        "LOCALSR_UPDATE_KIND": "deb",
    }
    assert deb not in release_targets.feed_targets()
    assert cpu in release_targets.feed_targets()
    assert (
        release_targets.update_files(deb, "1.2.3-beta")["package"]
        == "LocalSR-v1.2.3-beta-Linux-CPU-amd64.deb"
    )


def test_registry_keeps_the_deb_tied_to_a_native_engine_target(tmp_path: Path, monkeypatch) -> None:
    registry = json.loads(release_targets.REGISTRY.read_text())
    path = tmp_path / "targets.json"
    monkeypatch.setattr(release_targets, "REGISTRY", path)

    def deb(targets: list[dict]) -> dict:
        return next(t for t in targets if t["id"] == "linux-x86_64-cpu-deb")

    for change in (
        # A .deb with a feed entry would need self-update files apt does not allow.
        lambda targets: deb(targets).update(feed=True),
        lambda targets: deb(targets).pop("engine_target"),
        lambda targets: deb(targets).update(engine_target="linux-x86_64-rocm"),
        lambda targets: deb(targets).update(engine_target="linux-x86_64-missing"),
        # Only a .deb may leave the feed or borrow another target's engine.
        lambda targets: targets[1].update(feed=False),
        lambda targets: targets[1].update(engine_target="windows-x86_64-cpu"),
    ):
        broken = json.loads(json.dumps(registry))
        change(broken["targets"])
        path.write_text(json.dumps(broken))
        with pytest.raises(ValueError, match="engine"):
            release_targets.targets()


def test_the_feed_names_an_engine_manifest_every_updater_since_0_4_reads(tmp_path: Path) -> None:
    """The 0.5.2 incident: the feed named a schema 2 manifest, which 0.4.0 and 0.5.0 refuse
    ("unknown field `arch`"). Every feed entry must name the legacy update form."""
    feed_path, folders = feed_with_every_target(tmp_path)
    feed = json.loads(feed_path.read_text())
    for key, entry in feed["platforms"].items():
        item = entry["localsr"]["engine"]["manifest"]
        found = next(path for folder in folders for path in folder.rglob(item["name"]))
        assert verify_prepared.legacy_update_problem(found.read_bytes()) is None, key
    verify_feed(feed_path, folders)


@pytest.mark.parametrize("field", ["arch", "os", "version", "engine_id", "protocol_version"])
def test_release_verification_refuses_a_feed_manifest_with_a_field_old_updaters_reject(
    tmp_path: Path, field: str
) -> None:
    feed_path, (downloads, mac) = feed_with_every_target(tmp_path)
    feed = json.loads(feed_path.read_text())
    contract = feed["platforms"]["darwin-aarch64-mps-native"]["localsr"]
    item = contract["engine"]["manifest"]
    path = mac / item["name"]
    payload = json.loads(path.read_text()) | {field: "x"}
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    fake_sign(path)
    item.update(
        size=path.stat().st_size,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        signature=path.with_name(path.name + ".sig").read_text(),
    )
    for name in ("statement", "statement_signature", "statement_v2", "statement_v2_signature"):
        contract.pop(name)
    feed_path.write_text(json.dumps(feed))
    update_signing.add_statements(feed_path, sign=fake_sign)
    with pytest.raises(ValueError, match="updaters of 0.4.0 and 0.5.0 would refuse"):
        verify_feed(feed_path, [downloads, mac])


upgrade_check = load_script("upgrade_check")


def test_upgrade_check_feed_is_one_older_updaters_read_and_as_in_052_is_not(
    tmp_path: Path,
) -> None:
    engine = fake_engine(tmp_path / "engine-source", "localsr-worker")
    key = upgrade_check.SigningKey()
    feed, files, contract = upgrade_check.candidate_feed(
        "linux-x86_64-cpu", "9.0.0-beta", tmp_path / "fixed", key, engine=engine, payload=None
    )
    named = json.loads(feed.read_text())["platforms"][contract["feed_key"]]["localsr"]
    manifest = files / named["engine"]["manifest"]["name"]
    assert verify_prepared.legacy_update_problem(manifest.read_bytes()) is None
    assert verify_prepared.minisign_verify(
        key.public_key, named["engine"]["manifest"]["signature"], [manifest.read_bytes()]
    )
    # The feed names the signed file list as a release does, for the new host's half.
    listed = files / named["engine"]["files"]["name"]
    assert listed.name.endswith(".engine-files.json")
    assert verify_prepared.minisign_verify(
        key.public_key, named["engine"]["files"]["signature"], [listed.read_bytes()]
    )

    broken, files_052, contract_052 = upgrade_check.candidate_feed(
        "linux-x86_64-cpu",
        "9.0.0-beta",
        tmp_path / "as-in-052",
        key,
        engine=engine,
        payload=None,
        as_in_052=True,
    )
    named = json.loads(broken.read_text())["platforms"][contract_052["feed_key"]]["localsr"]
    problem = verify_prepared.legacy_update_problem(
        (files_052 / named["engine"]["manifest"]["name"]).read_bytes()
    )
    assert problem and "arch" in problem


def test_upgrade_check_never_signs_beside_the_release_files(tmp_path: Path) -> None:
    release = tmp_path / "release"
    release.mkdir()
    engine_payload.prepare_for_target(
        "linux-x86_64-cpu",
        release,
        engine=fake_engine(tmp_path / "engine-source", "localsr-worker"),
        release_version="9.0.0-beta",
        commit=COMMIT,
    )
    before = {path.name: path.read_bytes() for path in release.iterdir()}
    work = tmp_path / "work"
    work.mkdir()
    upgrade_check.candidate_feed(
        "linux-x86_64-cpu",
        "9.0.0-beta",
        work,
        upgrade_check.SigningKey(),
        engine=None,
        payload=next(release.glob("*.engine-payload.json")),
    )
    after = {path.name: path.read_bytes() for path in release.iterdir()}
    assert after == before, "the check wrote into the release folder"


def test_upgrade_check_orders_releases_like_semver() -> None:
    assert upgrade_check._older("v0.5.0-beta", "0.6.0-beta")
    assert not upgrade_check._older("v0.5.2-beta", "0.5.2-beta")
    assert upgrade_check._older("v0.5.2-beta", "0.5.2")
    assert not upgrade_check._older("v0.6.0", "0.6.0-beta")


def test_upgrade_check_includes_070_and_detects_chunk_releases() -> None:
    assert "v0.7.0-beta" in upgrade_check.OLDER_RELEASES
    assert not upgrade_check._has_chunks("v0.6.4-beta")
    assert upgrade_check._has_chunks("v0.7.0-beta")
    assert upgrade_check._has_chunks("v0.7.1-beta")
    assert upgrade_check._has_chunks("v0.7.0")


def test_upgrade_check_seed_delta_install_matches_070_disk_layout(tmp_path: Path) -> None:
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    engine = fake_engine(tmp_path / "seed-engine", "localsr-worker")
    engine_payload.prepare_for_target(
        "linux-x86_64-cpu",
        seed_dir,
        engine=engine,
        release_version="0.7.0-beta",
        commit=COMMIT,
    )
    seed_files = next(seed_dir.glob("*.engine-files.json"))
    key = upgrade_check.SigningKey()
    entry = release_targets.target("linux-x86_64-cpu")
    profile = tmp_path / "profile"
    next_root, old_id, copied_app = upgrade_check.seed_delta_install(
        profile,
        "v0.7.0-beta",
        entry,
        key,
        seed_engine=engine,
        seed_files=seed_files,
    )
    assert copied_app is None
    assert (next_root / "active-engine.txt").read_text(encoding="utf-8") == old_id
    installed_root = next_root / "engines" / old_id
    assert (installed_root / "engine" / "localsr-worker").is_file()
    meta = json.loads((installed_root / "meta.json").read_text(encoding="utf-8"))
    assert meta["id"] == old_id
    assert meta["handshake_passed"] is True
    assert meta["verified_install"] is True
    assert meta["version"] == "0.7.0-beta"
    signed_list = json.loads((installed_root / "engine-files.signed.json").read_text())
    assert verify_prepared.minisign_verify(
        key.public_key,
        signed_list["signature"],
        [signed_list["document"].encode("utf-8")],
    )


def test_upgrade_check_candidate_feed_includes_app_chunks_when_present(tmp_path: Path) -> None:
    engine = fake_engine(tmp_path / "mac-engine", "localsr-worker")
    mac_dir = tmp_path / "mac-release"
    mac_dir.mkdir()
    mac_target = release_targets.target("macos-arm64-mps")
    mac_files = release_targets.update_files(mac_target, "9.0.0-beta")
    app_archive = mac_dir / mac_files["update_package"]
    with tarfile.open(app_archive, "w:gz") as tar:
        tar.add(str(engine), arcname="LocalSR.app/Contents/Resources/engine")
    (mac_dir / mac_files["app_chunks"]).write_bytes(b"zst-app-index")
    (mac_dir / f"{mac_files['app_chunks_pack_prefix']}0001").write_bytes(b"app-pack")

    key = upgrade_check.SigningKey()
    feed, folder, contract = upgrade_check.candidate_feed(
        "macos-arm64-mps",
        "9.0.0-beta",
        tmp_path / "work",
        key,
        engine=engine,
        payload=None,
        app_archive=app_archive,
    )
    entry = json.loads(feed.read_text())["platforms"][contract["feed_key"]]["localsr"]
    assert entry["size"] == app_archive.stat().st_size
    assert entry["app_chunks"]["name"] == mac_files["app_chunks"]
    assert [p["name"] for p in entry["app_packs"]] == [f"{mac_files['app_chunks_pack_prefix']}0001"]
    assert verify_prepared.minisign_verify(
        key.public_key,
        entry["app_chunks"]["signature"],
        [(folder / mac_files["app_chunks"]).read_bytes()],
    )


def test_upgrade_check_delta_from_rejects_full_archive_or_zero_reuse(
    tmp_path: Path, monkeypatch
) -> None:
    engine = fake_engine(tmp_path / "engine", "localsr-worker")
    key = upgrade_check.SigningKey()
    feed, files, contract = upgrade_check.candidate_feed(
        "linux-x86_64-cpu", "9.0.0-beta", tmp_path / "cand", key, engine=engine, payload=None
    )

    monkeypatch.setattr(
        upgrade_check,
        "_checkout",
        lambda tag, dest: (dest / "desktop/src-tauri/src").mkdir(parents=True),
    )
    monkeypatch.setattr(upgrade_check, "_inject_probe", lambda src, probe: None)

    def run_with_result(result_payload: dict) -> list[str]:
        monkeypatch.setattr(
            upgrade_check,
            "_run",
            lambda *a, **kw: "LSR_DELTA_PROBE_RESULT=" + json.dumps(result_payload) + "\n",
        )
        problems, _ = upgrade_check.check_delta_from(
            "v0.7.0-beta",
            "linux-x86_64-cpu",
            feed,
            files,
            contract,
            key,
            tmp_path / "work",
            tmp_path / "cargo",
            seed_engine=engine,
        )
        return problems

    good = {
        "engine_delta": {
            "bytes_downloaded": 50_000,
            "meta_bytes": 10_000,
            "pack_range_bytes": 40_000,
            "full_archive_size": 500_000,
            "chunks_total": 100,
            "chunks_fetched": 5,
            "chunks_reused": 95,
            "packs_fetched": 1,
            "range_requests": 2,
            "full_archive_requests": 0,
            "verified": True,
            "handshake": "skipped",
        }
    }
    assert run_with_result(good) == []
    assert any(
        "full archive" in p
        for p in run_with_result(
            {"engine_delta": good["engine_delta"] | {"full_archive_requests": 1}}
        )
    )
    assert any(
        "reused 0 chunks" in p
        for p in run_with_result({"engine_delta": good["engine_delta"] | {"chunks_reused": 0}})
    )
    assert any(
        "did not verify" in p
        for p in run_with_result({"engine_delta": good["engine_delta"] | {"verified": False}})
    )
    assert any(
        ">=" in p
        for p in run_with_result(
            {"engine_delta": good["engine_delta"] | {"bytes_downloaded": 500_000}}
        )
    )


def test_upgrade_check_caches_compiled_old_release_probes_by_tag(
    tmp_path: Path, monkeypatch
) -> None:
    engine = fake_engine(tmp_path / "engine", "localsr-worker")
    key = upgrade_check.SigningKey()
    feed, files, contract = upgrade_check.candidate_feed(
        "linux-x86_64-cpu", "9.0.0-beta", tmp_path / "cand", key, engine=engine, payload=None
    )

    checkouts: list[str] = []
    cargo_builds: list[list[str]] = []
    direct_runs: list[list[str]] = []

    def fake_checkout(tag: str, dest: Path) -> None:
        checkouts.append(tag)
        (dest / "desktop/src-tauri/src").mkdir(parents=True)

    built_bin = tmp_path / "built-probe-bin"
    built_bin.write_bytes(b"fake-probe-binary")
    built_bin.chmod(0o755)

    def fake_run(command: list[str], *, cwd=None, env=None) -> str:
        if command[:2] == ["cargo", "test"]:
            cargo_builds.append(list(command))
            artifact = {
                "reason": "compiler-artifact",
                "target": {"kind": ["lib"]},
                "profile": {"test": True},
                "executable": str(built_bin),
            }
            return json.dumps(artifact) + "\n"
        direct_runs.append(list(command))
        if "upgrade_delta_probe" in command:
            payload = {
                "engine_delta": {
                    "bytes_downloaded": 50_000,
                    "meta_bytes": 10_000,
                    "pack_range_bytes": 40_000,
                    "full_archive_size": 500_000,
                    "chunks_total": 100,
                    "chunks_fetched": 5,
                    "chunks_reused": 95,
                    "packs_fetched": 1,
                    "range_requests": 2,
                    "full_archive_requests": 0,
                    "verified": True,
                    "handshake": "skipped",
                }
            }
            return "LSR_DELTA_PROBE_RESULT=" + json.dumps(payload) + "\n"
        return "LSR_PROBE_WORKER=/tmp/worker\n"

    monkeypatch.setattr(upgrade_check, "_checkout", fake_checkout)
    monkeypatch.setattr(upgrade_check, "_inject_probe", lambda src, probe: None)
    monkeypatch.setattr(upgrade_check, "_run", fake_run)

    probe_cache = tmp_path / "probe-cache"

    # Cold cache for parts probe: checks out once, builds once, runs cached binary.
    assert (
        upgrade_check.check_from(
            "v0.7.0-beta",
            feed,
            files,
            contract,
            key,
            tmp_path / "work1",
            tmp_path / "cargo",
            run_new_host=False,
            probe_cache=probe_cache,
        )
        == []
    )
    assert checkouts == ["v0.7.0-beta"]
    assert len(cargo_builds) == 1
    assert len(direct_runs) == 1

    # Warm cache for parts probe: no checkout and no cargo build.
    assert (
        upgrade_check.check_from(
            "v0.7.0-beta",
            feed,
            files,
            contract,
            key,
            tmp_path / "work2",
            tmp_path / "cargo",
            run_new_host=False,
            probe_cache=probe_cache,
        )
        == []
    )
    assert checkouts == ["v0.7.0-beta"]
    assert len(cargo_builds) == 1
    assert len(direct_runs) == 2

    # Delta probe is cached separately from parts probe for the same tag.
    problems, _ = upgrade_check.check_delta_from(
        "v0.7.0-beta",
        "linux-x86_64-cpu",
        feed,
        files,
        contract,
        key,
        tmp_path / "work3",
        tmp_path / "cargo",
        seed_engine=engine,
        probe_cache=probe_cache,
    )
    assert problems == []
    assert checkouts == ["v0.7.0-beta", "v0.7.0-beta"]
    assert len(cargo_builds) == 2
    assert len(direct_runs) == 3

    # Warm cache for delta probe: no checkout and no cargo build.
    problems, _ = upgrade_check.check_delta_from(
        "v0.7.0-beta",
        "linux-x86_64-cpu",
        feed,
        files,
        contract,
        key,
        tmp_path / "work4",
        tmp_path / "cargo",
        seed_engine=engine,
        probe_cache=probe_cache,
    )
    assert problems == []
    assert checkouts == ["v0.7.0-beta", "v0.7.0-beta"]
    assert len(cargo_builds) == 2
    assert len(direct_runs) == 4


def test_app_archive_engine_rejects_excess_trailing_data(tmp_path: Path) -> None:
    import gzip

    engine = fake_engine(tmp_path / "engine", "localsr-worker")
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w") as tar:
        tar.add(str(engine), arcname="LocalSR.app/Contents/Resources/engine")
    archive = tmp_path / "trailing.app.tar.gz"
    with gzip.open(archive, "wb") as gz:
        gz.write(tar_buf.getvalue())
        gz.write(b"\0" * (1024 * 1024 + 512))
    with pytest.raises(ValueError, match="excess data"):
        verify_prepared.app_archive_engine(archive)


def test_platform_tool_signs_and_verifies_engine_chunk_stores(tmp_path: Path, monkeypatch) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac, mac_only_feed = mac_feed(tmp_path)
    binary = verify_prepared._find_engine_chunks_binary()

    def write_chunk_store(target_dict: dict, out_dir: Path, engine_dir: Path) -> dict[str, str]:
        target_files = release_targets.update_files(target_dict, "1.2.3-beta")
        if binary is not None:
            stem = target_files["engine_chunks"].removesuffix(".engine-chunks.json.zst")
            subprocess.run(
                [
                    str(binary),
                    "build",
                    "--engine-dir",
                    str(engine_dir),
                    "--engine-files",
                    str(out_dir / target_files["engine_files"]),
                    "--out-dir",
                    str(out_dir),
                    "--stem",
                    stem,
                ],
                check=True,
                capture_output=True,
                text=True,
            )
        else:
            (out_dir / target_files["engine_chunks"]).write_bytes(b"synthetic-zstd-index")
            (out_dir / f"{target_files['engine_chunks_pack_prefix']}0001").write_bytes(
                b"pack-bytes"
            )
        return target_files

    target = release_targets.target("linux-x86_64-cpu")
    cpu_dir = downloads / "linux-x86_64-cpu"
    files = write_chunk_store(target, cpu_dir, tmp_path / "linux-x86_64-cpu" / "engine")

    # Legacy mode (LOCALSR_REQUIRE_ENGINE_CHUNKS unset): optional per-target chunk stores still pass.
    monkeypatch.delenv("LOCALSR_REQUIRE_ENGINE_CHUNKS", raising=False)
    signatures = update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    feed = json.loads(feed_path.read_text())
    cpu_engine = feed["platforms"]["linux-x86_64-cpu-native"]["localsr"]["engine"]
    assert cpu_engine["chunks"]["name"] == files["engine_chunks"]
    assert [p["name"] for p in cpu_engine["packs"]] == [f"{files['engine_chunks_pack_prefix']}0001"]
    assert (cpu_dir / f"{files['engine_chunks']}.sig") in signatures
    verify_feed(feed_path, [downloads, mac])

    # Missing packs alongside chunks must be rejected.
    broken = json.loads(feed_path.read_text())
    del broken["platforms"]["linux-x86_64-cpu-native"]["localsr"]["engine"]["packs"]
    feed_path.write_text(json.dumps(broken))
    with pytest.raises(ValueError, match="appear together"):
        verify_feed(feed_path, [downloads, mac])

    # Strict mode: a feed missing both engine.chunks and engine.packs on any target must fail.
    feed_path.write_text(json.dumps(feed))
    monkeypatch.setenv("LOCALSR_REQUIRE_ENGINE_CHUNKS", "1")
    with pytest.raises(ValueError, match="missing required engine.chunks/engine.packs"):
        verify_feed(feed_path, [downloads, mac])

    # Strict mode: signing fails before signing anything when any platform lacks its chunk index.
    feed_path.write_text(json.dumps(mac_only_feed, indent=2) + "\n")
    original_mac_feed = feed_path.read_text()
    signed: list[str] = []

    def recording_sign(path: Path) -> None:
        signed.append(path.name)
        fake_sign(path)

    with pytest.raises(ValueError, match="missing required engine chunk index"):
        update_signing.add_platforms(
            downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=recording_sign
        )
    assert signed == []
    assert feed_path.read_text() == original_mac_feed

    # Populate complete engine chunk stores for every remaining production feed target.
    for entry_target in release_targets.feed_targets():
        if entry_target["platform"] == "macos" or entry_target["id"] == "linux-x86_64-cpu":
            continue
        write_chunk_store(
            entry_target,
            downloads / entry_target["id"],
            tmp_path / entry_target["id"] / "engine",
        )
    mac_target = release_targets.target("macos-arm64-mps")
    mac_files = write_chunk_store(mac_target, mac, tmp_path / "mac-engine" / "engine")
    mac_chunks_path = mac / mac_files["engine_chunks"]
    fake_sign(mac_chunks_path)
    mac_with_chunks = json.loads(original_mac_feed)
    mac_host = mac_with_chunks["platforms"]["darwin-aarch64-mps-native"]["url"].rsplit("/", 1)[0]
    mac_engine = mac_with_chunks["platforms"]["darwin-aarch64-mps-native"]["localsr"]["engine"]
    mac_engine["chunks"] = {
        "name": mac_files["engine_chunks"],
        "url": f"{mac_host}/{mac_files['engine_chunks']}",
        "size": mac_chunks_path.stat().st_size,
        "sha256": hashlib.sha256(mac_chunks_path.read_bytes()).hexdigest(),
        "signature": mac_chunks_path.with_name(mac_chunks_path.name + ".sig").read_text(),
    }
    mac_pack_name = f"{mac_files['engine_chunks_pack_prefix']}0001"
    mac_engine["packs"] = [{"name": mac_pack_name, "url": f"{mac_host}/{mac_pack_name}"}]
    mac_with_chunks_text = json.dumps(mac_with_chunks, indent=2) + "\n"
    feed_path.write_text(mac_with_chunks_text)

    # Strict mode: signing fails before signing anything when the verifier binary is absent.
    with monkeypatch.context() as ctx:
        ctx.setattr(update_signing, "_find_engine_chunks_binary", lambda: None)
        with pytest.raises(ValueError, match="engine-chunks binary is required"):
            update_signing.add_platforms(
                downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=recording_sign
            )
    assert signed == []
    assert feed_path.read_text() == mac_with_chunks_text

    # Strict mode: complete stores + verifier sign and verify every target cleanly.
    if binary is None:
        if os.name == "nt":
            fake_verifier = tmp_path / "fake-engine-chunks.cmd"
            fake_verifier.write_text("@exit /b 0\r\n", encoding="utf-8")
        else:
            fake_verifier = tmp_path / "fake-engine-chunks"
            fake_verifier.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_verifier.chmod(0o755)
        monkeypatch.setenv("LOCALSR_ENGINE_CHUNKS_BIN", str(fake_verifier))

    update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    complete_feed = json.loads(feed_path.read_text())
    for key, entry in complete_feed["platforms"].items():
        assert "chunks" in entry["localsr"]["engine"], f"{key} missing engine.chunks"
        assert "packs" in entry["localsr"]["engine"], f"{key} missing engine.packs"
    verify_feed(feed_path, [downloads, mac])

    # Strict mode: dropping both engine delta fields on a single Windows target must fail.
    missing_win = json.loads(feed_path.read_text())
    del missing_win["platforms"]["windows-x86_64-cpu-native"]["localsr"]["engine"]["chunks"]
    del missing_win["platforms"]["windows-x86_64-cpu-native"]["localsr"]["engine"]["packs"]
    feed_path.write_text(json.dumps(missing_win))
    with pytest.raises(
        ValueError,
        match=r"windows-x86_64-cpu-native.*missing required engine\.chunks/engine\.packs",
    ):
        verify_feed(feed_path, [downloads, mac])

    # Requiring the Rust verifier fails closed when the binary cannot be found on a complete feed.
    feed_path.write_text(json.dumps(complete_feed))
    monkeypatch.setattr(verify_prepared, "_find_engine_chunks_binary", lambda: None)
    with pytest.raises(ValueError, match="verifier binary is required"):
        verify_feed(feed_path, [downloads, mac])


def test_fetch_release_platforms_includes_engine_chunk_assets(tmp_path: Path) -> None:
    fetch_platforms = load_script("fetch_release_platforms")
    folder = tmp_path / "windows-x86_64-cuda"
    folder.mkdir()
    stem = "LocalSR-v0.7.0-beta-Windows-CUDA-x86_64"
    (folder / f"{stem}.engine-files.json").write_text("{}")
    (folder / f"{stem}.engine-chunks.report.json").write_text("{}")
    assert fetch_platforms.package_stems(folder) == {stem}
    assets = [
        {"name": f"{stem}.engine-chunks.json.zst"},
        {"name": f"{stem}.engine-chunks.json.zst.sig"},
        {"name": f"{stem}.engine-chunks.pack-0001"},
        {"name": f"{stem}.engine-chunks.pack-0002"},
        {"name": "LocalSR-v0.7.0-beta-Windows-CPU-x86_64.engine-chunks.json.zst"},
    ]
    names = [item["name"] for item in fetch_platforms.assets_for({stem}, assets)]
    assert names == [
        f"{stem}.engine-chunks.json.zst",
        f"{stem}.engine-chunks.pack-0001",
        f"{stem}.engine-chunks.pack-0002",
    ]


def test_macos_app_bundle_chunk_store_build_verify_and_feed_gate(
    tmp_path: Path, monkeypatch
) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac, _ = mac_feed(tmp_path)
    update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    mac_target = release_targets.target("macos-arm64-mps")
    mac_files = release_targets.update_files(mac_target, "1.2.3-beta")
    assert mac_files["app_chunks"].endswith(".app-chunks.json.zst")
    assert mac_files["app_chunks_pack_prefix"].endswith(".app-chunks.pack-")

    # LOCALSR_REQUIRE_APP_CHUNKS=1 refuses a macOS feed entry lacking app_chunks/app_packs.
    monkeypatch.setenv("LOCALSR_REQUIRE_APP_CHUNKS", "1")
    with pytest.raises(ValueError, match="missing required app_chunks/app_packs"):
        verify_feed(feed_path, [downloads, mac])
    monkeypatch.delenv("LOCALSR_REQUIRE_APP_CHUNKS")

    # Extract the real macOS .app bundle from mac_feed's .app.tar.gz so archive equivalence matches.
    archive_path = mac / mac_files["update_package"]
    extracted_root = tmp_path / "extracted_app"
    extracted_root.mkdir()
    with tarfile.open(archive_path, "r:gz") as tar:
        for member in tar.getmembers():
            dest = extracted_root / member.name
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                extracted = tar.extractfile(member)
                assert extracted is not None
                dest.write_bytes(extracted.read())
                dest.chmod(0o755 if (member.mode & 0o111) else 0o644)
    app_dir = extracted_root / "LocalSR.app"

    binary = verify_prepared._find_engine_chunks_binary()
    stem = mac_files["app_chunks"].removesuffix(".app-chunks.json.zst")
    mac_identity = release_targets.expected_update_identity(mac_target, COMMIT)
    if binary is not None:
        subprocess.run(
            [
                str(binary),
                "build-app",
                "--app",
                str(app_dir),
                "--archive",
                str(archive_path),
                "--engine-files",
                str(mac / mac_files["engine_files"]),
                "--out-dir",
                str(mac),
                "--stem",
                stem,
                "--version",
                "1.2.3-beta",
                "--channel",
                "beta",
                "--target",
                mac_identity["target"],
                "--backend",
                "mps",
                "--kind",
                "native",
                "--engine-id",
                mac_identity["engine_id"],
                "--executable-relpath",
                "Contents/MacOS/LocalSR",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        (mac / mac_files["app_chunks"]).write_bytes(b"synthetic-app-chunks")
        (mac / f"{mac_files['app_chunks_pack_prefix']}0001").write_bytes(b"synthetic-pack")
        if os.name == "nt":
            fake_verifier = tmp_path / "fake-app-chunks.cmd"
            fake_verifier.write_text("@exit /b 0\r\n", encoding="utf-8")
        else:
            fake_verifier = tmp_path / "fake-app-chunks"
            fake_verifier.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_verifier.chmod(0o755)
        monkeypatch.setenv("LOCALSR_ENGINE_CHUNKS_BIN", str(fake_verifier))

    app_chunks_path = mac / mac_files["app_chunks"]
    fake_sign(app_chunks_path)
    feed = json.loads(feed_path.read_text())
    mac_contract = feed["platforms"]["darwin-aarch64-mps-native"]["localsr"]
    host = feed["platforms"]["darwin-aarch64-mps-native"]["url"].rsplit("/", 1)[0]
    mac_contract["app_chunks"] = {
        "name": mac_files["app_chunks"],
        "url": f"{host}/{mac_files['app_chunks']}",
        "size": app_chunks_path.stat().st_size,
        "sha256": hashlib.sha256(app_chunks_path.read_bytes()).hexdigest(),
        "signature": app_chunks_path.with_name(app_chunks_path.name + ".sig").read_text(),
    }
    pack_name = f"{mac_files['app_chunks_pack_prefix']}0001"
    mac_contract["app_packs"] = [{"name": pack_name, "url": f"{host}/{pack_name}"}]
    feed_path.write_text(json.dumps(feed))

    monkeypatch.setenv("LOCALSR_REQUIRE_APP_CHUNKS", "1")
    verify_feed(feed_path, [downloads, mac])

    # Missing app_packs alongside app_chunks must be rejected.
    broken = json.loads(feed_path.read_text())
    del broken["platforms"]["darwin-aarch64-mps-native"]["localsr"]["app_packs"]
    feed_path.write_text(json.dumps(broken))
    with pytest.raises(ValueError, match="appear together"):
        verify_feed(feed_path, [downloads, mac])

    # Tampered pack bytes fail Rust verify-app when the verifier binary is present.
    if binary is not None:
        feed_path.write_text(json.dumps(feed))
        pack_path = mac / pack_name
        data = bytearray(pack_path.read_bytes())
        data[len(data) // 2] ^= 0xFF
        pack_path.write_bytes(bytes(data))
        with pytest.raises(ValueError, match="macOS app chunks"):
            verify_feed(feed_path, [downloads, mac])


def test_sign_timestamp_retry_schedule_uses_long_backoffs(monkeypatch, tmp_path: Path) -> None:
    signer = load_script("sign_macos_keychain")
    calls: list[list[str]] = []
    sleeps: list[float] = []

    def fake_run(command: list[str], **_kwargs):
        calls.append(command)
        raise subprocess.CalledProcessError(
            1, command, stderr="The timestamp service is not available"
        )

    monkeypatch.setattr(signer.subprocess, "run", fake_run)
    monkeypatch.setattr(signer.time, "sleep", sleeps.append)

    with pytest.raises(RuntimeError, match="timestamp service is not available"):
        signer.sign(tmp_path / "app", "Developer ID Application: Test")

    assert len(calls) == 5
    assert sleeps == [10, 30, 60, 90]

    calls.clear()
    sleeps.clear()

    def fake_non_timestamp(command: list[str], **_kwargs):
        calls.append(command)
        raise subprocess.CalledProcessError(1, command, stderr="no identity found")

    monkeypatch.setattr(signer.subprocess, "run", fake_non_timestamp)
    with pytest.raises(RuntimeError, match="no identity found"):
        signer.sign(tmp_path / "app", "Developer ID Application: Test")
    assert len(calls) == 1
    assert sleeps == []


def test_macos_base_config_sets_minimum_system_version_14() -> None:
    config = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    assert config["bundle"]["macOS"]["minimumSystemVersion"] == "14.0"


# scripts/release_macos_beta.sh builds, signs and notarizes the macOS release and runs only
# on a Mac. These tests run it (or pieces of it) under POSIX bash with POSIX PATH stubs; on
# Windows "bash" is not that shell (it may be the WSL launcher in System32).
macos_release_script = pytest.mark.skipif(
    sys.platform == "win32", reason="runs scripts/release_macos_beta.sh, a macOS-only script"
)


@macos_release_script
@pytest.mark.parametrize(
    ("url", "opt_out", "allowed"),
    [
        (None, None, False),
        ("", "0", False),
        ("", "1", True),
        ("https://leaderboard.example/v1/leaderboard", None, True),
    ],
)
def test_mac_release_requires_leaderboard_address_or_explicit_opt_out(
    tmp_path: Path, monkeypatch, url: str | None, opt_out: str | None, allowed: bool
) -> None:
    # Run the actual script in an isolated folder, stopping at version lookup
    # before it creates build outputs or invokes any real release tools.
    script = tmp_path / "scripts/release_macos_beta.sh"
    script.parent.mkdir()
    shutil.copyfile(ROOT / "scripts/release_macos_beta.sh", script)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, content in {
        "brew": 'echo "$HOME"',
        "python3": 'echo "version lookup: ${LOCALSR_LEADERBOARD_URL:-}" >&2\nexit 42',
    }.items():
        command = bin_dir / name
        command.write_text(f"#!/bin/bash\n{content}\n")
        command.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DEVELOPER_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    for name, value in (("LOCALSR_LEADERBOARD_URL", url), ("LOCALSR_NO_LEADERBOARD", opt_out)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True, check=False)
    if allowed:
        assert result.returncode == 42, result.stderr
        assert result.stderr.strip() == f"version lookup: {url or ''}".strip()
    else:
        assert result.returncode == 1, result.stderr
        assert "LOCALSR_LEADERBOARD_URL" in result.stderr
        assert "LOCALSR_NO_LEADERBOARD=1" in result.stderr
        assert len(result.stderr.splitlines()) == 1


@macos_release_script
def test_mac_release_script_preflight_snapshot_thinning_and_trap(tmp_path: Path) -> None:
    script_path = ROOT / "scripts/release_macos_beta.sh"
    syntax = subprocess.run(
        ["bash", "-n", str(script_path)], capture_output=True, text=True, check=False
    )
    assert syntax.returncode == 0, syntax.stderr
    script = script_path.read_text(encoding="utf-8")
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    assert "trap cleanup EXIT" in code and "upgrade-check" in code
    assert "tmutil thinlocalsnapshots" in code
    assert "45" in code and "48" in code

    # Upgrade-check section retains per-tag coverage, snapshot thinning, free-space guard,
    # and bounds Cargo disk consumption via probe cache + pruning + debugless non-incremental probes.
    upgrade_match = re.search(
        r'(?ms)^step "updates from older releases.*?(?=^step ")',
        code,
    )
    assert upgrade_match is not None
    upgrade_block = upgrade_match.group(0)
    assert "thin_snapshots" in upgrade_block
    assert "require_free_gb 25" in upgrade_block
    assert "upgrade_check.OLDER_RELEASES" in upgrade_block
    assert "for tag in $UPGRADE_TAGS; do" in upgrade_block
    assert '--from "$tag"' in upgrade_block
    assert "--fetch-delta-seed" in upgrade_block
    assert "--test-engine-delta" in upgrade_block
    assert '--app-archive "$UPDATE"' in upgrade_block
    assert "CARGO_INCREMENTAL=0" in upgrade_block
    assert "CARGO_PROFILE_TEST_DEBUG=0" in upgrade_block
    assert "CARGO_INCREMENTAL=0" not in code[: upgrade_match.start()]
    assert "CARGO_PROFILE_TEST_DEBUG=0" not in code[: upgrade_match.start()]
    assert "--prune-cargo-target" in upgrade_block
    assert '--probe-cache "$UPGRADE_PROBE_CACHE"' in upgrade_block
    assert '--cargo-target "$UPGRADE_CARGO_TARGET"' in upgrade_block
    assert 'rm -rf "$OUT/upgrade-check" "$UPGRADE_CARGO_TARGET/debug"' in upgrade_block
    assert "desktop/src-tauri/target" not in upgrade_block

    # Temporary notarization zip is deleted immediately after successful app notarization.
    notarize_match = re.search(
        r'(?ms)^step "notarize app".*?(?=^step "portable zip")',
        code,
    )
    assert notarize_match is not None
    notarize_block = notarize_match.group(0)
    notarize_call = 'notarize "$OUT/notarize-app.zip" "$OUT/notary-app.json"'
    notarize_pos = notarize_block.find(notarize_call)
    assert notarize_pos != -1
    after_notarize = notarize_block[notarize_pos + len(notarize_call) :]
    assert 'rm -f "$OUT/notarize-app.zip"' in after_notarize
    after_portable = code[notarize_match.end() :]
    assert "notarize-app.zip" not in after_portable

    # Exit cleanup removes only the upgrade work dir and dedicated old-host debug target,
    # keeping the release target, probe cache, production Cargo target, and release inputs intact.
    assign_lines = [
        line
        for line in code.splitlines()
        if re.match(r"^(?:OUT|UPGRADE_CARGO_TARGET|UPGRADE_PROBE_CACHE)=", line)
    ]
    cleanup_match = re.search(r"(?ms)^cleanup\(\)\s*\{.*?^\}", code)
    assert cleanup_match is not None

    upgrade_work = tmp_path / "build/release-0.8.0-beta/upgrade-check/from-v0.7.4-beta"
    old_host_debug = tmp_path / "build/upgrade-check-target/debug/deps/old.d"
    old_host_release = tmp_path / "build/upgrade-check-target/release/engine-chunks"
    probe_cache_bin = tmp_path / "build/upgrade-probe-cache/v0.7.4-beta-parts"
    prod_target = tmp_path / "desktop/src-tauri/target/release/localsr-next"
    media_source = tmp_path / "build/lgpl-media/dist/corresponding-source/marker"
    extra_source = tmp_path / "build/extra-sources/rawpy-0.28.0.tar.gz"
    release_dmg = tmp_path / "build/release-0.8.0-beta/LocalSR-v0.8.0-beta-macOS-arm64.dmg"
    for path in (
        upgrade_work,
        old_host_debug,
        old_host_release,
        probe_cache_bin,
        prod_target,
        media_source,
        extra_source,
        release_dmg,
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"ok")

    harness = "\n".join(
        [
            "set -euo pipefail",
            'VERSION="0.8.0-beta"',
            *assign_lines,
            cleanup_match.group(0),
            "cleanup",
        ]
    )
    cleaned = subprocess.run(
        ["bash", "-c", harness], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert cleaned.returncode == 0, cleaned.stderr
    assert not (tmp_path / "build/release-0.8.0-beta/upgrade-check").exists()
    assert not (tmp_path / "build/upgrade-check-target/debug").exists()
    assert old_host_release.is_file()
    assert probe_cache_bin.is_file()
    assert prod_target.is_file()
    assert media_source.is_file()
    assert extra_source.is_file()
    assert release_dmg.is_file()


def test_verify_prepared_release_rejects_missing_last_published_version(tmp_path: Path) -> None:
    feed_path, folders = feed_with_every_target(tmp_path)
    missing_list = tmp_path / "previous-engine-files.txt"
    missing_list.write_text(
        "# Files earlier Windows releases placed in the engine folder.\n"
        "# Releases: 0.6.4-beta, 0.7.0-beta\n"
        "localsr-engine-id.txt\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="previous-engine-files.txt"):
        verify_prepared.verify_feed(
            feed_path,
            COMMIT,
            files=folders,
            release_version="1.2.3-beta",
            public_key=TEST_KEY.public_key,
            previous_engine_files=missing_list,
        )


def test_windows_cuda_upgrade_check_uses_d_drive_and_prunes_cargo_target_between_tags() -> None:
    workflow = (ROOT / ".github" / "workflows" / "windows-installers.yml").read_text(
        encoding="utf-8"
    )
    assert '--work "D:\\lsr-upgrade\\upgrade-check"' in workflow
    assert '--cargo-target "D:\\lsr-upgrade\\cargo-old"' in workflow
    assert "--prune-cargo-target" in workflow

    upgrade = load_script("upgrade_check")
    source = (ROOT / "scripts/upgrade_check.py").read_text(encoding="utf-8")
    assert "--prune-cargo-target" in source
    assert hasattr(upgrade, "_prune_old_cargo_target")


def test_previous_engine_files_add_records_release_version_and_passes_gate(tmp_path: Path) -> None:
    prev_mod = load_script("previous_engine_files")
    list_file = tmp_path / "previous-engine-files.txt"
    doc = tmp_path / "LocalSR-v0.7.4-beta-Windows-CPU-x86_64.engine-files.json"
    doc.write_text(
        json.dumps(
            {
                "version": "0.7.4-beta",
                "files": [{"path": "localsr-worker.exe", "size": 1, "sha256": "0" * 64}],
            }
        ),
        encoding="utf-8",
    )
    res = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/previous_engine_files.py"),
            "add",
            "--list",
            str(list_file),
            str(doc),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "0.7.4-beta" in prev_mod.read_releases(list_file)
    assert "localsr-worker.exe" in prev_mod.read_list(list_file)
    verify_prepared.check_previous_engine_files(
        "0.8.0-beta", list_path=list_file, older_releases=("v0.7.3-beta", "v0.7.4-beta")
    )
    with pytest.raises(ValueError, match="0.7.5-beta"):
        verify_prepared.check_previous_engine_files(
            "0.8.0-beta", list_path=list_file, older_releases=("v0.7.4-beta", "v0.7.5-beta")
        )


def test_upgrade_check_prune_removes_debug_and_keeps_release(tmp_path: Path) -> None:
    upgrade = load_script("upgrade_check")
    debug_bin = tmp_path / "debug" / "deps" / "old.pdb"
    triple_debug_bin = tmp_path / "x86_64-apple-darwin" / "debug" / "deps" / "old-x86.rlib"
    release_bin = tmp_path / "release" / "engine-chunks"
    debug_bin.parent.mkdir(parents=True)
    triple_debug_bin.parent.mkdir(parents=True)
    release_bin.parent.mkdir(parents=True)
    debug_bin.write_bytes(b"pdb")
    triple_debug_bin.write_bytes(b"rlib")
    release_bin.write_bytes(b"bin")

    upgrade._prune_old_cargo_target(tmp_path)

    assert not (tmp_path / "debug").exists()
    assert not (tmp_path / "x86_64-apple-darwin" / "debug").exists()
    assert release_bin.is_file()


def test_repository_previous_engine_files_covers_last_published_release() -> None:
    current_version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]["version"]
    verify_prepared.check_previous_engine_files(current_version)
    prev_mod = load_script("previous_engine_files")
    recorded = prev_mod.read_releases()
    assert {"0.7.2-beta", "0.7.3-beta", "0.7.4-beta"}.issubset(recorded)


def test_check_release_version_rejects_stale_previous_engine_files(tmp_path: Path) -> None:
    current_version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]["version"]
    metadata_files = [
        "pyproject.toml",
        "src/localsr/__init__.py",
        "README.md",
        "CHANGELOG.md",
        "docs/releasing.md",
        f"docs/releases/v{current_version}.md",
        "desktop/package.json",
        "desktop/package-lock.json",
        "desktop/src-tauri/Cargo.toml",
        "desktop/src-tauri/Cargo.lock",
        "desktop/src-tauri/tauri.conf.json",
        "desktop/src-tauri/resources/autopilot.json",
        "ci/tauri-targets.json",
        "ci/tauri-release-artifacts.json",
        "ci/public-beta-release.json",
        "ci/public-beta-readiness.json",
        "packaging/updates/production.pub",
        "packaging/windows/previous-engine-files.txt",
    ]
    for relative in metadata_files:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)

    release_version = load_script("check_release_version")
    stale_history = tmp_path / "packaging/windows/previous-engine-files.txt"
    stale_history.write_text(
        "# Files earlier Windows releases placed in the engine folder.\n"
        "# Releases: 0.7.1-beta\n"
        "localsr-engine-id.txt\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="previous-engine-files.txt"):
        release_version.check(f"v{current_version}", tmp_path)

    # Restoring the repository's history in the fixture makes the same check pass.
    shutil.copyfile(ROOT / "packaging/windows/previous-engine-files.txt", stale_history)
    assert release_version.check(f"v{current_version}", tmp_path) == current_version


def test_windows_installers_workflow_smokes_the_newest_update_and_keeps_regression_chains() -> None:
    workflow = (ROOT / ".github" / "workflows" / "windows-installers.yml").read_text(
        encoding="utf-8"
    )
    for tag in ("v0.6.4-beta", "v0.7.0-beta", "v0.7.1-beta"):
        assert f'"{tag}"' in workflow
    assert '--update-from $installers["v0.6.4-beta"] --update-from $installers["v0.7.0-beta"]' in (
        workflow
    )
    assert '--update-from $installers["v0.7.1-beta"]' in workflow
    # The newest older release is read from upgrade_check, so it moves with OLDER_RELEASES.
    assert "upgrade_check.older_releases_for('${{ matrix.id }}')[-1]" in workflow
    assert "--update-from $installers[$latest]" in workflow
    # And OLDER_RELEASES ends with the newest published Windows release.
    record = (ROOT / "packaging/windows/previous-engine-files.txt").read_text(encoding="utf-8")
    published = next(line for line in record.splitlines() if line.startswith("# Releases: "))
    newest = published.removeprefix("# Releases: ").split(", ")[-1]
    assert upgrade_check.older_releases_for("windows-x86_64-cpu")[-1] == f"v{newest}"


def test_upgrade_check_cuda_targets_skip_pre_070_withdrawn_releases() -> None:
    assert upgrade_check.CUDA_MIN_RELEASE == "v0.7.0-beta"
    assert upgrade_check.INTEL_MAC_MIN_RELEASE == "v0.8.0-beta"
    pre_07 = tuple(
        tag for tag in upgrade_check.OLDER_RELEASES if upgrade_check._older(tag, "v0.7.0-beta")
    )
    from_07 = tuple(
        tag for tag in upgrade_check.OLDER_RELEASES if not upgrade_check._older(tag, "v0.7.0-beta")
    )
    pre_08 = tuple(
        tag for tag in upgrade_check.OLDER_RELEASES if upgrade_check._older(tag, "v0.8.0-beta")
    )
    from_08 = tuple(
        tag for tag in upgrade_check.OLDER_RELEASES if not upgrade_check._older(tag, "v0.8.0-beta")
    )
    assert pre_07, "expected pre-0.7 releases in OLDER_RELEASES"
    assert "v0.6.4-beta" in pre_07
    assert "v0.7.0-beta" in from_07
    assert "v0.7.4-beta" in from_07
    assert "v0.7.4-beta" in pre_08
    assert "v0.8.0-beta" in from_08

    for entry in release_targets.targets():
        target_id = entry["id"]
        selected = upgrade_check.older_releases_for(target_id)
        if entry["update"]["backend"] == "cuda":
            assert selected == from_07, target_id
            assert all(tag not in selected for tag in pre_07), target_id
        elif entry["platform"] == "macos" and entry["architecture"] == "x86_64":
            assert selected == from_08, target_id
            assert all(tag not in selected for tag in pre_08), target_id
        else:
            assert selected == upgrade_check.OLDER_RELEASES, target_id


def test_upgrade_check_main_prints_withdrawn_skip_for_cuda_and_keeps_non_cuda(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.delenv("LOCALSR_ALL_OLDER_RELEASES", raising=False)
    pre_07 = [
        tag for tag in upgrade_check.OLDER_RELEASES if upgrade_check._older(tag, "v0.7.0-beta")
    ]
    from_07 = [
        tag for tag in upgrade_check.OLDER_RELEASES if not upgrade_check._older(tag, "v0.7.0-beta")
    ]

    def run_main_for(
        target_id: str,
        host_os_arch: tuple[str, str],
        worker_name: str,
        extra_args: list[str] | None = None,
    ) -> tuple[int, str, list[str], list[str]]:
        checked: list[str] = []
        fetched: list[str] = []
        engine = fake_engine(tmp_path / f"engine-{target_id}-{len(extra_args or [])}", worker_name)
        payload_dir = tmp_path / f"payload-{target_id}-{len(extra_args or [])}"
        payload_dir.mkdir()
        payload = engine_payload.prepare_for_target(
            target_id,
            payload_dir,
            engine=engine,
            release_version="9.9.9-beta",
            commit=COMMIT,
        )
        work = tmp_path / f"work-{target_id}-{len(extra_args or [])}"
        monkeypatch.setattr(upgrade_check, "_current_host_os_arch", lambda: host_os_arch)
        monkeypatch.setattr(
            upgrade_check,
            "check_from",
            lambda tag, *_a, **_kw: checked.append(tag) or [],
        )
        monkeypatch.setattr(
            upgrade_check,
            "fetch_release_seed",
            lambda tag, *_a, **_kw: (fetched.append(tag) or engine, None, None),
        )
        monkeypatch.setattr(
            upgrade_check,
            "check_delta_from",
            lambda *_a, **_kw: ([], None),
        )
        argv = [
            "upgrade_check.py",
            "--target",
            target_id,
            "--payload",
            str(payload),
            "--version",
            "9.9.9-beta",
            "--work",
            str(work),
            "--fetch-delta-seed",
            *(extra_args or []),
        ]
        monkeypatch.setattr(sys, "argv", argv)
        code = upgrade_check.main()
        return code, capsys.readouterr().out, checked, fetched

    # Windows CUDA skips pre-0.7 tags with an explicit line, checks bounded (oldest, newest)
    # by default, and sweeps all post-0.7 tags with --all-older-releases.
    code, out, checked, fetched = run_main_for(
        "windows-x86_64-cuda", ("windows", "x86_64"), "localsr-worker.exe"
    )
    assert code == 0
    assert checked == [from_07[0], from_07[-1]]
    assert fetched == [from_07[0], from_07[-1]]
    for tag in pre_07:
        assert any(
            tag in line and "skipped: CUDA assets withdrawn" in line for line in out.splitlines()
        ), f"missing withdrawn skip line for {tag}:\n{out}"
    for tag in from_07[1:-1]:
        assert any(
            tag in line and "covered by updater epoch" in line for line in out.splitlines()
        ), f"missing epoch skip line for {tag}:\n{out}"

    code_all, _, checked_all, fetched_all = run_main_for(
        "windows-x86_64-cuda",
        ("windows", "x86_64"),
        "localsr-worker.exe",
        extra_args=["--all-older-releases"],
    )
    assert code_all == 0
    assert checked_all == from_07
    assert fetched_all == from_07

    # Explicit --from on Linux CUDA also skips withdrawn pre-0.7 tags cleanly.
    code, out, checked, fetched = run_main_for(
        "linux-x86_64-cuda",
        ("linux", "x86_64"),
        "localsr-worker",
        extra_args=["--from", "v0.6.4-beta"],
    )
    assert code == 0
    assert checked == []
    assert fetched == []
    assert "v0.6.4-beta" in out and "skipped: CUDA assets withdrawn" in out

    # Non-CUDA target (Linux CPU) checks representative updater epochs + last 2 by default,
    # and checks every older release in OLDER_RELEASES with --all-older-releases.
    expected_cpu_bounded = list(upgrade_check.bounded_releases_for("linux-x86_64-cpu"))
    code, out, checked, fetched = run_main_for(
        "linux-x86_64-cpu", ("linux", "x86_64"), "localsr-worker"
    )
    assert code == 0
    assert checked == expected_cpu_bounded
    assert fetched == [
        t for t in expected_cpu_bounded if not upgrade_check._older(t, "v0.7.0-beta")
    ]
    assert "skipped: CUDA assets withdrawn" not in out

    code_cpu_all, _, checked_cpu_all, fetched_cpu_all = run_main_for(
        "linux-x86_64-cpu",
        ("linux", "x86_64"),
        "localsr-worker",
        extra_args=["--all-older-releases"],
    )
    assert code_cpu_all == 0
    assert checked_cpu_all == list(upgrade_check.OLDER_RELEASES)
    assert fetched_cpu_all == from_07

    # Intel Mac (x86_64) skips pre-0.8 tags, checks bounded (oldest, newest) by default,
    # and checks all v0.8.0-beta+ tags with --all-older-releases.
    pre_08 = [
        tag for tag in upgrade_check.OLDER_RELEASES if upgrade_check._older(tag, "v0.8.0-beta")
    ]
    from_08 = [
        tag for tag in upgrade_check.OLDER_RELEASES if not upgrade_check._older(tag, "v0.8.0-beta")
    ]
    code, out, checked, fetched = run_main_for(
        "macos-x86_64-cpu", ("macos", "x86_64"), "localsr-worker"
    )
    assert code == 0
    assert checked == [from_08[0], from_08[-1]]
    assert fetched == [from_08[0], from_08[-1]]
    for tag in pre_08:
        assert any(
            tag in line and "Intel Mac edition introduced in v0.8.0-beta" in line
            for line in out.splitlines()
        ), f"missing pre-0.8 Intel Mac skip line for {tag}:\n{out}"

    code_intel_all, _, checked_intel_all, fetched_intel_all = run_main_for(
        "macos-x86_64-cpu",
        ("macos", "x86_64"),
        "localsr-worker",
        extra_args=["--all-older-releases"],
    )
    assert code_intel_all == 0
    assert checked_intel_all == from_08
    assert fetched_intel_all == from_08

    # Explicit --from on Intel Mac also skips pre-0.8 tags cleanly.
    code, out, checked, fetched = run_main_for(
        "macos-x86_64-cpu",
        ("macos", "x86_64"),
        "localsr-worker",
        extra_args=["--from", "v0.7.4-beta"],
    )
    assert code == 0
    assert checked == []
    assert fetched == []
    assert "v0.7.4-beta" in out and "Intel Mac edition introduced in v0.8.0-beta" in out


def test_upgrade_check_fetch_release_seed_refuses_withdrawn_cuda_releases(
    tmp_path: Path, monkeypatch
) -> None:
    def fail_fetch(url: str, dest: Path) -> Path:
        raise AssertionError(f"unexpected network fetch: {url}")

    monkeypatch.setattr(upgrade_check, "_fetch_file", fail_fetch)
    for target_id in ("windows-x86_64-cuda", "linux-x86_64-cuda"):
        with pytest.raises(ValueError, match="CUDA assets withdrawn"):
            upgrade_check.fetch_release_seed("v0.6.4-beta", target_id, tmp_path / target_id)
    with pytest.raises(ValueError, match="Intel Mac edition introduced in v0.8.0-beta"):
        upgrade_check.fetch_release_seed("v0.7.4-beta", "macos-x86_64-cpu", tmp_path / "intel")


def test_workflow_upgrade_probe_cache_keys_use_target_older_releases() -> None:
    for rel in (
        ".github/workflows/windows-installers.yml",
        ".github/workflows/linux-appimages.yml",
        ".github/workflows/intel-mac-smoke.yml",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "upgrade_check.bounded_releases_for" in text, rel
        assert "upgrade_check.selected_releases_for" in text, rel
    for multi_target_wf in (
        ".github/workflows/windows-installers.yml",
        ".github/workflows/linux-appimages.yml",
    ):
        wf_text = (ROOT / multi_target_wf).read_text(encoding="utf-8")
        assert "-${{ matrix.id }}-" in wf_text, multi_target_wf


def test_upgrade_check_bounded_releases_and_cache_pruning(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("LOCALSR_ALL_OLDER_RELEASES", raising=False)
    # Multi-GB GPU backends and Intel Mac select (oldest_eligible, newest_eligible).
    for gpu_target, oldest in (
        ("windows-x86_64-cuda", "v0.7.0-beta"),
        ("linux-x86_64-rocm", "v0.4.0-beta"),
        ("macos-x86_64-cpu", "v0.8.0-beta"),
    ):
        bounded = upgrade_check.bounded_releases_for(gpu_target)
        assert bounded == (oldest, upgrade_check.OLDER_RELEASES[-1]), gpu_target

    # Candidate-version filtering applies BEFORE endpoint / last-2 selection.
    assert upgrade_check.bounded_releases_for(
        "windows-x86_64-cuda", candidate_version="0.8.3-beta"
    ) == ("v0.7.0-beta", "v0.8.2-beta")
    assert upgrade_check.bounded_releases_for(
        "linux-x86_64-rocm", candidate_version="0.8.3-beta"
    ) == ("v0.4.0-beta", "v0.8.2-beta")
    assert upgrade_check.bounded_releases_for(
        "macos-x86_64-cpu", candidate_version="0.8.3-beta"
    ) == ("v0.8.0-beta", "v0.8.2-beta")

    # selected_releases_for honors LOCALSR_ALL_OLDER_RELEASES=1.
    monkeypatch.setenv("LOCALSR_ALL_OLDER_RELEASES", "1")
    assert upgrade_check.selected_releases_for("linux-x86_64-cpu") == upgrade_check.OLDER_RELEASES
    monkeypatch.delenv("LOCALSR_ALL_OLDER_RELEASES", raising=False)
    assert upgrade_check.selected_releases_for("linux-x86_64-cpu") == (
        upgrade_check.bounded_releases_for("linux-x86_64-cpu")
    )

    # Tier A CPU/MPS/DirectML select every UPDATER_EPOCH_RELEASES boundary + last 2 tags.
    for tier_a in ("windows-x86_64-cpu", "linux-x86_64-cpu", "macos-arm64-mps"):
        bounded = upgrade_check.bounded_releases_for(tier_a)
        assert bounded[0] == upgrade_check.OLDER_RELEASES[0]
        assert bounded[-2:] == upgrade_check.OLDER_RELEASES[-2:]
        assert set(upgrade_check.UPDATER_EPOCH_RELEASES) <= set(bounded)
        assert len(bounded) < len(upgrade_check.OLDER_RELEASES)

    # Probe cache pruning removes unselected tag binaries while preserving selected ones
    # AND preserving unrelated non-probe files that happen to contain the host marker.
    host_os, host_arch = upgrade_check._current_host_os_arch()
    parts_hash = hashlib.sha256(upgrade_check.PROBE.read_bytes()).hexdigest()[:12]
    keep_file = tmp_path / f"v0.4.0-beta-parts-{host_os}-{host_arch}-{parts_hash}"
    stale_hash_file = tmp_path / f"v0.4.0-beta-parts-{host_os}-{host_arch}-000000000000"
    drop_file = tmp_path / f"v0.6.3-beta-parts-{host_os}-{host_arch}-{parts_hash}"
    other_arch = tmp_path / "v0.6.3-beta-parts-otheros-otherarch-abcdef012345"
    unrelated_report = tmp_path / f"diagnostics-{host_os}-{host_arch}-report.json"
    for f in (keep_file, stale_hash_file, drop_file, other_arch, unrelated_report):
        f.write_bytes(b"probe")
    upgrade_check._prune_unselected_probes(tmp_path, ("v0.4.0-beta", "v0.8.3-beta"))
    assert keep_file.is_file()
    assert not stale_hash_file.exists()
    assert not drop_file.exists()
    assert other_arch.is_file()
    assert unrelated_report.is_file()

    # Optional B-tier target falls back to newest published chunk-capable predecessor
    # while bounding missing-seed probes to O(1) (1 initial + MAX_BTIER_DELTA_FALLBACK_PROBES).
    orig_fetch_if_present = upgrade_check.fetch_release_seed_if_present
    delta_checked: list[str] = []
    seed_attempts: list[str] = []
    engine = fake_engine(tmp_path / "btier-engine", "localsr-worker.exe")
    payload_dir = tmp_path / "btier-payload"
    payload_dir.mkdir()
    payload = engine_payload.prepare_for_target(
        "windows-x86_64-rocm",
        payload_dir,
        engine=engine,
        release_version="0.8.4-beta",
        commit=COMMIT,
    )
    monkeypatch.setattr(upgrade_check, "_current_host_os_arch", lambda: ("windows", "x86_64"))
    monkeypatch.setattr(upgrade_check, "check_from", lambda *_a, **_kw: [])

    def track_fetch(tag: str, *_a: object, **_kw: object):
        seed_attempts.append(tag)
        return (engine, None, None) if tag == "v0.8.2-beta" else None

    monkeypatch.setattr(upgrade_check, "fetch_release_seed_if_present", track_fetch)
    monkeypatch.setattr(
        upgrade_check,
        "check_delta_from",
        lambda tag, *_a, **_kw: (delta_checked.append(tag) or [], None),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "upgrade_check.py",
            "--target",
            "windows-x86_64-rocm",
            "--payload",
            str(payload),
            "--version",
            "0.8.4-beta",
            "--work",
            str(tmp_path / "btier-work"),
            "--fetch-delta-seed",
        ],
    )
    assert upgrade_check.main() == 0
    assert delta_checked == ["v0.8.2-beta"]

    # When no predecessor ever published the B-tier target, fetch attempts stay O(1) bounded.
    seed_attempts.clear()
    delta_checked.clear()
    monkeypatch.setattr(
        upgrade_check,
        "fetch_release_seed_if_present",
        lambda tag, *_a, **_kw: seed_attempts.append(tag) and None,
    )
    assert upgrade_check.main() == 0
    assert delta_checked == []
    assert len(seed_attempts) <= 1 + upgrade_check.MAX_BTIER_DELTA_FALLBACK_PROBES

    # Explicit `--from <upper> --btier-delta-fallback` on Intel Mac (`macos-x86_64-cpu`, whose
    # bounded endpoints are `(v0.8.0-beta, v0.8.3-beta)`) must NOT fall back onto `v0.8.0-beta`
    # (already tested in its own iteration), and `target_id` pruning must never touch another
    # architecture's probes in a shared local cache.
    intel_engine = fake_engine(tmp_path / "intel-engine", "localsr-worker")
    intel_payload_dir = tmp_path / "intel-payload"
    intel_payload_dir.mkdir()
    intel_payload = engine_payload.prepare_for_target(
        "macos-x86_64-cpu",
        intel_payload_dir,
        engine=intel_engine,
        release_version="0.8.4-beta",
        commit=COMMIT,
    )
    monkeypatch.setattr(upgrade_check, "_current_host_os_arch", lambda: ("macos", "x86_64"))
    seed_attempts.clear()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "upgrade_check.py",
            "--target",
            "macos-x86_64-cpu",
            "--payload",
            str(intel_payload),
            "--version",
            "0.8.4-beta",
            "--work",
            str(tmp_path / "btier-from-work"),
            "--fetch-delta-seed",
            "--btier-delta-fallback",
            "--from",
            "v0.8.3-beta",
        ],
    )
    assert upgrade_check.main() == 0
    assert seed_attempts == ["v0.8.3-beta", "v0.8.2-beta", "v0.8.1-beta"]

    shared_cache = tmp_path / "shared-mac-probe-cache"
    shared_cache.mkdir()
    arm_old = shared_cache / "v0.4.0-beta-parts-macos-aarch64-112233445566"
    x86_old = shared_cache / f"v0.7.9-beta-parts-macos-x86_64-{parts_hash}"
    x86_stale_gen = shared_cache / "v0.8.0-beta-parts-macos-x86_64-000000000000"
    x86_keep = shared_cache / f"v0.8.0-beta-parts-macos-x86_64-{parts_hash}"
    x86_orphan_tmp = shared_cache / f".v0.8.0-beta-parts-macos-x86_64-{parts_hash}.99999999.tmp"
    x86_live_tmp = shared_cache / f".v0.8.0-beta-parts-macos-x86_64-{parts_hash}.{os.getpid()}.tmp"
    arm_orphan_tmp = shared_cache / f".v0.8.0-beta-parts-macos-aarch64-{parts_hash}.99999999.tmp"
    foreign_tmp = shared_cache / ".unrelated-marker.99999999.tmp"
    x86_leased = shared_cache / f"v0.7.4-beta-parts-macos-x86_64-{parts_hash}"
    x86_other_worktree_leased = shared_cache / "v0.8.0-beta-parts-macos-x86_64-ffffffffffff"
    x86_live_lease = shared_cache / f".active-check-macos-x86_64-{os.getpid()}.lease"
    x86_dead_lease = shared_cache / ".active-check-macos-x86_64-99999999.lease"
    for p in (
        arm_old,
        x86_old,
        x86_stale_gen,
        x86_keep,
        x86_leased,
        x86_other_worktree_leased,
        x86_orphan_tmp,
        x86_live_tmp,
        arm_orphan_tmp,
        foreign_tmp,
    ):
        p.write_bytes(b"probe")
    x86_live_lease.write_text(
        f"v0.7.4-beta\n{x86_other_worktree_leased.name}\n",
        encoding="utf-8",
    )
    x86_dead_lease.write_text("v0.6.3-beta\n", encoding="utf-8")
    monkeypatch.setattr(upgrade_check, "_current_host_os_arch", lambda: ("macos", "aarch64"))
    upgrade_check._prune_unselected_probes(
        shared_cache, ("v0.8.0-beta",), target_id="macos-x86_64-cpu"
    )
    assert arm_old.is_file()
    assert arm_orphan_tmp.is_file()
    assert foreign_tmp.is_file()
    assert x86_live_tmp.is_file()
    assert x86_live_lease.is_file()
    assert x86_leased.is_file()
    assert x86_other_worktree_leased.is_file()
    assert x86_keep.is_file()
    assert not x86_dead_lease.exists()
    assert not x86_orphan_tmp.exists()
    assert not x86_stale_gen.exists()
    assert not x86_old.exists()

    # Upfront probe-cache pruning runs before `candidate_feed()` so early failures still
    # leave `--probe-cache` bounded for CI `if: always()` cache saves.
    early_cache = tmp_path / "early-fail-cache"
    early_cache.mkdir()
    stale_before_fail = early_cache / f"v0.6.3-beta-parts-macos-x86_64-{parts_hash}"
    stale_before_fail.write_bytes(b"probe")
    monkeypatch.setattr(upgrade_check, "_current_host_os_arch", lambda: ("macos", "x86_64"))

    def boom_feed(*_a: object, **_kw: object):
        raise RuntimeError("simulated early candidate_feed failure")

    monkeypatch.setattr(upgrade_check, "candidate_feed", boom_feed)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "upgrade_check.py",
            "--target",
            "macos-x86_64-cpu",
            "--payload",
            str(intel_payload),
            "--version",
            "9.9.9-beta",
            "--work",
            str(tmp_path / "early-fail-work"),
            "--probe-cache",
            str(early_cache),
        ],
    )
    with pytest.raises(RuntimeError, match="simulated early candidate_feed failure"):
        upgrade_check.main()
    assert not stale_before_fail.exists()

    # Cross-platform delta checks (`--skip-parts-check` on macos-aarch64 host targeting
    # linux-x86_64-cpu) and CARGO_BUILD_TARGET overrides must lease and prune the compiled
    # probe binary's `(os, arch)` namespace rather than `(target_os, target_arch)`.
    monkeypatch.setattr(upgrade_check, "_current_host_os_arch", lambda: ("macos", "aarch64"))
    monkeypatch.setenv("CARGO_BUILD_TARGET", "x86_64-apple-darwin")
    assert upgrade_check._probe_binary_os_arch() == ("macos", "x86_64")
    monkeypatch.delenv("CARGO_BUILD_TARGET", raising=False)
    assert upgrade_check._probe_binary_os_arch() == ("macos", "aarch64")

    cross_cache = tmp_path / "cross-platform-cache"
    cross_cache.mkdir()
    delta_hash = hashlib.sha256(upgrade_check.DELTA_PROBE.read_bytes()).hexdigest()[:12]
    host_stale_delta = cross_cache / f"v0.7.1-beta-delta-macos-aarch64-{delta_hash}"
    target_foreign_delta = cross_cache / f"v0.7.1-beta-delta-linux-x86_64-{delta_hash}"
    host_stale_delta.write_bytes(b"probe")
    target_foreign_delta.write_bytes(b"probe")
    observed_leases: list[tuple[str, str]] = []

    def inspect_lease_on_delta(tag: str, *_a: object, **_kw: object):
        lease_p = upgrade_check._probe_lease_path(cross_cache, "macos", "aarch64")
        assert lease_p.is_file()
        observed_leases.append((tag, lease_p.read_text(encoding="utf-8")))
        return ([], None)

    linux_engine = fake_engine(tmp_path / "linux-cross-engine", "localsr-worker")
    linux_payload_dir = tmp_path / "linux-cross-payload"
    linux_payload_dir.mkdir()
    linux_payload = engine_payload.prepare_for_target(
        "linux-x86_64-cpu",
        linux_payload_dir,
        engine=linux_engine,
        release_version="0.8.4-beta",
        commit=COMMIT,
    )
    monkeypatch.setattr(
        upgrade_check,
        "candidate_feed",
        lambda *a, **kw: (tmp_path / "f", tmp_path, {"feed_key": "k"}),
    )
    monkeypatch.setattr(
        upgrade_check,
        "fetch_release_seed_if_present",
        lambda *_a, **_kw: (linux_engine, None, None),
    )
    monkeypatch.setattr(upgrade_check, "check_delta_from", inspect_lease_on_delta)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "upgrade_check.py",
            "--target",
            "linux-x86_64-cpu",
            "--payload",
            str(linux_payload),
            "--version",
            "0.8.4-beta",
            "--work",
            str(tmp_path / "cross-work"),
            "--probe-cache",
            str(cross_cache),
            "--skip-parts-check",
            "--fetch-delta-seed",
        ],
    )
    assert upgrade_check.main() == 0
    assert observed_leases
    assert f"v0.8.3-beta-delta-macos-aarch64-{delta_hash}" in observed_leases[0][1]
    assert not host_stale_delta.exists()
    assert target_foreign_delta.is_file()

    # Concurrent `_prune_unselected_probes` vs `_leased_probe_binary` interleaving: a concurrent
    # check entering `_leased_probe_binary` while `_prune_unselected_probes` is past its lease
    # snapshot must block on `_probe_cache_lock` until pruning finishes rather than observing
    # `cached.is_file() == True` right before `unlink`.
    import threading as _threading

    race_cache = tmp_path / "race-probe-cache"
    race_cache.mkdir()
    contested = upgrade_check._probe_cache_path(
        race_cache, "v0.6.3-beta", "parts", upgrade_check.PROBE
    )
    contested.write_bytes(b"old-cached-probe")
    rebuilt_src = tmp_path / "rebuilt-probe-bin"
    rebuilt_src.write_bytes(b"fresh-rebuilt-probe")

    snapshot_taken = _threading.Event()
    worker_attempted = _threading.Event()
    orig_active_leased = upgrade_check._active_leased_probe_names
    rebuilt_calls = 0

    def hooked_active_leased(*a: object, **kw: object):
        res = orig_active_leased(*a, **kw)
        if not snapshot_taken.is_set():
            snapshot_taken.set()
            worker_attempted.wait(timeout=0.15)
        return res

    monkeypatch.setattr(upgrade_check, "_active_leased_probe_names", hooked_active_leased)
    monkeypatch.setattr(
        upgrade_check,
        "_checkout",
        lambda _t, src: (src / "desktop/src-tauri").mkdir(parents=True, exist_ok=True),
    )
    monkeypatch.setattr(upgrade_check, "_inject_probe", lambda *_a: None)
    monkeypatch.setattr(
        upgrade_check,
        "_run",
        lambda *_a, **_kw: json.dumps(
            {
                "reason": "compiler-artifact",
                "target": {"kind": ["lib"]},
                "profile": {"test": True},
                "executable": str(rebuilt_src),
            }
        ),
    )

    observed_bytes: list[bytes] = []
    worker_errors: list[BaseException] = []

    def concurrent_reader() -> None:
        snapshot_taken.wait(timeout=2.0)
        worker_attempted.set()
        try:
            with upgrade_check._leased_probe_binary(
                "v0.6.3-beta",
                "parts",
                upgrade_check.PROBE,
                tmp_path / "race-work",
                tmp_path / "race-cargo",
                race_cache,
            ) as leased_bin:
                nonlocal rebuilt_calls
                rebuilt_calls += 1
                observed_bytes.append(leased_bin.read_bytes())
        except BaseException as exc:
            worker_errors.append(exc)

    reader_thread = _threading.Thread(target=concurrent_reader)
    reader_thread.start()
    upgrade_check._prune_unselected_probes(race_cache, ("v0.8.3-beta",))
    reader_thread.join(timeout=5.0)
    monkeypatch.setattr(upgrade_check, "_active_leased_probe_names", orig_active_leased)
    assert not worker_errors, worker_errors
    assert observed_bytes == [b"fresh-rebuilt-probe"]
    assert contested.is_file()

    # Concurrent cold-cache miss on Windows: if Process 1 already published and started running
    # `cached` while Process 2 was compiling, Process 2 must reuse `cached` and clean up `staged`
    # without calling `os.replace()` over the running executable (`PermissionError` on Windows),
    # and sibling cleanup must preserve non-probe files sharing the `{tag}-{kind}-{os}-{arch}-` prefix.
    cold_cache = tmp_path / "cold-miss-cache"
    cold_cache.mkdir()
    probe_os, probe_arch = upgrade_check._probe_binary_os_arch()
    non_probe_prefixed = cold_cache / f"v0.7.0-beta-parts-{probe_os}-{probe_arch}-diagnostics.txt"
    stale_hash_sibling = cold_cache / f"v0.7.0-beta-parts-{probe_os}-{probe_arch}-000000000000"
    non_probe_prefixed.write_text("keep-diagnostics", encoding="utf-8")
    stale_hash_sibling.write_bytes(b"stale-hash-probe")
    cold_target = upgrade_check._probe_cache_path(
        cold_cache, "v0.7.0-beta", "parts", upgrade_check.PROBE
    )
    orig_copyfile = shutil.copyfile

    def simulate_winner_during_stage(
        src: str | os.PathLike[str],
        dst: str | os.PathLike[str],
        *,
        follow_symlinks: bool = True,
    ) -> str | os.PathLike[str]:
        res = orig_copyfile(src, dst, follow_symlinks=follow_symlinks)
        if Path(dst).parent == cold_cache:
            cold_target.write_bytes(b"already-published-and-running")
        return res

    orig_replace = os.replace

    def forbid_replace_over_running_exe(
        src: str | os.PathLike[str], dst: str | os.PathLike[str]
    ) -> None:
        if Path(dst) == cold_target and cold_target.is_file():
            raise PermissionError("WinError 5: Access is denied on running executable")
        orig_replace(src, dst)

    monkeypatch.setattr(shutil, "copyfile", simulate_winner_during_stage)
    monkeypatch.setattr(os, "replace", forbid_replace_over_running_exe)
    reused = upgrade_check._ensure_probe_binary(
        "v0.7.0-beta",
        "parts",
        upgrade_check.PROBE,
        tmp_path / "cold-work",
        tmp_path / "cold-cargo",
        cold_cache,
    )
    monkeypatch.setattr(shutil, "copyfile", orig_copyfile)
    monkeypatch.setattr(os, "replace", orig_replace)
    assert reused == cold_target
    assert reused.read_bytes() == b"already-published-and-running"
    assert non_probe_prefixed.is_file()
    assert not stale_hash_sibling.exists()
    assert not list(cold_cache.glob("*.tmp"))

    # If a live PID's `.lease` raises OSError when read, pruning must fail closed (skip
    # unlinking published binaries) rather than treating the live process as holding 0 leases.
    unreadable_cache = tmp_path / "unreadable-lease-cache"
    unreadable_cache.mkdir()
    protected_probe = upgrade_check._probe_cache_path(
        unreadable_cache, "v0.6.1-beta", "parts", upgrade_check.PROBE
    )
    protected_probe.write_bytes(b"leased-by-unreadable-peer")
    live_lease = unreadable_cache / f".active-check-{probe_os}-{probe_arch}-{os.getpid()}.lease"
    live_lease.write_text(f"{protected_probe.name}\n", encoding="utf-8")
    orig_read_text = Path.read_text

    def fail_on_live_lease(
        self: Path, encoding: str | None = None, errors: str | None = None
    ) -> str:
        if self == live_lease:
            raise PermissionError("simulated sharing violation on live lease")
        return orig_read_text(self, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", fail_on_live_lease)
    upgrade_check._prune_unselected_probes(unreadable_cache, ("v0.8.3-beta",))
    with pytest.raises(PermissionError, match="simulated sharing violation"):
        with upgrade_check._leased_probe_binary(
            "v0.8.3-beta",
            "parts",
            upgrade_check.PROBE,
            tmp_path / "unreadable-work",
            tmp_path / "unreadable-cargo",
            unreadable_cache,
        ):
            pass
    monkeypatch.setattr(Path, "read_text", orig_read_text)
    assert protected_probe.is_file()
    assert live_lease.read_text(encoding="utf-8") == f"{protected_probe.name}\n"

    # And if reading own `.lease` fails during release (`finally:`), `_leased_probe_binary`
    # keeps `live_lease` intact rather than unlinking other active reservations.
    monkeypatch.setattr(
        upgrade_check,
        "_ensure_probe_binary",
        lambda *_a, **_kw: protected_probe,
    )
    with upgrade_check._leased_probe_binary(
        "v0.8.3-beta",
        "parts",
        upgrade_check.PROBE,
        tmp_path / "unreadable-release-work",
        tmp_path / "unreadable-release-cargo",
        unreadable_cache,
    ):
        monkeypatch.setattr(Path, "read_text", fail_on_live_lease)
    monkeypatch.setattr(Path, "read_text", orig_read_text)
    assert live_lease.is_file()
    assert protected_probe.name in live_lease.read_text(encoding="utf-8")

    # Overlapping in-process reservations for the SAME probe (and `main()`'s top-level
    # `_probe_lease_reservation`) are reference-counted so the first holder's exit never
    # removes the second holder's active reservation.
    ref_cache = tmp_path / "refcount-lease-cache"
    ref_cache.mkdir()
    ref_lease = upgrade_check._probe_lease_path(ref_cache, probe_os, probe_arch)
    monkeypatch.setattr(
        upgrade_check,
        "_ensure_probe_binary",
        lambda *_a, **_kw: protected_probe,
    )
    with upgrade_check._leased_probe_binary(
        "v0.8.3-beta",
        "parts",
        upgrade_check.PROBE,
        tmp_path / "ref1-work",
        tmp_path / "ref1-cargo",
        ref_cache,
    ):
        with upgrade_check._leased_probe_binary(
            "v0.8.3-beta",
            "parts",
            upgrade_check.PROBE,
            tmp_path / "ref2-work",
            tmp_path / "ref2-cargo",
            ref_cache,
        ):
            assert ref_lease.is_file()
        assert ref_lease.is_file(), "outer holder reservation lost when inner holder exited"
    assert not ref_lease.exists()

    # Failed `_write_probe_lease` during acquisition must NOT leak phantom refcounts into
    # `_LOCAL_PROBE_LEASE_COUNTS`, and external pre-existing lease lines must stay on disk
    # without remaining cached in `_LOCAL_PROBE_LEASE_COUNTS` after in-process holders exit.
    orig_write_lease = upgrade_check._write_probe_lease
    monkeypatch.setattr(
        upgrade_check,
        "_write_probe_lease",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("simulated lease write failure")),
    )
    with pytest.raises(OSError, match="simulated lease write failure"):
        with upgrade_check._probe_lease_reservation(
            ref_cache, probe_os, probe_arch, {"unacquired-probe"}
        ):
            pass
    monkeypatch.setattr(upgrade_check, "_write_probe_lease", orig_write_lease)
    assert Path(os.path.realpath(ref_lease)) not in upgrade_check._LOCAL_PROBE_LEASE_COUNTS

    ref_lease.write_text("external-preexisting-probe\n", encoding="utf-8")
    with upgrade_check._probe_lease_reservation(
        ref_cache, probe_os, probe_arch, {"transient-inproc-probe"}
    ):
        assert set(ref_lease.read_text(encoding="utf-8").splitlines()) == {
            "external-preexisting-probe",
            "transient-inproc-probe",
        }
    assert ref_lease.read_text(encoding="utf-8") == "external-preexisting-probe\n"
    assert Path(os.path.realpath(ref_lease)) not in upgrade_check._LOCAL_PROBE_LEASE_COUNTS
    ref_lease.unlink()
    with upgrade_check._probe_lease_reservation(
        ref_cache, probe_os, probe_arch, {"fresh-inproc-probe"}
    ):
        assert ref_lease.read_text(encoding="utf-8") == "fresh-inproc-probe\n"
    assert not ref_lease.exists()

    # Non-LIFO exit order of overlapping reservations for an inherited pre-existing external
    # lease entry must preserve the external entry on disk after both holders exit.
    ref_lease.write_text("inherited-nonlifo-probe\n", encoding="utf-8")
    cm_a = upgrade_check._probe_lease_reservation(
        ref_cache, probe_os, probe_arch, {"inherited-nonlifo-probe"}
    )
    cm_b = upgrade_check._probe_lease_reservation(
        ref_cache, probe_os, probe_arch, {"inherited-nonlifo-probe"}
    )
    cm_a.__enter__()
    cm_b.__enter__()
    cm_a.__exit__(None, None, None)
    assert ref_lease.read_text(encoding="utf-8") == "inherited-nonlifo-probe\n"
    cm_b.__exit__(None, None, None)
    assert ref_lease.read_text(encoding="utf-8") == "inherited-nonlifo-probe\n"
    assert Path(os.path.realpath(ref_lease)) not in upgrade_check._LOCAL_PROBE_EXTERNAL_LEASES

    # Even if `Path.is_file()` returns False on a metadata PermissionError (Python 3.14+),
    # `_active_leased_probe_names` and `_probe_lease_reservation` fail closed via `_read_lease_lines`.
    orig_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda _self: False)
    monkeypatch.setattr(Path, "read_text", fail_on_live_lease)
    assert (
        upgrade_check._active_leased_probe_names(unreadable_cache, probe_os, probe_arch, "a", "b")
        is None
    )
    monkeypatch.setattr(Path, "is_file", orig_is_file)
    monkeypatch.setattr(Path, "read_text", orig_read_text)

    # Optional B-tier `fetch_release_seed_if_present` returns None ONLY when the initial
    # engine_manifest returns HTTP 404; once engine_manifest exists, a 404 on engine_files
    # (or parts / app archive) must raise HTTPError instead of concealing a partial release.
    import io as _io
    import urllib.error as _urlerr
    from email.message import Message as _Message

    fetch_calls: list[str] = []

    def fake_fetch_missing_manifest(url: str, dest: Path) -> Path:
        fetch_calls.append(url)
        raise _urlerr.HTTPError(url, 404, "Not Found", hdrs=_Message(), fp=_io.BytesIO())

    monkeypatch.setattr(upgrade_check, "fetch_release_seed_if_present", orig_fetch_if_present)
    monkeypatch.setattr(upgrade_check, "_fetch_file", fake_fetch_missing_manifest)
    assert (
        upgrade_check.fetch_release_seed_if_present(
            "v0.8.3-beta", "macos-x86_64-cpu", tmp_path / "seed-missing-manifest"
        )
        is None
    )
    assert len(fetch_calls) == 1

    def fake_fetch_partial_release(url: str, dest: Path) -> Path:
        if url.endswith(".engine-payload.json"):
            dest.write_text('{"parts": []}', encoding="utf-8")
            return dest
        raise _urlerr.HTTPError(url, 404, "Not Found", hdrs=_Message(), fp=_io.BytesIO())

    monkeypatch.setattr(upgrade_check, "_fetch_file", fake_fetch_partial_release)
    with pytest.raises(_urlerr.HTTPError) as exc_info:
        upgrade_check.fetch_release_seed_if_present(
            "v0.8.3-beta", "macos-x86_64-cpu", tmp_path / "seed-partial-release"
        )
    assert exc_info.value.code == 404


def test_upgrade_check_updater_epochs_cover_git_history() -> None:
    updater_keywords = (
        "updates",
        "engine_chunks",
        "chunk",
        "engine_files",
        "engine_payload",
        "engine_manager",
        "update_storage",
        "app_archive_engine",
        "macos_bundle_installer",
        "verified_dir",
        "free_space",
        "disk_room",
        "regular_file",
        "downloads",
    )
    test_only_suffixes = ("tests.rs", "test_fixture.rs", "test_signing.rs")

    def epoch_signature(ls_tree_output: str) -> str:
        return "\n".join(
            line
            for line in ls_tree_output.splitlines()
            if any(k in line for k in updater_keywords)
            and not any(line.endswith(sfx) for sfx in test_only_suffixes)
        )

    # Synthetic check (always runs even on shallow clones): changing only
    # macos_bundle_installer.rs or verified_dir.rs must produce a distinct epoch signature,
    # whereas changing a test-only helper must not.
    base_tree = (
        "100644 blob aaaa\tdesktop/src-tauri/src/macos_bundle_installer.rs\n"
        "100644 blob bbbb\tdesktop/src-tauri/src/verified_dir.rs\n"
        "100644 blob cccc\tdesktop/src-tauri/src/app_archive_engine/test_fixture.rs\n"
    )
    bundle_changed = base_tree.replace("aaaa", "1111")
    verified_changed = base_tree.replace("bbbb", "2222")
    fixture_only_changed = base_tree.replace("cccc", "3333")
    assert epoch_signature(bundle_changed) != epoch_signature(base_tree)
    assert epoch_signature(verified_changed) != epoch_signature(base_tree)
    assert epoch_signature(fixture_only_changed) == epoch_signature(base_tree)

    epoch_set = set(upgrade_check.UPDATER_EPOCH_RELEASES)
    assert epoch_set <= set(upgrade_check.OLDER_RELEASES)

    # Every release tag in OLDER_RELEASES must exist in git when release tags are present
    # (skipping cleanly on tagless / `.git`-less trees such as `lsr-gated` syncs on `ddp`
    # while still failing hard if only some tags exist), and every non-test updater/chunk
    # Rust epoch must be represented in UPDATER_EPOCH_RELEASES.
    tag_checks = [
        subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--verify", f"{tag}^{{tree}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        for tag in upgrade_check.OLDER_RELEASES
    ]
    if all(res.returncode != 0 for res in tag_checks):
        pytest.skip("git release tags not present in this checkout")

    epochs: list[list[str]] = []
    prev_sig: str | None = None
    for tag in upgrade_check.OLDER_RELEASES:
        res = subprocess.run(
            ["git", "-C", str(ROOT), "ls-tree", "-r", tag, "--", "desktop/src-tauri/src"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"missing git tag in OLDER_RELEASES: {tag}\n{res.stderr}"
        sig = epoch_signature(res.stdout)
        if sig != prev_sig:
            epochs.append([tag])
            prev_sig = sig
        else:
            epochs[-1].append(tag)

    for group in epochs:
        assert epoch_set & set(group), (
            f"Updater/chunk code changed at {group[0]} (run {group}), "
            f"but none of {group} is listed in upgrade_check.UPDATER_EPOCH_RELEASES"
        )


def _registry_with_btier_target(tmp_path: Path, monkeypatch) -> Path:
    import release_targets as rt_mod

    registry = json.loads((ROOT / "ci" / "tauri-targets.json").read_text(encoding="utf-8"))
    registry["targets"].append(
        {
            "id": "windows-arm64-qnn",
            "tier": "B",
            "labs": True,
            "portable_zip": True,
            "platform": "windows",
            "architecture": "arm64",
            "backend": "QNN",
            "index": "cpu",
            "suffix": "Windows-QNN-arm64.exe",
            "signing": "unsigned-direct-installer",
            "scratch_peak_gib": 20,
            "update": {"backend": "qnn", "kind": "native"},
        }
    )
    path = tmp_path / "btier-targets.json"
    path.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setattr(release_targets, "REGISTRY", path)
    monkeypatch.setattr(rt_mod, "REGISTRY", path)
    return path


def test_btier_registry_tier_validation_required_targets_and_artifact_entries(
    tmp_path: Path, monkeypatch
) -> None:
    # Default registry has Tier A targets plus windows-x86_64-rocm, linux-x86_64-xpu,
    # linux-x86_64-cuda12-legacy, windows-x86_64-xpu and macos-x86_64-cpu as Tier B (Labs).
    assert [t["id"] for t in release_targets.optional_targets()] == [
        "windows-x86_64-rocm",
        "linux-x86_64-xpu",
        "linux-x86_64-cuda12-legacy",
        "windows-x86_64-xpu",
        "macos-x86_64-cpu",
    ]
    assert "linux-x86_64-xpu" not in [t["id"] for t in release_targets.required_targets()]
    assert "linux-x86_64-cuda12-legacy" not in [t["id"] for t in release_targets.required_targets()]
    assert "windows-x86_64-xpu" not in [t["id"] for t in release_targets.required_targets()]
    assert "windows-x86_64-rocm" not in [t["id"] for t in release_targets.required_targets()]
    assert [
        t["id"] for t in release_targets.matrix("windows", "1.2.3-beta", tier="B")["include"]
    ] == ["windows-x86_64-rocm", "windows-x86_64-xpu"]
    assert "macos-x86_64-cpu" not in [t["id"] for t in release_targets.required_targets()]
    assert [
        t["id"] for t in release_targets.matrix("linux", "1.2.3-beta", tier="B")["include"]
    ] == ["linux-x86_64-xpu", "linux-x86_64-cuda12-legacy"]
    assert "linux-x86_64-xpu" not in [
        t["id"] for t in release_targets.matrix("linux", "1.2.3-beta", tier="A")["include"]
    ]
    assert "XPU" in engine_payload.BACKENDS

    path = _registry_with_btier_target(tmp_path, monkeypatch)
    all_ids = [t["id"] for t in release_targets.targets()]
    req_ids = [t["id"] for t in release_targets.required_targets()]
    feed_ids = [t["id"] for t in release_targets.feed_targets()]
    req_feed_ids = [t["id"] for t in release_targets.required_feed_targets()]
    assert "windows-arm64-qnn" in all_ids
    assert "windows-arm64-qnn" not in req_ids
    assert "windows-arm64-qnn" in feed_ids
    assert "windows-arm64-qnn" not in req_feed_ids

    artifacts = {item["id"]: item for item in release_targets.artifact_entries("1.2.3-beta")}
    assert artifacts["windows-arm64-qnn"]["optional"] is True
    assert artifacts["windows-arm64-qnn"]["tier"] == "B"
    assert "optional" not in artifacts["linux-x86_64-cpu"]

    assert [
        t["id"] for t in release_targets.matrix("windows", "1.2.3-beta", tier="B")["include"]
    ] == ["windows-x86_64-rocm", "windows-x86_64-xpu", "windows-arm64-qnn"]
    assert "windows-arm64-qnn" not in [
        t["id"] for t in release_targets.matrix("windows", "1.2.3-beta", tier="A")["include"]
    ]

    bad = json.loads(path.read_text(encoding="utf-8"))
    bad["targets"][-1]["tier"] = "C"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="tier"):
        release_targets.targets()


def test_btier_verify_prepared_release_requires_all_a_and_allows_optional_b(
    tmp_path: Path, monkeypatch
) -> None:
    _registry_with_btier_target(tmp_path, monkeypatch)
    manifest_data = {
        "schema_version": 1,
        "version": "1.2.3-beta",
        "artifacts": release_targets.artifact_entries("1.2.3-beta"),
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest_data), encoding="utf-8")
    prev_list = tmp_path / "previous-engine-files.txt"
    latest_prev = upgrade_check.OLDER_RELEASES[-1].removeprefix("v")
    prev_list.write_text(f"# Releases: {latest_prev}\nlocalsr-engine-id.txt\n", encoding="utf-8")

    def write_prepared(folder: Path, installer_ids: list[str], source_ids: list[str]) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        payload = folder / "payload.bin"
        payload.write_bytes(b"ok")
        digest = hashlib.sha256(b"ok").hexdigest()
        index = {
            "repository_commit": COMMIT,
            "version": "1.2.3-beta",
            "installers": [{"id": tid} for tid in installer_ids],
            "source_matrix": {tid: "source.tar.gz" for tid in source_ids},
            "public_assets": [{"filename": "payload.bin", "sha256": digest, "size": 2}],
        }
        (folder / "release-index.json").write_text(json.dumps(index), encoding="utf-8")
        (folder / "SHA256SUMS").write_text(f"{digest}  payload.bin\n", encoding="utf-8")
        (folder / "release-files.txt").write_text(
            "\n".join(str(folder / n) for n in ("payload.bin", "SHA256SUMS", "release-index.json"))
            + "\n",
            encoding="utf-8",
        )

    a_ids = [t["id"] for t in release_targets.required_targets()]
    all_ids = [t["id"] for t in release_targets.targets()]

    # All A without B passes.
    a_only = tmp_path / "a-only"
    write_prepared(a_only, a_ids, a_ids)
    verify_prepared.verify(a_only, manifest_path, COMMIT, previous_engine_files=prev_list)

    # All A plus B (with source) passes. The Intel Mac edition's source bundle must exist:
    # its notices are checked.
    with_b = tmp_path / "with-b"
    write_prepared(with_b, all_ids, all_ids)
    with tarfile.open(with_b / "source.tar.gz", "w:gz") as archive:
        for name, data in (
            ("source/THIRD_PARTY_NOTICES.md", (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes()),
            ("source/extra-sources/libraw/LibRaw-0.21.4.tar.gz", b"libraw-0.21.4-source"),
            ("source/licenses/onnxruntime/ThirdPartyNotices.txt", b"onnxruntime notices"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    verify_prepared.verify(with_b, manifest_path, COMMIT, previous_engine_files=prev_list)

    # Missing an A target fails.
    missing_a = tmp_path / "missing-a"
    write_prepared(missing_a, a_ids[:-1], a_ids[:-1])
    with pytest.raises(ValueError, match="missing targets"):
        verify_prepared.verify(missing_a, manifest_path, COMMIT, previous_engine_files=prev_list)

    # B installer without matching B source fails (licence gates still apply).
    b_no_source = tmp_path / "b-no-source"
    write_prepared(b_no_source, all_ids, a_ids)
    with pytest.raises(ValueError, match="missing targets"):
        verify_prepared.verify(b_no_source, manifest_path, COMMIT, previous_engine_files=prev_list)

    # Unknown target fails.
    unknown = tmp_path / "unknown"
    write_prepared(unknown, [*a_ids, "linux-x86_64-bogus"], [*a_ids, "linux-x86_64-bogus"])
    with pytest.raises(ValueError, match="missing targets"):
        verify_prepared.verify(unknown, manifest_path, COMMIT, previous_engine_files=prev_list)


def test_btier_signing_skips_absent_b_verify_feed_allows_missing_b_and_late_b_publish_merges(
    tmp_path: Path, monkeypatch
) -> None:
    _registry_with_btier_target(tmp_path, monkeypatch)
    all_downloads = platform_downloads(tmp_path)
    # Move the B-tier download aside so the initial release only has A-tier targets.
    late_downloads = tmp_path / "late-downloads"
    late_downloads.mkdir()
    shutil.move(str(all_downloads / "windows-arm64-qnn"), str(late_downloads / "windows-arm64-qnn"))

    feed_path = tmp_path / "beta.json"
    mac, _ = mac_feed(tmp_path)
    skipped: list[str] = []
    update_signing.add_platforms(
        all_downloads,
        feed_path,
        COMMIT,
        release_version="1.2.3-beta",
        sign=fake_sign,
        skipped_optional=skipped,
    )
    assert skipped == ["windows-arm64-qnn"]
    feed_a_only = json.loads(feed_path.read_text(encoding="utf-8"))
    assert "windows-aarch64-qnn-native" not in feed_a_only["platforms"]

    # Feed verification succeeds with all A targets and optional B absent.
    verify_feed(feed_path, [all_downloads, mac])

    # Missing an A target still fails feed verification.
    broken = json.loads(json.dumps(feed_a_only))
    del broken["platforms"]["linux-x86_64-cpu-native"]
    broken_path = tmp_path / "broken-beta.json"
    broken_path.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(ValueError, match="linux-x86_64-cpu-native"):
        verify_feed(broken_path, [all_downloads, mac])

    # Present but tampered B-tier folder must fail signing (never silently skipped).
    bad_b = tmp_path / "bad-b"
    shutil.copytree(late_downloads, bad_b)
    (bad_b / "windows-arm64-qnn" / "LocalSR-v1.2.3-beta-Windows-QNN-arm64.exe.sha256").write_text(
        "0" * 64 + "  LocalSR-v1.2.3-beta-Windows-QNN-arm64.exe\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="checksum"):
        update_signing.add_platforms(
            bad_b, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
        )

    # Late B-tier publishing merges into the existing A-only feed without touching A entries.
    late_sigs = update_signing.add_platforms(
        late_downloads,
        feed_path,
        COMMIT,
        release_version="1.2.3-beta",
        sign=fake_sign,
    )
    assert late_sigs
    merged = json.loads(feed_path.read_text(encoding="utf-8"))
    assert "windows-aarch64-qnn-native" in merged["platforms"]
    for key, entry in feed_a_only["platforms"].items():
        assert merged["platforms"][key] == entry
    verify_feed(feed_path, [all_downloads, late_downloads, mac])


def test_btier_previous_engine_files_and_upgrade_check_use_last_release_with_target(
    tmp_path: Path, monkeypatch
) -> None:
    _registry_with_btier_target(tmp_path, monkeypatch)
    list_file = tmp_path / "previous-engine-files.txt"
    list_file.write_text(
        "# Releases: 0.7.3-beta\nlocalsr-engine-id.txt\n",
        encoding="utf-8",
    )
    # 0.7.4-beta was a hotfix without windows-arm64-qnn; 0.7.3-beta was the last release with it.
    verify_prepared.check_previous_engine_files(
        "0.8.0-beta",
        list_path=list_file,
        older_releases=("v0.7.3-beta", "v0.7.4-beta"),
        target_id="windows-arm64-qnn",
        target_releases={"windows-arm64-qnn": ("v0.7.3-beta",)},
    )
    # If even 0.7.3-beta (the last release with that B target) is missing, it fails.
    empty_list = tmp_path / "empty-previous-engine-files.txt"
    empty_list.write_text("# Releases: 0.7.2-beta\nlocalsr-engine-id.txt\n", encoding="utf-8")
    with pytest.raises(ValueError, match="0.7.3-beta"):
        verify_prepared.check_previous_engine_files(
            "0.8.0-beta",
            list_path=empty_list,
            older_releases=("v0.7.3-beta", "v0.7.4-beta"),
            target_id="windows-arm64-qnn",
            target_releases={"windows-arm64-qnn": ("v0.7.3-beta",)},
        )
    # A B-tier target that never shipped before passes without requiring a previous release.
    verify_prepared.check_previous_engine_files(
        "0.8.0-beta",
        list_path=empty_list,
        older_releases=("v0.7.3-beta", "v0.7.4-beta"),
        target_id="windows-arm64-qnn",
        target_releases={"windows-arm64-qnn": ()},
    )

    # upgrade_check skips HTTP 404 delta seeds for B-tier targets, but fails for A-tier.
    import urllib.error

    upgrade = load_script("upgrade_check")

    def raise_404(*_args, **_kwargs):
        raise urllib.error.HTTPError("https://example.invalid/x", 404, "Not Found", {}, None)

    monkeypatch.setattr(upgrade, "fetch_release_seed", raise_404)
    assert (
        upgrade.fetch_release_seed_if_present(
            "v0.7.4-beta", "windows-arm64-qnn", tmp_path / "seed-b"
        )
        is None
    )
    with pytest.raises(urllib.error.HTTPError):
        upgrade.fetch_release_seed_if_present(
            "v0.7.4-beta", "linux-x86_64-cpu", tmp_path / "seed-a"
        )


def test_merge_platform_adds_intel_mac_entry_without_overwriting_arm64(tmp_path: Path) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    _mac, original = mac_feed(tmp_path)
    update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    before = json.loads(feed_path.read_text(encoding="utf-8"))
    intel_target = release_targets.target("macos-x86_64-cpu")
    intel_files = release_targets.update_files(intel_target, "1.2.3-beta")
    intel_entry = json.loads(json.dumps(before["platforms"]["darwin-aarch64-mps-native"]))
    intel_entry["url"] = (
        f"https://github.com/HerRei/local-upscale/releases/download/v1.2.3-beta/"
        f"{intel_files['update_package']}"
    )
    contract = intel_entry["localsr"]
    contract["backend"] = "cpu"
    contract["engine_id"] = release_targets.engine_id(intel_target, COMMIT)
    contract["engine"]["id"] = contract["engine_id"]
    for field in ("statement", "statement_signature", "statement_v2", "statement_v2_signature"):
        contract.pop(field, None)

    signed_keys = update_signing.merge_platform(
        feed_path,
        "darwin-x86_64-cpu-native",
        intel_entry,
        release_version="1.2.3-beta",
        sign=fake_sign,
    )
    assert signed_keys == ["darwin-x86_64-cpu-native"]
    after = json.loads(feed_path.read_text(encoding="utf-8"))
    assert set(after["platforms"]) == set(UPDATE_TARGETS.values()) - {"linux-x86_64-cpu-deb"}
    assert (
        after["platforms"]["darwin-aarch64-mps-native"]
        == original["platforms"]["darwin-aarch64-mps-native"]
    )
    intel_contract = after["platforms"]["darwin-x86_64-cpu-native"]["localsr"]
    verify_prepared._statement(
        "darwin-x86_64-cpu-native",
        intel_contract,
        "1.2.3-beta",
        "beta",
        TEST_KEY.public_key,
    )


def test_l7_verify_prepared_release_enforces_macos_x86_64_bundle_notices(tmp_path: Path) -> None:
    notices_bytes = (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes()

    def write_source_archive(
        dest: Path,
        *,
        notices: bytes | None = notices_bytes,
        include_libraw: bool = True,
        include_ort_notice: bool = True,
    ) -> Path:
        with tarfile.open(dest, "w:gz") as archive:
            if notices is not None:
                info = tarfile.TarInfo("source/THIRD_PARTY_NOTICES.md")
                info.size = len(notices)
                archive.addfile(info, io.BytesIO(notices))
            if include_libraw:
                data = b"libraw-0.21.4-source"
                info = tarfile.TarInfo("source/extra-sources/libraw/LibRaw-0.21.4.tar.gz")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            if include_ort_notice:
                data = b"onnxruntime 1.23.2 third party notices"
                info = tarfile.TarInfo("source/licenses/onnxruntime/ThirdPartyNotices.txt")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        return dest

    # Complete x86_64 source bundle passes.
    good = write_source_archive(tmp_path / "good-x86_64-source.tar.gz")
    verify_prepared.verify_macos_x86_64_source_bundle(good)

    # Missing THIRD_PARTY_NOTICES.md fails closed.
    no_notices = write_source_archive(tmp_path / "no-notices.tar.gz", notices=None)
    with pytest.raises(ValueError, match="THIRD_PARTY_NOTICES.md"):
        verify_prepared.verify_macos_x86_64_source_bundle(no_notices)

    # Omitting any required item (libiomp5.dylib, MKL/ISSL, onnxruntime 1.23.2, rawpy 0.25.1) fails.
    collapsed_bytes = " ".join(notices_bytes.decode("utf-8").split()).encode("utf-8")
    for token in (
        b"libiomp5.dylib",
        b"1.23.2",
        b"rawpy 0.25.1",
        b"Intel Simplified Software License",
    ):
        stripped = collapsed_bytes.replace(token, b"OMITTED")
        bad = write_source_archive(
            tmp_path / f"missing-{token.decode('ascii').replace(' ', '_')}.tar.gz",
            notices=stripped,
        )
        with pytest.raises(ValueError, match="macOS x86_64"):
            verify_prepared.verify_macos_x86_64_source_bundle(bad)

    # Missing LibRaw 0.21.4 corresponding source fails closed.
    no_libraw = write_source_archive(tmp_path / "no-libraw.tar.gz", include_libraw=False)
    with pytest.raises(ValueError, match="LibRaw-0.21.4"):
        verify_prepared.verify_macos_x86_64_source_bundle(no_libraw)

    # Missing ONNX Runtime ThirdPartyNotices.txt fails closed.
    no_ort = write_source_archive(tmp_path / "no-ort.tar.gz", include_ort_notice=False)
    with pytest.raises(ValueError, match="ThirdPartyNotices.txt"):
        verify_prepared.verify_macos_x86_64_source_bundle(no_ort)

    # End-to-end through verify_prepared.verify(): when macos-x86_64-cpu is in a prepared
    # release and its source bundle lacks required notices, verify() refuses the release.
    manifest_path = ROOT / "ci/tauri-release-artifacts.json"
    current_version = release_targets.version()
    prev_list = _valid_previous_engine_files(tmp_path)
    all_ids = [t["id"] for t in release_targets.targets()]
    bad_dir = tmp_path / "prepared-bad"
    bad_dir.mkdir()
    bad_src = write_source_archive(
        bad_dir / f"LocalSR-v{current_version}-macOS-x86_64-source-and-notices.tar.gz",
        notices=b"# empty\n",
    )
    bad_digest = hashlib.sha256(bad_src.read_bytes()).hexdigest()
    index = {
        "repository_commit": COMMIT,
        "version": current_version,
        "installers": [{"id": tid} for tid in all_ids],
        "source_matrix": {
            tid: (bad_src.name if tid == "macos-x86_64-cpu" else f"{tid}-source.tar.gz")
            for tid in all_ids
        },
        "public_assets": [
            {"filename": bad_src.name, "sha256": bad_digest, "size": bad_src.stat().st_size}
        ],
    }
    (bad_dir / "release-index.json").write_text(json.dumps(index), encoding="utf-8")
    (bad_dir / "SHA256SUMS").write_text(f"{bad_digest}  {bad_src.name}\n", encoding="utf-8")
    (bad_dir / "release-files.txt").write_text(
        "\n".join(str(bad_dir / n) for n in (bad_src.name, "SHA256SUMS", "release-index.json"))
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="macOS x86_64"):
        verify_prepared.verify(bad_dir, manifest_path, COMMIT, previous_engine_files=prev_list)

    # Replacing with a valid x86_64 source bundle makes verify() pass.
    good_src = write_source_archive(bad_src)
    good_digest = hashlib.sha256(good_src.read_bytes()).hexdigest()
    index["public_assets"][0]["sha256"] = good_digest
    index["public_assets"][0]["size"] = good_src.stat().st_size
    (bad_dir / "release-index.json").write_text(json.dumps(index), encoding="utf-8")
    (bad_dir / "SHA256SUMS").write_text(f"{good_digest}  {good_src.name}\n", encoding="utf-8")
    verify_prepared.verify(bad_dir, manifest_path, COMMIT, previous_engine_files=prev_list)

    # verify_macos_x86_64_app_archive checks THIRD_PARTY_NOTICES.md inside the .app.tar.gz bundle.
    bad_app = tmp_path / "bad-intel.app.tar.gz"
    with tarfile.open(bad_app, "w:gz") as archive:
        payload = b"# incomplete\n"
        info = tarfile.TarInfo(
            "LocalSR.app/Contents/Resources/engine/_internal/THIRD_PARTY_NOTICES.md"
        )
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    with pytest.raises(ValueError, match="macOS x86_64"):
        verify_prepared.verify_macos_x86_64_app_archive(bad_app)

    good_app = tmp_path / "good-intel.app.tar.gz"
    with tarfile.open(good_app, "w:gz") as archive:
        info = tarfile.TarInfo(
            "LocalSR.app/Contents/Resources/engine/_internal/THIRD_PARTY_NOTICES.md"
        )
        info.size = len(notices_bytes)
        archive.addfile(info, io.BytesIO(notices_bytes))
    verify_prepared.verify_macos_x86_64_app_archive(good_app)


def test_verify_prepared_release_fails_when_the_intel_source_bundle_is_missing(
    tmp_path: Path,
) -> None:
    """An Intel Mac installer in a prepared release needs its source bundle on disk: the
    notices check never skips quietly (regression review L16)."""
    manifest_path = ROOT / "ci/tauri-release-artifacts.json"
    current_version = release_targets.version()
    prev_list = _valid_previous_engine_files(tmp_path)
    all_ids = [t["id"] for t in release_targets.targets()]
    out = tmp_path / "prepared"
    out.mkdir()
    asset = out / f"LocalSR-v{current_version}-Windows-CPU-x86_64.exe"
    asset.write_bytes(b"installer")
    digest = hashlib.sha256(asset.read_bytes()).hexdigest()
    index = {
        "repository_commit": COMMIT,
        "version": current_version,
        "installers": [{"id": tid} for tid in all_ids],
        "source_matrix": {
            tid: (
                f"LocalSR-v{current_version}-macOS-x86_64-source-and-notices.tar.gz"
                if tid == "macos-x86_64-cpu"
                else f"{tid}-source.tar.gz"
            )
            for tid in all_ids
        },
        "public_assets": [{"filename": asset.name, "sha256": digest, "size": asset.stat().st_size}],
    }
    (out / "release-index.json").write_text(json.dumps(index), encoding="utf-8")
    (out / "SHA256SUMS").write_text(f"{digest}  {asset.name}\n", encoding="utf-8")
    (out / "release-files.txt").write_text(
        "\n".join(str(out / n) for n in (asset.name, "SHA256SUMS", "release-index.json")) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="macOS x86_64 source"):
        verify_prepared.verify(out, manifest_path, COMMIT, previous_engine_files=prev_list)


def test_merge_platform_leaves_feed_untouched_when_statement_signing_fails(
    tmp_path: Path,
) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac_feed(tmp_path)
    update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    before_text = feed_path.read_text(encoding="utf-8")
    before = json.loads(before_text)
    intel_target = release_targets.target("macos-x86_64-cpu")
    intel_files = release_targets.update_files(intel_target, "1.2.3-beta")
    intel_entry = json.loads(json.dumps(before["platforms"]["darwin-aarch64-mps-native"]))
    intel_entry["url"] = (
        f"https://github.com/HerRei/local-upscale/releases/download/v1.2.3-beta/"
        f"{intel_files['update_package']}"
    )
    contract = intel_entry["localsr"]
    contract["backend"] = "cpu"
    contract["engine_id"] = release_targets.engine_id(intel_target, COMMIT)
    contract["engine"]["id"] = contract["engine_id"]
    for field in ("statement", "statement_signature", "statement_v2", "statement_v2_signature"):
        contract.pop(field, None)

    calls = 0

    def fail_on_second_statement(path: Path) -> None:
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise RuntimeError("keychain unavailable during statement_v2")
        fake_sign(path)

    with pytest.raises(RuntimeError, match="statement_v2"):
        update_signing.merge_platform(
            feed_path,
            "darwin-x86_64-cpu-native",
            json.loads(json.dumps(intel_entry)),
            release_version="1.2.3-beta",
            sign=fail_on_second_statement,
        )
    assert feed_path.read_text(encoding="utf-8") == before_text

    entry_file = tmp_path / "intel-entry.json"
    entry_file.write_text(
        json.dumps(
            {
                "version": "1.2.3-beta",
                "target": "darwin-x86_64-cpu-native",
                "entry": intel_entry,
            }
        ),
        encoding="utf-8",
    )
    calls = 0
    with pytest.raises(RuntimeError, match="statement_v2"):
        update_signing.merge_platform_entry(feed_path, entry_file, sign=fail_on_second_statement)
    assert feed_path.read_text(encoding="utf-8") == before_text


def test_last_published_release_compares_numeric_prerelease_identifiers_as_integers(
    tmp_path: Path,
) -> None:
    assert (
        verify_prepared.last_published_release(
            "0.8.0-beta.10",
            ["0.8.0-beta.9", "0.8.0-beta.8", "0.8.0-beta.1"],
        )
        == "0.8.0-beta.9"
    )
    assert (
        verify_prepared.last_published_release(
            "0.8.0",
            ["0.8.0-beta.2", "0.8.0-beta.10", "0.7.9"],
        )
        == "0.8.0-beta.10"
    )
    list_file = tmp_path / "previous-engine-files.txt"
    list_file.write_text(
        "# Releases: 0.8.0-beta.1\nlocalsr-worker.exe\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"0\.8\.0-beta\.9"):
        verify_prepared.check_previous_engine_files(
            "0.8.0-beta.10",
            list_path=list_file,
            older_releases=("0.8.0-beta.1", "0.8.0-beta.8", "0.8.0-beta.9"),
        )


def test_verify_feed_requires_engine_chunks_binary_when_require_app_chunks_set(
    tmp_path: Path, monkeypatch
) -> None:
    downloads = platform_downloads(tmp_path)
    feed_path = tmp_path / "beta.json"
    mac, _ = mac_feed(tmp_path)
    update_signing.add_platforms(
        downloads, feed_path, COMMIT, release_version="1.2.3-beta", sign=fake_sign
    )
    mac_target = release_targets.target("macos-arm64-mps")
    mac_files = release_targets.update_files(mac_target, "1.2.3-beta")
    app_chunks_path = mac / mac_files["app_chunks"]
    app_chunks_path.write_bytes(b"synthetic-app-chunks")
    fake_sign(app_chunks_path)
    pack_name = f"{mac_files['app_chunks_pack_prefix']}0001"
    (mac / pack_name).write_bytes(b"synthetic-pack")
    feed = json.loads(feed_path.read_text(encoding="utf-8"))
    mac_contract = feed["platforms"]["darwin-aarch64-mps-native"]["localsr"]
    host = feed["platforms"]["darwin-aarch64-mps-native"]["url"].rsplit("/", 1)[0]
    mac_contract["app_chunks"] = {
        "name": mac_files["app_chunks"],
        "url": f"{host}/{mac_files['app_chunks']}",
        "size": app_chunks_path.stat().st_size,
        "sha256": hashlib.sha256(app_chunks_path.read_bytes()).hexdigest(),
        "signature": app_chunks_path.with_name(app_chunks_path.name + ".sig").read_text(),
    }
    mac_contract["app_packs"] = [{"name": pack_name, "url": f"{host}/{pack_name}"}]
    feed_path.write_text(json.dumps(feed), encoding="utf-8")

    monkeypatch.setenv("LOCALSR_REQUIRE_APP_CHUNKS", "1")
    monkeypatch.delenv("LOCALSR_REQUIRE_ENGINE_CHUNKS", raising=False)
    monkeypatch.setattr(verify_prepared, "_find_engine_chunks_binary", lambda: None)
    with pytest.raises(ValueError, match="verifier binary is required"):
        verify_feed(feed_path, [downloads, mac])


def test_ensure_probe_binary_uses_isolated_source_checkouts_under_shared_work_dir(
    tmp_path: Path, monkeypatch
) -> None:
    import threading

    import upgrade_check

    probe_file = tmp_path / "probe.rs"
    probe_file.write_text("// synthetic probe\n", encoding="utf-8")
    shared_work = tmp_path / "shared-work"
    shared_work.mkdir()
    cargo_target = tmp_path / "cargo-target"
    probe_cache = tmp_path / "probe-cache"
    built_exe = tmp_path / "compiled-probe"
    built_exe.write_bytes(b"binary")

    barrier = threading.Barrier(2, timeout=5.0)
    seen_sources: list[Path] = []
    seen_lock = threading.Lock()

    def fake_checkout(_tag: str, destination: Path) -> None:
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "marker.txt").write_text("alive", encoding="utf-8")
        with seen_lock:
            seen_sources.append(destination)

    def fake_inject(source: Path, _probe: Path) -> None:
        barrier.wait()
        assert (source / "marker.txt").read_text(encoding="utf-8") == "alive"

    def fake_run(_cmd: list[str], **_kwargs: object) -> str:
        barrier.wait()
        return json.dumps(
            {
                "reason": "compiler-artifact",
                "profile": {"test": True},
                "target": {"kind": ["lib"]},
                "executable": str(built_exe),
            }
        )

    monkeypatch.setattr(upgrade_check, "_checkout", fake_checkout)
    monkeypatch.setattr(upgrade_check, "_inject_probe", fake_inject)
    monkeypatch.setattr(upgrade_check, "_run", fake_run)

    results: list[Path] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            out = upgrade_check._ensure_probe_binary(
                "v0.7.4-beta",
                "parts",
                probe_file,
                shared_work,
                cargo_target,
                probe_cache,
            )
            results.append(out)
        except BaseException as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)

    assert not errors, errors
    assert len(seen_sources) == 2
    assert seen_sources[0] != seen_sources[1]
    assert not seen_sources[0].exists()
    assert not seen_sources[1].exists()
    assert len(results) == 2 and results[0] == results[1] and results[0].is_file()


def test_upgrade_check_main_isolates_per_run_work_and_pruned_cargo_target_on_early_failure(
    tmp_path: Path, monkeypatch
) -> None:
    import contextlib

    import upgrade_check

    shared_work = tmp_path / "work"
    sibling_run = shared_work / "run-concurrent"
    sibling_run.mkdir(parents=True)
    (sibling_run / "keep.txt").write_text("alive", encoding="utf-8")

    shared_cargo_target = tmp_path / "cargo-target"
    shared_cargo_target.mkdir()
    (shared_cargo_target / "release").mkdir()
    (shared_cargo_target / "release" / "engine-chunks").write_bytes(b"chunks")

    probe_cache = tmp_path / "probe-cache"
    engine_dir = tmp_path / "engine"
    engine_dir.mkdir()

    seen_run_targets: list[Path] = []

    @contextlib.contextmanager
    def failing_lease(*_args: object, **_kwargs: object):
        seen_run_targets.extend(shared_cargo_target.glob("run-target-*"))
        raise PermissionError("simulated corrupt probe lease")
        yield

    monkeypatch.setattr(upgrade_check, "_probe_lease_reservation", failing_lease)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "upgrade_check.py",
            "--target",
            "linux-x86_64-cpu",
            "--engine",
            str(engine_dir),
            "--version",
            "0.8.4-beta",
            "--work",
            str(shared_work),
            "--cargo-target",
            str(shared_cargo_target),
            "--probe-cache",
            str(probe_cache),
            "--prune-cargo-target",
        ],
    )

    with pytest.raises(PermissionError, match="simulated corrupt probe lease"):
        upgrade_check.main()

    assert len(seen_run_targets) == 1
    assert (sibling_run / "keep.txt").read_text(encoding="utf-8") == "alive"
    assert list(shared_work.iterdir()) == [sibling_run]
    assert not list(shared_cargo_target.glob("run-target-*"))
    assert (shared_cargo_target / "release" / "engine-chunks").is_file()


def test_upgrade_check_sweeps_dead_pid_work_and_run_target_dirs_and_honors_release_lock(
    tmp_path: Path, monkeypatch
) -> None:
    import upgrade_check

    shared_work = tmp_path / "release-0.8.4-beta" / "upgrade-check"
    dead_run = shared_work / "run-999991-0123456789ab"
    live_run = shared_work / f"run-{os.getpid()}-abcdef012345"
    dead_run.mkdir(parents=True)
    live_run.mkdir(parents=True)
    (dead_run / "stale.txt").write_text("dead", encoding="utf-8")
    (live_run / "keep.txt").write_text("live", encoding="utf-8")

    shared_cargo_target = tmp_path / "cargo-target"
    dead_target = shared_cargo_target / "run-target-999991-fedcba987654"
    live_target = shared_cargo_target / f"run-target-{os.getpid()}-112233445566"
    dead_target.mkdir(parents=True)
    live_target.mkdir(parents=True)
    (shared_cargo_target / "release").mkdir(parents=True)
    (shared_cargo_target / "release" / "engine-chunks").write_bytes(b"chunks")

    monkeypatch.setattr(upgrade_check, "_is_pid_alive", lambda pid: pid == os.getpid())
    upgrade_check._sweep_dead_pid_work_subdirs(shared_work, "run")
    upgrade_check._sweep_dead_pid_work_subdirs(shared_cargo_target, "run-target")

    assert not dead_run.exists()
    assert live_run.is_dir()
    assert not dead_target.exists()
    assert live_target.is_dir()
    assert (shared_cargo_target / "release" / "engine-chunks").is_file()

    if os.name != "nt":
        import fcntl

        # Absent `release-*` parent directory must still be created and locked under `LOCK_SH`
        absent_work = tmp_path / "release-0.8.5-beta" / "upgrade-check"
        monkeypatch.delenv("LOCALSR_RELEASE_LOCK_OUT", raising=False)
        with upgrade_check._shared_release_work_lock(absent_work.resolve()):
            assert (absent_work.parent / ".release.lock").is_file()
            probe_fd = os.open(str(absent_work.parent / ".release.lock"), os.O_RDWR)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(probe_fd)

        # Symlinked `build/` path in `LOCALSR_RELEASE_LOCK_OUT` must resolve and allow child runs
        real_builds = tmp_path / "real-builds"
        real_builds.mkdir()
        sym_builds = tmp_path / "sym-builds"
        sym_builds.symlink_to(real_builds, target_is_directory=True)
        real_release = real_builds / "release-0.8.4-beta"
        real_release.mkdir()
        sym_release = sym_builds / "release-0.8.4-beta"

        lock_file = real_release / ".release.lock"
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            monkeypatch.delenv("LOCALSR_RELEASE_LOCK_OUT", raising=False)
            with (
                pytest.raises(RuntimeError, match="Another release build currently owns"),
                upgrade_check._shared_release_work_lock((sym_release / "upgrade-check").resolve()),
            ):
                pass
            with (
                pytest.raises(RuntimeError, match="Another release build currently owns"),
                upgrade_check._shared_release_work_lock(
                    (sym_release / "upgrade-check" / "manual").resolve()
                ),
            ):
                pass
            nested_inner = real_release / "upgrade-check" / "release-nested"
            nested_inner.mkdir(parents=True)
            (nested_inner / ".release.lock").write_bytes(b"")
            with (
                pytest.raises(RuntimeError, match="Another release build currently owns"),
                upgrade_check._shared_release_work_lock(
                    (sym_release / "upgrade-check" / "release-nested" / "upgrade-check").resolve()
                ),
            ):
                pass
            monkeypatch.setenv("LOCALSR_RELEASE_LOCK_OUT", str(sym_release))
            with upgrade_check._shared_release_work_lock((sym_release / "upgrade-check").resolve()):
                pass
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        shared_ct = tmp_path / "shared-cargo-target"
        with upgrade_check._shared_cargo_target_lock(shared_ct):
            ct_fd = os.open(str(shared_ct / ".cargo-target.lock"), os.O_RDWR)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(ct_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(ct_fd)

        for root_name in ("upgrade-check-target", "upgrade-check-target-x86_64"):
            nested_root = tmp_path / root_name
            nested_standalone = nested_root / "debug" / "standalone"
            with upgrade_check._shared_cargo_target_lock(nested_standalone, include_self=False):
                anc_fd = os.open(str(nested_root / ".cargo-target.lock"), os.O_RDWR)
                try:
                    with pytest.raises(BlockingIOError):
                        fcntl.flock(anc_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(anc_fd)
                assert not (nested_standalone / ".cargo-target.lock").exists()
            with upgrade_check._shared_cargo_target_lock(nested_standalone, include_self=True):
                for locked_dir in (nested_root, nested_standalone):
                    anc_fd = os.open(str(locked_dir / ".cargo-target.lock"), os.O_RDWR)
                    try:
                        with pytest.raises(BlockingIOError):
                            fcntl.flock(anc_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    finally:
                        os.close(anc_fd)

    targeted_root = tmp_path / "targeted-cargo"
    suffix = ".exe" if sys.platform == "win32" else ""
    targeted_bin = targeted_root / "x86_64-apple-darwin" / "release" / f"engine-chunks{suffix}"
    targeted_bin.parent.mkdir(parents=True)
    targeted_bin.write_bytes(b"ok")
    monkeypatch.setenv("CARGO_BUILD_TARGET", "x86_64-apple-darwin")
    assert upgrade_check._find_engine_chunks_binary(targeted_root) == targeted_bin
