Unicode true
ManifestDPIAware true
; Add in `dpiAwareness` `PerMonitorV2` to manifest for Windows 10 1607+ (note this should not affect lower versions since they should be able to ignore this and pick up `dpiAware` `true` set by `ManifestDPIAware true`)
; Currently undocumented on NSIS's website but is in the Docs folder of source tree, see
; https://github.com/kichik/nsis/blob/5fc0b87b819a9eec006df4967d08e522ddd651c9/Docs/src/attributes.but#L286-L300
; https://github.com/tauri-apps/tauri/pull/10106
ManifestDPIAwareness PerMonitorV2

!if ${NSIS_PTR_SIZE} != 4
  !error "LocalSR installer requires 32-bit x86 NSIS (NSIS_PTR_SIZE == 4)"
!endif

!if "{{compression}}" == "none"
  SetCompress off
!else
  ; Set the compression algorithm. We default to LZMA.
  SetCompressor /SOLID "{{compression}}"
!endif

; Keep above !include to stay ahead of any plugin command
; see https://github.com/tauri-apps/tauri/pull/15422#discussion_r3289239624
{{#if signed_plugins_path}}
!addplugindir "{{signed_plugins_path}}"
{{/if}}

!include MUI2.nsh
!include FileFunc.nsh
!include x64.nsh
!include WordFunc.nsh
!include nsDialogs.nsh
!include "utils.nsh"
!include "FileAssociation.nsh"
!include "Win\COM.nsh"
!include "Win\Propkey.nsh"
!include "Win\RestartManager.nsh"
!include "StrFunc.nsh"
${StrCase}
${StrLoc}

{{#if installer_hooks}}
!include "{{installer_hooks}}"
{{/if}}

!define WEBVIEW2APPGUID "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

!define MANUFACTURER "{{manufacturer}}"
!define PRODUCTNAME "{{product_name}}"
!define VERSION "{{version}}"
!define VERSIONWITHBUILD "{{version_with_build}}"
!define HOMEPAGE "{{homepage}}"
!define INSTALLMODE "{{install_mode}}"
!define LICENSE "{{license}}"
!define INSTALLERICON "{{installer_icon}}"
!define SIDEBARIMAGE "{{sidebar_image}}"
!define HEADERIMAGE "{{header_image}}"
!define UNINSTALLERICON "{{uninstaller_icon}}"
!define UNINSTALLERHEADERIMAGE "{{uninstaller_header_image}}"
!define MAINBINARYNAME "{{main_binary_name}}"
!define MAINBINARYSRCPATH "{{main_binary_path}}"
!define BUNDLEID "{{bundle_id}}"
!define COPYRIGHT "{{copyright}}"
!define OUTFILE "{{out_file}}"
!define ARCH "{{arch}}"
!define ADDITIONALPLUGINSPATH "{{additional_plugins_path}}"
!define ALLOWDOWNGRADES "{{allow_downgrades}}"
!define DISPLAYLANGUAGESELECTOR "{{display_language_selector}}"
!define INSTALLWEBVIEW2MODE "{{install_webview2_mode}}"
!define WEBVIEW2INSTALLERARGS "{{webview2_installer_args}}"
!define WEBVIEW2BOOTSTRAPPERPATH "{{webview2_bootstrapper_path}}"
!define WEBVIEW2INSTALLERPATH "{{webview2_installer_path}}"
!define MINIMUMWEBVIEW2VERSION "{{minimum_webview2_version}}"
!define UNINSTKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${PRODUCTNAME}"
!define MANUKEY "Software\${MANUFACTURER}"
!define MANUPRODUCTKEY "${MANUKEY}\${PRODUCTNAME}"
!define UNINSTALLERSIGNCOMMAND "{{uninstaller_sign_cmd}}"
!define ESTIMATEDSIZE "{{estimated_size}}"
!define STARTMENUFOLDER "{{start_menu_folder}}"

!define /ifndef BCM_SETSHIELD 0x160C

Var PassiveMode
Var UpdateMode
Var NoShortcutMode
Var WixMode
Var OldMainBinaryName
Var InstallMode
Var CustomInstallDir
Var ElevatedRelaunch
Var InstallerElevated
Var UninstallerElevated
Var ExplicitInstallMode
Var InstallModeRadioCurrentUser
Var InstallModeRadioAllUsers
Var UninstallCleanupFailed
Var ResolvedHklmUninstaller
Var UninstallRootHandle
Var UninstallSelfLocked
Var UninstallLaunchPostExitCleanup
Var AdminCheckDetail
Var LegacyAssocUninstaller
Var ReinstallRadio1Hwnd
Var ReinstallRadio2Hwnd
Var ReinstallSemverCmp

; BEGIN LOCALSR_FILE_ASSOCIATION_MACROS
!define /ifndef LOCALSR_CLASSES_ROOT "Software\Classes"
!define /ifndef MANUPRODUCTKEY "Software\${PRODUCTNAME}\${PRODUCTNAME}"
!define /ifndef LOCALSR_SHCNE_ASSOCCHANGED 0x08000000
; SHCNF_IDLIST (0x0000) | SHCNF_FLUSHNOWAIT (0x3000, which includes SHCNF_FLUSH 0x1000)
!define /ifndef LOCALSR_SHCNF_FLUSHNOWAIT 0x3000
!define /ifndef LOCALSR_UN_PREFIX "un."

Var AssocCleanupError
Var AssocAnyCleanupError
Var AssocOwnedCleanupError
Var AssocLastExtError
Var AssocPreUninstError
Var AssocRegisterError
Var AssocReadVal
Var AssocReadState
Var AssocReadType
Var AssocClassForeign
Var AssocUninstallMode
Var AssocOpenWithPrepared
Var AssocOpenWithFailed
Var AssocOpenWithBakState
Var AssocDeferOpenWithCommit
Var AssocPreflightTreeSam
Var AssocKeepEmptyWriteFailed
Var AssocKeepKeyWriteFailed
Var AssocKeepKeyPresent
Var AssocClearEmptyPresent
Var AssocExtTouched
Var AssocDefOrigState
Var AssocDefOrigVal
Var AssocDefOrigType
Var AssocBakOrigState
Var AssocBakOrigVal
Var AssocBakOrigType
Var AssocKeOrigState
Var AssocKeOrigVal
Var AssocKeOrigType
Var AssocKkOrigState
Var AssocKkOrigVal
Var AssocKkOrigType
Var AssocCeOrigState
Var AssocCeOrigVal
Var AssocCeOrigType
Var AssocOrigKeyExisted
Var AssocClassBakState
Var AssocKeepClassBakOnRestoreFail
Var AssocDefaultRollbackReady
Var AssocDefaultFreshUnreadyBak
Var AssocDefaultCommitBakError
Var AssocLongInstDir
Var AssocShortInstDir
Var AssocShortExeName
Var AssocPrevInstDir
Var AssocPrevLongInstDir
Var AssocPrevShortInstDir
Var AssocPrevShortExeName
Var AssocLegacyInstDir
Var AssocLegacyLongInstDir
Var AssocLegacyShortInstDir
Var AssocLegacyShortExeName
Var AssocResolvedRawDir
Var AssocResolvedLongDir
Var AssocResolvedShortDir
Var AssocResolvedShortExe
Var AssocCommandOwned
Var AssocRecoveryTargetCmd
Var AssocBakCleanupAction
Var AssocTxRecoveryError
Var AssocMutexHandle
Var AssocMutexDepth
Var AssocMutexFailed
Var AssocCurrentUserSid
Var AssocLegacyHas013Video
Var AssocLegacyHas016Image
Var AssocLegacyHas070Run
Var AssocUninstSavedLongDir
Var AssocUninstSavedShortDir
Var AssocUninstOwnsRegistry

; Resolve at NSIS compile time whether the installed pre-0.8.4 release's APP_UNASSOCIATE
; knew about `.${EXT}` (`"0"` = introduced in a newer release than the installed DisplayVersion;
; `"1"` or `""` = registered by that release or unknown DisplayVersion).
; Historical `desktop/src-tauri/tauri.conf.json` tag epochs:
; - 0.0.10-alpha: 8 image (png, jpg, jpeg, webp, bmp, tif, tiff, dng) + 6 video (mp4, mov, m4v, avi, mkv, webm)
; - 0.0.13-alpha: +15 video (mpg, mpeg, mpe, vob, ts, mts, m2ts, wmv, asf, flv, f4v, 3gp, 3g2, ogv, divx)
; - 0.1.6-beta:   +14 image/RAW (gif, avif, jp2, j2k, cr2, cr3, nef, nrw, arw, raf, orf, rw2, pef, srw)
; - 0.7.0-beta:   +1 run request (localsr-run)
!macro LOCALSR_LEGACY_UNINSTALLER_TOUCHES_EXT EXT OUT
  !if "${EXT}" == "localsr-run"
    StrCpy ${OUT} $AssocLegacyHas070Run
  !else if "${EXT}" == "gif"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "avif"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "jp2"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "j2k"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "cr2"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "cr3"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "nef"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "nrw"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "arw"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "raf"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "orf"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "rw2"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "pef"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "srw"
    StrCpy ${OUT} $AssocLegacyHas016Image
  !else if "${EXT}" == "mpg"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "mpeg"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "mpe"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "vob"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "ts"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "mts"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "m2ts"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "wmv"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "asf"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "flv"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "f4v"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "3gp"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "3g2"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "ogv"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else if "${EXT}" == "divx"
    StrCpy ${OUT} $AssocLegacyHas013Video
  !else
    StrCpy ${OUT} "1"
  !endif
!macroend

!macro LOCALSR_ACTIVE_ROOT_HKEY OUT
  !ifdef LOCALSR_FORCE_HKCU_ROOT
    StrCpy ${OUT} 0x80000001
  !else
    !if "${INSTALLMODE}" == "perMachine"
      StrCpy ${OUT} 0x80000002
    !else
      ${If} $InstallMode == "AllUsers"
        StrCpy ${OUT} 0x80000002
      ${Else}
        StrCpy ${OUT} 0x80000001
      ${EndIf}
    !endif
  !endif
!macroend

!macro LOCALSR_IS_ALLUSERS_SCOPE OUT
  !if "${INSTALLMODE}" == "perMachine"
    StrCpy ${OUT} "1"
  !else
    ${If} $InstallMode == "AllUsers"
      StrCpy ${OUT} "1"
    ${Else}
      StrCpy ${OUT} "0"
    ${EndIf}
  !endif
!macroend

; Set `$AssocPreUninstError = "1"` unless we are in AllUsers scope, `KEY_SET_VALUE` (0x0002)
; on `.${EXT}` returns `ERROR_ACCESS_DENIED` (5), AND (when `MAYBE_OWNED_CLASS` is non-empty,
; meaning `KEY_READ` on `.${EXT}` also failed so ownership could not be ruled out directly)
; `Software\Classes\${MAYBE_OWNED_CLASS}` is absent (`ERROR_FILE_NOT_FOUND` = 2) so legacy
; `APP_UNASSOCIATE` cannot delete a still-referenced LocalSR ProgID.
!macro LOCALSR_FLAG_PRE_UNINST_ERROR_UNLESS_ALLUSERS_READONLY EXT MAYBE_OWNED_CLASS
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.${EXT}"
  System::Call 'advapi32::RegOpenKeyExW(p R5, w R7, i 0, i 0x0002, *p .R6) i .R7'
  ${If} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R6)'
    StrCpy $AssocPreUninstError "1"
  ${Else}
    !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R4
    ${If} $R7 <> 5
    ${OrIf} $R4 != "1"
      StrCpy $AssocPreUninstError "1"
    ${Else}
      StrCpy $R7 "${MAYBE_OWNED_CLASS}"
      ${If} $R7 != ""
        StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\$R7"
        System::Call 'advapi32::RegOpenKeyExW(p R5, w R7, i 0, i 0x20019, *p .R6) i .R7'
        ${If} $R7 = 0
          System::Call 'advapi32::RegCloseKey(p R6)'
          StrCpy $AssocPreUninstError "1"
        ${ElseIf} $R7 <> 2
          StrCpy $AssocPreUninstError "1"
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
!macroend

; Read a string registry value into `$AssocReadVal` and `$AssocReadState`, distinguishing:
; - "0": key or value absent (ERROR_FILE_NOT_FOUND = 2)
; - "1": present, REG_SZ/REG_EXPAND_SZ, fits in NSIS_MAX_STRLEN without truncation
; - "2": genuine read error, wrong value type, or oversized data
; Returning via dedicated Vars (`$AssocReadVal`, `$AssocReadState`) rather than register
; parameters makes caller-register aliasing structurally impossible.
!macro DEFINE_LOCALSR_READ_REG_SZ_FN UN
Function ${UN}LocalSRReadRegSz
  Exch $R9 ; SUBKEY
  Exch
  Exch $R8 ; VALNAME
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $AssocReadVal ""
  StrCpy $AssocReadState "0"
  StrCpy $AssocReadType "0"
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R4
  System::Call 'advapi32::RegOpenKeyExW(p R4, w R9, i 0, i 0x20019, *p .R5) i .R6'
  ${If} $R6 = 2
    StrCpy $AssocReadState "0"
  ${ElseIf} $R6 <> 0
    StrCpy $AssocReadState "2"
  ${Else}
    StrCpy $R6 0
    StrCpy $R7 0
    System::Call 'advapi32::RegQueryValueExW(p R5, w R8, p 0, *i R7R7, p 0, *i R6R6) i .R4'
    System::Call 'advapi32::RegCloseKey(p R5)'
    ${If} $R4 = 2
      StrCpy $AssocReadState "0"
    ${ElseIf} $R4 <> 0
      StrCpy $AssocReadState "2"
    ${ElseIf} $R7 <> 1
    ${AndIf} $R7 <> 2
      StrCpy $AssocReadState "2"
    ${ElseIf} $R6 > 2046
      StrCpy $AssocReadState "2"
    ${Else}
      ClearErrors
      ReadRegStr $AssocReadVal SHCTX "$R9" "$R8"
      ${If} ${Errors}
        StrCpy $AssocReadVal ""
        StrCpy $AssocReadState "2"
      ${Else}
        StrCpy $AssocReadState "1"
        StrCpy $AssocReadType $R7
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R8
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_READ_REG_SZ_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_READ_REG_SZ_FN "un."
!endif

!macro LOCALSR_READ_REG_SZ UN SUBKEY VALNAME
  Push "${VALNAME}"
  Push "${SUBKEY}"
  Call ${UN}LocalSRReadRegSz
!macroend

!macro LOCALSR_WRITE_REG_TYPED SUBKEY VALNAME VAL TYPE
  ${If} ${TYPE} == "2"
    WriteRegExpandStr SHCTX "${SUBKEY}" "${VALNAME}" "${VAL}"
  ${Else}
    WriteRegStr SHCTX "${SUBKEY}" "${VALNAME}" "${VAL}"
  ${EndIf}
!macroend

; Check whether a `shell\open\command` string points to this installation's (or, during install,
; `LegacyAssocInstDir`'s) main executable across raw, long, and 8.3 short directory and executable
; leaf (`LOCALS~1.EXE`) aliases, accepting both quoted (`"C:\...\localsr-next.exe" "%1"`, v0.4.0+)
; and unquoted (`C:\...\localsr-next.exe "%1"`, v0.1.3–v0.3.0 Tauri 2.11.4) command forms.
!macro LOCALSR_CHECK_CMD_PAIR DIR_VAR EXE_VAR
  ${If} $AssocCommandOwned == "0"
  ${AndIf} "${DIR_VAR}" != ""
  ${AndIf} "${EXE_VAR}" != ""
    ${If} $R9 == "$\"${DIR_VAR}\${EXE_VAR}$\" $\"%1$\""
    ${OrIf} $R9 == "${DIR_VAR}\${EXE_VAR} $\"%1$\""
      StrCpy $AssocCommandOwned "1"
    ${EndIf}
  ${EndIf}
!macroend

!macro DEFINE_LOCALSR_CHECK_COMMAND_OWNED_FN UN
Function ${UN}LocalSRCheckCommandOwned
  Exch $R9 ; CMD_STR
  StrCpy $AssocCommandOwned "0"
  ${If} $AssocRecoveryTargetCmd != ""
  ${AndIf} $R9 == "$AssocRecoveryTargetCmd"
    StrCpy $AssocCommandOwned "1"
  ${EndIf}
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$INSTDIR" "${MAINBINARYNAME}.exe"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocLongInstDir" "${MAINBINARYNAME}.exe"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocShortInstDir" "${MAINBINARYNAME}.exe"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$INSTDIR" "$AssocShortExeName"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocLongInstDir" "$AssocShortExeName"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocShortInstDir" "$AssocShortExeName"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocPrevInstDir" "${MAINBINARYNAME}.exe"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocPrevLongInstDir" "${MAINBINARYNAME}.exe"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocPrevShortInstDir" "${MAINBINARYNAME}.exe"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocPrevInstDir" "$AssocPrevShortExeName"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocPrevLongInstDir" "$AssocPrevShortExeName"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocPrevShortInstDir" "$AssocPrevShortExeName"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocLegacyInstDir" "${MAINBINARYNAME}.exe"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocLegacyLongInstDir" "${MAINBINARYNAME}.exe"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocLegacyShortInstDir" "${MAINBINARYNAME}.exe"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocLegacyInstDir" "$AssocLegacyShortExeName"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocLegacyLongInstDir" "$AssocLegacyShortExeName"
  !insertmacro LOCALSR_CHECK_CMD_PAIR "$AssocLegacyShortInstDir" "$AssocLegacyShortExeName"
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_CHECK_COMMAND_OWNED_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_CHECK_COMMAND_OWNED_FN "un."
!endif

; Classify a class or `Applications\<exe>` subtree relative to `${LOCALSR_CLASSES_ROOT}`:
; - "0": absent, LocalSR-owned command, or command-less partial stub without foreign shell handlers
; - "1": foreign `shell\open\command`, `NoOpenWith`, foreign `shell\<verb>\command`, or COM verb
; - "2": read error, unexpected value type, or oversized path/value
!macro DEFINE_LOCALSR_IS_CLASS_FOREIGN_FN UN
Function ${UN}LocalSRIsClassForeign
  Exch $R9 ; FILECLASS
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push $R8
  StrCpy $AssocClassForeign "0"
  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_restore_in_flight"
  ${If} $AssocReadState == "2"
    StrCpy $AssocClassForeign "2"
  ${ElseIf} $AssocReadState == "1"
  ${AndIf} $AssocReadVal == "1"
    StrCpy $AssocClassForeign "0"
  ${Else}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9\shell\open\command" ""
    ${If} $AssocReadState == "2"
      StrCpy $AssocClassForeign "2"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal != ""
      StrCpy $R7 $AssocReadVal
      Push "$R7"
      Call ${UN}LocalSRCheckCommandOwned
      ${If} $AssocCommandOwned == "0"
        StrCpy $AssocClassForeign "1"
      ${EndIf}
    ${EndIf}
    ${If} $AssocClassForeign == "0"
      !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
      System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R9", i 0, i 0x20019, *p .R6) i .R7'
      ${If} $R7 = 0
        StrCpy $R8 "NoOpenWith"
        StrCpy $R3 0
        StrCpy $R7 0
        System::Call 'advapi32::RegQueryValueExW(p R6, w R8, p 0, *i R7R7, p 0, *i R3R3) i .R4'
        System::Call 'advapi32::RegCloseKey(p R6)'
        ${If} $R4 = 0
        ${OrIf} $R4 = 234
          StrCpy $AssocClassForeign "1"
        ${ElseIf} $R4 <> 2
          StrCpy $AssocClassForeign "2"
        ${EndIf}
        ${If} $AssocClassForeign == "0"
          System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R9\shell", i 0, i 0x20019, *p .R6) i .R7'
          ${If} $R7 = 0
            StrCpy $R4 0
            ${DoWhile} $AssocClassForeign == "0"
              System::Call 'advapi32::RegEnumKeyW(p R6, i R4, w .R8, i ${NSIS_MAX_STRLEN}) i .R7'
              ${If} $R7 = 259
                ${ExitDo}
              ${EndIf}
              ${If} $R7 <> 0
              ${OrIf} $R8 == ""
                StrCpy $AssocClassForeign "2"
                ${ExitDo}
              ${EndIf}
              StrLen $R3 "${LOCALSR_CLASSES_ROOT}\"
              StrLen $R7 "$R9"
              IntOp $R3 $R3 + $R7
              StrLen $R7 "$R8"
              IntOp $R3 $R3 + $R7
              IntOp $R3 $R3 + 18
              ${If} $R3 >= ${NSIS_MAX_STRLEN}
                StrCpy $AssocClassForeign "2"
                ${ExitDo}
              ${EndIf}
              !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9\shell\$R8\command" ""
              ${If} $AssocReadState == "2"
                StrCpy $AssocClassForeign "2"
                ${ExitDo}
              ${ElseIf} $AssocReadState == "1"
              ${AndIf} $AssocReadVal != ""
                StrCpy $R7 $AssocReadVal
                Push "$R7"
                Call ${UN}LocalSRCheckCommandOwned
                ${If} $AssocCommandOwned == "0"
                  StrCpy $AssocClassForeign "1"
                  ${ExitDo}
                ${EndIf}
              ${EndIf}
              ${If} $AssocClassForeign == "0"
                !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9\shell\$R8\command" "DelegateExecute"
                ${If} $AssocReadState == "2"
                  StrCpy $AssocClassForeign "2"
                  ${ExitDo}
                ${ElseIf} $AssocReadState == "1"
                ${AndIf} $AssocReadVal != ""
                  StrCpy $AssocClassForeign "1"
                  ${ExitDo}
                ${EndIf}
              ${EndIf}
              ${If} $AssocClassForeign == "0"
                !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9\shell\$R8\DropTarget" "CLSID"
                ${If} $AssocReadState == "2"
                  StrCpy $AssocClassForeign "2"
                  ${ExitDo}
                ${ElseIf} $AssocReadState == "1"
                ${AndIf} $AssocReadVal != ""
                  StrCpy $AssocClassForeign "1"
                  ${ExitDo}
                ${EndIf}
              ${EndIf}
              IntOp $R4 $R4 + 1
            ${Loop}
            System::Call 'advapi32::RegCloseKey(p R6)'
          ${ElseIf} $R7 <> 2
            StrCpy $AssocClassForeign "2"
          ${EndIf}
        ${EndIf}
      ${ElseIf} $R7 <> 2
        StrCpy $AssocClassForeign "2"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R8
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_IS_CLASS_FOREIGN_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_IS_CLASS_FOREIGN_FN "un."
!endif

; Serialize file-association preflight, recovery, registration, and cleanup across concurrent
; LocalSR installer/uninstaller processes operating on the same registry hive (Global\ HKLM lock
; for AllUsers; session Local\ SID-scoped lock for CurrentUser HKCU with explicit SDDL so both
; unelevated `Just me` users without `SeCreateGlobalPrivilege` and elevated tokens synchronize).
!macro DEFINE_LOCALSR_ASSOC_MUTEX_FNS UN
Function ${UN}LocalSRAcquireAssocMutex
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push $R8
  Push $R9
  StrCpy $AssocMutexFailed "0"
  ${If} $AssocMutexHandle != ""
  ${AndIf} $AssocMutexHandle != "0"
    IntOp $AssocMutexDepth $AssocMutexDepth + 1
  ${Else}
    StrCpy $AssocMutexHandle "0"
    StrCpy $AssocMutexDepth 0
    StrCpy $R5 0
    !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R4
    ${If} $R4 == "1"
      ; Explicit SDDL granting GENERIC_ALL to NT AUTHORITY\SYSTEM and BUILTIN\Administrators plus
      ; `CreateMutexW` (`MUTEX_ALL_ACCESS`) prevents ERROR_ACCESS_DENIED across SYSTEM and admins.
      StrCpy $R7 0
      System::Call 'advapi32::ConvertStringSecurityDescriptorToSecurityDescriptorW(w "D:(A;;GA;;;SY)(A;;GA;;;BA)", i 1, *p .R7, p 0) i .R8'
      ${If} $R8 <> 0
      ${AndIf} $R7 != 0
        System::Call '*(i 12, p R7, i 0) p .R9'
        ${If} $R9 != 0
          System::Call 'kernel32::CreateMutexW(p R9, i 0, w "Global\LocalSR_FileAssoc_HKLM") p .R5'
          System::Free $R9
        ${EndIf}
        System::Call 'kernel32::LocalFree(p R7)'
      ${EndIf}
    ${Else}
      ${If} $AssocCurrentUserSid == ""
        System::Call 'kernel32::GetCurrentProcess() p .R6'
        System::Call 'advapi32::OpenProcessToken(p R6, i 0x0008, *p .R7) i .R8'
        ${If} $R8 <> 0
        ${AndIf} $R7 != 0
          System::Alloc 84
          Pop $R9
          ${If} $R9 != 0
            System::Call 'advapi32::GetTokenInformation(p R7, i 1, p R9, i 84, *i .R8) i .R6'
            ${If} $R6 <> 0
            ${AndIf} $R8 >= 8
              System::Call '*$R9(p .R6)'
              ${If} $R6 != 0
                StrCpy $R8 0
                System::Call 'advapi32::ConvertSidToStringSidW(p R6, *p .R8) i .R6'
                ${If} $R6 <> 0
                ${AndIf} $R8 != 0
                  StrCpy $R6 ""
                  System::Call 'kernel32::lstrcpynW(w .R6, p R8, i ${NSIS_MAX_STRLEN}) p .R5'
                  System::Call 'kernel32::LocalFree(p R8)'
                  ${If} $R5 != 0
                  ${AndIf} $R6 != ""
                    StrCpy $AssocCurrentUserSid "$R6"
                  ${EndIf}
                  StrCpy $R5 0
                ${EndIf}
              ${EndIf}
            ${EndIf}
            System::Free $R9
          ${EndIf}
          System::Call 'kernel32::CloseHandle(p R7) i .R6'
        ${EndIf}
      ${EndIf}
      ${If} $AssocCurrentUserSid != ""
        StrCpy $R7 0
        System::Call 'advapi32::ConvertStringSecurityDescriptorToSecurityDescriptorW(w "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;$AssocCurrentUserSid)", i 1, *p .R7, p 0) i .R8'
        ${If} $R8 <> 0
        ${AndIf} $R7 != 0
          System::Call '*(i 12, p R7, i 0) p .R9'
          ${If} $R9 != 0
            System::Call 'kernel32::CreateMutexW(p R9, i 0, w "Local\LocalSR_FileAssoc_HKCU_$AssocCurrentUserSid") p .R5'
            System::Free $R9
          ${EndIf}
          System::Call 'kernel32::LocalFree(p R7)'
        ${EndIf}
      ${EndIf}
    ${EndIf}
    ${If} $R5 = 0
      StrCpy $AssocMutexFailed "1"
    ${Else}
      System::Call 'kernel32::WaitForSingleObject(p R5, i 120000) i .R6'
      ${If} $R6 = 0
      ${OrIf} $R6 = 128
        StrCpy $AssocMutexHandle $R5
        StrCpy $AssocMutexDepth 1
      ${Else}
        System::Call 'kernel32::CloseHandle(p R5) i .R6'
        StrCpy $AssocMutexFailed "1"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R9
  Pop $R8
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
FunctionEnd

Function ${UN}LocalSRReleaseAssocMutex
  Push $R5
  Push $R6
  ${If} $AssocMutexHandle != ""
  ${AndIf} $AssocMutexHandle != "0"
    IntOp $AssocMutexDepth $AssocMutexDepth - 1
    ${If} $AssocMutexDepth <= 0
      StrCpy $R5 $AssocMutexHandle
      StrCpy $AssocMutexHandle "0"
      StrCpy $AssocMutexDepth 0
      System::Call 'kernel32::ReleaseMutex(p R5) i .R6'
      System::Call 'kernel32::CloseHandle(p R5) i .R6'
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R6
  Pop $R5
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_ASSOC_MUTEX_FNS ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_ASSOC_MUTEX_FNS "un."
!endif

; Check whether an existing `.__localsr_bak` key without LocalSR transaction markers belongs to a
; foreign owner (`$AssocClassForeign = "1"` = foreign non-owned command, `"2"` = read error,
; `"0"` = absent, LocalSR transaction/disposing backup, or LocalSR-owned/empty command).
!macro DEFINE_LOCALSR_IS_NON_IN_FLIGHT_BAK_FOREIGN_FN UN
Function ${UN}LocalSRIsNonInFlightBakForeign
  Exch $R9 ; BAK_CLASS_SUBKEY (relative to LOCALSR_CLASSES_ROOT)
  StrCpy $AssocClassForeign "0"
  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_in_flight"
  ${If} $AssocReadState == "2"
    StrCpy $AssocClassForeign "2"
  ${ElseIf} $AssocReadState == "1"
  ${AndIf} $AssocReadVal == "1"
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_complete"
    ${If} $AssocReadState == "2"
      StrCpy $AssocClassForeign "2"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_target_cmd"
    ${If} $AssocReadState == "2"
      StrCpy $AssocClassForeign "2"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_live_cleared"
    ${If} $AssocReadState == "2"
      StrCpy $AssocClassForeign "2"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_deleting_live"
    ${If} $AssocReadState == "2"
      StrCpy $AssocClassForeign "2"
    ${EndIf}
  ${Else}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_tx_committed"
    ${If} $AssocReadState == "2"
      StrCpy $AssocClassForeign "2"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
    ${Else}
      Push "$R9"
      Call ${UN}LocalSRIsClassForeign
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_IS_NON_IN_FLIGHT_BAK_FOREIGN_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_IS_NON_IN_FLIGHT_BAK_FOREIGN_FN "un."
!endif

!macro DEFINE_LOCALSR_IS_BAK_OWNED_FOR_CLEANUP_FN UN
Function ${UN}LocalSRIsBakOwnedForCleanup
  Exch $R9 ; BAK_CLASS_SUBKEY (relative to LOCALSR_CLASSES_ROOT)
  Exch
  Exch $R8 ; LIVE_IS_FOREIGN ("0" = live owned/absent, "1" = live foreign, "2" = live error)
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $AssocBakCleanupAction "0"
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R9", i 0, i 0x20019, *p .R6) i .R7'
  ${If} $R7 = 2
    StrCpy $AssocBakCleanupAction "0"
  ${ElseIf} $R7 <> 0
    StrCpy $AssocBakCleanupAction "2"
  ${Else}
    System::Call 'advapi32::RegCloseKey(p R6)'
    StrCpy $R4 "0"
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_in_flight"
    ${If} $AssocReadState == "2"
      StrCpy $AssocBakCleanupAction "2"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      StrCpy $R4 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_complete"
    ${If} $AssocReadState == "2"
      StrCpy $AssocBakCleanupAction "2"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_tx_committed"
    ${If} $AssocReadState == "2"
      StrCpy $AssocBakCleanupAction "2"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      StrCpy $R4 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_live_cleared"
    ${If} $AssocReadState == "2"
      StrCpy $AssocBakCleanupAction "2"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_deleting_live"
    ${If} $AssocReadState == "2"
      StrCpy $AssocBakCleanupAction "2"
    ${EndIf}
    ${If} $AssocBakCleanupAction == "0"
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9" "__localsr_bak_target_cmd"
      ${If} $AssocReadState == "2"
        StrCpy $AssocBakCleanupAction "2"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal != ""
        StrCpy $R7 $AssocReadVal
        Push "$R7"
        Call ${UN}LocalSRCheckCommandOwned
        ${If} $AssocCommandOwned == "1"
          StrCpy $AssocBakCleanupAction "1"
        ${EndIf}
      ${Else}
        ${If} $R4 == "1"
        ${AndIf} $R8 == "0"
          StrCpy $AssocBakCleanupAction "1"
        ${Else}
          Push "$R9"
          Call ${UN}LocalSRIsClassForeign
          ${If} $AssocClassForeign == "2"
            StrCpy $AssocBakCleanupAction "2"
          ${ElseIf} $AssocClassForeign == "0"
            !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9\shell\open\command" ""
            ${If} $AssocReadState == "2"
              StrCpy $AssocBakCleanupAction "2"
            ${ElseIf} $AssocReadState == "1"
            ${AndIf} $AssocReadVal != ""
              StrCpy $AssocBakCleanupAction "1"
            ${ElseIf} $R8 == "0"
              StrCpy $AssocBakCleanupAction "1"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R8
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_IS_BAK_OWNED_FOR_CLEANUP_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_IS_BAK_OWNED_FOR_CLEANUP_FN "un."
!endif

; Preserve a replaced foreign/custom live registration (`Applications\${MAINBINARYNAME}.exe` or
; `LocalSR run request`) under WOW64-shared `${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\<subkey>`
; after `__localsr_tx_committed` is written and before disposing `.__localsr_bak` so uninstall
; restores the foreign registration (including custom shell verbs).
!macro DEFINE_LOCALSR_PRESERVE_FOREIGN_BAK_FN UN
Function ${UN}LocalSRPreserveForeignBak
  Exch $R6 ; ALLOW_SKIP_UNOWNED ("0" = strict install commit, "1" = uninstall skip other install's backup)
  Exch
  Exch $R7 ; EXT_NAME ("" for Open-With, EXT for Default/Owner)
  Exch 2
  Exch $R9 ; EXT_PROGID ("" for Open-With, FILECLASS for Default/Owner)
  Exch 3
  Exch $R8 ; SUBKEY (relative to LOCALSR_CLASSES_ROOT and LocalSR.__preserved)
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  StrCpy $R2 "0"
  StrCpy $R0 ""
  StrCpy $R3 "1"
  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_complete"
  ${If} $AssocReadState == "2"
    StrCpy $R2 "1"
  ${ElseIf} $AssocReadState == "1"
  ${AndIf} $AssocReadVal == "1"
    Push "$R8.__localsr_bak"
    Call ${UN}LocalSRIsNonInFlightBakForeign
    ${If} $AssocClassForeign != "0"
      StrCpy $R2 "1"
      StrCpy $R3 "0"
    ${EndIf}
    ${If} $R2 == "0"
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_target_cmd"
      ${If} $AssocReadState == "2"
        StrCpy $R2 "1"
        StrCpy $R3 "0"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal != ""
        StrCpy $R0 $AssocReadVal
        ${If} "$R8" != "Applications\${MAINBINARYNAME}.exe"
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_tx_committed"
          ${If} $AssocReadState == "2"
            StrCpy $R2 "1"
            StrCpy $R3 "0"
          ${ElseIf} $AssocReadState == "1"
          ${AndIf} $AssocReadVal == "1"
            !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd"
            ${If} $AssocReadState == "2"
              StrCpy $R2 "1"
              StrCpy $R3 "0"
            ${ElseIf} $AssocReadState == "1"
            ${AndIf} $AssocReadVal != ""
            ${AndIf} $AssocReadVal != "$R0"
              ${If} $R6 == "0"
                StrCpy $R2 "1"
              ${EndIf}
              StrCpy $R3 "0"
            ${EndIf}
          ${EndIf}
        ${EndIf}
        ${If} $R6 == "1"
        ${AndIf} $R3 == "1"
          Push "$R0"
          Call ${UN}LocalSRCheckCommandOwned
          ${If} $AssocCommandOwned == "0"
            StrCpy $R3 "0"
          ${EndIf}
        ${EndIf}
      ${Else}
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd"
        ${If} $AssocReadState == "2"
          StrCpy $R2 "1"
          StrCpy $R3 "0"
        ${ElseIf} $AssocReadState == "1"
        ${AndIf} $AssocReadVal != ""
          StrCpy $R0 $AssocReadVal
          ${If} $R6 == "1"
            Push "$R0"
            Call ${UN}LocalSRCheckCommandOwned
            ${If} $AssocCommandOwned == "0"
              StrCpy $R3 "0"
            ${EndIf}
          ${EndIf}
        ${Else}
          ${If} $AssocLongInstDir != ""
            StrCpy $R0 "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\" $\"%1$\""
          ${Else}
            StrCpy $R0 "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
    ${If} $R2 == "0"
    ${AndIf} $R3 == "1"
      Push "$R8.__localsr_bak"
      Call ${UN}LocalSRIsClassForeign
      ${If} $AssocClassForeign == "2"
        StrCpy $R2 "1"
      ${ElseIf} $AssocClassForeign == "0"
        ; When upgrading or relocating an owned LocalSR registration while `LocalSR.__preserved\$R8`
        ; already holds a ready foreign backup, transfer `__localsr_preserved_owner_cmd` to the
        ; committed install directory so uninstalling the superseded folder does not discard it.
        !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
        System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8", i 0, i 0x20019, *p .R6) i .R4'
        ${If} $R4 = 0
          System::Call 'advapi32::RegCloseKey(p R6)'
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ready"
          ${If} $AssocReadState == "2"
            StrCpy $R2 "1"
          ${ElseIf} $AssocReadState == "1"
          ${AndIf} $AssocReadVal == "1"
            !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_owner_cmd"
            ${If} $AssocReadState == "2"
              StrCpy $R2 "1"
            ${ElseIf} $AssocReadState == "1"
            ${AndIf} $AssocReadVal != ""
              ClearErrors
              WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_owner_cmd" "$R0"
              ${If} ${Errors}
                StrCpy $R2 "1"
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${ElseIf} $R4 <> 2
          StrCpy $R2 "1"
        ${EndIf}
      ${ElseIf} $AssocClassForeign == "1"
        StrCpy $R4 ""
        StrCpy $R1 "1"
        ${If} $R9 != ""
        ${AndIf} $R7 != ""
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "def_val"
          ${If} $AssocReadState == "2"
            StrCpy $R2 "1"
          ${ElseIf} $AssocReadState == "1"
          ${AndIf} $AssocReadVal == "$R9"
            StrCpy $R1 $AssocReadType
            !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "bak_val"
            ${If} $AssocReadState == "2"
              StrCpy $R2 "1"
            ${ElseIf} $AssocReadState == "0"
            ${OrIf} $AssocReadVal == ""
            ${OrIf} $AssocReadVal == "$R9"
              StrCpy $R4 "$R7"
            ${EndIf}
          ${EndIf}
        ${EndIf}
        ${If} $R2 == "0"
          !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
          System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
          ${If} $R7 <> 0
            StrCpy $R2 "1"
          ${Else}
            ClearErrors
            DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8"
            System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8", i 0, i 0x20019, *p .R3) i .R7'
            ${If} $R7 = 0
              System::Call 'advapi32::RegCloseKey(p R3)'
              System::Call 'advapi32::RegCloseKey(p R6)'
              StrCpy $R2 "1"
            ${ElseIf} $R7 <> 2
              System::Call 'advapi32::RegCloseKey(p R6)'
              StrCpy $R2 "1"
            ${Else}
              System::Call 'advapi32::RegCreateKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8", i 0, p 0, i 0, i 0x2001f, p 0, *p .R3, p 0) i .R7'
              ${If} $R7 <> 0
                System::Call 'advapi32::RegCloseKey(p R6)'
                StrCpy $R2 "1"
              ${Else}
                ClearErrors
                WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_owner_cmd" "$R0"
                ${If} ${Errors}
                  System::Call 'advapi32::RegCloseKey(p R3)'
                  System::Call 'advapi32::RegCloseKey(p R6)'
                  ClearErrors
                  DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8"
                  ClearErrors
                  StrCpy $R2 "1"
                ${Else}
                  System::Call 'shlwapi::SHCopyKeyW(p R6, p 0, p R3, i 0) i .R7'
                  System::Call 'advapi32::RegCloseKey(p R3)'
                  System::Call 'advapi32::RegCloseKey(p R6)'
                  ${If} $R7 <> 0
                    ClearErrors
                    DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8"
                    ClearErrors
                    StrCpy $R2 "1"
                  ${Else}
                    ClearErrors
                    DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8\__ext_wal"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_tx_committed"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_bak_target_cmd"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_bak_in_flight"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_bak_complete"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_bak_live_cleared"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_bak_deleting_live"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_restore_in_flight"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ready"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext"
                    ClearErrors
                    DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext_type"
                    ClearErrors
                    WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_owner_cmd" "$R0"
                    ${If} $R4 != ""
                      WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext" "$R4"
                      WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext_type" "$R1"
                    ${EndIf}
                    WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ready" "1"
                    ${If} ${Errors}
                      ClearErrors
                      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ready"
                      ClearErrors
                      DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8"
                      ClearErrors
                      StrCpy $R2 "1"
                    ${EndIf}
                  ${EndIf}
                ${EndIf}
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $R2 != "0"
    StrCpy $AssocRegisterError "1"
  ${EndIf}
  ClearErrors
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $R8
  Pop $R6
  Pop $R7
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_PRESERVE_FOREIGN_BAK_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_PRESERVE_FOREIGN_BAK_FN "un."
!endif

!macro LOCALSR_PRESERVE_FOREIGN_BAK SUBKEY EXT_PROGID EXT_NAME
  Push "${SUBKEY}"
  Push "${EXT_PROGID}"
  Push "${EXT_NAME}"
  Push "0"
  Call LocalSRPreserveForeignBak
!macroend

!macro LOCALSR_UN_PRESERVE_FOREIGN_BAK SUBKEY EXT_PROGID EXT_NAME
  Push "${SUBKEY}"
  Push "${EXT_PROGID}"
  Push "${EXT_NAME}"
  Push "1"
  Call ${LOCALSR_UN_PREFIX}LocalSRPreserveForeignBak
!macroend

!macro DEFINE_LOCALSR_RESTORE_PRESERVED_FOREIGN_CLASS_FN UN
Function ${UN}LocalSRRestorePreservedForeignClass
  Exch $R9 ; LIVE_WAS_OWNED ("1" = restore to Software\Classes, "0" = live already foreign, discard if owned)
  Exch
  Exch $R8 ; SUBKEY (relative to LOCALSR_CLASSES_ROOT and LocalSR.__preserved)
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8", i 0, i 0x20019, *p .R6) i .R7'
  ${If} $R7 = 0
    StrCpy $R1 "0"
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_owner_cmd"
    ${If} $AssocReadState == "2"
      System::Call 'advapi32::RegCloseKey(p R6)'
      StrCpy $AssocAnyCleanupError "1"
    ${ElseIf} $AssocReadState != "1"
    ${OrIf} $AssocReadVal == ""
      System::Call 'advapi32::RegCloseKey(p R6)'
      ${If} $R9 == "1"
        StrCpy $AssocAnyCleanupError "1"
      ${EndIf}
    ${Else}
      Push "$AssocReadVal"
      Call ${UN}LocalSRCheckCommandOwned
      ${If} $AssocCommandOwned == "0"
        System::Call 'advapi32::RegCloseKey(p R6)'
      ${Else}
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ready"
        ${If} $AssocReadState != "1"
        ${OrIf} $AssocReadVal != "1"
          System::Call 'advapi32::RegCloseKey(p R6)'
          StrCpy $AssocAnyCleanupError "1"
        ${Else}
          StrCpy $R1 "1"
        ${EndIf}
      ${EndIf}
    ${EndIf}
    ${If} $R1 == "1"
      ${If} $R9 == "0"
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8\shell\open\command" ""
        ${If} $AssocReadState == "2"
          System::Call 'advapi32::RegCloseKey(p R6)'
          StrCpy $AssocAnyCleanupError "1"
          StrCpy $R1 "0"
        ${ElseIf} $AssocReadState == "1"
        ${AndIf} $AssocReadVal != ""
          Push "$AssocReadVal"
          Call ${UN}LocalSRCheckCommandOwned
          ${If} $AssocCommandOwned == "1"
            ClearErrors
            WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_restore_in_flight" "1"
            ${If} ${Errors}
              System::Call 'advapi32::RegCloseKey(p R6)'
              StrCpy $AssocAnyCleanupError "1"
              StrCpy $R1 "0"
            ${Else}
              ClearErrors
              DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R8\shell\open"
              DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\$R8\shell"
              DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R8\SupportedTypes"
              DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R8\DefaultIcon"
              DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "FriendlyAppName"
              DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" ""
              ClearErrors
              System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R8\shell\open\command", i 0, i 0x20019, *p .R3) i .R7'
              ${If} $R7 = 0
                System::Call 'advapi32::RegCloseKey(p R3)'
                System::Call 'advapi32::RegCloseKey(p R6)'
                StrCpy $AssocAnyCleanupError "1"
                StrCpy $R1 "0"
              ${ElseIf} $R7 <> 2
                System::Call 'advapi32::RegCloseKey(p R6)'
                StrCpy $AssocAnyCleanupError "1"
                StrCpy $R1 "0"
              ${Else}
                StrCpy $R9 "1"
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
    ${If} $R1 == "1"
      ${If} $R9 == "1"
        StrCpy $R2 "1"
        StrCpy $R4 ""
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext"
        ${If} $AssocReadState == "2"
          StrCpy $R1 "0"
        ${ElseIf} $AssocReadState == "1"
          StrCpy $R4 $AssocReadVal
        ${EndIf}
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext_type"
        ${If} $AssocReadState == "2"
          StrCpy $R1 "0"
        ${ElseIf} $AssocReadState == "1"
        ${AndIf} $AssocReadVal == "2"
          StrCpy $R2 "2"
        ${EndIf}
        ${If} $R1 != "1"
          System::Call 'advapi32::RegCloseKey(p R6)'
          StrCpy $AssocAnyCleanupError "1"
        ${Else}
          System::Call 'advapi32::RegCreateKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R8", i 0, p 0, i 0, i 0x2001f, p 0, *p .R3, p 0) i .R7'
          ${If} $R7 <> 0
            System::Call 'advapi32::RegCloseKey(p R6)'
            StrCpy $AssocAnyCleanupError "1"
          ${Else}
            ClearErrors
            WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_restore_in_flight" "1"
            ${If} ${Errors}
              System::Call 'advapi32::RegCloseKey(p R3)'
              System::Call 'advapi32::RegCloseKey(p R6)'
              StrCpy $AssocAnyCleanupError "1"
            ${Else}
              System::Call 'shlwapi::SHCopyKeyW(p R6, p 0, p R3, i 0) i .R7'
              System::Call 'advapi32::RegCloseKey(p R3)'
              System::Call 'advapi32::RegCloseKey(p R6)'
              ${If} $R7 <> 0
                StrCpy $AssocAnyCleanupError "1"
              ${Else}
                ClearErrors
                DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_preserved_ext"
                ClearErrors
                DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_preserved_ext_type"
                ClearErrors
                DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_preserved_owner_cmd"
                ClearErrors
                DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_preserved_ready"
                ClearErrors
                DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_bak_live_cleared"
                ClearErrors
                DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_bak_deleting_live"
                ClearErrors
                ${If} $R4 != ""
                  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R4" ""
                  ${If} $AssocReadState == "2"
                    StrCpy $R1 "0"
                    StrCpy $AssocAnyCleanupError "1"
                  ${ElseIf} $AssocReadState == "0"
                  ${OrIf} $AssocReadVal == ""
                    ClearErrors
                    !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\.$R4" "" "$R8" $R2
                    ${If} ${Errors}
                      StrCpy $R1 "0"
                      StrCpy $AssocAnyCleanupError "1"
                    ${EndIf}
                  ${EndIf}
                ${EndIf}
                ${If} $R1 == "1"
                  ClearErrors
                  DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_restore_in_flight"
                  ClearErrors
                  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8" "__localsr_restore_in_flight"
                  ${If} $AssocReadState != "0"
                    StrCpy $AssocAnyCleanupError "1"
                  ${Else}
                    ClearErrors
                    DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8"
                    System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8", i 0, i 0x20019, *p .R3) i .R7'
                    ${If} $R7 = 0
                      System::Call 'advapi32::RegCloseKey(p R3)'
                      StrCpy $AssocAnyCleanupError "1"
                    ${ElseIf} $R7 <> 2
                      StrCpy $AssocAnyCleanupError "1"
                    ${EndIf}
                    ClearErrors
                    DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications"
                    DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved"
                    ClearErrors
                  ${EndIf}
                ${EndIf}
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${Else}
        System::Call 'advapi32::RegCloseKey(p R6)'
        ClearErrors
        DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8"
        System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8", i 0, i 0x20019, *p .R3) i .R7'
        ${If} $R7 = 0
          System::Call 'advapi32::RegCloseKey(p R3)'
          StrCpy $AssocAnyCleanupError "1"
        ${ElseIf} $R7 <> 2
          StrCpy $AssocAnyCleanupError "1"
        ${EndIf}
        ClearErrors
        DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications"
        DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved"
        ClearErrors
      ${EndIf}
    ${EndIf}
  ${ElseIf} $R7 <> 2
    StrCpy $AssocAnyCleanupError "1"
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R8
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_RESTORE_PRESERVED_FOREIGN_CLASS_FN "${LOCALSR_UN_PREFIX}"

!macro LOCALSR_STRIP_TRAILING_BACKSLASH VAR LEN_REG TMP_REG
  ${Do}
    StrLen ${LEN_REG} ${VAR}
    ${If} ${LEN_REG} <= 3
      ${ExitDo}
    ${EndIf}
    StrCpy ${TMP_REG} ${VAR} 1 -1
    ${If} ${TMP_REG} != "\"
      ${ExitDo}
    ${EndIf}
    IntOp ${LEN_REG} ${LEN_REG} - 1
    StrCpy ${VAR} ${VAR} ${LEN_REG}
  ${Loop}
!macroend

!macro LOCALSR_RESOLVE_SHORT_EXE_LEAF DIR_PATH OUT_VAR
  StrCpy ${OUT_VAR} "LOCALS~1.EXE"
  System::Call 'kernel32::GetShortPathNameW(w "${DIR_PATH}\${MAINBINARYNAME}.exe", w .R8, i ${NSIS_MAX_STRLEN}) i .R9'
  ${If} $R9 > 0
  ${AndIf} $R9 < ${NSIS_MAX_STRLEN}
    ${Do}
      IntOp $R9 $R9 - 1
      ${If} $R9 < 0
        ${ExitDo}
      ${EndIf}
      StrCpy $R6 $R8 1 $R9
      ${If} $R6 == "\"
        IntOp $R9 $R9 + 1
        StrCpy $R6 $R8 "" $R9
        ${If} $R6 != ""
        ${AndIf} $R6 != "${MAINBINARYNAME}.exe"
          StrCpy ${OUT_VAR} $R6
        ${EndIf}
        ${ExitDo}
      ${EndIf}
    ${Loop}
  ${EndIf}
!macroend

!macro LOCALSR_LOAD_PREV_INSTDIR
  Push $R9
  ${If} $AssocLegacyInstDir == ""
    ClearErrors
    ReadRegStr $AssocLegacyInstDir SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
  ${EndIf}
  ${If} $AssocPrevInstDir == ""
    ClearErrors
    ReadRegStr $R9 SHCTX "${MANUPRODUCTKEY}" ""
    ${If} $R9 != ""
    ${AndIf} $R9 != "$INSTDIR"
      StrCpy $AssocPrevInstDir $R9
    ${Else}
      ClearErrors
      ReadRegStr $AssocPrevInstDir SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir"
    ${EndIf}
    ${If} $AssocPrevInstDir == ""
    ${AndIf} $AssocLegacyInstDir != ""
      StrCpy $AssocPrevInstDir $AssocLegacyInstDir
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R9
!macroend

!macro LOCALSR_UN_LOAD_PREV_INSTDIR
  ${If} $AssocLegacyInstDir == ""
    ClearErrors
    ReadRegStr $AssocLegacyInstDir SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
  ${EndIf}
  ${If} $AssocPrevInstDir == ""
    ClearErrors
    ReadRegStr $AssocPrevInstDir SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir"
    ${If} $AssocPrevInstDir == ""
    ${AndIf} $AssocLegacyInstDir != ""
      StrCpy $AssocPrevInstDir $AssocLegacyInstDir
    ${EndIf}
  ${EndIf}
  ClearErrors
!macroend

!macro DEFINE_LOCALSR_RESOLVE_DIR_ALIASES_FN UN
Function ${UN}LocalSRResolveDirAliases
  Exch $R7 ; RAW_DIR
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R8
  Push $R9
  StrCpy $AssocResolvedRawDir ""
  StrCpy $AssocResolvedLongDir ""
  StrCpy $AssocResolvedShortDir ""
  StrCpy $AssocResolvedShortExe "LOCALS~1.EXE"
  ${If} $R7 != ""
    System::Call 'kernel32::GetFullPathNameW(w R7, i ${NSIS_MAX_STRLEN}, w .R8, p 0) i .R9'
    ${If} $R9 > 0
    ${AndIf} $R9 < ${NSIS_MAX_STRLEN}
      StrCpy $R7 $R8
    ${EndIf}
    !insertmacro LOCALSR_STRIP_TRAILING_BACKSLASH $R7 $R9 $R6
    StrCpy $AssocResolvedRawDir $R7
    StrCpy $AssocResolvedLongDir $R7
    StrCpy $AssocResolvedShortDir $R7
    System::Call 'kernel32::GetLongPathNameW(w R7, w .R8, i ${NSIS_MAX_STRLEN}) i .R9'
    ${If} $R9 > 0
    ${AndIf} $R9 < ${NSIS_MAX_STRLEN}
      StrCpy $AssocResolvedLongDir $R8
      !insertmacro LOCALSR_STRIP_TRAILING_BACKSLASH $AssocResolvedLongDir $R9 $R6
    ${Else}
      StrLen $R4 $R7
      ${Do}
        IntOp $R4 $R4 - 1
        ${If} $R4 <= 2
          ${ExitDo}
        ${EndIf}
        StrCpy $R6 $R7 1 $R4
        ${If} $R6 == "\"
          StrCpy $R3 $R7 $R4
          StrCpy $R2 $R7 "" $R4
          System::Call 'kernel32::GetLongPathNameW(w R3, w .R8, i ${NSIS_MAX_STRLEN}) i .R9'
          ${If} $R9 > 0
          ${AndIf} $R9 < ${NSIS_MAX_STRLEN}
            !insertmacro LOCALSR_STRIP_TRAILING_BACKSLASH $R8 $R5 $R6
            StrLen $R5 "$R8"
            StrLen $R6 "$R2"
            IntOp $R5 $R5 + $R6
            ${If} $R5 < ${NSIS_MAX_STRLEN}
              StrCpy $AssocResolvedLongDir "$R8$R2"
            ${EndIf}
            ${ExitDo}
          ${EndIf}
        ${EndIf}
      ${Loop}
    ${EndIf}
    System::Call 'kernel32::GetShortPathNameW(w R7, w .R8, i ${NSIS_MAX_STRLEN}) i .R9'
    ${If} $R9 > 0
    ${AndIf} $R9 < ${NSIS_MAX_STRLEN}
      StrCpy $AssocResolvedShortDir $R8
      !insertmacro LOCALSR_STRIP_TRAILING_BACKSLASH $AssocResolvedShortDir $R9 $R6
    ${Else}
      StrLen $R4 $R7
      ${Do}
        IntOp $R4 $R4 - 1
        ${If} $R4 <= 2
          ${ExitDo}
        ${EndIf}
        StrCpy $R6 $R7 1 $R4
        ${If} $R6 == "\"
          StrCpy $R3 $R7 $R4
          StrCpy $R2 $R7 "" $R4
          System::Call 'kernel32::GetShortPathNameW(w R3, w .R8, i ${NSIS_MAX_STRLEN}) i .R9'
          ${If} $R9 > 0
          ${AndIf} $R9 < ${NSIS_MAX_STRLEN}
            !insertmacro LOCALSR_STRIP_TRAILING_BACKSLASH $R8 $R5 $R6
            StrLen $R5 "$R8"
            StrLen $R6 "$R2"
            IntOp $R5 $R5 + $R6
            ${If} $R5 < ${NSIS_MAX_STRLEN}
              StrCpy $AssocResolvedShortDir "$R8$R2"
            ${EndIf}
            ${ExitDo}
          ${EndIf}
        ${EndIf}
      ${Loop}
    ${EndIf}
    !insertmacro LOCALSR_RESOLVE_SHORT_EXE_LEAF "$R7" $AssocResolvedShortExe
  ${EndIf}
  ClearErrors
  Pop $R9
  Pop $R8
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R7
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_RESOLVE_DIR_ALIASES_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_RESOLVE_DIR_ALIASES_FN "un."
!endif

!macro LOCALSR_CAPTURE_INSTDIR_ALIASES_IMPL UN
  Push "$INSTDIR"
  Call ${UN}LocalSRResolveDirAliases
  StrCpy $AssocLongInstDir $AssocResolvedLongDir
  StrCpy $AssocShortInstDir $AssocResolvedShortDir
  StrCpy $AssocShortExeName $AssocResolvedShortExe
  Push "$AssocPrevInstDir"
  Call ${UN}LocalSRResolveDirAliases
  StrCpy $AssocPrevInstDir $AssocResolvedRawDir
  StrCpy $AssocPrevLongInstDir $AssocResolvedLongDir
  StrCpy $AssocPrevShortInstDir $AssocResolvedShortDir
  StrCpy $AssocPrevShortExeName $AssocResolvedShortExe
  Push "$AssocLegacyInstDir"
  Call ${UN}LocalSRResolveDirAliases
  StrCpy $AssocLegacyInstDir $AssocResolvedRawDir
  StrCpy $AssocLegacyLongInstDir $AssocResolvedLongDir
  StrCpy $AssocLegacyShortInstDir $AssocResolvedShortDir
  StrCpy $AssocLegacyShortExeName $AssocResolvedShortExe
!macroend

!macro LOCALSR_CAPTURE_INSTDIR_ALIASES
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES_IMPL ""
!macroend

!macro LOCALSR_UN_CAPTURE_INSTDIR_ALIASES
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES_IMPL "${LOCALSR_UN_PREFIX}"
!macroend

; Restore or clear one legacy Software\Classes\.<ext> takeover written by APP_ASSOCIATE,
; including an explicit empty "" default left behind if an earlier LocalSR uninstaller ran
; before this install, without overwriting a ProgID that another application now owns or
; discarding recovery information if reading or restoring the key fails.
; Implemented as a shared Function (rather than inlining 44 macro expansions per loop) to
; keep `makensis` compilation O(N) (~1.5s) and installer/uninstaller bytecode compact.
!macro DEFINE_LOCALSR_CLEAN_LEGACY_EXT_FN UN
Function ${UN}LocalSRCleanLegacyExt
  Exch $R9 ; EXT
  Exch
  Exch $R8 ; FILECLASS
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $R2 "0"
  StrCpy $AssocLastExtError "0"
  StrCpy $AssocExtTouched "0"
  Push "$R8"
  Call ${UN}LocalSRIsClassForeign
  ${If} $AssocClassForeign == "1"
    StrCpy $AssocCleanupError "1"
  ${ElseIf} $AssocClassForeign == "2"
    StrCpy $AssocLastExtError "1"
    StrCpy $AssocCleanupError "1"
    StrCpy $AssocAnyCleanupError "1"
    StrCpy $AssocPreUninstError "1"
  ${Else}
  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
  StrCpy $R1 $AssocReadVal
  StrCpy $R3 $AssocReadState
  StrCpy $R6 $AssocReadType
  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
  StrCpy $R0 $AssocReadVal
  StrCpy $R4 $AssocReadState
  StrCpy $R7 $AssocReadType
  ${If} $R3 == "2"
    StrCpy $R2 "1"
    StrCpy $AssocLastExtError "1"
    StrCpy $AssocAnyCleanupError "1"
    ${If} $R4 == "1"
    ${AndIf} $R0 == $R8
      StrCpy $AssocCleanupError "1"
      StrCpy $AssocPreUninstError "1"
    ${ElseIf} $R4 == "2"
      StrCpy $AssocCleanupError "1"
      !insertmacro LOCALSR_FLAG_PRE_UNINST_ERROR_UNLESS_ALLUSERS_READONLY "$R9" "$R8"
    ${Else}
      !insertmacro LOCALSR_FLAG_PRE_UNINST_ERROR_UNLESS_ALLUSERS_READONLY "$R9" ""
    ${EndIf}
  ${ElseIf} $R4 == "2"
    StrCpy $R2 "1"
    StrCpy $AssocLastExtError "1"
    !insertmacro LOCALSR_FLAG_PRE_UNINST_ERROR_UNLESS_ALLUSERS_READONLY "$R9" ""
    ${If} $R3 == "1"
      ; A LocalSR backup exists alongside a non-string/oversized default; fail closed.
      StrCpy $AssocCleanupError "1"
      StrCpy $AssocAnyCleanupError "1"
    ${EndIf}
  ${Else}
    ${If} $R4 == "1"
      ${If} $R0 == $R8
        StrCpy $AssocExtTouched "1"
        ${If} $R3 == "1"
        ${AndIf} $R1 != ""
        ${AndIf} $R1 != $R8
          ClearErrors
          !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\.$R9" "" "$R1" $R6
          ${If} ${Errors}
            StrCpy $R2 "1"
            StrCpy $AssocLastExtError "1"
            StrCpy $AssocCleanupError "1"
            StrCpy $AssocAnyCleanupError "1"
            StrCpy $AssocPreUninstError "1"
          ${EndIf}
        ${Else}
          !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R5
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
          ${If} $R5 == "1"
          ${AndIf} $AssocReadState == "2"
            StrCpy $R2 "1"
            StrCpy $AssocLastExtError "1"
            StrCpy $AssocCleanupError "1"
            StrCpy $AssocAnyCleanupError "1"
            StrCpy $AssocPreUninstError "1"
          ${Else}
            ClearErrors
            ${If} $R5 == "1"
            ${AndIf} $AssocReadState == "1"
              !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\.$R9" "" "" $AssocReadVal
            ${Else}
              DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" ""
            ${EndIf}
            ${If} ${Errors}
              StrCpy $R2 "1"
              StrCpy $AssocLastExtError "1"
              StrCpy $AssocCleanupError "1"
              StrCpy $AssocAnyCleanupError "1"
              StrCpy $AssocPreUninstError "1"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${ElseIf} $R0 == ""
        ; An explicit zero-length REG_SZ "" in HKCU shadows HKLM\Software\Classes\.<ext>;
        ; in AllUsers (HKLM), delete "" only when `${FILECLASS}_backup`, `${FILECLASS}_keep_key`,
        ; or `${FILECLASS}_clear_empty` is present (proving "" was pre-0.8.4 / interrupted
        ; APP_UNASSOCIATE residue) so unrelated machine-wide keys with empty defaults stay untouched.
        !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R5
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
        StrCpy $AssocClearEmptyPresent $AssocReadState
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key"
        ${If} $AssocReadState == "2"
        ${OrIf} $AssocClearEmptyPresent == "2"
          StrCpy $R2 "1"
          StrCpy $AssocLastExtError "1"
          StrCpy $AssocAnyCleanupError "1"
          StrCpy $AssocPreUninstError "1"
        ${ElseIf} $R5 != "1"
        ${OrIf} $R3 == "1"
        ${OrIf} $AssocReadState == "1"
        ${OrIf} $AssocClearEmptyPresent == "1"
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" ""
          ${IfNot} ${Errors}
            StrCpy $AssocExtTouched "1"
          ${Else}
            !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
            StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.$R9"
            System::Call 'advapi32::RegOpenKeyExW(p R5, w R7, i 0, i 0x0002, *p .R6) i .R7'
            ${If} $R7 = 0
              System::Call 'advapi32::RegCloseKey(p R6)'
              StrCpy $R2 "1"
              StrCpy $AssocLastExtError "1"
              StrCpy $AssocAnyCleanupError "1"
              StrCpy $AssocPreUninstError "1"
            ${Else}
              !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R5
              ${If} $R7 = 5
              ${AndIf} $R5 == "1"
                ; Unowned read-only AllUsers HKLM key (e.g. WRP TrustedInstaller): skip backup deletion too.
                StrCpy $R2 "1"
              ${Else}
                StrCpy $R2 "1"
                StrCpy $AssocLastExtError "1"
                StrCpy $AssocAnyCleanupError "1"
                StrCpy $AssocPreUninstError "1"
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${Else}
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
          ${If} $AssocReadState == "2"
            StrCpy $R2 "1"
            StrCpy $AssocLastExtError "1"
            StrCpy $AssocAnyCleanupError "1"
            StrCpy $AssocPreUninstError "1"
          ${ElseIf} $AssocReadState == "1"
          ${AndIf} $AssocReadVal == "2"
          ${AndIf} $R7 != "2"
            StrCpy $AssocExtTouched "1"
            ClearErrors
            WriteRegExpandStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "" ""
            ${If} ${Errors}
              StrCpy $R2 "1"
              !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
              StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.$R9"
              System::Call 'advapi32::RegOpenKeyExW(p R5, w R7, i 0, i 0x0002, *p .R6) i .R7'
              ${If} $R7 = 0
                System::Call 'advapi32::RegCloseKey(p R6)'
                StrCpy $AssocLastExtError "1"
                StrCpy $AssocAnyCleanupError "1"
                StrCpy $AssocPreUninstError "1"
              ${Else}
                !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R5
                ${If} $R7 <> 5
                ${OrIf} $R5 != "1"
                  StrCpy $AssocLastExtError "1"
                  StrCpy $AssocAnyCleanupError "1"
                  StrCpy $AssocPreUninstError "1"
                ${EndIf}
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${ElseIf} $R3 == "1"
      ${AndIf} $R6 == "2"
      ${AndIf} $R0 == $R1
      ${AndIf} $R7 != "2"
        ; Legacy APP_UNASSOCIATE flattened a REG_EXPAND_SZ backup to REG_SZ and an earlier
        ; post-uninstall type repair failed; restore REG_EXPAND_SZ before deleting _backup.
        StrCpy $AssocExtTouched "1"
        ClearErrors
        WriteRegExpandStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "" "$R1"
        ${If} ${Errors}
          StrCpy $R2 "1"
          !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
          StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.$R9"
          System::Call 'advapi32::RegOpenKeyExW(p R5, w R7, i 0, i 0x0002, *p .R6) i .R7'
          ${If} $R7 = 0
            System::Call 'advapi32::RegCloseKey(p R6)'
            StrCpy $AssocLastExtError "1"
            StrCpy $AssocAnyCleanupError "1"
            StrCpy $AssocPreUninstError "1"
          ${Else}
            !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R5
            ${If} $R7 <> 5
            ${OrIf} $R5 != "1"
              StrCpy $AssocLastExtError "1"
              StrCpy $AssocAnyCleanupError "1"
              StrCpy $AssocPreUninstError "1"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
    ${If} $R2 == "0"
      ${If} $R3 == "1"
        StrCpy $AssocExtTouched "1"
        ClearErrors
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
        ${If} ${Errors}
          !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
          StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.$R9"
          System::Call 'advapi32::RegOpenKeyExW(p R5, w R7, i 0, i 0x0002, *p .R6) i .R7'
          ${If} $R7 = 0
            System::Call 'advapi32::RegCloseKey(p R6)'
            StrCpy $AssocLastExtError "1"
            StrCpy $AssocAnyCleanupError "1"
            StrCpy $AssocPreUninstError "1"
          ${Else}
            !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R5
            ${If} $R7 <> 5
            ${OrIf} $R5 != "1"
              StrCpy $AssocLastExtError "1"
              StrCpy $AssocAnyCleanupError "1"
              StrCpy $AssocPreUninstError "1"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
      ClearErrors
      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
      ${IfNot} ${Errors}
        StrCpy $AssocExtTouched "1"
      ${EndIf}
      ClearErrors
      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
      ${IfNot} ${Errors}
        StrCpy $AssocExtTouched "1"
      ${EndIf}
      ClearErrors
      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key"
      ${IfNot} ${Errors}
        StrCpy $AssocExtTouched "0"
      ${EndIf}
      ClearErrors
      ${If} $AssocExtTouched == "1"
        DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $R8
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_CLEAN_LEGACY_EXT_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_CLEAN_LEGACY_EXT_FN "un."
!endif

!macro LOCALSR_CLEAN_LEGACY_EXT EXT FILECLASS
  StrCpy $AssocUninstallMode "0"
  Push "${FILECLASS}"
  Push "${EXT}"
  Call LocalSRCleanLegacyExt
!macroend

!macro LOCALSR_UN_CLEAN_LEGACY_EXT EXT FILECLASS
  StrCpy $AssocUninstallMode "1"
  Push "${FILECLASS}"
  Push "${EXT}"
  Call ${LOCALSR_UN_PREFIX}LocalSRCleanLegacyExt
!macroend

!macro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT ROOT_REG SUBKEY ERR_VAR
  ${If} ${ERR_VAR} == "0"
    System::Call 'advapi32::RegOpenKeyExW(p ${ROOT_REG}, w "${SUBKEY}", i 0, i 0x0006, *p .R6) i .R7'
    ${If} $R7 = 0
      System::Call 'advapi32::RegCloseKey(p R6)'
    ${ElseIf} $R7 <> 2
      StrCpy ${ERR_VAR} "1"
    ${EndIf}
  ${EndIf}
!macroend

; Verify that a registry key subtree under LOCALSR_ACTIVE_ROOT_HKEY is either absent
; (ERROR_FILE_NOT_FOUND = 2) or can be recursively opened with `$AssocPreflightTreeSam`
; (default `0x00010009 = DELETE | KEY_ENUMERATE_SUB_KEYS | KEY_QUERY_VALUE` matching NSIS
; myRegDeleteKeyEx; `0x00030019 = DELETE | KEY_READ` during install preflight to match
; SHCopyKeyW + DeleteRegKey) on the root key and every descendant subkey.
!macro DEFINE_LOCALSR_PREFLIGHT_DELETE_TREE_FN UN
Function ${UN}LocalSRPreflightDeleteTree
  Exch $R9 ; SUBKEY
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push $R8
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  StrCpy $R8 $AssocPreflightTreeSam
  ${If} $R8 == ""
    StrCpy $R8 0x00010009
  ${EndIf}
  System::Call 'advapi32::RegOpenKeyExW(p R5, w R9, i 0, i R8, *p .R6) i .R7'
  ${If} $R7 = 0
    StrCpy $R4 0
    ${DoWhile} $AssocOwnedCleanupError == "0"
      System::Call 'advapi32::RegEnumKeyW(p R6, i R4, w .R3, i ${NSIS_MAX_STRLEN}) i .R7'
      ${If} $R7 = 259
        ${ExitDo}
      ${EndIf}
      ${If} $R7 <> 0
      ${OrIf} $R3 == ""
        StrCpy $AssocOwnedCleanupError "1"
        ${ExitDo}
      ${EndIf}
      StrLen $R2 "$R9"
      StrLen $R7 "$R3"
      IntOp $R2 $R2 + $R7
      IntOp $R2 $R2 + 1
      ${If} $R2 >= ${NSIS_MAX_STRLEN}
        StrCpy $AssocOwnedCleanupError "1"
        ${ExitDo}
      ${EndIf}
      Push "$R9\$R3"
      Call ${UN}LocalSRPreflightDeleteTree
      IntOp $R4 $R4 + 1
    ${Loop}
    System::Call 'advapi32::RegCloseKey(p R6)'
  ${ElseIf} $R7 <> 2
    StrCpy $AssocOwnedCleanupError "1"
  ${EndIf}
  ClearErrors
  Pop $R8
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_PREFLIGHT_DELETE_TREE_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_PREFLIGHT_DELETE_TREE_FN "un."
!endif

; Preflight one extension before uninstall deletes binaries or UNINSTKEY:
; fail closed (`$AssocOwnedCleanupError = "1"`) ONLY when `.${EXT}` currently points to
; `${FILECLASS}` (or is unreadable while `Software\Classes\${FILECLASS}` exists in this hive)
; and either `.${EXT}` or `Software\Classes\${FILECLASS}` cannot be restored/deleted, so
; uninstall never removes the executable and Add/Remove Programs entry while leaving an active
; LocalSR ProgID behind. Unowned, foreign, and WRP read-only media extensions never block.
!macro DEFINE_LOCALSR_PREFLIGHT_OWNED_EXT_FN UN
Function ${UN}LocalSRPreflightOwnedExt
  Exch $R9 ; EXT
  Exch
  Exch $R8 ; FILECLASS
  Push $R0
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push "$R8"
  Call ${UN}LocalSRIsClassForeign
  ${If} $AssocClassForeign == "2"
    StrCpy $AssocOwnedCleanupError "1"
  ${ElseIf} $AssocClassForeign == "0"
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
    StrCpy $R3 $AssocReadState
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
    StrCpy $R0 $AssocReadVal
    StrCpy $R4 $AssocReadState
    ${If} $R4 == "1"
    ${AndIf} $R0 == $R8
      !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R5
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
      ${If} $R3 == "2"
        StrCpy $AssocOwnedCleanupError "1"
      ${ElseIf} $R5 == "1"
      ${AndIf} $AssocReadState == "2"
        StrCpy $AssocOwnedCleanupError "1"
      ${Else}
        !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
        StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.$R9"
        System::Call 'advapi32::RegOpenKeyExW(p R5, w R7, i 0, i 0x0002, *p .R6) i .R7'
        ${If} $R7 = 0
          System::Call 'advapi32::RegCloseKey(p R6)'
          Push "${LOCALSR_CLASSES_ROOT}\$R8"
          Call ${UN}LocalSRPreflightDeleteTree
        ${Else}
          StrCpy $AssocOwnedCleanupError "1"
        ${EndIf}
      ${EndIf}
    ${ElseIf} $R4 == "2"
    ${AndIf} $R3 != "0"
      !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
      StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\$R8"
      System::Call 'advapi32::RegOpenKeyExW(p R5, w R7, i 0, i 0x20019, *p .R6) i .R7'
      ${If} $R7 = 0
        System::Call 'advapi32::RegCloseKey(p R6)'
        StrCpy $AssocOwnedCleanupError "1"
      ${ElseIf} $R7 <> 2
        StrCpy $AssocOwnedCleanupError "1"
      ${EndIf}
    ${Else}
      Push "${LOCALSR_CLASSES_ROOT}\$R8"
      Call ${UN}LocalSRPreflightDeleteTree
    ${EndIf}
  ${EndIf}
  ; Independently preflight any leftover `${FILECLASS}.__localsr_bak` belonging to this install
  ; (or an incomplete/empty-command backup ONLY when live `${FILECLASS}` is not foreign).
  StrCpy $R0 $AssocClassForeign
  Push "$R0"
  Push "$R8.__localsr_bak"
  Call ${UN}LocalSRIsBakOwnedForCleanup
  ${If} $AssocBakCleanupAction == "2"
    StrCpy $AssocOwnedCleanupError "1"
  ${ElseIf} $AssocBakCleanupAction == "1"
    StrCpy $AssocPreflightTreeSam 0x00030019
    Push "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak"
    Call ${UN}LocalSRPreflightDeleteTree
    StrCpy $AssocPreflightTreeSam 0x00010009
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "ready"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOwnedCleanupError "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "key_existed"
      ${If} $AssocReadState != "1"
        StrCpy $AssocOwnedCleanupError "1"
      ${ElseIf} $AssocReadVal != "0"
      ${AndIf} $AssocReadVal != "1"
        StrCpy $AssocOwnedCleanupError "1"
      ${EndIf}
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
      ${If} $AssocReadState == "2"
        StrCpy $AssocOwnedCleanupError "1"
      ${EndIf}
      !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
      !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}" $AssocOwnedCleanupError
      !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\.$R9" $AssocOwnedCleanupError
      StrCpy $R4 "0"
      ${If} $R0 == "0"
        StrCpy $R4 "1"
      ${Else}
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_deleting_live"
        ${If} $AssocReadState == "2"
          StrCpy $AssocOwnedCleanupError "1"
        ${ElseIf} $AssocReadState == "1"
        ${AndIf} $AssocReadVal == "1"
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_live_cleared"
          ${If} $AssocReadState == "2"
            StrCpy $AssocOwnedCleanupError "1"
          ${ElseIf} $AssocReadState != "1"
          ${OrIf} $AssocReadVal != "1"
            StrCpy $R4 "1"
          ${EndIf}
        ${EndIf}
      ${EndIf}
      ${If} $R4 == "1"
        StrCpy $AssocPreflightTreeSam 0x00030019
        Push "${LOCALSR_CLASSES_ROOT}\$R8"
        Call ${UN}LocalSRPreflightDeleteTree
        StrCpy $AssocPreflightTreeSam 0x00010009
      ${EndIf}
    ${Else}
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "key_existed"
      ${If} $AssocReadState == "2"
        StrCpy $AssocOwnedCleanupError "1"
      ${EndIf}
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "def_val"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOwnedCleanupError "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "bak_val"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOwnedCleanupError "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "ke_val"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOwnedCleanupError "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "kk_val"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOwnedCleanupError "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "ce_val"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOwnedCleanupError "1"
    ${EndIf}
  ${EndIf}
  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_tx_committed"
  ${If} $AssocReadState == "2"
    StrCpy $AssocOwnedCleanupError "1"
  ${ElseIf} $AssocReadState == "1"
  ${AndIf} $AssocReadVal == "1"
    ${If} "$R8" != "LocalSR image input"
    ${AndIf} "$R8" != "LocalSR video input"
      StrCpy $R4 "1"
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd"
      ${If} $AssocReadState == "2"
        StrCpy $AssocOwnedCleanupError "1"
        StrCpy $R4 "0"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal != ""
        Push "$AssocReadVal"
        Call ${UN}LocalSRCheckCommandOwned
        ${If} $AssocCommandOwned == "0"
          StrCpy $R4 "0"
        ${EndIf}
      ${EndIf}
      ${If} $R4 == "1"
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_target_cmd"
        ${If} $AssocReadState == "2"
          StrCpy $AssocOwnedCleanupError "1"
          StrCpy $R4 "0"
        ${ElseIf} $AssocReadState == "1"
        ${AndIf} $AssocReadVal != ""
          Push "$AssocReadVal"
          Call ${UN}LocalSRCheckCommandOwned
          ${If} $AssocCommandOwned == "0"
            StrCpy $R4 "0"
          ${EndIf}
        ${EndIf}
      ${EndIf}
      ${If} $R4 == "1"
        Push "$R8.__localsr_bak"
        Call ${UN}LocalSRIsNonInFlightBakForeign
        ${If} $AssocClassForeign != "0"
          StrCpy $AssocOwnedCleanupError "1"
        ${Else}
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_complete"
          ${If} $AssocReadState == "2"
            StrCpy $AssocOwnedCleanupError "1"
          ${ElseIf} $AssocReadState == "1"
          ${AndIf} $AssocReadVal == "1"
            Push "$R8.__localsr_bak"
            Call ${UN}LocalSRIsClassForeign
            ${If} $AssocClassForeign == "2"
              StrCpy $AssocOwnedCleanupError "1"
            ${ElseIf} $AssocClassForeign == "1"
              !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
              !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}" $AssocOwnedCleanupError
              !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved" $AssocOwnedCleanupError
              StrCpy $AssocPreflightTreeSam 0x0003001f
              Push "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8"
              Call ${UN}LocalSRPreflightDeleteTree
              StrCpy $AssocPreflightTreeSam 0x00010009
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $R0 != "2"
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_owner_cmd"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOwnedCleanupError "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal != ""
      Push "$AssocReadVal"
      Call ${UN}LocalSRCheckCommandOwned
      ${If} $AssocCommandOwned == "1"
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ready"
        ${If} $AssocReadState == "2"
          StrCpy $AssocOwnedCleanupError "1"
        ${EndIf}
        StrCpy $AssocPreflightTreeSam 0x00030019
        Push "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8"
        Call ${UN}LocalSRPreflightDeleteTree
        StrCpy $AssocPreflightTreeSam 0x00010009
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext_type"
        ${If} $AssocReadState == "2"
          StrCpy $AssocOwnedCleanupError "1"
        ${EndIf}
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext"
        ${If} $AssocReadState == "2"
          StrCpy $AssocOwnedCleanupError "1"
        ${ElseIf} $R0 == "0"
          !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
          System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8", i 0, i 0x20019, *p .R6) i .R7'
          ${If} $R7 = 0
            System::Call 'advapi32::RegCloseKey(p R6)'
            !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}" $AssocOwnedCleanupError
            ${If} $AssocReadState == "1"
            ${AndIf} $AssocReadVal != ""
              StrCpy $R4 $AssocReadVal
              !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\.$R4" $AssocOwnedCleanupError
              !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R4" ""
              ${If} $AssocReadState == "2"
                StrCpy $AssocOwnedCleanupError "1"
              ${EndIf}
            ${EndIf}
          ${ElseIf} $R7 <> 2
            StrCpy $AssocOwnedCleanupError "1"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R0
  Pop $R8
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_PREFLIGHT_OWNED_EXT_FN "${LOCALSR_UN_PREFIX}"

!macro LOCALSR_UN_PREFLIGHT_OWNED_EXT EXT FILECLASS
  Push "${FILECLASS}"
  Push "${EXT}"
  Call ${LOCALSR_UN_PREFIX}LocalSRPreflightOwnedExt
!macroend

; Preflight the Open-With registration (`Applications\${MAINBINARYNAME}.exe`) before uninstall
; deletes `$INSTDIR\${MAINBINARYNAME}.exe`: fail closed when `shell\open\command` is unreadable
; or points to this installation and any subkey under `Applications\${MAINBINARYNAME}.exe`
; cannot be deleted, while leaving registrations owned by another installation untouched.
!macro DEFINE_LOCALSR_PREFLIGHT_OWNED_OPENWITH_FN UN
Function ${UN}LocalSRPreflightOwnedOpenWith
  Push $R0
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push "Applications\${MAINBINARYNAME}.exe"
  Call ${UN}LocalSRIsClassForeign
  StrCpy $R0 $AssocClassForeign
  ${If} $R0 == "2"
    StrCpy $AssocOwnedCleanupError "1"
  ${ElseIf} $R0 == "0"
    Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
    Call ${UN}LocalSRPreflightDeleteTree
  ${EndIf}
  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_tx_committed"
  ${If} $AssocReadState == "2"
    StrCpy $AssocOwnedCleanupError "1"
  ${ElseIf} $AssocReadState == "1"
  ${AndIf} $AssocReadVal == "1"
    StrCpy $R4 "1"
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOwnedCleanupError "1"
      StrCpy $R4 "0"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal != ""
      Push "$AssocReadVal"
      Call ${UN}LocalSRCheckCommandOwned
      ${If} $AssocCommandOwned == "0"
        StrCpy $R4 "0"
      ${EndIf}
    ${ElseIf} $R0 != "0"
      StrCpy $R4 "0"
    ${EndIf}
    ${If} $R4 == "1"
      Push "Applications\${MAINBINARYNAME}.exe.__localsr_bak"
      Call ${UN}LocalSRIsNonInFlightBakForeign
      ${If} $AssocClassForeign != "0"
        StrCpy $AssocOwnedCleanupError "1"
      ${Else}
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_complete"
        ${If} $AssocReadState == "2"
          StrCpy $AssocOwnedCleanupError "1"
        ${ElseIf} $AssocReadState == "1"
        ${AndIf} $AssocReadVal == "1"
          Push "Applications\${MAINBINARYNAME}.exe.__localsr_bak"
          Call ${UN}LocalSRIsClassForeign
          ${If} $AssocClassForeign == "2"
            StrCpy $AssocOwnedCleanupError "1"
          ${ElseIf} $AssocClassForeign == "1"
            !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
            !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}" $AssocOwnedCleanupError
            !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved" $AssocOwnedCleanupError
            !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications" $AssocOwnedCleanupError
            StrCpy $AssocPreflightTreeSam 0x0003001f
            Push "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications\${MAINBINARYNAME}.exe"
            Call ${UN}LocalSRPreflightDeleteTree
            StrCpy $AssocPreflightTreeSam 0x00010009
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  Push "$R0"
  Push "Applications\${MAINBINARYNAME}.exe.__localsr_bak"
  Call ${UN}LocalSRIsBakOwnedForCleanup
  ${If} $AssocBakCleanupAction == "2"
    StrCpy $AssocOwnedCleanupError "1"
  ${ElseIf} $AssocBakCleanupAction == "1"
    StrCpy $AssocPreflightTreeSam 0x00030019
    Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
    Call ${UN}LocalSRPreflightDeleteTree
    StrCpy $AssocPreflightTreeSam 0x00010009
    !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
    !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}" $AssocOwnedCleanupError
    !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\Applications" $AssocOwnedCleanupError
    StrCpy $R4 "0"
    ${If} $R0 == "0"
      StrCpy $R4 "1"
    ${Else}
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_deleting_live"
      ${If} $AssocReadState == "2"
        StrCpy $AssocOwnedCleanupError "1"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal == "1"
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_live_cleared"
        ${If} $AssocReadState == "2"
          StrCpy $AssocOwnedCleanupError "1"
        ${ElseIf} $AssocReadState != "1"
        ${OrIf} $AssocReadVal != "1"
          StrCpy $R4 "1"
        ${EndIf}
      ${EndIf}
    ${EndIf}
    ${If} $R4 == "1"
      StrCpy $AssocPreflightTreeSam 0x00030019
      Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
      Call ${UN}LocalSRPreflightDeleteTree
      StrCpy $AssocPreflightTreeSam 0x00010009
    ${EndIf}
  ${EndIf}
  ${If} $R0 != "2"
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications\${MAINBINARYNAME}.exe" "__localsr_preserved_owner_cmd"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOwnedCleanupError "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal != ""
      Push "$AssocReadVal"
      Call ${UN}LocalSRCheckCommandOwned
      ${If} $AssocCommandOwned == "1"
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications\${MAINBINARYNAME}.exe" "__localsr_preserved_ready"
        ${If} $AssocReadState == "2"
          StrCpy $AssocOwnedCleanupError "1"
        ${EndIf}
        StrCpy $AssocPreflightTreeSam 0x00030019
        Push "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications\${MAINBINARYNAME}.exe"
        Call ${UN}LocalSRPreflightDeleteTree
        StrCpy $AssocPreflightTreeSam 0x00010009
        ${If} $R0 == "0"
          !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
          System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications\${MAINBINARYNAME}.exe", i 0, i 0x20019, *p .R6) i .R7'
          ${If} $R7 = 0
            System::Call 'advapi32::RegCloseKey(p R6)'
            !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}" $AssocOwnedCleanupError
            !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\Applications" $AssocOwnedCleanupError
          ${ElseIf} $R7 <> 2
            StrCpy $AssocOwnedCleanupError "1"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R0
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_PREFLIGHT_OWNED_OPENWITH_FN "${LOCALSR_UN_PREFIX}"

!macro LOCALSR_UN_PREFLIGHT_OWNED_OPENWITH
  Call ${LOCALSR_UN_PREFIX}LocalSRPreflightOwnedOpenWith
!macroend

; Delete a legacy ProgID class only after every extension referencing it was cleaned up,
; and verify via RegOpenKeyExW that the class key is actually gone (ERROR_FILE_NOT_FOUND = 2)
; because NSIS DeleteRegKey does not reliably set the error flag when subkey deletion is denied.
!macro LOCALSR_DELETE_SINGLE_CLASS_KEY SUBKEY
  Push $R0
  Push $R1
  Push $R2
  ClearErrors
  DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\${SUBKEY}"
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R0
  System::Call 'advapi32::RegOpenKeyExW(p R0, w "${LOCALSR_CLASSES_ROOT}\${SUBKEY}", i 0, i 0x20019, *p .R1) i .R2'
  ${If} $R2 = 0
    System::Call 'advapi32::RegCloseKey(p R1)'
    StrCpy $AssocCleanupError "1"
    StrCpy $AssocAnyCleanupError "1"
  ${ElseIf} $R2 <> 2
    StrCpy $AssocCleanupError "1"
    StrCpy $AssocAnyCleanupError "1"
  ${EndIf}
  ClearErrors
  Pop $R2
  Pop $R1
  Pop $R0
!macroend

!macro LOCALSR_DELETE_LEGACY_CLASS FILECLASS
  Push $R5
  Push $R6
  Push "${FILECLASS}"
  Call LocalSRIsClassForeign
  StrCpy $R6 $AssocClassForeign
  ${If} $R6 == "2"
    StrCpy $AssocCleanupError "1"
    StrCpy $AssocAnyCleanupError "1"
  ${ElseIf} $R6 == "0"
  ${AndIf} $AssocCleanupError == "0"
    !insertmacro LOCALSR_DELETE_SINGLE_CLASS_KEY "${FILECLASS}"
  ${EndIf}
  Push "$R6"
  Push "${FILECLASS}.__localsr_bak"
  Call LocalSRIsBakOwnedForCleanup
  ${If} $AssocBakCleanupAction == "2"
    StrCpy $AssocCleanupError "1"
    StrCpy $AssocAnyCleanupError "1"
  ${ElseIf} $AssocBakCleanupAction == "1"
    !insertmacro LOCALSR_DELETE_SINGLE_CLASS_KEY "${FILECLASS}.__localsr_bak"
  ${EndIf}
  Pop $R6
  Pop $R5
!macroend

!macro LOCALSR_UN_DELETE_LEGACY_CLASS FILECLASS
  Push $R5
  Push $R6
  StrCpy $R5 "0"
  Push "${FILECLASS}"
  Call ${LOCALSR_UN_PREFIX}LocalSRIsClassForeign
  StrCpy $R6 $AssocClassForeign
  ${If} $R6 == "2"
    StrCpy $AssocCleanupError "1"
    StrCpy $AssocAnyCleanupError "1"
  ${ElseIf} $R6 == "0"
  ${AndIf} $AssocCleanupError == "0"
    !insertmacro LOCALSR_DELETE_SINGLE_CLASS_KEY "${FILECLASS}"
    ${If} $AssocCleanupError == "0"
      StrCpy $R5 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R6 == "0"
  ${AndIf} $R5 == "1"
    Push "${FILECLASS}"
    Push "1"
    Call ${LOCALSR_UN_PREFIX}LocalSRRestorePreservedForeignClass
  ${ElseIf} $R6 == "1"
    Push "${FILECLASS}"
    Push "0"
    Call ${LOCALSR_UN_PREFIX}LocalSRRestorePreservedForeignClass
  ${EndIf}
  Push "$R6"
  Push "${FILECLASS}.__localsr_bak"
  Call ${LOCALSR_UN_PREFIX}LocalSRIsBakOwnedForCleanup
  ${If} $AssocBakCleanupAction == "2"
    StrCpy $AssocCleanupError "1"
    StrCpy $AssocAnyCleanupError "1"
  ${ElseIf} $AssocBakCleanupAction == "1"
    !insertmacro LOCALSR_DELETE_SINGLE_CLASS_KEY "${FILECLASS}.__localsr_bak"
  ${EndIf}
  Pop $R6
  Pop $R5
!macroend

; Before invoking a pre-0.8.4 NSIS uninstaller whose legacy APP_UNASSOCIATE unconditionally
; overwrites Software\Classes\.<ext> "" with `${FILECLASS}_backup` for every extension that
; release registered, restore or mirror any preserved non-empty, non-LocalSR ProgID without
; deleting an existing backup before its replacement is written.
; - Extensions introduced after the installed pre-0.8.4 DisplayVersion are skipped completely.
; - Unowned read-only AllUsers HKLM keys (KEY_SET_VALUE returning ERROR_ACCESS_DENIED = 5) are
;   left intact without failing because the child uninstaller inherits the same token and cannot
;   modify `.${EXT}` either.
; - Keys still owned by `${FILECLASS}` (`$R0 == $R8`) that cannot be restored/cleared
;   intentionally fail closed (`$AssocPreUninstError = "1"`) even in AllUsers scope: invoking the
;   pre-0.8.4 uninstaller would execute `DeleteRegKey SHCTX "Software\Classes\${FILECLASS}"`,
;   leaving `.${EXT}` pointing at a deleted dangling ProgID (returning to PageReinstall lets the
;   user select "Do not uninstall", where Section Install succeeds and preserves `${FILECLASS}`).
Function LocalSRPreLegacyUninstallExt
  Exch $R9 ; EXT
  Exch
  Exch $R8 ; FILECLASS
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $AssocLastExtError "0"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
  Push "$R8"
  Call LocalSRIsClassForeign
  ${If} $AssocClassForeign != "0"
    StrCpy $AssocLastExtError "1"
    StrCpy $AssocCleanupError "1"
    StrCpy $AssocPreUninstError "1"
    ${If} $AssocClassForeign == "2"
      StrCpy $AssocAnyCleanupError "1"
    ${EndIf}
  ${Else}
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
  StrCpy $R0 $AssocReadVal
  StrCpy $R3 $AssocReadState
  StrCpy $R5 $AssocReadType
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
  StrCpy $R1 $AssocReadVal
  StrCpy $R4 $AssocReadState
  StrCpy $R6 $AssocReadType
  ${If} $R4 == "2"
    StrCpy $AssocLastExtError "1"
    StrCpy $AssocAnyCleanupError "1"
    ${If} $R3 == "1"
    ${AndIf} $R0 == $R8
      StrCpy $AssocCleanupError "1"
      StrCpy $AssocPreUninstError "1"
    ${ElseIf} $R3 == "2"
      StrCpy $AssocCleanupError "1"
      !insertmacro LOCALSR_FLAG_PRE_UNINST_ERROR_UNLESS_ALLUSERS_READONLY "$R9" "$R8"
    ${Else}
      !insertmacro LOCALSR_FLAG_PRE_UNINST_ERROR_UNLESS_ALLUSERS_READONLY "$R9" ""
    ${EndIf}
  ${ElseIf} $R3 == "2"
    StrCpy $AssocLastExtError "1"
    !insertmacro LOCALSR_FLAG_PRE_UNINST_ERROR_UNLESS_ALLUSERS_READONLY "$R9" ""
    ${If} $R4 == "1"
      StrCpy $AssocCleanupError "1"
      StrCpy $AssocAnyCleanupError "1"
    ${EndIf}
  ${ElseIf} $R3 == "1"
  ${AndIf} $R0 != ""
  ${AndIf} $R0 != $R8
    ; Third-party handler owns .$R9: overwrite `$R8_backup` directly in one write
    ; (preserving REG_SZ vs REG_EXPAND_SZ, including when an earlier failed repair retained
    ; a REG_EXPAND_SZ `_backup` alongside a flattened REG_SZ default) so a failure never
    ; discards a prior backup.
    ${If} $R4 == "1"
    ${AndIf} $R1 == $R0
    ${AndIf} $R6 == "2"
      StrCpy $R5 "2"
    ${EndIf}
    ClearErrors
    !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup" "$R0" $R5
    ${If} ${Errors}
      !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R2
      StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.$R9"
      System::Call 'advapi32::RegOpenKeyExW(p R2, w R7, i 0, i 0x0002, *p .R5) i .R6'
      ${If} $R6 = 0
        System::Call 'advapi32::RegCloseKey(p R5)'
        StrCpy $AssocLastExtError "1"
        StrCpy $AssocPreUninstError "1"
      ${Else}
        !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R2
        ${If} $R6 <> 5
        ${OrIf} $R2 != "1"
          StrCpy $AssocLastExtError "1"
          StrCpy $AssocPreUninstError "1"
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${ElseIf} $R3 == "1"
  ${AndIf} $R0 == $R8
  ${AndIf} $R4 == "1"
  ${AndIf} $R1 != ""
  ${AndIf} $R1 != $R8
    ; Legacy LocalSR takeover with a valid non-empty backup: restore default to `$R1` while
    ; keeping `$R8_backup` in place for legacy APP_UNASSOCIATE (and any rollback).
    ClearErrors
    !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\.$R9" "" "$R1" $R6
    ${If} ${Errors}
      StrCpy $AssocLastExtError "1"
      StrCpy $AssocCleanupError "1"
      StrCpy $AssocAnyCleanupError "1"
      StrCpy $AssocPreUninstError "1"
    ${EndIf}
  ${Else}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
    StrCpy $AssocClearEmptyPresent $AssocReadState
    StrCpy $R2 "0"
    ${If} $R3 == "1"
    ${AndIf} $R0 == $R8
      StrCpy $R2 "1"
    ${ElseIf} $R4 == "1"
    ${OrIf} $AssocClearEmptyPresent == "1"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_CLEAN_LEGACY_EXT "$R9" "$R8"
    ${If} $AssocLastExtError != "0"
      StrCpy $AssocPreUninstError "1"
    ${Else}
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
      StrCpy $R0 $AssocReadVal
      StrCpy $R3 $AssocReadState
      StrCpy $R5 $AssocReadType
      ${If} $R3 == "2"
        StrCpy $AssocLastExtError "1"
        StrCpy $AssocPreUninstError "1"
      ${ElseIf} $R3 == "1"
      ${AndIf} $R0 == ""
      ${AndIf} $R2 == "0"
        ; Record pre-existing backup-less empty HKLM defaults so post-uninstall cleanup does not
        ; strip unrelated machine-wide empty defaults while still cleaning empty keys created by
        ; the legacy uninstaller's APP_UNASSOCIATE.
        !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R6
        ${If} $R6 == "1"
          ClearErrors
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty" "$R5"
          ${If} ${Errors}
            !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R6
            StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.$R9"
            System::Call 'advapi32::RegOpenKeyExW(p R6, w R7, i 0, i 0x0002, *p .R5) i .R4'
            ${If} $R4 = 0
              System::Call 'advapi32::RegCloseKey(p R5)'
              StrCpy $AssocKeepEmptyWriteFailed "1"
              StrCpy $AssocLastExtError "1"
              StrCpy $AssocPreUninstError "1"
            ${ElseIf} $R4 <> 5
              StrCpy $AssocKeepEmptyWriteFailed "1"
              StrCpy $AssocLastExtError "1"
              StrCpy $AssocPreUninstError "1"
            ${EndIf}
          ${EndIf}
          ClearErrors
        ${EndIf}
      ${ElseIf} $R3 == "0"
        ; Record pre-existing empty/unowned extension keys (`_keep_key`) before legacy
        ; APP_UNASSOCIATE writes `"" = ""` into them, or in AllUsers scope record `_clear_empty`
        ; on absent / LocalSR-owned keys so an interrupted migration cleans synthetic `"" = ""`.
        !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R6
        StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.$R9"
        System::Call 'advapi32::RegOpenKeyExW(p R6, w R7, i 0, i 0x20019, *p .R5) i .R4'
        ${If} $R4 = 0
          System::Call 'advapi32::RegCloseKey(p R5)'
          ${If} $R2 == "0"
            ClearErrors
            WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key" "1"
            ${If} ${Errors}
              System::Call 'advapi32::RegOpenKeyExW(p R6, w R7, i 0, i 0x0002, *p .R5) i .R4'
              ${If} $R4 = 0
                System::Call 'advapi32::RegCloseKey(p R5)'
                StrCpy $AssocKeepKeyWriteFailed "1"
                StrCpy $AssocLastExtError "1"
                StrCpy $AssocPreUninstError "1"
              ${Else}
                !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R6
                ${If} $R4 <> 5
                ${OrIf} $R6 != "1"
                  StrCpy $AssocKeepKeyWriteFailed "1"
                  StrCpy $AssocLastExtError "1"
                  StrCpy $AssocPreUninstError "1"
                ${EndIf}
              ${EndIf}
            ${EndIf}
            ClearErrors
          ${Else}
            !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R5
            ${If} $R5 == "1"
              ClearErrors
              WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty" "1"
              ${If} ${Errors}
                System::Call 'advapi32::RegOpenKeyExW(p R6, w R7, i 0, i 0x0002, *p .R5) i .R4'
                ${If} $R4 = 0
                  System::Call 'advapi32::RegCloseKey(p R5)'
                  StrCpy $AssocLastExtError "1"
                  StrCpy $AssocPreUninstError "1"
                ${ElseIf} $R4 <> 5
                  StrCpy $AssocLastExtError "1"
                  StrCpy $AssocPreUninstError "1"
                ${EndIf}
              ${EndIf}
              ClearErrors
            ${EndIf}
          ${EndIf}
        ${ElseIf} $R4 = 2
          !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R5
          ${If} $R5 == "1"
            ClearErrors
            WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty" "1"
            ${If} ${Errors}
              StrCpy $AssocLastExtError "1"
              StrCpy $AssocPreUninstError "1"
            ${EndIf}
            ClearErrors
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $R8
  Pop $R9
FunctionEnd

!macro LOCALSR_PRE_LEGACY_UNINSTALL_EXT EXT FILECLASS
  Push $R0
  !insertmacro LOCALSR_LEGACY_UNINSTALLER_TOUCHES_EXT "${EXT}" $R0
  ${If} $R0 != "0"
    Pop $R0
    Push "${FILECLASS}"
    Push "${EXT}"
    Call LocalSRPreLegacyUninstallExt
  ${Else}
    Pop $R0
  ${EndIf}
!macroend

; When the legacy uninstaller was cancelled, failed to launch, or aborted before running,
; the pre-0.8.4 uninstaller remains installed on disk. Clear any explicit empty "" default
; without deleting non-empty `${FILECLASS}_backup` mirrors so a later standalone uninstall
; of the pre-0.8.4 release still restores the preserved handler instead of writing "".
Function LocalSRCancelledLegacyUninstallExt
  Exch $R9 ; EXT
  Exch
  Exch $R8 ; FILECLASS
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $AssocExtTouched "0"
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
  StrCpy $AssocClearEmptyPresent $AssocReadState
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key"
  StrCpy $AssocKeepKeyPresent $AssocReadState
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
  StrCpy $R4 $AssocReadVal
  StrCpy $R5 $AssocReadState
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
  StrCpy $R1 $AssocReadVal
  StrCpy $R2 $AssocReadState
  StrCpy $R6 $AssocReadType
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
  StrCpy $R0 $AssocReadVal
  StrCpy $R3 $AssocReadState
  ${If} $R2 != "2"
  ${AndIf} $R3 != "2"
  ${AndIf} $R5 != "2"
  ${AndIf} $AssocKeepKeyPresent != "2"
  ${AndIf} $AssocClearEmptyPresent != "2"
    StrCpy $AssocLastExtError "0"
    ${If} $R2 == "1"
      StrCpy $AssocExtTouched "1"
    ${EndIf}
    ${If} $R3 == "1"
      ${If} $R0 == ""
        ${If} $R5 != "1"
          !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R7
          ${If} $R7 != "1"
          ${OrIf} $R2 == "1"
          ${OrIf} $AssocKeepKeyPresent == "1"
          ${OrIf} $AssocClearEmptyPresent == "1"
            ClearErrors
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" ""
            ${If} ${Errors}
              StrCpy $AssocLastExtError "1"
            ${Else}
              StrCpy $AssocExtTouched "1"
              ${If} $R2 == "1"
              ${AndIf} $R1 == ""
                DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${ElseIf} $R4 == "2"
        ${AndIf} $AssocReadType != "2"
          ClearErrors
          WriteRegExpandStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "" ""
          ${If} ${Errors}
            StrCpy $AssocLastExtError "1"
          ${EndIf}
        ${EndIf}
      ${ElseIf} $R0 != $R8
      ${AndIf} $R2 == "1"
      ${AndIf} $R6 == "2"
      ${AndIf} $R0 == $R1
      ${AndIf} $AssocReadType != "2"
        ; Restore REG_EXPAND_SZ type flattened by a failed mid-way legacy APP_UNASSOCIATE.
        ClearErrors
        WriteRegExpandStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "" "$R0"
        ${If} ${Errors}
          StrCpy $AssocLastExtError "1"
        ${EndIf}
      ${EndIf}
    ${ElseIf} $R3 == "0"
    ${AndIf} $R2 == "1"
    ${AndIf} $R1 == ""
      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
    ${EndIf}
    ${If} $AssocLastExtError == "0"
      ${If} $R3 != "1"
      ${OrIf} $R0 != $R8
        ${If} $AssocKeepKeyPresent == "1"
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key"
          ClearErrors
        ${EndIf}
        ${If} $R5 == "1"
          StrCpy $AssocExtTouched "1"
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
          ClearErrors
        ${EndIf}
      ${EndIf}
      ${If} $AssocClearEmptyPresent == "1"
        StrCpy $AssocExtTouched "1"
        ClearErrors
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
        ClearErrors
      ${EndIf}
      ClearErrors
      ${If} $AssocExtTouched == "1"
      ${AndIf} $AssocKeepKeyPresent != "1"
      ${AndIf} $AssocKeepKeyWriteFailed != "1"
        DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $R8
  Pop $R9
FunctionEnd

!macro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT EXT FILECLASS
  Push $R0
  !insertmacro LOCALSR_LEGACY_UNINSTALLER_TOUCHES_EXT "${EXT}" $R0
  ${If} $R0 != "0"
    Pop $R0
    Push "${FILECLASS}"
    Push "${EXT}"
    Call LocalSRCancelledLegacyUninstallExt
  ${Else}
    Pop $R0
  ${EndIf}
!macroend

; After the legacy NSIS uninstaller succeeded, remove temporary `${FILECLASS}_backup` values
; and any explicit empty "" default that legacy APP_UNASSOCIATE wrote, while never discarding
; recovery data if reading failed, the extension still references `${FILECLASS}`, or clearing
; the empty default failed.
Function LocalSRPostLegacyUninstallExt
  Exch $R9 ; EXT
  Exch
  Exch $R8 ; FILECLASS
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $R1 "0"
  StrCpy $AssocExtTouched "0"
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
  StrCpy $AssocClearEmptyPresent $AssocReadState
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key"
  StrCpy $AssocKeepKeyPresent $AssocReadState
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
  StrCpy $R7 $AssocReadVal
  StrCpy $R5 $AssocReadState
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
  StrCpy $R2 $AssocReadState
  StrCpy $R4 $AssocReadVal
  StrCpy $R6 $AssocReadType
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
  StrCpy $R0 $AssocReadVal
  StrCpy $R3 $AssocReadState
  ${If} $R2 == "2"
  ${OrIf} $R3 == "2"
  ${OrIf} $R5 == "2"
  ${OrIf} $AssocKeepKeyPresent == "2"
  ${OrIf} $AssocClearEmptyPresent == "2"
    StrCpy $R1 "1"
  ${ElseIf} $R3 == "1"
    ${If} $R0 == $R8
      StrCpy $R1 "1"
    ${ElseIf} $R0 == ""
      ${If} $R5 != "1"
        !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R0
        ${If} $R0 != "1"
        ${OrIf} $R2 == "1"
        ${OrIf} $AssocKeepKeyPresent == "1"
        ${OrIf} $AssocClearEmptyPresent == "1"
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" ""
          ${If} ${Errors}
            StrCpy $R1 "1"
          ${Else}
            StrCpy $AssocExtTouched "1"
          ${EndIf}
        ${EndIf}
      ${ElseIf} $R7 == "2"
      ${AndIf} $AssocReadType != "2"
        ClearErrors
        WriteRegExpandStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "" ""
        ${If} ${Errors}
          StrCpy $R1 "1"
        ${EndIf}
      ${EndIf}
    ${ElseIf} $R0 != ""
    ${AndIf} $R2 == "1"
    ${AndIf} $R6 == "2"
    ${AndIf} $R0 == $R4
    ${AndIf} $AssocReadType != "2"
      ; Legacy APP_UNASSOCIATE used WriteRegStr; restore original REG_EXPAND_SZ value type.
      ClearErrors
      WriteRegExpandStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "" "$R0"
      ${If} ${Errors}
        StrCpy $R1 "1"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $R1 == "0"
    ${If} $AssocKeepKeyPresent == "1"
      ClearErrors
      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key"
    ${EndIf}
    ${If} $R5 == "1"
      StrCpy $AssocExtTouched "1"
      ClearErrors
      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
    ${EndIf}
    ${If} $AssocClearEmptyPresent == "1"
      StrCpy $AssocExtTouched "1"
      ClearErrors
      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
    ${EndIf}
    ${If} $R2 == "1"
      StrCpy $AssocExtTouched "1"
      ClearErrors
      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
    ${EndIf}
    ClearErrors
    ${If} $AssocExtTouched == "1"
    ${AndIf} $AssocKeepKeyPresent != "1"
    ${AndIf} $AssocKeepKeyWriteFailed != "1"
      DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9"
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $R8
  Pop $R9
FunctionEnd

!macro LOCALSR_POST_LEGACY_UNINSTALL_EXT EXT FILECLASS
  Push $R0
  !insertmacro LOCALSR_LEGACY_UNINSTALLER_TOUCHES_EXT "${EXT}" $R0
  ${If} $R0 != "0"
    Pop $R0
    Push "${FILECLASS}"
    Push "${EXT}"
    Call LocalSRPostLegacyUninstallExt
  ${Else}
    Pop $R0
  ${EndIf}
!macroend

; Before invoking a pre-0.8.4 NSIS uninstaller on a Default/Owner extension (e.g. .localsr-run),
; run the full Default install preflight (failing closed if `.${EXT}` or `${FILECLASS}` cannot be
; cleanly replaced, with zero WRP waiver on LocalSR's own extension), keep the existing LocalSR
; association intact so cancelling the uninstaller does not break the plugin, and mirror any newer
; third-party ProgID into `${FILECLASS}_backup` so legacy APP_UNASSOCIATE restores that handler.
Function LocalSRPreLegacyUninstallDefault
  Exch $R9 ; EXT
  Exch
  Exch $R8 ; FILECLASS
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $R4 $AssocRegisterError
  StrCpy $AssocRegisterError "0"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
  Push $R8
  Push $R9
  Call LocalSRPreflightInstallDefault
  ${If} $AssocRegisterError != "0"
    StrCpy $AssocPreUninstError "1"
  ${EndIf}
  StrCpy $AssocRegisterError $R4
  Push "$R8"
  Call LocalSRIsClassForeign
  ${If} $AssocClassForeign != "0"
    StrCpy $AssocPreUninstError "1"
  ${Else}
  ; Always inspect `.${EXT}` and record `${FILECLASS}_keep_empty` on pre-existing backup-less
  ; empty HKLM defaults even when an earlier extension already set `$AssocPreUninstError = "1"`,
  ; so `LOCALSR_ROLLBACK_LEGACY_UNINSTALL_ASSOC` never deletes an unrelated empty HKLM default.
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
  StrCpy $R0 $AssocReadVal
  StrCpy $R1 $AssocReadState
  StrCpy $R6 $AssocReadType
  !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
  StrCpy $R2 $AssocReadVal
  StrCpy $R3 $AssocReadState
  StrCpy $R7 $AssocReadType
  ${If} $R1 == "2"
  ${OrIf} $R3 == "2"
    StrCpy $AssocPreUninstError "1"
  ${ElseIf} $R1 == "0"
    ${If} $R3 == "1"
      ; Current default is unset; clear any stale backup before legacy APP_UNASSOCIATE runs so
      ; it does not resurrect an outdated or self-referencing ProgID.
      ClearErrors
      DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
      ${If} ${Errors}
        StrCpy $AssocPreUninstError "1"
      ${Else}
        ClearErrors
        DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9"
        ClearErrors
        !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R4
        ${If} $R4 == "1"
          ClearErrors
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty" "1"
          ${If} ${Errors}
            StrCpy $AssocPreUninstError "1"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${Else}
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
      ${If} $AssocReadState == "2"
        StrCpy $AssocPreUninstError "1"
      ${ElseIf} $AssocReadState != "1"
        !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R4
        StrCpy $R7 "${LOCALSR_CLASSES_ROOT}\.$R9"
        System::Call 'advapi32::RegOpenKeyExW(p R4, w R7, i 0, i 0x20019, *p .R5) i .R7'
        ${If} $R7 = 0
          System::Call 'advapi32::RegCloseKey(p R5)'
          ClearErrors
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key" "1"
          ${If} ${Errors}
            StrCpy $AssocKeepKeyWriteFailed "1"
            StrCpy $AssocPreUninstError "1"
          ${EndIf}
        ${ElseIf} $R7 = 2
          !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R4
          ${If} $R4 == "1"
            ClearErrors
            WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty" "1"
            ${If} ${Errors}
              StrCpy $AssocPreUninstError "1"
            ${EndIf}
          ${EndIf}
        ${Else}
          StrCpy $AssocPreUninstError "1"
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${ElseIf} $R1 == "1"
    ${If} $R0 != ""
    ${AndIf} $R0 != $R8
      ${If} $R3 == "1"
      ${AndIf} $R2 == $R0
      ${AndIf} $R7 == "2"
        StrCpy $R6 "2"
      ${EndIf}
      ClearErrors
      !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup" "$R0" $R6
      ${If} ${Errors}
        StrCpy $AssocPreUninstError "1"
      ${Else}
        ClearErrors
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
        ClearErrors
      ${EndIf}
    ${ElseIf} $R0 == ""
      ${If} $R3 == "1"
        ; Current default was explicitly cleared; remove any stale backup so legacy
        ; APP_UNASSOCIATE does not resurrect an outdated handler.
        ClearErrors
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
        ${If} ${Errors}
          StrCpy $AssocPreUninstError "1"
        ${Else}
          !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R4
          ${If} $R4 == "1"
            ClearErrors
            WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty" "1"
            ${If} ${Errors}
              StrCpy $AssocPreUninstError "1"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${Else}
        !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
        StrCpy $AssocClearEmptyPresent $AssocReadState
        !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key"
        ${If} $AssocReadState == "2"
        ${OrIf} $AssocClearEmptyPresent == "2"
          StrCpy $AssocPreUninstError "1"
        ${ElseIf} $AssocReadState == "1"
        ${OrIf} $AssocClearEmptyPresent == "1"
          ; `_keep_key` / `_clear_empty` already records that `"" = ""` came from an interrupted
          ; APP_UNASSOCIATE; keep that marker instead of converting to `_keep_empty`.
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
          ClearErrors
        ${Else}
          !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R4
          ${If} $R4 == "1"
            !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
            ${If} $AssocReadState == "2"
              StrCpy $AssocPreUninstError "1"
            ${Else}
              ${If} $AssocReadState == "1"
              ${AndIf} $AssocReadVal == "2"
                StrCpy $R6 "2"
              ${EndIf}
              ClearErrors
              WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty" "$R6"
              ${If} ${Errors}
                StrCpy $AssocKeepEmptyWriteFailed "1"
                StrCpy $AssocPreUninstError "1"
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${ElseIf} $R0 == $R8
      ${If} $R3 == "1"
      ${AndIf} $R2 != ""
      ${AndIf} $R2 != $R8
        ClearErrors
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
        ClearErrors
      ${Else}
        ${If} $R3 == "1"
        ${AndIf} $R2 == $R8
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
          ${If} ${Errors}
            StrCpy $AssocPreUninstError "1"
          ${EndIf}
        ${EndIf}
        !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R4
        ${If} $R4 == "1"
          !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key"
          StrCpy $AssocKeepKeyPresent $AssocReadState
          !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
          ${If} $AssocKeepKeyPresent == "2"
          ${OrIf} $AssocReadState == "2"
            StrCpy $AssocPreUninstError "1"
          ${ElseIf} $AssocKeepKeyPresent != "1"
          ${AndIf} $AssocReadState != "1"
            ClearErrors
            WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty" "1"
            ${If} ${Errors}
              StrCpy $AssocPreUninstError "1"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $R8
  Pop $R9
FunctionEnd

!macro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT EXT FILECLASS
  Push $R0
  !insertmacro LOCALSR_LEGACY_UNINSTALLER_TOUCHES_EXT "${EXT}" $R0
  ${If} $R0 != "0"
    Pop $R0
    Push "${FILECLASS}"
    Push "${EXT}"
    Call LocalSRPreLegacyUninstallDefault
  ${Else}
    Pop $R0
  ${EndIf}
!macroend

; Back up an existing registry subtree (`SRC_SUBKEY` -> `BAK_SUBKEY`) before replacing it so any
; mid-write failure restores the previous registration cleanly.
; Stack in: Push SRC_SUBKEY, Push BAK_SUBKEY; Stack out: "0" = absent, "1" = copied, "2" = error.
Function LocalSRBackupRegTree
  Exch $R9 ; BAK_SUBKEY
  Exch
  Exch $R8 ; SRC_SUBKEY
  Push $R2
  Push $R3
  Push $R5
  Push $R6
  Push $R7
  StrCpy $R2 "0"
  StrCpy $R3 "0"
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  ; Reuse an existing `.__localsr_bak` ONLY when both `__localsr_bak_in_flight == "1"` and
  ; `__localsr_bak_complete` ("0" = absent before transaction, "1" = copied before transaction)
  ; prove an earlier install or `LocalSRRestoreRegTree` has not yet committed or finished
  ; restoring; otherwise discard stale/partial `.__localsr_bak` and snapshot live `SRC_SUBKEY`.
  System::Call 'advapi32::RegOpenKeyExW(p R5, w R9, i 0, i 0x20019, *p .R6) i .R7'
  ${If} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R6)'
    !insertmacro LOCALSR_READ_REG_SZ "" "$R9" "__localsr_bak_in_flight"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "2"
      StrCpy $R3 "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      !insertmacro LOCALSR_READ_REG_SZ "" "$R9" "__localsr_bak_complete"
      ${If} $AssocReadState == "2"
        StrCpy $R2 "2"
        StrCpy $R3 "1"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal == "1"
        StrCpy $R2 "1"
        StrCpy $R3 "1"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal == "0"
        StrCpy $R2 "0"
        StrCpy $R3 "1"
      ${Else}
        ; `__localsr_bak_in_flight == "1"` without a valid `"0"`/`"1"` completion marker is an
        ; incomplete or partially-disposed LocalSR staging tree; delete it and re-snapshot `$R8`.
        ClearErrors
        DeleteRegKey SHCTX "$R9"
        System::Call 'advapi32::RegOpenKeyExW(p R5, w R9, i 0, i 0x20019, *p .R6) i .R7'
        ${If} $R7 = 0
          System::Call 'advapi32::RegCloseKey(p R6)'
          StrCpy $R2 "2"
          StrCpy $R3 "1"
        ${ElseIf} $R7 <> 2
          StrCpy $R2 "2"
          StrCpy $R3 "1"
        ${EndIf}
      ${EndIf}
    ${Else}
      !insertmacro LOCALSR_READ_REG_SZ "" "$R9" "__localsr_tx_committed"
      ${If} $AssocReadState == "2"
        StrCpy $R2 "2"
        StrCpy $R3 "1"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal == "1"
      ${Else}
        StrLen $R7 "${LOCALSR_CLASSES_ROOT}\"
        StrCpy $R6 "$R9" "" $R7
        Push "$R6"
        Call LocalSRIsNonInFlightBakForeign
        ${If} $AssocClassForeign != "0"
          StrCpy $R2 "2"
          StrCpy $R3 "1"
        ${EndIf}
      ${EndIf}
      ${If} $R3 == "0"
        ClearErrors
        DeleteRegKey SHCTX "$R9"
        System::Call 'advapi32::RegOpenKeyExW(p R5, w R9, i 0, i 0x20019, *p .R6) i .R7'
        ${If} $R7 = 0
          System::Call 'advapi32::RegCloseKey(p R6)'
          StrCpy $R2 "2"
          StrCpy $R3 "1"
        ${ElseIf} $R7 <> 2
          StrCpy $R2 "2"
          StrCpy $R3 "1"
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${ElseIf} $R7 <> 2
    StrCpy $R2 "2"
    StrCpy $R3 "1"
  ${EndIf}
  ${If} $R3 == "0"
    System::Call 'advapi32::RegOpenKeyExW(p R5, w R8, i 0, i 0x20019, *p .R6) i .R7'
    ${If} $R7 = 2
      System::Call 'advapi32::RegCreateKeyExW(p R5, w R9, i 0, p 0, i 0, i 0x2001f, p 0, *p .R3, p 0) i .R7'
      ${If} $R7 <> 0
        StrCpy $R2 "2"
      ${Else}
        System::Call 'advapi32::RegCloseKey(p R3)'
        ${If} $AssocLongInstDir != ""
          StrCpy $R6 "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\" $\"%1$\""
        ${Else}
          StrCpy $R6 "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
        ${EndIf}
        ClearErrors
        WriteRegStr SHCTX "$R9" "__localsr_bak_in_flight" "1"
        WriteRegStr SHCTX "$R9" "__localsr_bak_target_cmd" "$R6"
        WriteRegStr SHCTX "$R9" "__localsr_bak_complete" "0"
        ${If} ${Errors}
          ClearErrors
          DeleteRegValue SHCTX "$R9" "__localsr_bak_complete"
          ClearErrors
          DeleteRegKey SHCTX "$R9"
          ClearErrors
          StrCpy $R2 "2"
        ${Else}
          StrCpy $R2 "0"
        ${EndIf}
      ${EndIf}
    ${ElseIf} $R7 <> 0
      StrCpy $R2 "2"
    ${Else}
      System::Call 'advapi32::RegCreateKeyExW(p R5, w R9, i 0, p 0, i 0, i 0x2001f, p 0, *p .R3, p 0) i .R7'
      ${If} $R7 <> 0
        System::Call 'advapi32::RegCloseKey(p R6)'
        StrCpy $R2 "2"
      ${Else}
        ${If} $AssocLongInstDir != ""
          StrCpy $R2 "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\" $\"%1$\""
        ${Else}
          StrCpy $R2 "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
        ${EndIf}
        ; Publish `__localsr_bak_in_flight = "1"` and `__localsr_bak_target_cmd` BEFORE
        ; `SHCopyKeyW` copies any foreign tree into `$R9`.
        ClearErrors
        WriteRegStr SHCTX "$R9" "__localsr_bak_in_flight" "1"
        WriteRegStr SHCTX "$R9" "__localsr_bak_target_cmd" "$R2"
        ${If} ${Errors}
          System::Call 'advapi32::RegCloseKey(p R3)'
          System::Call 'advapi32::RegCloseKey(p R6)'
          ClearErrors
          DeleteRegKey SHCTX "$R9"
          ClearErrors
          StrCpy $R2 "2"
        ${Else}
          System::Call 'shlwapi::SHCopyKeyW(p R6, p 0, p R3, i 0) i .R7'
          System::Call 'advapi32::RegCloseKey(p R3)'
          System::Call 'advapi32::RegCloseKey(p R6)'
          ${If} $R7 <> 0
            ClearErrors
            DeleteRegValue SHCTX "$R9" "__localsr_bak_complete"
            ClearErrors
            DeleteRegKey SHCTX "$R9"
            ClearErrors
            StrCpy $R2 "2"
          ${Else}
            ClearErrors
            DeleteRegValue SHCTX "$R9" "__localsr_bak_live_cleared"
            ClearErrors
            DeleteRegValue SHCTX "$R9" "__localsr_bak_deleting_live"
            ClearErrors
            WriteRegStr SHCTX "$R9" "__localsr_bak_in_flight" "1"
            WriteRegStr SHCTX "$R9" "__localsr_bak_target_cmd" "$R2"
            WriteRegStr SHCTX "$R9" "__localsr_bak_complete" "1"
            ${If} ${Errors}
              ClearErrors
              DeleteRegValue SHCTX "$R9" "__localsr_bak_complete"
              ClearErrors
              DeleteRegKey SHCTX "$R9"
              ClearErrors
              StrCpy $R2 "2"
            ${Else}
              StrCpy $R2 "1"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  StrCpy $R9 $R2
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R3
  Pop $R2
  Pop $R8
  Exch $R9
FunctionEnd

; Roll back `DEST_SUBKEY` from `BAK_SUBKEY` when `HAD_PREV` == "1", or delete any partial
; newly created `DEST_SUBKEY` when `HAD_PREV` == "0". Retains `BAK_SUBKEY` if opening, recreating,
; or copying back `BAK_SUBKEY` fails so the recovery backup is never destroyed on a failed restore.
; Stack in: Push DEST_SUBKEY, Push BAK_SUBKEY, Push HAD_PREV.
!macro DEFINE_LOCALSR_RESTORE_REG_TREE_FN UN
Function ${UN}LocalSRRestoreRegTree
  Exch $R7 ; HAD_PREV
  Exch
  Exch $R9 ; BAK_SUBKEY
  Exch 2
  Exch $R8 ; DEST_SUBKEY
  Push $R2
  Push $R3
  Push $R5
  Push $R6
  StrCpy $R2 $R7
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  ${If} $R2 == "1"
    System::Call 'advapi32::RegOpenKeyExW(p R5, w R9, i 0, i 0x20019, *p .R6) i .R7'
    ${If} $R7 = 0
      ClearErrors
      WriteRegStr SHCTX "$R9" "__localsr_bak_deleting_live" "1"
      DeleteRegValue SHCTX "$R9" "__localsr_bak_live_cleared"
      ClearErrors
      DeleteRegKey SHCTX "$R8"
      System::Call 'advapi32::RegOpenKeyExW(p R5, w R8, i 0, i 0x20019, *p .R3) i .R7'
      ${If} $R7 = 0
        System::Call 'advapi32::RegCloseKey(p R3)'
        StrCpy $R7 5
      ${ElseIf} $R7 = 2
        System::Call 'advapi32::RegCreateKeyExW(p R5, w R8, i 0, p 0, i 0, i 0x2001f, p 0, *p .R3, p 0) i .R7'
        ${If} $R7 = 0
          ClearErrors
          WriteRegStr SHCTX "$R8" "__localsr_restore_in_flight" "1"
          ${If} ${Errors}
            StrCpy $R7 5
          ${Else}
            System::Call 'shlwapi::SHCopyKeyW(p R6, p 0, p R3, i 0) i .R7'
          ${EndIf}
          System::Call 'advapi32::RegCloseKey(p R3)'
        ${EndIf}
      ${EndIf}
      System::Call 'advapi32::RegCloseKey(p R6)'
      ${If} $R7 = 0
        ClearErrors
        DeleteRegKey SHCTX "$R8\__ext_wal"
        ClearErrors
        DeleteRegValue SHCTX "$R8" "__localsr_tx_committed"
        ClearErrors
        DeleteRegValue SHCTX "$R8" "__localsr_bak_target_cmd"
        ClearErrors
        DeleteRegValue SHCTX "$R8" "__localsr_bak_live_cleared"
        ClearErrors
        DeleteRegValue SHCTX "$R8" "__localsr_bak_deleting_live"
        ClearErrors
        DeleteRegValue SHCTX "$R8" "__localsr_bak_in_flight"
        ${IfNot} ${Errors}
          ClearErrors
          DeleteRegValue SHCTX "$R8" "__localsr_bak_complete"
          ${IfNot} ${Errors}
            ClearErrors
            DeleteRegValue SHCTX "$R8" "__localsr_restore_in_flight"
            ClearErrors
            !insertmacro LOCALSR_READ_REG_SZ "${UN}" "$R8" "__localsr_restore_in_flight"
            ${If} $AssocReadState == "0"
            ${AndIf} $AssocKeepClassBakOnRestoreFail != "1"
              ClearErrors
              DeleteRegKey SHCTX "$R9\__ext_wal"
              ClearErrors
              DeleteRegValue SHCTX "$R9" "__localsr_bak_complete"
              ClearErrors
              DeleteRegKey SHCTX "$R9"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${Else}
    ClearErrors
    DeleteRegKey SHCTX "$R8"
    System::Call 'advapi32::RegOpenKeyExW(p R5, w R8, i 0, i 0x20019, *p .R3) i .R7'
    ${If} $R7 = 0
      System::Call 'advapi32::RegCloseKey(p R3)'
    ${ElseIf} $R7 = 2
    ${AndIf} $AssocKeepClassBakOnRestoreFail != "1"
      ClearErrors
      DeleteRegKey SHCTX "$R9\__ext_wal"
      ClearErrors
      DeleteRegValue SHCTX "$R9" "__localsr_bak_complete"
      ClearErrors
      DeleteRegKey SHCTX "$R9"
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R6
  Pop $R5
  Pop $R3
  Pop $R2
  Pop $R8
  Pop $R7
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_RESTORE_REG_TREE_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_RESTORE_REG_TREE_FN "un."
!endif

!macro LOCALSR_RESTORE_SAVED_VALUE_UN UN SUBKEY VALNAME ORIG_STATE ORIG_VAL ORIG_TYPE
  ClearErrors
  ${If} ${ORIG_STATE} == "1"
    !insertmacro LOCALSR_WRITE_REG_TYPED "${SUBKEY}" "${VALNAME}" "${ORIG_VAL}" ${ORIG_TYPE}
  ${ElseIf} ${ORIG_STATE} == "0"
    DeleteRegValue SHCTX "${SUBKEY}" "${VALNAME}"
  ${EndIf}
  ClearErrors
  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${SUBKEY}" "${VALNAME}"
  ${If} ${ORIG_STATE} == "0"
    ${If} $AssocReadState != "0"
      StrCpy $AssocKeepClassBakOnRestoreFail "1"
    ${EndIf}
  ${ElseIf} ${ORIG_STATE} == "1"
    ${If} $AssocReadState != "1"
    ${OrIf} $AssocReadVal != "${ORIG_VAL}"
    ${OrIf} $AssocReadType != "${ORIG_TYPE}"
      StrCpy $AssocKeepClassBakOnRestoreFail "1"
    ${EndIf}
  ${Else}
    StrCpy $AssocKeepClassBakOnRestoreFail "1"
  ${EndIf}
  ClearErrors
!macroend

!macro LOCALSR_RESTORE_SAVED_VALUE SUBKEY VALNAME ORIG_STATE ORIG_VAL ORIG_TYPE
  !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "" "${SUBKEY}" "${VALNAME}" ${ORIG_STATE} "${ORIG_VAL}" ${ORIG_TYPE}
!macroend

; Preflight Open-With installation without mutating or deleting any existing key:
; requires `KEY_SET_VALUE | KEY_CREATE_SUB_KEY` (0x0006) on `Software\Classes`, `Applications`,
; and `Software\Classes\LocalSR.__preserved` (when present), full recursive `0x00030019`
; (`DELETE | KEY_READ`) across the live `Applications\${MAINBINARYNAME}.exe` subtree (backing up
; any foreign live subtree into WOW64-shared `Software\Classes\LocalSR.__preserved` for restore on
; uninstall), and `0x0003001f` (`DELETE | KEY_READ | KEY_SET_VALUE | KEY_CREATE_SUB_KEY`) across
; `.__localsr_bak` and `LocalSR.__preserved` staging subtrees.
Function LocalSRPreflightInstallOpenWith
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $R3 "0"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}" $R3
  !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\Applications" $R3
  !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved" $R3
  !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications" $R3
  StrCpy $R4 $AssocOwnedCleanupError
  StrCpy $AssocOwnedCleanupError "0"
  StrCpy $AssocPreflightTreeSam 0x00030019
  Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
  Call LocalSRPreflightDeleteTree
  StrCpy $AssocPreflightTreeSam 0x0003001f
  Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
  Call LocalSRPreflightDeleteTree
  Push "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications\${MAINBINARYNAME}.exe"
  Call LocalSRPreflightDeleteTree
  StrCpy $AssocPreflightTreeSam 0x00010009
  ${If} $AssocOwnedCleanupError != "0"
    StrCpy $R3 "1"
  ${EndIf}
  StrCpy $AssocOwnedCleanupError $R4
  ${If} $R3 == "0"
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_in_flight"
    ${If} $AssocReadState == "2"
      StrCpy $R3 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_complete"
    ${If} $AssocReadState == "2"
      StrCpy $R3 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_tx_committed"
    ${If} $AssocReadState == "2"
      StrCpy $R3 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd"
    ${If} $AssocReadState == "2"
      StrCpy $R3 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_live_cleared"
    ${If} $AssocReadState == "2"
      StrCpy $R3 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_deleting_live"
    ${If} $AssocReadState == "2"
      StrCpy $R3 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications\${MAINBINARYNAME}.exe" "__localsr_preserved_owner_cmd"
    ${If} $AssocReadState == "2"
      StrCpy $R3 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\Applications\${MAINBINARYNAME}.exe" "__localsr_preserved_ready"
    ${If} $AssocReadState == "2"
      StrCpy $R3 "1"
    ${EndIf}
    Push "Applications\${MAINBINARYNAME}.exe"
    Call LocalSRIsClassForeign
    ${If} $AssocClassForeign == "2"
      StrCpy $R3 "1"
    ${EndIf}
    Push "Applications\${MAINBINARYNAME}.exe.__localsr_bak"
    Call LocalSRIsNonInFlightBakForeign
    ${If} $AssocClassForeign != "0"
      StrCpy $R3 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R3 != "0"
    StrCpy $AssocOpenWithFailed "1"
    StrCpy $AssocRegisterError "1"
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
FunctionEnd

; Register LocalSR as an "Open with" candidate without modifying any extension's default ProgID,
; Explorer Type description, or icon. Backs up any prior `Applications\${MAINBINARYNAME}.exe`
; subtree before replacement so mid-write or later Phase-2 failures roll back cleanly without
; relying on `shell\open\command` ownership checks.
Function LocalSRRegisterOpenWithApp
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $AssocOpenWithFailed "0"
  StrCpy $AssocOpenWithBakState ""
  Call LocalSRPreflightInstallOpenWith
  ${If} $AssocOpenWithFailed == "0"
    StrCpy $R3 "0"
    Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
    Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
    Call LocalSRBackupRegTree
    Pop $R4
    ${If} $R4 == "2"
      StrCpy $R3 "1"
    ${Else}
      StrCpy $AssocOpenWithBakState $R4
      ClearErrors
      WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd" "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\" $\"%1$\""
      WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_deleting_live" "1"
      ${If} ${Errors}
        StrCpy $R3 "1"
      ${Else}
        !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
        ClearErrors
        DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
        System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe", i 0, i 0x20019, *p .R6) i .R7'
        ${If} $R7 = 0
          System::Call 'advapi32::RegCloseKey(p R6)'
          StrCpy $R3 "1"
        ${ElseIf} $R7 <> 2
          StrCpy $R3 "1"
        ${Else}
          ClearErrors
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_live_cleared" "1"
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe\shell\open\command" "" "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\" $\"%1$\""
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe\shell\open" "" "Open with ${PRODUCTNAME}"
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe\DefaultIcon" "" "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\",0"
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe" "FriendlyAppName" "${PRODUCTNAME}"
          ${If} ${Errors}
            StrCpy $R3 "1"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
    ${If} $R3 != "0"
      StrCpy $AssocOpenWithFailed "1"
      StrCpy $AssocRegisterError "1"
      ${If} $AssocDeferOpenWithCommit != "1"
      ${AndIf} $AssocOpenWithBakState != ""
        StrCpy $AssocKeepClassBakOnRestoreFail "0"
        Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
        Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
        Push $AssocOpenWithBakState
        Call LocalSRRestoreRegTree
        StrCpy $AssocOpenWithBakState ""
      ${EndIf}
    ${ElseIf} $AssocDeferOpenWithCommit != "1"
      !insertmacro LOCALSR_PRESERVE_FOREIGN_BAK "Applications\${MAINBINARYNAME}.exe" "" ""
      ${If} $AssocRegisterError != "0"
        StrCpy $AssocOpenWithFailed "1"
        ${If} $AssocOpenWithBakState != ""
          StrCpy $AssocKeepClassBakOnRestoreFail "0"
          Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
          Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
          Push $AssocOpenWithBakState
          Call LocalSRRestoreRegTree
          StrCpy $AssocOpenWithBakState ""
        ${EndIf}
      ${Else}
        ClearErrors
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_complete"
        ClearErrors
        DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
        !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
        System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
        ${If} $R7 = 0
          System::Call 'advapi32::RegCloseKey(p R6)'
          StrCpy $AssocOpenWithFailed "1"
          StrCpy $AssocRegisterError "1"
        ${ElseIf} $R7 <> 2
          StrCpy $AssocOpenWithFailed "1"
          StrCpy $AssocRegisterError "1"
        ${EndIf}
        ClearErrors
        StrCpy $AssocOpenWithBakState ""
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
FunctionEnd

!macro LOCALSR_REGISTER_OPENWITH_APP
  Call LocalSRRegisterOpenWithApp
!macroend

!macro DEFINE_LOCALSR_DISPOSE_COMMITTED_OPENWITH_BAK_FN UN
Function ${UN}LocalSRDisposeCommittedOpenWithBak
  Push $R5
  Push $R6
  Push $R7
  ClearErrors
  DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_complete"
  ClearErrors
  DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
  ${If} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R6)'
    StrCpy $AssocOpenWithFailed "1"
    StrCpy $AssocRegisterError "1"
  ${ElseIf} $R7 <> 2
    StrCpy $AssocOpenWithFailed "1"
    StrCpy $AssocRegisterError "1"
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_DISPOSE_COMMITTED_OPENWITH_BAK_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_DISPOSE_COMMITTED_OPENWITH_BAK_FN "un."
!endif

!macro DEFINE_LOCALSR_RECOVER_UNCOMMITTED_OPENWITH_FN UN
Function ${UN}LocalSRRecoverUncommittedOpenWith
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push $R8
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
  ${If} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R6)'
    StrCpy $R2 "0"
    StrCpy $R4 ""
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_in_flight"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_complete"
      ${If} $AssocReadState == "2"
        StrCpy $R2 "1"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal == "0"
        StrCpy $R4 "0"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal == "1"
        StrCpy $R4 "1"
      ${EndIf}
    ${EndIf}
    ${If} $R2 == "0"
      ${If} $R4 != ""
        StrCpy $R3 "0"
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd"
        ${If} $AssocReadState == "2"
          StrCpy $R2 "1"
        ${Else}
          StrCpy $R8 $AssocReadVal
          StrCpy $AssocRecoveryTargetCmd "$R8"
          Push "Applications\${MAINBINARYNAME}.exe"
          Call ${UN}LocalSRIsClassForeign
          StrCpy $AssocRecoveryTargetCmd ""
          ${If} $AssocClassForeign == "2"
            StrCpy $R2 "1"
          ${ElseIf} $AssocClassForeign == "1"
            ${If} $R4 == "0"
              StrCpy $R3 "1"
            ${Else}
              !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_live_cleared"
              ${If} $AssocReadState == "2"
                StrCpy $R2 "1"
              ${ElseIf} $AssocReadState == "1"
              ${AndIf} $AssocReadVal == "1"
                StrCpy $R3 "1"
              ${Else}
                !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_deleting_live"
                ${If} $AssocReadState == "2"
                  StrCpy $R2 "1"
                ${ElseIf} $AssocReadState != "1"
                ${OrIf} $AssocReadVal != "1"
                  StrCpy $R3 "1"
                ${Else}
                  Push "Applications\${MAINBINARYNAME}.exe.__localsr_bak"
                  Call ${UN}LocalSRIsClassForeign
                  ${If} $AssocClassForeign == "2"
                    StrCpy $R2 "1"
                  ${ElseIf} $AssocClassForeign == "0"
                    StrCpy $R3 "1"
                  ${Else}
                    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe\shell\open\command" ""
                    ${If} $AssocReadState == "2"
                      StrCpy $R2 "1"
                    ${ElseIf} $AssocReadState == "1"
                    ${AndIf} $AssocReadVal != ""
                      StrCpy $R6 $AssocReadVal
                      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak\shell\open\command" ""
                      ${If} $AssocReadState == "2"
                        StrCpy $R2 "1"
                      ${ElseIf} $AssocReadVal != "$R6"
                        StrCpy $R3 "1"
                      ${EndIf}
                    ${EndIf}
                  ${EndIf}
                ${EndIf}
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
        ${If} $R2 == "0"
          ${If} $R3 == "1"
            ; Another application registered `Applications\localsr-next.exe` after the interrupted
            ; install; preserve the newer foreign registration and dispose the stale backup.
            ClearErrors
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_complete"
            ClearErrors
            DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
          ${Else}
            StrCpy $AssocKeepClassBakOnRestoreFail "0"
            Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
            Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
            Push $R4
            Call ${UN}LocalSRRestoreRegTree
          ${EndIf}
        ${EndIf}
      ${Else}
        Push "Applications\${MAINBINARYNAME}.exe.__localsr_bak"
        Call ${UN}LocalSRIsNonInFlightBakForeign
        ${If} $AssocClassForeign != "0"
          StrCpy $R2 "1"
        ${Else}
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_complete"
          ClearErrors
          DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
        ${EndIf}
      ${EndIf}
    ${EndIf}
    !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
    System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
    ${If} $R7 = 0
      System::Call 'advapi32::RegCloseKey(p R6)'
      StrCpy $R2 "1"
    ${ElseIf} $R7 <> 2
      StrCpy $R2 "1"
    ${EndIf}
    ${If} $R2 != "0"
      StrCpy $AssocOpenWithFailed "1"
      StrCpy $AssocRegisterError "1"
    ${EndIf}
  ${ElseIf} $R7 <> 2
    StrCpy $AssocOpenWithFailed "1"
    StrCpy $AssocRegisterError "1"
  ${EndIf}
  ClearErrors
  Pop $R8
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_RECOVER_UNCOMMITTED_OPENWITH_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_RECOVER_UNCOMMITTED_OPENWITH_FN "un."
!endif

Function LocalSRFinalizeOpenWithApp
  ${If} $AssocOpenWithBakState != ""
    ${If} $AssocRegisterError != "0"
    ${OrIf} $AssocOpenWithFailed != "0"
      StrCpy $AssocKeepClassBakOnRestoreFail "0"
      Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
      Push "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
      Push $AssocOpenWithBakState
      Call LocalSRRestoreRegTree
    ${ElseIf} $AssocDefaultCommitBakError != "0"
      StrCpy $AssocOpenWithFailed "1"
      StrCpy $AssocRegisterError "1"
    ${Else}
      Call LocalSRDisposeCommittedOpenWithBak
    ${EndIf}
    StrCpy $AssocOpenWithBakState ""
  ${ElseIf} $AssocDefaultCommitBakError != "0"
    StrCpy $AssocRegisterError "1"
  ${EndIf}
  StrCpy $AssocDeferOpenWithCommit "0"
FunctionEnd

!macro LOCALSR_FINALIZE_OPENWITH_APP
  Call LocalSRFinalizeOpenWithApp
!macroend

!macro LOCALSR_REGISTER_OPENWITH_EXT EXT
  ${If} $AssocOpenWithFailed == "0"
    ClearErrors
    WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe\SupportedTypes" ".${EXT}" ""
    ${If} ${Errors}
      StrCpy $AssocOpenWithFailed "1"
      StrCpy $AssocRegisterError "1"
    ${EndIf}
    ClearErrors
  ${EndIf}
!macroend

!macro LOCALSR_UNREGISTER_OPENWITH_APP_IMPL UN
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $R3 "0"
  Push "Applications\${MAINBINARYNAME}.exe"
  Call ${UN}LocalSRIsClassForeign
  StrCpy $R4 $AssocClassForeign
  ${If} $R4 == "2"
    StrCpy $AssocAnyCleanupError "1"
  ${ElseIf} $R4 == "0"
    ClearErrors
    DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe"
    !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
    System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe", i 0, i 0x20019, *p .R6) i .R7'
    ${If} $R7 = 0
      System::Call 'advapi32::RegCloseKey(p R6)'
      StrCpy $AssocAnyCleanupError "1"
    ${ElseIf} $R7 <> 2
      StrCpy $AssocAnyCleanupError "1"
    ${Else}
      StrCpy $R3 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R4 == "0"
  ${AndIf} $R3 == "1"
    Push "Applications\${MAINBINARYNAME}.exe"
    Push "1"
    Call ${UN}LocalSRRestorePreservedForeignClass
  ${ElseIf} $R4 == "1"
    Push "Applications\${MAINBINARYNAME}.exe"
    Push "0"
    Call ${UN}LocalSRRestorePreservedForeignClass
  ${EndIf}
  Push "$R4"
  Push "Applications\${MAINBINARYNAME}.exe.__localsr_bak"
  Call ${UN}LocalSRIsBakOwnedForCleanup
  ${If} $AssocBakCleanupAction == "2"
    StrCpy $AssocAnyCleanupError "1"
  ${ElseIf} $AssocBakCleanupAction == "1"
    ClearErrors
    DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak"
    !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
    System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
    ${If} $R7 = 0
      System::Call 'advapi32::RegCloseKey(p R6)'
      StrCpy $AssocAnyCleanupError "1"
    ${ElseIf} $R7 <> 2
      StrCpy $AssocAnyCleanupError "1"
    ${EndIf}
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
!macroend

!macro LOCALSR_UNREGISTER_OPENWITH_APP
  !insertmacro LOCALSR_UNREGISTER_OPENWITH_APP_IMPL ""
!macroend

!macro LOCALSR_UN_UNREGISTER_OPENWITH_APP
  !insertmacro LOCALSR_UNREGISTER_OPENWITH_APP_IMPL "${LOCALSR_UN_PREFIX}"
!macroend

; Read-only preflight for a Default/Owner association (`.${EXT}` -> `${FILECLASS}`):
; verifies `0x0006` writability on `Software\Classes` and `.${EXT}`, valid string types on any
; existing `""`, `_backup`, and `_keep_empty` values, and full recursive `0x00010009` deletability
; across `Software\Classes\${FILECLASS}` BEFORE any association in Section Install is mutated.
Function LocalSRPreflightInstallDefault
  Exch $R9 ; EXT
  Exch
  Exch $R8 ; FILECLASS
  Push $R2
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $R2 "0"
  !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}" $R2
  !insertmacro LOCALSR_CHECK_KEY_WRITABLE_OR_ABSENT R5 "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved" $R2
  ${If} $R2 == "0"
    System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\.$R9", i 0, i 0x0006, *p .R6) i .R7'
    ${If} $R7 = 0
      System::Call 'advapi32::RegCloseKey(p R6)'
    ${ElseIf} $R7 <> 2
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    StrCpy $R4 $AssocOwnedCleanupError
    StrCpy $AssocOwnedCleanupError "0"
    StrCpy $AssocPreflightTreeSam 0x00030019
    Push "${LOCALSR_CLASSES_ROOT}\$R8"
    Call LocalSRPreflightDeleteTree
    StrCpy $AssocPreflightTreeSam 0x0003001f
    Push "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak"
    Call LocalSRPreflightDeleteTree
    Push "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8"
    Call LocalSRPreflightDeleteTree
    StrCpy $AssocPreflightTreeSam 0x00010009
    ${If} $AssocOwnedCleanupError != "0"
      StrCpy $R2 "1"
    ${EndIf}
    StrCpy $AssocOwnedCleanupError $R4
  ${EndIf}
  ${If} $R2 == "0"
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_in_flight"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_complete"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "ready"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "key_existed"
      ${If} $AssocReadState != "1"
        StrCpy $R2 "1"
      ${ElseIf} $AssocReadVal != "0"
      ${AndIf} $AssocReadVal != "1"
        StrCpy $R2 "1"
      ${EndIf}
    ${Else}
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "key_existed"
      ${If} $AssocReadState == "2"
        StrCpy $R2 "1"
      ${EndIf}
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "def_val"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "bak_val"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "ke_val"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "kk_val"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "ce_val"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_target_cmd"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_live_cleared"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_deleting_live"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_owner_cmd"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ext_type"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\LocalSR.__preserved\$R8" "__localsr_preserved_ready"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${EndIf}
    Push "$R8"
    Call LocalSRIsClassForeign
    ${If} $AssocClassForeign == "2"
      StrCpy $R2 "1"
    ${EndIf}
    Push "$R8.__localsr_bak"
    Call LocalSRIsNonInFlightBakForeign
    ${If} $AssocClassForeign != "0"
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 != "0"
    StrCpy $AssocRegisterError "1"
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R2
  Pop $R8
  Pop $R9
FunctionEnd

!macro LOCALSR_PREFLIGHT_INSTALL_DEFAULT EXT FILECLASS
  Push "${FILECLASS}"
  Push "${EXT}"
  Call LocalSRPreflightInstallDefault
!macroend

; Associate an extension owned by LocalSR (e.g. .localsr-run), backing up any existing
; `${FILECLASS}` subtree and `.${EXT}` values before replacement so any mid-write failure
; restores the prior association intact instead of leaving `.${EXT}` pointing to a broken ProgID.
!macro LOCALSR_ASSOCIATE_DEFAULT EXT FILECLASS DESCRIPTION ICON COMMANDTEXT COMMAND
  Push $R0
  Push $R1
  Push $R2
  Push $R5
  Push $R6
  Push $R7
  StrCpy $AssocClassBakState ""
  StrCpy $AssocDefaultRollbackReady "0"
  StrCpy $AssocDefaultFreshUnreadyBak "0"
  StrCpy $R2 $AssocRegisterError
  StrCpy $AssocRegisterError "0"
  !insertmacro LOCALSR_PREFLIGHT_INSTALL_DEFAULT "${EXT}" "${FILECLASS}"
  StrCpy $R0 $AssocRegisterError
  StrCpy $AssocRegisterError $R2
  StrCpy $R2 $R0
  ${If} $R2 == "0"
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.${EXT}" ""
    StrCpy $AssocDefOrigVal $AssocReadVal
    StrCpy $AssocDefOrigState $AssocReadState
    StrCpy $AssocDefOrigType $AssocReadType
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_backup"
    StrCpy $AssocBakOrigVal $AssocReadVal
    StrCpy $AssocBakOrigState $AssocReadState
    StrCpy $AssocBakOrigType $AssocReadType
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_empty"
    StrCpy $AssocKeOrigVal $AssocReadVal
    StrCpy $AssocKeOrigState $AssocReadState
    StrCpy $AssocKeOrigType $AssocReadType
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_key"
    StrCpy $AssocKkOrigVal $AssocReadVal
    StrCpy $AssocKkOrigState $AssocReadState
    StrCpy $AssocKkOrigType $AssocReadType
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_clear_empty"
    StrCpy $AssocCeOrigVal $AssocReadVal
    StrCpy $AssocCeOrigState $AssocReadState
    StrCpy $AssocCeOrigType $AssocReadType
    ${If} $AssocDefOrigState == "2"
    ${OrIf} $AssocBakOrigState == "2"
    ${OrIf} $AssocKeOrigState == "2"
    ${OrIf} $AssocKkOrigState == "2"
    ${OrIf} $AssocCeOrigState == "2"
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    StrCpy $AssocOrigKeyExisted "0"
    !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
    System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\.${EXT}", i 0, i 0x20019, *p .R6) i .R7'
    ${If} $R7 = 0
      System::Call 'advapi32::RegCloseKey(p R6)'
      StrCpy $AssocOrigKeyExisted "1"
    ${ElseIf} $R7 <> 2
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    Push "${LOCALSR_CLASSES_ROOT}\${FILECLASS}"
    Push "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak"
    Call LocalSRBackupRegTree
    Pop $AssocClassBakState
    ${If} $AssocClassBakState == "2"
      StrCpy $AssocClassBakState ""
      StrCpy $R2 "1"
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    ; Couple `.${EXT}` pre-transaction state with `${FILECLASS}.__localsr_bak` (`__ext_wal`) so an
    ; interrupted retry whose ProgID write fails restores `.${EXT}` to its true pre-transaction
    ; state instead of leaving `.${EXT}` pointing to a deleted ProgID.
    StrCpy $R0 $AssocDefOrigState
    StrCpy $R1 $AssocDefOrigVal
    StrCpy $R5 $AssocDefOrigType
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "ready"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "key_existed"
      ${If} $AssocReadState != "1"
        StrCpy $R2 "1"
      ${ElseIf} $AssocReadVal != "0"
      ${AndIf} $AssocReadVal != "1"
        StrCpy $R2 "1"
      ${Else}
        StrCpy $AssocOrigKeyExisted $AssocReadVal
      ${EndIf}
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "def_val"
      StrCpy $AssocDefOrigState $AssocReadState
      StrCpy $AssocDefOrigVal $AssocReadVal
      StrCpy $AssocDefOrigType $AssocReadType
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "bak_val"
      StrCpy $AssocBakOrigState $AssocReadState
      StrCpy $AssocBakOrigVal $AssocReadVal
      StrCpy $AssocBakOrigType $AssocReadType
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "ke_val"
      StrCpy $AssocKeOrigState $AssocReadState
      StrCpy $AssocKeOrigVal $AssocReadVal
      StrCpy $AssocKeOrigType $AssocReadType
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "kk_val"
      StrCpy $AssocKkOrigState $AssocReadState
      StrCpy $AssocKkOrigVal $AssocReadVal
      StrCpy $AssocKkOrigType $AssocReadType
      !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "ce_val"
      StrCpy $AssocCeOrigState $AssocReadState
      StrCpy $AssocCeOrigVal $AssocReadVal
      StrCpy $AssocCeOrigType $AssocReadType
      ${If} $AssocDefOrigState == "2"
      ${OrIf} $AssocBakOrigState == "2"
      ${OrIf} $AssocKeOrigState == "2"
      ${OrIf} $AssocKkOrigState == "2"
      ${OrIf} $AssocCeOrigState == "2"
        StrCpy $R2 "1"
      ${EndIf}
      ${If} $R2 == "0"
        ${If} $R0 == "1"
        ${AndIf} $R1 != ""
        ${AndIf} $R1 != "${FILECLASS}"
        ${AndIf} $R1 != $AssocDefOrigVal
          ; Another application reassigned `.${EXT}` after the interrupted install; preserve the
          ; newer third-party default in both memory and `__ext_wal`.
          StrCpy $AssocOrigKeyExisted "1"
          StrCpy $AssocDefOrigState "1"
          StrCpy $AssocDefOrigVal $R1
          StrCpy $AssocDefOrigType $R5
          StrCpy $AssocKeOrigState "0"
          StrCpy $AssocKeOrigVal ""
          StrCpy $AssocKkOrigState "0"
          StrCpy $AssocKkOrigVal ""
          StrCpy $AssocCeOrigState "0"
          StrCpy $AssocCeOrigVal ""
          ClearErrors
          !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "def_val" "$AssocDefOrigVal" $AssocDefOrigType
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "key_existed" "1"
          ${If} ${Errors}
            StrCpy $R2 "1"
          ${Else}
            ClearErrors
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "ke_val"
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "kk_val"
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "ce_val"
            ClearErrors
            StrCpy $AssocDefaultRollbackReady "1"
          ${EndIf}
        ${Else}
          StrCpy $AssocDefaultRollbackReady "1"
        ${EndIf}
      ${EndIf}
    ${Else}
      StrCpy $AssocDefaultFreshUnreadyBak "1"
      !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
      ClearErrors
      DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal"
      System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal", i 0, i 0x20019, *p .R6) i .R7'
      ${If} $R7 = 0
        System::Call 'advapi32::RegCloseKey(p R6)'
        StrCpy $R2 "1"
      ${ElseIf} $R7 <> 2
        StrCpy $R2 "1"
      ${Else}
        ClearErrors
        WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "key_existed" "$AssocOrigKeyExisted"
        ${If} $AssocDefOrigState == "1"
          !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "def_val" "$AssocDefOrigVal" $AssocDefOrigType
        ${EndIf}
        ${If} $AssocBakOrigState == "1"
          !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "bak_val" "$AssocBakOrigVal" $AssocBakOrigType
        ${EndIf}
        ${If} $AssocKeOrigState == "1"
          !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "ke_val" "$AssocKeOrigVal" $AssocKeOrigType
        ${EndIf}
        ${If} $AssocKkOrigState == "1"
          !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "kk_val" "$AssocKkOrigVal" $AssocKkOrigType
        ${EndIf}
        ${If} $AssocCeOrigState == "1"
          !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "ce_val" "$AssocCeOrigVal" $AssocCeOrigType
        ${EndIf}
        ${If} ${Errors}
          StrCpy $R2 "1"
        ${Else}
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak" "__localsr_bak_target_cmd" `${COMMAND}`
          WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak\__ext_wal" "ready" "1"
          ${If} ${Errors}
            StrCpy $R2 "1"
          ${Else}
            StrCpy $AssocDefaultFreshUnreadyBak "0"
            StrCpy $AssocDefaultRollbackReady "1"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
    ClearErrors
    WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak" "__localsr_bak_deleting_live" "1"
    ${If} ${Errors}
      StrCpy $R2 "1"
    ${Else}
      ClearErrors
      DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}"
      System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\${FILECLASS}", i 0, i 0x20019, *p .R6) i .R7'
      ${If} $R7 = 0
        System::Call 'advapi32::RegCloseKey(p R6)'
        StrCpy $R2 "1"
      ${ElseIf} $R7 <> 2
        StrCpy $R2 "1"
      ${Else}
        ClearErrors
        WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak" "__localsr_bak_live_cleared" "1"
        WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}\shell\open\command" "" `${COMMAND}`
        WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}\shell\open" "" `${COMMANDTEXT}`
        WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}\shell" "" "open"
        WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}\DefaultIcon" "" `${ICON}`
        WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\${FILECLASS}" "" `${DESCRIPTION}`
        ${If} ${Errors}
          StrCpy $R2 "1"
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $R2 == "0"
    ${If} $AssocDefOrigState == "1"
    ${AndIf} $AssocDefOrigVal != ""
    ${AndIf} $AssocDefOrigVal != "${FILECLASS}"
      StrCpy $R1 $AssocDefOrigType
      ${If} $AssocBakOrigState == "1"
      ${AndIf} $AssocBakOrigVal == $AssocDefOrigVal
      ${AndIf} $AssocBakOrigType == "2"
        StrCpy $R1 "2"
      ${EndIf}
      ClearErrors
      !insertmacro LOCALSR_WRITE_REG_TYPED "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_backup" "$AssocDefOrigVal" $R1
      ${If} ${Errors}
        StrCpy $R2 "1"
      ${Else}
        ClearErrors
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_empty"
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_key"
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_clear_empty"
        ClearErrors
      ${EndIf}
    ${Else}
      ${If} $AssocBakOrigState == "1"
        ${If} $AssocDefOrigVal != "${FILECLASS}"
        ${OrIf} $AssocBakOrigVal == "${FILECLASS}"
        ${OrIf} $AssocBakOrigVal == ""
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_backup"
          ClearErrors
          !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_backup"
          ${If} $AssocReadState != "0"
            StrCpy $R2 "1"
          ${EndIf}
        ${Else}
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_empty"
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_key"
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_clear_empty"
          ClearErrors
        ${EndIf}
      ${EndIf}
      ${If} $R2 == "0"
        ${If} $AssocDefOrigState == "0"
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_empty"
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_clear_empty"
          ClearErrors
          ${If} $AssocOrigKeyExisted == "1"
          ${AndIf} $AssocBakOrigState == "0"
          ${AndIf} $AssocCeOrigState == "0"
            ClearErrors
            WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_key" "1"
            ${If} ${Errors}
              StrCpy $R2 "1"
            ${EndIf}
          ${Else}
            ClearErrors
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_key"
            ClearErrors
          ${EndIf}
        ${ElseIf} $AssocDefOrigState == "1"
        ${AndIf} $AssocDefOrigVal == ""
          ; Preserve pre-existing HKLM empty "" defaults ONLY when none of `${FILECLASS}_backup`,
          ; `${FILECLASS}_keep_key`, or `${FILECLASS}_clear_empty` existed; empty defaults
          ; accompanied by `_keep_key` or `_clear_empty` came from an interrupted APP_UNASSOCIATE.
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_clear_empty"
          ClearErrors
          ${If} $AssocKkOrigState == "1"
          ${AndIf} $AssocBakOrigState == "0"
            ClearErrors
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_empty"
            ClearErrors
          ${ElseIf} $AssocCeOrigState == "1"
          ${AndIf} $AssocBakOrigState == "0"
            ClearErrors
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_key"
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_empty"
            ClearErrors
          ${Else}
            ClearErrors
            DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_key"
            ClearErrors
            !insertmacro LOCALSR_IS_ALLUSERS_SCOPE $R1
            ${If} $R1 == "1"
            ${AndIf} $AssocBakOrigState == "0"
              StrCpy $R0 $AssocDefOrigType
              ${If} $AssocKeOrigState == "1"
              ${AndIf} $AssocKeOrigVal == "2"
                StrCpy $R0 "2"
              ${EndIf}
              ClearErrors
              WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_empty" "$R0"
              ${If} ${Errors}
                StrCpy $R2 "1"
              ${EndIf}
            ${Else}
              ClearErrors
              DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_empty"
              ClearErrors
            ${EndIf}
          ${EndIf}
        ${Else}
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_clear_empty"
          ClearErrors
        ${EndIf}
      ${EndIf}
    ${EndIf}
    ${If} $R2 == "0"
      ClearErrors
      WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}" "" "${FILECLASS}"
      ${If} ${Errors}
        StrCpy $R2 "1"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $R2 != "0"
    ${If} $AssocDefaultRollbackReady == "1"
      !insertmacro LOCALSR_ROLLBACK_DEFAULT "${EXT}" "${FILECLASS}"
    ${ElseIf} $AssocDefaultFreshUnreadyBak == "1"
      StrCpy $AssocDefaultCommitBakError "0"
      !insertmacro LOCALSR_COMMIT_DEFAULT_BAK "${FILECLASS}"
    ${Else}
      StrCpy $AssocClassBakState ""
    ${EndIf}
    StrCpy $AssocDefaultRollbackReady "0"
    StrCpy $AssocDefaultFreshUnreadyBak "0"
    StrCpy $AssocRegisterError "1"
  ${ElseIf} $AssocDeferOpenWithCommit != "1"
    !insertmacro LOCALSR_PRESERVE_FOREIGN_BAK "${FILECLASS}" "${FILECLASS}" "${EXT}"
    ${If} $AssocRegisterError != "0"
      !insertmacro LOCALSR_ROLLBACK_DEFAULT "${EXT}" "${FILECLASS}"
    ${Else}
      StrCpy $AssocDefaultCommitBakError "0"
      !insertmacro LOCALSR_COMMIT_DEFAULT_BAK "${FILECLASS}"
      ${If} $AssocDefaultCommitBakError != "0"
        StrCpy $AssocRegisterError "1"
      ${EndIf}
    ${EndIf}
    StrCpy $AssocDefaultRollbackReady "0"
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R2
  Pop $R1
  Pop $R0
!macroend

!macro LOCALSR_ROLLBACK_DEFAULT EXT FILECLASS
  ${If} $AssocClassBakState != ""
    StrCpy $AssocKeepClassBakOnRestoreFail "0"
    !insertmacro LOCALSR_RESTORE_SAVED_VALUE "${LOCALSR_CLASSES_ROOT}\.${EXT}" "" $AssocDefOrigState "$AssocDefOrigVal" $AssocDefOrigType
    !insertmacro LOCALSR_RESTORE_SAVED_VALUE "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_backup" $AssocBakOrigState "$AssocBakOrigVal" $AssocBakOrigType
    !insertmacro LOCALSR_RESTORE_SAVED_VALUE "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_empty" $AssocKeOrigState "$AssocKeOrigVal" $AssocKeOrigType
    !insertmacro LOCALSR_RESTORE_SAVED_VALUE "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_keep_key" $AssocKkOrigState "$AssocKkOrigVal" $AssocKkOrigType
    !insertmacro LOCALSR_RESTORE_SAVED_VALUE "${LOCALSR_CLASSES_ROOT}\.${EXT}" "${FILECLASS}_clear_empty" $AssocCeOrigState "$AssocCeOrigVal" $AssocCeOrigType
    ${If} $AssocOrigKeyExisted == "0"
      ClearErrors
      DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\.${EXT}"
      ClearErrors
    ${EndIf}
    Push "${LOCALSR_CLASSES_ROOT}\${FILECLASS}"
    Push "${LOCALSR_CLASSES_ROOT}\${FILECLASS}.__localsr_bak"
    Push $AssocClassBakState
    Call LocalSRRestoreRegTree
    StrCpy $AssocKeepClassBakOnRestoreFail "0"
    StrCpy $AssocClassBakState ""
  ${EndIf}
!macroend

!macro DEFINE_LOCALSR_COMMIT_DEFAULT_BAK_FN UN
Function ${UN}LocalSRCommitDefaultBak
  Exch $R8 ; ALLOW_SKIP_UNOWNED ("0" = strict install commit, "1" = uninstall skip other install's backup)
  Exch
  Exch $R9 ; FILECLASS
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R9.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
  ${If} $R7 = 2
    ; Already disposed.
  ${ElseIf} $R7 <> 0
    StrCpy $AssocDefaultCommitBakError "1"
  ${Else}
    System::Call 'advapi32::RegCloseKey(p R6)'
    Push "$R9.__localsr_bak"
    Call ${UN}LocalSRIsNonInFlightBakForeign
    ${If} $AssocClassForeign != "0"
      StrCpy $AssocDefaultCommitBakError "1"
    ${Else}
      StrCpy $R3 "1"
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R9.__localsr_bak" "__localsr_bak_target_cmd"
      ${If} $AssocReadState == "2"
        StrCpy $AssocDefaultCommitBakError "1"
        StrCpy $R3 "0"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal != ""
        StrCpy $R4 $AssocReadVal
        ${If} $R8 == "1"
          Push "$R4"
          Call ${UN}LocalSRCheckCommandOwned
          ${If} $AssocCommandOwned == "0"
            StrCpy $R3 "0"
          ${EndIf}
        ${Else}
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_tx_committed"
          ${If} $AssocReadState == "2"
            StrCpy $AssocDefaultCommitBakError "1"
            StrCpy $R3 "0"
          ${ElseIf} $AssocReadState == "1"
          ${AndIf} $AssocReadVal == "1"
            !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd"
            ${If} $AssocReadState == "2"
              StrCpy $AssocDefaultCommitBakError "1"
              StrCpy $R3 "0"
            ${ElseIf} $AssocReadState == "1"
            ${AndIf} $AssocReadVal != ""
              ${If} $AssocReadVal != "$R4"
                StrCpy $AssocDefaultCommitBakError "1"
                StrCpy $R3 "0"
              ${EndIf}
            ${Else}
              Push "$R4"
              Call ${UN}LocalSRCheckCommandOwned
              ${If} $AssocCommandOwned == "0"
                StrCpy $AssocDefaultCommitBakError "1"
                StrCpy $R3 "0"
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
      ${If} $R3 == "1"
        ClearErrors
        DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R9.__localsr_bak\__ext_wal"
        ClearErrors
        DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R9.__localsr_bak" "__localsr_bak_complete"
        ClearErrors
        DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R9.__localsr_bak"
        System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R9.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
        ${If} $R7 = 0
          System::Call 'advapi32::RegCloseKey(p R6)'
          StrCpy $AssocDefaultCommitBakError "1"
        ${ElseIf} $R7 <> 2
          StrCpy $AssocDefaultCommitBakError "1"
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ClearErrors
  StrCpy $AssocClassBakState ""
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R9
  Pop $R8
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_COMMIT_DEFAULT_BAK_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_COMMIT_DEFAULT_BAK_FN "un."
!endif

!macro LOCALSR_COMMIT_DEFAULT_BAK FILECLASS
  Push "${FILECLASS}"
  Push "0"
  Call LocalSRCommitDefaultBak
!macroend

!macro LOCALSR_UN_COMMIT_DEFAULT_BAK FILECLASS
  Push "${FILECLASS}"
  Push "1"
  Call ${LOCALSR_UN_PREFIX}LocalSRCommitDefaultBak
!macroend

!macro DEFINE_LOCALSR_RECOVER_UNCOMMITTED_DEFAULT_FN UN
Function ${UN}LocalSRRecoverUncommittedDefault
  Exch $R9 ; EXT
  Exch
  Exch $R8 ; FILECLASS
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
  System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
  ${If} $R7 = 0
    System::Call 'advapi32::RegCloseKey(p R6)'
    StrCpy $R2 "0"
    StrCpy $AssocClassBakState ""
    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_in_flight"
    ${If} $AssocReadState == "2"
      StrCpy $R2 "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_complete"
      ${If} $AssocReadState == "2"
        StrCpy $R2 "1"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal == "0"
        StrCpy $AssocClassBakState "0"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal == "1"
        StrCpy $AssocClassBakState "1"
      ${EndIf}
    ${EndIf}
    ${If} $R2 == "0"
      ${If} $AssocClassBakState != ""
        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "ready"
        ${If} $AssocReadState == "2"
          StrCpy $R2 "1"
        ${ElseIf} $AssocReadState == "1"
        ${AndIf} $AssocReadVal == "1"
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "key_existed"
          ${If} $AssocReadState != "1"
            StrCpy $R2 "1"
          ${ElseIf} $AssocReadVal != "0"
          ${AndIf} $AssocReadVal != "1"
            StrCpy $R2 "1"
          ${Else}
            StrCpy $AssocOrigKeyExisted $AssocReadVal
          ${EndIf}
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "def_val"
          StrCpy $AssocDefOrigState $AssocReadState
          StrCpy $AssocDefOrigVal $AssocReadVal
          StrCpy $AssocDefOrigType $AssocReadType
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "bak_val"
          StrCpy $AssocBakOrigState $AssocReadState
          StrCpy $AssocBakOrigVal $AssocReadVal
          StrCpy $AssocBakOrigType $AssocReadType
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "ke_val"
          StrCpy $AssocKeOrigState $AssocReadState
          StrCpy $AssocKeOrigVal $AssocReadVal
          StrCpy $AssocKeOrigType $AssocReadType
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "kk_val"
          StrCpy $AssocKkOrigState $AssocReadState
          StrCpy $AssocKkOrigVal $AssocReadVal
          StrCpy $AssocKkOrigType $AssocReadType
          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal" "ce_val"
          StrCpy $AssocCeOrigState $AssocReadState
          StrCpy $AssocCeOrigVal $AssocReadVal
          StrCpy $AssocCeOrigType $AssocReadType
          ${If} $AssocDefOrigState == "2"
          ${OrIf} $AssocBakOrigState == "2"
          ${OrIf} $AssocKeOrigState == "2"
          ${OrIf} $AssocKkOrigState == "2"
          ${OrIf} $AssocCeOrigState == "2"
            StrCpy $R2 "1"
          ${EndIf}
          ${If} $R2 == "0"
            StrCpy $R3 "0"
            !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_target_cmd"
            ${If} $AssocReadState == "2"
              StrCpy $R2 "1"
            ${Else}
              StrCpy $R4 $AssocReadVal
              StrCpy $AssocRecoveryTargetCmd "$R4"
              Push "$R8"
              Call ${UN}LocalSRIsClassForeign
              StrCpy $AssocRecoveryTargetCmd ""
              ${If} $AssocClassForeign == "2"
                StrCpy $R2 "1"
              ${ElseIf} $AssocClassForeign == "1"
                ${If} $AssocClassBakState == "0"
                  StrCpy $R3 "1"
                ${Else}
                  !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_live_cleared"
                  ${If} $AssocReadState == "2"
                    StrCpy $R2 "1"
                  ${ElseIf} $AssocReadState == "1"
                  ${AndIf} $AssocReadVal == "1"
                    StrCpy $R3 "1"
                  ${Else}
                    !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_deleting_live"
                    ${If} $AssocReadState == "2"
                      StrCpy $R2 "1"
                    ${ElseIf} $AssocReadState != "1"
                    ${OrIf} $AssocReadVal != "1"
                      StrCpy $R3 "1"
                    ${Else}
                      Push "$R8.__localsr_bak"
                      Call ${UN}LocalSRIsClassForeign
                      ${If} $AssocClassForeign == "2"
                        StrCpy $R2 "1"
                      ${ElseIf} $AssocClassForeign == "0"
                        StrCpy $R3 "1"
                      ${Else}
                        !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8\shell\open\command" ""
                        ${If} $AssocReadState == "2"
                          StrCpy $R2 "1"
                        ${ElseIf} $AssocReadState == "1"
                        ${AndIf} $AssocReadVal != ""
                          StrCpy $R6 $AssocReadVal
                          !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\shell\open\command" ""
                          ${If} $AssocReadState == "2"
                            StrCpy $R2 "1"
                          ${ElseIf} $AssocReadVal != "$R6"
                            StrCpy $R3 "1"
                          ${EndIf}
                        ${EndIf}
                      ${EndIf}
                    ${EndIf}
                  ${EndIf}
                ${EndIf}
              ${EndIf}
            ${EndIf}
          ${EndIf}
          ${If} $R2 == "0"
            !insertmacro LOCALSR_READ_REG_SZ "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" ""
            ${If} $AssocReadState == "2"
              StrCpy $R2 "1"
            ${ElseIf} $AssocReadState == "1"
            ${AndIf} $AssocReadVal != ""
            ${AndIf} $AssocReadVal != "$R8"
            ${AndIf} $AssocReadVal != $AssocDefOrigVal
              ; Another application reassigned `.$R9` after the interrupted install; preserve the
              ; newer third-party default instead of overwriting it with stale `def_val`.
              StrCpy $AssocKeepClassBakOnRestoreFail "0"
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup" $AssocBakOrigState "$AssocBakOrigVal" $AssocBakOrigType
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty" "0" "" "0"
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key" "0" "" "0"
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty" "0" "" "0"
            ${ElseIf} $R3 == "1"
            ${AndIf} $AssocReadState == "1"
            ${AndIf} $AssocReadVal == "$R8"
              ; Another application took over `$R8` itself after the interrupted install and owns
              ; `.$R9` -> `$R8`; keep `.$R9` `""` pointing to `$R8` and restore only markers.
              StrCpy $AssocKeepClassBakOnRestoreFail "0"
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup" $AssocBakOrigState "$AssocBakOrigVal" $AssocBakOrigType
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty" "0" "" "0"
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key" "0" "" "0"
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty" "0" "" "0"
            ${Else}
              StrCpy $AssocKeepClassBakOnRestoreFail "0"
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "" $AssocDefOrigState "$AssocDefOrigVal" $AssocDefOrigType
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_backup" $AssocBakOrigState "$AssocBakOrigVal" $AssocBakOrigType
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_empty" $AssocKeOrigState "$AssocKeOrigVal" $AssocKeOrigType
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_keep_key" $AssocKkOrigState "$AssocKkOrigVal" $AssocKkOrigType
              !insertmacro LOCALSR_RESTORE_SAVED_VALUE_UN "${UN}" "${LOCALSR_CLASSES_ROOT}\.$R9" "$R8_clear_empty" $AssocCeOrigState "$AssocCeOrigVal" $AssocCeOrigType
              ${If} $AssocOrigKeyExisted == "0"
                ClearErrors
                DeleteRegKey /ifempty SHCTX "${LOCALSR_CLASSES_ROOT}\.$R9"
                ClearErrors
              ${EndIf}
            ${EndIf}
            ${If} $R3 == "1"
              ${If} $AssocKeepClassBakOnRestoreFail != "1"
                ClearErrors
                DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal"
                ClearErrors
                DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_complete"
                ClearErrors
                DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak"
              ${EndIf}
            ${Else}
              Push "${LOCALSR_CLASSES_ROOT}\$R8"
              Push "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak"
              Push $AssocClassBakState
              Call ${UN}LocalSRRestoreRegTree
            ${EndIf}
            StrCpy $AssocKeepClassBakOnRestoreFail "0"
          ${EndIf}
        ${Else}
          ClearErrors
          DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal"
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_complete"
          ClearErrors
          DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak"
        ${EndIf}
      ${Else}
        Push "$R8.__localsr_bak"
        Call ${UN}LocalSRIsNonInFlightBakForeign
        ${If} $AssocClassForeign != "0"
          StrCpy $R2 "1"
        ${Else}
          ClearErrors
          DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak\__ext_wal"
          ClearErrors
          DeleteRegValue SHCTX "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak" "__localsr_bak_complete"
          ClearErrors
          DeleteRegKey SHCTX "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak"
        ${EndIf}
      ${EndIf}
    ${EndIf}
    StrCpy $AssocClassBakState ""
    !insertmacro LOCALSR_ACTIVE_ROOT_HKEY $R5
    System::Call 'advapi32::RegOpenKeyExW(p R5, w "${LOCALSR_CLASSES_ROOT}\$R8.__localsr_bak", i 0, i 0x20019, *p .R6) i .R7'
    ${If} $R7 = 0
      System::Call 'advapi32::RegCloseKey(p R6)'
      StrCpy $R2 "1"
    ${ElseIf} $R7 <> 2
      StrCpy $R2 "1"
    ${EndIf}
    ${If} $R2 != "0"
      StrCpy $AssocRegisterError "1"
    ${EndIf}
  ${ElseIf} $R7 <> 2
    StrCpy $AssocRegisterError "1"
  ${EndIf}
  ClearErrors
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R8
  Pop $R9
FunctionEnd
!macroend

!insertmacro DEFINE_LOCALSR_RECOVER_UNCOMMITTED_DEFAULT_FN ""
!ifndef LOCALSR_NO_UNINSTALL_SECTION
  !insertmacro DEFINE_LOCALSR_RECOVER_UNCOMMITTED_DEFAULT_FN "un."
!endif

!macro LOCALSR_RECOVER_UNCOMMITTED_DEFAULT EXT FILECLASS
  Push "${FILECLASS}"
  Push "${EXT}"
  Call LocalSRRecoverUncommittedDefault
!macroend

!macro LOCALSR_UN_RECOVER_UNCOMMITTED_DEFAULT EXT FILECLASS
  Push "${FILECLASS}"
  Push "${EXT}"
  Call ${LOCALSR_UN_PREFIX}LocalSRRecoverUncommittedDefault
!macroend

!macro LOCALSR_NOTIFY_ASSOC_CHANGED
  System::Call "shell32::SHChangeNotify(i ${LOCALSR_SHCNE_ASSOCCHANGED}, i ${LOCALSR_SHCNF_FLUSHNOWAIT}, p 0, p 0)"
!macroend
; END LOCALSR_FILE_ASSOCIATION_MACROS

Name "${PRODUCTNAME}"
BrandingText "${COPYRIGHT}"
OutFile "${OUTFILE}"

; We don't actually use this value as default install path,
; it's just for nsis to append the product name folder in the directory selector
; https://nsis.sourceforge.io/Reference/InstallDir
!define PLACEHOLDER_INSTALL_DIR "placeholder\${PRODUCTNAME}"
InstallDir "${PLACEHOLDER_INSTALL_DIR}"

VIProductVersion "${VERSIONWITHBUILD}"
VIAddVersionKey "ProductName" "${PRODUCTNAME}"
VIAddVersionKey "FileDescription" "${PRODUCTNAME}"
VIAddVersionKey "LegalCopyright" "${COPYRIGHT}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"

# additional plugins
!addplugindir "${ADDITIONALPLUGINSPATH}"

; Uninstaller signing command
!if "${UNINSTALLERSIGNCOMMAND}" != ""
  !uninstfinalize '${UNINSTALLERSIGNCOMMAND}'
!endif

; Handle install mode, `perMachine`, `currentUser` or `both`.
; `both` starts without elevation so "Just me" needs no UAC prompt; choosing
; "Everyone on this computer" elevates on demand.
!if "${INSTALLMODE}" == "perMachine"
  RequestExecutionLevel admin
!else
  RequestExecutionLevel user
!endif

; Installer icon
!if "${INSTALLERICON}" != ""
  !define MUI_ICON "${INSTALLERICON}"
!endif

; Installer sidebar image
!if "${SIDEBARIMAGE}" != ""
  !define MUI_WELCOMEFINISHPAGE_BITMAP "${SIDEBARIMAGE}"
!endif

; Enable header images for installer and uninstaller pages when either image is configured.
!if "${HEADERIMAGE}" != ""
  !define MUI_HEADERIMAGE
!else if "${UNINSTALLERHEADERIMAGE}" != ""
  !define MUI_HEADERIMAGE
!endif

; Installer header image
!if "${HEADERIMAGE}" != ""
  !define MUI_HEADERIMAGE_BITMAP "${HEADERIMAGE}"
!endif

; Uninstaller header image
!if "${UNINSTALLERHEADERIMAGE}" != ""
  !define MUI_HEADERIMAGE_UNBITMAP "${UNINSTALLERHEADERIMAGE}"
!endif

; Uninstaller icon
!if "${UNINSTALLERICON}" != ""
  !define MUI_UNICON "${UNINSTALLERICON}"
!endif

; Define registry key to store installer language
!define MUI_LANGDLL_REGISTRY_ROOT "HKCU"
!define MUI_LANGDLL_REGISTRY_KEY "${MANUPRODUCTKEY}"
!define MUI_LANGDLL_REGISTRY_VALUENAME "Installer Language"

; Installer pages, must be ordered as they appear
; 1. Welcome Page
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassiveOrElevated
!insertmacro MUI_PAGE_WELCOME

; 2. License Page (if defined)
!if "${LICENSE}" != ""
  !define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassiveOrElevated
  !insertmacro MUI_PAGE_LICENSE "${LICENSE}"
!endif

; 3. Install mode (if it is set to `both`)
!if "${INSTALLMODE}" == "both"
  Page custom PageInstallMode PageLeaveInstallMode
!endif

; 4. Custom page to ask user if he wants to reinstall/uninstall
;    only if a previous installation was detected
Var ReinstallPageCheck
Page custom PageReinstall PageLeaveReinstall

; Find a previous WiX installation and set $R6 to its uninstall registry key, or to "" if none.
Function FindWixInstall
  StrCpy $R6 ""
  StrCpy $0 0
  wix_loop:
    EnumRegKey $1 HKLM "SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall" $0
    StrCmp $1 "" wix_loop_done ; Exit loop if there is no more keys to loop on
    IntOp $0 $0 + 1
    ReadRegStr $R0 HKLM "SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\$1" "DisplayName"
    ReadRegStr $R1 HKLM "SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\$1" "Publisher"
    StrCmp "$R0$R1" "${PRODUCTNAME}${MANUFACTURER}" 0 wix_loop
    ReadRegStr $R0 HKLM "SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\$1" "UninstallString"
    ${StrCase} $R1 $R0 "L"
    ${StrLoc} $R0 $R1 "msiexec" ">"
    StrCmp $R0 0 0 wix_loop_done
    StrCpy $R6 "SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\$1"
  wix_loop_done:
FunctionEnd

; Shows MESSAGE as a console line (silent) or a dialog, then quits with exit code 2.
!macro FailWith MESSAGE
  StrCpy $R9 "${MESSAGE}"
  ${If} ${Silent}
    System::Call 'kernel32::AttachConsole(i -1)i.r0'
    ${If} $0 <> 0
      System::Call 'kernel32::GetStdHandle(i -11)i.r0'
      FileWrite $0 "$R9$\n"
    ${EndIf}
  ${Else}
    MessageBox MB_ICONSTOP "$R9"
  ${EndIf}
  SetErrorLevel 2
  Quit
!macroend

!macro AppendAdminCheckDetail VAR
  ${If} $AdminCheckDetail != ""
    StrCpy ${VAR} "${VAR}$\n$\n[$AdminCheckDetail]"
  ${EndIf}
!macroend

!macro FailAdminDirWritable
  ${If} $UpdateMode = 1
    StrCpy $R8 "$(adminUpdateDirWritable)"
  ${Else}
    StrCpy $R8 "$(adminInstallDirWritable)"
  ${EndIf}
  !insertmacro AppendAdminCheckDetail $R8
  !insertmacro FailWith "$R8"
!macroend

!macro FailAdminUninstallDirWritable
  ${If} $UpdateMode = 1
    StrCpy $R8 "$(adminUpdateDirWritable)"
  ${Else}
    StrCpy $R8 "$(adminUninstallDirWritable)"
  ${EndIf}
  !insertmacro AppendAdminCheckDetail $R8
  !insertmacro FailWith "$R8"
!macroend

; Normalize a directory path (resolve relative segments, 8.3 short aliases, and trailing
; backslashes except drive roots) so registry and /D= comparisons match reliably.
!macro DEFINE_NORMALIZE_PATH UN
Function ${UN}NormalizePath
  Exch $0
  Push $1
  Push $2
  ${If} $0 != ""
    System::Call 'kernel32::GetFullPathNameW(w r0, i ${NSIS_MAX_STRLEN}, w .r1, p 0) i .r2'
    ${If} $2 > 0
    ${AndIf} $2 < ${NSIS_MAX_STRLEN}
      StrCpy $0 $1
    ${EndIf}
    System::Call 'kernel32::GetLongPathNameW(w r0, w .r1, i ${NSIS_MAX_STRLEN}) i .r2'
    ${If} $2 > 0
    ${AndIf} $2 < ${NSIS_MAX_STRLEN}
      StrCpy $0 $1
    ${EndIf}
    ${Do}
      StrLen $2 $0
      ${If} $2 <= 3
        ${ExitDo}
      ${EndIf}
      StrCpy $1 $0 1 -1
      ${If} $1 != "\"
        ${ExitDo}
      ${EndIf}
      IntOp $2 $2 - 1
      StrCpy $0 $0 $2
    ${Loop}
  ${EndIf}
  Pop $2
  Pop $1
  Exch $0
FunctionEnd
!macroend
!insertmacro DEFINE_NORMALIZE_PATH ""
!insertmacro DEFINE_NORMALIZE_PATH "un."

; Return "1" if `path` or any existing ancestor down to the drive root is a reparse point
; (junction, symlink, mount point) or if `path` cannot be queried; "0" if every component is
; a real non-reparse filesystem object.
!macro DEFINE_HAS_REPARSE_ANCESTOR UN
Function ${UN}HasReparseAncestor
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  StrCpy $4 "1"
  ${If} $0 != ""
    Push $0
    Call ${UN}NormalizePath
    Pop $0
    StrCpy $4 "0"
    ${Do}
      System::Call 'kernel32::GetFileAttributesW(w r0) i .r1'
      ${If} $1 = -1
        StrCpy $4 "1"
        ${ExitDo}
      ${EndIf}
      IntOp $2 $1 & 0x0400
      ${If} $2 <> 0
        StrCpy $4 "1"
        ${ExitDo}
      ${EndIf}
      StrLen $2 $0
      ${If} $2 <= 3
        ${ExitDo}
      ${EndIf}
      ; Trim the final path component to walk up to the volume root.
      StrCpy $3 $2
      ${Do}
        IntOp $3 $3 - 1
        ${If} $3 <= 2
          StrCpy $0 $0 3
          ${ExitDo}
        ${EndIf}
        StrCpy $1 $0 1 $3
        ${If} $1 == "\"
          StrCpy $0 $0 $3
          ${ExitDo}
        ${EndIf}
      ${Loop}
    ${Loop}
  ${EndIf}
  StrCpy $0 $4
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd
!macroend
!insertmacro DEFINE_HAS_REPARSE_ANCESTOR ""
!insertmacro DEFINE_HAS_REPARSE_ANCESTOR "un."

; Compare two existing directories by OS file identity (`GetFileInformationByHandle`:
; volume serial + 64-bit file index), so aliases, 8.3 names, and trailing slashes match
; reliably. Pushes "1" if identical live directories, else "0".
!macro DEFINE_DIRS_HAVE_SAME_IDENTITY UN
Function ${UN}DirsHaveSameIdentity
  Exch $1 ; pathB
  Exch
  Exch $0 ; pathA
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  Push $8
  Push $9
  Push $R0
  Push $R1
  StrCpy $R1 "0"
  ${If} $0 != ""
  ${AndIf} $1 != ""
    System::Call 'kernel32::CreateFileW(w r0, i 0x80, i 7, p 0, i 3, i 0x02000000, p 0) p .r2'
    ${If} $2 != -1
    ${AndIf} $2 != 0
      System::Call '*(i,i,i,i,i,i,i,i,i,i,i,i,i) p .r3'
      System::Call 'kernel32::GetFileInformationByHandle(p r2, p r3) i .r4'
      System::Call 'kernel32::CloseHandle(p r2)'
      ${If} $4 <> 0
        System::Call '*$3(i .r4,i,i,i,i,i,i,i .r5,i,i,i,i .r6,i .r7)'
      ${Else}
        StrCpy $4 0
      ${EndIf}
      System::Free $3
      IntOp $2 $4 & 0x10
      ${If} $2 <> 0
        System::Call 'kernel32::CreateFileW(w r1, i 0x80, i 7, p 0, i 3, i 0x02000000, p 0) p .r2'
        ${If} $2 != -1
        ${AndIf} $2 != 0
          System::Call '*(i,i,i,i,i,i,i,i,i,i,i,i,i) p .r3'
          System::Call 'kernel32::GetFileInformationByHandle(p r2, p r3) i .r4'
          System::Call 'kernel32::CloseHandle(p r2)'
          ${If} $4 <> 0
            System::Call '*$3(i .r4,i,i,i,i,i,i,i .r8,i,i,i,i .r9,i .R0)'
          ${Else}
            StrCpy $4 0
          ${EndIf}
          System::Free $3
          IntOp $2 $4 & 0x10
          ${If} $2 <> 0
          ${AndIf} $5 = $8
          ${AndIf} $6 = $9
          ${AndIf} $7 = $R0
            StrCpy $R1 "1"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  StrCpy $1 $R1
  Pop $R1
  Pop $R0
  Pop $9
  Pop $8
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $0
  Exch $1
FunctionEnd
!macroend
!insertmacro DEFINE_DIRS_HAVE_SAME_IDENTITY ""
!insertmacro DEFINE_DIRS_HAVE_SAME_IDENTITY "un."

; Read a live registered install directory from HKCU or HKLM. Stale registry keys whose
; target directory no longer contains the installed binary or uninstaller return "".
!macro DEFINE_LIVE_REG_READERS UN
Function ${UN}ReadLiveHkcuDir
  Push $0
  Push $1
  StrCpy $0 ""
  ReadRegStr $1 HKCU "${UNINSTKEY}" "UninstallString"
  ${If} $1 != ""
    ReadRegStr $1 HKCU "${MANUPRODUCTKEY}" ""
    ${If} $1 != ""
      ${If} ${FileExists} "$1\${MAINBINARYNAME}.exe"
      ${OrIf} ${FileExists} "$1\uninstall.exe"
        StrCpy $0 $1
      ${EndIf}
    ${EndIf}
  ${EndIf}
  Pop $1
  Exch $0
FunctionEnd

; Resolve the registered HKLM uninstaller executable directly inside `install_dir`:
; returns `$install_dir\uninstall.exe` if present, otherwise a direct-child
; `$install_dir\.uninstall-old-*.exe` recorded in HKLM `UninstallString` (from an earlier
; interrupted in-place uninstall), or `""` if none exists. Stack: (top) install_dir -> path|"".
Function ${UN}ResolveRegisteredHklmUninstaller
  Exch $0 ; install_dir
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  StrCpy $7 ""
  ${If} $0 != ""
    ${If} ${FileExists} "$0\uninstall.exe"
      StrCpy $7 "$0\uninstall.exe"
    ${Else}
      ReadRegStr $1 HKLM "${UNINSTKEY}" "UninstallString"
      ${If} $1 != ""
        StrCpy $2 $1 1
        ${If} $2 == '"'
          StrCpy $1 $1 "" 1
          StrLen $3 $1
          IntOp $3 $3 - 1
          ${If} $3 > 0
            StrCpy $2 $1 1 $3
            ${If} $2 == '"'
              StrCpy $1 $1 $3
            ${EndIf}
          ${EndIf}
        ${EndIf}
        Push $1
        Call ${UN}NormalizePath
        Pop $2
        Push $0
        Call ${UN}NormalizePath
        Pop $3
        StrCpy $4 $3 1 -1
        ${If} $4 != "\"
          StrCpy $3 "$3\"
        ${EndIf}
        StrCpy $4 "$3.uninstall-old-"
        StrLen $5 $4
        StrCpy $6 $2 $5
        ${If} $6 == $4
          StrLen $5 $3
          StrCpy $4 $2 "" $5 ; candidate leaf filename
          StrLen $5 $4
          StrCpy $6 $4 4 -4
          ${If} $5 > 19 ; ".uninstall-old-" (15) + at least 1 char + ".exe" (4)
          ${AndIf} $6 == ".exe"
            StrCpy $1 "1"
            StrCpy $6 0
            ${DoWhile} $6 < $5
              StrCpy $2 $4 1 $6
              ${If} $2 == "\"
              ${OrIf} $2 == "/"
              ${OrIf} $2 == ":"
                StrCpy $1 "0"
                ${ExitDo}
              ${EndIf}
              IntOp $6 $6 + 1
            ${Loop}
            ${If} $1 == "1"
            ${AndIf} ${FileExists} "$0\$4"
              StrCpy $7 "$0\$4"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  StrCpy $0 $7
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

Function ${UN}ReadLiveHklmDir
  Push $0
  Push $1
  Push $2
  StrCpy $0 ""
  ReadRegStr $1 HKLM "${UNINSTKEY}" "UninstallString"
  ${If} $1 != ""
    ReadRegStr $1 HKLM "${MANUPRODUCTKEY}" ""
    ${If} $1 != ""
      ${If} ${FileExists} "$1\${MAINBINARYNAME}.exe"
        StrCpy $0 $1
      ${Else}
        Push $1
        Call ${UN}ResolveRegisteredHklmUninstaller
        Pop $2
        ${If} $2 != ""
          StrCpy $0 $1
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  Pop $2
  Pop $1
  Exch $0
FunctionEnd
!macroend
!insertmacro DEFINE_LIVE_REG_READERS ""
!insertmacro DEFINE_LIVE_REG_READERS "un."

; Query Win32 TokenElevation and enabled administrative/system membership for the current
; process token. Pushes "1" if elevated with active BUILTIN\Administrators or LocalSystem
; membership, "0" if confirmed non-elevated, or "-1" if indeterminate.
!macro DEFINE_QUERY_TOKEN_ELEVATION UN
Function ${UN}QueryTokenElevation
  Push $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  StrCpy $0 "-1"
  System::Call 'kernel32::GetCurrentProcess() p .r1'
  ; TOKEN_QUERY = 0x0008
  System::Call 'advapi32::OpenProcessToken(p r1, i 0x0008, *p .r2) i .r3'
  ${If} $3 <> 0
  ${AndIf} $2 != 0
    System::Call '*(i 0) p .r4'
    ${If} $4 != 0
      ; TokenElevation = 20
      System::Call 'advapi32::GetTokenInformation(p r2, i 20, p r4, i 4, *i .r5) i .r3'
      ${If} $3 <> 0
      ${AndIf} $5 >= 4
        System::Call '*$4(i .r1)'
        ${If} $1 = 0
          StrCpy $0 "0"
        ${Else}
          ; Confirm enabled BUILTIN\Administrators (26) or LocalSystem (22) membership so a
          ; non-admin token under EnableLUA=0 is never treated as elevated.
          System::Alloc 68
          Pop $5
          ${If} $5 != 0
            System::Call '*(i 68) p .r6'
            ${If} $6 != 0
              System::Call 'advapi32::CreateWellKnownSid(i 26, p 0, p r5, p r6) i .r3'
              ${If} $3 <> 0
                System::Call 'advapi32::CheckTokenMembership(p 0, p r5, *i .r1) i .r3'
                ${If} $3 <> 0
                  ${If} $1 <> 0
                    StrCpy $0 "1"
                  ${Else}
                    System::Call '*$6(i 68)'
                    System::Call 'advapi32::CreateWellKnownSid(i 22, p 0, p r5, p r6) i .r3'
                    ${If} $3 <> 0
                      System::Call 'advapi32::CheckTokenMembership(p 0, p r5, *i .r1) i .r3'
                      ${If} $3 <> 0
                        ${If} $1 <> 0
                          StrCpy $0 "1"
                        ${Else}
                          StrCpy $0 "0"
                        ${EndIf}
                      ${EndIf}
                    ${EndIf}
                  ${EndIf}
                ${EndIf}
              ${EndIf}
              System::Free $6
            ${EndIf}
            System::Free $5
          ${EndIf}
        ${EndIf}
      ${EndIf}
      System::Free $4
    ${EndIf}
    System::Call 'kernel32::CloseHandle(p r2)'
  ${EndIf}
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd
!macroend
!insertmacro DEFINE_QUERY_TOKEN_ELEVATION ""
!insertmacro DEFINE_QUERY_TOKEN_ELEVATION "un."

; When running elevated (for example on Windows 11 clients with nodefaultadminowner=1),
; set the process token's default owner to BUILTIN\Administrators so newly created folders
; and files inherit BUILTIN\Administrators ownership rather than an individual admin user SID.
!macro DEFINE_SET_ELEVATED_TOKEN_OWNER UN
Function ${UN}SetElevatedTokenOwnerToAdmins
  Push $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  System::Call 'kernel32::GetCurrentProcess() p .r0'
  ; TOKEN_ADJUST_DEFAULT (0x0080) | TOKEN_QUERY (0x0008) = 0x0088
  System::Call 'advapi32::OpenProcessToken(p r0, i 0x0088, *p .r1) i .r2'
  ${If} $2 <> 0
  ${AndIf} $1 != 0
    ; SECURITY_MAX_SID_SIZE = 68 bytes
    System::Alloc 68
    Pop $3
    ${If} $3 != 0
      System::Call '*(i 68) p .r4'
      ${If} $4 != 0
        ; WinBuiltinAdministratorsSid = 26
        System::Call 'advapi32::CreateWellKnownSid(i 26, p 0, p r3, p r4) i .r5'
        System::Free $4
        ${If} $5 <> 0
          ; TOKEN_OWNER { PSID Owner }
          System::Call '*(p r3) p .r6'
          ${If} $6 != 0
            ; TokenOwner = 4
            System::Call 'advapi32::SetTokenInformation(p r1, i 4, p r6, i ${NSIS_PTR_SIZE}) i .r5'
            System::Free $6
          ${EndIf}
        ${EndIf}
      ${EndIf}
      System::Free $3
    ${EndIf}
    System::Call 'kernel32::CloseHandle(p r1)'
  ${EndIf}
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd
!macroend
!insertmacro DEFINE_SET_ELEVATED_TOKEN_OWNER ""
!insertmacro DEFINE_SET_ELEVATED_TOKEN_OWNER "un."

; Return "1" if SID pointer on stack is BUILTIN\Administrators, LocalSystem,
; NT SERVICE\TrustedInstaller, this computer's built-in Administrator (RID 500),
; or the joined primary domain's Domain/Enterprise Admins (never an ordinary
; admin user's personal SID, which non-elevated processes of that account also hold).
!macro DEFINE_TRUSTED_ADMIN_SID UN
Function ${UN}IsTrustedAdminSid
  Exch $0 ; PSID
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  Push $8
  StrCpy $1 "0"
  ${If} $0 != 0
    System::Call 'advapi32::IsValidSid(p r0) i .r2'
    ${If} $2 <> 0
      ; WinBuiltinAdministratorsSid = 26, WinLocalSystemSid = 22
      System::Call 'advapi32::IsWellKnownSid(p r0, i 26) i .r1'
      ${If} $1 = 0
        System::Call 'advapi32::IsWellKnownSid(p r0, i 22) i .r1'
      ${EndIf}
      ${If} $1 = 0
        StrCpy $2 0
        System::Call 'advapi32::ConvertStringSidToSidW(w "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464", *p .r2) i .r3'
        ${If} $3 <> 0
        ${AndIf} $2 != 0
          System::Call 'advapi32::EqualSid(p r0, p r2) i .r1'
          System::Call 'kernel32::LocalFree(p r2)'
        ${EndIf}
      ${EndIf}
      ${If} $1 = 0
        ; Domain-relative well-known SIDs require an explicit DomainSid in CreateWellKnownSid:
        ; query LSA PolicyAccountDomainInformation (5) for local WinAccountAdministratorSid (38),
        ; and PolicyPrimaryDomainInformation (3) for joined WinAccountDomainAdminsSid (41) and
        ; WinAccountEnterpriseAdminsSid (48).
        System::Call '*(i 24, p 0, p 0, i 0, p 0, p 0) p .r2'
        ${If} $2 != 0
          StrCpy $3 0
          System::Call 'advapi32::LsaOpenPolicy(p 0, p r2, i 1, *p .r3) i .r4'
          System::Free $2
          ${If} $4 = 0
          ${AndIf} $3 != 0
            System::Alloc 68
            Pop $5
            ${If} $5 != 0
              System::Call '*(i 68) p .r6'
              ${If} $6 != 0
                StrCpy $7 0
                System::Call 'advapi32::LsaQueryInformationPolicy(p r3, i 5, *p .r7) i .r4'
                ${If} $4 = 0
                ${AndIf} $7 != 0
                  IntPtrOp $8 $7 + 8
                  System::Call '*$8(p .r8)'
                  ${If} $8 != 0
                    System::Call '*$6(i 68)'
                    System::Call 'advapi32::CreateWellKnownSid(i 38, p r8, p r5, p r6) i .r4'
                    ${If} $4 <> 0
                      System::Call 'advapi32::EqualSid(p r0, p r5) i .r1'
                    ${EndIf}
                  ${EndIf}
                  System::Call 'advapi32::LsaFreeMemory(p r7)'
                ${EndIf}
                ${If} $1 = 0
                  StrCpy $7 0
                  System::Call 'advapi32::LsaQueryInformationPolicy(p r3, i 3, *p .r7) i .r4'
                  ${If} $4 = 0
                  ${AndIf} $7 != 0
                    IntPtrOp $8 $7 + 8
                    System::Call '*$8(p .r8)'
                    ${If} $8 != 0
                      System::Call '*$6(i 68)'
                      System::Call 'advapi32::CreateWellKnownSid(i 41, p r8, p r5, p r6) i .r4'
                      ${If} $4 <> 0
                        System::Call 'advapi32::EqualSid(p r0, p r5) i .r1'
                      ${EndIf}
                      ${If} $1 = 0
                        System::Call '*$6(i 68)'
                        System::Call 'advapi32::CreateWellKnownSid(i 48, p r8, p r5, p r6) i .r4'
                        ${If} $4 <> 0
                          System::Call 'advapi32::EqualSid(p r0, p r5) i .r1'
                        ${EndIf}
                      ${EndIf}
                    ${EndIf}
                    System::Call 'advapi32::LsaFreeMemory(p r7)'
                  ${EndIf}
                ${EndIf}
                System::Free $6
              ${EndIf}
              System::Free $5
            ${EndIf}
            System::Call 'advapi32::LsaClose(p r3)'
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $1 <> 0
    StrCpy $0 "1"
  ${Else}
    StrCpy $0 "0"
  ${EndIf}
  Pop $8
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd
!macroend
!insertmacro DEFINE_TRUSTED_ADMIN_SID ""
!insertmacro DEFINE_TRUSTED_ADMIN_SID "un."

; Check that a single filesystem object has a trusted administrator owner AND a non-null DACL
; with no non-admin ALLOW ACE granting any bit in `write_mask`.
; `check_inheritable` modes:
;   "1" - target/creation directory: require trusted admin owner and check effective + OI/CI
;         inheritable ACEs (allowing CREATOR OWNER = WinCreatorOwnerSid 3 on inherit-only ACEs).
;   "0" - strict ancestor directory: require trusted admin owner and check effective ACEs only.
;   "2" - real non-SUBST fixed volume root (X:\) above a child directory with SE_DACL_PROTECTED:
;         check effective ACEs only, and accept a non-admin volume-root owner when X:\ carries
;         a High/System Mandatory Integrity Label with SYSTEM_MANDATORY_LABEL_NO_WRITE_UP.
; Stack: (top) check_inheritable ("0"|"1"|"2"), write_mask, path -> pushes "1"|"0".
!macro DEFINE_ADMIN_CONTROL_CHECKS UN
Function ${UN}FormatSidForDiag
  Exch $0
  Push $1
  Push $2
  Push $3
  StrCpy $1 "<invalid-sid>"
  ${If} $0 != 0
    System::Call 'advapi32::IsValidSid(p r0) i .r2'
    ${If} $2 <> 0
      StrCpy $2 0
      System::Call 'advapi32::ConvertSidToStringSidW(p r0, *p .r2) i .r3'
      ${If} $3 <> 0
      ${AndIf} $2 != 0
        System::Call '*$2(&w256 .r1)'
        System::Call 'kernel32::LocalFree(p r2)'
      ${EndIf}
    ${EndIf}
  ${EndIf}
  StrCpy $0 $1
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

Function ${UN}IsProtectedDacl
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  StrCpy $6 "0"
  ${If} $0 != ""
    StrCpy $1 0
    StrCpy $2 0
    ; SE_FILE_OBJECT=1, DACL_SECURITY_INFORMATION=4
    System::Call 'advapi32::GetNamedSecurityInfoW(w r0, i 1, i 4, p 0, p 0, *p .r1, p 0, *p .r2) i .r3'
    ${If} $3 = 0
    ${AndIf} $1 != 0
    ${AndIf} $2 != 0
      System::Call '*(i 0) p .r4'
      System::Call '*(i 0) p .r5'
      ${If} $4 != 0
      ${AndIf} $5 != 0
        System::Call 'advapi32::GetSecurityDescriptorControl(p r2, p r4, p r5) i .r3'
        ${If} $3 <> 0
          System::Call '*$4(&i2 .r3)'
          ; SE_DACL_PROTECTED = 0x1000
          IntOp $3 $3 & 0x1000
          ${If} $3 <> 0
            StrCpy $6 "1"
          ${EndIf}
        ${EndIf}
      ${EndIf}
      ${If} $5 != 0
        System::Free $5
      ${EndIf}
      ${If} $4 != 0
        System::Free $4
      ${EndIf}
    ${EndIf}
    ${If} $2 != 0
      System::Call 'kernel32::LocalFree(p r2)'
    ${EndIf}
  ${EndIf}
  StrCpy $0 $6
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

Function ${UN}IsRealFixedDriveRoot
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  StrCpy $4 "0"
  StrLen $1 $0
  ${If} $1 = 3
    StrCpy $1 $0 2 1
    ${If} $1 == ":\"
      ; DRIVE_FIXED = 3
      System::Call 'kernel32::GetDriveTypeW(w r0) i .r1'
      ${If} $1 = 3
        StrCpy $1 $0 2
        System::Call 'kernel32::QueryDosDeviceW(w r1, w .r2, i ${NSIS_MAX_STRLEN}) i .r3'
        ${If} $3 > 0
          ; Reject SUBST drive mappings, which begin with "\??\".
          StrCpy $1 $2 4
          ${If} $1 != "\??\"
            StrCpy $4 "1"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  StrCpy $0 $4
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

Function ${UN}HasHighMandatoryNoWriteUp
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  Push $8
  Push $9
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  StrCpy $R4 "0"
  ${If} $0 != ""
    StrCpy $1 0
    StrCpy $2 0
    ; SE_FILE_OBJECT=1, LABEL_SECURITY_INFORMATION=0x10 (readable without SeSecurityPrivilege)
    System::Call 'advapi32::GetNamedSecurityInfoW(w r0, i 1, i 0x10, p 0, p 0, p 0, *p .r1, *p .r2) i .r3'
    ${If} $3 = 0
    ${AndIf} $1 != 0
    ${AndIf} $2 != 0
      System::Call '*(i 0, i 0, i 0) p .r4'
      ${If} $4 != 0
        System::Call 'advapi32::GetAclInformation(p r1, p r4, i 12, i 2) i .r3'
        ${If} $3 <> 0
          System::Call '*$4(i .r5)'
          StrCpy $6 0
          ${DoWhile} $6 < $5
            StrCpy $7 0
            System::Call 'advapi32::GetAce(p r1, i r6, *p .r7) i .r3'
            ${If} $3 <> 0
            ${AndIf} $7 != 0
              System::Call '*$7(&i1 .r8, &i1 .r9, &i2 .R0, i .R1)'
              IntOp $R0 $R0 & 0xFFFF
              IntOp $9 $9 & 0x08 ; INHERIT_ONLY_ACE
              IntOp $R1 $R1 & 0x01 ; SYSTEM_MANDATORY_LABEL_NO_WRITE_UP
              ; SYSTEM_MANDATORY_LABEL_ACE_TYPE = 17
              ${If} $8 = 17
              ${AndIf} $9 = 0
              ${AndIf} $R0 >= 8
              ${AndIf} $R1 <> 0
                IntPtrOp $R2 $7 + 8
                System::Call 'advapi32::IsValidSid(p R2) i .r3'
                ${If} $3 <> 0
                  System::Call 'advapi32::GetLengthSid(p R2) i .r3'
                  IntOp $3 $3 + 8
                  ${If} $3 <= $R0
                    ; S-1-16-*: SECURITY_MANDATORY_LABEL_AUTHORITY = {0,0,0,0,0,16}
                    System::Call 'advapi32::GetSidIdentifierAuthority(p R2) p .r3'
                    ${If} $3 != 0
                      System::Call '*$3(&i4 .r8, &i1 .r9, &i1 .R3)'
                      ${If} $8 = 0
                      ${AndIf} $9 = 0
                      ${AndIf} $R3 = 16
                        System::Call 'advapi32::GetSidSubAuthorityCount(p R2) p .r3'
                        ${If} $3 != 0
                          System::Call '*$3(&i1 .r8)'
                          IntOp $8 $8 & 0xFF
                          ${If} $8 >= 1
                            System::Call 'advapi32::GetSidSubAuthority(p R2, i 0) p .r3'
                            ${If} $3 != 0
                              System::Call '*$3(i .r8)'
                              ; SECURITY_MANDATORY_HIGH_RID = 0x3000 (12288)
                              ${If} $8 >= 0x3000
                                StrCpy $R4 "1"
                                ${ExitDo}
                              ${EndIf}
                            ${EndIf}
                          ${EndIf}
                        ${EndIf}
                      ${EndIf}
                    ${EndIf}
                  ${EndIf}
                ${EndIf}
              ${EndIf}
            ${EndIf}
            IntOp $6 $6 + 1
          ${Loop}
        ${EndIf}
        System::Free $4
      ${EndIf}
    ${EndIf}
    ${If} $2 != 0
      System::Call 'kernel32::LocalFree(p r2)'
    ${EndIf}
  ${EndIf}
  StrCpy $0 $R4
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $9
  Pop $8
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

Function ${UN}CheckObjectAdminOnly
  Exch $2 ; check_inheritable ("0"|"1"|"2")
  Exch 1
  Exch $1 ; write_mask
  Exch 2
  Exch $0 ; path
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  Push $8
  Push $9
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push $R8
  StrCpy $R5 $2 ; check_inheritable mode
  StrCpy $R3 "0"
  StrCpy $R4 0
  StrCpy $2 0
  StrCpy $3 0
  ; SE_FILE_OBJECT=1, OWNER_SECURITY_INFORMATION(1)|DACL_SECURITY_INFORMATION(4)=5
  System::Call 'advapi32::GetNamedSecurityInfoW(w r0, i 1, i 5, *p .R4, p 0, *p .r2, p 0, *p .r3) i .r4'
  ${If} $4 <> 0
    ${If} $AdminCheckDetail == ""
      StrCpy $AdminCheckDetail "SD_QUERY_FAILED path=$0 err=$4"
    ${EndIf}
  ${ElseIf} $R4 = 0
    ${If} $AdminCheckDetail == ""
      StrCpy $AdminCheckDetail "OWNER_MISSING path=$0"
    ${EndIf}
  ${ElseIf} $2 = 0
    ${If} $AdminCheckDetail == ""
      StrCpy $AdminCheckDetail "NULL_DACL path=$0"
    ${EndIf}
  ${Else}
    Push $R4
    Call ${UN}IsTrustedAdminSid
    Pop $6
    ${If} $6 != "1"
    ${AndIf} $R5 == "2"
      ; A real fixed volume root above a child directory with SE_DACL_PROTECTED cannot have
      ; its DACL altered by an unelevated Medium-integrity owner when Mandatory Integrity
      ; Control enforces NO_WRITE_UP at High/System integrity.
      Push $0
      Call ${UN}HasHighMandatoryNoWriteUp
      Pop $6
    ${EndIf}
    ${If} $6 != "1"
      ${If} $AdminCheckDetail == ""
        Push $R4
        Call ${UN}FormatSidForDiag
        Pop $R8
        StrCpy $AdminCheckDetail "OWNER_UNTRUSTED path=$0 sid=$R8"
      ${EndIf}
    ${Else}
      ; ACL_SIZE_INFORMATION (12 bytes): AceCount, AclBytesInUse, AclBytesFree
      System::Call '*(i 0, i 0, i 0) p .r5'
      ${If} $5 = 0
        ${If} $AdminCheckDetail == ""
          StrCpy $AdminCheckDetail "ACL_QUERY_FAILED path=$0"
        ${EndIf}
      ${Else}
        System::Call 'advapi32::GetAclInformation(p r2, p r5, i 12, i 2) i .r6'
        ${If} $6 = 0
          ${If} $AdminCheckDetail == ""
            StrCpy $AdminCheckDetail "ACL_QUERY_FAILED path=$0"
          ${EndIf}
        ${Else}
          System::Call '*$5(i .r7)'
          StrCpy $R3 "1"
          StrCpy $8 0
          ${DoWhile} $8 < $7
            StrCpy $9 0
            System::Call 'advapi32::GetAce(p r2, i r8, *p .r9) i .r6'
            ${If} $6 = 0
            ${OrIf} $9 = 0
              ${If} $AdminCheckDetail == ""
                StrCpy $AdminCheckDetail "ACE_QUERY_FAILED path=$0 idx=$8"
              ${EndIf}
              StrCpy $R3 "0"
              ${ExitDo}
            ${EndIf}
            ; ACE_HEADER + ACCESS_MASK: Byte AceType, Byte AceFlags, Word AceSize, DWORD Mask
            System::Call '*$9(&i1 .R0, &i1 .R1, &i2 .R6, i .R7)'
            IntOp $R6 $R6 & 0xFFFF
            ${If} $R6 < 8
              ${If} $AdminCheckDetail == ""
                StrCpy $AdminCheckDetail "ACE_INVALID path=$0 idx=$8 size=$R6"
              ${EndIf}
              StrCpy $R3 "0"
              ${ExitDo}
            ${EndIf}
            ${If} $R0 = 0
            ${OrIf} $R0 = 9
              ; ACCESS_ALLOWED_ACE_TYPE (0) and ACCESS_ALLOWED_CALLBACK_ACE_TYPE (9) share
              ; Mask@4 and SidStart@8. Check ACE applicability first, then write_mask, then SID.
              ; INHERIT_ONLY_ACE(0x08) | CONTAINER_INHERIT_ACE(0x02) | OBJECT_INHERIT_ACE(0x01) = 0x0B.
              IntOp $R8 $R1 & 0x0B
              IntOp $6 $R8 & 0x08
              ${If} $6 = 0
              ${OrIf} $R5 == "1"
                ${If} $6 = 0
                ${OrIf} $R8 <> 0x08
                  IntOp $R2 $R7 & $1
                  ${If} $R2 <> 0
                    IntPtrOp $R2 $9 + 8
                    System::Call 'advapi32::IsValidSid(p R2) i .r6'
                    ${If} $6 = 0
                      ${If} $AdminCheckDetail == ""
                        StrCpy $AdminCheckDetail "ACE_INVALID path=$0 idx=$8 type=$R0"
                      ${EndIf}
                      StrCpy $R3 "0"
                      ${ExitDo}
                    ${EndIf}
                    System::Call 'advapi32::GetLengthSid(p R2) i .r6'
                    IntOp $6 $6 + 8
                    ${If} $6 > $R6
                      ${If} $AdminCheckDetail == ""
                        StrCpy $AdminCheckDetail "ACE_INVALID path=$0 idx=$8 size=$R6"
                      ${EndIf}
                      StrCpy $R3 "0"
                      ${ExitDo}
                    ${EndIf}
                    IntOp $6 $R8 & 0x08
                    ${If} $6 = 0
                      ; Effective ACE on this object: require a trusted admin SID.
                      Push $R2
                      Call ${UN}IsTrustedAdminSid
                      Pop $6
                      ${If} $6 != "1"
                        ${If} $AdminCheckDetail == ""
                          Push $R2
                          Call ${UN}FormatSidForDiag
                          Pop $R8
                          StrCpy $AdminCheckDetail "ACE_EFFECTIVE_WRITE path=$0 idx=$8 type=$R0 flags=$R1 mask=$R7 sid=$R8"
                        ${EndIf}
                        StrCpy $R3 "0"
                        ${ExitDo}
                      ${EndIf}
                    ${Else}
                      ; Inherit-only ACE propagating via OI/CI on a creation directory: allow
                      ; trusted admin SIDs or CREATOR OWNER (WinCreatorOwnerSid=3).
                      Push $R2
                      Call ${UN}IsTrustedAdminSid
                      Pop $6
                      ${If} $6 != "1"
                        System::Call 'advapi32::IsWellKnownSid(p R2, i 3) i .r6'
                        ${If} $6 <> 0
                          StrCpy $6 "1"
                        ${EndIf}
                        ${If} $6 != "1"
                          ${If} $AdminCheckDetail == ""
                            Push $R2
                            Call ${UN}FormatSidForDiag
                            Pop $R8
                            StrCpy $AdminCheckDetail "ACE_INHERITABLE_WRITE path=$0 idx=$8 type=$R0 flags=$R1 mask=$R7 sid=$R8"
                          ${EndIf}
                          StrCpy $R3 "0"
                          ${ExitDo}
                        ${EndIf}
                      ${EndIf}
                    ${EndIf}
                  ${EndIf}
                ${EndIf}
              ${EndIf}
            ${ElseIf} $R0 = 5
            ${OrIf} $R0 = 11
              ; ACCESS_ALLOWED_OBJECT_ACE_TYPE (5) and ACCESS_ALLOWED_CALLBACK_OBJECT_ACE_TYPE (11)
              ; carry Mask@4: check applicability first so inherit-only object ACEs on strict
              ; ancestors do not false-fail, skip read-only entries, else fail closed.
              IntOp $R8 $R1 & 0x0B
              IntOp $6 $R8 & 0x08
              ${If} $6 = 0
              ${OrIf} $R5 == "1"
                ${If} $6 = 0
                ${OrIf} $R8 <> 0x08
                  IntOp $R2 $R7 & $1
                  ${If} $R2 <> 0
                    ${If} $AdminCheckDetail == ""
                      StrCpy $AdminCheckDetail "ACE_OBJECT_WRITE path=$0 idx=$8 type=$R0 flags=$R1 mask=$R7"
                    ${EndIf}
                    StrCpy $R3 "0"
                    ${ExitDo}
                  ${EndIf}
                ${EndIf}
              ${EndIf}
            ${ElseIf} $R0 = 1
            ${OrIf} $R0 = 6
            ${OrIf} $R0 = 10
            ${OrIf} $R0 = 12
            ${OrIf} $R0 = 2
            ${OrIf} $R0 = 7
            ${OrIf} $R0 = 13
            ${OrIf} $R0 = 15
            ${OrIf} $R0 = 17
            ${OrIf} $R0 = 18
            ${OrIf} $R0 = 19
            ${OrIf} $R0 = 20
            ${OrIf} $R0 = 21
              ; ACCESS_DENIED* (1,6,10,12), audit/mandatory-label ACEs (2,7,13,15,17), and
              ; policy/attribute/filter ACEs (18,19,20,21) never grant discretionary access.
            ${Else}
              ; Fail closed on unknown ACE types.
              ${If} $AdminCheckDetail == ""
                StrCpy $AdminCheckDetail "ACE_UNSUPPORTED path=$0 idx=$8 type=$R0"
              ${EndIf}
              StrCpy $R3 "0"
              ${ExitDo}
            ${EndIf}
            IntOp $8 $8 + 1
          ${Loop}
        ${EndIf}
        System::Free $5
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $3 != 0
    System::Call 'kernel32::LocalFree(p r3)'
  ${EndIf}
  StrCpy $0 $R3
  Pop $R8
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $9
  Pop $8
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Exch $0
  Exch 2
  Pop $1
  Pop $2
FunctionEnd

; Verify that an elevated AllUsers directory has no reparse-point ancestors, trusted admin
; ownership, admin-only effective + inheritable DACL at the target/creation directory, and
; admin-only effective DACLs on all strict ancestors up to the drive root.
Function ${UN}IsAdminControlledDir
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  StrCpy $AdminCheckDetail ""
  StrCpy $4 "0"
  ${If} $0 != ""
    Push $0
    Call ${UN}HasReparseAncestor
    Pop $1
    ${If} $1 != "0"
      StrCpy $AdminCheckDetail "REPARSE_OR_ATTR path=$0"
    ${Else}
      Push $0
      Call ${UN}NormalizePath
      Pop $0
      ; On the target dir, check BOTH effective and inheritable write/delete/ACL ACEs.
      Push $0
      Push 0x500D0156
      Push "1"
      Call ${UN}CheckObjectAdminOnly
      Pop $4
      ${DoWhile} $4 == "1"
        StrLen $2 $0
        ${If} $2 <= 3
          ${ExitDo}
        ${EndIf}
        ; Remember whether the immediate child blocks inheritance via SE_DACL_PROTECTED
        ; before walking up to its parent directory.
        Push $0
        Call ${UN}IsProtectedDacl
        Pop $5
        StrCpy $3 $2
        ${Do}
          IntOp $3 $3 - 1
          ${If} $3 <= 2
            StrCpy $0 $0 3
            ${ExitDo}
          ${EndIf}
          StrCpy $1 $0 1 $3
          ${If} $1 == "\"
            StrCpy $0 $0 $3
            ${ExitDo}
          ${EndIf}
        ${Loop}
        StrLen $2 $0
        StrCpy $6 "0"
        ${If} $2 <= 3
        ${AndIf} $5 == "1"
          Push $0
          Call ${UN}IsRealFixedDriveRoot
          Pop $6
        ${EndIf}
        ${If} $6 == "1"
          ; A real non-SUBST fixed volume root cannot itself be renamed or deleted via DELETE
          ; or GENERIC_WRITE without FILE_DELETE_CHILD, and SE_DACL_PROTECTED on the child
          ; blocks DACL inheritance from X:\. Check root child-delete / DACL / owner rights
          ; (0x100C0040) and accept High/System Mandatory Integrity NO_WRITE_UP root owners.
          Push $0
          Push 0x100C0040
          Push "2"
          Call ${UN}CheckObjectAdminOnly
          Pop $4
        ${Else}
          ; On strict non-root ancestors (and unprotected roots), check effective
          ; delete/ACL/generic-write ACEs (0x500D0040) and require trusted admin ownership.
          Push $0
          Push 0x500D0040
          Push "0"
          Call ${UN}CheckObjectAdminOnly
          Pop $4
        ${EndIf}
      ${Loop}
    ${EndIf}
  ${EndIf}
  StrCpy $0 $4
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

; Verify an elevated AllUsers install destination that may not exist yet (fresh installs):
; walks up to the deepest existing ancestor (requiring missing children to fail strictly with
; ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND) and verifies that existing directory via
; IsAdminControlledDir (checking effective + inheritable ACLs where the new dir is created).
Function ${UN}IsAdminControlledInstallRoot
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  StrCpy $AdminCheckDetail ""
  StrCpy $4 "0"
  ${If} $0 != ""
    Push $0
    Call ${UN}NormalizePath
    Pop $0
    StrCpy $1 $0
    ${Do}
      System::Call 'kernel32::GetFileAttributesW(w r1) i .r2 ?e'
      Pop $3
      ${If} $2 <> -1
        IntOp $3 $2 & 0x0410 ; must be real directory, not file or reparse point
        ${If} $3 = 0x0010
          Push $1
          Call ${UN}IsAdminControlledDir
          Pop $4
        ${Else}
          StrCpy $AdminCheckDetail "NOT_PLAIN_DIR path=$1 attr=$2"
        ${EndIf}
        ${ExitDo}
      ${EndIf}
      ${If} $3 <> 2 ; ERROR_FILE_NOT_FOUND
      ${AndIf} $3 <> 3 ; ERROR_PATH_NOT_FOUND
        StrCpy $AdminCheckDetail "ATTR_QUERY_FAILED path=$1 err=$3"
        ${ExitDo}
      ${EndIf}
      StrLen $2 $1
      ${If} $2 <= 3
        StrCpy $AdminCheckDetail "ROOT_MISSING path=$1"
        ${ExitDo}
      ${EndIf}
      StrCpy $3 $2
      ${Do}
        IntOp $3 $3 - 1
        ${If} $3 <= 2
          StrCpy $1 $1 3
          ${ExitDo}
        ${EndIf}
        StrCpy $2 $1 1 $3
        ${If} $2 == "\"
          StrCpy $1 $1 $3
          ${ExitDo}
        ${EndIf}
      ${Loop}
    ${Loop}
  ${EndIf}
  StrCpy $0 $4
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

; Verify an existing file or directory write target under an elevated AllUsers update:
; if absent (ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND) and `require_exists` is "0",
; returns "1"; any other attribute error fails closed. If present, rejects reparse points,
; type mismatches, untrusted owners, or non-admin write/delete/ACL-change ACEs.
; Stack: (top) require_exists ("0"|"1"), expect_dir ("0"|"1"), path -> pushes "1"|"0".
Function ${UN}CheckAdminTarget
  Exch $2 ; require_exists
  Exch 1
  Exch $1 ; expect_dir
  Exch 2
  Exch $0 ; path
  Push $3
  Push $4
  Push $5
  StrCpy $4 "0"
  ${If} $0 != ""
    System::Call 'kernel32::GetFileAttributesW(w r0) i .r3 ?e'
    Pop $5
    ${If} $3 = -1
      ${If} $2 == "0"
        ${If} $5 = 2 ; ERROR_FILE_NOT_FOUND
        ${OrIf} $5 = 3 ; ERROR_PATH_NOT_FOUND
          StrCpy $4 "1"
        ${EndIf}
      ${EndIf}
    ${Else}
      IntOp $5 $3 & 0x0400 ; FILE_ATTRIBUTE_REPARSE_POINT
      ${If} $5 = 0
        IntOp $5 $3 & 0x0010 ; FILE_ATTRIBUTE_DIRECTORY
        ${If} $1 == "1"
          ${If} $5 <> 0
            Push $0
            Push 0x500D0156
            Push "1"
            Call ${UN}CheckObjectAdminOnly
            Pop $4
          ${EndIf}
        ${Else}
          ${If} $5 = 0
            Push $0
            Push 0x500D0156
            Push "0"
            Call ${UN}CheckObjectAdminOnly
            Pop $4
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  StrCpy $0 $4
  Pop $5
  Pop $4
  Pop $3
  Exch $0
  Exch 2
  Pop $1
  Pop $2
FunctionEnd

; Validate every intermediate directory component under `root_dir` along `rel_path` (each as
; an optional non-reparse admin-controlled directory) and then the final target with
; `(expect_dir, require_exists)`. Rejects traversal segments (`..`, `.`) and colons (`:`).
; Stack: (top) require_exists ("0"|"1"), expect_dir ("0"|"1"), rel_path, root_dir -> pushes "1"|"0".
Function ${UN}CheckAdminTargetChain
  Exch $3 ; require_exists
  Exch 1
  Exch $2 ; expect_dir
  Exch 2
  Exch $1 ; rel_path
  Exch 3
  Exch $0 ; root_dir
  Push $4
  Push $5
  Push $6
  Push $7
  Push $8
  Push $9
  Push $R0
  Push $R1
  StrCpy $9 "0"
  ${If} $0 != ""
  ${AndIf} $1 != ""
    StrCpy $4 $0
    StrCpy $5 0
    StrLen $6 $1
    StrCpy $8 0
    StrCpy $9 "1"
    ; Skip any leading separator (rejects empty/root-only strings via $8=0).
    ${DoWhile} $5 < $6
      StrCpy $R0 $1 1 $5
      ${If} $R0 == "\"
      ${OrIf} $R0 == "/"
        StrCpy $9 "0"
        ${ExitDo}
      ${EndIf}
      StrCpy $7 $5
      ${DoWhile} $7 < $6
        StrCpy $R0 $1 1 $7
        ${If} $R0 == "\"
        ${OrIf} $R0 == "/"
          ${ExitDo}
        ${EndIf}
        ${If} $R0 == ":"
          StrCpy $9 "0"
          ${ExitDo}
        ${EndIf}
        IntOp $7 $7 + 1
      ${Loop}
      ${If} $9 != "1"
        ${ExitDo}
      ${EndIf}
      IntOp $R0 $7 - $5
      StrCpy $R1 $1 $R0 $5
      StrCpy $5 $7
      ${DoWhile} $5 < $6
        StrCpy $R0 $1 1 $5
        ${If} $R0 != "\"
        ${AndIf} $R0 != "/"
          ${ExitDo}
        ${EndIf}
        IntOp $5 $5 + 1
      ${Loop}
      ${If} $R1 == ""
      ${OrIf} $R1 == "."
      ${OrIf} $R1 == ".."
        StrCpy $9 "0"
        ${ExitDo}
      ${EndIf}
      StrCpy $4 "$4\$R1"
      StrCpy $8 1
      ${If} $5 < $6
        Push $4
        Push "1"
        Push "0"
        Call ${UN}CheckAdminTarget
        Pop $9
      ${Else}
        Push $4
        Push $2
        Push $3
        Call ${UN}CheckAdminTarget
        Pop $9
      ${EndIf}
      ${If} $9 != "1"
        ${ExitDo}
      ${EndIf}
    ${Loop}
    ${If} $8 = 0
      StrCpy $9 "0"
    ${EndIf}
  ${EndIf}
  StrCpy $0 $9
  Pop $R1
  Pop $R0
  Pop $9
  Pop $8
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Exch $0
  Exch 3
  Pop $1
  Pop $3
  Pop $2
FunctionEnd
!macroend
!insertmacro DEFINE_ADMIN_CONTROL_CHECKS ""
!insertmacro DEFINE_ADMIN_CONTROL_CHECKS "un."

; Verify that the current (non-elevated) user can write to a fresh or existing install
; destination: walks up to the deepest existing ancestor (requiring missing children to
; fail strictly with ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND), rejects reparse-point
; ancestors, and probes either file creation inside an existing destination or temporary
; subdirectory + child-file creation inside the deepest existing ancestor when the
; destination does not exist yet (Windows NTFS distinguishes FILE_ADD_SUBDIRECTORY on a
; parent volume/folder from FILE_ADD_FILE directly in that parent).
; Stack: (top) path -> pushes "1"|"0".
Function CanCurrentUserWriteInstallRoot
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  StrCpy $4 "0"
  ${If} $0 != ""
    Push $0
    Call NormalizePath
    Pop $0
    StrCpy $1 $0
    ${Do}
      System::Call 'kernel32::GetFileAttributesW(w r1) i .r2 ?e'
      Pop $3
      ${If} $2 <> -1
        IntOp $3 $2 & 0x0410 ; must be real directory, not file or reparse point
        ${If} $3 = 0x0010
          Push $1
          Call HasReparseAncestor
          Pop $3
          ${If} $3 == "0"
            System::Call 'kernel32::GetCurrentProcessId() i .r5'
            System::Call 'kernel32::GetTickCount() i .r6'
            StrCpy $2 $1 1 -1
            ${If} $2 == "\"
              StrCpy $7 "$1.localsr-write-check-$5-$6"
            ${Else}
              StrCpy $7 "$1\.localsr-write-check-$5-$6"
            ${EndIf}
            ${If} $1 == $0
              ; Existing destination: probe direct file creation inside $1.
              ; GENERIC_WRITE=0x40000000, share=0, CREATE_NEW=1,
              ; FILE_ATTRIBUTE_TEMPORARY|FILE_FLAG_DELETE_ON_CLOSE|FILE_FLAG_OPEN_REPARSE_POINT=0x04200100
              System::Call 'kernel32::CreateFileW(w r7, i 0x40000000, i 0, p 0, i 1, i 0x04200100, p 0) p .r2'
              ${If} $2 != -1
              ${AndIf} $2 != 0
                System::Call 'kernel32::CloseHandle(p r2)'
                StrCpy $4 "1"
              ${EndIf}
            ${Else}
              ; Nonexistent destination: probe directory creation under $1 and file creation inside it.
              System::Call 'kernel32::CreateDirectoryW(w r7, p 0) i .r2'
              ${If} $2 <> 0
                StrCpy $3 "$7\probe"
                System::Call 'kernel32::CreateFileW(w r3, i 0x40000000, i 0, p 0, i 1, i 0x04200100, p 0) p .r2'
                ${If} $2 != -1
                ${AndIf} $2 != 0
                  System::Call 'kernel32::CloseHandle(p r2)'
                  StrCpy $4 "1"
                ${EndIf}
                System::Call 'kernel32::RemoveDirectoryW(w r7) i .r2'
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
        ${ExitDo}
      ${EndIf}
      ${If} $3 <> 2 ; ERROR_FILE_NOT_FOUND
      ${AndIf} $3 <> 3 ; ERROR_PATH_NOT_FOUND
        ${ExitDo}
      ${EndIf}
      StrLen $2 $1
      ${If} $2 <= 3
        ${ExitDo}
      ${EndIf}
      StrCpy $3 $2
      ${Do}
        IntOp $3 $3 - 1
        ${If} $3 <= 2
          StrCpy $1 $1 3
          ${ExitDo}
        ${EndIf}
        StrCpy $2 $1 1 $3
        ${If} $2 == "\"
          StrCpy $1 $1 $3
          ${ExitDo}
        ${EndIf}
      ${Loop}
    ${Loop}
  ${EndIf}
  StrCpy $0 $4
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

; Verify that a Windows executable has a valid Microsoft Authenticode signature
; (WinVerifyTrust WINTRUST_ACTION_GENERIC_VERIFY_V2 + CERT_CHAIN_POLICY_MICROSOFT_ROOT
; chain verification + signer simple display name "Microsoft Corporation" or
; "Microsoft Windows"). Stack: (top) path -> pushes "1"|"0".
Function VerifyMicrosoftAuthenticode
  Exch $0 ; path
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  Push $8
  Push $9
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  StrCpy $R3 "0"
  ${If} $0 != ""
    ; WINTRUST_FILE_INFO (16 bytes on 32-bit): cbStruct, pcwszFilePath, hFile, pgKnownSubject
    System::Call '*(i 16, w r0, p 0, p 0) p .r1'
    ; WINTRUST_ACTION_GENERIC_VERIFY_V2 = {00AAC56B-CD44-11d0-8CC2-00C04FC295EE}
    System::Call '*(i 0x00AAC56B, &i2 0xCD44, &i2 0x11D0, &i1 0x8C, &i1 0xC2, &i1 0x00, &i1 0xC0, &i1 0x4F, &i1 0xC2, &i1 0x95, &i1 0xEE) p .r2'
    ; WINTRUST_DATA (52 bytes on 32-bit): WTD_UI_NONE(2), WTD_REVOKE_NONE(0), WTD_CHOICE_FILE(1), WTD_STATEACTION_VERIFY(1)
    System::Call '*(i 52, p 0, p 0, i 2, i 0, i 1, p r1, i 1, p 0, p 0, i 0, i 0, p 0) p .r3'
    System::Call 'wintrust::WinVerifyTrust(p 0, p r2, p r3) i .r4'
    IntPtrOp $5 $3 + 32 ; hWVTStateData offset
    System::Call '*$5(p .r5)'
    ${If} $4 = 0
    ${AndIf} $5 != 0
      System::Call 'wintrust::WTHelperProvDataFromStateData(p r5) p .r6'
      ${If} $6 != 0
        System::Call 'wintrust::WTHelperGetProvSignerFromChain(p r6, i 0, i 0, i 0) p .r7'
        ${If} $7 != 0
          ; Require the verified signer chain to terminate at an official Microsoft root
          ; (CERT_CHAIN_POLICY_MICROSOFT_ROOT = 7): check Microsoft product root (dwFlags = 0)
          ; or Microsoft application root (MICROSOFT_ROOT_CERT_CHAIN_POLICY_CHECK_APPLICATION_ROOT_FLAG = 0x20000,
          ; used by Microsoft Root Certificate Authority 2011 / WebView2 installers). Never allow test roots.
          ; On 32-bit x86, CRYPT_PROVIDER_SGNR.cbStruct >= 44 and pChainContext is at offset 40.
          StrCpy $R1 "0"
          System::Call '*$7(i .R4)'
          ${If} $R4 >= 44
            IntPtrOp $R4 $7 + 40 ; CRYPT_PROVIDER_SGNR.pChainContext
            System::Call '*$R4(p .R4)'
            ${If} $R4 != 0
              ; CERT_CHAIN_POLICY_PARA (12 bytes): cbSize, dwFlags, pvExtraPolicyPara
              System::Call '*(i 12, i 0, p 0) p .R5'
              ; CERT_CHAIN_POLICY_STATUS (20 bytes): cbSize, dwError, lChainIndex, lElementIndex, pvExtraPolicyStatus
              System::Call '*(i 20, i 0, i 0, i 0, p 0) p .R6'
              ${If} $R5 != 0
              ${AndIf} $R6 != 0
                System::Call 'crypt32::CertVerifyCertificateChainPolicy(p 7, p R4, p R5, p R6) i .R0'
                ${If} $R0 <> 0
                  IntPtrOp $R2 $R6 + 4 ; CERT_CHAIN_POLICY_STATUS.dwError
                  System::Call '*$R2(i .R2)'
                  ${If} $R2 = 0
                    StrCpy $R1 "1"
                  ${EndIf}
                ${EndIf}
                ${If} $R1 != "1"
                  ; Retry with MICROSOFT_ROOT_CERT_CHAIN_POLICY_CHECK_APPLICATION_ROOT_FLAG (0x00020000).
                  IntPtrOp $R2 $R5 + 4
                  System::Call '*$R2(i 0x00020000)'
                  IntPtrOp $R2 $R6 + 4
                  System::Call '*$R2(i 0)'
                  System::Call 'crypt32::CertVerifyCertificateChainPolicy(p 7, p R4, p R5, p R6) i .R0'
                  ${If} $R0 <> 0
                    IntPtrOp $R2 $R6 + 4
                    System::Call '*$R2(i .R2)'
                    ${If} $R2 = 0
                      StrCpy $R1 "1"
                    ${EndIf}
                  ${EndIf}
                ${EndIf}
              ${EndIf}
              ${If} $R6 != 0
                System::Free $R6
              ${EndIf}
              ${If} $R5 != 0
                System::Free $R5
              ${EndIf}
            ${EndIf}
          ${EndIf}
          ${If} $R1 == "1"
            System::Call 'wintrust::WTHelperGetProvCertFromChain(p r7, i 0) p .r8'
            ${If} $8 != 0
              IntPtrOp $9 $8 + 4 ; CRYPT_PROVIDER_CERT.pCert offset
              System::Call '*$9(p .r9)'
              ${If} $9 != 0
                System::Alloc 520
                Pop $R0
                ${If} $R0 != 0
                  ; CERT_NAME_SIMPLE_DISPLAY_TYPE = 4
                  System::Call 'crypt32::CertGetNameStringW(p r9, i 4, i 0, p 0, p R0, i 260) i .R1'
                  ${If} $R1 > 1
                    System::Call '*$R0(&w260 .R2)'
                    ${If} $R2 == "Microsoft Corporation"
                    ${OrIf} $R2 == "Microsoft Windows"
                      StrCpy $R3 "1"
                    ${EndIf}
                  ${EndIf}
                  System::Free $R0
                ${EndIf}
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
    ; Always close WVT state data when allocated (WTD_STATEACTION_CLOSE = 2 at offset 28).
    ${If} $5 != 0
      IntPtrOp $6 $3 + 28
      System::Call '*$6(i 2)'
      System::Call 'wintrust::WinVerifyTrust(p 0, p r2, p r3)'
    ${EndIf}
    System::Free $3
    System::Free $2
    System::Free $1
  ${EndIf}
  StrCpy $0 $R3
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $9
  Pop $8
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

; Launch an elevated child via ShellExecuteExW(runas) with SEE_MASK_NOCLOSEPROCESS, wait for
; it to exit, relay its exit code via SetErrorLevel, and quit. Requires a valid process handle,
; WAIT_OBJECT_0, and a successful GetExitCodeProcess call (failing closed with 1 otherwise).
; Returns only if UAC failed or was cancelled. Stack: (top) params, exe_path, hwnd.
!macro DEFINE_ELEVATE_AND_WAIT UN
Function ${UN}ElevateAndWait
  Exch $2 ; params
  Exch 1
  Exch $1 ; exe_path
  Exch 2
  Exch $0 ; hwnd
  Push $3
  Push $4
  Push $5
  Push $6
  ; 32-bit SHELLEXECUTEINFOW (60 bytes): fMask = SEE_MASK_NOCLOSEPROCESS (0x40), nShow = 1
  System::Call '*(i 60, i 0x40, p r0, w "runas", w r1, w r2, w "", i 1, p 0, p 0, p 0, p 0, i 0, p 0, p 0) p .r3'
  System::Call 'shell32::ShellExecuteExW(p r3) i .r4'
  ${If} $4 <> 0
    System::Call '*$3(i,i,p,p,p,p,p,i,p,p,p,p,i,p,p .r5)'
    System::Free $3
    StrCpy $6 1
    ${If} $5 != 0
      System::Call 'kernel32::WaitForSingleObject(p r5, i -1) i .r4'
      ${If} $4 = 0
        System::Call 'kernel32::GetExitCodeProcess(p r5, *i .r4) i .r3'
        ${If} $3 <> 0
          StrCpy $6 $4
        ${EndIf}
      ${EndIf}
      System::Call 'kernel32::CloseHandle(p r5)'
    ${EndIf}
    SetErrorLevel $6
    Quit
  ${EndIf}
  System::Free $3
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $0
  Pop $2
  Pop $1
FunctionEnd
!macroend
!insertmacro DEFINE_ELEVATE_AND_WAIT ""
!insertmacro DEFINE_ELEVATE_AND_WAIT "un."

; Resolve `/LOCALSR_ENGINE_MANAGED=1` safely. Measures the real Win32 command line BEFORE
; ${GetOptions} so NSIS's 1024-char `$CMDLINE` limit cannot silently truncate or spoof the
; flag, and when `/ARGS` is present (legacy 0.6.4 replay) accepts ONLY an exact terminal
; ` /LOCALSR_ENGINE_MANAGED=1` token.
Function ResolveEngineManagedFlag
  Push $0
  Push $1
  Push $2
  Push $3
  StrCpy $0 "0"
  System::Call 'kernel32::GetCommandLineW() p .r1'
  System::Call 'kernel32::lstrlenW(p r1) i .r2'
  ${If} $2 >= 1015
    StrCpy $0 "TRUNCATED"
    Goto resolve_managed_done
  ${EndIf}
  ${StrCase} $2 $CMDLINE "U"
  ${StrLoc} $1 $2 "/ARGS" ">"
  ${If} $1 != ""
    StrCpy $2 $CMDLINE
    ${Do}
      StrLen $1 $2
      ${If} $1 = 0
        ${ExitDo}
      ${EndIf}
      StrCpy $3 $2 1 -1
      ${If} $3 != " "
        ${ExitDo}
      ${EndIf}
      IntOp $1 $1 - 1
      StrCpy $2 $2 $1
    ${Loop}
    StrCpy $3 $2 "" -26
    ${If} $3 == " /LOCALSR_ENGINE_MANAGED=1"
      StrCpy $0 "1"
    ${EndIf}
  ${Else}
    ${GetOptions} $CMDLINE "/LOCALSR_ENGINE_MANAGED=" $1
    ${IfNot} ${Errors}
      ${If} $1 == "1"
        StrCpy $0 "1"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  resolve_managed_done:
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

; Exclusively write `$INSTDIR\.update-completed` without following symlinks or reparse
; points (`CREATE_NEW | FILE_FLAG_OPEN_REPARSE_POINT`). Pushes "1" on success, else "0".
Function WriteUpdateCompletedMarker
  Exch $0 ; ASCII token text
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  StrCpy $5 "0"
  ${If} $0 != ""
    Push $INSTDIR
    Call HasReparseAncestor
    Pop $1
    ${If} $1 == "0"
      StrCpy $2 "$INSTDIR\.update-completed"
      System::Call 'kernel32::GetFileAttributesW(w r2) i .r1'
      ${If} $1 <> -1
        IntOp $3 $1 & 0x0410 ; FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY
        ${If} $3 <> 0
          Goto marker_done
        ${EndIf}
        System::Call 'kernel32::DeleteFileW(w r2) i .r3'
        ${If} $3 = 0
          Goto marker_done
        ${EndIf}
      ${EndIf}
      ; GENERIC_WRITE=0x40000000, share=0, CREATE_NEW=1,
      ; FILE_ATTRIBUTE_NORMAL|FILE_FLAG_OPEN_REPARSE_POINT=0x00200080
      System::Call 'kernel32::CreateFileW(w r2, i 0x40000000, i 0, p 0, i 1, i 0x00200080, p 0) p .r1'
      ${If} $1 != -1
      ${AndIf} $1 != 0
        StrLen $3 $0
        System::Call 'kernel32::WriteFile(p r1, m r0, i r3, *i .r4, p 0) i .r2'
        System::Call 'kernel32::CloseHandle(p r1)'
        ${If} $2 <> 0
        ${AndIf} $4 = $3
          StrCpy $5 "1"
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  marker_done:
  StrCpy $0 $5
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

; Recursively remove children of a verified open directory handle using handle-based
; enumeration (`GetFileInformationByHandleEx(FileFullDirectoryInfo)`), relative opens
; (`NtOpenFile` with `RootDirectory` + `FILE_OPEN_REPARSE_POINT`), and handle-based
; deletion (`SetFileInformationByHandle(FileDispositionInfo)`). Never traverses junctions,
; symlinks, or replaceable pathnames. Returns "1" iff all entries were cleanly removed, else "0".
Function un.RemoveDirHandleInner
  Exch $0 ; verified open directory HANDLE
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  Push $8
  Push $9
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  StrCpy $R7 "0"
  System::Alloc 16384
  Pop $1
  ${If} $1 != 0
    StrCpy $R7 "1"
    StrCpy $2 15 ; FileFullDirectoryRestartInfo (15), then FileFullDirectoryInfo (14)
    ${Do}
      System::Call 'kernel32::GetFileInformationByHandleEx(p r0, i r2, p r1, i 16384) i .r3 ?e'
      Pop $R6
      StrCpy $2 14
      ${If} $3 = 0
        ; Only ERROR_NO_MORE_FILES (18) represents clean end-of-enumeration.
        ${If} $R6 <> 18
          StrCpy $R7 "0"
        ${EndIf}
        ${ExitDo}
      ${EndIf}
      StrCpy $4 $1
      ${Do}
        ; FILE_FULL_DIR_INFO: NextEntryOffset@0, FileAttributes@56, FileNameLength@60, FileName@68
        System::Call '*$4(i .r5)'
        IntPtrOp $8 $4 + 56
        System::Call '*$8(i .r6, i .r7)'
        IntPtrOp $8 $4 + 68
        StrCpy $9 0
        ${If} $7 = 0
        ${OrIf} $7 > 65534
          StrCpy $9 1
          StrCpy $R7 "0"
        ${ElseIf} $7 = 2
          System::Call '*$8(&i2 .R0)'
          ${If} $R0 = 46 ; "."
            StrCpy $9 1
          ${EndIf}
        ${ElseIf} $7 = 4
          System::Call '*$8(&i2 .R0, &i2 .R1)'
          ${If} $R0 = 46
          ${AndIf} $R1 = 46 ; ".."
            StrCpy $9 1
          ${EndIf}
        ${EndIf}
        ${If} $9 = 0
          IntOp $9 $6 & 0x0400 ; FILE_ATTRIBUTE_REPARSE_POINT
          ${If} $9 <> 0
            ; Refuse reparse points and report cleanup incomplete.
            StrCpy $R7 "0"
          ${Else}
            ; UNICODE_STRING { Length, MaximumLength, Buffer }
            System::Call '*(&i2 r7, &i2 r7, p r8) p .R0'
            ; 32-bit OBJECT_ATTRIBUTES (24 bytes): OBJ_CASE_INSENSITIVE = 0x40
            System::Call '*(i 24, p r0, p R0, i 0x40, p 0, p 0) p .R1'
            ; IO_STATUS_BLOCK (8 bytes on 32-bit)
            System::Call '*(p 0, p 0) p .R2'
            IntOp $9 $6 & 0x0010 ; FILE_ATTRIBUTE_DIRECTORY
            ${If} $9 = 0
              ; DELETE|FILE_READ_ATTRIBUTES|SYNCHRONIZE=0x00110080, share=READ|WRITE(3),
              ; FILE_OPEN_REPARSE_POINT|FILE_NON_DIRECTORY_FILE|FILE_SYNCHRONOUS_IO_NONALERT=0x00200060
              System::Call 'ntdll::NtOpenFile(*p .R3, i 0x00110080, p R1, p R2, i 3, i 0x00200060) i .R4'
              ${If} $R4 = 0
              ${AndIf} $R3 != 0
                System::Call '*(i 0, i 0) p .R5'
                ; FileAttributeTagInfo = 9
                System::Call 'kernel32::GetFileInformationByHandleEx(p R3, i 9, p R5, i 8) i .R4'
                ${If} $R4 <> 0
                  System::Call '*$R5(i .R6)'
                  IntOp $R6 $R6 & 0x0410
                  ${If} $R6 = 0
                    System::Call '*(&i1 1) p .R6'
                    System::Call 'kernel32::SetFileInformationByHandle(p R3, i 4, p R6, i 1) i .R4'
                    System::Free $R6
                    ${If} $R4 = 0
                      StrCpy $R7 "0"
                    ${EndIf}
                  ${Else}
                    StrCpy $R7 "0"
                  ${EndIf}
                ${Else}
                  StrCpy $R7 "0"
                ${EndIf}
                System::Free $R5
                System::Call 'kernel32::CloseHandle(p R3)'
              ${ElseIf} $R4 <> 0xC0000034 ; STATUS_OBJECT_NAME_NOT_FOUND
              ${AndIf} $R4 <> 0xC000003A ; STATUS_OBJECT_PATH_NOT_FOUND
                StrCpy $R7 "0"
              ${EndIf}
            ${Else}
              ; DELETE|FILE_LIST_DIRECTORY|FILE_READ_ATTRIBUTES|SYNCHRONIZE=0x00110081, share=3 (no delete),
              ; FILE_OPEN_REPARSE_POINT|FILE_DIRECTORY_FILE|FILE_SYNCHRONOUS_IO_NONALERT=0x00200021
              System::Call 'ntdll::NtOpenFile(*p .R3, i 0x00110081, p R1, p R2, i 3, i 0x00200021) i .R4'
              ${If} $R4 = 0
              ${AndIf} $R3 != 0
                System::Call '*(i 0, i 0) p .R5'
                System::Call 'kernel32::GetFileInformationByHandleEx(p R3, i 9, p R5, i 8) i .R4'
                ${If} $R4 <> 0
                  System::Call '*$R5(i .R6)'
                  IntOp $R6 $R6 & 0x0410
                  ${If} $R6 = 0x0010
                    Push $R3
                    Call un.RemoveDirHandleInner
                    Pop $R4
                    ${If} $R4 != "1"
                      StrCpy $R7 "0"
                    ${EndIf}
                    System::Call '*(&i1 1) p .R6'
                    System::Call 'kernel32::SetFileInformationByHandle(p R3, i 4, p R6, i 1) i .R4'
                    System::Free $R6
                    ${If} $R4 = 0
                      StrCpy $R7 "0"
                    ${EndIf}
                  ${Else}
                    StrCpy $R7 "0"
                  ${EndIf}
                ${Else}
                  StrCpy $R7 "0"
                ${EndIf}
                System::Free $R5
                System::Call 'kernel32::CloseHandle(p R3)'
              ${ElseIf} $R4 <> 0xC0000034 ; STATUS_OBJECT_NAME_NOT_FOUND
              ${AndIf} $R4 <> 0xC000003A ; STATUS_OBJECT_PATH_NOT_FOUND
                StrCpy $R7 "0"
              ${EndIf}
            ${EndIf}
            System::Free $R2
            System::Free $R1
            System::Free $R0
          ${EndIf}
        ${EndIf}
        ${If} $5 = 0
          ${ExitDo}
        ${EndIf}
        IntPtrOp $4 $4 + $5
      ${Loop}
    ${Loop}
    System::Free $1
  ${EndIf}
  StrCpy $0 $R7
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $9
  Pop $8
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

; Safely remove a directory tree without following reparse points. Returns "1" if removed
; or already absent, and "0" on trust failure or incomplete removal.
Function un.RemoveDirNoReparse
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  StrCpy $5 "0"
  ${If} $0 != ""
    System::Call 'kernel32::GetFileAttributesW(w r0) i .r1 ?e'
    Pop $2
    ${If} $1 = -1
      ${If} $2 = 2 ; ERROR_FILE_NOT_FOUND
      ${OrIf} $2 = 3 ; ERROR_PATH_NOT_FOUND
        StrCpy $5 "1"
      ${EndIf}
      Goto remove_dir_done
    ${EndIf}
    ${If} $UninstallerElevated <> 0
      Push $0
      Call un.IsAdminControlledDir
      Pop $1
      ${If} $1 != "1"
        Goto remove_dir_done
      ${EndIf}
    ${Else}
      Push $0
      Call un.HasReparseAncestor
      Pop $1
      ${If} $1 != "0"
        Goto remove_dir_done
      ${EndIf}
    ${EndIf}
    ; Open pinned root directory handle without FILE_SHARE_DELETE and without following reparse points.
    ; DELETE|FILE_LIST_DIRECTORY|FILE_READ_ATTRIBUTES|SYNCHRONIZE=0x00110081, share=READ|WRITE(3),
    ; OPEN_EXISTING=3, FILE_FLAG_BACKUP_SEMANTICS|FILE_FLAG_OPEN_REPARSE_POINT=0x02200000
    System::Call 'kernel32::CreateFileW(w r0, i 0x00110081, i 3, p 0, i 3, i 0x02200000, p 0) p .r1 ?e'
    Pop $2
    ${If} $1 = -1
    ${OrIf} $1 = 0
      ${If} $2 = 2 ; ERROR_FILE_NOT_FOUND
      ${OrIf} $2 = 3 ; ERROR_PATH_NOT_FOUND
        StrCpy $5 "1"
      ${EndIf}
    ${Else}
      System::Call '*(i 0, i 0) p .r2'
      System::Call 'kernel32::GetFileInformationByHandleEx(p r1, i 9, p r2, i 8) i .r3'
      ${If} $3 <> 0
        System::Call '*$2(i .r4)'
        IntOp $4 $4 & 0x0410
        ${If} $4 = 0x0010
          Push $1
          Call un.RemoveDirHandleInner
          Pop $3
          ${If} $3 == "1"
            System::Call '*(&i1 1) p .r4'
            System::Call 'kernel32::SetFileInformationByHandle(p r1, i 4, p r4, i 1) i .r3'
            System::Free $4
            ${If} $3 <> 0
              StrCpy $5 "1"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
      System::Free $2
      System::Call 'kernel32::CloseHandle(p r1)'
    ${EndIf}
  ${EndIf}
  remove_dir_done:
  StrCpy $0 $5
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

; Delete a single relative file or empty directory under an already verified, pinned open
; `$INSTDIR` handle by walking every intermediate directory component through `NtOpenFile`
; with `RootDirectory` + `FILE_OPEN_REPARSE_POINT`, verifying `FileAttributeTagInfo` at every
; hop, and marking the leaf deleted via `SetFileInformationByHandle(FileDispositionInfo)`.
; Stack: (top) allow_in_use ("0"|"1"), expect_dir ("0"|"1"), rel_path, root_handle -> pushes "1"|"0".
Function un.DeleteRelativeInRoot
  Exch $3 ; allow_in_use
  Exch 1
  Exch $2 ; expect_dir
  Exch 2
  Exch $1 ; rel_path
  Exch 3
  Exch $0 ; root_handle
  Push $4
  Push $5
  Push $6
  Push $7
  Push $8
  Push $9
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  Push $R7
  Push $R8
  StrCpy $R8 "0"
  StrCpy $4 $0 ; current open directory handle
  ${If} $0 != 0
  ${AndIf} $0 != -1
  ${AndIf} $1 != ""
    StrCpy $5 0
    StrLen $6 $1
    StrCpy $R8 "1"
    StrCpy $8 0
    ${DoWhile} $5 < $6
      StrCpy $R0 $1 1 $5
      ${If} $R0 == "\"
      ${OrIf} $R0 == "/"
        StrCpy $R8 "0"
        ${ExitDo}
      ${EndIf}
      StrCpy $7 $5
      ${DoWhile} $7 < $6
        StrCpy $R0 $1 1 $7
        ${If} $R0 == "\"
        ${OrIf} $R0 == "/"
          ${ExitDo}
        ${EndIf}
        ${If} $R0 == ":"
          StrCpy $R8 "0"
          ${ExitDo}
        ${EndIf}
        IntOp $7 $7 + 1
      ${Loop}
      ${If} $R8 != "1"
        ${ExitDo}
      ${EndIf}
      IntOp $R0 $7 - $5
      StrCpy $R1 $1 $R0 $5
      StrCpy $5 $7
      ${DoWhile} $5 < $6
        StrCpy $R0 $1 1 $5
        ${If} $R0 != "\"
        ${AndIf} $R0 != "/"
          ${ExitDo}
        ${EndIf}
        IntOp $5 $5 + 1
      ${Loop}
      ${If} $R1 == ""
      ${OrIf} $R1 == "."
      ${OrIf} $R1 == ".."
        StrCpy $R8 "0"
        ${ExitDo}
      ${EndIf}
      StrLen $R2 $R1
      ${If} $R2 = 0
      ${OrIf} $R2 > 255
        StrCpy $R8 "0"
        ${ExitDo}
      ${EndIf}
      StrCpy $8 1
      ; Inline UTF-16LE buffer (260 WCHARs) + UNICODE_STRING + OBJECT_ATTRIBUTES + IO_STATUS_BLOCK
      IntOp $R2 $R2 * 2
      IntOp $R3 $R2 + 2
      System::Call '*(&w260 R1) p .R4'
      System::Call '*(&i2 R2, &i2 R3, p R4) p .R5'
      System::Call '*(i 24, p r4, p R5, i 0x40, p 0, p 0) p .R6'
      System::Call '*(p 0, p 0) p .R7'
      ${If} $5 < $6
        ; Intermediate ancestor directory: open relative without following reparse points.
        System::Call 'ntdll::NtOpenFile(*p .r9, i 0x00100081, p R6, p R7, i 3, i 0x00200021) i .R0'
        System::Free $R7
        System::Free $R6
        System::Free $R5
        System::Free $R4
        ${If} $R0 = 0xC0000034 ; STATUS_OBJECT_NAME_NOT_FOUND
        ${OrIf} $R0 = 0xC000003A ; STATUS_OBJECT_PATH_NOT_FOUND
          ${ExitDo}
        ${EndIf}
        ${If} $R0 <> 0
        ${OrIf} $9 = 0
          StrCpy $R8 "0"
          ${ExitDo}
        ${EndIf}
        System::Call '*(i 0, i 0) p .R4'
        System::Call 'kernel32::GetFileInformationByHandleEx(p r9, i 9, p R4, i 8) i .R0'
        StrCpy $R2 0
        ${If} $R0 <> 0
          System::Call '*$R4(i .R2)'
        ${EndIf}
        System::Free $R4
        IntOp $R2 $R2 & 0x0410
        ${If} $R0 = 0
        ${OrIf} $R2 <> 0x0010
          System::Call 'kernel32::CloseHandle(p r9)'
          StrCpy $R8 "0"
          ${ExitDo}
        ${EndIf}
        ${If} $4 != $0
          System::Call 'kernel32::CloseHandle(p r4)'
        ${EndIf}
        StrCpy $4 $9
      ${Else}
        ; Final target component under verified parent handle `$4`.
        ; FILE_WRITE_ATTRIBUTES (0x100) lets a read-only leaf be cleared through this handle.
        ${If} $2 == "1"
          System::Call 'ntdll::NtOpenFile(*p .r9, i 0x00110181, p R6, p R7, i 3, i 0x00200021) i .R0'
        ${Else}
          System::Call 'ntdll::NtOpenFile(*p .r9, i 0x00110180, p R6, p R7, i 3, i 0x00200060) i .R0'
        ${EndIf}
        System::Free $R7
        System::Free $R6
        System::Free $R5
        System::Free $R4
        ${If} $R0 = 0xC0000034 ; STATUS_OBJECT_NAME_NOT_FOUND
        ${OrIf} $R0 = 0xC000003A ; STATUS_OBJECT_PATH_NOT_FOUND
          ${ExitDo}
        ${EndIf}
        ${If} $3 == "1"
          ${If} $R0 = 0xC0000043 ; STATUS_SHARING_VIOLATION
          ${OrIf} $R0 = 0xC0000121 ; STATUS_CANNOT_DELETE
            StrCpy $UninstallSelfLocked 1
            ${ExitDo}
          ${EndIf}
        ${EndIf}
        ${If} $R0 <> 0
        ${OrIf} $9 = 0
          StrCpy $R8 "0"
          ${ExitDo}
        ${EndIf}
        System::Call '*(i 0, i 0) p .R4'
        System::Call 'kernel32::GetFileInformationByHandleEx(p r9, i 9, p R4, i 8) i .R0'
        StrCpy $R2 0
        ${If} $R0 <> 0
          System::Call '*$R4(i .R2)'
        ${EndIf}
        System::Free $R4
        StrCpy $R6 $R2
        IntOp $R2 $R2 & 0x0410
        StrCpy $R3 0
        ${If} $2 == "1"
          ${If} $R0 <> 0
          ${AndIf} $R2 = 0x0010
            StrCpy $R3 1
          ${EndIf}
        ${Else}
          ${If} $R0 <> 0
          ${AndIf} $R2 = 0
            StrCpy $R3 1
          ${EndIf}
        ${EndIf}
        ${If} $R3 = 0
          StrCpy $R8 "0"
        ${Else}
          ; A read-only leaf refuses FileDispositionInfo: clear the flag through the same
          ; handle first (FileBasicInfo, zero times keep the timestamps; NORMAL if nothing
          ; else is left), but only when a file has a single hard link (nNumberOfLinks == 1)
          ; so clearing read-only never mutates a hard-linked twin outside the install folder.
          IntOp $R5 $R6 & 0x0001
          ${If} $R5 <> 0
            StrCpy $R0 0
            ${If} $2 == "1"
              StrCpy $R0 1
            ${Else}
              System::Call '*(i,i,i,i,i,i,i,i,i,i,i,i,i) p .R4'
              System::Call 'kernel32::GetFileInformationByHandle(p r9, p R4) i .R5'
              ${If} $R5 <> 0
                System::Call '*$R4(i,i,i,i,i,i,i,i,i,i,i .R0,i,i)'
              ${EndIf}
              System::Free $R4
            ${EndIf}
            ${If} $R0 = 1
              IntOp $R5 $R6 ^ 0x0001
              ${If} $R5 = 0
                StrCpy $R5 0x0080
              ${EndIf}
              System::Call '*(l 0, l 0, l 0, l 0, i R5, i 0) p .R4'
              System::Call 'kernel32::SetFileInformationByHandle(p r9, i 0, p R4, i 40) i .R0'
              System::Free $R4
            ${EndIf}
          ${EndIf}
          System::Call '*(&i1 1) p .R4'
          System::Call 'kernel32::SetFileInformationByHandle(p r9, i 4, p R4, i 1) i .R0 ?e'
          Pop $R2
          System::Free $R4
          ${If} $R0 = 0
            ${If} $2 == "1"
            ${AndIf} $R2 = 145 ; ERROR_DIR_NOT_EMPTY
              ; Leave non-empty parent directories intact (matches RMDir semantics).
            ${ElseIf} $3 == "1"
            ${AndIf} $R2 = 5 ; ERROR_ACCESS_DENIED (running uninstall.exe image)
              StrCpy $UninstallSelfLocked 1
            ${ElseIf} $3 == "1"
            ${AndIf} $R2 = 32 ; ERROR_SHARING_VIOLATION
              StrCpy $UninstallSelfLocked 1
            ${Else}
              StrCpy $R8 "0"
            ${EndIf}
          ${EndIf}
        ${EndIf}
        System::Call 'kernel32::CloseHandle(p r9)'
      ${EndIf}
    ${Loop}
    ${If} $8 = 0
      StrCpy $R8 "0"
    ${EndIf}
  ${EndIf}
  ${If} $4 != $0
  ${AndIf} $4 != 0
  ${AndIf} $4 != -1
    System::Call 'kernel32::CloseHandle(p r4)'
  ${EndIf}
  StrCpy $0 $R8
  Pop $R8
  Pop $R7
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $9
  Pop $8
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Exch $0
  Exch 3
  Pop $1
  Pop $3
  Pop $2
FunctionEnd

!ifmacrodef LOCALSR_PREVIOUS_ENGINE_ENTRIES
; Remove one file or folder that an earlier release placed in the engine folder and this
; release does not ship (an update writes the new engine over the old one and leaves it),
; relative to the pinned $UninstallRootHandle, never through a junction or symbolic link.
; A folder that still holds files keeps them: no installer placed those. An entry that cannot
; be removed safely stays; it is not part of this release, so it never fails the uninstall.
; Stack: (top) is_folder ("0"|"1"), rel_path.
Function un.DeletePreviousEngineEntry
  Exch $1
  Exch
  Exch $0
  Push $2
  Push $UninstallRootHandle
  Push $0
  Push $1
  Push "0"
  Call un.DeleteRelativeInRoot
  Pop $2
  ${If} $2 != "1"
    DetailPrint "Kept $INSTDIR\$0, left by an earlier version: it could not be removed safely."
  ${EndIf}
  Pop $2
  Pop $0
  Pop $1
FunctionEnd

; Every such entry, files first and then their folders deepest first. The build writes the
; list into the installer hooks (scripts/build_tauri_preview.py) from
; packaging/windows/previous-engine-files.txt, so a file no release placed is never named.
Function un.RemovePreviousEngineEntries
  !insertmacro LOCALSR_PREVIOUS_ENGINE_ENTRIES
FunctionEnd
!endif

Function ApplyCurrentUserMode
  StrCpy $InstallMode "CurrentUser"
  SetShellVarContext current
  ${If} $CustomInstallDir != ""
    StrCpy $INSTDIR $CustomInstallDir
  ${Else}
    ReadRegStr $4 HKCU "${MANUPRODUCTKEY}" ""
    ${If} $4 != ""
      StrCpy $INSTDIR $4
    ${ElseIf} $LOCALAPPDATA != ""
      StrCpy $INSTDIR "$LOCALAPPDATA\${PRODUCTNAME}"
    ${Else}
      ; Without the user's AppData folder the path would become "\${PRODUCTNAME}" on
      ; the drive root. Unattended runs stop with an error; the full installer leaves
      ; the folder empty, so its folder page asks for one.
      StrCpy $INSTDIR ""
      ${If} ${Silent}
      ${OrIf} $PassiveMode = 1
      ${OrIf} $UpdateMode = 1
        !insertmacro FailWith "$(noLocalAppData)"
      ${EndIf}
    ${EndIf}
  ${EndIf}
FunctionEnd

Function ApplyAllUsersMode
  StrCpy $InstallMode "AllUsers"
  SetShellVarContext all
  ${If} $CustomInstallDir != ""
    StrCpy $INSTDIR $CustomInstallDir
  ${Else}
    ${If} ${RunningX64}
      !if "${ARCH}" == "x64"
        StrCpy $INSTDIR "$PROGRAMFILES64\${PRODUCTNAME}"
      !else if "${ARCH}" == "arm64"
        StrCpy $INSTDIR "$PROGRAMFILES64\${PRODUCTNAME}"
      !else
        StrCpy $INSTDIR "$PROGRAMFILES\${PRODUCTNAME}"
      !endif
    ${Else}
      StrCpy $INSTDIR "$PROGRAMFILES\${PRODUCTNAME}"
    ${EndIf}
    ReadRegStr $4 HKLM "${MANUPRODUCTKEY}" ""
    ${If} $4 != ""
      StrCpy $INSTDIR $4
    ${EndIf}
  ${EndIf}
FunctionEnd

Function BuildAllUsersRelaunchArgs
  StrCpy $R2 "/AllUsers /ELEVATED"
  ${If} $PassiveMode = 1
    StrCpy $R2 "$R2 /P"
  ${EndIf}
  ${If} $NoShortcutMode = 1
    StrCpy $R2 "$R2 /NS"
  ${EndIf}
  ${If} $UpdateMode = 1
    StrCpy $R2 "$R2 /UPDATE"
  ${EndIf}
  Call ResolveEngineManagedFlag
  Pop $R3
  ${If} $R3 == "TRUNCATED"
    !insertmacro FailWith "$(legacyUpdateArgsTruncated)"
  ${EndIf}
  ${If} $R3 == "1"
    StrCpy $R2 "$R2 /LOCALSR_ENGINE_MANAGED=1"
  ${EndIf}
  ${GetOptions} $CMDLINE "/LOCALSR_UPDATE_TOKEN=" $R3
  ${IfNot} ${Errors}
  ${AndIf} $R3 != ""
    StrCpy $R2 "$R2 /LOCALSR_UPDATE_TOKEN=$R3"
  ${EndIf}
  ; Restart cleanly after an in-app update without replaying raw /ARGS across elevation.
  ${GetOptions} $CMDLINE "/R" $R3
  ${IfNot} ${Errors}
    StrCpy $R2 "$R2 /R"
  ${EndIf}
  ; NSIS requires /D= to come last.
  ${If} $CustomInstallDir != ""
    StrCpy $R2 "$R2 /D=$CustomInstallDir"
  ${EndIf}
  Push $R2
FunctionEnd

Function UpdateInstallModeShield
  GetDlgItem $R0 $HWNDPARENT 1
  SendMessage $InstallModeRadioAllUsers ${BM_GETCHECK} 0 0 $R1
  ${If} $R1 = ${BST_CHECKED}
  ${AndIf} $InstallerElevated <> 1
    SendMessage $R0 ${BCM_SETSHIELD} 0 1
    Return
  ${EndIf}
  SendMessage $R0 ${BCM_SETSHIELD} 0 0
FunctionEnd

Function PageInstallMode
  ${If} $PassiveMode = 1
  ${OrIf} $UpdateMode = 1
    Abort
  ${EndIf}
  ${If} $ElevatedRelaunch = 1
    StrCpy $ElevatedRelaunch 0
    Abort
  ${EndIf}

  !insertmacro MUI_HEADER_TEXT "$(installModeTitle)" "$(installModeSubtitle)"
  nsDialogs::Create 1018
  Pop $R4
  ${IfThen} $(^RTL) = 1 ${|} nsDialogs::SetRTL $(^RTL) ${|}

  ${NSD_CreateLabel} 0 2u 100% 24u "$(installModeTop)"
  Pop $R0

  ${NSD_CreateRadioButton} 15u 36u -15u 12u "$(installModeCurrentUser)"
  Pop $InstallModeRadioCurrentUser
  ${NSD_OnClick} $InstallModeRadioCurrentUser UpdateInstallModeShield

  ${NSD_CreateRadioButton} 15u 56u -15u 12u "$(installModeAllUsers)"
  Pop $InstallModeRadioAllUsers
  ${NSD_OnClick} $InstallModeRadioAllUsers UpdateInstallModeShield

  ${If} $InstallMode == "AllUsers"
  ${OrIf} $InstallerElevated <> 0
    SendMessage $InstallModeRadioAllUsers ${BM_SETCHECK} ${BST_CHECKED} 0
    ${NSD_SetFocus} $InstallModeRadioAllUsers
    ${If} $InstallerElevated <> 0
      EnableWindow $InstallModeRadioCurrentUser 0
    ${EndIf}
  ${Else}
    SendMessage $InstallModeRadioCurrentUser ${BM_SETCHECK} ${BST_CHECKED} 0
    ${NSD_SetFocus} $InstallModeRadioCurrentUser
  ${EndIf}

  Call UpdateInstallModeShield
  nsDialogs::Show
FunctionEnd

Function PageLeaveInstallMode
  StrCpy $AssocPrevInstDir ""
  GetDlgItem $R0 $HWNDPARENT 1
  SendMessage $R0 ${BCM_SETSHIELD} 0 0

  SendMessage $InstallModeRadioAllUsers ${BM_GETCHECK} 0 0 $0
  ${If} $0 = ${BST_CHECKED}
    ${If} $InstallerElevated = 0
      Call BuildAllUsersRelaunchArgs
      Pop $R2
      HideWindow
      Push $HWNDPARENT
      Push "$EXEPATH"
      Push $R2
      Call ElevateAndWait
      BringToFront
      Call UpdateInstallModeShield
      Abort
    ${EndIf}
    ${If} $InstallerElevated <> 1
      !insertmacro FailWith "$(allUsersNeedsAdmin)"
    ${EndIf}
    Call ApplyAllUsersMode
  ${Else}
    ${If} $InstallerElevated <> 0
      !insertmacro FailWith "$(unCurrentUserNoAdmin)"
    ${EndIf}
    Call ApplyCurrentUserMode
  ${EndIf}
FunctionEnd

Function PageReinstall
  ; Never show maintenance/reinstall choices or run WiX uninstall during /UPDATE.
  ${If} $UpdateMode = 1
    Abort
  ${EndIf}

  ; Uninstall previous WiX installation if exists.
  Call FindWixInstall
  ${If} $R6 != ""
    StrCpy $WixMode 1
    Goto compare_version
  ${EndIf}

  ; Check if there is an existing installation, if not, abort the reinstall page
  ReadRegStr $R0 SHCTX "${UNINSTKEY}" ""
  ReadRegStr $R1 SHCTX "${UNINSTKEY}" "UninstallString"
  ${IfThen} "$R0$R1" == "" ${|} Abort ${|}

  ; Compare this installer version with the existing installation
  ; and modify the messages presented to the user accordingly
  compare_version:
  StrCpy $R4 "$(older)"
  ${If} $WixMode = 1
    ReadRegStr $R0 HKLM "$R6" "DisplayVersion"
  ${Else}
    ReadRegStr $R0 SHCTX "${UNINSTKEY}" "DisplayVersion"
  ${EndIf}
  ${IfThen} $R0 == "" ${|} StrCpy $R4 "$(unknown)" ${|}

  nsis_tauri_utils::SemverCompare "${VERSION}" $R0
  Pop $R0
  StrCpy $ReinstallSemverCmp $R0
  StrCpy $ReinstallRadio1Hwnd 0
  StrCpy $ReinstallRadio2Hwnd 0

  StrCpy $R5 "$(chooseHowToInstall)"
  ${IfThen} $R5 == "" ${|} StrCpy $R5 "$(choowHowToInstall)" ${|}

  ; Reinstalling the same version
  ${If} $R0 = 0
    StrCpy $R1 "$(alreadyInstalledLong)"
    StrCpy $R2 "$(addOrReinstall)"
    StrCpy $R3 "$(uninstallApp)"
    !insertmacro MUI_HEADER_TEXT "$(alreadyInstalled)" "$(chooseMaintenanceOption)"
  ; Upgrading
  ${ElseIf} $R0 = 1
    StrCpy $R1 "$(olderOrUnknownVersionInstalled)"
    StrCpy $R2 "$(uninstallBeforeInstalling)"
    StrCpy $R3 "$(dontUninstall)"
    !insertmacro MUI_HEADER_TEXT "$(alreadyInstalled)" "$R5"
  ; Downgrading
  ${ElseIf} $R0 = -1
    StrCpy $R1 "$(newerVersionInstalled)"
    StrCpy $R2 "$(uninstallBeforeInstalling)"
    !if "${ALLOWDOWNGRADES}" == "true"
      StrCpy $R3 "$(dontUninstall)"
    !else
      StrCpy $R3 "$(dontUninstallDowngrade)"
    !endif
    !insertmacro MUI_HEADER_TEXT "$(alreadyInstalled)" "$R5"
  ${Else}
    Abort
  ${EndIf}

  ${If} $PassiveMode = 1
    Call PageLeaveReinstall
  ${Else}
    nsDialogs::Create 1018
    Pop $R4
    ${IfThen} $(^RTL) = 1 ${|} nsDialogs::SetRTL $(^RTL) ${|}

    ${NSD_CreateLabel} 0 0 100% 24u $R1
    Pop $R1

    ${NSD_CreateRadioButton} 30u 50u -30u 8u $R2
    Pop $ReinstallRadio1Hwnd
    ${NSD_OnClick} $ReinstallRadio1Hwnd PageReinstallUpdateSelection

    ${NSD_CreateRadioButton} 30u 70u -30u 8u $R3
    Pop $ReinstallRadio2Hwnd
    ; Disable this radio button if downgrading and downgrades are disabled
    !if "${ALLOWDOWNGRADES}" == "false"
      ${IfThen} $ReinstallSemverCmp = -1 ${|} EnableWindow $ReinstallRadio2Hwnd 0 ${|}
    !endif
    ${NSD_OnClick} $ReinstallRadio2Hwnd PageReinstallUpdateSelection

    ${If} $ReinstallPageCheck <> 2
      SendMessage $ReinstallRadio1Hwnd ${BM_SETCHECK} ${BST_CHECKED} 0
    ${Else}
      SendMessage $ReinstallRadio2Hwnd ${BM_SETCHECK} ${BST_CHECKED} 0
    ${EndIf}

    ${NSD_SetFocus} $ReinstallRadio1Hwnd
    nsDialogs::Show
  ${EndIf}
FunctionEnd
Function PageReinstallUpdateSelection
  ${NSD_GetState} $ReinstallRadio1Hwnd $R1
  ${If} $R1 == ${BST_CHECKED}
    StrCpy $ReinstallPageCheck 1
  ${Else}
    StrCpy $ReinstallPageCheck 2
  ${EndIf}
FunctionEnd
Function PageLeaveReinstall
  ${NSD_GetState} $ReinstallRadio1Hwnd $R1

  ; If migrating from Wix, always uninstall
  ${If} $WixMode = 1
    Goto reinst_uninstall
  ${EndIf}

  ; In update mode, always proceeds without uninstalling
  ${If} $UpdateMode = 1
    Goto reinst_done
  ${EndIf}

  ; $ReinstallSemverCmp holds whether same(0)/upgrading(1)/downgrading(-1) version
  ; $R1 holds the radio buttons state:
  ;   1 => first choice was selected
  ;   0 => second choice was selected
  ${If} $ReinstallSemverCmp = 0 ; Same version, proceed
    ${If} $R1 = 1              ; User chose to add/reinstall
      Goto reinst_done
    ${Else}                    ; User chose to uninstall
      Goto reinst_uninstall
    ${EndIf}
  ${ElseIf} $ReinstallSemverCmp = 1 ; Upgrading
    ${If} $R1 = 1              ; User chose to uninstall
      Goto reinst_uninstall
    ${Else}
      Goto reinst_done         ; User chose NOT to uninstall
    ${EndIf}
  ${ElseIf} $ReinstallSemverCmp = -1 ; Downgrading
    ${If} $R1 = 1              ; User chose to uninstall
      Goto reinst_uninstall
    ${Else}
      Goto reinst_done         ; User chose NOT to uninstall
    ${EndIf}
  ${EndIf}

  reinst_uninstall:
    ; Verify that Section Install's required Open-With and Default/Owner file associations are
    ; writable/backup-readable/deletable BEFORE hiding the window, running WiX migration, or
    ; touching legacy NSIS backups/ExecWait so a working install is never removed before abort.
    ; BEGIN LOCALSR_REINSTALL_PREFLIGHT_FILE_ASSOC
    StrCpy $AssocRegisterError "0"
    StrCpy $AssocOpenWithPrepared "0"
    StrCpy $AssocOpenWithFailed "0"
    Call LocalSRAcquireAssocMutex
    ${If} $AssocMutexFailed != "0"
      StrCpy $AssocRegisterError "1"
    ${Else}
      StrCpy $AssocPrevInstDir ""
      !insertmacro LOCALSR_LOAD_PREV_INSTDIR
      ClearErrors
      {{#each file_associations as |association| ~}}
        !if "{{association.rank}}" == "Alternate"
          ${If} $AssocOpenWithPrepared == "0"
            Call LocalSRPreflightInstallOpenWith
            StrCpy $AssocOpenWithPrepared "1"
          ${EndIf}
        !else if "{{association.rank}}" == "None"
        !else if "{{association.rank}}" == "Default"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_PREFLIGHT_INSTALL_DEFAULT "{{ext}}" "{{or association.name ext}}"
          {{/each}}
        !else if "{{association.rank}}" == "Owner"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_PREFLIGHT_INSTALL_DEFAULT "{{ext}}" "{{or association.name ext}}"
          {{/each}}
        !else
          !error "Unhandled file association rank: {{association.rank}}"
        !endif
      {{/each}}
      StrCpy $AssocPrevInstDir ""
      Call LocalSRReleaseAssocMutex
    ${EndIf}
    ; END LOCALSR_REINSTALL_PREFLIGHT_FILE_ASSOC
    ${If} $AssocRegisterError != "0"
      ${If} ${Silent}
      ${OrIf} $PassiveMode = 1
        !insertmacro FailWith "$(installWriteFailed)"
      ${EndIf}
      MessageBox MB_ICONEXCLAMATION "$(installWriteFailed)"
      Abort
    ${EndIf}

    HideWindow
    ClearErrors

    ${If} $WixMode = 1
      ReadRegStr $R1 HKLM "$R6" "UninstallString"
      ExecWait '$R1' $0
    ${Else}
      ${If} $InstallMode != "AllUsers"
      ${AndIf} $InstallerElevated <> 0
        !insertmacro FailWith "$(unCurrentUserNoAdmin)"
      ${EndIf}
      ReadRegStr $4 SHCTX "${MANUPRODUCTKEY}" ""
      ${If} $InstallMode == "AllUsers"
      ${OrIf} $InstallerElevated <> 0
        ; Validate the registered AllUsers install directory and uninstall.exe before
        ; running maintenance uninstall elevated, and invoke the verified executable directly.
        Push $4
        Call IsAdminControlledDir
        Pop $0
        ${If} $0 != "1"
          !insertmacro FailAdminDirWritable
        ${EndIf}
        Push $4
        Call ResolveRegisteredHklmUninstaller
        Pop $ResolvedHklmUninstaller
        ${If} $ResolvedHklmUninstaller == ""
          !insertmacro FailAdminDirWritable
        ${EndIf}
        Push $ResolvedHklmUninstaller
        Push "0"
        Push "1"
        Call CheckAdminTarget
        Pop $0
        ${If} $0 != "1"
          !insertmacro FailAdminDirWritable
        ${EndIf}
        StrCpy $R1 '$\"$ResolvedHklmUninstaller$\"'
        StrCpy $R0 "$ResolvedHklmUninstaller"
      ${Else}
        ReadRegStr $R1 SHCTX "${UNINSTKEY}" "UninstallString"
        StrCpy $R0 "$R1"
        ${If} $R0 != ""
          StrCpy $R7 $R0 1
          ${If} $R7 == '"'
            StrCpy $R0 $R0 "" 1
            StrLen $R8 $R0
            IntOp $R8 $R8 - 1
            ${If} $R8 > 0
              StrCpy $R7 $R0 1 $R8
              ${If} $R7 == '"'
                StrCpy $R0 $R0 $R8
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
        ${If} $R0 == ""
        ${OrIfNot} ${FileExists} "$R0"
          StrCpy $R0 "$4\uninstall.exe"
        ${EndIf}
      ${EndIf}
      ${IfThen} $UpdateMode = 1 ${|} StrCpy $R1 "$R1 /UPDATE" ${|} ; append /UPDATE
      ${IfThen} $PassiveMode = 1 ${|} StrCpy $R1 "$R1 /P" ${|} ; append /P
      !if "${INSTALLMODE}" == "both"
        StrCpy $R1 "$R1 /$InstallMode"
      !endif
      StrCpy $R1 "$R1 _?=$4" ; append uninstall directory
      ; Shield only the extensions that the installed pre-0.8.4 release's APP_UNASSOCIATE
      ; actually registered (`0.0.10-alpha`, `0.0.13-alpha`, `0.1.6-beta`, `0.7.0-beta`), while
      ; keeping active Default/Owner associations (e.g. .localsr-run) intact before ExecWait so
      ; cancelling the uninstaller never breaks the existing plugin association or deletes
      ; legacy ProgID classes prematurely.
      StrCpy $LegacyAssocUninstaller "0"
      StrCpy $AssocPreUninstError "0"
      StrCpy $AssocLegacyHas013Video "1"
      StrCpy $AssocLegacyHas016Image "1"
      StrCpy $AssocLegacyHas070Run "1"
      ReadRegStr $R7 SHCTX "${UNINSTKEY}" "DisplayVersion"
      ${If} $R7 == ""
        StrCpy $LegacyAssocUninstaller "1"
      ${Else}
        nsis_tauri_utils::SemverCompare "0.8.4-beta" $R7
        Pop $R8
        ${If} $R8 = 1
          StrCpy $LegacyAssocUninstaller "1"
          ; Only narrow historical extension epochs when $R7 is a valid SemVer string:
          ; nsis-semvercompare maps `(Ok, Err) => 1` and `(Err, Err) => 0`, so comparing
          ; against `"invalid"` returns `1` iff `$R7` parses as SemVer (corrupt non-SemVer
          ; strings return `0` and keep all 44 extensions shielded).
          nsis_tauri_utils::SemverCompare $R7 "invalid"
          Pop $R8
          ${If} $R8 = 1
            nsis_tauri_utils::SemverCompare "0.7.0-beta" $R7
            Pop $R8
            ${If} $R8 = 1
              StrCpy $AssocLegacyHas070Run "0"
            ${EndIf}
            nsis_tauri_utils::SemverCompare "0.1.6-beta" $R7
            Pop $R8
            ${If} $R8 = 1
              StrCpy $AssocLegacyHas016Image "0"
            ${EndIf}
            nsis_tauri_utils::SemverCompare "0.0.13-alpha" $R7
            Pop $R8
            ${If} $R8 = 1
              StrCpy $AssocLegacyHas013Video "0"
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
      ${If} $R0 != ""
      ${AndIf} ${FileExists} "$R0"
        ; Authoritatively classify the uninstaller binary on disk by its PE file version in BOTH
        ; directions so stale/missing DisplayVersion neither holds the mutex across a 0.8.4+
        ; uninstaller nor skips legacy APP_UNASSOCIATE shielding on a pre-0.8.4 uninstaller.
        ClearErrors
        GetDLLVersion "$R0" $R8 $R9
        ${IfNot} ${Errors}
          IntCmpU $R8 8 +1 legacy_uninst_pe_ver modern_uninst_pe_ver
          IntCmpU $R9 0x00040000 modern_uninst_pe_ver legacy_uninst_pe_ver modern_uninst_pe_ver
          modern_uninst_pe_ver:
            StrCpy $LegacyAssocUninstaller "0"
            Goto done_uninst_pe_ver
          legacy_uninst_pe_ver:
            StrCpy $LegacyAssocUninstaller "1"
            StrCpy $AssocLegacyHas070Run "1"
            StrCpy $AssocLegacyHas016Image "1"
            StrCpy $AssocLegacyHas013Video "1"
            IntCmpU $R8 7 done_uninst_pe_ver +1 done_uninst_pe_ver
            StrCpy $AssocLegacyHas070Run "0"
            IntCmpU $R8 1 +1 no_016_pe_ver done_uninst_pe_ver
            IntCmpU $R9 0x00060000 done_uninst_pe_ver no_016_pe_ver done_uninst_pe_ver
            no_016_pe_ver:
              StrCpy $AssocLegacyHas016Image "0"
              IntCmpU $R8 0 +1 done_uninst_pe_ver done_uninst_pe_ver
              IntCmpU $R9 0x000D0000 done_uninst_pe_ver +1 done_uninst_pe_ver
              StrCpy $AssocLegacyHas013Video "0"
          done_uninst_pe_ver:
        ${EndIf}
        ClearErrors
      ${EndIf}
      ${If} $LegacyAssocUninstaller == "1"
        ; Hold the per-scope association mutex continuously across preparation, legacy `ExecWait`
        ; (pre-0.8.4 uninstallers never acquire this mutex), and post-uninstall repair/rollback.
        Call LocalSRAcquireAssocMutex
        ${If} $AssocMutexFailed != "0"
          BringToFront
          ${If} ${Silent}
          ${OrIf} $PassiveMode = 1
            !insertmacro FailWith "$(unableToUninstall)"
          ${EndIf}
          MessageBox MB_ICONEXCLAMATION "$(unableToUninstall)"
          Abort
        ${EndIf}
        ; BEGIN LOCALSR_PRE_LEGACY_UNINSTALL_ASSOC
        StrCpy $AssocKeepEmptyWriteFailed "0"
        StrCpy $AssocKeepKeyWriteFailed "0"
        Call LocalSRAcquireAssocMutex
        ${If} $AssocMutexFailed != "0"
          StrCpy $AssocPreUninstError "1"
        ${Else}
          StrCpy $AssocPrevInstDir ""
          StrCpy $AssocLegacyInstDir ""
          !insertmacro LOCALSR_LOAD_PREV_INSTDIR
          ${If} $AssocPrevInstDir == ""
            StrCpy $AssocPrevInstDir "$4"
          ${EndIf}
          !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
          {{#each file_associations as |association| ~}}
            !if "{{association.rank}}" == "Alternate"
              StrCpy $AssocCleanupError "0"
              {{#each association.ext as |ext| ~}}
                !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
              {{/each}}
            !else if "{{association.rank}}" == "None"
              StrCpy $AssocCleanupError "0"
              {{#each association.ext as |ext| ~}}
                !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
              {{/each}}
            !else if "{{association.rank}}" == "Default"
              {{#each association.ext as |ext| ~}}
                !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT "{{ext}}" "{{or association.name ext}}"
              {{/each}}
            !else if "{{association.rank}}" == "Owner"
              {{#each association.ext as |ext| ~}}
                !insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT "{{ext}}" "{{or association.name ext}}"
              {{/each}}
            !else
              !error "Unhandled file association rank: {{association.rank}}"
            !endif
          {{/each}}
          StrCpy $AssocPrevInstDir ""
          StrCpy $AssocPrevLongInstDir ""
          StrCpy $AssocPrevShortInstDir ""
          StrCpy $AssocPrevShortExeName ""
          StrCpy $AssocLegacyInstDir ""
          StrCpy $AssocLegacyLongInstDir ""
          StrCpy $AssocLegacyShortInstDir ""
          StrCpy $AssocLegacyShortExeName ""
          Call LocalSRReleaseAssocMutex
        ${EndIf}
        ; END LOCALSR_PRE_LEGACY_UNINSTALL_ASSOC
        ${If} $AssocPreUninstError != "0"
          ; Preparation failed on at least one extension; keep non-empty recovery backups in
          ; place for the still-installed pre-0.8.4 uninstaller, restore the installer window
          ; hidden before uninstall, and refuse to invoke the legacy uninstaller.
          ; BEGIN LOCALSR_ROLLBACK_LEGACY_UNINSTALL_ASSOC
          Call LocalSRAcquireAssocMutex
          ${If} $AssocMutexFailed == "0"
            {{#each file_associations as |association| ~}}
              !if "{{association.rank}}" == "Alternate"
                {{#each association.ext as |ext| ~}}
                  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
                {{/each}}
              !else if "{{association.rank}}" == "None"
                {{#each association.ext as |ext| ~}}
                  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
                {{/each}}
              !else if "{{association.rank}}" == "Default"
                {{#each association.ext as |ext| ~}}
                  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
                {{/each}}
              !else if "{{association.rank}}" == "Owner"
                {{#each association.ext as |ext| ~}}
                  !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
                {{/each}}
              !else
                !error "Unhandled file association rank: {{association.rank}}"
              !endif
            {{/each}}
            Call LocalSRReleaseAssocMutex
          ${EndIf}
          !insertmacro LOCALSR_NOTIFY_ASSOC_CHANGED
          ; END LOCALSR_ROLLBACK_LEGACY_UNINSTALL_ASSOC
          Call LocalSRReleaseAssocMutex
          BringToFront
          ${If} ${Silent}
          ${OrIf} $PassiveMode = 1
            !insertmacro FailWith "$(unableToUninstall)"
          ${EndIf}
          MessageBox MB_ICONEXCLAMATION "$(unableToUninstall)"
          Abort
        ${EndIf}
      ${EndIf}
      StrCpy $R9 "$4"
      ${If} $R9 == ""
        ClearErrors
        ReadRegStr $R9 SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir"
      ${EndIf}
      ${If} $R9 == ""
        ClearErrors
        ReadRegStr $R9 SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
      ${EndIf}
      ClearErrors
      ExecWait '$R1' $0
      ${IfThen} ${Errors} ${|} StrCpy $0 2 ${|} ; ExecWait failed, set fake exit code
    ${EndIf}

    BringToFront

    ${If} $WixMode = 1
      ${IfThen} ${Errors} ${|} StrCpy $0 2 ${|} ; ExecWait failed, set fake exit code
    ${EndIf}

    StrCpy $R2 "0"
    ${If} $0 = 0
      StrCpy $R2 "1"
    ${ElseIf} $WixMode = 0
    ${AndIf} $InstallMode == "CurrentUser"
    ${AndIf} $0 = 4
      ; Exit 4 means the CurrentUser uninstaller already removed the app and registry entry,
      ; only skipping some per-user cache/app-data entries (already reported to the user).
      StrCpy $R2 "1"
    ${EndIf}

    StrCpy $R3 "0"
    ${If} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
      StrCpy $R3 "1"
    ${ElseIf} $WixMode = 0
    ${AndIf} $4 != ""
    ${AndIf} ${FileExists} "$4\${MAINBINARYNAME}.exe"
      StrCpy $R3 "1"
    ${EndIf}

    ${If} $R2 != "1"
    ${OrIf} $R3 == "1"
      ${If} $WixMode = 0
      ${AndIf} $LegacyAssocUninstaller == "1"
        ; Legacy uninstaller was cancelled or failed; keep mirrored backups in place so the
        ; still-installed pre-0.8.4 uninstaller preserves handlers on a later uninstall.
        Call LocalSRAcquireAssocMutex
        ${If} $AssocMutexFailed == "0"
          {{#each file_associations as |association| ~}}
            !if "{{association.rank}}" == "Alternate"
              {{#each association.ext as |ext| ~}}
                !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
              {{/each}}
            !else if "{{association.rank}}" == "None"
              {{#each association.ext as |ext| ~}}
                !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
              {{/each}}
            !else if "{{association.rank}}" == "Default"
              {{#each association.ext as |ext| ~}}
                !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
              {{/each}}
            !else if "{{association.rank}}" == "Owner"
              {{#each association.ext as |ext| ~}}
                !insertmacro LOCALSR_CANCELLED_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
              {{/each}}
            !else
              !error "Unhandled file association rank: {{association.rank}}"
            !endif
          {{/each}}
          Call LocalSRReleaseAssocMutex
        ${EndIf}
        !insertmacro LOCALSR_NOTIFY_ASSOC_CHANGED
        Call LocalSRReleaseAssocMutex
      ${EndIf}

      ; User cancelled wix uninstaller? return to select un/reinstall page
      ${If} $WixMode = 1
      ${AndIf} $0 = 1602
        Abort
      ${EndIf}

      ; User cancelled NSIS uninstaller? return to select un/reinstall page
      ${If} $0 = 1
        Abort
      ${EndIf}

      ; Other errors? show generic error message and return to select un/reinstall page
      ${If} ${Silent}
      ${OrIf} $PassiveMode = 1
        !insertmacro FailWith "$(unableToUninstall)"
      ${EndIf}
      MessageBox MB_ICONEXCLAMATION "$(unableToUninstall)"
      Abort
    ${EndIf}

    ${If} $WixMode = 0
      ${If} $R9 != ""
        StrCpy $AssocPrevInstDir "$R9"
      ${EndIf}
      ClearErrors
      ReadRegStr $AssocLegacyInstDir SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
      ClearErrors
    ${EndIf}

    ${If} $WixMode = 0
    ${AndIf} $LegacyAssocUninstaller == "1"
      ; BEGIN LOCALSR_POST_LEGACY_UNINSTALL_ASSOC
      Call LocalSRAcquireAssocMutex
      ${If} $AssocMutexFailed == "0"
        {{#each file_associations as |association| ~}}
          !if "{{association.rank}}" == "Alternate"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
            {{/each}}
          !else if "{{association.rank}}" == "None"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
            {{/each}}
          !else if "{{association.rank}}" == "Default"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
            {{/each}}
          !else if "{{association.rank}}" == "Owner"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT "{{ext}}" "{{or association.name ext}}"
            {{/each}}
          !else
            !error "Unhandled file association rank: {{association.rank}}"
          !endif
        {{/each}}
        Call LocalSRReleaseAssocMutex
      ${EndIf}
      !insertmacro LOCALSR_NOTIFY_ASSOC_CHANGED
      ; END LOCALSR_POST_LEGACY_UNINSTALL_ASSOC
      Call LocalSRReleaseAssocMutex
    ${EndIf}

    ; The NSIS uninstaller was run in place (`_?=`), so it cannot delete itself
    ; and the install directory, clean them up here once the uninstall succeeded
    ${If} $WixMode = 0
    ${AndIf} $4 != ""
      StrCpy $R3 "0"
      ${If} $InstallMode == "AllUsers"
      ${AndIf} $ResolvedHklmUninstaller != ""
      ${AndIf} ${FileExists} "$ResolvedHklmUninstaller"
        StrCpy $R4 0
        ${DoWhile} $R4 < 5
          ClearErrors
          Delete "$ResolvedHklmUninstaller"
          ${IfNot} ${Errors}
          ${AndIfNot} ${FileExists} "$ResolvedHklmUninstaller"
            ${ExitDo}
          ${EndIf}
          Sleep 150
          IntOp $R4 $R4 + 1
        ${Loop}
        ${If} ${Errors}
        ${OrIf} ${FileExists} "$ResolvedHklmUninstaller"
          StrCpy $R3 "1"
        ${EndIf}
      ${EndIf}
      ${If} ${FileExists} "$4\uninstall.exe"
        StrCpy $R4 0
        ${DoWhile} $R4 < 5
          ClearErrors
          Delete "$4\uninstall.exe"
          ${IfNot} ${Errors}
          ${AndIfNot} ${FileExists} "$4\uninstall.exe"
            ${ExitDo}
          ${EndIf}
          Sleep 150
          IntOp $R4 $R4 + 1
        ${Loop}
        ${If} ${Errors}
        ${OrIf} ${FileExists} "$4\uninstall.exe"
          StrCpy $R3 "1"
        ${EndIf}
      ${EndIf}
      ${If} $R3 == "1"
        ; Fail closed instead of proceeding into WriteUninstaller when the old uninstaller
        ; could not be removed (for example, locked by an antivirus scanner).
        ${If} $PassiveMode = 1
          !insertmacro FailWith "$(unableToUninstall)"
        ${Else}
          MessageBox MB_ICONEXCLAMATION "$(unableToUninstall)"
          Abort
        ${EndIf}
      ${EndIf}
      ClearErrors
      RMDir "$4"
      ${If} ${Errors}
        ${DirState} "$4" $R4
        ${If} $R4 = 0
          ${If} $PassiveMode = 1
            !insertmacro FailWith "$(unableToUninstall)"
          ${Else}
            MessageBox MB_ICONEXCLAMATION "$(unableToUninstall)"
            Abort
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  reinst_done:
FunctionEnd

; 5. Choose install directory page
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassiveOrUpdate
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE PageLeaveDirectory
!insertmacro MUI_PAGE_DIRECTORY

Function PageLeaveDirectory
  ${If} ${Silent}
  ${OrIf} $PassiveMode = 1
  ${OrIf} $UpdateMode = 1
    Return
  ${EndIf}

  Push $INSTDIR
  Call NormalizePath
  Pop $INSTDIR

  StrLen $0 $INSTDIR
  ${If} $0 <= 3
    MessageBox MB_OK|MB_ICONEXCLAMATION "$(dirRootNotAllowed)"
    Abort
  ${EndIf}

  ${If} $InstallMode == "AllUsers"
  ${OrIf} $InstallerElevated <> 0
    ${If} $InstallerElevated <> 1
      MessageBox MB_OK|MB_ICONSTOP "$(allUsersNeedsAdmin)"
      Abort
    ${EndIf}
    Push $INSTDIR
    Call IsAdminControlledInstallRoot
    Pop $0
    ${If} $0 != "1"
      StrCpy $R8 "$(dirAllUsersNeedsAdminFolder)"
      !insertmacro AppendAdminCheckDetail $R8
      MessageBox MB_OK|MB_ICONEXCLAMATION "$R8"
      Abort
    ${EndIf}
  ${Else}
    Push $INSTDIR
    Call CanCurrentUserWriteInstallRoot
    Pop $0
    ${If} $0 != "1"
      Push $INSTDIR
      Call IsAdminControlledInstallRoot
      Pop $1
      ${If} $1 == "1"
        MessageBox MB_YESNO|MB_ICONQUESTION "$(dirNeedsElevationPrompt)" IDYES page_dir_elevate
        Abort
        page_dir_elevate:
        Push $CustomInstallDir
        StrCpy $CustomInstallDir $INSTDIR
        Call BuildAllUsersRelaunchArgs
        Pop $R2
        HideWindow
        Push $HWNDPARENT
        Push "$EXEPATH"
        Push $R2
        Call ElevateAndWait
        Pop $CustomInstallDir
        BringToFront
        Abort
      ${Else}
        MessageBox MB_OK|MB_ICONEXCLAMATION "$(dirNotWritableCurrentUser)"
        Abort
      ${EndIf}
    ${EndIf}
  ${EndIf}

  StrCpy $CustomInstallDir $INSTDIR
FunctionEnd

; 6. Start menu shortcut page
Var AppStartMenuFolder
!if "${STARTMENUFOLDER}" != ""
  !define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassive
  !define MUI_STARTMENUPAGE_DEFAULTFOLDER "${STARTMENUFOLDER}"
!else
  !define MUI_PAGE_CUSTOMFUNCTION_PRE Skip
!endif
!insertmacro MUI_PAGE_STARTMENU Application $AppStartMenuFolder

; 7. Installation page
!insertmacro MUI_PAGE_INSTFILES

; 8. Finish page
!define MUI_FINISHPAGE_NOAUTOCLOSE
; Use show readme button in the finish page as a button to create a desktop shortcut
!define MUI_FINISHPAGE_SHOWREADME
!define MUI_FINISHPAGE_SHOWREADME_TEXT "$(createDesktop)"
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION CreateOrUpdateDesktopShortcut
; Show run app after installation.
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION RunMainBinary
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassive
!insertmacro MUI_PAGE_FINISH

Function RunMainBinary
  ${If} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
    nsis_tauri_utils::RunAsUser "$INSTDIR\${MAINBINARYNAME}.exe" ""
    Pop $0
    ${If} $0 != "0"
      ${If} $UpdateMode = 1
        MessageBox MB_OK|MB_ICONINFORMATION "$(relaunchFailed)" /SD IDOK
      ${Else}
        MessageBox MB_OK|MB_ICONINFORMATION "$(launchFailed)" /SD IDOK
      ${EndIf}
    ${EndIf}
  ${Else}
    MessageBox MB_OK|MB_ICONEXCLAMATION "$(mainBinaryMissingAfterCopy)" /SD IDOK
  ${EndIf}
FunctionEnd

; Uninstaller Pages
; 1. Confirm uninstall page
Var DeleteAppDataCheckbox
Var DeleteAppDataCheckboxState
!define /ifndef WS_EX_LAYOUTRTL         0x00400000
!define MUI_PAGE_CUSTOMFUNCTION_SHOW un.ConfirmShow
Function un.ConfirmShow ; Add a `Delete app data` check box for non-elevated per-user uninstalls only
  ${If} $InstallMode != "CurrentUser"
  ${OrIf} $UninstallerElevated = 1
    StrCpy $DeleteAppDataCheckbox 0
    StrCpy $DeleteAppDataCheckboxState 0
    Return
  ${EndIf}
  FindWindow $1 "#32770" "" $HWNDPARENT ; Find inner dialog
  System::Call "user32::GetDpiForWindow(p r1) i .r2"
  ${If} $(^RTL) = 1
    StrCpy $3 "${__NSD_CheckBox_EXSTYLE} | ${WS_EX_LAYOUTRTL}"
    IntOp $4 50 * $2
  ${Else}
    StrCpy $3 "${__NSD_CheckBox_EXSTYLE}"
    IntOp $4 0 * $2
  ${EndIf}
  IntOp $5 100 * $2
  IntOp $6 400 * $2
  IntOp $7 25 * $2
  IntOp $4 $4 / 96
  IntOp $5 $5 / 96
  IntOp $6 $6 / 96
  IntOp $7 $7 / 96
  System::Call 'user32::CreateWindowEx(i r3, w "${__NSD_CheckBox_CLASS}", w "$(deleteAppData)", i ${__NSD_CheckBox_STYLE}, i r4, i r5, i r6, i r7, p r1, i0, i0, i0) i .s'
  Pop $DeleteAppDataCheckbox
  SendMessage $HWNDPARENT ${WM_GETFONT} 0 0 $1
  SendMessage $DeleteAppDataCheckbox ${WM_SETFONT} $1 1
FunctionEnd
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE un.ConfirmLeave
Function un.ConfirmLeave
  ${If} $InstallMode != "CurrentUser"
  ${OrIf} $UninstallerElevated = 1
    StrCpy $DeleteAppDataCheckboxState 0
    Return
  ${EndIf}
  SendMessage $DeleteAppDataCheckbox ${BM_GETCHECK} 0 0 $DeleteAppDataCheckboxState
FunctionEnd
!define MUI_PAGE_CUSTOMFUNCTION_PRE un.SkipIfPassive
!insertmacro MUI_UNPAGE_CONFIRM

; 2. Uninstalling Page
!insertmacro MUI_UNPAGE_INSTFILES

;Languages
{{#each languages}}
!insertmacro MUI_LANGUAGE "{{this}}"
LangString choowHowToInstall 0 ""
{{/each}}
!insertmacro MUI_RESERVEFILE_LANGDLL
{{#each language_files}}
  !include "{{this}}"
{{/each}}

Function .onInit
  ; Capture /D=<dir> before any mode selection touches $INSTDIR.
  ${If} $INSTDIR != "${PLACEHOLDER_INSTALL_DIR}"
    StrCpy $CustomInstallDir $INSTDIR
  ${Else}
    StrCpy $CustomInstallDir ""
  ${EndIf}

  ${GetOptions} $CMDLINE "/P" $PassiveMode
  ${IfNot} ${Errors}
    StrCpy $PassiveMode 1
  ${EndIf}

  ${GetOptions} $CMDLINE "/NS" $NoShortcutMode
  ${IfNot} ${Errors}
    StrCpy $NoShortcutMode 1
  ${EndIf}

  ${GetOptions} $CMDLINE "/UPDATE" $UpdateMode
  ${IfNot} ${Errors}
    StrCpy $UpdateMode 1
  ${EndIf}

  ${GetOptions} $CMDLINE "/ELEVATED" $ElevatedRelaunch
  ${IfNot} ${Errors}
    StrCpy $ElevatedRelaunch 1
  ${EndIf}

  ; Fail closed before any UAC relaunch or file copy if a legacy update command line is
  ; near NSIS's 1024-char ceiling and could have truncated /LOCALSR_ENGINE_MANAGED=1.
  ${If} $UpdateMode = 1
    Call ResolveEngineManagedFlag
    Pop $R0
    ${If} $R0 == "TRUNCATED"
      !insertmacro FailWith "$(legacyUpdateArgsTruncated)"
    ${EndIf}
  ${EndIf}

  Call QueryTokenElevation
  Pop $InstallerElevated
  ${If} $InstallerElevated == "1"
    Call SetElevatedTokenOwnerToAdmins
  ${EndIf}

  !if "${DISPLAYLANGUAGESELECTOR}" == "true"
    !insertmacro MUI_LANGDLL_DISPLAY
  !endif

  !insertmacro SetContext

  !if "${INSTALLMODE}" == "both"
    StrCpy $InstallMode ""
    StrCpy $ExplicitInstallMode ""
    StrCpy $R7 0
    StrCpy $R8 0

    ${GetOptions} $CMDLINE "/CurrentUser" $R0
    ${IfNot} ${Errors}
      StrCpy $ExplicitInstallMode "CurrentUser"
      StrCpy $R7 1
    ${EndIf}
    ${GetOptions} $CMDLINE "/AllUsers" $R0
    ${IfNot} ${Errors}
      StrCpy $ExplicitInstallMode "AllUsers"
      StrCpy $R8 1
    ${EndIf}
    ${If} $R7 = 1
    ${AndIf} $R8 = 1
      !insertmacro FailWith "$(ambiguousUpdateInstall)"
    ${EndIf}

    ; Elevated AllUsers updates (whether relaunched via UAC or started already elevated)
    ; resolve against HKLM before consulting HKCU so an admin's own per-user copy never
    ; interferes or causes ambiguity.
    ${If} $UpdateMode = 1
    ${AndIf} $ElevatedRelaunch = 1
      ${If} $ExplicitInstallMode == "CurrentUser"
        !insertmacro FailWith "$(unregisteredUpdateDir)"
      ${EndIf}
      Call ReadLiveHklmDir
      Pop $R5
      ${If} $R5 == ""
        !insertmacro FailWith "$(unregisteredUpdateDir)"
      ${EndIf}
      ${If} $CustomInstallDir != ""
        Push $R5
        Push $CustomInstallDir
        Call DirsHaveSameIdentity
        Pop $R0
        ${If} $R0 != "1"
          !insertmacro FailWith "$(unregisteredUpdateDir)"
        ${EndIf}
      ${Else}
        StrCpy $CustomInstallDir $R5
      ${EndIf}
      StrCpy $InstallMode "AllUsers"
    ${ElseIf} $UpdateMode = 1
    ${AndIf} $InstallerElevated = 1
    ${AndIf} $ExplicitInstallMode != "CurrentUser"
      Call ReadLiveHklmDir
      Pop $R5
      ${If} $R5 != ""
        ${If} $CustomInstallDir == ""
          StrCpy $CustomInstallDir $R5
          StrCpy $InstallMode "AllUsers"
        ${Else}
          Push $R5
          Push $CustomInstallDir
          Call DirsHaveSameIdentity
          Pop $R0
          ${If} $R0 == "1"
            StrCpy $InstallMode "AllUsers"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}

    ${If} $InstallMode == ""
      Call ReadLiveHkcuDir
      Pop $R4
      Call ReadLiveHklmDir
      Pop $R5

      ${If} $CustomInstallDir != ""
        StrCpy $R7 0
        ${If} $R4 != ""
          Push $R4
          Push $CustomInstallDir
          Call DirsHaveSameIdentity
          Pop $R7
        ${EndIf}

        StrCpy $R8 0
        ${If} $R5 != ""
          Push $R5
          Push $CustomInstallDir
          Call DirsHaveSameIdentity
          Pop $R8
        ${EndIf}

        ${If} $R7 = 1
        ${AndIf} $R8 = 0
          StrCpy $InstallMode "CurrentUser"
        ${ElseIf} $R8 = 1
        ${AndIf} $R7 = 0
          StrCpy $InstallMode "AllUsers"
        ${ElseIf} $R7 = 1
        ${AndIf} $R8 = 1
          ${If} $UpdateMode = 1
            !insertmacro FailWith "$(ambiguousUpdateInstall)"
          ${EndIf}
        ${ElseIf} $UpdateMode = 1
          ; Never carry an unregistered /D= path into an elevated or silent update.
          !insertmacro FailWith "$(unregisteredUpdateDir)"
        ${EndIf}

        ; Explicit scope switches must agree with the live destination identity during updates.
        ${If} $UpdateMode = 1
        ${AndIf} $ExplicitInstallMode != ""
        ${AndIf} $ExplicitInstallMode != $InstallMode
          !insertmacro FailWith "$(unregisteredUpdateDir)"
        ${EndIf}
      ${EndIf}

      ${If} $InstallMode == ""
        ${If} $ExplicitInstallMode != ""
          ${If} $UpdateMode = 1
            ${If} $ExplicitInstallMode == "CurrentUser"
              ${If} $R4 == ""
                !insertmacro FailWith "$(unregisteredUpdateDir)"
              ${EndIf}
              StrCpy $CustomInstallDir $R4
            ${ElseIf} $ExplicitInstallMode == "AllUsers"
              ${If} $R5 == ""
                !insertmacro FailWith "$(unregisteredUpdateDir)"
              ${EndIf}
              StrCpy $CustomInstallDir $R5
            ${EndIf}
          ${EndIf}
          StrCpy $InstallMode $ExplicitInstallMode
        ${Else}
          ${If} $UpdateMode = 1
            ${If} $R4 != ""
            ${AndIf} $R5 != ""
              ; Legacy updaters without /D= stop when both live HKCU and HKLM copies exist.
              !insertmacro FailWith "$(ambiguousUpdateInstall)"
            ${ElseIf} $R4 != ""
              StrCpy $InstallMode "CurrentUser"
              StrCpy $CustomInstallDir $R4
            ${ElseIf} $R5 != ""
              StrCpy $InstallMode "AllUsers"
              StrCpy $CustomInstallDir $R5
            ${Else}
              ; Require a live registered target for every update (never fall back to defaults).
              !insertmacro FailWith "$(unregisteredUpdateDir)"
            ${EndIf}
          ${Else}
            ${If} $InstallerElevated = 1
            ${AndIf} $CustomInstallDir == ""
              StrCpy $InstallMode "AllUsers"
            ${Else}
              StrCpy $InstallMode "CurrentUser"
              ${If} $R4 == ""
              ${AndIf} $R5 != ""
                StrCpy $InstallMode "AllUsers"
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}

    ${If} $InstallMode == "AllUsers"
      ${If} $InstallerElevated <> 1
        StrCpy $R3 0
        ${If} $ExplicitInstallMode == "AllUsers"
        ${OrIf} $PassiveMode = 1
        ${OrIf} $UpdateMode = 1
          StrCpy $R3 1
        ${EndIf}
        ; A silent run never switches an all-users install to a second per-user copy,
        ; and a relaunch that is still not elevated stops instead of asking again.
        ${If} ${Silent}
        ${OrIf} $ElevatedRelaunch = 1
          !insertmacro FailWith "$(allUsersNeedsAdmin)"
        ${ElseIf} $R3 = 1
          Call BuildAllUsersRelaunchArgs
          Pop $R2
          Push 0
          Push "$EXEPATH"
          Push $R2
          Call ElevateAndWait
          Abort
        ${EndIf}
      ${ElseIf} $UpdateMode = 1
        ; Every elevated AllUsers update (whether relaunched via UAC or started already
        ; elevated) must target the live HKLM directory and an administrator-controlled path.
        Call ReadLiveHklmDir
        Pop $R5
        ${If} $R5 == ""
          !insertmacro FailWith "$(unregisteredUpdateDir)"
        ${EndIf}
        ${If} $CustomInstallDir != ""
          Push $R5
          Push $CustomInstallDir
          Call DirsHaveSameIdentity
          Pop $R0
          ${If} $R0 != "1"
            !insertmacro FailWith "$(unregisteredUpdateDir)"
          ${EndIf}
        ${Else}
          StrCpy $CustomInstallDir $R5
        ${EndIf}
        Push $CustomInstallDir
        Call IsAdminControlledDir
        Pop $R0
        ${If} $R0 != "1"
          StrCpy $R8 "$(adminUpdateDirWritable)"
          !insertmacro AppendAdminCheckDetail $R8
          !insertmacro FailWith "$R8"
        ${EndIf}
      ${EndIf}
    ${Else}
      ; Require confirmed non-elevation before applying CurrentUser scope so an elevated or
      ; indeterminate installer never writes into or executes from a user-controlled directory
      ; or HKCU UninstallString.
      ${If} $InstallerElevated <> 0
        !insertmacro FailWith "$(unCurrentUserNoAdmin)"
      ${EndIf}
    ${EndIf}

    ${If} $InstallMode == "AllUsers"
      Call ApplyAllUsersMode
    ${Else}
      Call ApplyCurrentUserMode
    ${EndIf}
  !else
    ${If} $INSTDIR == "${PLACEHOLDER_INSTALL_DIR}"
      ; Set default install location
      !if "${INSTALLMODE}" == "perMachine"
        ${If} ${RunningX64}
          !if "${ARCH}" == "x64"
            StrCpy $INSTDIR "$PROGRAMFILES64\${PRODUCTNAME}"
          !else if "${ARCH}" == "arm64"
            StrCpy $INSTDIR "$PROGRAMFILES64\${PRODUCTNAME}"
          !else
            StrCpy $INSTDIR "$PROGRAMFILES\${PRODUCTNAME}"
          !endif
        ${Else}
          StrCpy $INSTDIR "$PROGRAMFILES\${PRODUCTNAME}"
        ${EndIf}
      !else if "${INSTALLMODE}" == "currentUser"
        StrCpy $INSTDIR "$LOCALAPPDATA\${PRODUCTNAME}"
      !endif

      Call RestorePreviousInstallLocation
    ${EndIf}
  !endif

  ; Abort downgrades if they are disabled, in the modes that skip the reinstall page choice:
  ; silent, passive and update
  !if "${ALLOWDOWNGRADES}" == "false"
  ${If} ${Silent}
  ${OrIf} $PassiveMode = 1
  ${OrIf} $UpdateMode = 1
    ; Compare with the same installation the reinstall page would: a WiX one first
    Call FindWixInstall
    ${If} $R6 != ""
      ReadRegStr $R0 HKLM "$R6" "DisplayVersion"
    ${Else}
      ReadRegStr $R0 SHCTX "${UNINSTKEY}" "DisplayVersion"
    ${EndIf}
    nsis_tauri_utils::SemverCompare "${VERSION}" $R0
    Pop $R0
    ; If downgrading
    ${If} $R0 = -1
      ${If} ${Silent}
        System::Call 'kernel32::AttachConsole(i -1)i.r0'
        ${If} $0 <> 0
          System::Call 'kernel32::GetStdHandle(i -11)i.r0'
          System::call 'kernel32::SetConsoleTextAttribute(i r0, i 0x0004)' ; set red color
          FileWrite $0 "$(silentDowngrades)"
        ${EndIf}
      ${Else}
        MessageBox MB_ICONSTOP "$(silentDowngrades)"
      ${EndIf}
      Abort
    ${EndIf}
  ${EndIf}
  !endif
FunctionEnd

Section WebView2
  ; Run prerequisite WebView2 setup BEFORE Section Install publishes any LocalSR files,
  ; registry entries, or shortcuts. Elevated AllUsers installs validate and stage inside
  ; admin-controlled $INSTDIR (never user-writable $TEMP), verify Microsoft's Authenticode
  ; signature + Microsoft root chain, check ExecWait launch errors immediately, and remove
  ; any newly created empty $INSTDIR if prerequisite installation fails.
  ${If} $InstallMode == "AllUsers"
    ${If} $InstallerElevated <> 1
      !insertmacro FailWith "$(allUsersNeedsAdmin)"
    ${EndIf}
  ${ElseIf} $InstallerElevated <> 0
    !insertmacro FailWith "$(unCurrentUserNoAdmin)"
  ${EndIf}

  ${If} ${RunningX64}
    ReadRegStr $4 HKLM "SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\${WEBVIEW2APPGUID}" "pv"
  ${Else}
    ReadRegStr $4 HKLM "SOFTWARE\Microsoft\EdgeUpdate\Clients\${WEBVIEW2APPGUID}" "pv"
  ${EndIf}
  ${If} $4 == ""
  ${AndIf} $InstallMode != "AllUsers"
  ${AndIf} $InstallerElevated = 0
    ReadRegStr $4 HKCU "SOFTWARE\Microsoft\EdgeUpdate\Clients\${WEBVIEW2APPGUID}" "pv"
  ${EndIf}

  ${If} $4 == ""
    ; Skip if updating
    ${If} $UpdateMode <> 1
      StrCpy $R6 "0" ; "1" if we created $INSTDIR solely for prerequisite staging
      ${If} $InstallMode == "AllUsers"
      ${OrIf} $InstallerElevated <> 0
        Push $INSTDIR
        Call IsAdminControlledInstallRoot
        Pop $R0
        ${If} $R0 != "1"
          !insertmacro FailWith "$(adminInstallDirWritable)"
        ${EndIf}
        System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR") i .R7'
        ${If} $R7 = -1
          CreateDirectory "$INSTDIR"
          StrCpy $R6 "1"
        ${EndIf}
        Push $INSTDIR
        Call IsAdminControlledDir
        Pop $R0
        ${If} $R0 != "1"
          ${If} $R6 == "1"
            RMDir "$INSTDIR"
          ${EndIf}
          !insertmacro FailWith "$(adminInstallDirWritable)"
        ${EndIf}
        StrCpy $R5 "$INSTDIR"
      ${Else}
        StrCpy $R5 "$TEMP"
      ${EndIf}

      !if "${INSTALLWEBVIEW2MODE}" == "downloadBootstrapper"
        StrCpy $6 "$R5\MicrosoftEdgeWebview2Setup.exe"
        ${If} $InstallMode == "AllUsers"
        ${OrIf} $InstallerElevated <> 0
          Push $6
          Push "0"
          Push "0"
          Call CheckAdminTarget
          Pop $R0
          ${If} $R0 != "1"
            ${If} $R6 == "1"
              RMDir "$INSTDIR"
            ${EndIf}
            !insertmacro FailWith "$(adminInstallDirWritable)"
          ${EndIf}
        ${EndIf}
        Delete "$6"
        DetailPrint "$(webview2Downloading)"
        NSISdl::download "https://go.microsoft.com/fwlink/p/?LinkId=2124703" "$6"
        Pop $0
        ${If} $0 == "success"
          DetailPrint "$(webview2DownloadSuccess)"
        ${Else}
          Delete "$6"
          ${If} $R6 == "1"
            RMDir "$INSTDIR"
          ${EndIf}
          DetailPrint "$(webview2DownloadError)"
          Abort "$(webview2AbortError)"
        ${EndIf}
        Goto install_webview2
      !endif

      !if "${INSTALLWEBVIEW2MODE}" == "embedBootstrapper"
        StrCpy $6 "$R5\MicrosoftEdgeWebview2Setup.exe"
        ${If} $InstallMode == "AllUsers"
        ${OrIf} $InstallerElevated <> 0
          Push $6
          Push "0"
          Push "0"
          Call CheckAdminTarget
          Pop $R0
          ${If} $R0 != "1"
            ${If} $R6 == "1"
              RMDir "$INSTDIR"
            ${EndIf}
            !insertmacro FailWith "$(adminInstallDirWritable)"
          ${EndIf}
        ${EndIf}
        Delete "$6"
        ClearErrors
        File "/oname=$6" "${WEBVIEW2BOOTSTRAPPERPATH}"
        ${If} ${Errors}
          Delete "$6"
          ${If} $R6 == "1"
            RMDir "$INSTDIR"
          ${EndIf}
          DetailPrint "$(webview2InstallError)"
          Abort "$(webview2AbortError)"
        ${EndIf}
        DetailPrint "$(installingWebview2)"
        Goto install_webview2
      !endif

      !if "${INSTALLWEBVIEW2MODE}" == "offlineInstaller"
        StrCpy $6 "$R5\MicrosoftEdgeWebView2RuntimeInstaller.exe"
        ${If} $InstallMode == "AllUsers"
        ${OrIf} $InstallerElevated <> 0
          Push $6
          Push "0"
          Push "0"
          Call CheckAdminTarget
          Pop $R0
          ${If} $R0 != "1"
            ${If} $R6 == "1"
              RMDir "$INSTDIR"
            ${EndIf}
            !insertmacro FailWith "$(adminInstallDirWritable)"
          ${EndIf}
        ${EndIf}
        Delete "$6"
        ClearErrors
        File "/oname=$6" "${WEBVIEW2INSTALLERPATH}"
        ${If} ${Errors}
          Delete "$6"
          ${If} $R6 == "1"
            RMDir "$INSTDIR"
          ${EndIf}
          DetailPrint "$(webview2InstallError)"
          Abort "$(webview2AbortError)"
        ${EndIf}
        DetailPrint "$(installingWebview2)"
        Goto install_webview2
      !endif

      Goto webview2_done

      install_webview2:
        Push $6
        Call VerifyMicrosoftAuthenticode
        Pop $R0
        ${If} $R0 != "1"
          Delete "$6"
          ${If} $R6 == "1"
            RMDir "$INSTDIR"
          ${EndIf}
          DetailPrint "$(webview2AbortError)"
          Abort "$(webview2AbortError)"
        ${EndIf}
        DetailPrint "$(installingWebview2)"
        ; Ensure elevated child never inherits a user-writable working directory (DLL search order).
        ${If} $InstallMode == "AllUsers"
        ${OrIf} $InstallerElevated <> 0
          ClearErrors
          SetOutPath "$R5"
          ${If} ${Errors}
            Delete "$6"
            ${If} $R6 == "1"
              RMDir "$INSTDIR"
            ${EndIf}
            DetailPrint "$(webview2InstallError)"
            Abort "$(webview2AbortError)"
          ${EndIf}
        ${EndIf}
        ClearErrors
        ExecWait '"$6" ${WEBVIEW2INSTALLERARGS} /install' $1
        StrCpy $R2 "0"
        ${If} ${Errors}
          StrCpy $R2 "1"
        ${EndIf}
        ${If} $InstallMode == "AllUsers"
        ${OrIf} $InstallerElevated <> 0
          ; Move off $INSTDIR before Delete / RMDir so Windows can remove an empty newly created $INSTDIR.
          SetOutPath "$SYSDIR"
        ${EndIf}
        Delete "$6"
        ${If} $R2 == "0"
        ${AndIf} $1 = 0
          DetailPrint "$(webview2InstallSuccess)"
        ${Else}
          ${If} $R6 == "1"
            RMDir "$INSTDIR"
          ${EndIf}
          DetailPrint "$(webview2InstallError)"
          Abort "$(webview2AbortError)"
        ${EndIf}
      webview2_done:
    ${EndIf}
  ${Else}
    !if "${MINIMUMWEBVIEW2VERSION}" != ""
      ${VersionCompare} "${MINIMUMWEBVIEW2VERSION}" "$4" $R0
      ${If} $R0 = 1
        update_webview:
          DetailPrint "$(installingWebview2)"
          ${If} ${RunningX64}
            ReadRegStr $R1 HKLM "SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate" "path"
          ${Else}
            ReadRegStr $R1 HKLM "SOFTWARE\Microsoft\EdgeUpdate" "path"
          ${EndIf}
          ${If} $R1 == ""
          ${AndIf} $InstallMode != "AllUsers"
          ${AndIf} $InstallerElevated = 0
            ReadRegStr $R1 HKCU "SOFTWARE\Microsoft\EdgeUpdate" "path"
          ${EndIf}
          ${If} $R1 != ""
            ${If} $InstallMode == "AllUsers"
            ${OrIf} $InstallerElevated <> 0
              Push $R1
              Push "0"
              Push "1"
              Call CheckAdminTarget
              Pop $R0
              ${If} $R0 != "1"
                Abort "$(webview2AbortError)"
              ${EndIf}
            ${EndIf}
            Push $R1
            Call VerifyMicrosoftAuthenticode
            Pop $R0
            ${If} $R0 != "1"
              Abort "$(webview2AbortError)"
            ${EndIf}
            ; Ensure elevated EdgeUpdate never inherits a user-writable working directory.
            ${If} $InstallMode == "AllUsers"
            ${OrIf} $InstallerElevated <> 0
              ClearErrors
              SetOutPath "$SYSDIR"
              ${If} ${Errors}
                DetailPrint "$(webview2InstallError)"
                Abort "$(webview2AbortError)"
              ${EndIf}
            ${EndIf}
            ClearErrors
            ExecWait `"$R1" /install appguid=${WEBVIEW2APPGUID}&needsadmin=true` $1
            ${IfNot} ${Errors}
            ${AndIf} $1 = 0
              DetailPrint "$(webview2InstallSuccess)"
            ${Else}
              ${If} ${Silent}
                DetailPrint "$(webview2InstallError)"
                Abort "$(webview2AbortError)"
              ${Else}
                MessageBox MB_ICONEXCLAMATION|MB_ABORTRETRYIGNORE "$(webview2InstallError)" IDIGNORE ignore IDRETRY update_webview
                Quit
                ignore:
              ${EndIf}
            ${EndIf}
          ${EndIf}
      ${EndIf}
    !endif
  ${EndIf}
SectionEnd

Section Install
  ; Defense in depth: require confirmed non-elevation for any CurrentUser install/update.
  ${If} $InstallMode == "AllUsers"
    ${If} $InstallerElevated <> 1
      !insertmacro FailWith "$(allUsersNeedsAdmin)"
    ${EndIf}
  ${ElseIf} $InstallerElevated <> 0
    !insertmacro FailWith "$(unCurrentUserNoAdmin)"
  ${EndIf}

  ; Validate every elevated AllUsers destination (fresh, maintenance, and /UPDATE),
  ; full resource ancestor chains, and existing overwrite targets (trusted ownership,
  ; admin-only effective + inheritable DACL, no reparse points) before the first write.
  ${If} $InstallMode == "AllUsers"
    ${If} $UpdateMode = 1
      Push $INSTDIR
      Call IsAdminControlledDir
      Pop $R0
    ${Else}
      Push $INSTDIR
      Call IsAdminControlledInstallRoot
      Pop $R0
    ${EndIf}
    ${If} $R0 != "1"
      !insertmacro FailAdminDirWritable
    ${EndIf}
    Push "$INSTDIR\${MAINBINARYNAME}.exe"
    Push "0"
    Push "0"
    Call CheckAdminTarget
    Pop $R0
    ${If} $R0 != "1"
      !insertmacro FailAdminDirWritable
    ${EndIf}
    Push "$INSTDIR\uninstall.exe"
    Push "0"
    Push "0"
    Call CheckAdminTarget
    Pop $R0
    ${If} $R0 != "1"
      !insertmacro FailAdminDirWritable
    ${EndIf}
    Push "$INSTDIR\.update-completed"
    Push "0"
    Push "0"
    Call CheckAdminTarget
    Pop $R0
    ${If} $R0 != "1"
      !insertmacro FailAdminDirWritable
    ${EndIf}
    Push "$INSTDIR\engine"
    Push "1"
    Push "0"
    Call CheckAdminTarget
    Pop $R0
    ${If} $R0 != "1"
      !insertmacro FailAdminDirWritable
    ${EndIf}
    {{#each resources_dirs}}
      StrCpy $R1 "{{this}}"
      ${If} $R1 != ""
        Push $INSTDIR
        Push $R1
        Push "1"
        Push "0"
        Call CheckAdminTargetChain
        Pop $R0
        ${If} $R0 != "1"
          !insertmacro FailAdminDirWritable
        ${EndIf}
      ${EndIf}
    {{/each}}
    {{#each resources}}
      Push $INSTDIR
      Push "{{this.[1]}}"
      Push "0"
      Push "0"
      Call CheckAdminTargetChain
      Pop $R0
      ${If} $R0 != "1"
        !insertmacro FailAdminDirWritable
      ${EndIf}
    {{/each}}
    {{#each binaries}}
      Push $INSTDIR
      Push "{{this}}"
      Push "0"
      Push "0"
      Call CheckAdminTargetChain
      Pop $R0
      ${If} $R0 != "1"
        !insertmacro FailAdminDirWritable
      ${EndIf}
    {{/each}}
  ${EndIf}

  ; Read-only preflight across all required Open-With and Default/Owner file associations
  ; before creating $INSTDIR, overwriting binaries, or writing UNINSTKEY.
  ; BEGIN LOCALSR_PREFLIGHT_INSTALL_FILE_ASSOC
  StrCpy $AssocRegisterError "0"
  StrCpy $AssocOpenWithPrepared "0"
  StrCpy $AssocOpenWithFailed "0"
  Call LocalSRAcquireAssocMutex
  ${If} $AssocMutexFailed != "0"
    StrCpy $AssocRegisterError "1"
  ${Else}
    !insertmacro LOCALSR_LOAD_PREV_INSTDIR
    ClearErrors
    {{#each file_associations as |association| ~}}
      !if "{{association.rank}}" == "Alternate"
        ${If} $AssocOpenWithPrepared == "0"
          Call LocalSRPreflightInstallOpenWith
          StrCpy $AssocOpenWithPrepared "1"
        ${EndIf}
      !else if "{{association.rank}}" == "None"
      !else if "{{association.rank}}" == "Default"
        {{#each association.ext as |ext| ~}}
          !insertmacro LOCALSR_PREFLIGHT_INSTALL_DEFAULT "{{ext}}" "{{or association.name ext}}"
        {{/each}}
      !else if "{{association.rank}}" == "Owner"
        {{#each association.ext as |ext| ~}}
          !insertmacro LOCALSR_PREFLIGHT_INSTALL_DEFAULT "{{ext}}" "{{or association.name ext}}"
        {{/each}}
      !else
        !error "Unhandled file association rank: {{association.rank}}"
      !endif
    {{/each}}
    Call LocalSRReleaseAssocMutex
  ${EndIf}
  ; END LOCALSR_PREFLIGHT_INSTALL_FILE_ASSOC
  ${If} $AssocRegisterError != "0"
    !insertmacro FailWith "$(installWriteFailed)"
  ${EndIf}

  ClearErrors
  SetOutPath $INSTDIR
  ${If} ${Errors}
    !insertmacro FailWith "$(installWriteFailed)"
  ${EndIf}
  ${If} $InstallMode == "AllUsers"
  ${OrIf} $InstallerElevated <> 0
    Push $INSTDIR
    Call IsAdminControlledDir
    Pop $R0
    ${If} $R0 != "1"
      !insertmacro FailAdminDirWritable
    ${EndIf}
  ${EndIf}

  !ifmacrodef NSIS_HOOK_PREINSTALL
    !insertmacro NSIS_HOOK_PREINSTALL
  !endif

  !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"

  ; Copy main executable
  ClearErrors
  File "${MAINBINARYSRCPATH}"
  ${If} ${Errors}
    !insertmacro FailWith "$(installWriteFailed)"
  ${EndIf}
  ${IfNot} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
    !insertmacro FailWith "$(mainBinaryMissingAfterCopy)"
  ${EndIf}

  ; Copy resources
  ClearErrors
  {{#each resources_dirs}}
    CreateDirectory "$INSTDIR\\{{this}}"
  {{/each}}
  {{#each resources}}
    File /a "/oname={{this.[1]}}" "{{no-escape @key}}"
  {{/each}}
  ; Copy external binaries
  {{#each binaries}}
    File /a "/oname={{this}}" "{{no-escape @key}}"
  {{/each}}
  ${If} ${Errors}
    !insertmacro FailWith "$(installWriteFailed)"
  ${EndIf}

  ; Hold the hive-scoped file-association mutex across deep-link registration, MANUPRODUCTKEY /
  ; UNINSTKEY ownership writes, and the file-association transaction so concurrent installs cannot
  ; split registered install metadata from Software\Classes associations.
  Call LocalSRAcquireAssocMutex
  ${If} $AssocMutexFailed != "0"
    !insertmacro FailWith "$(installWriteFailed)"
  ${EndIf}

  ; Register deep links
  {{#each deep_link_protocols as |protocol| ~}}
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}" "URL Protocol" ""
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}" "" "URL:${BUNDLEID} protocol"
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}\DefaultIcon" "" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\",0"
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}\shell\open\command" "" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
  {{/each}}

  ; Create uninstaller and required registry entries before touching legacy file-association
  ; backups so any subsequent registration failure never leaves a pre-0.8.4 uninstaller on disk.
  ; Persist both the immediate prior install directory (`PrevAssocInstDir`) and any older uncleaned
  ; legacy directory (`LegacyAssocInstDir`) before overwriting `MANUPRODUCTKEY` `""` so multi-hop
  ; relocations (`A -> B -> C` or `A -> B -> A`) recognize all prior LocalSR directories.
  !insertmacro LOCALSR_LOAD_PREV_INSTDIR
  ${If} $AssocPrevInstDir != ""
  ${AndIf} $AssocPrevInstDir != "$INSTDIR"
    WriteRegStr SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir" "$AssocPrevInstDir"
    ${If} $AssocLegacyInstDir == ""
      StrCpy $AssocLegacyInstDir "$AssocPrevInstDir"
      WriteRegStr SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir" "$AssocLegacyInstDir"
    ${EndIf}
  ${EndIf}
  WriteUninstaller "$INSTDIR\uninstall.exe"
  WriteRegStr SHCTX "${MANUPRODUCTKEY}" "" $INSTDIR
  !if "${INSTALLMODE}" == "both"
    WriteRegStr SHCTX "${UNINSTKEY}" $InstallMode 1
  !endif
  ${If} ${Errors}
    Call LocalSRReleaseAssocMutex
    !insertmacro FailWith "$(installWriteFailed)"
  ${EndIf}

  ; Remove old main binary if it doesn't match new main binary name
  ReadRegStr $OldMainBinaryName SHCTX "${UNINSTKEY}" "MainBinaryName"
  ${If} $OldMainBinaryName != ""
  ${AndIf} $OldMainBinaryName != "${MAINBINARYNAME}.exe"
    Delete "$INSTDIR\$OldMainBinaryName"
  ${EndIf}

  ; Save current MAINBINARYNAME and add/remove programs metadata
  ClearErrors
  WriteRegStr SHCTX "${UNINSTKEY}" "MainBinaryName" "${MAINBINARYNAME}.exe"
  WriteRegStr SHCTX "${UNINSTKEY}" "DisplayName" "${PRODUCTNAME}"
  WriteRegStr SHCTX "${UNINSTKEY}" "DisplayIcon" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\""
  WriteRegStr SHCTX "${UNINSTKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr SHCTX "${UNINSTKEY}" "Publisher" "${MANUFACTURER}"
  WriteRegStr SHCTX "${UNINSTKEY}" "InstallLocation" "$\"$INSTDIR$\""
  WriteRegStr SHCTX "${UNINSTKEY}" "UninstallString" "$\"$INSTDIR\uninstall.exe$\""
  WriteRegDWORD SHCTX "${UNINSTKEY}" "NoModify" "1"
  WriteRegDWORD SHCTX "${UNINSTKEY}" "NoRepair" "1"
  ${If} ${Errors}
    Call LocalSRReleaseAssocMutex
    !insertmacro FailWith "$(installWriteFailed)"
  ${EndIf}

  ${GetSize} "$INSTDIR" "/M=uninstall.exe /S=0K /G=0" $0 $1 $2
  IntOp $0 $0 + ${ESTIMATEDSIZE}
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD SHCTX "${UNINSTKEY}" "EstimatedSize" "$0"

  !if "${HOMEPAGE}" != ""
    WriteRegStr SHCTX "${UNINSTKEY}" "URLInfoAbout" "${HOMEPAGE}"
    WriteRegStr SHCTX "${UNINSTKEY}" "URLUpdateInfo" "${HOMEPAGE}"
    WriteRegStr SHCTX "${UNINSTKEY}" "HelpLink" "${HOMEPAGE}"
  !endif

  ; Register default file associations (e.g. .localsr-run) without hijacking alternate media types.
  ; Alternate media types register solely under Applications\${MAINBINARYNAME}.exe\SupportedTypes
  ; for "Open with", and clean up legacy APP_ASSOCIATE keys only after required registrations
  ; succeeded (preserving legacy backups if registration fails).
  ; BEGIN LOCALSR_INSTALL_FILE_ASSOC
  StrCpy $AssocRegisterError "0"
  StrCpy $AssocAnyCleanupError "0"
  StrCpy $AssocOpenWithPrepared "0"
  StrCpy $AssocOpenWithFailed "0"
  Call LocalSRAcquireAssocMutex
  ${If} $AssocMutexFailed != "0"
    StrCpy $AssocRegisterError "1"
  ${Else}
    !insertmacro LOCALSR_LOAD_PREV_INSTDIR
    !insertmacro LOCALSR_CAPTURE_INSTDIR_ALIASES
    ClearErrors
    ; Phase 1: Read-only preflight across all required Open-With and Default/Owner registrations
    ; so any locked/malformed target aborts before mutating either Open-With or `.localsr-run`.
    {{#each file_associations as |association| ~}}
      !if "{{association.rank}}" == "Alternate"
        ${If} $AssocOpenWithPrepared == "0"
          Call LocalSRPreflightInstallOpenWith
          StrCpy $AssocOpenWithPrepared "1"
        ${EndIf}
      !else if "{{association.rank}}" == "None"
      !else if "{{association.rank}}" == "Default"
        {{#each association.ext as |ext| ~}}
          !insertmacro LOCALSR_PREFLIGHT_INSTALL_DEFAULT "{{ext}}" "{{or association.name ext}}"
        {{/each}}
      !else if "{{association.rank}}" == "Owner"
        {{#each association.ext as |ext| ~}}
          !insertmacro LOCALSR_PREFLIGHT_INSTALL_DEFAULT "{{ext}}" "{{or association.name ext}}"
        {{/each}}
      !else
        !error "Unhandled file association rank: {{association.rank}}"
      !endif
    {{/each}}
  ${EndIf}
  ${If} $AssocRegisterError == "0"
    ; Upfront 2PC recovery before Phase 2a takes fresh snapshots:
    ; - If `__localsr_tx_committed == "1"`, finish rolling forward (dispose Default/Owner
    ;   `.__localsr_bak` trees first, then Open-With `.__localsr_bak`).
    ; - Otherwise, roll back BOTH any uncommitted Default/Owner `.__localsr_bak` (`__ext_wal`)
    ;   and any uncommitted Open-With `.__localsr_bak` so a subsequent Phase-2a failure can
    ;   never strand half of an earlier interrupted transaction.
    !insertmacro LOCALSR_READ_REG_SZ "" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_tx_committed"
    ${If} $AssocReadState == "2"
      StrCpy $AssocOpenWithFailed "1"
      StrCpy $AssocRegisterError "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      StrCpy $AssocDefaultCommitBakError "0"
      !insertmacro LOCALSR_PRESERVE_FOREIGN_BAK "Applications\${MAINBINARYNAME}.exe" "" ""
      {{#each file_associations as |association| ~}}
        !if "{{association.rank}}" == "Alternate"
        !else if "{{association.rank}}" == "None"
        !else if "{{association.rank}}" == "Default"
          {{#each association.ext as |ext| ~}}
            ${If} $AssocRegisterError == "0"
              !insertmacro LOCALSR_PRESERVE_FOREIGN_BAK "{{or association.name ext}}" "{{or association.name ext}}" "{{ext}}"
            ${EndIf}
          {{/each}}
        !else if "{{association.rank}}" == "Owner"
          {{#each association.ext as |ext| ~}}
            ${If} $AssocRegisterError == "0"
              !insertmacro LOCALSR_PRESERVE_FOREIGN_BAK "{{or association.name ext}}" "{{or association.name ext}}" "{{ext}}"
            ${EndIf}
          {{/each}}
        !else
          !error "Unhandled file association rank: {{association.rank}}"
        !endif
      {{/each}}
      ${If} $AssocRegisterError == "0"
        {{#each file_associations as |association| ~}}
          !if "{{association.rank}}" == "Alternate"
          !else if "{{association.rank}}" == "None"
          !else if "{{association.rank}}" == "Default"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_COMMIT_DEFAULT_BAK "{{or association.name ext}}"
            {{/each}}
          !else if "{{association.rank}}" == "Owner"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_COMMIT_DEFAULT_BAK "{{or association.name ext}}"
            {{/each}}
          !else
            !error "Unhandled file association rank: {{association.rank}}"
          !endif
        {{/each}}
        ${If} $AssocDefaultCommitBakError != "0"
          StrCpy $AssocRegisterError "1"
        ${Else}
          Call LocalSRDisposeCommittedOpenWithBak
        ${EndIf}
      ${EndIf}
    ${Else}
      {{#each file_associations as |association| ~}}
        !if "{{association.rank}}" == "Alternate"
        !else if "{{association.rank}}" == "None"
        !else if "{{association.rank}}" == "Default"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_RECOVER_UNCOMMITTED_DEFAULT "{{ext}}" "{{or association.name ext}}"
          {{/each}}
        !else if "{{association.rank}}" == "Owner"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_RECOVER_UNCOMMITTED_DEFAULT "{{ext}}" "{{or association.name ext}}"
          {{/each}}
        !else
          !error "Unhandled file association rank: {{association.rank}}"
        !endif
      {{/each}}
      Call LocalSRRecoverUncommittedOpenWith
    ${EndIf}
  ${EndIf}
  ${If} $AssocRegisterError == "0"
  ${AndIf} $AssocOpenWithFailed == "0"
    StrCpy $AssocOpenWithPrepared "0"
    StrCpy $AssocOpenWithBakState ""
    StrCpy $AssocClassBakState ""
    StrCpy $AssocDefaultCommitBakError "0"
    StrCpy $AssocDeferOpenWithCommit "1"
    ; Phase 2a: Register all Alternate Open-With entries first while retaining
    ; `Applications\${MAINBINARYNAME}.exe.__localsr_bak` until Default/Owner succeeds.
    {{#each file_associations as |association| ~}}
      !if "{{association.rank}}" == "Alternate"
        ${If} $AssocOpenWithPrepared == "0"
          !insertmacro LOCALSR_REGISTER_OPENWITH_APP
          StrCpy $AssocOpenWithPrepared "1"
        ${EndIf}
        {{#each association.ext as |ext| ~}}
          !insertmacro LOCALSR_REGISTER_OPENWITH_EXT "{{ext}}"
        {{/each}}
      !else if "{{association.rank}}" == "None"
      !else if "{{association.rank}}" == "Default"
      !else if "{{association.rank}}" == "Owner"
      !else
        !error "Unhandled file association rank: {{association.rank}}"
      !endif
    {{/each}}
    ; Phase 2b: Register Default/Owner associations only if all Open-With writes succeeded;
    ; both backups stay in flight until `__localsr_tx_committed` records the single 2PC commit.
    ${If} $AssocRegisterError == "0"
    ${AndIf} $AssocOpenWithFailed == "0"
      {{#each file_associations as |association| ~}}
        !if "{{association.rank}}" == "Alternate"
        !else if "{{association.rank}}" == "None"
        !else if "{{association.rank}}" == "Default"
          ${If} $AssocRegisterError == "0"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_ASSOCIATE_DEFAULT "{{ext}}" "{{or association.name ext}}" "{{association-description association.description ext}}" "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\",0" "Open with ${PRODUCTNAME}" "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\" $\"%1$\""
            {{/each}}
          ${EndIf}
        !else if "{{association.rank}}" == "Owner"
          ${If} $AssocRegisterError == "0"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_ASSOCIATE_DEFAULT "{{ext}}" "{{or association.name ext}}" "{{association-description association.description ext}}" "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\",0" "Open with ${PRODUCTNAME}" "$\"$AssocLongInstDir\${MAINBINARYNAME}.exe$\" $\"%1$\""
            {{/each}}
          ${EndIf}
        !else
          !error "Unhandled file association rank: {{association.rank}}"
        !endif
      {{/each}}
    ${EndIf}
    StrCpy $AssocDefaultCommitBakError "0"
    ${If} $AssocRegisterError == "0"
    ${AndIf} $AssocOpenWithFailed == "0"
    ${AndIf} $AssocOpenWithBakState != ""
      ClearErrors
      WriteRegStr SHCTX "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_tx_committed" "1"
      ${If} ${Errors}
        StrCpy $AssocOpenWithFailed "1"
        StrCpy $AssocRegisterError "1"
      ${EndIf}
    ${EndIf}
    ${If} $AssocRegisterError == "0"
    ${AndIf} $AssocOpenWithFailed == "0"
      ; Persist `LocalSR.__preserved` only after `__localsr_tx_committed` is durable so any
      ; pre-commit failure or crash leaves `LocalSR.__preserved` completely untouched.
      !insertmacro LOCALSR_PRESERVE_FOREIGN_BAK "Applications\${MAINBINARYNAME}.exe" "" ""
      {{#each file_associations as |association| ~}}
        !if "{{association.rank}}" == "Alternate"
        !else if "{{association.rank}}" == "None"
        !else if "{{association.rank}}" == "Default"
          {{#each association.ext as |ext| ~}}
            ${If} $AssocRegisterError == "0"
              !insertmacro LOCALSR_PRESERVE_FOREIGN_BAK "{{or association.name ext}}" "{{or association.name ext}}" "{{ext}}"
            ${EndIf}
          {{/each}}
        !else if "{{association.rank}}" == "Owner"
          {{#each association.ext as |ext| ~}}
            ${If} $AssocRegisterError == "0"
              !insertmacro LOCALSR_PRESERVE_FOREIGN_BAK "{{or association.name ext}}" "{{or association.name ext}}" "{{ext}}"
            ${EndIf}
          {{/each}}
        !else
          !error "Unhandled file association rank: {{association.rank}}"
        !endif
      {{/each}}
      ${If} $AssocRegisterError != "0"
        StrCpy $AssocDefaultCommitBakError "1"
        StrCpy $AssocRegisterError "0"
      ${Else}
        {{#each file_associations as |association| ~}}
          !if "{{association.rank}}" == "Alternate"
          !else if "{{association.rank}}" == "None"
          !else if "{{association.rank}}" == "Default"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_COMMIT_DEFAULT_BAK "{{or association.name ext}}"
            {{/each}}
          !else if "{{association.rank}}" == "Owner"
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_COMMIT_DEFAULT_BAK "{{or association.name ext}}"
            {{/each}}
          !else
            !error "Unhandled file association rank: {{association.rank}}"
          !endif
        {{/each}}
      ${EndIf}
    ${Else}
      {{#each file_associations as |association| ~}}
        !if "{{association.rank}}" == "Alternate"
        !else if "{{association.rank}}" == "None"
        !else if "{{association.rank}}" == "Default"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_RECOVER_UNCOMMITTED_DEFAULT "{{ext}}" "{{or association.name ext}}"
          {{/each}}
        !else if "{{association.rank}}" == "Owner"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_RECOVER_UNCOMMITTED_DEFAULT "{{ext}}" "{{or association.name ext}}"
          {{/each}}
        !else
          !error "Unhandled file association rank: {{association.rank}}"
        !endif
      {{/each}}
    ${EndIf}
    !insertmacro LOCALSR_FINALIZE_OPENWITH_APP
  ${EndIf}
  ${If} $AssocRegisterError == "0"
    {{#each file_associations as |association| ~}}
      !if "{{association.rank}}" == "Alternate"
        StrCpy $AssocCleanupError "0"
        {{#each association.ext as |ext| ~}}
          !insertmacro LOCALSR_CLEAN_LEGACY_EXT "{{ext}}" "{{or association.name ext}}"
        {{/each}}
        {{#if association.name}}
          !insertmacro LOCALSR_DELETE_LEGACY_CLASS "{{association.name}}"
        {{else}}
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_DELETE_LEGACY_CLASS "{{ext}}"
          {{/each}}
        {{/if}}
      !else if "{{association.rank}}" == "None"
        StrCpy $AssocCleanupError "0"
        {{#each association.ext as |ext| ~}}
          !insertmacro LOCALSR_CLEAN_LEGACY_EXT "{{ext}}" "{{or association.name ext}}"
        {{/each}}
        {{#if association.name}}
          !insertmacro LOCALSR_DELETE_LEGACY_CLASS "{{association.name}}"
        {{else}}
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_DELETE_LEGACY_CLASS "{{ext}}"
          {{/each}}
        {{/if}}
      !else if "{{association.rank}}" == "Default"
      !else if "{{association.rank}}" == "Owner"
      !else
        !error "Unhandled file association rank: {{association.rank}}"
      !endif
    {{/each}}
  ${EndIf}
  ${If} $AssocRegisterError == "0"
  ${AndIf} $AssocAnyCleanupError == "0"
    ClearErrors
    DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir"
    DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
    ClearErrors
  ${EndIf}
  StrCpy $AssocPrevInstDir ""
  StrCpy $AssocLegacyInstDir ""
  ${If} $AssocMutexFailed == "0"
    Call LocalSRReleaseAssocMutex
  ${EndIf}
  !insertmacro LOCALSR_NOTIFY_ASSOC_CHANGED
  ; END LOCALSR_INSTALL_FILE_ASSOC
  Call LocalSRReleaseAssocMutex
  ${If} $AssocRegisterError != "0"
    !insertmacro FailWith "$(installWriteFailed)"
  ${EndIf}
  ${If} $AssocAnyCleanupError != "0"
    DetailPrint "Note: Some legacy file-association registry entries could not be cleaned up and were preserved."
  ${EndIf}

  ; Create start menu shortcut
  !insertmacro MUI_STARTMENU_WRITE_BEGIN Application
    Call CreateOrUpdateStartMenuShortcut
  !insertmacro MUI_STARTMENU_WRITE_END

  ; Create desktop shortcut for silent and passive installers
  ; because finish page will be skipped
  ${If} $PassiveMode = 1
  ${OrIf} ${Silent}
    Call CreateOrUpdateDesktopShortcut
  ${EndIf}

  !ifmacrodef NSIS_HOOK_POSTINSTALL
    !insertmacro NSIS_HOOK_POSTINSTALL
  !endif

  ; Record independent completion evidence only after every install step (including
  ; uninstaller, registry writes, and CUDA engine extraction) succeeded. Legacy 0.6.4
  ; updaters without a token receive `version:${VERSION}` so partial upgrades never confirm.
  ${If} $UpdateMode = 1
    ${IfNot} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
    ${OrIfNot} ${FileExists} "$INSTDIR\uninstall.exe"
      !insertmacro FailWith "$(installWriteFailed)"
    ${EndIf}
    ${GetOptions} $CMDLINE "/LOCALSR_UPDATE_TOKEN=" $R0
    ${If} ${Errors}
    ${OrIf} $R0 == ""
      StrCpy $R0 "version:${VERSION}"
    ${EndIf}
    Push $R0
    Call WriteUpdateCompletedMarker
    Pop $R1
    ${If} $R1 != "1"
      !insertmacro FailWith "$(installWriteFailed)"
    ${EndIf}
  ${EndIf}

  ; Auto close this page for passive mode
  ${If} $PassiveMode = 1
    SetAutoClose true
  ${EndIf}
SectionEnd

Function .onInstSuccess
  ; Check for `/R` flag only in silent and passive installers because
  ; GUI installer has a toggle for the user to (re)start the app
  ${If} $PassiveMode = 1
  ${OrIf} ${Silent}
    ${GetOptions} $CMDLINE "/R" $R0
    ${IfNot} ${Errors}
      nsis_tauri_utils::RunAsUser "$INSTDIR\${MAINBINARYNAME}.exe" ""
      Pop $0
      ${If} $0 != "0"
        ${If} $UpdateMode = 1
          StrCpy $R9 "$(relaunchFailed)"
        ${Else}
          StrCpy $R9 "$(launchFailed)"
        ${EndIf}
        DetailPrint "$R9"
        ; Expose distinct status 3 when installation succeeded but relaunch failed.
        SetErrorLevel 3
        ${If} ${Silent}
          System::Call 'kernel32::AttachConsole(i -1)i.r1'
          ${If} $1 <> 0
            System::Call 'kernel32::GetStdHandle(i -11)i.r1'
            FileWrite $1 "$R9$\n"
          ${EndIf}
        ${Else}
          MessageBox MB_OK|MB_ICONINFORMATION "$R9" /SD IDOK
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
FunctionEnd

Function un.onInit
  !insertmacro SetContext

  ; Query Win32 TokenElevation directly and combine with AccountType; fail closed on
  ; indeterminate tokens ("-1") so CurrentUser uninstall never runs with elevated or
  ; unknown privileges.
  Call un.QueryTokenElevation
  Pop $UninstallerElevated
  ${If} $UninstallerElevated == "1"
    Call un.SetElevatedTokenOwnerToAdmins
  ${EndIf}

  ${GetOptions} $CMDLINE "/P" $PassiveMode
  ${IfNot} ${Errors}
    StrCpy $PassiveMode 1
  ${EndIf}

  ${GetOptions} $CMDLINE "/UPDATE" $UpdateMode
  ${IfNot} ${Errors}
    StrCpy $UpdateMode 1
  ${EndIf}

  ${GetOptions} $CMDLINE "/ELEVATED" $ElevatedRelaunch
  ${IfNot} ${Errors}
    StrCpy $ElevatedRelaunch 1
  ${EndIf}

  !if "${INSTALLMODE}" == "both"
    StrCpy $InstallMode ""
    StrCpy $ExplicitInstallMode ""
    StrCpy $R7 0
    StrCpy $R8 0
    ${GetOptions} $CMDLINE "/CurrentUser" $R0
    ${IfNot} ${Errors}
      StrCpy $ExplicitInstallMode "CurrentUser"
      StrCpy $R7 1
    ${EndIf}
    ${GetOptions} $CMDLINE "/AllUsers" $R0
    ${IfNot} ${Errors}
      StrCpy $ExplicitInstallMode "AllUsers"
      StrCpy $R8 1
    ${EndIf}
    ${If} $R7 = 1
    ${AndIf} $R8 = 1
      !insertmacro FailWith "$(unregisteredUninstallDir)"
    ${EndIf}
    ${If} $ElevatedRelaunch = 1
    ${AndIf} $ExplicitInstallMode == "CurrentUser"
      !insertmacro FailWith "$(unregisteredUninstallDir)"
    ${EndIf}

    ; Elevated AllUsers uninstalls (whether relaunched via UAC or started already elevated)
    ; resolve against HKLM before consulting HKCU so an admin's own HKCU entry never conflicts.
    StrCpy $R5 ""
    ${If} $ElevatedRelaunch = 1
    ${OrIf} $ExplicitInstallMode == "AllUsers"
      Call un.ReadLiveHklmDir
      Pop $R5
      ${If} $R5 == ""
        !insertmacro FailWith "$(unregisteredUninstallDir)"
      ${EndIf}
      Push $R5
      Push $INSTDIR
      Call un.DirsHaveSameIdentity
      Pop $R0
      ${If} $R0 != "1"
        !insertmacro FailWith "$(unregisteredUninstallDir)"
      ${EndIf}
      StrCpy $InstallMode "AllUsers"
    ${ElseIf} $UninstallerElevated = 1
    ${AndIf} $ExplicitInstallMode != "CurrentUser"
      Call un.ReadLiveHklmDir
      Pop $R5
      ${If} $R5 != ""
        Push $R5
        Push $INSTDIR
        Call un.DirsHaveSameIdentity
        Pop $R0
        ${If} $R0 == "1"
          StrCpy $InstallMode "AllUsers"
        ${EndIf}
      ${EndIf}
    ${EndIf}

    ${If} $InstallMode == ""
      Call un.ReadLiveHkcuDir
      Pop $R4
      Call un.ReadLiveHklmDir
      Pop $R5

      StrCpy $R7 0
      ${If} $R4 != ""
        Push $R4
        Push $INSTDIR
        Call un.DirsHaveSameIdentity
        Pop $R7
      ${EndIf}

      StrCpy $R8 0
      ${If} $R5 != ""
        Push $R5
        Push $INSTDIR
        Call un.DirsHaveSameIdentity
        Pop $R8
      ${EndIf}

      ${If} $R7 = 1
      ${AndIf} $R8 = 0
        StrCpy $InstallMode "CurrentUser"
      ${ElseIf} $R8 = 1
      ${AndIf} $R7 = 0
        StrCpy $InstallMode "AllUsers"
      ${Else}
        ; Refuse ambiguous dual registrations or an unregistered directory instead of
        ; falling back to an unrelated copy's registry keys.
        !insertmacro FailWith "$(unregisteredUninstallDir)"
      ${EndIf}

      ${If} $ExplicitInstallMode != ""
      ${AndIf} $ExplicitInstallMode != $InstallMode
        !insertmacro FailWith "$(unregisteredUninstallDir)"
      ${EndIf}
    ${EndIf}

    ${If} $InstallMode == "AllUsers"
      ; Require a verified administrator-controlled machine install tree before any elevated
      ; relaunch or uninstall operation.
      Push $INSTDIR
      Call un.IsAdminControlledDir
      Pop $R0
      ${If} $R0 != "1"
        !insertmacro FailAdminUninstallDirWritable
      ${EndIf}
      ${If} $UninstallerElevated <> 1
        ${If} ${Silent}
        ${OrIf} $ElevatedRelaunch = 1
          !insertmacro FailWith "$(unAllUsersNeedsAdmin)"
        ${Else}
          ; Elevate ONLY the registered uninstaller inside the verified admin-controlled
          ; HKLM directory — never the unprivileged %TEMP% copy ($EXEPATH). Pass _?=$R5
          ; unquoted and last so the elevated worker runs synchronously in place and
          ; un.ElevateAndWait relays the real worker exit code rather than the bootstrap's.
          ${If} $R5 == ""
            Call un.ReadLiveHklmDir
            Pop $R5
          ${EndIf}
          Push $R5
          Call un.IsAdminControlledDir
          Pop $R0
          ${If} $R0 != "1"
            !insertmacro FailAdminUninstallDirWritable
          ${EndIf}
          Push $R5
          Call un.ResolveRegisteredHklmUninstaller
          Pop $R3
          ${If} $R3 == ""
            !insertmacro FailAdminUninstallDirWritable
          ${EndIf}
          Push $R3
          Push "0"
          Push "1"
          Call un.CheckAdminTarget
          Pop $R0
          ${If} $R0 != "1"
            !insertmacro FailAdminUninstallDirWritable
          ${EndIf}
          StrCpy $R2 "/AllUsers /ELEVATED"
          ${If} $PassiveMode = 1
            StrCpy $R2 "$R2 /P"
          ${EndIf}
          ${If} $UpdateMode = 1
            StrCpy $R2 "$R2 /UPDATE"
          ${EndIf}
          StrCpy $R2 "$R2 _?=$R5"
          Push 0
          Push $R3
          Push $R2
          Call un.ElevateAndWait
          Abort
        ${EndIf}
      ${EndIf}
      SetShellVarContext all
    ${Else}
      ; Refuse elevated or indeterminate tokens before touching HKCU, shortcuts, or
      ; file associations for a CurrentUser installation.
      ${If} $UninstallerElevated <> 0
        !insertmacro FailWith "$(unCurrentUserNoAdmin)"
      ${EndIf}
      SetShellVarContext current
    ${EndIf}
  !endif

  !insertmacro MUI_UNGETLANGUAGE
FunctionEnd

Section Uninstall
  StrCpy $UninstallCleanupFailed 0
  StrCpy $UninstallRootHandle 0
  StrCpy $UninstallSelfLocked 0
  StrCpy $UninstallLaunchPostExitCleanup 0
  StrCpy $AssocPrevInstDir ""
  StrCpy $AssocLegacyInstDir ""
  !insertmacro LOCALSR_UN_LOAD_PREV_INSTDIR
  !insertmacro LOCALSR_UN_CAPTURE_INSTDIR_ALIASES
  StrCpy $AssocUninstSavedLongDir $AssocLongInstDir
  StrCpy $AssocUninstSavedShortDir $AssocShortInstDir

  ${If} $InstallMode == "AllUsers"
  ${OrIf} $UninstallerElevated <> 0
    ; Re-verify the admin-controlled install root immediately before any elevated deletion.
    Push $INSTDIR
    Call un.IsAdminControlledDir
    Pop $R0
    ${If} $R0 != "1"
      !insertmacro FailAdminUninstallDirWritable
    ${EndIf}
  ${EndIf}

  !ifmacrodef NSIS_HOOK_PREUNINSTALL
    !insertmacro NSIS_HOOK_PREUNINSTALL
  !endif

  !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"

  ; Preflight file associations and Open-With entries owned by LocalSR before deleting binaries
  ; or UNINSTKEY so a read-only or malformed owned key fails closed without leaving an active
  ; ProgID or Open-With command pointing to a deleted executable, while unowned/WRP keys never block.
  ; BEGIN LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC
  StrCpy $AssocOwnedCleanupError "0"
  Call ${LOCALSR_UN_PREFIX}LocalSRAcquireAssocMutex
  ${If} $AssocMutexFailed != "0"
    StrCpy $AssocOwnedCleanupError "1"
  ${Else}
    !insertmacro LOCALSR_UN_LOAD_PREV_INSTDIR
    !insertmacro LOCALSR_UN_CAPTURE_INSTDIR_ALIASES
    !insertmacro LOCALSR_UN_PREFLIGHT_OWNED_OPENWITH
    {{#each file_associations as |association| ~}}
      {{#each association.ext as |ext| ~}}
        !insertmacro LOCALSR_UN_PREFLIGHT_OWNED_EXT "{{ext}}" "{{or association.name ext}}"
      {{/each}}
    {{/each}}
    Call ${LOCALSR_UN_PREFIX}LocalSRReleaseAssocMutex
  ${EndIf}
  ; END LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC
  ${If} $AssocOwnedCleanupError != "0"
    DetailPrint "$(uninstallFilesIncomplete)"
    SetErrorLevel 2
    ${IfNot} ${Silent}
      MessageBox MB_OK|MB_ICONSTOP "$(uninstallFilesIncomplete)" /SD IDOK
    ${EndIf}
    Abort
  ${EndIf}

  ; Clean per-user payloads and caches only during a non-elevated CurrentUser uninstall,
  ; using the host binary's reparse-point-safe cleanup before removing the binary.
  ${If} $UpdateMode <> 1
  ${AndIf} $InstallMode == "CurrentUser"
  ${AndIf} $UninstallerElevated <> 1
    StrCpy $R0 "--uninstall-cleanup --bundle-id $\"${BUNDLEID}$\""
    ${If} $DeleteAppDataCheckboxState = 1
      StrCpy $R0 "$R0 --delete-app-data"
    ${EndIf}
    Call un.ReadLiveHklmDir
    Pop $R1
    ${If} $R1 != ""
      StrCpy $R0 "$R0 --keep-shared"
    ${EndIf}
    nsExec::ExecToStack '"$INSTDIR\${MAINBINARYNAME}.exe" $R0'
    Pop $0
    Pop $1
    ${If} $0 != 0
      DetailPrint "$(uninstallCleanupIncomplete)"
      SetErrorLevel 4
      ${IfNot} ${Silent}
        MessageBox MB_OK|MB_ICONINFORMATION "$(uninstallCleanupIncomplete)" /SD IDOK
      ${EndIf}
    ${EndIf}
  ${EndIf}

  ; Delete the app directory and its content from disk. Elevated AllUsers uninstalls walk
  ; every relative path strictly through a pinned open $INSTDIR handle with NtOpenFile +
  ; FILE_OPEN_REPARSE_POINT so nested resources cannot traverse symlinks or junctions.
  ${If} $InstallMode == "AllUsers"
  ${OrIf} $UninstallerElevated <> 0
    StrCpy $1 $INSTDIR
    System::Call 'kernel32::CreateFileW(w r1, i 0x00100081, i 3, p 0, i 3, i 0x02200000, p 0) p .r0'
    ${If} $0 = -1
    ${OrIf} $0 = 0
      !insertmacro FailAdminUninstallDirWritable
    ${EndIf}
    System::Call '*(i 0, i 0) p .r1'
    System::Call 'kernel32::GetFileInformationByHandleEx(p r0, i 9, p r1, i 8) i .r2'
    StrCpy $3 0
    ${If} $2 <> 0
      System::Call '*$1(i .r3)'
    ${EndIf}
    System::Free $1
    IntOp $3 $3 & 0x0410
    ${If} $2 = 0
    ${OrIf} $3 <> 0x0010
      System::Call 'kernel32::CloseHandle(p r0)'
      !insertmacro FailAdminUninstallDirWritable
    ${EndIf}
    StrCpy $UninstallRootHandle $0

    Push $UninstallRootHandle
    Push "${MAINBINARYNAME}.exe"
    Push "0"
    Push "0"
    Call un.DeleteRelativeInRoot
    Pop $R0
    ${If} $R0 != "1"
      StrCpy $UninstallCleanupFailed 1
    ${EndIf}

    Push $UninstallRootHandle
    Push ".update-completed"
    Push "0"
    Push "0"
    Call un.DeleteRelativeInRoot
    Pop $R0
    ${If} $R0 != "1"
      StrCpy $UninstallCleanupFailed 1
    ${EndIf}

    {{#each resources}}
      Push $UninstallRootHandle
      Push "{{this.[1]}}"
      Push "0"
      Push "0"
      Call un.DeleteRelativeInRoot
      Pop $R0
      ${If} $R0 != "1"
        StrCpy $UninstallCleanupFailed 1
      ${EndIf}
    {{/each}}

    {{#each binaries}}
      Push $UninstallRootHandle
      Push "{{this}}"
      Push "0"
      Push "0"
      Call un.DeleteRelativeInRoot
      Pop $R0
      ${If} $R0 != "1"
        StrCpy $UninstallCleanupFailed 1
      ${EndIf}
    {{/each}}

    ; What earlier releases placed in the engine folder and this one does not ship (an
    ; update leaves it), through the same pinned handle, before the folders below.
    !ifmacrodef LOCALSR_PREVIOUS_ENGINE_ENTRIES
      Call un.RemovePreviousEngineEntries
    !endif

    {{#each resources_ancestors}}
      StrCpy $R1 "{{this}}"
      ${If} $R1 != ""
        Push $UninstallRootHandle
        Push $R1
        Push "1"
        Push "0"
        Call un.DeleteRelativeInRoot
        Pop $R0
        ${If} $R0 != "1"
          StrCpy $UninstallCleanupFailed 1
        ${EndIf}
      ${EndIf}
    {{/each}}

    ; Verify engine, binary, resource, and directory cleanup succeeded BEFORE removing
    ; uninstall.exe so a failed uninstall keeps its retry entry point intact.
    ${If} $UninstallCleanupFailed = 1
      StrCpy $0 $UninstallRootHandle
      System::Call 'kernel32::CloseHandle(p r0)'
      StrCpy $UninstallRootHandle 0
      DetailPrint "$(uninstallFilesIncomplete)"
      SetErrorLevel 2
      ${IfNot} ${Silent}
        MessageBox MB_OK|MB_ICONSTOP "$(uninstallFilesIncomplete)" /SD IDOK
      ${EndIf}
      Abort
    ${EndIf}

    ; Only tolerate an in-use lock on the registered uninstaller when THIS process is
    ; running in place from it (via `_?=`). When running from `%TEMP%`, any sharing
    ; violation must fail closed before registry removal.
    Push "$EXEPATH"
    Call un.NormalizePath
    Pop $R1
    Push "$INSTDIR\uninstall.exe"
    Call un.NormalizePath
    Pop $R2
    StrCpy $R3 "0"
    StrCmp $R1 $R2 0 +2
      StrCpy $R3 "1"

    Push $UninstallRootHandle
    Push "uninstall.exe"
    Push "0"
    Push $R3
    Call un.DeleteRelativeInRoot
    Pop $R0
    ${If} $R0 != "1"
      StrCpy $UninstallCleanupFailed 1
    ${EndIf}

    ; If an earlier interrupted uninstall updated UninstallString to a surviving renamed
    ; `.uninstall-old-*.exe` sibling inside $INSTDIR, clean that up on retry too.
    StrCpy $R8 ""
    ReadRegStr $R4 SHCTX "${UNINSTKEY}" "UninstallString"
    ${If} $R4 != ""
      StrCpy $R5 $R4 1
      ${If} $R5 == '"'
        StrCpy $R4 $R4 "" 1
        StrLen $R6 $R4
        IntOp $R6 $R6 - 1
        ${If} $R6 > 0
          StrCpy $R5 $R4 1 $R6
          ${If} $R5 == '"'
            StrCpy $R4 $R4 $R6
          ${EndIf}
        ${EndIf}
      ${EndIf}
      Push $R4
      Call un.NormalizePath
      Pop $R4
      Push "$INSTDIR"
      Call un.NormalizePath
      Pop $R5
      StrCpy $R6 $R5 1 -1
      ${If} $R6 != "\"
        StrCpy $R5 "$R5\"
      ${EndIf}
      StrCpy $R6 "$R5.uninstall-old-"
      StrLen $R7 $R6
      StrCpy $R9 $R4 $R7
      ${If} $R9 == $R6
        StrLen $R6 $R5
        StrCpy $R7 $R4 "" $R6
        ${If} $R7 != ""
          StrCpy $R3 "0"
          ${If} $R1 == $R4
            StrCpy $R3 "1"
          ${EndIf}
          Push $UninstallRootHandle
          Push $R7
          Push "0"
          Push $R3
          Call un.DeleteRelativeInRoot
          Pop $R0
          ${If} $R0 != "1"
            StrCpy $UninstallCleanupFailed 1
          ${ElseIf} $UninstallSelfLocked = 1
          ${AndIf} $R3 == "1"
            StrCpy $R8 "$INSTDIR\$R7"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}

    StrCpy $0 $UninstallRootHandle
    System::Call 'kernel32::CloseHandle(p r0)'
    StrCpy $UninstallRootHandle 0

    ${If} $UninstallCleanupFailed = 1
      DetailPrint "$(uninstallFilesIncomplete)"
      SetErrorLevel 2
      ${IfNot} ${Silent}
        MessageBox MB_OK|MB_ICONSTOP "$(uninstallFilesIncomplete)" /SD IDOK
      ${EndIf}
      Abort
    ${EndIf}

    RMDir "$INSTDIR"
    ${If} $UninstallSelfLocked = 1
      ; Running in place (`_?=`). A retry running from an older `.uninstall-old-*.exe` (left
      ; by an earlier version) queues that uniquely named image for deletion at restart.
      ${If} $R8 != ""
        StrCpy $3 $R8
        System::Call 'kernel32::MoveFileExW(w r3, p 0, i 4) i .r4'
        ${If} $4 <> 0
          System::Call 'kernel32::MoveFileExW(w "$INSTDIR", p 0, i 4) i .r5'
          ${IfNot} ${Silent}
            SetRebootFlag true
          ${EndIf}
        ${Else}
          DetailPrint "$(uninstallFilesIncomplete)"
          SetErrorLevel 2
          ${IfNot} ${Silent}
            MessageBox MB_OK|MB_ICONSTOP "$(uninstallFilesIncomplete)" /SD IDOK
          ${EndIf}
          Abort
        ${EndIf}
      ${Else}
        ; NSIS keeps its own running image open without FILE_SHARE_DELETE, so an uninstaller
        ; running in place (`_?=`) can neither delete nor rename itself. A caller that ran it
        ; in place (the installer's update and reinstall path, a script) deletes uninstall.exe
        ; and the folder once it has exited. For the /ELEVATED worker that Settings starts,
        ; un.onUninstSuccess launches a short-lived post-exit cleanup helper that waits for
        ; this worker PID to exit and deletes uninstall.exe and the empty folder without
        ; queueing anything in PendingFileRenameOperations (which would delete a reinstall's
        ; new uninstall.exe).
        ${If} $ElevatedRelaunch = 1
        ${AndIf} $UpdateMode <> 1
          StrCpy $UninstallLaunchPostExitCleanup 1
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${Else}
    ; Remove auxiliary files, resources, binaries, and directories BEFORE removing the host
    ; binary so that if any file is locked and uninstall aborts, retrying still has the host
    ; binary available to run per-user `--uninstall-cleanup`.
    Delete "$INSTDIR\.update-completed"
    ${If} ${FileExists} "$INSTDIR\.update-completed"
      StrCpy $UninstallCleanupFailed 1
    ${EndIf}

    ; Delete resources
    {{#each resources}}
      Delete "$INSTDIR\\{{this.[1]}}"
      ${If} ${FileExists} "$INSTDIR\\{{this.[1]}}"
        StrCpy $UninstallCleanupFailed 1
      ${EndIf}
    {{/each}}

    ; Delete external binaries
    {{#each binaries}}
      Delete "$INSTDIR\\{{this}}"
      ${If} ${FileExists} "$INSTDIR\\{{this}}"
        StrCpy $UninstallCleanupFailed 1
      ${EndIf}
    {{/each}}

    ; What earlier releases placed in the engine folder and this one does not ship (an
    ; update leaves it). Each entry goes relative to a pinned handle of $INSTDIR, never
    ; through a junction or symbolic link; if $INSTDIR is not a plain folder, they stay.
    !ifmacrodef LOCALSR_PREVIOUS_ENGINE_ENTRIES
      StrCpy $1 $INSTDIR
      System::Call 'kernel32::CreateFileW(w r1, i 0x00100081, i 3, p 0, i 3, i 0x02200000, p 0) p .r0'
      ${If} $0 <> -1
      ${AndIf} $0 <> 0
        System::Call '*(i 0, i 0) p .r1'
        System::Call 'kernel32::GetFileInformationByHandleEx(p r0, i 9, p r1, i 8) i .r2'
        StrCpy $3 0
        ${If} $2 <> 0
          System::Call '*$1(i .r3)'
        ${EndIf}
        System::Free $1
        IntOp $3 $3 & 0x0410
        ${If} $2 <> 0
        ${AndIf} $3 = 0x0010
          StrCpy $UninstallRootHandle $0
          Call un.RemovePreviousEngineEntries
          StrCpy $UninstallRootHandle 0
        ${Else}
          DetailPrint "Kept what earlier versions left in $INSTDIR\engine: $INSTDIR is not a plain folder."
        ${EndIf}
        System::Call 'kernel32::CloseHandle(p r0)'
      ${EndIf}
    !endif

    ; A folder that still holds files no installer placed (the user's) stays, as in the
    ; "Everyone" branch above; only an empty folder that cannot be removed fails.
    {{#each resources_ancestors}}
      RMDir "$INSTDIR\\{{this}}"
      ${DirState} "$INSTDIR\\{{this}}" $R0
      ${If} $R0 = 0
        StrCpy $UninstallCleanupFailed 1
      ${EndIf}
    {{/each}}

    ${If} $UninstallCleanupFailed = 1
      DetailPrint "$(uninstallFilesIncomplete)"
      SetErrorLevel 2
      ${IfNot} ${Silent}
        MessageBox MB_OK|MB_ICONSTOP "$(uninstallFilesIncomplete)" /SD IDOK
      ${EndIf}
      Abort
    ${EndIf}

    Delete "$INSTDIR\${MAINBINARYNAME}.exe"
    ${If} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
      DetailPrint "$(uninstallFilesIncomplete)"
      SetErrorLevel 2
      ${IfNot} ${Silent}
        MessageBox MB_OK|MB_ICONSTOP "$(uninstallFilesIncomplete)" /SD IDOK
      ${EndIf}
      Abort
    ${EndIf}

    ; Delete uninstaller last, after all payload files are gone.
    Delete "$INSTDIR\uninstall.exe"
    RMDir "$INSTDIR"
  ${EndIf}

  ; Delete app associations and clean up any legacy alternate-type keys
  ; (relies on pre-RMDir `$AssocLongInstDir` / `$AssocShortInstDir` captured before file removal)
  Call ${LOCALSR_UN_PREFIX}LocalSRAcquireAssocMutex
  ; BEGIN LOCALSR_UNINSTALL_FILE_ASSOC
  StrCpy $AssocAnyCleanupError "0"
  StrCpy $AssocTxRecoveryError "0"
  Call ${LOCALSR_UN_PREFIX}LocalSRAcquireAssocMutex
  ${If} $AssocMutexFailed != "0"
    StrCpy $AssocAnyCleanupError "1"
    ${If} $INSTDIR != ""
      Push $R9
      ClearErrors
      WriteRegStr SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir" "$INSTDIR"
      ReadRegStr $R9 SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
      ${If} $R9 == ""
        WriteRegStr SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir" "$INSTDIR"
      ${EndIf}
      ClearErrors
      Pop $R9
    ${EndIf}
  ${Else}
    !insertmacro LOCALSR_UN_LOAD_PREV_INSTDIR
    ${If} $AssocLongInstDir == ""
      !insertmacro LOCALSR_UN_CAPTURE_INSTDIR_ALIASES
    ${Else}
      Push "$AssocPrevInstDir"
      Call ${LOCALSR_UN_PREFIX}LocalSRResolveDirAliases
      StrCpy $AssocPrevInstDir $AssocResolvedRawDir
      StrCpy $AssocPrevLongInstDir $AssocResolvedLongDir
      StrCpy $AssocPrevShortInstDir $AssocResolvedShortDir
      StrCpy $AssocPrevShortExeName $AssocResolvedShortExe
      Push "$AssocLegacyInstDir"
      Call ${LOCALSR_UN_PREFIX}LocalSRResolveDirAliases
      StrCpy $AssocLegacyInstDir $AssocResolvedRawDir
      StrCpy $AssocLegacyLongInstDir $AssocResolvedLongDir
      StrCpy $AssocLegacyShortInstDir $AssocResolvedShortDir
      StrCpy $AssocLegacyShortExeName $AssocResolvedShortExe
    ${EndIf}
    ; Upfront 2PC recovery before uninstalling live entries: if an earlier install belonging to
    ; this installation crashed before committing (`__localsr_tx_committed != "1"`), roll back
    ; any uncommitted `.__localsr_bak` trees + `__ext_wal` first so a pre-commit foreign backup
    ; is restored instead of deleted, and skip destructive 2PC cleanup if recovery fails.
    StrCpy $AssocRegisterError "0"
    StrCpy $AssocOpenWithFailed "0"
    StrCpy $AssocDefaultCommitBakError "0"
    !insertmacro LOCALSR_READ_REG_SZ "${LOCALSR_UN_PREFIX}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_tx_committed"
    ${If} $AssocReadState == "2"
      StrCpy $AssocTxRecoveryError "1"
      StrCpy $AssocAnyCleanupError "1"
    ${ElseIf} $AssocReadState == "1"
    ${AndIf} $AssocReadVal == "1"
      !insertmacro LOCALSR_READ_REG_SZ "${LOCALSR_UN_PREFIX}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd"
      ${If} $AssocReadState == "2"
        StrCpy $AssocTxRecoveryError "1"
        StrCpy $AssocAnyCleanupError "1"
      ${Else}
        StrCpy $AssocCommandOwned "1"
        ${If} $AssocReadState == "1"
        ${AndIf} $AssocReadVal != ""
          Push "$AssocReadVal"
          Call ${LOCALSR_UN_PREFIX}LocalSRCheckCommandOwned
        ${Else}
          Push "Applications\${MAINBINARYNAME}.exe"
          Call ${LOCALSR_UN_PREFIX}LocalSRIsClassForeign
          ${If} $AssocClassForeign == "2"
            StrCpy $AssocTxRecoveryError "1"
            StrCpy $AssocAnyCleanupError "1"
            StrCpy $AssocCommandOwned "0"
          ${ElseIf} $AssocClassForeign == "1"
            StrCpy $AssocCommandOwned "0"
          ${EndIf}
        ${EndIf}
        ${If} $AssocCommandOwned == "1"
          !insertmacro LOCALSR_UN_PRESERVE_FOREIGN_BAK "Applications\${MAINBINARYNAME}.exe" "" ""
          {{#each file_associations as |association| ~}}
            !if "{{association.rank}}" == "Alternate"
            !else if "{{association.rank}}" == "None"
            !else if "{{association.rank}}" == "Default"
              {{#each association.ext as |ext| ~}}
                ${If} $AssocRegisterError == "0"
                  !insertmacro LOCALSR_UN_PRESERVE_FOREIGN_BAK "{{or association.name ext}}" "{{or association.name ext}}" "{{ext}}"
                ${EndIf}
              {{/each}}
            !else if "{{association.rank}}" == "Owner"
              {{#each association.ext as |ext| ~}}
                ${If} $AssocRegisterError == "0"
                  !insertmacro LOCALSR_UN_PRESERVE_FOREIGN_BAK "{{or association.name ext}}" "{{or association.name ext}}" "{{ext}}"
                ${EndIf}
              {{/each}}
            !else
              !error "Unhandled file association rank: {{association.rank}}"
            !endif
          {{/each}}
          ${If} $AssocRegisterError != "0"
            StrCpy $AssocTxRecoveryError "1"
            StrCpy $AssocAnyCleanupError "1"
          ${Else}
            {{#each file_associations as |association| ~}}
              !if "{{association.rank}}" == "Alternate"
              !else if "{{association.rank}}" == "None"
              !else if "{{association.rank}}" == "Default"
                {{#each association.ext as |ext| ~}}
                  !insertmacro LOCALSR_UN_COMMIT_DEFAULT_BAK "{{or association.name ext}}"
                {{/each}}
              !else if "{{association.rank}}" == "Owner"
                {{#each association.ext as |ext| ~}}
                  !insertmacro LOCALSR_UN_COMMIT_DEFAULT_BAK "{{or association.name ext}}"
                {{/each}}
              !else
                !error "Unhandled file association rank: {{association.rank}}"
              !endif
            {{/each}}
            ${If} $AssocDefaultCommitBakError != "0"
              StrCpy $AssocTxRecoveryError "1"
              StrCpy $AssocAnyCleanupError "1"
            ${Else}
              Call ${LOCALSR_UN_PREFIX}LocalSRDisposeCommittedOpenWithBak
              ${If} $AssocRegisterError != "0"
              ${OrIf} $AssocOpenWithFailed != "0"
                StrCpy $AssocTxRecoveryError "1"
                StrCpy $AssocAnyCleanupError "1"
              ${EndIf}
            ${EndIf}
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${Else}
      {{#each file_associations as |association| ~}}
        !if "{{association.rank}}" == "Alternate"
        !else if "{{association.rank}}" == "None"
        !else if "{{association.rank}}" == "Default"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_READ_REG_SZ "${LOCALSR_UN_PREFIX}" "${LOCALSR_CLASSES_ROOT}\\{{or association.name ext}}.__localsr_bak" "__localsr_bak_target_cmd"
            ${If} $AssocReadState == "2"
              StrCpy $AssocTxRecoveryError "1"
              StrCpy $AssocAnyCleanupError "1"
            ${ElseIf} $AssocReadState == "1"
            ${AndIf} $AssocReadVal != ""
              Push "$AssocReadVal"
              Call ${LOCALSR_UN_PREFIX}LocalSRCheckCommandOwned
              ${If} $AssocCommandOwned == "1"
                !insertmacro LOCALSR_UN_RECOVER_UNCOMMITTED_DEFAULT "{{ext}}" "{{or association.name ext}}"
              ${EndIf}
            ${Else}
              Push "{{or association.name ext}}"
              Call ${LOCALSR_UN_PREFIX}LocalSRIsClassForeign
              ${If} $AssocClassForeign == "0"
                !insertmacro LOCALSR_UN_RECOVER_UNCOMMITTED_DEFAULT "{{ext}}" "{{or association.name ext}}"
              ${ElseIf} $AssocClassForeign == "2"
                StrCpy $AssocTxRecoveryError "1"
                StrCpy $AssocAnyCleanupError "1"
              ${EndIf}
            ${EndIf}
          {{/each}}
        !else if "{{association.rank}}" == "Owner"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_READ_REG_SZ "${LOCALSR_UN_PREFIX}" "${LOCALSR_CLASSES_ROOT}\\{{or association.name ext}}.__localsr_bak" "__localsr_bak_target_cmd"
            ${If} $AssocReadState == "2"
              StrCpy $AssocTxRecoveryError "1"
              StrCpy $AssocAnyCleanupError "1"
            ${ElseIf} $AssocReadState == "1"
            ${AndIf} $AssocReadVal != ""
              Push "$AssocReadVal"
              Call ${LOCALSR_UN_PREFIX}LocalSRCheckCommandOwned
              ${If} $AssocCommandOwned == "1"
                !insertmacro LOCALSR_UN_RECOVER_UNCOMMITTED_DEFAULT "{{ext}}" "{{or association.name ext}}"
              ${EndIf}
            ${Else}
              Push "{{or association.name ext}}"
              Call ${LOCALSR_UN_PREFIX}LocalSRIsClassForeign
              ${If} $AssocClassForeign == "0"
                !insertmacro LOCALSR_UN_RECOVER_UNCOMMITTED_DEFAULT "{{ext}}" "{{or association.name ext}}"
              ${ElseIf} $AssocClassForeign == "2"
                StrCpy $AssocTxRecoveryError "1"
                StrCpy $AssocAnyCleanupError "1"
              ${EndIf}
            ${EndIf}
          {{/each}}
        !else
          !error "Unhandled file association rank: {{association.rank}}"
        !endif
      {{/each}}
      !insertmacro LOCALSR_READ_REG_SZ "${LOCALSR_UN_PREFIX}" "${LOCALSR_CLASSES_ROOT}\Applications\${MAINBINARYNAME}.exe.__localsr_bak" "__localsr_bak_target_cmd"
      ${If} $AssocReadState == "2"
        StrCpy $AssocTxRecoveryError "1"
        StrCpy $AssocAnyCleanupError "1"
      ${ElseIf} $AssocReadState == "1"
      ${AndIf} $AssocReadVal != ""
        Push "$AssocReadVal"
        Call ${LOCALSR_UN_PREFIX}LocalSRCheckCommandOwned
        ${If} $AssocCommandOwned == "1"
          Call ${LOCALSR_UN_PREFIX}LocalSRRecoverUncommittedOpenWith
        ${EndIf}
      ${Else}
        Push "Applications\${MAINBINARYNAME}.exe"
        Call ${LOCALSR_UN_PREFIX}LocalSRIsClassForeign
        ${If} $AssocClassForeign == "0"
          Call ${LOCALSR_UN_PREFIX}LocalSRRecoverUncommittedOpenWith
        ${ElseIf} $AssocClassForeign == "2"
          StrCpy $AssocTxRecoveryError "1"
          StrCpy $AssocAnyCleanupError "1"
        ${EndIf}
      ${EndIf}
      ${If} $AssocRegisterError != "0"
      ${OrIf} $AssocOpenWithFailed != "0"
        StrCpy $AssocTxRecoveryError "1"
        StrCpy $AssocAnyCleanupError "1"
      ${EndIf}
    ${EndIf}
    ${If} $AssocTxRecoveryError == "0"
      !insertmacro LOCALSR_UN_UNREGISTER_OPENWITH_APP
    ${EndIf}
    {{#each file_associations as |association| ~}}
      !if "{{association.rank}}" == "Default"
        ${If} $AssocTxRecoveryError == "0"
          StrCpy $AssocCleanupError "0"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_UN_CLEAN_LEGACY_EXT "{{ext}}" "{{or association.name ext}}"
          {{/each}}
          {{#if association.name}}
            !insertmacro LOCALSR_UN_DELETE_LEGACY_CLASS "{{association.name}}"
          {{else}}
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_UN_DELETE_LEGACY_CLASS "{{ext}}"
            {{/each}}
          {{/if}}
        ${EndIf}
      !else if "{{association.rank}}" == "Owner"
        ${If} $AssocTxRecoveryError == "0"
          StrCpy $AssocCleanupError "0"
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_UN_CLEAN_LEGACY_EXT "{{ext}}" "{{or association.name ext}}"
          {{/each}}
          {{#if association.name}}
            !insertmacro LOCALSR_UN_DELETE_LEGACY_CLASS "{{association.name}}"
          {{else}}
            {{#each association.ext as |ext| ~}}
              !insertmacro LOCALSR_UN_DELETE_LEGACY_CLASS "{{ext}}"
            {{/each}}
          {{/if}}
        ${EndIf}
      !else
        StrCpy $AssocCleanupError "0"
        {{#each association.ext as |ext| ~}}
          !insertmacro LOCALSR_UN_CLEAN_LEGACY_EXT "{{ext}}" "{{or association.name ext}}"
        {{/each}}
        {{#if association.name}}
          !insertmacro LOCALSR_UN_DELETE_LEGACY_CLASS "{{association.name}}"
        {{else}}
          {{#each association.ext as |ext| ~}}
            !insertmacro LOCALSR_UN_DELETE_LEGACY_CLASS "{{ext}}"
          {{/each}}
        {{/if}}
      !endif
    {{/each}}
    ${If} $AssocAnyCleanupError == "0"
      Push $R9
      ClearErrors
      ReadRegStr $R9 SHCTX "${MANUPRODUCTKEY}" ""
      ${If} $R9 == ""
        DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir"
        DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
      ${Else}
        Push "$R9"
        Call ${LOCALSR_UN_PREFIX}LocalSRResolveDirAliases
        ${If} $AssocResolvedRawDir == "$INSTDIR"
        ${OrIf} $AssocResolvedLongDir == "$INSTDIR"
        ${OrIf} $AssocResolvedShortDir == "$INSTDIR"
          DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir"
          DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
        ${ElseIf} $AssocLongInstDir != ""
        ${AndIf} $AssocResolvedLongDir == "$AssocLongInstDir"
          DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir"
          DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
        ${ElseIf} $AssocShortInstDir != ""
        ${AndIf} $AssocResolvedShortDir == "$AssocShortInstDir"
          DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir"
          DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
        ${EndIf}
      ${EndIf}
      ClearErrors
      Pop $R9
    ${ElseIf} $INSTDIR != ""
      Push $R9
      ClearErrors
      WriteRegStr SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir" "$INSTDIR"
      ReadRegStr $R9 SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
      ${If} $R9 == ""
        WriteRegStr SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir" "$INSTDIR"
      ${EndIf}
      ClearErrors
      Pop $R9
    ${EndIf}
    StrCpy $AssocLongInstDir ""
    StrCpy $AssocShortInstDir ""
    StrCpy $AssocPrevInstDir ""
    StrCpy $AssocLegacyInstDir ""
    Call ${LOCALSR_UN_PREFIX}LocalSRReleaseAssocMutex
  ${EndIf}
  !insertmacro LOCALSR_NOTIFY_ASSOC_CHANGED
  ; END LOCALSR_UNINSTALL_FILE_ASSOC
  StrCpy $AssocUninstOwnsRegistry "1"
  ClearErrors
  ReadRegStr $R7 SHCTX "${MANUPRODUCTKEY}" ""
  ${If} $R7 != ""
    Push "$R7"
    Call ${LOCALSR_UN_PREFIX}LocalSRResolveDirAliases
    ${If} $AssocResolvedRawDir != "$INSTDIR"
    ${AndIf} $AssocResolvedLongDir != "$INSTDIR"
    ${AndIf} $AssocResolvedShortDir != "$INSTDIR"
      ${If} $AssocUninstSavedLongDir == ""
      ${OrIf} $AssocResolvedLongDir != "$AssocUninstSavedLongDir"
        ${If} $AssocUninstSavedShortDir == ""
        ${OrIf} $AssocResolvedShortDir != "$AssocUninstSavedShortDir"
          StrCpy $AssocUninstOwnsRegistry "0"
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $AssocAnyCleanupError != "0"
    DetailPrint "Note: Some file-association registry entries could not be cleaned up and were preserved."
  ${EndIf}

  ; Delete deep links
  {{#each deep_link_protocols as |protocol| ~}}
    ReadRegStr $R7 SHCTX "Software\Classes\\{{protocol}}\shell\open\command" ""
    ${If} $R7 == "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
      DeleteRegKey SHCTX "Software\Classes\\{{protocol}}"
    ${EndIf}
  {{/each}}

  ; Remove shortcuts if not updating; per-user shell calls (Jump List / taskbar unpin)
  ; run only for a non-elevated CurrentUser uninstall so AllUsers / UAC never edits admin state.
  ${If} $UpdateMode <> 1
  ${AndIf} $AssocUninstOwnsRegistry == "1"
    ${If} $InstallMode == "CurrentUser"
    ${AndIf} $UninstallerElevated <> 1
      !insertmacro DeleteAppUserModelId
    ${EndIf}

    ; Remove start menu shortcut
    !insertmacro MUI_STARTMENU_GETFOLDER Application $AppStartMenuFolder
    !insertmacro IsShortcutTarget "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Pop $0
    ${If} $0 = 1
      ${If} $InstallMode == "CurrentUser"
      ${AndIf} $UninstallerElevated <> 1
        !insertmacro UnpinShortcut "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk"
      ${EndIf}
      Delete "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk"
      RMDir "$SMPROGRAMS\$AppStartMenuFolder"
    ${EndIf}
    !insertmacro IsShortcutTarget "$SMPROGRAMS\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Pop $0
    ${If} $0 = 1
      ${If} $InstallMode == "CurrentUser"
      ${AndIf} $UninstallerElevated <> 1
        !insertmacro UnpinShortcut "$SMPROGRAMS\${PRODUCTNAME}.lnk"
      ${EndIf}
      Delete "$SMPROGRAMS\${PRODUCTNAME}.lnk"
    ${EndIf}

    ; Remove desktop shortcuts
    !insertmacro IsShortcutTarget "$DESKTOP\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Pop $0
    ${If} $0 = 1
      ${If} $InstallMode == "CurrentUser"
      ${AndIf} $UninstallerElevated <> 1
        !insertmacro UnpinShortcut "$DESKTOP\${PRODUCTNAME}.lnk"
      ${EndIf}
      Delete "$DESKTOP\${PRODUCTNAME}.lnk"
    ${EndIf}
  ${EndIf}

  ; Remove registry information for add/remove programs
  ${If} $AssocUninstOwnsRegistry == "1"
    !if "${INSTALLMODE}" == "both"
      DeleteRegKey SHCTX "${UNINSTKEY}"
    !else if "${INSTALLMODE}" == "perMachine"
      DeleteRegKey HKLM "${UNINSTKEY}"
    !else
      DeleteRegKey HKCU "${UNINSTKEY}"
    !endif
  ${EndIf}

  ; Removes the Autostart entry for ${PRODUCTNAME} from the HKCU Run key if it exists
  ; (non-elevated CurrentUser uninstall only so elevated runs never edit admin HKCU).
  ${If} $UpdateMode <> 1
  ${AndIf} $AssocUninstOwnsRegistry == "1"
  ${AndIf} $InstallMode == "CurrentUser"
  ${AndIf} $UninstallerElevated <> 1
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "${PRODUCTNAME}"
  ${EndIf}

  ; Clear install location registry entries when removing app data (non-update).
  ; Per-user AppData deletion runs via the reparse-safe CurrentUser helper above, never
  ; via elevated NSIS RMDir /r.
  ${If} $DeleteAppDataCheckboxState = 1
  ${AndIf} $UpdateMode <> 1
  ${AndIf} $AssocUninstOwnsRegistry == "1"
    ; Clear the install location $INSTDIR from registry while retaining any surviving
    ; `LegacyAssocInstDir` recovery value if file-association cleanup encountered an error.
    ${If} $AssocAnyCleanupError == "0"
      DeleteRegKey SHCTX "${MANUPRODUCTKEY}"
    ${Else}
      DeleteRegValue SHCTX "${MANUPRODUCTKEY}" ""
      DeleteRegValue SHCTX "${MANUPRODUCTKEY}" "Installer Language"
      DeleteRegKey /ifempty SHCTX "${MANUPRODUCTKEY}"
    ${EndIf}
    DeleteRegKey /ifempty SHCTX "${MANUKEY}"

    ${If} $InstallMode == "CurrentUser"
    ${AndIf} $UninstallerElevated <> 1
      ; Clear the install language from registry
      DeleteRegValue HKCU "${MANUPRODUCTKEY}" "Installer Language"
      DeleteRegKey /ifempty HKCU "${MANUPRODUCTKEY}"
      DeleteRegKey /ifempty HKCU "${MANUKEY}"
    ${EndIf}
  ${EndIf}
  Call ${LOCALSR_UN_PREFIX}LocalSRReleaseAssocMutex

  !ifmacrodef NSIS_HOOK_POSTUNINSTALL
    !insertmacro NSIS_HOOK_POSTUNINSTALL
  !endif

  ; Auto close if passive mode or updating
  ${If} $PassiveMode = 1
  ${OrIf} $UpdateMode = 1
    SetAutoClose true
  ${EndIf}
SectionEnd

; Launch a detached, short-lived PowerShell helper that waits for this elevated uninstaller
; PID to exit, verifies that no reinstall has re-registered HKLM or recreated the main binary
; and that neither target is a reparse point, then deletes uninstall.exe and removes $INSTDIR
; if empty. Paths and PID travel through environment variables so no path text is ever
; interpolated into the command string. Never writes PendingFileRenameOperations.
Function un.LaunchPostExitSelfCleanup
  Push $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  Push $8
  Push $9
  System::Call 'kernel32::GetCurrentProcessId() i .r0'
  System::Call 'kernel32::SetEnvironmentVariableW(w "LOCALSR_UNINST_PID", w r0) i .r1'
  System::Call 'kernel32::SetEnvironmentVariableW(w "LOCALSR_UNINST_DIR", w "$INSTDIR") i .r2'
  System::Call 'kernel32::SetEnvironmentVariableW(w "LOCALSR_UNINST_MAIN", w "${MAINBINARYNAME}.exe") i .r3'
  System::Call 'kernel32::SetEnvironmentVariableW(w "LOCALSR_UNINST_KEY", w "${UNINSTKEY}") i .r4'
  ${If} $1 <> 0
  ${AndIf} $2 <> 0
  ${AndIf} $3 <> 0
  ${AndIf} $4 <> 0
    ${If} ${RunningX64}
    ${AndIf} ${FileExists} "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
      StrCpy $8 "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
    ${Else}
      StrCpy $8 "$SYSDIR\WindowsPowerShell\v1.0\powershell.exe"
    ${EndIf}
    ${If} ${FileExists} "$8"
      ; 32-bit STARTUPINFOW (68 bytes) and PROCESS_INFORMATION (16 bytes)
      System::Call '*(i 68, p 0, p 0, p 0, i 0, i 0, i 0, i 0, i 0, i 0, i 0, i 0, &i2 0, &i2 0, p 0, p 0, p 0, p 0) p .r5'
      System::Call '*(p 0, p 0, i 0, i 0) p .r6'
      StrCpy $7 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$$p=[int]$$env:LOCALSR_UNINST_PID;$$d=$$env:LOCALSR_UNINST_DIR;$$m=$$env:LOCALSR_UNINST_MAIN;$$k=$\'HKLM:\$\'+$$env:LOCALSR_UNINST_KEY;if(!$$d){exit};try{$$x=Get-Process -Id $$p -EA Stop;$$null=$$x.WaitForExit(15000)}catch{};$$e=Join-Path $$d $\'uninstall.exe$\';for($$i=0;$$i -lt 20;$$i++){if((Test-Path -LiteralPath $$k) -or (Test-Path -LiteralPath (Join-Path $$d $$m))){exit};if(!(Test-Path -LiteralPath $$e)){break};try{$$f=[IO.File]::GetAttributes($$e);if(($$f -band 1024) -ne 0){exit};[IO.File]::Delete($$e);break}catch{Start-Sleep -Milliseconds 150}};if((Test-Path -LiteralPath $$k) -or (Test-Path -LiteralPath (Join-Path $$d $$m))){exit};try{$$a=[IO.File]::GetAttributes($$d);if(($$a -band 1024) -eq 0){[IO.Directory]::Delete($$d,$$false)}}catch{}"'
      ; CREATE_NO_WINDOW = 0x08000000; working directory = $SYSDIR (never $INSTDIR or $TEMP)
      System::Call 'kernel32::CreateProcessW(w r8, w r7, p 0, p 0, i 0, i 0x08000000, p 0, w "$SYSDIR", p r5, p r6) i .r9'
      ${If} $9 <> 0
        System::Call '*$6(p .r8, p .r9)'
        ${If} $9 != 0
          System::Call 'kernel32::CloseHandle(p r9)'
        ${EndIf}
        ${If} $8 != 0
          System::Call 'kernel32::CloseHandle(p r8)'
        ${EndIf}
      ${EndIf}
      System::Free $6
      System::Free $5
    ${EndIf}
  ${EndIf}
  System::Call 'kernel32::SetEnvironmentVariableW(w "LOCALSR_UNINST_KEY", p 0)'
  System::Call 'kernel32::SetEnvironmentVariableW(w "LOCALSR_UNINST_MAIN", p 0)'
  System::Call 'kernel32::SetEnvironmentVariableW(w "LOCALSR_UNINST_DIR", p 0)'
  System::Call 'kernel32::SetEnvironmentVariableW(w "LOCALSR_UNINST_PID", p 0)'
  Pop $9
  Pop $8
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

Function un.onUninstSuccess
  ${If} $UninstallLaunchPostExitCleanup = 1
    Call un.LaunchPostExitSelfCleanup
  ${EndIf}
FunctionEnd

!if "${INSTALLMODE}" != "both"
Function RestorePreviousInstallLocation
  ReadRegStr $4 SHCTX "${MANUPRODUCTKEY}" ""
  StrCmp $4 "" +2 0
    StrCpy $INSTDIR $4
FunctionEnd
!endif

Function Skip
  Abort
FunctionEnd

Function SkipIfPassive
  ${IfThen} $PassiveMode = 1 ${|} Abort ${|}
FunctionEnd
Function SkipIfPassiveOrUpdate
  ${If} $PassiveMode = 1
  ${OrIf} $UpdateMode = 1
    Abort
  ${EndIf}
FunctionEnd
Function SkipIfPassiveOrElevated
  ${If} $PassiveMode = 1
  ${OrIf} $ElevatedRelaunch = 1
    Abort
  ${EndIf}
FunctionEnd
Function un.SkipIfPassive
  ${IfThen} $PassiveMode = 1 ${|} Abort ${|}
FunctionEnd

Function CreateOrUpdateStartMenuShortcut
  StrCpy $R0 0

  !insertmacro IsShortcutTarget "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk" "$INSTDIR\$OldMainBinaryName"
  Pop $0
  ${If} $0 = 1
    !insertmacro SetShortcutTarget "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    StrCpy $R0 1
  ${EndIf}

  !insertmacro IsShortcutTarget "$SMPROGRAMS\${PRODUCTNAME}.lnk" "$INSTDIR\$OldMainBinaryName"
  Pop $0
  ${If} $0 = 1
    !insertmacro SetShortcutTarget "$SMPROGRAMS\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    StrCpy $R0 1
  ${EndIf}

  ${If} $R0 = 1
    Return
  ${EndIf}

  ${If} $WixMode = 0
    ${If} $UpdateMode = 1
    ${OrIf} $NoShortcutMode = 1
      Return
    ${EndIf}
  ${EndIf}

  !if "${STARTMENUFOLDER}" != ""
    CreateDirectory "$SMPROGRAMS\$AppStartMenuFolder"
    CreateShortcut "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    !insertmacro SetLnkAppUserModelId "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk"
  !else
    CreateShortcut "$SMPROGRAMS\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    !insertmacro SetLnkAppUserModelId "$SMPROGRAMS\${PRODUCTNAME}.lnk"
  !endif
FunctionEnd

Function CreateOrUpdateDesktopShortcut
  !insertmacro IsShortcutTarget "$DESKTOP\${PRODUCTNAME}.lnk" "$INSTDIR\$OldMainBinaryName"
  Pop $0
  ${If} $0 = 1
    !insertmacro SetShortcutTarget "$DESKTOP\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Return
  ${EndIf}

  ${If} $WixMode = 0
    ${If} $UpdateMode = 1
    ${OrIf} $NoShortcutMode = 1
      Return
    ${EndIf}
  ${EndIf}

  CreateShortcut "$DESKTOP\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
  !insertmacro SetLnkAppUserModelId "$DESKTOP\${PRODUCTNAME}.lnk"
FunctionEnd
