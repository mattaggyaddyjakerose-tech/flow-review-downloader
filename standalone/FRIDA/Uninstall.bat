@echo off
REM ============================================================================
REM FRIDA (Flow Review Item Download Assistant) - Windows Uninstaller Wrapper
REM Purpose:
REM   Double-click wrapper with no lingering console. It launches
REM   app\scripts\Uninstall.ps1 in a hidden PowerShell process so the only
REM   windows the user sees are native FRIDA dialogs. The .bat then exits.
REM Connections:
REM   - Calls standalone/FRIDA/app/scripts/Uninstall.ps1.
REM   - Shows a hidden-window error dialog if the ZIP was not extracted.
REM ============================================================================
cd /d "%~dp0"

REM Unextracted ZIP: the PowerShell uninstaller is not on disk yet.
if not exist "%~dp0app\scripts\Uninstall.ps1" (
  start "" powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.MessageBox]::Show('FRIDA is not extracted yet. Right-click the ZIP, open Properties, check Unblock, click OK, then Extract All before running Uninstall.','FRIDA',[System.Windows.Forms.MessageBoxButtons]::OK,[System.Windows.Forms.MessageBoxIcon]::Error) | Out-Null"
  exit /b 1
)

REM Start a new hidden process (not /b) so closing this console does not kill the uninstaller.
start "" powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0app\scripts\Uninstall.ps1"
exit /b 0
