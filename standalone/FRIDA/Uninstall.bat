@echo off
REM ============================================================================
REM FRIDA (Flow Review Item Download Assistant) - Windows Uninstaller Wrapper
REM Purpose:
REM   Double-click wrapper with no lingering console and no PowerShell flash.
REM   wscript.exe runs app\scripts\run_hidden.vbs, which starts the uninstaller
REM   with window style 0. The only windows are native FRIDA dialogs.
REM Connections:
REM   - Calls standalone/FRIDA/app/scripts/run_hidden.vbs, which launches
REM     app\scripts\Uninstall.ps1.
REM   - Shows a script dialog if the ZIP was not extracted.
REM ============================================================================
cd /d "%~dp0"

REM Unextracted ZIP: the hidden launcher is not on disk yet.
if not exist "%~dp0app\scripts\run_hidden.vbs" (
  set "ERRVBS=%TEMP%\frida-not-extracted.vbs"
  >"%ERRVBS%" echo MsgBox "FRIDA is not extracted yet. Right-click the ZIP, open Properties, check Unblock, click OK, then Extract All before running Uninstall.", 16, "FRIDA"
  start "" wscript.exe //Nologo "%ERRVBS%"
  exit /b 1
)

REM Start wscript and exit. Do not launch powershell.exe from this console.
start "" wscript.exe //B //Nologo "%~dp0app\scripts\run_hidden.vbs" powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -File "%~dp0app\scripts\Uninstall.ps1"
exit /b 0
