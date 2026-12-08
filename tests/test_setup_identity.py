"""Step 4 of setup loads live projects and users, not the previous install.

Purpose:
    If an older settings.json is still present, --first-run must still offer
    every active Flow user and pre-select the signed-in person, not the old
    project and user. Uninstall deletes that file so a new install starts clean.
"""

from __future__ import annotations

import inspect
import tkinter as tk
from pathlib import Path

from flow_review_downloader.first_run import FlowDirectory, probe_flow_connection
from flow_review_downloader.models import ProjectInfo, ReviewerInfo
from flow_review_downloader.settings import AppSettings


def _saved_settings(tmp_path: Path) -> AppSettings:
    return AppSettings(
        site_url="https://pubgm.shotgrid.autodesk.com",
        auth_method="session",
        project_id=122,
        project_name="Project Valor",
        reviewer_id=9,
        reviewer_name="Roderick Weise",
        signed_in_user_name="Matt Goldman",
        user_login="mgoldman",
        first_run_complete=True,
        output_root=str(tmp_path),
    )


def _directory() -> FlowDirectory:
    return FlowDirectory(
        ok=True,
        message="Connected",
        projects=[
            ProjectInfo(id=122, name="Project Valor"),
            ProjectInfo(id=200, name="Other Show"),
        ],
        reviewers=[
            ReviewerInfo(id=9, name="Roderick Weise", login="rweise"),
            ReviewerInfo(id=3, name="Matt Goldman", login="mgoldman"),
        ],
        reviewer=ReviewerInfo(id=3, name="Matt Goldman", login="mgoldman"),
    )


# --first-run clears the old project and user, then selects the signed-in name.
def test_first_run_step_loads_live_users_and_drops_previous_install(monkeypatch, tmp_path: Path):
    from flow_review_downloader.first_run import FirstRunWizard

    seen = []

    def fake_probe(settings, secret=""):
        seen.append(settings)
        return _directory()

    monkeypatch.setattr("flow_review_downloader.first_run.probe_flow_connection", fake_probe)
    monkeypatch.setattr("flow_review_downloader.first_run.has_session_token", lambda site: True)

    root = tk.Tk()
    root.withdraw()
    try:
        wizard = FirstRunWizard(root, _saved_settings(tmp_path), tmp_path, reset_saved_identity=True)
        assert wizard.project_var.get() == ""
        assert wizard.reviewer_var.get() == ""
        wizard.show_step(3)
        root.update()
        assert seen
        assert seen[0].project_id is None
        assert seen[0].reviewer_id is None
        projects = list(wizard.project_combo.cget("values"))
        users = list(wizard.reviewer_combo.cget("values"))
        assert "Project Valor" in projects
        assert "Other Show" in projects
        assert wizard.project_var.get() == ""
        assert "Matt Goldman (mgoldman)" in users
        assert "Roderick Weise (rweise)" in users
        assert wizard.reviewer_var.get() == "Matt Goldman (mgoldman)"
        assert wizard._reviewer_id == 3
        assert wizard._project_id is None
    finally:
        root.destroy()


# Reopening setup from Settings keeps the current choice and still lists everyone.
def test_settings_wizard_keeps_current_user_and_lists_the_signed_in_person(monkeypatch, tmp_path: Path):
    from flow_review_downloader.first_run import FirstRunWizard

    monkeypatch.setattr(
        "flow_review_downloader.first_run.probe_flow_connection",
        lambda settings, secret="": _directory(),
    )
    monkeypatch.setattr("flow_review_downloader.first_run.has_session_token", lambda site: True)

    root = tk.Tk()
    root.withdraw()
    try:
        wizard = FirstRunWizard(root, _saved_settings(tmp_path), tmp_path, reset_saved_identity=False)
        assert wizard.project_var.get() == "Project Valor"
        assert wizard.reviewer_var.get() == "Roderick Weise"
        wizard.show_step(3)
        root.update()
        users = list(wizard.reviewer_combo.cget("values"))
        assert "Matt Goldman (mgoldman)" in users
        assert "Roderick Weise (rweise)" in users
        assert wizard.reviewer_var.get().startswith("Roderick Weise")
        assert not wizard.reviewer_var.get().startswith("Matt Goldman")
        assert wizard._reviewer_id == 9
    finally:
        root.destroy()


# The startup wizard is the path that forgets the previous project and user.
def test_run_app_resets_saved_project_and_user():
    from flow_review_downloader.ui import run_app

    source = inspect.getsource(run_app)
    assert "reset_saved_identity=True" in source


# A signed-in user past the first page is still in the active HumanUser list.
def test_list_reviewers_pages_past_two_hundred():
    from flow_review_downloader.flow_client import LiveFlowClient

    class Pager:
        def find(self, entity, filters, fields, order=None, limit=200, page=1):
            assert entity == "HumanUser"
            start = (page - 1) * limit
            rows = []
            for number in range(start + 1, min(start + limit, 250) + 1):
                name = "Matt Goldman" if number == 250 else f"User {number:03d}"
                rows.append({"id": number, "name": name, "login": f"u{number}"})
            return rows

    client = LiveFlowClient(
        AppSettings(
            demo_mode=False,
            site_url="https://pubgm.shotgrid.autodesk.com",
            auth_method="session",
        )
    )
    client._require = lambda: Pager()
    people = client.list_reviewers()
    assert len(people) == 250
    assert any(person.name == "Matt Goldman" and person.login == "u250" for person in people)


# The connection probe keeps the signed-in user even when the page omitted them.
def test_probe_adds_signed_in_user_missing_from_the_page(monkeypatch):
    class FakeClient:
        def __init__(self, settings, secret_override=None):
            self.settings = settings

        def test_connection(self):
            return True, "Connected", ReviewerInfo(id=3, name="Matt Goldman", login="mgoldman")

        def list_projects(self):
            return [ProjectInfo(id=200, name="Other Show")]

        def list_reviewers(self):
            return [ReviewerInfo(id=9, name="Roderick Weise", login="rweise")]

    monkeypatch.setattr("flow_review_downloader.first_run.LiveFlowClient", FakeClient)
    directory = probe_flow_connection(
        AppSettings(demo_mode=False, site_url="https://pubgm.shotgrid.autodesk.com"),
        "",
    )
    names = [person.name for person in directory.reviewers]
    assert names == ["Matt Goldman", "Roderick Weise"]


# setup.ini is the Python path file. Uninstall deletes saved user state.
def test_installer_does_not_store_project_user_in_setup_ini():
    root = Path(__file__).resolve().parent.parent
    install = (root / "standalone" / "FRIDA" / "app" / "scripts" / "Install.ps1").read_text(encoding="ascii")
    uninstall = (root / "standalone" / "FRIDA" / "app" / "scripts" / "Uninstall.ps1").read_text(encoding="ascii")
    assert "python_exe" in install
    assert "project_name" not in install
    assert "reviewer_name" not in install
    assert "Remove-FridaUserState" in uninstall
    for name in (
        "settings.json",
        "custom_avatar.png",
        ".secret_store",
        "auth_browser_profile",
        "install_path.txt",
        "FlowReviewDownloader",
    ):
        assert name in uninstall
    assert "cmdkey" in uninstall
    assert "/delete:" in uninstall
