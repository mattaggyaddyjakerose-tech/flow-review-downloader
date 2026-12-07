#Requires -Version 5.1
<#
.SYNOPSIS
  Windows GUI installer for FRIDA - Flow Review Item Download Assistant (v33).

.DESCRIPTION
  Purpose:
    Shows a native dialog: Install FRIDA, YES or NO, then a folder picker
    (default %LOCALAPPDATA%\Programs\FRIDA) and a progress bar. Installs
    FRIDA with an existing workstation Python 3.11+ interpreter (including
    3.14), creates a private .venv, installs pinned dependencies, writes a
    .pth bridge, transparently migrates existing FlowReviewDownloader
    settings/profile, creates FRIDA Desktop and Start Menu shortcuts with
    assets\FRIDA.ico, registers an uninstaller, and launches FRIDA.
    When no usable Python is found, the same dialog lets the user browse to
    python.exe or open the official Windows download. Try again searches
    again without closing the installer.
    Pass -Console to keep the older text-only path (no dialog).

  Connections:
    - Invoked by standalone/FRIDA/Install.vbs via app\scripts\Install.ps1.
    - Copies payload from standalone/FRIDA/app/ (flow_review_downloader/,
      assets/, fixtures/, requirements.txt). Skips scripts\, setup.ini,
      and setup.ini.example so those stay in the extracted package only.
    - Reads optional app\setup.ini (python_exe = ... or a bare path), then a
      legacy PythonPath.txt next to Install.bat, then FLOW_REVIEW_PYTHON,
      before auto-detecting workstation Python.
    - Removed cleanly by standalone/FRIDA/app/scripts/Uninstall.ps1.

  NOTE: Keep this file strictly ASCII-only for Windows PowerShell 5.1 compatibility.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "",
    [string]$Destination = "",
    [switch]$NoLaunch,
    [switch]$Console
)

# Write the failure, show a dialog, then mark it shown so the VBS launcher stays quiet.
function Save-FridaFailure {
    param(
        [Parameter(Mandatory = $true)]$Failure,
        [Parameter(Mandatory = $true)][string]$LogFileName
    )
    $message = "FRIDA failed."
    $detail = $message
    $stack = ""
    try { if ($Failure.Exception.Message) { $message = [string]$Failure.Exception.Message } } catch {}
    try { if ($Failure.Exception) { $detail = $Failure.Exception.ToString() } } catch { $detail = $message }
    try { $stack = [string]$Failure.ScriptStackTrace } catch { $stack = "" }
    $dir = Join-Path $env:LOCALAPPDATA "FRIDA"
    $log = Join-Path $dir $LogFileName
    try { New-Item -ItemType Directory -Force -Path $dir | Out-Null } catch {}
    $body = (Get-Date -Format o) + "`r`n" + $message + "`r`n" + $detail + "`r`n" + $stack + "`r`n"
    try { Set-Content -LiteralPath $log -Value $body -Encoding ASCII } catch {}
    try {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
        [System.Windows.Forms.MessageBox]::Show($message + "`r`n`r`nLog: " + $log, "FRIDA") | Out-Null
        Set-Content -LiteralPath ($log + ".shown") -Value "shown" -Encoding ASCII
    } catch {}
}

# Everything below is guarded so a startup error cannot vanish with the console.
try {
# Configure strict error handling and compute package, payload, and target install paths.
# This script lives in FRIDA\app\scripts, so app\ is the payload and FRIDA\ is the package.
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PayloadRoot = Split-Path -Parent $ScriptDir
$PackageRoot = Split-Path -Parent $PayloadRoot
$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FRIDA"
if ($Destination) { $InstallRoot = $Destination }
$script:OnProgress = $null
$script:InstallRunning = $false
$LegacyInstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FlowReviewDownloader"
# Launcher and icon are rebound in Set-FridaInstallLocation after the chosen folder is known.
$IconPath = ""
$Launcher = ""
$SetupIniFile = Join-Path $PayloadRoot "setup.ini"
$LegacyPythonPathFile = Join-Path $PackageRoot "PythonPath.txt"

# Colored console status helpers for consistent installer output.
function Write-Info([string]$msg) { Write-Host ("  " + $msg) -ForegroundColor Cyan }
function Write-Ok([string]$msg)   { Write-Host ("  " + $msg) -ForegroundColor Green }
function Write-Warn([string]$msg) { Write-Host ("  " + $msg) -ForegroundColor Yellow }

# Reload Machine and User PATH from the Windows registry into this PowerShell process.
function Refresh-ProcessPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $machine) { $machine = "" }
    if (-not $user) { $user = "" }
    $env:Path = $machine + ";" + $user
}

# Quote one process argument for ProcessStartInfo.Arguments.
function Format-ProcessArgument {
    param([string]$Text)
    if ($null -eq $Text) { return '""' }
    if ($Text.IndexOfAny([char[]]@(' ', '"', "`t")) -ge 0) {
        return '"' + ($Text.Replace('"', '\"')) + '"'
    }
    return $Text
}

# Run a console program with CreateNoWindow so install steps never flash a console.
# References: Invoke-PythonCapture, Copy-Payload, Ensure-Python, Invoke-FridaInstall.
function Invoke-HiddenCommand {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [string]$WorkingDirectory = ""
    )
    $result = [ordered]@{
        ExitCode = -1
        StdOut   = ""
        StdErr   = ""
    }
    $proc = $null
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $FilePath
        $quoted = @()
        foreach ($arg in $ArgumentList) {
            $quoted += (Format-ProcessArgument ([string]$arg))
        }
        $psi.Arguments = ($quoted -join " ")
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        if ($WorkingDirectory -and (Test-Path -LiteralPath $WorkingDirectory)) {
            $psi.WorkingDirectory = $WorkingDirectory
        }
        $proc = New-Object System.Diagnostics.Process
        $proc.StartInfo = $psi
        [void]$proc.Start()
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        $proc.WaitForExit()
        $result.ExitCode = $proc.ExitCode
        $result.StdOut = [string]$outTask.Result
        $result.StdErr = [string]$errTask.Result
        $global:LASTEXITCODE = $proc.ExitCode
    } catch {
        $result.StdErr = $_.Exception.Message
    } finally {
        if ($proc) { $proc.Dispose() }
    }
    return [pscustomobject]$result
}

# Start a program with no console window and do not wait. Used for the final FRIDA launch
# and for any helper that must not draw a console.
function Start-HiddenProcess {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string]$Arguments = "",
        [string]$WorkingDirectory = "",
        [hashtable]$Environment = $null
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $FilePath
    $psi.Arguments = $Arguments
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
    if ($WorkingDirectory) { $psi.WorkingDirectory = $WorkingDirectory }
    if ($Environment) {
        foreach ($key in $Environment.Keys) {
            $psi.EnvironmentVariables[$key] = [string]$Environment[$key]
        }
    }
    [void][System.Diagnostics.Process]::Start($psi)
}

# Execute a short Python probe via a temporary .py file and a hidden process to avoid
# PowerShell 5.1 -c quoting bugs and $ErrorActionPreference=Stop stderr traps.
function Invoke-PythonCapture {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [Parameter(Mandatory = $true)][string]$Code,
        [string]$WorkingDirectory = "",
        [int]$TimeoutSec = 20
    )
    $result = [ordered]@{
        ExitCode = -1
        StdOut   = ""
        StdErr   = ""
        Error    = ""
    }
    $codeFile = $null
    try {
        if (-not (Test-Path -LiteralPath $Exe)) {
            $result.Error = "File not found"
            return [pscustomobject]$result
        }
        $tag = [Guid]::NewGuid().ToString("N")
        $codeFile = Join-Path $env:TEMP ("frd_py_code_" + $tag + ".py")
        # Run a temp .py file so PowerShell never mangles -c quoting
        # (that bug caused: SyntaxError: '(' was never closed).
        Set-Content -LiteralPath $codeFile -Value $Code -Encoding ASCII
        $workDir = $WorkingDirectory
        if (-not $workDir) { $workDir = Split-Path -Parent $Exe }
        if (-not $workDir -or -not (Test-Path -LiteralPath $workDir)) {
            $workDir = $env:TEMP
        }
        $captured = Invoke-HiddenCommand -FilePath $Exe -ArgumentList @($codeFile) -WorkingDirectory $workDir
        $result.ExitCode = $captured.ExitCode
        $result.StdOut = $captured.StdOut
        $result.StdErr = $captured.StdErr
    } catch {
        $result.Error = $_.Exception.Message
    } finally {
        foreach ($f in @($codeFile)) {
            if ($f -and (Test-Path -LiteralPath $f)) {
                Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue
            }
        }
    }
    return [pscustomobject]$result
}

