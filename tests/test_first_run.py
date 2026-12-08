"""First-run wizard, category filtering, and the Windows GUI installer.

Purpose:
    Proves a fresh settings file should open setup, a configured upgrade
    should not, and the wizard persists Flow/Demo choices, project categories,
    file types, project, reviewer, and destination. Also checks the hidden
    Install.vbs launch and the standalone package copy of the app.

Connections:
    - Exercises settings.should_run_first_run, filters.resolve_category,
      review_query.ReviewQueryService, first_run.FirstRunWizard, and the
      text of standalone/FRIDA/Install.vbs and app/scripts/Install.ps1.
"""

from __future__ import annotations

import json
import re
import tkinter as tk
from datetime import date
from pathlib import Path

from flow_review_downloader.filters import FilterConfig, filter_source_files, resolve_category
from flow_review_downloader.mock_flow_client import MockFlowClient
from flow_review_downloader.models import AssetRef, SourceFile, SourceKind, VersionRef
from flow_review_downloader.review_query import ReviewQueryService
from flow_review_downloader.settings import (
    AppSettings,
    load_settings,
    save_settings,
    should_run_first_run,
)

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "standalone" / "FRIDA"


def _src(filename: str, category: str, sid: str) -> SourceFile:
    return SourceFile(
        source_id=sid,
        asset=AssetRef(id=1, code="A", name="A", category=category),
        version=VersionRef(id=2, code="v001", name="v001"),
        filename=filename,
        kind=SourceKind.DIRECT,
    )


# A blank settings object is a first run. A saved project/reviewer/folder is not.
def test_first_run_is_skipped_for_configured_settings(tmp_path: Path):
    assert should_run_first_run(AppSettings()) is True
    assert should_run_first_run(AppSettings(first_run_complete=True)) is False

    ready = AppSettings(
        demo_mode=True,
        auth_method="mock",
        project_id=1001,
        project_name="Demo Game",
        reviewer_id=42,
        reviewer_name="Alex Reviewer",
        output_root=r"D:\Reviews",
    )
    assert should_run_first_run(ready) is False
    assert should_run_first_run(ready, forced=True) is True

    legacy = {
        "demo_mode": True,
        "auth_method": "mock",
        "project_id": 1001,
        "project_name": "Demo Game",
        "reviewer_id": 42,
        "reviewer_name": "Alex Reviewer",
        "output_root": r"D:\Reviews",
    }
    (tmp_path / "settings.json").write_text(json.dumps(legacy), encoding="utf-8")
    loaded = load_settings(tmp_path)
    assert loaded.first_run_complete is False
    assert loaded.categories_configured is False
    assert loaded.enabled_categories == []
    assert loaded.allowed_extensions == [".mb", ".spp"]
    assert should_run_first_run(loaded) is False


# The first file search waits for Python, a project, and a reviewer name.
def test_file_search_waits_until_setup_is_complete(tmp_path: Path, monkeypatch):
    from flow_review_downloader.ui import AppController, python_runtime_usable, setup_ready_for_file_search

    assert python_runtime_usable() is True
    assert setup_ready_for_file_search(AppSettings()) is False
    partial = AppSettings(
        demo_mode=True,
        project_id=1001,
        project_name="Demo Game",
        reviewer_id=42,
        output_root=str(tmp_path),
        first_run_complete=True,
    )
    assert setup_ready_for_file_search(partial) is False
    ready = AppSettings(
        demo_mode=True,
        auth_method="mock",
        project_id=1001,
        project_name="Demo Game",
        reviewer_id=42,
        reviewer_name="Alex Reviewer",
        output_root=str(tmp_path),
        first_run_complete=True,
    )
    assert setup_ready_for_file_search(ready) is True

    calls: list[str] = []
    monkeypatch.setattr(
        AppController,
        "_start_scan",
        lambda self, reason: calls.append(reason),
    )
    root = tk.Tk()
    try:
        app = AppController(root, tmp_path, defer_file_search=True)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        app._startup()
        assert calls == []
        app.settings = partial
        app._defer_file_search = False
        app._startup()
        assert calls == []
        app.settings = ready
        app._startup()
        assert calls == ["startup"]
    finally:
        root.destroy()


