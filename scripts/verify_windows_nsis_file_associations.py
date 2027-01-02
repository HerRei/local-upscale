#!/usr/bin/env python3
"""Verify the Windows NSIS file-association template blocks and headless dispatch."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER_NSI = ROOT / "packaging/windows/installer.nsi"
TAURI_CONF = ROOT / "desktop/src-tauri/tauri.conf.json"
CARGO_TOML = ROOT / "desktop/src-tauri/Cargo.toml"
RUST_ASSOC = ROOT / "desktop/src-tauri/src/windows_file_assoc.rs"

# Protected Win32 registry DACLs for native ACL probes:
# - READONLY_DACL: WRITE_DAC (0x40000) | KEY_READ (0x20019); excludes DELETE (0x10000) and KEY_SET_VALUE (0x0002)
# - NOREAD_DACL:   WRITE_DAC (0x40000) only; excludes DELETE (0x10000), KEY_READ (0x20019), and KEY_SET_VALUE (0x0002)
# - NOQUERY_DACL:  WRITE_DAC (0x40000) | DELETE (0x10000) | KEY_ENUMERATE_SUB_KEYS (0x0008); excludes KEY_QUERY_VALUE (0x0001)
# - FULL_DACL:     KEY_ALL_ACCESS (KA)
READONLY_DACL = "D:PAI(A;;0x60019;;;WD)"
NOREAD_DACL = "D:PAI(A;;0x40000;;;WD)"
NOQUERY_DACL = "D:PAI(A;;0x50008;;;WD)"
FULL_DACL = "D:PAI(A;OICI;KA;;;WD)"

# Baseline System.dll plugin ceilings from v0.8.3-beta (which passed Microsoft Defender cleanly).
MAX_SYSTEM_PLUGIN_LINES = 289
MAX_SYSTEM_CALL_LINES = 233


def _find_makensis() -> str:
    for candidate in ("makensis.exe", "makensis"):
        found = shutil.which(candidate)
        if found:
            return found
    for path in (
        Path(r"C:\Program Files (x86)\NSIS\makensis.exe"),
        Path(r"C:\Program Files\NSIS\makensis.exe"),
    ):
        if path.is_file():
            return str(path)
    raise FileNotFoundError("makensis not found on PATH or standard NSIS locations")


def _extract_marked_block(source: str, marker: str) -> str:
    begin = f"; BEGIN {marker}"
    end = f"; END {marker}"
    begin_count = source.count(begin)
    end_count = source.count(end)
    if begin_count != 1 or end_count != 1:
        raise ValueError(
            f"Expected marker {marker!r} once in installer.nsi "
            f"(found begin={begin_count}, end={end_count})"
        )
    start = source.index(begin)
    stop = source.index(end, start) + len(end)
    return source[start:stop]


def _read_app_identity() -> tuple[str, str, list[dict]]:
    config = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
    product_name = str(config["productName"])
    associations = list(config["bundle"]["fileAssociations"])
    cargo = tomllib.loads(CARGO_TOML.read_text(encoding="utf-8"))
    main_binary = str(cargo["package"]["name"])
    return product_name, main_binary, associations


def verify_static_contracts(source: str, associations: list[dict]) -> None:
    if "!insertmacro APP_ASSOCIATE " in source or "!insertmacro APP_UNASSOCIATE " in source:
        raise AssertionError(
            "installer.nsi must not use unconditional APP_ASSOCIATE/APP_UNASSOCIATE"
        )
    if not RUST_ASSOC.is_file():
        raise AssertionError(f"Missing Rust file-association implementation: {RUST_ASSOC}")

    default_exts = [
        ext
        for entry in associations
        if entry.get("rank", "Default") in ("Default", "Owner")
        for ext in entry["ext"]
    ]
    if default_exts != ["localsr-run"]:
        raise AssertionError(
            f"Expected only localsr-run as Default association, got {default_exts}"
        )

    non_comment_lines = [line for line in source.splitlines() if not line.lstrip().startswith(";")]
    system_lines = [line for line in non_comment_lines if "System::" in line]
    system_call_lines = [line for line in non_comment_lines if "System::Call" in line]
    if len(system_lines) > MAX_SYSTEM_PLUGIN_LINES:
        raise AssertionError(
            f"installer.nsi has {len(system_lines)} System:: lines (max {MAX_SYSTEM_PLUGIN_LINES})"
        )
    if len(system_call_lines) > MAX_SYSTEM_CALL_LINES:
        raise AssertionError(
            f"installer.nsi has {len(system_call_lines)} System::Call lines (max {MAX_SYSTEM_CALL_LINES})"
        )

    banned_ffi = (
        "RegOpenKeyExW",
        "RegCreateKeyExW",
        "RegQueryValueExW",
        "RegSetValueExW",
        "RegDeleteValueW",
        "RegDeleteKey",
        "SHCopyKeyW",
        "LocalSR_FileAssoc",
        "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    )
    for token in banned_ffi:
        if any(token in line for line in system_call_lines):
            raise AssertionError(
                f"installer.nsi must not invoke {token} via NSIS System::Call; keep registry FFI in Rust"
            )

    for marker in (
        "LOCALSR_INSTALL_FILE_ASSOC",
        "LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC",
        "LOCALSR_UNINSTALL_FILE_ASSOC",
    ):
        block = _extract_marked_block(source, marker)
        if "{{" in block or "}}" in block:
            raise AssertionError(f"Unexpanded Handlebars token in {marker}")


def build_probe_nsi(source: str, product_name: str, main_binary: str, out_file: str) -> str:
    install_block = _extract_marked_block(source, "LOCALSR_INSTALL_FILE_ASSOC")
    preflight_uninstall_block = _extract_marked_block(
        source, "LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC"
    )
    uninstall_block = _extract_marked_block(source, "LOCALSR_UNINSTALL_FILE_ASSOC")

    # Sandbox the fallback registry writes under a temporary HKCU test prefix when executed.
    sandbox_uninstall_block = uninstall_block.replace(
        "Software\\Classes\\", "$SandboxClassesRoot\\"
    ).replace('"${MANUPRODUCTKEY}"', '"$SandboxClassesRoot\\Product"')

    return f"""Unicode true
