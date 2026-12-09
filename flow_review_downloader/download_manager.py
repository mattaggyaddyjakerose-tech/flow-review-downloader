"""Download planning, staged transfers, ZIP extraction, and manifest logging.

Purpose:
    Builds immutable `DownloadPlan` objects from the user's selected Preview
    rows, computes deterministic planned destination filenames and default
    `Retrieve` selection states (auto-unchecking files already on disk),
    executes direct file transfers with bounded concurrency and retry,
    downloads each needed ZIP archive once into staging, extracts only the
    selected `.mb` / `.spp` members into `Fetch_<DDMonYYYY>` (cleanly
    overwriting existing files when manually re-checked), discards staging
    archives afterward, emits per-file progress updates to the UI, and records
    an audit JSON manifest under AppData. Also provides `http_fetch_to_path()`
    with host allowlisting, optional ShotGrid auth-cookie opener support, and
    HTML login-page rejection.

Connections:
    - Instantiated and run in a background thread by `ui.AppController._download()`.
    - Progress callbacks drive `ui.EmbeddedDownloadsPanel` (one progress bar per file).
    - `http_fetch_to_path()` is called by `flow_client.LiveFlowClient.download_attachment_to()`.
    - Uses `archive_service.py`, `paths.py`, `models.py`, and `settings.py`.
    - Verified by `tests/test_review_and_download.py` and `tests/test_live_flow_scan.py`.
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
from typing import Callable, Optional, Sequence
from urllib.parse import urlparse

from .archive_service import (
    ArchiveError,
    ArchiveLimits,
    ExtractionCancelled,
    archive_download_block_reason,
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
from .paths import (
    atomic_replace,
    available_disk_bytes,
    disambiguate_filename,
    ensure_within_destination,
)
from .settings import AppSettings, manifests_dir, staging_dir

log = logging.getLogger(__name__)

# Compressed size already known for a ZIP member's parent archive, or None.
def _known_archive_bytes(src: SourceFile) -> Optional[int]:
    size = src.archive_size_bytes
    if isinstance(size, int) and size > 0:
        return size
    if src.local_path:
        try:
            path = Path(src.local_path)
            if path.is_file():
                return path.stat().st_size
        except OSError:
            return None
    return None


# Callback signature: (item_or_archive_name, TransferStatus, bytes_done, total_bytes, status_msg).
ProgressCallback = Callable[[str, TransferStatus, int, Optional[int], str], None]


# Raised internally when the user clicks Cancel during an active download or extraction.
class DownloadCancelled(Exception):
    pass


# Sanitize arbitrary source IDs into short Windows-safe stems for staging filenames.
def _safe_staging_stem(raw: str) -> str:
    """Return a Windows-safe filename stem for temporary staging files."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "item").strip()).strip("._")
    return (cleaned or "item")[:80]


# Compute deterministic flat destination filenames for a batch of SourceFiles (independent of table sort order).
# References: default_retrieve_selection(), DownloadManager.build_plan(), ui.AppController.
def plan_destination_names(files: Sequence[SourceFile]) -> dict[str, str]:
    """Map each eligible SourceFile.source_id to its collision-safe destination basename.

    Sorts by `source_id` before disambiguating so the filename mapping stays
    identical regardless of Preview table sort order or which subset is checked.
    """
    ordered = sorted(
        (f for f in files if f.kind != SourceKind.UNRESOLVED_ZIP),
        key=lambda f: f.source_id,
    )
    reserved: list[str] = []
    mapping: dict[str, str] = {}
    for src in ordered:
        dest_name = disambiguate_filename(
            src.filename,
            src.source_id,
            src.asset.code,
            src.version.code,
            reserved,
        )
        reserved.append(dest_name)
        mapping[src.source_id] = dest_name
    return mapping


# Determine default Retrieve checkbox state for each SourceFile: unchecked if exact planned file already exists on disk.
# References: plan_destination_names(), ui.AppController._apply_preview_result().
def default_retrieve_selection(
    files: Sequence[SourceFile],
    destination_dir: Path | str,
    planned_names: Optional[dict[str, str]] = None,
) -> dict[str, bool]:
    """Return {source_id: should_retrieve} defaulting already-existing files to False."""
    dest = Path(destination_dir)
    names = planned_names if planned_names is not None else plan_destination_names(files)
    selection: dict[str, bool] = {}
    for src in files:
        if src.kind == SourceKind.UNRESOLVED_ZIP:
            continue
        dest_name = names.get(src.source_id)
        if not dest_name:
            selection[src.source_id] = True
            continue
        selection[src.source_id] = not (dest / dest_name).is_file()
    return selection


