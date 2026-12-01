#Requires -Version 5.1
<#
.SYNOPSIS
  One-click install of Flow Review Downloader for Windows (v4).

  Finds an existing Python 3.11+ via PATH / registry / common folders.
  If none is usable, silently installs a private copy of official Python
  3.12.10 into this app's LocalAppData folder (includes Tcl/Tk for the GUI).

  NOTE: Keep this file ASCII-only for Windows PowerShell 5.1.
#>
[CmdletBinding()]
param(
    [switch]$SkipPythonInstallPrompt,
    [switch]$NoLaunch,
    [switch]$ForcePrivatePython
)

$ErrorActionPreference = "Stop"
$PackageRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PayloadRoot = Join-Path $PackageRoot "app"
$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FlowReviewDownloader"
$PrivatePythonDir = Join-Path $InstallRoot "runtime\python"
$PrivatePythonExe = Join-Path $PrivatePythonDir "python.exe"
$IconPath = Join-Path $InstallRoot "assets\Review_Downloader.ico"
$Launcher = Join-Path $InstallRoot "launch.bat"
$PythonInstallerUrl = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
$PythonInstallerName = "python-3.12.10-amd64.exe"

function Write-Info([string]$msg) { Write-Host ("  " + $msg) -ForegroundColor Cyan }
function Write-Ok([string]$msg)   { Write-Host ("  " + $msg) -ForegroundColor Green }
function Write-Warn([string]$msg) { Write-Host ("  " + $msg) -ForegroundColor Yellow }

function Refresh-ProcessPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $machine) { $machine = "" }
    if (-not $user) { $user = "" }
    $env:Path = $machine + ";" + $user
}

function Test-PythonVersion([string]$Exe) {
    try {
        if (-not $Exe) { return $false }
        if ($Exe -match 'WindowsApps') { return $false }
        if (-not (Test-Path -LiteralPath $Exe)) { return $false }
        $out = & $Exe -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>$null
        if (-not $out) { return $false }
        $line = ($out | Select-Object -First 1).ToString().Trim()
        $parts = $line.Split('.')
        if ($parts.Count -lt 2) { return $false }
        $major = [int]$parts[0]
        $minor = [int]$parts[1]
        return ($major -gt 3) -or ($major -eq 3 -and $minor -ge 11)
    } catch {
        return $false
    }
}

