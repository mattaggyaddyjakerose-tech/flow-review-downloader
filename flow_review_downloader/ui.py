"""Tkinter/ttk desktop user interface for FRIDA (Flow Review Item Download Assistant).

Purpose:
    Implements the complete graphical workflow:
    - Main launcher window (`AppController`): FRIDA identity header,
      project/reviewer pickers, review date and destination folder controls,
      Autodesk ID sign-in status, read-only schema diagnostics, and "Start
      Daily Review".
    - Modal dialogs (`ProjectPicker`, `ReviewerPicker`, `AutodeskSignInDialog`,
      `SettingsDialog`, `ScanProgress`).
    - Sortable, filterable Preview table (`PreviewWindow`): displays Asset, Age
      (days), Category, Task/Version, Filename, Size, Source, and Retrieve
      checkboxes; supports column sorting with arrows, category filtering,
      manual ZIP inspection, refresh, exclusions/diagnostics view, and instant
      one-click `FETCH` with non-blocking audio cue (`assets/FRIDA_FETCH.wav`).
    - Scrollable per-file Download window (`_TransferRowWidget`,
      `DownloadProgressWindow`): shows one clean row + progress bar per file
      (plus any parent archive) inside a vertical-scrollbar canvas.

Connections:
    - Launched by `main.py` via `run_app()`.
    - Uses `settings.py` for config/secrets, `autodesk_auth.py` for browser
      sign-in, `flow_client.py` for Flow RPCs and Flow Create launch,
      `review_query.py` for read-only scans, `archive_service.py` for manual
      ZIP inspection, and `download_manager.py` for staged downloads.
    - Pure sorting/formatting helpers (`_fmt_size`, `_fmt_age_days`,
      `sort_preview_rows`) and `play_fetch_sound()` are unit-tested under `tests/`.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Optional
from urllib.parse import urlparse

from . import APP_FULL_NAME, APP_NAME, __version__
from .archive_service import ArchiveLimits, eligible_payload_members, list_zip_members
from .autodesk_auth import (
    AutodeskAuthCancelled,
    AutodeskAuthError,
    AutodeskAuthResult,
    normalize_site_url,
    sign_in_with_autodesk_id,
)
from .download_manager import DownloadManager, ProgressCallback
from .filters import FilterConfig
from .flow_client import (
    FlowAuthError,
    FlowError,
    FlowReviewerRequiredError,
    FlowSessionExpiredError,
    LiveFlowClient,
    create_client,
    launch_flow_create,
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
    AppSettings,
    auth_browser_profile_dir,
    clear_session_token,
    has_session_token,
    load_settings,
    save_settings,
    script_api_key_secret_name,
    session_token_secret_name,
    store_secret,
)

log = logging.getLogger(__name__)

# Stable Windows Application User Model ID so the taskbar groups and icons FRIDA separately from pythonw.exe.
APP_USER_MODEL_ID = "Autodesk.FRIDA.1.0"


# Locate the bundled multi-size Windows icon (`assets/FRIDA.ico`) relative to the package root.
def icon_path() -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / "FRIDA.ico"


# Locate the bundled 256x256 PNG icon (`assets/FRIDA.png`) for Tkinter `iconphoto` support.
def icon_png_path() -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / "FRIDA.png"


# Locate the bundled FETCH sound effect (`assets/FRIDA_FETCH.wav`) for non-blocking Windows playback.
def fetch_sound_path() -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / "FRIDA_FETCH.wav"


# Play the bundled FETCH sound asynchronously without blocking downloads or raising on audio errors.
# References: fetch_sound_path(), PreviewWindow._download().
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
# References: run_app(), create_shortcut.ps1, standalone/FRIDA/Install.ps1.
def configure_windows_app_identity() -> None:
    """So the taskbar uses FRIDA's identity/icon instead of pythonw.exe."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception as exc:
        log.warning("Could not set AppUserModelID: %s", exc)


# Apply both FRIDA.png (`iconphoto`) and multi-size FRIDA.ico (`iconbitmap`) to Tk windows for crisp taskbar/titlebar icons.
# References: icon_path(), icon_png_path(), AppController, PreviewWindow, DownloadProgressWindow.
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


