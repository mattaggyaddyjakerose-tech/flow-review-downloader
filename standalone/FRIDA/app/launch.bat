@echo off
REM ============================================================================
REM FRIDA (Flow Review Item Download Assistant) - Installed Windows Launcher
REM Purpose:
REM   Launches the installed FRIDA GUI from the private .venv under
REM   %LOCALAPPDATA%\Programs\FRIDA without keeping a console window open when
REM   pythonw.exe is available.
REM Connections:
REM   - Copied and refreshed by standalone/FRIDA/Install.ps1.
REM   - Invokes flow_review_downloader/__main__.py via pythonw.exe or python.exe.
REM ============================================================================
setlocal

REM Resolve install folder, venv interpreters, and ensure the log folder exists.
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%"
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"
set "VENV_PYW=%ROOT%.venv\Scripts\pythonw.exe"
set "LOGDIR=%LOCALAPPDATA%\FRIDA\logs"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

REM Abort with guidance if Install.bat has not yet built the private .venv.
if not exist "%VENV_PY%" (
  echo FRIDA is not installed yet. Double-click Install.bat in the package folder.
  pause
  exit /b 1
)

REM Launch GUI silently via pythonw.exe when available, otherwise run via python.exe.
if exist "%VENV_PYW%" (
  start "" "%VENV_PYW%" -m flow_review_downloader %*
) else (
  "%VENV_PY%" -m flow_review_downloader %*
)
endlocal
