"""Regression tests for Refresh after FRIDA has been left open overnight.

Purpose:
    Proves a long-lived window picks up a Flow submission posted after midnight
    without a process restart:
    1. A review date still pinned to "today" rolls forward when the calendar day
       changes. A date the user typed does not.
    2. Versions posted after the stale window's end stay hidden until that roll.
       `include_overdue` only pulls earlier pending reviews, not newer ones.
    3. Refresh closes the cached Shotgun session, drops the schema cache, and
       re-reads the session token so the next query and Flow-host cookie match
       a client created at startup.
    4. The Preview table is rebuilt from the new scan, including a submission
       that the stale session could not see.

Connections:
    - Exercises `ui.AppController`, `flow_client.LiveFlowClient`,
      `review_query.local_day_bounds`, and `mock_flow_client.MockFlowClient`.
"""

from __future__ import annotations

import sys
import time
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import tkinter as tk

from flow_review_downloader.flow_client import LiveFlowClient
from flow_review_downloader.mock_flow_client import MockFlowClient
from flow_review_downloader.paths import format_review_date, review_folder_name
from flow_review_downloader.review_query import local_day_bounds
from flow_review_downloader.settings import AppSettings, save_settings


# Half-open UTC window for a calendar day. A 00:30 submission is the next day.
def test_utc_window_ends_at_the_next_midnight():
    _start, _end, start_iso, end_iso = local_day_bounds(date(2026, 12, 2), "UTC")
    assert start_iso == "2026-12-02T00:00:00Z"
    assert end_iso == "2026-12-03T00:00:00Z"
    posted = datetime(2026, 12, 3, 0, 30, tzinfo=timezone.utc)
    start_dt = datetime(2026, 12, 2, tzinfo=timezone.utc)
    end_dt = datetime(2026, 12, 3, tzinfo=timezone.utc)
    assert not (start_dt <= posted < end_dt)
    _start_today, _end_today, today_start, today_end = local_day_bounds(date(2026, 12, 3), "UTC")
    assert today_start == "2026-12-03T00:00:00Z"
    assert today_end == "2026-12-04T00:00:00Z"
    assert datetime.fromisoformat(today_start.replace("Z", "+00:00")) <= posted
    assert posted < datetime.fromisoformat(today_end.replace("Z", "+00:00"))


# In-memory Shotgun stand-in. Each instance snapshots the version list at construction.
class _SnapshotSG:
    # Capture the token and the versions that existed when this session opened.
    def __init__(self, site, session_token=None, **_kwargs):
        self.site = site
        self.session_token = session_token
        self.closed = False
        self.cookie_tokens: list[str] = []
        self.versions = [dict(row) for row in _SHARED["versions"]]
        _INSTANCES.append(self)

    # Record that Refresh closed this HTTP session.
    def close(self) -> None:
        self.closed = True

    # Minimal Flow schema so pending-review detection and Task.task_reviewers work.
    def schema_field_read(self, entity_type: str):
        return _SCHEMAS.get(entity_type, {})

    # Return the snapshot taken at construction, not the live shared list.
    def find(self, entity, filters, fields, order=None, limit=200, page=1):
        if page > 1:
            return []
        if entity == "Project":
            return [{"id": 122, "name": "Valor", "code": "VAL"}]
        if entity == "Task":
            return [dict(task) for task in _TASKS]
        if entity == "Version":
            return [dict(row) for row in self.versions]
        return []

    # Cookie opener uses whatever session token this object was built with.
    def get_auth_cookie_handler(self):
        self.cookie_tokens.append(self.session_token or "")
        return object()

    # Sentinel opener so the test can see which token the cookie was built from.
    def _build_opener(self, _handler):
        return ("opener", self.session_token)


_SHARED: dict[str, list] = {"versions": []}
_INSTANCES: list[_SnapshotSG] = []
_TASKS = [
    {
        "id": 1001,
        "content": "Model",
        "sg_status_list": "wtg",
        "entity": {"type": "Asset", "id": 501, "name": "Rifle"},
        "task_reviewers": [{"type": "HumanUser", "id": 77}],
    }
]
_SCHEMAS = {
    "Task": {
        "id": {},
        "content": {},
        "entity": {},
        "sg_status_list": {},
        "task_reviewers": {},
        "updated_at": {},
        "created_at": {},
    },
    "Version": {
        "id": {},
        "code": {},
        "sg_status_list": {
            "properties": {
                "valid_values": {"value": ["rev", "apr"]},
                "display_values": {"value": {"rev": "Pending Review", "apr": "Approved"}},
            }
        },
        "entity": {},
        "sg_task": {},
        "created_at": {},
        "updated_at": {},
        "user": {},
        "description": {},
    },
}