# Unchecked categories stay out of the preview list and are named in the log.
def test_disabled_category_is_excluded_from_preview(tmp_path: Path):
    kept, excluded = filter_source_files(
        [_src("gun.mb", "Weapons", "1"), _src("tank.mb", "Vehicles", "2")],
        FilterConfig(enabled_categories=("Weapons",)),
    )
    assert [item.filename for item in kept] == ["gun.mb"]
    assert excluded[0].reason == "Category not selected: Vehicles"

    settings = AppSettings(
        demo_mode=True,
        output_root=str(tmp_path / "out"),
        enabled_categories=["Weapons", "Items"],
        include_overdue=False,
    )
    client = MockFlowClient(settings, fixture_root=tmp_path / "fixtures")
    result = ReviewQueryService(client, settings).run(
        client.get_project(1001),
        client.connect(),
        date.today(),
        Path(settings.output_root),
    )
    assert {item.asset.category for item in result.files} <= {"Weapons", "Items"}
    assert "Vehicles" not in {item.asset.category for item in result.files}
    assert "Environment" not in {item.asset.category for item in result.files}
    assert any(record.reason.startswith("Category not selected:") for record in result.exclusions)


# A v20 settings file has no enabled_categories key. Preview must still list
# arbitrary Flow sg_asset_type values instead of dropping them.
def test_v20_settings_keep_arbitrary_categories_in_preview(tmp_path: Path):
    legacy = {
        "site_url": "https://pubgm.shotgrid.autodesk.com",
        "project_id": 122,
        "project_name": "Project Valor",
        "reviewer_id": 42,
        "reviewer_name": "Matt Goldman",
        "output_root": r"D:\_REVIEW",
        "demo_mode": False,
        "auth_method": "session",
    }
    (tmp_path / "settings.json").write_text(json.dumps(legacy), encoding="utf-8")
    loaded = load_settings(tmp_path)
    assert loaded.categories_configured is False
    assert "enabled_categories" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))

    kept, excluded = filter_source_files(
        [
            _src("gun.mb", "Weapon", "1"),
            _src("hero.mb", "Hero Prop", "2"),
            _src("matte.mb", "Matte Painting", "3"),
            _src("blank.mb", "", "4"),
        ],
        FilterConfig(enabled_categories=() if not loaded.categories_configured else tuple(loaded.enabled_categories)),
    )
    assert [item.filename for item in kept] == ["gun.mb", "hero.mb", "matte.mb"]
    assert excluded[0].reason == "Missing asset category metadata"

    settings = AppSettings(
        demo_mode=True,
        output_root=str(tmp_path / "out"),
        categories_configured=loaded.categories_configured,
        enabled_categories=list(loaded.enabled_categories),
        include_overdue=False,
    )
    client = MockFlowClient(settings, fixture_root=tmp_path / "fixtures")
    result = ReviewQueryService(client, settings).run(
        client.get_project(1001),
        client.connect(),
        date.today(),
        Path(settings.output_root),
    )
    categories = {item.asset.category for item in result.files}
    assert "Character" in categories
    assert "Weapons" in categories
    assert "Environment" in categories


# Singular, plural, and alias spellings of a checked Flow name stay in Preview.
def test_checked_category_matches_flow_spelling_variants():
    selected = FilterConfig(enabled_categories=("Weapons", "Environment"))
    assert resolve_category("Weapon", selected) == ("Weapons", None)
    assert resolve_category("weapons", selected) == ("Weapons", None)
    assert resolve_category("env", selected) == ("Environment", None)
    blocked, reason = resolve_category("Matte Painting", selected)
    assert blocked is None
    assert reason == "Category not selected: Matte Painting"


