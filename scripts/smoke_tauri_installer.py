#!/usr/bin/env python3
"""Install or mount a Tauri preview package and verify its bundled worker boots.

A .deb is installed and removed with apt on the runner itself (sudo).
"""

from __future__ import annotations

import argparse
import ctypes
import glob
import hashlib
import json
import os
import plistlib
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from release_targets import expected_update_identity, target

PE_ARCHES = {0x014C: "x86", 0x8664: "x86_64", 0xAA64: "arm64"}


def _windows_current_user_sid() -> str:
    """Return the SID string (S-1-5-...) of the current process's TokenUser on Windows."""
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]

    token = wintypes.HANDLE()
    # TOKEN_QUERY = 0x0008, TokenUser = 1
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        if needed.value == 0:
            raise ctypes.WinError(ctypes.get_last_error())
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(token, 1, buf, needed.value, ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid_ptr = ctypes.c_void_p.from_buffer(buf).value
        if not sid_ptr:
            raise RuntimeError("TokenUser returned a null SID pointer")
        sid_text_ptr = ctypes.c_void_p()
        if not advapi32.ConvertSidToStringSidW(
            ctypes.c_void_p(sid_ptr), ctypes.byref(sid_text_ptr)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(sid_text_ptr.value)
        finally:
            kernel32.LocalFree(sid_text_ptr)
    finally:
        kernel32.CloseHandle(token)


def _grant_windows_temp_dir_dacl(path: str) -> None:
    """Grant the current account's own SID inheritable full control on an elevated mkdtemp().

    Python 3.11.10+ and 3.12.4+ create mkdtemp() directories with a protected 0o700 DACL.
    Under an elevated CI administrator, the creator owner resolves to BUILTIN\\Administrators,
    which is deny-only in the de-elevated LUA token used by _run_windows_normal_user().
    """
    if not windows_host() or sys.platform != "win32" or not _windows_is_elevated():
        return
    sid = _windows_current_user_sid()
    subprocess.run(
        ["icacls", path, "/grant", f"*{sid}:(OI)(CI)F", "/Q"],
        check=True,
        capture_output=True,
    )


@contextmanager
def temporary_directory(prefix: str, dir: Path | str | None = None) -> Iterator[str]:
    path = tempfile.mkdtemp(prefix=prefix, dir=dir)
    try:
        _grant_windows_temp_dir_dacl(path)
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=windows_host())


def run(
    command: list[str] | str,
    *,
    env: dict[str, str],
    timeout: float,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    print("+", command if isinstance(command, str) else " ".join(command), flush=True)
    try:
        result = subprocess.run(
            command,
            env=env,
            timeout=timeout,
            check=False,
            capture_output=True,
        )
    except subprocess.TimeoutExpired as error:
        print_process_output(error.stdout, error.stderr)
        raise
    if result.returncode:
        print_process_output(result.stdout, result.stderr)
    if check:
        result.check_returncode()
    return result


def print_process_output(stdout: bytes | str | None, stderr: bytes | str | None) -> None:
    for label, content in (("stdout", stdout), ("stderr", stderr)):
        if isinstance(content, bytes):
            decoded = content.decode(errors="replace").strip()
        else:
            decoded = (content or "").strip()
        if decoded:
            print(f"--- process {label} ---\n{decoded}", flush=True)


def app_executable(app: Path) -> Path:
    plist_path = app / "Contents" / "Info.plist"
    with plist_path.open("rb") as handle:
        executable_name = plistlib.load(handle).get("CFBundleExecutable")
    if not executable_name:
        raise RuntimeError(f"CFBundleExecutable is missing from {plist_path}")
    executable = app / "Contents" / "MacOS" / str(executable_name)
    if not executable.is_file():
        raise RuntimeError(f"app executable is missing: {executable}")
    return executable


def mount_dmg(artifact: Path, env: dict[str, str], timeout: float) -> tuple[Path, str]:
    result = run(
        ["hdiutil", "attach", "-nobrowse", "-readonly", "-plist", str(artifact)],
        env=env,
        timeout=timeout,
    )
    payload = plistlib.loads(result.stdout)
    entities = payload.get("system-entities", [])
    mount_points = [entry.get("mount-point") for entry in entities if entry.get("mount-point")]
    devices = [entry.get("dev-entry") for entry in entities if entry.get("dev-entry")]
    if not mount_points or not devices:
        raise RuntimeError("hdiutil did not return a mounted volume and device")
    return Path(mount_points[-1]), str(devices[-1])


def detach_dmg(device: str, env: dict[str, str], timeout: float, attempts: int = 5) -> None:
    for attempt in range(attempts):
        result = run(
            ["hdiutil", "detach", device],
            env=env,
            timeout=timeout,
            check=False,
        )
        if result.returncode == 0:
            return
        if attempt + 1 < attempts:
            # The app has exited, but its worker or LaunchServices can retain a
            # read handle for a fraction of a second on a cold mounted bundle.
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"could not detach the mounted test image {device}")


def smoke_macos(artifact: Path, report: Path, env: dict[str, str], timeout: float) -> None:
    mount, device = mount_dmg(artifact, env, timeout)
    try:
        apps = sorted(mount.glob("*.app"))
        if len(apps) != 1:
            raise RuntimeError(f"expected one app in the DMG, found {len(apps)}")
        with temporary_directory(prefix="localsr-macos-smoke-home-") as smoke_home:
            smoke_env = {**env, "HOME": smoke_home}
            run(
                # Run before Tauri/WebView/single-instance initialization. A
                # developer preview may already be open on an acceptance Mac; a
                # normal --smoke-test launch would then forward to that process
                # and falsely exit without testing the mounted bundle's worker.
                [str(app_executable(apps[0])), "--headless-smoke-test"],
                env=smoke_env,
                timeout=timeout,
            )
            verify_backend(report, smoke_env, timeout)
    finally:
        detach_dmg(device, env, min(timeout, 30.0))


# The licence files the Windows installer puts beside LocalSR.exe. LICENSE-WINDOWS.txt is also
# the installer's licence page, with the end-user terms of the Microsoft Visual C++ runtime.
WINDOWS_LICENCE_FILES = (
    "LICENSE",
    "LICENSE-EXCEPTIONS",
    "THIRD_PARTY_NOTICES.md",
    "RUST_CRATES_NOTICES.md",
    "LICENSE-WINDOWS.txt",
)


def check_installed_windows_licences(install_dir: Path) -> None:
    missing = [name for name in WINDOWS_LICENCE_FILES if not (install_dir / name).is_file()]
    if missing:
        raise RuntimeError(f"the installer did not install {', '.join(missing)} in {install_dir}")
    terms = (install_dir / "LICENSE-WINDOWS.txt").read_text(encoding="utf-8-sig")
    if "Microsoft Visual C++ runtime files" not in terms or "AGPL-3.0-only" not in terms:
        raise RuntimeError("the installed LICENSE-WINDOWS.txt is not LocalSR's licence page")


def installed_windows_executable(directory: Path) -> Path:
    candidates = sorted(
        path
        for path in directory.rglob("*.exe")
        if not path.name.lower().startswith(("uninstall", "unins"))
        and not {"engine", "resources"}.intersection(
            part.lower() for part in path.relative_to(directory).parts[:-1]
        )
    )
    preferred = [path for path in candidates if "localsr" in path.name.lower()]
    if not preferred:
        raise RuntimeError(f"could not find the installed LocalSR executable in {directory}")
    return min(preferred, key=lambda path: (len(path.relative_to(directory).parts), path.name))


def read_pe_arch(path: Path) -> str:
    with path.open("rb") as stream:
        header = stream.read(65536)
    if len(header) < 64 or header[:2] != b"MZ":
        raise RuntimeError(f"{path.name} is not a PE binary")
    offset = struct.unpack_from("<I", header, 0x3C)[0]
    if offset + 6 > len(header) or header[offset : offset + 4] != b"PE\0\0":
        raise RuntimeError(f"{path.name} has an invalid PE header")
    machine = struct.unpack_from("<H", header, offset + 4)[0]
    return PE_ARCHES.get(machine, f"pe-machine-0x{machine:04x}")


def record_windows_payload_architectures(
    artifact: Path, install_dir: Path, executable: Path, report: Path
) -> None:
    payload = json.loads(report.read_text(encoding="utf-8"))
    worker_value = payload.get("worker_path")
    if not isinstance(worker_value, str) or not worker_value:
        raise RuntimeError("the installed worker did not report its executable path")
    worker = Path(worker_value).resolve()
    root = install_dir.resolve()
    binaries = (("host", executable.resolve()), ("worker", worker))
    native_payloads = []
    for role, binary in binaries:
        if not binary.is_file():
            raise RuntimeError(f"installed {role} executable is missing: {binary}")
        try:
            relative = binary.relative_to(root)
        except ValueError as error:
            raise RuntimeError(f"installed {role} escaped the test directory: {binary}") from error
        native_payloads.append(
            {
                "role": role,
                "path": relative.as_posix(),
                "format": "PE",
                "architecture": read_pe_arch(binary),
            }
        )
    package_arch: dict[str, object] = {
        "package_type": "nsis",
        "container": {
            "role": "nsis-bootstrap",
            "format": "PE",
            "architecture": read_pe_arch(artifact),
        },
        "native_payloads": native_payloads,
    }
    internal_dir = worker.parent / "_internal"
    edit_dir = internal_dir / "edit"
    if edit_dir.is_dir():
        sd_cli = edit_dir / "sd-cli.exe"
        libraries = {
            item.name: read_pe_arch(item)
            for item in sorted(edit_dir.iterdir())
            if item.is_file() and item.suffix.lower() == ".dll"
        }
        package_arch["edit_runtime"] = {
            "present": True,
            "path": edit_dir.relative_to(root).as_posix(),
            "executable": sd_cli.name if sd_cli.is_file() else None,
            "executable_architecture": read_pe_arch(sd_cli) if sd_cli.is_file() else None,
            "libraries": libraries,
        }
    elif internal_dir.is_dir():
        package_arch["edit_runtime"] = {
            "present": False,
            "path": edit_dir.relative_to(root).as_posix(),
        }
    if internal_dir.is_dir():
        # The deflate wheel's extension (libdeflate for TIFF strips, png_writer.py), which
        # verify_tauri_release_package.py requires in every frozen engine.
        package_arch["deflate_extension"] = [
            {"path": item.relative_to(root).as_posix(), "architecture": read_pe_arch(item)}
            for item in sorted((internal_dir / "deflate").glob("_deflate*.pyd"))
        ]
    payload["package_architecture"] = package_arch
    report.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def windows_host() -> bool:
    """True when the smoke runs on Windows. Tests patch this, never the global ``os.name``:
    with ``os.name`` changed, every ``Path()`` in the process (pytest's own included) raises."""
    return os.name == "nt"


def _windows_is_elevated() -> bool:
    if not windows_host():
        return False
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    token = wintypes.HANDLE()
    # TOKEN_QUERY = 0x0008, TokenElevation = 20
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        return True
    try:
        elevated = wintypes.DWORD(0)
        returned = wintypes.DWORD(0)
        if not advapi32.GetTokenInformation(
            token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(returned)
        ):
            return True
        return bool(elevated.value)
    finally:
        kernel32.CloseHandle(token)


def _build_windows_cmdline(args: list[str], *, raw_tail: str | None = None) -> str:
    """Build a Windows command line, appending NSIS /D= or _?= unquoted and last."""
    cmdline = subprocess.list2cmdline(args)
    if raw_tail is None:
        return cmdline
    if any(ch in raw_tail for ch in ("\0", "\r", "\n")):
        raise ValueError(f"invalid control character in Windows raw switch: {raw_tail!r}")
    return f"{cmdline} {raw_tail}"


class _TokenMandatoryLabel(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", ctypes.c_uint32)]


def _pack_token_mandatory_label(
    sid_bytes: bytes, attributes: int = 0x20
) -> tuple[ctypes.Array[ctypes.c_char], int]:
    """Pack TOKEN_MANDATORY_LABEL and its SID into one contiguous buffer of size
    `sizeof(TOKEN_MANDATORY_LABEL) + len(sid_bytes)` for SetTokenInformation(TokenIntegrityLevel).
    """
    label_size = ctypes.sizeof(_TokenMandatoryLabel)
    total_size = label_size + len(sid_bytes)
    buf = ctypes.create_string_buffer(total_size)
    sid_addr = ctypes.addressof(buf) + label_size
    if sid_bytes:
        ctypes.memmove(sid_addr, sid_bytes, len(sid_bytes))
    header = _TokenMandatoryLabel(sid_addr, attributes)
    ctypes.memmove(ctypes.addressof(buf), ctypes.byref(header), label_size)
    return buf, total_size


def _hklm_uninstall_key_exists() -> bool:
    if not windows_host() or sys.platform != "win32":
        return False
    import winreg

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\LocalSR"
    access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, access):
            return True
    except FileNotFoundError:
        return False


def _pending_file_rename_operations() -> list[str]:
    if not windows_host() or sys.platform != "win32":
        return []
    import winreg

    key_path = r"SYSTEM\CurrentControlSet\Control\Session Manager"
    access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, access) as key:
            value, _kind = winreg.QueryValueEx(key, "PendingFileRenameOperations")
    except FileNotFoundError:
        return []
    if isinstance(value, list):
        return [str(entry) for entry in value if entry]
    return [str(value)] if value else []


