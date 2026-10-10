; Cross-compiled on Linux. No elevation, PATH edits, or runtime downloads.
Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!include "WinVer.nsh"
!include "StrFunc.nsh"
${UnStrStr}

Name "Rumble Rank"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\RumbleRank"
RequestExecutionLevel user
SetCompressor /SOLID lzma
SetOverwrite on
Icon "${STAGE}/app.ico"
UninstallIcon "${STAGE}/app.ico"
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "Rumble Rank"
VIAddVersionKey "FileDescription" "Rumble Rank Setup"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "LegalCopyright" "Rumble Rank contributors — MIT License"

!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TEXT "Install Rumble Rank for your Windows account.$\r$\n$\r$\nEverything is included. You do not need Python or administrator access.$\r$\n$\r$\nYour recordings and watched channels are kept separately from the app."
!define MUI_FINISHPAGE_RUN "$INSTDIR\RumbleRank.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Open Rumble Rank"
!define MUI_FINISHPAGE_TEXT "Open Rumble Rank from the Start menu whenever you need it.$\r$\n$\r$\nIt runs in the system tray. Closing the browser keeps recording; use Quit in the tray menu or Stop Rumble Rank in Start to stop it."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function .onInit
  SetShellVarContext current
  ${IfNot} ${RunningX64}
    MessageBox MB_OK|MB_ICONSTOP "Rumble Rank requires 64-bit Windows 10 or later." /SD IDOK
    Abort
  ${EndIf}
  ${IfNot} ${AtLeastWin10}
    MessageBox MB_OK|MB_ICONSTOP "Rumble Rank requires Windows 10 or later." /SD IDOK
    Abort
  ${EndIf}
FunctionEnd

Section "Rumble Rank (required)" Main
  SectionIn RO
  SetShellVarContext current
  ; Stop this installation before replacing any loaded runtime files.
  IfFileExists "$INSTDIR\RumbleRank.exe" 0 copy_files
  ClearErrors
  ExecWait '"$INSTDIR\RumbleRank.exe" --stop' $0
  ${If} ${Errors}
  ${OrIf} $0 != 0
    MessageBox MB_OK|MB_ICONSTOP "Could not stop Rumble Rank. Quit it from the system tray and run Setup again." /SD IDOK
    Abort
  ${EndIf}
copy_files:
  SetOutPath "$INSTDIR"
  File /r "${STAGE}/*"
  ; Also stop a previous portable instance that uses this user's profile.
  ClearErrors
  ExecWait '"$INSTDIR\RumbleRank.exe" --stop' $0
  ${If} ${Errors}
  ${OrIf} $0 != 0
    MessageBox MB_OK|MB_ICONSTOP "Could not stop the previous Rumble Rank instance. Quit it and run Setup again." /SD IDOK
    Abort
  ${EndIf}
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\Rumble Rank"
  CreateShortcut "$SMPROGRAMS\Rumble Rank\Rumble Rank.lnk" "$INSTDIR\RumbleRank.exe" "" "$INSTDIR\RumbleRank.exe"
  CreateShortcut "$SMPROGRAMS\Rumble Rank\Stop Rumble Rank.lnk" "$INSTDIR\RumbleRank.exe" "--stop" "$INSTDIR\RumbleRank.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank" "DisplayName" "Rumble Rank"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank" "Publisher" "Rumble Rank contributors"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank" "DisplayIcon" "$INSTDIR\RumbleRank.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank" "QuietUninstallString" '$\"$INSTDIR\Uninstall.exe$\" /S'
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank" "NoRepair" 1
SectionEnd

Section /o "Desktop shortcut" Desktop
  CreateShortcut "$DESKTOP\Rumble Rank.lnk" "$INSTDIR\RumbleRank.exe" "" "$INSTDIR\RumbleRank.exe"
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  ClearErrors
  ExecWait '"$INSTDIR\RumbleRank.exe" --stop' $0
  ${If} ${Errors}
  ${OrIf} $0 != 0
    MessageBox MB_OK|MB_ICONSTOP "Could not stop Rumble Rank. Quit it from the system tray and try uninstalling again." /SD IDOK
    Abort
  ${EndIf}
  ; Remove only this installation's login entry, if one was enabled later.
  ReadRegStr $0 HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "RumbleRank"
  ${UnStrStr} $1 $0 "$INSTDIR\"
  ${If} $1 != ""
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "RumbleRank"
  ${EndIf}
  Delete "$SMPROGRAMS\Rumble Rank\Rumble Rank.lnk"
  Delete "$SMPROGRAMS\Rumble Rank\Stop Rumble Rank.lnk"
  RMDir "$SMPROGRAMS\Rumble Rank"
  Delete "$DESKTOP\Rumble Rank.lnk"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RumbleRank"
  ; These are owned program directories; user data lives outside $INSTDIR.
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\rumble_rank"
  Delete "$INSTDIR\RumbleRank.exe"
  Delete "$INSTDIR\Rumble Rank.bat"
  Delete "$INSTDIR\README.txt"
  Delete "$INSTDIR\LICENSE.txt"
  Delete "$INSTDIR\app.ico"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