# Main application controller owning root Tk state, active FlowClient, settings, and window lifecycle.
# References: settings.load_settings(), flow_client.create_client(), review_query.ReviewQueryService.
class AppController:
    # Initialize persisted settings, Flow client, main window widgets, and deferred startup check.
    def __init__(self, root: tk.Tk, app_data_dir: Optional[Path] = None) -> None:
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

        self.root.title(f"{APP_NAME} {__version__}")
        self.root.minsize(640, 360)
        apply_window_icon(self.root)

        self._build_main()
        self.root.after(100, self._startup)

    # --- main window ----------------------------------------------------------

    # Construct the main launcher layout: FRIDA header, project/reviewer selectors, date/destination, and actions.
    def _build_main(self) -> None:
        pad = {"padx": 8, "pady": 4}
        header = ttk.Frame(self.root)
        header.pack(fill=tk.X, padx=8, pady=(8, 2))
        ttk.Label(header, text=APP_NAME, font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT)
        subtitle = APP_FULL_NAME[len(APP_NAME) :].strip()
        ttk.Label(header, text=subtitle, foreground="#555").pack(side=tk.LEFT, padx=(6, 0))

        top = ttk.Frame(self.root)
        top.pack(fill=tk.X, **pad)

        self.project_btn = ttk.Button(top, text="Project…", command=self._on_project)
        self.project_btn.pack(side=tk.LEFT)
        self.project_var = tk.StringVar(value="(no project)")
        ttk.Label(top, textvariable=self.project_var).pack(side=tk.LEFT, padx=8)

        self.demo_var = tk.StringVar(value="")
        self.mode_label = ttk.Label(top, textvariable=self.demo_var, foreground="#a60")
        self.mode_label.pack(side=tk.RIGHT)

        self.sign_in_btn = ttk.Button(
            top,
            text="Sign in with Autodesk ID…",
            command=self._sign_in_autodesk,
        )
        # Shown dynamically in Live mode when session is missing or expired.

        body = ttk.Frame(self.root)
        body.pack(fill=tk.BOTH, expand=True, **pad)
        body.columnconfigure(1, weight=1)

        self.reviewer_var = tk.StringVar(value="(no reviewer)")
        self.date_var = tk.StringVar(value=format_review_date(date.today()))
        self.dest_var = tk.StringVar(value=self.settings.output_root or "(choose destination root)")
        self.status_var = tk.StringVar(value="Ready")

        ttk.Button(body, text="Reviewer…", command=self._on_reviewer).grid(
            row=0, column=0, sticky=tk.W, pady=2
        )
        ttk.Label(body, textvariable=self.reviewer_var).grid(
            row=0, column=1, columnspan=2, sticky=tk.W, padx=8
        )

        ttk.Label(body, text="Review date (DDMonYYYY):").grid(row=1, column=0, sticky=tk.W, pady=2)
        self.date_entry = ttk.Entry(body, textvariable=self.date_var, width=16)
        self.date_entry.grid(row=1, column=1, sticky=tk.W)
        self.date_entry.bind("<FocusOut>", lambda _e: self._refresh_dest_preview())
        self.date_entry.bind("<Return>", lambda _e: self._refresh_dest_preview())
        ttk.Button(body, text="Today", command=self._set_today).grid(row=1, column=2, sticky=tk.W)

        ttk.Label(body, text="Destination root:").grid(row=2, column=0, sticky=tk.NW, pady=2)
        ttk.Label(body, textvariable=self.dest_var, wraplength=420).grid(
            row=2, column=1, sticky=tk.W, padx=8
        )
        ttk.Button(body, text="Browse…", command=self._browse_destination).grid(
            row=2, column=2, sticky=tk.W
        )

        self.overdue_var = tk.BooleanVar(value=self.settings.include_overdue)
        ttk.Checkbutton(
            body,
            text="Include all pending reviews (including earlier days)",
            variable=self.overdue_var,
        ).grid(row=3, column=0, columnspan=3, sticky=tk.W, pady=4)

        btns = ttk.Frame(self.root)
        btns.pack(fill=tk.X, **pad)
        ttk.Button(btns, text="Settings", command=self._open_settings).pack(side=tk.LEFT)
        ttk.Button(btns, text="Diagnostics", command=self._run_diagnostics).pack(side=tk.LEFT, padx=4)
        self.start_btn = ttk.Button(btns, text="Start", command=self._on_start)
        self.start_btn.pack(side=tk.RIGHT)

        ttk.Label(self.root, textvariable=self.status_var).pack(fill=tk.X, padx=8, pady=4)

    # Update the top-right Demo/Live connection badge and show/hide the quick Autodesk ID Sign-In button.
    def _refresh_mode_badge(self, session_needs_signin: bool = False) -> None:
        if self.settings.demo_mode:
            self.demo_var.set("DEMO MODE (sample data)")
            self.mode_label.configure(foreground="#a60")
            self.sign_in_btn.pack_forget()
            return
        site = (self.settings.site_url or "").strip()
        if not site:
            self.demo_var.set("LIVE (not configured — open Settings)")
            self.mode_label.configure(foreground="#b00")
            self.sign_in_btn.pack_forget()
            return
        host = urlparse(site if "://" in site else "https://" + site).hostname or site
        method = (self.settings.auth_method or "session").strip().lower()
        needs_btn = False
        if method == "session":
            if session_needs_signin or not has_session_token(site):
                self.demo_var.set(f"LIVE — {host} (not signed in)")
                self.mode_label.configure(foreground="#b00")
                needs_btn = True
            else:
                who = self.settings.signed_in_user_name or self.settings.user_login
                suffix = f" ({who})" if who else ""
                self.demo_var.set(f"LIVE — {host}{suffix}")
                self.mode_label.configure(foreground="#060")
        else:
            self.demo_var.set(f"LIVE — {host}")
            self.mode_label.configure(foreground="#060")

        if needs_btn:
            self.sign_in_btn.pack(side=tk.RIGHT, padx=(0, 8))
        else:
            self.sign_in_btn.pack_forget()

    # Run initial non-blocking connection check, restore saved project/reviewer, and prompt for destination root.
    def _startup(self) -> None:
        self._refresh_mode_badge()

        # In live mode without a configured site yet, don't loop on auth errors at startup.
        if not self.settings.demo_mode and not (self.settings.site_url or "").strip():
            self.project = None
            self.reviewer = None
            self.project_var.set("(configure Flow in Settings)")
            self.reviewer_var.set("(configure Flow in Settings)")
            self.status_var.set("Live mode: open Settings to enter your Flow URL and sign in with Autodesk ID")
            self._refresh_dest_preview()
            return

        connected = False
        try:
            self.reviewer = self.client.connect()
            self._set_reviewer_label(self.reviewer)
            connected = True
            self._refresh_mode_badge(session_needs_signin=False)
        except FlowReviewerRequiredError as exc:
            self.reviewer = None
            self.reviewer_var.set("(click Reviewer… to select)")
            self.status_var.set(str(exc))
            connected = True
            self._refresh_mode_badge(session_needs_signin=False)
        except FlowSessionExpiredError as exc:
            self.reviewer = None
            self.reviewer_var.set("(click Sign in with Autodesk ID…)")
            self.status_var.set(str(exc))
            self._refresh_mode_badge(session_needs_signin=True)
        except Exception as exc:
            self.reviewer = None
            self.reviewer_var.set("(not connected — check Settings)")
            self.status_var.set(f"Auth: {exc}")

        if connected:
            if self.settings.project_id:
                try:
                    proj = self.client.get_project(self.settings.project_id)
                except Exception:
                    proj = None
                if proj is None:
                    self.settings.project_id = None
                    self.settings.project_name = ""
                    save_settings(self.settings, self.app_data_dir)
                    self.project = None
                    self.project_var.set("(click Project… to select)")
                    self._on_project()
                else:
                    self.project = proj
                    self.project_var.set(f"{proj.name} (id {proj.id})")
            else:
                self._on_project()
        else:
            self.project = None
            self.project_var.set("(not connected)")

        if not self.settings.output_root:
            self._browse_destination(required=True)

        self._refresh_dest_preview()

    # Open AutodeskSignInDialog, save the captured session and matched reviewer, and reconnect the Flow client.
    def _sign_in_autodesk(self) -> bool:
        """Summon Autodesk ID browser sign-in for the configured Flow site."""
        site = (self.settings.site_url or "").strip()
        if not site:
            messagebox.showinfo(
                APP_NAME,
                "Enter your Flow site URL in Settings first, then click 'Sign in with Autodesk ID'.",
            )
            self._open_settings()
            return False

        dlg = AutodeskSignInDialog(
            self.root,
            site_url=site,
            app_data_dir=self.app_data_dir,
        )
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

        if matched_user and not self.settings.reviewer_id:
            self.settings.reviewer_id = matched_user.id
            self.settings.reviewer_name = matched_user.name

        save_settings(self.settings, self.app_data_dir)
        self.client = create_client(self.settings)
        self._refresh_mode_badge(session_needs_signin=False)

        try:
            self.reviewer = self.client.connect()
            self._set_reviewer_label(self.reviewer)
        except FlowReviewerRequiredError:
            self.reviewer = None
            self.reviewer_var.set("(click Reviewer… to select)")
        except Exception as exc:
            self.status_var.set(f"Signed in, but connection check failed: {exc}")
            return False

        if self.settings.project_id:
            try:
                self.project = self.client.get_project(self.settings.project_id)
            except Exception:
                self.project = None
        if self.project:
            self.project_var.set(f"{self.project.name} (id {self.project.id})")
        else:
            self.project_var.set("(click Project… to select)")

        who = self.settings.signed_in_user_name or (self.reviewer.name if self.reviewer else "")
        self.status_var.set(
            f"Signed in with Autodesk ID{f' as {who}' if who else ''}"
        )
        return True

    # Format and display the active reviewer's name and login in the main window.
    def _set_reviewer_label(self, reviewer: Optional[ReviewerInfo]) -> None:
        if not reviewer:
            self.reviewer_var.set("(no reviewer)")
            return
        label = reviewer.name or f"id {reviewer.id}"
        if reviewer.login:
            label = f"{label} ({reviewer.login})"
        self.reviewer_var.set(label)

    # Reset the Review Date entry to today's DDMonYYYY label and refresh the destination folder preview.
    def _set_today(self) -> None:
        self.date_var.set(format_review_date(date.today()))
        self._refresh_dest_preview()

    # Parse the user-entered DDMonYYYY date label into a Python date (raises ValueError on invalid format).
    def _parse_date(self) -> date:
        from .paths import parse_review_date_label

        return parse_review_date_label(self.date_var.get().strip())

    # Compute and show the full destination path (`<output_root>/<DDMonYYYY>`) for the current review date.
    def _refresh_dest_preview(self) -> None:
        root = self.settings.output_root
        if not root:
            self.dest_var.set("(choose destination root)")
            return
        try:
            d = self._parse_date()
            path = resolve_review_destination(root, d)
            self.dest_var.set(str(path))
        except Exception:
            self.dest_var.set(root)

    # Open a directory chooser to set or update the parent output root where dated review folders are created.
    def _browse_destination(self, required: bool = False) -> None:
        if self._busy_download:
            messagebox.showinfo(APP_NAME, "Cannot change destination while a download is in progress.")
            return
        initial = self.settings.output_root or str(Path.home() / "Documents")
        path = filedialog.askdirectory(
            title="Choose destination root for review folders",
            initialdir=initial if Path(initial).exists() else None,
        )
        if not path:
            if required and not self.settings.output_root:
                messagebox.showwarning(APP_NAME, "A destination root is required before downloading.")
            return
        self.settings.output_root = path
        save_settings(self.settings, self.app_data_dir)
        self._refresh_dest_preview()
        self.status_var.set("Destination root updated")

    # Fetch accessible Flow projects and open ProjectPicker; handle expired sessions by offering Autodesk ID sign-in.
    def _on_project(self) -> None:
        if self._busy_download:
            messagebox.showinfo(APP_NAME, "Cannot switch project while a download is in progress.")
            return
        try:
            projects = self.client.list_projects()
        except FlowSessionExpiredError as exc:
            self._refresh_mode_badge(session_needs_signin=True)
            if not self.settings.demo_mode and (self.settings.site_url or "").strip():
                if messagebox.askyesno(
                    APP_NAME,
                    f"{exc}\n\nSign in with Autodesk ID now?",
                ):
                    if self._sign_in_autodesk():
                        self._on_project()
                return
            if messagebox.askyesno(
                APP_NAME,
                f"{exc}\n\nOpen Settings to configure your Flow site and sign in?",
            ):
                self._open_settings()
            return
        except FlowAuthError as exc:
            if not self.settings.demo_mode and messagebox.askyesno(
                APP_NAME,
                f"Could not connect to Flow to list projects:\n{exc}\n\n"
                "Open Settings to configure your Flow site and sign in?",
            ):
                self._open_settings()
            else:
                messagebox.showerror(APP_NAME, f"Could not list projects:\n{exc}")
            return
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not list projects:\n{exc}")
            return
        if not projects:
            messagebox.showwarning(
                APP_NAME,
                "No projects were returned for this account.\n"
                "In DEMO MODE only sample projects appear. Turn off Demo mode in Settings "
                "and sign in with Autodesk ID for studio projects.",
            )
            return
        picker = ProjectPicker(
            self.root, projects, self.project, demo_mode=self.settings.demo_mode
        )
        self.root.wait_window(picker)
        if picker.cleared:
            self.project = None
            self.settings.project_id = None
            self.settings.project_name = ""
            save_settings(self.settings, self.app_data_dir)
            self.project_var.set("(no project)")
            self.preview = None
            self.status_var.set("Project cleared - previous preview invalidated")
            return
        if picker.selected:
            self.project = picker.selected
            self.settings.project_id = picker.selected.id
            self.settings.project_name = picker.selected.name
            save_settings(self.settings, self.app_data_dir)
            self.project_var.set(f"{picker.selected.name} (id {picker.selected.id})")
            self.preview = None
            self.status_var.set("Project updated - previous preview invalidated")

    # Fetch active Flow HumanUsers and open ReviewerPicker; persist the chosen reviewer and invalidate stale preview.
    def _on_reviewer(self) -> None:
        if self._busy_download:
            messagebox.showinfo(APP_NAME, "Cannot switch reviewer while a download is in progress.")
            return
        try:
            reviewers = self.client.list_reviewers()
        except FlowSessionExpiredError as exc:
            self._refresh_mode_badge(session_needs_signin=True)
            if not self.settings.demo_mode and (self.settings.site_url or "").strip():
                if messagebox.askyesno(
                    APP_NAME,
                    f"{exc}\n\nSign in with Autodesk ID now?",
                ):
                    if self._sign_in_autodesk():
                        self._on_reviewer()
                return
            if messagebox.askyesno(
                APP_NAME,
                f"{exc}\n\nOpen Settings to configure your Flow site and sign in?",
            ):
                self._open_settings()
            return
        except FlowAuthError as exc:
            if not self.settings.demo_mode and messagebox.askyesno(
                APP_NAME,
                f"Could not connect to Flow to list reviewers:\n{exc}\n\n"
                "Open Settings to configure your Flow site and sign in?",
            ):
                self._open_settings()
            else:
                messagebox.showerror(APP_NAME, f"Could not list reviewers:\n{exc}")
            return
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Could not list reviewers:\n{exc}")
            return
        if not reviewers:
            messagebox.showwarning(APP_NAME, "No active HumanUser reviewers were returned.")
            return
        picker = ReviewerPicker(
            self.root, reviewers, self.reviewer, demo_mode=self.settings.demo_mode
        )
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
        self.status_var.set("Reviewer updated - previous preview invalidated")

    # Open SettingsDialog, clear cross-mode IDs if Live/Demo toggled, save settings, and verify the new connection.
    def _open_settings(self, first_run: bool = False) -> None:
        was_demo = self.settings.demo_mode
        dlg = SettingsDialog(
            self.root,
            self.settings,
            first_run=first_run,
            app_data_dir=self.app_data_dir,
        )
        self.root.wait_window(dlg)
        if not dlg.result:
            return

        self.settings = dlg.result
        switched_mode = was_demo != self.settings.demo_mode
        if switched_mode:
            # Clear stale IDs from the other mode so Demo projects/reviewers never bleed into Live.
            self.project = None
            self.reviewer = None
            self.preview = None
            self.settings.project_id = None
            self.settings.project_name = ""
            if was_demo and not self.settings.demo_mode:
                if self.settings.reviewer_id in (42, 43, 44):
                    self.settings.reviewer_id = None
                    self.settings.reviewer_name = ""
            else:
                self.settings.reviewer_id = None
                self.settings.reviewer_name = ""
            self.project_var.set("(no project)")
            self.reviewer_var.set("(no reviewer)")

        save_settings(self.settings, self.app_data_dir)
        self.client = create_client(self.settings)
        self.overdue_var.set(self.settings.include_overdue)
        self._refresh_mode_badge()
        self._refresh_dest_preview()

        connected = False
        try:
            self.reviewer = self.client.connect()
            self._set_reviewer_label(self.reviewer)
            if self.reviewer:
                self.settings.reviewer_id = self.reviewer.id
                self.settings.reviewer_name = self.reviewer.name
                save_settings(self.settings, self.app_data_dir)
            connected = True
            self._refresh_mode_badge(session_needs_signin=False)
            self.status_var.set(
                "DEMO MODE active" if self.settings.demo_mode else "Connected to live Flow"
            )
        except FlowReviewerRequiredError as exc:
            self.reviewer = None
            self.reviewer_var.set("(click Reviewer… to select)")
            self.status_var.set(str(exc))
            connected = True
            self._refresh_mode_badge(session_needs_signin=False)
        except FlowSessionExpiredError as exc:
            self.reviewer = None
            self.reviewer_var.set("(click Sign in with Autodesk ID…)")
            self.project = None
            self.project_var.set("(not connected)")
            self._refresh_mode_badge(session_needs_signin=True)
            self.status_var.set(str(exc))
            if messagebox.askyesno(
                APP_NAME,
                f"Settings saved, but you are not signed in yet.\n\nSign in with Autodesk ID now?",
            ):
                self._sign_in_autodesk()
            return
        except Exception as exc:
            self.reviewer = None
            self.reviewer_var.set("(not connected — check Settings)")
            self.project = None
            self.project_var.set("(not connected)")
            self.status_var.set(f"Auth: {exc}")
            messagebox.showerror(
                APP_NAME,
                f"Settings saved, but Flow connection failed:\n\n{exc}",
            )
            return

        if connected:
            if self.settings.project_id:
                try:
                    self.project = self.client.get_project(self.settings.project_id)
                except Exception:
                    self.project = None
                if self.project:
                    self.project_var.set(f"{self.project.name} (id {self.project.id})")
                else:
                    self.settings.project_id = None
                    self.settings.project_name = ""
                    self.project_var.set("(click Project… to select)")
            else:
                self.project_var.set("(click Project… to select)")
            if switched_mode and not self.settings.demo_mode:
                if self.reviewer:
                    messagebox.showinfo(
                        APP_NAME,
                        f"Connected to live Flow as {self.reviewer.name}!\n\n"
                        "Now click 'Project…' to choose your Flow project.",
                    )
                else:
                    messagebox.showinfo(
                        APP_NAME,
                        "Connected to live Flow!\n\n"
                        "Now click 'Project…' and 'Reviewer…' to select your Flow project and user.",
                    )

    # Run read-only ShotGrid schema and auth diagnostics and display the summary in a popup dialog.
    def _run_diagnostics(self) -> None:
        try:
            diag = self.client.discover_schema()
        except Exception as exc:
            messagebox.showerror(APP_NAME, str(exc))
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
        messagebox.showinfo("Diagnostics (read-only)", "\n".join(lines))

    # Validate selections and launch ReviewQueryService on a background thread with a cancellable ScanProgress modal.
    def _on_start(self) -> None:
        if not self.project:
            messagebox.showwarning(APP_NAME, "Select a project first.")
            self._on_project()
            return
        if not self.settings.output_root:
            messagebox.showwarning(APP_NAME, "Choose an output root in Settings.")
            self._open_settings()
            return
        if not self.reviewer:
            try:
                self.reviewer = self.client.connect()
                self._set_reviewer_label(self.reviewer)
            except FlowReviewerRequiredError:
                messagebox.showwarning(APP_NAME, "Select a reviewer first.")
                self._on_reviewer()
                return
            except FlowSessionExpiredError as exc:
                self._refresh_mode_badge(session_needs_signin=True)
                if not self.settings.demo_mode and (self.settings.site_url or "").strip():
                    if messagebox.askyesno(
                        APP_NAME, f"{exc}\n\nSign in with Autodesk ID now?"
                    ):
                        if self._sign_in_autodesk():
                            self._on_start()
                    return
                messagebox.showerror(APP_NAME, f"Authentication failed:\n{exc}")
                return
            except Exception as exc:
                messagebox.showerror(APP_NAME, f"Authentication failed:\n{exc}")
                return
        try:
            review_day = self._parse_date()
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Invalid review date:\n{exc}")
            return

        self.settings.include_overdue = bool(self.overdue_var.get())
        save_settings(self.settings, self.app_data_dir)

        self._scan_cancel.clear()
        self.start_btn.configure(state=tk.DISABLED)
        self.status_var.set("Scanning ShotGrid review queue (read-only)…")
        progress = ScanProgress(self.root, cancel_cb=self._scan_cancel.set)

        def worker() -> None:
            try:
                svc = ReviewQueryService(self.client, self.settings)
                result = svc.run(
                    self.project,  # type: ignore[arg-type]
                    self.reviewer,  # type: ignore[arg-type]
                    review_day,
                    Path(self.settings.output_root),
                    cancel_check=self._scan_cancel.is_set,
                )
                self.root.after(0, lambda r=result: self._scan_done(r, progress))
            except Exception as exc:
                log.exception("Review queue scan failed")
                err = exc
                self.root.after(0, lambda e=err: self._scan_failed(e, progress))

        threading.Thread(target=worker, daemon=True).start()

    # Close ScanProgress on the UI thread, update main status, and open PreviewWindow with the discovered files.
    def _scan_done(self, result: PreviewResult, progress: "ScanProgress") -> None:
        try:
            progress.destroy()
        except tk.TclError:
            pass
        self.start_btn.configure(state=tk.NORMAL)
        self.preview = result
        self.status_var.set(
            f"Preview ready: {len(result.files)} eligible, "
            f"{len(result.unresolved_archives)} unresolved ZIPs, "
            f"{len(result.exclusions)} excluded"
        )
        PreviewWindow(self, result)

    # Close ScanProgress on scan error, prompting for Autodesk ID re-auth when the Flow session expired.
    def _scan_failed(self, exc: Exception, progress: "ScanProgress") -> None:
        try:
            progress.destroy()
        except tk.TclError:
            pass
        self.start_btn.configure(state=tk.NORMAL)
        self.status_var.set("Scan failed")
        if isinstance(exc, FlowSessionExpiredError):
            self._refresh_mode_badge(session_needs_signin=True)
            if not self.settings.demo_mode and (self.settings.site_url or "").strip():
                if messagebox.askyesno(
                    APP_NAME, f"{exc}\n\nSign in with Autodesk ID now?"
                ):
                    if self._sign_in_autodesk():
                        self._on_start()
                return
        messagebox.showerror(APP_NAME, f"Scan failed:\n{exc}")


