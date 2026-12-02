from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from flow_review_downloader.flow_client import LiveFlowClient
from flow_review_downloader.models import ProjectInfo, ReviewerInfo, SourceKind
from flow_review_downloader.review_query import ReviewQueryService
from flow_review_downloader.settings import AppSettings, QueueMapping


class _FakeLiveSG:
    """In-memory mock of shotgun_api3.Shotgun mimicking a Flow Production Tracking site."""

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

    def schema_field_read(self, entity_type: str):
        return self.schemas.get(entity_type, {})

    def schema_entity_read(self):
        return {k: {} for k in self.schemas}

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


def test_live_create_scan_today_only_adapts_legacy_fields(tmp_path: Path):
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
    assert filenames == ["ritual_weapons_v003.mb", "ritual_weapons_v003.spp"]
    assert all(f.asset.category == "Weapons" for f in res.files)
    assert [z.filename for z in res.unresolved_archives] == ["ritual_weapons_textures_v003.zip"]
    # turntable.mp4 is safely excluded
    assert any(e.filename == "turntable.mp4" for e in res.exclusions)
    # Reports the 2 older pending reviews in diagnostics
    assert any("2 older pending review" in d for d in res.diagnostics)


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