# The wizard walks Flow, categories, file types, and project/user, then saves.
def test_wizard_demo_path_persists_choices_and_finishes(tmp_path: Path):
    from flow_review_downloader.first_run import FirstRunWizard

    root = tk.Tk()
    root.withdraw()
    try:
        wizard = FirstRunWizard(root, AppSettings(), tmp_path)
        root.update()
        assert wizard.step == 0
        assert wizard.demo_var.get() is False
        assert wizard.session_status_var.get() == "Not signed in yet"
        assert wizard.signin_btn.cget("text") == "Sign in with Autodesk ID..."
        assert wizard.signout_btn.cget("text") == "Sign out"
        assert "Flow Web Path" in wizard.step_var.get()
        wizard.go_next()
        assert wizard.step == 0
        assert "Demo mode" in wizard.message_var.get()

        wizard.demo_var.set(True)
        wizard._sync_flow_controls()
        wizard.test_btn.invoke()
        root.update()
        assert wizard._projects
        assert "DEMO MODE" in wizard.connection_var.get()

        wizard.go_next()
        assert wizard.step == 1
        assert [name for name, var in wizard._cat_vars.items() if var.get()] == [
            "Weapons",
            "Environment",
            "Items",
            "Vehicles",
            "Character",
            "Prop",
        ]
        wizard._cat_vars["Vehicles"].set(False)
        wizard.go_back()
        assert wizard.step == 0
        wizard.go_next()
        wizard.go_next()
        assert wizard.step == 2
        assert wizard._ext_vars[".mb"].get() is True
        assert wizard._ext_vars[".spp"].get() is True
        assert wizard._ext_vars[".ma"].get() is False
        wizard._ext_vars[".png"].set(True)

        wizard.go_next()
        assert wizard.step == 3
        assert "Demo Game" in wizard.project_combo.cget("values")
        assert any("Alex Reviewer" in label for label in wizard.reviewer_combo.cget("values"))
        destination = tmp_path / "reviews"
        wizard.dest_var.set(str(destination))
        wizard.finish()
        root.update()
        assert not wizard.winfo_exists()

        loaded = load_settings(tmp_path)
        assert loaded.first_run_complete is True
        assert loaded.demo_mode is True
        assert loaded.auth_method == "mock"
        assert loaded.project_id == 1001
        assert loaded.project_name == "Demo Game"
        assert loaded.reviewer_id == 42
        assert loaded.reviewer_name == "Alex Reviewer"
        assert loaded.enabled_categories == ["Weapons", "Environment", "Items", "Character", "Prop"]
        assert loaded.allowed_extensions == [".mb", ".spp", ".png"]
        assert loaded.output_root == str(destination)
        assert destination.is_dir()

        again = AppSettings(
            demo_mode=True,
            project_id=loaded.project_id,
            project_name=loaded.project_name,
            reviewer_id=loaded.reviewer_id,
            reviewer_name=loaded.reviewer_name,
            output_root=loaded.output_root,
            first_run_complete=True,
        )
        save_settings(again, tmp_path)
        assert should_run_first_run(load_settings(tmp_path)) is False
    finally:
        root.destroy()


# Building the main window does not pop the wizard. run_app() is what schedules it.
def test_main_window_stays_on_settings_until_run_app_opens_the_wizard(tmp_path: Path):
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
        titles = []
        for child in root.winfo_children():
            if isinstance(child, tk.Toplevel):
                titles.append(str(child.title()))
        assert "Set up FRIDA" not in titles
        assert "Setup wizard..." in _button_texts(app.settings_form)
    finally:
        root.destroy()


def _button_texts(widget: tk.Misc) -> list[str]:
    found = []

    def walk(node: tk.Misc) -> None:
        if node.winfo_class() in ("TButton", "Button"):
            found.append(str(node.cget("text")))
        for child in node.winfo_children():
            walk(child)

    walk(widget)
    return found


