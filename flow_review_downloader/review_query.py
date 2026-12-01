"""Queue selection and exact version resolution for the review date."""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from .filters import FilterConfig, filter_source_files
from .flow_client import FlowClient, FlowError
from .mock_flow_client import MockFlowClient, build_mock_source_files
from .models import ExclusionRecord, PreviewResult, ProjectInfo, ReviewerInfo, SourceFile, SourceKind
from .paths import format_review_date, resolve_review_destination
from .settings import AppSettings

log = logging.getLogger(__name__)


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


class ReviewQueryService:
    def __init__(self, client: FlowClient, settings: AppSettings) -> None:
        self.client = client
        self.settings = settings

    def run(
        self,
        project: ProjectInfo,
        reviewer: ReviewerInfo,
        review_day: date,
        output_root: Path,
        cancel_check=None,
    ) -> PreviewResult:
        label = format_review_date(review_day)
        dest = resolve_review_destination(output_root, review_day)
        _start, _end, start_iso, end_iso = local_day_bounds(
            review_day, self.settings.timezone
        )

        if cancel_check and cancel_check():
            raise FlowError("Scan cancelled")

        include_overdue = bool(self.settings.include_overdue)
        raw = self.client.find_review_sources(
            project.id,
            reviewer.id,
            start_iso,
            end_iso,
            include_overdue,
        )

        if cancel_check and cancel_check():
            raise FlowError("Scan cancelled")

        if isinstance(self.client, MockFlowClient):
            candidates = build_mock_source_files(self.client, raw)
        else:
            candidates = self._sources_from_live_rows(raw)

        # Deduplicate identical source IDs while retaining first provenance
        seen: set[str] = set()
        deduped: list[SourceFile] = []
        for src in candidates:
            if src.source_id in seen:
                continue
            seen.add(src.source_id)
            deduped.append(src)

        filter_cfg = FilterConfig(
            category_aliases=dict(self.settings.category_aliases),
            treat_props_as_items=self.settings.treat_props_as_items,
        )
        kept, exclusions = filter_source_files(deduped, filter_cfg)

        files: list[SourceFile] = []
        unresolved: list[SourceFile] = []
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
                else:
                    unresolved.append(src)
            else:
                files.append(src)

        diagnostics = [
            f"Queue rows returned: {len(raw)}",
            f"Candidate files before filter: {len(deduped)}",
            f"Eligible files: {len(files)}",
            f"Unresolved archives: {len(unresolved)}",
            f"Exclusions: {len(exclusions)}",
            f"Day window UTC: [{start_iso}, {end_iso})",
            f"Include overdue: {include_overdue}",
        ]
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

    def _sources_from_live_rows(self, rows: list[dict]) -> list[SourceFile]:
        """Map live Version/Task rows to SourceFile candidates.

        Attachment resolution is site-specific. This implementation looks for
        linked PublishedFile / Attachment relations when present on the row and
        otherwise records a diagnostic exclusion — it never invents downloads.
        """
        from .models import AssetRef, VersionRef

        out: list[SourceFile] = []
        for row in rows:
            entity = row.get("entity") or {}
            asset = AssetRef(
                id=int(entity.get("id") or row.get("id") or 0),
                code=str(entity.get("name") or entity.get("id") or "unknown"),
                name=str(entity.get("name") or "unknown"),
                category=str(
                    (entity.get("sg_asset_type") if isinstance(entity, dict) else None)
                    or row.get("sg_asset_type")
                    or ""
                ),
            )
            version = VersionRef(
                id=int(row.get("id") or 0),
                code=str(row.get("code") or f"id{row.get('id')}"),
                name=str(row.get("name") or ""),
                task_name=None,
                status=row.get("sg_status_list"),
            )
            # Live sites must configure attachment linkage; without it we stop rather
            # than downloading broadly from the asset.
            attachments = row.get("attachments") or row.get("sg_uploaded_movie") or []
            if not attachments:
                log.info(
                    "Version %s has no attachment payload in query fields; "
                    "studio mapping required for PublishedFile linkage",
                    row.get("id"),
                )
                continue
            # Minimal passthrough if attachments already shaped like SourceFile dicts
            for att in attachments:
                if isinstance(att, SourceFile):
                    out.append(att)
        return out
