#!/usr/bin/env python3
"""Compile and execute the production NSIS AllUsers Program Files ACL validator."""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER_NSI = ROOT / "packaging/windows/installer.nsi"


def _extract_section(source: str, first_macro: str, end_marker: str) -> str:
    start = source.index(f"!macro DEFINE_{first_macro}")
    end = source.index(end_marker, start)
    return source[start:end]


def build_probe_nsi(source: str, out_file: str) -> str:
    normalize_and_reparse = _extract_section(
        source,
        "NORMALIZE_PATH",
        '!insertmacro DEFINE_HAS_REPARSE_ANCESTOR "un."',
    )
    elevation_and_acl = _extract_section(
        source,
        "QUERY_TOKEN_ELEVATION",
        '!insertmacro DEFINE_ADMIN_CONTROL_CHECKS "un."',
    )
    return (
        f"""Unicode true
!include LogicLib.nsh
RequestExecutionLevel user
SilentInstall silent
OutFile "{out_file}"

!if ${{NSIS_PTR_SIZE}} != 4
  !error "Expected 32-bit x86 NSIS"
!endif

Var AdminCheckDetail

"""
        + normalize_and_reparse
        + "\n"
        + elevation_and_acl
        + r"""
!macro expect_fn fn expected code
  SetErrorLevel ${code}
  Call ${fn}
  Pop $0
  StrCmp $0 "${expected}" 0 fail_probe
!macroend

Section
  Push "stack-sentinel-ok"

  ; 1. Runner process must be elevated with active Administrators or LocalSystem membership.
  !insertmacro expect_fn QueryTokenElevation 1 10
  Call SetElevatedTokenOwnerToAdmins

  ; 2. Native 64-bit Program Files path resolution.
  SetErrorLevel 11
  ReadEnvStr $7 "ProgramW6432"
  StrCmp $7 "" fail_probe
  StrCmp $7 "$PROGRAMFILES64" 0 fail_probe

  StrCpy $8 "$7\LocalSR-NSIS-Probe-Missing"
  StrCpy $9 $7 3

  ; 3. Require a genuinely missing leaf under Program Files.
  SetErrorLevel 12
  System::Call 'kernel32::GetFileAttributesW(w r8) i .r0 ?e'
  Pop $1
  IntCmp $0 -1 0 fail_probe fail_probe
  IntCmp $1 2 0 fail_probe fail_probe

  ; 4. Program Files must have no reparse-point ancestors.
  Push $7
  !insertmacro expect_fn HasReparseAncestor 0 13

  ; 5. Program Files itself must pass strict target/creation checks.
  StrCpy $AdminCheckDetail ""
  Push $7
  Push 0x500D0156
  Push "1"
  !insertmacro expect_fn CheckObjectAdminOnly 1 14

  ; 6. Real fixed drive root + protected Program Files DACL check.
  Push $7
  !insertmacro expect_fn IsProtectedDacl 1 15
  Push $9
  !insertmacro expect_fn IsRealFixedDriveRoot 1 16
  StrCpy $AdminCheckDetail ""
  Push $9
  Push 0x100C0040
  Push "2"
  !insertmacro expect_fn CheckObjectAdminOnly 1 17

  ; 7. Full existing-directory and fresh-install root predicates on C:\Program Files\LocalSR.
  Push $7
  !insertmacro expect_fn IsAdminControlledDir 1 18
  Push $8
  !insertmacro expect_fn IsAdminControlledInstallRoot 1 19

  ; 8. Positive fixture: protected admin-controlled directory under $EXEDIR\safe_protected.
  Push "$EXEDIR\safe_protected\LocalSR"
  !insertmacro expect_fn IsAdminControlledInstallRoot 1 20

  ; 9. Negative fixture: Users-modifiable directory must be rejected with ACE_EFFECTIVE_WRITE.
  Push "$EXEDIR\unsafe_writable"
  Push 0x500D0156
  Push "1"
  !insertmacro expect_fn CheckObjectAdminOnly 0 21
  Push "$EXEDIR\unsafe_writable\LocalSR"
  !insertmacro expect_fn IsAdminControlledInstallRoot 0 22
  SetErrorLevel 23
  StrCmp $AdminCheckDetail "" fail_probe

  ; 10. Negative fixture: non-admin owner on target directory must be rejected even with admin-only DACL.
  Push "$EXEDIR\unsafe_owner\LocalSR"
  !insertmacro expect_fn IsAdminControlledInstallRoot 0 24
  SetErrorLevel 25
  StrCpy $0 $AdminCheckDetail 15
  StrCmp $0 "OWNER_UNTRUSTED" 0 fail_probe

  ; 11. Negative fixture: directory junction must be rejected.
  Push "$EXEDIR\unsafe_junction\LocalSR"
  !insertmacro expect_fn IsAdminControlledInstallRoot 0 26

  ; 12. Verify stack integrity.
  SetErrorLevel 27
  Pop $0
  StrCmp $0 "stack-sentinel-ok" 0 fail_probe

  SetErrorLevel 0
  Goto probe_done

fail_probe:
  ${If} $AdminCheckDetail != ""
    FileOpen $2 "$EXEDIR\probe-detail.txt" w
    ${If} $2 != ""
      FileWrite $2 "$AdminCheckDetail"
      FileClose $2
    ${EndIf}
  ${EndIf}

probe_done:
SectionEnd
"""
    )