# Coordinates plan creation, cancellation, concurrent direct downloads, archive extraction, and manifests.
# References: ui.AppController._download(), ui.EmbeddedDownloadsPanel.
class DownloadManager:
    # Store settings, optional AppData override, and thread-safe cancellation event.
    def __init__(
        self,
        settings: AppSettings,
        app_data_dir: Optional[Path] = None,
    ) -> None:
        self.settings = settings
        self.app_data_dir = app_data_dir
        self._cancel = threading.Event()
        # Set while the transfer should run. Cleared by Pause; Stop sets cancel and this.
        self._resume = threading.Event()
        self._resume.set()
        self._lock = threading.Lock()

    # Signal all active workers and extractions to stop gracefully.
    def request_cancel(self) -> None:
        self._cancel.set()
        self._resume.set()

    # Hold workers between chunks until resume() or request_cancel().
    def pause(self) -> None:
        self._resume.clear()

    # Let a paused transfer continue.
    def resume(self) -> None:
        self._resume.set()

    # True while Pause is holding the transfer.
    def paused(self) -> bool:
        return not self._resume.is_set()

    # Block the caller while paused. Stop unblocks immediately.
    def wait_if_paused(self) -> None:
        while not self._resume.is_set():
            if self._cancel.is_set():
                return
            self._resume.wait(0.05)

    # Clear the cancellation flag at the start of a new download run.
    def reset_cancel(self) -> None:
        self._cancel.clear()
        self._resume.set()

    # True once Stop was pressed. Does not wait, so the UI thread can call it.
    def cancel_requested(self) -> bool:
        return self._cancel.is_set()

    # Return True if the user has requested cancellation. Waits while paused.
    def cancelled(self) -> bool:
        self.wait_if_paused()
        return self._cancel.is_set()

    # Build a collision-safe DownloadPlan from selected SourceFiles and list each parent ZIP needed once.
    # When overwrite_existing=True, pre-existing files on disk keep their exact planned name and are overwritten cleanly.
    # References: paths.disambiguate_filename(), plan_destination_names(), ui.AppController._download().
    def build_plan(
        self,
        project,
        review_date_label: str,
        destination_dir: Path,
        selected: list[SourceFile],
        *,
        overwrite_existing: bool = True,
        planned_names: Optional[dict[str, str]] = None,
    ) -> DownloadPlan:
        """Immutable plan from selected eligible rows (already filtered)."""
        reserved: list[str] = []
        # In non-overwrite mode, seed reserved with existing files to avoid collisions.
        if not overwrite_existing and planned_names is None and destination_dir.exists():
            reserved.extend(p.name for p in destination_dir.iterdir() if p.is_file())

        items: list[DownloadItem] = []
        archives_needed: dict[str, SourceFile] = {}

        for src in selected:
            if src.kind == SourceKind.UNRESOLVED_ZIP:
                # Unresolved archives cannot be downloaded until inspected into member rows.
                continue
            preset = planned_names.get(src.source_id) if planned_names else None
            if preset and preset.casefold() not in {r.casefold() for r in reserved}:
                dest_name = preset
            else:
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
                archive_size = _known_archive_bytes(src)
                existing = archives_needed.get(src.archive_source_id)
                if existing is None:
                    archives_needed[src.archive_source_id] = SourceFile(
                        source_id=src.archive_source_id,
                        asset=src.asset,
                        version=src.version,
                        filename=src.archive_filename or "archive.zip",
                        kind=SourceKind.UNRESOLVED_ZIP,
                        size_bytes=archive_size,
                        attachment_id=src.attachment_id,
                        published_file_id=src.published_file_id,
                        download_url=src.download_url,
                        local_path=src.local_path,
                    )
                elif archive_size and not existing.size_bytes:
                    from .models import with_source_updates

                    archives_needed[src.archive_source_id] = with_source_updates(
                        existing, size_bytes=archive_size
                    )

        return DownloadPlan(
            project=project,
            review_date_label=review_date_label,
            destination_dir=str(destination_dir),
            items=items,
            archives_needed=archives_needed,
            overwrite_existing=overwrite_existing,
        )

    # Execute a DownloadPlan: fetch direct files in parallel, fetch+extract each ZIP once, write manifest.
    # References: archive_service.extract_selected_members(), _download_direct(), _write_manifest().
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

        # Separate direct files from ZIP members grouped by parent archive_source_id.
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

        def emit(
            name: str, status: TransferStatus, done: int, total: Optional[int], msg: str
        ) -> None:
            if progress:
                progress(name, status, done, total, msg)

        # Phase 1: Download direct standalone files with bounded worker concurrency.
        concurrency = max(1, int(self.settings.transfer_concurrency))
        overwrite = bool(plan.overwrite_existing)

        def do_direct(item: DownloadItem) -> ItemOutcome:
            if self.cancelled():
                return ItemOutcome(
                    source_id=item.source.source_id,
                    filename=item.destination_name,
                    final_path=None,
                    status=TransferStatus.CANCELLED,
                    message="Stopped",
                )
            return self._download_direct(
                item, dest, stage, fetch_bytes, emit, overwrite=overwrite
            )

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = {pool.submit(do_direct, item): item for item in directs}
            for fut in as_completed(futures):
                outcomes.append(fut.result())

        # Phase 2: Download each needed ZIP once into staging, extract selected members, then delete staging ZIP.
        for archive_id, members in by_archive.items():
            if self.cancelled():
                for item in members:
                    emit(item.destination_name, TransferStatus.CANCELLED, 0, None, "Stopped")
                    outcomes.append(
                        ItemOutcome(
                            source_id=item.source.source_id,
                            filename=item.destination_name,
                            final_path=None,
                            status=TransferStatus.CANCELLED,
                            message="Stopped",
                        )
                    )
                continue

            archive_src = plan.archives_needed.get(archive_id) or members[0].source
            # A custom cap is decided from the known size before any bytes are fetched.
            block = archive_download_block_reason(
                archive_src.size_bytes,
                self.settings.max_archive_bytes,
                archive_src.filename,
            )
            if block:
                emit(archive_src.filename, TransferStatus.FAILED, 0, archive_src.size_bytes, block)
                for item in members:
                    emit(item.destination_name, TransferStatus.FAILED, 0, None, block)
                    outcomes.append(
                        ItemOutcome(
                            source_id=item.source.source_id,
                            filename=item.destination_name,
                            final_path=None,
                            status=TransferStatus.FAILED,
                            message=block,
                        )
                    )
                continue
            try:
                archive_path = inspected.get(archive_id)
                if archive_path is None or not Path(archive_path).is_file():
                    emit(
                        archive_src.filename,
                        TransferStatus.DOWNLOADING,
                        0,
                        archive_src.size_bytes,
                        "Fetching archive",
                    )
                    target = stage / f"{_safe_staging_stem(archive_id)}.zip"
                    archive_path = fetch_bytes(archive_src, target, emit)
                    inspected[archive_id] = Path(archive_path)

                emit(
                    archive_src.filename,
                    TransferStatus.EXTRACTING,
                    0,
                    None,
                    "Extracting selected members",
                )
                selections = [
                    (
                        m.source.archive_member_index or 0,
                        m.source.archive_member_name or m.source.filename,
                    )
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
                    overwrite=overwrite,
                    allowed=self.settings.allowed_extensions,
                )
                self._record_member_outcomes(members, written, emit, outcomes, stopped=False)
                arch_sz = (
                    Path(archive_path).stat().st_size
                    if Path(archive_path).is_file()
                    else (archive_src.size_bytes or 1)
                )
                emit(archive_src.filename, TransferStatus.COMPLETE, arch_sz, arch_sz, "Extracted")
            except ExtractionCancelled as exc:
                emit(archive_src.filename, TransferStatus.CANCELLED, 0, None, "Stopped")
                self._record_member_outcomes(members, exc.written, emit, outcomes, stopped=True)
            except DownloadCancelled:
                emit(archive_src.filename, TransferStatus.CANCELLED, 0, None, "Stopped")
                for item in members:
                    emit(item.destination_name, TransferStatus.CANCELLED, 0, None, "Stopped")
                    outcomes.append(
                        ItemOutcome(
                            source_id=item.source.source_id,
                            filename=item.destination_name,
                            final_path=None,
                            status=TransferStatus.CANCELLED,
                            message="Stopped",
                        )
                    )
            except Exception as exc:
                log.exception("Archive processing failed for %s", archive_id)
                emit(archive_src.filename, TransferStatus.FAILED, 0, None, str(exc))
                for item in members:
                    emit(item.destination_name, TransferStatus.FAILED, 0, None, str(exc))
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
                # Discard temporary staging archive so raw ZIPs never remain in the review folder.
                cached = inspected.get(archive_id)
                if cached and Path(cached).exists():
                    try:
                        Path(cached).resolve().relative_to(stage.resolve())
                        Path(cached).unlink()
                    except (ValueError, OSError):
                        pass

        # Persist a timestamped JSON manifest of all outcomes and remove the temporary staging directory.
        summary = DownloadSummary(
            project=plan.project,
            review_date_label=plan.review_date_label,
            destination_dir=str(dest),
            selected_count=len(plan.items),
            outcomes=outcomes,
        )
        self._write_manifest(summary)
        try:
            shutil.rmtree(stage, ignore_errors=True)
        except OSError:
            pass
        return summary

    # Keep members that finished. A stop marks the rest cancelled and does not call them failures.
    def _record_member_outcomes(
        self,
        members: list[DownloadItem],
        written: list[tuple[int, Path]],
        emit: ProgressCallback,
        outcomes: list[ItemOutcome],
        *,
        stopped: bool,
    ) -> None:
        written_by_idx = {idx: path for idx, path in written}
        for item in members:
            idx = item.source.archive_member_index or 0
            path = written_by_idx.get(idx)
            if path and path.is_file():
                sz = path.stat().st_size
                emit(item.destination_name, TransferStatus.COMPLETE, sz, sz, "Complete")
                outcomes.append(
                    ItemOutcome(
                        source_id=item.source.source_id,
                        filename=item.destination_name,
                        final_path=str(path),
                        status=TransferStatus.COMPLETE,
                        bytes_written=sz,
                    )
                )
                continue
            if stopped:
                emit(item.destination_name, TransferStatus.CANCELLED, 0, None, "Stopped")
                outcomes.append(
                    ItemOutcome(
                        source_id=item.source.source_id,
                        filename=item.destination_name,
                        final_path=None,
                        status=TransferStatus.CANCELLED,
                        message="Stopped",
                    )
                )
                continue
            emit(item.destination_name, TransferStatus.FAILED, 0, None, "Member was not extracted")
            outcomes.append(
                ItemOutcome(
                    source_id=item.source.source_id,
                    filename=item.destination_name,
                    final_path=None,
                    status=TransferStatus.FAILED,
                    message="Member was not extracted",
                )
            )

    # Download one direct file to staging with up to 3 retries, verify size/hash, and atomically move/replace.
    def _download_direct(
        self,
        item: DownloadItem,
        dest: Path,
        stage: Path,
        fetch_bytes: Callable[[SourceFile, Path, ProgressCallback], Path],
        emit: ProgressCallback,
        *,
        overwrite: bool = True,
    ) -> ItemOutcome:
        src = item.source
        final = ensure_within_destination(dest / item.destination_name, dest)

        # In non-overwrite mode, skip download if destination already holds a verified identical copy.
        # In overwrite mode (the default when user explicitly checks Retrieve), always re-download and replace cleanly.
        if not overwrite and final.exists():
            if self._matches_existing(final, src):
                emit(
                    item.destination_name,
                    TransferStatus.ALREADY_PRESENT,
                    final.stat().st_size,
                    src.size_bytes,
                    "Already present",
                )
                return ItemOutcome(
                    source_id=src.source_id,
                    filename=item.destination_name,
                    final_path=str(final),
                    status=TransferStatus.ALREADY_PRESENT,
                    bytes_written=final.stat().st_size,
                    message="Already present and verified",
                )
            emit(
                item.destination_name,
                TransferStatus.FAILED,
                0,
                src.size_bytes,
                "Destination exists and could not be verified as the same source",
            )
            return ItemOutcome(
                source_id=src.source_id,
                filename=item.destination_name,
                final_path=None,
                status=TransferStatus.FAILED,
                message="Destination exists and could not be verified as the same source",
            )

        free = available_disk_bytes(dest)
        if free is not None and src.size_bytes and free < src.size_bytes:
            emit(item.destination_name, TransferStatus.FAILED, 0, src.size_bytes, "Insufficient disk space")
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
                emit(item.destination_name, TransferStatus.CANCELLED, 0, src.size_bytes, "Stopped")
                return ItemOutcome(
                    source_id=src.source_id,
                    filename=item.destination_name,
                    final_path=None,
                    status=TransferStatus.CANCELLED,
                    message="Stopped",
                )
            try:
                emit(
                    item.destination_name,
                    TransferStatus.DOWNLOADING,
                    0,
                    src.size_bytes,
                    f"Downloading (attempt {attempt})",
                )
                fetched = fetch_bytes(src, partial, emit)
                fetched_path = Path(fetched)
                size = fetched_path.stat().st_size
                if src.size_bytes is not None and size != src.size_bytes:
                    raise IOError(f"Size mismatch: expected {src.size_bytes}, got {size}")
                digest = None
                if src.content_hash and src.content_hash_algo:
                    digest = _hash_file(fetched_path, src.content_hash_algo)
                    if digest.lower() != src.content_hash.lower():
                        raise IOError("Content hash mismatch")
                atomic_replace(fetched_path, final, overwrite=overwrite)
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
                emit(item.destination_name, TransferStatus.CANCELLED, 0, src.size_bytes, "Stopped")
                return ItemOutcome(
                    source_id=src.source_id,
                    filename=item.destination_name,
                    final_path=None,
                    status=TransferStatus.CANCELLED,
                    message="Stopped",
                )
            except Exception as exc:
                last_error = str(exc)
                log.warning("Transfer failed for %s: %s", src.source_id, exc)
                if partial.exists():
                    partial.unlink(missing_ok=True)
                # Stop immediately on non-transient auth, HTML-redirect, or unreachable-local-path errors.
                low_err = last_error.lower()
                if (
                    "401" in last_error
                    or "403" in last_error
                    or "authoriz" in low_err
                    or "not accessible" in low_err
                    or "html page" in low_err
                ):
                    break
                time.sleep(delay)
                delay *= 2
        err_msg = last_error or "Transfer failed"
        emit(item.destination_name, TransferStatus.FAILED, 0, src.size_bytes, err_msg)
        return ItemOutcome(
            source_id=src.source_id,
            filename=item.destination_name,
            final_path=None,
            status=TransferStatus.FAILED,
            message=err_msg,
        )

    # Check whether an already-existing destination file matches the source's hash or exact byte size.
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

    # Write a human-readable JSON audit manifest of every transfer outcome under AppData/manifests.
    # References: settings.manifests_dir().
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