# Install.vbs is a hidden GUI launch. The PowerShell script still has the old safeguards.
def test_install_vbs_opens_a_hidden_gui_installer():
    install_vbs = (PACKAGE / "Install.vbs").read_text(encoding="ascii")
    assert "Scripting.FileSystemObject" in install_vbs
    assert "GetParentFolderName" in install_vbs
    assert "-STA" in install_vbs
    assert "-WindowStyle Hidden" in install_vbs
    assert "-File " in install_vbs
    assert r"app\scripts\Install.ps1" in install_vbs
    assert "Run(command, 0, True)" in install_vbs
    assert "Installing like a normal Windows program" not in install_vbs
    assert not (PACKAGE / "Install.bat").exists()

    install_ps1 = (PACKAGE / "app" / "scripts" / "Install.ps1").read_text(encoding="ascii")
    for snippet in (
        "Install FRIDA",
        "YES",
        "NO",
        "Browse...",
        "ProgressBar",
        "Back",
        "Cancel",
        "Checking Python",
        "Copying application files",
        "Setting up virtual environment",
        "Installing dependencies",
        "Creating Start Menu and Desktop shortcuts",
        "Registering the uninstaller",
        "--first-run",
        "setup.ini",
        "PythonPath.txt",
        "/XD .venv __pycache__ runtime scripts",
        "$PayloadRoot",
    ):
        assert snippet in install_ps1
    launch = install_ps1.split("Starting FRIDA", 1)[1].split("Show-FridaInstaller", 1)[0]
    assert '-m flow_review_downloader --first-run' in launch
    assert "Test-Path" not in launch
    assert '-Arguments "-m flow_review_downloader"' in install_ps1
    assert '-Arguments "-m flow_review_downloader --first-run"' not in install_ps1
    workflow = install_ps1.split("function Invoke-FridaInstall", 1)[1].split("function Prompt-ForPythonGui", 1)[0]
    assert "project_name" not in workflow
    assert "Demo Game" not in workflow


# A PC with no usable Python can browse to python.exe or open the official installer, then search again.
def test_missing_python_dialog_offers_download_and_retry():
    install_ps1 = (PACKAGE / "app" / "scripts" / "Install.ps1").read_text(encoding="ascii")
    assert "Start-Process" not in install_ps1
    assert "FRIDA needs Python 3.11 or newer with tkinter. Choose python.exe." not in install_ps1
    url = "https://www.python.org/downloads/windows/"
    assert install_ps1.count(url) >= 2

    gui = install_ps1.split("function Prompt-ForPythonGui", 1)[1].split("function Show-FridaInstaller", 1)[0]
    for snippet in (
        "Download Python...",
        "Try again",
        "Browse...",
        "OK",
        "Cancel",
        url,
        "UseShellExecute = $true",
        "DialogResult]::Retry",
        "Get-UsablePythons",
        "open its own windows",
        "tcl/tk and IDLE",
        "embeddable package",
        "You can stay on this window.",
        "Install Now",
        "python.exe",
    ):
        assert snippet in gui
    assert "tkinter" not in gui.lower()
    # Try again closes only this dialog, then searches again in the same loop.
    retry_at = gui.find("DialogResult]::Retry")
    search_at = gui.find("Get-UsablePythons")
    assert 0 <= retry_at < search_at
    assert "throw \"Install cancelled.\"" in gui
    assert gui.find("DialogResult]::Retry") < gui.find("throw \"Install cancelled.\"")

    console = install_ps1.split("function Prompt-ForPython {", 1)[1].split("function Get-UsablePythons", 1)[0]
    assert "Open the Python download page" in console
    assert "Try again" in console
    assert "Get-UsablePythons" in console
    assert "Open-PythonDownloadPage" in console
    assert "embeddable" in console

    usable = install_ps1.split("function Get-UsablePythons", 1)[1].split("function Ensure-Python", 1)[0]
    assert "Refresh-ProcessPath" in usable
    assert "Get-PythonCandidates" in usable
    assert "Test-PythonHasTk" in usable
    assert "WindowsApps" in usable

    ensure = install_ps1.split("function Ensure-Python", 1)[1].split("function Test-FridaDriveRoot", 1)[0]
    assert "Get-UsablePythons" in ensure
    assert "Prompt-ForPython" in ensure
    assert "Get-PythonCandidates" not in ensure

    opener = install_ps1.split("function Open-PythonDownloadPage", 1)[1].split("function Browse-ForPython", 1)[0]
    assert "Get-PythonDownloadUrl" in opener
    assert "UseShellExecute = $true" in opener


def _winforms_point_size(block: str, name: str) -> tuple[int, int, int, int]:
    point = re.search(
        rf"\${name}\.Location = New-Object System\.Drawing\.Point\((\d+), (\d+)\)",
        block,
    )
    size = re.search(
        rf"\${name}\.Size = New-Object System\.Drawing\.Size\((\d+), (\d+)\)",
        block,
    )
    assert point is not None and size is not None, name
    return tuple(int(part) for part in (*point.groups(), *size.groups()))