# Convert a dotted version label (e.g. "3.14.0") into an integer rank for newest-first sorting.
function Convert-VersionToNumber([string]$Label) {
    if (-not $Label) { return 0 }
    $parts = $Label.Split('.')
    $maj = 0; $min = 0; $pat = 0
    if ($parts.Count -ge 1) { [void][int]::TryParse($parts[0], [ref]$maj) }
    if ($parts.Count -ge 2) { [void][int]::TryParse($parts[1], [ref]$min) }
    if ($parts.Count -ge 3) { [void][int]::TryParse($parts[2], [ref]$pat) }
    return (($maj * 1000000) + ($min * 1000) + $pat)
}

# Query a candidate python.exe for its "major.minor.patch" version string.
function Get-PythonVersionLabel([string]$Exe) {
    # Avoid % formatting (cmd-style env expansion risk) and PS stderr traps.
    $r = Invoke-PythonCapture -Exe $Exe -Code "import sys; print(str(sys.version_info[0])+'.'+str(sys.version_info[1])+'.'+str(sys.version_info[2]))"
    if ($r.Error) { return "" }
    if ($r.ExitCode -ne 0) { return "" }
    $line = ($r.StdOut -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1)
    if ($line) { return $line.Trim() }
    return ""
}

# Return human-readable diagnostics explaining why a candidate python.exe succeeded or failed to run.
function Get-PythonProbeDetail([string]$Exe) {
    $r = Invoke-PythonCapture -Exe $Exe -Code "import sys; print(str(sys.version_info[0])+'.'+str(sys.version_info[1])+'.'+str(sys.version_info[2]))"
    if ($r.Error) { return ("launch error: " + $r.Error) }
    if ($r.ExitCode -ne 0) {
        $err = ($r.StdErr | Out-String).Trim()
        if (-not $err) { $err = ($r.StdOut | Out-String).Trim() }
        if (-not $err) { $err = ("exit code " + $r.ExitCode) }
        return $err
    }
    $line = ($r.StdOut -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1)
    if ($line) { return ("ran OK, version " + $line.Trim()) }
    return "ran but produced no version output"
}

# Verify a candidate interpreter is not a WindowsApps stub and reports Python 3.11 or newer.
function Test-PythonVersion([string]$Exe) {
    try {
        if (-not $Exe) { return $false }
        if ($Exe -match 'WindowsApps') { return $false }
        if (-not (Test-Path -LiteralPath $Exe)) { return $false }
        $label = Get-PythonVersionLabel $Exe
        if (-not $label) { return $false }
        $parts = $label.Split('.')
        if ($parts.Count -lt 2) { return $false }
        $major = [int]$parts[0]
        $minor = [int]$parts[1]
        return ($major -gt 3) -or ($major -eq 3 -and $minor -ge 11)
    } catch {
        return $false
    }
}

# Verify a candidate python.exe includes Tkinter (required for the desktop GUI).
function Test-PythonHasTk([string]$Exe) {
    $r = Invoke-PythonCapture -Exe $Exe -Code "import tkinter; print('TK_OK')"
    if ($r.Error) { return $false }
    return (($r.StdOut + $r.StdErr) -match 'TK_OK')
}

# Normalize a user-supplied file or folder path into a concrete python.exe path if it exists.
function Resolve-PythonCandidate([string]$PathOrDir) {
    if (-not $PathOrDir) { return $null }
    $p = $PathOrDir.Trim().Trim('"')
    if (-not $p) { return $null }
    if (Test-Path -LiteralPath $p -PathType Container) {
        $exe = Join-Path $p "python.exe"
        if (Test-Path -LiteralPath $exe) { return $exe }
        return $null
    }
    if (Test-Path -LiteralPath $p -PathType Leaf) { return $p }
    return $null
}

# Validate a chosen python.exe against existence, non-stub, Python 3.11+, and Tkinter checks.
function Assert-UsablePython([string]$Exe) {
    if (-not $Exe) { throw "No python.exe path provided." }
    if ($Exe -match 'WindowsApps') {
        throw "That path is the Windows Store Python stub (WindowsApps), which is not usable. Choose the real python.exe under Local\Python\ or Local\Programs\Python\..."
    }
    if (-not (Test-Path -LiteralPath $Exe)) {
        throw ("File not found: " + $Exe)
    }
    if (-not (Test-PythonVersion $Exe)) {
        $label = Get-PythonVersionLabel $Exe
        if ($label) {
            throw ("Need Python 3.11 or newer (3.12/3.13/3.14 OK). This one reports: " + $label)
        }
        $detail = Get-PythonProbeDetail $Exe
        throw ("Could not run that python.exe (need 3.11+): " + $Exe + "`r`n  Detail: " + $detail)
    }
    if (-not (Test-PythonHasTk $Exe)) {
        throw ("That Python cannot open windows. Its installer left out the window tools (tcl/tk and IDLE).`r`nRun the official Python installer again, choose Modify, and turn tcl/tk and IDLE on. Or pick another python.exe.`r`n" + $Exe)
    }
    return $Exe
}

# Enumerate installed Python interpreters registered under HKCU/HKLM PythonCore registry keys.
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

