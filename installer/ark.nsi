; ARK per-user installer (P2). Built by installer/build_installer.py, which
; defines ARK_VERSION, ARK_STAGE (staged files), ARK_OUTFILE and ARK_SIZE_KB.
; No admin rights: everything goes to %LOCALAPPDATA%\ARK and HKCU.
; Unsigned for now -- see docs/proposal_packaging.md "Code signing".

Unicode true
SetCompressor /SOLID lzma
SetCompressorDictSize 64
RequestExecutionLevel user
ManifestDPIAware true

!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"

Name "ARK"
OutFile "${ARK_OUTFILE}"
InstallDir "$LOCALAPPDATA\ARK"
InstallDirRegKey HKCU "Software\ARK" "InstallDir"
BrandingText "ARK ${ARK_VERSION}"
VIProductVersion "${ARK_VERSION_NUMERIC}"
VIAddVersionKey "ProductName" "ARK"
VIAddVersionKey "FileDescription" "ARK installer"
VIAddVersionKey "FileVersion" "${ARK_VERSION}"
VIAddVersionKey "ProductVersion" "${ARK_VERSION}"
VIAddVersionKey "LegalCopyright" "ARK"

!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\ARK"
!define RUN_KEY "Software\Microsoft\Windows\CurrentVersion\Run"
!define PYW "$INSTDIR\python\pythonw.exe"
!define START "$INSTDIR\app\ark_start.pyw"

!define MUI_ICON "${ARK_STAGE}\app\ark.ico"
!define MUI_UNICON "${ARK_STAGE}\app\ark.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TEXT "This installs ARK for your Windows account only (no administrator rights needed).$\r$\n$\r$\nOn first start ARK downloads its speech and search models once (about 320 MB).$\r$\n$\r$\nARK asks before acting; dangerous actions need a click; deletes are refused."
!define MUI_FINISHPAGE_RUN "${PYW}"
!define MUI_FINISHPAGE_RUN_PARAMETERS '"${START}"'
!define MUI_FINISHPAGE_RUN_TEXT "Start ARK now"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

; Stop a running ARK whose files live in $INSTDIR (upgrade / uninstall).
!macro StopArk
  IfFileExists "${PYW}" 0 +2
    nsExec::Exec '"$INSTDIR\python\python.exe" "${START}" stop'
  nsExec::Exec `powershell.exe -NoProfile -NonInteractive -Command "Get-Process | Where-Object { $$_.Path -like '$INSTDIR\*' } | Stop-Process -Force -ErrorAction SilentlyContinue"`
  Sleep 1000
!macroend

Section "ARK (required)" SecMain
  SectionIn RO
  !insertmacro StopArk
  ; Replace code and runtimes; user data under app\ (logs, indexes, config edits) is kept.
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\window"
  RMDir /r "$INSTDIR\app\api"
  RMDir /r "$INSTDIR\app\app"
  RMDir /r "$INSTDIR\app\ark"
  RMDir /r "$INSTDIR\app\frontend"
  SetOutPath "$INSTDIR"
  File /r "${ARK_STAGE}\python"
  File /r "${ARK_STAGE}\window"
  SetOutPath "$INSTDIR\app"
  File /r /x "config" "${ARK_STAGE}\app\*.*"
  ; Default config files only where the user has none yet (never overwrite their edits).
  SetOutPath "$INSTDIR\app\config"
  SetOverwrite off
  File "${ARK_STAGE}\app\config\*.json"
  SetOverwrite on

  WriteUninstaller "$INSTDIR\uninstall.exe"
  CreateDirectory "$SMPROGRAMS\ARK"
  CreateShortcut "$SMPROGRAMS\ARK\ARK.lnk" "${PYW}" '"${START}"' "$INSTDIR\app\ark.ico" 0 SW_SHOWNORMAL "" "Start ARK"
  CreateShortcut "$SMPROGRAMS\ARK\ARK settings and history.lnk" "$INSTDIR\window\electron.exe" "--open=settings" "$INSTDIR\app\ark.ico" 0
  CreateShortcut "$SMPROGRAMS\ARK\Uninstall ARK.lnk" "$INSTDIR\uninstall.exe"

  WriteRegStr HKCU "Software\ARK" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "ARK"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${ARK_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "ARK"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\app\ark.ico"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" ${ARK_SIZE_KB}
SectionEnd

Section /o "Start ARK when I sign in" SecAutostart
  WriteRegStr HKCU "${RUN_KEY}" "ARK" '"${PYW}" "${START}"'
SectionEnd

LangString DESC_SecMain ${LANG_ENGLISH} "ARK: tray assistant, voice, and the settings/history window."
LangString DESC_SecAutostart ${LANG_ENGLISH} "Start ARK automatically when you sign in to Windows. You can change this later."
!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecMain} $(DESC_SecMain)
  !insertmacro MUI_DESCRIPTION_TEXT ${SecAutostart} $(DESC_SecAutostart)
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Var DeleteData

Function un.onInit
  StrCpy $DeleteData "0"
  ${GetParameters} $R0
  ClearErrors
  ${GetOptions} $R0 "/DELETEDATA" $R1
  ${IfNot} ${Errors}
    StrCpy $DeleteData "1"
  ${EndIf}
  ${IfNot} ${Silent}
    MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also delete your ARK data?$\r$\n$\r$\nThis removes your settings, document indexes, notes, reminders, logs and the keys ARK saved in Windows Credential Manager.$\r$\n$\r$\nChoose No to keep them for a later reinstall." IDNO +2
    StrCpy $DeleteData "1"
  ${EndIf}
FunctionEnd

Section "Uninstall"
  !insertmacro StopArk
  ${If} $DeleteData == "1"
    ; Credential Manager entries go first, while Python is still here.
    nsExec::Exec '"$INSTDIR\python\python.exe" "${START}" forget-credentials'
  ${EndIf}

  ; App files (always).
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\window"
  RMDir /r "$INSTDIR\models"
  RMDir /r "$INSTDIR\app\api"
  RMDir /r "$INSTDIR\app\app"
  RMDir /r "$INSTDIR\app\ark"
  RMDir /r "$INSTDIR\app\frontend"
  Delete "$INSTDIR\app\ark_start.pyw"
  Delete "$INSTDIR\app\ark_install.json"
  Delete "$INSTDIR\app\ark.ico"
  Delete "$INSTDIR\uninstall.exe"
  Delete "$SMPROGRAMS\ARK\ARK.lnk"
  Delete "$SMPROGRAMS\ARK\ARK settings and history.lnk"
  Delete "$SMPROGRAMS\ARK\Uninstall ARK.lnk"
  RMDir "$SMPROGRAMS\ARK"
  DeleteRegValue HKCU "${RUN_KEY}" "ARK"
  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\ARK"

  ; User data (only if the user said so).
  ${If} $DeleteData == "1"
    RMDir /r "$INSTDIR\app"
    RMDir /r "$PROFILE\.ark"
  ${EndIf}
  RMDir "$INSTDIR\app"
  RMDir "$INSTDIR"
SectionEnd