function Test-PythonHasTk([string]$Exe) {
    try {
        & $Exe -c 'import tkinter' 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Find-PythonFromRegistry {
    $roots = @(
        "HKCU:\Software\Python\PythonCore",
        "HKLM:\Software\Python\PythonCore",
        "HKLM:\Software\Wow6432Node\Python\PythonCore"
    )
    $found = New-Object System.Collections.Generic.List[string]
    foreach ($root in $roots) {
        if (-not (Test-Path $root)) { continue }
        Get-ChildItem $root -ErrorAction SilentlyContinue | ForEach-Object {
            $ip = Join-Path $_.PSPath "InstallPath"
            if (-not (Test-Path $ip)) { return }
            try {
                $props = Get-ItemProperty $ip -ErrorAction SilentlyContinue
                $exe = $null
                if ($props.ExecutablePath) { $exe = [string]$props.ExecutablePath }
                if (-not $exe) {
                    $dir = [string]$props."(default)"
                    if (-not $dir) { $dir = [string]$props.ExecutablePath }
                    if ($dir) {
                        $cand = Join-Path $dir "python.exe"
                        if (Test-Path $cand) { $exe = $cand }
                    }
                }
                if ($exe) { [void]$found.Add($exe) }
            } catch {}
        }
    }
    return $found
}

function Find-Python {
    Refresh-ProcessPath
    $candidates = New-Object System.Collections.Generic.List[string]

    # Prefer a previously installed private runtime for this app.
    if (Test-Path -LiteralPath $PrivatePythonExe) {
        [void]$candidates.Add($PrivatePythonExe)
    }

    foreach ($exe in (Find-PythonFromRegistry)) {
        [void]$candidates.Add($exe)
    }

    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd -and $pyCmd.Source -notmatch 'WindowsApps') {
        foreach ($v in @("-3.14", "-3.13", "-3.12", "-3.11", "-3")) {
            try {
                $p = & py $v -c 'import sys; print(sys.executable)' 2>$null
                if ($p) { [void]$candidates.Add(($p | Select-Object -First 1).ToString().Trim()) }
            } catch {}
        }
    }

    foreach ($name in @("python", "python3")) {
        foreach ($cmd in @(Get-Command $name -All -ErrorAction SilentlyContinue)) {
            if ($cmd.Source -and $cmd.Source -notmatch 'WindowsApps') {
                [void]$candidates.Add($cmd.Source)
            }
        }
    }

    foreach ($name in @("py", "python", "python3")) {
        try {
            foreach ($line in @(& where.exe $name 2>$null)) {
                if ($line -and $line -notmatch 'WindowsApps') {
                    [void]$candidates.Add($line.Trim())
                }
            }
        } catch {}
    }

    $guesses = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python314\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
        (Join-Path $env:ProgramFiles "Python314\python.exe"),
        (Join-Path $env:ProgramFiles "Python313\python.exe"),
        (Join-Path $env:ProgramFiles "Python312\python.exe"),
        (Join-Path $env:ProgramFiles "Python311\python.exe"),
        "C:\Python312\python.exe",
        "C:\Python311\python.exe"
    )
    foreach ($g in $guesses) {
        if (Test-Path -LiteralPath $g) { [void]$candidates.Add($g) }
    }

    # Shallow search under LocalAppData Programs\Python only (fast, no Program Files recurse).
    $localPyRoot = Join-Path $env:LOCALAPPDATA "Programs\Python"
    if (Test-Path $localPyRoot) {
        Get-ChildItem -Path $localPyRoot -Filter "python.exe" -Recurse -Depth 3 -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -notmatch 'WindowsApps' -and $_.FullName -notmatch '\\Scripts\\' } |
            ForEach-Object { [void]$candidates.Add($_.FullName) }
    }

    foreach ($c in ($candidates | Select-Object -Unique)) {
        if ($c -match 'py\.exe$') {
            try {
                $resolved = & $c -3 -c 'import sys; print(sys.executable)' 2>$null
                if ($resolved) {
                    $resolved = ($resolved | Select-Object -First 1).ToString().Trim()
                    if ((Test-PythonVersion $resolved) -and (Test-PythonHasTk $resolved)) {
                        return $resolved
                    }
                }
            } catch {}
            continue
        }
        if ((Test-PythonVersion $c) -and (Test-PythonHasTk $c)) {
            return $c
        }
    }
    return $null
}

function Install-PrivatePython {
    Write-Info "Installing a private Python 3.12.10 for this app (official python.org build)..."
    New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
    New-Item -ItemType Directory -Force -Path $PrivatePythonDir | Out-Null

    $tmp = Join-Path $env:TEMP $PythonInstallerName
    Write-Info ("Downloading " + $PythonInstallerUrl)
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $PythonInstallerUrl -OutFile $tmp -UseBasicParsing
    } catch {
        throw ("Could not download Python installer. Check internet access. Details: " + $_.Exception.Message)
    }
    if (-not (Test-Path $tmp)) {
        throw "Python installer download failed (file missing)."
    }

    # Quiet install into our private folder, with Tcl/Tk, no PATH changes required.
    $args = @(
        "/quiet",
        "InstallAllUsers=0",
        ("TargetDir=" + $PrivatePythonDir),
        "PrependPath=0",
        "Include_launcher=0",
        "InstallLauncherAllUsers=0",
        "Include_pip=1",
        "Include_tcltk=1",
        "Include_test=0",
        "Include_doc=0",
        "AssociateFiles=0",
        "Shortcuts=0",
        "SimpleInstall=1"
    )
    Write-Info ("Running silent installer into " + $PrivatePythonDir)
    $p = Start-Process -FilePath $tmp -ArgumentList $args -Wait -PassThru
    if ($p.ExitCode -ne 0) {
        throw ("Private Python installer failed with exit code " + $p.ExitCode)
    }

    if (-not (Test-Path -LiteralPath $PrivatePythonExe)) {
        throw ("Private Python install finished but python.exe is missing at " + $PrivatePythonExe)
    }
    if (-not (Test-PythonVersion $PrivatePythonExe)) {
        throw "Private Python install is present but is not Python 3.11+."
    }
    if (-not (Test-PythonHasTk $PrivatePythonExe)) {
        throw "Private Python install is missing tkinter/GUI support."
    }
    Write-Ok ("Private Python ready: " + $PrivatePythonExe)
    return $PrivatePythonExe
}

