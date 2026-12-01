#Requires -Version 5.1
<#
.SYNOPSIS
  One-click install of Flow Review Downloader for Windows.
  Copies the app into %LOCALAPPDATA%\Programs\FlowReviewDownloader,
  creates a local Python venv, installs dependencies, and adds Desktop
  + Start Menu shortcuts. No GitHub or developer tools required.

  NOTE: Keep this file ASCII-only. Windows PowerShell 5.1 mis-parses UTF-8
  punctuation (em dashes, ellipses) when the script has no BOM.
#>
[CmdletBinding()]
param(
    [switch]$SkipPythonInstallPrompt,
    [switch]$NoLaunch
)

$ErrorActionPreference = "Stop"
$PackageRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PayloadRoot = Join-Path $PackageRoot "app"
$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FlowReviewDownloader"
$IconPath = Join-Path $InstallRoot "assets\Review_Downloader.ico"
$Launcher = Join-Path $InstallRoot "launch.bat"

function Write-Info([string]$msg) { Write-Host ("  " + $msg) -ForegroundColor Cyan }
function Write-Ok([string]$msg)   { Write-Host ("  " + $msg) -ForegroundColor Green }
function Write-Warn([string]$msg) { Write-Host ("  " + $msg) -ForegroundColor Yellow }
function Write-Err([string]$msg)  { Write-Host ("  " + $msg) -ForegroundColor Red }

function Test-PythonVersion([string]$Exe) {
    try {
        # Single-quoted -c payload so PowerShell does not parse Python operators.
        $out = & $Exe -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>$null
        if (-not $out) { return $false }
        $parts = $out.Trim().Split('.')
        $major = [int]$parts[0]
        $minor = [int]$parts[1]
        return ($major -gt 3) -or ($major -eq 3 -and $minor -ge 11)
    } catch {
        return $false
    }
}

function Find-Python {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @("-3.13", "-3.12", "-3.11", "-3")) {
            try {
                $p = & py $v -c 'import sys; print(sys.executable)' 2>$null
                if ($p) { $candidates += $p.Trim() }
            } catch {}
        }
    }
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { $candidates += $cmd.Source }
    }
    foreach ($c in ($candidates | Select-Object -Unique)) {
        if (Test-PythonVersion $c) { return $c }
    }
    return $null
}

function Ensure-Python {
    $python = Find-Python
    if ($python) { return $python }

    Write-Warn "Python 3.11+ was not found on this PC."
    if ($SkipPythonInstallPrompt) {
        throw "Python 3.11+ is required. Install from https://www.python.org/downloads/windows/ (check Add python.exe to PATH), then run Install.bat again."
    }

    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $winget) {
        throw "Python is missing and winget is unavailable. Install Python 3.12 from https://www.python.org/downloads/windows/ (enable Add to PATH), then run Install.bat again."
    }

    Write-Host ""
    Write-Host "  This installer can download official Python 3.12 from Microsoft winget"
    Write-Host "  (publisher: Python Software Foundation)."
    $answer = Read-Host "  Install Python 3.12 now? [Y/n]"
    if ($answer -match '^(n|no)$') {
        throw "Install cancelled. Install Python 3.12, then run Install.bat again."
    }

    Write-Info "Installing Python.Python.3.12 via winget..."
    & winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [System.Environment]::GetEnvironmentVariable("Path", "User")

    $python = Find-Python
    if (-not $python) {
        throw "Python installed, but this window cannot see it yet. Close this window, open a new one, and run Install.bat once more."
    }
    return $python
}

function Copy-Payload {
    if (-not (Test-Path $PayloadRoot)) {
        throw "Package is incomplete - missing 'app' folder next to Install.bat."
    }
    Write-Info ("Installing files to " + $InstallRoot)
    New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null

    if (Get-Command robocopy -ErrorAction SilentlyContinue) {
        & robocopy $PayloadRoot $InstallRoot /E /XD .venv __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
        # robocopy exit codes 0-7 are success
        if ($LASTEXITCODE -ge 8) {
            throw ("File copy failed (robocopy exit " + $LASTEXITCODE + ")")
        }
    } else {
        Copy-Item -Path (Join-Path $PayloadRoot "*") -Destination $InstallRoot -Recurse -Force
    }
}

