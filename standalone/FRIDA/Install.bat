@echo off
REM ============================================================================
REM FRIDA (Flow Review Item Download Assistant) - Windows Standalone Installer (v17)
REM Purpose:
REM   Double-click entry point for Windows users. Refreshes Machine/User PATH
REM   from the registry and runs Install.ps1 with ExecutionPolicy Bypass.
REM Connections:
REM   - Invokes standalone/FRIDA/Install.ps1 in the same folder.
REM   - Optionally honors PythonPath.txt placed beside this file.
REM ============================================================================
title FRIDA - Flow Review Item Download Assistant - Install v17
cd /d "%~dp0"

REM Display FRIDA identity, Python 3.11+ requirements, and optional PythonPath.txt override.
echo.
echo  FRIDA - Flow Review Item Download Assistant
echo  -------------------------------------------
echo  Installing like a normal Windows program...
echo.
echo  Python 3.11+ is required (3.14 is OK).
echo  If several Pythons are installed, Install picks the newest.
echo  Existing Flow Review Downloader settings and credentials carry over.
echo  Optional override: create PythonPath.txt next to this file
echo  with one line = full path to the python.exe you want.
echo.

REM Refresh PATH from Windows registry so recently installed Pythons are visible immediately.
for /f "skip=2 tokens=2*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul') do set "MACHINE_PATH=%%B"
for /f "skip=2 tokens=2*" %%A in ('reg query "HKCU\Environment" /v Path 2^>nul') do set "USER_PATH=%%B"
if defined MACHINE_PATH set "PATH=%MACHINE_PATH%;%USER_PATH%;%PATH%"

REM Run the main PowerShell installer and capture its exit code.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1"
set "ERR=%ERRORLEVEL%"

REM Report failure or success clearly and pause so the user can read any output.
echo.
if not "%ERR%"=="0" (
  echo  Install did not finish successfully. See messages above.
  echo  Optional: create PythonPath.txt with your python.exe path and retry.
  pause
  exit /b %ERR%
)

echo  FRIDA install complete.
echo  You can close this window and use the FRIDA Desktop shortcut.
echo.
pause
exit /b 0