!pragma warning disable 6001
!include LogicLib.nsh
!include FileFunc.nsh
RequestExecutionLevel user
SilentInstall silent
OutFile "{out_file}"

LoadLanguageFile "${{NSISDIR}}\\Contrib\\Language files\\English.nlf"
!define PRODUCTNAME "{product_name}"
!define MAINBINARYNAME "{main_binary}"
!define INSTALLMODE "both"
!define MANUPRODUCTKEY "Software\\LocalSR\\LocalSR"
LangString uninstallFilesIncomplete ${{LANG_ENGLISH}} "Uninstall preflight blocked removal."

Var InstallMode
Var UninstallerElevated
Var AssocUninstallDone
Var AssocAnyCleanupError
Var ProbeMode
Var SandboxClassesRoot

Section "Probe"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  StrCpy $UninstallerElevated 0
  StrCpy $AssocUninstallDone "0"
  StrCpy $AssocAnyCleanupError "0"

  ${{GetParameters}} $R9
  ${{GetOptions}} $R9 "/MODE=" $ProbeMode
  ${{GetOptions}} $R9 "/DIR=" $INSTDIR
  ${{GetOptions}} $R9 "/SANDBOX=" $SandboxClassesRoot

  ${{If}} $ProbeMode == "install"
    {install_block}
  ${{ElseIf}} $ProbeMode == "preflight"
    {preflight_uninstall_block}
  ${{ElseIf}} $ProbeMode == "fallback-uninstall"
    {sandbox_uninstall_block}
  ${{Else}}
    SetErrorLevel 9
    Abort
  ${{EndIf}}
SectionEnd
"""


def _build_stub_helper_nsi(stub_out: str) -> str:
    return f"""Unicode true
