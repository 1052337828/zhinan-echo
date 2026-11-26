Unicode True
!include "MUI2.nsh"
!include "x64.nsh"

Name "知南·Echo"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\ZhinanEcho"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "知南·Echo"

!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_FINISHPAGE_RUN "$INSTDIR\知南·Echo.exe"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

!define REGKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\ZhinanEcho"

Function .onInit
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\ZhinanEcho"
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "请在 64 位 Windows 10 或 11 上运行此安装程序。"
    Abort
  ${EndIf}
FunctionEnd

Function un.onInit
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\ZhinanEcho"
FunctionEnd

Section "知南·Echo"
  SetShellVarContext current
  SetRegView 64
  SetOutPath "$INSTDIR"
  File /r "${PAYLOAD}/*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\知南·Echo.lnk" "$INSTDIR\知南·Echo.exe" "" "$INSTDIR\resources\app\assets\icon.ico"
  WriteRegStr HKCU "${REGKEY}" "DisplayName" "知南·Echo"
  WriteRegStr HKCU "${REGKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${REGKEY}" "DisplayIcon" "$INSTDIR\resources\app\assets\icon.ico"
  WriteRegStr HKCU "${REGKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${REGKEY}" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
  WriteRegDWORD HKCU "${REGKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${REGKEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  SetRegView 64
  Delete "$SMPROGRAMS\知南·Echo.lnk"
  DeleteRegKey HKCU "${REGKEY}"
  SetOutPath "$TEMP"
  RMDir /r "$INSTDIR"
SectionEnd