# Stream a file in 1 MiB chunks to compute its hex digest without loading large payloads into RAM.
def _hash_file(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# Stream an HTTP(S) file to `dest` with host allowlist, optional ShotGrid cookie opener, and HTML guard.
# References: flow_client.LiveFlowClient.download_attachment_to(), flow_client._build_http_opener().
def http_fetch_to_path(
    url: str,
    dest: Path,
    *,
    approved_hosts: list[str],
    cancel_check: Callable[[], bool],
    progress: Optional[ProgressCallback] = None,
    expected_size: Optional[int] = None,
    filename: str = "download",
    opener: Optional[urllib.request.OpenerDirector] = None,
) -> Path:
    """HTTPS download with host allowlist. Never logs the full signed URL."""

    # Verify both the initial URL and any redirect target stay on approved Flow/S3 hosts.
    def _check_host(target_url: str) -> None:
        parsed = urlparse(target_url)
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

    _check_host(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, method="GET")
    try:
        ctx = (
            opener.open(req, timeout=120)
            if opener is not None
            else urllib.request.urlopen(req, timeout=120)
        )
        with ctx as resp:
            final_url = resp.geturl()
            if final_url and final_url != url:
                _check_host(final_url)
            # Guard against saving a Flow sign-in/error HTML page in place of a binary asset.
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if ctype.startswith("text/html") and not filename.lower().endswith((".html", ".htm")):
                raise IOError(
                    "Server returned an HTML page instead of the file (authentication or link error)"
                )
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
    except DownloadCancelled:
        # A stopped stream must not leave a short file that looks finished.
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except urllib.error.HTTPError as exc:
        raise IOError(f"HTTP {exc.code} fetching attachment") from exc
