"""Offline mock Flow client and local fixture generator for Demo Mode and tests.

Purpose:
    Implements the `FlowClient` abstract interface entirely against local mock
    fixtures under `fixtures/mock_data/` with zero network calls. Covers
    allowed categories, character exclusion, prohibited extensions, compound
    `.mb.exe` traps, mixed ZIP archives, unresolved ZIPs, overdue items, and
    future-dated items so the entire UI and test suite can run offline.

Connections:
    - Subclasses `flow_client.FlowClient` and is returned by `flow_client.create_client()`
      when `settings.demo_mode` is True.
    - Used by `review_query.ReviewQueryService` (`build_mock_source_files()`) and
      `tests/test_review_and_download.py`.
"""

from __future__ import annotations

import hashlib
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .flow_client import FlowClient, launch_flow_create
from .models import (
    AssetRef,
    ProjectInfo,
    ReviewerInfo,
    SchemaDiagnostic,
    SourceFile,
    SourceKind,
    VersionRef,
)
from .settings import AppSettings


# Demo category names. The four review defaults start checked; Character and Prop
# are offered so a reviewer can turn them on. This is the Demo mode client.
DEMO_ASSET_CATEGORIES = (
    "Weapons",
    "Environment",
    "Items",
    "Vehicles",
    "Character",
    "Prop",
)


