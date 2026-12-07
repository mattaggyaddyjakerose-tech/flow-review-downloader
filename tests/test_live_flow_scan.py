"""Unit and local-HTTP integration tests for LiveFlowClient scanning, Range ZIP/size probing, auth downloads, and Preview sorting.

Purpose:
    Tests Flow Create My Reviews scanning (`Task.task_reviewers` + pending
    `Version` + linked `PublishedFile` / `Attachment` / `Note`), HTTP Range
    auto-inspection of remote ZIP archives, direct file size probing, Flow-host
    `_session_id` cookie-authenticated downloads, HTML/local-path guards,
    version age & column sorting, and per-file download progress callbacks.

Connections:
    - Tests `flow_client.py`, `review_query.py`, `archive_service.py`,
      `download_manager.py`, `models.py`, and `ui.py` (`_fmt_age_days`,
      `sort_preview_rows`).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from flow_review_downloader.flow_client import LiveFlowClient
from flow_review_downloader.models import ProjectInfo, ReviewerInfo, SourceKind
from flow_review_downloader.review_query import ReviewQueryService
from flow_review_downloader.settings import AppSettings, QueueMapping


# In-memory Shotgun API stub replicating Flow Production Tracking Task/Version/Asset/PublishedFile/Note/Attachment schemas.
class _FakeLiveSG:
    """In-memory mock of shotgun_api3.Shotgun mimicking a Flow Production Tracking site."""

    # Seed realistic schemas and multi-day pending review records (Project Valor / Ritual & AKM weapons).
    def __init__(self) -> None:
        self.schemas: dict[str, dict[str, Any]] = {
            "Task": {
                "id": {},
                "content": {},
                "entity": {},
                "sg_status_list": {},
                "task_reviewers": {},
                "due_date": {},
                "updated_at": {},
                "created_at": {},
            },
            "Version": {
                "id": {},
                "code": {},
                "name": {},
                "sg_status_list": {
                    "properties": {
                        "valid_values": {"value": ["rev", "vwd", "apr", "na"]},
                        "display_values": {
                            "value": {
                                "rev": "Pending Review",
                                "vwd": "Viewed",
                                "apr": "Approved",
                                "na": "N/A",
                            }
                        },
                    }
                },
                "entity": {},
                "sg_task": {},
                "user": {},
                "created_at": {},
                "updated_at": {},
                "description": {},
                "sg_uploaded_movie": {},
                "sg_path_to_geometry": {},
                "attachments": {},
            },
            "Asset": {"id": {}, "code": {}, "sg_asset_type": {}},
            "PublishedFile": {
                "id": {},
                "code": {},
                "name": {},
                "path": {},
                "path_cache": {},
                "version": {},
                "task": {},
                "entity": {},
                "version_number": {},
                "created_at": {},
            },
            "Attachment": {
                "id": {},
                "filename": {},
                "this_file": {},
                "file_size": {},
                "attachment_links": {},
            },
            "Note": {"id": {}, "attachments": {}, "note_links": {}},
        }
        self.tasks = [
            {
                "id": 1001,
                "content": "Asset Library Final Package",
                "entity": {"type": "Asset", "id": 501, "name": "Ritual Weapon Asset Library"},
                "sg_status_list": "wtg",
                "task_reviewers": [{"type": "HumanUser", "id": 77}],
            },
            {
                "id": 1002,
                "content": "Gun Blockout",
                "entity": {"type": "Asset", "id": 502, "name": "Ritual M60 - Premium"},
                "sg_status_list": "wtg",
                "task_reviewers": [{"type": "HumanUser", "id": 77}],
            },
            {
                "id": 1003,
                "content": "Blockout",
                "entity": {"type": "Asset", "id": 503, "name": "AKM - Junkyard Dog - Triumph"},
                "sg_status_list": "ip",
                "task_reviewers": [{"type": "HumanUser", "id": 77}],
            },
            {
                "id": 1004,
                "content": "Old Done Task",
                "entity": {"type": "Asset", "id": 504, "name": "Finished Sword"},
                "sg_status_list": "fin",
                "task_reviewers": [{"type": "HumanUser", "id": 77}],
            },
        ]
        self.versions = [
            {
                "id": 2001,
                "code": "ritual_weapons_v003",
                "name": "Final package",
                "sg_status_list": "rev",
                "entity": {"type": "Asset", "id": 501, "name": "Ritual Weapon Asset Library"},
                "sg_task": {"type": "Task", "id": 1001, "name": "Asset Library Final Package"},
                "created_at": datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc),
                "sg_uploaded_movie": {"name": "turntable.mp4", "url": "https://cdn.shotgunstudio.com/t.mp4"},
                "attachments": [],
            },
            {
                "id": 2002,
                "code": "ritual_m60_v002",
                "name": "Blockout pass",
                "sg_status_list": "rev",
                "entity": {"type": "Asset", "id": 502, "name": "Ritual M60 - Premium"},
                "sg_task": {"type": "Task", "id": 1002, "name": "Gun Blockout"},
                "created_at": datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc),
                "sg_uploaded_movie": None,
                "attachments": [{"type": "Attachment", "id": 4001}],
            },
            {
                "id": 2003,
                "code": "akm_junkyard_v001",
                "name": "Early blockout",
                "sg_status_list": "rev",
                "entity": {"type": "Asset", "id": 503, "name": "AKM - Junkyard Dog - Triumph"},
                "sg_task": {"type": "Task", "id": 1003, "name": "Blockout"},
                "created_at": datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
                "sg_uploaded_movie": None,
                "attachments": [],
            },
        ]
        self.assets = [
            {"id": 501, "code": "Ritual Weapon Asset Library", "sg_asset_type": "Weapon"},
            {"id": 502, "code": "Ritual M60 - Premium", "sg_asset_type": "Weapon"},
            {"id": 503, "code": "AKM - Junkyard Dog - Triumph", "sg_asset_type": "Weapon"},
        ]
        self.published_files = [
            {
                "id": 3001,
                "code": "ritual_weapons_v003.mb",
                "name": "ritual_weapons_v003.mb",
                "path": {
                    "name": "ritual_weapons_v003.mb",
                    "url": "https://sg-media-usor-01.s3.amazonaws.com/ritual_weapons_v003.mb",
                },
                "version": {"type": "Version", "id": 2001},
                "task": {"type": "Task", "id": 1001},
                "version_number": 3,
            },
            {
                "id": 3002,
                "code": "ritual_weapons_textures_v003.zip",
                "name": "ritual_weapons_textures_v003.zip",
                "path": {
                    "name": "ritual_weapons_textures_v003.zip",
                    "url": "https://sg-media-usor-01.s3.amazonaws.com/ritual_weapons_textures_v003.zip",
                },
                "version": {"type": "Version", "id": 2001},
                "task": {"type": "Task", "id": 1001},
                "version_number": 3,
            },
        ]
        self.notes = [
            {
                "id": 6001,
                "note_links": [{"type": "Version", "id": 2001}],
                "attachments": [{"type": "Attachment", "id": 4002}],
            }
        ]
        self.attachments = [
            {
                "id": 4001,
                "filename": "ritual_m60_blockout.mb",
                "file_size": 4096,
                "this_file": {
                    "name": "ritual_m60_blockout.mb",
                    "url": "https://sg-media-usor-01.s3.amazonaws.com/m60.mb",
                },
                "attachment_links": [{"type": "Version", "id": 2002}],
            },
            {
                "id": 4002,
                "filename": "ritual_weapons_v003.spp",
                "file_size": 8192,
                "this_file": {
                    "name": "ritual_weapons_v003.spp",
                    "url": "https://sg-media-usor-01.s3.amazonaws.com/ritual.spp",
                },
                "attachment_links": [],
            },
        ]

    # Return field metadata for a single mocked Flow entity type.
    def schema_field_read(self, entity_type: str):
        return self.schemas.get(entity_type, {})

    # Return the mocked entity catalog keys.
    def schema_entity_read(self):
        return {k: {} for k in self.schemas}

    # Emulate Shotgun.find() filtering across Task, Version, Asset, PublishedFile, Note, and Attachment entities.
    def find(self, entity: str, filters: Any, fields: list[str], order=None, limit=200, page=1):
        if page > 1:
            return []
        if entity == "Task":
            return list(self.tasks)
        if entity == "Version":
            task_ids = set()
            statuses = None
            for flt in filters:
                if flt[0] == "sg_task" and flt[1] == "in":
                    task_ids = {t["id"] for t in flt[2]}
                elif flt[0] == "sg_status_list" and flt[1] == "in":
                    statuses = set(flt[2])
            out = []
            for v in self.versions:
                if task_ids and v["sg_task"]["id"] not in task_ids:
                    continue
                if statuses is not None and v["sg_status_list"] not in statuses:
                    continue
                out.append(dict(v))
            return out
        if entity == "Asset":
            ids = {i for flt in filters if flt[0] == "id" for i in flt[2]}
            return [a for a in self.assets if a["id"] in ids]
        if entity == "PublishedFile":
            for flt in filters:
                if flt[0] == "version" and flt[1] == "in":
                    vids = {r["id"] for r in flt[2]}
                    return [p for p in self.published_files if p["version"]["id"] in vids]
                if flt[0] == "task" and flt[1] == "in":
                    tids = {r["id"] for r in flt[2]}
                    return [p for p in self.published_files if p["task"]["id"] in tids]
            return []
        if entity == "Note":
            vids = {r["id"] for flt in filters if flt[0] == "note_links" for r in flt[2]}
            return [
                n
                for n in self.notes
                if any(lk["id"] in vids for lk in n["note_links"])
            ]
        if entity == "Attachment":
            for flt in filters:
                if flt[0] == "id" and flt[1] == "in":
                    ids = set(flt[2])
                    return [a for a in self.attachments if a["id"] in ids]
                if flt[0] == "attachment_links" and flt[1] == "in":
                    vids = {r["id"] for r in flt[2]}
                    return [
                        a
                        for a in self.attachments
                        if any(lk["id"] in vids for lk in a["attachment_links"])
                    ]
            return []
        return []


# Construct a LiveFlowClient backed by _FakeLiveSG with configurable overdue and legacy-field settings.
def _make_client_with_fake_sg(include_overdue: bool, legacy_queue_fields: bool = False):
    queue = (
        QueueMapping(
            primary_entity="Version",
            reviewer_field="sg_reviewer",
            due_date_field="sg_review_date",
            pending_statuses=["rev", "pending_review"],
        )
        if legacy_queue_fields
        else QueueMapping()
    )
    settings = AppSettings(
        demo_mode=False,
        site_url="https://pubgm.shotgrid.autodesk.com",
        auth_method="session",
        timezone="UTC",
        include_overdue=include_overdue,
        queue=queue,
    )
    client = LiveFlowClient(settings)
    client._sg = _FakeLiveSG()
    return client, settings


# Verify a legacy queue mapping still scans, and earlier pending reviews are always included.
def test_live_create_scan_includes_all_pending_and_adapts_legacy_fields(tmp_path: Path):
    client, settings = _make_client_with_fake_sg(
        include_overdue=False, legacy_queue_fields=True
    )
    svc = ReviewQueryService(client, settings)
    res = svc.run(
        ProjectInfo(id=122, name="Project Valor"),
        ReviewerInfo(id=77, name="Matt Goldman"),
        date(2026, 12, 1),
        tmp_path,
    )
    filenames = sorted(f.filename for f in res.files)
    assert filenames == [
        "ritual_m60_blockout.mb",
        "ritual_weapons_v003.mb",
        "ritual_weapons_v003.spp",
    ]
    assert all(f.asset.category == "Weapons" for f in res.files)
    assert [z.filename for z in res.unresolved_archives] == ["ritual_weapons_textures_v003.zip"]
    # turntable.mp4 is safely excluded
    assert any(e.filename == "turntable.mp4" for e in res.exclusions)
    # The saved flag is ignored: earlier pending reviews are part of the list, not a hidden count.
    assert not any("older pending review" in d and "check" in d for d in res.diagnostics)


# Verify enabling include_overdue discovers earlier pending reviews and logs fileless versions in exclusions.
def test_live_create_scan_include_overdue_finds_all_three(tmp_path: Path):
    client, settings = _make_client_with_fake_sg(include_overdue=True)
    svc = ReviewQueryService(client, settings)
    res = svc.run(
        ProjectInfo(id=122, name="Project Valor"),
        ReviewerInfo(id=77, name="Matt Goldman"),
        date(2026, 12, 1),
        tmp_path,
    )
    filenames = sorted(f.filename for f in res.files)
    assert filenames == [
        "ritual_m60_blockout.mb",
        "ritual_weapons_v003.mb",
        "ritual_weapons_v003.spp",
    ]
    # Version 2003 (akm_junkyard_v001) has no linked files -> recorded in exclusions
    assert any("akm_junkyard_v001" in e.filename for e in res.exclusions)


# Build an in-memory ZIP archive > 512 KiB containing both eligible (.mb/.spp) and excluded (.png/.fbx) entries.
def _build_test_zip_bytes(payload_kb: int = 700) -> bytes:
    """Create a ZIP > 512 KiB containing .mb, .spp, .fbx, and .png members."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("weapons/ritual_pack_v01.mb", b"M" * (payload_kb * 1024))
        zf.writestr("weapons/ritual_pack_v01.spp", b"S" * 4096)
        zf.writestr("weapons/preview.png", b"P" * 1024)
        zf.writestr("weapons/export.fbx", b"F" * 1024)
    return buf.getvalue()