function New-AppShortcut {
    param(
        [string]$ShortcutPath,
        [string]$Target,
        [string]$WorkDir,
        [string]$Icon
    )
    $dir = Split-Path -Parent $ShortcutPath
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($ShortcutPath)
    $sc.TargetPath = $Target
    $sc.WorkingDirectory = $WorkDir
    $sc.WindowStyle = 7
    $sc.Description = "Autodesk Flow Daily Review Downloader"
    if ($Icon -and (Test-Path $Icon)) {
        $sc.IconLocation = ($Icon + ",0")
    }
    $sc.Save()
}

# --- main --------------------------------------------------------------------
Write-Host ""
Write-Host "  Flow Review Downloader - Install" -ForegroundColor White
Write-Host "  ================================" -ForegroundColor White
Write-Host ""

if (-not (Test-Path (Join-Path $PayloadRoot "flow_review_downloader\main.py"))) {
    throw "Corrupt package: flow_review_downloader missing under app\"
}
if (-not (Test-Path (Join-Path $PayloadRoot "assets\Review_Downloader.ico"))) {
    Write-Warn "Icon file missing - shortcuts will use a default icon."
}

$python = Ensure-Python
Write-Ok ("Using Python: " + $python)
& $python -c 'import sys; print("  " + sys.version.split()[0])'

Copy-Payload

# Write launch.bat with an ASCII here-string (single-quoted) so %VARS% stay literal.
$launchBat = @'
@echo off
setlocal
set "ROOT=%~dp0"
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"
set "VENV_PYW=%ROOT%.venv\Scripts\pythonw.exe"
set "LOGDIR=%LOCALAPPDATA%\FlowReviewDownloader\logs"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

if not exist "%VENV_PY%" (
  echo Flow Review Downloader is not fully installed.
  echo Run Install.bat from the package folder again.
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
'@
Set-Content -Path $Launcher -Value $launchBat -Encoding ASCII

Write-Info "Creating private Python environment..."
$venvPython = Join-Path $InstallRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    & $python -m venv (Join-Path $InstallRoot ".venv")
}
Write-Info "Installing required libraries (first time may take a minute)..."
& $venvPython -m pip install --upgrade pip | Out-Null
& $venvPython -m pip install -r (Join-Path $InstallRoot "requirements.txt")
& $venvPython -c 'import tkinter, shotgun_api3, flow_review_downloader; print("  Runtime OK", flow_review_downloader.__version__)'

# Default first-run settings: demo mode on
$appData = Join-Path $env:LOCALAPPDATA "FlowReviewDownloader"
New-Item -ItemType Directory -Force -Path $appData | Out-Null
$settingsPath = Join-Path $appData "settings.json"
if (-not (Test-Path $settingsPath)) {
    $defaultOut = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "FlowReviews"
    New-Item -ItemType Directory -Force -Path $defaultOut | Out-Null
    $settingsObj = [ordered]@{
        demo_mode     = $true
        auth_method   = "mock"
        output_root   = $defaultOut
        project_id    = 1001
        project_name  = "Demo Game"
        reviewer_id   = 42
        reviewer_name = "Alex Reviewer"
        include_overdue = $false
        timezone      = "local"
    }
    $settingsObj | ConvertTo-Json -Depth 5 | Set-Content -Path $settingsPath -Encoding ASCII
    Write-Info ("Default output folder: " + $defaultOut)
}

$desktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "Flow Review Downloader.lnk"
$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Flow Review Downloader.lnk"
New-AppShortcut -ShortcutPath $desktop -Target $Launcher -WorkDir $InstallRoot -Icon $IconPath
New-AppShortcut -ShortcutPath $startMenu -Target $Launcher -WorkDir $InstallRoot -Icon $IconPath
Write-Ok "Desktop shortcut created"
Write-Ok "Start Menu shortcut created"

$stamp = Get-Date -Format o
Set-Content -Path (Join-Path $InstallRoot "INSTALLED.txt") -Value ("Installed: " + $stamp + "`r`nPackage: " + $PackageRoot) -Encoding ASCII

Write-Host ""
Write-Ok "Installation finished."
Write-Host "  Launch from the Desktop shortcut: Flow Review Downloader"
Write-Host ("  Program files: " + $InstallRoot)
Write-Host ""

if (-not $NoLaunch) {
    Write-Info "Starting the app..."
    Start-Process -FilePath $Launcher -WorkingDirectory $InstallRoot
}
