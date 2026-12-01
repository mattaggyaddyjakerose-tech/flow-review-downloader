@echo off
title Flow Review Downloader - Install v5
cd /d "%~dp0"

echo.
echo  Flow Review Downloader
echo  ----------------------
echo  Installing like a normal Windows program...
echo.
echo  Tip: to force a Python location, edit PythonPath.txt
echo       (see PythonPath.txt.example) then run this again.
echo.

for /f "skip=2 tokens=2*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul') do set "MACHINE_PATH=%%B"
for /f "skip=2 tokens=2*" %%A in ('reg query "HKCU\Environment" /v Path 2^>nul') do set "USER_PATH=%%B"
if defined MACHINE_PATH set "PATH=%MACHINE_PATH%;%USER_PATH%;%PATH%"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1"
set "ERR=%ERRORLEVEL%"

echo.
if not "%ERR%"=="0" (
  echo  Install did not finish successfully. See messages above.
  echo  If needed, set PythonPath.txt to your real python.exe and retry.
  pause
  exit /b %ERR%
)

echo  Install complete.
echo  You can close this window and use the Desktop shortcut.
echo.
pause
exit /b 0
