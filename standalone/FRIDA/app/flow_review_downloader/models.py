"""Core domain data models for FRIDA (Flow Review Item Download Assistant).

Purpose:
    Defines the typed enums and dataclasses shared across Flow querying,
    eligibility filtering, ZIP inspection, download planning, and the GUI
    (projects, reviewers, assets, versions with age math, source files,
    exclusions, preview results, download plans, and transfer outcomes).

Connections:
    - Constructed by `flow_client.py`, `mock_flow_client.py`, and `review_query.py`.
    - Filtered by `filters.py` and inspected by `archive_service.py`.
    - Executed into outcomes by `download_manager.py` and rendered by `ui.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


# Classifies whether a preview row is a direct file, a member inside a ZIP, or an uninspected ZIP.
# References: filters.filter_source_files(), review_query.ReviewQueryService, download_manager.DownloadManager.
class SourceKind(str, Enum):
    DIRECT = "Direct"
    ZIP_MEMBER = "ZIP member"
    UNRESOLVED_ZIP = "Unresolved ZIP"


# Lifecycle states reported by DownloadManager and rendered per row in ui.EmbeddedDownloadsPanel.
class TransferStatus(str, Enum):
    PENDING = "Pending"
    DOWNLOADING = "Downloading"
    EXTRACTING = "Extracting"
    COMPLETE = "Complete"
    ALREADY_PRESENT = "Already present"
    SKIPPED = "Skipped"
    FAILED = "Failed"
    CANCELLED = "Cancelled"


# Lightweight descriptor for a Flow/ShotGrid Project shown in the main project selector.
@dataclass(frozen=True)
class ProjectInfo:
    id: int
    name: str
    code: Optional[str] = None


# Lightweight descriptor for a Flow/ShotGrid HumanUser shown in the reviewer selector.
@dataclass(frozen=True)
class ReviewerInfo:
    id: int
    name: str
    login: Optional[str] = None


# Asset identity and canonical category (Weapons | Environment | Items | Vehicles).
# References: filters.resolve_category().
@dataclass(frozen=True)
class AssetRef:
    id: int
    code: str
    name: str
    category: str  # canonical: Weapons | Environment | Items | Vehicles


# Version/Task metadata attached to each file, including UTC timestamp for the Preview Age column.
# References: ui._fmt_age_days(), ui.sort_preview_rows().
@dataclass(frozen=True)
class VersionRef:
    id: int
    code: str
    name: str
    task_name: Optional[str] = None
    status: Optional[str] = None
    created_at_utc: Optional[str] = None

    # Compute elapsed days since created_at_utc (clamped >= 0.0), or None if timestamp is absent/unparseable.
    def age_days(self, now_utc: Optional[datetime] = None) -> Optional[float]:
        """Elapsed age in days since created_at_utc, or None if unknown."""
        if not self.created_at_utc:
            return None
        try:
            s = self.created_at_utc.strip()
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            now = now_utc or datetime.now(timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            delta = (now - dt).total_seconds() / 86400.0
            return max(0.0, delta)
        except Exception:
            return None


# One selectable payload (.mb / .spp) or unresolved ZIP archive surfaced in the Preview window.
# References: review_query.ReviewQueryService.run(), download_manager.DownloadManager.build_plan().
@dataclass(frozen=True)
class SourceFile:
    """One selectable payload or unresolved archive row in the preview."""

    # Stable identity used for selection preservation across sort/filter/refresh.
    source_id: str
    asset: AssetRef
    version: VersionRef
    filename: str
    kind: SourceKind
    size_bytes: Optional[int] = None
    # Direct attachment / published file identifiers
    attachment_id: Optional[int] = None
    published_file_id: Optional[int] = None
    download_url: Optional[str] = None
    local_path: Optional[str] = None
    # ZIP context
    archive_source_id: Optional[str] = None
    archive_filename: Optional[str] = None
    archive_member_name: Optional[str] = None
    archive_member_index: Optional[int] = None
    # Compressed size of the parent ZIP, when known before that archive starts.
    archive_size_bytes: Optional[int] = None
    # Content hash when known (hex digest); never a signed URL.
    content_hash: Optional[str] = None
    content_hash_algo: Optional[str] = None
    # Provenance / diagnostics
    review_entity_type: Optional[str] = None
    review_entity_id: Optional[int] = None
    notes: Optional[str] = None

    # Return lowercase final file extension without leading dot (empty string if none).
    @property
    def extension(self) -> str:
        name = self.filename.rsplit(".", 1)
        return name[-1].lower() if len(name) == 2 else ""


# Explains why a candidate file or asset was filtered out during preview discovery.
# References: filters.filter_source_files(), ui.AppController.
@dataclass
class ExclusionRecord:
    reason: str
    filename: Optional[str] = None
    asset_code: Optional[str] = None
    category: Optional[str] = None
    details: Optional[str] = None


# Complete read-only scan output passed from ReviewQueryService to the Preview view.
# References: review_query.ReviewQueryService.run(), ui.AppController.
@dataclass
class PreviewResult:
    project: ProjectInfo
    reviewer: ReviewerInfo
    review_date_label: str  # DDMonYYYY
    destination: str
    files: list[SourceFile] = field(default_factory=list)
    exclusions: list[ExclusionRecord] = field(default_factory=list)
    unresolved_archives: list[SourceFile] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


# One chosen SourceFile paired with its collision-safe destination filename in the review folder.
# References: paths.disambiguate_filename(), download_manager.DownloadManager.build_plan().
@dataclass(frozen=True)
class DownloadItem:
    source: SourceFile
    destination_name: str
    selected: bool = True


# Immutable execution plan linking selected DownloadItems and any parent ZIP archives needed once.
# References: download_manager.DownloadManager.execute(), ui.EmbeddedDownloadsPanel.
@dataclass
class DownloadPlan:
    project: ProjectInfo
    review_date_label: str
    destination_dir: str
    items: list[DownloadItem] = field(default_factory=list)
    # Archives that must be fetched once for member extraction
    archives_needed: dict[str, SourceFile] = field(default_factory=dict)
    # When True, explicitly selected items re-download and atomically overwrite existing files on disk.
    overwrite_existing: bool = True


# Final result recorded for a single DownloadItem in the summary and JSON manifest.
# References: download_manager.DownloadManager._write_manifest().
@dataclass
class ItemOutcome:
    source_id: str
    filename: str
    final_path: Optional[str]
    status: TransferStatus
    bytes_written: int = 0
    message: Optional[str] = None
    content_hash: Optional[str] = None


# Aggregate report returned when DownloadManager.execute() finishes, with success/failure counts.
# References: ui.EmbeddedDownloadsPanel.finished().
@dataclass
class DownloadSummary:
    project: ProjectInfo
    review_date_label: str
    destination_dir: str
    selected_count: int
    outcomes: list[ItemOutcome] = field(default_factory=list)

    # Count items that were newly saved or already present with identical content.
    @property
    def success_count(self) -> int:
        return sum(
            1
            for o in self.outcomes
            if o.status in (TransferStatus.COMPLETE, TransferStatus.ALREADY_PRESENT)
        )

    # Count items that ended in TransferStatus.FAILED.
    @property
    def failed_count(self) -> int:
        return sum(1 for o in self.outcomes if o.status == TransferStatus.FAILED)


# Result of Flow schema/connection discovery printed by --diagnose or shown in Settings.
# References: flow_client.LiveFlowClient.discover_schema(), main.main().
@dataclass
class SchemaDiagnostic:
    site_url: str
    authenticated: bool
    reviewer: Optional[ReviewerInfo]
    projects: list[ProjectInfo]
    entity_types: list[str]
    notes: list[str] = field(default_factory=list)
    queue_mapping_ok: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


# Return a shallow-copied SourceFile with selected fields updated (preserves immutability).
def with_source_updates(source: SourceFile, **kwargs: Any) -> SourceFile:
    return replace(source, **kwargs)
