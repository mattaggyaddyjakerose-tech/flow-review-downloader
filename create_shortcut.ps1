#Requires -Version 5.1
<#
.SYNOPSIS
  Create or update the desktop shortcut "Flow Review Downloader.lnk".

.DESCRIPTION
  Idempotent. Targets launch.bat with working directory = repo root and
  IconLocation = absolute path to assets\Review_Downloader.ico, index 0.
#>
[CmdletBinding()]
param(
    [string]$InstallRoot = ""
)

$ErrorActionPreference = "Stop"
$Root = if ($InstallRoot) { $InstallRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
$Root = (Resolve-Path $Root).Path

$launcher = Join-Path $Root "launch.bat"
$icon = Join-Path $Root "assets\Review_Downloader.ico"
$desktop = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktop "Flow Review Downloader.lnk"

if (-not (Test-Path $launcher)) {
    throw "Launcher not found: $launcher"
}

if (-not (Test-Path $icon)) {
    Write-Warning "Supplied icon missing: $icon — shortcut will be created without a custom icon."
    $iconLocation = $null
} else {
    $iconLocation = "$icon,0"
}

$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($shortcutPath)
$sc.TargetPath = $launcher
$sc.WorkingDirectory = $Root
$sc.WindowStyle = 7  # Minimized — launch.bat starts pythonw without an extra console when possible
$sc.Description = "Autodesk Flow Daily Review Downloader"
if ($iconLocation) {
    $sc.IconLocation = $iconLocation
}
$sc.Save()

Write-Host "Shortcut updated: $shortcutPath"
Write-Host "  Target:  $launcher"
Write-Host "  Working: $Root"
if ($iconLocation) {
    Write-Host "  Icon:    $iconLocation"
}
