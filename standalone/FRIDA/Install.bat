@echo off
REM ============================================================================
REM FRIDA (Flow Review Item Download Assistant) - Windows Standalone Installer (v21)
REM Purpose:
REM   Double-click entry point. No console window stays open. wscript.exe
REM   runs app\scripts\run_hidden.vbs, which starts PowerShell with window
REM   style 0 before powershell.exe can draw a window. The FRIDA install
REM   dialog (YES / NO, folder, progress) is the only window. Refuses to run
REM   until the ZIP is fully extracted.
REM Connections:
REM   - Invokes standalone/FRIDA/app/scripts/run_hidden.vbs, which launches
REM     app\scripts\Install.ps1 with -STA so the folder picker can open.
REM   - Optional Python override lives in app\setup.ini (see app\setup.ini.example).
REM ============================================================================
cd /d "%~dp0"

REM Unextracted ZIP: a GUI message, not a console and not powershell.exe.
if not exist "%~dp0app\scripts\run_hidden.vbs" (
  set "ERRVBS=%TEMP%\frida-not-extracted.vbs"
  >"%ERRVBS%" echo MsgBox "FRIDA is not extracted yet. Right-click the ZIP, open Properties, check Unblock, click OK, then Extract All before running Install.", 16, "FRIDA"
  start "" wscript.exe //Nologo "%ERRVBS%"
  exit /b 1
)

REM Refresh PATH from the Windows registry so a just-installed Python is visible.
for /f "skip=2 tokens=2*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul') do set "MACHINE_PATH=%%B"
for /f "skip=2 tokens=2*" %%A in ('reg query "HKCU\Environment" /v Path 2^>nul') do set "USER_PATH=%%B"
if defined MACHINE_PATH set "PATH=%MACHINE_PATH%;%USER_PATH%;%PATH%"

REM wscript.exe is a Windows program, so this does not open a PowerShell window.
REM -STA is required for the folder browser dialog. The .bat exits immediately.
start "" wscript.exe //B //Nologo "%~dp0app\scripts\run_hidden.vbs" powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -File "%~dp0app\scripts\Install.ps1"
exit /b 0
