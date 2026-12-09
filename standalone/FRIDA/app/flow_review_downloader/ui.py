"""Tkinter/ttk desktop user interface for FRIDA (Flow Review Item Download Assistant).

Purpose:
    One centered main window holds every FRIDA view:
    - Preview: sortable file table stacked above an embedded Downloads pane.
    - Settings: connection, exclusions, and a read-only diagnostics log.
    - Searching overlay: a scan or refresh tints the window with a translucent
      scrim where window alpha works, or a centered card alone where it does
      not. The card says "Searching..." and spins a FRIDA-brown wheel.
    When the saved project, reviewer, destination, and sign-in are already
    usable (or Demo mode is ready), FRIDA opens straight into Preview and
    starts the scan. Otherwise it opens the Settings view in the same window.
    A fresh install (or --first-run) opens the first-run wizard first.
    Settings can open that wizard again.
    Remaining pickers stay modal, transient, and centered on this window.
    FETCH plays the audio cue immediately and reports progress in the
    Downloads pane. Files already in the day's review folder start unchecked,
    and a manual re-check downloads over them.
    Refresh re-queries Flow. A review date still following "today" rolls
    forward after midnight, and the Flow client drops its cached session
    before the scan so a long-lived window matches a restart.
    The header holds a bold FRIDA title on the left and the view buttons on
    the right. The LIVE/DEMO badge is centered on the bottom status row,
    beside the preview summary. Preview's right side is Settings, FETCH!,
    and Open review folder in one shared-width stack, flush with the table.
    Settings' right side is Preview and Save & Preview.
    The OS title bar says FRIDA only. The in-window header is the one full
    title, with the packaged version at the end.
    Preview stacks Project, Reviewer, Get Date, and a Search box beside a square
    avatar. Column headers carry a left-side sort indicator. The Downloads
    pane title is bold DOWNLOADS, and its total bar lines up with the file bars.
    Settings has no banner.

Connections:
    - Launched by `main.py` via `run_app()`.
    - Uses `settings.py`, `autodesk_auth.py`, `flow_client.py`,
      `review_query.py`, `archive_service.py`, and `download_manager.py`.
    - Pure helpers (`center_rect_in_work_area`, `is_auto_preview_ready`,
      `sort_preview_rows`, `play_fetch_sound`) are covered by `tests/`.
    - Overnight Refresh (pinned date rollover, session reset, table rebuild)
      is covered by `tests/test_refresh_overnight.py`.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Optional
from urllib.parse import urlparse

from . import APP_NAME, __version__
from .archive_service import ArchiveLimits, eligible_payload_members, list_zip_members
from .autodesk_auth import (
    AutodeskAuthCancelled,
    AutodeskAuthError,
    AutodeskAuthResult,
    normalize_site_url,
    sign_in_with_autodesk_id,
)
from .download_manager import (
    DownloadManager,
    default_retrieve_selection,
    plan_destination_names,
)
from . import __version__
from .first_run import CategoryCheckGrid
from .flow_client import (
    FlowAuthError,
    FlowError,
    FlowReviewerRequiredError,
    FlowSessionExpiredError,
    LiveFlowClient,
    create_client,
)
from .models import (
    DownloadPlan,
    DownloadSummary,
    PreviewResult,
    ProjectInfo,
    ReviewerInfo,
    SourceFile,
    SourceKind,
    TransferStatus,
)
from .paths import format_review_date, resolve_review_destination
from .review_query import ReviewQueryService
from .settings import (
    COMMON_SEARCH_EXTENSIONS,
    FILE_TYPE_GROUPS,
    AppSettings,
    auth_browser_profile_dir,
    clear_session_token,
    default_app_data_dir,
    has_session_token,
    load_settings,
    logs_dir,
    normalize_allowed_extensions,
    normalize_enabled_categories,
    categories_follow_historical_default,
    save_settings,
    script_api_key_secret_name,
    settings_look_configured,
    session_token_secret_name,
    should_run_first_run,
    store_secret,
)

log = logging.getLogger(__name__)

# Stable Windows Application User Model ID so the taskbar groups FRIDA separately from pythonw.exe.
APP_USER_MODEL_ID = "Autodesk.FRIDA.1.0"

# Win32 SPI_GETWORKAREA: primary monitor rectangle excluding the taskbar.
SPI_GETWORKAREA = 0x0030

# OS title bar. The full product name lives once, in the in-window header.
WINDOW_TITLE = "FRIDA"

# In-window header. FRIDA is bold. The version sits at the end of the subtitle.
WINDOW_TITLE_MARK = "FRIDA"
WINDOW_TITLE_REST = f" - Flow Review Item Download Assistant {__version__}"

# Empty Preview search box. This word is a hint only and is never a filter query.
SEARCH_PLACEHOLDER = "Search"
SEARCH_PLACEHOLDER_FG = "#A89078"

# Downloads LabelFrame title. Bold and all caps.
DOWNLOADS_HEADING = "DOWNLOADS"

# Square Preview avatar. Custom files are copied into AppData under this name.
AVATAR_SIZE = 112
CUSTOM_AVATAR_FILENAME = "custom_avatar.png"

# Comfy palette from the approved Preview mockup.
BEIGE = "#E8D8C3"
COCOA = "#6B4F3A"
GOLD = "#C9A15B"
CREAM = "#F7F1E8"
# Active FETCH is a warm muted blue-teal, not the old bright azure.
FETCH_READY_BG = "#7A8F88"
FETCH_READY_FG = "#FFFFFF"
FETCH_READY_ACTIVE = "#627872"
FETCH_IDLE_BG = "#E8D8C3"
FETCH_IDLE_FG = "#6B4F3A"


# Rounded Preview control. Tk's themed buttons cannot draw a large corner radius.
class ComfyButton(tk.Frame):
    """Canvas button with a gold edge and a large corner radius."""

    _frida_button = True

    def __init__(
        self,
        master: tk.Misc,
        *,
        text: str = "",
        command=None,
        font=None,
        bg: str = CREAM,
        fg: str = COCOA,
        activebackground: str | None = None,
        activeforeground: str | None = None,
        disabledforeground: str | None = None,
        state=tk.NORMAL,
        padx: int = 14,
        pady: int = 8,
        **_ignored,
    ) -> None:
        parent_bg = BEIGE
        try:
            parent_bg = str(master.cget("background"))
        except tk.TclError:
            pass
        super().__init__(master, bg=parent_bg, bd=0, highlightthickness=0)
        self._command = command
        self._text = text
        self._font = font or ("Segoe UI", 10)
        self._bg = bg
        self._fg = fg
        self._active_bg = activebackground or "#F3E6D0"
        self._active_fg = activeforeground or fg
        self._disabled_fg = disabledforeground or "#A89078"
        self._state = tk.DISABLED if str(state) == str(tk.DISABLED) else tk.NORMAL
        self._padx = padx
        self._pady = pady
        self._hover = False
        self._canvas = tk.Canvas(self, bg=parent_bg, highlightthickness=0, bd=0, cursor="hand2")
        self._canvas.pack(fill=tk.BOTH, expand=True)
        self._measure()
        self._canvas.bind("<Configure>", lambda _event: self._redraw())
        self._canvas.bind("<Button-1>", self._on_click)
        self._canvas.bind("<Enter>", lambda _event: self._set_hover(True))
        self._canvas.bind("<Leave>", lambda _event: self._set_hover(False))
        self._redraw()

    # Size the canvas to the caption so the grid column can match the other actions.
    def _measure(self) -> None:
        font = tkfont.Font(font=self._font)
        width = font.measure(self._text or " ") + self._padx * 2 + 8
        height = font.metrics("linespace") + self._pady * 2
        self._canvas.configure(width=max(width, 72), height=max(height, 32))

    def _set_hover(self, hovering: bool) -> None:
        self._hover = hovering and str(self._state) != str(tk.DISABLED)
        self._redraw()

    def _on_click(self, _event=None) -> None:
        self.invoke()

    def invoke(self) -> None:
        if str(self._state) == str(tk.DISABLED) or self._command is None:
            return
        self._command()

    def cget(self, key):
        name = str(key).lstrip("-")
        if name == "text":
            return self._text
        if name == "state":
            return self._state
        if name in ("bg", "background"):
            return self._bg
        if name in ("fg", "foreground"):
            return self._fg
        if name == "font":
            return self._font
        if name == "activebackground":
            return self._active_bg
        return super().cget(key)

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, str):
            return self.cget(cnf)
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
        visual = False
        if "text" in kwargs:
            self._text = kwargs.pop("text")
            visual = True
        if "state" in kwargs:
            self._state = kwargs.pop("state")
            visual = True
        if "bg" in kwargs:
            self._bg = kwargs.pop("bg")
            visual = True
        if "background" in kwargs:
            self._bg = kwargs.pop("background")
            visual = True
        if "fg" in kwargs:
            self._fg = kwargs.pop("fg")
            visual = True
        if "foreground" in kwargs:
            self._fg = kwargs.pop("foreground")
            visual = True
        if "font" in kwargs:
            self._font = kwargs.pop("font")
            visual = True
        if "activebackground" in kwargs:
            self._active_bg = kwargs.pop("activebackground")
        if "activeforeground" in kwargs:
            self._active_fg = kwargs.pop("activeforeground")
        if "disabledforeground" in kwargs:
            self._disabled_fg = kwargs.pop("disabledforeground")
        for drop in ("relief", "bd", "padx", "pady", "cursor", "highlightthickness", "highlightbackground", "highlightcolor"):
            kwargs.pop(drop, None)
        if kwargs:
            super().configure(**kwargs)
        if visual:
            self._measure()
            self._redraw()
        return None

    config = configure

    def _redraw(self) -> None:
        canvas = self._canvas
        canvas.delete("all")
        width = max(canvas.winfo_width(), int(canvas.cget("width")))
        height = max(canvas.winfo_height(), int(canvas.cget("height")))
        if width < 4 or height < 4:
            return
        fill = self._bg
        ink = self._fg
        if str(self._state) == str(tk.DISABLED):
            ink = self._disabled_fg
        elif self._hover:
            fill = self._active_bg
            ink = self._active_fg
        radius = min(18, max(8, height // 2))
        _rounded_rect(canvas, 2, 2, width - 2, height - 2, radius, fill=fill, outline=GOLD, width=2)
        canvas.create_text(width / 2, height / 2, text=self._text, fill=ink, font=self._font)


# Smooth polygon used as a large rounded rectangle. Tk has no corner-radius option.
def _rounded_rect(canvas: tk.Canvas, x1: int, y1: int, x2: int, y2: int, radius: int, **kwargs):
    radius = min(radius, (x2 - x1) // 2, (y2 - y1) // 2)
    points = [
        x1 + radius, y1,
        x2 - radius, y1,
        x2, y1,
        x2, y1 + radius,
        x2, y2 - radius,
        x2, y2,
        x2 - radius, y2,
        x1 + radius, y2,
        x1, y2,
        x1, y2 - radius,
        x1, y1 + radius,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=24, **kwargs)


# Force the clam theme and paint Preview and Settings with the comfy palette.
def apply_frida_theme(root: tk.Misc) -> None:
    try:
        root.configure(bg=BEIGE)
    except tk.TclError:
        pass
    style = ttk.Style(root)
    try:
        if "clam" in style.theme_names():
            style.theme_use("clam")
    except tk.TclError:
        return
    style.configure(".", background=BEIGE, foreground=COCOA, troughcolor=CREAM, bordercolor=GOLD)
    style.configure("TFrame", background=BEIGE)
    style.configure("TLabel", background=BEIGE, foreground=COCOA)
    style.configure(
        "TButton",
        background=CREAM,
        foreground=COCOA,
        bordercolor=GOLD,
        lightcolor=GOLD,
        darkcolor=GOLD,
        padding=(12, 6),
        focusthickness=1,
        focuscolor=GOLD,
    )
    style.map(
        "TButton",
        background=[("pressed", "#E4D3B4"), ("active", "#F3E6D0"), ("disabled", "#DDD0C0")],
        foreground=[("disabled", "#A89078")],
        bordercolor=[("focus", GOLD), ("!focus", GOLD)],
    )
    style.configure("TEntry", fieldbackground=CREAM, foreground=COCOA, bordercolor=GOLD, lightcolor=GOLD, darkcolor=GOLD)
    style.configure("TCombobox", fieldbackground=CREAM, foreground=COCOA, bordercolor=GOLD, arrowcolor=COCOA)
    style.map("TCombobox", fieldbackground=[("readonly", CREAM)], foreground=[("readonly", COCOA)])
    style.configure("TCheckbutton", background=BEIGE, foreground=COCOA)
    style.map("TCheckbutton", background=[("active", BEIGE)], foreground=[("disabled", "#A89078")])
    style.configure("TRadiobutton", background=BEIGE, foreground=COCOA)
    style.configure("TLabelframe", background=BEIGE, bordercolor=GOLD, relief="solid")
    style.configure("TLabelframe.Label", background=BEIGE, foreground=COCOA)
    style.configure("Downloads.TLabelframe", background=BEIGE, bordercolor=GOLD)
    style.configure("Downloads.TLabelframe.Label", background=BEIGE, foreground=COCOA, font=("TkDefaultFont", 10, "bold"))
    style.configure("Treeview", background=CREAM, fieldbackground=CREAM, foreground=COCOA, bordercolor=GOLD, rowheight=26)
    style.configure("Treeview.Heading", background=BEIGE, foreground=COCOA, bordercolor=GOLD, relief="flat")
    style.map("Treeview", background=[("selected", "#E4D3B4")], foreground=[("selected", COCOA)])
    style.map("Treeview.Heading", background=[("active", "#F3E6D0")], foreground=[("active", COCOA)])
    style.configure("TPanedwindow", background=BEIGE)
    style.configure("TScrollbar", background=BEIGE, troughcolor="#EFE4D4", bordercolor=GOLD, arrowcolor=COCOA)
    style.configure("TProgressbar", background=FETCH_READY_BG, troughcolor=CREAM, bordercolor=GOLD, lightcolor=FETCH_READY_BG, darkcolor=FETCH_READY_BG)
    style.configure("SearchPlaceholder.TEntry", foreground=SEARCH_PLACEHOLDER_FG, fieldbackground=CREAM, bordercolor=GOLD)
    style.configure("SearchActive.TEntry", foreground=COCOA, fieldbackground=CREAM, bordercolor=GOLD)


# Paint the custom Preview tree style after its layout is installed.
def paint_preview_tree(style: ttk.Style, style_name: str) -> None:
    style.configure(style_name, background=CREAM, fieldbackground=CREAM, foreground=COCOA, bordercolor=GOLD, rowheight=26)
    style.configure(f"{style_name}.Heading", background=BEIGE, foreground=COCOA, bordercolor=GOLD, relief="flat")
    style.map(style_name, background=[("selected", "#E4D3B4")], foreground=[("selected", COCOA)])


# Locate the bundled multi-size Windows icon (`assets/FRIDA.ico`) relative to the package root.
def icon_path() -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / "FRIDA.ico"


# Locate the bundled 256x256 PNG icon (`assets/FRIDA.png`) for Tkinter `iconphoto` support.
def icon_png_path() -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / "FRIDA.png"


# Directory that holds settings.json and a copied custom avatar.
def _avatar_app_dir(app_data_dir: Optional[Path]) -> Path:
    return Path(app_data_dir) if app_data_dir else default_app_data_dir()


# Bundled FRIDA.png, or the user's copied avatar when that file is still present.
def resolve_avatar_path(settings: AppSettings, app_data_dir: Optional[Path] = None) -> Path:
    custom = (settings.custom_avatar_path or "").strip()
    if custom:
        path = Path(custom)
        if path.is_file() and path.resolve() != icon_png_path().resolve():
            return path
    return icon_png_path()


# True when settings point at a custom avatar file that is not the bundled asset.
def custom_avatar_active(settings: AppSettings) -> bool:
    custom = (settings.custom_avatar_path or "").strip()
    if not custom:
        return False
    path = Path(custom)
    return path.is_file() and path.resolve() != icon_png_path().resolve()


# Copy a chosen image to AppData as PNG. Never writes assets/FRIDA.png.
def save_custom_avatar(source: Path, app_data_dir: Optional[Path]) -> Path:
    dest_dir = _avatar_app_dir(app_data_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / CUSTOM_AVATAR_FILENAME
    if dest.resolve() == icon_png_path().resolve():
        raise ValueError("Refusing to overwrite the bundled FRIDA avatar")
    saved_with_pillow = False
    try:
        from PIL import Image

        with Image.open(source) as im:
            im.convert("RGBA").save(dest, format="PNG")
        saved_with_pillow = True
    except ImportError:
        saved_with_pillow = False
    if not saved_with_pillow:
        if source.suffix.lower() not in {".png", ".gif"}:
            raise RuntimeError("Pillow is required to import this image type")
        dest.write_bytes(source.read_bytes())
    return dest


# Scale an image to a square PhotoImage. Pillow crops cleanly; Tk subsamples if Pillow is missing.
def load_square_photo(path: Path, size: int = AVATAR_SIZE) -> tk.PhotoImage:
    try:
        from PIL import Image, ImageOps, ImageTk

        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
        with Image.open(path) as im:
            fitted = ImageOps.fit(im.convert("RGBA"), (size, size), resample)
            return ImageTk.PhotoImage(fitted)
    except Exception:
        log.debug("Pillow square avatar failed for %s; using Tk subsample", path, exc_info=True)
    photo = tk.PhotoImage(file=str(path))
    factor = max(1, int(round(max(photo.width(), photo.height()) / float(size))))
    if factor > 1:
        photo = photo.subsample(factor, factor)
    return photo


# Locate the bundled FETCH sound effect (`assets/FRIDA_FETCH.wav`) for non-blocking playback.
def fetch_sound_path() -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / "FRIDA_FETCH.wav"


# Play the bundled FETCH sound asynchronously without blocking downloads or raising on audio errors.
# References: fetch_sound_path(), AppController._download().
def play_fetch_sound(sound_path: Optional[Path] = None) -> bool:
    """Play the FRIDA FETCH audio cue asynchronously; swallow all audio errors gracefully."""
    path = sound_path or fetch_sound_path()
    if not path.is_file():
        log.debug("FETCH sound asset missing: %s", path)
        return False
    abs_path = str(path.resolve())
    try:
        if sys.platform.startswith("win"):
            import winsound

            winsound.PlaySound(abs_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            return True
        # Non-blocking best-effort fallback on macOS/Linux dev environments.
        if sys.platform == "darwin":
            player = shutil.which("afplay")
            if player:
                subprocess.Popen(
                    [player, abs_path],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
        else:
            for candidate in ("paplay", "aplay"):
                player = shutil.which(candidate)
                if player:
                    subprocess.Popen(
                        [player, abs_path],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return True
    except Exception as exc:
        log.debug("FETCH sound playback skipped (non-fatal): %s", exc)
    return False


# Register our explicit AppUserModelID on Windows before creating Tk windows so the taskbar shows FRIDA's icon.
# References: run_app(), create_shortcut.ps1, standalone/FRIDA/app/scripts/Install.ps1.
def configure_windows_app_identity() -> None:
    """So the taskbar uses FRIDA's identity/icon instead of pythonw.exe."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception as exc:
        log.warning("Could not set AppUserModelID: %s", exc)


# Apply both FRIDA.png (`iconphoto`) and multi-size FRIDA.ico (`iconbitmap`) to a Tk window.
# References: icon_path(), icon_png_path(), AppController, ProjectPicker, ReviewerPicker.
def apply_window_icon(window: tk.Misc) -> None:
    png = icon_png_path()
    if png.is_file():
        try:
            photo = tk.PhotoImage(file=str(png.resolve()))
            # Retain a reference on the window so Python GC does not release the Tk image.
            setattr(window, "_frida_icon_photo", photo)
            window.iconphoto(True, photo)
        except tk.TclError:
            log.debug("Could not apply PNG iconphoto from %s", png)

    ico = icon_path()
    if not ico.is_file():
        log.warning("Supplied icon missing: %s - continuing without substitution", ico)
        return
    abs_path = str(ico.resolve())
    try:
        window.iconbitmap(default=abs_path)
    except tk.TclError:
        try:
            window.iconbitmap(abs_path)
        except tk.TclError:
            log.warning("Could not apply window icon from %s", abs_path)


# Hide the small title-bar icon on Windows. ICON_BIG stays for the taskbar and Alt-Tab.
# References: apply_window_icon(), AppController, run_app().
def hide_titlebar_icon(window: tk.Misc) -> None:
    """No-op off Windows, including headless Linux. Does not clear the big icon."""
    if os.name != "nt":
        return
    try:
        import ctypes

        child = int(window.winfo_id())
    except (tk.TclError, ValueError, OSError):
        return
    try:
        user32 = ctypes.windll.user32
        parent = user32.GetParent(child)
        hwnd = parent or child
        GWL_EXSTYLE = -20
        WS_EX_DLGMODALFRAME = 0x00000001
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOZORDER = 0x0004
        SWP_FRAMECHANGED = 0x0020
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_SMALL2 = 2
        ptr = ctypes.c_ssize_t
        get_long = user32.GetWindowLongPtrW
        set_long = user32.SetWindowLongPtrW
        get_long.restype = ptr
        get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
        set_long.restype = ptr
        set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ptr]
        style = get_long(hwnd, GWL_EXSTYLE)
        set_long(hwnd, GWL_EXSTYLE, style | WS_EX_DLGMODALFRAME)
        user32.SetWindowPos(
            hwnd,
            0,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED,
        )
        # ICON_SMALL / ICON_SMALL2 = 0 removes the caption icon. ICON_BIG is left unchanged.
        user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, 0)
        user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL2, 0)
    except Exception as exc:
        log.debug("Title-bar icon hide skipped: %s", exc)