def _normalize_windows_reg_path(value: str) -> str:
    cleaned = value.strip().replace("/", "\\")
    for prefix in ("\\??\\", "\\\\?\\"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    return cleaned.rstrip("\\").lower()


def _pending_file_rename_matches(install_dir: Path, entries: list[str] | None = None) -> list[str]:
    target = _normalize_windows_reg_path(str(install_dir))
    if not target:
        return []
    prefix = target + "\\"
    source = _pending_file_rename_operations() if entries is None else entries
    matches: list[str] = []
    for entry in source:
        norm = _normalize_windows_reg_path(entry)
        if norm == target or norm.startswith(prefix):
            matches.append(entry)
    return matches


def _run_windows_normal_user(
    command: list[str] | str,
    *,
    env: dict[str, str],
    timeout: float,
) -> subprocess.CompletedProcess[bytes]:
    """Run `command` as the same account without elevation, on elevated Windows CI.

    The token is the one UAC gives an administrator who did not elevate: a LUA-filtered copy
    of this process's token (administrators deny-only, privileges removed) at medium
    integrity, so TokenElevation is 0. A SAFER_LEVELID_NORMALUSER token is not enough: it
    drops the administrators group but still reports TokenElevation 1, and the installer
    refuses a CurrentUser install from it.
    """
    from ctypes import wintypes

    cmdline = command if isinstance(command, str) else subprocess.list2cmdline(command)
    print("+ [normal-user]", cmdline, flush=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.CreateRestrictedToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.SetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    advapi32.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi32.GetLengthSid.restype = wintypes.DWORD

    # TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | TOKEN_QUERY | TOKEN_ADJUST_DEFAULT
    # | TOKEN_ADJUST_SESSIONID
    own = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x18B, ctypes.byref(own)):
        raise ctypes.WinError(ctypes.get_last_error())
    restricted = wintypes.HANDLE()
    try:
        # DISABLE_MAX_PRIVILEGE = 0x1, LUA_TOKEN = 0x4
        if not advapi32.CreateRestrictedToken(
            own, 0x1 | 0x4, 0, None, 0, None, 0, None, ctypes.byref(restricted)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(own)

    # Medium mandatory level S-1-16-8192; SE_GROUP_INTEGRITY = 0x20; TokenIntegrityLevel = 25.
    medium = ctypes.c_void_p()
    authority = (ctypes.c_ubyte * 6)(0, 0, 0, 0, 0, 16)
    if not advapi32.AllocateAndInitializeSid(
        ctypes.byref(authority), 1, 8192, 0, 0, 0, 0, 0, 0, 0, ctypes.byref(medium)
    ):
        kernel32.CloseHandle(restricted)
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        sid_len = advapi32.GetLengthSid(medium)
        if sid_len <= 0:
            kernel32.CloseHandle(restricted)
            raise ctypes.WinError(ctypes.get_last_error())
        sid_bytes = ctypes.string_at(medium, sid_len)
        label_buf, size = _pack_token_mandatory_label(sid_bytes, 0x20)
        if not advapi32.SetTokenInformation(restricted, 25, label_buf, size):
            kernel32.CloseHandle(restricted)
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        advapi32.FreeSid(medium)

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    si = STARTUPINFOW(cb=ctypes.sizeof(STARTUPINFOW))
    pi = PROCESS_INFORMATION()
    env_block = "\0".join(f"{k}={v}" for k, v in env.items()) + "\0\0"
    env_buf = ctypes.create_unicode_buffer(env_block)
    # CREATE_UNICODE_ENVIRONMENT = 0x00000400
    try:
        ok = advapi32.CreateProcessAsUserW(
            restricted,
            None,
            ctypes.create_unicode_buffer(cmdline),
            None,
            None,
            False,
            0x00000400,
            env_buf,
            None,
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            wait = kernel32.WaitForSingleObject(pi.hProcess, int(timeout * 1000))
            if wait != 0:
                kernel32.TerminateProcess(pi.hProcess, 1)
                raise subprocess.TimeoutExpired(command, timeout)
            exit_code = wintypes.DWORD(1)
            if not kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(exit_code)):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel32.CloseHandle(pi.hThread)
            kernel32.CloseHandle(pi.hProcess)
    finally:
        kernel32.CloseHandle(restricted)
    result = subprocess.CompletedProcess(command, int(exit_code.value), stdout=b"", stderr=b"")
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, command)
    return result


def _smoke_windows_install(
    artifact: Path,
    install_dir: Path,
    report: Path,
    env: dict[str, str],
    timeout: float,
    *,
    install_args: tuple[str, ...] = (),
    settings_uninstall: bool = False,
) -> None:
    report.unlink(missing_ok=True)
    elevated_current_user = "/AllUsers" not in install_args and _windows_is_elevated()
    install_cmd = _build_windows_cmdline(
        [str(artifact), "/S", *install_args], raw_tail=f"/D={install_dir}"
    )
    if elevated_current_user:
        # Elevated CurrentUser installs must fail closed with exit code 2 without writing files.
        refused_install = run(install_cmd, env=env, timeout=timeout, check=False)
        if refused_install.returncode != 2 or install_dir.exists():
            raise RuntimeError(
                f"elevated CurrentUser installer did not refuse with exit code 2 "
                f"(got {refused_install.returncode})"
            )
        _run_windows_normal_user(install_cmd, env=env, timeout=timeout)
    else:
        run(install_cmd, env=env, timeout=timeout)
    executable = installed_windows_executable(install_dir)
    exe_aliases, dir_aliases = _windows_install_path_aliases(install_dir)
    check_installed_windows_licences(install_dir)
    _verify_windows_file_associations(
        all_users="/AllUsers" in install_args,
        installed=True,
        install_dir=install_dir,
        extra_exe_aliases=exe_aliases,
        extra_dir_aliases=dir_aliases,
    )
    # A Windows service or CI runner may run in Session 0, with no
    # interactive desktop. Exercise the installed Rust host and bundled worker before
    # WebView initialization so this acceptance test does not require an
    # interactive desktop.
    run([str(executable), "--headless-smoke-test"], env=env, timeout=timeout)
    validate_report(report)
    record_windows_payload_architectures(artifact, install_dir, executable, report)
    payload_path = install_dir / "engine-payload.json"
    if payload_path.is_file():
        data = json.loads(report.read_text())
        data["engine_payload"] = json.loads(payload_path.read_text())
        data["engine_payload_sha256"] = hashlib.sha256(payload_path.read_bytes()).hexdigest()
        report.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    verify_backend(report, env, timeout)
    uninstallers = sorted(install_dir.glob("[Uu]ninstall*.exe")) + sorted(
        install_dir.glob("unins*.exe")
    )
    if not uninstallers:
        raise RuntimeError(f"installer did not create an uninstaller in {install_dir}")
    uninstall_switches = [str(uninstallers[0]), "/S"]
    if settings_uninstall:
        uninstall_switches.extend(("/AllUsers", "/ELEVATED"))
    uninstall_cmd = _build_windows_cmdline(uninstall_switches, raw_tail=f"_?={install_dir}")
    if elevated_current_user:
        # Elevated CurrentUser uninstall must fail closed with exit code 2 without touching HKCU/files.
        refused = run(uninstall_cmd, env=env, timeout=timeout, check=False)
        if refused.returncode != 2 or not executable.exists():
            raise RuntimeError(
                f"elevated CurrentUser uninstaller did not refuse with exit code 2 "
                f"(got {refused.returncode})"
            )
        _run_windows_normal_user(uninstall_cmd, env=env, timeout=timeout)
    else:
        run(uninstall_cmd, env=env, timeout=timeout)
    if executable.exists():
        raise RuntimeError(f"uninstaller left the installed executable behind: {executable}")
    _verify_windows_file_associations(
        all_users="/AllUsers" in install_args,
        installed=False,
        install_dir=install_dir,
        extra_exe_aliases=exe_aliases,
        extra_dir_aliases=dir_aliases,
    )
    if settings_uninstall:
        if _hklm_uninstall_key_exists():
            raise RuntimeError(
                "Settings /AllUsers /ELEVATED uninstall left HKLM Uninstall key behind"
            )
        pending = _pending_file_rename_matches(install_dir)
        if pending:
            raise RuntimeError(
                f"Settings /AllUsers /ELEVATED uninstall queued PendingFileRenameOperations: {pending}"
            )
        if install_dir.exists():
            leftover_files, _ = _files_and_folders(install_dir)
            unexpected = sorted(str(p) for p in leftover_files - {Path("uninstall.exe")})
            if unexpected:
                raise RuntimeError(
                    f"Settings /AllUsers /ELEVATED uninstall left payload files behind: {unexpected[:20]}"
                )
        deadline = time.monotonic() + min(timeout, 20.0)
        while (install_dir / "uninstall.exe").exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        if (install_dir / "uninstall.exe").exists():
            raise RuntimeError(
                f"post-exit cleanup helper left uninstall.exe behind in {install_dir}"
            )
    shutil.rmtree(install_dir, ignore_errors=True)


def smoke_windows(artifact: Path, report: Path, env: dict[str, str], timeout: float) -> None:
    with temporary_directory(prefix="localsr-next-installer-") as temporary:
        _smoke_windows_install(artifact, Path(temporary) / "user", report, env, timeout)
        if _windows_is_elevated():
            program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            all_users_dir = program_files / f"LocalSR-smoke-{os.getpid()}"
            try:
                _smoke_windows_install(
                    artifact,
                    all_users_dir,
                    report,
                    env,
                    timeout,
                    install_args=("/AllUsers",),
                    settings_uninstall=True,
                )
            finally:
                shutil.rmtree(all_users_dir, ignore_errors=True)
        else:
            _smoke_windows_install(
                artifact,
                Path(temporary) / "all",
                report,
                env,
                timeout,
                install_args=("/AllUsers",),
            )


def _files_and_folders(root: Path) -> tuple[set[Path], set[Path]]:
    files: set[Path] = set()
    folders: set[Path] = set()
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        (folders if path.is_dir() and not path.is_symlink() else files).add(relative)
    return files, folders


def _windows_path_variants(path: Path) -> set[str]:
    variants = {str(path).lower(), str(path.resolve()).lower()}
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        for fn_name in ("GetShortPathNameW", "GetLongPathNameW"):
            fn = getattr(kernel32, fn_name)
            fn.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
            fn.restype = ctypes.c_uint32
            buf = ctypes.create_unicode_buffer(32768)
            n = fn(str(path), buf, len(buf))
            if 0 < n < len(buf):
                variants.add(buf.value.lower())
    return variants


def _windows_install_path_aliases(install_dir: Path) -> tuple[set[str], set[str]]:
    """Capture long and 8.3 short aliases for `install_dir` and `localsr-next.exe`."""
    sep_chars = "\\/"
    target_exe = install_dir / "localsr-next.exe"
    dir_aliases = {v.rstrip(sep_chars) for v in _windows_path_variants(install_dir)}
    cur = install_dir
    dir_tail: list[str] = []
    while not cur.exists() and cur.parent != cur:
        dir_tail.append(cur.name)
        cur = cur.parent
    if cur.exists() and dir_tail:
        dir_suffix = "\\".join(reversed(dir_tail)).lower()
        for anc in _windows_path_variants(cur):
            dir_aliases.add(f"{anc.rstrip(sep_chars)}\\{dir_suffix}")

    exe_aliases = set(_windows_path_variants(target_exe))
    for d_alias in dir_aliases:
        exe_aliases.add(f"{d_alias}\\localsr-next.exe")
        exe_aliases.add(f"{d_alias}\\locals~1.exe")
    return exe_aliases, dir_aliases


def _verify_windows_file_associations(
    *,
    all_users: bool,
    installed: bool,
    install_dir: Path,
    extra_exe_aliases: set[str] | None = None,
    extra_dir_aliases: set[str] | None = None,
) -> None:
    """Assert Windows Software\\Classes never hijacks media types and cleans up on uninstall."""
    if not windows_host():
        return
    import winreg

    root = winreg.HKEY_LOCAL_MACHINE if all_users else winreg.HKEY_CURRENT_USER
    scope = "HKLM" if all_users else "HKCU"
    app_key_path = r"Software\Classes\Applications\localsr-next.exe"
    computed_exes, computed_dirs = _windows_install_path_aliases(install_dir)
    sep_chars = "\\/"
    expected_candidates = computed_exes | {item.lower() for item in (extra_exe_aliases or set())}
    for raw_dir in computed_dirs | (extra_dir_aliases or set()):
        dir_norm = raw_dir.rstrip(sep_chars).lower()
        if dir_norm:
            expected_candidates.add(f"{dir_norm}\\localsr-next.exe")
            expected_candidates.add(f"{dir_norm}\\locals~1.exe")

    def _exe_matches_install(exe_part: str) -> bool:
        if not exe_part or '"' in exe_part:
            return False
        if exe_part.lower() in expected_candidates:
            return True
        exe_path = Path(exe_part)
        return exe_path.exists() and str(exe_path.resolve()).lower() in expected_candidates

    def command_matches_install(raw_cmd: str) -> bool:
        stripped = raw_cmd.strip()
        if not stripped.startswith('"') or not stripped.endswith('" "%1"'):
            return False
        return _exe_matches_install(stripped[1:-6])

    def command_owned_by_install(raw_cmd: str) -> bool:
        if command_matches_install(raw_cmd):
            return True
        stripped = raw_cmd.strip()
        if stripped.startswith('"') or not stripped.endswith(' "%1"'):
            return False
        return _exe_matches_install(stripped[:-5])

    def key_exists(subkey: str) -> bool:
        try:
            with winreg.OpenKey(root, subkey):
                return True
        except FileNotFoundError:
            return False

    transient_markers = (
        "__localsr_bak_in_flight",
        "__localsr_bak_complete",
        "__localsr_bak_target_cmd",
        "__localsr_bak_deleting_live",
        "__localsr_bak_live_cleared",
        "__localsr_tx_committed",
        "__localsr_preserved_ext",
        "__localsr_preserved_ext_type",
        "__localsr_preserved_owner_cmd",
        "__localsr_preserved_ready",
        "__localsr_restore_in_flight",
    )

    def classify_existing_tree(tree_subkey: str) -> str:
        has_open_cmd_key = True
        cmd_val = ""
        try:
            with winreg.OpenKey(root, rf"{tree_subkey}\shell\open\command") as cmd_key:
                cmd_val = str(winreg.QueryValueEx(cmd_key, "")[0]).strip()
        except FileNotFoundError:
            has_open_cmd_key = False
        has_owned_cmd = False
        if cmd_val:
            if not command_owned_by_install(cmd_val):
                return "foreign"
            has_owned_cmd = True
        with winreg.OpenKey(root, tree_subkey) as tree_key:
            try:
                winreg.QueryValueEx(tree_key, "NoOpenWith")
                return "foreign"
            except FileNotFoundError:
                pass
        try:
            shell_key = winreg.OpenKey(root, rf"{tree_subkey}\shell")
        except FileNotFoundError:
            shell_key = None
        if shell_key is not None:
            with shell_key:
                verb_idx = 0
                while True:
                    try:
                        verb = winreg.EnumKey(shell_key, verb_idx)
                    except OSError:
                        break
                    verb_idx += 1
                    try:
                        with winreg.OpenKey(
                            root, rf"{tree_subkey}\shell\{verb}\command"
                        ) as verb_cmd_key:
                            try:
                                verb_cmd = str(winreg.QueryValueEx(verb_cmd_key, "")[0]).strip()
                            except FileNotFoundError:
                                verb_cmd = ""
                            if verb_cmd:
                                if not command_owned_by_install(verb_cmd):
                                    return "foreign"
                                has_owned_cmd = True
                            try:
                                delegate = str(
                                    winreg.QueryValueEx(verb_cmd_key, "DelegateExecute")[0]
                                ).strip()
                            except FileNotFoundError:
                                delegate = ""
                            if delegate:
                                return "foreign"
                    except FileNotFoundError:
                        pass
                    try:
                        with winreg.OpenKey(
                            root, rf"{tree_subkey}\shell\{verb}\DropTarget"
                        ) as drop_key:
                            clsid = str(winreg.QueryValueEx(drop_key, "CLSID")[0]).strip()
                            if clsid:
                                return "foreign"
                    except FileNotFoundError:
                        pass
        return "owned" if (has_open_cmd_key or has_owned_cmd) else "partial"

    foreign_legacy_classes: set[str] = set()
    for legacy_class in ("LocalSR image input", "LocalSR video input"):
        if not key_exists(rf"Software\Classes\{legacy_class}"):
            continue
        if classify_existing_tree(rf"Software\Classes\{legacy_class}") != "foreign":
            raise RuntimeError(f"{scope} still has hijacked media ProgID {legacy_class!r}")
        foreign_legacy_classes.add(legacy_class)

    for ext in (".png", ".jpg", ".mp4", ".mkv"):
        try:
            key_ctx = winreg.OpenKey(root, rf"Software\Classes\{ext}")
        except OSError as exc:
            if isinstance(exc, FileNotFoundError) or (
                all_users and isinstance(exc, PermissionError)
            ):
                continue
            raise
        with key_ctx as key:
            try:
                default_val, _ = winreg.QueryValueEx(key, "")
            except FileNotFoundError:
                default_val = None
            if (
                default_val in ("LocalSR image input", "LocalSR video input")
                and default_val not in foreign_legacy_classes
            ):
                raise RuntimeError(
                    f"{scope}\\Software\\Classes\\{ext} default still points to {default_val!r}"
                )
            if not all_users and default_val == "":
                raise RuntimeError(
                    f"HKCU\\Software\\Classes\\{ext} has empty '' default shadowing HKLM"
                )
            for bkp_class in ("LocalSR image input", "LocalSR video input"):
                if bkp_class in foreign_legacy_classes:
                    continue
                bkp = f"{bkp_class}_backup"
                try:
                    winreg.QueryValueEx(key, bkp)
                except FileNotFoundError:
                    continue
                if all_users:
                    key_set_value = getattr(winreg, "KEY_SET_VALUE", 0x0002)
                    try:
                        with winreg.OpenKey(root, rf"Software\Classes\{ext}", 0, key_set_value):
                            pass
                    except OSError as exc:
                        if isinstance(exc, PermissionError):
                            continue
                        raise
                raise RuntimeError(f"{scope}\\Software\\Classes\\{ext} still has {bkp!r}")

    def verify_backup_tree(bak_subkey: str, *, live_is_foreign: bool, actor: str) -> None:
        if not key_exists(bak_subkey):
            return
        with winreg.OpenKey(root, bak_subkey) as bak_key:
            try:
                target_cmd = str(
                    winreg.QueryValueEx(bak_key, "__localsr_bak_target_cmd")[0]
                ).strip()
            except FileNotFoundError:
                target_cmd = ""
        if target_cmd:
            if command_owned_by_install(target_cmd):
                raise RuntimeError(
                    f"{actor} left staging backup {scope}\\{bak_subkey} pointing to {install_dir}"
                )
            return
        state = classify_existing_tree(bak_subkey)
        if state == "foreign":
            return
        try:
            with winreg.OpenKey(root, rf"{bak_subkey}\shell\open\command") as cmd_key:
                cmd_val = str(winreg.QueryValueEx(cmd_key, "")[0]).strip()
        except FileNotFoundError:
            cmd_val = ""
        if not cmd_val and live_is_foreign:
            return
        if cmd_val and command_owned_by_install(cmd_val):
            raise RuntimeError(
                f"{actor} left staging backup {scope}\\{bak_subkey} pointing to {install_dir}"
            )
        raise RuntimeError(f"{actor} left staging backup {scope}\\{bak_subkey} behind")

    if installed:
        for sample_ext in (".png", ".dng", ".mp4", ".mkv"):
            with winreg.OpenKey(root, rf"{app_key_path}\SupportedTypes") as st_key:
                winreg.QueryValueEx(st_key, sample_ext)
        with winreg.OpenKey(root, rf"{app_key_path}\shell\open\command") as app_cmd_key:
            app_cmd = str(winreg.QueryValueEx(app_cmd_key, "")[0])
            if not command_matches_install(app_cmd):
                raise RuntimeError(
                    f"unexpected {scope}\\{app_key_path}\\shell\\open\\command: {app_cmd!r} (expected {install_dir})"
                )
        with winreg.OpenKey(root, r"Software\Classes\.localsr-run") as run_key:
            val, _ = winreg.QueryValueEx(run_key, "")
            if val != "LocalSR run request":
                raise RuntimeError(f"unexpected .localsr-run ProgID: {val!r}")
        with winreg.OpenKey(
            root, r"Software\Classes\LocalSR run request\shell\open\command"
        ) as run_cmd_key:
            run_cmd = str(winreg.QueryValueEx(run_cmd_key, "")[0])
            if not command_matches_install(run_cmd):
                raise RuntimeError(
                    f"unexpected {scope}\\Software\\Classes\\LocalSR run request\\shell\\open\\command: {run_cmd!r}"
                )
        for live_tree in (app_key_path, r"Software\Classes\LocalSR run request"):
            if key_exists(rf"{live_tree}.__localsr_bak"):
                raise RuntimeError(
                    f"installer left staging backup {scope}\\{live_tree}.__localsr_bak"
                )
            with winreg.OpenKey(root, live_tree) as tree_key:
                for transient_marker in transient_markers:
                    try:
                        winreg.QueryValueEx(tree_key, transient_marker)
                    except FileNotFoundError:
                        continue
                    raise RuntimeError(f"installer left {scope}\\{live_tree}::{transient_marker}")
        for legacy_class in ("LocalSR image input", "LocalSR video input"):
            verify_backup_tree(
                rf"Software\Classes\{legacy_class}.__localsr_bak",
                live_is_foreign=(legacy_class in foreign_legacy_classes),
                actor="installer",
            )
    else:

        def verify_uninstalled_live_tree(tree_subkey: str) -> bool:
            if not key_exists(tree_subkey):
                return False
            state = classify_existing_tree(tree_subkey)
            if state == "foreign":
                with winreg.OpenKey(root, tree_subkey) as tree_key:
                    for transient_marker in transient_markers:
                        try:
                            winreg.QueryValueEx(tree_key, transient_marker)
                        except FileNotFoundError:
                            continue
                        raise RuntimeError(
                            f"uninstaller left {scope}\\{tree_subkey}::{transient_marker}"
                        )
                return True
            if state == "partial":
                raise RuntimeError(
                    f"uninstaller left partial {scope}\\{tree_subkey} without shell\\open\\command"
                )
            raise RuntimeError(f"uninstaller left {scope}\\{tree_subkey} pointing to {install_dir}")

        app_is_foreign = verify_uninstalled_live_tree(app_key_path)
        run_is_foreign = verify_uninstalled_live_tree(r"Software\Classes\LocalSR run request")
        verify_backup_tree(
            rf"{app_key_path}.__localsr_bak",
            live_is_foreign=app_is_foreign,
            actor="uninstaller",
        )
        verify_backup_tree(
            r"Software\Classes\LocalSR run request.__localsr_bak",
            live_is_foreign=run_is_foreign,
            actor="uninstaller",
        )
        for legacy_class in ("LocalSR image input", "LocalSR video input"):
            verify_backup_tree(
                rf"Software\Classes\{legacy_class}.__localsr_bak",
                live_is_foreign=(legacy_class in foreign_legacy_classes),
                actor="uninstaller",
            )
        has_foreign_preserved = False
        for preserved_subkey in (
            r"Software\Classes\LocalSR.__preserved\Applications\localsr-next.exe",
            r"Software\Classes\LocalSR.__preserved\LocalSR run request",
        ):
            if not key_exists(preserved_subkey):
                continue
            with winreg.OpenKey(root, preserved_subkey) as p_key:
                try:
                    owner_cmd = str(
                        winreg.QueryValueEx(p_key, "__localsr_preserved_owner_cmd")[0]
                    ).strip()
                except FileNotFoundError:
                    owner_cmd = ""
            if not owner_cmd or command_owned_by_install(owner_cmd):
                raise RuntimeError(
                    f"uninstaller left {scope}\\{preserved_subkey} behind for {install_dir}"
                )
            has_foreign_preserved = True
        if not has_foreign_preserved and key_exists(r"Software\Classes\LocalSR.__preserved"):
            raise RuntimeError(
                f"uninstaller left {scope}\\Software\\Classes\\LocalSR.__preserved behind"
            )
        if not run_is_foreign:
            try:
                with winreg.OpenKey(root, r"Software\Classes\.localsr-run") as run_key:
                    try:
                        val, _ = winreg.QueryValueEx(run_key, "")
                    except FileNotFoundError:
                        val = None
                    if val == "LocalSR run request":
                        raise RuntimeError(
                            f"uninstaller left {scope}\\Software\\Classes\\.localsr-run pointing to LocalSR"
                        )
                    if not all_users and val == "":
                        raise RuntimeError(
                            "uninstaller left HKCU\\Software\\Classes\\.localsr-run empty '' shadow default"
                        )
                    for marker_name in (
                        "LocalSR run request_backup",
                        "LocalSR run request_keep_empty",
                        "LocalSR run request_keep_key",
                        "LocalSR run request_clear_empty",
                    ):
                        try:
                            winreg.QueryValueEx(run_key, marker_name)
                        except FileNotFoundError:
                            continue
                        raise RuntimeError(
                            f"uninstaller left {scope}\\Software\\Classes\\.localsr-run::{marker_name}"
                        )
            except FileNotFoundError:
                pass


def _registered_install_location() -> str | None:
    """Where the per-user uninstall entry says LocalSR is, or None without one."""
    if not windows_host():
        return None
    import winreg

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\LocalSR"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            return str(winreg.QueryValueEx(key, "InstallLocation")[0]).strip('"')
    except OSError:
        return None


def check_windows_update_then_uninstall(
    older: list[Path], artifact: Path, env: dict[str, str], timeout: float
) -> None:
    """Install `older[0]` for one user, update it through the other older installers and then
    to `artifact` as the in-app updater does, and uninstall it.

    0.7.0 (Notes 071): an update writes the new engine over the old one and leaves the files
    only the old engine had, and the per-user uninstall of such a copy stopped with exit 2 on
    every try. It must exit 0 and leave only what the user put into the folder (an output
    folder chosen inside the engine folder, a note beside the app) and uninstall.exe, which a
    run in place (`_?=`) cannot delete.
    """
    run_user = _run_windows_normal_user if _windows_is_elevated() else run
    with temporary_directory(prefix="localsr-update-uninstall-") as temporary:
        install_dir = Path(temporary) / "LocalSR"
        run_user(
            _build_windows_cmdline([str(older[0]), "/S"], raw_tail=f"/D={install_dir}"),
            env=env,
            timeout=timeout,
        )
        users = {
            Path("engine", "exports", "photo_x4.png"): b"the user's output",
            Path("notes.txt"): b"the user's note",
        }
        for relative, content in users.items():
            (install_dir / relative).parent.mkdir(parents=True, exist_ok=True)
            (install_dir / relative).write_bytes(content)
        for installer in [*older[1:], artifact]:
            run_user(
                _build_windows_cmdline(
                    [str(installer), "/S", "/UPDATE", "/LOCALSR_ENGINE_MANAGED=1"],
                    raw_tail=f"/D={install_dir}",
                ),
                env=env,
                timeout=timeout,
            )
        exe_aliases, dir_aliases = _windows_install_path_aliases(install_dir)
        _verify_windows_file_associations(
            all_users=False,
            installed=True,
            install_dir=install_dir,
            extra_exe_aliases=exe_aliases,
            extra_dir_aliases=dir_aliases,
        )
        uninstall = _build_windows_cmdline(
            [str(install_dir / "uninstall.exe"), "/S"], raw_tail=f"_?={install_dir}"
        )
        chain = " -> ".join(path.name for path in [*older, artifact])
        try:
            run_user(uninstall, env=env, timeout=timeout)
        except subprocess.CalledProcessError as error:
            left = sorted(str(path) for path in _files_and_folders(install_dir)[0])
            raise RuntimeError(
                f"the uninstall after {chain} exited with {error.returncode}; left: {left[:20]}"
            ) from error
        changed = [
            str(relative)
            for relative, content in users.items()
            if not (install_dir / relative).is_file()
            or (install_dir / relative).read_bytes() != content
        ]
        if changed:
            raise RuntimeError(f"the uninstall after {chain} removed the user's files: {changed}")
        files, folders = _files_and_folders(install_dir)
        extra = sorted(str(path) for path in files - {Path("uninstall.exe"), *users})
        needed = {parent for relative in users for parent in relative.parents if parent.parts}
        extra += sorted(f"{path}{os.sep}" for path in folders - needed)
        if extra:
            raise RuntimeError(f"the uninstall after {chain} left: {extra[:20]}")
        # The installer stores the long form of the folder; compare the folders themselves.
        location = _registered_install_location()
        if location and Path(location).is_dir() and os.path.samefile(location, install_dir):
            raise RuntimeError(f"the uninstall after {chain} kept its uninstall entry")
        _verify_windows_file_associations(
            all_users=False,
            installed=False,
            install_dir=install_dir,
            extra_exe_aliases=exe_aliases,
            extra_dir_aliases=dir_aliases,
        )
        print(f"ok: {chain}, uninstalled; only the user's files are left", flush=True)


def find_appimage_offset(artifact: Path) -> int | None:
    try:
        proc = subprocess.run(
            [str(artifact), "--appimage-offset"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        val = proc.stdout.strip()
        if val.isdigit():
            return int(val)
    except Exception:
        pass
    try:
        with artifact.open("rb") as f:
            head = f.read(16 * 1024 * 1024)
            idx = head.find(b"hsqs")
            if idx != -1:
                return idx
    except OSError:
        pass
    return None


def extract_appimage_payload(artifact: Path, destination: Path, timeout: float) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    unsquashfs = shutil.which("unsquashfs")
    if unsquashfs:
        offset = find_appimage_offset(artifact)
        offset_args = ["-o", str(offset)] if offset is not None else []
        cmd = [unsquashfs, "-f", "-q", "-d", str(destination)] + offset_args + [str(artifact)]
        try:
            subprocess.run(cmd, check=True, timeout=timeout)
            return destination
        except subprocess.CalledProcessError as error:
            print(
                f"unsquashfs failed (exit {error.returncode}); falling back to --appimage-extract",
                flush=True,
            )

    with tempfile.TemporaryDirectory(prefix="localsr-appimage-extract-") as temporary:
        subprocess.run(
            [str(artifact), "--appimage-extract"],
            cwd=temporary,
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=timeout,
        )
        root = Path(temporary) / "squashfs-root"
        for child in root.iterdir():
            shutil.move(str(child), str(destination / child.name))
    return destination


def resolve_extracted_apprun(extracted_root: Path) -> tuple[Path, Path]:
    root = extracted_root
    if not (root / "AppRun").is_file() and (root / "squashfs-root" / "AppRun").is_file():
        root = root / "squashfs-root"
    apprun = root / "AppRun"
    if not apprun.is_file():
        candidates = list(extracted_root.rglob("AppRun"))
        if candidates:
            apprun = candidates[0]
            root = apprun.parent
        else:
            raise RuntimeError(f"could not find AppRun in extracted AppImage: {extracted_root}")
    apprun.chmod(apprun.stat().st_mode | 0o111)
    return root, apprun


def smoke_linux(artifact: Path, report: Path, env: dict[str, str], timeout: float) -> None:
    artifact.chmod(artifact.stat().st_mode | 0o111)
    env = env.copy()
    env["APPIMAGE_EXTRACT_AND_RUN"] = "1"

    direct_smoke_passed = False
    skip_direct_smoke = bool(
        shutil.which("unsquashfs")
        and (
            env.get("LOCALSR_SMOKE_BACKEND") == "AMD-ROCm"
            or (artifact.stat().st_size > 5 * 1024 * 1024 * 1024)
        )
    )

    appimage_tmp_parent = Path(env.get("TMPDIR") or tempfile.gettempdir())
    appimage_tmp_parent.mkdir(parents=True, exist_ok=True)

    if not skip_direct_smoke:
        # Keep AppImage runtime extraction isolated from the job-wide scratch TMPDIR.
        # Large backend AppImages can otherwise trip over stale/colliding runtime
        # extraction state left by a previous launch attempt on the same runner.
        with temporary_directory(
            prefix="localsr-appimage-runtime-", dir=appimage_tmp_parent
        ) as appimage_tmp:
            direct_env = {**env, "TMPDIR": appimage_tmp}
            # A CI runner may not provide a functional GTK/Wayland session even
            # under Xvfb. Exercise the actual AppImage host, its
            # resource layout and bundled worker before WebView initialization.
            try:
                run([str(artifact), "--headless-smoke-test"], env=direct_env, timeout=timeout)
                direct_smoke_passed = True
            except subprocess.CalledProcessError as error:
                print(
                    f"Direct AppImage launch failed (exit {error.returncode}); "
                    "falling back to extracted payload smoke test.",
                    flush=True,
                )
    else:
        print(
            "Large backend AppImage detected; using unsquashfs payload extraction for smoke test.",
            flush=True,
        )

    if direct_smoke_passed and not env.get("LOCALSR_SMOKE_BACKEND"):
        return

    with tempfile.TemporaryDirectory(
        prefix="localsr-backend-appimage-", dir=appimage_tmp_parent
    ) as temporary:
        target_dest = Path(temporary) / "payload"
        extracted_root = extract_appimage_payload(artifact, target_dest, timeout)
        root, apprun = resolve_extracted_apprun(extracted_root)

        if not direct_smoke_passed:
            smoke_env = env.copy()
            smoke_env.pop("APPIMAGE_EXTRACT_AND_RUN", None)
            smoke_env["APPDIR"] = str(root.resolve())
            smoke_env["APPIMAGE"] = str(artifact.resolve())
            smoke_env["ARGV0"] = str(artifact.resolve())
            run([str(apprun), "--headless-smoke-test"], env=smoke_env, timeout=timeout)

        if env.get("LOCALSR_SMOKE_BACKEND"):
            workers = list(root.rglob("localsr-worker"))
            if len(workers) != 1:
                raise RuntimeError("AppImage does not contain exactly one frozen worker")
            verify_backend(report, env, timeout, worker=workers[0])


def verify_backend(
    report: Path, env: dict[str, str], timeout: float, *, worker: Path | None = None
) -> None:
    backend = env.get("LOCALSR_SMOKE_BACKEND")
    if not backend:
        return
    data = json.loads(report.read_text())
    worker = worker or Path(data["worker_path"])
    probe_path = report.with_name(report.stem + ".backend.json")
    probe_path.unlink(missing_ok=True)
    run(
        [str(worker), "--backend-probe", backend, "--output", str(probe_path)],
        env=env,
        timeout=timeout,
    )
    data["backend_probe"] = json.loads(probe_path.read_text())
    report.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def validate_report(report: Path) -> dict[str, object]:
    if not report.is_file():
        raise RuntimeError(f"desktop smoke report was not written: {report}")
    payload = json.loads(report.read_text(encoding="utf-8"))
    if payload.get("passed") is not True or payload.get("worker") != "ready":
        raise RuntimeError(f"desktop package smoke failed: {payload}")
    return payload


def check_update_identity(payload: dict[str, object], target_id: str, commit: str) -> None:
    """The installed host must carry its edition's updater key, feed target and engine id.

    Without them the build never checks its feed and shows no update switches.
    """
    expected = expected_update_identity(target(target_id), commit)
    if payload.get("update") != expected:
        raise RuntimeError(
            f"installed host has the wrong update identity: {payload.get('update')} "
            f"instead of {expected}"
        )


def validate_macos_app_smoke(
    payload: dict[str, object],
    *,
    app: Path,
    expected_version: str,
    target_id: str,
    commit: str,
) -> dict[str, object]:
    """Validate a macOS .app host smoke payload: handshake, version, worker path and update identity."""
    if payload.get("passed") is not True or payload.get("worker") != "ready":
        raise RuntimeError(f"desktop package smoke failed: {payload}")
    actual_version = payload.get("version")
    if actual_version != expected_version:
        raise RuntimeError(
            f"installed host reported version {actual_version!r}, expected {expected_version!r}"
        )
    worker_value = payload.get("worker_path")
    if not isinstance(worker_value, str) or not worker_value:
        raise RuntimeError("installed host did not report worker_path")
    expected_worker = (app / "Contents" / "Resources" / "engine" / "localsr-worker").resolve()
    actual_worker = Path(worker_value).resolve()
    if actual_worker != expected_worker:
        raise RuntimeError(
            f"installed host ran worker {actual_worker} outside the tested bundle "
            f"({expected_worker})"
        )
    check_update_identity(payload, target_id, commit)
    return payload


def verify_app_smoke_report(
    report: Path,
    *,
    app: Path,
    expected_version: str,
    target_id: str,
    commit: str,
) -> dict[str, object]:
    """Read, validate and stamp a macOS .app host smoke report."""
    payload = validate_report(report)
    validate_macos_app_smoke(
        payload,
        app=app,
        expected_version=expected_version,
        target_id=target_id,
        commit=commit,
    )
    record_commit(report, commit)
    return payload


def record_commit(report: Path, commit: str) -> None:
    """Stamp the release commit the build came from into its smoke report.

    The signing tool reads the stamp back: reports and downloads from another run's
    commit are refused before anything is signed.
    """
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["commit"] = commit
    report.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def resolve_artifact(pattern: str) -> Path:
    matches = [Path(value).resolve() for value in glob.glob(pattern)]
    if len(matches) != 1:
        raise RuntimeError(f"expected one artifact for {pattern!r}, found {len(matches)}")
    if not matches[0].is_file():
        raise RuntimeError(f"artifact is not a file: {matches[0]}")
    return matches[0]


FORBIDDEN_DEB_PROGRAMS = frozenset({"engine-chunks"})


def _desktop_exec_program(desktop_path: Path) -> str:
    """Return the executable token from the `[Desktop Entry]` `Exec=` line."""
    in_entry = False
    for raw_line in desktop_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_entry = line == "[Desktop Entry]"
            continue
        if in_entry and line.startswith("Exec="):
            value = line.split("=", 1)[1].strip()
            parts = shlex.split(value)
            if not parts:
                raise RuntimeError(f"{desktop_path.name} has an empty Exec= entry")
            return parts[0]
    raise RuntimeError(f"{desktop_path.name} is missing Exec= in [Desktop Entry]")


def deb_host_and_files(listing: list[str]) -> tuple[Path, list[Path]]:
    """The installed host and every file and link of the package, from `dpkg-query -L`."""
    paths = [Path(line) for line in listing if line.strip()]
    files = [path for path in paths if path.is_symlink() or path.is_file()]
    usr_bin_entries = [
        path for path in files if path.parent.name == "bin" and path.parent.parent.name == "usr"
    ]
    forbidden = [path for path in usr_bin_entries if path.name in FORBIDDEN_DEB_PROGRAMS]
    if forbidden:
        raise RuntimeError(f"the .deb must not install release tool(s) in /usr/bin: {forbidden}")
    programs = [path for path in usr_bin_entries if os.access(path, os.X_OK)]
    if len(programs) != 1:
        raise RuntimeError(f"the .deb must install one program in /usr/bin, not {programs}")
    host = programs[0]
    desktop_entries = [
        path for path in files if path.suffix == ".desktop" and path.parent.name == "applications"
    ]
    if not desktop_entries:
        raise RuntimeError("the .deb installs no applications menu entry")
    expected_execs = {host.name, f"/usr/bin/{host.name}", str(host)}
    for desktop_path in desktop_entries:
        exec_program = _desktop_exec_program(desktop_path)
        if exec_program not in expected_execs:
            raise RuntimeError(
                f"{desktop_path.name} Exec={exec_program!r} does not point at host {host.name!r}"
            )
    return host, files


def smoke_deb(artifact: Path, report: Path, env: dict[str, str], timeout: float) -> None:
    """Install the .deb with apt as users do, start the installed host, remove it with apt."""
    package = run(["dpkg-deb", "-f", str(artifact), "Package"], env=env, timeout=timeout)
    package_name = package.stdout.decode().strip()
    if package_name != "localsr":
        raise RuntimeError(f"the .deb is named {package_name!r}, not localsr")
    # apt resolves the declared Depends, as `sudo apt install ./file.deb` does.
    run(["sudo", "apt-get", "install", "-y", str(artifact.resolve())], env=env, timeout=timeout)
    try:
        listing = run(["dpkg-query", "-L", package_name], env=env, timeout=timeout)
        host, files = deb_host_and_files(listing.stdout.decode().splitlines())
        run([str(host), "--headless-smoke-test"], env=env, timeout=timeout)
        worker = json.loads(report.read_text(encoding="utf-8")).get("worker_path")
        if not worker or Path(worker).resolve() not in {path.resolve() for path in files}:
            raise RuntimeError(f"the installed host ran {worker!r}, not the engine apt installed")
        verify_backend(report, env, timeout)
    finally:
        run(["sudo", "apt-get", "remove", "-y", package_name], env=env, timeout=timeout)
    remaining = [str(path) for path in files if path.is_symlink() or path.exists()]
    if remaining:
        raise RuntimeError(f"apt remove left the package's files behind: {remaining[:20]}")


def smoke(artifact: Path, report: Path, timeout: float = 240.0) -> dict[str, object]:
    report = report.resolve()
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    env = os.environ.copy()
    env["LOCALSR_SMOKE_REPORT"] = str(report)
    env["LOCALSR_SMOKE_TIMEOUT_SECONDS"] = str(int(timeout))
    with temporary_directory(prefix="localsr-next-smoke-data-") as data_root:
        env["XDG_DATA_HOME"] = str(Path(data_root) / "xdg")
        env["LOCALAPPDATA"] = str(Path(data_root) / "local")
        suffix = artifact.suffix.lower()
        try:
            if suffix == ".dmg":
                smoke_macos(artifact, report, env, timeout)
            elif suffix == ".exe":
                smoke_windows(artifact, report, env, timeout)
            elif suffix == ".appimage":
                smoke_linux(artifact, report, env, timeout)
            elif suffix == ".deb":
                smoke_deb(artifact, report, env, timeout)
            else:
                raise RuntimeError(f"unsupported Tauri package type: {artifact.name}")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            if report.is_file():
                payload = json.loads(report.read_text(encoding="utf-8"))
                print(json.dumps(payload, indent=2, sort_keys=True), flush=True)
                if isinstance(error, subprocess.TimeoutExpired):
                    raise RuntimeError(
                        f"desktop package timed out after {error.timeout} seconds: {payload}"
                    ) from error
                raise RuntimeError(
                    f"desktop package exited with {error.returncode}: {payload}"
                ) from error
            if isinstance(error, subprocess.TimeoutExpired):
                raise RuntimeError(
                    f"desktop package timed out after {error.timeout} seconds without a report"
                ) from error
            raise
    payload = validate_report(report)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-glob")
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--verify-report",
        type=Path,
        help="Validate an existing macOS .app host smoke report instead of running an installer",
    )
    parser.add_argument(
        "--app",
        type=Path,
        help="Tested macOS .app bundle for --verify-report",
    )
    parser.add_argument(
        "--expected-version",
        help="Expected app version for --verify-report",
    )
    parser.add_argument("--timeout", type=float, default=240.0)
    parser.add_argument(
        "--update-from",
        type=Path,
        action="append",
        metavar="OLDER_INSTALLER",
        help="Windows, instead of the smoke test: install the first of these for one user, "
        "update it through the others and then to the artifact as the in-app updater does, "
        "and uninstall it (exit 0, only the user's files left)",
    )
    parser.add_argument(
        "--backend", choices=("CPU", "CUDA", "DirectML", "Intel-XPU", "AMD-ROCm", "MPS", "QNN")
    )
    parser.add_argument(
        "--update-target",
        metavar="TARGET",
        help="Release target whose update identity the installed host must report",
    )
    parser.add_argument("--commit", help="Release commit for --update-target")
    args = parser.parse_args(argv)
    if args.verify_report is not None:
        if (
            args.app is None
            or not args.expected_version
            or not args.update_target
            or not args.commit
        ):
            parser.error(
                "--verify-report requires --app, --expected-version, --update-target and --commit"
            )
        verify_app_smoke_report(
            args.verify_report,
            app=args.app,
            expected_version=args.expected_version,
            target_id=args.update_target,
            commit=args.commit,
        )
        return 0
    if not args.artifact_glob:
        parser.error("--artifact-glob is required")
    if args.update_from:
        check_windows_update_then_uninstall(
            [path.resolve() for path in args.update_from],
            resolve_artifact(args.artifact_glob).resolve(),
            os.environ.copy(),
            args.timeout,
        )
        return 0
    if args.report is None:
        parser.error("--report is required")
    if args.update_target and not args.commit:
        parser.error("--update-target requires --commit")
    if args.backend:
        os.environ["LOCALSR_SMOKE_BACKEND"] = args.backend
    payload = smoke(resolve_artifact(args.artifact_glob), args.report, args.timeout)
    if args.update_target:
        check_update_identity(payload, args.update_target, args.commit)
        record_commit(args.report, args.commit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
