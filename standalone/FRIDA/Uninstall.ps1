#Requires -Version 5.1
<#
.SYNOPSIS
  Uninstaller for FRIDA (Flow Review Item Download Assistant) standalone Windows install.

.DESCRIPTION
  Purpose:
    Removes the installed program directory (%LOCALAPPDATA%\Programs\FRIDA and
    any legacy %LOCALAPPDATA%\Programs\FlowReviewDownloader directory) as well
    as FRIDA and legacy Desktop/Start Menu shortcuts while preserving user
    settings and logs under %LOCALAPPDATA%\FRIDA.

  Connections:
    - Invoked by standalone/FRIDA/Uninstall.bat.
    - Reverses the program files and shortcuts created by Install.ps1.
#>
[CmdletBinding()]
param()

# Resolve installed program folders and Desktop / Start Menu shortcut paths (FRIDA + legacy).
$ErrorActionPreference = "Stop"
$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FRIDA"
$LegacyInstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FlowReviewDownloader"
$desktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "FRIDA.lnk"
$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\FRIDA.lnk"
$legacyDesktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "Flow Review Downloader.lnk"
$legacyStartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Flow Review Downloader.lnk"

Write-Host ""
Write-Host "  FRIDA (Flow Review Item Download Assistant) - Uninstall" -ForegroundColor White
Write-Host ""

# Remove FRIDA and any legacy Desktop and Start Menu shortcuts if present.
foreach ($p in @($desktop, $startMenu, $legacyDesktop, $legacyStartMenu)) {
    if (Test-Path $p) {
        Remove-Item -Force $p
        Write-Host "  Removed shortcut: $p"
    }
}

# Remove the installed program files and private .venv directory (plus any legacy folder).
foreach ($dir in @($InstallRoot, $LegacyInstallRoot)) {
    if (Test-Path $dir) {
        Write-Host "  Removing $dir"
        Remove-Item -Recurse -Force $dir
    }
}

# Inform the user that settings and logs were intentionally preserved.
Write-Host ""
Write-Host "  FRIDA program removed."
Write-Host "  Settings/logs (kept): $env:LOCALAPPDATA\FRIDA"
Write-Host "  Delete that folder too if you want a full wipe."
Write-Host ""