# Modal searchable picker for choosing (or clearing) the active Flow Project.
# References: AppController._on_project(), flow_client.FlowClient.list_projects().
class ProjectPicker(tk.Toplevel):
    # Build filter box, project list, and Select / Clear / Cancel controls.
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
        self.geometry("480x420")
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

    # Filter the project list by substring match on name, id, or code and keep the current selection visible.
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

    # Confirm the highlighted project and close ProjectPicker.
    def _ok(self) -> None:
        sel = self.listbox.curselection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Highlight a project, then click Select (or double-click).")
            return
        self.selected = self._visible[sel[0]]
        self.destroy()

    # Clear the saved project selection so the user can choose fresh later.
    def _clear(self) -> None:
        self.cleared = True
        self.destroy()


# Modal searchable picker for choosing the active Flow HumanUser reviewer.
# References: AppController._on_reviewer(), flow_client.FlowClient.list_reviewers().
class ReviewerPicker(tk.Toplevel):
    # Build filter box, active user list, and Select / Cancel controls.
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
        self.geometry("480x420")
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

    # Confirm the highlighted reviewer and close ReviewerPicker.
    def _ok(self) -> None:
        sel = self.listbox.curselection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Highlight a reviewer, then click Select (or double-click).")
            return
        self.selected = self._visible[sel[0]]
        self.destroy()


