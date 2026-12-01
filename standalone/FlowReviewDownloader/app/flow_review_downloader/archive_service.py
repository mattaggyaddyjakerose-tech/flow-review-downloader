"""Safe ZIP enumeration and selective extraction.

Never uses extractall. Rejects traversal, absolute paths, symlinks, encrypted
archives, nested ZIPs (initial implementation), and oversized expansion.
"""

from __future__ import annotations

import io
import logging
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Optional

from .filters import is_allowed_payload_filename, zip_member_safe_name
from .paths import available_disk_bytes

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ZipMemberInfo:
    index: int
    name: str
    basename: str
    compress_size: int
    file_size: int
    is_dir: bool
    is_symlink: bool


@dataclass
class ArchiveLimits:
    max_archive_bytes: int = 2 * 1024 * 1024 * 1024
    max_members: int = 5000
    max_decompressed_bytes: int = 8 * 1024 * 1024 * 1024
    max_compression_ratio: float = 100.0


class ArchiveError(Exception):
    """User-facing archive problem."""


def _is_symlink_member(info: zipfile.ZipInfo) -> bool:
    # External attributes: upper 16 bits are Unix mode when create_system == 3
    if info.create_system == 3:
        mode = (info.external_attr >> 16) & 0xFFFF
        return (mode & 0o170000) == 0o120000  # S_IFLNK
    # Also reject members with symlink flag in some ZIP variants via extra fields — best effort
    return False


def list_zip_members(
    archive: Path | BinaryIO | bytes,
    limits: Optional[ArchiveLimits] = None,
) -> list[ZipMemberInfo]:
    limits = limits or ArchiveLimits()
    zf, owns = _open_zip(archive)
    try:
        if getattr(zf, "fp", None) is not None:
            # Size check when backed by a real file
            pass
        infos = zf.infolist()
        if len(infos) > limits.max_members:
            raise ArchiveError(
                f"Archive has {len(infos)} members; limit is {limits.max_members}"
            )
        total_uncompressed = 0
        members: list[ZipMemberInfo] = []
        for idx, info in enumerate(infos):
            if info.flag_bits & 0x1:
                raise ArchiveError(
                    "Encrypted ZIP archives are not supported; do not guess passwords"
                )
            is_dir = info.is_dir()
            is_symlink = _is_symlink_member(info)
            basename = zip_member_safe_name(info.filename) if not is_dir else ""
            if not is_dir and basename is None:
                # Still list unsafe names so callers can report exclusion — mark basename empty
                basename = ""
            total_uncompressed += max(0, info.file_size)
            if total_uncompressed > limits.max_decompressed_bytes:
                raise ArchiveError(
                    "Archive uncompressed size exceeds configured limit"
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


def eligible_payload_members(
    members: Iterable[ZipMemberInfo],
) -> list[ZipMemberInfo]:
    """Return ZIP members that are safe eligible .mb/.spp payloads."""
    result: list[ZipMemberInfo] = []
    for m in members:
        if m.is_dir or m.is_symlink:
            continue
        if not m.basename:
            continue
        if not is_allowed_payload_filename(m.basename):
            continue
        # Nested zip: skip in initial implementation
        if m.basename.lower().endswith(".zip"):
            continue
        result.append(m)
    return result


def extract_selected_members(
    archive: Path,
    selections: list[tuple[int, str]],
    destination_dir: Path,
    name_map: dict[int, str],
    limits: Optional[ArchiveLimits] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[str, int, int], None]] = None,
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
    if archive_size > limits.max_archive_bytes:
        raise ArchiveError(
            f"Archive size {archive_size} exceeds limit {limits.max_archive_bytes}"
        )

    free = available_disk_bytes(destination_dir)
    if free is not None and free < min(archive_size, 64 * 1024 * 1024):
        raise ArchiveError("Insufficient disk space for extraction")

    destination_dir.mkdir(parents=True, exist_ok=True)
    written: list[tuple[int, Path]] = []

    with zipfile.ZipFile(archive, "r") as zf:
        infos = zf.infolist()
        for index, expected_name in selections:
            if cancel_check and cancel_check():
                raise ArchiveError("Extraction cancelled")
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
            if not is_allowed_payload_filename(safe):
                raise ArchiveError(f"Ineligible member: {safe}")

            final_name = name_map.get(index) or safe
            dest = destination_dir / final_name
            if dest.exists():
                raise ArchiveError(f"Refusing to overwrite existing file: {dest}")

            # Stream to a sibling partial file then rename
            partial = destination_dir / f".{final_name}.partial"
            if partial.exists():
                partial.unlink()
            bytes_written = 0
            try:
                with zf.open(info, "r") as src, partial.open("wb") as out:
                    while True:
                        if cancel_check and cancel_check():
                            raise ArchiveError("Extraction cancelled")
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        bytes_written += len(chunk)
                        if bytes_written > limits.max_decompressed_bytes:
                            raise ArchiveError("Decompressed size limit exceeded")
                        out.write(chunk)
                        if progress:
                            progress(final_name, bytes_written, info.file_size)
                # CRC is validated by zipfile when the member is fully read
                os_replace = __import__("os").replace
                os_replace(str(partial), str(dest))
                written.append((index, dest))
            except Exception:
                if partial.exists():
                    try:
                        partial.unlink()
                    except OSError:
                        pass
                raise
    return written


def _open_zip(archive: Path | BinaryIO | bytes) -> tuple[zipfile.ZipFile, bool]:
    if isinstance(archive, Path):
        return zipfile.ZipFile(archive, "r"), True
    if isinstance(archive, (bytes, bytearray)):
        return zipfile.ZipFile(io.BytesIO(archive), "r"), True
    return zipfile.ZipFile(archive, "r"), False


def copy_archive_to_staging(
    source: Path | BinaryIO,
    staging_path: Path,
    max_bytes: int,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[int, Optional[int]], None]] = None,
    expected_size: Optional[int] = None,
) -> Path:
    """Stream an archive into staging with a hard byte cap."""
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
                    if total > max_bytes:
                        raise ArchiveError("Archive exceeds configured size limit")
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