# The confirm screen asks Install FRIDA?, drops the YES/NO hint, and lines the avatar up with the buttons.
def test_install_confirm_lines_the_avatar_up_with_yes_and_no():
    install_ps1 = (PACKAGE / "app" / "scripts" / "Install.ps1").read_text(encoding="ascii")
    assert "YES installs FRIDA. NO closes this window." not in install_ps1
    welcome = install_ps1.split("$picture = ", 1)[1].split("$location = ", 1)[0]
    assert '$title.Text = "Install FRIDA?"' in welcome
    assert '$subtitle.Text = "Flow Review Item Download Assistant"' in welcome
    assert "$hint" not in welcome
    assert '$yes.Text = "YES"' in welcome
    assert '$no.Text = "NO"' in welcome
    _px, picture_y, _pw, picture_h = _winforms_point_size(welcome, "picture")
    _yx, yes_y, _yw, yes_h = _winforms_point_size(welcome, "yes")
    _nx, no_y, _nw, no_h = _winforms_point_size(welcome, "no")
    assert picture_y + picture_h == yes_y + yes_h == no_y + no_h
    assert "$script:WelcomePanel.Visible = $false" in install_ps1
    assert "$script:LocationPanel.Visible = $true" in install_ps1
    assert "$no.Add_Click({ $script:InstallerForm.Close() })" in install_ps1


# The standalone app tree matches the repo package and stays free of junk files.
def test_standalone_app_matches_root_and_stays_clean():
    root_pkg = REPO / "flow_review_downloader"
    stand_pkg = PACKAGE / "app" / "flow_review_downloader"
    root_names = sorted(path.name for path in root_pkg.glob("*.py"))
    stand_names = sorted(path.name for path in stand_pkg.glob("*.py"))
    assert root_names == stand_names
    assert "first_run.py" in root_names
    for name in root_names:
        assert (root_pkg / name).read_bytes() == (stand_pkg / name).read_bytes()

    junk = []
    for path in PACKAGE.rglob("*"):
        if not path.is_file() and path.name != "__pycache__":
            if path.name == "__pycache__":
                junk.append(str(path))
            continue
        if path.name == "__pycache__" or path.suffix == ".pyc":
            junk.append(str(path))
        if path.name in {"setup.ini", "PythonPath.txt"}:
            junk.append(str(path))
    assert junk == []


# Checked Flow names pass through with the site's spelling. Unchecked names do not.
def test_resolve_category_honors_arbitrary_flow_names():
    from flow_review_downloader.filters import FilterConfig, resolve_category

    selected = FilterConfig(enabled_categories=("Character", "Hero Prop", "Weapons"))
    assert resolve_category("Character", selected) == ("Character", None)
    assert resolve_category("Hero Prop", selected) == ("Hero Prop", None)
    assert resolve_category("weapon", selected) == ("Weapons", None)
    blocked, reason = resolve_category("Vehicle", selected)
    assert blocked is None
    assert reason == "Category not selected: Vehicle"
    legacy, legacy_reason = resolve_category("Character")
    assert legacy is None
    assert (legacy_reason or "").startswith("Character category excluded")
    props = FilterConfig(enabled_categories=("Prop",), treat_props_as_items=True)
    assert resolve_category("Prop", props) == ("Prop", None)