# Gather deduplicated python.exe candidates from registry, py launcher, PATH, and standard Windows install trees.
function Get-PythonCandidates {
    Refresh-ProcessPath
    $candidates = New-Object System.Collections.Generic.List[string]

    foreach ($exe in (Find-PythonFromRegistry)) { [void]$candidates.Add($exe) }

    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd -and $pyCmd.Source -notmatch 'WindowsApps') {
        foreach ($v in @("-3.14", "-3.13", "-3.12", "-3.11", "-3")) {
            try {
                $probe = Invoke-HiddenCommand -FilePath $pyCmd.Source -ArgumentList @($v, "-c", "import sys; print(sys.executable)")
                $line = (($probe.StdOut -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1))
                if ($line) { [void]$candidates.Add($line.ToString().Trim()) }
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
            $whereExe = Join-Path $env:SystemRoot "System32\where.exe"
            $found = Invoke-HiddenCommand -FilePath $whereExe -ArgumentList @($name)
            foreach ($line in @($found.StdOut -split "`r?`n")) {
                if ($line -and $line -notmatch 'WindowsApps') {
                    [void]$candidates.Add($line.Trim())
                }
            }
        } catch {}
    }

    $guesses = @(
        (Join-Path $env:LOCALAPPDATA "Python\pythoncore-3.14-64\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Python\pythoncore-3.13-64\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Python\pythoncore-3.12-64\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Python\pythoncore-3.11-64\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python314\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
        (Join-Path $env:ProgramFiles "Python314\python.exe"),
        (Join-Path $env:ProgramFiles "Python313\python.exe"),
        (Join-Path $env:ProgramFiles "Python312\python.exe"),
        (Join-Path $env:ProgramFiles "Python311\python.exe"),
        "C:\Python314\python.exe",
        "C:\Python312\python.exe",
        "C:\Python311\python.exe"
    )
    foreach ($g in $guesses) {
        if (Test-Path -LiteralPath $g) { [void]$candidates.Add($g) }
    }

    # New Windows Python layout: %LOCALAPPDATA%\Python\pythoncore-3.xx-64\
    # Legacy layout: %LOCALAPPDATA%\Programs\Python\Python3xx\
    foreach ($localPyRoot in @(
        (Join-Path $env:LOCALAPPDATA "Python"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python")
    )) {
        if (Test-Path $localPyRoot) {
            Get-ChildItem -Path $localPyRoot -Filter "python.exe" -Recurse -Depth 4 -ErrorAction SilentlyContinue |
                Where-Object { $_.FullName -notmatch 'WindowsApps' -and $_.FullName -notmatch '\\Scripts\\' } |
                ForEach-Object { [void]$candidates.Add($_.FullName) }
        }
    }

    return @($candidates | Select-Object -Unique)
}

# Print a diagnostic table showing every auto-detected Python candidate and its version/Tkinter status.
function Show-PythonDiagnostics {
    $cands = Get-PythonCandidates
    if (-not $cands -or $cands.Count -eq 0) {
        Write-Warn "Auto-detect found no python.exe candidates."
        Write-Warn "Common cause: Python is installed but not on PATH, or only the WindowsApps stub exists."
        return
    }
    Write-Info "Auto-detect candidates:"
    foreach ($c in $cands) {
        $ver = Get-PythonVersionLabel $c
        $verOk = Test-PythonVersion $c
        $tkOk = $false
        if ($verOk) { $tkOk = Test-PythonHasTk $c }
        $status = "reject"
        if ($verOk -and $tkOk) { $status = "OK" }
        elseif ($verOk -and -not $tkOk) { $status = "no window tools" }
        elseif ($c -match 'WindowsApps') { $status = "WindowsApps stub" }
        elseif (-not $ver) { $status = "cannot run" }
        else { $status = ("too old: " + $ver) }
        Write-Host ("    [" + $status + "] " + $c + $(if ($ver) { "  (" + $ver + ")" } else { "" }))
    }
}

# Read app\setup.ini. Accept "python_exe = <path>" or a single bare path line.
function Read-SetupIniPython {
    if (-not (Test-Path -LiteralPath $SetupIniFile)) { return $null }
    $lines = Get-Content -LiteralPath $SetupIniFile -ErrorAction SilentlyContinue
    foreach ($raw in $lines) {
        if ($null -eq $raw) { continue }
        $line = $raw.Trim()
        if (-not $line) { continue }
        if ($line.StartsWith("#") -or $line.StartsWith(";")) { continue }
        if ($line -match '^\s*python_exe\s*=\s*(.+)$') {
            return (Resolve-PythonCandidate $Matches[1].Trim().Trim('"'))
        }
        return (Resolve-PythonCandidate $line.Trim('"'))
    }
    return $null
}

# Read a legacy PythonPath.txt next to Install.bat (older packages). setup.ini wins when both exist.
function Read-PythonPathFile {
    if (-not (Test-Path -LiteralPath $LegacyPythonPathFile)) { return $null }
    $line = (Get-Content -LiteralPath $LegacyPythonPathFile -ErrorAction SilentlyContinue |
        Where-Object { $_ -and $_.Trim() -and (-not $_.Trim().StartsWith("#")) } |
        Select-Object -First 1)
    if (-not $line) { return $null }
    return (Resolve-PythonCandidate $line)
}

# Official Windows downloads. The full installer includes the window tools. The embeddable zip does not.
function Get-PythonDownloadUrl {
    return "https://www.python.org/downloads/windows/"
}

# Open the official Python download page in the default browser.
function Open-PythonDownloadPage {
    $url = Get-PythonDownloadUrl
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $url
        $psi.UseShellExecute = $true
        [void][System.Diagnostics.Process]::Start($psi)
        return $true
    } catch {
        Write-Warn ("Could not open the browser. Visit " + $url)
        return $false
    }
}

# Open a native Windows file picker so the user can browse directly to python.exe.
function Browse-ForPython {
    try {
        Add-Type -AssemblyName System.Windows.Forms | Out-Null
        $dlg = New-Object System.Windows.Forms.OpenFileDialog
        $dlg.Filter = "Python executable (python.exe)|python.exe|All files (*.*)|*.*"
        $dlg.Title = "Select python.exe for FRIDA"
        $dlg.CheckFileExists = $true
        $start = Join-Path $env:LOCALAPPDATA "Python"
        if (-not (Test-Path $start)) { $start = Join-Path $env:LOCALAPPDATA "Programs\Python" }
        if (Test-Path $start) { $dlg.InitialDirectory = $start }
        if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
            return $dlg.FileName
        }
    } catch {
        Write-Warn "Browse dialog unavailable in this session; paste the full path instead."
    }
    return $null
}

