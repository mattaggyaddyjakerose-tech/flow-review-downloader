"""Flow / ShotGrid client interface, live adapter, schema discovery, and auth.

Uses shotgun_api3 when available. Field names in queue mapping are candidates
until schema discovery confirms them for the studio site.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from .models import ProjectInfo, ReviewerInfo, SchemaDiagnostic, SourceFile
from .settings import AppSettings, load_secret, script_api_key_secret_name

log = logging.getLogger(__name__)


class FlowError(Exception):
    pass


class FlowAuthError(FlowError):
    pass


class FlowClient(ABC):
    """Read-only Flow Production Tracking client."""

    @abstractmethod
    def connect(self) -> ReviewerInfo:
        ...

    @abstractmethod
    def list_projects(self) -> list[ProjectInfo]:
        ...

    @abstractmethod
    def get_project(self, project_id: int) -> Optional[ProjectInfo]:
        ...

    @abstractmethod
    def current_reviewer(self) -> ReviewerInfo:
        ...

    @abstractmethod
    def list_reviewers(self, query: str = "") -> list[ReviewerInfo]:
        """Return HumanUser reviewers (optionally filtered by name/login)."""

    @abstractmethod
    def discover_schema(self) -> SchemaDiagnostic:
        ...

    @abstractmethod
    def find_review_sources(
        self,
        project_id: int,
        reviewer_id: int,
        day_start_utc: str,
        day_end_utc: str,
        include_overdue: bool,
    ) -> list[dict[str, Any]]:
        """Return raw review-linked source records for the query layer."""

    @abstractmethod
    def download_attachment_to(
        self, source: SourceFile, dest: Path, progress=None, cancel_check=None
    ) -> Path:
        ...

    @abstractmethod
    def launch_create(self) -> tuple[bool, str]:
        """Open or bring forward Flow Create. Returns (ok, message)."""


def create_client(settings: AppSettings) -> FlowClient:
    if settings.demo_mode or settings.auth_method == "mock":
        from .mock_flow_client import MockFlowClient

        return MockFlowClient(settings)
    return LiveFlowClient(settings)


class LiveFlowClient(FlowClient):
    """Production adapter using shotgun_api3 (read-only usage)."""

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self._sg = None
        self._reviewer: Optional[ReviewerInfo] = None

    def connect(self) -> ReviewerInfo:
        try:
            import shotgun_api3
        except ImportError as exc:
            raise FlowError(
                "shotgun_api3 is not installed. Run setup.ps1 / pip install -r requirements.txt"
            ) from exc

        site = (self.settings.site_url or "").strip().rstrip("/")
        if not site:
            raise FlowAuthError("Flow site URL is not configured")
        if self.settings.auth_method != "script":
            raise FlowAuthError(
                f"Auth method {self.settings.auth_method!r} is not implemented in this build; "
                "use script-user credentials or demo mode"
            )
        script_name = (self.settings.script_name or "").strip()
        if not script_name:
            raise FlowAuthError("Script name is not configured")
        api_key = load_secret(script_api_key_secret_name(site, script_name))
        if not api_key:
            raise FlowAuthError(
                "Script API key not found in credential storage. "
                "Enter it in Settings — it is never stored in settings.json."
            )
        try:
            self._sg = shotgun_api3.Shotgun(site, script_name, api_key)
            # Prefer an explicit reviewer identity stored after human login mapping.
            # Script users are not human reviewers; settings.reviewer_id must be set.
            if self.settings.reviewer_id:
                user = self._sg.find_one(
                    "HumanUser",
                    [["id", "is", self.settings.reviewer_id]],
                    ["id", "name", "login"],
                )
                if not user:
                    raise FlowAuthError(
                        f"Stored reviewer id {self.settings.reviewer_id} is not accessible"
                    )
                self._reviewer = ReviewerInfo(
                    id=user["id"], name=user.get("name") or "", login=user.get("login")
                )
            else:
                raise FlowAuthError(
                    "Reviewer identity is not configured. During setup, select the "
                    "HumanUser who performs reviews (script users are not reviewers)."
                )
            return self._reviewer
        except FlowAuthError:
            raise
        except Exception as exc:
            raise FlowAuthError(f"Authentication failed: {exc}") from exc

    def _require(self):
        if self._sg is None:
            self.connect()
        return self._sg

    def list_projects(self) -> list[ProjectInfo]:
        sg = self._require()
        rows = sg.find(
            "Project",
            [["is_template", "is", False]],
            ["id", "name", "code"],
            order=[{"field_name": "name", "direction": "asc"}],
        )
        return [
            ProjectInfo(id=r["id"], name=r.get("name") or str(r["id"]), code=r.get("code"))
            for r in rows
        ]

    def get_project(self, project_id: int) -> Optional[ProjectInfo]:
        sg = self._require()
        row = sg.find_one(
            "Project", [["id", "is", project_id]], ["id", "name", "code"]
        )
        if not row:
            return None
        return ProjectInfo(id=row["id"], name=row.get("name") or "", code=row.get("code"))

    def current_reviewer(self) -> ReviewerInfo:
        if self._reviewer is None:
            self.connect()
        assert self._reviewer is not None
        return self._reviewer

    def list_reviewers(self, query: str = "") -> list[ReviewerInfo]:
        sg = self._require()
        q = (query or "").strip()
        if q:
            filters: Any = {
                "filter_operator": "and",
                "filters": [
                    ["sg_status_list", "is", "act"],
                    {
                        "filter_operator": "or",
                        "filters": [
                            ["name", "contains", q],
                            ["login", "contains", q],
                        ],
                    },
                ],
            }
        else:
            filters = [["sg_status_list", "is", "act"]]
        rows = sg.find(
            "HumanUser",
            filters,
            ["id", "name", "login"],
            order=[{"field_name": "name", "direction": "asc"}],
            limit=200,
        )
        return [
            ReviewerInfo(
                id=r["id"],
                name=r.get("name") or str(r["id"]),
                login=r.get("login"),
            )
            for r in rows
        ]

    def discover_schema(self) -> SchemaDiagnostic:
        sg = self._require()
        reviewer = self.current_reviewer()
        projects = self.list_projects()
        notes: list[str] = []
        entity_types: list[str] = []
        try:
            schema = sg.schema_entity_read()
            entity_types = sorted(schema.keys())
        except Exception as exc:
            notes.append(f"schema_entity_read failed: {exc}")
        queue = self.settings.queue
        queue_ok = False
        try:
            # Soft-check that configured fields exist on the primary entity
            fields = sg.schema_field_read(queue.primary_entity)
            missing = [
                f
                for f in (queue.reviewer_field, queue.due_date_field)
                if f and f not in fields
            ]
            if missing:
                notes.append(
                    f"Configured queue fields missing on {queue.primary_entity}: {missing}"
                )
            else:
                queue_ok = True
                notes.append(
                    f"Queue mapping fields present on {queue.primary_entity} "
                    f"(statuses still need studio confirmation): {queue.pending_statuses}"
                )
        except Exception as exc:
            notes.append(f"schema_field_read failed: {exc}")
        return SchemaDiagnostic(
            site_url=self.settings.site_url,
            authenticated=True,
            reviewer=reviewer,
            projects=projects,
            entity_types=entity_types,
            notes=notes,
            queue_mapping_ok=queue_ok,
        )

    def find_review_sources(
        self,
        project_id: int,
        reviewer_id: int,
        day_start_utc: str,
        day_end_utc: str,
        include_overdue: bool,
    ) -> list[dict[str, Any]]:
        """Paginated read-only discovery. Field names come from settings.queue.

        Returns dicts consumed by review_query — never invents successful empty
        fallbacks that download broadly.
        """
        sg = self._require()
        q = self.settings.queue
        entity = q.primary_entity
        filters: list[Any] = [
            ["project", "is", {"type": "Project", "id": project_id}],
        ]
        if q.reviewer_field:
            filters.append(
                [q.reviewer_field, "is", {"type": "HumanUser", "id": reviewer_id}]
            )
        if q.pending_statuses:
            filters.append(["sg_status_list", "in", list(q.pending_statuses)])

        date_filters: list[Any] = []
        if q.due_date_field:
            # Half-open [start, end) approximated with >= start AND < end
            day_clause = {
                "filter_operator": "and",
                "filters": [
                    [q.due_date_field, "greater_than", day_start_utc],
                    [q.due_date_field, "less_than", day_end_utc],
                ],
            }
            # shotgun_api3 uses 'greater_than' exclusive in some versions — also try gte via between
            # Prefer inclusive start: due >= start AND due < end
            day_clause = {
                "filter_operator": "and",
                "filters": [
                    [q.due_date_field, "greater_than", day_start_utc],
                    [q.due_date_field, "less_than", day_end_utc],
                ],
            }
            # Include records equal to start by using between when possible
            day_clause = [
                [q.due_date_field, "between", day_start_utc, day_end_utc],
            ]
            if include_overdue:
                date_filters = [
                    {
                        "filter_operator": "or",
                        "filters": [
                            [q.due_date_field, "between", day_start_utc, day_end_utc],
                            [q.due_date_field, "less_than", day_start_utc],
                        ],
                    }
                ]
            else:
                date_filters = [[q.due_date_field, "between", day_start_utc, day_end_utc]]

        final_filters: Any
        if date_filters:
            final_filters = {
                "filter_operator": "and",
                "filters": filters + date_filters,
            }
        else:
            final_filters = filters
            log.warning(
                "No due-date field configured; refusing broad undated query. "
                "Configure queue.due_date_field or use demo mode."
            )
            raise FlowError(
                "Review due-date field is not configured. Refusing to download broadly. "
                "Set queue mapping in Settings after schema discovery."
            )

        fields = [
            "id",
            "code",
            "name",
            "sg_status_list",
            "entity",
            "user",
            "created_at",
            "description",
            q.reviewer_field,
            q.due_date_field,
        ]
        fields = [f for f in fields if f]

        page_size = 200
        page = 1
        rows: list[dict[str, Any]] = []
        while True:
            batch = sg.find(
                entity,
                final_filters,
                fields,
                order=[{"field_name": "id", "direction": "asc"}],
                limit=page_size,
                page=page,
            )
            if not batch:
                break
            rows.extend(batch)
            if len(batch) < page_size:
                break
            page += 1
            if page > 100:
                raise FlowError("Pagination safety stop after 100 pages")
        return rows

    def download_attachment_to(
        self, source: SourceFile, dest: Path, progress=None, cancel_check=None
    ) -> Path:
        from .download_manager import DownloadCancelled, http_fetch_to_path

        if source.local_path:
            path = Path(source.local_path)
            roots = [Path(r) for r in self.settings.trusted_network_roots]
            if roots:
                ok = False
                resolved = path.resolve()
                for root in roots:
                    try:
                        resolved.relative_to(root.resolve())
                        ok = True
                        break
                    except ValueError:
                        continue
                if not ok:
                    raise FlowError(f"Local path is outside trusted roots: {path}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            import shutil

            shutil.copy2(path, dest)
            return dest

        url = source.download_url
        sg = self._require()
        if not url and source.attachment_id:
            # shotgun_api3 Attachment download URL via find + this_file / download
            att = sg.find_one(
                "Attachment",
                [["id", "is", source.attachment_id]],
                ["id", "this_file", "filename"],
            )
            if not att:
                raise FlowError(f"Attachment {source.attachment_id} not found")
            this_file = att.get("this_file") or {}
            url = this_file.get("url")
        if not url and source.published_file_id:
            pf = sg.find_one(
                "PublishedFile",
                [["id", "is", source.published_file_id]],
                ["id", "path", "path_cache"],
            )
            if not pf:
                raise FlowError(f"PublishedFile {source.published_file_id} not found")
            path_info = pf.get("path") or {}
            url = path_info.get("url")
            local = path_info.get("local_path") or pf.get("path_cache")
            if local and not url:
                source = SourceFile(**{**source.__dict__, "local_path": local})
                return self.download_attachment_to(source, dest, progress, cancel_check)

        if not url:
            raise FlowError(f"No downloadable URL for source {source.source_id}")

        hosts = list(self.settings.approved_download_hosts)
        if not hosts and self.settings.site_url:
            host = urlparse(self.settings.site_url).hostname
            if host:
                hosts.append(host)
                # Common ShotGrid CDN patterns — still configurable
                hosts.append("shotgunstudio.com")
                hosts.append("autodesk.com")

        return http_fetch_to_path(
            url,
            dest,
            approved_hosts=hosts,
            cancel_check=cancel_check or (lambda: False),
            progress=progress,
            expected_size=source.size_bytes,
            filename=source.filename,
        )

    def launch_create(self) -> tuple[bool, str]:
        return launch_flow_create(self.settings.create_launch_path)


def launch_flow_create(configured_path: str = "") -> tuple[bool, str]:
    """Open Flow Create using a verified path or common Windows install locations.

    Does not invent URI schemes or private CLI flags.
    """
    candidates: list[Path] = []
    if configured_path.strip():
        candidates.append(Path(configured_path.strip()))

    if sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA", "")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        candidates.extend(
            [
                Path(pf)
                / "Autodesk"
                / "Autodesk Flow Production Tracking Create"
                / "Flow Production Tracking Create.exe",
                Path(pf)
                / "Autodesk"
                / "ShotGrid Create"
                / "ShotGrid Create.exe",
                Path(pf86)
                / "Autodesk"
                / "ShotGrid Create"
                / "ShotGrid Create.exe",
                Path(local)
                / "Autodesk"
                / "Flow Production Tracking Create"
                / "Flow Production Tracking Create.exe",
            ]
        )

    for path in candidates:
        if path.is_file():
            try:
                if sys.platform.startswith("win"):
                    os.startfile(str(path))  # type: ignore[attr-defined]
                else:
                    subprocess.Popen([str(path)])
                return True, f"Launched Create: {path}"
            except OSError as exc:
                return False, f"Failed to launch Create at {path}: {exc}"

    return (
        False,
        "Could not find Flow Production Tracking Create. "
        "Set the executable path in Settings, then retry. "
        "API-based scan can still proceed without Create.",
    )
