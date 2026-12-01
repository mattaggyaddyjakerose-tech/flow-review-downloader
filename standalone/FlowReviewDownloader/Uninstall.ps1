#Requires -Version 5.1
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FlowReviewDownloader"
$desktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "Flow Review Downloader.lnk"
$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Flow Review Downloader.lnk"

Write-Host ""
Write-Host "  Flow Review Downloader — Uninstall" -ForegroundColor White
Write-Host ""

foreach ($p in @($desktop, $startMenu)) {
    if (Test-Path $p) {
        Remove-Item -Force $p
        Write-Host "  Removed shortcut: $p"
    }
}

if (Test-Path $InstallRoot) {
    Write-Host "  Removing $InstallRoot"
    Remove-Item -Recurse -Force $InstallRoot
}

Write-Host ""
Write-Host "  Program removed."
Write-Host "  Settings/logs (kept): $env:LOCALAPPDATA\FlowReviewDownloader"
Write-Host "  Delete that folder too if you want a full wipe."
Write-Host ""