# schema valid_values, distinct Asset values, and a real project category field.
def test_live_category_discovery_merges_schema_and_distinct_values():
    from flow_review_downloader.flow_client import LiveFlowClient, merge_asset_categories
    from flow_review_downloader.mock_flow_client import DEMO_ASSET_CATEGORIES, MockFlowClient

    schema = {
        "sg_asset_type": {
            "properties": {"valid_values": {"value": ["Character", "Environment", ""]}}
        }
    }
    summary = {
        "groups": [
            {"group_value": "Character"},
            {"group_value": "environment"},
            {"group_value": "Vehicle"},
            {"group_value": ""},
            {"group_value": None},
        ]
    }
    project_schema = {
        "sg_type": {"properties": {"valid_values": {"value": ["Feature"]}}},
        "sg_asset_category": {"properties": {"valid_values": {"value": ["Matte Painting"]}}},
    }
    assert merge_asset_categories(schema, summary, None, project_schema) == [
        "Character",
        "Environment",
        "Vehicle",
        "Matte Painting",
    ]
    assert merge_asset_categories(
        {"sg_asset_type": {"properties": {"valid_values": {"value": []}}}},
        None,
        [{"sg_asset_type": "Character"}, {"sg_asset_type": ""}, {"sg_asset_type": "Hero Prop"}],
    ) == ["Character", "Hero Prop"]
    assert merge_asset_categories({}, {"groups": []}, []) == []

    class FakeSg:
        def schema_field_read(self, entity, field=None):
            if entity == "Asset" and field == "sg_asset_type":
                return {"sg_asset_type": {"properties": {"valid_values": {"value": []}}}}
            if entity == "Project":
                return {}
            return {}

        def summarize(self, *_args, **_kwargs):
            raise RuntimeError("summarize unavailable")

        def find(self, *_args, **_kwargs):
            return [{"sg_asset_type": "FX"}, {"sg_asset_type": None}]

    live = LiveFlowClient(AppSettings(site_url="https://studio.shotgrid.autodesk.com", demo_mode=False))
    live._connect_transport = lambda: FakeSg()
    assert live.list_asset_categories() == ["FX"]
    assert live.list_categories() == ["FX"]

    def offline():
        raise RuntimeError("offline")

    live._connect_transport = offline
    assert live.list_asset_categories() == []
    assert "Could not load categories" in live.lookup_asset_categories().detail

    class ProjectSg:
        def __init__(self):
            self.summary_filters = None
            self.schema_projects = []

        def schema_field_read(self, entity, field=None, project=None):
            self.schema_projects.append(project)
            if project:
                return {
                    "data": {
                        "sg_asset_type": {
                            "properties": {"valid_values": {"value": ["Weapon"]}}
                        }
                    }
                }
            return {"sg_asset_type": {"properties": {"valid_values": {"value": []}}}}

        def summarize(self, entity, filters, summary_fields, grouping=None):
            self.summary_filters = filters
            return {
                "groups": [
                    {"group_value": "Matte Painting"},
                    {"group_value": {"name": "FX"}},
                    {"group_value": ""},
                ]
            }

    project_sg = ProjectSg()
    live.settings.project_id = 122
    live._connect_transport = lambda: project_sg
    assert live.list_asset_categories() == ["Weapon", "Matte Painting", "FX"]
    assert project_sg.summary_filters == [["project", "is", {"type": "Project", "id": 122}]]
    assert {"type": "Project", "id": 122} in project_sg.schema_projects
    assert "project 122" in live.lookup_asset_categories().detail

    demo = MockFlowClient(AppSettings(demo_mode=True))
    assert demo.list_asset_categories() == list(DEMO_ASSET_CATEGORIES)
    assert demo.list_categories() == demo.list_asset_categories()


# Step 2 shows the connected site's names, including ones that start unchecked.
def test_wizard_grid_renders_exact_flow_category_names(tmp_path: Path):
    from flow_review_downloader.first_run import FirstRunWizard

    root = tk.Tk()
    root.withdraw()
    try:
        wizard = FirstRunWizard(root, AppSettings(), tmp_path)
        wizard.demo_var.set(True)
        wizard.go_next()
        root.update()
        assert wizard.step == 1
        assert list(wizard._cat_vars) == [
            "Weapons",
            "Environment",
            "Items",
            "Vehicles",
            "Character",
            "Prop",
        ]
        assert wizard._cat_vars["Character"].get() is True
        assert wizard._cat_vars["Prop"].get() is True
        assert "Select all" in _button_texts(wizard)
        assert "Deselect all" in _button_texts(wizard)
        wizard._category_grid.select_all()
        assert wizard._cat_vars["Character"].get() is True
        wizard._category_grid.deselect_all()
        assert wizard.collect_choices().enabled_categories == []
        wizard._cat_vars["Character"].set(True)
        assert wizard.collect_choices().enabled_categories == ["Character"]
    finally:
        root.destroy()