!include LogicLib.nsh
!include FileFunc.nsh
RequestExecutionLevel user
SilentInstall silent
OutFile "{stub_out}"

Section "Stub"
  ${{GetParameters}} $0
  ClearErrors
  ReadEnvStr $1 "LOCALSR_ASSOC_STUB_LOG"
  ${{If}} $1 != ""
    FileOpen $2 "$1" a
    FileSeek $2 0 END
    FileWrite $2 "$0$\\r$\\n"
    FileClose $2
  ${{EndIf}}
  ClearErrors
  ReadEnvStr $3 "LOCALSR_ASSOC_STUB_EXIT"
  ${{If}} $3 == "1"
    SetErrorLevel 1
    Quit
  ${{ElseIf}} $3 == "2"
    SetErrorLevel 2
    Quit
  ${{ElseIf}} $3 == "3"
    SetErrorLevel 3
    Quit
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
"""


def run_windows_probe_execution(makensis: str, probe_exe: Path, main_binary: str) -> None:
    import winreg

    with tempfile.TemporaryDirectory(prefix="lsr-assoc-probe-") as tmp:
        tmp_dir = Path(tmp)
        stub_nsi = tmp_dir / "stub.nsi"
        stub_exe = tmp_dir / f"{main_binary}.exe"
        log_file = tmp_dir / "calls.log"
        stub_nsi.write_text(_build_stub_helper_nsi(str(stub_exe)), encoding="utf-8")
        subprocess.run([makensis, "-V2", str(stub_nsi)], check=True, capture_output=True, text=True)

        sandbox = f"Software\\LocalSR_NsisAssocProbe_{os.getpid()}"
        try:
            # 1. Install dispatch invokes `--windows-file-associations install --scope user`.
            env = os.environ.copy()
            env["LOCALSR_ASSOC_STUB_LOG"] = str(log_file)
            env["LOCALSR_ASSOC_STUB_EXIT"] = "0"
            res = subprocess.run(
                [str(probe_exe), "/S", "/MODE=install", f"/DIR={tmp_dir}", f"/SANDBOX={sandbox}"],
                env=env,
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                raise AssertionError(
                    f"Install probe exited {res.returncode}: {res.stdout} {res.stderr}"
                )
            logged = log_file.read_text(encoding="utf-8")
            if "--windows-file-associations install --scope user" not in logged:
                raise AssertionError(f"Expected install CLI dispatch in log, got: {logged!r}")

            # 2. Uninstall preflight failure (exit 2 from helper) aborts NSIS uninstall with exit 2.
            env["LOCALSR_ASSOC_STUB_EXIT"] = "2"
            res_pf = subprocess.run(
                [str(probe_exe), "/S", "/MODE=preflight", f"/DIR={tmp_dir}", f"/SANDBOX={sandbox}"],
                env=env,
                capture_output=True,
                text=True,
            )
            if res_pf.returncode != 2:
                raise AssertionError(f"Expected preflight failure exit 2, got {res_pf.returncode}")

            # 2b. Broken/non-2 preflight helper exit (e.g. exit 1) does NOT block uninstall.
            env["LOCALSR_ASSOC_STUB_EXIT"] = "1"
            res_pf_soft = subprocess.run(
                [str(probe_exe), "/S", "/MODE=preflight", f"/DIR={tmp_dir}", f"/SANDBOX={sandbox}"],
                env=env,
                capture_output=True,
                text=True,
            )
            if res_pf_soft.returncode != 0:
                raise AssertionError(
                    f"Expected non-2 preflight failure to allow fallback (exit 0), got {res_pf_soft.returncode}"
                )

            # 3. Missing-binary pure-NSIS fallback restores .localsr-run backup and keeps LocalSR.__preserved.
            stub_exe.unlink()
            expected_cmd = f'"{tmp_dir}\\{main_binary}.exe" "%1"'
            with winreg.CreateKey(
                winreg.HKEY_CURRENT_USER,
                f"{sandbox}\\Applications\\{main_binary}.exe\\shell\\open\\command",
            ) as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, expected_cmd)
            with winreg.CreateKey(
                winreg.HKEY_CURRENT_USER,
                f"{sandbox}\\LocalSR.__preserved\\Applications\\{main_binary}.exe",
            ) as k:
                winreg.SetValueEx(
                    k, "__localsr_preserved_owner_cmd", 0, winreg.REG_SZ, expected_cmd
                )
                winreg.SetValueEx(k, "__localsr_preserved_ready", 0, winreg.REG_SZ, "1")
            with winreg.CreateKey(
                winreg.HKEY_CURRENT_USER,
                f"{sandbox}\\LocalSR run request\\shell\\open\\command",
            ) as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, expected_cmd)
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{sandbox}\\.localsr-run") as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "LocalSR run request")
                winreg.SetValueEx(
                    k, "LocalSR run request_backup", 0, winreg.REG_SZ, "PriorPlugin.Run"
                )

            res_fb = subprocess.run(
                [
                    str(probe_exe),
                    "/S",
                    "/MODE=fallback-uninstall",
                    f"/DIR={tmp_dir}",
                    f"/SANDBOX={sandbox}",
                ],
                capture_output=True,
                text=True,
            )
            if res_fb.returncode != 0:
                raise AssertionError(f"Fallback uninstall exited {res_fb.returncode}")

            for removed in (
                f"{sandbox}\\Applications\\{main_binary}.exe",
                f"{sandbox}\\LocalSR run request",
            ):
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, removed):
                        raise AssertionError(f"Fallback uninstall left key behind: {removed}")
                except FileNotFoundError:
                    pass

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{sandbox}\\.localsr-run") as k:
                restored_def, _ = winreg.QueryValueEx(k, "")
                if restored_def != "PriorPlugin.Run":
                    raise AssertionError(
                        f"Fallback uninstall did not restore PriorPlugin.Run, got {restored_def!r}"
                    )
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                f"{sandbox}\\LocalSR.__preserved\\Applications\\{main_binary}.exe",
            ) as k:
                ready_val, _ = winreg.QueryValueEx(k, "__localsr_preserved_ready")
                if ready_val != "1":
                    raise AssertionError("Fallback uninstall discarded LocalSR.__preserved state")
        finally:
            _delete_hkcu_tree(sandbox)


def _delete_hkcu_tree(subkey: str) -> None:
    if os.name != "nt":
        return
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ | winreg.KEY_WRITE
        ) as key:
            while True:
                try:
                    child = winreg.EnumKey(key, 0)
                except OSError:
                    break
                _delete_hkcu_tree(f"{subkey}\\{child}")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
    except FileNotFoundError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--compile-only",
        action="store_true",
        help="Verify static contracts and compile the NSIS probe without running Windows registry execution.",
    )
    args = parser.parse_args()

    source = INSTALLER_NSI.read_text(encoding="utf-8")
    product_name, main_binary, associations = _read_app_identity()
    verify_static_contracts(source, associations)

    makensis = _find_makensis()
    with tempfile.TemporaryDirectory(prefix="lsr-nsis-assoc-") as tmp:
        tmp_path = Path(tmp)
        probe_exe = tmp_path / "assoc-probe.exe"
        probe_nsi = tmp_path / "assoc-probe.nsi"
        probe_nsi.write_text(
            build_probe_nsi(source, product_name, main_binary, str(probe_exe)),
            encoding="utf-8",
        )
        res = subprocess.run(
            [makensis, "-WX", "-V2", str(probe_nsi)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            sys.stderr.write(res.stdout + "\n" + res.stderr + "\n")
            raise SystemExit(res.returncode)

        if args.compile_only or os.name != "nt":
            print(
                f"NSIS file-association dispatch probe compiled cleanly ({probe_exe.stat().st_size} bytes)."
            )
            return 0

        run_windows_probe_execution(makensis, probe_exe, main_binary)
        print("NSIS file-association dispatch verification passed.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
