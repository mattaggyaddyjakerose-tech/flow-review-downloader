"""Typed records for review entries, sources, archive members, and download plans."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Optional


class SourceKind(str, Enum):
    DIRECT = "Direct"
    ZIP_MEMBER = "ZIP member"
    UNRESOLVED_ZIP = "Unresolved ZIP"


class TransferStatus(str, Enum):
    PENDING = "Pending"
    DOWNLOADING = "Downloading"
    EXTRACTING = "Extracting"
    COMPLETE = "Complete"
    ALREADY_PRESENT = "Already present"
    SKIPPED = "Skipped"
    FAILED = "Failed"
    CANCELLED = "Cancelled"


@dataclass(frozen=True)
class ProjectInfo:
    id: int
    name: str
    code: Optional[str] = None


@dataclass(frozen=True)
class ReviewerInfo:
    id: int
    name: str
    login: Optional[str] = None


@dataclass(frozen=True)
class AssetRef:
    id: int
    code: str
    name: str
    category: str  # canonical: Weapons | Environment | Items | Vehicles


@dataclass(frozen=True)
class VersionRef:
    id: int
    code: str
    name: str
    task_name: Optional[str] = None
    status: Optional[str] = None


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
    # Content hash when known (hex digest); never a signed URL.
    content_hash: Optional[str] = None
    content_hash_algo: Optional[str] = None
    # Provenance / diagnostics
    review_entity_type: Optional[str] = None
    review_entity_id: Optional[int] = None
    notes: Optional[str] = None

    @property
    def extension(self) -> str:
        name = self.filename.rsplit(".", 1)
        return name[-1].lower() if len(name) == 2 else ""


@dataclass
class ExclusionRecord:
    reason: str
    filename: Optional[str] = None
    asset_code: Optional[str] = None
    category: Optional[str] = None
    details: Optional[str] = None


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


@dataclass(frozen=True)
class DownloadItem:
    source: SourceFile
    destination_name: str
    selected: bool = True


@dataclass
class DownloadPlan:
    project: ProjectInfo
    review_date_label: str
    destination_dir: str
    items: list[DownloadItem] = field(default_factory=list)
    # Archives that must be fetched once for member extraction
    archives_needed: dict[str, SourceFile] = field(default_factory=dict)


@dataclass
class ItemOutcome:
    source_id: str
    filename: str
    final_path: Optional[str]
    status: TransferStatus
    bytes_written: int = 0
    message: Optional[str] = None
    content_hash: Optional[str] = None


@dataclass
class DownloadSummary:
    project: ProjectInfo
    review_date_label: str
    destination_dir: str
    selected_count: int
    outcomes: list[ItemOutcome] = field(default_factory=list)

    @property
    def success_count(self) -> int:
        return sum(
            1
            for o in self.outcomes
            if o.status in (TransferStatus.COMPLETE, TransferStatus.ALREADY_PRESENT)
        )

    @property
    def failed_count(self) -> int:
        return sum(1 for o in self.outcomes if o.status == TransferStatus.FAILED)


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


def with_source_updates(source: SourceFile, **kwargs: Any) -> SourceFile:
    return replace(source, **kwargs)
