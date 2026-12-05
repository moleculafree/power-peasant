; Power Peasant - NSIS installer
;
; Built by packaging/build.ps1 -Installer. Everything is passed as defines:
;   /DPP_SOURCE=<abs path to dist\PowerPeasant>
;   /DPP_OUTFILE=<abs path to the setup exe>
;   /DPP_VERSION=1.2.3          (numeric, for the file version)
;   /DPP_BUILD=v1.2.3           (display version)
;   /DPP_LICENSE=<abs path>      (short license notice shown in the wizard)
;   /DPP_LICENSE_FULL=<abs path> (full license text installed as LICENSE.txt)
; Default install folder: C:\Program Files\PowerPeasant (the folder, not the root).

Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "nsDialogs.nsh"

!ifndef PP_SOURCE
  !define PP_SOURCE "..\dist\PowerPeasant"
!endif
!ifndef PP_OUTFILE
  !define PP_OUTFILE "..\dist\release\PowerPeasant-setup.exe"
!endif
!ifndef PP_VERSION
  !define PP_VERSION "0.0.0"
!endif
!ifndef PP_BUILD
  !define PP_BUILD "dev"
!endif
!ifndef PP_ICON
  !define PP_ICON "app.ico"
!endif
!ifndef PP_LICENSE
  !define PP_LICENSE "${__FILEDIR__}\license.txt"
!endif
!ifndef PP_LICENSE_FULL
  !define PP_LICENSE_FULL "${__FILEDIR__}\..\LICENSE"
!endif

; The finish page offers to launch the app; the checkbox stays optional.
!define MUI_FINISHPAGE_RUN "$INSTDIR\PowerPeasant.exe"

Var PP_CLOSE_APP
Var PP_RUN_SILENT
Var PP_CLOSE_CHECKBOX

Name "Power Peasant"
BrandingText "Power Peasant ${PP_BUILD}"
OutFile "${PP_OUTFILE}"
InstallDir "$PROGRAMFILES64\PowerPeasant"
InstallDirRegKey HKLM "Software\PowerPeasant" "InstallDir"
RequestExecutionLevel admin
SetCompressor /SOLID lzma

VIProductVersion "${PP_VERSION}.0"
VIAddVersionKey /LANG=1033 "ProductName" "Power Peasant"
VIAddVersionKey /LANG=1033 "FileDescription" "Power Peasant installer"
VIAddVersionKey /LANG=1033 "FileVersion" "${PP_VERSION}"
VIAddVersionKey /LANG=1033 "ProductVersion" "${PP_VERSION}"
VIAddVersionKey /LANG=1033 "LegalCopyright" "moleculafree"

!define MUI_ABORTWARNING
!define MUI_ICON "${PP_ICON}"
!define MUI_UNICON "${PP_ICON}"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${PP_LICENSE}"
!insertmacro MUI_PAGE_DIRECTORY
Page custom PPCloseAppPageCreate PPCloseAppPageLeave
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "Ukrainian"
!insertmacro MUI_LANGUAGE "German"

; Options page shown after the install folder. Closing a running app is the
; default (an in-place upgrade needs it), but the user can opt out here.
LangString PP_CLOSE_PAGE_TITLE ${LANG_ENGLISH} "Running application"
LangString PP_CLOSE_PAGE_SUBTITLE ${LANG_ENGLISH} "Choose whether the running Power Peasant should be closed before installation."
LangString PP_CLOSE_APP_LABEL ${LANG_ENGLISH} "Automatically close the running Power Peasant"

LangString PP_CLOSE_PAGE_TITLE ${LANG_UKRAINIAN} "Запущений застосунок"
LangString PP_CLOSE_PAGE_SUBTITLE ${LANG_UKRAINIAN} "Виберіть, чи закривати поточний Power Peasant перед встановленням."
LangString PP_CLOSE_APP_LABEL ${LANG_UKRAINIAN} "Автоматично закрити запущений Power Peasant"

LangString PP_CLOSE_PAGE_TITLE ${LANG_GERMAN} "Laufende Anwendung"
LangString PP_CLOSE_PAGE_SUBTITLE ${LANG_GERMAN} "Legen Sie fest, ob Power Peasant vor der Installation geschlossen wird."
LangString PP_CLOSE_APP_LABEL ${LANG_GERMAN} "Laufendes Power Peasant automatisch schließen"

; Refuse the bare Program Files root: uninstalling there would be dangerous.
Function .onVerifyInstDir
  ${If} $INSTDIR == "$PROGRAMFILES64"
  ${OrIf} $INSTDIR == "$PROGRAMFILES"
    Abort
  ${EndIf}
