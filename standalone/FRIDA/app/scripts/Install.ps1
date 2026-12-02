#Requires -Version 5.1
<#
.SYNOPSIS
  One-click Windows installer for FRIDA - Flow Review Item Download Assistant (v18).

.DESCRIPTION
  Purpose:
    Installs FRIDA (Flow Review Item Download Assistant) into
    %LOCALAPPDATA%\Programs\FRIDA using an existing workstation Python 3.11+
    interpreter (including 3.14), creates a private .venv, installs pinned
    dependencies, writes a .pth bridge, transparently migrates existing
    FlowReviewDownloader settings/profile, creates FRIDA Desktop and Start
    Menu shortcuts with assets\FRIDA.ico, and launches FRIDA.

  Connections:
    - Invoked by standalone/FRIDA/Install.bat via app\scripts\Install.ps1.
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
    [switch]$NoLaunch
)

# Configure strict error handling and compute package, payload, and target install paths.
# This script lives in FRIDA\app\scripts, so app\ is the payload and FRIDA\ is the package.
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PayloadRoot = Split-Path -Parent $ScriptDir
$PackageRoot = Split-Path -Parent $PayloadRoot
$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FRIDA"
$LegacyInstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FlowReviewDownloader"
$IconPath = Join-Path $InstallRoot "assets\FRIDA.ico"
$Launcher = Join-Path $InstallRoot "launch.bat"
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

