"""Search All lists the latest already-reviewed file of one type in one category.

Purpose:
    A sprint review needs the newest reviewed payload, not the pending queue.
    Weapons plus .jpg returns one latest jpg per weapon asset. Older reviewed
    copies, pending files, and other categories stay out. The normal pending
    scan still ignores approved versions.

Connections:
    - Exercises review_query.ReviewQueryService.run_reviewed_search and
      mock_flow_client.MockFlowClient.find_reviewed_sources.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from flow_review_downloader.filters import is_reviewed_status
from flow_review_downloader.mock_flow_client import MockFlowClient
from flow_review_downloader.review_query import ReviewQueryService
from flow_review_downloader.settings import AppSettings


# Approved and viewed count as reviewed. Pending, omitted, and blank do not.
def test_reviewed_status_is_not_the_pending_queue():
    pending = ["rev", "pending_review"]
    assert is_reviewed_status("apr", pending) is True
    assert is_reviewed_status("vwd", pending) is True
    assert is_reviewed_status("cmpt", pending) is True
    assert is_reviewed_status("rev", pending) is False
    assert is_reviewed_status("pending_review", pending) is False
    assert is_reviewed_status("omt", pending) is False
    assert is_reviewed_status("", pending) is False


# Each weapon keeps its newest reviewed jpg. Pending and other categories drop out.
def test_search_all_keeps_the_latest_reviewed_file_per_asset(tmp_path: Path):
    settings = AppSettings(
        demo_mode=True,
        output_root=str(tmp_path),
        allowed_extensions=[".mb", ".spp", ".jpg"],
        enabled_categories=["Weapons", "Environment", "Items", "Vehicles"],
    )
    client = MockFlowClient(settings, fixture_root=tmp_path / "fx")
    result = ReviewQueryService(client, settings).run_reviewed_search(
        client.get_project(1001),
        client.connect(),
        date.today(),
        tmp_path,
        "Weapons",
        ".jpg",
    )
    names = sorted(src.filename for src in result.files)
    assert names == ["bow.jpg", "sword_latest.jpg"]
    assert all(src.asset.category == "Weapons" for src in result.files)
    sword = next(src for src in result.files if src.asset.code == "Sword_A")
    assert sword.version.code == "v012"
    assert any("Reviewed search: Weapons / .jpg" in line for line in result.diagnostics)


# The pending queue still hides approved versions, including the new reviewed jpgs.
def test_pending_scan_still_skips_reviewed_versions(tmp_path: Path):
    settings = AppSettings(demo_mode=True, output_root=str(tmp_path))
    client = MockFlowClient(settings, fixture_root=tmp_path / "fx")
    result = ReviewQueryService(client, settings).run(
        client.get_project(1001), client.connect(), date.today(), tmp_path
    )
    assert not any(src.filename == "sword_latest.jpg" for src in result.files)
    assert not any(src.version.code == "v001" and src.asset.code == "Sword_A" for src in result.files)
    assert any(src.version.code == "v002" for src in result.files)
