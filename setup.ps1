#Requires -Version 5.1
<#
.SYNOPSIS
  Repeatable environment setup for Flow Review Downloader (Windows).

.DESCRIPTION
  Detects a compatible Python 3.11+ interpreter, creates .venv in the repo root,
  and installs pinned requirements. Offers official Python installation via winget
  only with explicit consent. Does not alter global site-packages.
#>
[CmdletBinding()]
param(
    [switch]$SkipPythonInstallPrompt,
    [switch]$ForceRecreateVenv
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Write-Info($msg) { Write-Host "[setup] $msg" -ForegroundColor Cyan }
function Write-Warn($msg) { Write-Host "[setup] $msg" -ForegroundColor Yellow }
function Write-Err($msg) { Write-Host "[setup] $msg" -ForegroundColor Red }

function Test-PythonVersion([string]$Exe) {
    try {
        $out = & $Exe -c "import sys; print('%d.%d'%sys.version_info[:2])" 2>$null
        if (-not $out) { return $false }
        $parts = $out.Trim().Split('.')
        $major = [int]$parts[0]; $minor = [int]$parts[1]
        return ($major -gt 3) -or ($major -eq 3 -and $minor -ge 11)
    } catch { return $false }
}

function Find-Python {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @("-3.13","-3.12","-3.11","-3")) {
            try {
                $p = & py $v -c "import sys; print(sys.executable)" 2>$null
                if ($p) { $candidates += $p.Trim() }
            } catch {}
        }
    }
    foreach ($name in @("python","python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { $candidates += $cmd.Source }
    }
    foreach ($c in $candidates | Select-Object -Unique) {
        if (Test-PythonVersion $c) { return $c }
    }
    return $null
}

Write-Info "Repo root: $Root"

$python = Find-Python
if (-not $python) {
    Write-Warn "No compatible Python 3.11+ interpreter found."
    if (-not $SkipPythonInstallPrompt) {
        $answer = Read-Host "Install Python 3.12 from winget (Python.Python.3.12) now? [y/N]"
        if ($answer -match '^(y|yes)$') {
            Write-Info "Installing Python.Python.3.12 via winget (publisher: Python Software Foundation)…"
            winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
            $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
                         [System.Environment]::GetEnvironmentVariable("Path","User")
            $python = Find-Python
        }
    }
    if (-not $python) {
        Write-Err "Python 3.11+ is required. Install from https://www.python.org/downloads/windows/ (enable 'Add python.exe to PATH'), then re-run setup.ps1."
        Write-Host "Manual fallback:"
        Write-Host "  py -3.12 -m venv .venv"
        Write-Host "  .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
        exit 1
    }
}

Write-Info "Using Python: $python"
& $python -c "import sys; print(sys.version)"

$venvPython = Join-Path $Root ".venv\Scripts\python.exe"
if ($ForceRecreateVenv -and (Test-Path (Join-Path $Root ".venv"))) {
    Write-Info "Removing existing .venv"
    Remove-Item -Recurse -Force (Join-Path $Root ".venv")
}

if (-not (Test-Path $venvPython)) {
    Write-Info "Creating virtual environment .venv"
    & $python -m venv (Join-Path $Root ".venv")
}

Write-Info "Upgrading pip and installing pinned requirements"
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install -r (Join-Path $Root "requirements.txt")

Write-Info "Verifying imports / Tkinter"
& $venvPython -c "import tkinter; import shotgun_api3; import keyring; import flow_review_downloader; print('OK', flow_review_downloader.__version__)"

$icon = Join-Path $Root "assets\Review_Downloader.ico"
if (-not (Test-Path $icon)) {
    Write-Warn "Icon missing: $icon — application will run without a custom icon; shortcut creation will report this."
} else {
    Write-Info "Icon present: $icon"
}

Write-Info "Setup complete. Next:"
Write-Host "  .\create_shortcut.ps1"
Write-Host "  .\launch.bat --demo"
Write-Host "  .\.venv\Scripts\python.exe -m pytest -q"
