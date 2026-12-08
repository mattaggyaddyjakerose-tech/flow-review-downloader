"""Flow / ShotGrid read-only API client, schema discovery, and Create launcher.

Purpose:
    Defines the abstract `FlowClient` contract and the production
    `LiveFlowClient` adapter built on `shotgun_api3`. Authenticates via Autodesk
    ID session tokens or Script API keys, discovers studio schemas, queries the
    reviewer's pending review queue matching Flow Create (`Task.task_reviewers`
    -> `Version.sg_task` plus Version/Note/PublishedFile/Attachment links),
    performs read-only HTTP Range ZIP inspections and 1-byte file-size probes,
    downloads files using ShotGrid's auth cookie opener when fetching from the
    Flow host, and launches or focuses Autodesk Flow Create without spawning
    duplicate Port 9006 instances.

Connections:
    - Instantiated via `create_client()` from `main.py` and `ui.AppController`.
    - Subclassed for offline mode by `mock_flow_client.MockFlowClient`.
    - Consumed by `review_query.ReviewQueryService` for read-only scans and by
      `ui.AppController._download()` / `download_manager.DownloadManager` for
      file transfers.
    - Uses `autodesk_auth.py`, `archive_service.py`, `download_manager.py`,
      `models.py`, and `settings.py`.
    - Verified by `tests/test_live_flow_scan.py` and
      `tests/test_refresh_overnight.py`.
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional
import urllib.request
from urllib.parse import urlparse

from .filters import categories_match, category_label, is_reviewed_status
from .models import ProjectInfo, ReviewerInfo, SchemaDiagnostic, SourceFile
from .settings import (
    CANONICAL_CATEGORY_ORDER,
    AppSettings,
    load_secret,
    script_api_key_secret_name,
    session_token_secret_name,
    user_password_secret_name,
)

# What a category lookup found, and a sentence the wizard or Settings can show.
@dataclass
class CategoryLookup:
    names: list[str]
    source: str
    detail: str


log = logging.getLogger(__name__)


# Base exception for Flow/ShotGrid client errors.
class FlowError(Exception):
    pass


# Raised when Flow rejects credentials or an authentication prerequisite is missing.
class FlowAuthError(FlowError):
    pass


# Signals that the stored Autodesk ID session token is missing or expired (prompts re-sign-in).
class FlowSessionExpiredError(FlowAuthError):
    """Autodesk ID browser session is missing or expired — summon Autodesk ID login."""


# True when Flow rejected the Autodesk ID session and the user must sign in again.
# The wizard matches this on the category step and on later Flow steps.
def session_reauth_required(error: object) -> bool:
    if isinstance(error, FlowSessionExpiredError):
        return True
    text = str(error or "").lower()
    return any(
        marker in text
        for marker in (
            "session has expired",
            "no longer valid",
            "not signed in with autodesk id",
            "sign in with autodesk id to authenticate",
            "sign in with autodesk id to sign in again",
        )
    )


# Signals that Flow transport is authenticated, but no HumanUser reviewer is chosen yet.
class FlowReviewerRequiredError(FlowAuthError):
    """Transport is authenticated to Flow, but no HumanUser reviewer is selected yet."""


# Collapse case and separators so "Hero Prop" and "hero_prop" compare as one category.
def _category_key(value: str) -> str:
    return " ".join(str(value).strip().lower().replace("_", " ").replace("-", " ").split())


# Keep the first spelling we see and drop blanks and case-insensitive duplicates.
def _merge_category_names(*groups: Any) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for group in groups:
        if not group:
            continue
        for item in group:
            if item is None:
                continue
            text = " ".join(str(item).strip().split())
            if not text:
                continue
            key = _category_key(text)
            if not key or key in seen:
                continue
            seen.add(key)
            found.append(text)
    return found


# Read properties.valid_values.value from one schema_field_read field record.
def _valid_values_from_field(spec: Any) -> list[str]:
    if not isinstance(spec, dict):
        return []
    props = spec.get("properties") if isinstance(spec.get("properties"), dict) else {}
    valid = props.get("valid_values") if isinstance(props, dict) else None
    if isinstance(valid, dict):
        values = valid.get("value")
    else:
        values = valid
    return _flatten_category_values(values)


# A schema value may be a string, a display map, or {"name": "..."} / {"value": "..."}.
def _flatten_category_values(values: Any) -> list[str]:
    found: list[str] = []
    if isinstance(values, dict):
        for key, item in values.items():
            text = category_label(item) or category_label(key)
            if text:
                found.append(text)
        return found
    if isinstance(values, str):
        text = category_label(values)
        return [text] if text else []
    if isinstance(values, (list, tuple)):
        for item in values:
            text = category_label(item)
            if text:
                found.append(text)
    return found


# schema_field_read("Asset", "sg_asset_type") and the REST {"data": {...}} wrapper.
def categories_from_schema_payload(payload: Any, field_name: str = "sg_asset_type") -> list[str]:
    if not isinstance(payload, dict):
        return []
    body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    spec = body.get(field_name) if isinstance(body, dict) else None
    if not isinstance(spec, dict):
        spec = body if isinstance(body, dict) and "properties" in body else None
    return _valid_values_from_field(spec)


# Distinct sg_asset_type values from summarize() groups or from Asset find() rows.
def categories_from_asset_values(summary: Any = None, asset_rows: Any = None) -> list[str]:
    found: list[str] = []
    groups = summary.get("groups") if isinstance(summary, dict) else None
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            value = group.get("group_value")
            if value is None or value == "":
                value = group.get("group_name")
            text = category_label(value)
            if text:
                found.append(text)
    if isinstance(asset_rows, list):
        for row in asset_rows:
            if not isinstance(row, dict):
                continue
            value = row.get("sg_asset_type")
            text = category_label(value)
            if text:
                found.append(text)
    return _merge_category_names(found)


# Project-level list fields whose names are asset categories. sg_type is a project
# type (Feature, Commercial, ...) and is not an asset category, so it stays out.
def categories_from_project_schema(project_schema: Any) -> list[str]:
    if not isinstance(project_schema, dict):
        return []
    found: list[str] = []
    for field_name, spec in project_schema.items():
        lowered = str(field_name).lower()
        if "categor" not in lowered and "asset_type" not in lowered:
            continue
        found.extend(_valid_values_from_field(spec))
    return _merge_category_names(found)


# Combine the site's schema list and values actually stored on Assets.
# An empty result stays empty so the UI can say the lookup failed instead of
# pretending the four built-in names came from Flow.
def merge_asset_categories(
    schema_payload: Any = None,
    summary: Any = None,
    asset_rows: Any = None,
    project_schema: Any = None,
) -> list[str]:
    return _merge_category_names(
        categories_from_schema_payload(schema_payload),
        categories_from_asset_values(summary, asset_rows),
        categories_from_project_schema(project_schema),
    )


# Abstract read-only interface implemented by LiveFlowClient and MockFlowClient.
# References: review_query.ReviewQueryService, ui.AppController.
class FlowClient(ABC):
    """Read-only Flow Production Tracking client."""

    # Authenticate and return the active reviewer.
    @abstractmethod
    def connect(self) -> ReviewerInfo:
        ...

    # Return non-template projects visible to the authenticated user/script.
    @abstractmethod
    def list_projects(self) -> list[ProjectInfo]:
        ...

    # Look up one project by numeric ID.
    @abstractmethod
    def get_project(self, project_id: int) -> Optional[ProjectInfo]:
        ...

    # Return the currently bound HumanUser reviewer.
    @abstractmethod
    def current_reviewer(self) -> ReviewerInfo:
        ...

    # List active HumanUser accounts matching an optional search string.
    @abstractmethod
    def list_reviewers(self, query: str = "") -> list[ReviewerInfo]:
        """Return HumanUser reviewers (optionally filtered by name/login)."""

    # Asset category names for the setup grid. Subclasses query Flow or return demo names.
    def list_asset_categories(self) -> list[str]:
        """Return Flow asset category names. The default is the four built-in names."""
        return list(CANONICAL_CATEGORY_ORDER)

    # Status plus names. The UI shows `detail` instead of a silent fallback list.
    def lookup_asset_categories(self) -> CategoryLookup:
        names = self.list_asset_categories()
        return CategoryLookup(
            names=list(names),
            source="client",
            detail=f"{len(names)} asset categories.",
        )

    # Same list as list_asset_categories(). Both names are part of the client contract.
    def list_categories(self) -> list[str]:
        return self.list_asset_categories()

    # Verify site connectivity and auth without requiring a pre-selected reviewer.
    @abstractmethod
    def test_connection(self) -> tuple[bool, str, Optional[ReviewerInfo]]:
        """Verify connection without requiring a reviewer. Returns (ok, message, auto_reviewer)."""

    # Inspect Flow entity/field schema for --diagnose and Settings diagnostics.
    @abstractmethod
    def discover_schema(self) -> SchemaDiagnostic:
        ...

    # Query versions/tasks awaiting this reviewer within the requested UTC window.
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

    # Already-reviewed versions in one asset category. Not limited to the pending queue.
    def find_reviewed_sources(self, project_id: int, category: str) -> list[dict[str, Any]]:
        """Return reviewed versions for one category. The default is an empty list."""
        return []

    # Download a direct file or parent ZIP archive into a staging destination path.
    @abstractmethod
    def download_attachment_to(
        self, source: SourceFile, dest: Path, progress=None, cancel_check=None
    ) -> Path:
        ...

    # Read a ZIP's central directory without downloading payloads (optional capability).
    def inspect_zip_metadata(
        self, source: SourceFile, limits=None
    ) -> Optional[tuple[list[Any], Optional[int]]]:
        """Read ZIP member metadata without downloading full payloads.

        Returns (members, total_archive_bytes) on success, or None if not supported.
        """
        return None

    # Probe remote or local file byte size without downloading the file body.
    def probe_file_size(self, source: SourceFile) -> Optional[int]:
        """Return known or probed byte size for a direct/archive file (read-only)."""
        return source.size_bytes

    # Launch or bring forward the local Autodesk Flow Create desktop app.
    @abstractmethod
    def launch_create(self) -> tuple[bool, str]:
        """Open or bring forward Flow Create. Returns (ok, message)."""

    # Drop cached transport state before a scan. LiveFlowClient overrides this.
    # References: ui.AppController._start_scan(), LiveFlowClient.prepare_for_rescan().
    def prepare_for_rescan(self) -> None:
        """Forget cached transport state so the next query matches a fresh process.

        Demo mode has no HTTP session to drop. LiveFlowClient closes the
        shotgun_api3 client so Refresh re-reads the session token and opens a
        new connection instead of reusing the one created at startup.
        """
        return


# Factory returning MockFlowClient in Demo Mode or LiveFlowClient for live Flow sites.
# References: main.main(), ui.AppController.
def create_client(settings: AppSettings) -> FlowClient:
    if settings.demo_mode:
        from .mock_flow_client import MockFlowClient

        return MockFlowClient(settings)
    return LiveFlowClient(settings)


# Production read-only Flow client backed by shotgun_api3 and authenticated HTTP fetches.
# References: review_query.ReviewQueryService, autodesk_auth.resolve_session_reviewer().
class LiveFlowClient(FlowClient):
    """Production adapter using shotgun_api3 (read-only usage)."""

    # Initialize client state, optional temporary secret override (for Test Connection), and schema cache.
    def __init__(
        self, settings: AppSettings, secret_override: Optional[str] = None
    ) -> None:
        self.settings = settings
        self._secret_override = secret_override
        self._sg = None
        self._reviewer: Optional[ReviewerInfo] = None
        self._active_session_token: Optional[str] = None
        self._active_site_url: str = ""
        self._field_cache: dict[str, dict[str, Any]] = {}
        self.last_scan_diagnostics: list[str] = []

    # Open and validate a shotgun_api3.Shotgun connection (session token, script key, or legacy user).
    # The session is reused until prepare_for_rescan() drops it (Refresh / every scan).
    def _connect_transport(self):
        """Establish and verify the shotgun_api3 session without requiring reviewer_id."""
        if self._sg is not None:
            return self._sg
        try:
            import shotgun_api3
        except ImportError as exc:
            raise FlowError(
                "shotgun_api3 is not installed. Run Install.vbs or pip install -r requirements.txt"
            ) from exc

        site = (self.settings.site_url or "").strip()
        if not site:
            raise FlowAuthError(
                "Flow site URL is not configured. Open Settings and enter your Flow URL "
                "(for example https://yourstudio.shotgrid.autodesk.com)."
            )
        if not site.startswith(("http://", "https://")):
            site = "https://" + site
        parsed_site = urlparse(site)
        if parsed_site.scheme in ("http", "https") and parsed_site.netloc:
            site = f"{parsed_site.scheme}://{parsed_site.netloc}".rstrip("/")
        else:
            site = site.rstrip("/")

        method = (self.settings.auth_method or "session").strip().lower()
        if method == "mock":
            method = "script" if (self.settings.script_name or "").strip() else "session"

        try:
            if method == "session":
                token = self._secret_override or load_secret(
                    session_token_secret_name(site)
                )
                if not token:
                    raise FlowSessionExpiredError(
                        "Not signed in with Autodesk ID yet. "
                        "Click 'Sign in with Autodesk ID' to authenticate your session."
                    )
                sg = shotgun_api3.Shotgun(site, session_token=token)
                self._active_session_token = token
            elif method == "script":
                script_name = (self.settings.script_name or "").strip()
                if not script_name:
                    raise FlowAuthError(
                        "Script name is not configured. Open Settings to sign in with "
                        "Autodesk ID or enter your Flow Script name."
                    )
                api_key = self._secret_override or load_secret(
                    script_api_key_secret_name(site, script_name)
                )
                if not api_key:
                    raise FlowAuthError(
                        "Script API key not found in credential storage. "
                        "Enter it in Settings — it is never stored in settings.json."
                    )
                sg = shotgun_api3.Shotgun(site, script_name=script_name, api_key=api_key)
                self._active_session_token = None
            elif method == "user":
                user_login = (self.settings.user_login or "").strip()
                if not user_login:
                    raise FlowSessionExpiredError(
                        "Open Settings and sign in with Autodesk ID to authenticate your session."
                    )
                password = self._secret_override or load_secret(
                    user_password_secret_name(site, user_login)
                )
                if not password:
                    raise FlowSessionExpiredError(
                        "Open Settings and sign in with Autodesk ID to authenticate your session."
                    )
                sg = shotgun_api3.Shotgun(site, login=user_login, password=password)
                self._active_session_token = None
            else:
                raise FlowAuthError(
                    f"Unsupported auth method {method!r}; use Autodesk ID sign-in or Script API key in Settings."
                )

            # Authenticated read verifies URL + credentials immediately.
            sg.find("Project", [["is_template", "is", False]], ["id"], limit=1)
            self._sg = sg
            self._active_site_url = site
            return self._sg
        except FlowAuthError:
            raise
        except Exception as exc:
            auth_fault_cls = getattr(shotgun_api3, "AuthenticationFault", None)
            msg_lower = str(exc).lower()
            if method == "session" and (
                (auth_fault_cls is not None and isinstance(exc, auth_fault_cls))
                or "authenticate" in msg_lower
                or "session" in msg_lower
                or "expired" in msg_lower
                or "unauthorized" in msg_lower
            ):
                raise FlowSessionExpiredError(
                    "Your Autodesk ID session has expired or is no longer valid. "
                    "Click 'Sign in with Autodesk ID' to sign in again."
                ) from exc
            raise FlowAuthError(f"Authentication to {site} failed: {exc}") from exc

    # Close the cached Shotgun session so the next scan re-reads the token and schema.
    # References: ui.AppController._start_scan(), FlowClient.prepare_for_rescan().
    def prepare_for_rescan(self) -> None:
        """Drop the cached Shotgun client, schema, and session-token snapshot.

        A FRIDA window keeps one LiveFlowClient for the life of the process.
        shotgun_api3 stores the session token, server info, and HTTP connection
        on that object, and the auth-cookie opener is built from the same
        client. Leaving the app open overnight must not keep querying through
        that snapshot: Refresh closes it and the next `_connect_transport()`
        reads the token from the keyring again, the same way a restart does.
        """
        sg = self._sg
        self._sg = None
        self._active_session_token = None
        self._active_site_url = ""
        self._field_cache.clear()
        if sg is None:
            return
        closer = getattr(sg, "close", None)
        if not callable(closer):
            closer = getattr(sg, "_close_connection", None)
        if not callable(closer):
            return
        try:
            closer()
        except Exception:
            log.debug("Could not close cached Flow HTTP session", exc_info=True)

    # Ensure an active shotgun_api3 connection exists before running any Flow query.
    def _require(self):
        return self._connect_transport()

    # Resolve the HumanUser who owns the current Autodesk ID session token (used after browser sign-in).
    def resolve_authenticated_user(
        self, hint_user_id: Optional[int] = None
    ) -> Optional[ReviewerInfo]:
        """Resolve the HumanUser owning the current Autodesk ID session, if any."""
        sg = self._connect_transport()
        method = (self.settings.auth_method or "session").strip().lower()
        if method == "session" and self._active_session_token:
            from .autodesk_auth import resolve_session_reviewer

            return resolve_session_reviewer(
                self._active_site_url or self.settings.site_url,
                self._active_session_token,
                sg=sg,
                hint_login=self.settings.user_login,
                hint_user_id=hint_user_id,
            )
        return None

    # Resolve the active reviewer from stored reviewer_id, session identity, or user login.
    def _resolve_reviewer(self, sg) -> Optional[ReviewerInfo]:
        if self.settings.reviewer_id:
            user = sg.find_one(
                "HumanUser",
                [["id", "is", self.settings.reviewer_id]],
                ["id", "name", "login"],
            )
            if user:
                return ReviewerInfo(
                    id=user["id"], name=user.get("name") or "", login=user.get("login")
                )
        method = (self.settings.auth_method or "session").strip().lower()
        if method == "session" and self._active_session_token:
            from .autodesk_auth import resolve_session_reviewer

            resolved = resolve_session_reviewer(
                self._active_site_url or self.settings.site_url,
                self._active_session_token,
                sg=sg,
                hint_login=self.settings.user_login,
            )
            if resolved is not None:
                return resolved
        if method == "user" and (self.settings.user_login or "").strip():
            login = self.settings.user_login.strip()
            user = sg.find_one(
                "HumanUser",
                {
                    "filter_operator": "or",
                    "filters": [
                        ["login", "is", login],
                        ["email", "is", login],
                    ],
                },
                ["id", "name", "login"],
            )
            if user:
                return ReviewerInfo(
                    id=user["id"], name=user.get("name") or "", login=user.get("login")
                )
        return None

    # Connect transport and ensure a valid HumanUser reviewer is bound (raises FlowReviewerRequiredError otherwise).
    def connect(self) -> ReviewerInfo:
        sg = self._connect_transport()
        resolved = self._resolve_reviewer(sg)
        if resolved is None:
            if self.settings.reviewer_id:
                raise FlowReviewerRequiredError(
                    f"Connected to Flow, but stored reviewer id {self.settings.reviewer_id} "
                    "was not found. Click 'Reviewer...' to select your user."
                )
            raise FlowReviewerRequiredError(
                "Connected to Flow! Click 'Reviewer...' to select your HumanUser name."
            )
        self._reviewer = resolved
        return self._reviewer

    # Run a read-only connection check for Settings -> Test Connection (counts projects + auto-matches reviewer).
    def test_connection(self) -> tuple[bool, str, Optional[ReviewerInfo]]:
        try:
            sg = self._connect_transport()
            projects = self.list_projects()
            auto_rev = self._resolve_reviewer(sg)
            msg = f"Connected to {self.settings.site_url.strip()} — found {len(projects)} project(s)."
            if auto_rev:
                msg += f"\nMatched reviewer: {auto_rev.name} ({auto_rev.login or auto_rev.id})"
            else:
                msg += "\nClick 'Project...' and 'Reviewer...' on the main window after saving."
            return True, msg, auto_rev
        except Exception as exc:
            return False, str(exc), None

    # Asset.sg_asset_type from the schema (site list and, when a project is selected,
    # that project's override) plus the distinct values stored on that project's Assets.
    # A failed or empty lookup does not invent the four built-in names.
    def lookup_asset_categories(self) -> CategoryLookup:
        try:
            sg = self._connect_transport()
        except Exception as exc:
            log.debug("Asset category lookup skipped; Flow is not connected", exc_info=True)
            return CategoryLookup(
                names=[],
                source="unavailable",
                detail=f"Could not load categories from Flow: {exc}",
            )
        project_entity = None
        project_filters: list[Any] = []
        if self.settings.project_id:
            project_entity = {"type": "Project", "id": int(self.settings.project_id)}
            project_filters = [["project", "is", project_entity]]
        schema_parts: list[Any] = []
        summary: Any = None
        rows: Any = None
        errors: list[str] = []
        for project in (project_entity, None) if project_entity else (None,):
            try:
                if project is None:
                    schema_parts.append(sg.schema_field_read("Asset", "sg_asset_type") or {})
                else:
                    schema_parts.append(sg.schema_field_read("Asset", "sg_asset_type", project) or {})
            except TypeError:
                try:
                    schema_parts.append(sg.schema_field_read("Asset", "sg_asset_type") or {})
                except Exception as exc:
                    errors.append(str(exc))
            except Exception as exc:
                log.debug("schema_field_read(Asset, sg_asset_type) failed", exc_info=True)
                errors.append(str(exc))
        try:
            summary = sg.summarize(
                "Asset",
                project_filters,
                [{"field": "id", "type": "count"}],
                grouping=[{"field": "sg_asset_type", "type": "exact", "direction": "asc"}],
            )
        except Exception as exc:
            log.debug("Asset category summarize failed; trying find()", exc_info=True)
            errors.append(str(exc))
            try:
                rows = sg.find("Asset", project_filters, ["sg_asset_type"])
            except Exception as find_exc:
                log.debug("Asset category find() failed", exc_info=True)
                errors.append(str(find_exc))
                rows = None
        names: list[str] = []
        for part in schema_parts:
            names.extend(categories_from_schema_payload(part))
        names = _merge_category_names(names, categories_from_asset_values(summary, rows))
        project_bit = f" for project {self.settings.project_id}" if self.settings.project_id else ""
        if names:
            detail = (
                f"Loaded {len(names)} categories from Flow Asset.sg_asset_type{project_bit}."
            )
            return CategoryLookup(names=names, source="flow", detail=detail)
        if errors:
            detail = "Could not load categories from Flow: " + errors[0]
        else:
            detail = f"Flow returned no sg_asset_type values{project_bit}."
        return CategoryLookup(names=[], source="unavailable", detail=detail)

    def list_asset_categories(self) -> list[str]:
        return self.lookup_asset_categories().names

    # Fetch all non-template Flow Projects sorted alphabetically by name.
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

    # Look up a single Flow Project by ID (returns None if deleted or inaccessible).
    def get_project(self, project_id: int) -> Optional[ProjectInfo]:
        sg = self._require()
        row = sg.find_one(
            "Project", [["id", "is", project_id]], ["id", "name", "code"]
        )
        if not row:
            return None
        return ProjectInfo(id=row["id"], name=row.get("name") or "", code=row.get("code"))

    # Return the active HumanUser reviewer, connecting first if needed.
    def current_reviewer(self) -> ReviewerInfo:
        if self._reviewer is None:
            self.connect()
        assert self._reviewer is not None
        return self._reviewer

    # Query every active Flow HumanUser for the setup wizard and Reviewer picker.
    # A typed search stays on one page. The full list is paged so a signed-in
    # name past the first 200 people is still offered.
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
            rows = sg.find(
                "HumanUser",
                filters,
                ["id", "name", "login"],
                order=[{"field_name": "name", "direction": "asc"}],
                limit=200,
            )
        else:
            filters = [["sg_status_list", "is", "act"]]
            rows = self._sg_find_all(
                sg,
                "HumanUser",
                filters,
                ["id", "name", "login"],
                page_size=200,
                max_pages=50,
            )
        people = [
            ReviewerInfo(
                id=r["id"],
                name=r.get("name") or str(r["id"]),
                login=r.get("login"),
            )
            for r in rows
        ]
        people.sort(key=lambda person: (person.name or "").casefold())
        return people

    # Cache and return schema_field_read(entity_type) metadata so repeated scans avoid redundant RPCs.
    def _entity_fields(self, sg: Any, entity_type: str) -> dict[str, Any]:
        if entity_type not in self._field_cache:
            try:
                self._field_cache[entity_type] = sg.schema_field_read(entity_type) or {}
            except Exception as exc:
                log.debug("schema_field_read(%s) unavailable: %s", entity_type, exc)
                self._field_cache[entity_type] = {}
        return self._field_cache[entity_type]

    # Normalize a ShotGrid datetime, date, or ISO string into a timezone-aware UTC datetime.
    @staticmethod
    def _parse_timestamp(value: Any) -> Optional[datetime]:
        if value is None:
            return None
        if isinstance(value, datetime):
            return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
        if isinstance(value, date):
            return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            try:
                dt = datetime.fromisoformat(text)
                return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return None
        return None

    # Paginate through sg.find() results deterministically in ascending ID order up to max_pages.
    @staticmethod
    def _sg_find_all(
        sg: Any,
        entity: str,
        filters: Any,
        fields: list[str],
        page_size: int = 200,
        max_pages: int = 25,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        page = 1
        while page <= max_pages:
            batch = sg.find(
                entity,
                filters,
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
        return rows

    # Intersect configured pending statuses with live Version.sg_status_list schema values ("rev", "Pending Review").
    def _resolve_pending_status_codes(
        self, ver_fields: dict[str, Any]
    ) -> list[str]:
        """Resolve valid Version sg_status_list codes representing Pending Review."""
        configured = [s.strip() for s in self.settings.queue.pending_statuses if s.strip()]
        status_meta = ver_fields.get("sg_status_list") or {}
        props = status_meta.get("properties") or {}
        valid_values = list((props.get("valid_values") or {}).get("value") or [])
        display_values = dict((props.get("display_values") or {}).get("value") or {})

        detected: list[str] = []
        for code in configured:
            if not valid_values or code in valid_values:
                if code not in detected:
                    detected.append(code)

        # Also recognize any site status whose label says "Pending Review" (or code "rev")
        for code in valid_values:
            label = str(display_values.get(code) or "").strip().lower()
            if code == "rev" or ("pending" in label and "review" in label):
                if code not in detected:
                    detected.append(code)

        return detected or configured

    # Inspect the live Flow site schema and return a SchemaDiagnostic summary for Settings / --diagnose.
    def discover_schema(self) -> SchemaDiagnostic:
        sg = self._require()
        reviewer: Optional[ReviewerInfo] = None
        try:
            reviewer = self.current_reviewer()
        except FlowReviewerRequiredError:
            reviewer = None
        projects = self.list_projects()
        notes: list[str] = []
        entity_types: list[str] = []
        try:
            schema = sg.schema_entity_read()
            entity_types = sorted(schema.keys())
        except Exception as exc:
            notes.append(f"schema_entity_read failed: {exc}")

        task_fields = self._entity_fields(sg, "Task")
        ver_fields = self._entity_fields(sg, "Version")
        pf_fields = self._entity_fields(sg, "PublishedFile")
        att_fields = self._entity_fields(sg, "Attachment")

        has_create_queue = "task_reviewers" in task_fields and "sg_task" in ver_fields
        pending_codes = self._resolve_pending_status_codes(ver_fields)
        queue_ok = has_create_queue

        if has_create_queue:
            notes.append(
                "Flow Create review queue supported (Task.task_reviewers -> Version.sg_task)."
            )
            notes.append(f"Pending-review Version status codes: {pending_codes}")
        else:
            queue = self.settings.queue
            missing = [
                f
                for f in (queue.reviewer_field, queue.due_date_field)
                if f and f not in ver_fields
            ]
            if missing:
                notes.append(
                    f"Configured queue fields missing on {queue.primary_entity}: {missing}"
                )
            else:
                queue_ok = True
        notes.append(
            f"Linked file entities: PublishedFile={'yes' if pf_fields else 'no'}, "
            f"Attachment={'yes' if att_fields else 'no'}"
        )
        return SchemaDiagnostic(
            site_url=self.settings.site_url,
            authenticated=True,
            reviewer=reviewer,
            projects=projects,
            entity_types=entity_types,
            notes=notes,
            queue_mapping_ok=queue_ok,
        )

    # Discover pending-review versions matching Flow Create's My Reviews queue and batch-enrich linked files.
    # References: review_query.ReviewQueryService.run(), _enrich_versions_with_files().
    def find_review_sources(
        self,
        project_id: int,
        reviewer_id: int,
        day_start_utc: str,
        day_end_utc: str,
        include_overdue: bool,
    ) -> list[dict[str, Any]]:
        """Read-only discovery matching Flow Create's My Reviews -> Pending Review.

        Adapts to the live Flow schema (Task.task_reviewers -> Version, or custom
        reviewer field if present on Version) and batch-resolves linked Assets,
        PublishedFiles, Attachments, and Note attachments strictly for the
        matched pending-review items.
        """
        sg = self._require()
        self.last_scan_diagnostics = []

        start_dt = self._parse_timestamp(day_start_utc)
        end_dt = self._parse_timestamp(day_end_utc)
        if start_dt is None or end_dt is None:
            raise FlowError(f"Invalid UTC review window: [{day_start_utc}, {day_end_utc})")

        task_fields = self._entity_fields(sg, "Task")
        ver_fields = self._entity_fields(sg, "Version")
        pending_codes = self._resolve_pending_status_codes(ver_fields)

        q = self.settings.queue
        proj_ref = {"type": "Project", "id": project_id}
        user_ref = {"type": "HumanUser", "id": reviewer_id}

        desired_ver_fields = [
            "id",
            "code",
            "name",
            "sg_status_list",
            "entity",
            "sg_task",
            "user",
            "created_at",
            "updated_at",
            "description",
            "sg_uploaded_movie",
            "sg_path_to_movie",
            "sg_path_to_frames",
            "sg_path_to_geometry",
            "attachments",
            "published_files",
        ]
        if q.due_date_field and q.due_date_field not in desired_ver_fields:
            desired_ver_fields.append(q.due_date_field)
        ver_query_fields = (
            [f for f in desired_ver_fields if f in ver_fields]
            if ver_fields
            else ["id", "code", "sg_status_list", "entity", "sg_task", "created_at"]
        )
        if "id" not in ver_query_fields:
            ver_query_fields.insert(0, "id")

        tasks_by_id: dict[int, dict[str, Any]] = {}
        candidate_versions: list[dict[str, Any]] = []

        # Strategy A: Explicit custom reviewer field on Version (if it actually exists on site)
        use_direct_version_field = (
            q.primary_entity == "Version"
            and bool(q.reviewer_field)
            and q.reviewer_field != "task_reviewers"
            and q.reviewer_field in ver_fields
        )

        if use_direct_version_field:
            v_filters: list[Any] = [
                ["project", "is", proj_ref],
                [q.reviewer_field, "is", user_ref],
            ]
            if pending_codes:
                v_filters.append(["sg_status_list", "in", pending_codes])
            candidate_versions = self._sg_find_all(sg, "Version", v_filters, ver_query_fields)
            self.last_scan_diagnostics.append(
                f"Direct Version.{q.reviewer_field} query returned {len(candidate_versions)} pending version(s)"
            )
        elif "task_reviewers" in task_fields:
            # Strategy B: Standard Flow Create "My Reviews -> Pending Review"
            desired_task_fields = [
                "id",
                "content",
                "entity",
                "sg_status_list",
                "due_date",
                "updated_at",
                "created_at",
                "step",
            ]
            task_query_fields = [f for f in desired_task_fields if f in task_fields]
            if "id" not in task_query_fields:
                task_query_fields.insert(0, "id")

            all_rev_tasks = self._sg_find_all(
                sg,
                "Task",
                [
                    ["project", "is", proj_ref],
                    ["task_reviewers", "is", user_ref],
                ],
                task_query_fields,
            )
            # Exclude terminal done/omitted tasks (matches Flow Create Pending Review)
            terminal_task_statuses = {"fin", "apr", "omt", "cmpt", "clsd"}
            active_tasks = [
                t
                for t in all_rev_tasks
                if str(t.get("sg_status_list") or "").lower() not in terminal_task_statuses
            ]
            tasks_by_id = {t["id"]: t for t in active_tasks}
            self.last_scan_diagnostics.append(
                f"Flow Create tasks assigned to reviewer: {len(active_tasks)} active ({len(all_rev_tasks)} total)"
            )

            if active_tasks and "sg_task" in ver_fields:
                task_refs = [{"type": "Task", "id": tid} for tid in tasks_by_id]
                # Query in chunks of 100 task refs to keep filter payloads small
                all_task_versions: list[dict[str, Any]] = []
                for idx in range(0, len(task_refs), 100):
                    chunk = task_refs[idx : idx + 100]
                    v_filters = [
                        ["project", "is", proj_ref],
                        ["sg_task", "in", chunk],
                    ]
                    if pending_codes:
                        v_filters.append(["sg_status_list", "in", pending_codes])
                    all_task_versions.extend(
                        self._sg_find_all(sg, "Version", v_filters, ver_query_fields)
                    )

                candidate_versions = all_task_versions
                self.last_scan_diagnostics.append(
                    f"Pending-review Versions on those tasks (statuses {pending_codes}): {len(candidate_versions)}"
                )

                # If 0 versions matched pending_codes, inspect latest version per active task
                # ONLY for tasks whose Task status itself is pending OR to report actual status codes.
                if not candidate_versions:
                    probe_versions: list[dict[str, Any]] = []
                    for idx in range(0, min(len(task_refs), 100), 100):
                        chunk = task_refs[idx : idx + 100]
                        probe_versions.extend(
                            self._sg_find_all(
                                sg,
                                "Version",
                                [["project", "is", proj_ref], ["sg_task", "in", chunk]],
                                ["id", "code", "sg_status_list", "sg_task", "created_at"],
                                max_pages=3,
                            )
                        )
                    seen_statuses = sorted(
                        {str(v.get("sg_status_list") or "(blank)") for v in probe_versions}
                    )
                    if probe_versions:
                        self.last_scan_diagnostics.append(
                            f"Note: {len(probe_versions)} Version(s) exist on your review tasks with "
                            f"status code(s) {seen_statuses} — add your studio's Pending Review status code in Settings."
                        )
        else:
            raise FlowError(
                "Could not find a reviewer field on Flow Task (task_reviewers) or Version. "
                "Open Diagnostics to inspect your Flow site schema."
            )

        # Filter candidate versions by review date window (in Python with UTC timestamps)
        in_window: list[dict[str, Any]] = []
        older_count = 0
        newer_count = 0
        for row in candidate_versions:
            task_ref = row.get("sg_task") or {}
            task_obj = tasks_by_id.get(task_ref.get("id")) if isinstance(task_ref, dict) else None

            raw_ts = None
            if q.due_date_field and q.due_date_field in row and row.get(q.due_date_field):
                raw_ts = row.get(q.due_date_field)
            elif row.get("created_at"):
                raw_ts = row.get("created_at")
            elif row.get("updated_at"):
                raw_ts = row.get("updated_at")
            elif task_obj and task_obj.get("due_date"):
                raw_ts = task_obj.get("due_date")
            elif task_obj and task_obj.get("updated_at"):
                raw_ts = task_obj.get("updated_at")

            ts = self._parse_timestamp(raw_ts)
            if ts is not None:
                row["_review_timestamp_utc"] = ts.astimezone(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
            if ts is None:
                if include_overdue:
                    in_window.append(row)
                continue

            if start_dt <= ts < end_dt:
                in_window.append(row)
            elif ts < start_dt:
                older_count += 1
                if include_overdue:
                    in_window.append(row)
            else:
                # After midnight the UI still has yesterday pinned, and a submission
                # posted today is past day_end. It stays hidden until the review
                # date rolls forward (ui.AppController._roll_pinned_review_date).
                newer_count += 1

        if older_count and not include_overdue:
            self.last_scan_diagnostics.append(
                f"{older_count} older pending review(s) exist before this date."
            )
        if newer_count:
            self.last_scan_diagnostics.append(
                f"{newer_count} pending review(s) are newer than the selected date."
            )

        if not in_window:
            return []

        return self._enrich_versions_with_files(sg, in_window, tasks_by_id)

    # Versions in one category whose status is already reviewed, not the pending queue.
    def find_reviewed_sources(self, project_id: int, category: str) -> list[dict[str, Any]]:
        sg = self._require()
        self.last_scan_diagnostics = []
        wanted = str(category or "").strip()
        if not wanted:
            return []
        asset_fields = self._entity_fields(sg, "Asset")
        ver_fields = self._entity_fields(sg, "Version")
        if "sg_asset_type" not in asset_fields or "entity" not in ver_fields:
            self.last_scan_diagnostics.append(
                "Reviewed search needs Asset.sg_asset_type and Version.entity."
            )
            return []
        pending_codes = self._resolve_pending_status_codes(ver_fields)
        proj_ref = {"type": "Project", "id": project_id}
        asset_query = [name for name in ("id", "code", "sg_asset_type") if name in asset_fields]
        if "id" not in asset_query:
            asset_query.insert(0, "id")
        assets = self._sg_find_all(sg, "Asset", [["project", "is", proj_ref]], asset_query)
        matched = [
            asset
            for asset in assets
            if categories_match(category_label(asset.get("sg_asset_type")), wanted)
        ]
        self.last_scan_diagnostics.append(
            f"Assets in {wanted}: {len(matched)} of {len(assets)}"
        )
        if not matched:
            return []
        desired = [
            "id",
            "code",
            "name",
            "sg_status_list",
            "entity",
            "sg_task",
            "created_at",
            "updated_at",
            "description",
            "sg_uploaded_movie",
            "sg_path_to_movie",
            "sg_path_to_frames",
            "sg_path_to_geometry",
            "attachments",
            "published_files",
        ]
        ver_query = [name for name in desired if name in ver_fields] if ver_fields else ["id", "code", "entity"]
        if "id" not in ver_query:
            ver_query.insert(0, "id")
        if "sg_status_list" in ver_fields and "sg_status_list" not in ver_query:
            ver_query.append("sg_status_list")
        reviewed: list[dict[str, Any]] = []
        refs = [{"type": "Asset", "id": int(asset["id"])} for asset in matched if asset.get("id")]
        for index in range(0, len(refs), 100):
            chunk = refs[index : index + 100]
            batch = self._sg_find_all(
                sg,
                "Version",
                [["project", "is", proj_ref], ["entity", "in", chunk]],
                ver_query,
            )
            for row in batch:
                if is_reviewed_status(row.get("sg_status_list"), pending_codes):
                    reviewed.append(row)
        self.last_scan_diagnostics.append(
            f"Already-reviewed versions in {wanted}: {len(reviewed)}"
        )
        if not reviewed:
            return []
        for row in reviewed:
            raw_ts = row.get("created_at") or row.get("updated_at")
            ts = self._parse_timestamp(raw_ts)
            if ts is not None:
                row["_review_timestamp_utc"] = ts.astimezone(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
        return self._enrich_versions_with_files(sg, reviewed, {})

    # Batch-fetch Assets, PublishedFiles, Attachments, and Note attachments for the matched Versions.
    # References: find_review_sources(), review_query.ReviewQueryService._sources_from_live_rows().
    def _enrich_versions_with_files(
        self,
        sg: Any,
        versions: list[dict[str, Any]],
        tasks_by_id: dict[int, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Batch-enrich matched Versions with Asset categories and linked downloadable files."""
        asset_fields = self._entity_fields(sg, "Asset")
        pf_fields = self._entity_fields(sg, "PublishedFile")
        att_fields = self._entity_fields(sg, "Attachment")
        note_fields = self._entity_fields(sg, "Note")

        # 1. Resolve Asset categories (sg_asset_type) in one batch
        asset_ids: list[int] = []
        for v in versions:
            ent = v.get("entity")
            if not ent and isinstance(v.get("sg_task"), dict):
                t = tasks_by_id.get(v["sg_task"].get("id"))
                if t:
                    ent = t.get("entity")
                    if ent:
                        v["entity"] = ent
            if isinstance(ent, dict) and ent.get("type") == "Asset" and ent.get("id"):
                aid = int(ent["id"])
                if aid not in asset_ids:
                    asset_ids.append(aid)

        assets_by_id: dict[int, dict[str, Any]] = {}
        if asset_ids and asset_fields:
            a_query = [f for f in ("id", "code", "sg_asset_type") if f in asset_fields]
            if "id" not in a_query:
                a_query.insert(0, "id")
            for a in self._sg_find_all(sg, "Asset", [["id", "in", asset_ids]], a_query):
                assets_by_id[int(a["id"])] = a

        # 2. Batch-fetch PublishedFiles linked directly to these Versions (or their Tasks)
        ver_refs = [{"type": "Version", "id": int(v["id"])} for v in versions]
        pf_by_version: dict[int, list[dict[str, Any]]] = {}
        pf_by_task: dict[int, list[dict[str, Any]]] = {}

        if pf_fields:
            pf_query = [
                f
                for f in (
                    "id",
                    "code",
                    "name",
                    "path",
                    "path_cache",
                    "version",
                    "task",
                    "entity",
                    "version_number",
                    "file_size",
                    "sg_file_size",
                    "created_at",
                )
                if f in pf_fields
            ]
            if "id" not in pf_query:
                pf_query.insert(0, "id")

            if "version" in pf_fields and ver_refs:
                pfs = self._sg_find_all(
                    sg, "PublishedFile", [["version", "in", ver_refs]], pf_query
                )
                for pf in pfs:
                    vref = pf.get("version")
                    if isinstance(vref, dict) and vref.get("id"):
                        pf_by_version.setdefault(int(vref["id"]), []).append(pf)

            # For versions with no direct PublishedFile.version link, check PublishedFile.task
            missing_task_ids = sorted(
                {
                    int(v["sg_task"]["id"])
                    for v in versions
                    if int(v["id"]) not in pf_by_version
                    and isinstance(v.get("sg_task"), dict)
                    and v["sg_task"].get("id")
                }
            )
            if missing_task_ids and "task" in pf_fields:
                t_refs = [{"type": "Task", "id": tid} for tid in missing_task_ids]
                task_pfs = self._sg_find_all(
                    sg, "PublishedFile", [["task", "in", t_refs]], pf_query
                )
                for pf in task_pfs:
                    tref = pf.get("task")
                    if isinstance(tref, dict) and tref.get("id"):
                        pf_by_task.setdefault(int(tref["id"]), []).append(pf)

        # 3. Batch-fetch Attachments linked to these Versions or Notes on these Versions
        att_ids_by_version: dict[int, list[int]] = {}
        all_att_ids: set[int] = set()

        for v in versions:
            vid = int(v["id"])
            for att in v.get("attachments") or []:
                if isinstance(att, dict) and att.get("id"):
                    aid = int(att["id"])
                    att_ids_by_version.setdefault(vid, []).append(aid)
                    all_att_ids.add(aid)

        if note_fields and "note_links" in note_fields and ver_refs:
            n_query = [f for f in ("id", "attachments", "note_links") if f in note_fields]
            if "attachments" in n_query:
                notes = self._sg_find_all(
                    sg, "Note", [["note_links", "in", ver_refs]], n_query
                )
                ver_id_set = {int(v["id"]) for v in versions}
                for note in notes:
                    linked_vids = [
                        int(lk["id"])
                        for lk in (note.get("note_links") or [])
                        if isinstance(lk, dict)
                        and lk.get("type") == "Version"
                        and lk.get("id") in ver_id_set
                    ]
                    for att in note.get("attachments") or []:
                        if isinstance(att, dict) and att.get("id"):
                            aid = int(att["id"])
                            all_att_ids.add(aid)
                            for vid in linked_vids:
                                att_ids_by_version.setdefault(vid, []).append(aid)

        attachments_by_id: dict[int, dict[str, Any]] = {}
        if att_fields:
            att_query = [
                f
                for f in ("id", "filename", "this_file", "file_size", "attachment_links")
                if f in att_fields
            ]
            if "id" not in att_query:
                att_query.insert(0, "id")
            if all_att_ids:
                for a in self._sg_find_all(
                    sg, "Attachment", [["id", "in", sorted(all_att_ids)]], att_query
                ):
                    attachments_by_id[int(a["id"])] = a
            if "attachment_links" in att_fields and ver_refs:
                ver_id_set = {int(v["id"]) for v in versions}
                for a in self._sg_find_all(
                    sg, "Attachment", [["attachment_links", "in", ver_refs]], att_query
                ):
                    aid = int(a["id"])
                    attachments_by_id[aid] = a
                    for lk in a.get("attachment_links") or []:
                        if (
                            isinstance(lk, dict)
                            and lk.get("type") == "Version"
                            and lk.get("id") in ver_id_set
                        ):
                            att_ids_by_version.setdefault(int(lk["id"]), []).append(aid)

        # 4. Assemble normalized _resolved_files on each Version row
        pf_total = 0
        att_total = 0
        for v in versions:
            vid = int(v["id"])
            ent = v.get("entity")
            if isinstance(ent, dict) and ent.get("type") == "Asset" and ent.get("id"):
                asset_rec = assets_by_id.get(int(ent["id"]))
                if asset_rec:
                    v["_asset_category"] = category_label(asset_rec.get("sg_asset_type"))
                    v["_asset_code"] = str(asset_rec.get("code") or ent.get("name") or "")

            tref = v.get("sg_task")
            tid = int(tref["id"]) if isinstance(tref, dict) and tref.get("id") else None
            if tid and tid in tasks_by_id:
                v["_task_name"] = str(
                    tasks_by_id[tid].get("content") or (tref.get("name") if isinstance(tref, dict) else "") or ""
                )
            elif isinstance(tref, dict):
                v["_task_name"] = str(tref.get("name") or "")

            resolved: list[dict[str, Any]] = []

            # PublishedFiles for this version (or latest version_number on task if no direct version link)
            linked_pfs = list(pf_by_version.get(vid, []))
            if not linked_pfs and tid and tid in pf_by_task:
                task_pfs = pf_by_task[tid]
                max_vnum = max((pf.get("version_number") or 0 for pf in task_pfs), default=0)
                if max_vnum > 0:
                    linked_pfs = [
                        pf for pf in task_pfs if (pf.get("version_number") or 0) == max_vnum
                    ]
                else:
                    linked_pfs = task_pfs[-5:]

            for pf in linked_pfs:
                path_info = pf.get("path") if isinstance(pf.get("path"), dict) else {}
                pf_att_id = (
                    int(path_info["id"])
                    if path_info.get("type") == "Attachment" and path_info.get("id")
                    else None
                )
                url = str(path_info.get("url") or "").strip() or None
                if not url and pf_att_id and hasattr(sg, "get_attachment_download_url"):
                    try:
                        url = sg.get_attachment_download_url(path_info) or None
                    except Exception:
                        pass
                local_path = (
                    str(
                        path_info.get("local_path_windows")
                        or path_info.get("local_path")
                        or pf.get("path_cache")
                        or ""
                    ).strip()
                    or None
                )
                fname = (
                    str(path_info.get("name") or "").strip()
                    or (Path(local_path).name if local_path else "")
                    or str(pf.get("code") or pf.get("name") or "").strip()
                )
                if not fname:
                    continue
                pf_size_raw = (
                    pf.get("file_size")
                    or pf.get("sg_file_size")
                    or path_info.get("file_size")
                    or path_info.get("size")
                )
                pf_size = int(pf_size_raw) if isinstance(pf_size_raw, (int, float)) and pf_size_raw > 0 else None
                pf_total += 1
                resolved.append(
                    {
                        "source_id": f"pf:{pf['id']}",
                        "filename": fname,
                        "download_url": url,
                        "local_path": local_path,
                        "attachment_id": pf_att_id,
                        "published_file_id": int(pf["id"]),
                        "size_bytes": pf_size,
                        "origin": "PublishedFile",
                    }
                )

            # Attachments for this version (and its Notes)
            seen_aids: set[int] = set()
            for aid in att_ids_by_version.get(vid, []):
                if aid in seen_aids:
                    continue
                seen_aids.add(aid)
                att = attachments_by_id.get(aid)
                if not att:
                    continue
                tf = att.get("this_file") if isinstance(att.get("this_file"), dict) else {}
                fname = str(att.get("filename") or tf.get("name") or "").strip()
                if not fname:
                    continue
                att_total += 1
                resolved.append(
                    {
                        "source_id": f"att:{aid}",
                        "filename": fname,
                        "download_url": str(tf.get("url") or "").strip() or None,
                        "local_path": str(
                            tf.get("local_path_windows") or tf.get("local_path") or ""
                        ).strip()
                        or None,
                        "attachment_id": aid,
                        "size_bytes": att.get("file_size"),
                        "origin": "Attachment",
                    }
                )

            # Direct Version geometry path or uploaded movie (movie will be safely excluded by filter)
            geo = str(v.get("sg_path_to_geometry") or "").strip()
            if geo:
                resolved.append(
                    {
                        "source_id": f"ver:{vid}:geometry",
                        "filename": Path(geo).name,
                        "download_url": None,
                        "local_path": geo,
                        "size_bytes": None,
                        "origin": "Version.sg_path_to_geometry",
                    }
                )
            movie = v.get("sg_uploaded_movie")
            if isinstance(movie, dict) and (movie.get("name") or movie.get("url")):
                resolved.append(
                    {
                        "source_id": f"ver:{vid}:movie",
                        "filename": str(movie.get("name") or f"version_{vid}.mp4"),
                        "download_url": str(movie.get("url") or "").strip() or None,
                        "local_path": None,
                        "size_bytes": None,
                        "origin": "Version.sg_uploaded_movie",
                    }
                )

            v["_resolved_files"] = resolved

        self.last_scan_diagnostics.append(
            f"Linked files discovered: {pf_total} PublishedFile(s), {att_total} Attachment(s)"
        )
        return versions

    # Build the HTTP host allowlist covering the Flow site, Autodesk/ShotGrid, S3, and CloudFront.
    def _approved_hosts(self) -> list[str]:
        hosts = list(self.settings.approved_download_hosts)
        if not hosts and self.settings.site_url:
            host = urlparse(self.settings.site_url).hostname
            if host:
                hosts.append(host)
                # Standard Flow / ShotGrid media & attachment storage hosts
                hosts.append("shotgunstudio.com")
                hosts.append("autodesk.com")
                hosts.append("amazonaws.com")
                hosts.append("cloudfront.net")
        return hosts

    # Resolve (local_path, download_url) for a SourceFile, refreshing expired Flow links on demand.
    def _resolve_download_target(
        self, source: SourceFile, *, force_refresh: bool = False
    ) -> tuple[Optional[str], Optional[str]]:
        """Return (local_path, download_url) for a SourceFile, refreshing from Flow if needed."""
        local_path = source.local_path
        url = None if force_refresh else source.download_url
        if local_path and not force_refresh and Path(local_path).is_file():
            return local_path, url

        # A file:// studio link is not a download. Look up the Flow attachment anyway.
        if not _is_http_url(url) and (source.attachment_id or source.published_file_id):
            sg = self._require()
            if source.attachment_id:
                att = sg.find_one(
                    "Attachment",
                    [["id", "is", source.attachment_id]],
                    ["id", "this_file", "filename"],
                )
                if att:
                    this_file = att.get("this_file") or {}
                    candidate = str(this_file.get("url") or "").strip() or None
                    remote = self._attachment_http_url(
                        sg, {"type": "Attachment", "id": int(source.attachment_id)}
                    )
                    url = remote or (_is_http_url(candidate) and candidate) or candidate or url
                    if not local_path:
                        local_path = (
                            str(
                                this_file.get("local_path_windows")
                                or this_file.get("local_path")
                                or ""
                            ).strip()
                            or None
                        )
            if not _is_http_url(url) and source.published_file_id:
                pf = sg.find_one(
                    "PublishedFile",
                    [["id", "is", source.published_file_id]],
                    ["id", "path", "path_cache"],
                )
                if pf:
                    path_info = pf.get("path") or {}
                    candidate = str(path_info.get("url") or "").strip() or None
                    remote = None
                    if path_info.get("type") == "Attachment" and path_info.get("id"):
                        remote = self._attachment_http_url(sg, path_info)
                    url = remote or (_is_http_url(candidate) and candidate) or candidate or url
                    if not local_path:
                        local_path = (
                            str(
                                path_info.get("local_path_windows")
                                or path_info.get("local_path")
                                or pf.get("path_cache")
                                or ""
                            ).strip()
                            or None
                        )
        return local_path, url

    # Attach ShotGrid's domain-scoped _session_id cookie opener when fetching from the Flow server host.
    # References: shotgun_api3.Shotgun.get_auth_cookie_handler(), download_manager.http_fetch_to_path().
    def _build_http_opener(self, url: str):
        """Return a urllib opener carrying the ShotGrid auth cookie when fetching from the Flow host."""
        sg = self._sg
        if sg is None:
            return None
        target_host = (urlparse(url or "").hostname or "").lower()
        if not target_host:
            return None
        flow_hosts = set()
        site_host = (urlparse(self.settings.site_url or "").hostname or "").lower()
        if site_host:
            flow_hosts.add(site_host)
        cfg_server = str(getattr(getattr(sg, "config", None), "server", "") or "").lower()
        if cfg_server:
            flow_hosts.add(cfg_server.split(":")[0])
        if target_host not in flow_hosts:
            return None
        try:
            if hasattr(sg, "get_auth_cookie_handler"):
                cookie_handler = sg.get_auth_cookie_handler()
                if hasattr(sg, "_build_opener"):
                    return sg._build_opener(cookie_handler)
                return urllib.request.build_opener(cookie_handler)
        except Exception as exc:
            log.debug("Could not attach Flow auth cookie handler for %s: %s", target_host, exc)
        return None

    # Inspect a local or remote ZIP's Central Directory without downloading payloads (retries once on 403/400).
    # References: archive_service.inspect_remote_zip_members(), review_query.ReviewQueryService.run().
    def inspect_zip_metadata(
        self, source: SourceFile, limits=None
    ) -> Optional[tuple[list[Any], Optional[int]]]:
        """Read ZIP central directory without downloading file payloads (local or HTTP Range)."""
        from .archive_service import (
            ArchiveError,
            inspect_remote_zip_members,
            list_zip_members,
        )

        try:
            local_path, url = self._resolve_download_target(source)
        except Exception as exc:
            log.debug("ZIP metadata target lookup failed for %s: %s", source.source_id, exc)
            return None

        if local_path:
            lp = Path(local_path)
            if lp.is_file():
                try:
                    self._check_trusted_local(lp)
                    members = list_zip_members(lp, limits=limits)
                    return members, lp.stat().st_size
                except Exception as exc:
                    log.warning("Local ZIP metadata inspect failed for %s: %s", source.filename, exc)
                    return None

        if not url:
            return None

        hosts = self._approved_hosts()
        try:
            return inspect_remote_zip_members(
                url,
                approved_hosts=hosts,
                limits=limits,
                opener=self._build_http_opener(url),
            )
        except ArchiveError as exc:
            # Retry once with a fresh Flow pre-signed URL if S3 returned 403/400
            if ("HTTP 403" in str(exc) or "HTTP 400" in str(exc)) and (
                source.attachment_id or source.published_file_id
            ):
                try:
                    _, fresh_url = self._resolve_download_target(source, force_refresh=True)
                    if fresh_url and fresh_url != url:
                        return inspect_remote_zip_members(
                            fresh_url,
                            approved_hosts=hosts,
                            limits=limits,
                            opener=self._build_http_opener(fresh_url),
                        )
                except Exception:
                    pass
            log.info("Remote ZIP range inspect fallback for %s: %s", source.filename, exc)
            return None
        except Exception as exc:
            log.info("Remote ZIP range inspect fallback for %s: %s", source.filename, exc)
            return None

    # Probe remote or local file byte size via 1-byte HTTP Range GET (retries once with refreshed Flow URL).
    # References: archive_service.probe_remote_file_size(), review_query.ReviewQueryService._fill_missing_sizes().
    def probe_file_size(self, source: SourceFile) -> Optional[int]:
        """Probe remote/local file byte size without downloading payloads."""
        if source.size_bytes is not None and source.size_bytes > 0:
            return source.size_bytes
        from .archive_service import ArchiveError, probe_remote_file_size

        try:
            local_path, url = self._resolve_download_target(source)
        except Exception as exc:
            log.debug("Size probe target lookup failed for %s: %s", source.source_id, exc)
            return None

        if local_path:
            lp = Path(local_path)
            if lp.is_file():
                try:
                    self._check_trusted_local(lp)
                    return lp.stat().st_size
                except Exception:
                    return None

        if not url:
            return None

        hosts = self._approved_hosts()
        try:
            return probe_remote_file_size(
                url,
                approved_hosts=hosts,
                opener=self._build_http_opener(url),
            )
        except ArchiveError as exc:
            if ("HTTP 403" in str(exc) or "HTTP 400" in str(exc)) and (
                source.attachment_id or source.published_file_id
            ):
                try:
                    _, fresh_url = self._resolve_download_target(source, force_refresh=True)
                    if fresh_url and fresh_url != url:
                        return probe_remote_file_size(
                            fresh_url,
                            approved_hosts=hosts,
                            opener=self._build_http_opener(fresh_url),
                        )
                except Exception:
                    pass
            log.debug("Remote size probe failed for %s: %s", source.filename, exc)
            return None
        except Exception as exc:
            log.debug("Remote size probe failed for %s: %s", source.filename, exc)
            return None

    # Verify that a local/UNC file path lies inside settings.trusted_network_roots when configured.
    def _check_trusted_local(self, path: Path) -> None:
        roots = [Path(r) for r in self.settings.trusted_network_roots]
        if roots:
            resolved = path.resolve()
            for root in roots:
                try:
                    resolved.relative_to(root.resolve())
                    return
                except ValueError:
                    continue
            raise FlowError(f"Local path is outside trusted roots: {path}")

    # Ask Flow for an https attachment URL. A file:// result is ignored.
    def _attachment_http_url(self, sg, attachment: dict) -> Optional[str]:
        if sg is None or not hasattr(sg, "get_attachment_download_url"):
            return None
        try:
            fresh = sg.get_attachment_download_url(attachment) or None
        except Exception as exc:
            log.debug("Flow attachment URL lookup failed: %s", exc)
            return None
        if _is_http_url(fresh):
            return str(fresh).strip()
        return None

    # Download an uploaded Flow attachment when the stored link is only a studio file:// path.
    def _save_flow_attachment(self, source: SourceFile, dest: Path) -> bool:
        sg = self._sg
        if sg is None or not hasattr(sg, "download_attachment"):
            return False
        attachment = None
        if source.attachment_id:
            attachment = {"type": "Attachment", "id": int(source.attachment_id)}
        elif source.published_file_id:
            try:
                pf = sg.find_one(
                    "PublishedFile",
                    [["id", "is", source.published_file_id]],
                    ["id", "path"],
                )
            except Exception as exc:
                log.debug("PublishedFile lookup failed during inspect: %s", exc)
                pf = None
            path_info = (pf or {}).get("path") or {}
            if path_info.get("type") == "Attachment" and path_info.get("id"):
                attachment = {"type": "Attachment", "id": int(path_info["id"])}
        if attachment is None:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            sg.download_attachment(attachment, file_path=str(dest))
        except TypeError:
            try:
                sg.download_attachment(attachment_id=attachment["id"], file_path=str(dest))
            except Exception as exc:
                log.debug("Flow attachment download failed: %s", exc)
                return False
        except Exception as exc:
            log.debug("Flow attachment download failed: %s", exc)
            if dest.exists() and dest.stat().st_size == 0:
                dest.unlink()
            return False
        if dest.is_file() and dest.stat().st_size > 0:
            return True
        if dest.exists():
            dest.unlink()
        return False

    # Copy from trusted local storage or download over HTTPS (with Flow auth cookies & 403 URL refresh).
    # References: download_manager.http_fetch_to_path(), _build_http_opener().
    def download_attachment_to(
        self, source: SourceFile, dest: Path, progress=None, cancel_check=None
    ) -> Path:
        from .download_manager import http_fetch_to_path

        local_path, url = self._resolve_download_target(source)
        if local_path and Path(local_path).is_file():
            path = Path(local_path)
            self._check_trusted_local(path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            import shutil

            shutil.copy2(path, dest)
            return dest

        if not _is_http_url(url):
            if self._save_flow_attachment(source, dest):
                return dest
            if local_path:
                raise FlowError(f"Local studio path not accessible from this PC: {local_path}")
            if url:
                raise FlowError(
                    "Source is a local-only file link not accessible from this PC: "
                    f"{url}. Flow did not return a downloadable copy of this archive."
                )
            raise FlowError(
                f"No downloadable URL for source {source.source_id}. "
                "Refresh Preview after signing in, then try Inspect ZIP again."
            )

        hosts = self._approved_hosts()
        try:
            return http_fetch_to_path(
                url,
                dest,
                approved_hosts=hosts,
                cancel_check=cancel_check or (lambda: False),
                progress=progress,
                expected_size=source.size_bytes,
                filename=source.filename,
                opener=self._build_http_opener(url),
            )
        except IOError as exc:
            # Refresh short-lived Flow S3 pre-signed URL once on HTTP 403/400
            if ("HTTP 403" in str(exc) or "HTTP 400" in str(exc)) and (
                source.attachment_id or source.published_file_id
            ):
                _, fresh_url = self._resolve_download_target(source, force_refresh=True)
                if fresh_url and fresh_url != url:
                    return http_fetch_to_path(
                        fresh_url,
                        dest,
                        approved_hosts=hosts,
                        cancel_check=cancel_check or (lambda: False),
                        progress=progress,
                        expected_size=source.size_bytes,
                        filename=source.filename,
                        opener=self._build_http_opener(fresh_url),
                    )
            raise

    # Launch or bring forward local Autodesk Flow Create using the configured path.
    def launch_create(self) -> tuple[bool, str]:
        return launch_flow_create(self.settings.create_launch_path)


# True when the link can be fetched over HTTP. file:// studio paths are not remote downloads.
def _is_http_url(url: Optional[str]) -> bool:
    return bool(url) and str(url).lower().startswith(("http://", "https://"))


# Probe whether a loopback TCP port (such as Flow Create's port 9006) is already listening.
def _is_local_port_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# Detect an already-running Flow Create process on Windows (port 9006 or tasklist check) to avoid duplicates.
def _is_flow_create_running(configured_path: str = "") -> bool:
    """Detect an already-running Flow Create / ShotGrid Create instance on Windows.

    Launching a second copy causes Flow Create's 'Port 9006 already in use' websocket error.
    """
    if not sys.platform.startswith("win"):
        return False
    # Fast check: Flow Create's local integration websocket listens on 127.0.0.1:9006
    if _is_local_port_listening(9006):
        return True
    target_names = {
        "flow production tracking create.exe",
        "shotgrid create.exe",
        "shotguncreate.exe",
        "shotgun create.exe",
    }
    if configured_path.strip():
        target_names.add(Path(configured_path.strip()).name.lower())
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            text=True,
            errors="ignore",
            timeout=3,
            creationflags=creationflags,
        )
        for line in out.splitlines():
            line = line.strip()
            if not line.startswith('"'):
                continue
            proc_name = line.split('"', 2)[1].strip().lower()
            if proc_name in target_names:
                return True
    except Exception:
        pass
    return False


