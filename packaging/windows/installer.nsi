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
Var AssocAnyCleanupError
Var AssocUninstOwnsRegistry
Var AssocUninstallDone
Var ReinstallRadio1Hwnd
Var ReinstallRadio2Hwnd
Var ReinstallSemverCmp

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
  StrCpy $LegacyAssocUninstaller "0"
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

Function DetectLegacyPre084Install
  Push $4
  Push $R0
  Push $R1
  Push $R7
  Push $R8
  Push $R9
  StrCpy $LegacyAssocUninstaller "0"
  ReadRegStr $R7 SHCTX "${UNINSTKEY}" "DisplayVersion"
  ${If} $R7 == ""
    StrCpy $LegacyAssocUninstaller "1"
  ${Else}
    nsis_tauri_utils::SemverCompare "0.8.4-beta" $R7
    Pop $R8
    ${If} $R8 = 1
      StrCpy $LegacyAssocUninstaller "1"
    ${EndIf}
  ${EndIf}
  ReadRegStr $4 SHCTX "${MANUPRODUCTKEY}" ""
  ${If} $InstallMode == "AllUsers"
  ${OrIf} $InstallerElevated <> 0
    Push $4
    Call ResolveRegisteredHklmUninstaller
    Pop $R0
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
  ${If} $R0 != ""
  ${AndIf} ${FileExists} "$R0"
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
      done_uninst_pe_ver:
    ${EndIf}
    ClearErrors
  ${EndIf}
  Pop $R9
  Pop $R8
  Pop $R7
  Pop $R1
  Pop $R0
  Pop $4
FunctionEnd

