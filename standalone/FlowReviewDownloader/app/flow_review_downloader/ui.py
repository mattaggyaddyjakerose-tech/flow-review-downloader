"""Main window, setup, preview, and progress UI (Tkinter/ttk)."""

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

from . import APP_NAME, __version__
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


APP_USER_MODEL_ID = "Autodesk.FlowReviewDownloader.1.0"


def icon_path() -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / "Review_Downloader.ico"


def configure_windows_app_identity() -> None:
    """So the taskbar uses this app's identity/icon instead of pythonw.exe."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception as exc:
        log.warning("Could not set AppUserModelID: %s", exc)


def apply_window_icon(window: tk.Misc) -> None:
    path = icon_path()
    if not path.is_file():
        log.warning("Supplied icon missing: %s - continuing without substitution", path)
        return
    abs_path = str(path.resolve())
    try:
        window.iconbitmap(default=abs_path)
    except tk.TclError:
        try:
            window.iconbitmap(abs_path)
        except tk.TclError:
            log.warning("Could not apply window icon from %s", abs_path)


class AppController:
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

    def _build_main(self) -> None:
        pad = {"padx": 8, "pady": 4}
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

    def _set_reviewer_label(self, reviewer: Optional[ReviewerInfo]) -> None:
        if not reviewer:
            self.reviewer_var.set("(no reviewer)")
            return
        label = reviewer.name or f"id {reviewer.id}"
        if reviewer.login:
            label = f"{label} ({reviewer.login})"
        self.reviewer_var.set(label)

    def _set_today(self) -> None:
        self.date_var.set(format_review_date(date.today()))
        self._refresh_dest_preview()

    def _parse_date(self) -> date:
        from .paths import parse_review_date_label

        return parse_review_date_label(self.date_var.get().strip())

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


class ProjectPicker(tk.Toplevel):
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

    def _ok(self) -> None:
        sel = self.listbox.curselection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Highlight a project, then click Select (or double-click).")
            return
        self.selected = self._visible[sel[0]]
        self.destroy()

    def _clear(self) -> None:
        self.cleared = True
        self.destroy()


class ReviewerPicker(tk.Toplevel):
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

    def _ok(self) -> None:
        sel = self.listbox.curselection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Highlight a reviewer, then click Select (or double-click).")
            return
        self.selected = self._visible[sel[0]]
        self.destroy()


class AutodeskSignInDialog(tk.Toplevel):
    """Modal dialog that summons Autodesk ID browser login and captures a Flow session."""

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

    def _safe_after(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        try:
            self.after(0, fn)
        except tk.TclError:
            pass

    def _reopen_browser(self) -> None:
        if self._approve_url:
            try:
                webbrowser.open(self._approve_url, new=2)
            except Exception as exc:
                messagebox.showerror(APP_NAME, f"Could not open browser:\n{exc}", parent=self)

    def _on_cancel(self) -> None:
        self._cancel.set()
        self._closed = True
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self.destroy()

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

    def _finish_cancelled(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.pb.stop()
        except tk.TclError:
            pass
        self.destroy()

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


class SettingsDialog(tk.Toplevel):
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

    def _browse_out(self) -> None:
        path = filedialog.askdirectory(title="Review output root")
        if path:
            self.out_var.set(path)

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


class ScanProgress(tk.Toplevel):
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


class PreviewWindow(tk.Toplevel):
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
        self._refreshing = False

        cols = ("asset", "category", "taskver", "filename", "source", "size", "retrieve")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", selectmode="browse")
        headings = {
            "asset": "Asset",
            "category": "Category",
            "taskver": "Task / Version",
            "filename": "Filename",
            "source": "Source",
            "size": "Size",
            "retrieve": "Retrieve",
        }
        widths = {
            "asset": 150,
            "category": 95,
            "taskver": 180,
            "filename": 230,
            "source": 180,
            "size": 85,
            "retrieve": 70,
        }
        for c in cols:
            self.tree.heading(c, text=headings[c], command=lambda col=c: self._sort(col))
            self.tree.column(c, width=widths[c], anchor=tk.W)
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
        self.dl_btn = ttk.Button(bottom, text="Download selected", command=self._download)
        self.dl_btn.pack(side=tk.RIGHT, padx=4)

        self._sort_col = "asset"
        self._sort_asc = True
        self._rebuild_extras()
        self._rebuild_tree()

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

    def _enable_overdue_and_refresh(self) -> None:
        self.preview_overdue_var.set(True)
        self._on_toggle_overdue()

    def _on_toggle_overdue(self) -> None:
        val = bool(self.preview_overdue_var.get())
        self.controller.settings.include_overdue = val
        self.controller.overdue_var.set(val)
        save_settings(self.controller.settings, self.controller.app_data_dir)
        self._refresh()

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
                    f.asset.category,
                    f"{f.version.task_name or '—'} / {f.version.code}",
                    f.filename,
                    src_label,
                    _fmt_size(f.size_bytes),
                    "☑" if checked else "☐",
                ),
            )
        self._update_summary()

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

    def _on_click(self, event) -> None:
        region = self.tree.identify("region", event.x, event.y)
        if region != "cell":
            return
        col = self.tree.identify_column(event.x)
        row = self.tree.identify_row(event.y)
        if not row:
            return
        # Column #7 is Retrieve
        if col == "#7":
            self.selected[row] = not self.selected.get(row, False)
            self._rebuild_tree()

    def _toggle_focused(self, _event=None) -> None:
        row = self.tree.focus()
        if row:
            self.selected[row] = not self.selected.get(row, False)
            self._rebuild_tree()

    def _set_all(self, value: bool) -> None:
        for f in self._visible():
            self.selected[f.source_id] = value
        self._rebuild_tree()

    def _sort(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_asc = not self._sort_asc
        else:
            self._sort_col = col
            self._sort_asc = True
        key_map = {
            "asset": lambda f: f.asset.code.casefold(),
            "category": lambda f: f.asset.category.casefold(),
            "taskver": lambda f: f"{f.version.task_name}/{f.version.code}".casefold(),
            "filename": lambda f: f.filename.casefold(),
            "source": lambda f: f.kind.value,
            "size": lambda f: f.size_bytes or -1,
            "retrieve": lambda f: self.selected.get(f.source_id, False),
        }
        self._rows.sort(key=key_map[col], reverse=not self._sort_asc)
        self._rebuild_tree()

    def _refilter(self) -> None:
        self._rebuild_tree()

    def _change_folder(self) -> None:
        path = filedialog.askdirectory(title="Review destination parent (output root)")
        if not path:
            return
        self.controller.settings.output_root = path
        save_settings(self.controller.settings, self.controller.app_data_dir)
        dest = resolve_review_destination(path, self.result.review_date_label)
        self.result.destination = str(dest)
        self.dest_var.set(str(dest))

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

    def _inspect_done(self, src: SourceFile, path: Path, new_files: list[SourceFile]) -> None:
        self.controller._inspected_archives[src.archive_source_id or src.source_id] = path
        self.result.unresolved_archives = [
            u for u in self.result.unresolved_archives if u.source_id != src.source_id
        ]
        for f in new_files:
            self._rows.append(f)
            self.selected[f.source_id] = True
            self.result.files.append(f)
        self._rebuild_extras()
        self._rebuild_tree()
        messagebox.showinfo(
            APP_NAME,
            f"Found {len(new_files)} eligible .mb/.spp member(s) in {src.filename}. "
            "They are checked by default.",
        )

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
        self._rebuild_extras()
        self._rebuild_tree()
        self.controller.status_var.set(
            f"Preview refreshed: {len(new_result.files)} eligible, "
            f"{len(new_result.unresolved_archives)} unresolved ZIPs, "
            f"{len(new_result.exclusions)} excluded"
        )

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

    def _download(self) -> None:
        chosen = [f for f in self._rows if self.selected.get(f.source_id)]
        if not chosen:
            return
        # Confirm
        if not messagebox.askyesno(
            APP_NAME,
            f"Download {len(chosen)} selected file(s) into:\n{self.result.destination}\n\n"
            "Only .mb / .spp payloads will be written to the review folder.",
        ):
            return

        mgr = DownloadManager(self.controller.settings, self.controller.app_data_dir)
        self.controller._download_mgr = mgr
        self.controller._busy_download = True
        plan = mgr.build_plan(
            self.result.project,
            self.result.review_date_label,
            Path(self.result.destination),
            chosen,
        )
        prog = DownloadProgressWindow(self, mgr)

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

    def _download_finished(self) -> None:
        self.controller._busy_download = False


class DownloadProgressWindow(tk.Toplevel):
    def __init__(self, master, mgr: DownloadManager) -> None:
        super().__init__(master)
        self.mgr = mgr
        self.title("Downloading…")
        apply_window_icon(self)
        self.geometry("520x280")
        self.transient(master)
        self.grab_set()

        self.current_var = tk.StringVar(value="Starting…")
        self.status_var = tk.StringVar(value=TransferStatus.PENDING.value)
        ttk.Label(self, textvariable=self.current_var, wraplength=480).pack(anchor=tk.W, padx=10, pady=8)
        ttk.Label(self, textvariable=self.status_var).pack(anchor=tk.W, padx=10)
        self.pb = ttk.Progressbar(self, mode="determinate", maximum=100)
        self.pb.pack(fill=tk.X, padx=10, pady=8)
        self.log = tk.Text(self, height=8, wrap=tk.WORD)
        self.log.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)
        ttk.Button(self, text="Cancel", command=self.mgr.request_cancel).pack(pady=6)
        self._summary = None
        self._btn_frame = ttk.Frame(self)
        self._btn_frame.pack(fill=tk.X, padx=10, pady=4)

    def on_progress(
        self, name: str, status: TransferStatus, done: int, total: Optional[int], msg: str
    ) -> None:
        def ui() -> None:
            self.current_var.set(name)
            self.status_var.set(f"{status.value} — {msg}")
            if total and total > 0:
                self.pb.configure(mode="determinate", maximum=100)
                self.pb["value"] = min(100, int(100 * done / total))
            else:
                self.pb.configure(mode="indeterminate")
                try:
                    self.pb.start(12)
                except tk.TclError:
                    pass
            self.log.insert(tk.END, f"{status.value}: {name} ({done}/{total or '?'}) {msg}\n")
            self.log.see(tk.END)

        self.after(0, ui)

    def finished(self, summary) -> None:
        self._summary = summary
        self.pb.stop()
        self.pb.configure(mode="determinate")
        self.pb["value"] = 100
        self.current_var.set("Finished")
        self.status_var.set(
            f"Saved {summary.success_count}/{summary.selected_count}; "
            f"failed {summary.failed_count}"
        )
        for child in self._btn_frame.winfo_children():
            child.destroy()
        ttk.Button(self._btn_frame, text="Open review folder", command=self._open).pack(
            side=tk.LEFT
        )
        ttk.Button(self._btn_frame, text="Close", command=self.destroy).pack(side=tk.RIGHT)

    def failed(self, exc: Exception) -> None:
        self.pb.stop()
        messagebox.showerror(APP_NAME, f"Download failed:\n{exc}")
        self.destroy()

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
