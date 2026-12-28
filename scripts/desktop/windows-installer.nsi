Unicode True
RequestExecutionLevel user
SetCompressor /SOLID lzma
SetCompressorDictSize 16
ManifestDPIAware true
Name "LawVerify ${VERSION}"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\LawVerify"
Icon "${ICON}"
UninstallIcon "${ICON}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=2052 "ProductName" "LawVerify"
VIAddVersionKey /LANG=2052 "FileDescription" "LawVerify Windows Setup"
VIAddVersionKey /LANG=2052 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=2052 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "LawVerify"
!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "x64.nsh"
!include "WinVer.nsh"
!define MUI_ABORTWARNING
!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\LawVerify"
!define MARKER ".lawverify-install"
Var portable

Function .onInit
  ${IfNot} ${RunningX64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_OK|MB_ICONSTOP "请使用 Windows 10 或更高版本的 64 位系统。" /SD IDOK
    Abort
  ${EndIf}
  SetRegView 64
  ${GetParameters} $0
  ${GetOptions} $0 "/PORTABLE" $1
  ${If} ${Errors}
    StrCpy $portable 0
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\LawVerify"
  ${Else}
    StrCpy $portable 1
    StrCpy $2 "$INSTDIR" 2 1
    ${If} $2 != ":\"
      Abort
    ${EndIf}
    ${GetFileName} "$INSTDIR" $1
    ${If} $1 != "LawVerify"
      Abort
    ${EndIf}
  ${EndIf}
  ${If} ${FileExists} "$INSTDIR\*.*"
  ${AndIfNot} ${FileExists} "$INSTDIR\${MARKER}"
    MessageBox MB_OK|MB_ICONSTOP "目标目录已有其他文件，请先核对安装目录。" /SD IDOK
    Abort
  ${EndIf}
  ${If} ${FileExists} "$INSTDIR.pending\*.*"
  ${OrIf} ${FileExists} "$INSTDIR.previous\*.*"
    MessageBox MB_OK|MB_ICONSTOP "存在未完成的安装，请先核对上次安装记录。" /SD IDOK
    Abort
  ${EndIf}
FunctionEnd

!macro RemoveFiles ROOT
  !define REMOVE_ROOT "${ROOT}"
  !include "${REMOVAL}"
  !undef REMOVE_ROOT
  Delete "${ROOT}\${MARKER}"
  Delete "${ROOT}\Uninstall.exe"
  RMDir "${ROOT}"
!macroend

Section "LawVerify"
  ClearErrors
  SetOutPath "$INSTDIR.pending"
  IfErrors failed
  File /r "${PAYLOAD}\*"
  IfErrors failed
  WriteUninstaller "$INSTDIR.pending\Uninstall.exe"
  IfErrors failed
  FileOpen $0 "$INSTDIR.pending\${MARKER}" w
  IfErrors failed
  FileWrite $0 "LawVerify ${VERSION} $portable"
  FileClose $0
  SetOutPath "$TEMP"
  ClearErrors
  ${If} ${FileExists} "$INSTDIR\${MARKER}"
    Rename "$INSTDIR" "$INSTDIR.previous"
    IfErrors failed
  ${EndIf}
  Rename "$INSTDIR.pending" "$INSTDIR"
  IfErrors restore
  ${If} $portable == 0
    CreateShortCut "$SMPROGRAMS\LawVerify.lnk" "$INSTDIR\lawverify-desktop.exe"
    WriteRegStr HKCU "${KEY}" "DisplayName" "LawVerify"
    WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\lawverify-desktop.exe"
    WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegDWORD HKCU "${KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
    WriteRegDWORD HKCU "${KEY}" "EstimatedSize" ${SIZE_KB}
  ${EndIf}
  ${If} ${FileExists} "$INSTDIR.previous\${MARKER}"
    ; 旧版兼容清单仅适用于源码运行时，随包字节码不再包含该文件。
    Delete "$INSTDIR.previous\local-evidence-cpu\review-upgrade.json"
    !insertmacro RemoveFiles "$INSTDIR.previous"
  ${EndIf}
  Goto done
  restore:
    ${If} ${FileExists} "$INSTDIR.previous\${MARKER}"
      Rename "$INSTDIR.previous" "$INSTDIR"
    ${EndIf}
  failed:
    SetOutPath "$TEMP"
    !insertmacro RemoveFiles "$INSTDIR.pending"
    SetErrorLevel 1
    MessageBox MB_OK|MB_ICONSTOP "安装未完成，请关闭正在运行的 LawVerify 后重试。" /SD IDOK
    Abort
  done:
SectionEnd

Section "Uninstall"
  SetRegView 64
  ${IfNot} ${FileExists} "$INSTDIR\${MARKER}"
    Abort
  ${EndIf}
  ReadRegStr $0 HKCU "${KEY}" "InstallLocation"
  ${If} $0 == $INSTDIR
    Delete "$SMPROGRAMS\LawVerify.lnk"
    DeleteRegKey HKCU "${KEY}"
  ${EndIf}
  !insertmacro RemoveFiles "$INSTDIR"
SectionEnd
