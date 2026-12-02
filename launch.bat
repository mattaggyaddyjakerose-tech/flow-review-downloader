@echo off
REM ============================================================================
REM FRIDA (Flow Review Item Download Assistant) - Repo Windows Launcher
REM Purpose:
REM   Launches the FRIDA desktop app from the repo-local .venv created by
REM   setup.ps1, preferring pythonw.exe so no extra console window stays open.
REM Connections:
REM   - Invokes flow_review_downloader/__main__.py via pythonw.exe or python.exe.
REM   - Targeted by create_shortcut.ps1 for Desktop shortcut execution.
REM ============================================================================
setlocal

REM Resolve repo root, venv interpreters, and ensure the per-user log directory exists.
set "ROOT=%~dp0"
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"
set "VENV_PYW=%ROOT%.venv\Scripts\pythonw.exe"
set "LOGDIR=%LOCALAPPDATA%\FRIDA\logs"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

REM Guard against launching before setup.ps1 has created the virtual environment.
if not exist "%VENV_PY%" (
  echo Virtual environment not found. Run setup.ps1 first.
  echo Expected: "%VENV_PY%"
  pause
  exit /b 1
)

REM Keep console attached when running CLI diagnostics (--diagnose).
if /I "%~1"=="--diagnose" (
  "%VENV_PY%" -m flow_review_downloader --diagnose %*
  exit /b %ERRORLEVEL%
)

REM Start the GUI via pythonw.exe (windowless) when available, else fall back to python.exe.
if exist "%VENV_PYW%" (
  start "" "%VENV_PYW%" -m flow_review_downloader %*
) else (
  "%VENV_PY%" -m flow_review_downloader %*
)
endlocal
