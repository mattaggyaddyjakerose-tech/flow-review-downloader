"""Window tests: single-window layout, pending reviews, existing-file retrieve, and the standalone package.

Purpose:
    Covers the FRIDA 1.0.10 behavior that is easy to prove without a live Flow site:
    centering math, auto-preview readiness, the Searching overlay (headline,
    FRIDA-brown spinner, translucent scrim or card-only fallback) and
    Settings/Preview switch (centered mode badge, Settings on the Preview
    header, Preview and Save & Preview on the Settings header, no blue
    banner, no Settings button on the Preview search bar), always listing earlier pending reviews, unchecking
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
from flow_review_downloader.paths import atomic_replace, review_folder_name
from flow_review_downloader.settings import AppSettings
from flow_review_downloader.ui import (
    SEARCHING_HEADLINE,
    SEARCHING_SCRIM_ALPHA,
    SEARCHING_SPINNER_COLOR,
    SEARCHING_SPINNER_TRACK,
    ThinkingOverlay,
    SPI_GETWORKAREA,
    alpha_value_matches,
    center_rect_in_work_area,
    is_auto_preview_ready,
    windows_primary_work_area,
)

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "standalone" / "FRIDA"
TEXT_SUFFIXES = {".ps1", ".bat", ".sh", ".vbs", ".ini", ".txt", ".example"}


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


# A reported alpha of 1.0 is not translucency. An exact 0.42 read-back is.
def test_alpha_readback_must_match_the_requested_scrim():
    assert alpha_value_matches(SEARCHING_SCRIM_ALPHA, SEARCHING_SCRIM_ALPHA) is True
    assert alpha_value_matches(SEARCHING_SCRIM_ALPHA, 1.0) is False
    assert alpha_value_matches(SEARCHING_SCRIM_ALPHA, "nope") is False
    assert SEARCHING_SCRIM_ALPHA == 0.42
    assert SEARCHING_SPINNER_COLOR == "#B17241"
    assert SEARCHING_SPINNER_TRACK == "#E9DACB"
    assert SEARCHING_HEADLINE == "Searching..."


# Outlines of the spinner track and the spinning arc.
def _spinner_outlines(overlay: ThinkingOverlay) -> list[str]:
    assert overlay.canvas is not None
    return [str(overlay.canvas.itemcget(item, "outline")) for item in overlay.canvas.find_withtag("spin")]


# True when some child is place()'d across the whole main window (the old opaque cover).
def _has_full_place_cover(root: tk.Misc) -> bool:
    for child in root.winfo_children():
        info_fn = getattr(child, "place_info", None)
        if info_fn is None:
            continue
        try:
            info = info_fn()
        except tk.TclError:
            continue
        if info.get("relwidth") in ("1", "1.0") and info.get("relheight") in ("1", "1.0"):
            return True
    return False


# The Searching card is centered on the main window's client rectangle.
def _assert_card_centered(root: tk.Misc, overlay: ThinkingOverlay, tolerance: int = 8) -> None:
    assert overlay.card is not None
    card_cx = overlay.card.winfo_rootx() + overlay.card.winfo_width() / 2
    card_cy = overlay.card.winfo_rooty() + overlay.card.winfo_height() / 2
    root_cx = root.winfo_rootx() + root.winfo_width() / 2
    root_cy = root.winfo_rooty() + root.winfo_height() / 2
    assert abs(card_cx - root_cx) <= tolerance
    assert abs(card_cy - root_cy) <= tolerance


# Fallback path: no solid full-window cover, Searching... headline, FRIDA-brown wheel, clean hide.
def test_searching_overlay_fallback_card_show_and_hide():
    root = tk.Tk()
    root.geometry("400x300+40+40")
    try:
        overlay = ThinkingOverlay(root, on_cancel=lambda: None, translucent=False)
        before = set(root.winfo_children())
        overlay.show("Checking file sizes")
        root.update()
        assert overlay.winfo_ismapped()
        assert overlay.status_var.get() == "Searching..."
        assert overlay.detail_var.get() == "Checking file sizes"
        assert overlay._running is True
        assert overlay._after_id is not None
        assert overlay.scrim is None
        assert overlay.uses_translucent_scrim is False
        assert overlay._grabbed is True
        assert not _has_full_place_cover(root)
        outlines = [color.lower() for color in _spinner_outlines(overlay)]
        assert SEARCHING_SPINNER_COLOR.lower() in outlines
        assert SEARCHING_SPINNER_TRACK.lower() in outlines
        _assert_card_centered(root, overlay)
        overlay.set_status("Inspecting ZIP archives")
        assert overlay.detail_var.get() == "Inspecting ZIP archives"
        overlay.hide()
        root.update()
        assert not overlay.winfo_ismapped()
        assert overlay._running is False
        assert overlay._after_id is None
        assert overlay.card is None
        assert overlay.scrim is None
        assert set(root.winfo_children()) == before
    finally:
        root.destroy()


# Translucent path: scrim tracks the client area, card stays opaque and centered, hide destroys both.
def test_searching_overlay_scrim_syncs_and_tears_down():
    root = tk.Tk()
    root.geometry("500x340+20+24")
    try:
        overlay = ThinkingOverlay(root, on_cancel=lambda: None, translucent=True)
        overlay.show("Querying the Flow review queue")
        root.update()
        assert overlay.uses_translucent_scrim is True
        assert overlay.scrim is not None
        assert overlay.scrim_alpha_requested == SEARCHING_SCRIM_ALPHA
        assert overlay.scrim.winfo_width() == root.winfo_width()
        assert overlay.scrim.winfo_height() == root.winfo_height()
        assert overlay.scrim.winfo_rootx() == root.winfo_rootx()
        assert overlay.scrim.winfo_rooty() == root.winfo_rooty()
        assert overlay._grabbed is False
        _assert_card_centered(root, overlay)
        try:
            card_alpha = float(overlay.card.attributes("-alpha"))  # type: ignore[union-attr]
        except tk.TclError:
            card_alpha = 1.0
        assert card_alpha > 0.9

        root.geometry("640x420+90+70")
        root.update()
        assert overlay.scrim is not None
        assert overlay.scrim.winfo_width() == root.winfo_width()
        assert overlay.scrim.winfo_height() == root.winfo_height()
        assert overlay.scrim.winfo_rootx() == root.winfo_rootx()
        assert overlay.scrim.winfo_rooty() == root.winfo_rooty()
        _assert_card_centered(root, overlay)

        root.withdraw()
        root.update()
        assert overlay._suspended is True
        assert overlay.scrim is not None
        assert not overlay.scrim.winfo_ismapped()
        assert overlay.card is not None
        assert not overlay.card.winfo_ismapped()

        root.deiconify()
        root.update()
        assert overlay.winfo_ismapped() is True
        assert overlay.scrim is not None
        assert overlay.scrim.winfo_width() == root.winfo_width()
        assert overlay.scrim.winfo_rootx() == root.winfo_rootx()

        overlay.hide()
        root.update()
        assert overlay.scrim is None
        assert overlay.card is None
        assert overlay._running is False
        assert overlay._after_id is None
    finally:
        root.destroy()


# Closing the main window cancels the spinner and drops the overlay windows.
def test_searching_overlay_cleans_up_when_the_main_window_closes():
    root = tk.Tk()
    root.geometry("360x240+15+15")
    overlay = ThinkingOverlay(root, on_cancel=lambda: None, translucent=False)
    overlay.show("Checking file sizes")
    root.update()
    assert overlay._after_id is not None
    root.destroy()
    assert overlay._running is False
    assert overlay._after_id is None
    assert overlay.card is None
    assert overlay.scrim is None


# Every button caption under a widget, including buttons on a notebook tab that is not selected.
def _button_texts(widget: tk.Misc) -> list[str]:
    texts: list[str] = []

    # Visit every descendant. Mapping does not matter; the tab that owns the button does.
    def walk(node: tk.Misc) -> None:
        if node.winfo_class() in ("TButton", "Button") or getattr(node, "_frida_button", False):
            texts.append(str(node.cget("text")))
        for child in node.winfo_children():
            walk(child)

    walk(widget)
    return texts


# ttk.Label cget("image") is a one-item tuple. tk.Label returns the name string.
def _shown_image(widget: tk.Misc) -> str:
    image = widget.cget("image")
    if isinstance(image, tuple):
        return str(image[0]) if image else ""
    return str(image)


# Button captions currently mapped under a widget (hidden views and pack_forget do not count).
def _mapped_button_texts(widget: tk.Misc) -> list[str]:
    texts: list[str] = []

    # Visit every descendant. A packed-away button is not mapped, so it is not counted.
    def walk(node: tk.Misc) -> None:
        if (node.winfo_class() in ("TButton", "Button") or getattr(node, "_frida_button", False)) and node.winfo_ismapped():
            texts.append(str(node.cget("text")))
        for child in node.winfo_children():
            walk(child)

    walk(widget)
    return texts


# The LIVE/DEMO badge stays mapped, centered on the bottom status row.
def _assert_badge_centered(app) -> None:
    app.root.update_idletasks()
    assert app.mode_label.winfo_ismapped()
    assert str(app.mode_label.master) == str(app.status_bar)
    assert str(app.status_label.master) == str(app.status_bar)
    assert app.mode_label.winfo_y() == app.status_label.winfo_y()
    text = str(app.demo_var.get())
    assert text.startswith("LIVE") or "DEMO" in text
    badge_mid = app.mode_label.winfo_rootx() + app.mode_label.winfo_width() / 2
    bar_mid = app.status_bar.winfo_rootx() + app.status_bar.winfo_width() / 2
    assert abs(badge_mid - bar_mid) <= 8
    assert app.mode_label not in app.header.winfo_children()


# Settings has no blue Back to Preview banner. That control is gone.
def _assert_no_blue_banner(app) -> None:
    assert not hasattr(app, "back_btn")
    assert "Back to Preview" not in _mapped_button_texts(app.root)

    # Any leftover full-width banner would still carry the old blue background.
    def walk(node: tk.Misc) -> None:
        try:
            bg = str(node.cget("bg")).lower()
        except tk.TclError:
            bg = ""
        assert bg != "#1f6feb"
        for child in node.winfo_children():
            walk(child)

    walk(app.settings_view)


# Settings header is Preview then Save & Preview. The mode badge is centered on the status row.
def _assert_settings_header(app) -> None:
    assert app.current_view == "settings"
    assert app.settings_view.winfo_ismapped()
    assert not app.preview_view.winfo_ismapped()
    assert app.nav_preview.winfo_ismapped()
    assert app.nav_save.winfo_ismapped()
    assert not app.nav_settings.winfo_ismapped()
    assert app.nav_save.winfo_rootx() > app.nav_preview.winfo_rootx()
    assert str(app.nav_save.master) == str(app.header_nav)
    mapped = _mapped_button_texts(app.root)
    assert mapped.count("Save & Preview") == 1
    assert mapped.count("Preview") == 1
    assert "Settings" not in mapped
    assert "Test Connection" not in _button_texts(app.settings_notebook.nametowidget(app.settings_notebook.tabs()[0]))
    assert not hasattr(app.settings_form, "save_btn")
    _assert_badge_centered(app)
    _assert_no_blue_banner(app)


# Preview shows a single header Settings button and no Preview or Save button.
def _assert_preview_header(app) -> None:
    assert app.current_view == "preview"
    assert app.preview_view.winfo_ismapped()
    assert not app.settings_view.winfo_ismapped()
    assert app.nav_settings.winfo_ismapped()
    assert not app.nav_preview.winfo_ismapped()
    assert not app.nav_save.winfo_ismapped()
    mapped = _mapped_button_texts(app.root)
    assert mapped.count("Settings") == 1
    assert "Preview" not in mapped
    assert "Save & Preview" not in mapped
    bar = [
        str(child.cget("text"))
        for child in app.preview_tools.winfo_children()
        if child.winfo_class() in ("TButton", "Button") or getattr(child, "_frida_button", False)
    ]
    assert bar == ["Select all", "Deselect all", "Refresh"]
    assert not hasattr(app, "preview_settings_btn")
    _assert_badge_centered(app)
    _assert_no_blue_banner(app)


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
        assert labels == ["Settings", "Exclusions", "Diagnostics"]
        assert "(" not in labels[1]
        active = app.settings_notebook.tab_face(app.settings_notebook.tabs()[0])
        inactive = app.settings_notebook.tab_face(app.settings_notebook.tabs()[1])
        assert active.cget("bg") != inactive.cget("bg")
        assert active.cget("bg").lower() == "#e8d8c3"
        assert inactive.cget("bg").lower() == "#6b4f3a"
        assert int(active.cget("bd")) >= 2
        assert int(inactive.cget("bd")) >= 2
        assert int(active.cget("padx")) >= 16
        assert int(active.cget("width")) >= 14
        assert int(app.settings_notebook.cget("highlightthickness")) >= 2
        app.settings_notebook.select(app.settings_notebook.tabs()[1])
        root.update()
        assert app.settings_notebook.tab_face(app.settings_notebook.tabs()[1]).cget("bg").lower() == "#e8d8c3"
        assert app.settings_notebook.tab_face(app.settings_notebook.tabs()[0]).cget("bg").lower() == "#6b4f3a"
        checked = [ext for ext, var in app._ext_vars.items() if var.get()]
        assert checked == [".mb", ".spp"]
        assert app.custom_ext_var.get() == ""
        app._ext_vars[".png"].set(True)
        app._ext_vars[".mp4"].set(True)
        app.custom_ext_var.set(".usd, .abc")
        assert app.collect_allowed_extensions() == [".mb", ".spp", ".png", ".mp4", ".usd", ".abc"]
        _assert_settings_header(app)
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


# Run a scan worker on the caller so Tk after() callbacks stay on the test thread.
class _InlineThread:
    # Capture the same arguments threading.Thread accepts for a scan worker.
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    # Run the worker now, on the caller, instead of starting a real thread.
    def start(self) -> None:
        if self._target is not None:
            self._target(*self._args, **self._kwargs)


# Turn a blocking dialog into an assertion so a failed save or scan cannot hang.
def _fail_dialog(*args, **_kwargs):
    raise AssertionError(f"unexpected dialog: {args}")


# Header Settings is the only Settings button on Preview. Preview and Save & Preview both return.
def test_preview_hides_noop_nav_and_settings_round_trip(tmp_path: Path, monkeypatch):
    from flow_review_downloader.ui import AppController
    import flow_review_downloader.ui as ui_mod

    monkeypatch.setattr(ui_mod.messagebox, "showerror", _fail_dialog)
    monkeypatch.setattr(ui_mod.messagebox, "showwarning", _fail_dialog)
    monkeypatch.setattr(ui_mod.threading, "Thread", _InlineThread)

    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        # Settings is showing: Preview and Save & Preview, no Settings button, badge centered.
        _assert_settings_header(app)

        app.nav_preview.invoke()
        root.update()
        _assert_preview_header(app)

        app.nav_settings.invoke()
        root.update()
        _assert_settings_header(app)

        # A complete demo setup lets Save & Preview leave Settings and open the table.
        form = app.settings_form
        form._settings.project_id = 1001
        form._settings.project_name = "Demo Game"
        form._settings.reviewer_id = 42
        form._settings.reviewer_name = "Alex Reviewer"
        form.out_var.set(str(tmp_path / "reviews"))
        form.tz_var.set("UTC")
        app.nav_save.invoke()
        root.update()
        _assert_preview_header(app)
        _assert_badge_centered(app)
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
        # Searching card is up before the deferred startup callback runs.
        assert app.current_view == "preview"
        assert app.thinking.winfo_ismapped()
        assert app.thinking.status_var.get() == "Searching..."
        assert app.downloads.status_var.get().startswith("Ready.")
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
    finally:
        root.destroy()


# Today sits left of the date, then Destination, then the Fetch_ path. No "Review date:" label.
def test_destination_button_sits_left_of_the_fetch_path(tmp_path: Path):
    from flow_review_downloader.ui import AppController

    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        app._show_view("preview")
        app.settings.output_root = str(tmp_path / "reviews")
        app._refresh_dest_preview()
        root.update()

        meta_labels = []
        for child in app.date_entry.master.winfo_children():
            if child.winfo_class() not in ("TLabel", "Label"):
                continue
            meta_labels.append(str(child.cget("text")))
        assert "Destination:" not in meta_labels
        assert "Review date:" not in meta_labels
        assert app.today_btn.cget("text") == "Get Date"
        assert app.today_btn.winfo_rootx() < app.date_entry.winfo_rootx()
        assert app.date_entry.winfo_rootx() < app.folder_btn.winfo_rootx() < app.dest_label.winfo_rootx()
        date_right = app.date_entry.winfo_rootx() + app.date_entry.winfo_width()
        search_right = app.search_entry.winfo_rootx() + app.search_entry.winfo_width()
        assert abs(date_right - search_right) <= 1
        assert date_right < app.folder_btn.winfo_rootx()
        assert abs(app.folder_btn.winfo_rootx() - app.select_all_btn.winfo_rootx()) <= 1
        assert app.folder_btn.cget("text") == "Destination"
        assert "Change folder" not in _mapped_button_texts(app.root)
        expected = review_folder_name(app._parse_date())
        assert expected.startswith("Fetch_")
        assert app.dest_var.get().endswith(expected)
    finally:
        root.destroy()


# The full product name appears once, in the header, with the packaged version.
def test_title_appears_once_with_version(tmp_path: Path):
    from flow_review_downloader.ui import WINDOW_TITLE, AppController, hide_titlebar_icon

    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        assert root.title() == WINDOW_TITLE
        assert root.title() == "FRIDA"
        assert "Flow Review Item Download Assistant" not in root.title()
        hide_titlebar_icon(root)
        assert app.title_frida.cget("text") == "FRIDA"
        assert "bold" in str(app.title_frida.cget("font")).lower()
        assert app.title_subtitle.cget("text") == f" - Flow Review Item Download Assistant {__version__}"
        assert "bold" not in str(app.title_subtitle.cget("font")).lower()
        header = app.title_frida.cget("text") + app.title_subtitle.cget("text")
        assert header == f"FRIDA - Flow Review Item Download Assistant {__version__}"
        assert header.count("Flow Review Item Download Assistant") == 1
        assert app.title_frida.winfo_rootx() < app.nav_preview.winfo_rootx()
        app._show_view("preview")
        root.update()
        assert app.nav_settings.winfo_ismapped()
        assert app.title_frida.winfo_ismapped()
        assert abs(app.title_row.winfo_rooty() - app.nav_settings.winfo_rooty()) <= 12
        assert app.title_frida.winfo_rootx() < app.nav_settings.winfo_rootx()
        assert str(app.mode_label.master) == str(app.status_bar)
        assert app.mode_label not in app.header.winfo_children()
        assert __version__ in app.diag_text.get("1.0", tk.END)
        assert app.mode_label.winfo_ismapped()
    finally:
        root.destroy()


# Preview stacks the lead buttons beside the avatar, and FETCH! uses the sampled blue when a file is checked.
def test_preview_stack_and_fetch_swatch(tmp_path: Path):
    from flow_review_downloader.ui import (
        AVATAR_SIZE,
        FETCH_IDLE_BG,
        FETCH_READY_BG,
        FETCH_READY_FG,
        AppController,
    )

    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        app._show_view("preview")
        root.update()

        assert app._avatar_photo.width() == AVATAR_SIZE
        assert app._avatar_photo.height() == AVATAR_SIZE
        assert app.avatar_label.winfo_rootx() < app.project_btn.winfo_rootx()
        assert app.project_btn.winfo_rooty() < app.reviewer_btn.winfo_rooty() < app.today_btn.winfo_rooty()
        assert app.today_btn.winfo_rooty() < app.preview_tools.winfo_rooty()
        assert not hasattr(app, "reviewed_category")
        assert not hasattr(app, "reviewed_extension")
        assert not hasattr(app, "search_all_btn")
        assert abs(app.project_btn.winfo_rootx() - app.reviewer_btn.winfo_rootx()) <= 2
        assert abs(app.reviewer_btn.winfo_rootx() - app.today_btn.winfo_rootx()) <= 2
        assert abs(app.project_btn.winfo_width() - app.reviewer_btn.winfo_width()) <= 2
        assert abs(app.reviewer_btn.winfo_width() - app.today_btn.winfo_width()) <= 2
        preview_labels = []

        # The old "Review date:" caption is gone from Preview. Settings still has its own date field.
        def walk(node: tk.Misc) -> None:
            if node.winfo_class() in ("TLabel", "Label"):
                preview_labels.append(str(node.cget("text")))
            for child in node.winfo_children():
                walk(child)

        walk(app.preview_view)
        assert "Review date:" not in preview_labels
        bar = [
            str(child.cget("text"))
            for child in app.preview_tools.winfo_children()
            if child.winfo_class() in ("TButton", "Button") or getattr(child, "_frida_button", False)
        ]
        assert bar == ["Select all", "Deselect all", "Refresh"]

        assert getattr(app.fetch_btn, "_frida_button", False)
        assert app.fetch_btn.cget("text") == "FETCH!"
        assert app.fetch_btn.winfo_rootx() > app.project_btn.winfo_rootx()
        assert app.fetch_btn.winfo_rooty() < app.tree.winfo_rooty()
        assert str(app.fetch_btn.cget("state")) == "disabled"
        assert app.fetch_btn.cget("bg").lower() == FETCH_IDLE_BG.lower()
        assert FETCH_READY_BG.upper() == "#7A8F88"

        src = _source("Rifle", "rifle.mb", "pf:1")
        app._rows = [src]
        app.selected = {src.source_id: True}
        app._scanning = False
        app._busy_download = False
        app._apply_fetch_style()
        assert str(app.fetch_btn.cget("state")) == "normal"
        assert app.fetch_btn.cget("bg").lower() == FETCH_READY_BG.lower()
        assert app.fetch_btn.cget("fg").lower() == FETCH_READY_FG.lower()
        font = str(app.fetch_btn.cget("font")).lower()
        assert "bold" in font

        app.selected = {src.source_id: False}
        app._apply_fetch_style()
        assert str(app.fetch_btn.cget("state")) == "disabled"
        assert app.fetch_btn.cget("bg").lower() == FETCH_IDLE_BG.lower()
    finally:
        root.destroy()


# A picked image is copied into AppData, shown immediately, and Revert restores the bundled dog.
def test_custom_avatar_persists_and_revert_restores_the_default(tmp_path: Path, monkeypatch):
    from PIL import Image

    from flow_review_downloader.settings import load_settings
    from flow_review_downloader.ui import AppController, icon_png_path
    import flow_review_downloader.ui as ui_mod

    bundled_before = icon_png_path().read_bytes()
    src = tmp_path / "wide-face.png"
    Image.new("RGB", (180, 40), (20, 180, 40)).save(src)
    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        settings_tab = app.settings_notebook.nametowidget(app.settings_notebook.tabs()[0])
        assert "Replace Avatar..." in _button_texts(settings_tab)
        assert "Revert to Default" in _button_texts(settings_tab)
        assert str(app.settings_form.revert_avatar_btn.cget("state")) == "disabled"
        default_photo = app._avatar_photo
        assert app.settings_form.avatar_preview.winfo_ismapped()
        assert app.settings_form._settings_avatar_photo is default_photo
        assert _shown_image(app.settings_form.avatar_preview) == str(default_photo)
        assert default_photo.width() == 112

        monkeypatch.setattr(ui_mod.filedialog, "askopenfilename", lambda **_kwargs: str(src))
        app.settings_form.replace_avatar_btn.invoke()
        root.update()

        copied = tmp_path / "custom_avatar.png"
        assert copied.is_file()
        assert icon_png_path().read_bytes() == bundled_before
        assert app.settings.custom_avatar_path == str(copied)
        assert load_settings(tmp_path).custom_avatar_path == str(copied)
        assert str(app.settings_form.revert_avatar_btn.cget("state")) == "normal"
        assert app._avatar_photo is not default_photo
        assert app._avatar_photo.width() == 112
        assert app._avatar_photo.height() == 112
        assert app.settings_form._settings_avatar_photo is app._avatar_photo
        assert _shown_image(app.settings_form.avatar_preview) == str(app._avatar_photo)
        custom_photo = app._avatar_photo

        app.settings_form.revert_avatar_btn.invoke()
        root.update()
        assert app.settings.custom_avatar_path == ""
        assert load_settings(tmp_path).custom_avatar_path == ""
        assert not copied.exists()
        assert str(app.settings_form.revert_avatar_btn.cget("state")) == "disabled"
        assert icon_png_path().read_bytes() == bundled_before
        assert app._avatar_photo.width() == 112
        assert app._avatar_photo is not custom_photo
        assert app.settings_form._settings_avatar_photo is app._avatar_photo
        assert _shown_image(app.settings_form.avatar_preview) == str(app._avatar_photo)
    finally:
        root.destroy()


# Test Connection sits on Diagnostics, immediately left of Run connection diagnostics, and still runs.
def test_test_connection_lives_on_the_diagnostics_tab(tmp_path: Path, monkeypatch):
    from flow_review_downloader.ui import AppController
    import flow_review_downloader.ui as ui_mod

    seen: list[str] = []

    # Record the dialog Test Connection shows in Demo mode instead of blocking on Tk.
    def _capture_info(_title, message, **_kwargs):
        seen.append(str(message))

    monkeypatch.setattr(ui_mod.messagebox, "showinfo", _capture_info)
    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        settings_tab = app.settings_notebook.nametowidget(app.settings_notebook.tabs()[0])
        diag_tab = app.settings_notebook.nametowidget(app.settings_notebook.tabs()[2])
        assert app.settings_notebook.tab(diag_tab, "text") == "Diagnostics"
        assert "Test Connection" not in _button_texts(settings_tab)
        assert _button_texts(diag_tab)[:2] == ["Test Connection", "Run connection diagnostics"]

        app.settings_notebook.select(app.settings_notebook.tabs()[2])
        root.update()
        assert app.settings_form.test_btn.winfo_ismapped()
        assert app.diag_run_btn.winfo_ismapped()
        assert app.settings_form.test_btn.master is app.diag_run_btn.master
        assert app.settings_form.test_btn.winfo_rootx() < app.diag_run_btn.winfo_rootx()

        # Demo mode disables the button. Enable it only long enough to prove the same command still runs.
        app.settings_form.test_btn.configure(state=tk.NORMAL)
        app.settings_form.test_btn.invoke()
        assert seen
        assert "Demo mode" in seen[0]
    finally:
        root.destroy()


# An on-disk review file starts unchecked. A brand-new file stays checked.
def test_existing_destination_starts_unchecked(tmp_path: Path):
    folder = tmp_path / review_folder_name("02Dec2026")
    assert folder.name == "Fetch_02Dec2026"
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
    folder = tmp_path / review_folder_name("02Dec2026")
    assert folder.name == "Fetch_02Dec2026"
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
    assert names == ["FRIDA_devlog.txt", "Install.vbs", "Uninstall.vbs", "_ReadMeFirst.txt", "app"]
    scripts = PACKAGE / "app" / "scripts"
    assert (scripts / "Install.ps1").is_file()
    assert (scripts / "Uninstall.ps1").is_file()
    assert (scripts / "run_hidden.vbs").is_file()
    assert (PACKAGE / "app" / "setup.ini.example").is_file()
    assert not (PACKAGE / "PythonPath.txt.example").exists()
    assert not (PACKAGE / "START_HERE.txt").exists()
    assert not (PACKAGE / "Install.ps1").exists()
    assert not (PACKAGE / "Uninstall.ps1").exists()
    readme = (PACKAGE / "_ReadMeFirst.txt").read_text(encoding="ascii")
    assert "Unblock" in readme
    assert "Extract All" in readme
    assert "Fetch_<DDMonYYYY>" in readme
    install_vbs = (PACKAGE / "Install.vbs").read_text(encoding="ascii")
    assert r"app\scripts\Install.ps1" in install_vbs
    assert "Run(command, 0, True)" in install_vbs
    uninstall_vbs = (PACKAGE / "Uninstall.vbs").read_text(encoding="ascii")
    assert "Run(command, 0, True)" in uninstall_vbs
    assert not (PACKAGE / "Install.bat").exists()
    assert not (PACKAGE / "Uninstall.bat").exists()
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
