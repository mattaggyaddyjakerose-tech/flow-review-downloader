"""Safe ZIP inspection (local and HTTP Range) and selective extraction.

Purpose:
    Enumerates ZIP archive contents safely without ever calling `extractall()`,
    enforces zip-bomb and zip-slip safety caps (member count, decompressed size,
    compression ratio, no symlinks, no encrypted archives, no nested ZIPs),
    reads remote S3/Flow ZIP Central Directories via HTTP Range GET requests
    (`HttpRangeReader`) without downloading file payloads, probes remote file
    sizes via 1-byte Range GET (`probe_remote_file_size`), and streams only
    user-selected members whose extensions are in the reviewer's allowlist
    atomically into the review folder.

Connections:
    - Used by `flow_client.py` (`inspect_zip_metadata`, `probe_file_size`) and
      `review_query.py` (`eligible_payload_members`) during read-only Preview scans.
    - Used by `download_manager.py` (`extract_selected_members`) and `ui.py`
      (manual "Inspect ZIP") during download/extraction.
    - Delegates filename/path checks to `filters.py` and disk checks to `paths.py`.
    - Verified by `tests/test_archive.py` and `tests/test_live_flow_scan.py`.
"""

from __future__ import annotations

import io
import logging
import re
import shutil
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Optional
from urllib.parse import urlparse

from .filters import is_allowed_payload_filename, zip_member_safe_name
from .paths import available_disk_bytes
from .settings import effective_max_archive_bytes

log = logging.getLogger(__name__)


# Immutable metadata record describing one member inside a ZIP archive.
# References: list_zip_members(), eligible_payload_members(), review_query.py.
@dataclass(frozen=True)
class ZipMemberInfo:
    index: int
    name: str
    basename: str
    compress_size: int
    file_size: int
    is_dir: bool
    is_symlink: bool


# Safety caps against oversized archives and decompression bombs (populated from settings.AppSettings).
@dataclass
class ArchiveLimits:
    # 0 means the compressed archive may be any size, including multi-GB ZIP64.
    max_archive_bytes: int = 0
    max_members: int = 5000
    # 0 means uncompressed members may be any size. 2 GiB and the old 8 GiB default are not limits.
    max_decompressed_bytes: int = 0
    max_compression_ratio: float = 100.0


# User-facing error raised when a ZIP fails integrity, policy, or safety checks.
class ArchiveError(Exception):
    """User-facing archive problem."""


# Signals that a remote server does not honor HTTP Range requests (triggers manual Inspect ZIP fallback).
class RemoteRangeUnsupportedError(ArchiveError):
    """Raised when a remote server does not support HTTP Range reads."""


# Regex parsing HTTP Content-Range headers such as "bytes 100-199/1000".
_CONTENT_RANGE_RE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.IGNORECASE)


# Enforce HTTP/HTTPS scheme and host allowlist before sending requests or following redirects.
# References: HttpRangeReader, probe_remote_file_size(), flow_client._approved_hosts().
def _check_approved_url(url: str, approved_hosts: list[str]) -> None:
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


