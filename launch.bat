@echo off
REM Flow Review Downloader — Windows launcher (no console when pythonw is available)
setlocal
set "ROOT=%~dp0"
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"
set "VENV_PYW=%ROOT%.venv\Scripts\pythonw.exe"
set "LOGDIR=%LOCALAPPDATA%\FlowReviewDownloader\logs"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

if not exist "%VENV_PY%" (
  echo Virtual environment not found. Run setup.ps1 first.
  echo Expected: "%VENV_PY%"
  pause
  exit /b 1
)

if /I "%~1"=="--diagnose" (
  "%VENV_PY%" -m flow_review_downloader --diagnose %*
  exit /b %ERRORLEVEL%
)

if exist "%VENV_PYW%" (
  start "" "%VENV_PYW%" -m flow_review_downloader %*
) else (
  "%VENV_PY%" -m flow_review_downloader %*
)
endlocal
