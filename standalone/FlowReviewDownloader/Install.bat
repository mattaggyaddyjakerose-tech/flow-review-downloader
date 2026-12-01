@echo off
title Flow Review Downloader - Install v10
cd /d "%~dp0"

echo.
echo  Flow Review Downloader
echo  ----------------------
echo  Installing like a normal Windows program...
echo.
echo  Python 3.11+ is required (3.14 is OK).
echo  If several Pythons are installed, Install picks the newest.
echo  Optional override: create PythonPath.txt next to this file
echo  with one line = full path to the python.exe you want.
echo.

for /f "skip=2 tokens=2*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul') do set "MACHINE_PATH=%%B"
for /f "skip=2 tokens=2*" %%A in ('reg query "HKCU\Environment" /v Path 2^>nul') do set "USER_PATH=%%B"
if defined MACHINE_PATH set "PATH=%MACHINE_PATH%;%USER_PATH%;%PATH%"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1"
set "ERR=%ERRORLEVEL%"

echo.
if not "%ERR%"=="0" (
  echo  Install did not finish successfully. See messages above.
  echo  Optional: create PythonPath.txt with your python.exe path and retry.
  pause
  exit /b %ERR%
)

echo  Install complete.
echo  You can close this window and use the Desktop shortcut.
echo.
pause
exit /b 0