FunctionEnd

; Shortcuts and registry entries are machine-wide (admin install).
; SetRegView keeps the uninstall entry visible in the 64-bit Apps & Features list.
Function .onInit
  SetShellVarContext all
  SetRegView 64
  ; Closing a running app is the default: otherwise the old exe keeps the
  ; install folder locked and an in-place upgrade fails. /NOCLOSEAPP opts out.
  StrCpy $PP_CLOSE_APP "1"
  StrCpy $PP_RUN_SILENT "0"
  ${GetParameters} $R0
  ${GetOptions} $R0 "/NOCLOSEAPP" $R1
  IfErrors pp_no_close_opt
    StrCpy $PP_CLOSE_APP "0"
  pp_no_close_opt:
  ; Silent installs skip the finish page; /RUN starts the app explicitly.
  ${GetOptions} $R0 "/RUN" $R1
  IfErrors pp_no_run_opt
    StrCpy $PP_RUN_SILENT "1"
  pp_no_run_opt:
  ; Remember a custom folder from a previous install, including old builds that
  ; wrote only to the 32-bit registry view (or only the uninstall entry).
  ReadRegStr $0 HKLM "Software\PowerPeasant" "InstallDir"
  ${If} $0 == ""
    ReadRegStr $0 HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" "InstallLocation"
  ${EndIf}
  ${If} $0 == ""
    SetRegView 32
    ReadRegStr $0 HKLM "Software\PowerPeasant" "InstallDir"
    ${If} $0 == ""
      ReadRegStr $0 HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" "InstallLocation"
    ${EndIf}
    SetRegView 64
  ${EndIf}
  ${If} $0 != ""
    StrCpy $INSTDIR $0
  ${EndIf}
FunctionEnd

Function PPCloseAppPageCreate
  !insertmacro MUI_HEADER_TEXT "$(PP_CLOSE_PAGE_TITLE)" "$(PP_CLOSE_PAGE_SUBTITLE)"
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${NSD_CreateCheckbox} 0 0 100% 18u "$(PP_CLOSE_APP_LABEL)"
  Pop $PP_CLOSE_CHECKBOX
  ${If} $PP_CLOSE_APP == "1"
    ${NSD_SetState} $PP_CLOSE_CHECKBOX ${BST_CHECKED}
  ${EndIf}
  nsDialogs::Show
FunctionEnd

Function PPCloseAppPageLeave
  ${NSD_GetState} $PP_CLOSE_CHECKBOX $0
  ${If} $0 == ${BST_CHECKED}
    StrCpy $PP_CLOSE_APP "1"
  ${Else}
    StrCpy $PP_CLOSE_APP "0"
  ${EndIf}
FunctionEnd

Function un.onInit
  SetShellVarContext all
  SetRegView 64
FunctionEnd

; Ask the running app to close, then force it only if it is still there.
Function CloseRunningApp
  DetailPrint "Checking for a running Power Peasant..."
  nsExec::ExecToStack 'cmd /C tasklist /FI "IMAGENAME eq PowerPeasant.exe" /NH | findstr /I /C:"PowerPeasant.exe" >NUL'
  Pop $0
  Pop $1
  StrCmp $0 "0" 0 pp_app_not_running
  DetailPrint "Closing the running Power Peasant..."
  nsExec::ExecToStack 'taskkill /IM "PowerPeasant.exe" /T'
  Pop $0
  Pop $1
  StrCpy $2 0
  ${While} $2 < 12
    Sleep 500
    nsExec::ExecToStack 'cmd /C tasklist /FI "IMAGENAME eq PowerPeasant.exe" /NH | findstr /I /C:"PowerPeasant.exe" >NUL'
    Pop $0
    Pop $1
    StrCmp $0 "0" 0 pp_app_closed
    IntOp $2 $2 + 1
  ${EndWhile}
  DetailPrint "Power Peasant did not close; stopping it forcibly."
  nsExec::ExecToStack 'taskkill /F /IM "PowerPeasant.exe" /T'
  Pop $0
  Pop $1
  Sleep 1000
  nsExec::ExecToStack 'cmd /C tasklist /FI "IMAGENAME eq PowerPeasant.exe" /NH | findstr /I /C:"PowerPeasant.exe" >NUL'
  Pop $0
  Pop $1
  StrCmp $0 "0" 0 pp_app_closed
  DetailPrint "Warning: Power Peasant is still running at $INSTDIR\PowerPeasant.exe"
  Goto pp_app_closed
  pp_app_not_running:
    DetailPrint "Power Peasant is not running."
  pp_app_closed:
FunctionEnd

Function .onInstSuccess
  IfSilent 0 pp_run_done
  StrCmp $PP_RUN_SILENT "1" 0 pp_run_done
  Exec '"$INSTDIR\PowerPeasant.exe"'
  pp_run_done:
FunctionEnd

Section "Power Peasant" SecMain
  ${If} $PP_CLOSE_APP == "1"
    Call CloseRunningApp
  ${EndIf}
  SetOutPath "$INSTDIR"
  File /r "${PP_SOURCE}\*.*"
  ; The wizard shows a short GPL notice; ship the full license next to the exe.
  File "/oname=LICENSE.txt" "${PP_LICENSE_FULL}"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  ; Runtime data (history, config, WebView2 profile) lives in data\ next to the
  ; exe, so it must stay writable when the app is installed in Program Files.
  CreateDirectory "$INSTDIR\data"
  nsExec::ExecToLog 'icacls "$INSTDIR\data" /grant *S-1-5-32-545:(OI)(CI)M'
  Pop $0
  StrCmp $0 "0" +2
    DetailPrint "Warning: could not grant write access to $INSTDIR\data (code $0)"

  ; Older builds wrote their uninstall entry to the 32-bit registry view.
  SetRegView 32
  DeleteRegKey HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant"
  DeleteRegKey HKLM "Software\PowerPeasant"
  SetRegView 64

  CreateDirectory "$SMPROGRAMS\Power Peasant"
  CreateShortcut "$SMPROGRAMS\Power Peasant\Power Peasant.lnk" "$INSTDIR\PowerPeasant.exe"
  CreateShortcut "$SMPROGRAMS\Power Peasant\Uninstall.lnk" "$INSTDIR\Uninstall.exe"
  CreateShortcut "$DESKTOP\Power Peasant.lnk" "$INSTDIR\PowerPeasant.exe"

  WriteRegStr HKLM "Software\PowerPeasant" "InstallDir" "$INSTDIR"
  WriteRegStr HKLM "Software\PowerPeasant" "Version" "${PP_BUILD}"

  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" \
                   "DisplayName" "Power Peasant"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" \
                   "DisplayVersion" "${PP_BUILD}"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" \
                   "Publisher" "moleculafree"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" \
                   "DisplayIcon" "$INSTDIR\PowerPeasant.exe"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" \
                   "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" \
                   "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" \
                   "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" "NoModify" 1
  WriteRegDWORD HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" "NoRepair" 1

  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant" \
                     "EstimatedSize" "$0"
SectionEnd

Function un.CloseRunningApp
  nsExec::ExecToStack 'taskkill /IM "PowerPeasant.exe" /T'
  Pop $0
  Pop $1
  Sleep 2000
  nsExec::ExecToStack 'taskkill /F /IM "PowerPeasant.exe" /T'
  Pop $0
  Pop $1
  Sleep 1000
FunctionEnd

Section "Uninstall"
  Call un.CloseRunningApp
  Delete "$DESKTOP\Power Peasant.lnk"
  Delete "$SMPROGRAMS\Power Peasant\Power Peasant.lnk"
  Delete "$SMPROGRAMS\Power Peasant\Uninstall.lnk"
  RMDir "$SMPROGRAMS\Power Peasant"

  ; targeted deletes, never RMDir /r on the whole install dir
  RMDir /r "$INSTDIR\_internal"
  RMDir /r "$INSTDIR\assets"
  Delete "$INSTDIR\PowerPeasant.exe"
  Delete "$INSTDIR\README.txt"
  Delete "$INSTDIR\LICENSE.txt"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$INSTDIR\*.*"

  ; history/settings (and the WebView2 profile) live in data\; ask before deleting
  IfSilent keep_data
  MessageBox MB_YESNO|MB_ICONQUESTION "Delete history and settings in $INSTDIR\data as well?" IDNO keep_data
  RMDir /r "$INSTDIR\data"
  keep_data:
  RMDir "$INSTDIR"

  ; remove both registry views: older builds used the 32-bit one
  DeleteRegKey HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant"
  DeleteRegKey HKLM "Software\PowerPeasant"
  SetRegView 32
  DeleteRegKey HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PowerPeasant"
  DeleteRegKey HKLM "Software\PowerPeasant"
SectionEnd
