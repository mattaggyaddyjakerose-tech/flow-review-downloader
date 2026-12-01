#Requires -Version 5.1
<#
.SYNOPSIS
  One-click install of Flow Review Downloader for Windows.

  NOTE: Keep this file ASCII-only. Windows PowerShell 5.1 mis-parses UTF-8
  punctuation when the script has no BOM.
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

function Refresh-ProcessPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $machine) { $machine = "" }
    if (-not $user) { $user = "" }
    $env:Path = $machine + ";" + $user

    # Common Python locations often missing from PATH until a new login.
    $extra = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python314"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Launcher"),
        (Join-Path $env:ProgramFiles "Python314"),
        (Join-Path $env:ProgramFiles "Python313"),
        (Join-Path $env:ProgramFiles "Python312"),
        (Join-Path $env:ProgramFiles "Python311"),
        (Join-Path $env:ProgramFiles "Python314\Scripts"),
        (Join-Path $env:ProgramFiles "Python313\Scripts"),
        (Join-Path $env:ProgramFiles "Python312\Scripts"),
        (Join-Path $env:ProgramFiles "Python311\Scripts")
    )
    foreach ($dir in $extra) {
        if ((Test-Path $dir) -and ($env:Path -notlike ("*" + $dir + "*"))) {
            $env:Path = $dir + ";" + $env:Path
        }
    }
}

function Test-PythonVersion([string]$Exe) {
    try {
        if (-not $Exe) { return $false }
        if ($Exe -match 'WindowsApps') { return $false }
        if (-not (Test-Path -LiteralPath $Exe)) { return $false }
        $out = & $Exe -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>$null
        if (-not $out) { return $false }
        $parts = ($out | Select-Object -First 1).ToString().Trim().Split('.')
        if ($parts.Count -lt 2) { return $false }
        $major = [int]$parts[0]
        $minor = [int]$parts[1]
        return ($major -gt 3) -or ($major -eq 3 -and $minor -ge 11)
    } catch {
        return $false
    }
}

function Get-KnownPythonCandidates {
    $list = New-Object System.Collections.Generic.List[string]

    $roots = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python"),
        $env:ProgramFiles,
        ${env:ProgramFiles(x86)},
        "C:\Python312",
        "C:\Python311",
        "C:\Python313",
        "C:\Python314"
    ) | Where-Object { $_ -and (Test-Path $_) }

    foreach ($root in $roots) {
        try {
            Get-ChildItem -Path $root -Filter "python.exe" -Recurse -ErrorAction SilentlyContinue |
                Where-Object {
                    $_.FullName -notmatch 'WindowsApps' -and
                    $_.FullName -notmatch '\\Lib\\' -and
                    $_.FullName -notmatch '\\Scripts\\'
                } |
                ForEach-Object { [void]$list.Add($_.FullName) }
        } catch {}
    }

    $launcher = Join-Path $env:LOCALAPPDATA "Programs\Python\Launcher\py.exe"
    if (Test-Path $launcher) { [void]$list.Add($launcher) }

    return $list
}

function Find-Python {
    Refresh-ProcessPath
    $candidates = New-Object System.Collections.Generic.List[string]

    # 1) py launcher versions
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd -and $pyCmd.Source -notmatch 'WindowsApps') {
        foreach ($v in @("-3.14", "-3.13", "-3.12", "-3.11", "-3")) {
            try {
                $p = & py $v -c 'import sys; print(sys.executable)' 2>$null
                if ($p) { [void]$candidates.Add(($p | Select-Object -First 1).ToString().Trim()) }
            } catch {}
        }
    }

    # 2) python on PATH (skip Store stubs)
    foreach ($name in @("python", "python3")) {
        $cmds = @(Get-Command $name -All -ErrorAction SilentlyContinue)
        foreach ($cmd in $cmds) {
            if ($cmd.Source -and $cmd.Source -notmatch 'WindowsApps') {
                [void]$candidates.Add($cmd.Source)
            }
        }
    }

    # 3) where.exe
    foreach ($name in @("py", "python", "python3")) {
        try {
            $lines = & where.exe $name 2>$null
            foreach ($line in @($lines)) {
                if ($line -and $line -notmatch 'WindowsApps') {
                    [void]$candidates.Add($line.Trim())
                }
            }
        } catch {}
    }

    # 4) well-known install folders (fixes winget install + same-window / next-run loops)
    foreach ($p in (Get-KnownPythonCandidates)) {
        [void]$candidates.Add($p)
    }

    foreach ($c in ($candidates | Select-Object -Unique)) {
        if ($c -match 'py\.exe$') {
            # Prefer resolving through the launcher to a real interpreter.
            try {
                $resolved = & $c -3 -c 'import sys; print(sys.executable)' 2>$null
                if ($resolved) {
                    $resolved = ($resolved | Select-Object -First 1).ToString().Trim()
                    if (Test-PythonVersion $resolved) { return $resolved }
                }
            } catch {}
            continue
        }
        if (Test-PythonVersion $c) { return $c }
    }
    return $null
}

