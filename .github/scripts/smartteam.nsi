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
!include "FileFunc.nsh"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\March7thAssistant-SmartTeam"
!define MUI_WELCOMEPAGE_TITLE "安装或更新 SmartTeam"
!define MUI_WELCOMEPAGE_TEXT "版本 ${BUILD_ID}  •  Windows x64$\r$\n$\r$\n请先从托盘退出正在运行的智能配队版。$\r$\n$\r$\n为当前用户安装独立版，并创建桌面快捷方式。更新时保留本安装版的设置及角色库。$\r$\n$\r$\n原便携版用户可在下一步选旧版文件夹进行覆盖。"
!insertmacro MUI_PAGE_WELCOME
!define MUI_DIRECTORYPAGE_TEXT_TOP "新用户使用默认目录。覆盖旧版时请选择含 Start-SmartTeam.cmd 的 SmartTeam_38a4db96 或 SmartTeam_499bef74 文件夹，不要选 App 子目录。以后自动记住此位置。"
!define MUI_DIRECTORYPAGE_TEXT_DESTINATION "SmartTeam 安装位置"
!insertmacro MUI_PAGE_DIRECTORY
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
  ReadRegStr $1 HKCU "${KEY}" "InstallLocation"
  StrCmp $1 "" +2
    StrCpy $INSTDIR $1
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
  ReadRegStr $1 HKCU "${KEY}" "InstallLocation"
  StrCmp $1 "" first
  StrCmp $1 $INSTDIR check
  Goto reject
first:
  StrCmp $INSTDIR "$LOCALAPPDATA\March7thAssistant-SmartTeam" 0 check
  IfFileExists "$INSTDIR\*.*" check ready
check:
  ReadINIStr $0 "$INSTDIR\SmartTeam.ini" "Setup" "Product"
  StrCmp $0 "March7thAssistant-SmartTeam" ready
  ${GetFileName} "$INSTDIR" $0
  StrCmp $0 "SmartTeam_38a4db96" legacy
  StrCmp $0 "SmartTeam_499bef74" legacy reject
legacy:
  IfFileExists "$INSTDIR\Start-SmartTeam.cmd" 0 reject
  IfFileExists "$INSTDIR\README-Windows.txt" 0 reject
  IfFileExists "$INSTDIR\App\March7th Launcher.exe" 0 reject
  IfFileExists "$INSTDIR\App\assets\config\team_builder_catalog.json" ready reject
reject:
  MessageBox MB_ICONSTOP "只能安装到默认位置、已登记的安装位置或受支持的 SmartTeam 便携目录。请勿选择主线版。" /SD IDOK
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
  File /r /x userdata-smartteam "payload/*"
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
