!include "${__FILEDIR__}\common.nsh"
; The small manifest is embedded in the installer. Payload hashes are therefore
; covered by the installer's signature when production signing is enabled.
!include "FileFunc.nsh"
Var LocalSREngineManaged

!macro NSIS_HOOK_PREINSTALL
  ; Validate legacy update arguments before copying any files so a truncated
  ; command line from an older updater aborts cleanly instead of misreading the
  ; CUDA engine-managed flag.
  Call ResolveEngineManagedFlag
  Pop $LocalSREngineManaged
  ${If} $LocalSREngineManaged == "TRUNCATED"
    !insertmacro FailWith "$(legacyUpdateArgsTruncated)"
  ${EndIf}
!macroend

!macro NSIS_HOOK_POSTINSTALL
  ${If} $LocalSREngineManaged == ""
    Call ResolveEngineManagedFlag
    Pop $LocalSREngineManaged
  ${EndIf}
  ${If} $LocalSREngineManaged == "TRUNCATED"
    !insertmacro FailWith "$(legacyUpdateArgsTruncated)"
  ${EndIf}
  ${If} $LocalSREngineManaged == "1"
    DetailPrint "Using the updater's verified versioned inference engine."
    ; The flag does not prove ownership of an existing engine at the install
    ; destination. Keep it: the host uses the verified versioned engine instead.
  ${Else}
    DetailPrint "Verifying and installing the inference engine..."
    nsExec::ExecToStack '"$INSTDIR\localsr-next.exe" --install-engine "$INSTDIR\engine-payload.json" "$EXEDIR" "$INSTDIR\engine"'
    Pop $0
    Pop $1
    ${If} $0 != 0
      SetErrorLevel 1
      MessageBox MB_OK|MB_ICONSTOP "The inference engine could not be installed: $1$\r$\n$\r$\nPut all engine parts beside this installer and retry. Download them at https://localsr.com/download/" /SD IDOK
      Abort
    ${ElseIf} $1 != ""
      DetailPrint "$1"
    ${EndIf}
  ${EndIf}
!macroend

; The external engine's uninstall (CUDA, ROCm) uses the generated release list (LOCALSR_PREVIOUS_ENGINE_ENTRIES
; in build_tauri_preview.py) through pinned handles in Section Uninstall instead of
; removing $INSTDIR\engine wholesale, so user files inside engine\ are preserved.