function Ensure-Python {
    if (-not $ForcePrivatePython) {
        Write-Info "Looking for Python 3.11+ (PATH, registry, common folders)..."
        $python = Find-Python
        if ($python) { return $python }
        Write-Warn "No usable system Python with tkinter was found."
    }

    if ($SkipPythonInstallPrompt -and -not $ForcePrivatePython) {
        throw "Python 3.11+ with tkinter is required."
    }

    Write-Host ""
    Write-Host "  This app will install its own private Python 3.12.10 under:"
    Write-Host ("  " + $PrivatePythonDir)
    Write-Host "  (official python.org build, includes GUI support; does not require PATH)"
    if (-not $ForcePrivatePython) {
        $answer = Read-Host "  Continue? [Y/n]"
        if ($answer -match '^(n|no)$') {
            throw "Install cancelled."
        }
    }
    return (Install-PrivatePython)
}

function Copy-Payload {
    if (-not (Test-Path $PayloadRoot)) {
        throw "Package is incomplete - missing 'app' folder next to Install.bat."
    }
    Write-Info ("Installing app files to " + $InstallRoot)
    New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null

    if (Get-Command robocopy -ErrorAction SilentlyContinue) {
        # Do not use /MIR so private runtime\python is preserved.
        & robocopy $PayloadRoot $InstallRoot /E /XD .venv __pycache__ runtime /XF *.pyc /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
        if ($LASTEXITCODE -ge 8) {
            throw ("File copy failed (robocopy exit " + $LASTEXITCODE + ")")
        }
    } else {
        Get-ChildItem -Path $PayloadRoot | ForEach-Object {
            Copy-Item -Path $_.FullName -Destination $InstallRoot -Recurse -Force
        }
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
Write-Host "  Flow Review Downloader - Install (v4)" -ForegroundColor White
Write-Host "  =====================================" -ForegroundColor White
Write-Host ""

if (-not (Test-Path (Join-Path $PayloadRoot "flow_review_downloader\main.py"))) {
    throw "Corrupt package: flow_review_downloader missing under app\"
}
if (-not (Test-Path (Join-Path $PayloadRoot "assets\Review_Downloader.ico"))) {
    Write-Warn "Icon file missing - shortcuts will use a default icon."
}

New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null

$python = Ensure-Python
Write-Ok ("Using Python: " + $python)
& $python -c 'import sys; print("  " + sys.version.split()[0])'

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

Write-Info "Creating private Python environment (.venv)..."
$venvDir = Join-Path $InstallRoot ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
if (Test-Path $venvDir) {
    # Recreate if it was built with a missing/broken interpreter.
    try {
        if (-not (Test-PythonVersion $venvPython)) {
            Remove-Item -Recurse -Force $venvDir
        }
    } catch {
        Remove-Item -Recurse -Force $venvDir -ErrorAction SilentlyContinue
    }
}
if (-not (Test-Path $venvPython)) {
    & $python -m venv $venvDir
}
if (-not (Test-Path $venvPython)) {
    throw "Failed to create .venv."
}

Write-Info "Installing required libraries (first time may take a minute)..."
& $venvPython -m pip install --upgrade pip | Out-Null
& $venvPython -m pip install -r (Join-Path $InstallRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "pip install failed. Check your network connection and run Install.bat again."
}
& $venvPython -c 'import tkinter, shotgun_api3, flow_review_downloader; print("  Runtime OK", flow_review_downloader.__version__)'
if ($LASTEXITCODE -ne 0) {
    throw "Runtime import check failed."
}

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
Set-Content -Path (Join-Path $InstallRoot "INSTALLED.txt") -Value ("Installed: " + $stamp + "`r`nPackage: " + $PackageRoot + "`r`nPython: " + $python) -Encoding ASCII

Write-Host ""
Write-Ok "Installation finished."
Write-Host "  Launch from the Desktop shortcut: Flow Review Downloader"
Write-Host ("  Program files: " + $InstallRoot)
Write-Host ""

if (-not $NoLaunch) {
    Write-Info "Starting the app..."
    Start-Process -FilePath $Launcher -WorkingDirectory $InstallRoot
}
