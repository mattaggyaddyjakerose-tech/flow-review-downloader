@echo off
title Flow Review Downloader - Install v6
cd /d "%~dp0"

echo.
echo  Flow Review Downloader
echo  ----------------------
echo  Installing like a normal Windows program...
echo.
echo  Python 3.11+ is required (3.14 is OK).
echo  To force a location, edit PythonPath.txt then rerun.
echo.

for /f "skip=2 tokens=2*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul') do set "MACHINE_PATH=%%B"
for /f "skip=2 tokens=2*" %%A in ('reg query "HKCU\Environment" /v Path 2^>nul') do set "USER_PATH=%%B"
if defined MACHINE_PATH set "PATH=%MACHINE_PATH%;%USER_PATH%;%PATH%"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1"
set "ERR=%ERRORLEVEL%"

echo.
if not "%ERR%"=="0" (
  echo  Install did not finish successfully. See messages above.
  echo  Set PythonPath.txt to your python.exe and retry.
  echo  Example:
  echo  C:\Users\mgoldman\AppData\Local\Python\pythoncore-3.14-64\python.exe
  pause
  exit /b %ERR%
)

echo  Install complete.
echo  You can close this window and use the Desktop shortcut.
echo.
pause
exit /b 0
