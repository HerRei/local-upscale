; Shared NSIS UI text and uninstaller cleanup for every LocalSR Windows edition.
!define MUI_WELCOMEPAGE_TITLE "Welcome to ${PRODUCTNAME} ${VERSION} Setup"
!define MUI_FINISHPAGE_TITLE "Completing ${PRODUCTNAME} ${VERSION} Setup"
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${PRODUCTNAME}"
!define MUI_UNCONFIRMPAGE_TEXT_TOP "This will uninstall ${PRODUCTNAME} ${VERSION} from your computer. Downloaded models and settings are kept unless you check the option below."

!macro NSIS_HOOK_POSTUNINSTALL
  ; Per-user Explorer shell entries are removed only during a non-elevated CurrentUser
  ; uninstall so an elevated AllUsers or elevated CurrentUser uninstaller never touches
  ; an administrator's HKCU or profile directories. Per-user profile cleanup runs before
  ; the host binary is deleted via `localsr-next.exe --uninstall-cleanup` (reparse-safe).
  ${If} $UpdateMode <> 1
  ${AndIf} $InstallMode == "CurrentUser"
  ${AndIf} $UninstallerElevated <> 1
    DeleteRegKey HKCU "Software\Classes\*\shell\LocalSRNext"
    DeleteRegKey HKCU "Software\Classes\Directory\shell\LocalSRNext"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\CommandStore\shell\LocalSRNext.Active"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\CommandStore\shell\LocalSRNext.Quick"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\CommandStore\shell\LocalSRNext.Best"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\CommandStore\shell\LocalSRNext.Picker"
  ${EndIf}
!macroend