# Verify remote HTTP Range ZIP inspection reads only < 128 KiB metadata and promotes eligible members for download.
def test_remote_zip_range_auto_inspect_and_download(tmp_path: Path):
    """Auto-inspects remote ZIP central directory via HTTP Range without downloading payload."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from flow_review_downloader.download_manager import DownloadManager

    zip_bytes = _build_test_zip_bytes(payload_kb=700)
    bytes_sent = {"range_bytes": 0, "requests": 0}

    class RangeHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            bytes_sent["requests"] += 1
            rng = self.headers.get("Range")
            total = len(zip_bytes)
            if rng and rng.startswith("bytes="):
                spec = rng.split("=", 1)[1].strip()
                if spec.startswith("-"):
                    n = min(total, int(spec[1:]))
                    start, end = total - n, total - 1
                else:
                    s_str, e_str = spec.split("-", 1)
                    start = int(s_str)
                    end = min(total - 1, int(e_str)) if e_str else total - 1
                chunk = zip_bytes[start : end + 1]
                bytes_sent["range_bytes"] += len(chunk)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(total))
            self.end_headers()
            self.wfile.write(zip_bytes)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        zip_url = f"http://127.0.0.1:{port}/Ritual_AssetPack_FinalDelivery_01.zip"
        client, settings = _make_client_with_fake_sg(include_overdue=False)
        settings.approved_download_hosts = ["127.0.0.1"]
        # Point PublishedFile 3002 (the ZIP) to our local HTTP Range ZIP server
        client._sg.published_files[1]["path"]["url"] = zip_url
        client._sg.published_files[1]["path"]["name"] = "Ritual_AssetPack_FinalDelivery_01.zip"
        client._sg.published_files[1]["code"] = "Ritual_AssetPack_FinalDelivery_01.zip"

        svc = ReviewQueryService(client, settings)
        res = svc.run(
            ProjectInfo(id=122, name="Project Valor"),
            ReviewerInfo(id=77, name="Matt Goldman"),
            date(2026, 12, 1),
            tmp_path / "out",
        )

        # ZIP members are promoted directly into res.files; unresolved_archives is empty!
        assert res.unresolved_archives == []
        zip_members = [f for f in res.files if f.kind == SourceKind.ZIP_MEMBER]
        assert sorted(f.filename for f in zip_members) == [
            "ritual_pack_v01.mb",
            "ritual_pack_v01.spp",
        ]
        # Verify we transferred ONLY metadata (<= 128 KiB), NOT the 700+ KiB payload!
        assert bytes_sent["range_bytes"] < 128 * 1024
        assert any("Auto-inspected ZIP" in d for d in res.diagnostics)
        # Excluded .png / .fbx inside the ZIP are reported in exclusions
        assert any(".png" in e.reason or ".fbx" in e.reason for e in res.exclusions)

        # Verify DownloadManager extracts selected ZIP_MEMBERs cleanly with Windows-safe staging names
        mgr = DownloadManager(settings, app_data_dir=tmp_path / "appdata")
        plan = mgr.build_plan(res.project, res.review_date_label, Path(res.destination), zip_members)
        summary = mgr.execute(
            plan,
            fetch_bytes=lambda s, d, p: client.download_attachment_to(s, d, progress=p),
        )
        assert summary.failed_count == 0
        assert summary.success_count == 2
        extracted = sorted(p.name for p in Path(res.destination).glob("*"))
        assert extracted == ["ritual_pack_v01.mb", "ritual_pack_v01.spp"]
    finally:
        server.shutdown()
        server.server_close()


# Verify servers that ignore Range requests on large ZIPs fall back cleanly to Unresolved ZIP rather than downloading.
def test_remote_zip_falls_back_when_server_ignores_range(tmp_path: Path):
    """When server returns 200 OK for a large ZIP, fallback cleanly to Unresolved ZIP."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    zip_bytes = _build_test_zip_bytes(payload_kb=700)

    class NoRangeHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(zip_bytes)))
            self.end_headers()
            try:
                self.wfile.write(zip_bytes)
            except BrokenPipeError:
                pass

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), NoRangeHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        zip_url = f"http://127.0.0.1:{port}/large_no_range.zip"
        client, settings = _make_client_with_fake_sg(include_overdue=False)
        settings.approved_download_hosts = ["127.0.0.1"]
        client._sg.published_files[1]["path"]["url"] = zip_url
        client._sg.published_files[1]["path"]["name"] = "large_no_range.zip"
        client._sg.published_files[1]["code"] = "large_no_range.zip"

        svc = ReviewQueryService(client, settings)
        res = svc.run(
            ProjectInfo(id=122, name="Project Valor"),
            ReviewerInfo(id=77, name="Matt Goldman"),
            date(2026, 12, 1),
            tmp_path / "out",
        )
        assert [u.filename for u in res.unresolved_archives] == ["large_no_range.zip"]
    finally:
        server.shutdown()
        server.server_close()