# Offline FlowClient implementation backed by deterministic local fixture files.
# References: flow_client.FlowClient, review_query.ReviewQueryService.
class MockFlowClient(FlowClient):
    """In-memory studio slice for development and acceptance tests."""

    # Initialize demo reviewers, projects, and ensure sample fixture files exist on disk.
    def __init__(
        self, settings: Optional[AppSettings] = None, fixture_root: Optional[Path] = None
    ) -> None:
        self.settings = settings or AppSettings(demo_mode=True, auth_method="mock")
        self.fixture_root = (
            fixture_root or Path(__file__).resolve().parent.parent / "fixtures" / "mock_data"
        )
        self.fixture_root.mkdir(parents=True, exist_ok=True)
        self._reviewers = [
            ReviewerInfo(id=42, name="Alex Reviewer", login="areviewer"),
            ReviewerInfo(id=43, name="Sam Artist", login="samartist"),
            ReviewerInfo(id=44, name="Jordan Lead", login="jlead"),
        ]
        self._reviewer = self._reviewers[0]
        if self.settings.reviewer_id:
            for r in self._reviewers:
                if r.id == self.settings.reviewer_id:
                    self._reviewer = r
                    break
        self._projects = [
            ProjectInfo(id=1001, name="Demo Game", code="DEMO"),
            ProjectInfo(id=1002, name="Other Title", code="OTHER"),
        ]
        self._ensure_fixtures()

    # Select the active mock reviewer matching settings.reviewer_id (no network I/O).
    def connect(self) -> ReviewerInfo:
        if self.settings.reviewer_id:
            for r in self._reviewers:
                if r.id == self.settings.reviewer_id:
                    self._reviewer = r
                    break
        return self._reviewer

    # Demo asset categories. list_categories() uses this same list.
    def list_asset_categories(self) -> list[str]:
        return list(DEMO_ASSET_CATEGORIES)

    def lookup_asset_categories(self):
        from .flow_client import CategoryLookup

        names = self.list_asset_categories()
        return CategoryLookup(
            names=names,
            source="demo",
            detail="Demo categories. These names are not from a live Flow site.",
        )

    # Return the list of demo projects.
    def list_projects(self) -> list[ProjectInfo]:
        return list(self._projects)

    # Look up a single demo project by numeric ID.
    def get_project(self, project_id: int) -> Optional[ProjectInfo]:
        for p in self._projects:
            if p.id == project_id:
                return p
        return None

    # Return the active demo reviewer.
    def current_reviewer(self) -> ReviewerInfo:
        return self._reviewer

    # Filter demo reviewers by case-insensitive substring on name or login.
    def list_reviewers(self, query: str = "") -> list[ReviewerInfo]:
        q = (query or "").strip().lower()
        if not q:
            return list(self._reviewers)
        return [
            r
            for r in self._reviewers
            if q in (r.name or "").lower() or q in (r.login or "").lower()
        ]

    # Return an immediate demo-mode success message for Settings -> Test Connection.
    def test_connection(self) -> tuple[bool, str, Optional[ReviewerInfo]]:
        return (
            True,
            f"DEMO MODE active — {len(self._projects)} sample project(s), no live Flow calls.",
            self._reviewer,
        )

    # Return a synthetic schema diagnostic clearly labeled as DEMO MODE.
    def discover_schema(self) -> SchemaDiagnostic:
        return SchemaDiagnostic(
            site_url="https://demo.example.shotgunstudio.com",
            authenticated=True,
            reviewer=self._reviewer,
            projects=self.list_projects(),
            entity_types=[
                "Project",
                "Asset",
                "Version",
                "Task",
                "PublishedFile",
                "Attachment",
                "Playlist",
            ],
            notes=[
                "DEMO MODE — no live Flow calls.",
                "Queue mapping uses mock Version.sg_reviewer + Version.sg_review_date.",
            ],
            queue_mapping_ok=True,
            raw={"mode": "mock"},
        )

    # Filter the in-memory demo catalog by project, reviewer, review date window, and overdue toggle.
    # References: review_query.ReviewQueryService.run().
    def find_review_sources(
        self,
        project_id: int,
        reviewer_id: int,
        day_start_utc: str,
        day_end_utc: str,
        include_overdue: bool,
    ) -> list[dict[str, Any]]:
        if project_id != 1001:
            return []
        # Demo catalog is shared across the mock reviewers so picker changes are testable.
        known_ids = {r.id for r in self._reviewers}
        if reviewer_id not in known_ids:
            return []

        start = _parse_iso(day_start_utc)
        end = _parse_iso(day_end_utc)
        rows = []
        for row in self._catalog():
            due = row["due"]
            in_day = start <= due < end
            overdue = due < start and row["status"] in ("rev", "pending_review")
            if row["status"] not in ("rev", "pending_review"):
                continue
            if in_day or (include_overdue and overdue):
                rows.append(row)
        return rows

    # Already-reviewed versions in one category. Pending and omitted rows stay out.
    def find_reviewed_sources(self, project_id: int, category: str) -> list[dict[str, Any]]:
        from .filters import categories_match, is_reviewed_status

        if project_id != 1001:
            return []
        pending = self.settings.queue.pending_statuses
        rows = []
        for row in self._catalog():
            if not is_reviewed_status(row.get("status"), pending):
                continue
            if not categories_match(str(row["asset"].get("category") or ""), category):
                continue
            rows.append(row)
        return rows

    # Stream a local mock fixture file to `dest` while emitting DownloadManager progress callbacks.
    def download_attachment_to(
        self, source: SourceFile, dest: Path, progress=None, cancel_check=None
    ) -> Path:
        from .download_manager import DownloadCancelled, TransferStatus

        src_path = Path(source.local_path) if source.local_path else self._path_for_source(source)
        if not src_path.is_file():
            raise FileNotFoundError(f"Mock fixture missing: {src_path}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        total = src_path.stat().st_size
        written = 0
        with src_path.open("rb") as inp, dest.open("wb") as out:
            while True:
                if cancel_check and cancel_check():
                    raise DownloadCancelled()
                chunk = inp.read(64 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                written += len(chunk)
                if progress:
                    progress(
                        source.filename,
                        TransferStatus.DOWNLOADING,
                        written,
                        total,
                        "Downloading",
                    )
        return dest

    # Attempt to launch local Autodesk Flow Create, prefixing error notes with [DEMO].
    def launch_create(self) -> tuple[bool, str]:
        ok, msg = launch_flow_create(self.settings.create_launch_path)
        if not ok:
            return False, f"[DEMO] {msg}"
        return ok, msg

    # --- Fixture creation and mock review catalog ---------------------------------

    # Materialize deterministic sample .mb, .spp, prohibited, and .zip files on disk if absent.
    def _ensure_fixtures(self) -> None:
        weapons = self.fixture_root / "weapons"
        env = self.fixture_root / "environment"
        items = self.fixture_root / "items"
        vehicles = self.fixture_root / "vehicles"
        character = self.fixture_root / "character"
        zips = self.fixture_root / "zips"
        for d in (weapons, env, items, vehicles, character, zips):
            d.mkdir(parents=True, exist_ok=True)

        def write(path: Path, content: bytes) -> None:
            if not path.exists():
                path.write_bytes(content)

        write(weapons / "sword_A.mb", b"MAYA_BINARY_MOCK_SWORD")
        write(weapons / "sword_A.spp", b"SUBSTANCE_MOCK_SWORD")
        write(env / "plaza_B.MB", b"MAYA_BINARY_MOCK_PLAZA")  # uppercase ext
        write(env / "plaza_B.SPP", b"SUBSTANCE_MOCK_PLAZA")
        write(items / "potion_C.mb", b"MAYA_BINARY_MOCK_POTION")
        write(items / "potion_C.spp", b"SUBSTANCE_MOCK_POTION")
        write(vehicles / "tank_A.mb", b"MAYA_BINARY_MOCK_TANK")
        write(vehicles / "tank_A.spp", b"SUBSTANCE_MOCK_TANK")
        write(character / "hero_D.mb", b"MAYA_BINARY_MOCK_HERO")
        write(character / "hero_D.spp", b"SUBSTANCE_MOCK_HERO")
        write(weapons / "sword_old.jpg", b"JPG_SWORD_OLD")
        write(weapons / "sword_latest.jpg", b"JPG_SWORD_LATEST")
        write(weapons / "sword_pending.jpg", b"JPG_SWORD_PENDING")
        write(weapons / "bow.jpg", b"JPG_BOW")
        write(env / "plaza.jpg", b"JPG_PLAZA")
        write(weapons / "preview.png", b"\x89PNG_MOCK")
        write(weapons / "mesh.fbx", b"FBX_MOCK")
        write(weapons / "example.mb.exe", b"NOT_A_MAYA_FILE")

        # Mixed ZIP containing both eligible (.mb/.spp) and prohibited (.png/.fbx/.ztl) members.
        mixed = zips / "tank_package.zip"
        if not mixed.exists():
            _write_zip(
                mixed,
                {
                    "tank_A_model.mb": b"MAYA_FROM_ZIP_TANK",
                    "tank_A_tex.spp": b"SPP_FROM_ZIP_TANK",
                    "preview.png": b"PNG_IN_ZIP",
                    "mesh.fbx": b"FBX_IN_ZIP",
                    "sculpt.ztl": b"ZTL_IN_ZIP",
                },
            )

        # Unresolved-style archive whose member list is intentionally withheld until inspected.
        unresolved = zips / "item_bundle_unknown.zip"
        if not unresolved.exists():
            _write_zip(
                unresolved,
                {
                    "potion_alt.mb": b"MAYA_FROM_UNKNOWN_ZIP",
                    "potion_alt.spp": b"SPP_FROM_UNKNOWN_ZIP",
                    "ref.jpg": b"JPG_IN_ZIP",
                },
            )

        # Path-traversal archive used by security tests to confirm ../escape.mb is blocked.
        evil = zips / "evil_paths.zip"
        if not evil.exists():
            _write_zip(
                evil,
                {
                    "../escape.mb": b"TRAVERSAL",
                    "ok.mb": b"OK_MEMBER",
                },
            )

    # Return the synthetic review queue exercising all categories, statuses, dates, and ZIP types.
    def _catalog(self) -> list[dict[str, Any]]:
        """Authoritative mock review queue for project 1001 / reviewer 42."""
        today = date.today()
        due_today = datetime(today.year, today.month, today.day, 15, 0, tzinfo=timezone.utc)
        due_yesterday = due_today - timedelta(days=1)
        due_tomorrow = due_today + timedelta(days=1)

        def att(path: Path, attachment_id: int) -> dict[str, Any]:
            return {
                "path": path,
                "attachment_id": attachment_id,
                "size": path.stat().st_size if path.exists() else 0,
                "hash": _sha256(path) if path.exists() else None,
            }

        w = self.fixture_root / "weapons"
        e = self.fixture_root / "environment"
        i = self.fixture_root / "items"
        v = self.fixture_root / "vehicles"
        c = self.fixture_root / "character"
        z = self.fixture_root / "zips"

        return [
            {
                "id": 501,
                "status": "rev",
                "due": due_today,
                "asset": {"id": 1, "code": "Sword_A", "name": "Sword A", "category": "Weapons"},
                "version": {"id": 501, "code": "v003", "name": "Sword_A_Model_v003", "task_name": "Model"},
                "files": [
                    {"filename": "sword_A.mb", "kind": "direct", **att(w / "sword_A.mb", 9001)},
                    {"filename": "sword_A.spp", "kind": "direct", **att(w / "sword_A.spp", 9002)},
                    {"filename": "preview.png", "kind": "direct", **att(w / "preview.png", 9003)},
                    {"filename": "example.mb.exe", "kind": "direct", **att(w / "example.mb.exe", 9004)},
                ],
            },
            {
                "id": 502,
                "status": "rev",
                "due": due_today,
                "asset": {"id": 2, "code": "Plaza_B", "name": "Plaza B", "category": "Environment"},
                "version": {"id": 502, "code": "v012", "name": "Plaza_B_Texture_v012", "task_name": "Texture"},
                "files": [
                    {"filename": "plaza_B.MB", "kind": "direct", **att(e / "plaza_B.MB", 9011)},
                    {"filename": "plaza_B.SPP", "kind": "direct", **att(e / "plaza_B.SPP", 9012)},
                ],
            },
            {
                "id": 503,
                "status": "rev",
                "due": due_today,
                "asset": {"id": 3, "code": "Potion_C", "name": "Potion C", "category": "Item"},
                "version": {"id": 503, "code": "v002", "name": "Potion_C_Model_v002", "task_name": "Model"},
                "files": [
                    {"filename": "potion_C.mb", "kind": "direct", **att(i / "potion_C.mb", 9021)},
                    {"filename": "potion_C.spp", "kind": "direct", **att(i / "potion_C.spp", 9022)},
                ],
            },
            {
                "id": 504,
                "status": "rev",
                "due": due_today,
                "asset": {"id": 4, "code": "Tank_A", "name": "Tank A", "category": "Vehicles"},
                "version": {"id": 504, "code": "v012", "name": "Tank_A_Model_v012", "task_name": "Model"},
                "files": [
                    {
                        "filename": "tank_package.zip",
                        "kind": "zip_with_members",
                        **att(z / "tank_package.zip", 9031),
                    },
                ],
            },
            {
                "id": 505,
                "status": "rev",
                "due": due_today,
                "asset": {"id": 4, "code": "Tank_A", "name": "Tank A", "category": "Vehicles"},
                "version": {"id": 505, "code": "v012", "name": "Tank_A_Texture_v012", "task_name": "Texture"},
                "files": [
                    {"filename": "tank_A.mb", "kind": "direct", **att(v / "tank_A.mb", 9041)},
                    {"filename": "tank_A.spp", "kind": "direct", **att(v / "tank_A.spp", 9042)},
                ],
            },
            {
                "id": 506,
                "status": "rev",
                "due": due_today,
                "asset": {"id": 5, "code": "Hero_D", "name": "Hero D", "category": "Character"},
                "version": {"id": 506, "code": "v001", "name": "Hero_D_Model_v001", "task_name": "Model"},
                "files": [
                    {"filename": "hero_D.mb", "kind": "direct", **att(c / "hero_D.mb", 9051)},
                    {"filename": "hero_D.spp", "kind": "direct", **att(c / "hero_D.spp", 9052)},
                ],
            },
            {
                "id": 507,
                "status": "rev",
                "due": due_today,
                "asset": {"id": 3, "code": "Potion_C", "name": "Potion C", "category": "Items"},
                "version": {"id": 507, "code": "v004", "name": "Potion_C_Bundle_v004", "task_name": "Publish"},
                "files": [
                    {
                        "filename": "item_bundle_unknown.zip",
                        "kind": "unresolved_zip",
                        **att(z / "item_bundle_unknown.zip", 9061),
                    },
                ],
            },
            # Completed version — must be excluded from pending review scans.
            {
                "id": 508,
                "status": "apr",
                "due": due_today,
                "asset": {"id": 1, "code": "Sword_A", "name": "Sword A", "category": "Weapons"},
                "version": {"id": 508, "code": "v001", "name": "Sword_A_Old_v001", "task_name": "Model"},
                "files": [
                    {"filename": "sword_A.mb", "kind": "direct", **att(w / "sword_A.mb", 9071)},
                ],
            },
            # Future-dated version — excluded unless that future date is picked.
            {
                "id": 509,
                "status": "rev",
                "due": due_tomorrow,
                "asset": {"id": 2, "code": "Plaza_B", "name": "Plaza B", "category": "Environment"},
                "version": {"id": 509, "code": "v099", "name": "Plaza_B_Future_v099", "task_name": "Model"},
                "files": [
                    {"filename": "plaza_B.MB", "kind": "direct", **att(e / "plaza_B.MB", 9081)},
                ],
            },
            # Overdue pending version — included when include_overdue is enabled.
            {
                "id": 510,
                "status": "rev",
                "due": due_yesterday,
                "asset": {"id": 1, "code": "Sword_A", "name": "Sword A", "category": "Weapons"},
                "version": {"id": 510, "code": "v002", "name": "Sword_A_Overdue_v002", "task_name": "Model"},
                "files": [
                    {"filename": "sword_A.mb", "kind": "direct", **att(w / "sword_A.mb", 9091)},
                ],
            },
            # Older reviewed jpg. Search All keeps the newer reviewed jpg for this asset.
            {
                "id": 511,
                "status": "apr",
                "due": due_today - timedelta(days=6),
                "asset": {"id": 1, "code": "Sword_A", "name": "Sword A", "category": "Weapons"},
                "version": {"id": 511, "code": "v010", "name": "Sword_A_Review_v010", "task_name": "Review"},
                "files": [
                    {"filename": "sword_old.jpg", "kind": "direct", **att(w / "sword_old.jpg", 9111)},
                ],
            },
            # Newest reviewed jpg for Sword A. A later pending jpg must not replace it.
            {
                "id": 512,
                "status": "apr",
                "due": due_yesterday,
                "asset": {"id": 1, "code": "Sword_A", "name": "Sword A", "category": "Weapons"},
                "version": {"id": 512, "code": "v012", "name": "Sword_A_Review_v012", "task_name": "Review"},
                "files": [
                    {"filename": "sword_latest.jpg", "kind": "direct", **att(w / "sword_latest.jpg", 9121)},
                ],
            },
            {
                "id": 513,
                "status": "rev",
                "due": due_today,
                "asset": {"id": 1, "code": "Sword_A", "name": "Sword A", "category": "Weapons"},
                "version": {"id": 513, "code": "v013", "name": "Sword_A_PendingJpg_v013", "task_name": "Review"},
                "files": [
                    {"filename": "sword_pending.jpg", "kind": "direct", **att(w / "sword_pending.jpg", 9131)},
                ],
            },
            {
                "id": 514,
                "status": "vwd",
                "due": due_today - timedelta(days=2),
                "asset": {"id": 8, "code": "Bow_E", "name": "Bow E", "category": "Weapons"},
                "version": {"id": 514, "code": "v004", "name": "Bow_E_Review_v004", "task_name": "Review"},
                "files": [
                    {"filename": "bow.jpg", "kind": "direct", **att(w / "bow.jpg", 9141)},
                ],
            },
            {
                "id": 515,
                "status": "cmpt",
                "due": due_yesterday,
                "asset": {"id": 2, "code": "Plaza_B", "name": "Plaza B", "category": "Environment"},
                "version": {"id": 515, "code": "v008", "name": "Plaza_B_Review_v008", "task_name": "Review"},
                "files": [
                    {"filename": "plaza.jpg", "kind": "direct", **att(e / "plaza.jpg", 9151)},
                ],
            },
        ]

    # Locate a fixture file on disk by explicit local_path or recursive filename search.
    def _path_for_source(self, source: SourceFile) -> Path:
        if source.local_path:
            return Path(source.local_path)
        for path in self.fixture_root.rglob(source.filename):
            return path
        raise FileNotFoundError(source.filename)


# Expand raw mock catalog rows into pre-filter SourceFile candidates (direct, ZIP member, or unresolved ZIP).
# References: review_query.ReviewQueryService.run(), archive_service.eligible_payload_members().
def build_mock_source_files(
    client: MockFlowClient, rows: list[dict[str, Any]]
) -> list[SourceFile]:
    """Expand mock catalog rows into SourceFile candidates (pre-filter)."""
    from .archive_service import list_zip_members

    out: list[SourceFile] = []
    for row in rows:
        asset = AssetRef(
            id=row["asset"]["id"],
            code=row["asset"]["code"],
            name=row["asset"]["name"],
            category=row["asset"]["category"],
        )
        due_dt = row.get("due")
        created_iso = (
            due_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if isinstance(due_dt, datetime)
            else None
        )
        version = VersionRef(
            id=row["version"]["id"],
            code=row["version"]["code"],
            name=row["version"]["name"],
            task_name=row["version"].get("task_name"),
            status=row.get("status"),
            created_at_utc=created_iso,
        )
        for f in row["files"]:
            kind = f["kind"]
            path: Path = f["path"]
            if kind == "direct":
                out.append(
                    SourceFile(
                        source_id=f"att:{f['attachment_id']}",
                        asset=asset,
                        version=version,
                        filename=f["filename"],
                        kind=SourceKind.DIRECT,
                        size_bytes=f.get("size"),
                        attachment_id=f.get("attachment_id"),
                        local_path=str(path),
                        content_hash=f.get("hash"),
                        content_hash_algo="sha256" if f.get("hash") else None,
                        review_entity_type="Version",
                        review_entity_id=row["id"],
                    )
                )
            elif kind == "zip_with_members":
                # Keep every safe member. filter_source_files applies allowed_extensions
                # and records the ones the reviewer did not check.
                members = list_zip_members(path)
                for m in members:
                    if m.is_dir or m.is_symlink or not m.basename:
                        continue
                    out.append(
                        SourceFile(
                            source_id=f"zip:{f['attachment_id']}:{m.index}",
                            asset=asset,
                            version=version,
                            filename=m.basename,
                            kind=SourceKind.ZIP_MEMBER,
                            size_bytes=m.file_size,
                            attachment_id=f.get("attachment_id"),
                            local_path=str(path),
                            archive_source_id=f"zipatt:{f['attachment_id']}",
                            archive_filename=f["filename"],
                            archive_member_name=m.name,
                            archive_member_index=m.index,
                            archive_size_bytes=path.stat().st_size if path.is_file() else f.get("size"),
                            review_entity_type="Version",
                            review_entity_id=row["id"],
                        )
                    )
            elif kind == "unresolved_zip":
                out.append(
                    SourceFile(
                        source_id=f"unresolved:{f['attachment_id']}",
                        asset=asset,
                        version=version,
                        filename=f["filename"],
                        kind=SourceKind.UNRESOLVED_ZIP,
                        size_bytes=f.get("size"),
                        attachment_id=f.get("attachment_id"),
                        local_path=str(path),
                        archive_source_id=f"unresolved:{f['attachment_id']}",
                        archive_filename=f["filename"],
                        review_entity_type="Version",
                        review_entity_id=row["id"],
                        notes="Member list unavailable remotely — Inspect ZIP required",
                    )
                )
    return out


# Helper that builds a mock ZIP fixture from a {member_name: raw_bytes} dictionary.
def _write_zip(path: Path, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)


# Compute a lowercase hex SHA-256 digest for a mock fixture file.
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# Parse an ISO-8601 UTC string (supporting both 'Z' and explicit offsets) into a timezone-aware datetime.
def _parse_iso(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt
