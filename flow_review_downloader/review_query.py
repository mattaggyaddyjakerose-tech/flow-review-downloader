"""Read-only review queue discovery, ZIP inspection, and file-size probing.

Purpose:
    Coordinates the complete Preview scan pipeline without downloading any file
    payloads:
    1. Converts the user's selected review date into a UTC half-open window.
    2. Queries `FlowClient.find_review_sources()` for matching review versions.
    3. Maps live or mock rows into `SourceFile` records and deduplicates them.
    4. Applies `filters.filter_source_files()` (category + extension allowlist).
    5. Auto-inspects remote/local ZIP directories via HTTP Range reads so only
       members matching `settings.allowed_extensions` appear in the preview table.
    6. Probes missing byte sizes in parallel for Direct files and unresolved ZIPs.

Connections:
    - Called by `ui.AppController._start_scan()` for startup scans and refreshes.
    - Uses `flow_client.py` (or `mock_flow_client.py`), `filters.py`,
      `archive_service.py`, `paths.py`, `models.py`, and `settings.py`.
    - Verified by `tests/test_review_and_download.py`, `tests/test_live_flow_scan.py`,
      and `tests/test_refresh_overnight.py`.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from .archive_service import ArchiveLimits, eligible_payload_members
from .filters import (
    FilterConfig,
    category_label,
    describe_allowed_extensions,
    filter_source_files,
    is_allowed_payload_filename,
)
from .flow_client import FlowClient, FlowError
from .mock_flow_client import MockFlowClient, build_mock_source_files
from .models import (
    ExclusionRecord,
    PreviewResult,
    ProjectInfo,
    ReviewerInfo,
    SourceFile,
    SourceKind,
    with_source_updates,
)
from .paths import format_review_date, resolve_review_destination
from .settings import AppSettings

log = logging.getLogger(__name__)


# Newer created_at, then higher version id, wins.
def _version_rank(src: SourceFile) -> tuple[str, int]:
    return (src.version.created_at_utc or "", int(src.version.id or 0))


# For each asset, keep files from the newest reviewed version that has this type.
# An uninspected ZIP stays in the running so a later inspect can find the type.
def _latest_matching_files(sources: list[SourceFile], extension: str) -> list[SourceFile]:
    ext = extension.strip().lower()
    if ext and not ext.startswith("."):
        ext = "." + ext
    by_asset: dict[int, list[SourceFile]] = {}
    for src in sources:
        by_asset.setdefault(src.asset.id, []).append(src)
    kept: list[SourceFile] = []
    for items in by_asset.values():
        versions: dict[int, list[SourceFile]] = {}
        for src in items:
            matches = src.kind == SourceKind.UNRESOLVED_ZIP or is_allowed_payload_filename(
                src.filename, (ext,)
            )
            if matches:
                versions.setdefault(src.version.id, []).append(src)
        if not versions:
            continue
        best_id = None
        best_rank: tuple[str, int] | None = None
        for src in items:
            if src.version.id not in versions:
                continue
            rank = _version_rank(src)
            if best_rank is None or rank > best_rank:
                best_rank = rank
                best_id = src.version.id
        if best_id is not None:
            kept.extend(versions[best_id])
    return kept


# Convert a local calendar date and timezone into [midnight, next midnight) UTC ISO bounds.
# References: ReviewQueryService.run(), flow_client.LiveFlowClient.find_review_sources().
def local_day_bounds(
    review_day: date,
    tz_name: str = "local",
) -> tuple[datetime, datetime, str, str]:
    """Return (start, end, start_utc_iso, end_utc_iso) for half-open [midnight, next midnight)."""
    if tz_name and tz_name != "local":
        tz = ZoneInfo(tz_name)
    else:
        tz = datetime.now().astimezone().tzinfo or timezone.utc

    start_local = datetime.combine(review_day, time.min, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)
    return (
        start_local,
        end_local,
        start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


# High-level read-only orchestrator that turns a Flow review query into a PreviewResult.
# References: ui.AppController._start_scan().
class ReviewQueryService:
    # Bind the active FlowClient (live or mock) and AppSettings for a scan.
    def __init__(self, client: FlowClient, settings: AppSettings) -> None:
        self.client = client
        self.settings = settings

    # Execute the full read-only scan: query Flow, filter, inspect ZIPs, probe sizes, build PreviewResult.
    def run(
        self,
        project: ProjectInfo,
        reviewer: ReviewerInfo,
        review_day: date,
        output_root: Path,
        cancel_check=None,
        on_status=None,
    ) -> PreviewResult:
        # Report a short live status line to the Searching overlay when the UI asks for one.
        def status(msg: str) -> None:
            if not on_status:
                return
            try:
                on_status(msg)
            except Exception:
                log.debug("Scan status callback failed", exc_info=True)

        # Compute destination folder name (Fetch_<DDMonYYYY>) and UTC query bounds.
        # ui.AppController rolls a pinned "today" forward before calling run(), so
        # a submission posted after midnight is inside this window. Versions newer
        # than day_end stay excluded (tomorrow is not pulled into today's folder).
        status("Preparing the review window")
        label = format_review_date(review_day)
        dest = resolve_review_destination(output_root, review_day)
        _start, _end, start_iso, end_iso = local_day_bounds(
            review_day, self.settings.timezone
        )

        if cancel_check and cancel_check():
            raise FlowError("Scan cancelled")

        # Query Flow for every pending version awaiting this reviewer, including earlier days.
        status("Querying the Flow review queue")
        include_earlier_pending = True
        raw = self.client.find_review_sources(
            project.id,
            reviewer.id,
            start_iso,
            end_iso,
            include_earlier_pending,
        )

        if cancel_check and cancel_check():
            raise FlowError("Scan cancelled")

        # Convert raw backend rows into candidate SourceFile objects.
        extra_exclusions: list[ExclusionRecord] = []
        if isinstance(self.client, MockFlowClient):
            candidates = build_mock_source_files(self.client, raw)
        else:
            candidates, extra_exclusions = self._sources_from_live_rows(raw)

        # Deduplicate identical source IDs while retaining first provenance.
        seen: set[str] = set()
        deduped: list[SourceFile] = []
        for src in candidates:
            if src.source_id in seen:
                continue
            seen.add(src.source_id)
            deduped.append(src)

        # Apply category rules and the reviewer's allowed extensions.
        allowed = tuple(self.settings.allowed_extensions)
        shown = describe_allowed_extensions(allowed)
        status(f"Filtering files ({shown})")
        filter_cfg = FilterConfig(
            category_aliases=dict(self.settings.category_aliases),
            treat_props_as_items=self.settings.treat_props_as_items,
            allowed_extensions=allowed,
            enabled_categories=tuple(self.settings.enabled_categories)
            if self.settings.categories_configured
            else (),
        )
        kept, exclusions = filter_source_files(deduped, filter_cfg)
        exclusions.extend(extra_exclusions)

        # Auto-inspect ZIP central directories (no payload download) for allowed members.
        status("Inspecting ZIP archives")
        files: list[SourceFile] = []
        unresolved: list[SourceFile] = []
        zip_diag_notes: list[str] = []
        archive_limits = ArchiveLimits(
            max_archive_bytes=self.settings.max_archive_bytes,
            max_members=self.settings.max_archive_members,
            max_decompressed_bytes=self.settings.max_decompressed_bytes,
            max_compression_ratio=self.settings.max_compression_ratio,
        )
        for src in kept:
            if src.kind == SourceKind.UNRESOLVED_ZIP:
                if self.settings.skip_unresolved_zips:
                    exclusions.append(
                        ExclusionRecord(
                            reason="Unresolved ZIP skipped by studio policy setting",
                            filename=src.filename,
                            asset_code=src.asset.code,
                            category=src.asset.category,
                        )
                    )
                    continue
                if cancel_check and cancel_check():
                    raise FlowError("Scan cancelled")
                inspected = self.client.inspect_zip_metadata(src, limits=archive_limits)
                if inspected is not None:
                    members, total_archive_bytes = inspected
                    eligible = eligible_payload_members(members, allowed)
                    non_dir = [m for m in members if not m.is_dir]
                    eligible_idx = {m.index for m in eligible}
                    skipped_members = [m for m in non_dir if m.index not in eligible_idx]
                    archive_size = (
                        total_archive_bytes
                        if total_archive_bytes and total_archive_bytes > 0
                        else src.size_bytes
                    )
                    for m in eligible:
                        files.append(
                            SourceFile(
                                source_id=f"{src.source_id}:m:{m.index}",
                                asset=src.asset,
                                version=src.version,
                                filename=m.basename,
                                kind=SourceKind.ZIP_MEMBER,
                                size_bytes=m.file_size,
                                archive_size_bytes=archive_size,
                                attachment_id=src.attachment_id,
                                published_file_id=src.published_file_id,
                                download_url=src.download_url,
                                local_path=src.local_path,
                                archive_source_id=src.archive_source_id or src.source_id,
                                archive_filename=src.filename,
                                archive_member_name=m.name,
                                archive_member_index=m.index,
                                review_entity_type=src.review_entity_type,
                                review_entity_id=src.review_entity_id,
                            )
                        )
                    # Record members whose suffix is outside the active allowlist.
                    if skipped_members:
                        ext_counts: dict[str, int] = {}
                        for sm in skipped_members:
                            ext = (Path(sm.name).suffix or "(no ext)").lower()
                            ext_counts[ext] = ext_counts.get(ext, 0) + 1
                        ext_summary = ", ".join(
                            f"{ext} ({cnt})"
                            for ext, cnt in sorted(ext_counts.items(), key=lambda kv: -kv[1])[:8]
                        )
                        if not eligible:
                            exclusions.append(
                                ExclusionRecord(
                                    reason=(
                                        f"ZIP inspected ({len(non_dir)} file(s): {ext_summary}) - "
                                        f"no files matching allowed extensions ({shown})"
                                    ),
                                    filename=src.filename,
                                    asset_code=src.asset.code,
                                    category=src.asset.category,
                                )
                            )
                        else:
                            exclusions.append(
                                ExclusionRecord(
                                    reason=(
                                        f"Excluded {len(skipped_members)} member(s) outside allowed "
                                        f"extensions ({shown}) inside {src.filename}: {ext_summary}"
                                    ),
                                    filename=src.filename,
                                    asset_code=src.asset.code,
                                    category=src.asset.category,
                                )
                            )
                    size_note = (
                        f"{total_archive_bytes / (1024 * 1024):.1f} MiB"
                        if total_archive_bytes
                        else "size unknown"
                    )
                    zip_diag_notes.append(
                        f"Auto-inspected ZIP '{src.filename}' ({size_note}): "
                        f"{len(eligible)} eligible file(s) ({shown}) out of {len(non_dir)} total member(s)"
                    )
                else:
                    unresolved.append(src)
            else:
                files.append(src)

        # Probe missing sizes for direct files and unresolved ZIPs in parallel via 1-byte Range GET.
        status("Checking file sizes")
        files = self._fill_missing_sizes(files, cancel_check=cancel_check)
        unresolved = self._fill_missing_sizes(unresolved, cancel_check=cancel_check)

        # Assemble human-readable diagnostic lines shown in the Preview Diagnostics panel.
        diagnostics = [
            f"Queue rows returned: {len(raw)}",
            f"Candidate files before filter: {len(deduped)}",
            f"Eligible files: {len(files)}",
            f"Unresolved archives: {len(unresolved)}",
            f"Exclusions: {len(exclusions)}",
            f"Day window UTC: [{start_iso}, {end_iso})",
            f"Include earlier pending reviews: {include_earlier_pending}",
        ]
        diagnostics.extend(zip_diag_notes)
        client_diags = list(getattr(self.client, "last_scan_diagnostics", []) or [])
        if client_diags:
            diagnostics.extend(client_diags)
        if self.settings.demo_mode or isinstance(self.client, MockFlowClient):
            diagnostics.insert(0, "DEMO MODE — mock adapter (no live Flow traffic)")

        return PreviewResult(
            project=project,
            reviewer=reviewer,
            review_date_label=label,
            destination=str(dest),
            files=files,
            exclusions=exclusions,
            unresolved_archives=unresolved,
            diagnostics=diagnostics,
        )

    # Latest already-reviewed file of one type in one category, for each asset.
    def run_reviewed_search(
        self,
        project: ProjectInfo,
        reviewer: ReviewerInfo,
        review_day: date,
        output_root: Path,
        category: str,
        extension: str,
        cancel_check=None,
        on_status=None,
    ) -> PreviewResult:
        def status(msg: str) -> None:
            if not on_status:
                return
            try:
                on_status(msg)
            except Exception:
                log.debug("Reviewed search status callback failed", exc_info=True)

        label = format_review_date(review_day)
        dest = resolve_review_destination(output_root, review_day)
        ext = extension.strip().lower()
        if ext and not ext.startswith("."):
            ext = "." + ext
        status(f"Searching reviewed {category} {ext} files")
        if cancel_check and cancel_check():
            raise FlowError("Scan cancelled")
        raw = self.client.find_reviewed_sources(project.id, category)
        if cancel_check and cancel_check():
            raise FlowError("Scan cancelled")
        extra_exclusions: list[ExclusionRecord] = []
        if isinstance(self.client, MockFlowClient):
            candidates = build_mock_source_files(self.client, raw)
        else:
            candidates, extra_exclusions = self._sources_from_live_rows(raw)
        seen: set[str] = set()
        deduped: list[SourceFile] = []
        for src in candidates:
            if src.source_id in seen:
                continue
            seen.add(src.source_id)
            deduped.append(src)
        narrowed = _latest_matching_files(deduped, ext)
        allowed = (ext,)
        shown = describe_allowed_extensions(allowed)
        status(f"Filtering files ({shown})")
        filter_cfg = FilterConfig(
            category_aliases=dict(self.settings.category_aliases),
            treat_props_as_items=self.settings.treat_props_as_items,
            allowed_extensions=allowed,
            enabled_categories=(category,),
        )
        kept, exclusions = filter_source_files(narrowed, filter_cfg)
        exclusions.extend(extra_exclusions)
        files: list[SourceFile] = []
        unresolved: list[SourceFile] = []
        for src in kept:
            if src.kind == SourceKind.UNRESOLVED_ZIP:
                unresolved.append(src)
            else:
                files.append(src)
        files = self._fill_missing_sizes(files, cancel_check=cancel_check)
        unresolved = self._fill_missing_sizes(unresolved, cancel_check=cancel_check)
        diagnostics = [
            f"Reviewed search: {category} / {ext}",
            f"Reviewed versions returned: {len(raw)}",
            f"Latest matching files: {len(files)}",
            "Most recent reviewed file of this type, one version per asset.",
        ]
        client_diags = list(getattr(self.client, "last_scan_diagnostics", []) or [])
        if client_diags:
            diagnostics.extend(client_diags)
        if self.settings.demo_mode or isinstance(self.client, MockFlowClient):
            diagnostics.insert(0, "DEMO MODE — mock adapter (no live Flow traffic)")
        return PreviewResult(
            project=project,
            reviewer=reviewer,
            review_date_label=label,
            destination=str(dest),
            files=files,
            exclusions=exclusions,
            unresolved_archives=unresolved,
            diagnostics=diagnostics,
        )

    # Probe missing size_bytes in parallel using client.probe_file_size() without downloading payloads.
    # References: flow_client.LiveFlowClient.probe_file_size(), archive_service.probe_remote_file_size().
    def _fill_missing_sizes(
        self, items: list[SourceFile], *, cancel_check=None
    ) -> list[SourceFile]:
        """Populate missing size_bytes via read-only size probes (parallel, best-effort)."""
        missing_idx = [
            i for i, src in enumerate(items) if src.size_bytes is None or src.size_bytes <= 0
        ]
        if not missing_idx:
            return items

        updated = list(items)

        # Probe a single SourceFile index safely, ignoring transient probe errors.
        def _probe_one(idx: int) -> tuple[int, Optional[int]]:
            if cancel_check and cancel_check():
                return idx, None
            try:
                return idx, self.client.probe_file_size(items[idx])
            except Exception:
                return idx, None

        workers = min(6, len(missing_idx))
        if workers <= 1:
            for idx in missing_idx:
                _, size = _probe_one(idx)
                if size is not None and size > 0:
                    updated[idx] = with_source_updates(updated[idx], size_bytes=size)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for idx, size in pool.map(_probe_one, missing_idx):
                    if size is not None and size > 0:
                        updated[idx] = with_source_updates(updated[idx], size_bytes=size)
        return updated

    # Convert enriched Flow Version rows from LiveFlowClient into SourceFile candidates + exclusions.
    # References: flow_client.LiveFlowClient._enrich_versions_with_files().
    def _sources_from_live_rows(
        self, rows: list[dict]
    ) -> tuple[list[SourceFile], list[ExclusionRecord]]:
        """Map live Flow Version rows + batch-resolved file records to SourceFiles."""
        from .models import AssetRef, VersionRef

        out: list[SourceFile] = []
        extra_exclusions: list[ExclusionRecord] = []
        for row in rows:
            entity = row.get("entity") if isinstance(row.get("entity"), dict) else {}
            asset_code = str(
                row.get("_asset_code")
                or entity.get("name")
                or entity.get("id")
                or row.get("code")
                or f"version_{row.get('id')}"
            )
            asset_category = category_label(
                row.get("_asset_category")
                or (entity.get("sg_asset_type") if isinstance(entity, dict) else None)
                or row.get("sg_asset_type")
            )
            asset = AssetRef(
                id=int(entity.get("id") or row.get("id") or 0),
                code=asset_code,
                name=str(entity.get("name") or asset_code),
                category=asset_category,
            )
            task_name = str(row.get("_task_name") or "").strip() or None
            if not task_name and isinstance(row.get("sg_task"), dict):
                task_name = str(row["sg_task"].get("name") or "").strip() or None

            # Preserve UTC submission/creation timestamp for the Preview Age column.
            created_utc = row.get("_review_timestamp_utc")
            if not created_utc:
                raw_dt = row.get("created_at") or row.get("updated_at")
                if isinstance(raw_dt, datetime):
                    dt_val = raw_dt if raw_dt.tzinfo else raw_dt.replace(tzinfo=timezone.utc)
                    created_utc = dt_val.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                elif isinstance(raw_dt, str) and raw_dt.strip():
                    created_utc = raw_dt.strip()

            version = VersionRef(
                id=int(row.get("id") or 0),
                code=str(row.get("code") or f"id{row.get('id')}"),
                name=str(row.get("name") or ""),
                task_name=task_name,
                status=row.get("sg_status_list"),
                created_at_utc=created_utc,
            )

            # Record an exclusion if a Version in Flow has no linked PublishedFile or Attachment.
            resolved = row.get("_resolved_files") or []
            if not resolved:
                raw_atts = row.get("attachments") or []
                for att in raw_atts:
                    if isinstance(att, SourceFile):
                        out.append(att)
                if not any(isinstance(a, SourceFile) for a in raw_atts):
                    extra_exclusions.append(
                        ExclusionRecord(
                            reason=(
                                "Review version found in Flow, but no PublishedFile or "
                                "Attachment is linked to this version/task"
                            ),
                            filename=f"{version.code} ({task_name or 'no task'})",
                            asset_code=asset.code,
                            category=asset.category,
                        )
                    )
                continue

            # Emit one SourceFile per resolved attachment or PublishedFile dictionary.
            for entry in resolved:
                if isinstance(entry, SourceFile):
                    out.append(entry)
                    continue
                if not isinstance(entry, dict):
                    continue
                fname = str(entry.get("filename") or "").strip()
                if not fname:
                    continue
                ext = Path(fname).suffix.lower()
                kind = SourceKind.UNRESOLVED_ZIP if ext == ".zip" else SourceKind.DIRECT
                size_raw = entry.get("size_bytes")
                size_bytes = int(size_raw) if isinstance(size_raw, (int, float)) else None
                out.append(
                    SourceFile(
                        source_id=str(entry.get("source_id") or f"ver:{version.id}:{fname}"),
                        filename=fname,
                        kind=kind,
                        asset=asset,
                        version=version,
                        size_bytes=size_bytes,
                        download_url=entry.get("download_url"),
                        local_path=entry.get("local_path"),
                        attachment_id=entry.get("attachment_id"),
                        published_file_id=entry.get("published_file_id"),
                        review_entity_type="Version",
                        review_entity_id=version.id,
                    )
                )
        return out, extra_exclusions
