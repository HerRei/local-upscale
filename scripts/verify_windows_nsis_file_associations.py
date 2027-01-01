#!/usr/bin/env python3
"""Compile, emulate (via makensis -PPO), and execute the NSIS file-association macros."""

from __future__ import annotations

import argparse
import ctypes
import json
import ntpath
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER_NSI = ROOT / "packaging/windows/installer.nsi"
TAURI_CONF = ROOT / "desktop/src-tauri/tauri.conf.json"
CARGO_TOML = ROOT / "desktop/src-tauri/Cargo.toml"

# Protected Win32 registry DACLs for native ACL probes:
# - READONLY_DACL: WRITE_DAC (0x40000) | KEY_READ (0x20019); excludes DELETE (0x10000) and KEY_SET_VALUE (0x0002)
# - NOREAD_DACL:   WRITE_DAC (0x40000) only; excludes DELETE (0x10000), KEY_READ (0x20019), and KEY_SET_VALUE (0x0002)
# - NOQUERY_DACL:  WRITE_DAC (0x40000) | DELETE (0x10000) | KEY_ENUMERATE_SUB_KEYS (0x0008); excludes KEY_QUERY_VALUE (0x0001)
# - FULL_DACL:     KEY_ALL_ACCESS (KA)
READONLY_DACL = "D:PAI(A;;0x60019;;;WD)"
NOREAD_DACL = "D:PAI(A;;0x40000;;;WD)"
NOQUERY_DACL = "D:PAI(A;;0x50008;;;WD)"
FULL_DACL = "D:PAI(A;OICI;KA;;;WD)"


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


def _nsis_escape(text: str) -> str:
    replacements = {
        '"': r"$\"",
        "$": "$$",
        "`": r"$\`",
        "\n": r"$\n",
        "\t": r"$\t",
        "\r": r"$\r",
    }
    return "".join(replacements.get(ch, ch) for ch in text)


def _render_single_assoc_loop(assoc_body: str, associations: list[dict]) -> str:
    rendered_entries: list[str] = []
    for assoc in associations:
        rank = str(assoc.get("rank", "Default"))
        name = assoc.get("name")
        description = assoc.get("description")
        exts = [str(ext) for ext in assoc.get("ext", [])]

        def resolve_if_name(
            if_match: re.Match[str],
            *,
            assoc_name_raw: object = name,
        ) -> str:
            return if_match.group(1) if assoc_name_raw else if_match.group(2)

        body = re.sub(
            r"\{\{#if association\.name\}\}(.*?)\{\{else\}\}(.*?)\{\{/if\}\}",
            resolve_if_name,
            assoc_body,
            flags=re.S,
        )

        def render_ext_loop(
            ext_match: re.Match[str],
            *,
            assoc_exts: list[str] = exts,
            assoc_name_raw: object = name,
            assoc_desc_raw: object = description,
        ) -> str:
            inner = ext_match.group(1)
            chunks: list[str] = []
            for ext in assoc_exts:
                assoc_name = _nsis_escape(str(assoc_name_raw if assoc_name_raw else ext))
                assoc_desc = _nsis_escape(
                    str(assoc_desc_raw if assoc_desc_raw else f"{ext.upper()} File")
                )
                line = (
                    inner.replace("{{ext}}", _nsis_escape(ext))
                    .replace("{{or association.name ext}}", assoc_name)
                    .replace("{{association-description association.description ext}}", assoc_desc)
                )
                chunks.append(line)
            return "".join(chunks)

        rendered = re.sub(
            r"\{\{#each association\.ext as \|ext\| ~?\}\}(.*?)\{\{/each\}\}",
            render_ext_loop,
            body,
            flags=re.S,
        )
        rendered = rendered.replace("{{association.rank}}", _nsis_escape(rank))
        rendered = rendered.replace("{{association.name}}", _nsis_escape(str(name or "")))
        rendered_entries.append(rendered)
    return "".join(rendered_entries)


def _render_file_associations_block(template_block: str, associations: list[dict]) -> str:
    """Render one or more Tauri handlebars `file_associations` loops to plain NSIS source."""
    start_re = re.compile(r"\{\{#each file_associations as \|association\| ~?\}\}")
    token_re = re.compile(r"\{\{#each\b[^}]*\}\}|\{\{/each\}\}")
    result = template_block
    found = 0
    while True:
        start_match = start_re.search(result)
        if not start_match:
            break
        found += 1
        depth = 1
        end_idx = -1
        body_end = -1
        for tok in token_re.finditer(result, start_match.end()):
            if tok.group(0).startswith("{{#each"):
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    body_end = tok.start()
                    end_idx = tok.end()
                    break
        if end_idx < 0:
            raise ValueError("Unbalanced {{#each file_associations}} in NSIS block")
        assoc_body = result[start_match.end() : body_end]
        result = (
            result[: start_match.start()]
            + _render_single_assoc_loop(assoc_body, associations)
            + result[end_idx:]
        )

    if found == 0:
        raise ValueError("Could not locate file_associations handlebars loop in block")
    if "{{" in result or "}}" in result:
        raise ValueError(f"Unrendered Handlebars token remained in NSIS block:\n{result[:500]}")
    return result


def _read_app_identity() -> tuple[str, str, list[dict]]:
    config = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
    product_name = str(config["productName"])
    associations = list(config["bundle"]["fileAssociations"])
    cargo = tomllib.loads(CARGO_TOML.read_text(encoding="utf-8"))
    main_binary = str(cargo["package"]["name"])
    return product_name, main_binary, associations


def _build_legacy_uninstaller_simulation(associations: list[dict]) -> str:
    """Mirror pre-0.8.4 Tauri FileAssociation.nsh APP_UNASSOCIATE across all extensions."""
    lines: list[str] = []
    for assoc in associations:
        for ext in assoc["ext"]:
            ext_esc = _nsis_escape(str(ext))
            fileclass = _nsis_escape(str(assoc.get("name") or ext))
            lines.append(
                f'  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "{ext_esc}" "{fileclass}"'
            )
    return "\n".join(lines)


def _build_all_alternate_assertions(
    associations: list[dict],
    seeded_present_exts: set[str],
) -> tuple[str, str]:
    supported_checks: list[str] = []
    absent_checks: list[str] = []
    code = 200
    for assoc in associations:
        if assoc.get("rank") != "Alternate":
            continue
        for ext in assoc["ext"]:
            ext_esc = _nsis_escape(str(ext))
            supported_checks.append(
                f'  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\SupportedTypes" ".{ext_esc}" "" {code}'
            )
            code += 1
            if ext not in seeded_present_exts:
                absent_checks.append(f'  !insertmacro assert_key_missing ".{ext_esc}" {code}')
                code += 1
    return "\n".join(supported_checks), "\n".join(absent_checks)


def build_probe_nsi(
    source: str,
    product_name: str,
    main_binary: str,
    associations: list[dict],
    out_file: str,
    classes_root: str,
    *,
    mode: str = "main",
) -> str:
    macros = _extract_marked_block(source, "LOCALSR_FILE_ASSOCIATION_MACROS")
    reinstall_preflight_block = _render_file_associations_block(
        _extract_marked_block(source, "LOCALSR_REINSTALL_PREFLIGHT_FILE_ASSOC"),
        associations,
    )
    pre_legacy_block = _render_file_associations_block(
        _extract_marked_block(source, "LOCALSR_PRE_LEGACY_UNINSTALL_ASSOC"),
        associations,
    )
    rollback_legacy_block = _render_file_associations_block(
        _extract_marked_block(source, "LOCALSR_ROLLBACK_LEGACY_UNINSTALL_ASSOC"),
        associations,
    )
    post_legacy_block = _render_file_associations_block(
        _extract_marked_block(source, "LOCALSR_POST_LEGACY_UNINSTALL_ASSOC"),
        associations,
    )
    preflight_install_block = _render_file_associations_block(
        _extract_marked_block(source, "LOCALSR_PREFLIGHT_INSTALL_FILE_ASSOC"),
        associations,
    )
    install_block = _render_file_associations_block(
        _extract_marked_block(source, "LOCALSR_INSTALL_FILE_ASSOC"),
        associations,
    )
    preflight_uninstall_block = _render_file_associations_block(
        _extract_marked_block(source, "LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC"),
        associations,
    )
    uninstall_block = _render_file_associations_block(
        _extract_marked_block(source, "LOCALSR_UNINSTALL_FILE_ASSOC"),
        associations,
    )
    if mode == "prod_root_order":
        prod_start = source.index("\nVar PassiveMode\n")
        prod_end = source.index("; END LOCALSR_FILE_ASSOCIATION_MACROS") + len(
            "; END LOCALSR_FILE_ASSOCIATION_MACROS"
        )
        prod_preamble = source[prod_start:prod_end]
        return f"""Unicode true
!pragma warning disable 6001
!include LogicLib.nsh
RequestExecutionLevel user
SilentInstall silent
OutFile "{out_file}"

!if ${{NSIS_PTR_SIZE}} != 4
  !error "Expected 32-bit x86 NSIS"
!endif

!define PRODUCTNAME "{_nsis_escape(product_name)}"
!define MAINBINARYNAME "{_nsis_escape(main_binary)}"
!define INSTALLMODE "both"
!define LOCALSR_CLASSES_ROOT "Software\\Classes"
!define MANUPRODUCTKEY "Software\\LocalSR\\LocalSR"

{prod_preamble}

!macro fail code msg
  DetailPrint "${{msg}}"
  SetErrorLevel ${{code}}
  Quit
!macroend

Section
  Push "stack-sentinel-ok"
  SetRegView 64

  ; Compile every rendered installer block inside a real installer Section with production
  ; LOCALSR_UN_PREFIX ("un.") and emit real uninstaller bytecode via WriteUninstaller so any
  ; cross-section un.* call or unreferenced function fails makensis -WX immediately.
  Goto _skip_prod_installer_blocks_compile_check
  WriteUninstaller "$PLUGINSDIR\\dummy-uninstall.exe"
  {reinstall_preflight_block}
  {pre_legacy_block}
  {rollback_legacy_block}
  {post_legacy_block}
  {preflight_install_block}
  {install_block}
  _skip_prod_installer_blocks_compile_check:

  ; 1. CurrentUser targets HKCU (0x80000001) and never reads/writes HKLM
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_backup" "hkcu.png"
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.png" "" "hklm.decoy"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "png" "LocalSR image input"
  ClearErrors
  ReadRegStr $0 HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" ""
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != "hkcu.png"
    !insertmacro fail 111 "CurrentUser cleanup failed to restore HKCU .png"
  ${{EndIf}}
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.png" ""
  ${{If}} $0 != "hklm.decoy"
    !insertmacro fail 112 "CurrentUser cleanup touched HKLM .png"
  ${{EndIf}}

  ; 2. AllUsers targets HKLM (0x80000002) and restores HKLM hijacks even when HKCU differs
  SetShellVarContext all
  StrCpy $InstallMode "AllUsers"
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.png" "" "LocalSR image input"
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_backup" "hklm.png"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "png" "LocalSR image input"
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.png" ""
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != "hklm.png"
    !insertmacro fail 113 "AllUsers cleanup read wrong hive instead of restoring HKLM .png"
  ${{EndIf}}
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_backup"
  ${{IfNot}} ${{Errors}}
    !insertmacro fail 114 "AllUsers cleanup left HKLM backup value behind"
  ${{EndIf}}

  ; 3. AllUsers preserves unrelated HKLM empty "" defaults (including REG_EXPAND_SZ type 2!)
  ; when no LocalSR backup exists across normal cleanup, pre -> cancelled, and pre -> legacy -> post
  WriteRegExpandStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "" ""
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "PerceivedType" "image"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "bmp" "LocalSR image input"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "" ""
  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.bmp" ""
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != ""
    !insertmacro fail 143 "AllUsers cancelled-legacy cleanup deleted unrelated backup-less HKLM empty default"
  ${{EndIf}}
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.bmp" ""
  ${{If}} $AssocReadType != "2"
    !insertmacro fail 168 "AllUsers cancelled-legacy cleanup flattened HKLM empty REG_EXPAND_SZ default"
  ${{EndIf}}
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "" ""
  !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.bmp" ""
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != ""
    !insertmacro fail 143 "AllUsers cleanup deleted unrelated backup-less HKLM empty default"
  ${{EndIf}}
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.bmp" ""
  ${{If}} $AssocReadType != "2"
    !insertmacro fail 169 "AllUsers post-legacy cleanup flattened HKLM empty REG_EXPAND_SZ default"
  ${{EndIf}}
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "LocalSR image input_keep_empty"
  ${{IfNot}} ${{Errors}}
    !insertmacro fail 144 "AllUsers post-legacy cleanup left _keep_empty marker behind"
  ${{EndIf}}

  ; Meanwhile, an empty HKLM key newly created by pre-0.8.4 APP_UNASSOCIATE during ExecWait
  ; (not pre-existing before PRE) IS cleaned up by BOTH cancelled/failed rollback AND post!
  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\.avif"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "avif" "LocalSR image input"
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.avif" "" ""
  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "avif" "LocalSR image input"
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.avif" ""
  ${{IfNot}} ${{Errors}}
    !insertmacro fail 148 "AllUsers cancelled/failed rollback left newly created APP_UNASSOCIATE empty key"
  ${{EndIf}}

  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\.avif"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "avif" "LocalSR image input"
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.avif" "" ""
  !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "avif" "LocalSR image input"
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.avif" ""
  ${{IfNot}} ${{Errors}}
    !insertmacro fail 145 "AllUsers post-legacy cleanup left newly created APP_UNASSOCIATE empty key"
  ${{EndIf}}

  ; 4. AllUsers Default association (.localsr-run) preserves a pre-existing backup-less HKLM
  ; empty "" default (including REG_EXPAND_SZ type 2!) across install -> /UPDATE -> uninstall,
  ; while removing absent keys cleanly.
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  WriteRegExpandStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" ""
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "PerceivedType" "application"
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "localsr-run" "LocalSR run request"
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" ""
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != ""
    !insertmacro fail 151 "AllUsers Default lifecycle lost pre-existing HKLM empty .localsr-run default"
  ${{EndIf}}
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" ""
  ${{If}} $AssocReadType != "2"
    !insertmacro fail 170 "AllUsers Default lifecycle flattened HKLM empty REG_EXPAND_SZ .localsr-run default"
  ${{EndIf}}
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_keep_empty"
  ${{IfNot}} ${{Errors}}
    !insertmacro fail 152 "AllUsers Default uninstall left _keep_empty marker behind"
  ${{EndIf}}
  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "localsr-run" "LocalSR run request"
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" ""
  ${{IfNot}} ${{Errors}}
    !insertmacro fail 153 "AllUsers Default uninstall left default value on initially absent .localsr-run"
  ${{EndIf}}
  ; Pre-0.8.4 manual AllUsers uninstall residue ("" = "" + "LocalSR run request_backup" = "")
  ; must NOT record `_keep_empty`, so a later 0.8.4 AllUsers uninstall removes .localsr-run cleanly!
  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" ""
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" ""
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "localsr-run" "LocalSR run request"
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" ""
  ${{IfNot}} ${{Errors}}
    !insertmacro fail 171 "AllUsers Default uninstall leaked empty HKLM .localsr-run after pre-0.8.4 residue"
  ${{EndIf}}
  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"

  ; 5. Aborted legacy preparation (earlier `.jpg` failure setting `$AssocPreUninstError = "1"`)
  ; MUST still record `_keep_empty` on an unrelated pre-existing backup-less empty HKLM
  ; `.localsr-run` default (`REG_EXPAND_SZ` type 2) so `rollback_legacy_block` preserves it!
  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\.jpg"
  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  WriteRegStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "LocalSR image input"
  WriteRegDWORD HKLM "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "LocalSR image input_backup" 42
  WriteRegExpandStr HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" ""
  StrCpy $AssocPreUninstError "0"
  StrCpy $AssocLegacyHas013Video "1"
  StrCpy $AssocLegacyHas016Image "1"
  StrCpy $AssocLegacyHas070Run "1"
  {pre_legacy_block}
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 195 "Corrupt .jpg backup in AllUsers did not set AssocPreUninstError=1"
  ${{EndIf}}
  {rollback_legacy_block}
  ClearErrors
  ReadRegStr $0 HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" ""
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != ""
    !insertmacro fail 196 "Aborted legacy preparation rollback deleted pre-existing empty HKLM .localsr-run"
  ${{EndIf}}
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" ""
  ${{If}} $AssocReadType != "2"
    !insertmacro fail 197 "Aborted legacy preparation rollback flattened HKLM empty REG_EXPAND_SZ .localsr-run"
  ${{EndIf}}
  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\.jpg"
  DeleteRegKey HKLM "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 115 "NSIS stack corrupted in prod_root_order"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd

Section "Uninstall"
  SetRegView 64
  SetShellVarContext all
  StrCpy $InstallMode "AllUsers"
  StrCpy $INSTDIR "C:\\DirB"
  {preflight_uninstall_block}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 401 "AllUsers WOW64 Section Uninstall preflight failed unexpectedly"
  ${{EndIf}}
  {uninstall_block}
  ${{If}} $AssocAnyCleanupError != "1"
    !insertmacro fail 402 "Corrupt HKLM .png _backup did not set AssocAnyCleanupError=1"
  ${{EndIf}}
  ClearErrors
  ReadRegStr $0 HKLM "${{MANUPRODUCTKEY}}" "LegacyAssocInstDir"
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != "C:\\DirA"
    !insertmacro fail 403 "AllUsers WOW64 uninstall clobbered 64-bit LegacyAssocInstDir ('$0', expected 'C:\\DirA')"
  ${{EndIf}}
  ClearErrors
  ReadRegStr $0 HKLM "${{MANUPRODUCTKEY}}" "PrevAssocInstDir"
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != "C:\\DirB"
    !insertmacro fail 404 "AllUsers WOW64 uninstall did not record 64-bit PrevAssocInstDir ('$0')"
  ${{EndIf}}
  SetRegView 32
  ClearErrors
  ReadRegStr $0 HKLM "${{MANUPRODUCTKEY}}" "LegacyAssocInstDir"
  ${{IfNot}} ${{Errors}}
    !insertmacro fail 405 "AllUsers uninstall leaked LegacyAssocInstDir into WOW6432Node ('$0')"
  ${{EndIf}}
  SetRegView 64
  SetErrorLevel 0
SectionEnd
"""
    legacy_unassoc_sim = _build_legacy_uninstaller_simulation(associations)
    seeded_present_exts = {"jpg", "webp", "mp4", "mkv", "tif"}
    all_supported_checks, all_absent_checks = _build_all_alternate_assertions(
        associations, seeded_present_exts
    )

    header = (
        f"""Unicode true
!pragma warning disable 6001
!pragma warning disable 6010
!include LogicLib.nsh
RequestExecutionLevel user
SilentInstall silent
OutFile "{out_file}"

!if ${{NSIS_PTR_SIZE}} != 4
  !error "Expected 32-bit x86 NSIS"
!endif

!define PRODUCTNAME "{_nsis_escape(product_name)}"
!define MAINBINARYNAME "{_nsis_escape(main_binary)}"
!define INSTALLMODE "both"
!define LOCALSR_CLASSES_ROOT "{classes_root}"
!define MANUPRODUCTKEY "{classes_root}\\__probe_manu"
!define LOCALSR_FORCE_HKCU_ROOT 1
!define LOCALSR_NO_UNINSTALL_SECTION 1
!define LOCALSR_UN_PREFIX ""
Var InstallMode

"""
        + macros
        + """
!macro fail code msg
  DetailPrint "${msg}"
  SetErrorLevel ${code}
  Quit
!macroend

!macro SIMULATE_LEGACY_APP_UNASSOCIATE EXT FILECLASS
  ClearErrors
  ReadRegStr $R0 SHCTX "${LOCALSR_CLASSES_ROOT}\\.${EXT}" "${FILECLASS}_backup"
  WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\\.${EXT}" "" "$R0"
  DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\\${FILECLASS}"
  ClearErrors
!macroend

!macro seed_caller_registers
  StrCpy $2 "sentinel-2"
  StrCpy $3 "sentinel-3"
  StrCpy $4 "C:\\OldInstallDir"
  StrCpy $5 "sentinel-5"
  StrCpy $6 "sentinel-6"
  StrCpy $R1 '"C:\\OldInstallDir\\uninstall.exe" _?=C:\\OldInstallDir'
  StrCpy $R4 "999"
  StrCpy $R5 "888"
  StrCpy $R6 "777"
  StrCpy $R7 "666"
  StrCpy $R8 "555"
  StrCpy $R9 "444"
!macroend

!macro assert_caller_registers_preserved code
  ${If} $2 != "sentinel-2"
  ${OrIf} $3 != "sentinel-3"
  ${OrIf} $4 != "C:\\OldInstallDir"
  ${OrIf} $5 != "sentinel-5"
  ${OrIf} $6 != "sentinel-6"
  ${OrIf} $R1 != '"C:\\OldInstallDir\\uninstall.exe" _?=C:\\OldInstallDir'
  ${OrIf} $R4 != "999"
  ${OrIf} $R5 != "888"
  ${OrIf} $R6 != "777"
  ${OrIf} $R7 != "666"
  ${OrIf} $R8 != "555"
  ${OrIf} $R9 != "444"
    !insertmacro fail ${code} "Caller registers ($2..$6 or $R1/$R4..$R9) were clobbered"
  ${EndIf}
!macroend

!macro assert_reg_eq subkey name expected code
  ClearErrors
  ReadRegStr $0 HKCU "${LOCALSR_CLASSES_ROOT}\\${subkey}" "${name}"
  ${If} ${Errors}
    !insertmacro fail ${code} "Missing registry value ${subkey}::${name}"
  ${EndIf}
  ${If} $0 != "${expected}"
    !insertmacro fail ${code} "Unexpected ${subkey}::${name}='$0' (want '${expected}')"
  ${EndIf}
!macroend

!macro assert_reg_missing subkey name code
  ClearErrors
  ReadRegStr $0 HKCU "${LOCALSR_CLASSES_ROOT}\\${subkey}" "${name}"
  ${IfNot} ${Errors}
    !insertmacro fail ${code} "Expected missing value ${subkey}::${name}, found '$0'"
  ${EndIf}
  ClearErrors
!macroend

!macro assert_reg_type subkey name expected_type code
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push $R8
  StrCpy $R8 "${name}"
  System::Call 'advapi32::RegOpenKeyExW(p 0x80000001, w "${LOCALSR_CLASSES_ROOT}\\${subkey}", i 0, i 0x20019, *p .R5) i .R6'
  ${If} $R6 <> 0
    !insertmacro fail ${code} "Missing registry key ${subkey} for type check ($R6)"
  ${EndIf}
  StrCpy $R6 0
  StrCpy $R7 0
  System::Call 'advapi32::RegQueryValueExW(p R5, w R8, p 0, *i R7R7, p 0, *i R6R6) i .R4'
  System::Call 'advapi32::RegCloseKey(p R5)'
  ${If} $R4 <> 0
  ${OrIf} $R7 <> ${expected_type}
    !insertmacro fail ${code} "Unexpected Win32 type $R7 (rc=$R4) on ${subkey}::${name} (want ${expected_type})"
  ${EndIf}
  Pop $R8
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
!macroend

!macro assert_key_missing subkey code
  System::Call 'advapi32::RegOpenKeyExW(p 0x80000001, w "${LOCALSR_CLASSES_ROOT}\\${subkey}", i 0, i 0x20019, *p .R9) i .R8'
  ${If} $R8 = 0
    System::Call 'advapi32::RegCloseKey(p R9)'
    !insertmacro fail ${code} "Expected missing registry key ${subkey}"
  ${EndIf}
  ${If} $R8 <> 2
    !insertmacro fail ${code} "Unexpected RegOpenKeyExW error $R8 for ${subkey}"
  ${EndIf}
!macroend
"""
    )

    if mode == "acl_readonly_unowned":
        return (
            header
            + f"""
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "AllUsers"
  ; Verify pre-0.7.0 media shielding ignores unowned WRP read-only/unreadable media keys
  StrCpy $AssocLegacyHas070Run "0"
  StrCpy $AssocPreUninstError "0"
  !insertmacro seed_caller_registers
  {pre_legacy_block}
  !insertmacro assert_caller_registers_preserved 71
  ${{If}} $AssocPreUninstError != "0"
    !insertmacro fail 70 "Unowned read-only WRP-like key (.wmv) wrongly set AssocPreUninstError"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".wmv" "" "WMP11.AssocFile.WMV" 72
  ; Once 0.7.0+ `.localsr-run` is active, a read-only `LocalSR run request\\shell\\open\\command`
  ; subkey MUST block pre-legacy uninstall, PageLeaveReinstall preflight, AND Section Install preflight!
  StrCpy $AssocLegacyHas070Run "1"
  StrCpy $AssocPreUninstError "0"
  !insertmacro seed_caller_registers
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT "localsr-run" "LocalSR run request"
  !insertmacro assert_caller_registers_preserved 174
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 175 "Read-only LocalSR run request subkey did not fail closed in PreLegacyUninstallDefault"
  ${{EndIf}}
  !insertmacro seed_caller_registers
  {reinstall_preflight_block}
  !insertmacro assert_caller_registers_preserved 176
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 178 "Reinstall preflight did not fail closed on read-only LocalSR run request subkey"
  ${{EndIf}}
  {preflight_install_block}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 179 "Early Section Install preflight did not fail closed on read-only subkey"
  ${{EndIf}}
  ; Positively LocalSR-owned read-only Default (.testrun) or malformed-backup (.testowned)
  ; keys MUST still fail closed even in AllUsers scope so legacy APP_UNASSOCIATE cannot
  ; delete the still-referenced LocalSR ProgID.
  StrCpy $AssocPreUninstError "0"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT "testrun" "LocalSR run request"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 138 "Read-only owned Default key (.testrun) did not fail closed in AllUsers"
  ${{EndIf}}
  StrCpy $AssocPreUninstError "0"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "testowned" "LocalSR image input"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 139 "Read-only owned malformed-backup key (.testowned) did not fail closed in AllUsers"
  ${{EndIf}}
  StrCpy $AssocPreUninstError "0"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "testowned" "LocalSR image input"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 140 "CLEAN_LEGACY_EXT on read-only owned malformed-backup key did not flag AssocPreUninstError"
  ${{EndIf}}
  ; Unreadable AllUsers key (.flv) MUST fail closed once `LocalSR video input` exists in HKLM
  ; (since `.flv` ownership cannot be ruled out while the legacy ProgID is present).
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR video input" "" "Existing video class"
  StrCpy $AssocPreUninstError "0"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "flv" "LocalSR video input"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 142 "Unreadable AllUsers .flv did not fail closed when LocalSR video input existed"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR video input"
  ; Uninstall preflight must NOT block on unowned read-only/unreadable WRP keys (.wmv, .avi, .mov, .flv)
  {preflight_uninstall_block}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 146 "Uninstall preflight blocked on unowned read-only/unreadable AllUsers keys"
  ${{EndIf}}
  ; Read-only ProgID command subkey must prevent LOCALSR_ASSOCIATE_DEFAULT from switching .localsr-run,
  ; must flag $AssocRegisterError = "1", and must preserve legacy media backups across install_block
  ; so a subsequent legacy uninstall still restores .jpg!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "LocalSR image input_backup" "jpegfile"
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"
  {install_block}
  !insertmacro assert_reg_eq ".localsr-run" "" "Working.Run" 120
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 121 "Read-only ProgID command subkey did not set AssocRegisterError=1"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".jpg" "LocalSR image input_backup" "jpegfile" 124
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "jpg" "LocalSR image input"
  !insertmacro assert_reg_eq ".jpg" "" "jpegfile" 125
  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 73 "NSIS stack corrupted"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
"""
        )

    if mode == "acl_readonly_owned":
        return (
            header
            + f"""
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  StrCpy $AssocPreUninstError "0"
  !insertmacro seed_caller_registers
  {pre_legacy_block}
  !insertmacro assert_caller_registers_preserved 74
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 75 "Owned read-only key (.avi) did not set AssocPreUninstError=1"
  ${{EndIf}}
  {rollback_legacy_block}
  !insertmacro assert_caller_registers_preserved 76
  !insertmacro assert_reg_eq ".avi" "" "LocalSR video input" 77
  !insertmacro assert_reg_eq ".avi" "LocalSR video input_backup" "avifile" 78
  !insertmacro assert_reg_eq "LocalSR video input" "" "Video that can be enhanced by LocalSR Labs" 79
  !insertmacro assert_reg_eq ".jpg" "" "OtherViewer.JPEG" 80
  !insertmacro assert_reg_eq ".jpg" "LocalSR image input_backup" "OtherViewer.JPEG" 81
  ; Read-only third-party extension with an existing backup must preserve its old backup on write failure
  !insertmacro assert_reg_eq ".webp" "" "OtherViewer.WEBP" 128
  !insertmacro assert_reg_eq ".webp" "LocalSR image input_backup" "webpfile" 129
  ; Read-only HKCU empty "" default in CurrentUser must set AssocAnyCleanupError and
  ; AssocPreUninstError (no false WRP exemption in HKCU) while NOT setting AssocCleanupError
  ; because "" does not reference `LocalSR image input`.
  StrCpy $AssocCleanupError "0"
  StrCpy $AssocAnyCleanupError "0"
  StrCpy $AssocPreUninstError "0"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "gif" "LocalSR image input"
  ${{If}} $AssocAnyCleanupError != "1"
  ${{OrIf}} $AssocPreUninstError != "1"
  ${{OrIf}} $AssocCleanupError != "0"
    !insertmacro fail 130 "Read-only CurrentUser empty default (.gif) set wrong error flags"
  ${{EndIf}}
  ; Protected subkey under owned legacy ProgID class must fail closed via RegOpenKeyExW check
  ; without setting AssocPreUninstError (class deletion failure does not prevent extension shielding)
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
  StrCpy $AssocCleanupError "0"
  StrCpy $AssocAnyCleanupError "0"
  StrCpy $AssocPreUninstError "0"
  !insertmacro LOCALSR_DELETE_LEGACY_CLASS "GuardLockedClass"
  ${{If}} $AssocCleanupError != "1"
  ${{OrIf}} $AssocAnyCleanupError != "1"
  ${{OrIf}} $AssocPreUninstError != "0"
    !insertmacro fail 131 "Undeletable legacy ProgID class set wrong error flags"
  ${{EndIf}}
  ; Cumulative $AssocAnyCleanupError survives subsequent association groups in install & uninstall
  ; and preserves `LocalSR video input` while read-only `.avi` still references it
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"
  {install_block}
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 157 "Unexpected AssocRegisterError during install_block in acl_readonly_owned"
  ${{EndIf}}
  ${{If}} $AssocAnyCleanupError != "1"
    !insertmacro fail 126 "Owned read-only .avi did not preserve AssocAnyCleanupError=1 across install groups"
  ${{EndIf}}
  !insertmacro assert_reg_eq "LocalSR video input" "" "Video that can be enhanced by LocalSR Labs" 134
  ; Uninstall preflight MUST fail closed ($AssocOwnedCleanupError = "1") when an extension
  ; owned by LocalSR (.avi -> LocalSR video input) is read-only and cannot be unassociated
  {preflight_uninstall_block}
  ${{If}} $AssocOwnedCleanupError != "1"
    !insertmacro fail 147 "Uninstall preflight did not fail closed on read-only owned .avi"
  ${{EndIf}}
  {uninstall_block}
  ${{If}} $AssocAnyCleanupError != "1"
    !insertmacro fail 127 "Owned read-only .avi did not preserve AssocAnyCleanupError=1 across uninstall groups"
  ${{EndIf}}
  !insertmacro assert_reg_eq "LocalSR video input" "" "Video that can be enhanced by LocalSR Labs" 135
  StrCpy $AssocPreUninstError "0"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT "testrun" "LocalSR run request"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 141 "Read-only owned Default key (.testrun) did not fail closed in CurrentUser"
  ${{EndIf}}
  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 82 "NSIS stack corrupted"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
"""
        )

    if mode == "acl_readonly_openwith":
        return (
            header
            + f"""
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  ; Failed Open-With registration (locked SupportedTypes or locked foreign subkey) MUST set
  ; $AssocRegisterError = "1" WITHOUT deleting existing SupportedTypes entries AND WITHOUT
  ; mutating `.localsr-run`!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "Prior.Run"
  StrCpy $INSTDIR "C:\\Different-Install"
  {install_block}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 172 "Open-With install did not fail closed on NOQUERY_DACL SupportedTypes"
  ${{EndIf}}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"C:\\LocalSR-Probe-Install\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 173
  !insertmacro assert_reg_eq ".localsr-run" "" "Prior.Run" 177
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  ; Uninstall preflight and cleanup MUST ignore a locked Open-With registration owned by
  ; a different install directory, and MUST fail closed when owned by this $INSTDIR!
  StrCpy $INSTDIR "C:\\Different-Install"
  {preflight_uninstall_block}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 149 "Open-With preflight blocked on read-only key owned by another install"
  ${{EndIf}}
  {uninstall_block}
  ${{If}} $AssocAnyCleanupError != "0"
    !insertmacro fail 158 "Open-With uninstall touched read-only key owned by another install"
  ${{EndIf}}
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"
  {preflight_uninstall_block}
  ${{If}} $AssocOwnedCleanupError != "1"
    !insertmacro fail 150 "Open-With preflight did not fail closed on read-only owned command subkey"
  ${{EndIf}}
  {uninstall_block}
  ${{If}} $AssocAnyCleanupError != "1"
    !insertmacro fail 159 "Open-With uninstall did not flag AssocAnyCleanupError on read-only owned subkey"
  ${{EndIf}}
  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 160 "NSIS stack corrupted in acl_readonly_openwith"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
"""
        )

    if mode == "acl_noread":
        return (
            header
            + """
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  StrCpy $AssocCleanupError "0"
  StrCpy $AssocPreUninstError "0"
  !insertmacro seed_caller_registers
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "flv" "LocalSR video input"
  !insertmacro assert_caller_registers_preserved 83
  ${If} $AssocCleanupError != "1"
  ${OrIf} $AssocPreUninstError != "1"
    !insertmacro fail 84 "KEY_READ-denied key (.flv) did not fail closed"
  ${EndIf}
  !insertmacro LOCALSR_DELETE_LEGACY_CLASS "LocalSR video input"
  !insertmacro assert_reg_eq "LocalSR video input" "" "Video that can be enhanced by LocalSR Labs" 85
  Pop $0
  ${If} $0 != "stack-sentinel-ok"
    !insertmacro fail 86 "NSIS stack corrupted"
  ${EndIf}
  SetErrorLevel 0
SectionEnd
"""
        )

    return (
        header
        + f"""
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"

  ; ---------------------------------------------------------------------------
  ; Scenario A0: Cancelled interactive legacy uninstall keeps .localsr-run AND
  ; keeps mirrored backups so a later standalone 0.8.3 uninstall still restores,
  ; and cleans poisoned empty "" HKCU defaults even when *_backup is absent!
  ; ---------------------------------------------------------------------------
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_backup" ""
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "OtherViewer.JPEG"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "LocalSR image input_backup" "jpegfile"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.webp" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.webp" "LocalSR image input_backup" "webpfile"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "Prior.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request" "" "Existing 0.8.3 run class"

  StrCpy $AssocPreUninstError "0"
  !insertmacro seed_caller_registers
  {pre_legacy_block}
  !insertmacro assert_caller_registers_preserved 58
  ${{If}} $AssocPreUninstError != "0"
    !insertmacro fail 59 "Unexpected AssocPreUninstError in Scenario A0"
  ${{EndIf}}
  {rollback_legacy_block}
  !insertmacro assert_caller_registers_preserved 57

  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 60
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "Prior.Run" 61
  !insertmacro assert_reg_eq "LocalSR run request" "" "Existing 0.8.3 run class" 62
  !insertmacro assert_reg_eq ".jpg" "" "OtherViewer.JPEG" 63
  !insertmacro assert_reg_eq ".jpg" "LocalSR image input_backup" "OtherViewer.JPEG" 64
  !insertmacro assert_reg_eq ".webp" "" "webpfile" 87
  !insertmacro assert_reg_eq ".webp" "LocalSR image input_backup" "webpfile" 88

  ; Standalone 0.8.3 uninstall from Windows Settings after cancelled 0.8.4 upgrade
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "png" "LocalSR image input"
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "jpg" "LocalSR image input"
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "webp" "LocalSR image input"
  !insertmacro assert_reg_eq ".png" "" "" 100
  !insertmacro assert_reg_missing ".png" "LocalSR image input_backup" 101
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "png" "LocalSR image input"
  !insertmacro assert_key_missing ".png" 102
  !insertmacro assert_reg_eq ".jpg" "" "OtherViewer.JPEG" 89
  !insertmacro assert_reg_eq ".webp" "" "webpfile" 90

  ; Third-party reassignment of .localsr-run over stale 0.8.3 backup survives legacy uninstall
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "ThirdParty.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "StalePrior.Run"
  StrCpy $AssocPreUninstError "0"
  {pre_legacy_block}
  !insertmacro assert_reg_eq ".localsr-run" "" "ThirdParty.Run" 103
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "ThirdParty.Run" 104
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "localsr-run" "LocalSR run request"
  {post_legacy_block}
  !insertmacro assert_reg_eq ".localsr-run" "" "ThirdParty.Run" 105
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_backup" 106

  ; Absent or explicitly empty .localsr-run default must NOT resurrect a stale 0.8.3 backup
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "StalePrior.Run"
  StrCpy $AssocPreUninstError "0"
  {pre_legacy_block}
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_backup" 116
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "localsr-run" "LocalSR run request"
  {post_legacy_block}
  !insertmacro assert_key_missing ".localsr-run" 117

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "StalePrior.Run"
  StrCpy $AssocPreUninstError "0"
  {pre_legacy_block}
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_backup" 118
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "localsr-run" "LocalSR run request"
  {post_legacy_block}
  !insertmacro assert_key_missing ".localsr-run" 119

  ; Failed legacy uninstall after legacy APP_UNASSOCIATE flattened a REG_EXPAND_SZ handler on .jpg
  ; must restore `.jpg`'s REG_EXPAND_SZ type during rollback as well!
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "OtherViewer.JPEG"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "LocalSR image input_backup" "jpegfile"
  {pre_legacy_block}
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "jpg" "LocalSR image input"
  {rollback_legacy_block}
  !insertmacro assert_reg_eq ".jpg" "" "OtherViewer.JPEG" 174
  !insertmacro assert_reg_type ".jpg" "" 2 175
  !insertmacro assert_reg_type ".jpg" "LocalSR image input_backup" 2 176

  ; Failed legacy uninstall after legacy APP_UNASSOCIATE wrote empty "" on .localsr-run
  ; must clear the empty "" default during rollback while preserving non-empty backups.
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" ""
  {rollback_legacy_block}
  !insertmacro assert_key_missing ".localsr-run" 122

  ; Version-gated pre-0.8.4 shielding (e.g. upgrading v0.1.5-beta, before 0.1.6 RAW/GIF and
  ; before 0.7.0 .localsr-run): extensions the old uninstaller never registered are untouched
  ; (no synthetic backups and no false AssocPreUninstError on foreign REG_DWORD values).
  StrCpy $AssocLegacyHas013Video "1"
  StrCpy $AssocLegacyHas016Image "0"
  StrCpy $AssocLegacyHas070Run "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.cr2" "" "Canon.RAW"
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.gif" "" 42
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" 7
  StrCpy $AssocPreUninstError "0"
  {pre_legacy_block}
  ${{If}} $AssocPreUninstError != "0"
    !insertmacro fail 136 "v0.1.5-beta legacy shielding touched unregistered 0.1.6+/0.7.0+ extension"
  ${{EndIf}}
  !insertmacro assert_reg_missing ".cr2" "LocalSR image input_backup" 137
  {rollback_legacy_block}
  {post_legacy_block}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.cr2"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.gif"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  StrCpy $AssocLegacyHas013Video "1"
  StrCpy $AssocLegacyHas016Image "1"
  StrCpy $AssocLegacyHas070Run "1"

  ; ---------------------------------------------------------------------------
  ; Scenario A: Interactive upgrade over v0.8.3-beta (runs legacy uninstaller)
  ; ---------------------------------------------------------------------------
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_backup" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input" "" "Image that can be enhanced by LocalSR"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" '"C:\\OldInstallDir\\localsr-next.exe" "%1"'

  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "OtherViewer.JPEG"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "LocalSR image input_backup" "jpegfile"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.webp" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.webp" "LocalSR image input_backup" "webpfile"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.mp4" "" "LocalSR video input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.mp4" "LocalSR video input_backup" "LocalSR video input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.mp4\\OpenWithProgids" "KeepMe" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR video input" "" "Video that can be enhanced by LocalSR Labs"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.tif" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.tif" "LocalSR image input_backup" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.tif" "PerceivedType" "image"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.mkv" "" "VLC.mkv"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.mkv" "LocalSR video input_backup" ""

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\SupportedTypes" ".stale" ""

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "Prior.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request" "" "Old desc"

  StrCpy $AssocPreUninstError "0"
  !insertmacro seed_caller_registers
  {pre_legacy_block}
  !insertmacro assert_caller_registers_preserved 91
  {legacy_unassoc_sim}
  !insertmacro seed_caller_registers
  {post_legacy_block}
  !insertmacro assert_caller_registers_preserved 92

  !insertmacro assert_key_missing ".png" 10
  !insertmacro assert_key_missing ".avif" 11
  !insertmacro assert_key_missing "LocalSR image input" 12
  !insertmacro assert_key_missing "LocalSR video input" 13
  !insertmacro assert_reg_eq ".jpg" "" "OtherViewer.JPEG" 14
  !insertmacro assert_reg_type ".jpg" "" 2 161
  !insertmacro assert_reg_missing ".jpg" "LocalSR image input_backup" 15
  !insertmacro assert_reg_eq ".webp" "" "webpfile" 16
  !insertmacro assert_reg_missing ".webp" "LocalSR image input_backup" 17
  !insertmacro assert_reg_missing ".mp4" "" 18
  !insertmacro assert_reg_missing ".mp4" "LocalSR video input_backup" 19
  !insertmacro assert_reg_eq ".mp4\\OpenWithProgids" "KeepMe" "" 20
  !insertmacro assert_reg_missing ".tif" "" 21
  !insertmacro assert_reg_missing ".tif" "LocalSR image input_backup" 22
  !insertmacro assert_reg_eq ".tif" "PerceivedType" "image" 23
  !insertmacro assert_reg_eq ".mkv" "" "VLC.mkv" 24
  !insertmacro assert_reg_missing ".mkv" "LocalSR video input_backup" 25
  !insertmacro assert_reg_eq ".localsr-run" "" "Prior.Run" 26

  ; ---------------------------------------------------------------------------
  ; Scenario B: Manual 0.8.3 uninstall first -> fresh 0.8.4 Install (Pass 1)
  ; ---------------------------------------------------------------------------
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.gif" "" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.gif" "LocalSR image input_backup" ""

  !insertmacro seed_caller_registers
  {install_block}
  !insertmacro assert_caller_registers_preserved 93
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 123 "Unexpected AssocRegisterError after clean install_block"
  ${{EndIf}}

  !insertmacro assert_key_missing ".gif" 65
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe" "FriendlyAppName" "${{PRODUCTNAME}}" 28
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 29
  !insertmacro assert_reg_missing "Applications\\${{MAINBINARYNAME}}.exe\\SupportedTypes" ".stale" 30

{all_supported_checks}
{all_absent_checks}

  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 31
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "Prior.Run" 32
  !insertmacro assert_reg_eq "LocalSR run request" "" "A request for LocalSR to process files, written by a plugin" 33

  ; ---------------------------------------------------------------------------
  ; Scenario C: In-place /UPDATE (Pass 2) + empty/self-backup cleanup + refresh
  ; ---------------------------------------------------------------------------
  {install_block}
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "Prior.Run" 34
  !insertmacro assert_reg_eq ".jpg" "" "OtherViewer.JPEG" 35
  !insertmacro assert_reg_eq ".webp" "" "webpfile" 36

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "LocalSR run request"
  {install_block}
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_backup" 37
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" ""
  {install_block}
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_backup" 56

  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "NewApp.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "StaleOld.Run"
  {install_block}
  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 38
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "NewApp.Run" 39
  !insertmacro assert_reg_type ".localsr-run" "LocalSR run request_backup" 2 162

  ; Malformed REG_DWORD on .localsr-run must preserve existing backup in LOCALSR_ASSOCIATE_DEFAULT
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" 7
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "desc" "icon" "Open" "cmd"
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "NewApp.Run" 97
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"

  ; ---------------------------------------------------------------------------
  ; Scenario D: Error-preservation guards (non-REG_SZ value, pre-mirror guard, class guard)
  ; ---------------------------------------------------------------------------
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "" 42
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "LocalSR image input_backup" "Paint.Picture"
  StrCpy $AssocCleanupError "0"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "bmp" "LocalSR image input"
  ${{If}} $AssocCleanupError != "1"
    !insertmacro fail 94 "Non-REG_SZ default value with backup did not set AssocCleanupError=1"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".bmp" "LocalSR image input_backup" "Paint.Picture" 95
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp"

  ; Foreign non-REG_SZ default WITHOUT a LocalSR backup must NOT set AssocCleanupError or
  ; AssocAnyCleanupError during install/uninstall, while still flagging AssocPreUninstError=1
  ; before a legacy pre-0.8.4 uninstaller's blind APP_UNASSOCIATE.
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "" 42
  StrCpy $AssocCleanupError "0"
  StrCpy $AssocAnyCleanupError "0"
  StrCpy $AssocPreUninstError "0"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "bmp" "LocalSR image input"
  ${{If}} $AssocCleanupError != "0"
  ${{OrIf}} $AssocAnyCleanupError != "0"
    !insertmacro fail 132 "Foreign non-REG_SZ default without backup wrongly set cleanup error"
  ${{EndIf}}
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 133 "Foreign non-REG_SZ default without backup did not protect pre-legacy uninstall"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp"

  ; Non-REG_SZ backup on .bmp in LOCALSR_PRE_LEGACY_UNINSTALL_EXT must NOT overwrite backup
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "" "Paint.Picture"
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "LocalSR image input_backup" 99
  StrCpy $AssocPreUninstError "0"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 98 "Non-REG_SZ backup in PRE_LEGACY_UNINSTALL_EXT did not set error"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\GuardClass" "" "Must survive on error"
  StrCpy $AssocCleanupError "1"
  !insertmacro LOCALSR_DELETE_LEGACY_CLASS "GuardClass"
  !insertmacro assert_reg_eq "GuardClass" "" "Must survive on error" 40
  StrCpy $AssocCleanupError "0"
  !insertmacro LOCALSR_DELETE_LEGACY_CLASS "GuardClass"
  !insertmacro assert_key_missing "GuardClass" 41

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "LocalSR image input_backup" "Paint.Picture"
  !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  !insertmacro assert_reg_eq ".bmp" "" "LocalSR image input" 66
  !insertmacro assert_reg_eq ".bmp" "LocalSR image input_backup" "Paint.Picture" 67
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "bmp" "LocalSR image input"
  !insertmacro assert_reg_eq ".bmp" "" "Paint.Picture" 68
  !insertmacro assert_reg_missing ".bmp" "LocalSR image input_backup" 69
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp"

  ; ---------------------------------------------------------------------------
  ; Scenario E: Ownership-guarded Open With removal (including 8.3 short alias) + Uninstall
  ; ---------------------------------------------------------------------------
  ; Another installation owning both Open-With and `LocalSR run request` must survive both
  ; uninstall preflight and uninstall cleanup completely untouched!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe" "FriendlyAppName" "${{PRODUCTNAME}}"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"C:\\OtherDir\\localsr-next.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "NewApp.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request" "" "Other install run desc"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '"C:\\OtherDir\\${{MAINBINARYNAME}}.exe" "%1"'
  {preflight_uninstall_block}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 163 "Uninstall preflight blocked on foreign installation's ProgID"
  ${{EndIf}}
  {uninstall_block}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe" "FriendlyAppName" "${{PRODUCTNAME}}" 42
  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 164
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "NewApp.Run" 165
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\open\\command" "" '$\\"C:\\OtherDir\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 166

  ; Short-path alias match and historical Tauri 2.11.4 unquoted command match (v0.1.3-v0.3.0)
  StrCpy $AssocShortInstDir "C:\\LOCALS~1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"C:\\LOCALS~1\\${{MAINBINARYNAME}}.exe" "%1"'
  !insertmacro LOCALSR_UNREGISTER_OPENWITH_APP
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe" 99
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_backup" "pngfile"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" 'C:\\LocalSR-Probe-Install\\${{MAINBINARYNAME}}.exe "%1"'
  StrCpy $AssocCleanupError "0"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "png" "LocalSR image input"
  !insertmacro LOCALSR_DELETE_LEGACY_CLASS "LocalSR image input"
  !insertmacro assert_reg_eq ".png" "" "pngfile" 210
  !insertmacro assert_key_missing "LocalSR image input" 211

  ; Post-crash third-party reassignment of `.localsr-run` ("OldApp.Run" -> crash -> "NewApp.Run")
  ; must preserve "NewApp.Run" during uncommitted WAL recovery instead of reverting to "OldApp.Run".
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "NewApp.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "OldApp.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "def_val" "OldApp.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  StrCpy $AssocRegisterError "0"
  !insertmacro LOCALSR_RECOVER_UNCOMMITTED_DEFAULT "localsr-run" "LocalSR run request"
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 212 "Uncommitted WAL recovery failed on post-crash third-party reassignment"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "" "NewApp.Run" 213
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_backup" 214
  !insertmacro assert_key_missing "LocalSR run request.__localsr_bak" 215

  ; Backslash dot-dot /D= install path canonicalization via GetFullPathNameW
  ; (note NSIS validate_filename() strips forward slashes `/` when expanding $INSTDIR)
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install\\Sub\\..\\Leaf"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
  !insertmacro LOCALSR_REGISTER_OPENWITH_APP
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"C:\\LocalSR-Probe-Install\\Leaf\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 107
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install\\Leaf"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
  !insertmacro LOCALSR_UNREGISTER_OPENWITH_APP
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe" 108
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES

  ; Reassigned .localsr-run with a malformed non-REG_SZ backup must pass uninstall preflight
  ; (when `LocalSR run request` is deletable) AND still delete `LocalSR run request` during
  ; uninstall cleanup without touching the third-party handler or malformed value.
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "ThirdParty.Run"
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" 77
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request" "" "Run desc"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  {preflight_uninstall_block}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 154 "Preflight wrongly blocked on reassigned .localsr-run with malformed backup"
  ${{EndIf}}
  {uninstall_block}
  !insertmacro assert_reg_eq ".localsr-run" "" "ThirdParty.Run" 155
  !insertmacro assert_key_missing "LocalSR run request" 156
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "NewApp.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request" "" "Run desc"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '"C:\\LocalSR-Probe-Install\\${{MAINBINARYNAME}}.exe" "%1"'

  ; Re-register with canonical long path while simulating post-RMDir uninstall with 8.3 short
  ; $INSTDIR and pre-RMDir `$AssocLongInstDir` / `$AssocShortInstDir` aliases intact
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe" "FriendlyAppName" "${{PRODUCTNAME}}"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"C:\\LocalSR-Probe-Install\\${{MAINBINARYNAME}}.exe" "%1"'
  StrCpy $INSTDIR "C:\\LOCALS~1"
  StrCpy $AssocLongInstDir "C:\\LocalSR-Probe-Install"
  StrCpy $AssocShortInstDir "C:\\LOCALS~1"
  !insertmacro seed_caller_registers
  {uninstall_block}
  !insertmacro assert_caller_registers_preserved 96
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"

  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe" 43
  !insertmacro assert_reg_eq ".localsr-run" "" "NewApp.Run" 44
  !insertmacro assert_reg_type ".localsr-run" "" 2 167
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_backup" 45
  !insertmacro assert_key_missing "LocalSR run request" 46
  !insertmacro assert_reg_eq ".jpg" "" "OtherViewer.JPEG" 47
  !insertmacro assert_reg_eq ".webp" "" "webpfile" 48
  !insertmacro assert_reg_eq ".tif" "PerceivedType" "image" 49
  !insertmacro assert_reg_eq ".mp4\\OpenWithProgids" "KeepMe" "" 50
  !insertmacro assert_reg_eq ".mkv" "" "VLC.mkv" 51

  ; Pre-existing foreign open command preserved under LocalSR.__preserved must still restore
  ; on uninstall when a third-party app later adds a sibling verb such as shell\\edit\\command
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" "D:\\Vendor\\open.exe"
  {install_block}
  !insertmacro assert_reg_eq "LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" "D:\\Vendor\\open.exe" 171
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" "D:\\Editor\\edit.exe"
  {preflight_uninstall_block}
  {uninstall_block}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" "D:\\Editor\\edit.exe" 172
  !insertmacro assert_key_missing "LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe" 173
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" "D:\\Vendor\\open.exe" 174
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe\\SupportedTypes" 175
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 55 "NSIS stack corrupted"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
"""
    )


def _emulate_preprocessed_probe(
    ppo_text: str,
    *,
    initial_reg: dict[str, dict[str, tuple[int, str | int]]] | None = None,
    readonly_keys: set[str] | None = None,
    noread_keys: set[str] | None = None,
    noquery_keys: set[str] | None = None,
    nonotify_keys: set[str] | None = None,
    nowrite_keys: set[str] | None = None,
    run_uninstall: bool = False,
) -> int:
    """Execute `makensis -PPO` instructions in-memory on macOS/Linux to catch logic/register bugs."""

    def norm_hive_key(raw_key: str) -> str:
        low = raw_key.lower()
        if low.startswith(("hkcu\\", "hklm\\")):
            return low
        return f"hkcu\\{low}"

    reg: dict[str, dict[str, tuple[int, str | int]]] = {
        norm_hive_key(k): dict(v) for k, v in (initial_reg or {}).items()
    }
    ro_set = {norm_hive_key(k) for k in (readonly_keys or set())}
    nr_set = {norm_hive_key(k) for k in (noread_keys or set())}
    nq_set = {norm_hive_key(k) for k in (noquery_keys or set())}
    nn_set = {norm_hive_key(k) for k in (nonotify_keys or set())}
    nw_set = {norm_hive_key(k) for k in (nowrite_keys or set())}
    shell_ctx = "hkcu"
    reg_view = 32

    vars_map: dict[str, str] = {f"${i}": "" for i in range(10)}
    vars_map.update({f"$R{i}": "" for i in range(10)})
    vars_map["$INSTDIR"] = ""

    funcs: dict[str, tuple[list[str], dict[str, int]]] = {}
    section_lines: list[str] = []
    uninst_section_lines: list[str] = []
    cur_target: list[str] | None = None
    cur_name = ""

    for raw in ppo_text.splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#", "!")):
            continue
        if line.startswith("Var "):
            for tok in line[4:].split():
                if not tok.startswith("/"):
                    vars_map[f"${tok}"] = ""
            continue
        if line.startswith("Function "):
            cur_name = line.split()[1]
            cur_target = []
            continue
        if line == "FunctionEnd":
            assert cur_target is not None
            labels: dict[str, int] = {}
            insns: list[str] = []
            for item in cur_target:
                if item.endswith(":") and " " not in item and '"' not in item:
                    labels[item[:-1]] = len(insns)
                else:
                    insns.append(item)
            funcs[cur_name] = (insns, labels)
            cur_target = None
            continue
        if line.startswith("Section"):
            if line == "SectionEnd":
                cur_target = None
            elif line == "Section":
                cur_target = section_lines
            elif '"Uninstall"' in line or "Uninstall" in line.split():
                cur_target = uninst_section_lines
            else:
                cur_target = []
            continue
        if cur_target is not None:
            cur_target.append(line)

    active_section_lines = uninst_section_lines if run_uninstall else section_lines
    sec_labels: dict[str, int] = {}
    sec_insns: list[str] = []
    for item in active_section_lines:
        if item.endswith(":") and " " not in item and '"' not in item:
            sec_labels[item[:-1]] = len(sec_insns)
        else:
            sec_insns.append(item)

    def sanitize_nsis_instdir(raw_dir: str) -> str:
        # Mirror NSIS Source/exehead/util.c validate_filename(): strips invalid filename
        # characters (`*?|<>/":` except drive `X:`), collapses duplicate `\`, and trims
        # trailing spaces and backslashes (preserving root `X:\`).
        cleaned: list[str] = []
        for idx, ch in enumerate(raw_dir):
            if ch in '*?<>|"/':
                continue
            if ch == ":" and idx != 1:
                continue
            if ch == "\\" and cleaned and cleaned[-1] == "\\" and len(cleaned) > 1:
                continue
            cleaned.append(ch)
        res = "".join(cleaned).rstrip(" ")
        while len(res) > 3 and res.endswith("\\"):
            res = res[:-1].rstrip(" ")
        return res

    var_re = re.compile(r"\$(?:R[0-9]|[0-9]|[A-Za-z_][A-Za-z0-9_]*)")

    def unescape_nsis(val: str) -> str:
        if "$" not in val:
            return val
        out: list[str] = []
        i = 0
        while i < len(val):
            if val[i : i + 2] == "$$":
                out.append("$")
                i += 2
            elif val[i : i + 2] == "$\\":
                if i + 2 < len(val):
                    ch = val[i + 2]
                    out.append({"n": "\n", "r": "\r", "t": "\t"}.get(ch, ch))
                    i += 3
                else:
                    i += 2
            elif val[i] == "$":
                m = var_re.match(val, i)
                if m:
                    vname = m.group(0)
                    vval = vars_map.get(vname, "")
                    if vname == "$INSTDIR" and vval:
                        vval = sanitize_nsis_instdir(vval)
                    out.append(vval)
                    i = m.end()
                else:
                    out.append("$")
                    i += 1
            else:
                out.append(val[i])
                i += 1
        return "".join(out)

    def tokenize(insn: str) -> list[str]:
        tokens: list[str] = []
        i = 0
        n = len(insn)
        while i < n:
            while i < n and insn[i] in (" ", "\t"):
                i += 1
            if i >= n or insn[i] in (";", "#"):
                break
            if insn[i] in ('"', "'", "`"):
                q = insn[i]
                i += 1
                start = i
                while i < n:
                    if insn[i : i + 2] == "$$":
                        i += 2
                    elif insn[i : i + 2] == "$\\" and i + 2 < n:
                        i += 3
                    elif insn[i] == q:
                        break
                    else:
                        i += 1
                tokens.append(insn[start:i])
                if i < n and insn[i] == q:
                    i += 1
            else:
                start = i
                while i < n and insn[i] not in (" ", "\t"):
                    i += 1
                tokens.append(insn[start:i])
        return tokens

    stack: list[str] = []
    errors = False
    error_level = 0
    open_handles: dict[int, str] = {}
    open_mutexes: dict[int, tuple[str, bool]] = {}
    open_tokens: set[int] = set()
    heap_blocks: dict[int, str] = {}
    local_allocs: dict[int, str] = {}
    seen_mutex_names: set[str] = set()
    next_handle = 1000
    halted = False
    simulated_short_to_long = {
        r"c:\users\runner~1": r"C:\Users\runneradmin",
        r"c:\users\runner~1\appdata\local\temp": r"C:\Users\runneradmin\AppData\Local\Temp",
    }
    simulated_long_to_short = {
        r"c:\users\runneradmin": r"C:\Users\RUNNER~1",
        r"c:\users\runneradmin\appdata\local\temp": r"C:\Users\RUNNER~1\AppData\Local\Temp",
    }
    simulated_nonexistent_prefixes = (
        r"c:\users\runner~1\nonexistentleaf",
        r"c:\users\runneradmin\nonexistentleaf",
        r"c:\users\runner~1\appdata\local\temp\newsub",
        r"c:\users\runneradmin\appdata\local\temp\newsub",
    )

    def key_exists(k_low: str) -> bool:
        prefix = k_low + "\\"
        all_keys = (*reg.keys(), *ro_set, *nr_set, *nq_set, *nn_set, *nw_set)
        return k_low in all_keys or any(other.startswith(prefix) for other in all_keys)

    def key_has_children_or_values(k_low: str) -> bool:
        if reg.get(k_low):
            return True
        prefix = k_low + "\\"
        all_keys = (*reg.keys(), *ro_set, *nr_set, *nq_set, *nn_set, *nw_set)
        return any(other.startswith(prefix) for other in all_keys)

    def reg_var_name(spec: str) -> str:
        if spec.startswith("R") and len(spec) == 2 and spec[1].isdigit():
            return f"$R{spec[1]}"
        if spec.startswith("r") and len(spec) >= 2 and spec[1:].isdigit():
            idx = int(spec[1:])
            return f"$R{idx - 10}" if idx >= 10 else f"${idx}"
        raise ValueError(f"Unsupported System::Call register spec: {spec!r}")

    def resolve_jump(target: str, pc: int, labels: dict[str, int]) -> int:
        t = unescape_nsis(target)
        if t in ("", "0"):
            return pc + 1
        if t.startswith("+") or t.startswith("-"):
            return pc + int(t)
        return labels[t]

    def apply_wow64_hklm_view(sub_low: str, *, use_64_view: bool) -> str:
        if use_64_view:
            return sub_low
        if sub_low == "software":
            return "software\\wow6432node"
        if (
            sub_low.startswith("software\\")
            and sub_low != "software\\classes"
            and not sub_low.startswith("software\\classes\\")
            and sub_low != "software\\wow6432node"
            and not sub_low.startswith("software\\wow6432node\\")
        ):
            return "software\\wow6432node\\" + sub_low[len("software\\") :]
        return sub_low

    def resolve_hive_key(hive_tok: str, raw_subkey: str) -> str:
        h_low = hive_tok.lower()
        sub = unescape_nsis(raw_subkey).lower()
        if h_low in ("hkcu", "hkey_current_user"):
            return f"hkcu\\{sub}"
        if h_low in ("hklm", "hkey_local_machine"):
            return f"hklm\\{apply_wow64_hklm_view(sub, use_64_view=(reg_view == 64))}"
        if h_low in ("shctx", "shell_context"):
            if shell_ctx == "hklm":
                return f"hklm\\{apply_wow64_hklm_view(sub, use_64_view=(reg_view == 64))}"
            return f"hkcu\\{sub}"
        raise ValueError(f"Unsupported registry hive token in emulator: {hive_tok!r}")

    tokenized_funcs: dict[str, tuple[list[list[str]], dict[str, int]]] = {
        fn_name: ([tokenize(line) for line in fn_insns], fn_labels)
        for fn_name, (fn_insns, fn_labels) in funcs.items()
    }
    tokenized_sec_insns = [tokenize(line) for line in sec_insns]

    def exec_block(insns: list[list[str]], labels: dict[str, int]) -> None:
        nonlocal errors, error_level, next_handle, halted, shell_ctx, reg_view
        pc = 0
        while pc < len(insns) and not halted:
            raw_tokens = insns[pc]
            if not raw_tokens:
                pc += 1
                continue
            op = raw_tokens[0]
            if op == "SetShellVarContext":
                shell_ctx = "hklm" if raw_tokens[1].lower() == "all" else "hkcu"
                pc += 1
            elif op == "SetRegView":
                reg_view = 64 if raw_tokens[1] == "64" else 32
                pc += 1
            elif op == "DetailPrint":
                pc += 1
            elif op == "ClearErrors":
                errors = False
                pc += 1
            elif op == "SetErrorLevel":
                error_level = int(unescape_nsis(raw_tokens[1]))
                pc += 1
            elif op == "Quit":
                halted = True
                return
            elif op == "Return":
                return
            elif op == "Goto":
                pc = resolve_jump(raw_tokens[1], pc, labels)
            elif op == "IfErrors":
                had_errors = errors
                errors = False
                jump = (
                    raw_tokens[1] if had_errors else (raw_tokens[2] if len(raw_tokens) > 2 else "0")
                )
                pc = resolve_jump(jump, pc, labels)
            elif op == "Push":
                stack.append(unescape_nsis(raw_tokens[1]))
                pc += 1
            elif op == "Pop":
                if not stack:
                    errors = True
                else:
                    vars_map[raw_tokens[1]] = stack.pop()
                pc += 1
            elif op == "Exch":
                if len(raw_tokens) == 1:
                    stack[-1], stack[-2] = stack[-2], stack[-1]
                elif raw_tokens[1].isdigit():
                    depth = int(raw_tokens[1])
                    stack[-1], stack[-1 - depth] = stack[-1 - depth], stack[-1]
                else:
                    var = raw_tokens[1]
                    stack[-1], vars_map[var] = vars_map[var], stack[-1]
                pc += 1
            elif op == "Call":
                fn_insns, fn_labels = tokenized_funcs[raw_tokens[1]]
                exec_block(fn_insns, fn_labels)
                pc += 1
            elif op == "StrCpy":
                dest = raw_tokens[1]
                val = unescape_nsis(raw_tokens[2])
                if len(raw_tokens) > 4:
                    off = int(unescape_nsis(raw_tokens[4]))
                    start_idx = max(0, len(val) + off) if off < 0 else off
                    val = val[start_idx:]
                if len(raw_tokens) > 3 and raw_tokens[3] != "":
                    mlen = int(unescape_nsis(raw_tokens[3]))
                    val = val[: max(0, len(val) + mlen)] if mlen < 0 else val[:mlen]
                vars_map[dest] = val
                pc += 1
            elif op == "StrLen":
                vars_map[raw_tokens[1]] = str(len(unescape_nsis(raw_tokens[2])))
                pc += 1
            elif op == "IntOp":
                dest = raw_tokens[1]
                lhs = int(unescape_nsis(raw_tokens[2]) or "0", 0)
                iop = raw_tokens[3]
                if iop == "~":
                    res_int = ~lhs
                else:
                    rhs = int(unescape_nsis(raw_tokens[4]) or "0", 0)
                    res_int = {
                        "+": lhs + rhs,
                        "-": lhs - rhs,
                        "*": lhs * rhs,
                        "/": lhs // rhs if rhs else 0,
                        "&": lhs & rhs,
                        "|": lhs | rhs,
                        "^": lhs ^ rhs,
                    }[iop]
                vars_map[dest] = str(res_int)
                pc += 1
            elif op == "StrCmp":
                a = unescape_nsis(raw_tokens[1]).lower()
                b = unescape_nsis(raw_tokens[2]).lower()
                jump = raw_tokens[3] if a == b else (raw_tokens[4] if len(raw_tokens) > 4 else "0")
                pc = resolve_jump(jump, pc, labels)
            elif op == "IntCmp":

                def to_int(s: str) -> int:
                    s = s.strip()
                    try:
                        return int(s, 0)
                    except ValueError:
                        return 0

                ia = to_int(unescape_nsis(raw_tokens[1]))
                ib = to_int(unescape_nsis(raw_tokens[2]))
                j_eq = raw_tokens[3]
                j_lt = raw_tokens[4] if len(raw_tokens) > 4 else "0"
                j_gt = raw_tokens[5] if len(raw_tokens) > 5 else "0"
                jump = j_eq if ia == ib else (j_lt if ia < ib else j_gt)
                pc = resolve_jump(jump, pc, labels)
            elif op in ("WriteRegStr", "WriteRegExpandStr", "WriteRegDWORD"):
                key_path = resolve_hive_key(raw_tokens[1], raw_tokens[2])
                val_name = unescape_nsis(raw_tokens[3]).lower()
                data = unescape_nsis(raw_tokens[4])
                if key_path in (ro_set | nr_set | nq_set | nn_set | nw_set):
                    errors = True
                else:
                    if op == "WriteRegStr":
                        typed: tuple[int, str | int] = (1, data)
                    elif op == "WriteRegExpandStr":
                        typed = (2, data)
                    else:
                        typed = (4, int(data, 0))
                    reg.setdefault(key_path, {})[val_name] = typed
                pc += 1
            elif op == "ReadRegStr":
                dest = raw_tokens[1]
                key_path = resolve_hive_key(raw_tokens[2], raw_tokens[3])
                val_name = unescape_nsis(raw_tokens[4]).lower()
                if (
                    key_path in nr_set
                    or key_path in nq_set
                    or key_path not in reg
                    or val_name not in reg[key_path]
                ):
                    vars_map[dest] = ""
                    errors = True
                else:
                    vtype, vdata = reg[key_path][val_name]
                    if vtype not in (1, 2):
                        vars_map[dest] = ""
                        errors = True
                    else:
                        vars_map[dest] = str(vdata)
                pc += 1
            elif op == "DeleteRegValue":
                key_path = resolve_hive_key(raw_tokens[1], raw_tokens[2])
                val_name = unescape_nsis(raw_tokens[3]).lower()
                if key_path in (ro_set | nr_set | nq_set | nn_set | nw_set):
                    errors = True
                elif key_path in reg and val_name in reg[key_path]:
                    del reg[key_path][val_name]
                else:
                    errors = True
                pc += 1
            elif op == "DeleteRegKey":
                if raw_tokens[1] == "/ifempty":
                    key_path = resolve_hive_key(raw_tokens[2], raw_tokens[3])
                    if key_path in ro_set or key_path in nr_set or key_path in nq_set:
                        errors = True
                    elif key_exists(key_path) and not key_has_children_or_values(key_path):
                        reg.pop(key_path, None)
                        nn_set.discard(key_path)
                        nw_set.discard(key_path)
                else:
                    key_path = resolve_hive_key(raw_tokens[1], raw_tokens[2])
                    prefix = key_path + "\\"
                    targets = [
                        k
                        for k in {*reg.keys(), *ro_set, *nr_set, *nq_set, *nn_set, *nw_set}
                        if k == key_path or k.startswith(prefix)
                    ]
                    if any(k in ro_set or k in nr_set or k in nq_set for k in targets):
                        errors = True
                    else:
                        for k in targets:
                            reg.pop(k, None)
                            nn_set.discard(k)
                            nw_set.discard(k)
                pc += 1
            elif op == "System::Alloc":
                next_handle += 1
                heap_blocks[next_handle] = ""
                stack.append(str(next_handle))
                pc += 1
            elif op == "System::Free":
                ptr_val = int(unescape_nsis(raw_tokens[1]) or "0")
                heap_blocks.pop(ptr_val, None)
                pc += 1
            elif op == "System::Call":
                expr = raw_tokens[1]
                if "SHChangeNotify" in expr:
                    pass
                elif "GetCurrentProcess" in expr:
                    m = re.search(r"GetCurrentProcess\(\) p \.([Rr][0-9]+)", expr)
                    assert m is not None, expr
                    vars_map[reg_var_name(m.group(1))] = "-1"
                elif "OpenProcessToken" in expr:
                    m = re.search(
                        r"OpenProcessToken\(p [Rr][0-9]+, i 0x[0-9a-fA-F]+, \*p \.([Rr][0-9]+)\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    next_handle += 1
                    open_tokens.add(next_handle)
                    vars_map[reg_var_name(m.group(1))] = str(next_handle)
                    vars_map[reg_var_name(m.group(2))] = "1"
                elif "GetTokenInformation" in expr:
                    m = re.search(
                        r"GetTokenInformation\(p ([Rr][0-9]+), i 1, p ([Rr][0-9]+), i \d+, \*i \.([Rr][0-9]+)\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    tok_h = int(vars_map[reg_var_name(m.group(1))] or "0")
                    buf_p = int(vars_map[reg_var_name(m.group(2))] or "0")
                    if tok_h in open_tokens and buf_p in heap_blocks:
                        heap_blocks[buf_p] = "777001"
                        vars_map[reg_var_name(m.group(3))] = "28"
                        vars_map[reg_var_name(m.group(4))] = "1"
                    else:
                        vars_map[reg_var_name(m.group(4))] = "0"
                elif "ConvertSidToStringSidW" in expr:
                    m = re.search(
                        r"ConvertSidToStringSidW\(p ([Rr][0-9]+), \*p \.([Rr][0-9]+)\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    sid_p = vars_map[reg_var_name(m.group(1))]
                    if sid_p == "777001":
                        next_handle += 1
                        local_allocs[next_handle] = "S-1-5-21-1000-1000-1000-1001"
                        vars_map[reg_var_name(m.group(2))] = str(next_handle)
                        vars_map[reg_var_name(m.group(3))] = "1"
                    else:
                        vars_map[reg_var_name(m.group(2))] = "0"
                        vars_map[reg_var_name(m.group(3))] = "0"
                elif "ConvertStringSecurityDescriptorToSecurityDescriptorW" in expr:
                    m = re.search(
                        r'ConvertStringSecurityDescriptorToSecurityDescriptorW\(w "([^"]+)", i 1, \*p \.([Rr][0-9]+), p 0\) i \.([Rr][0-9]+)',
                        expr,
                    )
                    assert m is not None, expr
                    sddl_raw, out_sd, out_rc = m.groups()
                    sddl = unescape_nsis(sddl_raw)
                    if sddl not in (
                        "D:(A;;GA;;;SY)(A;;GA;;;BA)",
                        "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;S-1-5-21-1000-1000-1000-1001)",
                    ):
                        raise RuntimeError(f"Unexpected mutex SDDL: {sddl!r}")
                    next_handle += 1
                    local_allocs[next_handle] = sddl
                    vars_map[reg_var_name(out_sd)] = str(next_handle)
                    vars_map[reg_var_name(out_rc)] = "1"
                elif "LocalFree" in expr:
                    m = re.search(r"LocalFree\(p ([Rr][0-9]+)\)", expr)
                    assert m is not None, expr
                    local_allocs.pop(int(vars_map[reg_var_name(m.group(1))] or "0"), None)
                elif "lstrcpynW" in expr:
                    m = re.search(
                        r"lstrcpynW\(w \.([Rr][0-9]+), p ([Rr][0-9]+), i (\d+)\) p \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    out_str, src_ptr_reg, max_len_raw, out_ret = m.groups()
                    ptr_id = int(vars_map[reg_var_name(src_ptr_reg)] or "0")
                    max_len = int(max_len_raw)
                    if ptr_id in local_allocs and max_len > 0:
                        copied = local_allocs[ptr_id][: max_len - 1]
                        vars_map[reg_var_name(out_str)] = copied
                        vars_map[reg_var_name(out_ret)] = str(ptr_id)
                    else:
                        vars_map[reg_var_name(out_str)] = ""
                        vars_map[reg_var_name(out_ret)] = "0"
                elif expr.startswith("*("):
                    m_sa = re.match(
                        r"^\*\(i 12, p ([Rr][0-9]+), i 0\) p \.([Rr][0-9]+)$",
                        expr,
                    )
                    assert m_sa is not None, expr
                    sd_id = int(vars_map[reg_var_name(m_sa.group(1))] or "0")
                    if sd_id not in local_allocs:
                        raise RuntimeError(f"SECURITY_ATTRIBUTES references invalid SD {sd_id}")
                    next_handle += 1
                    heap_blocks[next_handle] = f"SA:{sd_id}"
                    vars_map[reg_var_name(m_sa.group(2))] = str(next_handle)
                elif expr.startswith("*$"):
                    m_ptr = re.match(r"^\*\$([Rr]?[0-9]+)\(p \.([Rr][0-9]+)\)$", expr)
                    if m_ptr is not None:
                        src_v = f"${m_ptr.group(1)}"
                        ptr_id = int(vars_map[src_v] or "0")
                        vars_map[reg_var_name(m_ptr.group(2))] = heap_blocks.get(ptr_id, "0")
                    else:
                        raise ValueError(
                            f"Forbidden fixed-size struct deref in emulator (use lstrcpynW): {expr}"
                        )
                elif "CreateMutexW" in expr:
                    m = re.search(
                        r'CreateMutexW\(p (0|[Rr][0-9]+), i 0, w "([^"]+)"\) p \.([Rr][0-9]+)',
                        expr,
                    )
                    assert m is not None, expr
                    sa_arg, m_name_raw, out_h = m.groups()
                    m_name = unescape_nsis(m_name_raw)
                    sa_id = int(vars_map[reg_var_name(sa_arg)] or "0") if sa_arg != "0" else 0
                    if sa_id not in heap_blocks:
                        raise RuntimeError(f"Mutex {m_name!r} missing explicit SECURITY_ATTRIBUTES")
                    if m_name == "Global\\LocalSR_FileAssoc_HKLM":
                        pass
                    elif m_name.startswith("Local\\LocalSR_FileAssoc_HKCU_S-1-"):
                        pass
                    else:
                        raise RuntimeError(f"Unexpected mutex name: {m_name!r}")
                    seen_mutex_names.add(m_name)
                    next_handle += 1
                    open_mutexes[next_handle] = (m_name, False)
                    vars_map[reg_var_name(out_h)] = str(next_handle)
                elif "WaitForSingleObject" in expr:
                    m = re.search(
                        r"WaitForSingleObject\(p ([Rr][0-9]+), i \d+\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    h_reg, rc_reg = m.groups()
                    h_val = int(vars_map[reg_var_name(h_reg)] or "0")
                    if h_val not in open_mutexes:
                        vars_map[reg_var_name(rc_reg)] = "-1"
                    else:
                        m_name, _ = open_mutexes[h_val]
                        open_mutexes[h_val] = (m_name, True)
                        vars_map[reg_var_name(rc_reg)] = "0"
                elif "ReleaseMutex" in expr:
                    m = re.search(r"ReleaseMutex\(p ([Rr][0-9]+)\) i \.([Rr][0-9]+)", expr)
                    assert m is not None, expr
                    h_reg, rc_reg = m.groups()
                    h_val = int(vars_map[reg_var_name(h_reg)] or "0")
                    if h_val not in open_mutexes or not open_mutexes[h_val][1]:
                        vars_map[reg_var_name(rc_reg)] = "0"
                    else:
                        m_name, _ = open_mutexes[h_val]
                        open_mutexes[h_val] = (m_name, False)
                        vars_map[reg_var_name(rc_reg)] = "1"
                elif "CloseHandle" in expr:
                    m = re.search(r"CloseHandle\(p ([Rr][0-9]+)\)", expr)
                    assert m is not None, expr
                    h_val = int(vars_map[reg_var_name(m.group(1))] or "0")
                    if h_val in open_mutexes and open_mutexes[h_val][1]:
                        raise RuntimeError(
                            f"Closed owned mutex handle without ReleaseMutex: {open_mutexes[h_val]}"
                        )
                    open_mutexes.pop(h_val, None)
                    open_tokens.discard(h_val)
                elif "GetFullPathNameW" in expr:
                    m = re.search(
                        r"GetFullPathNameW\(w ([^,]+), i \d+, w \.([Rr][0-9]+), p 0\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    in_arg, out_buf, out_rc = m.groups()
                    in_path = (
                        unescape_nsis(in_arg[1:-1])
                        if in_arg.startswith('"')
                        else vars_map[reg_var_name(in_arg)]
                    )
                    norm = ntpath.normpath(in_path.replace("/", "\\"))
                    if in_path.endswith(("/", "\\")) and len(norm) > 3 and not norm.endswith("\\"):
                        norm += "\\"
                    vars_map[reg_var_name(out_buf)] = norm
                    vars_map[reg_var_name(out_rc)] = str(len(norm))
                elif "GetLongPathNameW" in expr or "GetShortPathNameW" in expr:
                    m = re.search(
                        r"\(w ([^,]+), w \.([Rr][0-9]+), i (\d+)\) i \.([Rr][0-9]+)", expr
                    )
                    assert m is not None, expr
                    in_arg = m.group(1)
                    in_path = (
                        unescape_nsis(in_arg[1:-1])
                        if in_arg.startswith('"')
                        else vars_map[reg_var_name(in_arg)]
                    )
                    in_low = in_path.lower().rstrip("\\")
                    if any(
                        in_low == p or in_low.startswith(p + "\\")
                        for p in simulated_nonexistent_prefixes
                    ):
                        vars_map[reg_var_name(m.group(2))] = ""
                        vars_map[reg_var_name(m.group(4))] = "0"
                    else:
                        table = (
                            simulated_short_to_long
                            if "GetLongPathNameW" in expr
                            else simulated_long_to_short
                        )
                        mapped = table.get(in_low, in_path)
                        vars_map[reg_var_name(m.group(2))] = mapped
                        vars_map[reg_var_name(m.group(4))] = str(len(mapped))
                elif "RegCloseKey" in expr:
                    m = re.search(r"\(p ([Rr][0-9]+)\)", expr)
                    assert m is not None, expr
                    h_val = int(vars_map[reg_var_name(m.group(1))] or "0")
                    open_handles.pop(h_val, None)
                elif "RegOpenKeyExW" in expr:
                    m = re.search(
                        r"RegOpenKeyExW\(p ([^,]+), w ([^,]+), i 0, i (0x[0-9a-fA-F]+|\d+|[Rr][0-9]+), \*p \.([Rr][0-9]+)\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    root_arg, sub_arg, sam_arg, out_h, out_rc = m.groups()
                    root_raw = (
                        unescape_nsis(root_arg)
                        if root_arg.startswith(("0x", "$"))
                        else vars_map[reg_var_name(root_arg)]
                    )
                    root_int = (
                        int(root_raw, 0)
                        if root_raw.startswith(("0x", "-")) or root_raw.isdigit()
                        else 0
                    )
                    sub_raw = (
                        unescape_nsis(sub_arg[1:-1])
                        if sub_arg.startswith('"')
                        else vars_map[reg_var_name(sub_arg)]
                    ).lower()
                    sam_raw = (
                        sam_arg
                        if sam_arg.startswith("0x") or sam_arg.isdigit()
                        else vars_map[reg_var_name(sam_arg)]
                    )
                    sam = int(sam_raw, 0)
                    sam_access = sam & ~0x0300
                    if root_int in (0x80000001, -2147483647):
                        full_sub = f"hkcu\\{sub_raw}"
                    elif root_int in (0x80000002, -2147483646):
                        full_sub = f"hklm\\{apply_wow64_hklm_view(sub_raw, use_64_view=bool(sam & 0x0100))}"
                    else:
                        full_sub = ""
                    if not full_sub:
                        rc = 6
                    elif not key_exists(full_sub):
                        rc = 2
                    elif (
                        (full_sub in nr_set and (sam_access & ~0x40000))
                        or (full_sub in ro_set and (sam_access & ~0x60019))
                        or (full_sub in nq_set and (sam_access & ~0x50008))
                        or (full_sub in nn_set and (sam_access & ~0x70009))
                        or (full_sub in nw_set and (sam_access & ~0x70019))
                    ):
                        rc = 5
                    else:
                        rc = 0
                        next_handle += 1
                        open_handles[next_handle] = full_sub
                        vars_map[reg_var_name(out_h)] = str(next_handle)
                    vars_map[reg_var_name(out_rc)] = str(rc)
                elif "RegEnumKeyW" in expr:
                    m = re.search(
                        r"RegEnumKeyW\(p ([Rr][0-9]+), i ([Rr][0-9]+), w \.([Rr][0-9]+), i \d+\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    h_reg, idx_reg, out_buf, rc_reg = m.groups()
                    h_id = int(vars_map[reg_var_name(h_reg)] or "0")
                    idx = int(vars_map[reg_var_name(idx_reg)] or "0")
                    k_path = open_handles.get(h_id)
                    if k_path is None:
                        vars_map[reg_var_name(out_buf)] = ""
                        rc = 6
                    else:
                        prefix = k_path + "\\"
                        children = sorted(
                            {
                                other[len(prefix) :].split("\\", 1)[0]
                                for other in (
                                    *reg.keys(),
                                    *ro_set,
                                    *nr_set,
                                    *nq_set,
                                    *nn_set,
                                    *nw_set,
                                )
                                if other.startswith(prefix)
                            }
                        )
                        if 0 <= idx < len(children):
                            vars_map[reg_var_name(out_buf)] = children[idx]
                            rc = 0
                        else:
                            vars_map[reg_var_name(out_buf)] = ""
                            rc = 259
                    vars_map[reg_var_name(rc_reg)] = str(rc)
                elif "RegCreateKeyExW" in expr:
                    m = re.search(
                        r"RegCreateKeyExW\(p ([^,]+), w ([^,]+), i 0, p 0, i 0, i (0x[0-9a-fA-F]+|\d+), p 0, \*p \.([Rr][0-9]+), p 0\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    root_arg, sub_arg, sam_arg, out_h, out_rc = m.groups()
                    root_raw = (
                        unescape_nsis(root_arg)
                        if root_arg.startswith(("0x", "$"))
                        else vars_map[reg_var_name(root_arg)]
                    )
                    root_int = (
                        int(root_raw, 0)
                        if root_raw.startswith(("0x", "-")) or root_raw.isdigit()
                        else 0
                    )
                    sub_raw = (
                        unescape_nsis(sub_arg[1:-1])
                        if sub_arg.startswith('"')
                        else vars_map[reg_var_name(sub_arg)]
                    ).lower()
                    sam = int(sam_arg, 0)
                    sam_access = sam & ~0x0300
                    if root_int in (0x80000001, -2147483647):
                        full_sub = f"hkcu\\{sub_raw}"
                    elif root_int in (0x80000002, -2147483646):
                        full_sub = f"hklm\\{apply_wow64_hklm_view(sub_raw, use_64_view=bool(sam & 0x0100))}"
                    else:
                        full_sub = ""
                    parent_sub = full_sub.rsplit("\\", 1)[0] if "\\" in full_sub else ""
                    if not full_sub:
                        rc = 6
                    elif (
                        (full_sub in nr_set and (sam_access & ~0x40000))
                        or (full_sub in ro_set and (sam_access & ~0x60019))
                        or (full_sub in nq_set and (sam_access & ~0x50008))
                        or (full_sub in nn_set and (sam_access & ~0x70009))
                        or (full_sub in nw_set and (sam_access & ~0x70019))
                        or (
                            not key_exists(full_sub)
                            and parent_sub in (ro_set | nr_set | nq_set | nn_set | nw_set)
                        )
                    ):
                        rc = 5
                    else:
                        reg.setdefault(full_sub, {})
                        rc = 0
                        next_handle += 1
                        open_handles[next_handle] = full_sub
                        vars_map[reg_var_name(out_h)] = str(next_handle)
                    vars_map[reg_var_name(out_rc)] = str(rc)
                elif "SHCopyKeyW" in expr:
                    m = re.search(
                        r"shlwapi::SHCopyKeyW\(p ([Rr][0-9]+), p 0, p ([Rr][0-9]+), i 0\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    src_reg, dst_reg, rc_reg = m.groups()
                    src_h = int(vars_map[reg_var_name(src_reg)] or "0")
                    dst_h = int(vars_map[reg_var_name(dst_reg)] or "0")
                    src_path = open_handles.get(src_h)
                    dst_path = open_handles.get(dst_h)
                    if src_path is None or dst_path is None:
                        rc = 6
                    else:
                        src_prefix = src_path + "\\"
                        to_copy = [
                            k
                            for k in (*reg.keys(), *ro_set, *nr_set, *nq_set, *nn_set, *nw_set)
                            if k == src_path or k.startswith(src_prefix)
                        ]
                        if any(k in (nr_set | nq_set | nn_set) for k in to_copy):
                            rc = 5
                        elif dst_path in (ro_set | nr_set | nq_set | nn_set | nw_set):
                            rc = 5
                        else:
                            for k in sorted(set(to_copy)):
                                rel = k[len(src_path) :]
                                target_k = dst_path + rel
                                reg.setdefault(target_k, {})
                                if k in reg:
                                    for vn, vv in reg[k].items():
                                        reg[target_k][vn] = vv
                            rc = 0
                    vars_map[reg_var_name(rc_reg)] = str(rc)
                elif "RegQueryValueExW" in expr:
                    m = re.search(
                        r"RegQueryValueExW\(p ([Rr][0-9]+), w ([Rr][0-9]+), p 0, \*i ([Rr][0-9]+)\3, p 0, \*i ([Rr][0-9]+)\4\) i \.([Rr][0-9]+)",
                        expr,
                    )
                    assert m is not None, expr
                    h_reg, v_reg, t_reg, s_reg, rc_reg = m.groups()
                    h_id = int(vars_map[reg_var_name(h_reg)] or "0")
                    v_name = vars_map[reg_var_name(v_reg)].lower()
                    k_path = open_handles.get(h_id)
                    if k_path is None:
                        rc = 6
                    elif k_path not in reg or v_name not in reg[k_path]:
                        rc = 2
                    else:
                        vtype, vdata = reg[k_path][v_name]
                        vars_map[reg_var_name(t_reg)] = str(vtype)
                        byte_len = (len(str(vdata)) + 1) * 2 if vtype in (1, 2) else 4
                        vars_map[reg_var_name(s_reg)] = str(byte_len)
                        rc = 0
                    vars_map[reg_var_name(rc_reg)] = str(rc)
                else:
                    raise ValueError(f"Unhandled System::Call in emulator: {expr}")
                pc += 1
            else:
                raise ValueError(f"Unhandled NSIS instruction in emulator: {raw_tokens}")

    exec_block(tokenized_sec_insns, sec_labels)
    if error_level == 0 and open_handles:
        raise RuntimeError(f"Leaked open registry handles in NSIS probe: {open_handles}")
    if error_level == 0 and open_mutexes:
        raise RuntimeError(f"Leaked open mutex handles in NSIS probe: {open_mutexes}")
    if error_level == 0 and open_tokens:
        raise RuntimeError(f"Leaked open process token handles in NSIS probe: {open_tokens}")
    if error_level == 0 and heap_blocks:
        raise RuntimeError(f"Leaked System::Alloc blocks in NSIS probe: {heap_blocks}")
    if error_level == 0 and local_allocs:
        raise RuntimeError(f"Leaked LocalAlloc blocks in NSIS probe: {local_allocs}")
    return error_level


def _run(cmd: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"Command failed ({res.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )
    return res


def _set_hkcu_key_dacl(
    subkey_path: str,
    sddl: str,
    *,
    ignore_missing: bool = False,
) -> None:
    """Apply an exact protected DACL to `CURRENT_USER\\<subkey_path>` on Windows (64-bit safe)."""
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    convert_fn = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert_fn.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    convert_fn.restype = wintypes.BOOL

    get_dacl_fn = advapi32.GetSecurityDescriptorDacl
    get_dacl_fn.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.BOOL),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.BOOL),
    ]
    get_dacl_fn.restype = wintypes.BOOL

    set_sec_fn = advapi32.SetNamedSecurityInfoW
    set_sec_fn.argtypes = [
        wintypes.LPWSTR,
        ctypes.c_uint32,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    set_sec_fn.restype = wintypes.DWORD

    local_free_fn = kernel32.LocalFree
    local_free_fn.argtypes = [ctypes.c_void_p]
    local_free_fn.restype = ctypes.c_void_p

    p_sd = ctypes.c_void_p()
    if not convert_fn(sddl, 1, ctypes.byref(p_sd), None) or not p_sd.value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        p_dacl = ctypes.c_void_p()
        present = wintypes.BOOL()
        defaulted = wintypes.BOOL()
        if not get_dacl_fn(
            p_sd, ctypes.byref(present), ctypes.byref(p_dacl), ctypes.byref(defaulted)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if not present.value:
            raise RuntimeError(f"SDDL contained no DACL: {sddl}")
        obj_name = ctypes.create_unicode_buffer(f"CURRENT_USER\\{subkey_path}")
        rc = set_sec_fn(obj_name, 4, 0x80000004, None, None, p_dacl, None)
        if ignore_missing and rc == 2:
            return
        if rc != 0:
            raise OSError(int(rc), f"SetNamedSecurityInfoW failed for CURRENT_USER\\{subkey_path}")
    finally:
        local_free_fn(p_sd)


def _run_windows_acl_probes(
    work: Path,
    makensis: str,
    source: str,
    product_name: str,
    main_binary: str,
    associations: list[dict],
    probe_root: str,
) -> int:
    import winreg

    unowned_root = f"{probe_root}\\ClassesUnowned"
    wmv_subkey = f"{unowned_root}\\.wmv"
    avi_subkey = f"{unowned_root}\\.avi"
    mov_subkey = f"{unowned_root}\\.mov"
    flv_unowned_subkey = f"{unowned_root}\\.flv"
    testrun_unowned_subkey = f"{unowned_root}\\.testrun"
    testowned_subkey = f"{unowned_root}\\.testowned"
    run_subkey = f"{unowned_root}\\.localsr-run"
    cmd_subkey = f"{unowned_root}\\LocalSR run request\\shell\\open\\command"
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, wmv_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "WMP11.AssocFile.WMV")
        winreg.SetValueEx(
            key, "LocalSR video input_backup", 0, winreg.REG_SZ, "WMP11.AssocFile.WMV"
        )
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, avi_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "")
        winreg.SetValueEx(key, "LocalSR video input_backup", 0, winreg.REG_SZ, "avifile")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, mov_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "LocalSR video input_backup", 0, winreg.REG_SZ, "movfile")
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, flv_unowned_subkey, 0, winreg.KEY_WRITE
    ) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "LockedForeign.FLV")
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, testrun_unowned_subkey, 0, winreg.KEY_WRITE
    ) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "LocalSR run request")
        winreg.SetValueEx(key, "LocalSR run request_backup", 0, winreg.REG_SZ, "Prior.Run")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, testowned_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "LocalSR image input")
        winreg.SetValueEx(key, "LocalSR image input_backup", 0, winreg.REG_DWORD, 99)
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, run_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "Working.Run")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, cmd_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "Stale.Command")
    try:
        _set_hkcu_key_dacl(wmv_subkey, READONLY_DACL)
        _set_hkcu_key_dacl(avi_subkey, READONLY_DACL)
        _set_hkcu_key_dacl(mov_subkey, READONLY_DACL)
        _set_hkcu_key_dacl(flv_unowned_subkey, NOREAD_DACL)
        _set_hkcu_key_dacl(testrun_unowned_subkey, READONLY_DACL)
        _set_hkcu_key_dacl(testowned_subkey, READONLY_DACL)
        _set_hkcu_key_dacl(cmd_subkey, READONLY_DACL)
        unowned_exe = work / "probe-acl-unowned.exe"
        unowned_nsi = work / "probe-acl-unowned.nsi"
        unowned_nsi.write_text(
            build_probe_nsi(
                source,
                product_name,
                main_binary,
                associations,
                str(unowned_exe),
                unowned_root,
                mode="acl_readonly_unowned",
            ),
            encoding="utf-8-sig",
        )
        _run([makensis, "-WX", str(unowned_nsi)], cwd=work)
        proc = subprocess.run([str(unowned_exe)], cwd=work, timeout=60)
        if proc.returncode != 0:
            print(
                f"ERROR: NSIS unowned read-only ACL probe failed ({proc.returncode}).",
                file=sys.stderr,
            )
            return proc.returncode
    finally:
        for subkey in (
            wmv_subkey,
            avi_subkey,
            mov_subkey,
            flv_unowned_subkey,
            testrun_unowned_subkey,
            testowned_subkey,
            cmd_subkey,
        ):
            _set_hkcu_key_dacl(subkey, FULL_DACL, ignore_missing=True)

    owned_root = f"{probe_root}\\ClassesOwned"
    avi_subkey = f"{owned_root}\\.avi"
    jpg_subkey = f"{owned_root}\\.jpg"
    webp_subkey = f"{owned_root}\\.webp"
    gif_subkey = f"{owned_root}\\.gif"
    testrun_owned_subkey = f"{owned_root}\\.testrun"
    vid_class = f"{owned_root}\\LocalSR video input"
    guard_cmd_subkey = f"{owned_root}\\GuardLockedClass\\shell\\open\\command"
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, avi_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "LocalSR video input")
        winreg.SetValueEx(key, "LocalSR video input_backup", 0, winreg.REG_SZ, "avifile")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, vid_class, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "Video that can be enhanced by LocalSR Labs")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, jpg_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "OtherViewer.JPEG")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, webp_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "OtherViewer.WEBP")
        winreg.SetValueEx(key, "LocalSR image input_backup", 0, winreg.REG_SZ, "webpfile")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, gif_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "")
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, testrun_owned_subkey, 0, winreg.KEY_WRITE
    ) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "LocalSR run request")
        winreg.SetValueEx(key, "LocalSR run request_backup", 0, winreg.REG_SZ, "Prior.Run")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, guard_cmd_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(
            key, "", 0, winreg.REG_SZ, rf'"C:\LocalSR-Probe-Install\{main_binary}.exe" "%1"'
        )
    try:
        _set_hkcu_key_dacl(avi_subkey, READONLY_DACL)
        _set_hkcu_key_dacl(webp_subkey, READONLY_DACL)
        _set_hkcu_key_dacl(gif_subkey, READONLY_DACL)
        _set_hkcu_key_dacl(testrun_owned_subkey, READONLY_DACL)
        _set_hkcu_key_dacl(guard_cmd_subkey, READONLY_DACL)
        owned_exe = work / "probe-acl-owned.exe"
        owned_nsi = work / "probe-acl-owned.nsi"
        owned_nsi.write_text(
            build_probe_nsi(
                source,
                product_name,
                main_binary,
                associations,
                str(owned_exe),
                owned_root,
                mode="acl_readonly_owned",
            ),
            encoding="utf-8-sig",
        )
        _run([makensis, "-WX", str(owned_nsi)], cwd=work)
        proc = subprocess.run([str(owned_exe)], cwd=work, timeout=60)
        if proc.returncode != 0:
            print(
                f"ERROR: NSIS owned read-only ACL probe failed ({proc.returncode}).",
                file=sys.stderr,
            )
            return proc.returncode
    finally:
        for subkey in (
            avi_subkey,
            webp_subkey,
            gif_subkey,
            testrun_owned_subkey,
            guard_cmd_subkey,
        ):
            _set_hkcu_key_dacl(subkey, FULL_DACL, ignore_missing=True)

    openwith_root = f"{probe_root}\\ClassesOpenWith"
    openwith_cmd_subkey = f"{openwith_root}\\Applications\\{main_binary}.exe\\shell\\open\\command"
    openwith_st_subkey = f"{openwith_root}\\Applications\\{main_binary}.exe\\SupportedTypes"
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, openwith_cmd_subkey, 0, winreg.KEY_WRITE
    ) as key:
        winreg.SetValueEx(
            key, "", 0, winreg.REG_SZ, rf'"C:\LocalSR-Probe-Install\{main_binary}.exe" "%1"'
        )
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, openwith_st_subkey, 0, winreg.KEY_WRITE
    ) as key:
        winreg.SetValueEx(key, ".png", 0, winreg.REG_SZ, "")
    try:
        # Exercise DELETE | KEY_ENUMERATE_SUB_KEYS allowed while KEY_QUERY_VALUE (0x0001) is
        # denied on a descendant (`NOQUERY_DACL`), matching NSIS myRegDeleteKeyEx requirements.
        _set_hkcu_key_dacl(openwith_st_subkey, NOQUERY_DACL)
        openwith_exe = work / "probe-acl-openwith.exe"
        openwith_nsi = work / "probe-acl-openwith.nsi"
        openwith_nsi.write_text(
            build_probe_nsi(
                source,
                product_name,
                main_binary,
                associations,
                str(openwith_exe),
                openwith_root,
                mode="acl_readonly_openwith",
            ),
            encoding="utf-8-sig",
        )
        _run([makensis, "-WX", str(openwith_nsi)], cwd=work)
        proc = subprocess.run([str(openwith_exe)], cwd=work, timeout=60)
        if proc.returncode != 0:
            print(
                f"ERROR: NSIS Open-With read-only ACL probe failed ({proc.returncode}).",
                file=sys.stderr,
            )
            return proc.returncode
    finally:
        _set_hkcu_key_dacl(openwith_st_subkey, FULL_DACL, ignore_missing=True)

    noread_root = f"{probe_root}\\ClassesNoRead"
    flv_subkey = f"{noread_root}\\.flv"
    flv_class = f"{noread_root}\\LocalSR video input"
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, flv_subkey, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "LocalSR video input")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, flv_class, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "Video that can be enhanced by LocalSR Labs")
    try:
        _set_hkcu_key_dacl(flv_subkey, NOREAD_DACL)
        noread_exe = work / "probe-acl-noread.exe"
        noread_nsi = work / "probe-acl-noread.nsi"
        noread_nsi.write_text(
            build_probe_nsi(
                source,
                product_name,
                main_binary,
                associations,
                str(noread_exe),
                noread_root,
                mode="acl_noread",
            ),
            encoding="utf-8-sig",
        )
        _run([makensis, "-WX", str(noread_nsi)], cwd=work)
        proc = subprocess.run([str(noread_exe)], cwd=work, timeout=60)
        if proc.returncode != 0:
            print(
                f"ERROR: NSIS KEY_READ-denied ACL probe failed ({proc.returncode}).",
                file=sys.stderr,
            )
            return proc.returncode
    finally:
        _set_hkcu_key_dacl(flv_subkey, FULL_DACL, ignore_missing=True)

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--compile-only",
        action="store_true",
        help="Compile and emulate probe binaries without native Win32 execution.",
    )
    args = parser.parse_args(argv)

    makensis = _find_makensis()
    source = INSTALLER_NSI.read_text(encoding="utf-8")
    product_name, main_binary, associations = _read_app_identity()

    probe_root = f"Software\\LocalSR-NSIS-Assoc-Probe-{os.getpid()}"
    classes_root = f"{probe_root}\\Classes"

    with tempfile.TemporaryDirectory(prefix="lsr-nsis-assoc-probe-") as tmp:
        work = Path(tmp)
        probe_exe = work / "probe.exe"
        probe_nsi = work / "probe.nsi"
        probe_nsi.write_text(
            build_probe_nsi(
                source,
                product_name,
                main_binary,
                associations,
                str(probe_exe),
                classes_root,
            ),
            encoding="utf-8-sig",
        )
        compile_res = _run([makensis, "-WX", str(probe_nsi)], cwd=work)
        if not probe_exe.is_file() or probe_exe.stat().st_size == 0:
            raise RuntimeError(f"makensis produced no probe.exe:\n{compile_res.stdout}")

        # Always compile (-WX) and emulate the production declaration-order + HKCU/HKLM root-selection
        # probe (including on Windows, where it tests AllUsers HKLM routing without touching live HKLM).
        prod_exe = work / "probe-prod-root.exe"
        prod_nsi = work / "probe-prod-root.nsi"
        prod_nsi.write_text(
            build_probe_nsi(
                source,
                product_name,
                main_binary,
                associations,
                str(prod_exe),
                classes_root,
                mode="prod_root_order",
            ),
            encoding="utf-8-sig",
        )
        _run([makensis, "-WX", str(prod_nsi)], cwd=work)
        ppo_prod = _run([makensis, "-WX", "-PPO", str(prod_nsi)], cwd=work).stdout
        rc_prod = _emulate_preprocessed_probe(ppo_prod)
        if rc_prod != 0:
            raise RuntimeError(
                f"Emulated NSIS prod_root_order probe failed with exit code {rc_prod}"
            )
        rc_prod_uninst = _emulate_preprocessed_probe(
            ppo_prod,
            initial_reg={
                r"hklm\software\localsr\localsr": {
                    "": (1, r"C:\DirB"),
                    "legacyassocinstdir": (1, r"C:\DirA"),
                },
                r"hklm\software\classes\.png": {
                    "localsr image input_backup": (4, 99),
                },
            },
            run_uninstall=True,
        )
        if rc_prod_uninst != 0:
            raise RuntimeError(
                f"Emulated NSIS prod_root_order Uninstall probe failed with exit code {rc_prod_uninst}"
            )

        # Always run the in-memory Phase-2 write fault-injection rollback suites and SAM/restore
        # verification suite (including on Windows CI alongside native Win32/ACL `.exe` probes).
        base_header = build_probe_nsi(
            source,
            product_name,
            main_binary,
            associations,
            str(work / "probe-fault.exe"),
            classes_root,
        ).split("\nSection\n", 1)[0]
        rendered_install = _render_file_associations_block(
            _extract_marked_block(source, "LOCALSR_INSTALL_FILE_ASSOC"),
            associations,
        )
        for fault_idx, (target_needle, fault_body) in enumerate(
            (
                (
                    r"\${FILECLASS}\shell\open\command",
                    f"""
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  StrCpy $INSTDIR "C:\\LocalSR-New"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "Prior.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" "previous-run-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" "previous-openwith-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\SupportedTypes" ".png" ""
  {rendered_install}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 180 "Fault-injected FILECLASS command write did not set AssocRegisterError=1"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 181
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "Prior.Run" 182
  !insertmacro assert_reg_type ".localsr-run" "LocalSR run request_backup" 2 183
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\open\\command" "" "previous-run-cmd" 184
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" "previous-openwith-cmd" 185
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\SupportedTypes" ".png" "" 186
  !insertmacro assert_key_missing "LocalSR run request.__localsr_bak" 187
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" 188
  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 189 "NSIS stack corrupted in fault injection A"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
""",
                ),
                (
                    r"\Applications\${MAINBINARYNAME}.exe\shell\open\command",
                    f"""
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  StrCpy $INSTDIR "C:\\LocalSR-New"
  ; Seed an interrupted uncommitted 2PC state (both Open-With and `.localsr-run` mutated by an
  ; earlier crashed install without `__localsr_tx_committed == "1"`): when Retry #2 fails inside
  ; Phase 2a Open-With registration, upfront 2PC recovery MUST have rolled back BOTH Open-With
  ; AND `.localsr-run` / `LocalSR run request` to their pre-crash state!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" "crashed-openwith-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" "crashed-openwith-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "Prior.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" "crashed-run-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_target_cmd" "crashed-run-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "def_val" "Prior.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  {rendered_install}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 190 "Fault-injected OpenWith command write did not set AssocRegisterError=1"
  ${{EndIf}}
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe" 191
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" 192
  !insertmacro assert_reg_eq ".localsr-run" "" "Prior.Run" 193
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_backup" 195
  !insertmacro assert_key_missing "LocalSR run request" 196
  !insertmacro assert_key_missing "LocalSR run request.__localsr_bak" 197
  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 194 "NSIS stack corrupted in fault injection B"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
""",
                ),
                (
                    r'\__ext_wal" "def_val"',
                    f"""
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  StrCpy $INSTDIR "C:\\LocalSR-New"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "Untouched.Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" "untouched-run-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" "untouched-openwith-cmd"
  {rendered_install}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 258 "Fault-injected __ext_wal def_val write did not set AssocRegisterError=1"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "" "Untouched.Run" 259
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\open\\command" "" "untouched-run-cmd" 260
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" "untouched-openwith-cmd" 261
  !insertmacro assert_key_missing "LocalSR run request.__localsr_bak" 262
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" 263
  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 264 "NSIS stack corrupted in fault injection C"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
""",
                ),
                (
                    r'"__localsr_tx_committed" "1"',
                    f"""
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  StrCpy $INSTDIR "C:\\LocalSR-New"
  ; Relocated upgrade (`C:\\DirA -> C:\\LocalSR-New`) where `LocalSR.__preserved` already holds
  ; `ForeignBeforeA` owned by `C:\\DirA`: if writing `__localsr_tx_committed = "1"` fails, 2PC
  ; rollback restores live `Applications\\localsr-next.exe` to `C:\\DirA` AND `LocalSR.__preserved`
  ; MUST still record `C:\\DirA` (never rolled-back `C:\\LocalSR-New`)!
  WriteRegStr HKCU "${{MANUPRODUCTKEY}}" "" "C:\\DirA"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"C:\\DirA\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe" "__localsr_preserved_owner_cmd" '"C:\\DirA\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe" "__localsr_preserved_ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"D:\\ForeignBeforeA\\app.exe" "%1"'
  {rendered_install}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 370 "Fault-injected __localsr_tx_committed write did not set AssocRegisterError=1"
  ${{EndIf}}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"C:\\DirA\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 371
  !insertmacro assert_reg_eq "LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe" "__localsr_preserved_owner_cmd" '$\\"C:\\DirA\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 372
  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 373 "NSIS stack corrupted in fault injection D"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
""",
                ),
            ),
            start=1,
        ):
            full_lines = (base_header + "\n" + fault_body).splitlines()
            hit_indices = [
                idx
                for idx, line in enumerate(full_lines)
                if ("WriteRegStr SHCTX" in line or "!insertmacro LOCALSR_WRITE_REG_TYPED" in line)
                and target_needle in line
            ]
            if not hit_indices:
                raise RuntimeError(
                    f"Could not locate WriteRegStr target {target_needle} for fault injection"
                )
            for idx in hit_indices:
                full_lines[idx] = 'ReadRegStr $0 HKCU "__localsr_inject_error__" ""'
            fault_nsi = work / f"probe-fault-{fault_idx}.nsi"
            fault_nsi.write_text(
                "\n".join(full_lines),
                encoding="utf-8-sig",
            )
            ppo_fault = _run([makensis, "-WX", "-PPO", str(fault_nsi)], cwd=work).stdout
            rc_fault = _emulate_preprocessed_probe(ppo_fault)
            if rc_fault != 0:
                raise RuntimeError(
                    f"Emulated NSIS fault-injection probe #{fault_idx} failed with exit code {rc_fault}"
                )

        rendered_preflight_inst = _render_file_associations_block(
            _extract_marked_block(source, "LOCALSR_PREFLIGHT_INSTALL_FILE_ASSOC"),
            associations,
        )
        rendered_preflight_uninst = _render_file_associations_block(
            _extract_marked_block(source, "LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC"),
            associations,
        )
        rendered_uninst = _render_file_associations_block(
            _extract_marked_block(source, "LOCALSR_UNINSTALL_FILE_ASSOC"),
            associations,
        )
        sam_and_restore_nsi = work / "probe-sam-restore.nsi"
        sam_and_restore_nsi.write_text(
            base_header
            + f"""
Section
  Push "stack-sentinel-ok"
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"
  {rendered_preflight_inst}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 198 "Install preflight (0x00030019) missed KEY_NOTIFY-denied descendant"
  ${{EndIf}}
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 199 "Uninstall preflight (0x00010009) blocked on KEY_NOTIFY-denied descendant"
  ${{EndIf}}
  ; Malformed REG_DWORD `__localsr_bak_complete` marker and `0x00030019`-only (`nowrite_keys`)
  ; `.__localsr_bak` or invalid `__ext_wal\\key_existed` MUST fail early install preflight!
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  {rendered_preflight_inst}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 265 "Install preflight (0x0003001f) missed KEY_SET_VALUE-denied .__localsr_bak"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak"
  {rendered_preflight_inst}
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 240 "Install preflight did not clear after removing nonotify/nowrite subtrees"
  ${{EndIf}}
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "corrupt"
  {rendered_preflight_inst}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 266 "Install preflight missed invalid __ext_wal key_existed value"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak"
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" 7
  {rendered_preflight_inst}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 206 "Install preflight missed REG_DWORD __localsr_bak_complete marker"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak"

  ; Failed LocalSRRestoreRegTree (read-only destination parent) must retain .__localsr_bak,
  ; AND a subsequent LocalSRBackupRegTree retry must preserve and reuse that complete backup
  ; (`__localsr_bak_complete == "1"`) when SRC_SUBKEY is missing/broken, WHILE refreshing from
  ; SRC_SUBKEY when SRC_SUBKEY has a working non-empty command or when `.__localsr_bak` is partial!
  Push "${{LOCALSR_CLASSES_ROOT}}\\LockedDestParent\\Sub"
  Push "${{LOCALSR_CLASSES_ROOT}}\\PreservedBak"
  Push "1"
  Call LocalSRRestoreRegTree
  !insertmacro assert_reg_eq "PreservedBak" "Saved" "keep-me" 170
  Push "${{LOCALSR_CLASSES_ROOT}}\\MissingAfterFailedRestore"
  Push "${{LOCALSR_CLASSES_ROOT}}\\PreservedBak"
  Call LocalSRBackupRegTree
  Pop $0
  ${{If}} $0 != "1"
    !insertmacro fail 201 "LocalSRBackupRegTree retry did not reuse complete .__localsr_bak ($0)"
  ${{EndIf}}
  !insertmacro assert_reg_eq "PreservedBak" "Saved" "keep-me" 202
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\IntactRun\\shell\\open\\command" "" "original-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\IntactRun.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\IntactRun.__localsr_bak" "" "stale-committed-backup"
  Push "${{LOCALSR_CLASSES_ROOT}}\\IntactRun"
  Push "${{LOCALSR_CLASSES_ROOT}}\\IntactRun.__localsr_bak"
  Call LocalSRBackupRegTree
  Pop $0
  Push "${{LOCALSR_CLASSES_ROOT}}\\IntactRun"
  Push "${{LOCALSR_CLASSES_ROOT}}\\IntactRun.__localsr_bak"
  Push $0
  Call LocalSRRestoreRegTree
  !insertmacro assert_reg_eq "IntactRun\\shell\\open\\command" "" "original-cmd" 211
  !insertmacro assert_reg_missing "IntactRun" "__localsr_bak_complete" 212
  !insertmacro assert_reg_missing "IntactRun" "__localsr_bak_in_flight" 223
  !insertmacro assert_key_missing "IntactRun.__localsr_bak" 213

  ; An interrupted subtree deletion or failed restore (where `DefaultIcon` or `CustomVerb` was
  ; lost while `shell\\open\\command` still survives on live `PartialRun`, with NO markers on live
  ; `PartialRun`, while `.__localsr_bak` retains `__localsr_bak_in_flight == "1"`) must NOT
  ; overwrite the complete `.__localsr_bak` on the next `LocalSRBackupRegTree` retry!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\PartialRun\\shell\\open\\command" "" "partial-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\PartialRun.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\PartialRun.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\PartialRun.__localsr_bak\\DefaultIcon" "" "orig-icon"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\PartialRun.__localsr_bak\\shell\\open\\command" "" "full-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\PartialRun.__localsr_bak\\shell\\CustomVerb\\command" "" "custom-cmd"
  Push "${{LOCALSR_CLASSES_ROOT}}\\PartialRun"
  Push "${{LOCALSR_CLASSES_ROOT}}\\PartialRun.__localsr_bak"
  Call LocalSRBackupRegTree
  Pop $0
  ${{If}} $0 != "1"
    !insertmacro fail 224 "LocalSRBackupRegTree overwrote in-flight backup from partial live tree ($0)"
  ${{EndIf}}
  Push "${{LOCALSR_CLASSES_ROOT}}\\PartialRun"
  Push "${{LOCALSR_CLASSES_ROOT}}\\PartialRun.__localsr_bak"
  Push $0
  Call LocalSRRestoreRegTree
  !insertmacro assert_reg_eq "PartialRun\\DefaultIcon" "" "orig-icon" 230
  !insertmacro assert_reg_eq "PartialRun\\shell\\CustomVerb\\command" "" "custom-cmd" 225
  !insertmacro assert_reg_missing "PartialRun" "__localsr_bak_in_flight" 226
  !insertmacro assert_key_missing "PartialRun.__localsr_bak" 227

  ; If legacy APP_UNASSOCIATE flattened a REG_EXPAND_SZ backup to REG_SZ and an earlier post-uninstall
  ; repair failed (retaining `_backup`), subsequent `LOCALSR_CLEAN_LEGACY_EXT` must restore REG_EXPAND_SZ
  ; before deleting `_backup`!
  SetShellVarContext current
  StrCpy $InstallMode "CurrentUser"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "" "third.party"
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_backup" "third.party"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "png" "LocalSR image input"
  !insertmacro assert_reg_missing ".png" "LocalSR image input_backup" 228
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.png" ""
  ${{If}} $AssocReadState != "1"
  ${{OrIf}} $AssocReadVal != "third.party"
  ${{OrIf}} $AssocReadType != "2"
    !insertmacro fail 229 "LOCALSR_CLEAN_LEGACY_EXT lost REG_EXPAND_SZ type ($AssocReadState/$AssocReadType/$AssocReadVal)"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png"

  ; Retained REG_EXPAND_SZ `_backup` alongside a flattened REG_SZ default must NOT be downgraded
  ; to REG_SZ across subsequent interactive migration (`PRE` -> `APP_UNASSOCIATE` -> `POST`) or
  ; `.localsr-run` `LOCALSR_ASSOCIATE_DEFAULT`, AND interrupted AllUsers `_keep_empty == "2"`
  ; with flattened REG_SZ `"" = ""` must restore REG_EXPAND_SZ in `LOCALSR_CLEAN_LEGACY_EXT`!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "third.party"
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "LocalSR image input_backup" "third.party"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "jpg" "LocalSR image input"
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "jpg" "LocalSR image input"
  !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "jpg" "LocalSR image input"
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.jpg" ""
  ${{If}} $AssocReadType != "2"
    !insertmacro fail 231 "Re-migration downgraded retained REG_EXPAND_SZ .jpg backup ($AssocReadType)"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg"

  StrCpy $AssocRegisterError "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "prior.run"
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" "prior.run"
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 241 "LOCALSR_ASSOCIATE_DEFAULT failed unexpectedly on REG_EXPAND_SZ backup test"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 242
  {rendered_uninst}
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" ""
  ${{If}} $AssocReadVal != "prior.run"
  ${{OrIf}} $AssocReadType != "2"
    !insertmacro fail 232 "LOCALSR_ASSOCIATE_DEFAULT downgraded retained REG_EXPAND_SZ .localsr-run backup ($AssocReadType/$AssocReadVal)"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  StrCpy $InstallMode "AllUsers"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_keep_empty" "2"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "png" "LocalSR image input"
  !insertmacro assert_reg_missing ".png" "LocalSR image input_keep_empty" 233
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.png" ""
  ${{If}} $AssocReadState != "1"
  ${{OrIf}} $AssocReadVal != ""
  ${{OrIf}} $AssocReadType != "2"
    !insertmacro fail 234 "AllUsers LOCALSR_CLEAN_LEGACY_EXT lost REG_EXPAND_SZ empty default ($AssocReadState/$AssocReadType)"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png"
  StrCpy $InstallMode "CurrentUser"

  ; Unowned extension type-repair / `_keep_empty` errors must NOT set `$AssocCleanupError = "1"`
  ; (which would prevent deleting an unreferenced LocalSR ProgID)!
  StrCpy $InstallMode "AllUsers"
  StrCpy $AssocCleanupError "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "" ""
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_keep_empty" 7
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "png" "LocalSR image input"
  ${{If}} $AssocCleanupError != "0"
    !insertmacro fail 235 "Unowned .png corrupt _keep_empty spuriously set AssocCleanupError=1"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png"

  ; Interrupted AllUsers legacy migration (`PRE` -> `APP_UNASSOCIATE` without `POST`) on an
  ; originally empty HKLM key leaves `"" = ""` alongside `_keep_key = "1"`; retry cleanup and
  ; `.localsr-run` install+uninstall must restore the value-less empty key without converting
  ; `"" = ""` into `_keep_empty`!
  System::Call 'advapi32::RegCreateKeyExW(p 0x80000001, w "${{LOCALSR_CLASSES_ROOT}}\\.bmp", i 0, p 0, i 0, i 0x2001f, p 0, *p .R8, p 0) i .R7'
  ${{If}} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R8)'
  ${{EndIf}}
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "bmp" "LocalSR image input"
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "bmp" "LocalSR image input"
  !insertmacro assert_reg_missing ".bmp" "" 236
  !insertmacro assert_reg_missing ".bmp" "LocalSR image input_keep_key" 237
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp"

  StrCpy $AssocPreUninstError "0"
  StrCpy $AssocRegisterError "0"
  System::Call 'advapi32::RegCreateKeyExW(p 0x80000001, w "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run", i 0, p 0, i 0, i 0x2001f, p 0, *p .R8, p 0) i .R7'
  ${{If}} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R8)'
  ${{EndIf}}
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT "localsr-run" "LocalSR run request"
  ${{If}} $AssocPreUninstError != "0"
    !insertmacro fail 243 "LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT failed on empty .localsr-run"
  ${{EndIf}}
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "localsr-run" "LocalSR run request"
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 244 "LOCALSR_ASSOCIATE_DEFAULT failed after interrupted AllUsers migration"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 245
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "localsr-run" "LocalSR run request"
  !insertmacro assert_reg_missing ".localsr-run" "" 238
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_keep_empty" 239
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  StrCpy $InstallMode "CurrentUser"

  ; Orphaned Open-With `.__localsr_bak` and command-less partial main key must BOTH be preflighted
  ; and removed on uninstall when owned by this `$INSTDIR`, while preserving foreign backups,
  ; AND foreign live ProgID (`LocalSR run request`) must NOT suppress deleting an owned
  ; `LocalSR run request.__localsr_bak` (while preserving a foreign empty-command backup)!
  StrCpy $INSTDIR "C:\\LocalSR-Probe-Install"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 214 "Uninstall preflight failed on owned orphan Open-With backup"
  ${{EndIf}}
  !insertmacro LOCALSR_UNREGISTER_OPENWITH_APP
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" 210
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe" "FriendlyAppName" "Partial"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '"C:\\Foreign-Install\\${{MAINBINARYNAME}}.exe" "%1"'
  !insertmacro LOCALSR_UNREGISTER_OPENWITH_APP
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe" 215
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '$\\"C:\\Foreign-Install\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 216
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '"C:\\Foreign-Install\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"C:\\Foreign-Install\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" ""
  {rendered_uninst}
  !insertmacro assert_key_missing "LocalSR run request.__localsr_bak" 207
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\open\\command" "" '$\\"C:\\Foreign-Install\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 208
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" "" 209
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; Pre-existing completely empty `.localsr-run` key must survive install -> /UPDATE -> uninstall!
  StrCpy $AssocRegisterError "0"
  System::Call 'advapi32::RegCreateKeyExW(p 0x80000001, w "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run", i 0, p 0, i 0, i 0x2001f, p 0, *p .R8, p 0) i .R7'
  ${{If}} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R8)'
  ${{EndIf}}
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 246 "First LOCALSR_ASSOCIATE_DEFAULT failed on pre-existing empty .localsr-run"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_keep_key" "1" 247
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 248 "Second LOCALSR_ASSOCIATE_DEFAULT failed on pre-existing empty .localsr-run"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 249
  {rendered_uninst}
  !insertmacro assert_reg_missing ".localsr-run" "" 220
  !insertmacro assert_reg_missing ".localsr-run" "LocalSR run request_keep_key" 221
  System::Call 'advapi32::RegOpenKeyExW(p 0x80000001, w "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run", i 0, i 0x20019, *p .R8) i .R7'
  ${{If}} $R7 <> 0
    !insertmacro fail 222 "Uninstall deleted pre-existing empty .localsr-run key (rc=$R7)"
  ${{EndIf}}
  System::Call 'advapi32::RegCloseKey(p R8)'
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; Short 8.3 executable leaf alias (`LOCALS~1.EXE`) must be recognized as owned by `$INSTDIR`
  ; across live Open-With, live ProgIDs, and `.__localsr_bak` trees on uninstall!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '$\\"$INSTDIR\\LOCALS~1.EXE$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"$INSTDIR\\LOCALS~1.EXE$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '$\\"$INSTDIR\\LOCALS~1.EXE$\\" $\\"%1$\\"'
  {rendered_uninst}
  !insertmacro assert_key_missing "LocalSR run request" 250
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe" 251
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" 252
  !insertmacro assert_key_missing ".localsr-run" 253

  ; Interrupted first install leaving `__localsr_bak_complete=0` + `__ext_wal` alongside live
  ; `.localsr-run` `"" = "LocalSR run request"`: if retry succeeds, `__ext_wal` preserves true
  ; pre-transaction absence so subsequent uninstall deletes `.localsr-run` completely!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  StrCpy $AssocRegisterError "0"
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 254 "Retry after interrupted first install failed"
  ${{EndIf}}
  !insertmacro assert_key_missing "LocalSR run request.__localsr_bak" 255
  {rendered_uninst}
  !insertmacro assert_key_missing ".localsr-run" 256

  ; Interrupted stale-backup removal (ready `__ext_wal` recording `def_val` absent + stale
  ; `bak_val` that was ALREADY deleted from live `.localsr-run` before crash): retry must
  ; treat the already-absent `_backup` deletion as idempotent and succeed!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "bak_val" "stale.handler"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  System::Call 'advapi32::RegCreateKeyExW(p 0x80000001, w "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run", i 0, p 0, i 0, i 0x2001f, p 0, *p .R8, p 0) i .R7'
  ${{If}} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R8)'
  ${{EndIf}}
  StrCpy $AssocRegisterError "0"
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 257 "Retry failed on already-deleted stale _backup in __ext_wal"
  ${{EndIf}}
  {rendered_uninst}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; Interrupted partial `__ext_wal` (process terminated immediately after `key_existed` succeeded
  ; and `def_val` failed, so `ready` was NOT published): retry must discard the unready WAL,
  ; re-snapshot live `.localsr-run` `"" = "Existing.Handler"`, and preserve `"Existing.Handler"`
  ; in `LocalSR run request_backup`!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" "existing-cmd"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "Existing.Handler"
  StrCpy $AssocRegisterError "0"
  !insertmacro LOCALSR_ASSOCIATE_DEFAULT "localsr-run" "LocalSR run request" "Run desc" "icon" "Open" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 267 "Retry failed after interrupted unready __ext_wal"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "Existing.Handler" 268
  {rendered_uninst}
  !insertmacro assert_reg_eq ".localsr-run" "" "Existing.Handler" 269
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; Foreign non-LocalSR application owning `LocalSR image input` (`shell\\open\\command = "AnotherApp"`)
  ; must survive installation untouched (both `.jpg` pointing to `LocalSR image input` and
  ; standalone `LocalSR image input` with no `.jpg` takeover)!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" "AnotherApp"
  {rendered_install}
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 270 "Install failed when foreign non-LocalSR app owned LocalSR image input"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".jpg" "" "LocalSR image input" 271
  !insertmacro assert_reg_eq "LocalSR image input\\shell\\open\\command" "" "AnotherApp" 272
  {rendered_uninst}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg"
  {rendered_install}
  !insertmacro assert_reg_eq "LocalSR image input\\shell\\open\\command" "" "AnotherApp" 273
  {rendered_uninst}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input"
  ; Another unregistered installation (`C:\\OtherInstall\\localsr-next.exe`) ALSO survives install,
  ; whereas a persisted `MANUPRODUCTKEY::LegacyAssocInstDir` (`C:\\OtherInstall`) cleans up the old
  ; folder's media associations even on a retry after a failed relocated upgrade (including when
  ; live `LocalSR image input` is foreign while `LocalSR image input.__localsr_bak` is owned)!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "LocalSR image input_backup" "jpegfile"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" '"C:\\OtherInstall\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input.__localsr_bak\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  {rendered_install}
  !insertmacro assert_reg_eq ".jpg" "" "LocalSR image input" 277
  !insertmacro assert_reg_eq "LocalSR image input\\shell\\open\\command" "" '$\\"C:\\OtherInstall\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 278
  !insertmacro assert_key_missing "LocalSR image input.__localsr_bak" 281
  WriteRegStr HKCU "${{MANUPRODUCTKEY}}" "LegacyAssocInstDir" "C:\\OtherInstall\\"
  StrCpy $AssocPrevInstDir ""
  {rendered_install}
  !insertmacro assert_reg_eq ".jpg" "" "jpegfile" 279
  !insertmacro assert_key_missing "LocalSR image input" 280
  ClearErrors
  ReadRegStr $0 HKCU "${{MANUPRODUCTKEY}}" "LegacyAssocInstDir"
  ${{IfNot}} ${{Errors}}
    !insertmacro fail 282 "Successful relocated cleanup did not clear LegacyAssocInstDir ($0)"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg"
  {rendered_uninst}

  ; Interactive pre-0.8.4 migration (`LocalSRPreLegacyUninstallExt` AND
  ; `LocalSRPreLegacyUninstallDefault`) MUST fail closed (`$AssocPreUninstError = "1"`) when
  ; `LocalSR image input` or `LocalSR run request` belongs to a foreign app (`"AnotherApp"`),
  ; an unrelated installation (`C:\\OtherInstall\\localsr-next.exe`), or a foreign command passing
  ; `localsr-next.exe` as an argument (`C:\\Other\\Viewer.exe C:\\Other\\localsr-next.exe`), AND
  ; unquoted v0.1.3-v0.3.0 Tauri 2.11.4 commands (`<dir>\\localsr-next.exe "%1"`) must be cleaned
  ; up on install, relocated install, and uninstall while leaving foreign directories untouched!
  StrCpy $AssocPreUninstError "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" "AnotherApp"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "jpg" "LocalSR image input"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 283 "Pre-legacy uninstall allowed ExecWait over foreign AnotherApp ProgID"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".jpg" "" "LocalSR image input" 284
  StrCpy $AssocPreUninstError "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" "C:\\Other\\Viewer.exe C:\\Other\\${{MAINBINARYNAME}}.exe"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "jpg" "LocalSR image input"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 288 "Pre-legacy uninstall matched executable leaf inside foreign argument"
  ${{EndIf}}
  StrCpy $AssocPreUninstError "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" "AnotherApp"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT "localsr-run" "LocalSR run request"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 289 "Pre-legacy Default uninstall allowed ExecWait over foreign LocalSR run request"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg"

  ; Unquoted v0.1.3-v0.3.0 (`<dir>\\localsr-next.exe "%1"`) legacy cleanup + foreign preservation
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_backup" "Prior.Png"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" '$INSTDIR\\${{MAINBINARYNAME}}.exe $\\"%1$\\"'
  {rendered_install}
  !insertmacro assert_reg_eq ".png" "" "Prior.Png" 290
  !insertmacro assert_key_missing "LocalSR image input" 291
  {rendered_uninst}
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" 'C:\\OtherUnquoted\\${{MAINBINARYNAME}}.exe $\\"%1$\\"'
  {rendered_install}
  !insertmacro assert_reg_eq ".png" "" "LocalSR image input" 292
  WriteRegStr HKCU "${{MANUPRODUCTKEY}}" "LegacyAssocInstDir" "C:\\OtherUnquoted"
  {rendered_install}
  !insertmacro assert_reg_missing ".png" "" 293
  !insertmacro assert_key_missing "LocalSR image input" 294
  {rendered_uninst}

  ; Non-in-flight foreign `.__localsr_bak` trees (`Applications\\...` and `LocalSR run request`)
  ; must NOT be deleted during install recovery/preflight, AND post-crash third-party `.localsr-run`
  ; reassignment (`OldApp` -> `NewApp`) must save `NewApp` rather than rolling back to `OldApp`!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" "AnotherApp"
  {rendered_install}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 295 "Install did not fail closed on foreign Open-With .__localsr_bak"
  ${{EndIf}}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" "AnotherApp" 296
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\shell\\open\\command" "" "AnotherApp"
  {rendered_install}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 297 "Install did not fail closed on foreign LocalSR run request.__localsr_bak"
  ${{EndIf}}
  !insertmacro assert_reg_eq "LocalSR run request.__localsr_bak\\shell\\open\\command" "" "AnotherApp" 298
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "def_val" "OldApp"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "NewApp"
  {rendered_install}
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 299 "Install failed after post-crash third-party .localsr-run reassignment"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_backup" "NewApp" 300
  {rendered_uninst}
  !insertmacro assert_reg_eq ".localsr-run" "" "NewApp" 301
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; Foreign live `Applications\\localsr-next.exe` (with custom shell verbs) and foreign live
  ; `LocalSR run request` must be preserved across install + `/UPDATE` and restored intact on
  ; uninstall, AND an interrupted 2PC commit disposal on a foreign backed-up `LocalSR run request`
  ; (after `__localsr_bak_complete` was stripped) must roll forward cleanly on retry!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"D:\\ForeignOwner\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '"D:\\ForeignOwner\\editor.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '"D:\\ForeignOwner\\runner.exe" "%1"'
  {rendered_install}
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 302 "Install over foreign live Open-With / LocalSR run request failed"
  ${{EndIf}}
  ; Simulate `/UPDATE` (second install) and also an interrupted committed-backup disposal retry
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_tx_committed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\shell\\open\\command" "" '"D:\\ForeignOwner\\runner.exe" "%1"'
  {rendered_install}
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 303 "Retry after interrupted committed foreign-backup disposal failed"
  ${{EndIf}}
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 304 "Uninstall preflight failed with preserved foreign classes"
  ${{EndIf}}
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\ForeignOwner\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 305
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '$\\"D:\\ForeignOwner\\editor.exe$\\" $\\"%1$\\"' 306
  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 307
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\open\\command" "" '$\\"D:\\ForeignOwner\\runner.exe$\\" $\\"%1$\\"' 308
  !insertmacro assert_key_missing "LocalSR.__preserved" 309
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; Command-less foreign `Applications\\localsr-next.exe` (custom `shell\\edit\\command` +
  ; `FriendlyAppName`) AND crash-before-commit followed immediately by Uninstall must BOTH
  ; preserve/restore the foreign registration without data loss, AND post-crash third-party
  ; class creation must survive recovery!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe" "FriendlyAppName" "OtherVendor"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '"D:\\OtherVendor\\edit.exe" "%1"'
  !insertmacro seed_caller_registers
  {rendered_install}
  !insertmacro assert_caller_registers_preserved 310
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe" "FriendlyAppName" "OtherVendor" 311
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '$\\"D:\\OtherVendor\\edit.exe$\\" $\\"%1$\\"' 312
  !insertmacro assert_reg_missing "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" 313
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  ; Simulate crash mid-Phase-2 BEFORE `LOCALSR_PRESERVE_FOREIGN_BAK` / `__localsr_tx_committed`,
  ; followed directly by Uninstall (`rendered_uninst`) instead of retrying Install:
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '"D:\\PreCrashForeign\\app.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\shell\\open\\command" "" '"D:\\PreCrashForeign\\run.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "def_val" "LocalSR run request"
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 314 "Uninstall preflight failed on uncommitted crashed transaction"
  ${{EndIf}}
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\PreCrashForeign\\app.exe$\\" $\\"%1$\\"' 315
  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 316
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\open\\command" "" '$\\"D:\\PreCrashForeign\\run.exe$\\" $\\"%1$\\"' 317
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" 318
  !insertmacro assert_key_missing "LocalSR run request.__localsr_bak" 319
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; Post-crash third-party creation of `Applications\\localsr-next.exe` when `HAD_PREV == "0"`
  ; must be preserved during recovery and restored on subsequent uninstall!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"D:\\PostCrashThirdParty\\app.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "0"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  {rendered_install}
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 320 "Install failed after post-crash third-party Open-With registration"
  ${{EndIf}}
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\PostCrashThirdParty\\app.exe$\\" $\\"%1$\\"' 321
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; 1) Command-less foreign `Applications\\localsr-next.exe` AND command-less foreign
  ; `LocalSR run request` (`shell\\edit\\command` without `shell\\open\\command`) followed by a
  ; mid-Phase-2 crash BEFORE `LOCALSR_PRESERVE_FOREIGN_BAK` / `__localsr_tx_committed` and an
  ; immediate Uninstall must restore AND keep BOTH command-less foreign registrations intact!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_live_cleared" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "FriendlyAppName" "OtherVendor"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\edit\\command" "" '"D:\\OtherVendor\\edit.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_live_cleared" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "" "OtherVendor Run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\shell\\edit\\command" "" '"D:\\OtherVendor\\run.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "def_val" "LocalSR run request"
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe" "FriendlyAppName" "OtherVendor" 322
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '$\\"D:\\OtherVendor\\edit.exe$\\" $\\"%1$\\"' 323
  !insertmacro assert_reg_missing "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" 324
  !insertmacro assert_reg_eq ".localsr-run" "" "LocalSR run request" 325
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\edit\\command" "" '$\\"D:\\OtherVendor\\run.exe$\\" $\\"%1$\\"' 326
  !insertmacro assert_reg_missing "LocalSR run request\\shell\\open\\command" "" 327
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; 2) Mid-write partial LocalSR stub (`shell\\open = "Open with LocalSR"` with NO command) must NOT
  ; be mistaken for a post-crash third-party registration or preserved into `LocalSR.__preserved`,
  ; whereas command-less Vendor A -> crash (`__localsr_bak_live_cleared = "1"`) -> command-less
  ; Vendor B MUST preserve Vendor B!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe" "FriendlyAppName" "${{PRODUCTNAME}}"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open" "" "Open with ${{PRODUCTNAME}}"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_deleting_live" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_live_cleared" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\edit\\command" "" '"D:\\OriginalForeign\\edit.exe" "%1"'
  {rendered_install}
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '$\\"D:\\OriginalForeign\\edit.exe$\\" $\\"%1$\\"' 328
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '"D:\\VendorB\\edit.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_live_cleared" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\edit\\command" "" '"D:\\VendorA\\edit.exe" "%1"'
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '$\\"D:\\VendorB\\edit.exe$\\" $\\"%1$\\"' 329
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  ; 3) Independent Default backup ownership check on committed coordinator + failed 2PC recovery
  ; in Uninstall retaining `.__localsr_bak` instead of deleting it!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_tx_committed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\shell\\open\\command" "" "AnotherApp"
  {rendered_install}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 330 "Committed OpenWith coordinator overrode foreign non-in-flight Default .__localsr_bak"
  ${{EndIf}}
  !insertmacro assert_reg_eq "LocalSR run request.__localsr_bak\\shell\\open\\command" "" "AnotherApp" 331
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "1"
    !insertmacro fail 332 "Uninstall preflight allowed deleting foreign non-in-flight Default .__localsr_bak"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak"

  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_tx_committed" 99
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '"D:\\RetainedForeign\\app.exe" "%1"'
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "1"
    !insertmacro fail 333 "Uninstall preflight missed corrupt REG_DWORD __localsr_tx_committed"
  ${{EndIf}}
  {rendered_uninst}
  ${{If}} $AssocAnyCleanupError != "1"
    !insertmacro fail 334 "Uninstall did not report failed 2PC recovery"
  ${{EndIf}}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '$\\"D:\\RetainedForeign\\app.exe$\\" $\\"%1$\\"' 335
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak"

  ; 4) Two-hop relocation `C:\\DirA -> C:\\DirB -> $INSTDIR` with retained `LegacyAssocInstDir = C:\\DirA`
  ; and `MANUPRODUCTKEY "" = C:\\DirB` must recognize BOTH `C:\\DirA` and `C:\\DirB` as LocalSR-owned
  ; without preserving `C:\\DirB` into `LocalSR.__preserved`!
  WriteRegStr HKCU "${{MANUPRODUCTKEY}}" "" "C:\\DirB"
  WriteRegStr HKCU "${{MANUPRODUCTKEY}}" "LegacyAssocInstDir" "C:\\DirA"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "" "LocalSR image input"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg" "LocalSR image input_backup" "jpegfile"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" '"C:\\DirA\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"C:\\DirB\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '"C:\\DirB\\${{MAINBINARYNAME}}.exe" "%1"'
  {rendered_install}
  ${{If}} $AssocRegisterError != "0"
    !insertmacro fail 336 "Two-hop relocated install A -> B -> C failed"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".jpg" "" "jpegfile" 337
  !insertmacro assert_key_missing "LocalSR.__preserved" 338
  {rendered_uninst}
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe" 339
  !insertmacro assert_key_missing "LocalSR run request" 340
  !insertmacro assert_key_missing ".localsr-run" 341
  DeleteRegKey HKCU "${{MANUPRODUCTKEY}}"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.jpg"

  ; 5) Side-by-side old `$INSTDIR` uninstall while `C:\\DirB` owns live `Applications\\localsr-next.exe`,
  ; `LocalSR.__preserved`, AND an active in-flight `.__localsr_bak` must leave all three untouched!
  WriteRegStr HKCU "${{MANUPRODUCTKEY}}" "" "C:\\DirB"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"C:\\DirB\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe" "__localsr_preserved_owner_cmd" '"C:\\DirB\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"D:\\ForeignBeforeA\\app.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '"C:\\DirB\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"C:\\DirB\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 342
  !insertmacro assert_reg_eq "LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\ForeignBeforeA\\app.exe$\\" $\\"%1$\\"' 343
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"' 344
  DeleteRegKey HKCU "${{MANUPRODUCTKEY}}"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved"

  ; 6) Foreign `LocalSR run request` with `REG_EXPAND_SZ` `.localsr-run = "LocalSR run request"` and
  ; a stale empty or self-referencing `LocalSR run request_backup` must still restore `.localsr-run`
  ; (preserving `REG_EXPAND_SZ`) on uninstall!
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_backup" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '"D:\\ForeignRunner\\run.exe" "%1"'
  {rendered_install}
  {rendered_uninst}
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" ""
  ${{If}} $AssocReadState != "1"
  ${{OrIf}} $AssocReadVal != "LocalSR run request"
  ${{OrIf}} $AssocReadType != "2"
    !insertmacro fail 345 "Stale empty _backup dropped or flattened REG_EXPAND_SZ .localsr-run ($AssocReadState/$AssocReadVal/$AssocReadType)"
  ${{EndIf}}
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\open\\command" "" '$\\"D:\\ForeignRunner\\run.exe$\\" $\\"%1$\\"' 346
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"

  ; 7) Non-existent leaf path under an existing 8.3/long ancestor directory must expand both
  ; `$AssocResolvedLongDir` and `$AssocResolvedShortDir` via ancestor walking!
  Push "C:\\Users\\RUNNER~1\\AppData\\Local\\Temp\\NewSub\\LocalSR"
  Call LocalSRResolveDirAliases
  ${{If}} $AssocResolvedLongDir != "C:\\Users\\runneradmin\\AppData\\Local\\Temp\\NewSub\\LocalSR"
    !insertmacro fail 347 "Ancestor 8.3->long expansion failed ($AssocResolvedLongDir)"
  ${{EndIf}}
  Push "C:\\Users\\runneradmin\\NonExistentLeaf"
  Call LocalSRResolveDirAliases
  ${{If}} $AssocResolvedShortDir != "C:\\Users\\RUNNER~1\\NonExistentLeaf"
    !insertmacro fail 348 "Ancestor long->8.3 expansion failed ($AssocResolvedShortDir)"
  ${{EndIf}}

  ; 8) Owned `shell\\open\\command` combined with a foreign `shell\\edit\\command` must be preserved
  ; across uninstall (Astra #1), AND absent live key with `LocalSR.__preserved` owned by `C:\\DirB`
  ; must neither restore nor delete `C:\\DirB`'s preservation record when uninstalling `$INSTDIR`
  ; (Astra #3)!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '"D:\\ThirdPartyEditor\\edit.exe" "%1"'
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '$\\"D:\\ThirdPartyEditor\\edit.exe$\\" $\\"%1$\\"' 349
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe" "__localsr_preserved_owner_cmd" '"C:\\DirB\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"D:\\ForeignBeforeB\\app.exe" "%1"'
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 350 "Uninstall preflight blocked on DirB LocalSR.__preserved with absent live key"
  ${{EndIf}}
  {rendered_uninst}
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe" 351
  !insertmacro assert_reg_eq "LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\ForeignBeforeB\\app.exe$\\" $\\"%1$\\"' 352
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved"

  ; 9) Committed Open-With coordinator for `$INSTDIR` alongside an active in-flight Default backup
  ; belonging to `C:\\DirB` must NOT delete `C:\\DirB`'s Default backup on uninstall (Astra #2) and
  ; must fail closed on install!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_tx_committed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_target_cmd" '"C:\\DirB\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\shell\\open\\command" "" '"D:\\ForeignRun\\run.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "def_val" "Prior.Run"
  {rendered_install}
  ${{If}} $AssocRegisterError != "1"
    !insertmacro fail 353 "Install roll-forward deleted mismatched DirB Default backup"
  ${{EndIf}}
  !insertmacro assert_reg_eq "LocalSR run request.__localsr_bak\\shell\\open\\command" "" '$\\"D:\\ForeignRun\\run.exe$\\" $\\"%1$\\"' 354
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 355 "Uninstall preflight blocked on DirB in-flight Default backup"
  ${{EndIf}}
  {rendered_uninst}
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" 356
  !insertmacro assert_reg_eq "LocalSR run request.__localsr_bak\\__ext_wal" "def_val" "Prior.Run" 357
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak"

  ; 10) Uninstall preflight must inspect `.$R4` (`__localsr_preserved_ext`) rather than clobbered
  ; `.$R7` (`.0`/`.2`, Opus #1): refuse corrupt `.localsr-run` DWORD default, and ignore unrelated
  ; corrupt `Software\\Classes\\.0` DWORD default!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\LocalSR run request" "__localsr_preserved_owner_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\LocalSR run request" "__localsr_preserved_ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\LocalSR run request" "__localsr_preserved_ext" "localsr-run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\LocalSR run request\\shell\\open\\command" "" '"D:\\ForeignRun\\run.exe" "%1"'
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" 77
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "1"
    !insertmacro fail 358 "Uninstall preflight missed corrupt DWORD .localsr-run with __localsr_preserved_ext"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.0" "" 77
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 359 "Uninstall preflight read Software\\Classes\\.0 instead of .localsr-run"
  ${{EndIf}}
  {rendered_uninst}
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\open\\command" "" '$\\"D:\\ForeignRun\\run.exe$\\" $\\"%1$\\"' 360
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.0"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"

  ; 11) Uncommitted crashed write from `C:\\ForgottenDirA` recovered by `$INSTDIR` must roll back
  ; `.__localsr_bak` instead of misclassifying `C:\\ForgottenDirA`'s live stub as foreign (Neon #1),
  ; pre-DeleteRegKey crash followed by command-less ForeignApp2 must preserve ForeignApp2 (Neon #2),
  ; and failed uninstall cleanup must persist `$INSTDIR` to `PrevAssocInstDir` (Neon #4)!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"C:\\ForgottenDirA\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_deleting_live" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_live_cleared" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '"C:\\ForgottenDirA\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '"D:\\TruePreCrashForeign\\app.exe" "%1"'
  {rendered_install}
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\TruePreCrashForeign\\app.exe$\\" $\\"%1$\\"' 361
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '"D:\\ForeignApp2\\edit.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '"D:\\ForeignApp1\\app.exe" "%1"'
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '$\\"D:\\ForeignApp2\\edit.exe$\\" $\\"%1$\\"' 362
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png" "LocalSR image input_backup" 99
  {rendered_uninst}
  ${{If}} $AssocAnyCleanupError != "1"
    !insertmacro fail 363 "Corrupt .png _backup did not set AssocAnyCleanupError=1"
  ${{EndIf}}
  ReadRegStr $0 HKCU "${{MANUPRODUCTKEY}}" "PrevAssocInstDir"
  ${{If}} $0 != "$INSTDIR"
    !insertmacro fail 364 "Failed uninstall cleanup did not persist $INSTDIR to PrevAssocInstDir ($0)"
  ${{EndIf}}
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.png"
  DeleteRegKey HKCU "${{MANUPRODUCTKEY}}"

  ; 12) Interrupted `DeleteRegKey` (leaving only `NoOpenWith` / `shell\\view\\command` after `open`
  ; was deleted) AND interrupted `LocalSRRestoreRegTree` (`__localsr_restore_in_flight = "1"`) must
  ; BOTH restore the complete foreign backup on Open-With and Default without losing `open`!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe" "NoOpenWith" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\view\\command" "" '"D:\\Vendor\\view.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_deleting_live" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "NoOpenWith" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '"D:\\Vendor\\open.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\view\\command" "" '"D:\\Vendor\\view.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request\\shell\\view\\command" "" '"D:\\VendorRun\\view.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_deleting_live" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\shell\\open\\command" "" '"D:\\VendorRun\\open.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\shell\\view\\command" "" '"D:\\VendorRun\\view.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "key_existed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request.__localsr_bak\\__ext_wal" "def_val" "LocalSR run request"
  {rendered_install}
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\Vendor\\open.exe$\\" $\\"%1$\\"' 374
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\view\\command" "" '$\\"D:\\Vendor\\view.exe$\\" $\\"%1$\\"' 375
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\open\\command" "" '$\\"D:\\VendorRun\\open.exe$\\" $\\"%1$\\"' 376
  !insertmacro assert_reg_eq "LocalSR run request\\shell\\view\\command" "" '$\\"D:\\VendorRun\\view.exe$\\" $\\"%1$\\"' 377
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR run request"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"

  ; Interrupted `LocalSRRestoreRegTree` (`__localsr_restore_in_flight = "1"` on live alongside
  ; `__localsr_bak_live_cleared = "1"` on backup) AND interrupted `LocalSRRestorePreservedForeignClass`
  ; (`__localsr_restore_in_flight = "1"` on live alongside foreign `shell\\open\\command` without
  ; `shell\\edit\\command`) must BOTH retry full restoration without discarding the backup!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe" "__localsr_restore_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '"D:\\Vendor\\edit.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_live_cleared" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '"D:\\Vendor\\open.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\edit\\command" "" '"D:\\Vendor\\edit.exe" "%1"'
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\Vendor\\open.exe$\\" $\\"%1$\\"' 378
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '$\\"D:\\Vendor\\edit.exe$\\" $\\"%1$\\"' 379
  !insertmacro assert_reg_missing "Applications\\${{MAINBINARYNAME}}.exe" "__localsr_restore_in_flight" 380
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe" "__localsr_restore_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"D:\\PreservedVendor\\open.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe" "__localsr_preserved_owner_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe" "__localsr_preserved_ready" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"D:\\PreservedVendor\\open.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '"D:\\PreservedVendor\\edit.exe" "%1"'
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\PreservedVendor\\open.exe$\\" $\\"%1$\\"' 381
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\edit\\command" "" '$\\"D:\\PreservedVendor\\edit.exe$\\" $\\"%1$\\"' 382
  !insertmacro assert_reg_missing "Applications\\${{MAINBINARYNAME}}.exe" "__localsr_restore_in_flight" 383
  !insertmacro assert_key_missing "LocalSR.__preserved" 384
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  ; 13) Absent `__localsr_bak_target_cmd` on an uncommitted backup (`__localsr_bak_complete = "0"`)
  ; must still run `LocalSRIsClassForeign` and preserve a post-crash third-party registration
  ; (Carbon #2), AND an ownerless or unready `LocalSR.__preserved` subtree must fail closed without
  ; restoring garbage or deleting another install's incomplete subtree (Astra #3)!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"D:\\ThirdPartyAfterCrash\\app.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "0"
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\ThirdPartyAfterCrash\\app.exe$\\" $\\"%1$\\"' 385
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"C:\\DirB\\${{MAINBINARYNAME}}.exe" "%1"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '"D:\\IncompleteOwnerless\\app.exe" "%1"'
  {rendered_uninst}
  !insertmacro assert_reg_eq "LocalSR.__preserved\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\IncompleteOwnerless\\app.exe$\\" $\\"%1$\\"' 386
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"
  {rendered_uninst}
  ${{If}} $AssocAnyCleanupError != "1"
    !insertmacro fail 387 "Ownerless LocalSR.__preserved did not flag AssocAnyCleanupError=1 when live was absent"
  ${{EndIf}}
  !insertmacro assert_key_missing "Applications\\${{MAINBINARYNAME}}.exe" 388
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR.__preserved"
  DeleteRegKey HKCU "${{MANUPRODUCTKEY}}"

  ; 14) Crash immediately after `__localsr_tx_committed = "1"` (before `LocalSRPreserveForeignBak`
  ; ran) followed directly by Uninstall must preserve AND restore the foreign registration via
  ; `un.LocalSRPreserveForeignBak` -> `un.LocalSRRestorePreservedForeignClass`!
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_tx_committed" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_in_flight" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_complete" "1"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak" "__localsr_bak_target_cmd" '$\\"$INSTDIR\\${{MAINBINARYNAME}}.exe$\\" $\\"%1$\\"'
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe.__localsr_bak\\shell\\open\\command" "" '"D:\\CommittedUnpreserved\\app.exe" "%1"'
  {rendered_preflight_uninst}
  ${{If}} $AssocOwnedCleanupError != "0"
    !insertmacro fail 389 "Uninstall preflight failed on committed unpreserved transaction"
  ${{EndIf}}
  {rendered_uninst}
  !insertmacro assert_reg_eq "Applications\\${{MAINBINARYNAME}}.exe\\shell\\open\\command" "" '$\\"D:\\CommittedUnpreserved\\app.exe$\\" $\\"%1$\\"' 390
  !insertmacro assert_key_missing "LocalSR.__preserved" 391
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\Applications\\${{MAINBINARYNAME}}.exe"

  StrCpy $InstallMode "AllUsers"
  StrCpy $AssocPreUninstError "0"
  WriteRegDWORD HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input\\shell\\open\\command" "" 42
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp" "" ""
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "LocalSR run request_keep_empty" "2"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  ${{If}} $AssocPreUninstError != "1"
    !insertmacro fail 285 "Corrupt REG_DWORD legacy class command did not set AssocPreUninstError=1"
  ${{EndIf}}
  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "localsr-run" "LocalSR run request"
  !insertmacro LOCALSR_READ_REG_SZ "" "${{LOCALSR_CLASSES_ROOT}}\\.bmp" ""
  ${{If}} $AssocReadState != "1"
  ${{OrIf}} $AssocReadVal != ""
  ${{OrIf}} $AssocReadType != "2"
    !insertmacro fail 286 "AllUsers rollback deleted unmarked pre-existing HKLM empty .bmp default ($AssocReadState/$AssocReadType)"
  ${{EndIf}}
  !insertmacro assert_reg_eq ".localsr-run" "LocalSR run request_keep_empty" "2" 287
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\LocalSR image input"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.bmp"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  StrCpy $InstallMode "CurrentUser"

  ; Interrupted AllUsers legacy migration (`PRE` -> `APP_UNASSOCIATE` writing synthetic `"" = ""`,
  ; crashing before `POST`) on BOTH an originally absent `.localsr-run` key AND a backup-less
  ; LocalSR-owned `.localsr-run` key must NOT convert synthetic `"" = ""` into `_keep_empty`!
  StrCpy $InstallMode "AllUsers"
  StrCpy $AssocLegacyHas070Run "1"
  DeleteRegKey HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT "localsr-run" "LocalSR run request"
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "localsr-run" "LocalSR run request"
  {rendered_install}
  {rendered_preflight_uninst}
  {rendered_uninst}
  !insertmacro assert_key_missing ".localsr-run" 274

  WriteRegStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.localsr-run" "" "LocalSR run request"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT "localsr-run" "LocalSR run request"
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "localsr-run" "LocalSR run request"
  {rendered_install}
  {rendered_preflight_uninst}
  {rendered_uninst}
  !insertmacro assert_reg_missing ".localsr-run" "" 275
  !insertmacro assert_key_missing ".localsr-run" 276
  StrCpy $InstallMode "CurrentUser"

  ; Pre-existing completely empty third-party extension key (zero values, zero subkeys, zero
  ; LocalSR residue) must NOT be deleted across full interactive migration (`PRE` -> legacy
  ; `APP_UNASSOCIATE` writing `"" = ""` -> `CANCELLED` / `POST`), nor by `CLEAN_LEGACY_EXT`!
  System::Call 'advapi32::RegCreateKeyExW(p 0x80000001, w "${{LOCALSR_CLASSES_ROOT}}\\.bmp", i 0, p 0, i 0, i 0x2001f, p 0, *p .R8, p 0) i .R7'
  ${{If}} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R8)'
  ${{EndIf}}
  !insertmacro LOCALSR_CLEAN_LEGACY_EXT "bmp" "LocalSR image input"
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "bmp" "LocalSR image input"
  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  !insertmacro assert_reg_missing ".bmp" "" 217
  !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  !insertmacro SIMULATE_LEGACY_APP_UNASSOCIATE "bmp" "LocalSR image input"
  !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "bmp" "LocalSR image input"
  !insertmacro assert_reg_missing ".bmp" "" 218
  !insertmacro assert_reg_missing ".bmp" "LocalSR image input_keep_key" 219
  System::Call 'advapi32::RegOpenKeyExW(p 0x80000001, w "${{LOCALSR_CLASSES_ROOT}}\\.bmp", i 0, i 0x20019, *p .R8) i .R7'
  ${{If}} $R7 <> 0
    !insertmacro fail 203 "Cleanup deleted pre-existing empty third-party .bmp key (rc=$R7)"
  ${{EndIf}}
  System::Call 'advapi32::RegCloseKey(p R8)'
  ; Failed `_keep_empty` marker write in AllUsers scope must set AssocPreUninstError=1 AND
  ; preserve the pre-existing backup-less empty HKLM default across rollback and post cleanup!
  SetShellVarContext current
  StrCpy $InstallMode "AllUsers"
  WriteRegExpandStr HKCU "${{LOCALSR_CLASSES_ROOT}}\\.tif" "" ""
  StrCpy $AssocKeepEmptyWriteFailed "1"
  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "tif" "LocalSR image input"
  ClearErrors
  ReadRegStr $0 HKCU "${{LOCALSR_CLASSES_ROOT}}\\.tif" ""
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != ""
    !insertmacro fail 204 "Rollback after failed _keep_empty write deleted AllUsers empty .tif"
  ${{EndIf}}
  !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "tif" "LocalSR image input"
  ClearErrors
  ReadRegStr $0 HKCU "${{LOCALSR_CLASSES_ROOT}}\\.tif" ""
  ${{If}} ${{Errors}}
  ${{OrIf}} $0 != ""
    !insertmacro fail 205 "Post-cleanup after failed _keep_empty write deleted AllUsers empty .tif"
  ${{EndIf}}
  StrCpy $AssocKeepEmptyWriteFailed "0"
  Pop $0
  ${{If}} $0 != "stack-sentinel-ok"
    !insertmacro fail 165 "NSIS stack corrupted in sam_restore suite"
  ${{EndIf}}
  SetErrorLevel 0
SectionEnd
""",
            encoding="utf-8-sig",
        )
        ppo_sam = _run([makensis, "-WX", "-PPO", str(sam_and_restore_nsi)], cwd=work).stdout
        rc_sam = _emulate_preprocessed_probe(
            ppo_sam,
            initial_reg={
                f"{classes_root}\\.localsr-run": {"": (1, "LocalSR run request")},
                f"{classes_root}\\localsr run request\\defaulticon": {
                    "": (1, rf'"C:\LocalSR-Probe-Install\{main_binary}.exe",0')
                },
                f"{classes_root}\\localsr run request\\shell\\open\\command": {
                    "": (1, rf'"C:\LocalSR-Probe-Install\{main_binary}.exe" "%1"')
                },
                f"{classes_root}\\preservedbak": {
                    "saved": (1, "keep-me"),
                    "__localsr_bak_complete": (1, "1"),
                    "__localsr_bak_in_flight": (1, "1"),
                },
                f"{classes_root}\\lockeddestparent": {"": (1, "locked")},
            },
            readonly_keys={f"{classes_root}\\lockeddestparent"},
            nonotify_keys={f"{classes_root}\\localsr run request\\defaulticon"},
            nowrite_keys={f"{classes_root}\\localsr run request.__localsr_bak"},
        )
        if rc_sam != 0:
            raise RuntimeError(f"Emulated NSIS sam_restore probe failed with exit code {rc_sam}")

        if args.compile_only or os.name != "nt":
            ppo_main = _run([makensis, "-WX", "-PPO", str(probe_nsi)], cwd=work).stdout
            rc_main = _emulate_preprocessed_probe(ppo_main)
            if rc_main != 0:
                raise RuntimeError(f"Emulated NSIS main probe failed with exit code {rc_main}")

            acl_specs = [
                (
                    "acl_readonly_unowned",
                    {
                        f"{classes_root}\\.wmv": {
                            "": (1, "WMP11.AssocFile.WMV"),
                            "localsr video input_backup": (1, "WMP11.AssocFile.WMV"),
                        },
                        f"{classes_root}\\.avi": {
                            "": (1, ""),
                            "localsr video input_backup": (1, "avifile"),
                        },
                        f"{classes_root}\\.mov": {
                            "localsr video input_backup": (1, "movfile"),
                        },
                        f"{classes_root}\\.flv": {"": (1, "LockedForeign.FLV")},
                        f"{classes_root}\\.testrun": {
                            "": (1, "LocalSR run request"),
                            "localsr run request_backup": (1, "Prior.Run"),
                        },
                        f"{classes_root}\\.testowned": {
                            "": (1, "LocalSR image input"),
                            "localsr image input_backup": (4, 99),
                        },
                        f"{classes_root}\\.localsr-run": {"": (1, "Working.Run")},
                        f"{classes_root}\\localsr run request\\shell\\open\\command": {
                            "": (1, "Stale.Command")
                        },
                    },
                    {
                        f"{classes_root}\\.wmv",
                        f"{classes_root}\\.avi",
                        f"{classes_root}\\.mov",
                        f"{classes_root}\\.testrun",
                        f"{classes_root}\\.testowned",
                        f"{classes_root}\\localsr run request\\shell\\open\\command",
                    },
                    {f"{classes_root}\\.flv"},
                    set(),
                ),
                (
                    "acl_readonly_owned",
                    {
                        f"{classes_root}\\.avi": {
                            "": (1, "LocalSR video input"),
                            "localsr video input_backup": (1, "avifile"),
                        },
                        f"{classes_root}\\localsr video input": {
                            "": (1, "Video that can be enhanced by LocalSR Labs")
                        },
                        f"{classes_root}\\.jpg": {"": (1, "OtherViewer.JPEG")},
                        f"{classes_root}\\.webp": {
                            "": (1, "OtherViewer.WEBP"),
                            "localsr image input_backup": (1, "webpfile"),
                        },
                        f"{classes_root}\\.gif": {"": (1, "")},
                        f"{classes_root}\\.testrun": {
                            "": (1, "LocalSR run request"),
                            "localsr run request_backup": (1, "Prior.Run"),
                        },
                        f"{classes_root}\\guardlockedclass\\shell\\open\\command": {
                            "": (1, rf'"C:\LocalSR-Probe-Install\{main_binary}.exe" "%1"')
                        },
                    },
                    {
                        f"{classes_root}\\.avi",
                        f"{classes_root}\\.webp",
                        f"{classes_root}\\.gif",
                        f"{classes_root}\\.testrun",
                        f"{classes_root}\\guardlockedclass\\shell\\open\\command",
                    },
                    set(),
                    set(),
                ),
                (
                    "acl_readonly_openwith",
                    {
                        f"{classes_root}\\applications\\{main_binary}.exe\\shell\\open\\command": {
                            "": (1, rf'"C:\LocalSR-Probe-Install\{main_binary}.exe" "%1"')
                        },
                        f"{classes_root}\\applications\\{main_binary}.exe\\supportedtypes": {
                            ".png": (1, "")
                        },
                    },
                    set(),
                    set(),
                    {
                        f"{classes_root}\\applications\\{main_binary}.exe\\supportedtypes",
                    },
                ),
                (
                    "acl_noread",
                    {
                        f"{classes_root}\\.flv": {"": (1, "LocalSR video input")},
                        f"{classes_root}\\localsr video input": {
                            "": (1, "Video that can be enhanced by LocalSR Labs")
                        },
                    },
                    set(),
                    {f"{classes_root}\\.flv"},
                    set(),
                ),
            ]
            for mode_name, init_reg, ro_keys, nr_keys, nq_keys in acl_specs:
                extra_exe = work / f"probe-{mode_name}.exe"
                extra_nsi = work / f"probe-{mode_name}.nsi"
                extra_nsi.write_text(
                    build_probe_nsi(
                        source,
                        product_name,
                        main_binary,
                        associations,
                        str(extra_exe),
                        classes_root,
                        mode=mode_name,
                    ),
                    encoding="utf-8-sig",
                )
                _run([makensis, "-WX", str(extra_nsi)], cwd=work)
                ppo_extra = _run([makensis, "-WX", "-PPO", str(extra_nsi)], cwd=work).stdout
                rc_extra = _emulate_preprocessed_probe(
                    ppo_extra,
                    initial_reg=init_reg,
                    readonly_keys=ro_keys,
                    noread_keys=nr_keys,
                    noquery_keys=nq_keys,
                )
                if rc_extra != 0:
                    raise RuntimeError(
                        f"Emulated NSIS {mode_name} probe failed with exit code {rc_extra}"
                    )

            print(
                f"NSIS file-association probe compiled cleanly and passed 11 emulated suites "
                f"({probe_exe.stat().st_size} bytes)."
            )
            return 0

        try:
            proc = subprocess.run([str(probe_exe)], cwd=work, timeout=60)
            if proc.returncode != 0:
                print(
                    f"ERROR: NSIS file-association verification failed with exit code "
                    f"{proc.returncode}.",
                    file=sys.stderr,
                )
                return proc.returncode
            acl_rc = _run_windows_acl_probes(
                work,
                makensis,
                source,
                product_name,
                main_binary,
                associations,
                probe_root,
            )
            if acl_rc != 0:
                return acl_rc
        finally:
            subprocess.run(
                ["reg.exe", "delete", f"HKCU\\{probe_root}", "/f"],
                capture_output=True,
                check=False,
            )

    print("NSIS file-association verification passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
