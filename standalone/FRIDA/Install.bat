@echo off
REM ============================================================================
REM FRIDA (Flow Review Item Download Assistant) - Windows Standalone Installer (v20)
REM Purpose:
REM   Double-click entry point. No console window stays open. A hidden
REM   PowerShell process shows the FRIDA install dialog (YES / NO, folder,
REM   progress). Refuses to run until the ZIP is fully extracted.
REM Connections:
REM   - Invokes standalone/FRIDA/app/scripts/Install.ps1 with -STA so the
REM     folder picker and progress dialog can open.
REM   - Optional Python override lives in app\setup.ini (see app\setup.ini.example).
REM ============================================================================
cd /d "%~dp0"

REM Unextracted ZIP: tell the user with a dialog, not a console prompt.
if not exist "%~dp0app\scripts\Install.ps1" (
  start "" powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.MessageBox]::Show('FRIDA is not extracted yet. Right-click the ZIP, open Properties, check Unblock, click OK, then Extract All before running Install.','FRIDA',[System.Windows.Forms.MessageBoxButtons]::OK,[System.Windows.Forms.MessageBoxIcon]::Error) | Out-Null"
  exit /b 1
)

REM Refresh PATH from the Windows registry so a just-installed Python is visible.
for /f "skip=2 tokens=2*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul') do set "MACHINE_PATH=%%B"
for /f "skip=2 tokens=2*" %%A in ('reg query "HKCU\Environment" /v Path 2^>nul') do set "USER_PATH=%%B"
if defined MACHINE_PATH set "PATH=%MACHINE_PATH%;%USER_PATH%;%PATH%"

REM Start a new hidden process (not /b) so this console can exit immediately.
REM -STA is required for the folder browser dialog.
start "" powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File "%~dp0app\scripts\Install.ps1"
exit /b 0