# Modal dialog driving interactive Autodesk ID browser sign-in on a background thread.
# References: autodesk_auth.sign_in_with_autodesk_id(), settings.store_secret().
class AutodeskSignInDialog(tk.Toplevel):
    """Modal dialog that summons Autodesk ID browser login and captures a Flow session."""

    # Set up status text, indeterminate progress bar, reopen-browser button, and launch auth worker.
    def __init__(
        self,
        master,
        site_url: str,
        app_data_dir: Optional[Path] = None,
    ) -> None:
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
        self.geometry("460x210")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        body = ttk.Frame(self)
        body.pack(fill=tk.BOTH, expand=True, padx=14, pady=12)

        host = urlparse(
            site_url if "://" in site_url else "https://" + site_url
        ).hostname or site_url
        ttk.Label(
            body,
            text=f"Flow site: {host}",
            font=("TkDefaultFont", 10, "bold"),
        ).pack(anchor=tk.W)

        self.status_var = tk.StringVar(value="Starting Autodesk ID sign-in…")
        ttk.Label(body, textvariable=self.status_var, wraplength=420).pack(
            anchor=tk.W, pady=(8, 8)
        )

        self.pb = ttk.Progressbar(body, mode="indeterminate")
        self.pb.pack(fill=tk.X, pady=(0, 10))
        self.pb.start(12)

        btns = ttk.Frame(body)
        btns.pack(fill=tk.X, side=tk.BOTTOM)
        self.reopen_btn = ttk.Button(
            btns,
            text="Open Browser Again",
            command=self._reopen_browser,
            state=tk.DISABLED,
        )
        self.reopen_btn.pack(side=tk.LEFT)
        ttk.Button(btns, text="Cancel", command=self._on_cancel).pack(side=tk.RIGHT)

        threading.Thread(target=self._worker, daemon=True).start()

    # Schedule a UI callback onto the Tk main thread only while the dialog is still open.
    def _safe_after(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        try:
            self.after(0, fn)
        except tk.TclError:
            pass

    # Re-open the Autodesk ID sign-in URL in the default browser if the user closed the first tab.
    def _reopen_browser(self) -> None:
        if self._approve_url:
            try:
                webbrowser.open(self._approve_url, new=2)
            except Exception as exc:
                messagebox.showerror(APP_NAME, f"Could not open browser:\n{exc}", parent=self)

    # Signal the background auth thread to cancel and close AutodeskSignInDialog.
    def _on_cancel(self) -> None:
        self._cancel.set()
        self._closed = True
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self.destroy()

    # Background worker: run sign_in_with_autodesk_id(), verify the session via LiveFlowClient, and persist the token.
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
            on_status("Verifying Autodesk Flow session…")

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

            store_secret(
                session_token_secret_name(result.site_url),
                result.session_token,
            )
            self._safe_after(lambda: self._finish_ok(result, matched))
        except AutodeskAuthCancelled:
            self._safe_after(self._finish_cancelled)
        except Exception as exc:
            err_text = str(exc)
            self._safe_after(lambda: self._finish_error(err_text))

    # Store the verified AutodeskAuthResult + matched ReviewerInfo and close the dialog cleanly.
    def _finish_ok(
        self, result: AutodeskAuthResult, matched: Optional[ReviewerInfo]
    ) -> None:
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

    # Close AutodeskSignInDialog quietly when the user cancels browser sign-in.
    def _finish_cancelled(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self.destroy()

    # Display a readable sign-in error popup and close AutodeskSignInDialog.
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


# Modal Settings dialog configuring Live/Demo mode, Flow URL, Autodesk ID or Script auth, and queue rules.
# References: settings.AppSettings, AutodeskSignInDialog, flow_client.LiveFlowClient.test_connection().
class SettingsDialog(tk.Toplevel):
    # Construct all settings controls from a cloned copy of AppSettings so Cancel leaves state untouched.
    def __init__(
        self,
        master,
        settings: AppSettings,
        first_run: bool = False,
        app_data_dir: Optional[Path] = None,
    ) -> None:
        super().__init__(master)
        self.title("Settings" + (" — first run" if first_run else ""))
        self.result: Optional[AppSettings] = None
        self._app_data_dir = app_data_dir
        apply_window_icon(self)
        self.geometry("640x610")
        self.transient(master)
        self.grab_set()

        from dataclasses import replace

        self._settings = replace(settings)
        self._settings.queue = replace(settings.queue)

        frm = ttk.Frame(self)
        frm.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)
        frm.columnconfigure(1, weight=1)

        self.demo_var = tk.BooleanVar(value=settings.demo_mode)
        ttk.Checkbutton(
            frm,
            text="Demo mode (sample data — no Flow account required)",
            variable=self.demo_var,
            command=self._sync_auth_ui,
        ).grid(row=0, column=0, columnspan=3, sticky=tk.W, pady=(0, 6))

        ttk.Label(frm, text="Flow site URL:").grid(row=1, column=0, sticky=tk.W, pady=2)
        self.site_var = tk.StringVar(value=settings.site_url)
        self.site_entry = ttk.Entry(frm, textvariable=self.site_var, width=48)
        self.site_entry.grid(row=1, column=1, columnspan=2, sticky=tk.EW, pady=2)
        self.site_var.trace_add("write", lambda *_: self._refresh_session_status())

        # --- Authentication section ---
        auth_box = ttk.LabelFrame(frm, text="Authentication")
        auth_box.grid(row=2, column=0, columnspan=3, sticky=tk.EW, pady=(6, 6))
        auth_box.columnconfigure(1, weight=1)

        initial_auth = (settings.auth_method or "session").strip().lower()
        if initial_auth != "script":
            initial_auth = "session"
        self.auth_var = tk.StringVar(value=initial_auth)

        radio_row = ttk.Frame(auth_box)
        radio_row.grid(row=0, column=0, columnspan=3, sticky=tk.W, padx=8, pady=(6, 4))
        self.radio_autodesk = ttk.Radiobutton(
            radio_row,
            text="Autodesk ID (Recommended — browser sign-in)",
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

        # Autodesk ID panel (no manual login/email/password inputs!)
        self.autodesk_frame = ttk.Frame(auth_box)
        self.autodesk_frame.grid(row=1, column=0, columnspan=3, sticky=tk.EW, padx=8, pady=(2, 8))
        self.session_status_var = tk.StringVar(value="")
        self.session_status_label = ttk.Label(
            self.autodesk_frame, textvariable=self.session_status_var
        )
        self.session_status_label.pack(anchor=tk.W, pady=(0, 6))

        adsk_btns = ttk.Frame(self.autodesk_frame)
        adsk_btns.pack(fill=tk.X)
        self.signin_btn = ttk.Button(
            adsk_btns,
            text="Sign in with Autodesk ID…",
            command=self._on_sign_in_autodesk,
        )
        self.signin_btn.pack(side=tk.LEFT)
        self.signout_btn = ttk.Button(
            adsk_btns,
            text="Sign Out",
            command=self._on_sign_out_autodesk,
        )
        self.signout_btn.pack(side=tk.LEFT, padx=(8, 0))

        ttk.Label(
            self.autodesk_frame,
            text=(
                "Opens Autodesk ID in your browser to authenticate a session — "
                "no login, email, or Personal Access Token needed here."
            ),
            foreground="#555",
            wraplength=560,
        ).pack(anchor=tk.W, pady=(6, 0))

        # Script API Key panel (admin / headless only)
        self.script_frame = ttk.Frame(auth_box)
        self.script_frame.grid(row=1, column=0, columnspan=3, sticky=tk.EW, padx=8, pady=(2, 8))
        self.script_frame.columnconfigure(1, weight=1)
        ttk.Label(self.script_frame, text="Script name:").grid(
            row=0, column=0, sticky=tk.W, pady=2
        )
        self.script_name_var = tk.StringVar(value=settings.script_name)
        self.script_name_entry = ttk.Entry(
            self.script_frame, textvariable=self.script_name_var, width=30
        )
        self.script_name_entry.grid(row=0, column=1, sticky=tk.EW, padx=(6, 0), pady=2)

        ttk.Label(self.script_frame, text="Script API key:").grid(
            row=1, column=0, sticky=tk.W, pady=2
        )
        self.script_key_var = tk.StringVar(value="")
        self.script_key_entry = ttk.Entry(
            self.script_frame, textvariable=self.script_key_var, show="*", width=30
        )
        self.script_key_entry.grid(row=1, column=1, sticky=tk.EW, padx=(6, 0), pady=2)
        ttk.Label(self.script_frame, text="(stored in OS keyring, blank to keep)").grid(
            row=1, column=2, sticky=tk.W, padx=(6, 0)
        )

        # --- General & Queue settings ---
        ttk.Label(frm, text="Output root:").grid(row=3, column=0, sticky=tk.W, pady=2)
        self.out_var = tk.StringVar(value=settings.output_root)
        ttk.Entry(frm, textvariable=self.out_var, width=40).grid(
            row=3, column=1, sticky=tk.EW, pady=2
        )
        ttk.Button(frm, text="Browse…", command=self._browse_out).grid(
            row=3, column=2, sticky=tk.W, padx=(6, 0)
        )

        ttk.Label(frm, text="Timezone:").grid(row=4, column=0, sticky=tk.W, pady=2)
        self.tz_var = tk.StringVar(value=settings.timezone)
        ttk.Entry(frm, textvariable=self.tz_var, width=24).grid(
            row=4, column=1, sticky=tk.W, pady=2
        )

        self.skip_zip_var = tk.BooleanVar(value=settings.skip_unresolved_zips)
        ttk.Checkbutton(
            frm,
            text="Strict: skip unresolved ZIPs entirely (no inspection downloads)",
            variable=self.skip_zip_var,
        ).grid(row=5, column=0, columnspan=3, sticky=tk.W, pady=2)

        self.props_var = tk.BooleanVar(value=settings.treat_props_as_items)
        ttk.Checkbutton(
            frm,
            text="Treat Prop/Props as Items (only if verified for this project)",
            variable=self.props_var,
        ).grid(row=6, column=0, columnspan=3, sticky=tk.W, pady=2)

        ttk.Label(frm, text="Pending status codes (comma-separated):").grid(
            row=8, column=0, sticky=tk.W, pady=2
        )
        self.status_var = tk.StringVar(value=",".join(settings.queue.pending_statuses))
        ttk.Entry(frm, textvariable=self.status_var, width=40).grid(
            row=8, column=1, columnspan=2, sticky=tk.EW, pady=2
        )

        ttk.Label(frm, text="Reviewer field:").grid(row=9, column=0, sticky=tk.W, pady=2)
        self.rev_field_var = tk.StringVar(value=settings.queue.reviewer_field)
        ttk.Entry(frm, textvariable=self.rev_field_var, width=32).grid(
            row=9, column=1, sticky=tk.W, pady=2
        )

        ttk.Label(frm, text="Due date field:").grid(row=10, column=0, sticky=tk.W, pady=2)
        self.due_field_var = tk.StringVar(value=settings.queue.due_date_field)
        ttk.Entry(frm, textvariable=self.due_field_var, width=32).grid(
            row=10, column=1, sticky=tk.W, pady=2
        )

        btns = ttk.Frame(self)
        btns.pack(fill=tk.X, padx=10, pady=8)
        self.test_btn = ttk.Button(btns, text="Test Connection", command=self._test_connection)
        self.test_btn.pack(side=tk.LEFT)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT)
        ttk.Button(btns, text="Save", command=self._save).pack(side=tk.RIGHT, padx=4)

        if first_run:
            ttk.Label(
                self,
                text="First run: choose an output folder. Demo mode is on by default.",
                wraplength=580,
            ).pack(padx=10, pady=4)

        self._sync_auth_ui()

    # Update the Autodesk ID sign-in status label and enable/disable Sign In and Sign Out buttons.
    def _refresh_session_status(self) -> None:
        demo = bool(self.demo_var.get())
        site = self.site_var.get().strip()
        if demo:
            self.session_status_var.set(
                "Uncheck Demo mode above to enter your Flow URL and sign in with Autodesk ID."
            )
            self.session_status_label.configure(foreground="#555")
            self.signin_btn.configure(text="Sign in with Autodesk ID…", state=tk.DISABLED)
            self.signout_btn.configure(state=tk.DISABLED)
            return

        signed_in = has_session_token(site)
        if signed_in:
            who = self._settings.signed_in_user_name or self._settings.user_login
            if who:
                self.session_status_var.set(
                    f"Signed in as {who} (session saved in OS credential storage)"
                )
            else:
                self.session_status_var.set(
                    "Autodesk ID session saved in OS credential storage"
                )
            self.session_status_label.configure(foreground="#060")
            self.signin_btn.configure(text="Re-authenticate with Autodesk ID…", state=tk.NORMAL)
            self.signout_btn.configure(state=tk.NORMAL)
        else:
            self.session_status_var.set("Not signed in yet")
            self.session_status_label.configure(foreground="#a60")
            self.signin_btn.configure(text="Sign in with Autodesk ID…", state=tk.NORMAL)
            self.signout_btn.configure(state=tk.DISABLED)

    # Toggle between Autodesk ID and Script API Key sub-panels and disable live inputs when Demo mode is checked.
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
        self.test_btn.configure(state=live_state)
        self._refresh_session_status()

    # Validate the Flow URL and launch AutodeskSignInDialog directly from Settings.
    def _on_sign_in_autodesk(self) -> None:
        raw_site = self.site_var.get().strip()
        try:
            site = normalize_site_url(raw_site)
        except AutodeskAuthError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self)
            self.site_entry.focus_set()
            return

        self.site_var.set(site)
        dlg = AutodeskSignInDialog(
            self,
            site_url=site,
            app_data_dir=self._app_data_dir,
        )
        self.wait_window(dlg)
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
            "Autodesk ID Sign-In — Success",
            f"Authenticated to {res.site_url}"
            + (f" as {who}" if who else "")
            + ".\n\nClick Save to start using live Flow.",
            parent=self,
        )

    # Remove the stored session token and isolated auth browser profile so another Autodesk account can sign in.
    def _on_sign_out_autodesk(self) -> None:
        site = self.site_var.get().strip()
        if site:
            clear_session_token(site)
        if self._settings.site_url and self._settings.site_url != site:
            clear_session_token(self._settings.site_url)
        self._settings.signed_in_user_name = ""
        self._settings.user_login = ""
        # Clear isolated browser profile so a different Autodesk ID can sign in cleanly.
        try:
            prof = auth_browser_profile_dir(self._app_data_dir)
            if prof.exists():
                shutil.rmtree(prof, ignore_errors=True)
        except Exception:
            pass
        self._refresh_session_status()

    # Assemble a candidate AppSettings snapshot (plus unsaved script key if entered) from the form controls.
    def _build_candidate_settings(self) -> tuple[AppSettings, str]:
        from dataclasses import replace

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
        s.queue.pending_statuses = [
            p.strip() for p in self.status_var.get().split(",") if p.strip()
        ]
        s.queue.reviewer_field = self.rev_field_var.get().strip()
        s.queue.due_date_field = self.due_field_var.get().strip()
        secret = self.script_key_var.get().strip() if s.auth_method == "script" else ""
        return s, secret

    # Test live Flow authentication and read-only project/user queries before the user commits Settings.
    def _test_connection(self) -> None:
        candidate, secret = self._build_candidate_settings()
        if candidate.demo_mode:
            messagebox.showinfo(
                APP_NAME,
                "Demo mode is checked — uncheck it to test a live Flow connection.",
                parent=self,
            )
            return
        try:
            self.configure(cursor="watch")
            self.update_idletasks()
            client = LiveFlowClient(candidate, secret_override=secret or None)
            ok, msg, auto_rev = client.test_connection()
        finally:
            self.configure(cursor="")
        if ok:
            if auto_rev and not self._settings.reviewer_id:
                self._settings.reviewer_id = auto_rev.id
                self._settings.reviewer_name = auto_rev.name
                self._settings.signed_in_user_name = auto_rev.name
                self._refresh_session_status()
            messagebox.showinfo("Flow Connection Test — OK", msg, parent=self)
        else:
            messagebox.showerror("Flow Connection Test — Failed", msg, parent=self)

    # Browse for the parent output root directory from inside SettingsDialog.
    def _browse_out(self) -> None:
        path = filedialog.askdirectory(title="Review output root")
        if path:
            self.out_var.set(path)

    # Validate all required Settings fields, save any entered Script API key to the OS keyring, and return AppSettings.
    def _save(self) -> None:
        s, secret = self._build_candidate_settings()

        if not s.output_root:
            messagebox.showwarning(APP_NAME, "Output root is required.", parent=self)
            return

        if not s.demo_mode:
            if not s.site_url:
                messagebox.showwarning(
                    APP_NAME,
                    "Flow site URL is required in Live mode.\n"
                    "Example: https://yourstudio.shotgrid.autodesk.com",
                    parent=self,
                )
                return
            if s.auth_method == "script" and not s.script_name:
                messagebox.showwarning(
                    APP_NAME,
                    "Script name is required for Script API Key auth (or switch to Autodesk ID).",
                    parent=self,
                )
                return

        if secret and s.site_url and s.auth_method == "script" and s.script_name:
            store_secret(script_api_key_secret_name(s.site_url, s.script_name), secret)

        self.result = s
        self.destroy()


