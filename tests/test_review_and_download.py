"""Integration-style unit tests for settings persistence, demo review scans, downloads, and LiveFlowClient guards.

Purpose:
    Exercises end-to-end workflows using `MockFlowClient` and `DownloadManager`:
    remembering/clearing saved projects, category/extension/date/overdue filtering,
    partial selection downloads, skipping unchecked ZIPs, rerun idempotency,
    and verifying Live mode never silently falls back to MockFlowClient.

Connections:
    - Tests `settings.py`, `mock_flow_client.py`, `review_query.py`,
      `download_manager.py`, and `flow_client.py`.
"""

from datetime import date, timedelta
from pathlib import Path

from flow_review_downloader.download_manager import DownloadManager
from flow_review_downloader.mock_flow_client import MockFlowClient
from flow_review_downloader.models import SourceKind, TransferStatus
from flow_review_downloader.paths import format_review_date
from flow_review_downloader.review_query import ReviewQueryService
from flow_review_downloader.settings import AppSettings, save_settings, load_settings


# Verify saved project_id and project_name persist across load_settings() and can be cleanly cleared.
def test_settings_remember_project(tmp_path: Path):
    s = AppSettings(demo_mode=True, project_id=1001, project_name="Demo Game", output_root=str(tmp_path))
    save_settings(s, tmp_path)
    loaded = load_settings(tmp_path)
    assert loaded.project_id == 1001
    assert loaded.project_name == "Demo Game"
    loaded.project_id = None
    loaded.project_name = ""
    save_settings(loaded, tmp_path)
    assert load_settings(tmp_path).project_id is None


# Verify today's demo scan enforces category allowlist, .mb/.spp extensions, status filtering, and unresolved ZIPs.
def test_today_queue_categories_extensions_and_exclusions(tmp_path: Path):
    settings = AppSettings(demo_mode=True, output_root=str(tmp_path / "out"), include_overdue=False)
    client = MockFlowClient(settings, fixture_root=tmp_path / "fixtures")
    reviewer = client.connect()
    project = client.get_project(1001)
    assert project is not None
    result = ReviewQueryService(client, settings).run(
        project, reviewer, date.today(), Path(settings.output_root)
    )

    cats = {f.asset.category for f in result.files}
    assert cats <= {"Weapons", "Environment", "Items", "Vehicles"}
    assert "Character" not in cats

    exts = {f.filename.rsplit(".", 1)[-1].lower() for f in result.files}
    assert exts <= {"mb", "spp"}

    # Character hero files excluded
    assert not any("hero" in f.filename.lower() for f in result.files)
    assert any("Character" in (e.reason or "") or "character" in (e.reason or "").lower() for e in result.exclusions)

    # PNG / exe excluded
    assert any("png" in (e.reason or "").lower() for e in result.exclusions)
    assert any("example.mb.exe" in (e.filename or "") for e in result.exclusions)

    # Uppercase extensions allowed
    assert any(f.filename.endswith(".MB") or f.filename.endswith(".mb") for f in result.files)

    # Unresolved ZIP present separately
    assert any(u.kind == SourceKind.UNRESOLVED_ZIP for u in result.unresolved_archives)

    # Approved completed version excluded via status
    assert not any(f.version.code == "v001" and f.asset.code == "Sword_A" for f in result.files)

    # Future date excluded
    assert not any(f.version.code == "v099" for f in result.files)


# Verify every earlier pending review is listed even when an old settings file turned the flag off.
def test_earlier_pending_reviews_always_included(tmp_path: Path):
    settings = AppSettings(demo_mode=True, output_root=str(tmp_path), include_overdue=False)
    save_settings(settings, tmp_path / "appdata")
    loaded = load_settings(tmp_path / "appdata")
    assert loaded.include_overdue is False
    client = MockFlowClient(loaded, fixture_root=tmp_path / "fx")
    result = ReviewQueryService(client, loaded).run(
        client.get_project(1001), client.connect(), date.today(), tmp_path
    )
    assert any(f.version.code == "v002" for f in result.files)
    assert any("Include earlier pending reviews: True" in line for line in result.diagnostics)


# Verify scanning a project with no assigned reviews returns an empty file list.
def test_wrong_project_or_reviewer_empty(tmp_path: Path):
    settings = AppSettings(demo_mode=True, output_root=str(tmp_path))
    client = MockFlowClient(settings, fixture_root=tmp_path / "fx")
    other = client.get_project(1002)
    result = ReviewQueryService(client, settings).run(
        other, client.connect(), date.today(), tmp_path
    )
    assert result.files == []


# Verify selecting tomorrow's review date includes versions scheduled for tomorrow and labels DDMonYYYY accurately.
def test_future_date_boundary(tmp_path: Path):
    settings = AppSettings(demo_mode=True, output_root=str(tmp_path))
    client = MockFlowClient(settings, fixture_root=tmp_path / "fx")
    tomorrow = date.today() + timedelta(days=1)
    result = ReviewQueryService(client, settings).run(
        client.get_project(1001), client.connect(), tomorrow, tmp_path
    )
    assert any(f.version.code == "v099" for f in result.files)
    assert format_review_date(tomorrow) == result.review_date_label