# One pending Version row linked to the active review task.
def _version(version_id: int, code: str, created_at: datetime) -> dict:
    return {
        "id": version_id,
        "code": code,
        "sg_status_list": "rev",
        "entity": {"type": "Asset", "id": 501, "name": "Rifle"},
        "sg_task": {"type": "Task", "id": 1001, "name": "Model"},
        "created_at": created_at,
        "attachments": [],
    }


# Install a fake shotgun_api3 and a keyring token that tests can rotate.
def _install_fake_shotgun(monkeypatch, token_box: dict[str, str]) -> None:
    module = types.ModuleType("shotgun_api3")
    module.Shotgun = _SnapshotSG
    module.AuthenticationFault = type("AuthenticationFault", (Exception,), {})
    monkeypatch.setitem(sys.modules, "shotgun_api3", module)
    monkeypatch.setattr(
        "flow_review_downloader.flow_client.load_secret",
        lambda _name: token_box["token"],
    )


# A cached session misses a submission posted after it connected, until Refresh reconnects.
def test_stale_session_misses_a_post_midnight_submission_until_rescan(monkeypatch):
    _SHARED["versions"] = [
        _version(1, "rifle_yesterday", datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc))
    ]
    _INSTANCES.clear()
    token_box = {"token": "token-at-startup"}
    _install_fake_shotgun(monkeypatch, token_box)
    client = LiveFlowClient(
        AppSettings(
            demo_mode=False,
            auth_method="session",
            site_url="https://studio.shotgrid.autodesk.com",
            timezone="UTC",
            reviewer_id=77,
        )
    )
    client._connect_transport()
    assert _INSTANCES[0].session_token == "token-at-startup"

    # Posted at 00:30 UTC on the new day, after this process had already connected.
    _SHARED["versions"].append(
        _version(2, "rifle_overnight", datetime(2026, 12, 3, 0, 30, tzinfo=timezone.utc))
    )
    stale_rows = client.find_review_sources(
        122, 77, "2026-12-03T00:00:00Z", "2026-12-04T00:00:00Z", True
    )
    assert [row["id"] for row in stale_rows] == [1]
    assert 2 not in {row["id"] for row in stale_rows}

    # A failed schema read must not stick around for the next scan either.
    client._field_cache["Task"] = {}
    client._field_cache["Version"] = {}
    token_box["token"] = "token-refreshed"
    client.prepare_for_rescan()
    assert client._sg is None
    assert client._field_cache == {}
    assert client._active_session_token is None
    assert _INSTANCES[0].closed is True

    # Same fresh session, stale review date: the new submission is "newer" and dropped.
    yesterday_rows = client.find_review_sources(
        122, 77, "2026-12-02T00:00:00Z", "2026-12-03T00:00:00Z", True
    )
    assert [row["id"] for row in yesterday_rows] == [1]
    assert any("newer than the selected date" in line for line in client.last_scan_diagnostics)
    assert _INSTANCES[-1].session_token == "token-refreshed"

    today_rows = client.find_review_sources(
        122, 77, "2026-12-03T00:00:00Z", "2026-12-04T00:00:00Z", True
    )
    assert {row["id"] for row in today_rows} == {1, 2}
    opener = client._build_http_opener(
        "https://studio.shotgrid.autodesk.com/file_serve/attachment/9"
    )
    assert opener == ("opener", "token-refreshed")
    assert _INSTANCES[0].cookie_tokens == []
    assert _INSTANCES[-1].cookie_tokens == ["token-refreshed"]


# Demo client that hides today's new version until prepare_for_rescan runs.
class _HideUntilRefresh(MockFlowClient):
    # Start with the new submission invisible, as if the session snapshotted the queue.
    def __init__(self, settings: AppSettings, fixture_root):
        super().__init__(settings, fixture_root=fixture_root)
        self.prepare_calls = 0
        self._posted_visible = False

    # Refresh drops the snapshot. The base implementation is a no-op for demo mode.
    def prepare_for_rescan(self) -> None:
        super().prepare_for_rescan()
        self.prepare_calls += 1
        self._posted_visible = True

    # Filter the demo catalog the same way a stale version cache would.
    def find_review_sources(
        self, project_id, reviewer_id, day_start_utc, day_end_utc, include_overdue
    ):
        rows = super().find_review_sources(
            project_id, reviewer_id, day_start_utc, day_end_utc, include_overdue
        )
        if self._posted_visible:
            return rows
        return [row for row in rows if row.get("version", {}).get("code") != "v003"]


# Run Thread targets inline so Tk callbacks stay on the test's main thread.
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


# Turn a scan-failure dialog into an assertion so the test does not block on Tk.
def _fail_dialog(*args, **_kwargs):
    raise AssertionError(f"scan error dialog: {args}")