# Verify probe_remote_file_size reads total size from 206 Content-Range, 200 Content-Length, and rejects HTML pages.
def test_probe_remote_file_size_and_direct_size_population(tmp_path: Path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from flow_review_downloader.archive_service import probe_remote_file_size

    payload_a = b"A" * 24576
    payload_b = b"B" * 12345

    class SizeHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/range.mb":
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(payload_a)}")
                self.send_header("Content-Length", "1")
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                self.wfile.write(payload_a[:1])
                return
            if self.path == "/full.mb":
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload_b)))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                self.wfile.write(payload_b[:1])
                return
            self.send_response(200)
            self.send_header("Content-Length", "128")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><body>Sign in</body></html>")

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SizeHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert (
            probe_remote_file_size(
                f"http://127.0.0.1:{port}/range.mb", approved_hosts=["127.0.0.1"]
            )
            == len(payload_a)
        )
        assert (
            probe_remote_file_size(
                f"http://127.0.0.1:{port}/full.mb", approved_hosts=["127.0.0.1"]
            )
            == len(payload_b)
        )
        assert (
            probe_remote_file_size(
                f"http://127.0.0.1:{port}/login.html", approved_hosts=["127.0.0.1"]
            )
            is None
        )

        # Verify ReviewQueryService populates missing size_bytes on a Direct PublishedFile via probe_remote_file_size
        client, settings = _make_client_with_fake_sg(include_overdue=False)
        settings.approved_download_hosts = ["127.0.0.1"]
        client._sg.published_files[0]["path"]["url"] = f"http://127.0.0.1:{port}/range.mb"
        res = ReviewQueryService(client, settings).run(
            ProjectInfo(id=122, name="Project Valor"),
            ReviewerInfo(id=77, name="Matt Goldman"),
            date(2026, 12, 1),
            tmp_path / "out",
        )
        direct_mb = next(f for f in res.files if f.filename == "ritual_weapons_v003.mb")
        assert direct_mb.size_bytes == len(payload_a)
    finally:
        server.shutdown()
        server.server_close()