Function PageReinstall
  StrCpy $LegacyAssocUninstaller "0"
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

  ; Pre-0.8.4 uninstallers run unconditional APP_UNASSOCIATE without an /UPDATE guard.
  ; Upgrade them in place (locking $INSTDIR to the registered folder even if /D= was supplied)
  ; so third-party media handlers are never touched and Section Install replaces uninstall.exe.
  Call DetectLegacyPre084Install
  ${If} $LegacyAssocUninstaller == "1"
    ReadRegStr $4 SHCTX "${MANUPRODUCTKEY}" ""
    ${If} $4 != ""
      StrCpy $INSTDIR $4
      StrCpy $CustomInstallDir $4
    ${EndIf}
    Abort
  ${EndIf}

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
      ${Else}
        ReadRegStr $R1 SHCTX "${UNINSTKEY}" "UninstallString"
      ${EndIf}
      ${IfThen} $UpdateMode = 1 ${|} StrCpy $R1 "$R1 /UPDATE" ${|} ; append /UPDATE
      ${IfThen} $PassiveMode = 1 ${|} StrCpy $R1 "$R1 /P" ${|} ; append /P
      !if "${INSTALLMODE}" == "both"
        StrCpy $R1 "$R1 /$InstallMode"
      !endif
      StrCpy $R1 "$R1 _?=$4" ; append uninstall directory
      ExecWait '$R1' $0
    ${EndIf}

    BringToFront

    ${IfThen} ${Errors} ${|} StrCpy $0 2 ${|} ; ExecWait failed, set fake exit code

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
      MessageBox MB_ICONEXCLAMATION "$(unableToUninstall)"
      Abort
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

  ; In silent mode PageReinstall is skipped, so lock pre-0.8.4 upgrades to the registered
  ; install folder in place even when /D= was passed, preventing an orphaned legacy uninstall.exe.
  ${If} ${Silent}
  ${AndIf} $UpdateMode <> 1
    Call FindWixInstall
    ${If} $R6 == ""
      ReadRegStr $R0 SHCTX "${UNINSTKEY}" ""
      ReadRegStr $R1 SHCTX "${UNINSTKEY}" "UninstallString"
      ${If} "$R0$R1" != ""
        Call DetectLegacyPre084Install
        ${If} $LegacyAssocUninstaller == "1"
          ReadRegStr $4 SHCTX "${MANUPRODUCTKEY}" ""
          ${If} $4 != ""
            StrCpy $INSTDIR $4
            StrCpy $CustomInstallDir $4
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}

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

  ; Register deep links
  {{#each deep_link_protocols as |protocol| ~}}
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}" "URL Protocol" ""
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}" "" "URL:${BUNDLEID} protocol"
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}\DefaultIcon" "" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\",0"
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}\shell\open\command" "" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
  {{/each}}

  ; Record prior registered install directories before updating MANUPRODUCTKEY so relocated
  ; upgrades recognize and clean legacy file associations from earlier folders.
  ClearErrors
  ReadRegStr $R8 SHCTX "${MANUPRODUCTKEY}" ""
  ${If} $R8 == ""
    ClearErrors
    ReadRegStr $R8 SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir"
  ${EndIf}
  ClearErrors
  ReadRegStr $R9 SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir"
  ClearErrors
  ${If} $R8 != ""
  ${AndIf} $R8 != "$INSTDIR"
    WriteRegStr SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir" "$R8"
    ${If} $R9 == ""
      WriteRegStr SHCTX "${MANUPRODUCTKEY}" "LegacyAssocInstDir" "$R8"
    ${EndIf}
  ${EndIf}

  ; Create uninstaller and required registry entries, failing closed on any write error.
  ClearErrors
  WriteUninstaller "$INSTDIR\uninstall.exe"
  WriteRegStr SHCTX "${MANUPRODUCTKEY}" "" $INSTDIR
  !if "${INSTALLMODE}" == "both"
    WriteRegStr SHCTX "${UNINSTKEY}" $InstallMode 1
  !endif
  ${If} ${Errors}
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

  ; BEGIN LOCALSR_INSTALL_FILE_ASSOC
  StrCpy $R0 "user"
  !if "${INSTALLMODE}" == "perMachine"
    StrCpy $R0 "machine"
  !else
    ${If} $InstallMode == "AllUsers"
      StrCpy $R0 "machine"
    ${EndIf}
  !endif
  nsExec::ExecToStack '"$INSTDIR\${MAINBINARYNAME}.exe" --windows-file-associations install --scope $R0'
  Pop $0
  Pop $1
  ${If} $0 == "0"
    ; File associations updated cleanly.
  ${ElseIf} $0 == "3"
    DetailPrint "Note: Some legacy file-association registry entries could not be cleaned up and were preserved."
  ${Else}
    DetailPrint "Note: File associations could not be updated (code $0)."
  ${EndIf}
  ; END LOCALSR_INSTALL_FILE_ASSOC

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
  StrCpy $AssocAnyCleanupError "0"
  StrCpy $AssocUninstallDone "0"
  StrCpy $AssocUninstOwnsRegistry "1"

  ClearErrors
  ReadRegStr $R7 SHCTX "${MANUPRODUCTKEY}" ""
  ClearErrors
  ${If} $R7 != ""
    Push "$R7"
    Call un.NormalizePath
    Pop $R8
    Push "$INSTDIR"
    Call un.NormalizePath
    Pop $R9
    ${If} $R8 != $R9
      Push "$INSTDIR"
      Push "$R7"
      Call un.DirsHaveSameIdentity
      Pop $R0
      ${If} $R0 != "1"
        StrCpy $AssocUninstOwnsRegistry "0"
      ${EndIf}
    ${EndIf}
  ${EndIf}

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

  ${If} $InstallMode == "AllUsers"
  ${OrIf} $UninstallerElevated <> 0
    Push "$INSTDIR\${MAINBINARYNAME}.exe"
    Push "0"
    Push "0"
    Call un.CheckAdminTarget
    Pop $R0
    ${If} $R0 != "1"
      !insertmacro FailAdminUninstallDirWritable
    ${EndIf}
  ${EndIf}

  ; BEGIN LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC
  ${If} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
    StrCpy $R0 "user"
    !if "${INSTALLMODE}" == "perMachine"
      StrCpy $R0 "machine"
    !else
      ${If} $InstallMode == "AllUsers"
      ${OrIf} $UninstallerElevated <> 0
        StrCpy $R0 "machine"
      ${EndIf}
    !endif
    nsExec::ExecToStack '"$INSTDIR\${MAINBINARYNAME}.exe" --windows-file-associations uninstall-preflight --scope $R0'
    Pop $0
    Pop $1
    ${If} $0 == "2"
      DetailPrint "$(uninstallFilesIncomplete)"
      SetErrorLevel 2
      ${IfNot} ${Silent}
        MessageBox MB_OK|MB_ICONSTOP "$(uninstallFilesIncomplete)" /SD IDOK
      ${EndIf}
      Abort
    ${ElseIf} $0 != "0"
    ${AndIf} $0 != "3"
      DetailPrint "Note: File-association preflight helper unavailable (code $0); continuing with installer fallback."
    ${EndIf}
  ${EndIf}
  ; END LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC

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
    ; associations, the host binary, or uninstall.exe so a failed uninstall keeps its retry entry point intact.
    ${If} $UninstallCleanupFailed = 0
    ${AndIf} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
      nsExec::ExecToStack '"$INSTDIR\${MAINBINARYNAME}.exe" --windows-file-associations uninstall --scope machine'
      Pop $0
      Pop $1
      ${If} $0 == "0"
        StrCpy $AssocUninstallDone "1"
      ${ElseIf} $0 == "3"
        StrCpy $AssocUninstallDone "1"
        StrCpy $AssocAnyCleanupError "1"
      ${ElseIf} $0 == "2"
        StrCpy $UninstallCleanupFailed 1
      ${EndIf}
    ${EndIf}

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

    StrCpy $R4 0
    ${DoWhile} $R4 < 5
      Push $UninstallRootHandle
      Push "${MAINBINARYNAME}.exe"
      Push "0"
      Push "0"
      Call un.DeleteRelativeInRoot
      Pop $R0
      ${If} $R0 == "1"
        ${ExitDo}
      ${EndIf}
      Sleep 100
      IntOp $R4 $R4 + 1
    ${Loop}
    ${If} $R0 != "1"
      StrCpy $UninstallCleanupFailed 1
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

    ${If} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
      nsExec::ExecToStack '"$INSTDIR\${MAINBINARYNAME}.exe" --windows-file-associations uninstall --scope user'
      Pop $0
      Pop $1
      ${If} $0 == "0"
        StrCpy $AssocUninstallDone "1"
      ${ElseIf} $0 == "3"
        StrCpy $AssocUninstallDone "1"
        StrCpy $AssocAnyCleanupError "1"
      ${ElseIf} $0 == "2"
        DetailPrint "$(uninstallFilesIncomplete)"
        SetErrorLevel 2
        ${IfNot} ${Silent}
          MessageBox MB_OK|MB_ICONSTOP "$(uninstallFilesIncomplete)" /SD IDOK
        ${EndIf}
        Abort
      ${EndIf}
    ${EndIf}

    StrCpy $R4 0
    ${DoWhile} $R4 < 5
      Delete "$INSTDIR\${MAINBINARYNAME}.exe"
      ${IfNot} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
        ${ExitDo}
      ${EndIf}
      Sleep 100
      IntOp $R4 $R4 + 1
    ${Loop}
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

  ; BEGIN LOCALSR_UNINSTALL_FILE_ASSOC
  ${If} $AssocUninstallDone != "1"
    ReadRegStr $R8 SHCTX "Software\Classes\LocalSR.__preserved\Applications\${MAINBINARYNAME}.exe" "__localsr_preserved_owner_cmd"
    ${If} $R8 == "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
      StrCpy $AssocAnyCleanupError "1"
    ${EndIf}
    ReadRegStr $R8 SHCTX "Software\Classes\LocalSR.__preserved\LocalSR run request" "__localsr_preserved_owner_cmd"
    ${If} $R8 == "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
      StrCpy $AssocAnyCleanupError "1"
    ${EndIf}

    ReadRegStr $R7 SHCTX "Software\Classes\Applications\${MAINBINARYNAME}.exe\shell\open\command" ""
    ${If} $R7 == "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
      DeleteRegKey SHCTX "Software\Classes\Applications\${MAINBINARYNAME}.exe"
    ${EndIf}

    ReadRegStr $R7 SHCTX "Software\Classes\LocalSR run request\shell\open\command" ""
    ${If} $R7 == "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
      DeleteRegKey SHCTX "Software\Classes\LocalSR run request"
      ReadRegStr $R7 SHCTX "Software\Classes\.localsr-run" ""
      ReadRegStr $R8 SHCTX "Software\Classes\.localsr-run" "LocalSR run request_backup"
      ReadRegStr $R9 SHCTX "Software\Classes\.localsr-run" "LocalSR run request_keep_key"
      ReadRegStr $R6 SHCTX "Software\Classes\.localsr-run" "LocalSR run request_keep_empty"
      ${If} $R7 == "LocalSR run request"
        ${If} $R8 != ""
        ${AndIf} $R8 != "LocalSR run request"
          WriteRegStr SHCTX "Software\Classes\.localsr-run" "" "$R8"
        ${ElseIf} $InstallMode == "AllUsers"
        ${AndIf} $R6 != ""
          WriteRegStr SHCTX "Software\Classes\.localsr-run" "" ""
        ${Else}
          DeleteRegValue SHCTX "Software\Classes\.localsr-run" ""
        ${EndIf}
      ${ElseIf} $InstallMode == "CurrentUser"
      ${AndIf} $R7 == ""
      ${AndIf} $R8 != ""
      ${AndIf} $R8 != "LocalSR run request"
        WriteRegStr SHCTX "Software\Classes\.localsr-run" "" "$R8"
      ${EndIf}
      DeleteRegValue SHCTX "Software\Classes\.localsr-run" "LocalSR run request_backup"
      DeleteRegValue SHCTX "Software\Classes\.localsr-run" "LocalSR run request_keep_empty"
      DeleteRegValue SHCTX "Software\Classes\.localsr-run" "LocalSR run request_keep_key"
      DeleteRegValue SHCTX "Software\Classes\.localsr-run" "LocalSR run request_clear_empty"
      ${If} $R9 != "1"
        DeleteRegKey /ifempty SHCTX "Software\Classes\.localsr-run"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $AssocAnyCleanupError != "0"
    WriteRegStr SHCTX "${MANUPRODUCTKEY}" "PrevAssocInstDir" "$INSTDIR"
    DetailPrint "Note: Some file-association registry entries could not be cleaned up and were preserved."
  ${EndIf}
  ; END LOCALSR_UNINSTALL_FILE_ASSOC

  ; Re-validate installation ownership immediately before removing shared shortcuts,
  ; UNINSTKEY, or MANUPRODUCTKEY so a concurrent reinstall is never undone.
  ${If} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
    StrCpy $AssocUninstOwnsRegistry "0"
  ${ElseIf} $AssocUninstOwnsRegistry == "1"
    ClearErrors
    ReadRegStr $R7 SHCTX "${MANUPRODUCTKEY}" ""
    ClearErrors
    ${If} $R7 != ""
      Push "$R7"
      Call un.NormalizePath
      Pop $R8
      Push "$INSTDIR"
      Call un.NormalizePath
      Pop $R9
      ${If} $R8 != $R9
        Push "$INSTDIR"
        Push "$R7"
        Call un.DirsHaveSameIdentity
        Pop $R0
        ${If} $R0 != "1"
          StrCpy $AssocUninstOwnsRegistry "0"
        ${EndIf}
      ${EndIf}
    ${EndIf}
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
  ${If} $LegacyAssocUninstaller == "1"
  ${AndIf} $INSTDIR != ""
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
