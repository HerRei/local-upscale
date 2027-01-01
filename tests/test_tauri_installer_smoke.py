from __future__ import annotations

import importlib.util
import json
import plistlib
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# The script imports its sibling release_targets, as it does when run directly.
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location(
    "smoke_tauri_installer", ROOT / "scripts" / "smoke_tauri_installer.py"
)
assert SPEC and SPEC.loader
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


def write_licences(install_dir: Path) -> None:
    """The licence files the Windows installer puts beside LocalSR.exe."""
    for name in smoke.WINDOWS_LICENCE_FILES:
        text = (
            "AGPL-3.0-only\nMicrosoft Visual C++ runtime files\n"
            if name == "LICENSE-WINDOWS.txt"
            else name
        )
        (install_dir / name).write_text(text, encoding="utf-8")


def write_pe(path: Path, machine: int) -> None:
    payload = bytearray(256)
    payload[:2] = b"MZ"
    struct.pack_into("<I", payload, 0x3C, 128)
    payload[128:132] = b"PE\0\0"
    struct.pack_into("<H", payload, 132, machine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def test_reads_the_declared_macos_bundle_executable(tmp_path: Path) -> None:
    app = tmp_path / "LocalSR.app"
    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    executable = macos / "localsr-next"
    executable.write_bytes(b"binary")
    with (app / "Contents" / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleExecutable": "localsr-next"}, handle)

    assert smoke.app_executable(app) == executable


def test_selects_the_app_executable_not_the_uninstaller(tmp_path: Path) -> None:
    (tmp_path / "Uninstall.exe").write_bytes(b"uninstaller")
    expected = tmp_path / "LocalSR.exe"
    expected.write_bytes(b"app")

    assert smoke.installed_windows_executable(tmp_path) == expected


def test_selects_the_windows_host_instead_of_the_bundled_worker(tmp_path: Path) -> None:
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "localsr-worker.exe").write_bytes(b"worker")
    expected = tmp_path / "LocalSR.exe"
    expected.write_bytes(b"app")

    assert smoke.installed_windows_executable(tmp_path) == expected


def test_resolves_exactly_one_artifact(tmp_path: Path) -> None:
    artifact = tmp_path / "LocalSR.AppImage"
    artifact.write_bytes(b"package")

    assert smoke.resolve_artifact(str(tmp_path / "*.AppImage")) == artifact.resolve()


def test_retries_a_busy_macos_test_mount(monkeypatch) -> None:
    return_codes = iter((1, 1, 0))
    calls: list[list[str]] = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, next(return_codes))

    monkeypatch.setattr(smoke, "run", fake_run)
    monkeypatch.setattr(smoke.time, "sleep", lambda _seconds: None)

    smoke.detach_dmg("/dev/disk-test", {}, 30)

    assert calls == [["hdiutil", "detach", "/dev/disk-test"]] * 3


def test_windows_temp_directories_ignore_post_uninstall_cleanup_errors(monkeypatch) -> None:
    removed: dict[str, object] = {}

    monkeypatch.setattr(smoke, "windows_host", lambda: True)
    # This test is about the cleanup; the DACL grant for elevated runs has its own test, and
    # on an elevated Windows runner it would call the real icacls on the fake folder.
    monkeypatch.setattr(smoke, "_windows_is_elevated", lambda: False)
    monkeypatch.setattr(smoke.tempfile, "mkdtemp", lambda **_kwargs: r"C:\localsr-temp")
    monkeypatch.setattr(
        smoke.shutil,
        "rmtree",
        lambda path, **kwargs: removed.update({"path": path, **kwargs}),
    )

    with smoke.temporary_directory(prefix="localsr-next-installer-") as temporary:
        assert temporary == r"C:\localsr-temp"

    assert removed == {"path": r"C:\localsr-temp", "ignore_errors": True}


def test_build_windows_cmdline_leaves_nsis_dir_switches_unquoted_and_last() -> None:
    install_cmd = smoke._build_windows_cmdline(
        [r"C:\Temp Dir\LocalSR-setup.exe", "/S", "/AllUsers"],
        raw_tail=r"/D=C:\Program Files\LocalSR-smoke-42",
    )
    assert install_cmd == (
        r'"C:\Temp Dir\LocalSR-setup.exe" /S /AllUsers /D=C:\Program Files\LocalSR-smoke-42'
    )
    uninstall_cmd = smoke._build_windows_cmdline(
        [r"C:\Program Files\LocalSR-smoke-42\uninstall.exe", "/S"],
        raw_tail=r"_?=C:\Program Files\LocalSR-smoke-42",
    )
    assert uninstall_cmd == (
        r'"C:\Program Files\LocalSR-smoke-42\uninstall.exe" /S '
        r"_?=C:\Program Files\LocalSR-smoke-42"
    )


def test_windows_smoke_uses_installed_host_without_starting_webview(
    tmp_path: Path, monkeypatch
) -> None:
    artifact = tmp_path / "LocalSR-setup.exe"
    write_pe(artifact, 0x014C)
    report = tmp_path / "report.json"
    calls: list[list[str] | str] = []

    def fake_run(command, **kwargs):
        assert kwargs.get("check", True) is True
        calls.append(command)
        if isinstance(command, str) and " /S " in command and " /D=" in command:
            install_dir = Path(command.split(" /D=", 1)[1])
            install_dir.mkdir(parents=True)
            write_pe(install_dir / "LocalSR.exe", 0x8664)
            write_licences(install_dir)
            write_pe(install_dir / "uninstall.exe", 0x014C)
            worker = install_dir / "engine" / "localsr-worker.exe"
            write_pe(worker, 0x8664)
        elif isinstance(command, list) and command[1:] == ["--headless-smoke-test"]:
            worker = Path(command[0]).parent / "engine" / "localsr-worker.exe"
            report.write_text(
                json.dumps({"passed": True, "worker": "ready", "worker_path": str(worker)}),
                encoding="utf-8",
            )
        elif isinstance(command, str) and " _?=" in command:
            install_dir = Path(command.split(" _?=", 1)[1])
            (install_dir / "LocalSR.exe").unlink(missing_ok=True)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(smoke, "run", fake_run)
    monkeypatch.setattr(smoke, "_windows_is_elevated", lambda: False)
    monkeypatch.setattr(smoke, "_verify_windows_file_associations", lambda **_kw: None)
    smoke.smoke_windows(artifact, report, {}, 240)

    install_calls = [c for c in calls if isinstance(c, str) and " /D=" in c]
    assert len(install_calls) == 2
    assert "/AllUsers" not in install_calls[0]
    assert "/AllUsers" in install_calls[1]
    assert [c[1:] for c in calls if isinstance(c, list) and c[1:] == ["--headless-smoke-test"]] == [
        ["--headless-smoke-test"],
        ["--headless-smoke-test"],
    ]
    uninstall_calls = [c for c in calls if isinstance(c, str) and " _?=" in c]
    assert len(uninstall_calls) == 2
    assert all("uninstall.exe" in c and " /S _?=" in c for c in uninstall_calls)
    evidence = json.loads(report.read_text(encoding="utf-8"))["package_architecture"]
    assert evidence["container"]["architecture"] == "x86"
    assert {item["architecture"] for item in evidence["native_payloads"]} == {"x86_64"}


