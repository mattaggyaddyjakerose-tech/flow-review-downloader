#Requires -Version 5.1
<#
.SYNOPSIS
  Uninstaller for FRIDA (Flow Review Item Download Assistant) standalone Windows install.

.DESCRIPTION
  Purpose:
    Removes the installed program directory (the folder recorded at install,
    otherwise %LOCALAPPDATA%\Programs\FRIDA) and any legacy
    %LOCALAPPDATA%\Programs\FlowReviewDownloader directory, plus the FRIDA
    and legacy Desktop and Start Menu shortcuts. A drive root is never
    deleted. Saved user state is removed so the next install is a first run:
    settings.json, custom_avatar.png, .secret_store, auth_browser_profile,
    and the same files under FlowReviewDownloader, plus FRIDA and
    FlowReviewDownloader sign-in entries in Windows Credential Manager.
    Logs under %LOCALAPPDATA%\FRIDA\logs are kept. If FRIDA
    is running, a centered dialog asks
    the user to close it before any files are deleted, so locked .pyd files
    inside .venv do not throw UnauthorizedAccessException.

  Connections:
    - Invoked hidden by standalone/FRIDA/Uninstall.vbs.
    - Reverses the program files and shortcuts created by app\scripts\Install.ps1.
    - Plays app\assets\FRIDA_FETCH.wav when the user declines to close FRIDA.

  NOTE: Keep this file strictly ASCII-only for Windows PowerShell 5.1 compatibility.
#>
[CmdletBinding()]
param()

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
$ErrorActionPreference = "Stop"

# Resolve folders. The package copy lives in FRIDA\app\scripts.
# The installed copy lives beside the app files and is relaunched from %TEMP%
# so Windows can delete the folder that contained this script.
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SiblingMain = Join-Path $ScriptDir "flow_review_downloader\main.py"
if (Test-Path -LiteralPath $SiblingMain) {
    $PayloadRoot = $ScriptDir
    $PackageRoot = $ScriptDir
    $InstallRoot = $ScriptDir
} else {
    $PayloadRoot = Split-Path -Parent $ScriptDir
    $PackageRoot = Split-Path -Parent $PayloadRoot
    $InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FRIDA"
}
$LegacyInstallRoot = Join-Path $env:LOCALAPPDATA "Programs\FlowReviewDownloader"
$RecordedInstallFile = Join-Path $env:LOCALAPPDATA "FRIDA\install_path.txt"

# Load WinForms once so every popup can share the same centered style.
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

# Locate FRIDA.ico from the extracted package or from the installed copy.
function Resolve-FridaIconPath {
    $candidates = @(
        (Join-Path $PayloadRoot "assets\FRIDA.ico"),
        (Join-Path $InstallRoot "assets\FRIDA.ico")
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            return $candidate
        }
    }
    return $null
}

# Locate the bark clip. The package stores it under app\assets.
function Resolve-FridaBarkPath {
    $candidates = @(
        (Join-Path $PayloadRoot "assets\FRIDA_FETCH.wav"),
        (Join-Path $PayloadRoot "flow_review_downloader\assets\FRIDA_FETCH.wav"),
        (Join-Path $InstallRoot "assets\FRIDA_FETCH.wav"),
        (Join-Path $InstallRoot "flow_review_downloader\assets\FRIDA_FETCH.wav")
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            return $candidate
        }
    }
    return $null
}

# Play the bark to completion. Audio problems must not block the cancel path.
function Play-FridaBark {
    $wav = Resolve-FridaBarkPath
    if (-not $wav) { return }
    try {
        $player = New-Object System.Media.SoundPlayer($wav)
        $player.PlaySync()
    } catch {
        # Missing audio device or a blocked wav is not a failed uninstall.
    }
}

# Build a fixed, top-most dialog centered on the primary screen and apply FRIDA.ico.
function New-FridaDialog {
    param([string]$Title, [int]$Width, [int]$Height)
    $form = New-Object System.Windows.Forms.Form
    $form.Text = $Title
    $form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
    $form.TopMost = $true
    $form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.ClientSize = New-Object System.Drawing.Size($Width, $Height)
    $form.Font = New-Object System.Drawing.Font("Segoe UI", 10)
    $iconPath = Resolve-FridaIconPath
    if ($iconPath) {
        try {
            $form.Icon = New-Object System.Drawing.Icon($iconPath)
        } catch {
            # A bad icon file should not stop the dialog.
        }
    }
    return $form
}

# Show one centered message and a single button. Used for success and unexpected errors.
function Show-FridaNotice {
    param([string]$Message, [string]$Title, [string]$ButtonText)
    $form = New-FridaDialog -Title $Title -Width 460 -Height 170
    $label = New-Object System.Windows.Forms.Label
    $label.Text = $Message
    $label.AutoSize = $false
    $label.Size = New-Object System.Drawing.Size(420, 70)
    $label.Location = New-Object System.Drawing.Point(20, 18)
    $form.Controls.Add($label)
    $button = New-Object System.Windows.Forms.Button
    $button.Text = $ButtonText
    $button.Size = New-Object System.Drawing.Size(110, 32)
    $button.Location = New-Object System.Drawing.Point(328, 110)
    $button.DialogResult = [System.Windows.Forms.DialogResult]::OK
    $form.Controls.Add($button)
    $form.AcceptButton = $button
    [void]$form.ShowDialog()
    $form.Dispose()
}

# Ask whether to close a running FRIDA. Returns yes, no, or cancel (title-bar X).
function Show-RunningFridaPrompt {
    $form = New-FridaDialog -Title "FRIDA" -Width 520 -Height 190
    $script:uninstallChoice = ""
    $label = New-Object System.Windows.Forms.Label
    $label.Text = "FRIDA is running. Are you sure you want to uninstall?"
    $label.AutoSize = $false
    $label.Size = New-Object System.Drawing.Size(480, 48)
    $label.Location = New-Object System.Drawing.Point(20, 22)
    $form.Controls.Add($label)

    $yes = New-Object System.Windows.Forms.Button
    $yes.Text = "YES. SHOO!"
    $yes.Size = New-Object System.Drawing.Size(140, 34)
    $yes.Location = New-Object System.Drawing.Point(200, 120)
    $yes.Add_Click({
        $script:uninstallChoice = "yes"
        $this.FindForm().Close()
    })
    $form.Controls.Add($yes)

    $no = New-Object System.Windows.Forms.Button
    $no.Text = "NO!"
    $no.Size = New-Object System.Drawing.Size(120, 34)
    $no.Location = New-Object System.Drawing.Point(360, 120)
    $no.Add_Click({
        $script:uninstallChoice = "no"
        Play-FridaBark
        $this.FindForm().Close()
    })
    $form.Controls.Add($no)
    $form.CancelButton = $no

    # The title-bar X closes the form without a button click. That cancels uninstall.
    $form.Add_FormClosing({
        if (-not $script:uninstallChoice) {
            $script:uninstallChoice = "cancel"
        }
    })
    [void]$form.ShowDialog()
    $choice = [string]$script:uninstallChoice
    $form.Dispose()
    if (-not $choice) { return "cancel" }
    return $choice
}

# True when a process looks like the running FRIDA app rather than this uninstaller.
function Test-IsFridaProcess {
    param($Proc)
    $procId = 0
    if ($Proc.ProcessId) { $procId = [int]$Proc.ProcessId }
    elseif ($Proc.Id) { $procId = [int]$Proc.Id }
    if ($procId -eq 0 -or $procId -eq $PID) { return $false }

    $exe = ""
    $cmd = ""
    $title = ""
    try { $exe = [string]$Proc.ExecutablePath } catch { $exe = "" }
    try { $cmd = [string]$Proc.CommandLine } catch { $cmd = "" }
    try { $title = [string]$Proc.MainWindowTitle } catch { $title = "" }
    $blob = ($exe + "`n" + $cmd).ToLower()
    if ($blob -like "*uninstall.ps1*") { return $false }

    $installMarks = @(
        (Join-Path $env:LOCALAPPDATA "Programs\FRIDA").ToLower()
    )
    if (Test-FridaDeletableInstallRoot $InstallRoot) {
        $installMarks += $InstallRoot.Trim().TrimEnd('\').ToLower()
    }
    foreach ($installMark in $installMarks) {
        if ($installMark -and $blob.Contains($installMark)) { return $true }
    }
    if ($blob -like "*flow_review_downloader*") { return $true }
    if ($title -like "FRIDA*") { return $true }
    return $false
}

# Collect process ids for a running FRIDA (install folder, module name, or window title).
function Get-FridaProcessIds {
    $ids = New-Object System.Collections.Generic.List[int]
    try {
        $rows = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
        foreach ($row in $rows) {
            if (Test-IsFridaProcess $row) {
                $procId = [int]$row.ProcessId
                if (-not $ids.Contains($procId)) { [void]$ids.Add($procId) }
            }
        }
    } catch {
        # CIM can be unavailable on a locked-down workstation; the window-title pass still runs.
    }
    try {
        foreach ($proc in @(Get-Process -ErrorAction SilentlyContinue)) {
            $title = ""
            try { $title = [string]$proc.MainWindowTitle } catch { $title = "" }
            if ($title -like "FRIDA*" -and $proc.Id -ne $PID -and -not $ids.Contains([int]$proc.Id)) {
                [void]$ids.Add([int]$proc.Id)
            }
        }
    } catch {
        # Process listing failed; treat that as "nothing else is running".
    }
    return @($ids | Select-Object -Unique)
}

# Close FRIDA windows, then force-stop anything still holding .venv file locks.
function Stop-FridaProcesses {
    $ids = @(Get-FridaProcessIds)
    foreach ($procId in $ids) {
        try {
            $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
            if ($proc) { [void]$proc.CloseMainWindow() }
        } catch {}
    }
    Start-Sleep -Milliseconds 800
    foreach ($procId in $ids) {
        try {
            $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
            if ($null -ne $proc -and -not $proc.HasExited) {
                Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
            }
        } catch {}
    }
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        $left = @(Get-FridaProcessIds)
        if ($left.Count -eq 0) { break }
        foreach ($procId in $left) {
            try { Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue } catch {}
        }
        Start-Sleep -Milliseconds 300
    }
    # Give Windows a moment to drop .pyd / .dll locks inside .venv.
    Start-Sleep -Milliseconds 500
}