# Lightweight modal progress dialog displayed while ReviewQueryService performs a read-only scan.
# References: AppController._on_start(), review_query.ReviewQueryService.run().
class ScanProgress(tk.Toplevel):
    # Display read-only scan status with indeterminate progress bar and Cancel button.
    def __init__(self, master, cancel_cb: Callable[[], None]) -> None:
        super().__init__(master)
        self.title("Scanning…")
        apply_window_icon(self)
        self.geometry("360x120")
        self.transient(master)
        self.grab_set()
        ttk.Label(self, text="Discovering review queue (read-only)…\nNo payload downloads.").pack(
            padx=12, pady=12
        )
        self.pb = ttk.Progressbar(self, mode="indeterminate")
        self.pb.pack(fill=tk.X, padx=12)
        self.pb.start(12)
        ttk.Button(self, text="Cancel", command=cancel_cb).pack(pady=8)


# Sortable, filterable Preview table showing eligible .mb/.spp files before any download begins.
# References: review_query.PreviewResult, sort_preview_rows(), download_manager.DownloadManager.
class PreviewWindow(tk.Toplevel):
    # Build category filters, sortable Treeview (Asset, Age, Category, Task/Ver, File, Size, Source, Retrieve), and actions.
    def __init__(self, controller: AppController, result: PreviewResult) -> None:
        super().__init__(controller.root)
        self.controller = controller
        self.result = result
        self.title(f"Preview — {result.review_date_label}")
        apply_window_icon(self)
        self.geometry("1100x640")
        self.minsize(800, 480)

        # Selection keyed by stable source_id
        self.selected: dict[str, bool] = {f.source_id: True for f in result.files}
        self._rows: list[SourceFile] = list(result.files)
        self._filter = ""

        header = ttk.Frame(self)
        header.pack(fill=tk.X, padx=8, pady=4)
        ttk.Label(
            header,
            text=(
                f"Project: {result.project.name}    "
                f"Reviewer: {result.reviewer.name}    "
                f"Review date: {result.review_date_label}"
            ),
        ).pack(anchor=tk.W)
        dest_row = ttk.Frame(self)
        dest_row.pack(fill=tk.X, padx=8)
        self.dest_var = tk.StringVar(value=result.destination)
        ttk.Label(dest_row, text="Destination:").pack(side=tk.LEFT)
        ttk.Label(dest_row, textvariable=self.dest_var).pack(side=tk.LEFT, padx=4)
        ttk.Button(dest_row, text="Change folder", command=self._change_folder).pack(side=tk.LEFT)

        tools = ttk.Frame(self)
        tools.pack(fill=tk.X, padx=8, pady=4)
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refilter())
        ttk.Entry(tools, textvariable=self.search_var, width=32).pack(side=tk.LEFT)
        ttk.Button(tools, text="Select all (filtered)", command=lambda: self._set_all(True)).pack(
            side=tk.LEFT, padx=4
        )
        ttk.Button(tools, text="Deselect all (filtered)", command=lambda: self._set_all(False)).pack(
            side=tk.LEFT
        )
        self.refresh_btn = ttk.Button(tools, text="Refresh", command=self._refresh)
        self.refresh_btn.pack(side=tk.LEFT, padx=4)
        self.preview_overdue_var = tk.BooleanVar(value=self.controller.settings.include_overdue)
        ttk.Checkbutton(
            tools,
            text="Include earlier pending reviews",
            variable=self.preview_overdue_var,
            command=self._on_toggle_overdue,
        ).pack(side=tk.LEFT, padx=(10, 0))
        ttk.Label(
            tools, text="Click any column header to sort", foreground="#666"
        ).pack(side=tk.RIGHT)
        self._refreshing = False

        cols = ("asset", "age", "category", "taskver", "filename", "source", "size", "retrieve")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", selectmode="browse")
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
            "asset": 165,
            "age": 68,
            "category": 95,
            "taskver": 185,
            "filename": 220,
            "source": 185,
            "size": 85,
            "retrieve": 72,
        }
        anchors = {
            "age": tk.CENTER,
            "size": tk.E,
            "retrieve": tk.CENTER,
        }
        for c in cols:
            self.tree.heading(
                c, text=self._headings[c], command=lambda col=c: self._sort(col)
            )
            self.tree.column(c, width=widths[c], anchor=anchors.get(c, tk.W))
        self.tree.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<space>", self._toggle_focused)

        self.summary_var = tk.StringVar()
        ttk.Label(self, textvariable=self.summary_var).pack(anchor=tk.W, padx=8)

        # Dynamic container for Unresolved ZIPs + Scan summary hints (rebuilt on refresh/inspect)
        self._extras_frame = ttk.Frame(self)
        self._extras_frame.pack(fill=tk.X, padx=8, pady=2)

        # Exclusions & Diagnostics
        excl = ttk.Frame(self)
        excl.pack(fill=tk.X, padx=8)
        self.excl_btn = ttk.Button(
            excl,
            text=f"Exclusions & Diagnostics ({len(result.exclusions)})",
            command=self._show_exclusions,
        )
        self.excl_btn.pack(side=tk.LEFT)
        if any("DEMO" in d for d in result.diagnostics):
            ttk.Label(excl, text="DEMO MODE", foreground="#a60").pack(side=tk.RIGHT)

        bottom = ttk.Frame(self)
        bottom.pack(fill=tk.X, padx=8, pady=8)
        ttk.Button(bottom, text="Cancel", command=self.destroy).pack(side=tk.RIGHT)
        self.dl_btn = ttk.Button(bottom, text="FETCH", command=self._download)
        self.dl_btn.pack(side=tk.RIGHT, padx=4)

        self._sort_col = "age"
        self._sort_asc = False
        self._apply_sort()
        self._rebuild_extras()
        self._rebuild_tree()

    # Rebuild the dynamic unresolved-ZIP banner and empty/older-review scan summary panels.
    def _rebuild_extras(self) -> None:
        for child in self._extras_frame.winfo_children():
            child.destroy()

        if self.result.unresolved_archives:
            uf = ttk.LabelFrame(
                self._extras_frame,
                text="Unresolved ZIP archives (server did not support fast header peek — click Inspect ZIP…)",
            )
            uf.pack(fill=tk.X, pady=4)
            for src in self.result.unresolved_archives:
                row = ttk.Frame(uf)
                row.pack(fill=tk.X, pady=2)
                ttk.Label(
                    row,
                    text=(
                        f"{src.asset.code} | {src.version.code} | {src.filename} | "
                        f"{_fmt_size(src.size_bytes)}"
                    ),
                ).pack(side=tk.LEFT)
                ttk.Button(
                    row,
                    text="Inspect ZIP…",
                    command=lambda s=src: self._inspect_zip(s),
                ).pack(side=tk.RIGHT)

        has_older_hint = any("older pending" in d for d in self.result.diagnostics)
        if not self._rows or has_older_hint:
            hint_lines = [
                d
                for d in self.result.diagnostics
                if any(
                    k in d
                    for k in (
                        "Flow Create",
                        "Pending-review",
                        "older pending",
                        "Linked files",
                        "Auto-inspected ZIP",
                        "Note:",
                    )
                )
            ]
            if not self._rows and self.result.exclusions:
                hint_lines.append(
                    f"{len(self.result.exclusions)} item(s) excluded — click 'Exclusions & Diagnostics' below for details."
                )
            if hint_lines:
                hint_frame = ttk.LabelFrame(self._extras_frame, text="Scan summary")
                hint_frame.pack(fill=tk.X, pady=4)
                ttk.Label(
                    hint_frame,
                    text="\n".join(hint_lines),
                    justify=tk.LEFT,
                    wraplength=920,
                ).pack(anchor=tk.W, padx=6, pady=4)
                if has_older_hint and not self.preview_overdue_var.get():
                    ttk.Button(
                        hint_frame,
                        text="Include earlier pending reviews & refresh",
                        command=self._enable_overdue_and_refresh,
                    ).pack(anchor=tk.W, padx=6, pady=(0, 6))

        self.excl_btn.configure(
            text=f"Exclusions & Diagnostics ({len(self.result.exclusions)})"
        )

    # Enable "Include earlier pending reviews" from the scan summary banner and immediately re-scan.
    def _enable_overdue_and_refresh(self) -> None:
        self.preview_overdue_var.set(True)
        self._on_toggle_overdue()

    # Sync the overdue toggle back to AppSettings + main window and trigger a read-only refresh.
    def _on_toggle_overdue(self) -> None:
        val = bool(self.preview_overdue_var.get())
        self.controller.settings.include_overdue = val
        self.controller.overdue_var.set(val)
        save_settings(self.controller.settings, self.controller.app_data_dir)
        self._refresh()

    # Filter `_rows` by the live search query across filename, asset, category, version, and task.
    def _visible(self) -> list[SourceFile]:
        q = self.search_var.get().strip().casefold()
        rows = self._rows
        if q:
            rows = [
                f
                for f in rows
                if q in f.filename.casefold()
                or q in f.asset.code.casefold()
                or q in f.asset.category.casefold()
                or q in (f.version.code or "").casefold()
                or q in (f.version.task_name or "").casefold()
            ]
        return rows

    # Repopulate the Preview Treeview rows from `_visible()` and refresh selection counts/sizes.
    def _rebuild_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for f in self._visible():
            checked = self.selected.get(f.source_id, False)
            src_label = (
                f"ZIP: {f.archive_filename}"
                if f.kind == SourceKind.ZIP_MEMBER and f.archive_filename
                else f.kind.value
            )
            self.tree.insert(
                "",
                tk.END,
                iid=f.source_id,
                values=(
                    f.asset.code,
                    _fmt_age_days(f.version.age_days()),
                    f.asset.category,
                    f"{f.version.task_name or '—'} / {f.version.code}",
                    f.filename,
                    src_label,
                    _fmt_size(f.size_bytes),
                    "☑" if checked else "☐",
                ),
            )
        self._update_summary()

    # Recompute selected file count + estimated total bytes and enable/disable the Download button.
    def _update_summary(self) -> None:
        selected_files = [f for f in self._rows if self.selected.get(f.source_id)]
        total = sum(f.size_bytes or 0 for f in selected_files)
        known = all(f.size_bytes is not None for f in selected_files) if selected_files else True
        size_txt = _fmt_size(total) if known else f"{_fmt_size(total)}+ (some sizes unknown)"
        self.summary_var.set(
            f"Selected {len(selected_files)} of {len(self._rows)} eligible files — "
            f"estimated transfer {size_txt}"
        )
        self.dl_btn.configure(state=tk.NORMAL if selected_files else tk.DISABLED)

    # Toggle a row's Retrieve checkbox when the user clicks inside the Retrieve column cell.
    def _on_click(self, event) -> None:
        region = self.tree.identify("region", event.x, event.y)
        if region != "cell":
            return
        col = self.tree.identify_column(event.x)
        row = self.tree.identify_row(event.y)
        if not row or not col.startswith("#"):
            return
        try:
            col_idx = int(col[1:]) - 1
            col_name = self.tree["columns"][col_idx]
        except (ValueError, IndexError):
            return
        if col_name == "retrieve":
            self.selected[row] = not self.selected.get(row, False)
            self._rebuild_tree()

    # Toggle the currently focused row's Retrieve checkbox via keyboard Spacebar.
    def _toggle_focused(self, _event=None) -> None:
        row = self.tree.focus()
        if row:
            self.selected[row] = not self.selected.get(row, False)
            self._rebuild_tree()

    # Check or uncheck all currently visible rows in one click ("Select all" / "Select none").
    def _set_all(self, value: bool) -> None:
        for f in self._visible():
            self.selected[f.source_id] = value
        self._rebuild_tree()

    # Render active sort direction arrow (▲ / ▼) onto the active column heading.
    def _update_sort_headings(self) -> None:
        arrow = "▲" if self._sort_asc else "▼"
        for col, label in self._headings.items():
            text = f"{label} {arrow}" if col == self._sort_col else label
            self.tree.heading(col, text=text, command=lambda c=col: self._sort(c))

    # Apply `sort_preview_rows()` to `_rows` using the current sort column/direction and update headers.
    def _apply_sort(self) -> None:
        self._rows = sort_preview_rows(
            self._rows,
            self._sort_col,
            ascending=self._sort_asc,
            selected=self.selected,
        )
        self._update_sort_headings()

    # Handle a column heading click: flip sort direction if same column, else pick default direction (Age/Size desc).
    def _sort(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_asc = not self._sort_asc
        else:
            self._sort_col = col
            # Default numeric priority columns (Age, Size) to descending (oldest / largest first)
            self._sort_asc = col not in ("age", "size")
        self._apply_sort()
        self._rebuild_tree()

    # Re-filter visible Treeview rows whenever the search input changes.
    def _refilter(self) -> None:
        self._rebuild_tree()

    # Let the user pick a different destination output root directly from PreviewWindow.
    def _change_folder(self) -> None:
        path = filedialog.askdirectory(title="Review destination parent (output root)")
        if not path:
            return
        self.controller.settings.output_root = path
        save_settings(self.controller.settings, self.controller.app_data_dir)
        dest = resolve_review_destination(path, self.result.review_date_label)
        self.result.destination = str(dest)
        self.dest_var.set(str(dest))

    # Open a read-only popup listing all excluded items (with reasons) and scan diagnostic lines.
    def _show_exclusions(self) -> None:
        win = tk.Toplevel(self)
        win.title("Exclusions / unknowns")
        apply_window_icon(win)
        txt = tk.Text(win, wrap=tk.WORD, width=100, height=24)
        txt.pack(fill=tk.BOTH, expand=True)
        for e in self.result.exclusions:
            txt.insert(
                tk.END,
                f"- {e.reason} | asset={e.asset_code} | cat={e.category} | file={e.filename}\n",
            )
        txt.insert(tk.END, "\n--- Diagnostics ---\n")
        for d in self.result.diagnostics:
            txt.insert(tk.END, d + "\n")
        txt.configure(state=tk.DISABLED)

    # Manually download an unresolved ZIP into staging (after user consent) to enumerate eligible .mb/.spp members.
    def _inspect_zip(self, src: SourceFile) -> None:
        if not messagebox.askyesno(
            APP_NAME,
            "Inspecting this ZIP transfers the archive to temporary storage so members "
            "can be listed. This is NOT extraction into the review folder and may include "
            "unwanted compressed data.\n\nProceed?",
        ):
            return
        from .settings import staging_dir

        staging = staging_dir(self.controller.app_data_dir) / "inspect"
        staging.mkdir(parents=True, exist_ok=True)
        target = staging / f"{src.source_id.replace(':', '_')}.zip"

        def worker() -> None:
            try:
                path = self.controller.client.download_attachment_to(src, target)
                members = eligible_payload_members(list_zip_members(path))
                new_files: list[SourceFile] = []
                for m in members:
                    new_files.append(
                        SourceFile(
                            source_id=f"{src.source_id}:m:{m.index}",
                            asset=src.asset,
                            version=src.version,
                            filename=m.basename,
                            kind=SourceKind.ZIP_MEMBER,
                            size_bytes=m.file_size,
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
                    )
                self.after(0, lambda s=src, p=path, nf=new_files: self._inspect_done(s, p, nf))
            except Exception as exc:
                log.exception("ZIP inspection failed")
                err_msg = str(exc)
                self.after(
                    0,
                    lambda m=err_msg: messagebox.showerror(APP_NAME, f"Inspect failed:\n{m}"),
                )

        threading.Thread(target=worker, daemon=True).start()

    # Merge manually inspected ZIP members into the preview table, cache the staged archive path, and re-sort.
    def _inspect_done(self, src: SourceFile, path: Path, new_files: list[SourceFile]) -> None:
        self.controller._inspected_archives[src.archive_source_id or src.source_id] = path
        self.result.unresolved_archives = [
            u for u in self.result.unresolved_archives if u.source_id != src.source_id
        ]
        for f in new_files:
            self._rows.append(f)
            self.selected[f.source_id] = True
            self.result.files.append(f)
        self._apply_sort()
        self._rebuild_extras()
        self._rebuild_tree()
        messagebox.showinfo(
            APP_NAME,
            f"Found {len(new_files)} eligible .mb/.spp member(s) in {src.filename}. "
            "They are checked by default.",
        )

    # Re-run ReviewQueryService on a background thread while preserving existing per-file checkbox selections.
    def _refresh(self) -> None:
        if self._refreshing:
            return
        try:
            review_day = self.controller._parse_date()
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Invalid review date:\n{exc}")
            return

        self._refreshing = True
        self.refresh_btn.configure(state=tk.DISABLED)
        self.dl_btn.configure(state=tk.DISABLED)
        self.summary_var.set("Refreshing ShotGrid review queue (read-only)…")
        previous = dict(self.selected)

        def worker() -> None:
            try:
                svc = ReviewQueryService(self.controller.client, self.controller.settings)
                new_result = svc.run(
                    self.result.project,
                    self.result.reviewer,
                    review_day,
                    Path(self.controller.settings.output_root),
                )
                self.after(0, lambda r=new_result, p=previous: self._refresh_done(r, p))
            except Exception as exc:
                log.exception("Preview refresh failed")
                err = exc
                self.after(0, lambda e=err: self._refresh_failed(e))

        threading.Thread(target=worker, daemon=True).start()

    # Apply refreshed scan results to the table while carrying over prior Retrieve selections by source_id.
    def _refresh_done(self, new_result: PreviewResult, previous: dict[str, bool]) -> None:
        self._refreshing = False
        try:
            self.refresh_btn.configure(state=tk.NORMAL)
        except tk.TclError:
            return
        self.result = new_result
        self.controller.preview = new_result
        self._rows = list(new_result.files)
        self.selected = {
            f.source_id: previous.get(f.source_id, True) for f in new_result.files
        }
        self.dest_var.set(new_result.destination)
        self.title(f"Preview — {new_result.review_date_label}")
        self._apply_sort()
        self._rebuild_extras()
        self._rebuild_tree()
        self.controller.status_var.set(
            f"Preview refreshed: {len(new_result.files)} eligible, "
            f"{len(new_result.unresolved_archives)} unresolved ZIPs, "
            f"{len(new_result.exclusions)} excluded"
        )

    # Restore button state after a failed refresh and offer Autodesk ID sign-in if the session expired.
    def _refresh_failed(self, exc: Exception) -> None:
        self._refreshing = False
        try:
            self.refresh_btn.configure(state=tk.NORMAL)
        except tk.TclError:
            return
        self._update_summary()
        if isinstance(exc, FlowSessionExpiredError):
            self.controller._refresh_mode_badge(session_needs_signin=True)
            if not self.controller.settings.demo_mode and (self.controller.settings.site_url or "").strip():
                if messagebox.askyesno(
                    APP_NAME, f"{exc}\n\nSign in with Autodesk ID now?"
                ):
                    if self.controller._sign_in_autodesk():
                        self._refresh()
                return
        messagebox.showerror(APP_NAME, f"Refresh failed:\n{exc}")

    # Immediately play the FETCH cue, construct DownloadPlan, open DownloadProgressWindow, and execute transfers off-thread.
    def _download(self) -> None:
        chosen = [f for f in self._rows if self.selected.get(f.source_id)]
        if not chosen:
            return
        # Start immediately with no confirmation prompt and play the non-blocking FETCH sound.
        play_fetch_sound()

        mgr = DownloadManager(self.controller.settings, self.controller.app_data_dir)
        self.controller._download_mgr = mgr
        self.controller._busy_download = True
        plan = mgr.build_plan(
            self.result.project,
            self.result.review_date_label,
            Path(self.result.destination),
            chosen,
        )
        prog = DownloadProgressWindow(self, mgr, plan)

        def fetch(source: SourceFile, dest: Path, progress_cb) -> Path:
            return self.controller.client.download_attachment_to(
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
                    progress=prog.on_progress,
                    inspected_archives=self.controller._inspected_archives,
                )
                self.after(0, lambda s=summary: prog.finished(s))
            except Exception as exc:
                log.exception("Download execution failed")
                err = exc
                self.after(0, lambda e=err: prog.failed(e))
            finally:
                self.after(0, self._download_finished)

        threading.Thread(target=worker, daemon=True).start()

    # Clear the active-download guard so project/reviewer/destination controls become interactive again.
    def _download_finished(self) -> None:
        self.controller._busy_download = False


# Individual file or archive row inside DownloadProgressWindow showing title, progress bar, status, and errors.
# References: DownloadProgressWindow, models.TransferStatus, _fmt_size().
class _TransferRowWidget:
    """Single clean row in DownloadProgressWindow: Asset/filename + progress bar + status."""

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
        self.fraction: float = 0.0
        self.status: TransferStatus = TransferStatus.PENDING
        self._indeterminate = False

        self.frame = ttk.Frame(parent, padding=(8, 6, 8, 6))
        self.frame.pack(fill=tk.X, expand=True)

        top = ttk.Frame(self.frame)
        top.pack(fill=tk.X)
        top.columnconfigure(0, weight=1)

        title_lbl = ttk.Label(
            top,
            text=title,
            font=("", 9, "italic" if is_archive else "bold"),
            anchor=tk.W,
        )
        title_lbl.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.status_var = tk.StringVar(
            value="Queued (archive)" if is_archive else "Queued"
        )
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

    # Stop animated indeterminate mode before switching the row's Progressbar back to a determinate percentage.
    def _stop_indeterminate(self) -> None:
        if self._indeterminate:
            try:
                self.pb.stop()
            except tk.TclError:
                pass
            self._indeterminate = False
            self.pb.configure(mode="determinate", maximum=100)

    # Update this row's progress bar, byte/percent status label, color, and inline error message from a transfer event.
    def update_progress(
        self, status: TransferStatus, done: int, total: Optional[int], msg: str
    ) -> None:
        self.status = status
        eff_total = total if (total is not None and total > 0) else self._known_total
        if eff_total and eff_total > 0:
            self._known_total = eff_total

        if status in (TransferStatus.COMPLETE, TransferStatus.ALREADY_PRESENT):
            self._stop_indeterminate()
            self.fraction = 1.0
            self.pb["value"] = 100
            size_txt = _fmt_size(done if done > 0 else self._known_total)
            if status == TransferStatus.ALREADY_PRESENT:
                label = "Already present" if size_txt == "—" else f"Already present ({size_txt})"
            else:
                label = "Complete" if size_txt == "—" else f"Complete ({size_txt})"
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

        # Active state (DOWNLOADING / EXTRACTING / VERIFYING)
        self.status_lbl.configure(foreground="#1d4ed8")
        if eff_total and eff_total > 0 and done >= 0:
            self._stop_indeterminate()
            frac = max(0.0, min(1.0, done / eff_total))
            self.fraction = frac
            pct = int(round(frac * 100))
            self.pb["value"] = pct
            verb = status.value
            self.status_var.set(f"{verb}  {_fmt_size(done)} / {_fmt_size(eff_total)} ({pct}%)")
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


# Modal download window with overall progress bar, vertical-scrollbar canvas, and one row per file/archive.
# References: PreviewWindow._download(), download_manager.DownloadManager, _TransferRowWidget.
class DownloadProgressWindow(tk.Toplevel):
    """Per-file progress window with individual progress bars and a vertical scrollbar."""

    # Construct top overall header, scrollable Canvas+Scrollbar container, per-file rows, and Cancel button.
    def __init__(
        self, master, mgr: DownloadManager, plan: Optional[DownloadPlan] = None
    ) -> None:
        super().__init__(master)
        self.mgr = mgr
        self.plan = plan
        self.title("Downloading…")
        apply_window_icon(self)
        self.geometry("680x440")
        self.minsize(520, 280)
        self.transient(master)
        self.grab_set()

        self._summary: Optional[DownloadSummary] = None
        self._file_rows: list[_TransferRowWidget] = []
        self._rows_by_key: dict[str, _TransferRowWidget] = {}
        self._rows_by_source_id: dict[str, _TransferRowWidget] = {}
        self._done_flag = False

        # --- Top summary header ---
        header = ttk.Frame(self, padding=(12, 10, 12, 6))
        header.pack(fill=tk.X)
        total_files = len(plan.items) if plan else 0
        self.current_var = tk.StringVar(
            value=f"Downloading {total_files} file(s)…" if total_files else "Starting…"
        )
        self.status_var = tk.StringVar(
            value=f"0 / {total_files} complete" if total_files else TransferStatus.PENDING.value
        )
        ttk.Label(header, textvariable=self.current_var, font=("", 10, "bold")).pack(anchor=tk.W)
        ttk.Label(header, textvariable=self.status_var, foreground="#444444").pack(
            anchor=tk.W, pady=(2, 6)
        )
        self.pb = ttk.Progressbar(header, mode="determinate", maximum=100)
        self.pb.pack(fill=tk.X)

        # --- Scrollable per-file list ---
        list_wrap = ttk.Frame(self, padding=(12, 4, 12, 4))
        list_wrap.pack(fill=tk.BOTH, expand=True)

        border = ttk.Frame(list_wrap, relief=tk.SUNKEN, borderwidth=1)
        border.pack(fill=tk.BOTH, expand=True)

        self._canvas = tk.Canvas(border, highlightthickness=0, borderwidth=0)
        self._scrollbar = ttk.Scrollbar(
            border, orient=tk.VERTICAL, command=self._canvas.yview
        )
        self._canvas.configure(yscrollcommand=self._scrollbar.set)

        self._scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._inner = ttk.Frame(self._canvas)
        self._canvas_window = self._canvas.create_window(
            (0, 0), window=self._inner, anchor="nw"
        )

        self._inner.bind("<Configure>", self._on_inner_configure)
        self._canvas.bind("<Configure>", self._on_canvas_configure)
        self.bind("<MouseWheel>", self._on_mousewheel)
        self.bind("<Button-4>", self._on_mousewheel_linux)
        self.bind("<Button-5>", self._on_mousewheel_linux)

        # Populate one clean row per archive (if any) and per planned file
        if plan is not None:
            for arch in plan.archives_needed.values():
                row = _TransferRowWidget(
                    self._inner,
                    title=f"Archive: {arch.filename}",
                    subtitle=f"{arch.asset.code} — downloaded temporarily to extract selected files",
                    total_bytes=arch.size_bytes,
                    is_archive=True,
                )
                self._rows_by_key[arch.filename] = row

            for item in plan.items:
                src = item.source
                asset_label = src.asset.code or ""
                if asset_label and not item.destination_name.lower().startswith(asset_label.lower()):
                    title = f"{asset_label} — {item.destination_name}"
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
                    subtitle="  •  ".join(sub_parts),
                    total_bytes=src.size_bytes,
                    is_archive=False,
                )
                self._file_rows.append(row)
                self._rows_by_source_id[src.source_id] = row
                self._rows_by_key[item.destination_name] = row
                if src.filename not in self._rows_by_key:
                    self._rows_by_key[src.filename] = row

        # --- Bottom controls ---
        self._btn_frame = ttk.Frame(self, padding=(12, 8, 12, 10))
        self._btn_frame.pack(fill=tk.X)
        self._cancel_btn = ttk.Button(
            self._btn_frame, text="Cancel", command=self._on_cancel
        )
        self._cancel_btn.pack(side=tk.RIGHT)

    # Keep the Canvas scrollregion synced with the inner frame's height as rows expand (e.g., error lines).
    def _on_inner_configure(self, _event=None) -> None:
        try:
            self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        except tk.TclError:
            pass

    # Stretch the inner frame to match the Canvas width and wrap long error messages cleanly on window resize.
    def _on_canvas_configure(self, event) -> None:
        try:
            self._canvas.itemconfigure(self._canvas_window, width=event.width)
            wrap = max(240, event.width - 40)
            for row in self._rows_by_key.values():
                row.error_lbl.configure(wraplength=wrap)
        except tk.TclError:
            pass

    # Scroll the file list vertically in response to Windows / macOS mousewheel events.
    def _on_mousewheel(self, event) -> None:
        try:
            if event.delta:
                self._canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass

    # Scroll the file list vertically in response to Linux X11 Button-4 / Button-5 wheel events.
    def _on_mousewheel_linux(self, event) -> None:
        try:
            direction = -1 if event.num == 4 else 1
            self._canvas.yview_scroll(direction, "units")
        except tk.TclError:
            pass

    # Request cooperative cancellation on DownloadManager and disable repeated Cancel clicks.
    def _on_cancel(self) -> None:
        self.mgr.request_cancel()
        self._cancel_btn.configure(state=tk.DISABLED)
        self.current_var.set("Cancelling…")

    # Look up an existing row by destination/archive filename or lazily create one for unexpected callbacks.
    def _get_or_create_row(self, name: str) -> _TransferRowWidget:
        row = self._rows_by_key.get(name)
        if row is not None:
            return row
        row = _TransferRowWidget(self._inner, title=name)
        self._rows_by_key[name] = row
        self._file_rows.append(row)
        return row

    # Recompute the top overall progress bar and "X / Y complete" counter across all file rows.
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
        frac = sum(r.fraction for r in self._file_rows) / total
        self.pb["value"] = min(100, int(round(frac * 100)))
        self.status_var.set(f"{done_count} / {total} complete")

    # Thread-safe progress callback marshalled onto the Tk event loop to update one row + overall progress.
    def on_progress(
        self, name: str, status: TransferStatus, done: int, total: Optional[int], msg: str
    ) -> None:
        def ui() -> None:
            if not self.winfo_exists():
                return
            row = self._get_or_create_row(name)
            row.update_progress(status, done, total, msg)
            self._update_overall_bar()

        try:
            self.after(0, ui)
        except tk.TclError:
            pass

    # Reconcile every row with authoritative DownloadSummary outcomes and swap Cancel for Open Folder / Close.
    def finished(self, summary: DownloadSummary) -> None:
        if not self.winfo_exists():
            return
        self._done_flag = True
        self._summary = summary

        # Reconcile every file row with its authoritative outcome
        for outcome in summary.outcomes:
            row = (
                self._rows_by_source_id.get(outcome.source_id)
                or self._rows_by_key.get(outcome.filename)
            )
            if row is not None:
                row.update_progress(
                    outcome.status,
                    outcome.bytes_written,
                    outcome.bytes_written if outcome.bytes_written > 0 else None,
                    outcome.message,
                )

        # Ensure any archive rows stop spinning
        for row in self._rows_by_key.values():
            if row.is_archive and row.status not in (
                TransferStatus.COMPLETE,
                TransferStatus.FAILED,
                TransferStatus.CANCELLED,
            ):
                row.update_progress(TransferStatus.COMPLETE, 0, None, "Done")

        self.pb.stop()
        self.pb.configure(mode="determinate", maximum=100)
        self.pb["value"] = 100
        self.title("Download Complete" if summary.failed_count == 0 else "Download Finished")
        self.current_var.set("Finished")
        self.status_var.set(
            f"Saved {summary.success_count}/{summary.selected_count}; "
            f"failed {summary.failed_count}"
        )
        for child in self._btn_frame.winfo_children():
            child.destroy()
        ttk.Button(
            self._btn_frame, text="Open review folder", command=self._open
        ).pack(side=tk.LEFT)
        ttk.Button(self._btn_frame, text="Close", command=self.destroy).pack(
            side=tk.RIGHT
        )

    # Handle an unexpected top-level download thread crash by surfacing the error and closing the modal.
    def failed(self, exc: Exception) -> None:
        if not self.winfo_exists():
            return
        self._done_flag = True
        self.pb.stop()
        messagebox.showerror(APP_NAME, f"Download failed:\n{exc}", parent=self)
        self.destroy()

    # Open the dated review destination directory in Windows Explorer / macOS Finder / Linux file manager.
    def _open(self) -> None:
        if not self._summary:
            return
        path = self._summary.destination_dir
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])