# Restore and foreground an already-open Flow Create desktop window on Windows via Win32 EnumWindows.
def _focus_existing_create_window() -> bool:
    """Best-effort bring an existing Flow Create window to the foreground on Windows."""
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        matched: list[int] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0 or length > 256:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip().lower()
            if title == "create" or "shotgrid create" in title or "flow production tracking create" in title:
                matched.append(hwnd)
                return False
            return True

        user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        if matched:
            hwnd = matched[0]
            SW_RESTORE = 9
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


# Open Autodesk Flow Create from configured or standard Windows install paths, reusing any running instance.
# References: ui.AppController._on_start().
def launch_flow_create(configured_path: str = "") -> tuple[bool, str]:
    """Open Flow Create using a verified path or common Windows install locations.

    If Flow Create is already running, reuses the existing instance instead of spawning a
    second copy (which triggers Flow Create's 'Port 9006 already in use' websocket error).
    """
    candidates: list[Path] = []
    if configured_path.strip():
        cfg = Path(configured_path.strip())
        if not cfg.is_file():
            return (
                False,
                f"Configured Flow Create path was not found: {cfg}. "
                "Update the path in Settings, or continue with API-based scan.",
            )
        candidates.append(cfg)

    if _is_flow_create_running(configured_path):
        _focus_existing_create_window()
        return True, "Flow Create is already running — reusing existing window"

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