# Verify LiveFlowClient attaches the ShotGrid _session_id cookie on Flow-host attachment URLs, rejects HTML login pages, and flags inaccessible file:// paths.
def test_live_client_cookie_authenticated_download_and_guards(tmp_path: Path):
    import http.cookiejar
    import threading
    import urllib.request
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import pytest
    from flow_review_downloader.models import AssetRef, SourceFile, VersionRef

    file_bytes = b"MAYA_BINARY_PAYLOAD_" + (b"Z" * 2048)
    seen_cookies: list[str] = []

    class AuthAttachmentHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            cookie = self.headers.get("Cookie", "")
            seen_cookies.append(cookie)
            if self.path == "/file_serve/attachment/9001":
                if "_session_id=tok_live_cookie" not in cookie:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b"<html><body>Please sign in</body></html>")
                    return
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/s3/m60.mb")
                self.end_headers()
                return
            if self.path == "/s3/m60.mb":
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(file_bytes)))
                self.end_headers()
                self.wfile.write(file_bytes)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html>Login required</html>")

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), AuthAttachmentHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        settings = AppSettings(
            demo_mode=False,
            site_url=f"http://127.0.0.1:{port}",
            auth_method="session",
            approved_download_hosts=["127.0.0.1"],
        )
        client = LiveFlowClient(settings)

        # Build a Shotgun-like auth cookie handler scoped to 127.0.0.1
        cj = http.cookiejar.CookieJar()
        ck = http.cookiejar.Cookie(
            version=0,
            name="_session_id",
            value="tok_live_cookie",
            port=None,
            port_specified=False,
            domain="127.0.0.1",
            domain_specified=True,
            domain_initial_dot=False,
            path="/",
            path_specified=True,
            secure=False,
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={},
            rfc2109=False,
        )
        cj.set_cookie(ck)
        cookie_handler = urllib.request.HTTPCookieProcessor(cj)

        class _CookieSG(_FakeLiveSG):
            def get_auth_cookie_handler(self):
                return cookie_handler

            def _build_opener(self, handler):
                return urllib.request.build_opener(handler)

        client._sg = _CookieSG()

        src_ok = SourceFile(
            source_id="pf:9001",
            asset=AssetRef(502, "M60", "M60", "Weapons"),
            version=VersionRef(2002, "v002", "v002"),
            filename="M60_Ritual_Blockout_01.mb",
            kind=SourceKind.DIRECT,
            download_url=f"http://127.0.0.1:{port}/file_serve/attachment/9001",
        )
        dest = tmp_path / "M60_Ritual_Blockout_01.mb"
        out = client.download_attachment_to(src_ok, dest)
        assert out.read_bytes() == file_bytes
        assert any("_session_id=tok_live_cookie" in c for c in seen_cookies)

        # HTML response must fail immediately with a clear error rather than saving HTML as a .mb file
        src_html = SourceFile(
            source_id="pf:9002",
            asset=AssetRef(502, "M60", "M60", "Weapons"),
            version=VersionRef(2002, "v002", "v002"),
            filename="BadLogin.mb",
            kind=SourceKind.DIRECT,
            download_url=f"http://127.0.0.1:{port}/bad_html",
        )
        with pytest.raises((OSError, RuntimeError), match="HTML page"):
            client.download_attachment_to(src_html, tmp_path / "BadLogin.mb")

        # Local-only file:// PublishedFile path must raise a clear studio-storage error
        src_local = SourceFile(
            source_id="pf:9003",
            asset=AssetRef(502, "M60", "M60", "Weapons"),
            version=VersionRef(2002, "v002", "v002"),
            filename="StudioOnly.mb",
            kind=SourceKind.DIRECT,
            download_url="file:///Z:/studio_missing/StudioOnly.mb",
        )
        with pytest.raises(Exception, match="not accessible"):
            client.download_attachment_to(src_local, tmp_path / "StudioOnly.mb")
    finally:
        server.shutdown()
        server.server_close()