# Verify partial selection writes only chosen direct + ZIP-member payloads, omits ZIPs/PNGs, and skips on rerun.
def test_partial_selection_download_and_zip_extract(tmp_path: Path):
    settings = AppSettings(
        demo_mode=True,
        output_root=str(tmp_path / "reviews"),
        transfer_concurrency=2,
    )
    client = MockFlowClient(settings, fixture_root=tmp_path / "fx")
    project = client.get_project(1001)
    reviewer = client.connect()
    result = ReviewQueryService(client, settings).run(
        project, reviewer, date.today(), Path(settings.output_root)
    )

    # Pick one direct file and one zip member; leave others unchecked
    directs = [f for f in result.files if f.kind == SourceKind.DIRECT]
    zips = [f for f in result.files if f.kind == SourceKind.ZIP_MEMBER]
    assert directs and zips
    chosen = [directs[0], zips[0]]

    mgr = DownloadManager(settings, app_data_dir=tmp_path / "appdata")
    plan = mgr.build_plan(project, result.review_date_label, Path(result.destination), chosen)

    def fetch(source, dest, progress):
        return client.download_attachment_to(source, dest, progress=progress)

    summary = mgr.execute(plan, fetch_bytes=fetch)
    assert summary.failed_count == 0
    assert summary.success_count == 2
    dest = Path(result.destination)
    saved = list(dest.glob("*"))
    assert len(saved) == 2
    assert all(p.suffix.lower() in {".mb", ".spp"} for p in saved)
    assert not list(dest.glob("*.zip"))
    assert not list(dest.glob("*.png"))

    # A second FETCH of the same checked files re-downloads and overwrites them.
    summary2 = mgr.execute(plan, fetch_bytes=fetch)
    assert summary2.failed_count == 0
    assert summary2.success_count == 2
    assert all(o.status == TransferStatus.COMPLETE for o in summary2.outcomes)


# Verify DownloadManager skips downloading parent ZIP archives when zero members from that ZIP are selected.
def test_uncheck_all_zip_members_skips_archive(tmp_path: Path):
    settings = AppSettings(demo_mode=True, output_root=str(tmp_path / "reviews"))
    client = MockFlowClient(settings, fixture_root=tmp_path / "fx")
    result = ReviewQueryService(client, settings).run(
        client.get_project(1001), client.connect(), date.today(), Path(settings.output_root)
    )
    # Only non-zip files
    chosen = [f for f in result.files if f.kind == SourceKind.DIRECT][:1]
    mgr = DownloadManager(settings, app_data_dir=tmp_path / "appdata")
    plan = mgr.build_plan(
        result.project, result.review_date_label, Path(result.destination), chosen
    )
    assert plan.archives_needed == {}
    summary = mgr.execute(plan, fetch_bytes=lambda s, d, p: client.download_attachment_to(s, d))
    assert summary.success_count == 1


# Verify MockFlowClient.discover_schema() reports healthy demo diagnostics.
def test_diagnose_mock():
    client = MockFlowClient()
    client.connect()
    diag = client.discover_schema()
    assert diag.authenticated
    assert diag.queue_mapping_ok
    assert any("DEMO" in n for n in diag.notes)


# Verify launch_create() reports a clean error when the configured executable path does not exist.
def test_launch_create_reports_missing():
    client = MockFlowClient(AppSettings(create_launch_path="C:/definitely/missing/Create.exe"))
    ok, msg = client.launch_create()
    assert ok is False
    assert "Could not find" in msg or "missing" in msg.lower() or "Failed" in msg or "DEMO" in msg


# Verify Live mode always instantiates LiveFlowClient and auto-normalizes stale auth_method="mock" on load.
def test_live_mode_never_uses_mock_client_even_with_stale_auth_method(tmp_path: Path):
    from flow_review_downloader.flow_client import LiveFlowClient, create_client

    s = AppSettings(demo_mode=False, auth_method="mock", output_root=str(tmp_path))
    save_settings(s, tmp_path)
    loaded = load_settings(tmp_path)
    assert loaded.demo_mode is False
    assert loaded.auth_method == "session"
    assert isinstance(create_client(s), LiveFlowClient)
    assert isinstance(create_client(loaded), LiveFlowClient)

    s2 = AppSettings(
        demo_mode=False,
        auth_method="mock",
        script_name="my_script",
        output_root=str(tmp_path),
    )
    save_settings(s2, tmp_path)
    loaded2 = load_settings(tmp_path)
    assert loaded2.auth_method == "script"


# Verify LiveFlowClient can list projects/reviewers before a reviewer_id is chosen, while connect() requires one.
def test_live_client_lists_projects_and_reviewers_without_reviewer_id():
    import pytest
    from flow_review_downloader.flow_client import FlowReviewerRequiredError, LiveFlowClient

    class FakeSG:
        def find(self, entity, filters, fields, **kwargs):
            if entity == "Project":
                return [{"id": 7, "name": "Studio Project", "code": "SP"}]
            if entity == "HumanUser":
                return [{"id": 99, "name": "Matt Goldman", "login": "mgoldman"}]
            return []

        def find_one(self, entity, filters, fields):
            return None

    settings = AppSettings(
        demo_mode=False,
        site_url="https://studio.shotgrid.autodesk.com",
        auth_method="script",
        script_name="review_dl",
        reviewer_id=None,
    )
    client = LiveFlowClient(settings)
    client._sg = FakeSG()

    projects = client.list_projects()
    assert len(projects) == 1 and projects[0].name == "Studio Project"
    reviewers = client.list_reviewers()
    assert len(reviewers) == 1 and reviewers[0].login == "mgoldman"
    with pytest.raises(FlowReviewerRequiredError):
        client.connect()

