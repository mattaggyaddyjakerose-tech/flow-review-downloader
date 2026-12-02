"""v18 tests: single-window layout, pending reviews, existing-file retrieve, and the standalone package.

Purpose:
    Covers the FRIDA 1.0.9 behavior that is easy to prove without a live Flow site:
    centering math, auto-preview readiness, the in-window Thinking overlay and
    Settings/Preview switch, always listing earlier pending reviews, unchecking
    files that already exist, overwriting a file the user checked again, the
    standalone folder layout, hidden uninstall launch, and 7-bit ASCII text.

Connections:
    - Exercises `ui.py`, `download_manager.py`, `paths.py`, `settings.py`,
      and the files under `standalone/FRIDA/`.
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path

from flow_review_downloader import __version__
from flow_review_downloader.download_manager import (
    DownloadManager,
    default_retrieve_selection,
    plan_destination_names,
)
from flow_review_downloader.models import AssetRef, ProjectInfo, SourceFile, SourceKind, TransferStatus, VersionRef
from flow_review_downloader.paths import atomic_replace
from flow_review_downloader.settings import AppSettings
from flow_review_downloader.ui import (
    SPI_GETWORKAREA,
    ThinkingOverlay,
    center_rect_in_work_area,
    is_auto_preview_ready,
    windows_primary_work_area,
)

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "standalone" / "FRIDA"
TEXT_SUFFIXES = {".ps1", ".bat", ".sh", ".ini", ".txt", ".example"}


def _source(asset: str, filename: str, source_id: str, kind: SourceKind = SourceKind.DIRECT) -> SourceFile:
    return SourceFile(
        source_id=source_id,
        asset=AssetRef(id=1, code=asset, name=asset, category="Weapons"),
        version=VersionRef(id=2, code="v001", name="v001", task_name="Model"),
        filename=filename,
        kind=kind,
        size_bytes=4,
    )


# Center a window inside a work area that does not start at (0, 0), as when a taskbar is reserved.
def test_center_rect_inside_primary_work_area():
    assert SPI_GETWORKAREA == 0x0030
    # 1920x1080 screen with a 40px taskbar at the bottom -> work height 1040, origin still 0,0.
    x, y = center_rect_in_work_area(1200, 800, 0, 0, 1920, 1040)
    assert (x, y) == (360, 120)
    # Taskbar on the left shifts the work area origin. The window stays inside that rectangle.
    x2, y2 = center_rect_in_work_area(800, 600, 48, 0, 1872, 1080)
    assert (x2, y2) == (48 + (1872 - 800) // 2, (1080 - 600) // 2)
    # A window larger than the work area is pinned to the work-area origin rather than going negative.
    assert center_rect_in_work_area(2000, 2000, 10, 20, 800, 600) == (10, 20)


# Linux has no SPI_GETWORKAREA. The helper must decline instead of inventing a rectangle.
def test_windows_work_area_is_unavailable_off_windows():
    assert windows_primary_work_area() is None


# Demo mode with a saved project, reviewer, and folder is ready. A blank first run is not.
def test_auto_preview_readiness_rules():
    ready = AppSettings(
        demo_mode=True,
        project_id=1001,
        reviewer_id=42,
        output_root=r"D:\Reviews",
    )
    assert is_auto_preview_ready(ready) is True

    missing_folder = AppSettings(demo_mode=True, project_id=1001, reviewer_id=42, output_root="")
    assert is_auto_preview_ready(missing_folder) is False

    live_unsigned = AppSettings(
        demo_mode=False,
        auth_method="session",
        site_url="https://studio.shotgrid.autodesk.com",
        project_id=122,
        reviewer_id=77,
        output_root=r"D:\Reviews",
    )
    assert is_auto_preview_ready(live_unsigned, session_present=False) is False
    assert is_auto_preview_ready(live_unsigned, session_present=True) is True

    script = AppSettings(
        demo_mode=False,
        auth_method="script",
        script_name="review_dl",
        site_url="https://studio.shotgrid.autodesk.com",
        project_id=122,
        reviewer_id=77,
        output_root=r"D:\Reviews",
    )
    assert is_auto_preview_ready(script, session_present=False) is True


# The Thinking card covers its parent, keeps a spinner timer, and removes both on hide.
def test_thinking_overlay_show_and_hide():
    root = tk.Tk()
    root.geometry("400x300+40+40")
    try:
        overlay = ThinkingOverlay(root, on_cancel=lambda: None)
        overlay.show("Checking file sizes")
        root.update()
        assert overlay.winfo_ismapped()
        assert overlay.status_var.get() == "Thinking..."
        assert overlay.detail_var.get() == "Checking file sizes"
        assert overlay._running is True
        assert overlay._after_id is not None
        overlay.set_status("Inspecting ZIP archives")
        assert overlay.detail_var.get() == "Inspecting ZIP archives"
        overlay.hide()
        root.update()
        assert not overlay.winfo_ismapped()
        assert overlay._running is False
        assert overlay._after_id is None
    finally:
        root.destroy()


# First-run settings open Settings. Preview and the three section labels stay in the same window.
def test_view_switch_and_settings_sections(tmp_path: Path):
    from flow_review_downloader.ui import AppController

    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        assert app.current_view == "settings"
        labels = [app.settings_notebook.tab(tab, "text") for tab in app.settings_notebook.tabs()]
        assert labels == ["Settings", "Exclusions & Diagnostics", "Diagnostics"]
        assert "(" not in labels[1]
        assert app.back_btn.cget("text") == "Back to Preview"
        app._show_view("preview")
        root.update()
        assert app.current_view == "preview"
        assert app.preview_view.winfo_ismapped()
        assert not app.settings_view.winfo_ismapped()
        app._show_view("settings")
        root.update()
        assert app.current_view == "settings"
        assert app.settings_view.winfo_ismapped()
        # The old separate scan dialog and the earlier-pending checkbox are gone.
        assert not hasattr(app, "overdue_var")
    finally:
        root.destroy()


# A configured demo install opens Preview and finishes the startup scan without a Start click.
def test_configured_demo_opens_preview_and_scans(tmp_path: Path):
    from flow_review_downloader.settings import save_settings
    from flow_review_downloader.ui import AppController

    appdata = tmp_path / "appdata"
    save_settings(
        AppSettings(
            demo_mode=True,
            auth_method="mock",
            project_id=1001,
            project_name="Demo Game",
            reviewer_id=42,
            reviewer_name="Alex Reviewer",
            output_root=str(tmp_path / "reviews"),
            include_overdue=False,
        ),
        appdata,
    )
    root = tk.Tk()
    try:
        app = AppController(root, appdata)
        root.update()
        # Ready settings skip the Start gate: Preview is already showing and the
        # Thinking overlay is up before the deferred startup callback runs.
        assert app.current_view == "preview"
        assert app.thinking.winfo_ismapped()
        assert app.thinking.status_var.get() == "Thinking..."
        assert app.downloads.status_var.get().startswith("Ready.")
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
    finally:
        root.destroy()


# An on-disk review file starts unchecked. A brand-new file stays checked.
def test_existing_destination_starts_unchecked(tmp_path: Path):
    folder = tmp_path / "Review_02Dec2026"
    folder.mkdir()
    existing = _source("Rifle", "rifle.mb", "pf:1")
    fresh = _source("Knife", "knife.spp", "pf:2")
    names = plan_destination_names([fresh, existing])
    (folder / names["pf:1"]).write_bytes(b"OLD!")
    selected = default_retrieve_selection([existing, fresh], folder, names)
    assert selected["pf:1"] is False
    assert selected["pf:2"] is True
    # Order of the input list does not change the planned filename.
    assert plan_destination_names([existing, fresh]) == names


# Re-checking an existing file and running FETCH replaces the bytes instead of skipping them.
def test_rechecked_existing_file_is_overwritten(tmp_path: Path):
    folder = tmp_path / "Review_02Dec2026"
    src = _source("Rifle", "rifle.mb", "pf:9")
    names = plan_destination_names([src])
    folder.mkdir()
    (folder / names["pf:9"]).write_bytes(b"OLD!")
    assert default_retrieve_selection([src], folder, names)["pf:9"] is False

    new_bytes = b"NEW!"
    calls = {"n": 0}

    def fetch(_source, dest: Path, _progress) -> Path:
        calls["n"] += 1
        dest.write_bytes(new_bytes)
        return dest

    mgr = DownloadManager(AppSettings(output_root=str(tmp_path)), app_data_dir=tmp_path / "app")
    plan = mgr.build_plan(
        ProjectInfo(id=1, name="Valor"),
        "02Dec2026",
        folder,
        [src],
        overwrite_existing=True,
        planned_names=names,
    )
    summary = mgr.execute(plan, fetch_bytes=fetch)
    assert calls["n"] == 1
    assert summary.outcomes[0].status == TransferStatus.COMPLETE
    assert (folder / names["pf:9"]).read_bytes() == new_bytes
    assert [p.name for p in folder.iterdir() if p.is_file()] == [names["pf:9"]]


# atomic_replace overwrites only when the caller asks it to.
def test_atomic_replace_overwrite_flag(tmp_path: Path):
    src = tmp_path / "staged.mb"
    dest = tmp_path / "rifle.mb"
    dest.write_bytes(b"OLD")
    src.write_bytes(b"NEW")
    try:
        atomic_replace(src, dest, overwrite=False)
        raised = False
    except FileExistsError:
        raised = True
    assert raised is True
    assert dest.read_bytes() == b"OLD"
    src.write_bytes(b"NEW")
    atomic_replace(src, dest, overwrite=True)
    assert dest.read_bytes() == b"NEW"
    assert not src.exists()


# The extracted package root is exactly the five items Windows users should see.
def test_standalone_folder_layout():
    names = sorted(p.name for p in PACKAGE.iterdir())
    assert names == ["FRIDA_devlog.txt", "Install.bat", "Uninstall.bat", "_ReadMeFirst.txt", "app"]
    scripts = PACKAGE / "app" / "scripts"
    assert (scripts / "Install.ps1").is_file()
    assert (scripts / "Uninstall.ps1").is_file()
    assert (PACKAGE / "app" / "setup.ini.example").is_file()
    assert not (PACKAGE / "PythonPath.txt.example").exists()
    assert not (PACKAGE / "START_HERE.txt").exists()
    assert not (PACKAGE / "Install.ps1").exists()
    assert not (PACKAGE / "Uninstall.ps1").exists()
    readme = (PACKAGE / "_ReadMeFirst.txt").read_text(encoding="ascii")
    assert "Unblock" in readme
    assert "Extract All" in readme
    install_bat = (PACKAGE / "Install.bat").read_text(encoding="ascii")
    assert r"app\scripts\Install.ps1" in install_bat
    uninstall_bat = (PACKAGE / "Uninstall.bat").read_text(encoding="ascii")
    assert "WindowStyle Hidden" in uninstall_bat
    assert "pause" not in uninstall_bat.lower()
    uninstall_ps1 = (scripts / "Uninstall.ps1").read_text(encoding="ascii")
    assert "FRIDA is running. Are you sure you want to uninstall?" in uninstall_ps1
    assert "YES. SHOO!" in uninstall_ps1
    assert "NO!" in uninstall_ps1
    assert "FRIDA UNINSTALLED!" in uninstall_ps1
    assert "PlaySync" in uninstall_ps1
    assert "Get-CimInstance Win32_Process" in uninstall_ps1
    install_ps1 = (scripts / "Install.ps1").read_text(encoding="ascii")
    assert "$PayloadRoot" in install_ps1
    assert "setup.ini" in install_ps1
    assert "PythonPath.txt" in install_ps1
    assert "/XD .venv __pycache__ runtime scripts" in install_ps1


# Installer text, the devlog, and the ini example stay 7-bit ASCII for PowerShell 5.1.
def test_release_text_files_are_7bit_ascii():
    offenders: list[str] = []
    for path in REPO.rglob("*"):
        if not path.is_file():
            continue
        if any(part in {".venv", "__pycache__", ".git"} for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and not path.name.endswith(".example"):
            continue
        data = path.read_bytes()
        bad = [index for index, byte in enumerate(data) if byte > 127]
        if bad:
            offenders.append(f"{path}:{bad[0]}")
    assert offenders == []
