; Shared NSIS UI text and uninstaller cleanup for every LocalSR Windows edition.
!define MUI_WELCOMEPAGE_TITLE "Welcome to ${PRODUCTNAME} ${VERSION} Setup"
!define MUI_FINISHPAGE_TITLE "Completing ${PRODUCTNAME} ${VERSION} Setup"
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${PRODUCTNAME}"
!define MUI_UNCONFIRMPAGE_TEXT_TOP "This will uninstall ${PRODUCTNAME} ${VERSION} from your computer. Downloaded models and settings are kept unless you check the option below."

!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $UpdateMode <> 1
    DeleteRegKey HKCU "Software\Classes\*\shell\LocalSRNext"
    DeleteRegKey HKCU "Software\Classes\Directory\shell\LocalSRNext"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\CommandStore\shell\LocalSRNext.Active"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\CommandStore\shell\LocalSRNext.Quick"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\CommandStore\shell\LocalSRNext.Best"
    DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\CommandStore\shell\LocalSRNext.Picker"

    SetShellVarContext current
    ${If} $LOCALAPPDATA != ""
      ${If} $DeleteAppDataCheckboxState = 1
        RMDir /r "$LOCALAPPDATA\LocalSR"
      ${Else}
        RMDir /r "$LOCALAPPDATA\LocalSR\next\engines"
        RMDir /r "$LOCALAPPDATA\LocalSR\next\updates"
        RMDir /r "$LOCALAPPDATA\LocalSR\next\work"
        Delete "$LOCALAPPDATA\LocalSR\next\active-engine.txt"
        Delete "$LOCALAPPDATA\LocalSR\next\update-pending.json"
        Delete "$LOCALAPPDATA\LocalSR\next\swap-journal.json"
        Delete "$LOCALAPPDATA\LocalSR\next\engine-after-move.txt"
        Delete "$LOCALAPPDATA\LocalSR\next\gpu-verdict.json"
        RMDir "$LOCALAPPDATA\LocalSR\next"
        RMDir /r "$LOCALAPPDATA\LocalSR\previews"
        RMDir /r "$LOCALAPPDATA\LocalSR\sections"
        RMDir /r "$LOCALAPPDATA\LocalSR\gpu-checks"
        RMDir /r "$LOCALAPPDATA\LocalSR\coreml"
        RMDir "$LOCALAPPDATA\LocalSR"
      ${EndIf}
    ${EndIf}
  ${EndIf}
!macroend
