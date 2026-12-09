"""First-run setup wizard for FRIDA.

Purpose:
    Walks a new reviewer through Flow sign-in (or Demo mode), the asset
    categories to list, the payload file types to keep, and the project,
    reviewer, and destination folder. Finish writes settings.json and marks
    first_run_complete so later launches go straight to Preview.

Connections:
    - Opened by ui.run_app() when settings.should_run_first_run() is true,
      by main.py --first-run, and by the Settings "Setup wizard..." button.
    - Persists AppSettings through settings.save_settings().
    - Category choices are enabled_categories, applied by filters.resolve_category()
      and review_query.ReviewQueryService.
    - File types are allowed_extensions.
    - Live directory lookups use flow_client.LiveFlowClient.test_connection(),
      list_projects(), and list_reviewers(). Demo mode uses MockFlowClient.
"""

from __future__ import annotations

import os
import tempfile
import tkinter as tk
from dataclasses import dataclass, field, replace
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Callable, Optional

from .filters import DEFAULT_CATEGORY_ALIASES, categories_match
from .flow_client import LiveFlowClient, session_reauth_required
from .models import ProjectInfo, ReviewerInfo
from .settings import (
    CANONICAL_CATEGORY_ORDER,
    COMMON_SEARCH_EXTENSIONS,
    FILE_TYPE_GROUPS,
    AppSettings,
    clear_session_token,
    has_session_token,
    normalize_allowed_extensions,
    normalize_enabled_categories,
    save_settings,
    script_api_key_secret_name,
    settings_look_configured,
    categories_follow_historical_default,
    store_secret,
)

# Square avatar on the wizard header. Smaller than the Preview avatar so the steps fit.
_WIZARD_AVATAR = 96


# One Flow directory lookup: projects and reviewers the last step can offer.
@dataclass
class FlowDirectory:
    ok: bool
    message: str
    projects: list[ProjectInfo] = field(default_factory=list)
    reviewers: list[ReviewerInfo] = field(default_factory=list)
    reviewer: Optional[ReviewerInfo] = None


# Values collected across the four wizard steps. The window writes these.
@dataclass
class FirstRunChoices:
    demo_mode: bool = False
    site_url: str = ""
    auth_method: str = "session"
    script_name: str = ""
    script_key: str = ""
    user_login: str = ""
    signed_in_user_name: str = ""
    enabled_categories: list[str] = field(
        default_factory=lambda: list(CANONICAL_CATEGORY_ORDER)
    )
    treat_props_as_items: bool = False
    allowed_extensions: list[str] = field(default_factory=lambda: [".mb", ".spp"])
    project_id: Optional[int] = None
    project_name: str = ""
    reviewer_id: Optional[int] = None
    reviewer_name: str = ""
    output_root: str = ""


# Parent folder for Fetch_<date> directories. Documents/FlowReviews on every OS.
def default_output_root() -> str:
    if os.name == "nt":
        base = os.environ.get("USERPROFILE") or str(Path.home())
        docs = Path(base) / "Documents"
    else:
        docs = Path.home() / "Documents"
    return str(docs / "FlowReviews")


# Copy wizard choices onto a settings object and mark setup finished.
# References: FirstRunWizard.finish(), settings.save_settings().
def build_first_run_settings(base: AppSettings, choices: FirstRunChoices) -> AppSettings:
    settings = replace(base)
    settings.queue = replace(base.queue)
    settings.demo_mode = bool(choices.demo_mode)
    site = (choices.site_url or "").strip().rstrip("/")
    settings.site_url = site
    if settings.demo_mode:
        settings.auth_method = "mock"
    else:
        method = (choices.auth_method or "session").strip().lower()
        settings.auth_method = "script" if method == "script" else "session"
        settings.script_name = (choices.script_name or "").strip()
    if choices.user_login:
        settings.user_login = choices.user_login
    if choices.signed_in_user_name:
        settings.signed_in_user_name = choices.signed_in_user_name
    settings.enabled_categories = normalize_enabled_categories(choices.enabled_categories)
    settings.categories_configured = True
    settings.treat_props_as_items = bool(choices.treat_props_as_items)
    settings.allowed_extensions = normalize_allowed_extensions(choices.allowed_extensions) or [".mb", ".spp"]
    settings.project_id = choices.project_id
    settings.project_name = (choices.project_name or "").strip()
    settings.reviewer_id = choices.reviewer_id
    settings.reviewer_name = (choices.reviewer_name or "").strip()
    settings.output_root = (choices.output_root or "").strip()
    settings.first_run_complete = True
    return settings


# Read-only connection check. Demo mode returns the sample project and reviewers.
# References: FirstRunWizard._on_test_connection(), flow_client.LiveFlowClient.
def probe_flow_connection(settings: AppSettings, secret: str = "") -> FlowDirectory:
    if settings.demo_mode:
        from .mock_flow_client import MockFlowClient

        # Keep sample files out of the repository tree. Preview still uses create_client().
        fixture_root = Path(tempfile.gettempdir()) / "frida-first-run-fixtures"
        client = MockFlowClient(settings, fixture_root=fixture_root)
    else:
        client = LiveFlowClient(settings, secret_override=secret or None)
    try:
        ok, message, reviewer = client.test_connection()
    except Exception as exc:
        return FlowDirectory(ok=False, message=str(exc))
    if not ok:
        return FlowDirectory(ok=False, message=message, reviewer=reviewer)
    try:
        projects = list(client.list_projects())
        reviewers = list(client.list_reviewers())
    except Exception as exc:
        return FlowDirectory(ok=False, message=str(exc), reviewer=reviewer)
    # The signed-in HumanUser stays selectable even when a page cap omitted them.
    if reviewer is not None and all(existing.id != reviewer.id for existing in reviewers):
        reviewers.append(reviewer)
        reviewers.sort(key=lambda person: (person.name or "").casefold())
    return FlowDirectory(
        ok=True,
        message=message,
        projects=projects,
        reviewers=reviewers,
        reviewer=reviewer,
    )