def test_windows_smoke_elevated_checks_refusal_and_runs_all_users_in_program_files(
    tmp_path: Path, monkeypatch
) -> None:
    artifact = tmp_path / "LocalSR-setup.exe"
    write_pe(artifact, 0x014C)
    report = tmp_path / "report.json"
    program_files = tmp_path / "Program Files"
    program_files.mkdir()
    monkeypatch.setenv("ProgramFiles", str(program_files))
    monkeypatch.setattr(smoke, "_windows_is_elevated", lambda: True)
    normal_calls: list[list[str] | str] = []
    elevated_calls: list[list[str] | str] = []

    def fake_run(command, **kwargs):
        elevated_calls.append(command)
        if isinstance(command, str) and " /D=" in command:
            if kwargs.get("check", True) is False:
                # Elevated CurrentUser install refuses cleanly with exit code 2.
                return subprocess.CompletedProcess(command, 2)
            install_dir = Path(command.split(" /D=", 1)[1])
            install_dir.mkdir(parents=True)
            write_pe(install_dir / "LocalSR.exe", 0x8664)
            write_licences(install_dir)
            write_pe(install_dir / "uninstall.exe", 0x014C)
            write_pe(install_dir / "engine" / "localsr-worker.exe", 0x8664)
            return subprocess.CompletedProcess(command, 0)
        if isinstance(command, list) and command[1:] == ["--headless-smoke-test"]:
            worker = Path(command[0]).parent / "engine" / "localsr-worker.exe"
            report.write_text(
                json.dumps({"passed": True, "worker": "ready", "worker_path": str(worker)}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(command, 0)
        if isinstance(command, str) and " _?=" in command:
            if kwargs.get("check", True) is False:
                # Elevated CurrentUser uninstall refuses cleanly with exit code 2.
                return subprocess.CompletedProcess(command, 2)
            install_dir = Path(command.split(" _?=", 1)[1])
            (install_dir / "LocalSR.exe").unlink(missing_ok=True)
            if "/ELEVATED" in command:
                shutil.rmtree(install_dir, ignore_errors=True)
            return subprocess.CompletedProcess(command, 0)
        return subprocess.CompletedProcess(command, 0)

    def fake_normal(command, **_kwargs):
        normal_calls.append(command)
        assert isinstance(command, str)
        if " /D=" in command:
            install_dir = Path(command.split(" /D=", 1)[1])
            install_dir.mkdir(parents=True)
            write_pe(install_dir / "LocalSR.exe", 0x8664)
            write_licences(install_dir)
            write_pe(install_dir / "uninstall.exe", 0x014C)
            write_pe(install_dir / "engine" / "localsr-worker.exe", 0x8664)
        else:
            assert " _?=" in command
            install_dir = Path(command.split(" _?=", 1)[1])
            (install_dir / "LocalSR.exe").unlink(missing_ok=True)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(smoke, "run", fake_run)
    monkeypatch.setattr(smoke, "_run_windows_normal_user", fake_normal)
    monkeypatch.setattr(smoke, "_verify_windows_file_associations", lambda **_kw: None)
    smoke.smoke_windows(artifact, report, {}, 240)

    assert len(normal_calls) == 2
    assert isinstance(normal_calls[0], str) and " /D=" in normal_calls[0]
    assert isinstance(normal_calls[1], str) and "uninstall.exe" in normal_calls[1]
    all_users_installs = [
        c for c in elevated_calls if isinstance(c, str) and "/AllUsers" in c and " /D=" in c
    ]
    assert len(all_users_installs) == 1
    # Unquoted /D= tail even when Program Files contains a space.
    assert all_users_installs[0].endswith(
        f" /D={program_files / f'LocalSR-smoke-{smoke.os.getpid()}'}"
    )
    assert '"/D=' not in all_users_installs[0]
    all_users_uninstalls = [
        c
        for c in elevated_calls
        if isinstance(c, str) and f"_?={program_files}" in c and f'"{program_files}' in c
    ]
    assert len(all_users_uninstalls) == 1
    assert '"_?=' not in all_users_uninstalls[0]


def test_windows_smoke_elevated_rejects_non_refusal_exit_code(tmp_path: Path, monkeypatch) -> None:
    artifact = tmp_path / "LocalSR-setup.exe"
    write_pe(artifact, 0x014C)
    report = tmp_path / "report.json"
    monkeypatch.setattr(smoke, "_windows_is_elevated", lambda: True)

    def fake_run(command, **kwargs):
        if isinstance(command, str) and " /D=" in command and kwargs.get("check", True) is False:
            return subprocess.CompletedProcess(command, 2)
        if isinstance(command, list) and command[1:] == ["--headless-smoke-test"]:
            worker = Path(command[0]).parent / "engine" / "localsr-worker.exe"
            report.write_text(
                json.dumps({"passed": True, "worker": "ready", "worker_path": str(worker)}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(command, 0)
        if isinstance(command, str) and " _?=" in command and kwargs.get("check", True) is False:
            return subprocess.CompletedProcess(command, 1)
        return subprocess.CompletedProcess(command, 0)

    def fake_normal(command, **_kwargs):
        install_dir = Path(command.split(" /D=", 1)[1])
        install_dir.mkdir(parents=True)
        write_pe(install_dir / "LocalSR.exe", 0x8664)
        write_licences(install_dir)
        write_pe(install_dir / "uninstall.exe", 0x014C)
        write_pe(install_dir / "engine" / "localsr-worker.exe", 0x8664)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(smoke, "run", fake_run)
    monkeypatch.setattr(smoke, "_run_windows_normal_user", fake_normal)
    monkeypatch.setattr(smoke, "_verify_windows_file_associations", lambda **_kw: None)
    with pytest.raises(RuntimeError, match="exit code 2"):
        smoke._smoke_windows_install(artifact, tmp_path / "user", report, {}, 240)


def test_macos_smoke_bypasses_single_instance_forwarding(tmp_path: Path, monkeypatch) -> None:
    artifact = tmp_path / "LocalSR.dmg"
    artifact.write_bytes(b"dmg")
    mount = tmp_path / "mounted"
    app = mount / "LocalSR.app"
    executable = app / "Contents" / "MacOS" / "localsr-next"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"host")
    with (app / "Contents" / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleExecutable": "localsr-next"}, handle)
    calls: list[list[str]] = []

    monkeypatch.setattr(smoke, "mount_dmg", lambda *_args: (mount, "/dev/test"))
    monkeypatch.setattr(smoke, "detach_dmg", lambda *_args: None)

    def fake_run(command, **_kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(smoke, "run", fake_run)
    smoke.smoke_macos(artifact, tmp_path / "report.json", {}, 240)

    assert calls == [[str(executable), "--headless-smoke-test"]]


def test_process_timeout_preserves_captured_diagnostics(monkeypatch, capsys) -> None:
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(
            ["installed-host"], 12, output=b"starting worker", stderr=b"startup detail"
        )

    monkeypatch.setattr(smoke.subprocess, "run", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        smoke.run(["installed-host"], env={}, timeout=12)

    output = capsys.readouterr().out
    assert "starting worker" in output
    assert "startup detail" in output


def test_linux_smoke_runs_the_appimage_host_without_a_webview(tmp_path: Path, monkeypatch) -> None:
    artifact = tmp_path / "LocalSR.AppImage"
    artifact.write_bytes(b"appimage")
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(command, *, env, **_kwargs):
        calls.append((command, env.copy()))
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(smoke, "run", fake_run)

    smoke.smoke_linux(artifact, tmp_path / "report.json", {}, 240)

    assert len(calls) == 1
    command, environment = calls[0]
    assert command == [str(artifact), "--headless-smoke-test"]
    assert environment["APPIMAGE_EXTRACT_AND_RUN"] == "1"
    assert Path(environment["TMPDIR"]).name.startswith("localsr-appimage-runtime-")
    if smoke.os.name != "nt":
        assert artifact.stat().st_mode & 0o111


def test_linux_smoke_falls_back_to_extracted_apprun_on_direct_launch_failure(
    tmp_path: Path, monkeypatch
) -> None:
    artifact = tmp_path / "LocalSR.AppImage"
    artifact.write_bytes(b"appimage")
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(command, *, env, **_kwargs):
        calls.append((command, env.copy()))
        if command == [str(artifact), "--headless-smoke-test"]:
            raise subprocess.CalledProcessError(127, command)
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    def fake_extract(art, dest, timeout):
        dest.mkdir(parents=True, exist_ok=True)
        apprun = dest / "AppRun"
        apprun.write_text("#!/bin/sh\nexit 0\n")
        apprun.chmod(0o755)
        return dest

    monkeypatch.setattr(smoke, "run", fake_run)
    monkeypatch.setattr(smoke, "extract_appimage_payload", fake_extract)

    smoke.smoke_linux(artifact, tmp_path / "report.json", {}, 240)

    assert len(calls) == 2
    assert calls[0][0] == [str(artifact), "--headless-smoke-test"]
    assert Path(calls[1][0][0]).name == "AppRun"
    assert calls[1][0][1:] == ["--headless-smoke-test"]
    assert "APPDIR" in calls[1][1]
    assert calls[1][1]["APPIMAGE"] == str(artifact.resolve())


def test_linux_smoke_uses_unsquashfs_extraction_for_rocm_backend(
    tmp_path: Path, monkeypatch
) -> None:
    artifact = tmp_path / "LocalSR-ROCm.AppImage"
    artifact.write_bytes(b"appimage")
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(command, *, env, **_kwargs):
        calls.append((command, env.copy()))
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    def fake_extract(art, dest, timeout):
        dest.mkdir(parents=True, exist_ok=True)
        apprun = dest / "AppRun"
        apprun.write_text("#!/bin/sh\nexit 0\n")
        apprun.chmod(0o755)
        worker = dest / "engine" / "localsr-worker"
        worker.parent.mkdir(parents=True, exist_ok=True)
        worker.write_text("#!/bin/sh\nexit 0\n")
        worker.chmod(0o755)
        return dest

    monkeypatch.setattr(
        smoke.shutil, "which", lambda cmd: "/usr/bin/unsquashfs" if cmd == "unsquashfs" else None
    )
    monkeypatch.setattr(smoke, "run", fake_run)
    monkeypatch.setattr(smoke, "extract_appimage_payload", fake_extract)
    monkeypatch.setattr(smoke, "verify_backend", lambda *args, **kwargs: None)

    smoke.smoke_linux(
        artifact, tmp_path / "report.json", {"LOCALSR_SMOKE_BACKEND": "AMD-ROCm"}, 240
    )

    # When ROCm is detected with unsquashfs, direct smoke is skipped; AppRun is invoked directly
    assert len(calls) == 1
    assert Path(calls[0][0][0]).name == "AppRun"
    assert calls[0][0][1:] == ["--headless-smoke-test"]
    assert calls[0][1]["APPIMAGE"] == str(artifact.resolve())


def test_extract_appimage_payload_falls_back_when_unsquashfs_fails(
    tmp_path: Path, monkeypatch
) -> None:
    artifact = tmp_path / "LocalSR.AppImage"
    artifact.write_bytes(b"appimage")
    calls: list[list[str]] = []

    def fake_subprocess_run(command, **kwargs):
        calls.append(command)
        if command[0] == "/usr/bin/unsquashfs":
            raise subprocess.CalledProcessError(1, command)
        cwd = Path(kwargs.get("cwd", tmp_path))
        root = cwd / "squashfs-root"
        root.mkdir(parents=True, exist_ok=True)
        (root / "AppRun").write_text("#!/bin/sh\nexit 0\n")
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(
        smoke.shutil, "which", lambda cmd: "/usr/bin/unsquashfs" if cmd == "unsquashfs" else None
    )
    monkeypatch.setattr(smoke.subprocess, "run", fake_subprocess_run)

    dest = tmp_path / "destination"
    res = smoke.extract_appimage_payload(artifact, dest, 60)
    assert res == dest
    assert (dest / "AppRun").is_file()
    assert len(calls) == 3
    assert calls[0][1] == "--appimage-offset"
    assert calls[1][0] == "/usr/bin/unsquashfs"
    assert calls[2][1] == "--appimage-extract"


def fake_apt(
    tmp_path: Path,
    monkeypatch,
    *,
    leave_behind: bool = False,
    package: str = "localsr",
    ran_worker: Path | None = None,
):
    """apt and dpkg on a fake root: install lays the package out, remove deletes it."""
    root = tmp_path / "root"
    host = root / "usr/bin/localsr-next"
    worker = root / "usr/lib/LocalSR/engine/localsr-worker"
    menu = root / "usr/share/applications/LocalSR.desktop"
    calls: list[list[str]] = []

    def fake_run(command, *, env, **_kwargs):
        calls.append(command)
        stdout = b""
        if command[:2] == ["dpkg-deb", "-f"]:
            stdout = package.encode() + b"\n"
        elif command[1:3] == ["apt-get", "install"]:
            for path in (host, worker):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x")
            menu.parent.mkdir(parents=True, exist_ok=True)
            menu.write_text("[Desktop Entry]\nName=LocalSR\nExec=localsr-next\n", encoding="utf-8")
            host.chmod(0o755)
            worker.chmod(0o755)
        elif command[0] == "dpkg-query":
            stdout = "\n".join(
                str(path) for path in (root / "usr", host.parent, host, worker, menu)
            ).encode()
        elif command[0] == str(host):
            Path(env["LOCALSR_SMOKE_REPORT"]).write_text(
                json.dumps(
                    {"passed": True, "worker": "ready", "worker_path": str(ran_worker or worker)}
                )
            )
        elif command[1:3] == ["apt-get", "remove"]:
            for path in (host, menu) if leave_behind else (host, worker, menu):
                path.unlink()
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr=b"")

    monkeypatch.setattr(smoke, "run", fake_run)
    monkeypatch.delenv("LOCALSR_SMOKE_BACKEND", raising=False)
    return calls, host


def test_deb_smoke_installs_with_apt_runs_the_installed_host_and_removes_it(
    tmp_path: Path, monkeypatch
) -> None:
    artifact = tmp_path / "LocalSR-v1.2.3-beta-Linux-CPU-amd64.deb"
    artifact.write_bytes(b"deb")
    calls, host = fake_apt(tmp_path, monkeypatch)

    payload = smoke.smoke(artifact, tmp_path / "report.json")

    assert payload["worker"] == "ready"
    assert ["sudo", "apt-get", "install", "-y", str(artifact.resolve())] in calls
    assert [str(host), "--headless-smoke-test"] in calls
    assert calls[-1] == ["sudo", "apt-get", "remove", "-y", "localsr"]
    assert not host.exists()


def test_deb_smoke_fails_when_apt_remove_leaves_files(tmp_path: Path, monkeypatch) -> None:
    artifact = tmp_path / "LocalSR.deb"
    artifact.write_bytes(b"deb")
    fake_apt(tmp_path, monkeypatch, leave_behind=True)

    with pytest.raises(RuntimeError, match="left the package's files"):
        smoke.smoke(artifact, tmp_path / "report.json")


def test_deb_smoke_refuses_another_package_name(tmp_path: Path, monkeypatch) -> None:
    artifact = tmp_path / "LocalSR.deb"
    artifact.write_bytes(b"deb")
    calls, _host = fake_apt(tmp_path, monkeypatch, package="local-sr")

    with pytest.raises(RuntimeError, match="not localsr"):
        smoke.smoke(artifact, tmp_path / "report.json")
    assert not any("install" in command for command in calls)


def test_deb_smoke_fails_when_the_host_runs_an_engine_apt_did_not_install(
    tmp_path: Path, monkeypatch
) -> None:
    artifact = tmp_path / "LocalSR.deb"
    artifact.write_bytes(b"deb")
    build_tree = tmp_path / "build/worker-dist/engine/localsr-worker"
    build_tree.parent.mkdir(parents=True)
    build_tree.write_bytes(b"x")
    calls, _host = fake_apt(tmp_path, monkeypatch, ran_worker=build_tree)

    with pytest.raises(RuntimeError, match="not the engine apt installed"):
        smoke.smoke(artifact, tmp_path / "report.json")
    assert calls[-1] == ["sudo", "apt-get", "remove", "-y", "localsr"]


def test_deb_forbids_engine_chunks_and_checks_desktop_exec(tmp_path) -> None:
    import stat

    usr_bin = tmp_path / "usr/bin"
    apps = tmp_path / "usr/share/applications"
    usr_bin.mkdir(parents=True)
    apps.mkdir(parents=True)
    host_bin = usr_bin / "localsr-next"
    host_bin.write_bytes(b"")
    host_bin.chmod(stat.S_IRWXU)
    desktop = apps / "LocalSR.desktop"
    desktop.write_text("[Desktop Entry]\nName=LocalSR\nExec=localsr-next %U\n", encoding="utf-8")
    listing = [str(host_bin), str(desktop)]

    host, _files = smoke.deb_host_and_files(listing)
    assert host.name == "localsr-next"

    # /usr/bin/engine-chunks must never be shipped in the .deb.
    tool_bin = usr_bin / "engine-chunks"
    tool_bin.write_bytes(b"")
    tool_bin.chmod(stat.S_IRWXU)
    with pytest.raises(RuntimeError, match="engine-chunks"):
        smoke.deb_host_and_files(listing + [str(tool_bin)])
    tool_bin.unlink()

    # Any extra program in /usr/bin is still refused.
    other_bin = usr_bin / "other"
    other_bin.write_bytes(b"")
    other_bin.chmod(stat.S_IRWXU)
    with pytest.raises(RuntimeError, match="one program"):
        smoke.deb_host_and_files(listing + [str(other_bin)])
    other_bin.unlink()

    # .desktop Exec= must point at the host binary.
    desktop.write_text("[Desktop Entry]\nName=LocalSR\nExec=wrong-bin\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Exec="):
        smoke.deb_host_and_files(listing)

    desktop.write_text("[Desktop Entry]\nName=LocalSR\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Exec="):
        smoke.deb_host_and_files(listing)


OLD_ENGINE = ("localsr-worker.exe", "_internal/onnxruntime-1.32.0.dist-info/RECORD")
NEW_ENGINE = ("localsr-worker.exe", "_internal/onnxruntime-1.31.1.dist-info/RECORD")


def _fake_update_chain(calls: list[str], uninstall):
    """Installers that write their engine over what is there (as NSIS /UPDATE does), and an
    uninstaller that does what `uninstall` says."""

    def fake_run(command, **kwargs):
        assert isinstance(command, str)
        calls.append(command)
        if " _?=" in command:
            code = uninstall(Path(command.split(" _?=", 1)[1]))
        else:
            install_dir = Path(command.split(" /D=", 1)[1])
            engine = NEW_ENGINE if "new-setup.exe" in command else OLD_ENGINE
            for name in ("localsr-next.exe", "uninstall.exe", *(f"engine/{e}" for e in engine)):
                (install_dir / name).parent.mkdir(parents=True, exist_ok=True)
                (install_dir / name).write_bytes(b"installed")
            code = 0
        if code and kwargs.get("check", True):
            raise subprocess.CalledProcessError(code, command)
        return subprocess.CompletedProcess(command, code)

    return fake_run


def _remove(install_dir: Path, names) -> None:
    for name in names:
        (install_dir / name).unlink(missing_ok=True)
    for folder in sorted(install_dir.rglob("*"), key=lambda p: -len(p.parts)):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


def _run_chain(tmp_path: Path, monkeypatch, uninstall) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(smoke, "_windows_is_elevated", lambda: False)
    monkeypatch.setattr(smoke, "_verify_windows_file_associations", lambda **_kw: None)
    monkeypatch.setattr(smoke, "run", _fake_update_chain(calls, uninstall))
    older = [tmp_path / "old-0.6.4-setup.exe", tmp_path / "old-0.7.0-setup.exe"]
    smoke.check_windows_update_then_uninstall(older, tmp_path / "new-setup.exe", {}, 240)
    return calls


def test_windows_update_then_uninstall_leaves_only_what_the_user_put_there(
    tmp_path: Path, monkeypatch
) -> None:
    seen: dict[str, bytes] = {}

    def fixed(install_dir: Path) -> int:
        # The user's files are there when the uninstaller runs, and it keeps them.
        seen.update(
            {
                p.relative_to(install_dir).as_posix(): p.read_bytes()
                for p in install_dir.rglob("*")
                if p.is_file() and "installed" != p.read_text(errors="replace")
            }
        )
        _remove(
            install_dir, ["localsr-next.exe", *(f"engine/{e}" for e in OLD_ENGINE + NEW_ENGINE)]
        )
        return 0

    calls = _run_chain(tmp_path, monkeypatch, fixed)

    assert set(seen) == {"engine/exports/photo_x4.png", "notes.txt"}
    install, *updates, uninstall = calls
    assert "old-0.6.4-setup.exe" in install and "/UPDATE" not in install
    # As the in-app updater runs it: /UPDATE, the engine managed by the updater, /D= last.
    assert ["old-0.7.0-setup.exe" in updates[0], "new-setup.exe" in updates[1]] == [True, True]
    for update in updates:
        assert " /S /UPDATE /LOCALSR_ENGINE_MANAGED=1 /D=" in update
    assert "uninstall.exe" in uninstall and " /S _?=" in uninstall


@pytest.mark.parametrize(
    "uninstall,problem",
    [
        # 0.7.0: the files only 0.6.4's engine had made it stop, on every try.
        (
            lambda d: _remove(d, [f"engine/{e}" for e in NEW_ENGINE]) or 2,
            "exited with 2",
        ),
        (lambda d: _remove(d, [f"engine/{e}" for e in NEW_ENGINE]) or 0, "onnxruntime-1.32.0"),
        (lambda d: shutil.rmtree(d / "engine") or 0, "photo_x4.png"),
    ],
    ids=["stops-like-0.7.0", "leaves-old-engine-files", "deletes-the-users-file"],
)
def test_windows_update_then_uninstall_fails_unless_only_the_users_files_stay(
    tmp_path: Path, monkeypatch, uninstall, problem: str
) -> None:
    with pytest.raises(RuntimeError, match=problem):
        _run_chain(tmp_path, monkeypatch, uninstall)


def test_run_windows_normal_user_allocates_full_mandatory_label_buffer_and_checks_exit_code() -> (
    None
):
    import ctypes

    assert hasattr(smoke, "_pack_token_mandatory_label"), (
        "_pack_token_mandatory_label helper missing"
    )
    fake_sid = b"\x01\x01\x00\x00\x00\x00\x00\x10\x00\x20\x00\x00"
    buf, total_size = smoke._pack_token_mandatory_label(fake_sid, 0x20)
    label_size = ctypes.sizeof(smoke._TokenMandatoryLabel)
    assert total_size == label_size + len(fake_sid)
    assert ctypes.sizeof(buf) >= total_size
    parsed = smoke._TokenMandatoryLabel.from_buffer(buf)
    assert parsed.Attributes == 0x20
    assert parsed.Sid == ctypes.addressof(buf) + label_size
    assert buf.raw[label_size : label_size + len(fake_sid)] == fake_sid

    source = (ROOT / "scripts/smoke_tauri_installer.py").read_text(encoding="utf-8")
    fn = source.split("def _run_windows_normal_user(", 1)[1].split(
        "\ndef _smoke_windows_install(", 1
    )[0]
    assert "if not kernel32.GetExitCodeProcess(" in fn
    assert "ctypes.byref(label)" not in fn


def test_windows_temporary_directory_grants_current_user_dacl_when_elevated(monkeypatch) -> None:
    icacls_calls: list[list[str]] = []

    with monkeypatch.context() as m:
        m.setattr(smoke, "windows_host", lambda: True)
        m.setattr(sys, "platform", "win32")
        m.setattr(smoke, "_windows_is_elevated", lambda: True)
        m.setattr(smoke, "_windows_current_user_sid", lambda: "S-1-5-21-1000", raising=False)
        m.setattr(smoke.tempfile, "mkdtemp", lambda **_kwargs: r"C:\Temp\lsr-123")
        m.setattr(smoke.shutil, "rmtree", lambda *_a, **_kw: None)
        m.setattr(
            smoke.subprocess,
            "run",
            lambda cmd, **_kw: (
                icacls_calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, b"", b"")
            ),
        )
        with smoke.temporary_directory(prefix="localsr-test-") as temporary:
            assert temporary == r"C:\Temp\lsr-123"

    assert icacls_calls == [
        ["icacls", r"C:\Temp\lsr-123", "/grant", "*S-1-5-21-1000:(OI)(CI)F", "/Q"]
    ]


def test_windows_smoke_settings_uninstall_checks_hklm_key_and_pending_renames(
    tmp_path: Path, monkeypatch
) -> None:
    artifact = tmp_path / "LocalSR-setup.exe"
    write_pe(artifact, 0x014C)
    report = tmp_path / "report.json"
    program_files = tmp_path / "Program Files"
    program_files.mkdir()
    monkeypatch.setenv("ProgramFiles", str(program_files))
    monkeypatch.setattr(smoke, "_windows_is_elevated", lambda: True)
    elevated_calls: list[list[str] | str] = []

    def fake_run(command, **kwargs):
        elevated_calls.append(command)
        if isinstance(command, str) and " /D=" in command:
            if kwargs.get("check", True) is False:
                return subprocess.CompletedProcess(command, 2)
            install_dir = Path(command.split(" /D=", 1)[1])
            install_dir.mkdir(parents=True)
            write_pe(install_dir / "LocalSR.exe", 0x8664)
            write_licences(install_dir)
            write_pe(install_dir / "uninstall.exe", 0x014C)
            write_pe(install_dir / "engine" / "localsr-worker.exe", 0x8664)
            return subprocess.CompletedProcess(command, 0)
        if isinstance(command, list) and command[1:] == ["--headless-smoke-test"]:
            worker = Path(command[0]).parent / "engine" / "localsr-worker.exe"
            report.write_text(
                json.dumps({"passed": True, "worker": "ready", "worker_path": str(worker)}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(command, 0)
        if isinstance(command, str) and " _?=" in command:
            if kwargs.get("check", True) is False:
                return subprocess.CompletedProcess(command, 2)
            install_dir = Path(command.split(" _?=", 1)[1])
            (install_dir / "LocalSR.exe").unlink(missing_ok=True)
            if "/ELEVATED" in command:
                shutil.rmtree(install_dir, ignore_errors=True)
            return subprocess.CompletedProcess(command, 0)
        return subprocess.CompletedProcess(command, 0)

    def fake_normal(command, **_kwargs):
        if " /D=" in command:
            install_dir = Path(command.split(" /D=", 1)[1])
            install_dir.mkdir(parents=True)
            write_pe(install_dir / "LocalSR.exe", 0x8664)
            write_licences(install_dir)
            write_pe(install_dir / "uninstall.exe", 0x014C)
            write_pe(install_dir / "engine" / "localsr-worker.exe", 0x8664)
        else:
            install_dir = Path(command.split(" _?=", 1)[1])
            (install_dir / "LocalSR.exe").unlink(missing_ok=True)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(smoke, "run", fake_run)
    monkeypatch.setattr(smoke, "_run_windows_normal_user", fake_normal)
    monkeypatch.setattr(smoke, "_verify_windows_file_associations", lambda **_kw: None)
    monkeypatch.setattr(smoke, "_hklm_uninstall_key_exists", lambda: False, raising=False)
    monkeypatch.setattr(smoke, "_pending_file_rename_operations", lambda: [], raising=False)

    smoke.smoke_windows(artifact, report, {}, 240)
    settings_uninstalls = [
        c for c in elevated_calls if isinstance(c, str) and "/AllUsers /ELEVATED _?=" in c
    ]
    assert len(settings_uninstalls) == 1

    # Fail if HKLM Uninstall key remains after Settings uninstall.
    monkeypatch.setattr(smoke, "_hklm_uninstall_key_exists", lambda: True, raising=False)
    with pytest.raises(RuntimeError, match="HKLM"):
        smoke.smoke_windows(artifact, report, {}, 240)

    # Fail if PendingFileRenameOperations references the uninstalled folder.
    monkeypatch.setattr(smoke, "_hklm_uninstall_key_exists", lambda: False, raising=False)
    expected_dir = program_files / f"LocalSR-smoke-{smoke.os.getpid()}"
    monkeypatch.setattr(
        smoke,
        "_pending_file_rename_operations",
        lambda: [rf"\??\{expected_dir}\uninstall.exe"],
        raising=False,
    )
    with pytest.raises(RuntimeError, match="PendingFileRenameOperations"):
        smoke.smoke_windows(artifact, report, {}, 240)


def test_macos_app_smoke_rejects_disabled_updater_wrong_engine_version_or_external_worker(
    tmp_path: Path,
) -> None:
    from release_targets import expected_update_identity, target

    commit = "0123456789abcdef0123456789abcdef01234567"
    app = tmp_path / "LocalSR.app"
    worker = app / "Contents" / "Resources" / "engine" / "localsr-worker"
    worker.parent.mkdir(parents=True)
    worker.write_bytes(b"worker")

    valid_update = expected_update_identity(target("macos-arm64-mps"), commit)
    valid_payload: dict[str, object] = {
        "app": "LocalSR",
        "version": "0.8.0-beta",
        "passed": True,
        "worker": "ready",
        "worker_path": str(worker),
        "update": valid_update,
    }
    report = tmp_path / "host-smoke.json"
    report.write_text(json.dumps(valid_payload), encoding="utf-8")

    verified = smoke.verify_app_smoke_report(
        report,
        app=app,
        expected_version="0.8.0-beta",
        target_id="macos-arm64-mps",
        commit=commit,
    )
    assert verified["version"] == "0.8.0-beta"
    assert json.loads(report.read_text(encoding="utf-8"))["commit"] == commit
    assert (
        smoke.main(
            [
                "--verify-report",
                str(report),
                "--app",
                str(app),
                "--expected-version",
                "0.8.0-beta",
                "--update-target",
                "macos-arm64-mps",
                "--commit",
                commit,
            ]
        )
        == 0
    )

    external_engine = (
        tmp_path
        / "Library"
        / "Application Support"
        / "LocalSR"
        / "next"
        / "engines"
        / "macos-arm64-mps-old"
        / "localsr-worker"
    )
    external_engine.parent.mkdir(parents=True)
    external_engine.write_bytes(b"old-installed-worker")
    other_bundle_worker = (
        tmp_path / "Other.app" / "Contents" / "Resources" / "engine" / "localsr-worker"
    )
    other_bundle_worker.parent.mkdir(parents=True)
    other_bundle_worker.write_bytes(b"other-worker")

    bad_cases: list[tuple[str, dict[str, object], str]] = [
        ("passed-false", valid_payload | {"passed": False}, "smoke failed"),
        ("worker-not-ready", valid_payload | {"worker": "failed"}, "smoke failed"),
        (
            "disabled-updater",
            valid_payload | {"update": valid_update | {"enabled": False}},
            "update identity",
        ),
        (
            "wrong-engine-id",
            valid_payload | {"update": valid_update | {"engine_id": "macos-arm64-mps-" + "0" * 64}},
            "update identity",
        ),
        (
            "wrong-target",
            valid_payload | {"update": valid_update | {"target": "darwin-aarch64-cpu-native"}},
            "update identity",
        ),
        (
            "wrong-backend",
            valid_payload | {"update": valid_update | {"backend": "cpu"}},
            "update identity",
        ),
        (
            "wrong-kind",
            valid_payload | {"update": valid_update | {"kind": "portable"}},
            "update identity",
        ),
        ("wrong-version", valid_payload | {"version": "0.7.4-beta"}, "version"),
        ("missing-version", {k: v for k, v in valid_payload.items() if k != "version"}, "version"),
        (
            "external-installed-worker",
            valid_payload | {"worker_path": str(external_engine)},
            "outside the tested bundle",
        ),
        (
            "other-bundle-worker",
            valid_payload | {"worker_path": str(other_bundle_worker)},
            "outside the tested bundle",
        ),
        (
            "missing-worker-path",
            {k: v for k, v in valid_payload.items() if k != "worker_path"},
            "worker_path",
        ),
    ]
    for label, broken, pattern in bad_cases:
        with pytest.raises(RuntimeError, match=pattern):
            smoke.validate_macos_app_smoke(
                broken,
                app=app,
                expected_version="0.8.0-beta",
                target_id="macos-arm64-mps",
                commit=commit,
            )
        bad_report = tmp_path / f"{label}.json"
        bad_report.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(RuntimeError, match=pattern):
            smoke.verify_app_smoke_report(
                bad_report,
                app=app,
                expected_version="0.8.0-beta",
                target_id="macos-arm64-mps",
                commit=commit,
            )


def test_macos_smoke_scopes_temporary_home_only_to_host_invocation(
    tmp_path: Path, monkeypatch
) -> None:
    artifact = tmp_path / "LocalSR.dmg"
    artifact.write_bytes(b"dmg")
    mount = tmp_path / "mounted"
    app = mount / "LocalSR.app"
    executable = app / "Contents" / "MacOS" / "localsr-next"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"host")
    with (app / "Contents" / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleExecutable": "localsr-next"}, handle)

    original_home = "/Users/original-release-home"
    caller_env = {"HOME": original_home}
    seen_homes: list[str | None] = []

    monkeypatch.setattr(smoke, "mount_dmg", lambda *_args: (mount, "/dev/test"))
    monkeypatch.setattr(smoke, "detach_dmg", lambda *_args: None)

    def fake_run(command, *, env, **_kwargs):
        seen_homes.append(env.get("HOME"))
        assert env.get("HOME") != original_home
        assert env.get("HOME") and Path(env["HOME"]).is_dir()
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(smoke, "run", fake_run)
    smoke.smoke_macos(artifact, tmp_path / "report.json", caller_env, 240)

    assert len(seen_homes) == 1
    assert caller_env["HOME"] == original_home
    assert not Path(seen_homes[0]).exists()


def test_macos_release_script_runs_preflight_isolated_host_smoke_and_dmg_arch_check() -> None:
    script = (ROOT / "scripts" / "release_macos_beta.sh").read_text(encoding="utf-8")
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    build_pos = code.index("scripts/build_tauri_preview.py")
    for check_cmd in (
        "scripts/check_release_version.py",
        "scripts/check_beta_readiness.py --require-beta-ready",
        "scripts/check_desktop_architecture.py",
        "scripts/export_desktop_catalog.py --check",
        "scripts/export_desktop_steps.py --check",
        "scripts/fetch_extra_sources.py --platform macos-arm64 --verify-only",
    ):
        assert check_cmd in code, f"missing preflight check: {check_cmd}"
        assert code.index(check_cmd) < build_pos, f"{check_cmd} must run before building"

    assert "export HOME=" not in code
    assert 'HOME="$HOST_SMOKE_HOME"' in code
    assert "scripts/smoke_tauri_installer.py --verify-report" in code
    assert "--update-target macos-arm64-mps" in code

    dmg_pos = code.index("scripts/make_macos_dmg.py")
    arch_check = (
        'scripts/verify_tauri_release_package.py "$DMG" --platform macos --architecture arm64'
    )
    assert arch_check in code
    assert code.index(arch_check) > dmg_pos


def test_verify_windows_file_associations_enforces_open_with_shadows_and_uninstall(
    tmp_path: Path, monkeypatch
) -> None:
    import types

    registry: dict[tuple[int, str], dict[str, str]] = {}

    class FakeKey:
        def __init__(self, root: int, subkey: str, values: dict[str, str]) -> None:
            self._root = root
            self._subkey = subkey
            self._values = values

        def __enter__(self) -> "FakeKey":
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    readonly_keys: set[tuple[int, str]] = set()
    noread_keys: set[tuple[int, str]] = set()

    def open_key(root: int, subkey: str, _reserved: int = 0, access: int = 0x20019) -> FakeKey:
        if (root, subkey) in noread_keys:
            raise PermissionError(subkey)
        if (access & 0x0002) and (root, subkey) in readonly_keys:
            raise PermissionError(subkey)
        if (root, subkey) in registry:
            return FakeKey(root, subkey, registry[(root, subkey)])
        prefix = f"{subkey}\\"
        if any(r == root and k.startswith(prefix) for r, k in registry):
            return FakeKey(root, subkey, {})
        raise FileNotFoundError(subkey)

    def enum_key(key: FakeKey, index: int) -> str:
        prefix = f"{key._subkey}\\"
        children = sorted(
            {
                k[len(prefix) :].split("\\", 1)[0]
                for r, k in registry
                if r == key._root and k.startswith(prefix)
            }
        )
        if 0 <= index < len(children):
            return children[index]
        raise OSError(259, "No more data is available")

    def query_value_ex(key: FakeKey, name: str) -> tuple[str, int]:
        if name not in key._values:
            raise FileNotFoundError(name)
        return key._values[name], 1

    fake_winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=1,
        HKEY_LOCAL_MACHINE=2,
        KEY_SET_VALUE=0x0002,
        OpenKey=open_key,
        EnumKey=enum_key,
        QueryValueEx=query_value_ex,
    )
    monkeypatch.setattr(smoke, "windows_host", lambda: True)
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
    install_dir = tmp_path / "LocalSR"
    install_dir.mkdir()
    exe_str = str((install_dir / "localsr-next.exe").resolve())

    # Valid installed CurrentUser state passes
    registry[(1, r"Software\Classes\Applications\localsr-next.exe\SupportedTypes")] = {
        ".png": "",
        ".dng": "",
        ".mp4": "",
        ".mkv": "",
    }
    registry[(1, r"Software\Classes\.localsr-run")] = {"": "LocalSR run request"}
    registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    registry[(1, r"Software\Classes\LocalSR run request\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    smoke._verify_windows_file_associations(
        all_users=False, installed=True, install_dir=install_dir
    )

    # Stale or malformed open command fails closed even when SupportedTypes and ProgID exist
    registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")] = {
        "": r'"C:\WrongDir\localsr-next.exe" "%1"'
    }
    with pytest.raises(RuntimeError, match="shell\\\\open\\\\command"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=True, install_dir=install_dir
        )
    registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    registry[(1, r"Software\Classes\LocalSR run request\shell\open\command")] = {"": f'"{exe_str}"'}
    with pytest.raises(RuntimeError, match="LocalSR run request\\\\shell\\\\open\\\\command"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=True, install_dir=install_dir
        )
    registry[(1, r"Software\Classes\LocalSR run request\shell\open\command")] = {
        "": f'"{exe_str}" "unexpected" "%1"'
    }
    with pytest.raises(RuntimeError, match="LocalSR run request\\\\shell\\\\open\\\\command"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=True, install_dir=install_dir
        )
    registry[(1, r"Software\Classes\LocalSR run request\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }

    # Verify native Windows NSIS ACL probe SDDL masks deny DELETE (0x10000) and KEY_SET_VALUE (0x0002)
    # while retaining WRITE_DAC (0x40000) for finally: restoration.
    import re as _re

    import verify_windows_nsis_file_associations as nsis_verify

    ro_match = _re.search(r"0x[0-9a-fA-F]+", nsis_verify.READONLY_DACL)
    nr_match = _re.search(r"0x[0-9a-fA-F]+", nsis_verify.NOREAD_DACL)
    nq_match = _re.search(r"0x[0-9a-fA-F]+", nsis_verify.NOQUERY_DACL)
    assert ro_match is not None and nr_match is not None and nq_match is not None
    ro_mask = int(ro_match.group(0), 16)
    nr_mask = int(nr_match.group(0), 16)
    nq_mask = int(nq_match.group(0), 16)
    assert (ro_mask & 0x10000) == 0, "READONLY_DACL must not grant DELETE (0x10000)"
    assert (ro_mask & 0x00002) == 0, "READONLY_DACL must not grant KEY_SET_VALUE (0x0002)"
    assert (ro_mask & 0x40000) == 0x40000, "READONLY_DACL must retain WRITE_DAC (0x40000)"
    assert (nr_mask & 0x10000) == 0, "NOREAD_DACL must not grant DELETE (0x10000)"
    assert (nr_mask & 0x20019) != 0x20019 and (nr_mask & 0x00019) == 0
    assert (nr_mask & 0x40000) == 0x40000, "NOREAD_DACL must retain WRITE_DAC (0x40000)"
    assert (nq_mask & 0x50008) == 0x50008, "NOQUERY_DACL must grant WRITE_DAC|DELETE|ENUM"
    assert (nq_mask & 0x00003) == 0, "NOQUERY_DACL must deny KEY_QUERY_VALUE and KEY_SET_VALUE"

    # Empty "" HKCU shadow on .png fails closed
    registry[(1, r"Software\Classes\.png")] = {"": ""}
    with pytest.raises(RuntimeError, match="shadowing HKLM"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=True, install_dir=install_dir
        )
    del registry[(1, r"Software\Classes\.png")]

    # Leftover legacy ProgID or legacy .__localsr_bak fails closed when installed
    registry[(1, r"Software\Classes\LocalSR image input")] = {"": "hijack"}
    with pytest.raises(RuntimeError, match="hijacked media ProgID"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=True, install_dir=install_dir
        )
    del registry[(1, r"Software\Classes\LocalSR image input")]
    registry[(1, r"Software\Classes\LocalSR video input.__localsr_bak")] = {"": "staging"}
    with pytest.raises(RuntimeError, match="LocalSR video input\\.__localsr_bak"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=True, install_dir=install_dir
        )
    registry[(1, r"Software\Classes\LocalSR video input.__localsr_bak\shell\open\command")] = {
        "": r'"C:\ForeignInstall\localsr-next.exe" "%1"'
    }
    smoke._verify_windows_file_associations(
        all_users=False, installed=True, install_dir=install_dir
    )
    del registry[(1, r"Software\Classes\LocalSR video input.__localsr_bak")]
    del registry[(1, r"Software\Classes\LocalSR video input.__localsr_bak\shell\open\command")]
    registry[(1, r"Software\Classes\LocalSR image input\shell\open\command")] = {
        "": r'"C:\ForeignInstall\localsr-next.exe" "%1"'
    }
    registry[(1, r"Software\Classes\LocalSR image input.__localsr_bak\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    with pytest.raises(RuntimeError, match="LocalSR image input\\.__localsr_bak"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=True, install_dir=install_dir
        )
    del registry[(1, r"Software\Classes\LocalSR image input\shell\open\command")]
    del registry[(1, r"Software\Classes\LocalSR image input.__localsr_bak\shell\open\command")]

    # AllUsers tolerates WRP read-only/unreadable unowned HKLM keys, while CurrentUser rejects them
    registry[(2, r"Software\Classes\Applications\localsr-next.exe\SupportedTypes")] = {
        ".png": "",
        ".dng": "",
        ".mp4": "",
        ".mkv": "",
    }
    registry[(2, r"Software\Classes\.localsr-run")] = {"": "LocalSR run request"}
    registry[(2, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    registry[(2, r"Software\Classes\LocalSR run request\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    registry[(2, r"Software\Classes\.png")] = {
        "": "PhotoViewer.PNG",
        "LocalSR image input_backup": "PhotoViewer.PNG",
    }
    readonly_keys.add((2, r"Software\Classes\.png"))
    noread_keys.add((2, r"Software\Classes\.mkv"))
    smoke._verify_windows_file_associations(all_users=True, installed=True, install_dir=install_dir)
    readonly_keys.clear()
    with pytest.raises(RuntimeError, match="LocalSR image input_backup"):
        smoke._verify_windows_file_associations(
            all_users=True, installed=True, install_dir=install_dir
        )
    noread_keys.clear()
    del registry[(2, r"Software\Classes\.png")]
    for hklm_k in [k for k in registry if k[0] == 2]:
        del registry[hklm_k]

    # Uninstall must clear Applications\localsr-next.exe (including partial command-less residue),
    # .__localsr_bak trees, and .localsr-run markers while tolerating a foreign Open-With owner.
    with pytest.raises(RuntimeError, match="pointing to"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=False, install_dir=install_dir
        )
    del registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")]
    with pytest.raises(RuntimeError, match="without shell\\\\open\\\\command"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=False, install_dir=install_dir
        )
    # Restored command-less foreign registration carrying a custom shell verb (or NoOpenWith) is valid
    registry[(1, r"Software\Classes\Applications\localsr-next.exe")] = {
        "FriendlyAppName": "OtherVendor"
    }
    registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\edit\command")] = {
        "": r'"D:\OtherVendor\edit.exe" "%1"'
    }
    del registry[(1, r"Software\Classes\LocalSR run request\shell\open\command")]
    registry[(1, r"Software\Classes\LocalSR run request")] = {"NoOpenWith": ""}
    registry[(1, r"Software\Classes\LocalSR run request\shell\aaa_preview\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    registry[(1, r"Software\Classes\.localsr-run")] = {"": "LocalSR run request"}
    smoke._verify_windows_file_associations(
        all_users=False, installed=False, install_dir=install_dir
    )
    # Hybrid tree with owned shell\open\command AND foreign shell\edit\command is classified foreign
    registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    smoke._verify_windows_file_associations(
        all_users=False, installed=False, install_dir=install_dir
    )
    registry.clear()
    registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")] = {
        "": r'"C:\ForeignInstall\localsr-next.exe" "%1"'
    }
    registry[(1, r"Software\Classes\LocalSR run request\shell\open\command")] = {
        "": r'"C:\ForeignInstall\localsr-next.exe" "%1"'
    }
    registry[(1, r"Software\Classes\.localsr-run")] = {
        "": "LocalSR run request",
        "LocalSR run request_backup": "prior.run",
    }
    registry[(1, r"Software\Classes\LocalSR image input\shell\open\command")] = {
        "": r'"C:\ForeignLegacyInstall\localsr-next.exe" "%1"'
    }
    registry[(1, r"Software\Classes\.png")] = {
        "": "LocalSR image input",
        "LocalSR image input_backup": "PhotoViewer.PNG",
    }
    smoke._verify_windows_file_associations(
        all_users=False, installed=False, install_dir=install_dir
    )
    registry[(1, r"Software\Classes\LocalSR image input\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    with pytest.raises(RuntimeError, match="hijacked media ProgID"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=False, install_dir=install_dir
        )
    del registry[(1, r"Software\Classes\LocalSR image input\shell\open\command")]
    del registry[(1, r"Software\Classes\.png")]
    # Pre-captured 8.3 short-path alias still detects stale owned commands after uninstall deletes the binary
    short_exe = r"C:\Users\RUNNER~1\AppData\Local\Temp\LOCALS~1\LOCALS~1.EXE"
    registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")] = {
        "": f'"{short_exe}" "%1"'
    }
    with pytest.raises(RuntimeError, match="pointing to"):
        smoke._verify_windows_file_associations(
            all_users=False,
            installed=False,
            install_dir=install_dir,
            extra_exe_aliases={short_exe.lower()},
        )
    registry[
        (1, r"Software\Classes\Applications\localsr-next.exe.__localsr_bak\shell\open\command")
    ] = {"": f'"{exe_str}" "%1"'}
    with pytest.raises(RuntimeError, match="__localsr_bak"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=False, install_dir=install_dir
        )
    registry.clear()
    registry[(1, r"Software\Classes\LocalSR run request.__localsr_bak")] = {"": "orphan"}
    with pytest.raises(RuntimeError, match="__localsr_bak"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=False, install_dir=install_dir
        )
    registry.clear()
    registry[(1, r"Software\Classes\LocalSR image input.__localsr_bak")] = {"": "orphan"}
    with pytest.raises(RuntimeError, match="LocalSR image input\\.__localsr_bak"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=False, install_dir=install_dir
        )
    registry[(1, r"Software\Classes\LocalSR image input\shell\open\command")] = {
        "": r'"C:\ForeignLegacyInstall\localsr-next.exe" "%1"'
    }
    smoke._verify_windows_file_associations(
        all_users=False, installed=False, install_dir=install_dir
    )
    registry[(1, r"Software\Classes\LocalSR image input.__localsr_bak\shell\open\command")] = {
        "": f'"{exe_str}" "%1"'
    }
    with pytest.raises(RuntimeError, match="LocalSR image input\\.__localsr_bak"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=False, install_dir=install_dir
        )
    registry.clear()
    registry[(1, r"Software\Classes\.localsr-run")] = {"LocalSR run request_keep_key": "1"}
    with pytest.raises(RuntimeError, match="LocalSR run request_keep_key"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=False, install_dir=install_dir
        )
    registry.clear()
    # Foreign handler whose arguments happen to mention install_dir, or a custom helper/custom
    # arguments inside install_dir (foreign under NSIS LocalSRCheckCommandOwned), must NOT be
    # misclassified as owned; and LocalSR.__preserved owned by another install is allowed while
    # an uncleaned LocalSR.__preserved owned by install_dir fails even when live is foreign.
    registry[(1, r"Software\Classes\LocalSR image input\shell\open\command")] = {
        "": f'"C:\\OtherApp\\viewer.exe" "{exe_str}" "%1"'
    }
    registry[(1, r"Software\Classes\.png")] = {"": "LocalSR image input"}
    smoke._verify_windows_file_associations(
        all_users=False, installed=False, install_dir=install_dir
    )
    helper_str = str((install_dir / "vendor-helper.exe").resolve())
    registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")] = {
        "": f'"{helper_str}" "%1"'
    }
    registry[(1, r"Software\Classes\LocalSR run request\shell\open\command")] = {
        "": f'"{exe_str}" --inspect "%1"'
    }
    registry[(1, r"Software\Classes\LocalSR.__preserved\Applications\localsr-next.exe")] = {
        "__localsr_preserved_owner_cmd": r'"C:\DirB\localsr-next.exe" "%1"'
    }
    smoke._verify_windows_file_associations(
        all_users=False, installed=False, install_dir=install_dir
    )
    registry[(1, r"Software\Classes\LocalSR.__preserved\Applications\localsr-next.exe")] = {
        "__localsr_preserved_owner_cmd": f'"{exe_str}" "%1"'
    }
    with pytest.raises(RuntimeError, match="LocalSR\\.__preserved"):
        smoke._verify_windows_file_associations(
            all_users=False, installed=False, install_dir=install_dir
        )
    del registry[(1, r"Software\Classes\Applications\localsr-next.exe\shell\open\command")]
    del registry[(1, r"Software\Classes\LocalSR run request\shell\open\command")]
    registry[(1, r"Software\Classes\LocalSR.__preserved\Applications\localsr-next.exe")] = {
        "__localsr_preserved_owner_cmd": r'"C:\DirB\localsr-next.exe" "%1"'
    }
    smoke._verify_windows_file_associations(
        all_users=False, installed=False, install_dir=install_dir
    )
    registry.clear()
    smoke._verify_windows_file_associations(
        all_users=False, installed=False, install_dir=install_dir
    )