function Ensure-Python {
    $python = Find-Python
    if ($python) { return $python }

    Write-Warn "Python 3.11+ was not found on PATH yet."
    Write-Info "Searching common install folders..."
    Start-Sleep -Seconds 1
    Refresh-ProcessPath
    $python = Find-Python
    if ($python) { return $python }

    if ($SkipPythonInstallPrompt) {
        throw "Python 3.11+ is required. Install from https://www.python.org/downloads/windows/ (check Add python.exe to PATH), then run Install.bat again."
    }

    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $winget) {
        throw "Python is missing and winget is unavailable. Install Python 3.12 from https://www.python.org/downloads/windows/ (enable Add to PATH), then run Install.bat again."
    }

    # If winget already has Python, do not ask to install again - just locate it.
    $already = $false
    try {
        $wingetList = & winget list --id Python.Python.3.12 2>$null | Out-String
        if ($wingetList -match 'Python\.Python\.3\.12') { $already = $true }
    } catch {}

    if ($already) {
        Write-Warn "Python 3.12 appears installed via winget, but was not on PATH."
        Write-Info "Retrying discovery..."
        for ($i = 1; $i -le 8; $i++) {
            Refresh-ProcessPath
            $python = Find-Python
            if ($python) { return $python }
            Start-Sleep -Seconds 2
        }
        throw "Python 3.12 seems installed, but Install cannot find python.exe. Reboot once, then run Install.bat again. If it still fails, install from https://www.python.org/downloads/windows/ and enable Add python.exe to PATH."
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
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne $null) {
        Write-Warn ("winget exit code: " + $LASTEXITCODE + " (continuing to search for python.exe)")
    }

    Write-Info "Waiting for Python to become available..."
    for ($i = 1; $i -le 15; $i++) {
        Refresh-ProcessPath
        $python = Find-Python
        if ($python) {
            Write-Ok ("Found Python after install: " + $python)
            return $python
        }
        Start-Sleep -Seconds 2
    }

    throw "Python was installed, but Install still cannot find python.exe. Close this window, reboot (or sign out/in), then run Install.bat again. Do not press Y to reinstall unless Python is truly missing."
}

function Copy-Payload {
    if (-not (Test-Path $PayloadRoot)) {
        throw "Package is incomplete - missing 'app' folder next to Install.bat."
    }
    Write-Info ("Installing files to " + $InstallRoot)
    New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null

    if (Get-Command robocopy -ErrorAction SilentlyContinue) {
        & robocopy $PayloadRoot $InstallRoot /E /XD .venv __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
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

Refresh-ProcessPath
$python = Ensure-Python
Write-Ok ("Using Python: " + $python)
& $python -c 'import sys; print("  " + sys.version.split()[0])'

# Tkinter is required for the GUI; the official Windows installer includes it.
try {
    & $python -c 'import tkinter' 2>$null
    if ($LASTEXITCODE -ne 0) { throw "tkinter missing" }
} catch {
    throw "This Python install is missing tkinter (GUI support). Uninstall the current Python, reinstall from https://www.python.org/downloads/windows/ with default options, then run Install.bat again."
}

Copy-Payload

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
if (-not (Test-Path $venvPython)) {
    throw "Failed to create .venv. Try running Install.bat as your normal user (not a broken Store Python stub)."
}

Write-Info "Installing required libraries (first time may take a minute)..."
& $venvPython -m pip install --upgrade pip | Out-Null
& $venvPython -m pip install -r (Join-Path $InstallRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "pip install failed. Check your network connection and run Install.bat again."
}
& $venvPython -c 'import tkinter, shotgun_api3, flow_review_downloader; print("  Runtime OK", flow_review_downloader.__version__)'

$appData = Join-Path $env:LOCALAPPDATA "FlowReviewDownloader"
New-Item -ItemType Directory -Force -Path $appData | Out-Null
$settingsPath = Join-Path $appData "settings.json"
if (-not (Test-Path $settingsPath)) {
    $defaultOut = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "FlowReviews"
    New-Item -ItemType Directory -Force -Path $defaultOut | Out-Null
    $settingsObj = [ordered]@{
        demo_mode       = $true
        auth_method     = "mock"
        output_root     = $defaultOut
        project_id      = 1001
        project_name    = "Demo Game"
        reviewer_id     = 42
        reviewer_name   = "Alex Reviewer"
        include_overdue = $false
        timezone        = "local"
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