# Execute a short Python probe via a temporary .py file and Start-Process to avoid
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
    $outFile = $null
    $errFile = $null
    $codeFile = $null
    try {
        if (-not (Test-Path -LiteralPath $Exe)) {
            $result.Error = "File not found"
            return [pscustomobject]$result
        }
        $tag = [Guid]::NewGuid().ToString("N")
        $outFile = Join-Path $env:TEMP ("frd_py_out_" + $tag + ".txt")
        $errFile = Join-Path $env:TEMP ("frd_py_err_" + $tag + ".txt")
        $codeFile = Join-Path $env:TEMP ("frd_py_code_" + $tag + ".py")
        # Run a temp .py file so PowerShell never mangles -c quoting
        # (that bug caused: SyntaxError: '(' was never closed).
        Set-Content -LiteralPath $codeFile -Value $Code -Encoding ASCII
        $workDir = $WorkingDirectory
        if (-not $workDir) { $workDir = Split-Path -Parent $Exe }
        if (-not $workDir -or -not (Test-Path -LiteralPath $workDir)) {
            $workDir = $env:TEMP
        }
        $p = Start-Process -FilePath $Exe `
            -ArgumentList @($codeFile) `
            -WorkingDirectory $workDir `
            -NoNewWindow -Wait -PassThru `
            -RedirectStandardOutput $outFile `
            -RedirectStandardError $errFile
        if ($null -eq $p) {
            $result.Error = "Start-Process returned no process"
            return [pscustomobject]$result
        }
        $result.ExitCode = $p.ExitCode
        if (Test-Path -LiteralPath $outFile) {
            $result.StdOut = [string](Get-Content -LiteralPath $outFile -Raw -ErrorAction SilentlyContinue)
        }
        if (Test-Path -LiteralPath $errFile) {
            $result.StdErr = [string](Get-Content -LiteralPath $errFile -Raw -ErrorAction SilentlyContinue)
        }
    } catch {
        $result.Error = $_.Exception.Message
    } finally {
        foreach ($f in @($outFile, $errFile, $codeFile)) {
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
        throw ("That Python is missing tkinter (GUI support): " + $Exe + "`r`nRe-run the official Python installer and enable tcl/tk and IDLE, or pick another python.exe.")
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
        elseif ($verOk -and -not $tkOk) { $status = "no tkinter" }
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
    Write-Host ""
    Write-Host "  Could not auto-select a usable Python (need 3.11+ with tkinter)."
    Write-Host "  3.12 / 3.13 / 3.14 are all fine. Point Install at python.exe."
    Write-Host ""
    Write-Host "  Examples:"
    Write-Host ("    " + (Join-Path $env:LOCALAPPDATA "Python\pythoncore-3.14-64\python.exe"))
    Write-Host ("    " + (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"))
    Write-Host "    C:\Program Files\Python312\python.exe"
    Write-Host ""
    Write-Host "  Tip: put that full path in app\setup.ini as python_exe = <path>,"
    Write-Host "  then run Install.bat again (no prompt needed)."
    Write-Host ""

    while ($true) {
        Write-Host "  Options:"
        Write-Host "    1) Paste full path to python.exe"
        Write-Host "    2) Browse for python.exe"
        Write-Host "    3) Cancel"
        $choice = Read-Host "  Choose [1/2/3]"
        if ($choice -eq "3" -or $choice -match '^(c|cancel)$') {
            throw "Install cancelled."
        }
        $picked = $null
        if ($choice -eq "2" -or $choice -match '^(b|browse)$') {
            $picked = Browse-ForPython
        } else {
            $raw = Read-Host "  Full path to python.exe"
            $picked = Resolve-PythonCandidate $raw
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

# Resolve a usable Python 3.11+ interpreter with Tkinter.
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
    Write-Info "Looking for Python 3.11 or newer with tkinter (3.14 OK)..."
    Show-PythonDiagnostics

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

    $usable = @($usable | Sort-Object -Property Rank -Descending | Group-Object -Property Exe | ForEach-Object { $_.Group[0] })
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

    # 6) Ask the user
    Write-Warn "No auto-detected Python passed the version + tkinter checks."
    return (Prompt-ForPython)
}

# Copy the bundled application tree (app/) into %LOCALAPPDATA%\Programs\FRIDA.
# scripts\, setup.ini, and setup.ini.example stay in the extracted package only.
function Copy-Payload {
    if (-not (Test-Path $PayloadRoot)) {
        throw "Package is incomplete - missing the app folder. Extract the full ZIP first."
    }
    Write-Info ("Installing app files to " + $InstallRoot)
    New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null

    if (Get-Command robocopy -ErrorAction SilentlyContinue) {
        & robocopy $PayloadRoot $InstallRoot /E /XD .venv __pycache__ runtime scripts /XF *.pyc setup.ini setup.ini.example PythonPath.txt /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
        if ($LASTEXITCODE -ge 8) {
            throw ("File copy failed (robocopy exit " + $LASTEXITCODE + ")")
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

# --- Main install workflow ---------------------------------------------------
# Print banner, validate payload files, select Python, copy files, build .venv, install packages, and create shortcuts.
Write-Host ""
Write-Host "  FRIDA - Flow Review Item Download Assistant (Install v18)" -ForegroundColor White
Write-Host "  =========================================================" -ForegroundColor White
Write-Host "  Accepts Python 3.11 or newer (3.12 / 3.13 / 3.14 OK)."
Write-Host "  Auto-detects python.exe; if several exist, picks the newest."
Write-Host ""

if (-not (Test-Path (Join-Path $PayloadRoot "flow_review_downloader\main.py"))) {
    throw "Corrupt package: flow_review_downloader missing under app\"
}
if (-not (Test-Path (Join-Path $PayloadRoot "assets\FRIDA.ico"))) {
    Write-Warn "Icon file missing - shortcuts will use a default icon."
}

New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null

$python = Ensure-Python
Write-Ok ("Using Python: " + $python)
$verProbe = Invoke-PythonCapture -Exe $python -Code "import sys; print(sys.version.split()[0])"
if ($verProbe.ExitCode -eq 0 -and $verProbe.StdOut) {
    Write-Host ("  " + (($verProbe.StdOut -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1).Trim()))
} else {
    Write-Warn "Could not print interpreter version (continuing)."
}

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

Write-Info "Creating private app virtual environment (.venv) from your Python..."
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
    & $python -m venv $venvDir
}
if (-not (Test-Path $venvPython)) {
    throw "Failed to create .venv from the selected Python."
}

Write-Info "Installing required libraries (first time may take a minute)..."
& $venvPython -m pip install --upgrade pip | Out-Null
& $venvPython -m pip install -r (Join-Path $InstallRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "pip install failed. Check your network connection and run Install.bat again."
}

# Make the app package importable from the venv (temp probe scripts live under %TEMP%,
# so cwd alone does not put InstallRoot on sys.path).
$siteDir = Join-Path $venvDir "Lib\site-packages"
if (-not (Test-Path -LiteralPath $siteDir)) {
    throw ("venv site-packages missing: " + $siteDir)
}
Set-Content -LiteralPath (Join-Path $siteDir "flow_review_downloader.pth") -Value $InstallRoot -Encoding ASCII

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
        include_overdue = $true
        timezone        = "local"
    }
    $settingsObj | ConvertTo-Json -Depth 5 | Set-Content -Path $settingsPath -Encoding ASCII
    Write-Info ("Default output folder: " + $defaultOut)
}

# Remember selected interpreter for support/debug
Set-Content -Path (Join-Path $InstallRoot "python_used.txt") -Value $python -Encoding ASCII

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

$stamp = Get-Date -Format o
Set-Content -Path (Join-Path $InstallRoot "INSTALLED.txt") -Value ("Installed: " + $stamp + "`r`nPackage: " + $PackageRoot + "`r`nPython: " + $python) -Encoding ASCII

Write-Host ""
Write-Ok "FRIDA installation finished."
Write-Host "  Launch from the Desktop shortcut: FRIDA"
Write-Host ("  Program files: " + $InstallRoot)
Write-Host ""

if (-not $NoLaunch) {
    Write-Info "Starting FRIDA..."
    Start-Process -FilePath $Launcher -WorkingDirectory $InstallRoot
}