# Place a window of the given size in the center of a work-area rectangle.
# References: center_window(), tests covering startup placement.
def center_rect_in_work_area(
    win_w: int,
    win_h: int,
    work_x: int,
    work_y: int,
    work_w: int,
    work_h: int,
) -> tuple[int, int]:
    """Return the top-left that centers win inside the work area, clamped inside it."""
    x = work_x + max(0, (int(work_w) - int(win_w)) // 2)
    y = work_y + max(0, (int(work_h) - int(win_h)) // 2)
    return x, y


# Read the primary monitor work area via SPI_GETWORKAREA (excludes the taskbar). Returns None on failure.
# References: primary_work_area().
def windows_primary_work_area() -> Optional[tuple[int, int, int, int]]:
    if os.name != "nt":
        return None
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        rect = RECT()
        ok = ctypes.windll.user32.SystemParametersInfoW(
            SPI_GETWORKAREA, 0, ctypes.byref(rect), 0
        )
        if not ok:
            return None
        width = int(rect.right) - int(rect.left)
        height = int(rect.bottom) - int(rect.top)
        if width <= 0 or height <= 0:
            return None
        return int(rect.left), int(rect.top), width, height
    except Exception as exc:
        log.debug("SPI_GETWORKAREA unavailable: %s", exc)
        return None


# Primary display work area: Windows taskbar-aware rectangle, else the full Tk screen.
# References: center_window(), windows_primary_work_area().
def primary_work_area(widget: tk.Misc) -> tuple[int, int, int, int]:
    area = windows_primary_work_area()
    if area is not None:
        return area
    try:
        return 0, 0, int(widget.winfo_screenwidth()), int(widget.winfo_screenheight())
    except tk.TclError:
        return 0, 0, 1280, 800


# Move a Tk window to the center of the parent window, or of the primary work area when parent is None.
# References: AppController, ProjectPicker, ReviewerPicker, AutodeskSignInDialog.
def center_window(
    window: tk.Misc,
    parent: Optional[tk.Misc] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> None:
    try:
        window.update_idletasks()
        w = int(width or window.winfo_width() or window.winfo_reqwidth())
        h = int(height or window.winfo_height() or window.winfo_reqheight())
        if parent is not None:
            parent.update_idletasks()
            px, py = int(parent.winfo_rootx()), int(parent.winfo_rooty())
            pw, ph = int(parent.winfo_width()), int(parent.winfo_height())
            x, y = center_rect_in_work_area(w, h, px, py, pw, ph)
        else:
            ax, ay, aw, ah = primary_work_area(window)
            x, y = center_rect_in_work_area(w, h, ax, ay, aw, ah)
        window.geometry(f"{w}x{h}+{x}+{y}")
    except tk.TclError:
        log.debug("Could not center window", exc_info=True)


# True when this process is a real Python that can keep the windows open.
# The Windows Store stub cannot. References: setup_ready_for_file_search().
def python_runtime_usable() -> bool:
    exe = (getattr(sys, "executable", "") or "").strip()
    if not exe:
        return False
    path = Path(exe)
    try:
        if not path.is_file():
            return False
    except OSError:
        return False
    lowered = str(path).replace("/", "\\").lower()
    if "\\windowsapps\\" in lowered:
        return False
    return True


# First file search waits until setup is finished.
# Python must be usable, a project must be chosen, and the reviewer name must be set.
# A half-finished first run does not search. A settings file from before the wizard,
# with project, reviewer name, and destination already saved, still does.
# References: AppController._startup(), AppController._start_scan().
def setup_ready_for_file_search(settings: AppSettings) -> bool:
    if not python_runtime_usable():
        return False
    has_project = settings.project_id is not None or bool((settings.project_name or "").strip())
    has_reviewer_name = bool((settings.reviewer_name or "").strip())
    has_output = bool((settings.output_root or "").strip())
    if not (has_project and has_reviewer_name and has_output):
        return False
    if settings.first_run_complete:
        return True
    return settings_look_configured(settings)


# Decide whether saved settings are complete enough to skip the manual Start gate and open Preview.
# References: AppController._startup(), tests for auto-preview readiness.
def is_auto_preview_ready(settings: AppSettings, *, session_present: bool = False) -> bool:
    """True when destination, project, reviewer, and a usable sign-in (or Demo mode) are saved."""
    if not (settings.output_root or "").strip():
        return False
    if settings.project_id is None or settings.reviewer_id is None:
        return False
    if settings.demo_mode:
        return True
    if not (settings.site_url or "").strip():
        return False
    method = (settings.auth_method or "session").strip().lower()
    if method == "script":
        return bool((settings.script_name or "").strip())
    return bool(session_present)


# Copy a Treeview heading layout and pin Treeheading.image to the left.
# Windows vista puts the heading image on the right unless this side is set.
def _heading_layout_image_left(layout: list) -> list:
    def walk(items: list) -> list:
        rewritten = []
        for item in items:
            name, opts = item[0], dict(item[1])
            children = opts.get("children")
            if children:
                opts["children"] = walk(children)
            if "image" in str(name).lower():
                opts["side"] = "left"
            rewritten.append((name, opts))
        return rewritten

    return walk(layout)


# Install a Treeview style whose heading image sits on the far left.
# The cell and border elements stay so column rules and resize handles remain.
def install_left_sort_heading(style: ttk.Style) -> str:
    style_name = "Frida.Treeview"
    base = style.layout("Treeview.Heading")
    style.layout(style_name, style.layout("Treeview"))
    style.layout(f"{style_name}.Heading", _heading_layout_image_left(base))
    return style_name


# Crisp up / down / both triangles for the Preview column headers.
def make_sort_icons() -> dict[str, tk.PhotoImage]:
    from PIL import Image, ImageDraw, ImageTk

    def icon(kind: str) -> tk.PhotoImage:
        img = Image.new("RGBA", (11, 13), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        ink = (35, 35, 35, 255)
        mute = (110, 110, 110, 255)
        if kind == "asc":
            draw.polygon([(5, 1), (10, 11), (0, 11)], fill=ink)
        elif kind == "desc":
            draw.polygon([(0, 1), (10, 1), (5, 11)], fill=ink)
        else:
            draw.polygon([(5, 0), (9, 5), (1, 5)], fill=mute)
            draw.polygon([(1, 7), (9, 7), (5, 12)], fill=mute)
        return ImageTk.PhotoImage(img)

    return {"none": icon("none"), "asc": icon("asc"), "desc": icon("desc")}


# Read a pack/grid padx value as (left, right) pixels.
def _pad_pair(value) -> tuple[int, int]:
    if value is None or value == "":
        return (0, 0)
    if isinstance(value, (tuple, list)):
        parts = [int(float(part)) for part in value]
    else:
        parts = [int(float(part)) for part in str(value).split()]
    if not parts:
        return (0, 0)
    if len(parts) == 1:
        return (parts[0], parts[0])
    return (parts[0], parts[1])


# Format a byte count as a compact human-readable label (B / KB / MB / GB), or an em dash when unknown.
def _fmt_size(n: Optional[int]) -> str:
    if n is None:
        return "\u2014"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.2f} GB"


# Format a version age in fractional days as a whole-day label (`0d`, `4d`, etc.), or an em dash when unknown.
def _fmt_age_days(days: Optional[float]) -> str:
    if days is None:
        return "\u2014"
    whole = int(max(0.0, days))
    return f"{whole}d"


# Deterministically sort Preview rows by any column while keeping unknown Age/Size values at the bottom.
# References: AppController._apply_sort(), tests/test_live_flow_scan.py.
def sort_preview_rows(
    rows: list[SourceFile],
    col: str,
    *,
    ascending: bool = True,
    selected: Optional[dict[str, bool]] = None,
    now_utc: Optional[datetime] = None,
) -> list[SourceFile]:
    """Sort preview rows deterministically with unknown numeric values always last."""
    sel = selected or {}

    def tiebreak(f: SourceFile) -> tuple[str, str]:
        return (f.asset.code.casefold(), f.filename.casefold())

    if col == "age":
        known = [f for f in rows if f.version.age_days(now_utc) is not None]
        unknown = [f for f in rows if f.version.age_days(now_utc) is None]
        known.sort(
            key=lambda f: (
                f.version.age_days(now_utc) or 0.0,
                f.asset.code.casefold(),
                f.filename.casefold(),
            ),
            reverse=not ascending,
        )
        unknown.sort(key=tiebreak)
        return known + unknown

    if col == "size":
        known = [f for f in rows if f.size_bytes is not None]
        unknown = [f for f in rows if f.size_bytes is None]
        known.sort(
            key=lambda f: (
                f.size_bytes or 0,
                f.asset.code.casefold(),
                f.filename.casefold(),
            ),
            reverse=not ascending,
        )
        unknown.sort(key=tiebreak)
        return known + unknown

    key_map = {
        "asset": lambda f: (f.asset.code.casefold(), f.filename.casefold()),
        "category": lambda f: (f.asset.category.casefold(), f.asset.code.casefold(), f.filename.casefold()),
        "taskver": lambda f: (
            f"{f.version.task_name or ''}/{f.version.code}".casefold(),
            f.filename.casefold(),
        ),
        "filename": lambda f: (f.filename.casefold(), f.asset.code.casefold()),
        "source": lambda f: (
            (f.archive_filename or f.kind.value).casefold(),
            f.filename.casefold(),
        ),
        "retrieve": lambda f: (bool(sel.get(f.source_id, False)), f.asset.code.casefold()),
    }
    key_fn = key_map.get(col, key_map["asset"])
    return sorted(rows, key=key_fn, reverse=not ascending)


# True when `widget` is `ancestor` or is packed/placed somewhere inside it.
def _is_descendant(widget: tk.Misc, ancestor: tk.Misc) -> bool:
    current: Optional[tk.Misc] = widget
    while current is not None:
        if current is ancestor:
            return True
        parent_name = current.winfo_parent()
        if not parent_name:
            return False
        try:
            current = current.nametowidget(parent_name)
        except KeyError:
            return False
    return False


# Searching overlay colors. The arc is the flat fill of swatch "3" on
# internal/searching_overlay_ref.png (sampled #B17241, 1012 pixels).
# The track is 20% of that brown mixed into the card background #f7f4ee.
SEARCHING_HEADLINE = "Searching..."
SEARCHING_SPINNER_COLOR = "#B17241"
SEARCHING_SPINNER_TRACK = "#E9DACB"
SEARCHING_CARD_BG = "#f7f4ee"
SEARCHING_SCRIM_COLOR = "#1a1a1a"
SEARCHING_SCRIM_ALPHA = 0.42


# True when a window manager reports the same alpha we just requested.
# References: window_alpha_usable(), tests/test_v18_window.py.
def alpha_value_matches(requested: float, reported: object) -> bool:
    """Return True when `reported` is a float within 0.05 of `requested`."""
    try:
        value = float(reported)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return abs(value - float(requested)) < 0.05


# Probe -alpha. Xvfb accepts the attribute and then reports 1.0, which would paint an opaque cover.
# References: ThinkingOverlay.show(), alpha_value_matches().
def window_alpha_usable(master: tk.Misc) -> bool:
    """Return True only when a borderless window can actually be translucent."""
    probe = tk.Toplevel(master)
    probe.withdraw()
    try:
        probe.attributes("-alpha", SEARCHING_SCRIM_ALPHA)
        return alpha_value_matches(SEARCHING_SCRIM_ALPHA, probe.attributes("-alpha"))
    except (tk.TclError, TypeError, ValueError):
        return False
    finally:
        try:
            probe.destroy()
        except tk.TclError:
            pass


# Scan/refresh overlay. A translucent scrim tints the main window when -alpha works.
# Otherwise only the opaque card is shown, so the UI is never covered by a solid black frame.
# References: AppController._start_scan(), AppController._hide_thinking(), tests/test_v18_window.py.
class ThinkingOverlay:
    """Show Searching... over FRIDA while a scan runs. Cancel stays clickable."""

    # Remember the parent window and follow its move, hide, show, and close events.
    def __init__(
        self,
        parent: tk.Misc,
        on_cancel: Callable[[], None],
        *,
        translucent: Optional[bool] = None,
    ) -> None:
        self._root = parent
        self._on_cancel = on_cancel
        # None probes the window manager. Tests pass True or False to force a path.
        self._translucent_pref = translucent
        self.scrim: Optional[tk.Toplevel] = None
        self.card: Optional[tk.Toplevel] = None
        self.canvas: Optional[tk.Canvas] = None
        self.scrim_alpha_requested: Optional[float] = None
        self.uses_translucent_scrim = False
        self.status_var = tk.StringVar(master=parent, value=SEARCHING_HEADLINE)
        self.detail_var = tk.StringVar(master=parent, value="")
        self._angle = 0
        self._after_id: Optional[str] = None
        self._running = False
        self._suspended = False
        self._placing = False
        self._grabbed = False
        parent.bind("<Configure>", self._on_root_configure, add="+")
        parent.bind("<Unmap>", self._on_root_unmap, add="+")
        parent.bind("<Map>", self._on_root_map, add="+")
        parent.bind("<Destroy>", self._on_root_destroy, add="+")

    # True while the card is on screen. AppController uses this the way it used a Frame.
    def winfo_ismapped(self) -> bool:
        if self.card is None or self._suspended:
            return False
        try:
            return bool(self.card.winfo_ismapped())
        except tk.TclError:
            return False

    # Raise the scrim, then the card, so the card stays above the tint.
    def lift(self) -> None:
        for layer in (self.scrim, self.card):
            if layer is None:
                continue
            try:
                layer.lift()
            except tk.TclError:
                pass

    # True for the scrim, the card, and every widget inside them (keeps Cancel enabled).
    def owns(self, widget: tk.Misc) -> bool:
        for layer in (self.scrim, self.card):
            if layer is None:
                continue
            if widget is layer or _is_descendant(widget, layer):
                return True
        return False

    # Open the card (and the scrim, when alpha works), block clicks, and spin the wheel.
    def show(self, detail: str = "") -> None:
        self._stop_spin()
        self._destroy_layers()
        self._suspended = False
        self.status_var.set(SEARCHING_HEADLINE)
        self.detail_var.set(detail or "Starting")
        self.uses_translucent_scrim = self._wants_scrim()
        self._build_card()
        if self.uses_translucent_scrim:
            self._build_scrim()
        self._running = True
        self._place_windows()
        self._apply_click_block()
        self.lift()
        self._spin()

    # Update the live scan line under the Searching... headline.
    def set_status(self, detail: str) -> None:
        self.detail_var.set(detail)

    # Stop the wheel and destroy the scrim and card so nothing is left on screen.
    def hide(self) -> None:
        self._running = False
        self._suspended = False
        self._stop_spin()
        self._destroy_layers()

    # User pressed Cancel. The scan thread watches the shared cancel event.
    def _cancel(self) -> None:
        self.detail_var.set("Cancelling...")
        try:
            self._on_cancel()
        except Exception:
            log.exception("Searching overlay cancel failed")

    # Honor an explicit test override, otherwise ask the window manager.
    def _wants_scrim(self) -> bool:
        if self._translucent_pref is False:
            return False
        if self._translucent_pref is True:
            return True
        return window_alpha_usable(self._root)

    # Borderless opaque card: wheel, Searching..., live status, Cancel.
    def _build_card(self) -> None:
        card = tk.Toplevel(self._root)
        card.withdraw()
        card.overrideredirect(True)
        try:
            card.transient(self._root)
        except tk.TclError:
            pass
        card.configure(background=SEARCHING_CARD_BG)
        inner = tk.Frame(
            card,
            background=SEARCHING_CARD_BG,
            padx=28,
            pady=22,
            highlightthickness=1,
            highlightbackground="#d9d3c5",
        )
        inner.pack()
        self.canvas = tk.Canvas(
            inner,
            width=72,
            height=72,
            background=SEARCHING_CARD_BG,
            highlightthickness=0,
        )
        self.canvas.pack()
        tk.Label(
            inner,
            textvariable=self.status_var,
            background=SEARCHING_CARD_BG,
            foreground="#1a1a1a",
            font=("Segoe UI", 14, "bold"),
        ).pack(pady=(10, 2))
        tk.Label(
            inner,
            textvariable=self.detail_var,
            background=SEARCHING_CARD_BG,
            foreground="#555555",
            font=("Segoe UI", 10),
            wraplength=360,
            justify=tk.CENTER,
        ).pack()
        ttk.Button(inner, text="Cancel", command=self._cancel).pack(pady=(14, 0))
        self.card = card

    # Borderless tint sized to the main window's client area. Children would fade too, so the card is separate.
    def _build_scrim(self) -> None:
        scrim = tk.Toplevel(self._root)
        scrim.withdraw()
        scrim.overrideredirect(True)
        try:
            scrim.transient(self._root)
        except tk.TclError:
            pass
        scrim.configure(background=SEARCHING_SCRIM_COLOR)
        scrim.bind("<Button>", lambda _event: "break")
        self.scrim = scrim
        self._apply_scrim_alpha()

    # Request 0.42 alpha. If the window manager rejects it, drop the scrim instead of painting a solid cover.
    def _apply_scrim_alpha(self) -> None:
        if self.scrim is None:
            return
        try:
            self.scrim.attributes("-alpha", SEARCHING_SCRIM_ALPHA)
            self.scrim_alpha_requested = SEARCHING_SCRIM_ALPHA
        except tk.TclError:
            log.debug("Window alpha is unavailable; showing the Searching card only", exc_info=True)
            self._drop_scrim()

    # Remove a scrim that cannot be translucent and block clicks with a grab instead.
    def _drop_scrim(self) -> None:
        layer = self.scrim
        self.scrim = None
        self.scrim_alpha_requested = None
        self.uses_translucent_scrim = False
        if layer is not None:
            try:
                layer.destroy()
            except tk.TclError:
                pass

    # Client-area origin and size of the main window, in screen pixels.
    def _client_rect(self) -> tuple[int, int, int, int]:
        root = self._root
        try:
            root.update_idletasks()
        except tk.TclError:
            return (0, 0, 1, 1)
        return (
            int(root.winfo_rootx()),
            int(root.winfo_rooty()),
            max(int(root.winfo_width()), 1),
            max(int(root.winfo_height()), 1),
        )

    # Move the scrim over the client area and center the card. Safe to call from <Configure>.
    def _place_windows(self) -> None:
        if self._placing or not self._running or self._suspended:
            return
        self._placing = True
        try:
            x, y, width, height = self._client_rect()
            if self.scrim is not None:
                try:
                    self.scrim.geometry(f"{width}x{height}+{x}+{y}")
                    self.scrim.deiconify()
                    self._apply_scrim_alpha()
                except tk.TclError:
                    self._drop_scrim()
            card = self.card
            if card is None:
                return
            try:
                card.update_idletasks()
                card_w = max(int(card.winfo_reqwidth()), 1)
                card_h = max(int(card.winfo_reqheight()), 1)
                card_x = x + max(0, (width - card_w) // 2)
                card_y = y + max(0, (height - card_h) // 2)
                card.geometry(f"{card_w}x{card_h}+{card_x}+{card_y}")
                card.deiconify()
            except tk.TclError:
                return
        finally:
            self._placing = False

    # The scrim eats clicks when it is really translucent. Otherwise the card grabs the pointer.
    def _apply_click_block(self) -> None:
        self._release_grab()
        if self.scrim is not None or self.card is None:
            return
        try:
            self.card.grab_set()
            self._grabbed = True
        except tk.TclError:
            log.debug("Could not grab the Searching card", exc_info=True)

    # Drop a pointer grab if this overlay took one.
    def _release_grab(self) -> None:
        if not self._grabbed:
            return
        self._grabbed = False
        card = self.card
        if card is None:
            return
        try:
            card.grab_release()
        except tk.TclError:
            pass

    # Withdraw both layers without destroying them (main window minimized or unmapped).
    def _withdraw_layers(self) -> None:
        self._release_grab()
        for layer in (self.card, self.scrim):
            if layer is None:
                continue
            try:
                layer.withdraw()
            except tk.TclError:
                pass

    # Destroy the card and scrim. Hide, a failed alpha setup, and a second show all use this.
    def _destroy_layers(self) -> None:
        self._release_grab()
        for attr in ("card", "scrim"):
            layer = getattr(self, attr)
            setattr(self, attr, None)
            if layer is None:
                continue
            try:
                layer.destroy()
            except tk.TclError:
                pass
        self.canvas = None
        self.scrim_alpha_requested = None
        self.uses_translucent_scrim = False

    # Follow the main window while it moves or resizes.
    def _on_root_configure(self, event: tk.Event) -> None:
        if event.widget is not self._root or not self._running or self._suspended:
            return
        self._place_windows()
        self.lift()

    # Hide the overlay while the main window is unmapped, but remember that a scan is still running.
    def _on_root_unmap(self, event: tk.Event) -> None:
        if event.widget is not self._root or not self._running:
            return
        try:
            if self._root.winfo_viewable():
                return
        except tk.TclError:
            return
        self._suspended = True
        self._withdraw_layers()

    # Put the overlay back when the main window returns.
    def _on_root_map(self, event: tk.Event) -> None:
        if event.widget is not self._root or not self._running or not self._suspended:
            return
        self._suspended = False
        self._place_windows()
        self._apply_click_block()
        self.lift()

    # The main window is going away. Stop the timer and drop our references.
    def _on_root_destroy(self, event: tk.Event) -> None:
        if event.widget is not self._root:
            return
        self._running = False
        self._suspended = False
        self._stop_spin()
        self._release_grab()
        self.scrim = None
        self.card = None
        self.canvas = None

    # Cancel the pending spinner frame, if one is queued on the main window.
    def _stop_spin(self) -> None:
        if self._after_id is None:
            return
        try:
            self._root.after_cancel(self._after_id)
        except tk.TclError:
            pass
        self._after_id = None

    # Draw one frame of the FRIDA-brown arc and schedule the next frame.
    def _spin(self) -> None:
        if not self._running or self.canvas is None:
            self._after_id = None
            return
        self._angle = (self._angle + 24) % 360
        try:
            self.canvas.delete("spin")
            self.canvas.create_oval(
                10,
                10,
                62,
                62,
                outline=SEARCHING_SPINNER_TRACK,
                width=5,
                tags="spin",
            )
            self.canvas.create_arc(
                10,
                10,
                62,
                62,
                start=self._angle,
                extent=110,
                style=tk.ARC,
                outline=SEARCHING_SPINNER_COLOR,
                width=5,
                tags="spin",
            )
            self._after_id = self._root.after(50, self._spin)
        except tk.TclError:
            self._running = False
            self._after_id = None


# One file or archive row inside the embedded Downloads pane: title, bar, bytes, and inline error.
# References: EmbeddedDownloadsPanel, models.TransferStatus, _fmt_size().
class _TransferRowWidget:
    """Single clean row in the Downloads pane: Asset/filename + progress bar + status."""

    # Build the title, live status readout, horizontal Progressbar, subtitle, and collapsible red error label.
    def __init__(
        self,
        parent: tk.Widget,
        *,
        title: str,
        subtitle: str = "",
        total_bytes: Optional[int] = None,
        is_archive: bool = False,
    ) -> None:
        self.is_archive = is_archive
        # Parent ZIP filename for an extracted file. An archive row stores its own filename.
        self.archive_name = ""
        self.fraction: float = 0.0
        self.status: TransferStatus = TransferStatus.PENDING
        self._indeterminate = False

        self.frame = ttk.Frame(parent, padding=(8, 6, 8, 6))
        self.frame.pack(fill=tk.X, expand=True)

        top = ttk.Frame(self.frame)
        top.pack(fill=tk.X)
        top.columnconfigure(0, weight=1)

        ttk.Label(
            top,
            text=title,
            font=("", 9, "italic" if is_archive else "bold"),
            anchor=tk.W,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.status_var = tk.StringVar(value="Queued (archive)" if is_archive else "Queued")
        self.status_lbl = ttk.Label(
            top,
            textvariable=self.status_var,
            font=("", 8),
            foreground="#444444",
            anchor=tk.E,
        )
        self.status_lbl.grid(row=0, column=1, sticky="e")

        if subtitle:
            ttk.Label(
                self.frame,
                text=subtitle,
                font=("", 8),
                foreground="#555555",
                anchor=tk.W,
            ).pack(fill=tk.X, pady=(1, 2))

        self.pb = ttk.Progressbar(self.frame, mode="determinate", maximum=100)
        self.pb.pack(fill=tk.X, pady=(3, 0))

        self.error_var = tk.StringVar(value="")
        self.error_lbl = ttk.Label(
            self.frame,
            textvariable=self.error_var,
            font=("", 8),
            foreground="#b42318",
            wraplength=560,
            justify=tk.LEFT,
            anchor=tk.W,
        )
        self._error_packed = False

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=6)

        if total_bytes and total_bytes > 0:
            self._known_total: Optional[int] = total_bytes
        else:
            self._known_total = None
        self.bytes_done = 0
        self.bytes_total = self._known_total

    # Stop animated indeterminate mode before switching the row's Progressbar back to a percentage.
    def _stop_indeterminate(self) -> None:
        if self._indeterminate:
            try:
                self.pb.stop()
            except tk.TclError:
                pass
            self._indeterminate = False
            self.pb.configure(mode="determinate", maximum=100)

    # Update this row's progress bar, byte/percent status label, color, and inline error message.
    def update_progress(
        self, status: TransferStatus, done: int, total: Optional[int], msg: str
    ) -> None:
        self.status = status
        eff_total = total if (total is not None and total > 0) else self._known_total
        if eff_total and eff_total > 0:
            self._known_total = eff_total
            self.bytes_total = eff_total
        # Extraction reports 0 and must not rewind a transfer already in progress.
        # A finished row still counts its full known size, not the last partial chunk.
        incoming = max(0, int(done or 0))
        if status in (TransferStatus.COMPLETE, TransferStatus.ALREADY_PRESENT):
            self.bytes_done = max(self.bytes_done, incoming, int(self._known_total or 0))
        else:
            self.bytes_done = max(self.bytes_done, incoming)

        if status in (TransferStatus.COMPLETE, TransferStatus.ALREADY_PRESENT):
            self._stop_indeterminate()
            self.fraction = 1.0
            self.pb["value"] = 100
            shown = self.bytes_done if self.bytes_done > 0 else (self._known_total or 0)
            self.bytes_done = shown
            if self.bytes_total is None and shown > 0:
                self.bytes_total = shown
            size_txt = _fmt_size(shown if shown > 0 else None)
            if status == TransferStatus.ALREADY_PRESENT:
                label = "Already present" if size_txt == "\u2014" else f"Already present ({size_txt})"
            else:
                label = "Complete" if size_txt == "\u2014" else f"Complete ({size_txt})"
            self.status_var.set(label)
            self.status_lbl.configure(foreground="#146c43")
            if self._error_packed:
                self.error_lbl.pack_forget()
                self._error_packed = False
            return

        if status == TransferStatus.FAILED:
            self._stop_indeterminate()
            self.status_var.set("Failed")
            self.status_lbl.configure(foreground="#b42318")
            detail = (msg or "Download failed").strip()
            self.error_var.set(detail)
            if not self._error_packed:
                self.error_lbl.pack(fill=tk.X, pady=(3, 0))
                self._error_packed = True
            return

        if status == TransferStatus.CANCELLED:
            self._stop_indeterminate()
            self.status_var.set("Cancelled")
            self.status_lbl.configure(foreground="#8a6d3b")
            return

        # Active state (DOWNLOADING / EXTRACTING).
        self.status_lbl.configure(foreground="#1d4ed8")
        if eff_total and eff_total > 0 and done >= 0:
            self._stop_indeterminate()
            frac = max(0.0, min(1.0, done / eff_total))
            self.fraction = frac
            pct = int(round(frac * 100))
            self.pb["value"] = pct
            self.status_var.set(f"{status.value}  {_fmt_size(done)} / {_fmt_size(eff_total)} ({pct}%)")
        else:
            if not self._indeterminate:
                self.pb.configure(mode="indeterminate")
                try:
                    self.pb.start(14)
                except tk.TclError:
                    pass
                self._indeterminate = True
            verb = msg or status.value
            if done > 0:
                self.status_var.set(f"{verb}  ({_fmt_size(done)})")
            else:
                self.status_var.set(verb)

    # Drop this row's widgets so a later FETCH pass can build a fresh list.
    def destroy(self) -> None:
        self._stop_indeterminate()
        try:
            self.frame.destroy()
        except tk.TclError:
            pass


# Lower Preview pane: overall bar, per-file rows, Cancel, and Open review folder. Not a popup.
# References: AppController._download(), download_manager.DownloadManager, _TransferRowWidget.
class EmbeddedDownloadsPanel(ttk.Frame):
    """Downloads progress embedded in the Preview view."""

    # Build the summary header, scrollable row list, and the quiet ready state.
    def __init__(
        self,
        master: tk.Misc,
        *,
        on_file_event: Optional[Callable[[str, TransferStatus], None]] = None,
        on_open_state: Optional[Callable[[bool], None]] = None,
    ) -> None:
        super().__init__(master, padding=(8, 6, 8, 6))
        self._on_file_event = on_file_event
        self._on_open_state = on_open_state
        self._aligning_totals = False
        self.mgr: Optional[DownloadManager] = None
        self._summary: Optional[DownloadSummary] = None
        self._file_rows: list[_TransferRowWidget] = []
        self._archive_rows: list[_TransferRowWidget] = []
        self._rows_by_key: dict[str, _TransferRowWidget] = {}
        self._rows_by_source_id: dict[str, _TransferRowWidget] = {}
        self._done_flag = False
        self._running = False
        self._total_indeterminate = False

        # Totals row and bar. Pad them at runtime so both edges match the file bars.
        self._totals = ttk.Frame(self)
        self._totals.pack(fill=tk.X)
        top = ttk.Frame(self._totals)
        top.pack(fill=tk.X)
        top.columnconfigure(0, weight=1)
        self.current_var = tk.StringVar(value="Downloads")
        ttk.Label(top, textvariable=self.current_var, font=("", 10, "bold")).grid(row=0, column=0, sticky="w")
        self.total_progress_var = tk.StringVar(value="")
        self.total_progress_lbl = ttk.Label(
            top,
            textvariable=self.total_progress_var,
            font=("", 8),
            foreground="#444444",
            anchor=tk.E,
        )
        self.total_progress_lbl.grid(row=0, column=1, sticky="e")
        self.status_var = tk.StringVar(value="Ready. Check the files you want, then press FETCH.")
        ttk.Label(self._totals, textvariable=self.status_var, foreground="#444444").pack(anchor=tk.W, pady=(2, 6))
        self.pb = ttk.Progressbar(self._totals, mode="determinate", maximum=100)
        self.pb.pack(fill=tk.X)

        # Packed before the expanding file list so Stop and Pause stay on screen.
        self._btn_frame = ttk.Frame(self)
        self._btn_frame.pack(side=tk.BOTTOM, fill=tk.X, pady=(4, 0))
        self._cancel_btn = ttk.Button(self._btn_frame, text="Stop", command=self._on_cancel)
        self._pause_btn = ttk.Button(self._btn_frame, text="Pause", command=self._on_pause)

        border = ttk.Frame(self, relief=tk.SUNKEN, borderwidth=1)
        border.pack(fill=tk.BOTH, expand=True, pady=(6, 4))
        self._canvas = tk.Canvas(border, highlightthickness=0, borderwidth=0, height=140)
        self._scrollbar = ttk.Scrollbar(border, orient=tk.VERTICAL, command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._scrollbar.set)
        self._scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._scrollbar.bind("<Configure>", self._align_total_bar, add="+")
        self._inner = ttk.Frame(self._canvas)
        self._canvas_window = self._canvas.create_window((0, 0), window=self._inner, anchor="nw")
        self._inner.bind("<Configure>", self._on_inner_configure)
        self._canvas.bind("<Configure>", self._on_canvas_configure)
        self._canvas.bind("<MouseWheel>", self._on_mousewheel)
        self._canvas.bind("<Button-4>", self._on_mousewheel_linux)
        self._canvas.bind("<Button-5>", self._on_mousewheel_linux)
        self.show_ready()

    # Quiet state shown before the first FETCH and between passes once the pane is cleared.
    def show_ready(self) -> None:
        self._clear_rows()
        self._running = False
        self._done_flag = False
        self._summary = None
        self.mgr = None
        self.current_var.set("Downloads")
        self.status_var.set("Ready. Check the files you want, then press FETCH.")
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self._total_indeterminate = False
        self.pb.configure(mode="determinate", maximum=100)
        self.pb["value"] = 0
        self.total_progress_var.set("")
        self.total_progress_lbl.configure(foreground="#444444")
        self._cancel_btn.pack_forget()
        self._pause_btn.pack_forget()
        self._notify_open_state()

    # Replace the quiet state with one row per planned file (and parent archive) for a new FETCH pass.
    def begin(self, mgr: DownloadManager, plan: DownloadPlan) -> None:
        self._clear_rows()
        self.mgr = mgr
        self._summary = None
        self._done_flag = False
        self._running = True
        total_files = len(plan.items)
        self.current_var.set(f"Downloading {total_files} file(s)...")
        self.status_var.set(f"0 / {total_files} complete" if total_files else "Starting...")
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self._total_indeterminate = False
        self.pb.configure(mode="determinate", maximum=100)
        self.pb["value"] = 0
        self._notify_open_state()
        self._cancel_btn.configure(state=tk.NORMAL, text="Stop")
        self._cancel_btn.pack(side=tk.LEFT)
        self._pause_btn.configure(state=tk.NORMAL, text="Pause")
        self._pause_btn.pack(side=tk.LEFT, padx=(8, 0))

        for arch in plan.archives_needed.values():
            row = _TransferRowWidget(
                self._inner,
                title=f"Archive: {arch.filename}",
                subtitle=f"{arch.asset.code} - downloaded temporarily to extract selected files",
                total_bytes=arch.size_bytes,
                is_archive=True,
            )
            row.archive_name = arch.filename
            self._archive_rows.append(row)
            self._rows_by_key[arch.filename] = row

        for item in plan.items:
            src = item.source
            asset_label = src.asset.code or ""
            if asset_label and not item.destination_name.lower().startswith(asset_label.lower()):
                title = f"{asset_label} - {item.destination_name}"
            else:
                title = item.destination_name
            sub_parts = []
            if src.asset.category:
                sub_parts.append(src.asset.category)
            if src.archive_filename:
                sub_parts.append(f"from {src.archive_filename}")
            if src.size_bytes is not None:
                sub_parts.append(_fmt_size(src.size_bytes))
            row = _TransferRowWidget(
                self._inner,
                title=title,
                subtitle="  |  ".join(sub_parts),
                total_bytes=src.size_bytes,
                is_archive=False,
            )
            row.archive_name = src.archive_filename or ""
            self._file_rows.append(row)
            self._rows_by_source_id[src.source_id] = row
            self._rows_by_key[item.destination_name] = row
            if src.filename not in self._rows_by_key:
                self._rows_by_key[src.filename] = row
        self._refresh_total_readout()
        self._align_total_bar()

    # Destroy row widgets left by the previous FETCH pass.
    def _clear_rows(self) -> None:
        for row in list(self._rows_by_key.values()):
            row.destroy()
        self._file_rows = []
        self._archive_rows = []
        self._rows_by_key = {}
        self._rows_by_source_id = {}
        for child in list(self._inner.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass

    # Keep the canvas scrollregion in step with the inner row stack.
    def _on_inner_configure(self, _event=None) -> None:
        try:
            self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        except tk.TclError:
            pass

    # Stretch rows to the canvas width and wrap long error lines when the pane is resized.
    def _on_canvas_configure(self, event) -> None:
        try:
            self._canvas.itemconfigure(self._canvas_window, width=event.width)
            wrap = max(240, event.width - 40)
            for row in self._rows_by_key.values():
                row.error_lbl.configure(wraplength=wrap)
        except tk.TclError:
            pass
        self._align_total_bar()

    # Scroll the file list for Windows / macOS mouse wheels.
    def _on_mousewheel(self, event) -> None:
        try:
            if event.delta:
                self._canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass

    # Scroll the file list for Linux Button-4 / Button-5 wheel events.
    def _on_mousewheel_linux(self, event) -> None:
        try:
            direction = -1 if event.num == 4 else 1
            self._canvas.yview_scroll(direction, "units")
        except tk.TclError:
            pass

    # Ask the active DownloadManager to stop. Workers notice between chunks and drop partial files.
    def _on_cancel(self) -> None:
        if self.mgr is not None:
            self.mgr.request_cancel()
        self._cancel_btn.configure(state=tk.DISABLED)
        self._pause_btn.configure(state=tk.DISABLED)
        self.current_var.set("Stopping...")

    # Hold the transfer between chunks, or let it continue. Stop still works while paused.
    def _on_pause(self) -> None:
        if self.mgr is None or not self._running:
            return
        if self.mgr.paused():
            self.mgr.resume()
            self._pause_btn.configure(text="Pause")
            if self.current_var.get() == "Paused":
                total = len(self._file_rows)
                self.current_var.set(f"Downloading {total} file(s)..." if total else "Downloading...")
            return
        self.mgr.pause()
        self._pause_btn.configure(text="Resume")
        self.current_var.set("Paused")

    # Look up a row by destination or archive name, creating one if a callback arrives early.
    def _get_or_create_row(self, name: str) -> _TransferRowWidget:
        row = self._rows_by_key.get(name)
        if row is not None:
            return row
        row = _TransferRowWidget(self._inner, title=name)
        self._rows_by_key[name] = row
        self._file_rows.append(row)
        return row

    # Recompute the overall bar and the "X / Y complete" line from the file rows.
    def _update_overall_bar(self) -> None:
        if not self._file_rows or self._done_flag:
            return
        total = len(self._file_rows)
        done_count = sum(
            1
            for r in self._file_rows
            if r.status
            in (
                TransferStatus.COMPLETE,
                TransferStatus.ALREADY_PRESENT,
                TransferStatus.FAILED,
                TransferStatus.CANCELLED,
            )
        )
        self.status_var.set(f"{done_count} / {total} complete")
        self._refresh_total_readout()

    # Thread-safe progress callback. Marshals onto the Tk loop, then tells Preview a file landed.
    def on_progress(
        self, name: str, status: TransferStatus, done: int, total: Optional[int], msg: str
    ) -> None:
        def ui() -> None:
            if not self.winfo_exists():
                return
            row = self._get_or_create_row(name)
            row.update_progress(status, done, total, msg)
            self._update_overall_bar()
            if self._on_file_event and status in (
                TransferStatus.COMPLETE,
                TransferStatus.ALREADY_PRESENT,
            ):
                self._on_file_event(name, status)

        try:
            self.after(0, ui)
        except tk.TclError:
            pass

    # Reconcile every row with the DownloadSummary and swap Cancel for Open review folder.
    def finished(self, summary: DownloadSummary) -> None:
        if not self.winfo_exists():
            return
        self._done_flag = True
        self._running = False
        self._summary = summary
        for outcome in summary.outcomes:
            row = self._rows_by_source_id.get(outcome.source_id) or self._rows_by_key.get(outcome.filename)
            if row is not None:
                row.update_progress(
                    outcome.status,
                    outcome.bytes_written,
                    outcome.bytes_written if outcome.bytes_written > 0 else None,
                    outcome.message,
                )
            if self._on_file_event and outcome.status in (
                TransferStatus.COMPLETE,
                TransferStatus.ALREADY_PRESENT,
            ):
                self._on_file_event(outcome.filename, outcome.status)
        for row in self._rows_by_key.values():
            if row.is_archive and row.status not in (
                TransferStatus.COMPLETE,
                TransferStatus.FAILED,
                TransferStatus.CANCELLED,
            ):
                row.update_progress(TransferStatus.COMPLETE, 0, None, "Done")
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self._total_indeterminate = False
        self.pb.configure(mode="determinate", maximum=100)
        headline, detail = self._result_lines(summary)
        self.current_var.set(headline)
        self.status_var.set(detail)
        self._cancel_btn.pack_forget()
        self._pause_btn.pack_forget()
        self._refresh_total_readout()
        self._notify_open_state()
        self._align_total_bar()

    # Surface an unexpected worker crash inside the pane (the main window stays open).
    def failed(self, exc: Exception) -> None:
        if not self.winfo_exists():
            return
        self._done_flag = True
        self._running = False
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self._total_indeterminate = False
        self.current_var.set("Download failed")
        self.status_var.set(str(exc))
        self.total_progress_var.set("Download failed")
        self.total_progress_lbl.configure(foreground="#b42318")
        self._cancel_btn.pack_forget()
        self._pause_btn.pack_forget()
        self._notify_open_state()

    # Headline and status line for a finished pass, including a stop that kept completed files.
    def _result_lines(self, summary: DownloadSummary) -> tuple[str, str]:
        cancelled = sum(1 for outcome in summary.outcomes if outcome.status == TransferStatus.CANCELLED)
        if cancelled:
            if summary.success_count:
                return (
                    "Stopped",
                    f"Stopped. Saved {summary.success_count}. Incomplete files were not kept.",
                )
            return ("Stopped", "Stopped. No files were saved.")
        if summary.failed_count:
            return (
                "Finished with errors",
                f"Saved {summary.success_count}/{summary.selected_count}; failed {summary.failed_count}",
            )
        return (
            "Finished",
            f"Saved {summary.success_count}/{summary.selected_count}; failed {summary.failed_count}",
        )

    # Tell the Preview button whether a finished review folder can be opened.
    def _notify_open_state(self) -> None:
        enabled = self._summary is not None and bool(self._summary.destination_dir)
        if self._on_open_state is not None:
            self._on_open_state(enabled)

    # Network bytes for the total bar: each ZIP once, plus direct files.
    # Members of a counted archive are not added again.
    # `total` includes every known size in the batch, including queued archives
    # that have not started. `known` is true only when every counted row has one.
    def _file_byte_totals(self) -> tuple[int, int, bool]:
        done = 0
        total = 0
        known = True
        archive_names = {row.archive_name for row in self._archive_rows if row.archive_name}
        counted: list[_TransferRowWidget] = list(self._archive_rows)
        for row in self._file_rows:
            if row.archive_name and row.archive_name in archive_names:
                continue
            counted.append(row)
        if not counted:
            counted = list(self._file_rows)
        for row in counted:
            row_done = max(0, int(row.bytes_done or 0))
            row_total = int(row.bytes_total or 0)
            if row.status in (TransferStatus.COMPLETE, TransferStatus.ALREADY_PRESENT):
                shown = row_done if row_done > 0 else row_total
                done += shown
                if shown > 0:
                    total += shown if row_total <= 0 else max(row_total, shown)
                else:
                    known = False
                continue
            done += row_done
            if row_total > 0:
                total += row_total
            else:
                known = False
        return done, total, known

    # True when every selected file and every archive transfer has finished successfully.
    def _transfers_finished(self) -> bool:
        if not self._file_rows:
            return False
        success = (TransferStatus.COMPLETE, TransferStatus.ALREADY_PRESENT)
        if any(row.status not in success for row in self._file_rows):
            return False
        if any(row.status not in success for row in self._archive_rows):
            return False
        return True

    # Determinate percent, or None while bytes are moving and no size is known yet.
    def _paint_total_bar(self, percent: Optional[int]) -> None:
        try:
            if percent is None:
                if not self._total_indeterminate:
                    self.pb.stop()
                    self.pb.configure(mode="indeterminate")
                    self.pb.start(14)
                    self._total_indeterminate = True
                return
            if self._total_indeterminate:
                self.pb.stop()
                self._total_indeterminate = False
            self.pb.configure(mode="determinate", maximum=100)
            self.pb["value"] = percent
        except tk.TclError:
            pass

    # Paint the total bar from live transfer bytes, including each ZIP as it streams.
    # A known size joins the denominator immediately. Later archives do not hold the bar at 0.
    def _refresh_total_readout(self) -> None:
        rows = list(self._file_rows)
        if not rows and not self._archive_rows:
            self.total_progress_var.set("")
            self.total_progress_lbl.configure(foreground="#444444")
            return
        done, total, known = self._file_byte_totals()
        all_success = self._transfers_finished()
        if self._done_flag and not all_success:
            self._show_terminal_total(done, total, known)
            return
        if all_success:
            shown = done if done > 0 else total
            label = "Complete" if shown <= 0 else f"Complete ({_fmt_size(shown)})"
            self.total_progress_var.set(label)
            self.total_progress_lbl.configure(foreground="#146c43")
            self._paint_total_bar(100)
            return
        if total > 0:
            frac = max(0.0, min(1.0, done / total))
            # Stay under 100 until every file and archive has actually finished.
            # An unknown later size must not freeze a full bar either.
            if frac >= 1.0 and (not all_success or not known):
                frac = 0.99
            pct = int(round(frac * 100))
            if pct <= 0 and done > 0:
                pct = 1
            self.total_progress_var.set(f"Downloading  {_fmt_size(done)} / {_fmt_size(total)} ({pct}%)")
            self.total_progress_lbl.configure(foreground="#1d4ed8")
            self._paint_total_bar(pct)
            return
        if done > 0:
            self.total_progress_var.set(f"Downloading  ({_fmt_size(done)})")
            self.total_progress_lbl.configure(foreground="#1d4ed8")
            self._paint_total_bar(None)
            return
        self.total_progress_var.set("Downloading")
        self.total_progress_lbl.configure(foreground="#1d4ed8")
        self._paint_total_bar(0)

    # Finished, failed, or cancelled batches must not keep a blue "Downloading" total.
    def _show_terminal_total(self, done: int, total: int, known: bool) -> None:
        summary = self._summary
        failed = summary.failed_count if summary is not None else 0
        cancelled = 0
        if summary is not None:
            cancelled = sum(1 for outcome in summary.outcomes if outcome.status == TransferStatus.CANCELLED)
        if failed:
            title = "Finished with errors"
            color = "#b42318"
        elif cancelled:
            title = "Stopped"
            color = "#8a6d3b"
        elif summary is None:
            title = "Download failed"
            color = "#b42318"
        else:
            title = "Finished"
            color = "#8a6d3b"
        pct = 0
        if total > 0:
            frac = max(0.0, min(1.0, done / total))
            pct = int(round(frac * 100))
            if pct <= 0 and done > 0:
                pct = 1
            text = f"{title}  {_fmt_size(done)} / {_fmt_size(total)}"
        elif done > 0:
            text = f"{title}  ({_fmt_size(done)})"
        else:
            text = title
        self.total_progress_var.set(text)
        self.total_progress_lbl.configure(foreground=color)
        self._paint_total_bar(pct)

    # Inset the total header and bar so they share the file bars' left and right edges.
    def _align_total_bar(self, _event=None) -> None:
        if self._aligning_totals or not self.winfo_exists():
            return
        sample = None
        for row in self._file_rows:
            try:
                if row.pb.winfo_ismapped() and row.pb.winfo_width() > 1:
                    sample = row.pb
                    break
            except tk.TclError:
                return
        if sample is None:
            return
        self._aligning_totals = True
        try:
            self.update_idletasks()
            target_left = sample.winfo_rootx()
            target_right = target_left + sample.winfo_width()
            current_left = self._totals.winfo_rootx()
            current_right = current_left + self._totals.winfo_width()
            left_pad, right_pad = _pad_pair(self._totals.pack_info().get("padx", 0))
            new_left = max(0, left_pad + (target_left - current_left))
            new_right = max(0, right_pad + (current_right - target_right))
            if (new_left, new_right) != (left_pad, right_pad):
                self._totals.pack_configure(padx=(new_left, new_right))
        except tk.TclError:
            pass
        finally:
            self._aligning_totals = False

    # Open the dated Fetch_<DDMonYYYY> folder in the system file manager.
    def _open(self) -> None:
        if not self._summary:
            return
        path = self._summary.destination_dir
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            log.warning("Could not open review folder: %s", exc)


# Modal searchable picker for the active Flow project. Centered on the main window.
# References: AppController._on_project(), flow_client.FlowClient.list_projects().
class ProjectPicker(tk.Toplevel):
    # Build the filter box, project list, and Select / Clear / Cancel controls.
    def __init__(
        self,
        master,
        projects: list[ProjectInfo],
        current: Optional[ProjectInfo],
        demo_mode: bool = False,
    ) -> None:
        super().__init__(master)
        self.title("Select project" + (" (DEMO MODE)" if demo_mode else " (Live Flow)"))
        self.selected: Optional[ProjectInfo] = None
        self.cleared = False
        self._all = list(projects)
        self._visible: list[ProjectInfo] = []
        self._current = current
        apply_window_icon(self)
        self.transient(master)
        self.grab_set()

        header_text = (
            "Sample DEMO projects (turn off Demo mode in Settings for live Flow):"
            if demo_mode
            else "Projects accessible on your live Flow site:"
        )
        ttk.Label(self, text=header_text).pack(anchor=tk.W, padx=8, pady=4)
        filter_row = ttk.Frame(self)
        filter_row.pack(fill=tk.X, padx=8)
        ttk.Label(filter_row, text="Filter:").pack(side=tk.LEFT)
        self.filter_var = tk.StringVar()
        ent = ttk.Entry(filter_row, textvariable=self.filter_var)
        ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        ent.bind("<KeyRelease>", lambda _e: self._repopulate())

        self.listbox = tk.Listbox(self, height=14, exportselection=False)
        self.listbox.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        self.listbox.bind("<Double-Button-1>", lambda _e: self._ok())
        self.listbox.bind("<Return>", lambda _e: self._ok())

        btns = ttk.Frame(self)
        btns.pack(fill=tk.X, padx=8, pady=8)
        ttk.Button(btns, text="Clear saved project", command=self._clear).pack(side=tk.LEFT)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT)
        ttk.Button(btns, text="Select", command=self._ok).pack(side=tk.RIGHT, padx=4)
        self._repopulate()
        ent.focus_set()
        center_window(self, parent=master, width=480, height=420)

    # Filter the project list by substring match on name, id, or code.
    def _repopulate(self) -> None:
        q = self.filter_var.get().strip().lower()
        self.listbox.delete(0, tk.END)
        self._visible = []
        for p in self._all:
            label = f"{p.name}  [id {p.id}]"
            if q and q not in label.lower() and q not in (p.code or "").lower():
                continue
            self._visible.append(p)
            self.listbox.insert(tk.END, label)
            if self._current and p.id == self._current.id:
                self.listbox.selection_set(tk.END)
                self.listbox.see(tk.END)
        if self._visible and not self.listbox.curselection():
            self.listbox.selection_set(0)

    # Confirm the highlighted project and close the picker.
    def _ok(self) -> None:
        sel = self.listbox.curselection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Highlight a project, then click Select (or double-click).", parent=self)
            return
        self.selected = self._visible[sel[0]]
        self.destroy()

    # Clear the saved project so the user can choose again later.
    def _clear(self) -> None:
        self.cleared = True
        self.destroy()


# Modal searchable picker for the active Flow reviewer. Centered on the main window.
# References: AppController._on_reviewer(), flow_client.FlowClient.list_reviewers().
class ReviewerPicker(tk.Toplevel):
    # Build the filter box, active user list, and Select / Cancel controls.
    def __init__(
        self,
        master,
        reviewers: list[ReviewerInfo],
        current: Optional[ReviewerInfo],
        demo_mode: bool = False,
    ) -> None:
        super().__init__(master)
        self.title("Select reviewer" + (" (DEMO MODE)" if demo_mode else " (Live Flow)"))
        self.selected: Optional[ReviewerInfo] = None
        self._all = list(reviewers)
        self._visible: list[ReviewerInfo] = []
        self._current = current
        apply_window_icon(self)
        self.transient(master)
        self.grab_set()

        header_text = (
            "Sample DEMO users (turn off Demo mode in Settings for live Flow):"
            if demo_mode
            else "Active HumanUser reviewers on your live Flow site:"
        )
        ttk.Label(self, text=header_text).pack(anchor=tk.W, padx=8, pady=4)
        filter_row = ttk.Frame(self)
        filter_row.pack(fill=tk.X, padx=8)
        ttk.Label(filter_row, text="Filter:").pack(side=tk.LEFT)
        self.filter_var = tk.StringVar()
        ent = ttk.Entry(filter_row, textvariable=self.filter_var)
        ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        ent.bind("<KeyRelease>", lambda _e: self._repopulate())

        self.listbox = tk.Listbox(self, height=14, exportselection=False)
        self.listbox.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        self.listbox.bind("<Double-Button-1>", lambda _e: self._ok())
        self.listbox.bind("<Return>", lambda _e: self._ok())

        btns = ttk.Frame(self)
        btns.pack(fill=tk.X, padx=8, pady=8)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT)
        ttk.Button(btns, text="Select", command=self._ok).pack(side=tk.RIGHT, padx=4)
        self._repopulate()
        ent.focus_set()
        center_window(self, parent=master, width=480, height=420)

    # Filter the active HumanUser list by name, login, or email substring.
    def _repopulate(self) -> None:
        q = self.filter_var.get().strip().lower()
        self.listbox.delete(0, tk.END)
        self._visible = []
        for r in self._all:
            label = f"{r.name}  ({r.login or 'no login'})  [id {r.id}]"
            if q and q not in label.lower():
                continue
            self._visible.append(r)
            self.listbox.insert(tk.END, label)
            if self._current and r.id == self._current.id:
                self.listbox.selection_set(tk.END)
                self.listbox.see(tk.END)
        if self._visible and not self.listbox.curselection():
            self.listbox.selection_set(0)

    # Confirm the highlighted reviewer and close the picker.
    def _ok(self) -> None:
        sel = self.listbox.curselection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Highlight a reviewer, then click Select (or double-click).", parent=self)
            return
        self.selected = self._visible[sel[0]]
        self.destroy()


# Modal dialog driving interactive Autodesk ID browser sign-in on a background thread.
# References: autodesk_auth.sign_in_with_autodesk_id(), settings.store_secret().
class AutodeskSignInDialog(tk.Toplevel):
    """Modal dialog that summons Autodesk ID browser login and captures a Flow session."""

    # Set up status text, indeterminate progress bar, and the auth worker. Centered on the parent.
    def __init__(self, master, site_url: str, app_data_dir: Optional[Path] = None) -> None:
        super().__init__(master)
        self.title("Sign in with Autodesk ID")
        self.auth_result: Optional[AutodeskAuthResult] = None
        self.matched_reviewer: Optional[ReviewerInfo] = None
        self._cancel = threading.Event()
        self._approve_url: Optional[str] = None
        self._site_url = site_url
        self._app_data_dir = app_data_dir
        self._closed = False

        apply_window_icon(self)
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        body = ttk.Frame(self)
        body.pack(fill=tk.BOTH, expand=True, padx=14, pady=12)
        host = urlparse(site_url if "://" in site_url else "https://" + site_url).hostname or site_url
        ttk.Label(body, text=f"Flow site: {host}", font=("TkDefaultFont", 10, "bold")).pack(anchor=tk.W)
        self.status_var = tk.StringVar(value="Starting Autodesk ID sign-in...")
        ttk.Label(body, textvariable=self.status_var, wraplength=420).pack(anchor=tk.W, pady=(8, 8))
        self.pb = ttk.Progressbar(body, mode="indeterminate")
        self.pb.pack(fill=tk.X, pady=(0, 10))
        self.pb.start(12)

        btns = ttk.Frame(body)
        btns.pack(fill=tk.X, side=tk.BOTTOM)
        self.reopen_btn = ttk.Button(btns, text="Open Browser Again", command=self._reopen_browser, state=tk.DISABLED)
        self.reopen_btn.pack(side=tk.LEFT)
        ttk.Button(btns, text="Cancel", command=self._on_cancel).pack(side=tk.RIGHT)
        center_window(self, parent=master, width=460, height=210)
        threading.Thread(target=self._worker, daemon=True).start()

    # Schedule a UI callback onto the Tk main thread only while the dialog is still open.
    def _safe_after(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        try:
            self.after(0, fn)
        except tk.TclError:
            pass

    # Re-open the Autodesk ID sign-in URL if the user closed the first browser tab.
    def _reopen_browser(self) -> None:
        if self._approve_url:
            try:
                webbrowser.open(self._approve_url, new=2)
            except Exception as exc:
                messagebox.showerror(APP_NAME, f"Could not open browser:\n{exc}", parent=self)

    # Signal the background auth thread to cancel and close the dialog.
    def _on_cancel(self) -> None:
        self._cancel.set()
        self._closed = True
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self.destroy()

    # Background worker: run sign-in, verify the session, and persist the token in the OS keyring.
    def _worker(self) -> None:
        def on_status(msg: str) -> None:
            self._safe_after(lambda: self.status_var.set(msg))

        def on_url(url: str) -> None:
            def _enable() -> None:
                self._approve_url = url
                self.reopen_btn.configure(state=tk.NORMAL)

            self._safe_after(_enable)

        try:
            site = normalize_site_url(self._site_url)
            profile = auth_browser_profile_dir(self._app_data_dir)
            result = sign_in_with_autodesk_id(
                site,
                profile_dir=profile,
                cancel_event=self._cancel,
                on_status=on_status,
                on_approve_url=on_url,
            )
            on_status("Verifying Autodesk Flow session...")
            verify_settings = AppSettings(
                demo_mode=False,
                site_url=result.site_url,
                auth_method="session",
                user_login=result.user_login,
            )
            client = LiveFlowClient(verify_settings, secret_override=result.session_token)
            client._connect_transport()
            matched = client.resolve_authenticated_user(hint_user_id=result.user_id)
            if matched:
                result.user_id = matched.id
                result.user_name = matched.name
                if matched.login and not result.user_login:
                    result.user_login = matched.login
            store_secret(session_token_secret_name(result.site_url), result.session_token)
            self._safe_after(lambda: self._finish_ok(result, matched))
        except AutodeskAuthCancelled:
            self._safe_after(self._finish_cancelled)
        except Exception as exc:
            err_text = str(exc)
            self._safe_after(lambda: self._finish_error(err_text))

    # Store the verified result and close the dialog.
    def _finish_ok(self, result: AutodeskAuthResult, matched: Optional[ReviewerInfo]) -> None:
        if self._closed:
            return
        self.auth_result = result
        self.matched_reviewer = matched
        self._closed = True
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self.destroy()

    # Close quietly when the user cancels browser sign-in.
    def _finish_cancelled(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self.destroy()

    # Show a readable sign-in error and close the dialog.
    def _finish_error(self, err_text: str) -> None:
        if self._closed:
            return
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        messagebox.showerror("Autodesk ID Sign-In Failed", err_text, parent=self)
        self._closed = True
        self.destroy()


# Settings tab contents: demo/live mode, Flow URL, auth, destination, and queue fields.
# References: AppController._commit_settings(), settings.AppSettings.
# Inactive cocoa and active beige. The Windows vista theme ignores ttk tab colors, so these are painted on tk labels.
SETTINGS_TAB_IDLE_BG = COCOA
SETTINGS_TAB_ACTIVE_BG = BEIGE
SETTINGS_TAB_EDGE = GOLD
SETTINGS_TAB_PADX = 22
SETTINGS_TAB_PADY = 8
SETTINGS_TAB_WIDTH = 16


class SettingsNotebook(tk.Frame):
    """Settings / Exclusions / Diagnostics strip with a heavy border and a distinct active face.

    The public surface matches the ttk.Notebook calls the window tests already use:
    add, tabs, tab, select, and nametowidget.
    """

    # Paint the tab rail and leave the selected page to be packed underneath it.
    def __init__(self, master: tk.Misc) -> None:
        super().__init__(
            master,
            bg=SETTINGS_TAB_ACTIVE_BG,
            highlightthickness=2,
            highlightbackground=SETTINGS_TAB_EDGE,
            highlightcolor=SETTINGS_TAB_EDGE,
            bd=0,
        )
        self._order: list[tk.Widget] = []
        self._text: dict[str, str] = {}
        self._faces: dict[str, tk.Label] = {}
        self._current: Optional[tk.Widget] = None
        self._bar = tk.Frame(self, bg=BEIGE, bd=0, highlightthickness=0)
        self._bar.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(6, 4))

    # Add one page and show it when it is the first tab.
    def add(self, child: tk.Widget, text: str = "") -> None:
        key = str(child)
        self._order.append(child)
        self._text[key] = text
        face = tk.Label(
            self._bar,
            text=text,
            width=SETTINGS_TAB_WIDTH,
            anchor=tk.CENTER,
            bg=SETTINGS_TAB_IDLE_BG,
            fg=CREAM,
            font=("TkDefaultFont", 10, "bold"),
            padx=SETTINGS_TAB_PADX,
            pady=SETTINGS_TAB_PADY,
            bd=2,
            relief=tk.SOLID,
            highlightthickness=1,
            highlightbackground=SETTINGS_TAB_EDGE,
            cursor="hand2",
        )
        face.pack(side=tk.LEFT, padx=(0, 8), pady=2)
        face.bind("<Button-1>", lambda _event, page=child: self.select(page))
        self._faces[key] = face
        if self._current is None:
            self.select(child)

    # Widget paths, in the order the pages were added.
    def tabs(self) -> tuple[str, ...]:
        return tuple(str(page) for page in self._order)

    # Read one tab option. Tests ask for the label text.
    def tab(self, tab_id: tk.Widget | str, option: Optional[str] = None) -> str:
        if option != "text":
            raise tk.TclError(f"unsupported tab option {option!r}")
        return self._text[str(tab_id)]

    # The tk label that draws one tab, so tests can read its face color and border.
    def tab_face(self, tab_id: tk.Widget | str) -> tk.Label:
        return self._faces[str(tab_id)]

    # Show one page and paint its tab as the active face.
    def select(self, tab_id: Optional[tk.Widget | str] = None) -> str:
        if tab_id is None:
            return "" if self._current is None else str(self._current)
        page = tab_id if isinstance(tab_id, tk.Widget) else self.nametowidget(str(tab_id))
        for child in self._order:
            if child is page:
                child.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))
            else:
                child.pack_forget()
        self._current = page
        self._paint_faces()
        return str(page)

    # Active tab is beige with cocoa text. Inactive tabs are cocoa with cream text.
    def _paint_faces(self) -> None:
        for page in self._order:
            face = self._faces[str(page)]
            active = page is self._current
            face.configure(
                bg=SETTINGS_TAB_ACTIVE_BG if active else SETTINGS_TAB_IDLE_BG,
                fg=COCOA if active else CREAM,
                bd=3 if active else 2,
                highlightthickness=2 if active else 1,
                highlightbackground=GOLD,
            )


class SettingsForm(ttk.Frame):
    """In-window Settings section. Apply returns a validated AppSettings, or None."""

    # Build every settings control from the controller's current AppSettings.
    def __init__(self, master, controller: "AppController") -> None:
        super().__init__(master)
        self.controller = controller
        settings = controller.settings
        self._settings = replace(settings)
        self._settings.queue = replace(settings.queue)

        frm = ttk.Frame(self)
        frm.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)
        frm.columnconfigure(1, weight=1)

        self.demo_var = tk.BooleanVar(value=settings.demo_mode)
        ttk.Checkbutton(
            frm,
            text="Demo mode (sample data - no Flow account required)",
            variable=self.demo_var,
            command=self._sync_auth_ui,
        ).grid(row=0, column=0, columnspan=3, sticky=tk.W, pady=(0, 6))

        ttk.Label(frm, text="Flow site URL:").grid(row=1, column=0, sticky=tk.W, pady=2)
        self.site_var = tk.StringVar(value=settings.site_url)
        self.site_entry = ttk.Entry(frm, textvariable=self.site_var, width=48)
        self.site_entry.grid(row=1, column=1, columnspan=2, sticky=tk.EW, pady=2)
        self.site_var.trace_add("write", lambda *_: self._refresh_session_status())

        ident = ttk.Frame(frm)
        ident.grid(row=2, column=0, columnspan=3, sticky=tk.EW, pady=(2, 4))
        ttk.Button(ident, text="Project...", command=controller._on_project).pack(side=tk.LEFT)
        ttk.Label(ident, textvariable=controller.project_var).pack(side=tk.LEFT, padx=8)
        ttk.Button(ident, text="Reviewer...", command=controller._on_reviewer).pack(side=tk.LEFT, padx=(12, 0))
        ttk.Label(ident, textvariable=controller.reviewer_var).pack(side=tk.LEFT, padx=8)

        date_row = ttk.Frame(frm)
        date_row.grid(row=3, column=0, columnspan=3, sticky=tk.W, pady=2)
        ttk.Label(date_row, text="Review date (DDMonYYYY):").pack(side=tk.LEFT)
        settings_date = ttk.Entry(date_row, textvariable=controller.date_var, width=16)
        settings_date.pack(side=tk.LEFT, padx=6)
        # Same commit path as Preview, so a typed historical date stops following today.
        settings_date.bind("<FocusOut>", lambda _e: controller._on_date_committed())
        settings_date.bind("<Return>", lambda _e: controller._on_date_committed())
        ttk.Button(date_row, text="Today", command=controller._set_today).pack(side=tk.LEFT)

        auth_box = ttk.LabelFrame(frm, text="Authentication")
        auth_box.grid(row=4, column=0, columnspan=3, sticky=tk.EW, pady=(6, 6))
        auth_box.columnconfigure(1, weight=1)
        initial_auth = (settings.auth_method or "session").strip().lower()
        if initial_auth != "script":
            initial_auth = "session"
        self.auth_var = tk.StringVar(value=initial_auth)

        radio_row = ttk.Frame(auth_box)
        radio_row.grid(row=0, column=0, columnspan=3, sticky=tk.W, padx=8, pady=(6, 4))
        self.radio_autodesk = ttk.Radiobutton(
            radio_row,
            text="Autodesk ID (Recommended - browser sign-in)",
            variable=self.auth_var,
            value="session",
            command=self._sync_auth_ui,
        )
        self.radio_autodesk.pack(side=tk.LEFT, padx=(0, 14))
        self.radio_script = ttk.Radiobutton(
            radio_row,
            text="Script API Key (Admin)",
            variable=self.auth_var,
            value="script",
            command=self._sync_auth_ui,
        )
        self.radio_script.pack(side=tk.LEFT)

        self.autodesk_frame = ttk.Frame(auth_box)
        self.autodesk_frame.grid(row=1, column=0, columnspan=3, sticky=tk.EW, padx=8, pady=(2, 8))
        self.session_status_var = tk.StringVar(value="")
        self.session_status_label = ttk.Label(self.autodesk_frame, textvariable=self.session_status_var)
        self.session_status_label.pack(anchor=tk.W, pady=(0, 6))
        adsk_btns = ttk.Frame(self.autodesk_frame)
        adsk_btns.pack(fill=tk.X)
        self.signin_btn = ttk.Button(adsk_btns, text="Sign in with Autodesk ID...", command=self._on_sign_in)
        self.signin_btn.pack(side=tk.LEFT)
        self.signout_btn = ttk.Button(adsk_btns, text="Sign Out", command=self._on_sign_out)
        self.signout_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.script_frame = ttk.Frame(auth_box)
        self.script_frame.grid(row=1, column=0, columnspan=3, sticky=tk.EW, padx=8, pady=(2, 8))
        self.script_frame.columnconfigure(1, weight=1)
        ttk.Label(self.script_frame, text="Script name:").grid(row=0, column=0, sticky=tk.W, pady=2)
        self.script_name_var = tk.StringVar(value=settings.script_name)
        self.script_name_entry = ttk.Entry(self.script_frame, textvariable=self.script_name_var, width=30)
        self.script_name_entry.grid(row=0, column=1, sticky=tk.EW, padx=(6, 0), pady=2)
        ttk.Label(self.script_frame, text="Script API key:").grid(row=1, column=0, sticky=tk.W, pady=2)
        self.script_key_var = tk.StringVar(value="")
        self.script_key_entry = ttk.Entry(self.script_frame, textvariable=self.script_key_var, show="*", width=30)
        self.script_key_entry.grid(row=1, column=1, sticky=tk.EW, padx=(6, 0), pady=2)
        ttk.Label(self.script_frame, text="(stored in OS keyring, blank to keep)").grid(row=1, column=2, sticky=tk.W, padx=(6, 0))

        ttk.Label(frm, text="Output root:").grid(row=5, column=0, sticky=tk.W, pady=2)
        self.out_var = tk.StringVar(value=settings.output_root)
        ttk.Entry(frm, textvariable=self.out_var, width=40).grid(row=5, column=1, sticky=tk.EW, pady=2)
        ttk.Button(frm, text="Browse...", command=self._browse_out).grid(row=5, column=2, sticky=tk.W, padx=(6, 0))

        ttk.Label(frm, text="Timezone:").grid(row=6, column=0, sticky=tk.W, pady=2)
        self.tz_var = tk.StringVar(value=settings.timezone)
        ttk.Entry(frm, textvariable=self.tz_var, width=24).grid(row=6, column=1, sticky=tk.W, pady=2)

        self.skip_zip_var = tk.BooleanVar(value=settings.skip_unresolved_zips)
        ttk.Checkbutton(
            frm,
            text="Strict: skip unresolved ZIPs entirely (no inspection downloads)",
            variable=self.skip_zip_var,
        ).grid(row=7, column=0, columnspan=3, sticky=tk.W, pady=2)
        self.props_var = tk.BooleanVar(value=settings.treat_props_as_items)
        ttk.Checkbutton(
            frm,
            text="Treat Prop/Props as Items (only if verified for this project)",
            variable=self.props_var,
        ).grid(row=8, column=0, columnspan=3, sticky=tk.W, pady=2)

        ttk.Label(frm, text="Pending status codes (comma-separated):").grid(row=9, column=0, sticky=tk.W, pady=2)
        self.status_codes_var = tk.StringVar(value=",".join(settings.queue.pending_statuses))
        ttk.Entry(frm, textvariable=self.status_codes_var, width=40).grid(row=9, column=1, columnspan=2, sticky=tk.EW, pady=2)
        ttk.Label(frm, text="Reviewer field:").grid(row=10, column=0, sticky=tk.W, pady=2)
        self.rev_field_var = tk.StringVar(value=settings.queue.reviewer_field)
        ttk.Entry(frm, textvariable=self.rev_field_var, width=32).grid(row=10, column=1, sticky=tk.W, pady=2)
        ttk.Label(frm, text="Due date field:").grid(row=11, column=0, sticky=tk.W, pady=2)
        self.due_field_var = tk.StringVar(value=settings.queue.due_date_field)
        ttk.Entry(frm, textvariable=self.due_field_var, width=32).grid(row=11, column=1, sticky=tk.W, pady=2)

        avatar_row = ttk.Frame(frm)
        avatar_row.grid(row=12, column=0, columnspan=3, sticky=tk.W, pady=(8, 2))
        ttk.Label(avatar_row, text="Avatar:").pack(side=tk.LEFT)
        self.replace_avatar_btn = ttk.Button(avatar_row, text="Replace Avatar...", command=self._replace_avatar)
        self.replace_avatar_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.revert_avatar_btn = ttk.Button(avatar_row, text="Revert to Default", command=self._revert_avatar)
        self.revert_avatar_btn.pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(avatar_row, text="Setup wizard...", command=controller.open_first_run_wizard).pack(
            side=tk.LEFT, padx=(8, 0)
        )
        self.avatar_preview = ttk.Label(frm)
        self.avatar_preview.grid(row=13, column=0, columnspan=3, sticky=tk.W, pady=(6, 4))
        self._settings_avatar_photo: Optional[tk.PhotoImage] = None

        # Test Connection is created later, on the Diagnostics tab. Sync the rest of the form now.
        self.test_btn = None
        self._sync_auth_ui()
        self._sync_revert_button()

    # Copy the controller's saved settings back into the form (used each time Settings is opened).
    def load(self, settings: AppSettings) -> None:
        self._settings = replace(settings)
        self._settings.queue = replace(settings.queue)
        self.demo_var.set(settings.demo_mode)
        self.site_var.set(settings.site_url)
        method = (settings.auth_method or "session").strip().lower()
        self.auth_var.set("script" if method == "script" else "session")
        self.script_name_var.set(settings.script_name)
        self.script_key_var.set("")
        self.out_var.set(settings.output_root)
        self.tz_var.set(settings.timezone)
        self.skip_zip_var.set(settings.skip_unresolved_zips)
        self.props_var.set(settings.treat_props_as_items)
        self.status_codes_var.set(",".join(settings.queue.pending_statuses))
        self.rev_field_var.set(settings.queue.reviewer_field)
        self.due_field_var.set(settings.queue.due_date_field)
        self._sync_auth_ui()
        self._sync_revert_button()
        if hasattr(self.controller, "_ext_vars"):
            self.controller.apply_extension_choices(settings)
        if hasattr(self.controller, "_cat_vars"):
            self.controller.apply_category_choices(settings)
        self.controller.refresh_avatar()

    # Update the Autodesk ID status line and enable or disable the sign-in buttons.
    def _refresh_session_status(self) -> None:
        demo = bool(self.demo_var.get())
        site = self.site_var.get().strip()
        if demo:
            self.session_status_var.set("Uncheck Demo mode to enter your Flow URL and sign in with Autodesk ID.")
            self.session_status_label.configure(foreground="#555")
            self.signin_btn.configure(text="Sign in with Autodesk ID...", state=tk.DISABLED)
            self.signout_btn.configure(state=tk.DISABLED)
            return
        signed_in = has_session_token(site)
        if signed_in:
            who = self._settings.signed_in_user_name or self._settings.user_login
            if who:
                self.session_status_var.set(f"Signed in as {who} (session saved in OS credential storage)")
            else:
                self.session_status_var.set("Autodesk ID session saved in OS credential storage")
            self.session_status_label.configure(foreground="#060")
            self.signin_btn.configure(text="Re-authenticate with Autodesk ID...", state=tk.NORMAL)
            self.signout_btn.configure(state=tk.NORMAL)
        else:
            self.session_status_var.set("Not signed in yet")
            self.session_status_label.configure(foreground="#a60")
            self.signin_btn.configure(text="Sign in with Autodesk ID...", state=tk.NORMAL)
            self.signout_btn.configure(state=tk.DISABLED)

    # Show either the Autodesk ID panel or the Script API panel, and lock both while Demo mode is on.
    def _sync_auth_ui(self) -> None:
        demo = bool(self.demo_var.get())
        method = (self.auth_var.get() or "session").strip().lower()
        if method not in ("session", "script"):
            method = "session"
            self.auth_var.set(method)
        if method == "session":
            self.script_frame.grid_remove()
            self.autodesk_frame.grid()
        else:
            self.autodesk_frame.grid_remove()
            self.script_frame.grid()
        live_state = tk.DISABLED if demo else tk.NORMAL
        self.site_entry.configure(state=live_state)
        self.radio_autodesk.configure(state=live_state)
        self.radio_script.configure(state=live_state)
        self.script_name_entry.configure(state=live_state)
        self.script_key_entry.configure(state=live_state)
        # The Diagnostics tab owns this button and may not exist during form construction.
        if self.test_btn is not None:
            self.test_btn.configure(state=live_state)
        self._refresh_session_status()

    # Open the Autodesk ID dialog from the Settings view and remember the signed-in user on the form.
    def _on_sign_in(self) -> None:
        raw_site = self.site_var.get().strip()
        try:
            site = normalize_site_url(raw_site)
        except AutodeskAuthError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self.controller.root)
            self.site_entry.focus_set()
            return
        self.site_var.set(site)
        dlg = AutodeskSignInDialog(self.controller.root, site_url=site, app_data_dir=self.controller.app_data_dir)
        self.controller.root.wait_window(dlg)
        if not dlg.auth_result:
            self._refresh_session_status()
            return
        res = dlg.auth_result
        matched = dlg.matched_reviewer
        self._settings.site_url = res.site_url
        self._settings.auth_method = "session"
        if matched:
            self._settings.signed_in_user_name = matched.name or res.user_login
            self._settings.user_login = matched.login or res.user_login
            if not self._settings.reviewer_id or self._settings.reviewer_id in (42, 43, 44):
                self._settings.reviewer_id = matched.id
                self._settings.reviewer_name = matched.name
        else:
            self._settings.user_login = res.user_login
            self._settings.signed_in_user_name = res.user_login
        self._refresh_session_status()
        who = self._settings.signed_in_user_name or self._settings.user_login
        messagebox.showinfo(
            "Autodesk ID Sign-In",
            f"Authenticated to {res.site_url}" + (f" as {who}" if who else "") + ".\n\nClick Save & Preview to use live Flow.",
            parent=self.controller.root,
        )

    # Remove the stored session token and the isolated browser profile so another account can sign in.
    def _on_sign_out(self) -> None:
        site = self.site_var.get().strip()
        if site:
            clear_session_token(site)
        if self._settings.site_url and self._settings.site_url != site:
            clear_session_token(self._settings.site_url)
        self._settings.signed_in_user_name = ""
        self._settings.user_login = ""
        try:
            prof = auth_browser_profile_dir(self.controller.app_data_dir)
            if prof.exists():
                shutil.rmtree(prof, ignore_errors=True)
        except Exception:
            pass
        self._refresh_session_status()

    # Assemble a candidate AppSettings (plus an unsaved script key, if typed) from the form.
    def _build_candidate_settings(self) -> tuple[AppSettings, str]:
        s = replace(self._settings)
        s.queue = replace(self._settings.queue)
        s.demo_mode = bool(self.demo_var.get())
        site = self.site_var.get().strip()
        if site:
            try:
                site = normalize_site_url(site)
            except AutodeskAuthError:
                site = site.rstrip("/")
        s.site_url = site
        method = (self.auth_var.get() or "session").strip().lower()
        if s.demo_mode:
            s.auth_method = "mock"
        else:
            s.auth_method = "script" if method == "script" else "session"
        if s.auth_method == "script":
            s.script_name = self.script_name_var.get().strip()
        s.output_root = self.out_var.get().strip()
        s.timezone = self.tz_var.get().strip() or "local"
        s.skip_unresolved_zips = bool(self.skip_zip_var.get())
        s.treat_props_as_items = bool(self.props_var.get())
        s.enabled_categories = self.controller.collect_enabled_categories()
        s.categories_configured = bool(s.enabled_categories) or self.controller.settings.categories_configured
        s.queue.pending_statuses = [p.strip() for p in self.status_codes_var.get().split(",") if p.strip()]
        s.queue.reviewer_field = self.rev_field_var.get().strip()
        s.queue.due_date_field = self.due_field_var.get().strip()
        s.allowed_extensions = self.controller.collect_allowed_extensions()
        # Older builds stored include_overdue. FRIDA always queries every pending review.
        s.include_overdue = True
        secret = self.script_key_var.get().strip() if s.auth_method == "script" else ""
        return s, secret

    # Validate the form and return settings to save. None means the user still needs to fix a field.
    def apply(self) -> Optional[AppSettings]:
        s, secret = self._build_candidate_settings()
        parent = self.controller.root
        if not s.output_root:
            messagebox.showwarning(APP_NAME, "Output root is required.", parent=parent)
            return None
        if self.controller.settings.categories_configured and not s.enabled_categories:
            messagebox.showwarning(
                APP_NAME,
                "Choose at least one project category on the Exclusions tab.",
                parent=parent,
            )
            return None
        if not s.demo_mode:
            if not s.site_url:
                messagebox.showwarning(
                    APP_NAME,
                    "Flow site URL is required in Live mode.\nExample: https://yourstudio.shotgrid.autodesk.com",
                    parent=parent,
                )
                return None
            if s.auth_method == "script" and not s.script_name:
                messagebox.showwarning(
                    APP_NAME,
                    "Script name is required for Script API Key auth (or switch to Autodesk ID).",
                    parent=parent,
                )
                return None
        if secret and s.site_url and s.auth_method == "script" and s.script_name:
            store_secret(script_api_key_secret_name(s.site_url, s.script_name), secret)
        return s

    # Enable Revert only while a custom avatar file is the one Preview shows.
    def _sync_revert_button(self) -> None:
        state = tk.NORMAL if custom_avatar_active(self._settings) else tk.DISABLED
        self.revert_avatar_btn.configure(state=state)

    # Copy a picked image into AppData and show it on Preview immediately.
    def _replace_avatar(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Choose an avatar image",
            parent=self.controller.root,
            filetypes=[
                ("Images", "*.png *.jpg *.jpeg *.bmp *.gif *.webp"),
                ("All files", "*.*"),
            ],
        )
        if not chosen:
            return
        try:
            dest = save_custom_avatar(Path(chosen), self.controller.app_data_dir)
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not use that image:\n{exc}", parent=self.controller.root)
            return
        self._settings.custom_avatar_path = str(dest)
        self.controller.settings.custom_avatar_path = str(dest)
        save_settings(self.controller.settings, self.controller.app_data_dir)
        self._sync_revert_button()
        self.controller.refresh_avatar()

    # Drop the copied avatar and show the bundled FRIDA dog again.
    def _revert_avatar(self) -> None:
        custom = (self._settings.custom_avatar_path or "").strip()
        if custom:
            path = Path(custom)
            bundled = icon_png_path().resolve()
            if path.is_file() and path.resolve() != bundled:
                try:
                    path.unlink()
                except OSError as exc:
                    log.warning("Could not delete custom avatar %s: %s", path, exc)
        self._settings.custom_avatar_path = ""
        self.controller.settings.custom_avatar_path = ""
        save_settings(self.controller.settings, self.controller.app_data_dir)
        self._sync_revert_button()
        self.controller.refresh_avatar()

    # Test live Flow authentication from the Diagnostics tab. Demo mode explains itself and stops.
    def _test_connection(self) -> None:
        candidate, secret = self._build_candidate_settings()
        parent = self.controller.root
        if candidate.demo_mode:
            messagebox.showinfo(APP_NAME, "Demo mode is checked. Uncheck it to test a live Flow connection.", parent=parent)
            return
        try:
            parent.configure(cursor="watch")
            parent.update_idletasks()
            client = LiveFlowClient(candidate, secret_override=secret or None)
            ok, msg, auto_rev = client.test_connection()
        finally:
            parent.configure(cursor="")
        if ok:
            if auto_rev and not self._settings.reviewer_id:
                self._settings.reviewer_id = auto_rev.id
                self._settings.reviewer_name = auto_rev.name
                self._settings.signed_in_user_name = auto_rev.name
                self._refresh_session_status()
            messagebox.showinfo("Flow Connection Test", msg, parent=parent)
        else:
            messagebox.showerror("Flow Connection Test", msg, parent=parent)

    # Browse for the parent folder that will hold Fetch_<DDMonYYYY> directories.
    def _browse_out(self) -> None:
        path = filedialog.askdirectory(title="Review output root", parent=self.controller.root)
        if path:
            self.out_var.set(path)


# Main window: header, Preview, Settings, Thinking overlay, and the embedded Downloads pane.
# References: settings.load_settings(), flow_client.create_client(), review_query.ReviewQueryService.
class AppController:
    # Load settings, build the single window, center it, and schedule the startup scan or Settings view.
    def __init__(
        self,
        root: tk.Tk,
        app_data_dir: Optional[Path] = None,
        *,
        defer_file_search: bool = False,
    ) -> None:
        self.root = root
        self.app_data_dir = app_data_dir
        self.settings = load_settings(app_data_dir)
        self.client = create_client(self.settings)
        self.reviewer: Optional[ReviewerInfo] = None
        self.project: Optional[ProjectInfo] = None
        self.preview: Optional[PreviewResult] = None
        self._scan_cancel = threading.Event()
        self._download_mgr: Optional[DownloadManager] = None
        self._inspected_archives: dict[str, Path] = {}
        self._busy_download = False
        self._scanning = False
        # Install and a new first run set this until the wizard finishes.
        # While it is set, FRIDA does not search for files.
        self._defer_file_search = bool(defer_file_search)
        # Calendar day the review-date field is following. None means the user
        # picked a specific day and Refresh must not jump forward at midnight.
        self._pinned_today: Optional[date] = date.today()
        self.current_view = ""
        self._rows: list[SourceFile] = []
        self.selected: dict[str, bool] = {}
        self._planned_names: dict[str, str] = {}
        self._sort_col = "age"
        self._sort_asc = False
        self._headings: dict[str, str] = {}

        self.root.title(WINDOW_TITLE)
        self.root.minsize(960, 640)
        apply_frida_theme(self.root)
        apply_window_icon(self.root)
        hide_titlebar_icon(self.root)
        self.root.after_idle(lambda: hide_titlebar_icon(self.root))
        self._build_main()
        center_window(self.root, width=1200, height=800)

        session_ok = self._session_is_present(self.settings)
        search_ready = (
            not self._defer_file_search and setup_ready_for_file_search(self.settings)
        )
        if search_ready and is_auto_preview_ready(self.settings, session_present=session_ok):
            self._show_view("preview")
            self._show_thinking("Starting FRIDA")
        else:
            self._show_view("settings")
        self._startup_after = self.root.after(100, self._startup)

    # Construct the header, both views, the Thinking overlay, and the status line.
    def _build_main(self) -> None:
        self.project_var = tk.StringVar(value="(no project)")
        self.reviewer_var = tk.StringVar(value="(no reviewer)")
        self.date_var = tk.StringVar(
            value=format_review_date(self._pinned_today or date.today())
        )
        self.dest_var = tk.StringVar(value=self.settings.output_root or "(choose destination root)")
        self.status_var = tk.StringVar(value="Ready")
        self.demo_var = tk.StringVar(value="")
        self.summary_var = tk.StringVar(value="")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._rebuild_tree())
        self._search_placeholder = True
        self._open_folder_ready = False
        self._align_job = None
        self._aligning = False
        self._inspect_buttons: list[ttk.Button] = []

        # Bold FRIDA title on the left. Nav buttons stay on the right.
        # The LIVE/DEMO line lives on the bottom status row.
        self.header = ttk.Frame(self.root)
        self.header.pack(fill=tk.X, padx=8, pady=(8, 2))
        self.header.columnconfigure(0, weight=1)
        self.header.columnconfigure(1, weight=0)
        self.title_row = ttk.Frame(self.header)
        self.title_row.grid(row=0, column=0, sticky="w")
        self.title_frida = ttk.Label(self.title_row, text=WINDOW_TITLE_MARK, font=("", 13, "bold"))
        self.title_frida.pack(side=tk.LEFT, anchor="s")
        self.title_subtitle = ttk.Label(self.title_row, text=WINDOW_TITLE_REST, font=("", 13))
        self.title_subtitle.pack(side=tk.LEFT, anchor="s")
        self.header_nav = ttk.Frame(self.header)
        self.header_nav.grid(row=0, column=1, sticky="e")
        self.settings_slot = ttk.Frame(self.header_nav)
        self.settings_slot.columnconfigure(0, weight=1)
        self.nav_settings = ComfyButton(
            self.settings_slot,
            text="Settings",
            command=lambda: self._show_view("settings"),
            bg=GOLD,
            fg=COCOA,
            activebackground="#D4B36A",
            font=("Segoe UI", 10, "bold"),
        )
        self.nav_settings.grid(row=0, column=0, sticky="ew")
        self.nav_preview = ComfyButton(
            self.header_nav, text="Preview", command=lambda: self._show_view("preview"), font=("Segoe UI", 10, "bold")
        )
        self.nav_save = ComfyButton(
            self.header_nav, text="Save & Preview", command=self._on_save_settings, font=("Segoe UI", 10, "bold")
        )
        self._sign_in_wanted = False
        self.sign_in_btn = ttk.Button(
            self.header_nav, text="Sign in with Autodesk ID...", command=self._sign_in_autodesk
        )

        # One bottom row. The summary stays left. Equal side columns keep the
        # LIVE/DEMO badge on the horizontal center of that same row.
        self.status_bar = ttk.Frame(self.root)
        self.status_bar.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=4)
        self.status_bar.columnconfigure(0, weight=1, uniform="status-side")
        self.status_bar.columnconfigure(1, weight=0)
        self.status_bar.columnconfigure(2, weight=1, uniform="status-side")
        self.status_label = ttk.Label(self.status_bar, textvariable=self.status_var, anchor="w")
        self.status_label.grid(row=0, column=0, sticky="w")
        self.mode_label = ttk.Label(self.status_bar, textvariable=self.demo_var, foreground="#a60", anchor="center")
        self.mode_label.grid(row=0, column=1)
        ttk.Frame(self.status_bar).grid(row=0, column=2, sticky="e")

        self.view_host = ttk.Frame(self.root)
        self.view_host.pack(fill=tk.BOTH, expand=True)

        self.preview_view = ttk.Frame(self.view_host)
        self.settings_view = ttk.Frame(self.view_host)
        self._build_preview_view()
        self._build_settings_view()

        self.thinking = ThinkingOverlay(self.root, on_cancel=self._scan_cancel.set)
        self._refresh_mode_badge()
        self._refresh_dest_preview()

    # Preview view: avatar, stacked controls, FETCH!, sortable table, and Downloads.
    def _build_preview_view(self) -> None:
        banner = ttk.Frame(self.preview_view)
        self.preview_banner = banner
        banner.pack(fill=tk.X, padx=8, pady=4)
        self.avatar_label = ttk.Label(banner)
        self.avatar_label.pack(side=tk.LEFT, anchor=tk.N, padx=(0, 10))
        self.action_stack = ttk.Frame(banner)
        self.action_stack.pack(side=tk.RIGHT, anchor=tk.N, padx=(12, 0))
        self.action_stack.columnconfigure(0, weight=1)
        self.fetch_btn = ComfyButton(
            self.action_stack,
            text="FETCH!",
            command=self._download,
            font=("Segoe UI", 16, "bold"),
            bg=FETCH_IDLE_BG,
            fg=FETCH_IDLE_FG,
            activebackground=FETCH_READY_ACTIVE,
            activeforeground=FETCH_READY_FG,
            disabledforeground=FETCH_IDLE_FG,
            padx=22,
            pady=16,
            state=tk.DISABLED,
        )
        self.fetch_btn.grid(row=0, column=0, sticky="ew")
        # Shown only while FETCH is running. Stopping does not close FRIDA.
        self.stop_btn = ComfyButton(
            self.action_stack,
            text="Stop",
            command=self._stop_download,
            font=("Segoe UI", 12, "bold"),
            bg=COCOA,
            fg=CREAM,
            activebackground="#5A4030",
            activeforeground=CREAM,
            disabledforeground=BEIGE,
            padx=22,
            pady=8,
        )
        self.open_folder_btn = ComfyButton(
            self.action_stack,
            text="Open review folder",
            command=self._open_review_folder,
            state=tk.DISABLED,
            font=("Segoe UI", 10),
        )
        self.open_folder_btn.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        self._sync_stop_btn()

        # Four rows. Column 0 is one width so Project, Reviewer, and Get Date line up.
        stack = ttk.Frame(banner)
        stack.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.project_btn = ComfyButton(stack, text="Project...", command=self._on_project, font=("Segoe UI", 10))
        self.project_btn.grid(row=0, column=0, sticky="ew", pady=1)
        ttk.Label(stack, textvariable=self.project_var).grid(row=0, column=1, columnspan=3, sticky="w", padx=6)
        self.reviewer_btn = ComfyButton(stack, text="Reviewer...", command=self._on_reviewer, font=("Segoe UI", 10))
        self.reviewer_btn.grid(row=1, column=0, sticky="ew", pady=1)
        ttk.Label(stack, textvariable=self.reviewer_var).grid(row=1, column=1, columnspan=3, sticky="w", padx=6)
        self.today_btn = ComfyButton(stack, text="Get Date", command=self._set_today_and_scan, font=("Segoe UI", 10))
        self.today_btn.grid(row=2, column=0, sticky="ew", pady=1)
        # The slot width is set in _align_destination_button so Destination lines up with Select all.
        self.date_slot = ttk.Frame(stack)
        self.date_slot.grid(row=2, column=1, sticky="w", padx=(6, 0))
        self.date_entry = ttk.Entry(self.date_slot, textvariable=self.date_var, width=12)
        self.date_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.date_entry.bind("<FocusOut>", lambda _e: self._on_date_committed())
        self.date_entry.bind("<Return>", lambda _e: self._on_date_committed())
        self.folder_btn = ComfyButton(stack, text="Destination", command=self._browse_destination, font=("Segoe UI", 10))
        self.folder_btn.grid(row=2, column=2, sticky="w", padx=(4, 0))
        self.dest_label = ttk.Label(stack, textvariable=self.dest_var)
        self.dest_label.grid(row=2, column=3, sticky="w", padx=6)

        self.preview_tools = ttk.Frame(stack)
        self.preview_tools.grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))
        search_style = ttk.Style(self.root)
        self._search_fg = search_style.lookup("TEntry", "foreground") or "#000000"
        search_style.configure("SearchPlaceholder.TEntry", foreground=SEARCH_PLACEHOLDER_FG)
        search_style.configure("SearchActive.TEntry", foreground=self._search_fg)
        self.search_entry = ttk.Entry(self.preview_tools, width=28, style="SearchPlaceholder.TEntry")
        self.search_entry.pack(side=tk.LEFT)
        self.search_entry.insert(0, SEARCH_PLACEHOLDER)
        self.search_entry.bind("<FocusIn>", self._on_search_focus_in)
        self.search_entry.bind("<Key>", self._on_search_key)
        self.search_entry.bind("<FocusOut>", self._on_search_focus_out)
        self.select_all_btn = ComfyButton(self.preview_tools, text="Select all", command=lambda: self._set_all(True), padx=10, pady=4)
        self.select_all_btn.pack(side=tk.LEFT, padx=4)
        self.deselect_btn = ComfyButton(self.preview_tools, text="Deselect all", command=lambda: self._set_all(False), padx=10, pady=4)
        self.deselect_btn.pack(side=tk.LEFT)
        self.refresh_btn = ComfyButton(self.preview_tools, text="Refresh", command=lambda: self._start_scan("refresh"), padx=10, pady=4)
        self.refresh_btn.pack(side=tk.LEFT, padx=4)
        self.refresh_avatar()

        self.panes = ttk.PanedWindow(self.preview_view, orient=tk.VERTICAL)
        upper = ttk.Frame(self.panes)
        heading_font = ttk.Style(self.root)
        heading_font.configure("Downloads.TLabelframe.Label", font=("TkDefaultFont", 10, "bold"))
        self.downloads_frame = ttk.LabelFrame(
            self.panes, text=DOWNLOADS_HEADING, style="Downloads.TLabelframe"
        )
        self.panes.add(upper, weight=3)
        self.panes.add(self.downloads_frame, weight=2)
        try:
            self.panes.pane(self.downloads_frame, minsize=180)
        except tk.TclError:
            pass

        cols = ("asset", "age", "category", "taskver", "filename", "source", "size", "retrieve")
        self.tree_wrap = ttk.Frame(upper)
        self.tree_wrap.pack(fill=tk.BOTH, expand=True)
        self._sort_icons = make_sort_icons()
        self._tree_style = install_left_sort_heading(ttk.Style(self.root))
        paint_preview_tree(ttk.Style(self.root), self._tree_style)
        self.tree = ttk.Treeview(
            self.tree_wrap, columns=cols, show="headings", selectmode="browse", style=self._tree_style
        )
        self.tree_scroll = ttk.Scrollbar(self.tree_wrap, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=self.tree_scroll.set)
        self.tree.tag_configure("band", background=CREAM)
        self.tree.tag_configure("band_alt", background=BEIGE)
        self.tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree_wrap.bind("<Configure>", self._schedule_preview_align, add="+")
        self._headings = {
            "asset": "Asset",
            "age": "Age",
            "category": "Category",
            "taskver": "Task / Version",
            "filename": "Filename",
            "source": "Source",
            "size": "Size",
            "retrieve": "Retrieve",
        }
        widths = {
            "asset": 150,
            "age": 60,
            "category": 90,
            "taskver": 170,
            "filename": 210,
            "source": 160,
            "size": 80,
            "retrieve": 72,
        }
        anchors = {"age": tk.CENTER, "size": tk.E, "retrieve": tk.CENTER}
        for col in cols:
            self.tree.column(col, width=widths[col], anchor=anchors.get(col, tk.W))
        self._update_sort_headings()
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<space>", self._toggle_focused)
        ttk.Label(upper, textvariable=self.summary_var).pack(anchor=tk.W, pady=2)

        self.downloads = EmbeddedDownloadsPanel(
            self.downloads_frame,
            on_file_event=self._on_file_landed,
            on_open_state=self._set_open_folder_ready,
        )
        self.downloads.pack(fill=tk.BOTH, expand=True)
        # Unresolved archives sit under DOWNLOADS. Pack that strip at the bottom
        # before the panes expand, or the section is laid out below the window.
        self._extras_frame = ttk.Frame(self.preview_view)
        self._extras_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=(0, 6))
        self.panes.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        self._inspect_busy: set[str] = set()
        self._sync_action_widths()

    # Checkboxes for the Flow asset categories Preview is allowed to list.
    def _build_category_picker(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="PROJECT CATEGORIES")
        box.pack(fill=tk.X, padx=6, pady=(6, 2))
        bar = ttk.Frame(box)
        bar.pack(fill=tk.X, padx=8, pady=(6, 0))
        ttk.Button(bar, text="Refresh categories", command=self._refresh_category_grid).pack(side=tk.LEFT)
        self._category_status = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self._category_status, wraplength=420).pack(side=tk.LEFT, padx=(8, 0))
        self._category_grid = CategoryCheckGrid(box, height=120)
        self._category_grid.pack(fill=tk.X, padx=8, pady=(4, 6))
        if self.settings.categories_configured:
            saved = normalize_enabled_categories(self.settings.enabled_categories)
            self._category_grid.set_categories(saved, saved)
            self._category_status.set(
                "Saved project categories. Refresh to load this Flow site's sg_asset_type list."
            )
        else:
            self._category_grid.set_categories([], [])
            self._category_status.set(
                "No category filter is saved, so Preview lists every Flow category. "
                "Refresh to load this site's sg_asset_type values."
            )

    # The grid's checkbox variables. Settings reload and tests read them here.
    @property
    def _cat_vars(self) -> dict[str, tk.BooleanVar]:
        return self._category_grid.vars

    # Checked project categories, in the order the Flow site listed them.
    def collect_enabled_categories(self) -> list[str]:
        return self._category_grid.selected()

    # Keep the current rows and paint checks from settings. New names are added.
    def apply_category_choices(self, settings: AppSettings) -> None:
        enabled = normalize_enabled_categories(settings.enabled_categories)
        names = list(self._category_grid.vars)
        for name in enabled:
            if name not in names:
                names.append(name)
        if not names:
            names = list(enabled)
        self._category_grid.set_categories(names, enabled)

    # Replace the grid with the connected site's categories, keeping current checks.
    def _refresh_category_grid(self) -> None:
        previous = list(self._category_grid.vars)
        selected = self._category_grid.selected()
        detail = ""
        names: list[str] = []
        try:
            lookup = self.client.lookup_asset_categories()
            names = list(lookup.names)
            detail = lookup.detail
        except Exception as exc:
            detail = f"Could not load categories from Flow: {exc}"
            names = []
        if not names:
            self._category_status.set(
                detail or "Flow did not return any sg_asset_type values. Preview is not limited to a fallback list."
            )
            return
        follow_default = categories_follow_historical_default(self.settings)
        if not previous and follow_default:
            selected = list(names)
        elif follow_default:
            for name in names:
                if name not in previous and name not in selected:
                    selected.append(name)
        self._category_grid.set_categories(names, selected)
        self._category_status.set(detail or f"Loaded {len(names)} categories from Flow (Asset.sg_asset_type).")

    # Checkboxes and a custom field for the extensions Preview and ZIP inspection keep.
    def _build_extension_picker(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="FILE TYPES ALLOWED IN SEARCH")
        box.pack(fill=tk.X, padx=6, pady=(6, 2))
        self._ext_vars: dict[str, tk.BooleanVar] = {}
        defaults = {".mb", ".spp"}
        for label, exts in FILE_TYPE_GROUPS:
            row = ttk.Frame(box)
            row.pack(fill=tk.X, padx=8, pady=2)
            ttk.Label(row, text=label, width=16).pack(side=tk.LEFT)
            for ext in exts:
                var = tk.BooleanVar(value=ext in defaults)
                self._ext_vars[ext] = var
                ttk.Checkbutton(row, text=ext, variable=var).pack(side=tk.LEFT, padx=4)
        custom = ttk.Frame(box)
        custom.pack(fill=tk.X, padx=8, pady=(2, 8))
        ttk.Label(custom, text="Custom extensions (comma-separated):").pack(side=tk.LEFT)
        self.custom_ext_var = tk.StringVar(value="")
        ttk.Entry(custom, textvariable=self.custom_ext_var, width=36).pack(side=tk.LEFT, padx=(8, 0))

    # Checked boxes plus the custom field, dotted, lowercase, and unique.
    def collect_allowed_extensions(self) -> list[str]:
        chosen = [ext for ext in COMMON_SEARCH_EXTENSIONS if self._ext_vars[ext].get()]
        for ext in normalize_allowed_extensions([self.custom_ext_var.get()]):
            if ext not in chosen:
                chosen.append(ext)
        return chosen

    # Paint the Exclusions checkboxes from a saved allowlist. Unknown suffixes go in Custom.
    def apply_extension_choices(self, settings: AppSettings) -> None:
        allowed = normalize_allowed_extensions(settings.allowed_extensions)
        known = set(COMMON_SEARCH_EXTENSIONS)
        allowed_set = set(allowed)
        for ext, var in self._ext_vars.items():
            var.set(ext in allowed_set)
        self.custom_ext_var.set(", ".join(ext for ext in allowed if ext not in known))

    # Settings view: notebook only. Preview and Save & Preview are header buttons.
    def _build_settings_view(self) -> None:
        self.settings_notebook = SettingsNotebook(self.settings_view)
        self.settings_notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        settings_tab = ttk.Frame(self.settings_notebook)
        excl_tab = ttk.Frame(self.settings_notebook)
        diag_tab = ttk.Frame(self.settings_notebook)
        self.settings_notebook.add(settings_tab, text="Settings")
        self.settings_notebook.add(excl_tab, text="Exclusions")
        self.settings_notebook.add(diag_tab, text="Diagnostics")

        self.settings_form = SettingsForm(settings_tab, self)
        self.settings_form.pack(fill=tk.BOTH, expand=True)

        self._build_category_picker(excl_tab)
        self._build_extension_picker(excl_tab)
        self.excl_text = tk.Text(excl_tab, wrap=tk.WORD, height=12)
        self.excl_text.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        self.excl_text.configure(state=tk.DISABLED)

        diag_bar = ttk.Frame(diag_tab)
        diag_bar.pack(fill=tk.X, padx=6, pady=4)
        # Same Test Connection command as before. It sits immediately left of Run connection diagnostics.
        self.settings_form.test_btn = ttk.Button(
            diag_bar, text="Test Connection", command=self.settings_form._test_connection
        )
        self.settings_form.test_btn.pack(side=tk.LEFT)
        self.diag_run_btn = ttk.Button(diag_bar, text="Run connection diagnostics", command=self._run_diagnostics)
        self.diag_run_btn.pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(diag_bar, text="Copy", command=self._copy_diagnostics).pack(side=tk.LEFT, padx=4)
        ttk.Button(diag_bar, text="Open log folder", command=self._open_log_folder).pack(side=tk.LEFT)
        self.settings_form._sync_auth_ui()
        self.diag_text = tk.Text(diag_tab, wrap=tk.WORD, height=12)
        self.diag_text.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        self.diag_text.configure(state=tk.DISABLED)
        self.refresh_avatar()

    # Show Preview or Settings inside the same window. Entering Settings reloads the form and both logs.
    def _show_view(self, name: str) -> None:
        if name not in ("preview", "settings"):
            return
        if name == self.current_view:
            return
        self.preview_view.pack_forget()
        self.settings_view.pack_forget()
        target = self.preview_view if name == "preview" else self.settings_view
        target.pack(fill=tk.BOTH, expand=True)
        self.current_view = name
        self._sync_header_nav()
        if name == "settings":
            self.settings_form.load(self.settings)
            self._render_exclusions()
            self._render_diagnostics()
            self.header_nav.grid_configure(padx=0)
        else:
            self._schedule_preview_align()
        if self.thinking.winfo_ismapped():
            self.thinking.lift()

    # Pack the right-hand header buttons for the view that is open.
    # References: _show_view(), _refresh_mode_badge(), tests/test_v18_window.py.
    def _sync_header_nav(self) -> None:
        """Preview shows Settings. Settings shows Preview and Save & Preview."""
        in_settings = self.current_view == "settings"
        self.settings_slot.pack_forget()
        self.nav_preview.pack_forget()
        self.nav_save.pack_forget()
        self.sign_in_btn.pack_forget()
        if in_settings:
            self.nav_save.pack(side=tk.RIGHT)
            self.nav_preview.pack(side=tk.RIGHT, padx=(0, 4))
        else:
            self.settings_slot.pack(side=tk.RIGHT)
            self._sync_action_widths()
        if self._sign_in_wanted:
            self.sign_in_btn.pack(side=tk.RIGHT, padx=(0, 8))

    # Cover the window with the Thinking overlay and gray out the controls underneath it.
    def _show_thinking(self, detail: str) -> None:
        self._set_busy(True)
        self.thinking.show(detail)

    # Remove the overlay, stop the spinner, and restore controls (then re-apply Demo-mode locks).
    def _hide_thinking(self) -> None:
        self.thinking.hide()
        self._set_busy(False)
        try:
            self.settings_form._sync_auth_ui()
            self.settings_form._sync_revert_button()
        except tk.TclError:
            pass
        self._update_summary()

    # Enable or disable every input except the overlay's own Cancel button.
    def _set_busy(self, busy: bool) -> None:
        state = tk.DISABLED if busy else tk.NORMAL

        def walk(widget: tk.Misc) -> None:
            # The Searching card and scrim are Toplevels. Leave Cancel clickable.
            if self.thinking.owns(widget):
                return
            if isinstance(
                widget, (ttk.Button, ttk.Entry, ttk.Checkbutton, ttk.Radiobutton, tk.Button)
            ):
                try:
                    widget.configure(state=state)
                except tk.TclError:
                    pass
            for child in widget.winfo_children():
                walk(child)

        walk(self.root)
        self._apply_fetch_style()

    # True when a Flow session token is stored for the configured site.
    def _session_is_present(self, settings: AppSettings) -> bool:
        if settings.demo_mode:
            return True
        if (settings.auth_method or "").strip().lower() == "script":
            return bool((settings.script_name or "").strip())
        return has_session_token(settings.site_url or "")

    # Update the Demo / Live badge on the bottom row and show the header sign-in button only when a session is missing.
    def _refresh_mode_badge(self, session_needs_signin: bool = False) -> None:
        self._sign_in_wanted = False
        if self.settings.demo_mode:
            self.demo_var.set("DEMO MODE (sample data)")
            self.mode_label.configure(foreground="#a60")
            self._sync_header_nav()
            return
        site = (self.settings.site_url or "").strip()
        if not site:
            self.demo_var.set("LIVE (not configured)")
            self.mode_label.configure(foreground="#b00")
            self._sync_header_nav()
            return
        host = urlparse(site if "://" in site else "https://" + site).hostname or site
        method = (self.settings.auth_method or "session").strip().lower()
        needs_btn = False
        if method == "session":
            if session_needs_signin or not has_session_token(site):
                self.demo_var.set(f"LIVE - {host} (not signed in)")
                self.mode_label.configure(foreground="#b00")
                needs_btn = True
            else:
                who = self.settings.signed_in_user_name or self.settings.user_login
                suffix = f" ({who})" if who else ""
                self.demo_var.set(f"LIVE - {host}{suffix}")
                self.mode_label.configure(foreground="#060")
        else:
            self.demo_var.set(f"LIVE - {host}")
            self.mode_label.configure(foreground="#060")
        self._sign_in_wanted = needs_btn
        self._sync_header_nav()

    # Connect, restore project and reviewer, then scan immediately or stay on Settings when setup is incomplete.
    def _startup(self) -> None:
        self._refresh_mode_badge()
        if self._defer_file_search or not setup_ready_for_file_search(self.settings):
            self._hide_thinking()
            self._show_view("settings")
            self.status_var.set(
                "Finish setup before FRIDA searches for files. "
                "A usable Python, a project, and a reviewer name are required."
            )
            self._refresh_dest_preview()
            return
        ready = is_auto_preview_ready(self.settings, session_present=self._session_is_present(self.settings))
        if not ready:
            self._hide_thinking()
            self._show_view("settings")
            self.status_var.set("Choose a destination, project, and reviewer, then Save & Preview.")
            self._refresh_dest_preview()
            return
        if not self._connect_for_preview():
            return
        self._show_view("preview")
        self._start_scan("startup")

    # Bind the Flow client, reviewer, and project. On failure, drop back to the Settings view.
    def _connect_for_preview(self) -> bool:
        try:
            self.reviewer = self.client.connect()
            self._set_reviewer_label(self.reviewer)
            self._refresh_mode_badge(session_needs_signin=False)
        except FlowReviewerRequiredError as exc:
            self.reviewer = None
            self.reviewer_var.set("(click Reviewer... to select)")
            self._hide_thinking()
            self._show_view("settings")
            self.status_var.set(str(exc))
            return False
        except FlowSessionExpiredError as exc:
            self.reviewer = None
            self.reviewer_var.set("(sign in required)")
            self._refresh_mode_badge(session_needs_signin=True)
            self._hide_thinking()
            self._show_view("settings")
            self.status_var.set(str(exc))
            return False
        except Exception as exc:
            self.reviewer = None
            self.reviewer_var.set("(not connected)")
            self._hide_thinking()
            self._show_view("settings")
            self.status_var.set(f"Auth: {exc}")
            return False

        self.project = None
        if self.settings.project_id:
            try:
                self.project = self.client.get_project(self.settings.project_id)
            except Exception:
                self.project = None
        if self.project is None:
            self.project_var.set("(click Project... to select)")
            self._hide_thinking()
            self._show_view("settings")
            self.status_var.set("Select a project, then Save & Preview.")
            return False
        self.project_var.set(f"{self.project.name} (id {self.project.id})")
        if not self.settings.output_root:
            self._hide_thinking()
            self._show_view("settings")
            self.status_var.set("Choose a destination folder, then Save & Preview.")
            return False
        self._refresh_dest_preview()
        return True

    # Show the reviewer's name and login on the Preview header and in Settings.
    def _set_reviewer_label(self, reviewer: Optional[ReviewerInfo]) -> None:
        if not reviewer:
            self.reviewer_var.set("(no reviewer)")
            return
        label = reviewer.name or f"id {reviewer.id}"
        if reviewer.login:
            label = f"{label} ({reviewer.login})"
        self.reviewer_var.set(label)

    # Parse the DDMonYYYY entry. Raises ValueError when the label is not a real date.
    def _parse_date(self) -> date:
        from .paths import parse_review_date_label

        return parse_review_date_label(self.date_var.get().strip())

    # Show the full Fetch_<DDMonYYYY> path for the current date and output root.
    def _refresh_dest_preview(self) -> None:
        root = self.settings.output_root
        if not root:
            self.dest_var.set("(choose destination root)")
            return
        try:
            path = resolve_review_destination(root, self._parse_date())
            self.dest_var.set(str(path))
        except Exception:
            self.dest_var.set(root)

    # Set the review date to today without starting a scan (Settings uses this too).
    def _set_today(self) -> None:
        today = date.today()
        self._pinned_today = today
        self.date_var.set(format_review_date(today))
        self._refresh_dest_preview()

    # Set today from the Preview header and rescan so the new day's queue replaces the table.
    def _set_today_and_scan(self) -> None:
        self._set_today()
        if self.current_view == "preview" and self.project and self.reviewer:
            self._start_scan("date")

    # Remember whether the date field is still "today" or a day the user chose.
    # References: _roll_pinned_review_date(), _on_date_committed().
    def _note_review_date_edit(self) -> None:
        try:
            shown = self._parse_date()
        except Exception:
            self._pinned_today = None
            return
        today = date.today()
        if shown == today:
            self._pinned_today = today
            return
        if self._pinned_today is not None and shown != self._pinned_today:
            self._pinned_today = None

    # Move a review date that is still "the day we opened" onto the new calendar day.
    # References: _start_scan(), tests/test_refresh_overnight.py.
    def _roll_pinned_review_date(self) -> bool:
        """Return True when midnight passed and the pinned review date moved to today.

        The date field is filled with date.today() once, at startup. After the
        machine crosses midnight that label is yesterday, and versions posted
        today are newer than the window so Refresh drops them. A restart builds
        the field again and they show up. Rolling here makes Refresh do that
        without a restart. A date the user typed in stays put.
        """
        today = date.today()
        try:
            shown = self._parse_date()
        except Exception:
            return False
        pin = self._pinned_today
        if pin is None:
            if shown == today:
                self._pinned_today = today
            return False
        if shown != pin:
            self._pinned_today = today if shown == today else None
            return False
        if pin == today:
            return False
        self._pinned_today = today
        self.date_var.set(format_review_date(today))
        self._refresh_dest_preview()
        log.info(
            "Review date followed today across midnight: %s -> %s",
            format_review_date(pin),
            format_review_date(today),
        )
        return True

    # Rescan when the user leaves the date field after actually changing the day.
    def _on_date_committed(self) -> None:
        self._note_review_date_edit()
        self._refresh_dest_preview()
        if self.current_view != "preview" or not self.preview or not self.project or not self.reviewer:
            return
        if self._scanning or self._busy_download:
            return
        if self.date_var.get().strip() == self.preview.review_date_label:
            return
        self._start_scan("date")

    # Pick a new output root. Existing files in that day's folder become unchecked.
    def _browse_destination(self, required: bool = False) -> None:
        if self._busy_download or self._scanning:
            messagebox.showinfo(APP_NAME, "Wait for the current scan or download to finish.", parent=self.root)
            return
        initial = self.settings.output_root or str(Path.home() / "Documents")
        path = filedialog.askdirectory(
            title="Choose destination root for review folders",
            initialdir=initial if Path(initial).exists() else None,
            parent=self.root,
        )
        if not path:
            if required and not self.settings.output_root:
                messagebox.showwarning(APP_NAME, "A destination root is required before downloading.", parent=self.root)
            return
        self.settings.output_root = path
        save_settings(self.settings, self.app_data_dir)
        self.settings_form.out_var.set(path)
        self._refresh_dest_preview()
        if self.preview is not None:
            try:
                self.preview.destination = str(resolve_review_destination(path, self.preview.review_date_label))
            except Exception:
                self.preview.destination = self.dest_var.get()
            self._apply_existence_selection()
            self._rebuild_tree()
        self.status_var.set("Destination folder updated")

    # Open the project picker over this window and rescan when Preview is showing.
    def _on_project(self) -> None:
        if self._busy_download or self._scanning:
            messagebox.showinfo(APP_NAME, "Wait for the current scan or download to finish.", parent=self.root)
            return
        try:
            projects = self.client.list_projects()
        except FlowSessionExpiredError as exc:
            self._refresh_mode_badge(session_needs_signin=True)
            if messagebox.askyesno(APP_NAME, f"{exc}\n\nSign in with Autodesk ID now?", parent=self.root):
                if self._sign_in_autodesk():
                    self._on_project()
            return
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not list projects:\n{exc}", parent=self.root)
            return
        if not projects:
            messagebox.showwarning(APP_NAME, "No projects were returned for this account.", parent=self.root)
            return
        picker = ProjectPicker(self.root, projects, self.project, demo_mode=self.settings.demo_mode)
        self.root.wait_window(picker)
        if picker.cleared:
            self.project = None
            self.settings.project_id = None
            self.settings.project_name = ""
            save_settings(self.settings, self.app_data_dir)
            self.project_var.set("(no project)")
            self.preview = None
            self._rows = []
            self._rebuild_tree()
            self.status_var.set("Project cleared")
            return
        if not picker.selected:
            return
        self.project = picker.selected
        self.settings.project_id = picker.selected.id
        self.settings.project_name = picker.selected.name
        save_settings(self.settings, self.app_data_dir)
        self.project_var.set(f"{picker.selected.name} (id {picker.selected.id})")
        if hasattr(self, "_category_grid"):
            self._refresh_category_grid()
        self.preview = None
        self.status_var.set("Project updated")
        if self.current_view == "preview" and self.reviewer and self.settings.output_root:
            self._start_scan("project")

    # Open the reviewer picker over this window, reconnect, and rescan when Preview is showing.
    def _on_reviewer(self) -> None:
        if self._busy_download or self._scanning:
            messagebox.showinfo(APP_NAME, "Wait for the current scan or download to finish.", parent=self.root)
            return
        try:
            reviewers = self.client.list_reviewers()
        except FlowSessionExpiredError as exc:
            self._refresh_mode_badge(session_needs_signin=True)
            if messagebox.askyesno(APP_NAME, f"{exc}\n\nSign in with Autodesk ID now?", parent=self.root):
                if self._sign_in_autodesk():
                    self._on_reviewer()
            return
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not list reviewers:\n{exc}", parent=self.root)
            return
        if not reviewers:
            messagebox.showwarning(APP_NAME, "No active reviewers were returned.", parent=self.root)
            return
        picker = ReviewerPicker(self.root, reviewers, self.reviewer, demo_mode=self.settings.demo_mode)
        self.root.wait_window(picker)
        if not picker.selected:
            return
        self.reviewer = picker.selected
        self.settings.reviewer_id = picker.selected.id
        self.settings.reviewer_name = picker.selected.name
        save_settings(self.settings, self.app_data_dir)
        try:
            self.client = create_client(self.settings)
            self.reviewer = self.client.connect()
        except Exception as exc:
            self.status_var.set(str(exc))
        self._set_reviewer_label(self.reviewer)
        self.preview = None
        self.status_var.set("Reviewer updated")
        if self.current_view == "preview" and self.project and self.settings.output_root:
            self._start_scan("reviewer")

    # Header sign-in: capture a session, save it, and return to Preview when the setup is complete.
    def _sign_in_autodesk(self) -> bool:
        site = (self.settings.site_url or "").strip() or self.settings_form.site_var.get().strip()
        if not site:
            messagebox.showinfo(APP_NAME, "Enter your Flow site URL in Settings first.", parent=self.root)
            self._show_view("settings")
            return False
        dlg = AutodeskSignInDialog(self.root, site_url=site, app_data_dir=self.app_data_dir)
        self.root.wait_window(dlg)
        if not dlg.auth_result:
            return False
        auth_res = dlg.auth_result
        matched_user = dlg.matched_reviewer
        was_demo = self.settings.demo_mode
        self.settings.demo_mode = False
        self.settings.site_url = auth_res.site_url
        self.settings.auth_method = "session"
        if auth_res.user_login:
            self.settings.user_login = auth_res.user_login
        if matched_user:
            self.settings.signed_in_user_name = matched_user.name or auth_res.user_login
            if matched_user.login:
                self.settings.user_login = matched_user.login
            if not self.settings.reviewer_id or self.settings.reviewer_id in (42, 43, 44):
                self.settings.reviewer_id = matched_user.id
                self.settings.reviewer_name = matched_user.name
        else:
            self.settings.signed_in_user_name = auth_res.user_login
        if was_demo:
            self.project = None
            self.reviewer = None
            self.preview = None
            self.settings.project_id = None
            self.settings.project_name = ""
            if self.settings.reviewer_id in (42, 43, 44):
                self.settings.reviewer_id = None
                self.settings.reviewer_name = ""
        save_settings(self.settings, self.app_data_dir)
        self.client = create_client(self.settings)
        self._refresh_mode_badge(session_needs_signin=False)
        self.settings_form.load(self.settings)
        try:
            self.reviewer = self.client.connect()
            self._set_reviewer_label(self.reviewer)
        except FlowReviewerRequiredError:
            self.reviewer = None
            self.reviewer_var.set("(click Reviewer... to select)")
        except Exception as exc:
            self.status_var.set(f"Signed in, but connection check failed: {exc}")
            return False
        self.status_var.set("Signed in with Autodesk ID")
        return True

    # Open the first-run wizard on top of this window. Finish returns to Preview.
    def open_first_run_wizard(self, *, reset_saved_identity: bool = False) -> None:
        from .first_run import FirstRunWizard

        existing = getattr(self, "_first_run_wizard", None)
        if existing is not None:
            try:
                if int(existing.winfo_exists()):
                    existing.lift()
                    return
            except tk.TclError:
                pass
        wizard = FirstRunWizard(
            self.root,
            self.settings,
            self.app_data_dir,
            on_finished=self._on_first_run_finished,
            reset_saved_identity=reset_saved_identity,
        )
        self._first_run_wizard = wizard
        try:
            self.root.wait_window(wizard)
        finally:
            self._first_run_wizard = None

    # Apply a finished wizard: persist already happened, then scan when setup is usable.
    def _on_first_run_finished(self, settings: AppSettings) -> None:
        self.settings = settings
        self.client = create_client(self.settings)
        self.project = None
        self.reviewer = None
        self.preview = None
        self._refresh_mode_badge()
        self._refresh_dest_preview()
        try:
            self.settings_form.load(self.settings)
        except tk.TclError:
            pass
        if setup_ready_for_file_search(self.settings):
            self._defer_file_search = False
        if self._connect_for_preview() and not self._defer_file_search:
            self._show_view("preview")
            self._start_scan("startup")
        else:
            self._show_view("settings")
            self.status_var.set(
                "Setup is not complete. Choose a project and a reviewer name, then Save & Preview."
            )

    # Validate Settings, persist them, and open Preview with a fresh scan when the setup is usable.
    def _on_save_settings(self) -> None:
        proposed = self.settings_form.apply()
        if proposed is None:
            return
        was_demo = self.settings.demo_mode
        self.settings = proposed
        switched_mode = was_demo != self.settings.demo_mode
        if switched_mode:
            self.project = None
            self.reviewer = None
            self.preview = None
            self.settings.project_id = None
            self.settings.project_name = ""
            self.project_var.set("(no project)")
            self.reviewer_var.set("(no reviewer)")
            if was_demo and not self.settings.demo_mode:
                if self.settings.reviewer_id in (42, 43, 44):
                    self.settings.reviewer_id = None
                    self.settings.reviewer_name = ""
            elif not was_demo and self.settings.demo_mode:
                self.settings.reviewer_id = None
                self.settings.reviewer_name = ""
        save_settings(self.settings, self.app_data_dir)
        self.client = create_client(self.settings)
        self._refresh_mode_badge()
        self._refresh_dest_preview()
        self.settings_form.load(self.settings)
        if setup_ready_for_file_search(self.settings):
            self._defer_file_search = False
        if self._connect_for_preview():
            self._show_view("preview")
            self._start_scan("settings")
        else:
            self.status_var.set("Settings saved. Finish project and reviewer, then Save & Preview.")

    # Fill the Exclusions tab. The tab label itself never includes a count.
    def _render_exclusions(self) -> None:
        lines: list[str] = []
        if not self.preview or not self.preview.exclusions:
            lines.append("No exclusions for the current scan.")
        else:
            for item in self.preview.exclusions:
                lines.append(
                    f"- {item.reason} | asset={item.asset_code} | cat={item.category} | file={item.filename}"
                )
        self._set_text(self.excl_text, "\n".join(lines) + "\n")

    # Fill the Diagnostics tab with the latest scan notes. Connection diagnostics append when requested.
    def _render_diagnostics(self) -> None:
        lines = ["FRIDA diagnostics", f"Version {__version__}", ""]
        if self.preview:
            lines.append(f"Review date: {self.preview.review_date_label}")
            lines.append(f"Destination: {self.preview.destination}")
            lines.extend(self.preview.diagnostics)
        else:
            lines.append("No scan yet. Save & Preview to query Flow.")
        self._set_text(self.diag_text, "\n".join(lines) + "\n")

    # Replace a read-only Text widget's contents.
    def _set_text(self, widget: tk.Text, value: str) -> None:
        widget.configure(state=tk.NORMAL)
        widget.delete("1.0", tk.END)
        widget.insert(tk.END, value)
        widget.configure(state=tk.DISABLED)

    # Run a read-only schema check and append it to the Diagnostics tab (no popup).
    def _run_diagnostics(self) -> None:
        try:
            diag = self.client.discover_schema()
        except Exception as exc:
            self._set_text(self.diag_text, f"Diagnostics failed:\n{exc}\n")
            self.status_var.set("Diagnostics failed")
            return
        lines = [
            f"Site: {diag.site_url}",
            f"Authenticated: {diag.authenticated}",
            f"Reviewer: {diag.reviewer}",
            f"Projects: {len(diag.projects)}",
            f"Queue mapping OK: {diag.queue_mapping_ok}",
            f"Entity types: {', '.join(diag.entity_types[:20])}",
            "",
            *diag.notes,
        ]
        if self.preview:
            lines.extend(["", "Latest scan:", *self.preview.diagnostics])
        self._set_text(self.diag_text, "\n".join(lines) + "\n")
        self.status_var.set("Diagnostics updated")

    # Copy the diagnostics text to the clipboard.
    def _copy_diagnostics(self) -> None:
        text = self.diag_text.get("1.0", tk.END).strip()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("Diagnostics copied")

    # Open the FRIDA log folder in the system file manager.
    def _open_log_folder(self) -> None:
        path = str(logs_dir(self.app_data_dir))
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            self.status_var.set(f"Could not open log folder: {exc}")

    # Run a read-only scan on a background thread while the Thinking overlay covers this window.
    def _start_scan(self, reason: str) -> None:
        if self._scanning or self._busy_download:
            return
        if self._defer_file_search or not setup_ready_for_file_search(self.settings):
            self._hide_thinking()
            self._show_view("settings")
            self.status_var.set(
                "Finish setup before FRIDA searches for files. "
                "A usable Python, a project, and a reviewer name are required."
            )
            return
        if not self.project or not self.reviewer or not self.settings.output_root:
            self._hide_thinking()
            self._show_view("settings")
            self.status_var.set("Project, reviewer, and destination are required before Preview.")
            return
        # A date left on "today" since startup is yesterday after midnight.
        # Roll it before the query so today's Flow submissions are in the window.
        self._roll_pinned_review_date()
        try:
            review_day = self._parse_date()
        except Exception as exc:
            self._hide_thinking()
            messagebox.showerror(APP_NAME, f"Invalid review date:\n{exc}", parent=self.root)
            return

        self._scanning = True
        self._scan_cancel.clear()
        self._show_view("preview")
        self._show_thinking("Querying the Flow review queue")
        self.status_var.set("Scanning the review queue (read-only)...")
        project = self.project
        reviewer = self.reviewer

        def report(msg: str) -> None:
            self.root.after(0, lambda m=msg: self.thinking.set_status(m) if self._scanning else None)

        def worker() -> None:
            try:
                # Drop the cached Shotgun session, schema, and cookie token so this
                # scan re-reads keyring and hits Flow the way a restart does.
                self.client.prepare_for_rescan()
                result = ReviewQueryService(self.client, self.settings).run(
                    project,
                    reviewer,
                    review_day,
                    Path(self.settings.output_root),
                    cancel_check=self._scan_cancel.is_set,
                    on_status=report,
                )
                self.root.after(0, lambda r=result: self._scan_done(r))
            except Exception as exc:
                log.exception("Review queue scan failed (%s)", reason)
                err = exc
                self.root.after(0, lambda e=err: self._scan_failed(e))

        threading.Thread(target=worker, daemon=True).start()

    # Apply a finished scan to the table and drop the Thinking overlay.
    def _scan_done(self, result: PreviewResult) -> None:
        self._scanning = False
        self.preview = result
        self._rows = list(result.files)
        self._planned_names = plan_destination_names(self._rows)
        self.selected = default_retrieve_selection(self._rows, result.destination, self._planned_names)
        self.dest_var.set(result.destination)
        self._apply_sort()
        self._rebuild_extras()
        self._rebuild_tree()
        self._render_exclusions()
        self._render_diagnostics()
        self._hide_thinking()
        self.status_var.set(
            f"Preview ready: {len(result.files)} eligible, "
            f"{len(result.unresolved_archives)} unresolved ZIPs, "
            f"{len(result.exclusions)} excluded"
        )

    # Drop the overlay after a failed or cancelled scan. Cancellation is quiet.
    def _scan_failed(self, exc: Exception) -> None:
        self._scanning = False
        self._hide_thinking()
        if self._scan_cancel.is_set() or "cancel" in str(exc).lower():
            self.status_var.set("Scan cancelled")
            return
        self.status_var.set("Scan failed")
        if isinstance(exc, FlowSessionExpiredError):
            self._refresh_mode_badge(session_needs_signin=True)
            if messagebox.askyesno(APP_NAME, f"{exc}\n\nSign in with Autodesk ID now?", parent=self.root):
                if self._sign_in_autodesk():
                    self._start_scan("reauth")
            return
        messagebox.showerror(APP_NAME, f"Scan failed:\n{exc}", parent=self.root)

    # Uncheck Retrieve for every file whose planned destination already exists on disk.
    def _apply_existence_selection(self) -> None:
        if not self.preview:
            return
        self._planned_names = plan_destination_names(self._rows)
        self.selected = default_retrieve_selection(
            self._rows, self.preview.destination, self._planned_names
        )

    # After a file lands, uncheck it so the next FETCH does not grab it again unless the user re-checks it.
    def _on_file_landed(self, filename: str, _status: TransferStatus) -> None:
        if not self.preview:
            return
        dest = Path(self.preview.destination)
        changed = False
        for src in self._rows:
            planned = self._planned_names.get(src.source_id) or src.filename
            if planned == filename or src.filename == filename:
                if (dest / planned).is_file():
                    if self.selected.get(src.source_id, True):
                        self.selected[src.source_id] = False
                        changed = True
        if changed:
            self._rebuild_tree()

    # The search box query. Placeholder mode is an empty query, even while "Search" is drawn.
    def _search_query(self) -> str:
        if self._search_placeholder:
            return ""
        return self.search_var.get().strip()

    # Drop the gray Search hint and attach the real query variable.
    def _on_search_focus_in(self, _event=None) -> None:
        if not self._search_placeholder:
            return
        self._search_placeholder = False
        self.search_entry.configure(textvariable="")
        self.search_entry.delete(0, tk.END)
        if self.search_var.get():
            self.search_var.set("")
        self.search_entry.configure(textvariable=self.search_var, style="SearchActive.TEntry")

    # Typing also leaves placeholder mode, in case the key arrives before FocusIn.
    def _on_search_key(self, _event=None) -> None:
        if self._search_placeholder:
            self._on_search_focus_in()

    # Restore the gray Search hint when the box is empty.
    def _on_search_focus_out(self, _event=None) -> None:
        if self._search_placeholder:
            return
        if self.search_var.get().strip():
            return
        self._search_placeholder = True
        self.search_entry.configure(textvariable="")
        self.search_entry.delete(0, tk.END)
        self.search_entry.insert(0, SEARCH_PLACEHOLDER)
        self.search_entry.configure(style="SearchPlaceholder.TEntry")
        if self.search_var.get():
            self.search_var.set("")

    # Enable Open review folder only after a download has a destination and the UI is idle.
    def _set_open_folder_ready(self, enabled: bool) -> None:
        self._open_folder_ready = bool(enabled)
        self._sync_open_folder_btn()

    def _sync_open_folder_btn(self) -> None:
        if not hasattr(self, "open_folder_btn"):
            return
        busy = self._scanning or self._busy_download
        state = tk.NORMAL if self._open_folder_ready and not busy else tk.DISABLED
        try:
            self.open_folder_btn.configure(state=state)
        except tk.TclError:
            pass

    def _open_review_folder(self) -> None:
        self.downloads._open()

    # Give Settings, FETCH!, and Open review folder one shared pixel width.
    def _sync_action_widths(self) -> None:
        if not hasattr(self, "action_stack"):
            return
        width = max(
            self.fetch_btn.winfo_reqwidth(),
            self.open_folder_btn.winfo_reqwidth(),
            self.nav_settings.winfo_reqwidth(),
            1,
        )
        self.action_stack.columnconfigure(0, minsize=width)
        self.action_stack.update_idletasks()
        actual = max(width, self.action_stack.winfo_reqwidth())
        height = max(self.nav_settings.winfo_reqheight(), 1)
        self.settings_slot.configure(width=actual, height=height)
        self.settings_slot.grid_propagate(False)

    def _schedule_preview_align(self, _event=None) -> None:
        if self._align_job is not None or self._aligning:
            return
        try:
            self._align_job = self.root.after_idle(self._align_preview_right_edges)
        except tk.TclError:
            self._align_job = None

    # Pull Destination left so it shares Select all's left edge and stays right of the date.
    def _align_destination_button(self) -> None:
        try:
            if self.current_view != "preview":
                return
            if not self.select_all_btn.winfo_ismapped() or not self.folder_btn.winfo_ismapped():
                return
            self.root.update_idletasks()
            parent = self.date_slot.master
            padx = _pad_pair(self.date_slot.grid_info().get("padx", 0))
            natural = self.date_slot.winfo_reqwidth() + padx[0] + padx[1]
            minsize = int(parent.grid_columnconfigure(1)["minsize"])
            if minsize < natural:
                minsize = natural
            last_x = None
            for _ in range(24):
                target = self.select_all_btn.winfo_rootx()
                dest_x = self.folder_btn.winfo_rootx()
                delta = dest_x - target
                if delta == 0:
                    return
                date_right = self.date_entry.winfo_rootx() + self.date_entry.winfo_width()
                if delta > 0 and (dest_x == last_x or date_right + 4 > target):
                    width = int(self.date_entry.cget("width"))
                    if width <= 8 or (dest_x == last_x and date_right + 4 <= target):
                        return
                    self.date_entry.configure(width=width - 1)
                    self.root.update_idletasks()
                    natural = self.date_slot.winfo_reqwidth() + padx[0] + padx[1]
                    minsize = natural
                    parent.columnconfigure(1, minsize=minsize)
                    self.root.update_idletasks()
                    last_x = None
                    continue
                if dest_x == last_x:
                    # Grid rounds minsize, so one pixel of column may take a few steps.
                    minsize += 2 if delta < 0 else -2
                    if minsize < natural:
                        return
                    parent.columnconfigure(1, minsize=minsize)
                    self.root.update_idletasks()
                    continue
                last_x = dest_x
                minsize = max(natural, minsize - delta)
                parent.columnconfigure(1, minsize=minsize)
                self.root.update_idletasks()
        except (tk.TclError, ValueError):
            return

    # Stretch the date box so its right edge meets the Search box below it.
    def _align_date_to_search(self) -> None:
        try:
            if self.current_view != "preview":
                return
            if not self.search_entry.winfo_ismapped() or not self.date_entry.winfo_ismapped():
                return
            self.root.update_idletasks()
            left = self.date_slot.winfo_rootx()
            search_right = self.search_entry.winfo_rootx() + self.search_entry.winfo_width()
            # Destination stays on Select all. Do not let the date cross that edge.
            limit = self.folder_btn.winfo_rootx() - 4
            right = min(search_right, limit)
            width = max(48, right - left)
            height = max(self.date_entry.winfo_reqheight(), self.date_slot.winfo_height(), 1)
            self.date_slot.pack_propagate(False)
            self.date_slot.configure(width=width, height=height)
            self.date_entry.pack_configure(fill=tk.BOTH, expand=True)
            self.root.update_idletasks()
        except (tk.TclError, ValueError):
            return

    # Line the right-hand buttons and Inspect ZIP up with the Treeview's right border.
    def _align_preview_right_edges(self) -> None:
        self._align_job = None
        if self._aligning or self.current_view != "preview":
            return
        self._align_destination_button()
        self._align_date_to_search()
        try:
            if not self.tree.winfo_ismapped() or self.tree.winfo_width() <= 1:
                return
        except tk.TclError:
            return
        self._aligning = True
        try:
            self._sync_action_widths()
            self.root.update_idletasks()
            target = self.tree.winfo_rootx() + self.tree.winfo_width()
            parent_right = self.preview_banner.winfo_rootx() + self.preview_banner.winfo_width()
            right = max(0, parent_right - target)
            current = _pad_pair(self.action_stack.pack_info().get("padx", 0))
            if current != (12, right):
                self.action_stack.pack_configure(padx=(12, right))
            header_right = self.header.winfo_rootx() + self.header.winfo_width()
            header_pad = max(0, header_right - target)
            nav_pad = _pad_pair(self.header_nav.grid_info().get("padx", 0))
            if nav_pad != (0, header_pad):
                self.header_nav.grid_configure(padx=(0, header_pad))
            self._align_inspect_buttons(target)
        except tk.TclError:
            pass
        finally:
            self._aligning = False

    def _align_inspect_buttons(self, target_right: int) -> None:
        for btn in self._inspect_buttons:
            try:
                if not btn.winfo_exists():
                    continue
                parent = btn.master
                parent.update_idletasks()
                row_right = parent.winfo_rootx() + parent.winfo_width()
                pad = max(0, row_right - target_right)
                current = _pad_pair(btn.pack_info().get("padx", 0))
                if current != (0, pad):
                    btn.pack_configure(padx=(0, pad))
            except tk.TclError:
                continue

    # Rebuild the unresolved-ZIP strip under the table.
    def _rebuild_extras(self) -> None:
        for child in self._extras_frame.winfo_children():
            child.destroy()
        self._inspect_buttons = []
        if not self.preview or not self.preview.unresolved_archives:
            return
        box = ttk.LabelFrame(
            self._extras_frame,
            text="Unresolved ZIP archives (click Inspect ZIP...)",
            style="Downloads.TLabelframe",
        )
        box.pack(fill=tk.X, pady=4)
        for src in self.preview.unresolved_archives:
            row = ttk.Frame(box)
            row.pack(fill=tk.X, pady=2)
            ttk.Label(
                row,
                text=f"{src.asset.code} | {src.version.code} | {src.filename} | {_fmt_size(src.size_bytes)}",
            ).pack(side=tk.LEFT)
            button = ttk.Button(row, text="Inspect ZIP...", command=lambda s=src: self._inspect_zip(s))
            button.pack(side=tk.RIGHT)
            self._inspect_buttons.append(button)
        self._schedule_preview_align()

    # Rows currently visible after the search box filter. Placeholder text is not a query.
    def _visible(self) -> list[SourceFile]:
        query = self._search_query().casefold()
        rows = self._rows
        if not query:
            return list(rows)
        return [
            f
            for f in rows
            if query in f.filename.casefold()
            or query in f.asset.code.casefold()
            or query in f.asset.category.casefold()
            or query in (f.version.code or "").casefold()
            or query in (f.version.task_name or "").casefold()
        ]

    # Repaint the table from the visible rows and refresh the selection summary.
    def _rebuild_tree(self) -> None:
        if not hasattr(self, "tree"):
            return
        self.tree.delete(*self.tree.get_children())
        for index, src in enumerate(self._visible()):
            checked = self.selected.get(src.source_id, False)
            src_label = (
                f"ZIP: {src.archive_filename}"
                if src.kind == SourceKind.ZIP_MEMBER and src.archive_filename
                else src.kind.value
            )
            task = src.version.task_name or "-"
            self.tree.insert(
                "",
                tk.END,
                iid=src.source_id,
                values=(
                    src.asset.code,
                    _fmt_age_days(src.version.age_days()),
                    src.asset.category,
                    f"{task} / {src.version.code}",
                    src.filename,
                    src_label,
                    _fmt_size(src.size_bytes),
                    "[x]" if checked else "[ ]",
                ),
                tags=("band_alt" if index % 2 else "band",),
            )
        self._update_summary()

    # Show how many files are checked and paint FETCH! only when at least one is selected.
    def _update_summary(self) -> None:
        if not hasattr(self, "fetch_btn"):
            return
        selected_files = [f for f in self._rows if self.selected.get(f.source_id)]
        total = sum(f.size_bytes or 0 for f in selected_files)
        known = all(f.size_bytes is not None for f in selected_files) if selected_files else True
        size_txt = _fmt_size(total) if known else f"{_fmt_size(total)}+ (some sizes unknown)"
        present = sum(1 for f in self._rows if not self.selected.get(f.source_id))
        self.summary_var.set(
            f"Selected {len(selected_files)} of {len(self._rows)} eligible files"
            f" ({present} already in the review folder, left unchecked)"
            f" - estimated transfer {size_txt}"
        )
        self._apply_fetch_style()

    # Blue swatch and white text when a file is selected; muted and disabled otherwise.
    def _apply_fetch_style(self) -> None:
        if not hasattr(self, "fetch_btn"):
            return
        ready = (
            not self._scanning
            and not self._busy_download
            and any(self.selected.get(f.source_id) for f in self._rows)
        )
        if ready:
            self.fetch_btn.configure(
                state=tk.NORMAL,
                bg=FETCH_READY_BG,
                fg=FETCH_READY_FG,
                activebackground=FETCH_READY_ACTIVE,
                activeforeground=FETCH_READY_FG,
                disabledforeground=FETCH_IDLE_FG,
            )
        else:
            self.fetch_btn.configure(
                bg=FETCH_IDLE_BG,
                fg=FETCH_IDLE_FG,
                disabledforeground=FETCH_IDLE_FG,
                state=tk.DISABLED,
            )
        self._sync_stop_btn()
        self._sync_open_folder_btn()

    # Show Stop under FETCH only while a download is running. Hidden again when FETCH returns.
    def _sync_stop_btn(self) -> None:
        if not hasattr(self, "stop_btn"):
            return
        try:
            if self._busy_download:
                self.stop_btn.grid(row=1, column=0, sticky="ew", pady=(6, 0))
                stopping = self._download_mgr is not None and self._download_mgr.cancel_requested()
                self.stop_btn.configure(state=tk.DISABLED if stopping else tk.NORMAL)
            else:
                self.stop_btn.grid_remove()
        except tk.TclError:
            pass

    # Stop the running FETCH without closing the window. Completed files stay; partials are dropped.
    def _stop_download(self) -> None:
        if not self._busy_download:
            return
        self.downloads._on_cancel()
        self.status_var.set("Stopping the download...")
        self._sync_stop_btn()

    # Reload the Preview avatar from the custom file or the bundled dog.
    def refresh_avatar(self) -> None:
        if not hasattr(self, "avatar_label"):
            return
        path = resolve_avatar_path(self.settings, self.app_data_dir)
        try:
            photo = load_square_photo(path, AVATAR_SIZE)
        except tk.TclError:
            log.warning("Could not load avatar from %s", path)
            return
        self._avatar_photo = photo
        self.avatar_label.configure(image=photo)
        form = getattr(self, "settings_form", None)
        if form is not None and getattr(form, "avatar_preview", None) is not None:
            form._settings_avatar_photo = photo
            form.avatar_preview.configure(image=photo)

    # Toggle Retrieve when the click lands in that column.
    def _on_click(self, event) -> None:
        if self.tree.identify("region", event.x, event.y) != "cell":
            return
        col = self.tree.identify_column(event.x)
        row = self.tree.identify_row(event.y)
        if not row or not col.startswith("#"):
            return
        try:
            col_name = self.tree["columns"][int(col[1:]) - 1]
        except (ValueError, IndexError):
            return
        if col_name == "retrieve":
            self.selected[row] = not self.selected.get(row, False)
            self._rebuild_tree()

    # Toggle the focused row with the space bar.
    def _toggle_focused(self, _event=None) -> None:
        row = self.tree.focus()
        if row:
            self.selected[row] = not self.selected.get(row, False)
            self._rebuild_tree()

    # Check or uncheck every row the search box is currently showing.
    def _set_all(self, value: bool) -> None:
        for src in self._visible():
            self.selected[src.source_id] = value
        self._rebuild_tree()

    # Paint a left-side sort icon on every column. The active column shows up or down.
    def _update_sort_headings(self) -> None:
        for col, label in self._headings.items():
            if col == self._sort_col:
                image = self._sort_icons["asc" if self._sort_asc else "desc"]
            else:
                image = self._sort_icons["none"]
            self.tree.heading(
                col,
                text=label,
                image=image,
                anchor="w",
                command=lambda c=col: self._sort(c),
            )

    # Sort the in-memory rows and refresh the heading arrows.
    def _apply_sort(self) -> None:
        self._rows = sort_preview_rows(self._rows, self._sort_col, ascending=self._sort_asc, selected=self.selected)
        self._update_sort_headings()

    # Column-header click: flip direction, or pick a sensible default for Age and Size.
    def _sort(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_asc = not self._sort_asc
        else:
            self._sort_col = col
            self._sort_asc = col not in ("age", "size")
        self._apply_sort()
        self._rebuild_tree()

    # Download one unresolved ZIP into staging and add its eligible members to the table.
    def _inspect_zip(self, src: SourceFile) -> None:
        try:
            self._start_zip_inspect(src)
        except Exception as exc:
            log.exception("Inspect ZIP click failed")
            self._inspect_busy.discard(src.source_id)
            self.status_var.set(f"Inspect failed: {exc}")
            messagebox.showerror(APP_NAME, f"Inspect failed:\n{exc}", parent=self.root)

    # Begin listing one archive. A click always updates the status line, then lists or shows an error.
    def _start_zip_inspect(self, src: SourceFile) -> None:
        if src.source_id in self._inspect_busy:
            self.status_var.set(f"Already inspecting {src.filename}.")
            return
        if self.client is None:
            self.status_var.set("Inspect failed: sign in to Flow, then refresh Preview.")
            messagebox.showerror(
                APP_NAME,
                "Inspect failed:\nSign in to Flow and refresh Preview, then try Inspect ZIP again.",
                parent=self.root,
            )
            return
        from .settings import effective_max_archive_bytes, effective_max_decompressed_bytes, staging_dir

        self._inspect_busy.add(src.source_id)
        self.status_var.set(f"Inspecting {src.filename}. Downloading the archive so its files can be listed.")
        self.root.update_idletasks()
        staging = staging_dir(self.app_data_dir) / "inspect"
        staging.mkdir(parents=True, exist_ok=True)
        target = staging / f"{src.source_id.replace(':', '_')}.zip"
        limits = ArchiveLimits(
            max_archive_bytes=effective_max_archive_bytes(self.settings.max_archive_bytes),
            max_members=self.settings.max_archive_members,
            max_decompressed_bytes=effective_max_decompressed_bytes(self.settings.max_decompressed_bytes),
            max_compression_ratio=self.settings.max_compression_ratio,
        )

        def worker() -> None:
            try:
                path = self.client.download_attachment_to(src, target)
                members = eligible_payload_members(
                    list_zip_members(path, limits), self.settings.allowed_extensions
                )
                archive_size = path.stat().st_size if path.is_file() else src.size_bytes
                if not archive_size or archive_size <= 0:
                    archive_size = src.size_bytes
                new_files = [
                    SourceFile(
                        source_id=f"{src.source_id}:m:{m.index}",
                        asset=src.asset,
                        version=src.version,
                        filename=m.basename,
                        kind=SourceKind.ZIP_MEMBER,
                        size_bytes=m.file_size,
                        archive_size_bytes=archive_size,
                        attachment_id=src.attachment_id,
                        published_file_id=src.published_file_id,
                        download_url=src.download_url,
                        local_path=str(path),
                        archive_source_id=src.archive_source_id or src.source_id,
                        archive_filename=src.filename,
                        archive_member_name=m.name,
                        archive_member_index=m.index,
                        review_entity_type=src.review_entity_type,
                        review_entity_id=src.review_entity_id,
                    )
                    for m in members
                ]
                self.root.after(0, lambda s=src, p=path, nf=new_files: self._inspect_done(s, p, nf))
            except Exception as exc:
                log.exception("ZIP inspection failed")
                err_msg = str(exc) or exc.__class__.__name__
                self.root.after(0, lambda m=err_msg, s=src: self._inspect_failed(s, m))

        threading.Thread(target=worker, daemon=True).start()

    # Surface an inspect failure on the status line and in a dialog. Never leave the click silent.
    def _inspect_failed(self, src: SourceFile, message: str) -> None:
        self._inspect_busy.discard(src.source_id)
        self.status_var.set(f"Inspect failed: {message}")
        messagebox.showerror(APP_NAME, f"Inspect failed:\n{message}", parent=self.root)

    # Merge manually inspected ZIP members into the table and remember the staged archive.
    def _inspect_done(self, src: SourceFile, path: Path, new_files: list[SourceFile]) -> None:
        self._inspect_busy.discard(src.source_id)
        self._inspected_archives[src.archive_source_id or src.source_id] = path
        if self.preview is not None:
            self.preview.unresolved_archives = [
                u for u in self.preview.unresolved_archives if u.source_id != src.source_id
            ]
            self.preview.files.extend(new_files)
        for item in new_files:
            self._rows.append(item)
            self.selected[item.source_id] = True
        self._planned_names = plan_destination_names(self._rows)
        self._apply_sort()
        self._rebuild_extras()
        self._rebuild_tree()
        self.status_var.set(f"Found {len(new_files)} eligible file(s) in {src.filename}")
        if not new_files:
            allowed = ", ".join(self.settings.allowed_extensions) or ".mb, .spp"
            messagebox.showinfo(
                APP_NAME,
                f"{src.filename} was listed, but it has no files FRIDA can download ({allowed}).",
                parent=self.root,
            )

    # Play the FETCH cue and run the checked files into the embedded Downloads pane. No confirmation dialog.
    def _download(self) -> None:
        if self._scanning or self._busy_download or not self.preview or not self.project:
            return
        chosen = [f for f in self._rows if self.selected.get(f.source_id)]
        if not chosen:
            return
        play_fetch_sound()
        mgr = DownloadManager(self.settings, self.app_data_dir)
        self._download_mgr = mgr
        self._busy_download = True
        self._apply_fetch_style()
        plan = mgr.build_plan(
            self.preview.project,
            self.preview.review_date_label,
            Path(self.preview.destination),
            chosen,
            overwrite_existing=True,
            planned_names=self._planned_names,
        )
        self.downloads.begin(mgr, plan)

        def fetch(source: SourceFile, dest: Path, progress_cb) -> Path:
            return self.client.download_attachment_to(
                source,
                dest,
                progress=progress_cb,
                cancel_check=mgr.cancelled,
            )

        def worker() -> None:
            try:
                summary = mgr.execute(
                    plan,
                    fetch_bytes=fetch,
                    progress=self.downloads.on_progress,
                    inspected_archives=self._inspected_archives,
                )
                self.root.after(0, lambda s=summary: self._download_ok(s))
            except Exception as exc:
                log.exception("Download execution failed")
                err = exc
                self.root.after(0, lambda e=err: self._download_failed(e))

        threading.Thread(target=worker, daemon=True).start()

    # Downloads pane finished a pass. Leave the window up so another FETCH can run.
    def _download_ok(self, summary: DownloadSummary) -> None:
        self.downloads.finished(summary)
        self._busy_download = False
        self._rebuild_tree()
        self.status_var.set(self.downloads.status_var.get())
        self._apply_fetch_style()

    # Keep the main window open and show the download error in the pane.
    def _download_failed(self, exc: Exception) -> None:
        self.downloads.failed(exc)
        self._busy_download = False
        self._update_summary()
        self._apply_fetch_style()
        self.status_var.set("Download failed")
        messagebox.showerror(APP_NAME, f"Download failed:\n{exc}", parent=self.root)


# Desktop entry point: set the Windows app id, theme ttk, center the window, and run the main loop.
# References: main.py, AppController, configure_windows_app_identity(), apply_window_icon().
def run_app(app_data_dir: Optional[Path] = None, *, force_first_run: bool = False) -> None:
    configure_windows_app_identity()
    root = tk.Tk()
    apply_window_icon(root)
    apply_frida_theme(root)
    # A first run, including the installer's --first-run launch, must not search
    # until the wizard saves a project and a reviewer name.
    defer_search = should_run_first_run(load_settings(app_data_dir), forced=force_first_run)
    app = AppController(root, app_data_dir=app_data_dir, defer_file_search=defer_search)
    # Tests build AppController directly. Only the real desktop entry opens the wizard,
    # and only when setup is unfinished or the user passed --first-run.
    if defer_search:
        # Install always passes --first-run. Do not pre-select the previous
        # project and user; Step 4 loads the live lists and prefers the signed-in name.
        root.after(50, lambda: app.open_first_run_wizard(reset_saved_identity=True))
    root.after(300, lambda: (apply_window_icon(root), hide_titlebar_icon(root)))
    root.mainloop()