# Verify VersionRef.age_days(), _fmt_age_days(), and sort_preview_rows() sort deterministically with unknowns last.
def test_version_age_and_preview_sorting():
    from flow_review_downloader.models import AssetRef, SourceFile, VersionRef
    from flow_review_downloader.ui import _fmt_age_days, sort_preview_rows

    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    r_old = SourceFile(
        source_id="s1",
        asset=AssetRef(1, "B_Rifle", "B_Rifle", "Weapons"),
        version=VersionRef(1, "v1", "v1", created_at_utc="2026-12-01T12:00:00Z"),
        filename="b_rifle.mb",
        kind=SourceKind.DIRECT,
        size_bytes=5000,
    )
    r_new = SourceFile(
        source_id="s2",
        asset=AssetRef(2, "A_Jeep", "A_Jeep", "Vehicles"),
        version=VersionRef(2, "v2", "v2", created_at_utc="2026-12-09T12:00:00Z"),
        filename="a_jeep.mb",
        kind=SourceKind.DIRECT,
        size_bytes=1000,
    )
    r_unk = SourceFile(
        source_id="s3",
        asset=AssetRef(3, "C_Crate", "C_Crate", "Items"),
        version=VersionRef(3, "v3", "v3", created_at_utc=None),
        filename="c_crate.spp",
        kind=SourceKind.DIRECT,
        size_bytes=None,
    )

    assert round(r_old.version.age_days(now) or 0, 1) == 9.0
    assert _fmt_age_days(r_old.version.age_days(now)) == "9d"
    assert _fmt_age_days(r_new.version.age_days(now)) == "1d"
    assert _fmt_age_days(r_unk.version.age_days(now)) == "—"

    # Age descending: oldest first, unknown last
    by_age_desc = sort_preview_rows([r_new, r_unk, r_old], "age", ascending=False, now_utc=now)
    assert [f.source_id for f in by_age_desc] == ["s1", "s2", "s3"]
    # Age ascending: newest first, unknown still last
    by_age_asc = sort_preview_rows([r_old, r_unk, r_new], "age", ascending=True, now_utc=now)
    assert [f.source_id for f in by_age_asc] == ["s2", "s1", "s3"]
    # Size descending: largest first, unknown last
    by_size_desc = sort_preview_rows([r_new, r_unk, r_old], "size", ascending=False)
    assert [f.source_id for f in by_size_desc] == ["s1", "s2", "s3"]
    # Asset ascending: alphabetical
    by_asset = sort_preview_rows([r_old, r_unk, r_new], "asset", ascending=True)
    assert [f.source_id for f in by_asset] == ["s2", "s1", "s3"]
    # Category ascending: Items, Vehicles, Weapons
    by_cat = sort_preview_rows([r_old, r_new, r_unk], "category", ascending=True)
    assert [f.source_id for f in by_cat] == ["s3", "s2", "s1"]


