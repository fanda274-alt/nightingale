; Installer hooks (bundle.windows.nsis.installerHooks in tauri.conf.json).
;
; The analyzer's Python wheels (torch above all) need msvcp140.dll from the
; Microsoft Visual C++ 2015-2022 Redistributable, 14.40 or newer. The Python
; that setup downloads ships only vcruntime140*.dll, and stripped-down
; Windows editions such as LTSC often have no or an old VC++ runtime, which
; makes `import torch` fail with WinError 126/1114. The Windows workflow puts
; Microsoft's signed vc_redist.x64.exe next to this file; local builds
; without it simply skip this step.

; Resolved here, at include time: inside the macro ${__FILEDIR__} would name
; the folder of the generated installer.nsi instead.
!if /FileExists "${__FILEDIR__}\vc_redist.x64.exe"
  !define NIGHTINGALE_VC_REDIST "${__FILEDIR__}\vc_redist.x64.exe"
!endif

!macro NSIS_HOOK_POSTINSTALL
  !ifdef NIGHTINGALE_VC_REDIST
    Push $R0
    Push $R1
    Push $R2
    SetRegView 64
    ReadRegDWORD $R0 HKLM "SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" "Installed"
    ReadRegDWORD $R1 HKLM "SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" "Minor"
    SetRegView lastused
    ; Some systems record the x64 runtime only under WOW6432Node (the
    ; 32-bit view); without looking there too, every install would run the
    ; redistributable again and ask for administrator rights.
    ${If} $R0 != 1
    ${OrIf} $R1 < 40
      SetRegView 32
      ReadRegDWORD $R0 HKLM "SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" "Installed"
      ReadRegDWORD $R1 HKLM "SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" "Minor"
      SetRegView lastused
    ${EndIf}
    ${If} $R0 != 1
    ${OrIf} $R1 < 40
      DetailPrint "Installing the Microsoft Visual C++ runtime..."
      InitPluginsDir
      File "/oname=$PLUGINSDIR\vc_redist.x64.exe" "${NIGHTINGALE_VC_REDIST}"
      ; The redistributable asks for administrator rights itself (UAC) when
      ; this installer runs per-user. If it is declined, the app's first-run
      ; setup detects the missing runtime and explains what to install.
      ClearErrors
      ExecWait '"$PLUGINSDIR\vc_redist.x64.exe" /install /quiet /norestart' $R2
      ${If} ${Errors}
        ExecShellWait "runas" "$PLUGINSDIR\vc_redist.x64.exe" "/install /quiet /norestart" SW_HIDE
      ${EndIf}
      DetailPrint "Visual C++ runtime installer finished ($R2)"
      Delete "$PLUGINSDIR\vc_redist.x64.exe"
    ${EndIf}
    Pop $R2
    Pop $R1
    Pop $R0
  !endif
!macroend