# Seekable RawIOBase adapter allowing Python's zipfile to read remote ZIP headers over HTTP Range.
# References: inspect_remote_zip_members(), flow_client.LiveFlowClient.inspect_zip_metadata().
class HttpRangeReader(io.RawIOBase):
    """Seekable read-only stream over an HTTP(S) URL using Range requests.

    Designed for reading a ZIP archive's Central Directory without downloading
    compressed file payloads. Uses GET + Range (never HEAD) so S3 pre-signed
    GET URLs succeed on the first round-trip.
    """

    # Validate the target URL, initialize chunk cache, and fetch the trailing 64 KiB EOCD block.
    def __init__(
        self,
        url: str,
        *,
        approved_hosts: list[str],
        initial_tail_bytes: int = 65536,
        max_metadata_bytes: int = 4 * 1024 * 1024,
        timeout: int = 20,
        opener: Optional[urllib.request.OpenerDirector] = None,
    ) -> None:
        super().__init__()
        _check_approved_url(url, approved_hosts)
        self._url = url
        self._approved_hosts = list(approved_hosts)
        self._max_metadata_bytes = max(65536, int(max_metadata_bytes))
        self._timeout = timeout
        self._opener = opener
        self._bytes_fetched = 0
        self._pos = 0
        self._chunks: list[tuple[int, bytes]] = []
        self.total_size: int = 0
        self._bootstrap_tail(initial_tail_bytes)

    # Open an HTTP request using the optional ShotGrid cookie opener or default urllib.
    def _open(self, req: urllib.request.Request):
        if self._opener is not None:
            return self._opener.open(req, timeout=self._timeout)
        return urllib.request.urlopen(req, timeout=self._timeout)

    # Fetch the tail of the remote ZIP (`Range: bytes=-65536`) to discover total size and EOCD record.
    def _bootstrap_tail(self, tail_bytes: int) -> None:
        req = urllib.request.Request(
            self._url,
            method="GET",
            headers={"Range": f"bytes=-{tail_bytes}"},
        )
        try:
            with self._open(req) as resp:
                status = getattr(resp, "status", 200)
                final_url = resp.geturl()
                if final_url and final_url != self._url:
                    _check_approved_url(final_url, self._approved_hosts)
                if status == 206:
                    cr = resp.headers.get("Content-Range") or ""
                    m = _CONTENT_RANGE_RE.match(cr.strip())
                    if not m or m.group(3) == "*":
                        raise RemoteRangeUnsupportedError(
                            f"Missing or invalid Content-Range header: {cr!r}"
                        )
                    start = int(m.group(1))
                    total = int(m.group(3))
                    data = resp.read(self._max_metadata_bytes + 1)
                    if len(data) > self._max_metadata_bytes:
                        raise RemoteRangeUnsupportedError("Initial range response exceeded metadata cap")
                    self._bytes_fetched += len(data)
                    self.total_size = total
                    self._chunks.append((start, data))
                    return
                if status == 200:
                    cl_raw = resp.headers.get("Content-Length")
                    cl = int(cl_raw) if (cl_raw and cl_raw.isdigit()) else None
                    # Only accept an un-ranged 200 response if the whole ZIP is tiny (<= 512 KiB).
                    if cl is not None and cl <= 512 * 1024:
                        data = resp.read(512 * 1024 + 1)
                        if len(data) <= 512 * 1024:
                            self._bytes_fetched += len(data)
                            self.total_size = len(data)
                            self._chunks.append((0, data))
                            return
                    raise RemoteRangeUnsupportedError(
                        "Server returned 200 OK instead of 206 Partial Content for Range request"
                    )
                raise RemoteRangeUnsupportedError(f"Unexpected HTTP status {status}")
        except urllib.error.HTTPError as exc:
            if exc.code == 416:
                raise RemoteRangeUnsupportedError("HTTP 416 Range Not Satisfiable") from exc
            raise ArchiveError(f"HTTP {exc.code} reading ZIP directory") from exc

    # Fetch an inclusive byte span `[start, end_inclusive]` within the metadata byte budget.
    def _fetch_range(self, start: int, end_inclusive: int) -> bytes:
        length = end_inclusive - start + 1
        if length <= 0:
            return b""
        if self._bytes_fetched + length > self._max_metadata_bytes:
            raise RemoteRangeUnsupportedError(
                "ZIP metadata read exceeded safety cap; use manual Inspect ZIP"
            )
        req = urllib.request.Request(
            self._url,
            method="GET",
            headers={"Range": f"bytes={start}-{end_inclusive}"},
        )
        try:
            with self._open(req) as resp:
                status = getattr(resp, "status", 200)
                if status != 206:
                    raise RemoteRangeUnsupportedError(
                        f"Server returned HTTP {status} for Range request"
                    )
                data = resp.read(length + 1)
                self._bytes_fetched += len(data)
                self._chunks.append((start, data))
                return data
        except urllib.error.HTTPError as exc:
            raise ArchiveError(f"HTTP {exc.code} reading ZIP directory") from exc

    # Return cached bytes if `[start, start+length)` is already covered by a previously fetched chunk.
    def _get_cached(self, start: int, length: int) -> Optional[bytes]:
        end = start + length
        for c_start, c_data in self._chunks:
            c_end = c_start + len(c_data)
            if c_start <= start and end <= c_end:
                offset = start - c_start
                return c_data[offset : offset + length]
        return None

    # Standard io.RawIOBase capability flags and cursor accessors required by zipfile.ZipFile.
    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    # Move the virtual file cursor (supports SEEK_SET, SEEK_CUR, and SEEK_END for ZIP EOCD scanning).
    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            new_pos = offset
        elif whence == io.SEEK_CUR:
            new_pos = self._pos + offset
        elif whence == io.SEEK_END:
            new_pos = self.total_size + offset
        else:
            raise ValueError(f"Unsupported whence: {whence}")
        if new_pos < 0:
            raise OSError("Negative seek position")
        self._pos = min(new_pos, self.total_size)
        return self._pos

    # Read up to `size` bytes from cache or fetch at least 64 KiB via HTTP Range to minimize round-trips.
    def read(self, size: int = -1) -> bytes:
        if self._pos >= self.total_size:
            return b""
        if size is None or size < 0:
            size = self.total_size - self._pos
        size = min(size, self.total_size - self._pos)
        if size <= 0:
            return b""
        cached = self._get_cached(self._pos, size)
        if cached is not None:
            self._pos += len(cached)
            return cached
        # Fetch at least 64 KiB (clamped to remaining metadata budget & file size) to minimize round-trips.
        fetch_len = max(size, min(65536, self.total_size - self._pos))
        end_incl = min(self.total_size - 1, self._pos + fetch_len - 1)
        chunk = self._fetch_range(self._pos, end_incl)
        out = chunk[:size]
        self._pos += len(out)
        return out

    # Populate a writable buffer for RawIOBase compatibility.
    def readinto(self, b) -> int:
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n