_EXPIRED_SESSION = (
    "Your Autodesk ID session has expired or is no longer valid. "
    "Click 'Sign in with Autodesk ID' to sign in again."
)


# The category error text is the same sentence Flow returns for a dead Autodesk session.
def test_session_reauth_required_matches_expired_autodesk_message():
    from flow_review_downloader.flow_client import FlowSessionExpiredError, session_reauth_required

    assert session_reauth_required(FlowSessionExpiredError("missing token"))
    assert session_reauth_required("Could not load categories from Flow: " + _EXPIRED_SESSION)
    assert session_reauth_required(
        "Not signed in with Autodesk ID yet. Click 'Sign in with Autodesk ID' to authenticate your session."
    )
    assert not session_reauth_required("Flow returned no sg_asset_type values.")
    assert not session_reauth_required("Authentication to https://studio.example failed: timed out")


# Next on the Flow step opens sign-in when the saved session is expired, then loads categories.
def test_expired_session_is_renewed_before_the_category_step(tmp_path: Path, monkeypatch):
    from flow_review_downloader.first_run import FirstRunWizard, FlowDirectory
    from flow_review_downloader.models import ProjectInfo, ReviewerInfo

    calls = {"probe": 0, "signin": 0}

    def probe(_settings, _secret=""):
        calls["probe"] += 1
        if calls["signin"] == 0:
            return FlowDirectory(ok=False, message=_EXPIRED_SESSION)
        reviewer = ReviewerInfo(id=7, name="Matt Goldman", login="mgoldman")
        return FlowDirectory(
            ok=True,
            message="Connected",
            projects=[ProjectInfo(id=122, name="Valor")],
            reviewers=[reviewer],
            reviewer=reviewer,
        )

    monkeypatch.setattr("flow_review_downloader.first_run.probe_flow_connection", probe)
    root = tk.Tk()
    root.withdraw()
    try:
        wizard = FirstRunWizard(root, AppSettings(), tmp_path)
        wizard.site_var.set("https://pubgm.shotgrid.autodesk.com")

        def decline_sign_in() -> bool:
            calls["signin"] += 0
            return False

        wizard._on_sign_in = decline_sign_in
        wizard.go_next()
        root.update()
        assert wizard.step == 0
        assert calls["probe"] == 1
        assert "expired" in wizard.message_var.get().lower()
        assert wizard.signin_btn.cget("text") == "Sign in with Autodesk ID..."
        assert wizard.category_reauth.winfo_manager() == ""

        def accept_sign_in() -> bool:
            calls["signin"] += 1
            return True

        wizard._on_sign_in = accept_sign_in
        wizard._fetch_category_listing = lambda: (
            ["Character", "Weapon", "Environment"],
            "Loaded 3 categories from Flow Asset.sg_asset_type.",
        )
        wizard.go_next()
        root.update()
        assert calls["signin"] == 1
        assert calls["probe"] == 3
        assert wizard.step == 1
        assert list(wizard._cat_vars) == ["Character", "Weapon", "Environment"]
        assert wizard._cat_vars["Character"].get() is True
        assert wizard.category_reauth.winfo_manager() == ""
        assert "at least one project category" not in wizard.message_var.get().lower()
    finally:
        root.destroy()