# Verify DownloadManager emits clean per-file COMPLETE and FAILED callbacks (without retrying non-transient 403/HTML errors).
def test_download_manager_emits_per_file_progress_and_stops_on_non_transient(tmp_path: Path):
    from flow_review_downloader.download_manager import DownloadManager
    from flow_review_downloader.models import AssetRef, SourceFile, TransferStatus, VersionRef

    settings = AppSettings(demo_mode=False, output_root=str(tmp_path / "out"), transfer_concurrency=1)
    mgr = DownloadManager(settings, app_data_dir=tmp_path / "appdata")
    proj = ProjectInfo(id=1, name="Valor")
    ok_src = SourceFile(
        source_id="d:1",
        asset=AssetRef(1, "M60", "M60", "Weapons"),
        version=VersionRef(1, "v1", "v1"),
        filename="ok.mb",
        kind=SourceKind.DIRECT,
        size_bytes=5,
    )
    bad_src = SourceFile(
        source_id="d:2",
        asset=AssetRef(2, "AKM", "AKM", "Weapons"),
        version=VersionRef(2, "v1", "v1"),
        filename="bad.mb",
        kind=SourceKind.DIRECT,
    )
    plan = mgr.build_plan(proj, "01Dec2026", tmp_path / "out" / "Fetch_01Dec2026", [ok_src, bad_src])

    attempts = {"bad.mb": 0}
    events: list[tuple[str, TransferStatus]] = []

    def fake_fetch(src: SourceFile, dest: Path, cb):
        if src.filename == "bad.mb":
            attempts["bad.mb"] += 1
            raise RuntimeError("Server returned an HTML page instead of bad.mb (session expired).")
        dest.write_bytes(b"HELLO")
        if cb:
            cb(src.filename, TransferStatus.DOWNLOADING, 5, 5, "Downloading")
        return dest

    summary = mgr.execute(
        plan,
        fetch_bytes=fake_fetch,
        progress=lambda name, st, _d, _t, _m: events.append((name, st)),
    )
    assert summary.success_count == 1
    assert summary.failed_count == 1
    assert str(summary.destination_dir).endswith("Fetch_01Dec2026")
    assert attempts["bad.mb"] == 1  # Non-transient HTML error did not waste retries
    assert ("ok.mb", TransferStatus.COMPLETE) in events
    assert ("bad.mb", TransferStatus.FAILED) in events