# Convenience entry point: inspect a remote ZIP's Central Directory over HTTP Range and return (members, total_bytes).
# References: flow_client.LiveFlowClient.inspect_zip_metadata().
def inspect_remote_zip_members(
    url: str,
    *,
    approved_hosts: list[str],
    limits: Optional[ArchiveLimits] = None,
    max_metadata_bytes: int = 4 * 1024 * 1024,
    opener: Optional[urllib.request.OpenerDirector] = None,
) -> tuple[list[ZipMemberInfo], int]:
    """Read ZIP central directory over HTTP Range without downloading payloads."""
    reader = HttpRangeReader(
        url,
        approved_hosts=approved_hosts,
        max_metadata_bytes=max_metadata_bytes,
        opener=opener,
    )
    try:
        members = list_zip_members(reader, limits=limits)
        return members, reader.total_size
    finally:
        reader.close()


# Regex extracting the total byte count after '/' in an HTTP Content-Range header.
_CONTENT_RANGE_TOTAL_RE = re.compile(r"bytes\s+(?:\d+-\d+|\*)/(\d+)", re.IGNORECASE)


# Probe a remote file's byte size with a 1-byte Range GET (S3 pre-signed GET compatible; rejects HTML pages).
# References: flow_client.LiveFlowClient.probe_file_size(), review_query.ReviewQueryService._fill_missing_sizes().
def probe_remote_file_size(
    url: str,
    *,
    approved_hosts: list[str],
    timeout: int = 12,
    opener: Optional[urllib.request.OpenerDirector] = None,
) -> Optional[int]:
    """Return total byte size of a remote file using a 1-byte HTTP Range GET.

    Uses GET + Range: bytes=0-0 (not HEAD) so S3 pre-signed GET URLs succeed.
    Never downloads file payloads.
    """
    _check_approved_url(url, approved_hosts)
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"Range": "bytes=0-0"},
    )
    try:
        ctx = (
            opener.open(req, timeout=timeout)
            if opener is not None
            else urllib.request.urlopen(req, timeout=timeout)
        )
        with ctx as resp:
            final_url = resp.geturl()
            if final_url and final_url != url:
                _check_approved_url(final_url, approved_hosts)
            if str(resp.headers.get("Content-Type") or "").lower().startswith("text/html"):
                return None
            status = getattr(resp, "status", 200)
            if status == 206:
                cr = resp.headers.get("Content-Range") or ""
                m = _CONTENT_RANGE_TOTAL_RE.match(cr.strip())
                if m:
                    return int(m.group(1))
            cl_raw = resp.headers.get("Content-Length")
            if cl_raw and cl_raw.strip().isdigit():
                val = int(cl_raw.strip())
                if status == 200 or val > 1:
                    return val
            return None
    except urllib.error.HTTPError as exc:
        if exc.code == 416:
            cr = (exc.headers.get("Content-Range") if exc.headers else None) or ""
            m = _CONTENT_RANGE_TOTAL_RE.match(cr.strip())
            if m:
                return int(m.group(1))
            return 0
        raise ArchiveError(f"HTTP {exc.code} probing file size") from exc


