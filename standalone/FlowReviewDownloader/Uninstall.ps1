#Requires -Version 5.1
<#
.SYNOPSIS
  Uninstaller for Flow Review Downloader standalone Windows installation.

.DESCRIPTION
  Purpose:
    Removes the installed program directory (%LOCALAPPDATA%\Programs\FlowReviewDownloader)
    as well as the Desktop and Start Menu shortcuts while preserving user settings
    and logs under %LOCALAPPDATA%\FlowReviewDownloader.

  Connections:
    - Invoked by standalone/FlowReviewDownloader/Uninstall.bat.
    - Reverses the program files and shortcuts created by Install.ps1.
#>
[CmdletBinding()]
param()

# Resolve installed program folder and Desktop / Start Menu shortcut paths.
$ErrorActionPreference = "Stop"
$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FlowReviewDownloader"
$desktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "Flow Review Downloader.lnk"
$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Flow Review Downloader.lnk"

Write-Host ""
Write-Host "  Flow Review Downloader - Uninstall" -ForegroundColor White
Write-Host ""

# Remove Desktop and Start Menu shortcuts if present.
foreach ($p in @($desktop, $startMenu)) {
    if (Test-Path $p) {
        Remove-Item -Force $p
        Write-Host "  Removed shortcut: $p"
    }
}

# Remove the installed program files and private .venv directory.
if (Test-Path $InstallRoot) {
    Write-Host "  Removing $InstallRoot"
    Remove-Item -Recurse -Force $InstallRoot
}

# Inform the user that settings and logs were intentionally preserved.
Write-Host ""
Write-Host "  Program removed."
Write-Host "  Settings/logs (kept): $env:LOCALAPPDATA\FlowReviewDownloader"
Write-Host "  Delete that folder too if you want a full wipe."
Write-Host ""