# Names that start checked when the site list has not been customized yet.
def _default_checked_names(available: list[str], saved: list[str]) -> set[str]:
    return {
        name
        for name in available
        if any(
            categories_match(name, str(item), DEFAULT_CATEGORY_ALIASES)
            for item in saved
            if str(item).strip()
        )
    }


# Scrollable check grid of Flow category names, with Select all and Deselect all.
class CategoryCheckGrid(ttk.Frame):
    def __init__(self, master, height: int = 150) -> None:
        super().__init__(master)
        buttons = ttk.Frame(self)
        buttons.pack(fill=tk.X, pady=(0, 4))
        ttk.Button(buttons, text="Select all", command=self.select_all).pack(side=tk.LEFT)
        ttk.Button(buttons, text="Deselect all", command=self.deselect_all).pack(side=tk.LEFT, padx=(6, 0))
        wrap = ttk.Frame(self)
        wrap.pack(fill=tk.BOTH, expand=True)
        self.canvas = tk.Canvas(wrap, height=height, highlightthickness=0, borderwidth=0)
        scroll = ttk.Scrollbar(wrap, orient=tk.VERTICAL, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.inner = ttk.Frame(self.canvas)
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor=tk.NW)
        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.vars: dict[str, tk.BooleanVar] = {}

    # Keep the scrollbar in sync with the checkbox rows.
    def _on_inner_configure(self, _event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    # Stretch the checkbox frame to the canvas width.
    def _on_canvas_configure(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)

    # Replace the rows. `selected` is matched case-insensitively against `names`.
    def set_categories(self, names: list[str], selected: list[str]) -> None:
        for child in self.inner.winfo_children():
            child.destroy()
        self.vars = {}
        checked = _default_checked_names(list(names), list(selected))
        for index, name in enumerate(names):
            var = tk.BooleanVar(value=name in checked)
            self.vars[name] = var
            ttk.Checkbutton(self.inner, text=name, variable=var).grid(
                row=index // 2, column=index % 2, sticky=tk.W, padx=4, pady=1
            )
        self.inner.update_idletasks()
        self._on_inner_configure()

    # Checked names in grid order, with Flow's spelling.
    def selected(self) -> list[str]:
        return [name for name, var in self.vars.items() if var.get()]

    # Check every category currently shown.
    def select_all(self) -> None:
        for var in self.vars.values():
            var.set(True)

    # Clear every category currently shown.
    def deselect_all(self) -> None:
        for var in self.vars.values():
            var.set(False)


# Return a user-facing error for one step, or "" when that step can advance.
def validate_first_run_step(step: int, choices: FirstRunChoices) -> str:
    if step <= 0:
        if not choices.demo_mode and not (choices.site_url or "").strip():
            return "Enter a Flow site URL, or choose Demo mode."
        if (
            not choices.demo_mode
            and (choices.auth_method or "").strip().lower() == "script"
            and not (choices.script_name or "").strip()
        ):
            return "Enter a script name, switch to Autodesk ID, or choose Demo mode."
        return ""
    if step == 1:
        if not normalize_enabled_categories(choices.enabled_categories):
            return "Choose at least one project category."
        return ""
    if step == 2:
        if not normalize_allowed_extensions(choices.allowed_extensions):
            return "Choose at least one file type. Maya (.mb) and Substance (.spp) are the usual pair."
        return ""
    if not (choices.output_root or "").strip():
        return "Choose a destination folder."
    if choices.project_id is None and not (choices.project_name or "").strip():
        return "Choose a project."
    if choices.reviewer_id is None and not (choices.reviewer_name or "").strip():
        return "Choose a user (reviewer)."
    return ""


# Four-step modal setup. Back, Next, and Finish stay on one bottom bar.
# References: ui.AppController.open_first_run_wizard().
class FirstRunWizard(tk.Toplevel):
    STEPS = (
        "Flow Web Path",
        "Project Categories",
        "File Types",
        "Project and User",
    )

    # Build the branded window, the four step frames, and the navigation bar.
    def __init__(
        self,
        master: tk.Misc,
        settings: AppSettings,
        app_data_dir: Optional[Path] = None,
        on_finished: Optional[Callable[[AppSettings], None]] = None,
        reset_saved_identity: bool = False,
    ) -> None:
        super().__init__(master)
        self.title("Set up FRIDA")
        self._base = settings
        self._app_data_dir = app_data_dir
        self._on_finished = on_finished
        self._result: Optional[AppSettings] = None
        self.step = 0
        # --first-run must not offer the previous install's project and user.
        self._reset_saved_identity = bool(reset_saved_identity)
        self._projects: list[ProjectInfo] = []
        self._reviewers: list[ReviewerInfo] = []
        self._project_by_label: dict[str, ProjectInfo] = {}
        self._reviewer_by_label: dict[str, ReviewerInfo] = {}
        self._directory_key = ""
        self._directory_reviewer: Optional[ReviewerInfo] = None
        self._project_id: Optional[int] = None if self._reset_saved_identity else settings.project_id
        self._reviewer_id: Optional[int] = None if self._reset_saved_identity else settings.reviewer_id
        self._user_login = settings.user_login or ""
        self._signed_in_name = settings.signed_in_user_name or ""
        # Kept apart from the reviewer combo so picking a user does not rename the signed-in person.
        self._session_login = self._user_login
        self._session_name = self._signed_in_name
        self._avatar_photo = None
        self._flow_reauth_needed = False
        self._category_reauth_prompted = False
        self._project_reauth_prompted = False
        self._suppress_reauth_prompt = False

        from .ui import apply_window_icon, center_window

        apply_window_icon(self)
        self.transient(master)
        self.resizable(False, False)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        outer = ttk.Frame(self, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(outer)
        header.pack(fill=tk.X)
        self.avatar_label = ttk.Label(header)
        self.avatar_label.pack(side=tk.LEFT, padx=(0, 12))
        titles = ttk.Frame(header)
        titles.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(titles, text="Set up FRIDA", font=("Segoe UI", 16, "bold")).pack(anchor=tk.W)
        self.step_var = tk.StringVar(value="")
        ttk.Label(titles, textvariable=self.step_var).pack(anchor=tk.W, pady=(2, 0))
        self._load_avatar()

        self.message_var = tk.StringVar(value="")
        self.body = ttk.Frame(outer)
        self.body.pack(fill=tk.BOTH, expand=True, pady=(12, 8))
        self.step_frames = [
            self._build_flow_step(),
            self._build_category_step(),
            self._build_extension_step(),
            self._build_project_step(),
        ]
        ttk.Label(outer, textvariable=self.message_var, foreground="#a60", wraplength=560).pack(
            fill=tk.X, pady=(0, 6)
        )

        bar = ttk.Frame(outer)
        bar.pack(fill=tk.X)
        self.back_btn = ttk.Button(bar, text="Back", command=self.go_back)
        self.back_btn.pack(side=tk.LEFT)
        self.finish_btn = ttk.Button(bar, text="Finish", command=self.finish)
        self.next_btn = ttk.Button(bar, text="Next", command=self.go_next)
        self.finish_btn.pack(side=tk.RIGHT)
        self.next_btn.pack(side=tk.RIGHT, padx=(0, 6))

        self.show_step(0)
        center_window(self, master, width=640, height=560)
        self.bind("<Return>", lambda _e: self.go_next() if self.step < 3 else self.finish())

    # Show the bundled FRIDA picture. A missing file leaves the header text on its own.
    def _load_avatar(self) -> None:
        from .ui import icon_png_path, load_square_photo

        path = icon_png_path()
        if not path.is_file():
            return
        try:
            self._avatar_photo = load_square_photo(path, _WIZARD_AVATAR)
            self.avatar_label.configure(image=self._avatar_photo)
        except tk.TclError:
            self._avatar_photo = None

    # Step 1: Flow site, Autodesk ID or script key, Test Connection, and Demo mode.
    def _build_flow_step(self) -> ttk.Frame:
        frame = ttk.Frame(self.body)
        ttk.Label(
            frame,
            text=(
                "Enter the Flow site you review on. The last step loads that site's "
                "projects and active users. Skip credentials for now with Demo mode."
            ),
            wraplength=560,
        ).pack(anchor=tk.W, pady=(0, 8))

        # A brand-new settings object defaults to demo_mode, but the wizard
        # still asks for Flow first. Reopening setup keeps a saved Demo choice.
        start_demo = bool(self._base.demo_mode) and (
            self._base.first_run_complete
            or settings_look_configured(self._base)
            or bool((self._base.site_url or "").strip())
        )
        self.demo_var = tk.BooleanVar(value=start_demo)
        ttk.Checkbutton(
            frame,
            text="Use Demo mode for now (no Flow credentials)",
            variable=self.demo_var,
            command=self._sync_flow_controls,
        ).pack(anchor=tk.W, pady=(0, 8))

        site_row = ttk.Frame(frame)
        site_row.pack(fill=tk.X, pady=2)
        ttk.Label(site_row, text="Flow site URL:", width=16).pack(side=tk.LEFT)
        self.site_var = tk.StringVar(value=self._base.site_url or "")
        self.site_entry = ttk.Entry(site_row, textvariable=self.site_var)
        self.site_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)

        initial = (self._base.auth_method or "session").strip().lower()
        self.auth_var = tk.StringVar(value="script" if initial == "script" else "session")
        radios = ttk.Frame(frame)
        radios.pack(anchor=tk.W, pady=(8, 4))
        self.radio_session = ttk.Radiobutton(
            radios,
            text="Autodesk ID (browser sign-in)",
            variable=self.auth_var,
            value="session",
            command=self._sync_flow_controls,
        )
        self.radio_session.pack(side=tk.LEFT, padx=(0, 12))
        self.radio_script = ttk.Radiobutton(
            radios,
            text="Script API Key (Admin)",
            variable=self.auth_var,
            value="script",
            command=self._sync_flow_controls,
        )
        self.radio_script.pack(side=tk.LEFT)

        self.session_frame = ttk.Frame(frame)
        self.session_frame.pack(fill=tk.X, pady=(4, 0))
        self.session_status_var = tk.StringVar(value="")
        ttk.Label(self.session_frame, textvariable=self.session_status_var, wraplength=520).pack(
            anchor=tk.W, pady=(0, 4)
        )
        session_buttons = ttk.Frame(self.session_frame)
        session_buttons.pack(anchor=tk.W)
        self.signin_btn = ttk.Button(
            session_buttons,
            text="Sign in with Autodesk ID...",
            command=self._on_sign_in,
        )
        self.signin_btn.pack(side=tk.LEFT)
        self.signout_btn = ttk.Button(
            session_buttons,
            text="Sign out",
            command=self._on_sign_out,
        )
        self.signout_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.script_frame = ttk.Frame(frame)
        self.script_frame.pack(fill=tk.X, pady=(4, 0))
        name_row = ttk.Frame(self.script_frame)
        name_row.pack(fill=tk.X, pady=2)
        ttk.Label(name_row, text="Script name:", width=16).pack(side=tk.LEFT)
        self.script_name_var = tk.StringVar(value=self._base.script_name or "")
        self.script_name_entry = ttk.Entry(name_row, textvariable=self.script_name_var)
        self.script_name_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        key_row = ttk.Frame(self.script_frame)
        key_row.pack(fill=tk.X, pady=2)
        ttk.Label(key_row, text="Script API key:", width=16).pack(side=tk.LEFT)
        self.script_key_var = tk.StringVar(value="")
        self.script_key_entry = ttk.Entry(key_row, textvariable=self.script_key_var, show="*")
        self.script_key_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)

        actions = ttk.Frame(frame)
        actions.pack(fill=tk.X, pady=(10, 0))
        self.test_btn = ttk.Button(actions, text="Test Connection", command=self._on_test_connection)
        self.test_btn.pack(side=tk.LEFT)
        self.connection_var = tk.StringVar(value="")
        ttk.Label(actions, textvariable=self.connection_var, wraplength=380).pack(
            side=tk.LEFT, padx=(10, 0)
        )
        self._sync_flow_controls()
        return frame

    # Step 2: every asset category from the connected Flow site, under its own name.
    def _build_category_step(self) -> ttk.Frame:
        frame = ttk.Frame(self.body)
        ttk.Label(
            frame,
            text=(
                "Choose the project categories FRIDA should list and fetch. "
                "The list is this Flow site's asset categories (sg_asset_type), "
                "using the site's names. Unchecked categories stay out of Preview."
            ),
            wraplength=560,
        ).pack(anchor=tk.W, pady=(0, 8))
        self.category_status_var = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.category_status_var, wraplength=560).pack(
            anchor=tk.W, pady=(0, 6)
        )
        self.category_reauth = ttk.Frame(frame)
        self.category_signin_btn = ttk.Button(
            self.category_reauth,
            text="Sign in with Autodesk ID...",
            command=self._recover_flow_sign_in,
        )
        self.category_signin_btn.pack(side=tk.LEFT)
        self._category_grid = CategoryCheckGrid(frame, height=150)
        self._category_grid.pack(fill=tk.BOTH, expand=True)
        self.props_var = tk.BooleanVar(value=bool(self._base.treat_props_as_items))
        ttk.Checkbutton(
            frame,
            text="Treat Prop/Props as Items (only if this project uses that name)",
            variable=self.props_var,
        ).pack(anchor=tk.W, pady=(8, 0))
        return frame

    # The checkbox variables, so setup code and tests can read the grid directly.
    @property
    def _cat_vars(self) -> dict[str, tk.BooleanVar]:
        return self._category_grid.vars

    # An expired Autodesk ID session needs the sign-in button, not a dead Next.
    def _session_reauth_detail(self, detail: str) -> bool:
        if bool(self.demo_var.get()):
            return False
        if (self.auth_var.get() or "session").strip().lower() != "session":
            return False
        return session_reauth_required(detail)

    # Show or hide the step's Sign in with Autodesk ID button.
    def _set_flow_reauth_visible(self, visible: bool) -> None:
        self._flow_reauth_needed = bool(visible)
        targets = (
            (getattr(self, "category_reauth", None), 1, getattr(self, "_category_grid", None)),
            (getattr(self, "project_reauth", None), 3, getattr(self, "project_row", None)),
        )
        for frame, step_index, before in targets:
            if frame is None:
                continue
            show = bool(visible) and self.step == step_index
            if show:
                if frame.winfo_manager() != "pack":
                    frame.pack(anchor=tk.W, fill=tk.X, pady=(0, 8), before=before)
            elif frame.winfo_manager():
                frame.pack_forget()

    # The stored token was rejected. Point Step 1 at the same sign-in label the error names.
    def _mark_session_expired(self, detail: str) -> None:
        text = (detail or "").strip() or (
            "Your Autodesk ID session has expired or is no longer valid. "
            "Click 'Sign in with Autodesk ID' to sign in again."
        )
        if hasattr(self, "session_status_var"):
            self.session_status_var.set(text)
        if hasattr(self, "signin_btn"):
            self.signin_btn.configure(text="Sign in with Autodesk ID...", state=tk.NORMAL)
            self.signout_btn.configure(state=tk.NORMAL)

    # Sign in, then reload the Flow data for the step that failed.
    def _recover_flow_sign_in(self) -> None:
        if not self._on_sign_in():
            return
        self._suppress_reauth_prompt = True
        try:
            if self.step == 1:
                self._refresh_category_grid()
            elif self.step == len(self.STEPS) - 1:
                self._populate_project_step()
        finally:
            self._suppress_reauth_prompt = False

    # Load categories from Demo mode or the connected site, keeping current checks.
    def _refresh_category_grid(self) -> None:
        names, detail = self._fetch_category_listing()
        if hasattr(self, "category_status_var"):
            self.category_status_var.set(detail)
        needs_reauth = self._session_reauth_detail(detail)
        self._set_flow_reauth_visible(needs_reauth)
        if needs_reauth:
            self._mark_session_expired(detail)
            self.message_var.set(detail)
            if (
                self.step == 1
                and not self._category_reauth_prompted
                and not self._suppress_reauth_prompt
            ):
                self._category_reauth_prompted = True
                if self._on_sign_in():
                    self._suppress_reauth_prompt = True
                    try:
                        self._refresh_category_grid()
                    finally:
                        self._suppress_reauth_prompt = False
                    return
        else:
            self._category_reauth_prompted = False
        previous = list(self._category_grid.vars)
        follow_default = categories_follow_historical_default(self._base)
        if previous:
            selected = self._category_grid.selected()
            if follow_default:
                for name in names:
                    if name not in previous and name not in selected:
                        selected.append(name)
        elif follow_default:
            selected = list(names)
        else:
            selected = normalize_enabled_categories(self._base.enabled_categories)
        self._category_grid.set_categories(names, selected)

    # Ask the active client for category names and a status sentence.
    def _fetch_category_listing(self) -> tuple[list[str], str]:
        from .mock_flow_client import MockFlowClient

        choices = self.collect_choices()
        try:
            if choices.demo_mode:
                client = MockFlowClient(
                    build_first_run_settings(self._base, choices),
                    fixture_root=Path(tempfile.gettempdir()) / "frida-first-run-fixtures",
                )
            else:
                client = LiveFlowClient(
                    build_first_run_settings(self._base, choices),
                    secret_override=choices.script_key or None,
                )
            lookup = client.lookup_asset_categories()
            return list(lookup.names), lookup.detail
        except Exception as exc:
            return [], f"Could not load categories from Flow: {exc}"

    # Step 3: allowed payload suffixes. .mb and .spp start checked.
    def _build_extension_step(self) -> ttk.Frame:
        frame = ttk.Frame(self.body)
        ttk.Label(
            frame,
            text=(
                "Choose the file types FRIDA may fetch. Maya (.mb) and Substance (.spp) "
                "start checked. 3D, 2D, and final packages are listed on their own rows. "
                "A checked .zip is downloaded as the package. An unchecked .zip stays a container."
            ),
            wraplength=560,
        ).pack(anchor=tk.W, pady=(0, 8))
        allowed = set(normalize_allowed_extensions(self._base.allowed_extensions))
        self._ext_vars: dict[str, tk.BooleanVar] = {}
        for label, exts in FILE_TYPE_GROUPS:
            row = ttk.Frame(frame)
            row.pack(fill=tk.X, pady=2)
            ttk.Label(row, text=label, width=16).pack(side=tk.LEFT)
            for ext in exts:
                var = tk.BooleanVar(value=ext in allowed)
                self._ext_vars[ext] = var
                ttk.Checkbutton(row, text=ext, variable=var).pack(side=tk.LEFT, padx=4)
        custom = ttk.Frame(frame)
        custom.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(custom, text="Custom extensions:").pack(side=tk.LEFT)
        known = set(COMMON_SEARCH_EXTENSIONS)
        extras = [ext for ext in normalize_allowed_extensions(self._base.allowed_extensions) if ext not in known]
        self.custom_ext_var = tk.StringVar(value=", ".join(extras))
        ttk.Entry(custom, textvariable=self.custom_ext_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 0))
        return frame

    # Step 4: project, reviewer, and the Fetch_ destination folder.
    def _build_project_step(self) -> ttk.Frame:
        frame = ttk.Frame(self.body)
        ttk.Label(
            frame,
            text=(
                "Choose the Flow project and the user (reviewer) FRIDA should fetch for. "
                "The lists are this site's projects and every active Flow user. "
                "A fresh setup selects your signed-in name when Flow returns it."
            ),
            wraplength=560,
        ).pack(anchor=tk.W, pady=(0, 8))

        self.project_reauth = ttk.Frame(frame)
        self.project_signin_btn = ttk.Button(
            self.project_reauth,
            text="Sign in with Autodesk ID...",
            command=self._recover_flow_sign_in,
        )
        self.project_signin_btn.pack(side=tk.LEFT)
        self.project_row = ttk.Frame(frame)
        self.project_row.pack(fill=tk.X, pady=3)
        project_row = self.project_row
        ttk.Label(project_row, text="Project:", width=14).pack(side=tk.LEFT)
        saved_project = "" if self._reset_saved_identity else (self._base.project_name or "")
        self.project_var = tk.StringVar(value=saved_project)
        self.project_combo = ttk.Combobox(project_row, textvariable=self.project_var)
        self.project_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.project_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_project_selected())

        user_row = ttk.Frame(frame)
        user_row.pack(fill=tk.X, pady=3)
        ttk.Label(user_row, text="User:", width=14).pack(side=tk.LEFT)
        saved_user = "" if self._reset_saved_identity else (self._base.reviewer_name or "")
        self.reviewer_var = tk.StringVar(value=saved_user)
        self.reviewer_combo = ttk.Combobox(user_row, textvariable=self.reviewer_var)
        self.reviewer_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.reviewer_combo.bind("<<ComboboxSelected>>", lambda _e: self._sync_reviewer_from_combo())

        dest_row = ttk.Frame(frame)
        dest_row.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(dest_row, text="Destination:", width=14).pack(side=tk.LEFT)
        initial_dest = (self._base.output_root or "").strip() or default_output_root()
        self.dest_var = tk.StringVar(value=initial_dest)
        ttk.Entry(dest_row, textvariable=self.dest_var).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(dest_row, text="Browse...", command=self._browse_destination).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Label(
            frame,
            text="FRIDA creates Fetch_<date> folders inside this destination.",
            foreground="#555",
        ).pack(anchor=tk.W, pady=(6, 0))
        return frame

    # Enable or lock the credential controls when Demo mode or the auth method changes.
    def _sync_flow_controls(self) -> None:
        demo = bool(self.demo_var.get())
        method = (self.auth_var.get() or "session").strip().lower()
        live = tk.DISABLED if demo else tk.NORMAL
        self.site_entry.configure(state=live)
        self.radio_session.configure(state=live)
        self.radio_script.configure(state=live)
        self.script_name_entry.configure(state=live)
        self.script_key_entry.configure(state=live)
        self.test_btn.configure(state=tk.NORMAL)
        self._refresh_session_status()
        if method == "script" and not demo:
            self.session_frame.pack_forget()
            self.script_frame.pack(fill=tk.X, pady=(4, 0))
        else:
            self.script_frame.pack_forget()
            self.session_frame.pack(fill=tk.X, pady=(4, 0))

    # Show whether an Autodesk ID session is already stored for this Flow site.
    def _refresh_session_status(self) -> None:
        demo = bool(self.demo_var.get())
        method = (self.auth_var.get() or "session").strip().lower()
        if demo or method != "session":
            self.session_status_var.set("Autodesk ID is used when Demo mode is off.")
            self.signin_btn.configure(text="Sign in with Autodesk ID...", state=tk.DISABLED)
            self.signout_btn.configure(state=tk.DISABLED)
            return
        site = self.site_var.get().strip()
        signed_in = bool(site) and has_session_token(site)
        if signed_in:
            who = self._signed_in_name or self._base.signed_in_user_name or self._base.user_login
            if who:
                self.session_status_var.set(
                    f"Signed in as {who} (session saved in OS credential storage)"
                )
            else:
                self.session_status_var.set("Autodesk ID session saved in OS credential storage")
            self.signin_btn.configure(text="Re-authenticate with Autodesk ID...", state=tk.NORMAL)
            self.signout_btn.configure(state=tk.NORMAL)
        else:
            self.session_status_var.set("Not signed in yet")
            self.signin_btn.configure(text="Sign in with Autodesk ID...", state=tk.NORMAL)
            self.signout_btn.configure(state=tk.DISABLED)

    # Drop the saved Autodesk ID session for the site in the URL field.
    def _on_sign_out(self) -> None:
        site = self.site_var.get().strip()
        if site:
            clear_session_token(site)
        self._signed_in_name = ""
        self._user_login = ""
        self._session_login = ""
        self._session_name = ""
        self._directory_key = ""
        self._directory_reviewer = None
        self._sync_flow_controls()
        self.connection_var.set("Signed out")

    # A project choice reloads that project's sg_asset_type values into the check grid.
    def _on_project_selected(self) -> None:
        self._sync_project_from_combo()
        self._refresh_category_grid()

    # Pack the requested step and swap Next for Finish on the last one.
    def show_step(self, index: int) -> None:
        index = max(0, min(index, len(self.STEPS) - 1))
        self.step = index
        for frame in self.step_frames:
            frame.pack_forget()
        self.step_frames[index].pack(fill=tk.BOTH, expand=True)
        if index == 1:
            self._refresh_category_grid()
        self.step_var.set(f"Step {index + 1} of {len(self.STEPS)}  -  {self.STEPS[index]}")
        self.back_btn.configure(state=tk.NORMAL if index else tk.DISABLED)
        if index == len(self.STEPS) - 1:
            self.next_btn.pack_forget()
            self.finish_btn.pack(side=tk.RIGHT)
            self._populate_project_step()
        else:
            self.finish_btn.pack_forget()
            self.next_btn.pack(side=tk.RIGHT, padx=(0, 6))
        notice = ""
        if self._flow_reauth_needed:
            notice = self.message_var.get()
        self.message_var.set(notice)

    # Read every control into a FirstRunChoices snapshot.
    def collect_choices(self) -> FirstRunChoices:
        self._sync_project_from_combo()
        self._sync_reviewer_from_combo()
        categories = self._category_grid.selected()
        extensions = [ext for ext in COMMON_SEARCH_EXTENSIONS if self._ext_vars[ext].get()]
        for ext in normalize_allowed_extensions([self.custom_ext_var.get()]):
            if ext not in extensions:
                extensions.append(ext)
        project_name = self.project_var.get().strip()
        project = self._project_by_label.get(project_name)
        if project is not None:
            project_name = project.name or project_name
        reviewer_name = self.reviewer_var.get().strip()
        reviewer = self._reviewer_by_label.get(reviewer_name)
        if reviewer is not None:
            reviewer_name = reviewer.name or reviewer_name
        return FirstRunChoices(
            demo_mode=bool(self.demo_var.get()),
            site_url=self.site_var.get().strip(),
            auth_method=(self.auth_var.get() or "session").strip().lower(),
            script_name=self.script_name_var.get().strip(),
            script_key=self.script_key_var.get().strip(),
            user_login=self._user_login,
            signed_in_user_name=self._signed_in_name,
            enabled_categories=categories,
            treat_props_as_items=bool(self.props_var.get()),
            allowed_extensions=extensions,
            project_id=self._project_id,
            project_name=project_name,
            reviewer_id=self._reviewer_id,
            reviewer_name=reviewer_name,
            output_root=self.dest_var.get().strip(),
        )

    # Advance, or stay and explain what is missing.
    def go_next(self) -> None:
        if self.step >= len(self.STEPS) - 1:
            self.finish()
            return
        choices = self.collect_choices()
        error = validate_first_run_step(self.step, choices)
        if error:
            self.message_var.set(error)
            return
        if self.step == 0 and not choices.demo_mode:
            normalized = self._normalize_site()
            if normalized is None:
                return
            self.site_var.set(normalized)
            choices = self.collect_choices()
            if (choices.auth_method or "").strip().lower() == "session":
                if not self._accept_live_session(choices):
                    return
        self.show_step(self.step + 1)

    # Return to the previous step.
    def go_back(self) -> None:
        if self.step <= 0:
            return
        self.show_step(self.step - 1)

    # Save settings, remember a script key, and close. The main window then opens Preview.
    def finish(self) -> None:
        choices = self.collect_choices()
        error = validate_first_run_step(3, choices)
        if error:
            self.message_var.set(error)
            return
        if not choices.demo_mode:
            normalized = self._normalize_site()
            if normalized is None:
                return
            choices.site_url = normalized
            self.site_var.set(normalized)
        settings = build_first_run_settings(self._base, choices)
        if (
            settings.auth_method == "script"
            and choices.script_key
            and settings.site_url
            and settings.script_name
        ):
            store_secret(
                script_api_key_secret_name(settings.site_url, settings.script_name),
                choices.script_key,
            )
        try:
            Path(settings.output_root).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.message_var.set(f"Could not create the destination folder: {exc}")
            return
        save_settings(settings, self._app_data_dir)
        self._result = settings
        callback = self._on_finished
        self._on_finished = None
        if callback is not None:
            callback(settings)
        self.destroy()

    # Title-bar close leaves first_run_complete false so the next launch can ask again.
    def _on_close(self) -> None:
        self.destroy()

    # Normalize the site URL the way Settings does. Return None and show the error on failure.
    def _normalize_site(self) -> Optional[str]:
        from .autodesk_auth import AutodeskAuthError, normalize_site_url

        raw = self.site_var.get().strip()
        if not raw:
            return ""
        try:
            return normalize_site_url(raw)
        except AutodeskAuthError as exc:
            self.message_var.set(str(exc))
            return None

    # Ask Flow whether the Autodesk ID session is still accepted before Step 2.
    def _probe_directory(self, choices: FirstRunChoices) -> FlowDirectory:
        probe_settings = build_first_run_settings(self._base, choices)
        probe_settings.first_run_complete = False
        self.connection_var.set("Checking Autodesk ID session...")
        self.update_idletasks()
        directory = probe_flow_connection(probe_settings, choices.script_key)
        self.connection_var.set(directory.message)
        return directory

    # Remember a successful project and user lookup so Step 4 does not fetch it twice.
    def _store_directory(self, directory: FlowDirectory, choices: FirstRunChoices) -> None:
        self._projects = list(directory.projects)
        self._reviewers = list(directory.reviewers)
        self._directory_reviewer = directory.reviewer
        self._directory_key = self._directory_cache_key(choices)
        if directory.reviewer is not None:
            self._signed_in_name = directory.reviewer.name or self._signed_in_name
            self._user_login = directory.reviewer.login or self._user_login
            self._session_login = self._user_login
            self._session_name = self._signed_in_name

    # Stay on the Flow step when the saved session is expired, and open sign-in.
    def _accept_live_session(self, choices: FirstRunChoices) -> bool:
        directory = self._probe_directory(choices)
        if directory.ok:
            self._store_directory(directory, choices)
            self._set_flow_reauth_visible(False)
            return True
        if not session_reauth_required(directory.message):
            return True
        self._mark_session_expired(directory.message)
        self.message_var.set(directory.message)
        if not self._on_sign_in():
            return False
        refreshed = self.collect_choices()
        directory = self._probe_directory(refreshed)
        if directory.ok:
            self._store_directory(directory, refreshed)
            self._set_flow_reauth_visible(False)
            self.message_var.set("")
            return True
        self.message_var.set(directory.message)
        if session_reauth_required(directory.message):
            self._mark_session_expired(directory.message)
        return False

    # Browser sign-in. A matched HumanUser becomes the suggested reviewer.
    def _on_sign_in(self) -> bool:
        from .ui import AutodeskSignInDialog

        site = self._normalize_site()
        if not site:
            self.message_var.set("Enter a Flow site URL before signing in.")
            return False
        self.site_var.set(site)
        dialog = AutodeskSignInDialog(self, site_url=site, app_data_dir=self._app_data_dir)
        self.wait_window(dialog)
        result = dialog.auth_result
        if not result:
            self.connection_var.set("Sign-in cancelled")
            return False
        matched = dialog.matched_reviewer
        self._user_login = (matched.login if matched and matched.login else result.user_login) or ""
        self._signed_in_name = (
            matched.name if matched and matched.name else result.user_login
        ) or ""
        self._session_login = self._user_login
        self._session_name = self._signed_in_name
        # A new sign-in must reload projects and users for this site, not keep one name.
        self._directory_key = ""
        if matched is not None:
            self._directory_reviewer = matched
            if self._reset_saved_identity or not self.reviewer_var.get().strip():
                self.reviewer_var.set(matched.name or self._signed_in_name)
        self.demo_var.set(False)
        self.auth_var.set("session")
        self._sync_flow_controls()
        self.connection_var.set(f"Signed in to {result.site_url}")
        return True

    # Test Connection. Demo mode loads the sample project list without a network call.
    def _on_test_connection(self) -> None:
        choices = self.collect_choices()
        if not choices.demo_mode:
            normalized = self._normalize_site()
            if normalized is None:
                return
            if not normalized:
                self.message_var.set("Enter a Flow site URL, or choose Demo mode.")
                return
            choices.site_url = normalized
            self.site_var.set(normalized)
        probe_settings = build_first_run_settings(self._base, choices)
        probe_settings.first_run_complete = False
        self.connection_var.set("Connecting...")
        self.update_idletasks()
        directory = probe_flow_connection(probe_settings, choices.script_key)
        self.connection_var.set(directory.message)
        if not directory.ok:
            self.message_var.set(directory.message)
            if self._session_reauth_detail(directory.message):
                self._mark_session_expired(directory.message)
            return
        self._projects = list(directory.projects)
        self._reviewers = list(directory.reviewers)
        self._directory_reviewer = directory.reviewer
        self._directory_key = self._directory_cache_key(choices)
        self._refresh_category_grid()
        if directory.reviewer is not None and self._reviewer_id is None:
            self._reviewer_id = directory.reviewer.id
            self._signed_in_name = directory.reviewer.name or self._signed_in_name
            self._user_login = directory.reviewer.login or self._user_login
            if not self.reviewer_var.get().strip():
                self.reviewer_var.set(directory.reviewer.name)
        if not self._flow_reauth_needed:
            self.message_var.set("")

    # Site plus auth method. Demo mode is its own bucket so a sample list is not reused live.
    def _directory_cache_key(self, choices: FirstRunChoices) -> str:
        if choices.demo_mode:
            return "demo"
        site = (choices.site_url or "").strip().rstrip("/").lower()
        method = (choices.auth_method or "session").strip().lower()
        return site + "|" + method

    # True when Step 4 can ask Flow (or Demo mode) for projects and users.
    def _live_directory_ready(self, choices: FirstRunChoices) -> bool:
        if choices.demo_mode:
            return True
        if not (choices.site_url or "").strip():
            return False
        method = (choices.auth_method or "session").strip().lower()
        if method == "script":
            return bool((choices.script_name or "").strip() and (choices.script_key or "").strip())
        return has_session_token(choices.site_url)

    # Load projects and active users once per site. A first-run probe drops the saved reviewer id
    # so Flow resolves the signed-in HumanUser instead of the previous install.
    def _ensure_flow_directory(self, choices: FirstRunChoices) -> None:
        key = self._directory_cache_key(choices)
        if self._directory_key == key and self._projects:
            return
        if not self._live_directory_ready(choices):
            if self._directory_key and self._directory_key != key:
                self._projects = []
                self._reviewers = []
                self._directory_reviewer = None
                self._directory_key = ""
            return
        self.connection_var.set("Loading projects and users...")
        self.update_idletasks()
        probe_settings = build_first_run_settings(self._base, choices)
        probe_settings.first_run_complete = False
        if self._reset_saved_identity:
            probe_settings.project_id = None
            probe_settings.project_name = ""
            probe_settings.reviewer_id = None
            probe_settings.reviewer_name = ""
        directory = probe_flow_connection(probe_settings, choices.script_key)
        self.connection_var.set(directory.message)
        if not directory.ok:
            self.message_var.set(directory.message)
            self._directory_key = ""
            if self._session_reauth_detail(directory.message):
                self._mark_session_expired(directory.message)
                self._set_flow_reauth_visible(True)
                if (
                    self.step == len(self.STEPS) - 1
                    and not self._project_reauth_prompted
                    and not self._suppress_reauth_prompt
                ):
                    self._project_reauth_prompted = True
                    if self._on_sign_in():
                        self._suppress_reauth_prompt = True
                        try:
                            retry_choices = self.collect_choices()
                            retry_settings = build_first_run_settings(self._base, retry_choices)
                            retry_settings.first_run_complete = False
                            if self._reset_saved_identity:
                                retry_settings.project_id = None
                                retry_settings.project_name = ""
                                retry_settings.reviewer_id = None
                                retry_settings.reviewer_name = ""
                            retry = probe_flow_connection(retry_settings, retry_choices.script_key)
                        finally:
                            self._suppress_reauth_prompt = False
                        self.connection_var.set(retry.message)
                        if retry.ok:
                            self._store_directory(retry, self.collect_choices())
                            self._set_flow_reauth_visible(False)
                            self._project_reauth_prompted = False
                            self.message_var.set("")
                            return
                        self.message_var.set(retry.message)
                        if self._session_reauth_detail(retry.message):
                            self._mark_session_expired(retry.message)
            return
        self._project_reauth_prompted = False
        self._set_flow_reauth_visible(False)
        self._projects = list(directory.projects)
        self._reviewers = list(directory.reviewers)
        self._directory_reviewer = directory.reviewer
        self._directory_key = key
        self.message_var.set("")

    # The signed-in person when they appear in the loaded user list.
    def _signed_in_reviewer(self) -> Optional[ReviewerInfo]:
        if self._directory_reviewer is not None:
            for reviewer in self._reviewers:
                if reviewer.id == self._directory_reviewer.id:
                    return reviewer
        login = (self._session_login or "").strip().casefold()
        name = (self._session_name or "").strip().casefold()
        if login:
            for reviewer in self._reviewers:
                if (reviewer.login or "").strip().casefold() == login:
                    return reviewer
        if name:
            for reviewer in self._reviewers:
                if (reviewer.name or "").strip().casefold() == name:
                    return reviewer
        return None

    # Fill the project and user lists when the last step opens.
    def _populate_project_step(self) -> None:
        if self._reset_saved_identity:
            self.project_var.set("")
            self.reviewer_var.set("")
            self._project_id = None
            self._reviewer_id = None
        choices = self.collect_choices()
        self._ensure_flow_directory(choices)
        self._fill_combos()
        if self._reset_saved_identity:
            # Leave the project blank so the previous install cannot pre-select it.
            # Select the signed-in user when that person is in the live list.
            chosen = self._signed_in_reviewer()
            if chosen is not None:
                self.reviewer_var.set(self._reviewer_label(chosen))
        else:
            # Demo mode should land on a real sample project, not a typed live name.
            if choices.demo_mode and self._projects and self.project_var.get().strip() not in self._project_by_label:
                self.project_var.set(self._project_label(self._projects[0]))
            elif not self.project_var.get().strip() and self._projects:
                self.project_var.set(self._project_label(self._projects[0]))
            if choices.demo_mode and self._reviewers and self.reviewer_var.get().strip() not in self._reviewer_by_label:
                self.reviewer_var.set(self._reviewer_label(self._reviewers[0]))
            elif not self.reviewer_var.get().strip() and self._reviewers:
                preferred = self._signed_in_reviewer()
                self.reviewer_var.set(
                    self._reviewer_label(preferred if preferred is not None else self._reviewers[0])
                )
        if not self.dest_var.get().strip():
            self.dest_var.set(default_output_root())
        self._sync_project_from_combo()
        self._sync_reviewer_from_combo()

    # Rebuild combobox values from the last successful directory lookup.
    def _fill_combos(self) -> None:
        self._project_by_label = {}
        labels = []
        for project in self._projects:
            label = self._project_label(project)
            self._project_by_label[label] = project
            labels.append(label)
        self.project_combo.configure(values=labels)
        self._reviewer_by_label = {}
        user_labels = []
        for reviewer in self._reviewers:
            label = self._reviewer_label(reviewer)
            self._reviewer_by_label[label] = reviewer
            user_labels.append(label)
        self.reviewer_combo.configure(values=user_labels)

    # "Demo Game" or "Demo Game (id 1001)" when two projects share a name.
    def _project_label(self, project: ProjectInfo) -> str:
        name = project.name or f"id {project.id}"
        dupes = [other for other in self._projects if (other.name or "") == (project.name or "")]
        if len(dupes) > 1:
            return f"{name} (id {project.id})"
        return name

    # "Alex Reviewer" plus the login when it helps tell two people apart.
    def _reviewer_label(self, reviewer: ReviewerInfo) -> str:
        name = reviewer.name or f"id {reviewer.id}"
        if reviewer.login:
            return f"{name} ({reviewer.login})"
        return name

    # Keep the numeric id when the typed text matches a fetched project.
    def _sync_project_from_combo(self) -> None:
        if not hasattr(self, "project_var"):
            return
        label = self.project_var.get().strip()
        project = self._project_by_label.get(label)
        if project is not None:
            self._project_id = project.id
            return
        for project in self._projects:
            if label and label == (project.name or ""):
                self._project_id = project.id
                return
        if not self._reset_saved_identity:
            saved_name = (self._base.project_name or "").strip()
            if label and label == saved_name and self._base.project_id is not None:
                self._project_id = self._base.project_id
                return
        self._project_id = None

    # Keep the numeric id when the typed text matches a fetched reviewer.
    def _sync_reviewer_from_combo(self) -> None:
        if not hasattr(self, "reviewer_var"):
            return
        label = self.reviewer_var.get().strip()
        reviewer = self._reviewer_by_label.get(label)
        if reviewer is None:
            for candidate in self._reviewers:
                if label and label == (candidate.name or ""):
                    reviewer = candidate
                    break
        if reviewer is not None:
            self._reviewer_id = reviewer.id
            return
        if not self._reset_saved_identity:
            saved_name = (self._base.reviewer_name or "").strip()
            if label and label == saved_name and self._base.reviewer_id is not None:
                self._reviewer_id = self._base.reviewer_id
                return
        self._reviewer_id = None

    # Folder picker for the destination parent.
    def _browse_destination(self) -> None:
        current = self.dest_var.get().strip()
        chosen = filedialog.askdirectory(title="Destination folder", parent=self, initialdir=current or None)
        if chosen:
            self.dest_var.set(chosen)