# Format a byte count as a compact human-readable label (B / KB / MB / GB), or an em-dash when unknown.
def _fmt_size(n: Optional[int]) -> str:
    if n is None:
        return "—"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.2f} GB"


# Format a version age in fractional days as a whole-day label (`0d`, `4d`, etc.), or an em-dash when unknown.
def _fmt_age_days(days: Optional[float]) -> str:
    if days is None:
        return "—"
    whole = int(max(0.0, days))
    return f"{whole}d"


# Deterministically sort PreviewWindow rows by any column while keeping unknown Age/Size values at the bottom.
# References: PreviewWindow._apply_sort(), tests/test_live_flow_scan.py.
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


# Desktop GUI entry point: configure Windows AppUserModelID, theme ttk, apply icon, and launch Tk mainloop.
# References: main.py, AppController, configure_windows_app_identity(), apply_window_icon().
def run_app(app_data_dir: Optional[Path] = None) -> None:
    configure_windows_app_identity()
    root = tk.Tk()
    apply_window_icon(root)
    # ttk theme
    try:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        elif "clam" in style.theme_names():
            style.theme_use("clam")
    except tk.TclError:
        pass
    AppController(root, app_data_dir=app_data_dir)
    # Re-apply after window is mapped so the taskbar picks up the .ico.
    root.after(300, lambda: apply_window_icon(root))
    root.mainloop()
