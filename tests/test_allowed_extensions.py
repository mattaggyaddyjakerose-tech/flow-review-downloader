"""Configurable search extensions for standalone files and ZIP members.

Purpose:
    Proves Settings stores allowed_extensions, older settings.json files keep
    the .mb/.spp default, and a reviewer-selected suffix such as .png, .mp4,
    or a custom .usd is kept in Preview and can be extracted. Unchecked
    suffixes stay in the exclusions log. .zip remains a container.

Connections:
    - Exercises settings.AppSettings, filters, archive_service, and
      review_query.ReviewQueryService with MockFlowClient.
"""

from __future__ import annotations

import json
import zipfile
from datetime import date
from pathlib import Path

from flow_review_downloader.archive_service import (
    ArchiveError,
    extract_selected_members,
    list_zip_members,
    eligible_payload_members,
)
from flow_review_downloader.filters import classify_filename, is_allowed_payload_filename
from flow_review_downloader.mock_flow_client import MockFlowClient
from flow_review_downloader.models import SourceKind
from flow_review_downloader.review_query import ReviewQueryService
from flow_review_downloader.settings import (
    AppSettings,
    load_settings,
    normalize_allowed_extensions,
    save_settings,
)


# A settings file written before this field existed still loads .mb and .spp.
def test_missing_allowed_extensions_key_defaults_to_mb_and_spp(tmp_path: Path):
    payload = {"demo_mode": True, "output_root": "D:/reviews", "project_name": "Valor"}
    (tmp_path / "settings.json").write_text(json.dumps(payload), encoding="utf-8")
    loaded = load_settings(tmp_path)
    assert loaded.allowed_extensions == [".mb", ".spp"]
    assert AppSettings().allowed_extensions == [".mb", ".spp"]
    assert normalize_allowed_extensions([".USD", "abc", ".zip", "bad ext"]) == [".usd", ".abc", ".zip"]


# Default rules still reject png. An explicit allowlist accepts png, mp4, and usd.
def test_selected_media_and_custom_extensions_are_payloads():
    assert not is_allowed_payload_filename("preview.png")
    assert classify_filename("clip.mp4")[0] == "prohibited"
    allowed = [".png", ".mp4", ".usd", ".mb"]
    assert is_allowed_payload_filename("preview.png", allowed)
    assert is_allowed_payload_filename("clip.MP4", allowed)
    assert classify_filename("hero.usd", allowed)[0] == "payload"
    assert classify_filename("example.mb.exe", allowed)[0] == "prohibited"
    assert classify_filename("pack.zip", allowed)[0] == "zip"
    assert classify_filename("pack.zip", [".zip", ".mb"])[0] == "payload"
    assert is_allowed_payload_filename("pack.zip", [".zip"])


# Demo Preview keeps checked types from loose files and ZIPs, and logs the rest.
def test_preview_includes_enabled_extensions_and_logs_the_rest(tmp_path: Path):
    settings = AppSettings(
        demo_mode=True,
        output_root=str(tmp_path / "out"),
        allowed_extensions=[".mb", ".spp", ".png", ".fbx", ".mp4", ".usd"],
    )
    client = MockFlowClient(settings, fixture_root=tmp_path / "fixtures")
    reviewer = client.connect()
    project = client.get_project(1001)
    result = ReviewQueryService(client, settings).run(
        project, reviewer, date.today(), Path(settings.output_root)
    )
    names = {f.filename for f in result.files}
    assert "preview.png" in names
    assert "mesh.fbx" in names
    assert any(name.lower().endswith(".mb") for name in names)
    assert "sculpt.ztl" not in names
    assert "example.mb.exe" not in names
    assert any("ztl" in (e.reason or "").lower() for e in result.exclusions)
    assert any("example.mb.exe" in (e.filename or "") for e in result.exclusions)
    zip_png = [
        f
        for f in result.files
        if f.kind == SourceKind.ZIP_MEMBER and f.filename.lower().endswith(".png")
    ]
    assert zip_png


# A png member extracts when it is allowed, and is refused under the default list.
def test_zip_member_download_follows_the_allowlist(tmp_path: Path):
    archive = tmp_path / "pack.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("shot.png", b"PNG-BYTES")
        zf.writestr("clip.mp4", b"MP4-BYTES")
        zf.writestr("hero.usd", b"USD-BYTES")
        zf.writestr("notes.txt", b"NO")
    members = list_zip_members(archive)
    allowed = [".png", ".mp4", ".usd"]
    eligible = eligible_payload_members(members, allowed)
    assert sorted(m.basename for m in eligible) == ["clip.mp4", "hero.usd", "shot.png"]
    assert eligible_payload_members(members) == []
    dest = tmp_path / "Fetch_02Dec2026"
    png = next(m for m in eligible if m.basename == "shot.png")
    written = extract_selected_members(
        archive,
        [(png.index, png.name)],
        dest,
        {png.index: "shot.png"},
        allowed=allowed,
    )
    assert (dest / "shot.png").read_bytes() == b"PNG-BYTES"
    assert written
    try:
        extract_selected_members(
            archive,
            [(png.index, png.name)],
            tmp_path / "blocked",
            {png.index: "shot.png"},
        )
        raised = False
    except ArchiveError:
        raised = True
    assert raised is True


# Save & Preview's stored list round-trips through settings.json.
def test_save_settings_persists_the_allowlist(tmp_path: Path):
    settings = AppSettings(
        demo_mode=True,
        output_root=str(tmp_path / "reviews"),
        allowed_extensions=[".mb", ".png", ".usd"],
    )
    save_settings(settings, tmp_path)
    loaded = load_settings(tmp_path)
    assert loaded.allowed_extensions == [".mb", ".png", ".usd"]
