#Requires -Version 5.1
<#
.SYNOPSIS
  Create or update the Desktop shortcut "FRIDA.lnk" for a repo checkout.

.DESCRIPTION
  Purpose:
    Idempotently writes a Windows .lnk shortcut on the user's Desktop pointing
    at launch.bat with the repository root as working directory and the bundled
    assets\FRIDA.ico icon for FRIDA (Flow Review Item Download Assistant).

  Connections:
    - Targets launch.bat (which launches .venv\Scripts\pythonw.exe -m flow_review_downloader).
    - Uses assets\FRIDA.ico (matched by ui.apply_window_icon()).
#>
[CmdletBinding()]
param(
    [string]$InstallRoot = ""
)

# Resolve target install root, launcher script, icon path, and Desktop shortcut path.
$ErrorActionPreference = "Stop"
$Root = if ($InstallRoot) { $InstallRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
$Root = (Resolve-Path $Root).Path

$launcher = Join-Path $Root "launch.bat"
$icon = Join-Path $Root "assets\FRIDA.ico"
$desktop = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktop "FRIDA.lnk"
$legacyShortcutPath = Join-Path $desktop "Flow Review Downloader.lnk"

# Validate launcher existence and check whether the custom icon is available.
if (-not (Test-Path $launcher)) {
    throw "Launcher not found: $launcher"
}

if (-not (Test-Path $icon)) {
    Write-Warning "Supplied icon missing: $icon - shortcut will be created without a custom icon."
    $iconLocation = $null
} else {
    $iconLocation = "$icon,0"
}

# Remove any legacy "Flow Review Downloader.lnk" Desktop shortcut so only FRIDA.lnk remains.
if (Test-Path $legacyShortcutPath) {
    Remove-Item -Force $legacyShortcutPath -ErrorAction SilentlyContinue
}

# Create or overwrite the WScript.Shell .lnk shortcut pointing to launch.bat.
$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($shortcutPath)
$sc.TargetPath = $launcher
$sc.WorkingDirectory = $Root
$sc.WindowStyle = 7  # Minimized - launch.bat starts pythonw without an extra console when possible
$sc.Description = "FRIDA - Flow Review Item Download Assistant"
if ($iconLocation) {
    $sc.IconLocation = $iconLocation
}
$sc.Save()

# Report the final shortcut metadata to the user.
Write-Host "Shortcut updated: $shortcutPath"
Write-Host "  Target:  $launcher"
Write-Host "  Working: $Root"
if ($iconLocation) {
    Write-Host "  Icon:    $iconLocation"
}
