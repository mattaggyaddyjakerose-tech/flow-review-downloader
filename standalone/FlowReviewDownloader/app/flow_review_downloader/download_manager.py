"""Transfer, validation, cancellation, and retry for confirmed download plans.

Builds an immutable plan from selected preview rows. Streams to staging, verifies
size/checksum when available, and atomically moves into the review folder.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

from .archive_service import (
    ArchiveError,
    ArchiveLimits,
    copy_archive_to_staging,
    extract_selected_members,
)
from .models import (
    DownloadItem,
    DownloadPlan,
    DownloadSummary,
    ItemOutcome,
    SourceFile,
    SourceKind,
    TransferStatus,
)
from .paths import atomic_replace, available_disk_bytes, disambiguate_filename, ensure_within_destination
from .settings import AppSettings, manifests_dir, staging_dir

log = logging.getLogger(__name__)

ProgressCallback = Callable[[str, TransferStatus, int, Optional[int], str], None]


class DownloadCancelled(Exception):
    pass


def _safe_staging_stem(raw: str) -> str:
    """Return a Windows-safe filename stem for temporary staging files."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "item").strip()).strip("._")
    return (cleaned or "item")[:80]


class DownloadManager:
    def __init__(
        self,
        settings: AppSettings,
        app_data_dir: Optional[Path] = None,
    ) -> None:
        self.settings = settings
        self.app_data_dir = app_data_dir
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    def request_cancel(self) -> None:
        self._cancel.set()

    def reset_cancel(self) -> None:
        self._cancel.clear()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def build_plan(
        self,
        project,
        review_date_label: str,
        destination_dir: Path,
        selected: list[SourceFile],
    ) -> DownloadPlan:
        """Immutable plan from selected eligible rows (already filtered)."""
        reserved: list[str] = []
        # Preserve existing destination filenames so we never collide/overwrite.
        if destination_dir.exists():
            reserved.extend(p.name for p in destination_dir.iterdir() if p.is_file())

        items: list[DownloadItem] = []
        archives_needed: dict[str, SourceFile] = {}

        for src in selected:
            if src.kind == SourceKind.UNRESOLVED_ZIP:
                # Unresolved archives are not downloadable payloads
                continue
            dest_name = disambiguate_filename(
                src.filename,
                src.source_id,
                src.asset.code,
                src.version.code,
                reserved,
            )
            reserved.append(dest_name)
            items.append(DownloadItem(source=src, destination_name=dest_name, selected=True))
            if src.kind == SourceKind.ZIP_MEMBER and src.archive_source_id:
                if src.archive_source_id not in archives_needed:
                    archives_needed[src.archive_source_id] = SourceFile(
                        source_id=src.archive_source_id,
                        asset=src.asset,
                        version=src.version,
                        filename=src.archive_filename or "archive.zip",
                        kind=SourceKind.UNRESOLVED_ZIP,
                        size_bytes=None,
                        attachment_id=src.attachment_id,
                        published_file_id=src.published_file_id,
                        download_url=src.download_url,
                        local_path=src.local_path,
                    )

        return DownloadPlan(
            project=project,
            review_date_label=review_date_label,
            destination_dir=str(destination_dir),
            items=items,
            archives_needed=archives_needed,
        )

    def execute(
        self,
        plan: DownloadPlan,
        fetch_bytes: Callable[[SourceFile, Path, ProgressCallback], Path],
        progress: Optional[ProgressCallback] = None,
        inspected_archives: Optional[dict[str, Path]] = None,
    ) -> DownloadSummary:
        """Run the plan. fetch_bytes retrieves a direct file or archive to a staging path."""
        self.reset_cancel()
        dest = Path(plan.destination_dir)
        dest.mkdir(parents=True, exist_ok=True)
        stage = staging_dir(self.app_data_dir) / f"job_{plan.review_date_label}_{int(time.time())}"
        stage.mkdir(parents=True, exist_ok=True)

        outcomes: list[ItemOutcome] = []
        inspected = dict(inspected_archives or {})

        # Group ZIP members by archive
        by_archive: dict[str, list[DownloadItem]] = {}
        directs: list[DownloadItem] = []
        for item in plan.items:
            if not item.selected:
                continue
            src = item.source
            if src.kind == SourceKind.ZIP_MEMBER and src.archive_source_id:
                by_archive.setdefault(src.archive_source_id, []).append(item)
            else:
                directs.append(item)

        def emit(name: str, status: TransferStatus, done: int, total: Optional[int], msg: str) -> None:
            if progress:
                progress(name, status, done, total, msg)

        # Direct files with bounded concurrency
        concurrency = max(1, int(self.settings.transfer_concurrency))

        def do_direct(item: DownloadItem) -> ItemOutcome:
            if self.cancelled():
                return ItemOutcome(
                    source_id=item.source.source_id,
                    filename=item.destination_name,
                    final_path=None,
                    status=TransferStatus.CANCELLED,
                    message="Cancelled",
                )
            return self._download_direct(item, dest, stage, fetch_bytes, emit)

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = {pool.submit(do_direct, item): item for item in directs}
            for fut in as_completed(futures):
                outcomes.append(fut.result())

        # Archives: download once, extract selected members
        for archive_id, members in by_archive.items():
            if self.cancelled():
                for item in members:
                    outcomes.append(
                        ItemOutcome(
                            source_id=item.source.source_id,
                            filename=item.destination_name,
                            final_path=None,
                            status=TransferStatus.CANCELLED,
                            message="Cancelled",
                        )
                    )
                continue

            archive_src = plan.archives_needed.get(archive_id) or members[0].source
            try:
                archive_path = inspected.get(archive_id)
                if archive_path is None or not Path(archive_path).is_file():
                    emit(archive_src.filename, TransferStatus.DOWNLOADING, 0, archive_src.size_bytes, "Fetching archive")
                    target = stage / f"{_safe_staging_stem(archive_id)}.zip"
                    archive_path = fetch_bytes(archive_src, target, emit)
                    inspected[archive_id] = Path(archive_path)

                emit(archive_src.filename, TransferStatus.EXTRACTING, 0, None, "Extracting selected members")
                selections = [
                    (m.source.archive_member_index or 0, m.source.archive_member_name or m.source.filename)
                    for m in members
                ]
                name_map = {
                    (m.source.archive_member_index or 0): m.destination_name for m in members
                }
                limits = ArchiveLimits(
                    max_archive_bytes=self.settings.max_archive_bytes,
                    max_members=self.settings.max_archive_members,
                    max_decompressed_bytes=self.settings.max_decompressed_bytes,
                    max_compression_ratio=self.settings.max_compression_ratio,
                )
                written = extract_selected_members(
                    Path(archive_path),
                    selections,
                    dest,
                    name_map,
                    limits=limits,
                    cancel_check=self.cancelled,
                    progress=lambda n, b, t: emit(n, TransferStatus.EXTRACTING, b, t, "Extracting"),
                )
                written_by_idx = {idx: path for idx, path in written}
                for item in members:
                    idx = item.source.archive_member_index or 0
                    path = written_by_idx.get(idx)
                    if path:
                        outcomes.append(
                            ItemOutcome(
                                source_id=item.source.source_id,
                                filename=item.destination_name,
                                final_path=str(path),
                                status=TransferStatus.COMPLETE,
                                bytes_written=path.stat().st_size,
                            )
                        )
                    else:
                        outcomes.append(
                            ItemOutcome(
                                source_id=item.source.source_id,
                                filename=item.destination_name,
                                final_path=None,
                                status=TransferStatus.FAILED,
                                message="Member was not extracted",
                            )
                        )
            except DownloadCancelled:
                for item in members:
                    outcomes.append(
                        ItemOutcome(
                            source_id=item.source.source_id,
                            filename=item.destination_name,
                            final_path=None,
                            status=TransferStatus.CANCELLED,
                            message="Cancelled",
                        )
                    )
            except Exception as exc:
                log.exception("Archive processing failed for %s", archive_id)
                for item in members:
                    outcomes.append(
                        ItemOutcome(
                            source_id=item.source.source_id,
                            filename=item.destination_name,
                            final_path=None,
                            status=TransferStatus.FAILED,
                            message=str(exc),
                        )
                    )
            finally:
                # Discard archive after processing (do not leave in review folder)
                cached = inspected.get(archive_id)
                if cached and Path(cached).exists():
                    try:
                        Path(cached).resolve().relative_to(stage.resolve())
                        Path(cached).unlink()
                    except (ValueError, OSError):
                        pass

        summary = DownloadSummary(
            project=plan.project,
            review_date_label=plan.review_date_label,
            destination_dir=str(dest),
            selected_count=len(plan.items),
            outcomes=outcomes,
        )
        self._write_manifest(summary)
        # Clean staging job folder
        try:
            shutil.rmtree(stage, ignore_errors=True)
        except OSError:
            pass
        return summary

    def _download_direct(
        self,
        item: DownloadItem,
        dest: Path,
        stage: Path,
        fetch_bytes: Callable[[SourceFile, Path, ProgressCallback], Path],
        emit: ProgressCallback,
    ) -> ItemOutcome:
        src = item.source
        final = ensure_within_destination(dest / item.destination_name, dest)

        if final.exists():
            if self._matches_existing(final, src):
                emit(item.destination_name, TransferStatus.ALREADY_PRESENT, final.stat().st_size, src.size_bytes, "Already present")
                return ItemOutcome(
                    source_id=src.source_id,
                    filename=item.destination_name,
                    final_path=str(final),
                    status=TransferStatus.ALREADY_PRESENT,
                    bytes_written=final.stat().st_size,
                    message="Already present and verified",
                )
            # Cannot verify — never overwrite; should have been disambiguated
            return ItemOutcome(
                source_id=src.source_id,
                filename=item.destination_name,
                final_path=None,
                status=TransferStatus.FAILED,
                message="Destination exists and could not be verified as the same source",
            )

        free = available_disk_bytes(dest)
        if free is not None and src.size_bytes and free < src.size_bytes:
            return ItemOutcome(
                source_id=src.source_id,
                filename=item.destination_name,
                final_path=None,
                status=TransferStatus.FAILED,
                message="Insufficient disk space",
            )

        partial = stage / f"{_safe_staging_stem(src.source_id)}.partial"
        retries = 3
        delay = 1.0
        last_error: Optional[str] = None
        for attempt in range(1, retries + 1):
            if self.cancelled():
                if partial.exists():
                    partial.unlink(missing_ok=True)
                return ItemOutcome(
                    source_id=src.source_id,
                    filename=item.destination_name,
                    final_path=None,
                    status=TransferStatus.CANCELLED,
                    message="Cancelled",
                )
            try:
                emit(item.destination_name, TransferStatus.DOWNLOADING, 0, src.size_bytes, f"Downloading (attempt {attempt})")
                fetched = fetch_bytes(src, partial, emit)
                fetched_path = Path(fetched)
                size = fetched_path.stat().st_size
                if src.size_bytes is not None and size != src.size_bytes:
                    raise IOError(
                        f"Size mismatch: expected {src.size_bytes}, got {size}"
                    )
                digest = None
                if src.content_hash and src.content_hash_algo:
                    digest = _hash_file(fetched_path, src.content_hash_algo)
                    if digest.lower() != src.content_hash.lower():
                        raise IOError("Content hash mismatch")
                atomic_replace(fetched_path, final)
                emit(item.destination_name, TransferStatus.COMPLETE, size, src.size_bytes, "Complete")
                return ItemOutcome(
                    source_id=src.source_id,
                    filename=item.destination_name,
                    final_path=str(final),
                    status=TransferStatus.COMPLETE,
                    bytes_written=size,
                    content_hash=digest,
                )
            except DownloadCancelled:
                if partial.exists():
                    partial.unlink(missing_ok=True)
                return ItemOutcome(
                    source_id=src.source_id,
                    filename=item.destination_name,
                    final_path=None,
                    status=TransferStatus.CANCELLED,
                    message="Cancelled",
                )
            except Exception as exc:
                last_error = str(exc)
                log.warning("Transfer failed for %s: %s", src.source_id, exc)
                if partial.exists():
                    partial.unlink(missing_ok=True)
                # Do not retry auth failures indefinitely
                if "401" in last_error or "403" in last_error or "authoriz" in last_error.lower():
                    break
                time.sleep(delay)
                delay *= 2
        return ItemOutcome(
            source_id=src.source_id,
            filename=item.destination_name,
            final_path=None,
            status=TransferStatus.FAILED,
            message=last_error or "Transfer failed",
        )

    def _matches_existing(self, path: Path, src: SourceFile) -> bool:
        if src.content_hash and src.content_hash_algo:
            try:
                return _hash_file(path, src.content_hash_algo).lower() == src.content_hash.lower()
            except OSError:
                return False
        if src.size_bytes is not None:
            try:
                return path.stat().st_size == src.size_bytes
            except OSError:
                return False
        return False

    def _write_manifest(self, summary: DownloadSummary) -> Path:
        directory = manifests_dir(self.app_data_dir)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = directory / f"manifest_{summary.review_date_label}_{stamp}.json"
        payload = {
            "project_id": summary.project.id,
            "project_name": summary.project.name,
            "review_date": summary.review_date_label,
            "destination": summary.destination_dir,
            "selected_count": summary.selected_count,
            "created_utc": stamp,
            "outcomes": [
                {
                    "source_id": o.source_id,
                    "filename": o.filename,
                    "final_path": o.final_path,
                    "status": o.status.value,
                    "bytes_written": o.bytes_written,
                    "message": o.message,
                    "content_hash": o.content_hash,
                }
                for o in summary.outcomes
            ],
        }
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return path


def _hash_file(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def http_fetch_to_path(
    url: str,
    dest: Path,
    *,
    approved_hosts: list[str],
    cancel_check: Callable[[], bool],
    progress: Optional[ProgressCallback] = None,
    expected_size: Optional[int] = None,
    filename: str = "download",
) -> Path:
    """HTTPS download with host allowlist. Never logs the full signed URL."""
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http"):
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme}")
    host = (parsed.hostname or "").lower()
    if approved_hosts:
        allowed = False
        for pattern in approved_hosts:
            p = pattern.lower().lstrip("*.")
            if host == pattern.lower() or host.endswith("." + p) or host == p:
                allowed = True
                break
        if not allowed:
            raise PermissionError(f"Download host not approved: {host}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            total = expected_size
            if total is None:
                try:
                    total = int(resp.headers.get("Content-Length") or 0) or None
                except ValueError:
                    total = None
            written = 0
            with dest.open("wb") as out:
                while True:
                    if cancel_check():
                        raise DownloadCancelled()
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    written += len(chunk)
                    if progress:
                        progress(filename, TransferStatus.DOWNLOADING, written, total, "Downloading")
        return dest
    except urllib.error.HTTPError as exc:
        raise IOError(f"HTTP {exc.code} fetching attachment") from exc
