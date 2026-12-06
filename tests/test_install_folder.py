"""Install folder selection: custom directories and drive roots.

Purpose:
    Locks the PowerShell installer's path rules. A chosen folder replaces the
    default %LOCALAPPDATA%\\Programs\\FRIDA location for launch.bat, shortcuts,
    and uninstall. A drive root such as D:\\ is installed as D:\\FRIDA and is
    never deleted.

Connections:
    - Reads standalone/FRIDA/app/scripts/Install.ps1 and Uninstall.ps1.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INSTALL_PS1 = REPO / "standalone" / "FRIDA" / "app" / "scripts" / "Install.ps1"
UNINSTALL_PS1 = REPO / "standalone" / "FRIDA" / "app" / "scripts" / "Uninstall.ps1"


def _extract_function(text: str, name: str) -> str:
    marker = "function " + name
    start = text.find(marker)
    assert start >= 0, name
    # Brace depth after the function keyword. The body starts at the first '{'.
    brace = text.find("{", start)
    depth = 0
    for index in range(brace, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    raise AssertionError("unclosed " + name)


def resolve_frida_install_path(raw: str) -> str:
    """Same decisions as Install.ps1 Resolve-FridaInstallPath, without Win32 GetFullPath."""
    text = (raw or "").strip().strip('"').strip()
    if not text:
        raise ValueError("Choose a folder.")
    if re.fullmatch(r"[A-Za-z]", text):
        return text.upper() + ":\\FRIDA"
    if re.fullmatch(r"[A-Za-z]:[\\/]?", text):
        return text[0].upper() + ":\\FRIDA"
    candidate = text.replace("/", "\\")
    if re.fullmatch(r"[A-Za-z]:\\", candidate):
        return candidate[0].upper() + ":\\FRIDA"
    if len(candidate) > 3 and candidate.endswith("\\"):
        candidate = candidate.rstrip("\\")
    if re.fullmatch(r"[A-Za-z]:\\", candidate):
        return candidate[0].upper() + ":\\FRIDA"
    return candidate


def is_deletable_install_root(path: str) -> bool:
    """Same decisions as Uninstall.ps1 Test-FridaDeletableInstallRoot for absolute paths."""
    text = (path or "").strip().strip('"').strip()
    if not text:
        return False
    if re.fullmatch(r"[A-Za-z]", text):
        return False
    if re.fullmatch(r"[A-Za-z]:[\\/]?", text):
        return False
    candidate = text.replace("/", "\\")
    if len(candidate) > 3 and candidate.endswith("\\"):
        candidate = candidate.rstrip("\\")
    if re.fullmatch(r"[A-Za-z]:\\?", candidate):
        return False
    return True


# Drive letters and roots nest under \FRIDA. Real folders stay put, spaces included.
def test_drive_roots_and_custom_folders_resolve():
    assert resolve_frida_install_path("D") == "D:\\FRIDA"
    assert resolve_frida_install_path("d") == "D:\\FRIDA"
    assert resolve_frida_install_path("D:") == "D:\\FRIDA"
    assert resolve_frida_install_path("D:\\") == "D:\\FRIDA"
    assert resolve_frida_install_path("D:/") == "D:\\FRIDA"
    assert resolve_frida_install_path("D:\\Tools") == "D:\\Tools"
    assert resolve_frida_install_path("D:\\Tools\\") == "D:\\Tools"
    assert resolve_frida_install_path("D:\\FRIDA") == "D:\\FRIDA"
    assert resolve_frida_install_path("C:\\My Apps\\FRIDA") == "C:\\My Apps\\FRIDA"
    assert resolve_frida_install_path("C:\\My Apps\\FRIDA\\") == "C:\\My Apps\\FRIDA"
    assert resolve_frida_install_path('  "D:\\Tools\\FRIDA"  ') == "D:\\Tools\\FRIDA"
    assert resolve_frida_install_path("D:\\New\\Nested\\FRIDA") == "D:\\New\\Nested\\FRIDA"

    install = INSTALL_PS1.read_text(encoding="ascii")
    resolver = _extract_function(install, "Resolve-FridaInstallPath")
    assert '":\\FRIDA"' in resolver
    assert "GetFullPath" in resolver
    assert "Test-FridaDriveRoot" in install
    # The three typed forms are classified before GetFullPath, so D: is not a relative path.
    bare = resolver.find("^[A-Za-z]$")
    colon = resolver.find("^[A-Za-z]:[\\\\/]?$")
    full = resolver.find("GetFullPath")
    assert 0 <= bare < colon < full


# A drive root is not a folder uninstall may remove. A custom folder with spaces is.
def test_uninstall_refuses_drive_roots():
    assert is_deletable_install_root("D") is False
    assert is_deletable_install_root("D:") is False
    assert is_deletable_install_root("D:\\") is False
    assert is_deletable_install_root("D:/") is False
    assert is_deletable_install_root("C:\\") is False
    assert is_deletable_install_root("D:\\FRIDA") is True
    assert is_deletable_install_root("D:\\Tools") is True
    assert is_deletable_install_root("C:\\My Apps\\FRIDA") is True

    uninstall = UNINSTALL_PS1.read_text(encoding="ascii")
    guard = _extract_function(uninstall, "Test-FridaDeletableInstallRoot")
    assert "Test-FridaDriveRoot" in guard
    remove = _extract_function(uninstall, "Remove-InstallTree")
    assert remove.find("Test-FridaDeletableInstallRoot") < remove.find("Remove-Item")
    workflow = uninstall.split("# --- Main uninstall workflow", 1)[1]
    assert "Get-FridaInstallPrefix" in workflow
    assert "TrimEnd('\\') + '\\'" not in workflow
    assert workflow.find("Test-FridaDeletableInstallRoot") < workflow.find("Remove-InstallTree")


# Once a folder is chosen, launch.bat is under that folder, not the default AppData path.
def test_custom_install_folder_rebinds_launcher_before_write():
    install = INSTALL_PS1.read_text(encoding="ascii")
    default_at = install.find('Join-Path $env:LOCALAPPDATA "Programs\\FRIDA"')
    assert default_at > 0
    # The startup launcher path is empty until the chosen folder is applied.
    assert '$Launcher = ""' in install
    assert 'Join-Path $InstallRoot "launch.bat"' not in install.split("function Set-FridaInstallLocation", 1)[0]

    binder = _extract_function(install, "Set-FridaInstallLocation")
    assert "$script:InstallRoot = $resolved" in binder
    assert 'Join-Path $script:InstallRoot "launch.bat"' in binder
    assert "New-FridaDirectory $script:InstallRoot" in binder
    assert binder.find("$script:Launcher") < binder.find("New-FridaDirectory")

    workflow = _extract_function(install, "Invoke-FridaInstall")
    assert 'Join-Path $env:LOCALAPPDATA "Programs\\FRIDA"' not in workflow
    assert workflow.find("Set-FridaInstallLocation") < workflow.find("Set-Content -LiteralPath $Launcher")
    assert "Checking the FRIDA package" in workflow
    assert workflow.find("Set-FridaInstallLocation") < workflow.find("Checking Python")

    click = install.split("$install.Add_Click", 1)[1].split("$welcome.BringToFront()", 1)[0]
    assert "Resolve-FridaInstallPath" in click
    assert "$script:InstallRoot = $full" in click
    assert click.find("Resolve-FridaInstallPath") < click.find("Invoke-FridaInstall")
    assert "$script:PathBox.Text = $full" in click


# Windows PowerShell 5.1 cmdlets that accept -LiteralPath. New-Item does not.
_PS51_LITERAL_PATH = {
    "Test-Path",
    "Get-Content",
    "Set-Content",
    "Add-Content",
    "Clear-Content",
    "Remove-Item",
    "Copy-Item",
    "Move-Item",
    "Get-Item",
    "Get-ChildItem",
    "Rename-Item",
}


# -LiteralPath is only used on cmdlets Windows PowerShell 5.1 actually has.
# New-Item -LiteralPath throws for the default folder and for D:\ alike.
def test_literalpath_is_windows_powershell_51_safe():
    import re

    for path in (INSTALL_PS1, UNINSTALL_PS1):
        for lineno, line in enumerate(path.read_text(encoding="ascii").splitlines(), 1):
            code = line.split("#", 1)[0]
            if "-LiteralPath" not in code:
                continue
            # The cmdlet that owns -LiteralPath is the one written immediately before it.
            # Join-Path may appear later as the path value; it does not take -LiteralPath.
            assert not re.search(r"New-Item\b[^\n]*-LiteralPath", code), (path.name, lineno, line)
            assert not re.search(r"Join-Path\b[^\n]*-LiteralPath", code), (path.name, lineno, line)
            match = re.search(r"([A-Za-z]+-[A-Za-z]+)\s+-LiteralPath", code)
            assert match, (path.name, lineno, line)
            assert match.group(1) in _PS51_LITERAL_PATH, (path.name, lineno, line)

    install = INSTALL_PS1.read_text(encoding="ascii")
    creator = _extract_function(install, "New-FridaDirectory")
    assert "[System.IO.Directory]::CreateDirectory" in creator
    assert "New-Item" not in creator
    # The helper refuses a raw drive root. Set-FridaInstallLocation uses it for
    # the default LocalAppData path and for a resolved D:\FRIDA folder.
    assert "Test-FridaDriveRoot" in creator
    binder = _extract_function(install, "Set-FridaInstallLocation")
    assert "New-FridaDirectory $script:InstallRoot" in binder
    workflow = _extract_function(install, "Invoke-FridaInstall")
    assert workflow.find("Set-FridaInstallLocation") < workflow.find("Checking Python")
    assert "New-Item -ItemType Directory -Force -LiteralPath" not in install


# Shortcuts, registry, and the icon use the rebound install folder, including names with spaces.
def test_shortcuts_and_registry_follow_the_chosen_folder():
    install = INSTALL_PS1.read_text(encoding="ascii")
    workflow = _extract_function(install, "Invoke-FridaInstall")
    for needle in (
        "InstallLocation",
        "DisplayIcon",
        "UninstallString",
        "New-AppShortcut",
        "$IconPath",
        "-WorkDir $InstallRoot",
        "-LiteralPath $Launcher",
    ):
        assert needle in workflow
    binder = _extract_function(install, "Set-FridaInstallLocation")
    assert 'Join-Path $script:InstallRoot "assets\\FRIDA.ico"' in binder
    # A spaced folder is not a special case that falls back to AppData.
    assert resolve_frida_install_path("C:\\My Apps\\FRIDA") == "C:\\My Apps\\FRIDA"
    assert "Programs\\FRIDA" not in binder