# Open a configured demo window and stop before the deferred startup scan.
def _open_demo(tmp_path, monkeypatch):
    monkeypatch.setattr("flow_review_downloader.ui.messagebox.showerror", _fail_dialog)
    # root.after() from a real worker raises unless the Tk main loop is running.
    monkeypatch.setattr("flow_review_downloader.ui.threading.Thread", _InlineThread)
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
            timezone="UTC",
        ),
        appdata,
    )
    root = tk.Tk()
    from flow_review_downloader.ui import AppController

    app = AppController(root, appdata)
    root.update()
    try:
        root.after_cancel(app._startup_after)
    except tk.TclError:
        pass
    app._hide_thinking()
    app.client = _HideUntilRefresh(app.settings, tmp_path / "fx")
    assert app._connect_for_preview()
    return root, app


# Pump Tk until the background scan applies its result on the main thread.
def _wait_for_scan(root: tk.Tk, app, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if not app._scanning:
            root.update()
            return
        time.sleep(0.02)
    raise AssertionError("Refresh scan did not finish")


# Joined text of every Preview row, used to prove the Treeview was rebuilt.
def _table_lines(app) -> list[str]:
    lines = []
    for iid in app.tree.get_children():
        values = app.tree.item(iid, "values")
        lines.append(" ".join(str(value) for value in values))
    return lines


# Pinned "today" moves after midnight. A typed historical date stays, and Today pins again.
def test_pinned_review_date_rolls_after_midnight_and_a_typed_date_does_not(tmp_path):
    from flow_review_downloader.ui import AppController

    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        yesterday = date.today() - timedelta(days=1)
        app._pinned_today = yesterday
        app.date_var.set(format_review_date(yesterday))
        assert app._roll_pinned_review_date() is True
        assert app._parse_date() == date.today()
        assert app._pinned_today == date.today()
        assert app._roll_pinned_review_date() is False

        historical = date.today() - timedelta(days=4)
        app.date_var.set(format_review_date(historical))
        app._note_review_date_edit()
        assert app._pinned_today is None
        assert app._roll_pinned_review_date() is False
        assert app._parse_date() == historical

        app._set_today()
        assert app._pinned_today == date.today()
        assert app._parse_date() == date.today()
    finally:
        root.destroy()


# Refresh after an overnight pin rolls the date, reconnects, and repaints the new submission.
def test_refresh_after_midnight_shows_the_new_submission(tmp_path, monkeypatch):
    root, app = _open_demo(tmp_path, monkeypatch)
    try:
        yesterday = date.today() - timedelta(days=1)
        app._pinned_today = yesterday
        app.date_var.set(format_review_date(yesterday))
        app.tree.insert(
            "",
            tk.END,
            iid="stale-row",
            values=("STALE", "1d", "Weapons", "Model / v000", "stale.mb", "Direct", "1 B", "[x]"),
        )
        app._start_scan("refresh")
        _wait_for_scan(root, app)

        assert app.client.prepare_calls == 1
        assert app._parse_date() == date.today()
        assert app.date_var.get() == format_review_date(date.today())
        assert app.preview is not None
        assert app.preview.destination.endswith(review_folder_name(date.today()))
        assert review_folder_name(date.today()).startswith("Fetch_")
        assert app.dest_var.get() == app.preview.destination
        codes = {row.version.code for row in app._rows}
        assert "v003" in codes
        assert "v099" not in codes
        lines = _table_lines(app)
        assert "stale-row" not in app.tree.get_children()
        assert any("v003" in line and "sword_A.mb" in line for line in lines)
        assert app.summary_var.get().startswith("Selected")
    finally:
        if app._scanning:
            app._scan_cancel.set()
            _wait_for_scan(root, app)
        root.destroy()


# A review date the user chose is not moved, but Refresh still drops the stale session.
def test_refresh_keeps_an_explicit_past_date_and_still_rebuilds_the_table(tmp_path, monkeypatch):
    root, app = _open_demo(tmp_path, monkeypatch)
    try:
        yesterday = date.today() - timedelta(days=1)
        app._pinned_today = None
        app.date_var.set(format_review_date(yesterday))
        app._start_scan("refresh")
        _wait_for_scan(root, app)

        assert app.client.prepare_calls == 1
        assert app._parse_date() == yesterday
        assert app.date_var.get() == format_review_date(yesterday)
        assert app.preview is not None
        assert app.preview.destination.endswith(review_folder_name(yesterday))
        assert Path(app.preview.destination).name.startswith("Fetch_")
        assert app.dest_var.get() == app.preview.destination
        codes = {row.version.code for row in app._rows}
        # Yesterday's pending sword is listed. Today's new sword and plaza are not.
        assert "v002" in codes
        assert "v003" not in codes
        assert "v012" not in codes
        lines = _table_lines(app)
        assert any("v002" in line for line in lines)
        assert all("v003" not in line for line in lines)
    finally:
        if app._scanning:
            app._scan_cancel.set()
            _wait_for_scan(root, app)
        root.destroy()