# A file:// link that still has a Flow attachment id must download, not stop as local-only.
def test_file_link_with_attachment_downloads_from_flow(tmp_path: Path):
    from flow_review_downloader.models import AssetRef, SourceFile, VersionRef

    settings = AppSettings(site_url="https://example.shotgrid.autodesk.com", demo_mode=False)
    client = LiveFlowClient(settings)
    payload = b"PK\x03\x04remote-zip"

    class _SG:
        def find_one(self, entity, filters, fields):
            return {
                "id": 42,
                "this_file": {"url": "file:///Z:/studio/pack.zip", "name": "pack.zip"},
                "path": {"url": "file:///Z:/studio/pack.zip"},
            }

        def get_attachment_download_url(self, attachment):
            return "https://example.shotgrid.autodesk.com/file_serve/attachment/42"

        def download_attachment(self, attachment, file_path=None, **kwargs):
            Path(file_path).write_bytes(payload)

    client._sg = _SG()
    src = SourceFile(
        source_id="att:42",
        asset=AssetRef(id=1, code="Hero", name="Hero", category="Characters"),
        version=VersionRef(id=2, code="v001", name="v001"),
        filename="pack.zip",
        kind=SourceKind.UNRESOLVED_ZIP,
        download_url="file:///Z:/studio/pack.zip",
        attachment_id=42,
    )
    _local, url = client._resolve_download_target(src)
    assert url is not None
    assert url.startswith("https://")

    # When Flow has no https URL, the attachment API still saves the archive.
    class _APIOnly(_SG):
        def get_attachment_download_url(self, attachment):
            return None

    client._sg = _APIOnly()
    out = client.download_attachment_to(src, tmp_path / "pack.zip")
    assert out.read_bytes() == payload
