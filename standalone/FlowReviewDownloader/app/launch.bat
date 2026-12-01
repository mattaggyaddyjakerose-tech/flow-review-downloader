@echo off
REM Used after Install copies the app to LocalAppData\Programs\FlowReviewDownloader
setlocal
set "ROOT=%~dp0"
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"
set "VENV_PYW=%ROOT%.venv\Scripts\pythonw.exe"
set "LOGDIR=%LOCALAPPDATA%\FlowReviewDownloader\logs"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

if not exist "%VENV_PY%" (
  echo Not installed yet. Double-click Install.bat in the package folder.
  pause
  exit /b 1
)

if exist "%VENV_PYW%" (
  start "" "%VENV_PYW%" -m flow_review_downloader %*
) else (
  "%VENV_PY%" -m flow_review_downloader %*
)
endlocal
