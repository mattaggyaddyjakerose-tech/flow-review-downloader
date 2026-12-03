@echo off
REM ============================================================================
REM FRIDA (Flow Review Item Download Assistant) - Windows Standalone Installer (v20)
REM Purpose:
REM   Double-click entry point for Windows users. Refuses to run until the ZIP
REM   is fully extracted, refreshes Machine/User PATH, and runs
REM   app\scripts\Install.ps1 with ExecutionPolicy Bypass.
REM Connections:
REM   - Invokes standalone/FRIDA/app/scripts/Install.ps1.
REM   - Optional Python override lives in app\setup.ini (see app\setup.ini.example).
REM ============================================================================
title FRIDA - Flow Review Item Download Assistant - Install v20
cd /d "%~dp0"

REM Refuse to run from inside an unextracted ZIP (the script payload must exist).
if not exist "%~dp0app\scripts\Install.ps1" (
  echo.
  echo  FRIDA is not extracted yet.
  echo  Right-click the ZIP, open Properties, check Unblock, click OK,
  echo  then Extract All. After that, double-click Install in the FRIDA folder.
  echo.
  pause
  exit /b 1
)

REM Display FRIDA identity and the optional setup.ini override.
echo.
echo  FRIDA - Flow Review Item Download Assistant
echo  -------------------------------------------
echo  Installing like a normal Windows program...
echo.
echo  Python 3.11+ is required (3.14 is OK).
echo  If several Pythons are installed, Install picks the newest.
echo  Existing Flow Review Downloader settings and credentials carry over.
echo  Optional override: copy app\setup.ini.example to app\setup.ini
echo  and set python_exe to the full path of python.exe.
echo.

REM Refresh PATH from the Windows registry so a just-installed Python is visible.
for /f "skip=2 tokens=2*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul') do set "MACHINE_PATH=%%B"
for /f "skip=2 tokens=2*" %%A in ('reg query "HKCU\Environment" /v Path 2^>nul') do set "USER_PATH=%%B"
if defined MACHINE_PATH set "PATH=%MACHINE_PATH%;%USER_PATH%;%PATH%"

REM Run the PowerShell installer that lives under app\scripts and capture its exit code.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\scripts\Install.ps1"
set "ERR=%ERRORLEVEL%"

REM Report failure or success and pause so the user can read the installer output.
echo.
if not "%ERR%"=="0" (
  echo  Install did not finish successfully. See messages above.
  echo  Optional: create app\setup.ini with python_exe set and retry.
  pause
  exit /b %ERR%
)

echo  FRIDA install complete.
echo  You can close this window and use the FRIDA Desktop shortcut.
echo.
pause
exit /b 0