def _find_makensis() -> str:
    found = shutil.which("makensis") or shutil.which("makensis.exe")
    if found:
        return found
    win_default = Path(r"C:\Program Files (x86)\NSIS\makensis.exe")
    if win_default.is_file():
        return str(win_default)
    raise FileNotFoundError("makensis executable not found on PATH")


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command {cmd!r} failed with exit code {proc.returncode}:\n"
            f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
        )
    return proc


def _set_exact_dacl_and_owner(path: Path, dacl_sddl: str, owner_sid: str, cwd: Path) -> None:
    """Atomically replace `path`'s DACL with a protected SDDL DACL via Win32 SetNamedSecurityInfoW
    (removing any inherited or TokenDefaultDacl ACEs such as Authenticated Users Modify on
    Windows 11 clients) and set the exact owner SID."""
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    convert_sddl = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert_sddl.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    convert_sddl.restype = ctypes.c_int

    get_dacl = advapi32.GetSecurityDescriptorDacl
    get_dacl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_int),
    ]
    get_dacl.restype = ctypes.c_int

    set_sec = advapi32.SetNamedSecurityInfoW
    set_sec.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    set_sec.restype = ctypes.c_uint32

    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p

    sd_ptr = ctypes.c_void_p()
    if not convert_sddl(dacl_sddl, 1, ctypes.byref(sd_ptr), None):
        err = ctypes.get_last_error()
        raise RuntimeError(f"ConvertStringSecurityDescriptorToSecurityDescriptorW failed: {err}")
    try:
        present = ctypes.c_int()
        defaulted = ctypes.c_int()
        dacl_ptr = ctypes.c_void_p()
        if not get_dacl(
            sd_ptr, ctypes.byref(present), ctypes.byref(dacl_ptr), ctypes.byref(defaulted)
        ):
            err = ctypes.get_last_error()
            raise RuntimeError(f"GetSecurityDescriptorDacl failed: {err}")
        if not present.value or not dacl_ptr.value:
            raise RuntimeError(f"SDDL {dacl_sddl!r} did not produce a non-null DACL")
        # SE_FILE_OBJECT = 1; DACL_SECURITY_INFORMATION (0x4) | PROTECTED_DACL_SECURITY_INFORMATION (0x80000000)
        rc = set_sec(str(path), 1, 0x80000004, None, None, dacl_ptr, None)
        if rc != 0:
            raise RuntimeError(f"SetNamedSecurityInfoW({path}) failed with Win32 error {rc}")
    finally:
        if sd_ptr.value:
            local_free(sd_ptr)

    _run(["icacls.exe", str(path), "/setowner", f"*{owner_sid}"], cwd=cwd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--compile-only",
        action="store_true",
        help="Compile probe.exe with makensis without executing it (for macOS/Linux CI).",
    )
    args = parser.parse_args(argv)

    makensis = _find_makensis()
    source = INSTALLER_NSI.read_text(encoding="utf-8")

    if args.compile_only or os.name != "nt":
        with tempfile.TemporaryDirectory(prefix="lsr-nsis-probe-") as tmp:
            work = Path(tmp)
            probe_exe = work / "probe.exe"
            probe_nsi = work / "probe.nsi"
            probe_nsi.write_text(
                build_probe_nsi(source, str(probe_exe)),
                encoding="utf-8-sig",
            )
            compile_res = _run([makensis, str(probe_nsi)], cwd=work)
            if not probe_exe.is_file() or probe_exe.stat().st_size == 0:
                raise RuntimeError(f"makensis produced no probe.exe:\n{compile_res.stdout}")
            print(
                f"NSIS administrator-root probe compiled cleanly ({probe_exe.stat().st_size} bytes)."
            )
        return 0

    # Place the Windows fixture workspace directly under the system drive root (for example
    # C:\lsr-nsis-probe-<pid>) rather than %TEMP% under C:\Users\<user>\..., because
    # IsAdminControlledDir walks every ancestor directory up to the drive root.
    system_drive = os.environ.get("SystemDrive", "C:").rstrip("\\/") + "\\"
    work = Path(system_drive) / f"lsr-nsis-probe-{os.getpid()}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir()
    unsafe_junction = work / "unsafe_junction"
    try:
        probe_exe = work / "probe.exe"
        probe_nsi = work / "probe.nsi"
        probe_nsi.write_text(
            build_probe_nsi(source, str(probe_exe)),
            encoding="utf-8-sig",
        )
        compile_res = _run([makensis, str(probe_nsi)], cwd=work)
        if not probe_exe.is_file() or probe_exe.stat().st_size == 0:
            raise RuntimeError(f"makensis produced no probe.exe:\n{compile_res.stdout}")

        protected_admin_dacl = "D:PAI(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)(A;OICI;0x1200a9;;;BU)"
        writable_users_dacl = "D:PAI(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)(A;OICI;0x1301bf;;;BU)"
        admins_only_dacl = "D:PAI(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)"

        # Lock `work` itself as an administrator-controlled parent directory under C:\.
        _set_exact_dacl_and_owner(work, protected_admin_dacl, "S-1-5-32-544", cwd=work)

        safe_dir = work / "safe_protected"
        safe_dir.mkdir()
        _set_exact_dacl_and_owner(safe_dir, protected_admin_dacl, "S-1-5-32-544", cwd=work)

        unsafe_writable = work / "unsafe_writable"
        unsafe_writable.mkdir()
        _set_exact_dacl_and_owner(unsafe_writable, writable_users_dacl, "S-1-5-32-544", cwd=work)

        unsafe_owner = work / "unsafe_owner"
        unsafe_owner.mkdir()
        # Set owner to BUILTIN\Users (S-1-5-32-545), which is not a trusted admin SID.
        _set_exact_dacl_and_owner(unsafe_owner, admins_only_dacl, "S-1-5-32-545", cwd=work)

        junction_target = work / "junction_target"
        junction_target.mkdir()
        _run(
            ["cmd.exe", "/c", "mklink", "/J", str(unsafe_junction), str(junction_target)],
            cwd=work,
        )

        proc = subprocess.run([str(probe_exe)], cwd=work, timeout=60)
        if proc.returncode != 0:
            detail_file = work / "probe-detail.txt"
            detail = (
                detail_file.read_text(encoding="utf-8", errors="replace").strip()
                if detail_file.is_file()
                else "<no detail recorded>"
            )
            print(
                f"ERROR: NSIS administrator-root verification failed with exit code "
                f"{proc.returncode}: {detail}",
                file=sys.stderr,
            )
            return proc.returncode
    finally:
        if unsafe_junction.exists() or unsafe_junction.is_symlink():
            subprocess.run(
                ["cmd.exe", "/c", "rmdir", str(unsafe_junction)],
                cwd=work.parent,
                capture_output=True,
                check=False,
            )
        shutil.rmtree(work, ignore_errors=True)

    print("NSIS administrator-root verification passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