# Step 2 keeps a sign-in button when category load hits an expired session, then reloads.
def test_category_step_sign_in_reloads_live_categories(tmp_path: Path):
    from flow_review_downloader.first_run import FirstRunWizard

    ready = {"categories": False}
    calls = {"signin": 0}

    def fetch() -> tuple[list[str], str]:
        if ready["categories"]:
            return (
                ["Character", "Weapon", "Environment"],
                "Loaded 3 categories from Flow Asset.sg_asset_type.",
            )
        return [], "Could not load categories from Flow: " + _EXPIRED_SESSION

    def sign_in() -> bool:
        calls["signin"] += 1
        if calls["signin"] == 1:
            return False
        ready["categories"] = True
        return True

    root = tk.Tk()
    root.withdraw()
    try:
        wizard = FirstRunWizard(root, AppSettings(), tmp_path)
        wizard.site_var.set("https://pubgm.shotgrid.autodesk.com")
        wizard._accept_live_session = lambda _choices: True
        wizard._fetch_category_listing = fetch
        wizard._on_sign_in = sign_in
        wizard.go_next()
        root.update()
        assert wizard.step == 1
        assert calls["signin"] == 1
        assert wizard.category_reauth.winfo_manager() == "pack"
        assert wizard.category_signin_btn.cget("text") == "Sign in with Autodesk ID..."
        assert "expired" in wizard.message_var.get().lower()
        assert list(wizard._cat_vars) == []
        wizard.go_next()
        root.update()
        assert wizard.step == 1
        assert "Choose at least one project category." in wizard.message_var.get()
        assert wizard.category_reauth.winfo_manager() == "pack"
        wizard.category_signin_btn.invoke()
        root.update()
        assert calls["signin"] == 2
        assert list(wizard._cat_vars) == ["Character", "Weapon", "Environment"]
        assert wizard._cat_vars["Weapon"].get() is True
        assert wizard.category_reauth.winfo_manager() == ""
        assert "expired" not in wizard.category_status_var.get().lower()
        wizard.go_next()
        root.update()
        assert wizard.step == 2
    finally:
        root.destroy()


# Settings can refresh the grid from the connected client after first run.
def test_settings_refresh_shows_demo_categories(tmp_path: Path):
    from flow_review_downloader.settings import save_settings
    from flow_review_downloader.ui import AppController

    settings = AppSettings(demo_mode=True, enabled_categories=["Character", "Hero Prop"])
    save_settings(settings, tmp_path)
    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        loaded = load_settings(tmp_path)
        assert loaded.enabled_categories == ["Character", "Hero Prop"]
        app._show_view("preview")
        app._show_view("settings")
        app._refresh_category_grid()
        root.update()
        assert "Character" in app._cat_vars
        assert app._cat_vars["Character"].get() is True
        assert "Weapons" in app._cat_vars
        assert app._cat_vars["Weapons"].get() is False
        assert "Refresh categories" in _button_texts(root)
    finally:
        root.destroy()


# Install and uninstall are VBS launchers. PowerShell stays hidden and failures are shown.
def test_hidden_vbs_launcher_hides_install_and_uninstall():
    for name in ("Install.vbs", "Uninstall.vbs", "app/scripts/run_hidden.vbs"):
        text = (PACKAGE / name).read_text(encoding="ascii")
        assert "Scripting.FileSystemObject" in text
        assert "GetParentFolderName(WScript.ScriptFullName)" in text
        assert "-NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File " in text or "WindowStyle Hidden" in text
        assert "Run(command, 0, True)" in text
        assert "MsgBox" in text
        assert ".shown" in text
        assert all(byte < 128 for byte in text.encode("ascii"))

    install_ps1 = (PACKAGE / "app" / "scripts" / "Install.ps1").read_text(encoding="ascii")
    uninstall_ps1 = (PACKAGE / "app" / "scripts" / "Uninstall.ps1").read_text(encoding="ascii")
    for text, log_name in ((install_ps1, "install_error.log"), (uninstall_ps1, "uninstall_error.log")):
        assert "EnableVisualStyles" not in text
        assert "SetCompatibleTextRenderingDefault" not in text
        assert "Save-FridaFailure" in text
        assert log_name in text
        assert "MessageBox" in text
        assert "ScriptStackTrace" in text
        assert ".shown" in text
    assert "UninstallString" in install_ps1
    assert "wscript.exe" in install_ps1
    assert "run_hidden.vbs" in install_ps1
    assert "CreateNoWindow = $true" in install_ps1
    assert "Uninstall.vbs" in install_ps1
    assert 'start "" powershell.exe' not in install_ps1
    assert "Start-Process" not in install_ps1
    assert "CreateNoWindow = $true" in uninstall_ps1
    assert "wscript.exe" in uninstall_ps1
    assert "run_hidden.vbs" in uninstall_ps1
    assert "Start-Process" not in uninstall_ps1
    assert "taskkill" not in uninstall_ps1.lower()
    assert "cmd /c" not in uninstall_ps1.lower()
    assert "CurrentVersion\\Uninstall\\FRIDA" in uninstall_ps1