# Detect Unix symbolic-link entries encoded in ZipInfo.external_attr so they are never extracted.
def _is_symlink_member(info: zipfile.ZipInfo) -> bool:
    if info.create_system == 3:
        mode = (info.external_attr >> 16) & 0xFFFF
        return (mode & 0o170000) == 0o120000  # S_IFLNK
    return False


# Read and validate every member header in a ZIP (rejecting encrypted, oversized, or bomb archives).
# References: inspect_remote_zip_members(), mock_flow_client.build_mock_source_files(), ui.AppController.
def list_zip_members(
    archive: Path | BinaryIO | bytes,
    limits: Optional[ArchiveLimits] = None,
) -> list[ZipMemberInfo]:
    limits = limits or ArchiveLimits()
    zf, owns = _open_zip(archive)
    try:
        infos = zf.infolist()
        if len(infos) > limits.max_members:
            raise ArchiveError(
                f"Archive has {len(infos)} members; limit is {limits.max_members}"
            )
        total_uncompressed = 0
        members: list[ZipMemberInfo] = []
        uncompressed_cap = _effective_uncompressed_cap(limits.max_decompressed_bytes)
        for idx, info in enumerate(infos):
            if info.flag_bits & 0x1:
                raise ArchiveError(
                    "Encrypted ZIP archives are not supported; do not guess passwords"
                )
            is_dir = info.is_dir()
            is_symlink = _is_symlink_member(info)
            basename = zip_member_safe_name(info.filename) if not is_dir else ""
            if not is_dir and basename is None:
                # Keep unsafe names in the member list with empty basename so callers can log exclusions.
                basename = ""
            total_uncompressed += max(0, info.file_size)
            if uncompressed_cap > 0 and total_uncompressed > uncompressed_cap:
                raise ArchiveError(
                    "Archive uncompressed size exceeds configured limit "
                    f"({uncompressed_cap} bytes). Set max_decompressed_bytes to 0 for no limit, "
                    "then inspect the archive again."
                )
            if info.compress_size > 0 and info.file_size > 0:
                ratio = info.file_size / max(1, info.compress_size)
                if ratio > limits.max_compression_ratio and info.file_size > 1024 * 1024:
                    raise ArchiveError(
                        f"Suspicious compression ratio for member {info.filename!r}"
                    )
            members.append(
                ZipMemberInfo(
                    index=idx,
                    name=info.filename,
                    basename=basename or "",
                    compress_size=info.compress_size,
                    file_size=info.file_size,
                    is_dir=is_dir,
                    is_symlink=is_symlink,
                )
            )
        return members
    finally:
        if owns:
            zf.close()