# True when the path is a whole drive. Uninstall must never delete D:\ or C:\.
function Test-FridaDriveRoot {
    param([string]$Path)
    if (-not $Path) { return $false }
    $text = $Path.Trim().Trim('"').Trim()
    if ($text -match '^[A-Za-z]$') { return $true }
    if ($text -match '^[A-Za-z]:[\\/]?$') { return $true }
    return $false
}

# True when this folder is a real FRIDA install directory and not a drive root.
function Test-FridaDeletableInstallRoot {
    param([string]$Path)
    if (-not $Path) { return $false }
    $text = $Path.Trim().Trim('"').Trim()
    if (-not $text) { return $false }
    if (Test-FridaDriveRoot $text) { return $false }
    $full = $text
    try { $full = [System.IO.Path]::GetFullPath($text) } catch { return $false }
    if (Test-FridaDriveRoot $full) { return $false }
    if ($full -match '^[A-Za-z]:\\$') { return $false }
    return $true
}

# A prefix for "is this file inside the install folder?" Drive roots yield no prefix.
function Get-FridaInstallPrefix {
    param([string]$Path)
    if (-not (Test-FridaDeletableInstallRoot $Path)) { return "" }
    $full = [System.IO.Path]::GetFullPath($Path.Trim().Trim('"'))
    if ($full.EndsWith('\')) { return $full }
    return ($full + '\')
}

# Delete a program folder, retrying while recently killed processes release file locks.
function Remove-InstallTree {
    param([string]$Dir)
    if (-not (Test-FridaDeletableInstallRoot $Dir)) { return }
    if (-not (Test-Path -LiteralPath $Dir)) { return }
    $lastError = $null
    for ($attempt = 0; $attempt -lt 8; $attempt++) {
        try {
            Remove-Item -LiteralPath $Dir -Recurse -Force -ErrorAction Stop
            return
        } catch {
            $lastError = $_
            Start-Sleep -Milliseconds 400
        }
    }
    throw ("Could not remove " + $Dir + ". " + $lastError.Exception.Message)
}

# Forget project, reviewer, first-run, avatar, and saved sign-in.
# Logs stay so a failed uninstall can still be read.
# References: settings.json, custom_avatar.png, .secret_store, auth_browser_profile.
function Remove-FridaUserState {
    $roots = @(
        (Join-Path $env:LOCALAPPDATA "FRIDA"),
        (Join-Path $env:LOCALAPPDATA "FlowReviewDownloader")
    )
    $files = @("settings.json", "custom_avatar.png", "install_path.txt")
    $folders = @(".secret_store", "auth_browser_profile")
    foreach ($root in $roots) {
        if (-not $root) { continue }
        foreach ($name in $files) {
            $path = Join-Path $root $name
            if (Test-Path -LiteralPath $path) {
                Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
            }
        }
        foreach ($name in $folders) {
            $path = Join-Path $root $name
            if (Test-Path -LiteralPath $path) {
                Remove-Item -LiteralPath $path -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
    # python-keyring stores generic credentials as the service name, or secret@service.
    $services = @("FRIDA", "FlowReviewDownloader")
    $listed = ""
    try { $listed = (& cmdkey /list 2>&1 | Out-String) } catch { $listed = "" }
    $seen = @{}
    foreach ($line in ($listed -split "`r?`n")) {
        $match = [regex]::Match($line, "Target:\s*(.+)$")
        if (-not $match.Success) { continue }
        $target = $match.Groups[1].Value.Trim()
        if (-not $target) { continue }
        $hit = $false
        foreach ($service in $services) {
            if ($target -eq $service) { $hit = $true }
            if ($target.EndsWith("@" + $service)) { $hit = $true }
            if ($target.EndsWith("target=" + $service)) { $hit = $true }
        }
        if (-not $hit) { continue }
        $deleteName = $target
        $prefix = "LegacyGeneric:target="
        if ($deleteName.StartsWith($prefix)) {
            $deleteName = $deleteName.Substring($prefix.Length)
        }
        if ($seen.ContainsKey($deleteName)) { continue }
        $seen[$deleteName] = $true
        try { & cmdkey ("/delete:" + $deleteName) | Out-Null } catch {}
    }
}

# --- Main uninstall workflow -------------------------------------------------
try {
    # An installed copy sits inside the folder it deletes. Run a temp copy instead.
    $selfPath = $MyInvocation.MyCommand.Path
    $installPrefix = Get-FridaInstallPrefix $InstallRoot
    if ($selfPath -and $installPrefix -and $selfPath.StartsWith($installPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        $tempCopy = Join-Path $env:TEMP "FRIDA-Uninstall.ps1"
        $tempVbs = Join-Path $env:TEMP "FRIDA-run_hidden.vbs"
        Copy-Item -LiteralPath $selfPath -Destination $tempCopy -Force
        $vbsSource = Join-Path $ScriptDir "run_hidden.vbs"
        if (Test-Path -LiteralPath $vbsSource) {
            Copy-Item -LiteralPath $vbsSource -Destination $tempVbs -Force
        }
        $wscript = Join-Path $env:SystemRoot "System32\wscript.exe"
        $powerShell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $wscript
        $psi.Arguments = "//B //Nologo """ + $tempVbs + """ """ + $powerShell + """ -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File """ + $tempCopy + """"
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
        [void][System.Diagnostics.Process]::Start($psi)
        exit 0
    }

    $running = @(Get-FridaProcessIds)
    if ($running.Count -gt 0) {
        $choice = Show-RunningFridaPrompt
        if ($choice -eq "yes") {
            Stop-FridaProcesses
        } else {
            # "NO!" already played the bark. The title-bar X cancels quietly.
            exit 0
        }
    }

    $desktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "FRIDA.lnk"
    $startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\FRIDA.lnk"
    $uninstallLink = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Uninstall FRIDA.lnk"
    $legacyDesktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "Flow Review Downloader.lnk"
    $legacyStartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Flow Review Downloader.lnk"
    $uninstallReg = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\FRIDA"
    if (Test-Path -LiteralPath $uninstallReg) {
        Remove-Item -LiteralPath $uninstallReg -Recurse -Force -ErrorAction SilentlyContinue
    }
    foreach ($shortcut in @($desktop, $startMenu, $uninstallLink, $legacyDesktop, $legacyStartMenu)) {
        if (Test-Path -LiteralPath $shortcut) {
            Remove-Item -LiteralPath $shortcut -Force -ErrorAction SilentlyContinue
        }
    }

    $recorded = ""
    if (Test-Path -LiteralPath $RecordedInstallFile) {
        $recorded = [string](Get-Content -LiteralPath $RecordedInstallFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        $recorded = $recorded.Trim()
    }
    $roots = New-Object System.Collections.Generic.List[string]
    foreach ($dir in @($InstallRoot, $LegacyInstallRoot, $recorded)) {
        if (-not (Test-FridaDeletableInstallRoot $dir)) { continue }
        $key = $dir.Trim().TrimEnd('\').ToLower()
        $already = $false
        foreach ($seen in $roots) {
            if ($seen.Trim().TrimEnd('\').ToLower() -eq $key) { $already = $true }
        }
        if (-not $already) { [void]$roots.Add($dir) }
    }
    foreach ($dir in $roots) {
        Remove-InstallTree $dir
    }
    Remove-FridaUserState

    Show-FridaNotice -Message "FRIDA UNINSTALLED!" -Title "FRIDA" -ButtonText "Close"
    exit 0
} catch {
    Save-FridaFailure -Failure $_ -LogFileName "uninstall_error.log"
    exit 1
}
} catch {
    Save-FridaFailure -Failure $_ -LogFileName "uninstall_error.log"
    exit 1
}