# Interactively prompt the user to paste or browse for python.exe and persist a valid pick to app\setup.ini.
function Prompt-ForPython {
    if (-not $Console) {
        return (Prompt-ForPythonGui)
    }
    Write-Host ""
    Write-Host "  Could not find Python 3.11 or newer that can open windows."
    Write-Host "  3.12 / 3.13 / 3.14 are all fine."
    Write-Host "  Download the full Windows installer (not the embeddable zip)."
    Write-Host "  Choose Install Now, or leave tcl/tk and IDLE checked."
    Write-Host ("  " + (Get-PythonDownloadUrl))
    Write-Host ""
    Write-Host "  Examples if Python is already installed:"
    Write-Host ("    " + (Join-Path $env:LOCALAPPDATA "Python\pythoncore-3.14-64\python.exe"))
    Write-Host ("    " + (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"))
    Write-Host "    C:\Program Files\Python312\python.exe"
    Write-Host ""
    Write-Host "  Tip: put that full path in app\setup.ini as python_exe = <path>,"
    Write-Host "  then run Install again (no prompt needed)."
    Write-Host ""

    while ($true) {
        Write-Host "  Options:"
        Write-Host "    1) Paste full path to python.exe"
        Write-Host "    2) Browse for python.exe"
        Write-Host "    3) Cancel"
        Write-Host "    4) Open the Python download page"
        Write-Host "    5) Try again (look for a Python you just installed)"
        $choice = Read-Host "  Choose [1/2/3/4/5]"
        if ($choice -eq "3" -or $choice -match '^(c|cancel)$') {
            throw "Install cancelled."
        }
        if ($choice -eq "4" -or $choice -match '^(d|download)$') {
            if (-not (Open-PythonDownloadPage)) {
                Write-Warn ("Open this page yourself: " + (Get-PythonDownloadUrl))
            }
            Write-Host "  When the Python installer finishes, choose 5."
            continue
        }
        if ($choice -eq "5" -or $choice -match '^(t|try)$') {
            $found = @(Get-UsablePythons)
            if ($found.Count -lt 1) {
                Write-Warn "Still no usable Python. Finish the installer, then choose 5 again. Or paste a path."
                continue
            }
            $picked = $found[0].Exe
            Write-Ok ("Found Python " + $found[0].Version + " at " + $picked)
        } else {
            $picked = $null
            if ($choice -eq "2" -or $choice -match '^(b|browse)$') {
                $picked = Browse-ForPython
            } else {
                $raw = Read-Host "  Full path to python.exe"
                $picked = Resolve-PythonCandidate $raw
            }
        }
        if (-not $picked) {
            Write-Warn "No file selected. Try again."
            continue
        }
        try {
            $ok = Assert-UsablePython $picked
            # Persist for the next run in app\setup.ini (never a machine path inside the zip).
            Set-Content -Path $SetupIniFile -Value ("python_exe = " + $ok) -Encoding ASCII
            Write-Ok ("Saved choice to app\setup.ini: " + $ok)
            return $ok
        } catch {
            Write-Warn $_.Exception.Message
        }
    }
}

# Python 3.11+ installs that can open windows, newest first.
# Auto-detect and Try again both use this so a fresh install is found without restarting.
function Get-UsablePythons {
    Refresh-ProcessPath
    $usable = New-Object System.Collections.Generic.List[object]
    foreach ($c in (Get-PythonCandidates)) {
        $exe = $c
        if ($c -match 'py\.exe$' -or $c -match '\\Launcher\\py\.exe$') {
            $r = Invoke-PythonCapture -Exe $c -Code "import sys; print(sys.executable)"
            if ($r.ExitCode -ne 0 -or -not $r.StdOut) { continue }
            $exe = (($r.StdOut -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1) + "").Trim()
            if (-not $exe) { continue }
        }
        if ($exe -match 'WindowsApps') { continue }
        if (-not ((Test-PythonVersion $exe) -and (Test-PythonHasTk $exe))) { continue }
        $label = Get-PythonVersionLabel $exe
        [void]$usable.Add([pscustomobject]@{
            Exe     = $exe
            Version = $label
            Rank    = (Convert-VersionToNumber $label)
        })
    }
    return @($usable | Sort-Object -Property Rank -Descending | Group-Object -Property Exe | ForEach-Object { $_.Group[0] })
}

# Resolve a usable Python 3.11+ interpreter that can open windows.
# Order: param -> app\setup.ini -> legacy PythonPath.txt -> env -> newest auto-detected -> prompt.
function Ensure-Python {
    # 1) -PythonExe argument
    if ($PythonExe) {
        $resolved = Resolve-PythonCandidate $PythonExe
        return (Assert-UsablePython $resolved)
    }

    # 2) Optional app\setup.ini (python_exe = ... or one bare path line)
    $fromIni = Read-SetupIniPython
    if ($fromIni) {
        Write-Info ("Trying app\setup.ini: " + $fromIni)
        try {
            return (Assert-UsablePython $fromIni)
        } catch {
            Write-Warn $_.Exception.Message
            Write-Warn "Ignoring app\setup.ini and continuing."
        }
    }

    # 3) Legacy PythonPath.txt next to Install.bat
    $fromFile = Read-PythonPathFile
    if ($fromFile) {
        Write-Info ("Trying legacy PythonPath.txt: " + $fromFile)
        try {
            return (Assert-UsablePython $fromFile)
        } catch {
            Write-Warn $_.Exception.Message
            Write-Warn "Ignoring PythonPath.txt and continuing with auto-detect."
        }
    }

    # 4) Environment variable
    if ($env:FLOW_REVIEW_PYTHON) {
        $fromEnv = Resolve-PythonCandidate $env:FLOW_REVIEW_PYTHON
        Write-Info ("Trying FLOW_REVIEW_PYTHON: " + $fromEnv)
        try {
            return (Assert-UsablePython $fromEnv)
        } catch {
            Write-Warn $_.Exception.Message
            Write-Warn "Ignoring FLOW_REVIEW_PYTHON and continuing with auto-detect."
        }
    }

    # 5) Auto-detect on this workstation (registry / PATH / Local\Python\...)
    Write-Info "Looking for Python 3.11 or newer that can open windows (3.14 OK)..."
    Show-PythonDiagnostics

    $usable = @(Get-UsablePythons)
    if ($usable.Count -gt 0) {
        if ($usable.Count -gt 1) {
            Write-Info ("Found " + $usable.Count + " usable Pythons; selecting newest:")
            foreach ($u in $usable) {
                Write-Host ("    " + $u.Version + "  " + $u.Exe)
            }
            Write-Info "To force a different one, set python_exe in app\setup.ini and rerun."
        }
        Write-Ok ("Auto-selected Python " + $usable[0].Version)
        return $usable[0].Exe
    }

    # 6) Ask the user. The dialog stays up so they can install Python and try again.
    Write-Warn "No auto-detected Python can open windows."
    return (Prompt-ForPython)
}

# True when the path is a whole drive (D, D:, or D:\). Those must not be install or delete targets.
function Test-FridaDriveRoot {
    param([string]$Path)
    if (-not $Path) { return $false }
    $text = $Path.Trim().Trim('"').Trim()
    if ($text -match '^[A-Za-z]$') { return $true }
    if ($text -match '^[A-Za-z]:[\\/]?$') { return $true }
    return $false
}

# Turn a typed or picked folder into a full install directory.
# Drive roots become D:\FRIDA. Other folders keep their name, including spaces.
function Resolve-FridaInstallPath {
    param([string]$Raw)
    $text = ""
    if ($null -ne $Raw) { $text = ([string]$Raw).Trim().Trim('"').Trim() }
    if (-not $text) { throw "Choose a folder." }
    if ($text -match '^[A-Za-z]$') {
        return ($text.Substring(0, 1).ToUpper() + ":\FRIDA")
    }
    if ($text -match '^[A-Za-z]:[\\/]?$') {
        return ($text.Substring(0, 1).ToUpper() + ":\FRIDA")
    }
    $candidate = $text.Replace('/', '\')
    try {
        $full = [System.IO.Path]::GetFullPath($candidate)
    } catch {
        throw "That folder path is not valid."
    }
    if ($full -match '^[A-Za-z]:\\$') {
        return ($full.Substring(0, 1).ToUpper() + ":\FRIDA")
    }
    if (($full.Length -gt 3) -and ($full.EndsWith('\') -or $full.EndsWith('/'))) {
        $full = $full.TrimEnd('\', '/')
    }
    return $full
}

# Create a folder on Windows PowerShell 5.1.
# New-Item has no -LiteralPath there (that parameter is PowerShell 7). Using it
# throws "A parameter cannot be found that matches parameter name 'LiteralPath'"
# for every destination, including the default LocalAppData\Programs\FRIDA path.
# CreateDirectory accepts spaces and nested folders that do not exist yet.
function New-FridaDirectory {
    param([string]$Path)
    if (-not $Path) { throw "Choose a folder." }
    if (Test-FridaDriveRoot $Path) {
        throw "Refusing to create a drive root."
    }
    [void][System.IO.Directory]::CreateDirectory($Path)
}

# Apply the chosen folder, create it, and point launch.bat and the icon at that folder.
# References: Invoke-FridaInstall, the Install button click handler.
function Set-FridaInstallLocation {
    param([string]$Path)
    $resolved = Resolve-FridaInstallPath $Path
    if (Test-FridaDriveRoot $resolved) {
        throw "Refusing to install FRIDA into a drive root."
    }
    $script:InstallRoot = $resolved
    $script:IconPath = Join-Path $script:InstallRoot "assets\FRIDA.ico"
    $script:Launcher = Join-Path $script:InstallRoot "launch.bat"
    New-FridaDirectory $script:InstallRoot
    if (-not (Test-Path -LiteralPath $script:InstallRoot)) {
        throw ("Could not create the install folder: " + $script:InstallRoot)
    }
}

# Copy the bundled application tree (app/) into the chosen install folder.
# scripts\, setup.ini, and setup.ini.example stay in the extracted package only.
function Copy-Payload {
    if (-not (Test-Path $PayloadRoot)) {
        throw "Package is incomplete - missing the app folder. Extract the full ZIP first."
    }
    Write-Info ("Installing app files to " + $InstallRoot)
    New-FridaDirectory $InstallRoot

    # Hidden robocopy. Same exclusions as before: /XD .venv __pycache__ runtime scripts
    $robocopy = Join-Path $env:SystemRoot "System32\robocopy.exe"
    if (Test-Path -LiteralPath $robocopy) {
        $copy = Invoke-HiddenCommand -FilePath $robocopy -ArgumentList @(
            $PayloadRoot, $InstallRoot, "/E", "/XD", ".venv", "__pycache__", "runtime", "scripts",
            "/XF", "*.pyc", "setup.ini", "setup.ini.example", "PythonPath.txt",
            "/NFL", "/NDL", "/NJH", "/NJS", "/nc", "/ns", "/np"
        )
        if ($copy.ExitCode -ge 8) {
            throw ("File copy failed (robocopy exit " + $copy.ExitCode + ")")
        }
    } else {
        Get-ChildItem -Path $PayloadRoot | Where-Object {
            $_.Name -notin @("scripts", "setup.ini", "setup.ini.example", "PythonPath.txt")
        } | ForEach-Object {
            Copy-Item -Path $_.FullName -Destination $InstallRoot -Recurse -Force
        }
    }
}

# Create or overwrite a Windows .lnk shortcut pointing to the installed interpreter/launcher with the app icon.
function New-AppShortcut {
    param(
        [string]$ShortcutPath,
        [string]$Target,
        [string]$Arguments = "",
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
    if ($Arguments) { $sc.Arguments = $Arguments }
    $sc.WorkingDirectory = $WorkDir
    $sc.WindowStyle = 1
    $sc.Description = "FRIDA - Flow Review Item Download Assistant"
    if ($Icon -and (Test-Path $Icon)) {
        $sc.IconLocation = ($Icon + ",0")
    }
    $sc.Save()
}

# Report a real install step to the console and, when the GUI is up, the progress dialog.
function Report-InstallProgress {
    param([int]$Percent, [string]$Message)
    Write-Info $Message
    if ($script:OnProgress) {
        & $script:OnProgress $Percent $Message
    }
}

# --- Main install workflow ---------------------------------------------------
# Validate payload files, select Python, copy files, build .venv, install packages, and create shortcuts.
function Invoke-FridaInstall {
Write-Host ""
Write-Host "  FRIDA - Flow Review Item Download Assistant (Install v33)" -ForegroundColor White
Write-Host "  =========================================================" -ForegroundColor White
Write-Host "  Accepts Python 3.11 or newer (3.12 / 3.13 / 3.14 OK)."
Write-Host "  Auto-detects python.exe; if several exist, picks the newest."
Write-Host ""

Report-InstallProgress 2 "Checking the FRIDA package"
if (-not (Test-Path (Join-Path $PayloadRoot "flow_review_downloader\main.py"))) {
    throw "Corrupt package: flow_review_downloader missing under app\"
}
if (-not (Test-Path (Join-Path $PayloadRoot "assets\FRIDA.ico"))) {
    Write-Warn "Icon file missing - shortcuts will use a default icon."
}

# Rebind launch.bat and the icon to the folder the user picked, then create it.
Set-FridaInstallLocation $InstallRoot
Write-Info ("Install folder: " + $InstallRoot)

Report-InstallProgress 8 "Checking Python"
$python = Ensure-Python
Write-Ok ("Using Python: " + $python)
$verProbe = Invoke-PythonCapture -Exe $python -Code "import sys; print(sys.version.split()[0])"
if ($verProbe.ExitCode -eq 0 -and $verProbe.StdOut) {
    Write-Host ("  " + (($verProbe.StdOut -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1).Trim()))
} else {
    Write-Warn "Could not print interpreter version (continuing)."
}

Report-InstallProgress 30 "Copying application files"
Copy-Payload

$launchBat = @'
@echo off
setlocal
set "ROOT=%~dp0"
rem Ensure trailing-slash ROOT is on PYTHONPATH so -m can import the app package.
set "PYTHONPATH=%ROOT%"
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"
set "VENV_PYW=%ROOT%.venv\Scripts\pythonw.exe"
set "LOGDIR=%LOCALAPPDATA%\FRIDA\logs"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

if not exist "%VENV_PY%" (
  echo FRIDA is not fully installed.
  echo Run Install.vbs from the package folder again.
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
Set-Content -LiteralPath $Launcher -Value $launchBat -Encoding ASCII

Report-InstallProgress 45 "Setting up virtual environment"
$venvDir = Join-Path $InstallRoot ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$pythonUsedFile = Join-Path $InstallRoot "python_used.txt"
$rebuildVenv = $true
if ((Test-Path $venvPython) -and (Test-Path $pythonUsedFile)) {
    $prev = (Get-Content -LiteralPath $pythonUsedFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($prev -and ($prev.Trim() -eq $python) -and (Test-PythonVersion $venvPython) -and (Test-PythonHasTk $venvPython)) {
        $rebuildVenv = $false
        Write-Info "Reusing existing .venv (same Python)."
    }
}
if ($rebuildVenv -and (Test-Path $venvDir)) {
    Write-Info "Recreating .venv for the selected Python..."
    Remove-Item -Recurse -Force $venvDir -ErrorAction SilentlyContinue
}
if (-not (Test-Path $venvPython)) {
    Invoke-HiddenCommand -FilePath $python -ArgumentList @("-m", "venv", $venvDir) | Out-Null
}
if (-not (Test-Path $venvPython)) {
    throw "Failed to create .venv from the selected Python."
}

Report-InstallProgress 60 "Installing dependencies"
Invoke-HiddenCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--upgrade", "pip") | Out-Null
$pipInstall = Invoke-HiddenCommand -FilePath $venvPython -ArgumentList @(
    "-m", "pip", "install", "-r", (Join-Path $InstallRoot "requirements.txt")
)
if ($pipInstall.ExitCode -ne 0) {
    throw "pip install failed. Check your network connection and run Install.vbs again."
}

# Make the app package importable from the venv (temp probe scripts live under %TEMP%,
# so cwd alone does not put InstallRoot on sys.path).
$siteDir = Join-Path $venvDir "Lib\site-packages"
if (-not (Test-Path -LiteralPath $siteDir)) {
    throw ("venv site-packages missing: " + $siteDir)
}
Set-Content -LiteralPath (Join-Path $siteDir "flow_review_downloader.pth") -Value $InstallRoot -Encoding ASCII

Report-InstallProgress 78 "Verifying the FRIDA runtime"
# Never use powershell -c quoting for this check; run a temp script.
# Insert InstallRoot explicitly - running a temp .py puts %TEMP% on sys.path[0], not cwd.
$appPathForPy = $InstallRoot -replace '\\', '/'
$runtimeCheck = @(
    "import sys",
    ("sys.path.insert(0, '" + $appPathForPy + "')"),
    "import tkinter",
    "import shotgun_api3",
    "import flow_review_downloader",
    "print('Runtime OK ' + flow_review_downloader.__version__)"
) -join "`r`n"
$prevPythonPath = $env:PYTHONPATH
$env:PYTHONPATH = $InstallRoot
try {
    $rt = Invoke-PythonCapture -Exe $venvPython -Code $runtimeCheck -WorkingDirectory $InstallRoot
} finally {
    if ($null -eq $prevPythonPath) { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    else { $env:PYTHONPATH = $prevPythonPath }
}
if ($rt.ExitCode -ne 0 -or ($rt.StdOut -notmatch 'Runtime OK')) {
    Write-Warn ("stdout: " + (($rt.StdOut | Out-String).Trim()))
    Write-Warn ("stderr: " + (($rt.StdErr | Out-String).Trim()))
    if ($rt.Error) { Write-Warn ("error: " + $rt.Error) }
    throw "Runtime import check failed."
}
Write-Ok (($rt.StdOut -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1).Trim())

$appData = Join-Path $env:LOCALAPPDATA "FRIDA"
$legacyAppData = Join-Path $env:LOCALAPPDATA "FlowReviewDownloader"
New-Item -ItemType Directory -Force -Path $appData | Out-Null
$settingsPath = Join-Path $appData "settings.json"
$legacySettingsPath = Join-Path $legacyAppData "settings.json"

# Migrate saved settings and browser auth profile from legacy FlowReviewDownloader installs.
if ((-not (Test-Path $settingsPath)) -and (Test-Path $legacySettingsPath)) {
    Copy-Item -Path $legacySettingsPath -Destination $settingsPath -Force
    $legacyProfile = Join-Path $legacyAppData "auth_browser_profile"
    $targetProfile = Join-Path $appData "auth_browser_profile"
    if ((Test-Path $legacyProfile) -and (-not (Test-Path $targetProfile))) {
        try {
            Copy-Item -Path $legacyProfile -Destination $targetProfile -Recurse -Force
        } catch {}
    }
    Write-Ok "Migrated existing settings from previous Flow Review Downloader install"
}

# A missing settings.json is left for the first-run wizard. Do not invent a
# finished Demo setup here, or an upgrade and a fresh install look the same.
# setup.ini only records python_exe. Project and user live in settings.json,
# which is kept on reinstall. --first-run ignores that saved project and user
# and loads the live Flow lists instead.

# Remember selected interpreter for support/debug
Set-Content -LiteralPath (Join-Path $InstallRoot "python_used.txt") -Value $python -Encoding ASCII

# Remove legacy Flow Review Downloader shortcuts and program directory when upgrading.
$legacyDesktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "Flow Review Downloader.lnk"
$legacyStartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Flow Review Downloader.lnk"
foreach ($oldSc in @($legacyDesktop, $legacyStartMenu)) {
    if (Test-Path $oldSc) {
        Remove-Item -Force $oldSc -ErrorAction SilentlyContinue
        Write-Info ("Removed legacy shortcut: " + $oldSc)
    }
}
if ((Test-Path $LegacyInstallRoot) -and ($LegacyInstallRoot -ne $InstallRoot)) {
    try {
        Remove-Item -Recurse -Force $LegacyInstallRoot -ErrorAction SilentlyContinue
        Write-Info ("Cleaned up legacy program folder: " + $LegacyInstallRoot)
    } catch {}
}

Report-InstallProgress 88 "Creating Start Menu and Desktop shortcuts"
$desktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "FRIDA.lnk"
$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\FRIDA.lnk"
$venvPythonw = Join-Path $venvDir "Scripts\pythonw.exe"
$shortcutTarget = $venvPythonw
if (-not (Test-Path -LiteralPath $shortcutTarget)) { $shortcutTarget = $venvPython }
# Point the .lnk at pythonw -m ... with FRIDA.ico so Windows binds the taskbar
# icon to FRIDA (app also sets AppUserModelID at startup).
New-AppShortcut -ShortcutPath $desktop -Target $shortcutTarget -Arguments "-m flow_review_downloader" -WorkDir $InstallRoot -Icon $IconPath
New-AppShortcut -ShortcutPath $startMenu -Target $shortcutTarget -Arguments "-m flow_review_downloader" -WorkDir $InstallRoot -Icon $IconPath
Write-Ok "FRIDA Desktop shortcut created"
Write-Ok "FRIDA Start Menu shortcut created"

Report-InstallProgress 94 "Registering the uninstaller"
Copy-Item -LiteralPath (Join-Path $ScriptDir "Uninstall.ps1") -Destination (Join-Path $InstallRoot "Uninstall.ps1") -Force
Copy-Item -LiteralPath (Join-Path $ScriptDir "run_hidden.vbs") -Destination (Join-Path $InstallRoot "run_hidden.vbs") -Force
$installedUninstallVbs = @'
' Installed FRIDA uninstaller. No console window.
Option Explicit
Dim fso, shell, folder, ps1, psExe, command, exitCode, logPath, shownPath
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
ps1 = fso.BuildPath(folder, "Uninstall.ps1")
psExe = fso.BuildPath(fso.BuildPath(shell.ExpandEnvironmentStrings("%SystemRoot%"), "System32\WindowsPowerShell\v1.0"), "powershell.exe")
logPath = fso.BuildPath(shell.ExpandEnvironmentStrings("%LOCALAPPDATA%"), "FRIDA\uninstall_error.log")
shownPath = logPath & ".shown"
If fso.FileExists(shownPath) Then fso.DeleteFile shownPath, True
command = Quote(psExe) & " -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File " & Quote(ps1)
exitCode = shell.Run(command, 0, True)
If exitCode <> 0 Then
  If Not fso.FileExists(shownPath) Then
    MsgBox "FRIDA uninstall failed (exit " & exitCode & ")." & vbCrLf & vbCrLf & "Log: " & logPath, 16, "FRIDA"
  End If
End If
WScript.Quit exitCode

Function Quote(text)
  Quote = """" & Replace(text, """", """""") & """"
End Function
'@
Set-Content -LiteralPath (Join-Path $InstallRoot "Uninstall.vbs") -Value $installedUninstallVbs -Encoding ASCII
Set-Content -LiteralPath (Join-Path $appData "install_path.txt") -Value $InstallRoot -Encoding ASCII
$uninstallLink = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Uninstall FRIDA.lnk"
$wscriptExe = Join-Path $env:SystemRoot "System32\wscript.exe"
$powerShellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$hiddenVbs = Join-Path $InstallRoot "run_hidden.vbs"
$installedUninstallPs1 = Join-Path $InstallRoot "Uninstall.ps1"
$uninstallArgs = "//B //Nologo """ + $hiddenVbs + """ """ + $powerShellExe + """ -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File """ + $installedUninstallPs1 + """"
New-AppShortcut -ShortcutPath $uninstallLink -Target $wscriptExe -Arguments $uninstallArgs -WorkDir $InstallRoot -Icon $IconPath
$uninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\FRIDA"
New-Item -Path $uninstallKey -Force | Out-Null
$uninstallString = """" + $wscriptExe + """ " + $uninstallArgs
New-ItemProperty -Path $uninstallKey -Name "DisplayName" -Value "FRIDA" -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name "DisplayVersion" -Value "1.0.23" -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name "Publisher" -Value "FRIDA" -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name "InstallLocation" -Value $InstallRoot -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name "UninstallString" -Value $uninstallString -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name "QuietUninstallString" -Value $uninstallString -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name "NoModify" -Value 1 -PropertyType DWord -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name "NoRepair" -Value 1 -PropertyType DWord -Force | Out-Null
if ($IconPath -and (Test-Path -LiteralPath $IconPath)) {
    New-ItemProperty -Path $uninstallKey -Name "DisplayIcon" -Value $IconPath -PropertyType String -Force | Out-Null
}

$stamp = Get-Date -Format o
Set-Content -LiteralPath (Join-Path $InstallRoot "INSTALLED.txt") -Value ("Installed: " + $stamp + "`r`nPackage: " + $PackageRoot + "`r`nPython: " + $python) -Encoding ASCII

Write-Host ""
Write-Ok "FRIDA installation finished."
Write-Host "  Launch from the Desktop shortcut: FRIDA"
Write-Host ("  Program files: " + $InstallRoot)
Write-Host ""

Report-InstallProgress 100 "Installation complete"
if (-not $NoLaunch) {
    Write-Info "Starting FRIDA..."
    $launchArguments = "-m flow_review_downloader --first-run"
    Start-HiddenProcess -FilePath $shortcutTarget -Arguments $launchArguments -WorkingDirectory $InstallRoot -Environment @{ PYTHONPATH = $InstallRoot }
}
}

# Ask for python.exe, or help the user install one, without leaving the installer.
# Browse keeps the old path. Download Python opens python.org. Try again searches again.
function Prompt-ForPythonGui {
    Add-Type -AssemblyName System.Windows.Forms | Out-Null
    Add-Type -AssemblyName System.Drawing | Out-Null
    if (-not $script:PythonPickPrefill) { $script:PythonPickPrefill = "" }
    if (-not $script:PythonPickNote) { $script:PythonPickNote = "" }
    while ($true) {
        $form = New-Object System.Windows.Forms.Form
        $form.Text = "FRIDA"
        $form.StartPosition = "CenterScreen"
        $form.FormBorderStyle = "FixedDialog"
        $form.MaximizeBox = $false
        $form.MinimizeBox = $false
        $form.TopMost = $true
        $form.ClientSize = New-Object System.Drawing.Size(640, 420)
        $form.Font = New-Object System.Drawing.Font("Segoe UI", 10)
        $label = New-Object System.Windows.Forms.Label
        $label.Text = @(
            "FRIDA could not find Python on this PC.",
            "",
            "FRIDA needs Python 3.11 or newer (3.12, 3.13, and 3.14 are fine) so it can open its own windows.",
            "Download the full Windows installer from python.org and choose Install Now.",
            "If you customize that install, leave tcl/tk and IDLE checked.",
            "Do not use the embeddable package. It cannot open windows.",
            "",
            "Already have Python? Paste the path to python.exe, or click Browse.",
            "Need Python? Click Download Python. When that installer finishes, click Try again.",
            "You can stay on this window."
        ) -join "`r`n"
        $label.AutoSize = $false
        $label.Size = New-Object System.Drawing.Size(600, 210)
        $label.Location = New-Object System.Drawing.Point(20, 12)
        $form.Controls.Add($label)
        $box = New-Object System.Windows.Forms.TextBox
        $box.Size = New-Object System.Drawing.Size(470, 24)
        $box.Location = New-Object System.Drawing.Point(20, 232)
        $box.Text = [string]$script:PythonPickPrefill
        $script:PythonPickBox = $box
        $form.Controls.Add($box)
        $browse = New-Object System.Windows.Forms.Button
        $browse.Text = "Browse..."
        $browse.Size = New-Object System.Drawing.Size(110, 28)
        $browse.Location = New-Object System.Drawing.Point(504, 230)
        $browse.Add_Click({
            $dlg = New-Object System.Windows.Forms.OpenFileDialog
            $dlg.Filter = "Python executable (python.exe)|python.exe|All files (*.*)|*.*"
            $dlg.Title = "Select python.exe for FRIDA"
            $dlg.CheckFileExists = $true
            if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
                $script:PythonPickBox.Text = $dlg.FileName
            }
        })
        $form.Controls.Add($browse)
        $note = New-Object System.Windows.Forms.Label
        $note.Text = [string]$script:PythonPickNote
        $note.AutoSize = $false
        $note.Size = New-Object System.Drawing.Size(600, 48)
        $note.Location = New-Object System.Drawing.Point(20, 270)
        if ($script:PythonPickNoteGood) {
            $note.ForeColor = [System.Drawing.Color]::FromArgb(20, 90, 20)
        } else {
            $note.ForeColor = [System.Drawing.Color]::FromArgb(140, 50, 0)
        }
        $script:PythonPickNoteLabel = $note
        $form.Controls.Add($note)
        $download = New-Object System.Windows.Forms.Button
        $download.Text = "Download Python..."
        $download.Size = New-Object System.Drawing.Size(180, 32)
        $download.Location = New-Object System.Drawing.Point(20, 360)
        $download.Add_Click({
            $opened = $false
            try {
                $psi = New-Object System.Diagnostics.ProcessStartInfo
                $psi.FileName = "https://www.python.org/downloads/windows/"
                $psi.UseShellExecute = $true
                [void][System.Diagnostics.Process]::Start($psi)
                $opened = $true
            } catch {
                $opened = $false
            }
            if ($opened) {
                $script:PythonPickNoteLabel.Text = "The Python download page is open. Use the full Windows installer, choose Install Now, then click Try again."
                $script:PythonPickNoteLabel.ForeColor = [System.Drawing.Color]::FromArgb(20, 90, 20)
            } else {
                [System.Windows.Forms.MessageBox]::Show(
                    "Could not open the browser. Visit https://www.python.org/downloads/windows/ and download the full Windows installer, not the embeddable package.",
                    "FRIDA"
                ) | Out-Null
            }
        })
        $form.Controls.Add($download)
        $retry = New-Object System.Windows.Forms.Button
        $retry.Text = "Try again"
        $retry.Size = New-Object System.Drawing.Size(120, 32)
        $retry.Location = New-Object System.Drawing.Point(210, 360)
        $retry.DialogResult = [System.Windows.Forms.DialogResult]::Retry
        $form.Controls.Add($retry)
        $ok = New-Object System.Windows.Forms.Button
        $ok.Text = "OK"
        $ok.Size = New-Object System.Drawing.Size(100, 32)
        $ok.Location = New-Object System.Drawing.Point(400, 360)
        $ok.DialogResult = [System.Windows.Forms.DialogResult]::OK
        $form.Controls.Add($ok)
        $cancel = New-Object System.Windows.Forms.Button
        $cancel.Text = "Cancel"
        $cancel.Size = New-Object System.Drawing.Size(100, 32)
        $cancel.Location = New-Object System.Drawing.Point(514, 360)
        $cancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
        $form.Controls.Add($cancel)
        $form.AcceptButton = $ok
        $form.CancelButton = $cancel
        $answer = $form.ShowDialog()
        $pickedText = $box.Text
        $form.Dispose()
        if ($answer -eq [System.Windows.Forms.DialogResult]::Retry) {
            $found = @(Get-UsablePythons)
            if ($found.Count -gt 0) {
                $script:PythonPickPrefill = [string]$found[0].Exe
                $script:PythonPickNote = "Found Python " + $found[0].Version + ". Click OK to use it, or Browse if you want a different python.exe."
                $script:PythonPickNoteGood = $true
            } else {
                $script:PythonPickPrefill = $pickedText
                $script:PythonPickNote = "Still no usable Python. Finish the download and installer, then click Try again. Or Browse to python.exe."
                $script:PythonPickNoteGood = $false
            }
            continue
        }
        if ($answer -ne [System.Windows.Forms.DialogResult]::OK) {
            throw "Install cancelled."
        }
        $picked = Resolve-PythonCandidate $pickedText
        if (-not $picked) {
            $script:PythonPickPrefill = ""
            $script:PythonPickNote = "No python.exe selected. Browse to one, or install Python and click Try again."
            $script:PythonPickNoteGood = $false
            [System.Windows.Forms.MessageBox]::Show($script:PythonPickNote, "FRIDA") | Out-Null
            continue
        }
        try {
            $usable = Assert-UsablePython $picked
            Set-Content -Path $SetupIniFile -Value ("python_exe = " + $usable) -Encoding ASCII
            $script:PythonPickPrefill = ""
            $script:PythonPickNote = ""
            return $usable
        } catch {
            $script:PythonPickPrefill = $pickedText
            $script:PythonPickNote = $_.Exception.Message
            $script:PythonPickNoteGood = $false
            [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, "FRIDA") | Out-Null
        }
    }
}

# Native installer dialog: welcome, folder, then a real progress bar.
function Show-FridaInstaller {
    Add-Type -AssemblyName System.Windows.Forms | Out-Null
    Add-Type -AssemblyName System.Drawing | Out-Null

    $form = New-Object System.Windows.Forms.Form
    $form.Text = "FRIDA"
    $form.StartPosition = "CenterScreen"
    $form.FormBorderStyle = "FixedDialog"
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.TopMost = $true
    $form.ClientSize = New-Object System.Drawing.Size(560, 400)
    $form.Font = New-Object System.Drawing.Font("Segoe UI", 10)
    $iconPath = Join-Path $PayloadRoot "assets\FRIDA.ico"
    if (Test-Path -LiteralPath $iconPath) {
        try { $form.Icon = New-Object System.Drawing.Icon($iconPath) } catch {}
    }

    $welcome = New-Object System.Windows.Forms.Panel
    $welcome.Dock = "Fill"
    $form.Controls.Add($welcome)

    $picture = New-Object System.Windows.Forms.PictureBox
    $picture.Size = New-Object System.Drawing.Size(150, 150)
    $picture.Location = New-Object System.Drawing.Point(24, 28)
    $picture.SizeMode = "Zoom"
    $pngPath = Join-Path $PayloadRoot "assets\FRIDA.png"
    $script:WelcomeImage = $null
    if (Test-Path -LiteralPath $pngPath) {
        try {
            $raw = [System.Drawing.Image]::FromFile($pngPath)
            $script:WelcomeImage = New-Object System.Drawing.Bitmap($raw)
            $raw.Dispose()
            $picture.Image = $script:WelcomeImage
        } catch {}
    }
    $welcome.Controls.Add($picture)

    $title = New-Object System.Windows.Forms.Label
    $title.Text = "Install FRIDA"
    $title.Font = New-Object System.Drawing.Font("Segoe UI", 18, [System.Drawing.FontStyle]::Bold)
    $title.AutoSize = $true
    $title.Location = New-Object System.Drawing.Point(196, 48)
    $welcome.Controls.Add($title)

    $subtitle = New-Object System.Windows.Forms.Label
    $subtitle.Text = "Flow Review Item Download Assistant"
    $subtitle.AutoSize = $true
    $subtitle.Location = New-Object System.Drawing.Point(198, 92)
    $welcome.Controls.Add($subtitle)

    $hint = New-Object System.Windows.Forms.Label
    $hint.Text = "YES installs FRIDA. NO closes this window."
    $hint.AutoSize = $true
    $hint.Location = New-Object System.Drawing.Point(198, 128)
    $welcome.Controls.Add($hint)

    $yes = New-Object System.Windows.Forms.Button
    $yes.Text = "YES"
    $yes.Size = New-Object System.Drawing.Size(120, 36)
    $yes.Location = New-Object System.Drawing.Point(198, 180)
    $welcome.Controls.Add($yes)

    $no = New-Object System.Windows.Forms.Button
    $no.Text = "NO"
    $no.Size = New-Object System.Drawing.Size(120, 36)
    $no.Location = New-Object System.Drawing.Point(334, 180)
    $welcome.Controls.Add($no)

    $location = New-Object System.Windows.Forms.Panel
    $location.Dock = "Fill"
    $location.Visible = $false
    $form.Controls.Add($location)

    $locLabel = New-Object System.Windows.Forms.Label
    $locLabel.Text = "Choose where to install FRIDA"
    $locLabel.Font = New-Object System.Drawing.Font("Segoe UI", 12, [System.Drawing.FontStyle]::Bold)
    $locLabel.AutoSize = $true
    $locLabel.Location = New-Object System.Drawing.Point(24, 28)
    $location.Controls.Add($locLabel)

    $pathBox = New-Object System.Windows.Forms.TextBox
    $pathBox.Size = New-Object System.Drawing.Size(390, 24)
    $pathBox.Location = New-Object System.Drawing.Point(24, 72)
    $pathBox.Text = $InstallRoot
    $script:PathBox = $pathBox
    $script:WelcomePanel = $welcome
    $script:LocationPanel = $location
    $location.Controls.Add($pathBox)

    $browseFolder = New-Object System.Windows.Forms.Button
    $browseFolder.Text = "Browse..."
    $browseFolder.Size = New-Object System.Drawing.Size(100, 28)
    $browseFolder.Location = New-Object System.Drawing.Point(424, 70)
    $browseFolder.Add_Click({
        $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
        $dlg.Description = "Choose where to install FRIDA"
        if ($script:PathBox.Text -and (Test-Path -LiteralPath $script:PathBox.Text)) {
            $dlg.SelectedPath = $script:PathBox.Text
        }
        if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
            $script:PathBox.Text = $dlg.SelectedPath
        }
    })
    $location.Controls.Add($browseFolder)

    $back = New-Object System.Windows.Forms.Button
    $back.Text = "Back"
    $back.Size = New-Object System.Drawing.Size(100, 32)
    $back.Location = New-Object System.Drawing.Point(24, 340)
    $location.Controls.Add($back)

    $cancel = New-Object System.Windows.Forms.Button
    $cancel.Text = "Cancel"
    $cancel.Size = New-Object System.Drawing.Size(100, 32)
    $cancel.Location = New-Object System.Drawing.Point(320, 340)
    $location.Controls.Add($cancel)

    $install = New-Object System.Windows.Forms.Button
    $install.Text = "Install"
    $install.Size = New-Object System.Drawing.Size(100, 32)
    $install.Location = New-Object System.Drawing.Point(430, 340)
    $location.Controls.Add($install)

    $progress = New-Object System.Windows.Forms.Panel
    $progress.Dock = "Fill"
    $progress.Visible = $false
    $form.Controls.Add($progress)

    $script:ProgressLabel = New-Object System.Windows.Forms.Label
    $script:ProgressLabel.Text = "Preparing..."
    $script:ProgressLabel.AutoSize = $false
    $script:ProgressLabel.Size = New-Object System.Drawing.Size(510, 28)
    $script:ProgressLabel.Location = New-Object System.Drawing.Point(24, 24)
    $progress.Controls.Add($script:ProgressLabel)

    $script:ProgressBar = New-Object System.Windows.Forms.ProgressBar
    $script:ProgressBar.Minimum = 0
    $script:ProgressBar.Maximum = 100
    $script:ProgressBar.Value = 0
    $script:ProgressBar.Size = New-Object System.Drawing.Size(510, 24)
    $script:ProgressBar.Location = New-Object System.Drawing.Point(24, 60)
    $script:ProgressBar.Style = [System.Windows.Forms.ProgressBarStyle]::Continuous
    $progress.Controls.Add($script:ProgressBar)

    $script:ProgressLog = New-Object System.Windows.Forms.TextBox
    $script:ProgressLog.Multiline = $true
    $script:ProgressLog.ReadOnly = $true
    $script:ProgressLog.ScrollBars = "Vertical"
    $script:ProgressLog.Size = New-Object System.Drawing.Size(510, 230)
    $script:ProgressLog.Location = New-Object System.Drawing.Point(24, 96)
    $progress.Controls.Add($script:ProgressLog)

    $closeBtn = New-Object System.Windows.Forms.Button
    $closeBtn.Text = "Close"
    $closeBtn.Size = New-Object System.Drawing.Size(100, 32)
    $closeBtn.Location = New-Object System.Drawing.Point(430, 340)
    $closeBtn.Enabled = $false
    $progress.Controls.Add($closeBtn)
    $script:ProgressPanel = $progress
    $script:InstallButton = $install
    $script:BackButton = $back
    $script:CancelButton = $cancel
    $script:CloseButton = $closeBtn
    $script:InstallerForm = $form

    $script:OnProgress = {
        param($percent, $message)
        $value = [int]$percent
        if ($value -lt 0) { $value = 0 }
        if ($value -gt 100) { $value = 100 }
        $script:ProgressBar.Value = $value
        $script:ProgressLabel.Text = [string]$message
        $script:ProgressLog.AppendText([string]$message + [Environment]::NewLine)
        [System.Windows.Forms.Application]::DoEvents()
    }

    $yes.Add_Click({
        $script:WelcomePanel.Visible = $false
        $script:LocationPanel.Visible = $true
        $script:LocationPanel.BringToFront()
    })
    $no.Add_Click({ $script:InstallerForm.Close() })
    $back.Add_Click({
        $script:LocationPanel.Visible = $false
        $script:WelcomePanel.Visible = $true
        $script:WelcomePanel.BringToFront()
    })
    $cancel.Add_Click({ $script:InstallerForm.Close() })
    $closeBtn.Add_Click({ $script:InstallerForm.Close() })
    $form.Add_FormClosing({
        if ($script:InstallRunning) { $_.Cancel = $true }
    })
    $install.Add_Click({
        $chosen = $script:PathBox.Text.Trim().Trim('"')
        if (-not $chosen) {
            [System.Windows.Forms.MessageBox]::Show("Choose a folder.", "FRIDA") | Out-Null
            return
        }
        try { $full = Resolve-FridaInstallPath $chosen } catch {
            $why = $_.Exception.Message
            if (-not $why) { $why = "That folder path is not valid." }
            [System.Windows.Forms.MessageBox]::Show($why, "FRIDA") | Out-Null
            return
        }
        $script:PathBox.Text = $full
        $packageFull = ""
        $payloadFull = ""
        try { $packageFull = Resolve-FridaInstallPath $PackageRoot } catch { $packageFull = "" }
        try { $payloadFull = Resolve-FridaInstallPath $PayloadRoot } catch { $payloadFull = "" }
        if (($packageFull -and ($full -eq $packageFull)) -or ($payloadFull -and ($full -eq $payloadFull))) {
            [System.Windows.Forms.MessageBox]::Show("Choose a different folder. That path is the extracted package.", "FRIDA") | Out-Null
            return
        }
        $script:InstallRoot = $full
        $script:InstallRunning = $true
        $script:InstallButton.Enabled = $false
        $script:BackButton.Enabled = $false
        $script:CancelButton.Enabled = $false
        $script:LocationPanel.Visible = $false
        $script:ProgressPanel.Visible = $true
        $script:ProgressPanel.BringToFront()
        $script:InstallFailed = $false
        try {
            Invoke-FridaInstall
        } catch {
            $script:InstallFailed = $true
            $detail = $_.Exception.Message
            if (-not $detail) { $detail = "Install failed." }
            $script:ProgressLabel.Text = $detail
            $script:ProgressLog.AppendText($detail + [Environment]::NewLine)
            [System.Windows.Forms.MessageBox]::Show($detail, "FRIDA") | Out-Null
        } finally {
            $script:InstallRunning = $false
            $script:CloseButton.Enabled = $true
        }
        if (-not $script:InstallFailed) { $script:InstallerForm.Close() }
    })

    $welcome.BringToFront()
    [void]$form.ShowDialog()
    if ($script:WelcomeImage) { $script:WelcomeImage.Dispose() }
    $form.Dispose()
}

if ($Console) {
    Invoke-FridaInstall
    exit 0
}
Show-FridaInstaller
exit 0
} catch {
    Save-FridaFailure -Failure $_ -LogFileName "install_error.log"
    exit 1
}
