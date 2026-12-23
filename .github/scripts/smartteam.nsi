Unicode true
RequestExecutionLevel user
Name "SmartTeam 智能配队版"
OutFile "SmartTeam-${BUILD_ID}-Win64-Setup.exe"
InstallDir "$LOCALAPPDATA\March7thAssistant-SmartTeam"
SetCompressor zlib
SetCompress auto
AllowSkipFiles off
SetDatablockOptimize off
ShowInstDetails show
!include "MUI2.nsh"
!include "x64.nsh"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\March7thAssistant-SmartTeam"
!define MUI_WELCOMEPAGE_TITLE "安装或更新 SmartTeam"
!define MUI_WELCOMEPAGE_TEXT "版本 ${BUILD_ID}  •  Windows x64$\r$\n$\r$\n请先从托盘退出正在运行的智能配队版。$\r$\n$\r$\n为当前用户安装独立版，并创建桌面快捷方式。更新时保留本安装版的设置及角色库。$\r$\n$\r$\n首次安装不附带个人数据。后续直接运行新版安装程序即可。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TEXT "已安装 SmartTeam ${BUILD_ID}。请从桌面或开始菜单打开「SmartTeam 智能配队版」。"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "需要 64 位 Windows。"
    Abort
  ${EndIf}
  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\March7thAssistant-SmartTeam-Setup") p .r0 ?e'
  Pop $1
  StrCmp $1 183 0 +3
    MessageBox MB_ICONSTOP "安装程序已经在运行。"
    Abort
FunctionEnd
!macro CheckClosed name
  IfFileExists "$INSTDIR\App\${name}" 0 +5
  ClearErrors
  FileOpen $2 "$INSTDIR\App\${name}" a
  IfErrors locked
  FileClose $2
!macroend
Section
  SetShellVarContext current
  StrCmp $INSTDIR "$LOCALAPPDATA\March7thAssistant-SmartTeam" 0 reject
  IfFileExists "$INSTDIR\*.*" 0 ready
  ReadINIStr $0 "$INSTDIR\SmartTeam.ini" "Setup" "Product"
  StrCmp $0 "March7thAssistant-SmartTeam" ready
reject:
  MessageBox MB_ICONSTOP "只支持当前用户的 SmartTeam 专用目录。检测到其他文件或路径，为保护数据已停止安装。" /SD IDOK
  SetErrorLevel 2
  Abort
locked:
  MessageBox MB_ICONSTOP "无法更新正在使用或只读的程序。请从托盘退出 SmartTeam，确认目录可写后重试。" /SD IDOK
  SetErrorLevel 3
  Abort
ready:
  !insertmacro CheckClosed "March7th Launcher.exe"
  !insertmacro CheckClosed "March7th Assistant.exe"
  !insertmacro CheckClosed "m7a.exe"
  !insertmacro CheckClosed "March7th Updater.exe"
  ClearErrors
  SetOutPath "$INSTDIR"
  WriteINIStr "$INSTDIR\SmartTeam.ini" "Setup" "Product" "March7thAssistant-SmartTeam"
  IfErrors 0 +2
    Abort "无法创建安装标记"
  SetOverwrite on
  SetOutPath "$INSTDIR\App"
  File /r /x userdata-smartteam "payload\*"
  SetOutPath "$INSTDIR"
  File "/oname=LICENSE.txt" "repo-license"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  SetOutPath "$INSTDIR\App"
  CreateShortcut "$DESKTOP\SmartTeam 智能配队版.lnk" "$INSTDIR\App\March7th Launcher.exe"
  CreateShortcut "$SMPROGRAMS\SmartTeam 智能配队版.lnk" "$INSTDIR\App\March7th Launcher.exe"
  WriteRegStr HKCU "${KEY}" "DisplayName" "SmartTeam 智能配队版"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "${BUILD_ID}"
  WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\App\March7th Launcher.exe"
  WriteRegStr HKCU "${KEY}" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
  WriteRegDWORD HKCU "${KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
SectionEnd
Section "Uninstall"
  StrCmp $INSTDIR "$LOCALAPPDATA\March7thAssistant-SmartTeam" +2
    Abort
  SetShellVarContext current
  ReadRegStr $1 HKCU "${KEY}" "InstallLocation"
  StrCmp $INSTDIR $1 +2
    Abort
  ReadINIStr $0 "$INSTDIR\SmartTeam.ini" "Setup" "Product"
  StrCmp $0 "March7thAssistant-SmartTeam" +2
    Abort
  SetOutPath "$TEMP"
  !include "remove.nsh"
  Delete "$DESKTOP\SmartTeam 智能配队版.lnk"
  Delete "$SMPROGRAMS\SmartTeam 智能配队版.lnk"
  DeleteRegKey HKCU "${KEY}"
  Delete "$INSTDIR\LICENSE.txt"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR\App"
SectionEnd
