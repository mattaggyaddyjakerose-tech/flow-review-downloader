@echo off
REM ============================================================================
REM Flow Review Downloader - Windows Uninstaller Wrapper
REM Purpose:
REM   Double-click wrapper that invokes Uninstall.ps1 with ExecutionPolicy Bypass
REM   and pauses afterward so the user can review removal output.
REM Connections:
REM   - Calls standalone/FlowReviewDownloader/Uninstall.ps1 in the same folder.
REM ============================================================================
title Flow Review Downloader - Uninstall
cd /d "%~dp0"

REM Run the PowerShell uninstaller and pause for user review.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Uninstall.ps1"
echo.
pause
