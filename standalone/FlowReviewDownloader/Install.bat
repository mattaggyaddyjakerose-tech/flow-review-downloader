@echo off
title Flow Review Downloader — Install
cd /d "%~dp0"

echo.
echo  Flow Review Downloader
echo  ----------------------
echo  Installing like a normal Windows program...
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1"
set "ERR=%ERRORLEVEL%"

echo.
if not "%ERR%"=="0" (
  echo  Install did not finish successfully. See messages above.
  pause
  exit /b %ERR%
)

echo  Install complete.
echo  You can close this window and use the Desktop shortcut.
echo.
pause
exit /b 0