# Filter a ZIP's ZipMemberInfo list down to safe members whose suffix is allowed.
# References: review_query.ReviewQueryService.run(), ui.AppController._inspect_zip().
def eligible_payload_members(
    members: Iterable[ZipMemberInfo],
    allowed: Optional[Iterable[str]] = None,
) -> list[ZipMemberInfo]:
    """Return ZIP members that are safe payloads in the active allowlist."""
    result: list[ZipMemberInfo] = []
    for m in members:
        if m.is_dir or m.is_symlink:
            continue
        if not m.basename:
            continue
        if not is_allowed_payload_filename(m.basename, allowed):
            continue
        if m.basename.lower().endswith(".zip"):
            continue
        result.append(m)
    return result


# Raised when the user stops an extraction. `written` lists members already renamed into place.
class ExtractionCancelled(ArchiveError):
    def __init__(self, written: list[tuple[int, Path]]) -> None:
        super().__init__("Extraction cancelled")
        self.written = written


# Stream only the chosen ZIP members into `destination_dir` via sibling `.partial` files + atomic rename.
# When overwrite=True (manual re-check in Preview), replaces any pre-existing file cleanly via atomic_replace().
# References: download_manager.DownloadManager.execute(), tests/test_archive.py.
def extract_selected_members(
    archive: Path,
    selections: list[tuple[int, str]],
    destination_dir: Path,
    name_map: dict[int, str],
    limits: Optional[ArchiveLimits] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[str, int, int], None]] = None,
    overwrite: bool = False,
    allowed: Optional[Iterable[str]] = None,
) -> list[tuple[int, Path]]:
    """Extract selected members by (index, expected_name) into destination_dir.

    name_map maps member index -> final destination basename (already disambiguated).
    Verifies the member list still matches the preview before extracting.
    Returns list of (index, written_path).
    """
    limits = limits or ArchiveLimits()
    if not archive.is_file():
        raise ArchiveError(f"Archive missing: {archive}")

    archive_size = archive.stat().st_size
    block = archive_download_block_reason(archive_size, limits.max_archive_bytes, archive.name)
    if block:
        raise ArchiveError(block)

    free = available_disk_bytes(destination_dir)
    if free is not None and free < min(archive_size, 64 * 1024 * 1024):
        raise ArchiveError("Insufficient disk space for extraction")

    destination_dir.mkdir(parents=True, exist_ok=True)
    written: list[tuple[int, Path]] = []
    uncompressed_cap = _effective_uncompressed_cap(limits.max_decompressed_bytes)

    with zipfile.ZipFile(archive, "r") as zf:
        infos = zf.infolist()
        for index, expected_name in selections:
            if cancel_check and cancel_check():
                raise ExtractionCancelled(written)
            if index < 0 or index >= len(infos):
                raise ArchiveError(
                    f"Archive member index {index} no longer matches preview"
                )
            info = infos[index]
            if info.filename != expected_name:
                raise ArchiveError(
                    f"Archive member at index {index} changed "
                    f"(expected {expected_name!r}, found {info.filename!r})"
                )
            if info.flag_bits & 0x1:
                raise ArchiveError("Encrypted member encountered")
            if _is_symlink_member(info) or info.is_dir():
                raise ArchiveError(f"Refusing to extract special member {info.filename!r}")

            safe = zip_member_safe_name(info.filename)
            if not safe:
                raise ArchiveError(f"Unsafe member path: {info.filename!r}")
            if not is_allowed_payload_filename(safe, allowed):
                raise ArchiveError(f"Ineligible member: {safe}")

            final_name = name_map.get(index) or safe
            dest = destination_dir / final_name
            if not overwrite and dest.exists():
                raise ArchiveError(f"Refusing to overwrite existing file: {dest}")

            # Stream member bytes to a sibling `.partial` file, verify size cap, then atomically rename.
            partial = destination_dir / f".{final_name}.partial"
            if partial.exists():
                partial.unlink()
            bytes_written = 0
            try:
                with zf.open(info, "r") as src, partial.open("wb") as out:
                    while True:
                        if cancel_check and cancel_check():
                            raise ExtractionCancelled(written)
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        bytes_written += len(chunk)
                        if uncompressed_cap > 0 and bytes_written > uncompressed_cap:
                            raise ArchiveError(
                                "Decompressed size exceeds configured limit "
                                f"({uncompressed_cap} bytes). Set max_decompressed_bytes to 0 "
                                "for no limit, then download again."
                            )
                        out.write(chunk)
                        if progress:
                            progress(final_name, bytes_written, info.file_size)
                # zipfile validates member CRC once the stream finishes reading.
                from .paths import atomic_replace

                atomic_replace(partial, dest, overwrite=overwrite)
                written.append((index, dest))
            except ExtractionCancelled:
                if partial.exists():
                    try:
                        partial.unlink()
                    except OSError:
                        pass
                raise
            except Exception:
                if partial.exists():
                    try:
                        partial.unlink()
                    except OSError:
                        pass
                raise
    return written


# 0, the leftover 2 GiB value, and the old 8 GiB default mean there is no uncompressed cap.
def _effective_uncompressed_cap(limit: Optional[int]) -> int:
    from .settings import effective_max_decompressed_bytes

    return effective_max_decompressed_bytes(limit)


# Open a Path, raw bytes, or seekable BinaryIO as a zipfile.ZipFile and track ownership for cleanup.
def _open_zip(archive: Path | BinaryIO | bytes) -> tuple[zipfile.ZipFile, bool]:
    if isinstance(archive, Path):
        return zipfile.ZipFile(archive, "r"), True
    if isinstance(archive, (bytes, bytearray)):
        return zipfile.ZipFile(io.BytesIO(archive), "r"), True
    return zipfile.ZipFile(archive, "r"), False


# Why a known archive must not be fetched, or "" when the size is allowed.
# A missing size, 0, or the retired 2 GiB default does not block the download.
def archive_download_block_reason(
    size: Optional[int],
    limit: Optional[int],
    filename: str = "archive",
) -> str:
    cap = effective_max_archive_bytes(limit)
    if cap <= 0 or size is None:
        return ""
    try:
        known = int(size)
    except (TypeError, ValueError):
        return ""
    if known <= cap:
        return ""
    return (
        f"{filename} is {known} bytes, over the configured limit of {cap} bytes. "
        "The download was not started."
    )


# Stream an archive into the AppData staging folder. A positive cap is checked first.
def copy_archive_to_staging(
    source: Path | BinaryIO,
    staging_path: Path,
    max_bytes: int,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[int, Optional[int]], None]] = None,
    expected_size: Optional[int] = None,
) -> Path:
    """Stream an archive into staging. 0 or a missing cap means no size limit."""
    block = archive_download_block_reason(expected_size, max_bytes, staging_path.name)
    if block:
        raise ArchiveError(block)
    staging_path.parent.mkdir(parents=True, exist_ok=True)
    partial = staging_path.with_suffix(staging_path.suffix + ".partial")
    if partial.exists():
        partial.unlink()
    total = 0
    close_src = False
    src: BinaryIO
    try:
        if isinstance(source, Path):
            src = source.open("rb")
            close_src = True
        else:
            src = source
        try:
            with partial.open("wb") as out:
                while True:
                    if cancel_check and cancel_check():
                        raise ArchiveError("Archive transfer cancelled")
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    cap = effective_max_archive_bytes(max_bytes)
                    if cap > 0 and total > cap:
                        raise ArchiveError(
                            f"Archive exceeds the configured limit of {cap} bytes. "
                            "The transfer was stopped."
                        )
                    out.write(chunk)
                    if progress:
                        progress(total, expected_size)
        finally:
            if close_src:
                src.close()
        if staging_path.exists():
            staging_path.unlink()
        shutil.move(str(partial), str(staging_path))
        return staging_path
    except Exception:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass
        raise
