"""Review folder naming, Windows filename sanitization, and collision safety.

Purpose:
    Formats daily review folder names (`Review_<DDMonYYYY>` with fixed English
    month names), sanitizes filenames against Windows invalid characters and
    reserved device names, deterministically disambiguates duplicate names,
    guards destination path containment, and performs non-overwriting atomic
    moves.

Connections:
    - Used by `review_query.py` and `ui.py` to compute `Review_<DDMonYYYY>` paths.
    - Used by `download_manager.py` and `archive_service.py` to keep every
      written file safely inside the target review folder without overwriting
      unrelated files.
    - Verified by `tests/test_paths.py`.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import shutil
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path, PureWindowsPath
from typing import Iterable, Optional

# Fixed English month abbreviations so Review_<DDMonYYYY> never varies by OS locale.
_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

# Windows reserved DOS device names that cannot be used as bare filename stems.
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

# Regex matching characters forbidden in Windows filenames (plus ASCII control chars).
_INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


# Format a date/datetime as zero-padded DDMonYYYY (e.g. 02Dec2026).
# References: review_folder_name(), ui.AppController.
def format_review_date(d: date | datetime) -> str:
    """Return DDMonYYYY (e.g. 01Dec2026, 12Dec2026)."""
    if isinstance(d, datetime):
        d = d.date()
    return f"{d.day:02d}{_MONTHS[d.month - 1]}{d.year:04d}"


# Parse a DDMonYYYY label back into a Python date; raises ValueError on bad format.
def parse_review_date_label(label: str) -> date:
    """Parse a DDMonYYYY label back to a date."""
    if len(label) < 9:
        raise ValueError(f"Invalid review date label: {label!r}")
    day = int(label[:2])
    mon = label[2:5]
    year = int(label[5:9])
    try:
        month = _MONTHS.index(mon) + 1
    except ValueError as exc:
        raise ValueError(f"Invalid month in review date label: {label!r}") from exc
    return date(year, month, day)


# Build the canonical daily review subfolder name: Review_<DDMonYYYY>.
def review_folder_name(d: date | datetime | str) -> str:
    if isinstance(d, str):
        label = d
        # Validate string labels before embedding in a path.
        parse_review_date_label(label)
    else:
        label = format_review_date(d)
    return f"Review_{label}"


# Combine output_root and Review_<DDMonYYYY> into a resolved absolute Path.
# References: review_query.ReviewQueryService.run(), ui.AppController.
def resolve_review_destination(
    output_root: Path | str, review_date: date | datetime | str
) -> Path:
    root = Path(output_root).expanduser().resolve()
    return root / review_folder_name(review_date)


# Strip directories, replace illegal Windows chars, guard reserved stems, and cap length.
# References: disambiguate_filename(), archive_service.extract_selected_members().
def sanitize_filename(name: str, replacement: str = "_") -> str:
    """Sanitize a filename for Windows while preserving the original when safe."""
    # Operate on the basename only so upstream paths cannot inject subdirectories.
    base = PureWindowsPath(name).name
    base = _INVALID_WIN_CHARS.sub(replacement, base)
    base = base.rstrip(" .")
    if not base:
        base = "unnamed"
    stem, dot, ext = base.partition(".")
    # Append _file when the stem collides with a Windows reserved device name (CON, NUL, etc.).
    check = stem.upper()
    if check in _WINDOWS_RESERVED:
        stem = f"{stem}_file"
        base = f"{stem}{dot}{ext}" if dot else stem
    # Cap basename length to leave headroom under Windows MAX_PATH limits.
    if len(base) > 180:
        if dot and ext:
            keep = 180 - len(ext) - 1
            base = f"{stem[: max(1, keep)]}.{ext}"
        else:
            base = base[:180]
    return base


# Normalize filenames for case-insensitive Windows collision detection.
def _casefold_key(name: str) -> str:
    return name.casefold()


# Build a deterministic short suffix from asset, version, and source_id for duplicate filenames.
def collision_suffix(source_id: str, asset_code: str, version_code: str) -> str:
    """Deterministic short suffix from asset/version/source-id."""
    digest = hashlib.sha1(
        f"{asset_code}|{version_code}|{source_id}".encode("utf-8")
    ).hexdigest()[:8]
    safe_asset = re.sub(r"[^A-Za-z0-9]+", "_", asset_code).strip("_") or "asset"
    safe_ver = re.sub(r"[^A-Za-z0-9]+", "_", version_code).strip("_") or "ver"
    return f"{safe_asset}_{safe_ver}_{digest}"


# Return a sanitized filename guaranteed not to collide (case-insensitively) with `reserved`.
# References: download_manager.DownloadManager.build_plan().
def disambiguate_filename(
    original: str,
    source_id: str,
    asset_code: str,
    version_code: str,
    reserved: Iterable[str],
) -> str:
    """Return a unique filename within `reserved` (case-insensitive)."""
    safe = sanitize_filename(original)
    reserved_keys = {_casefold_key(r) for r in reserved}
    if _casefold_key(safe) not in reserved_keys:
        return safe

    stem, dot, ext = safe.rpartition(".")
    if not dot:
        stem, ext = safe, ""
        suffix = f"_{collision_suffix(source_id, asset_code, version_code)}"
        candidate = f"{stem}{suffix}"
    else:
        suffix = f"_{collision_suffix(source_id, asset_code, version_code)}"
        candidate = f"{stem}{suffix}.{ext}"

    candidate = sanitize_filename(candidate)
    if _casefold_key(candidate) in reserved_keys:
        # Extremely unlikely hash collision — append an incrementing counter.
        n = 2
        while True:
            if dot:
                alt = f"{stem}{suffix}_{n}.{ext}"
            else:
                alt = f"{stem}{suffix}_{n}"
            alt = sanitize_filename(alt)
            if _casefold_key(alt) not in reserved_keys:
                return alt
            n += 1
    return candidate


# Verify that `target` resolves strictly inside `destination_root` to prevent path traversal.
# References: download_manager.DownloadManager, archive_service.extract_selected_members().
def ensure_within_destination(target: Path, destination_root: Path) -> Path:
    """Resolve target and ensure it stays inside destination_root."""
    dest = destination_root.resolve()
    resolved = target.resolve()
    try:
        resolved.relative_to(dest)
    except ValueError as exc:
        raise ValueError(
            f"Refusing to write outside destination: {resolved} not under {dest}"
        ) from exc
    return resolved


# Atomically move a staged file to its final path (cross-drive safe on Windows/POSIX).
# When overwrite=False, refuses to clobber existing files; when overwrite=True, atomically replaces dest.
# References: download_manager.DownloadManager, archive_service.extract_selected_members().
def atomic_replace(src: Path, dest: Path, *, overwrite: bool = False) -> None:
    """Atomically move src into dest (cross-drive safe); overwrites dest only when overwrite=True."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite and dest.exists():
        raise FileExistsError(f"Refusing to overwrite existing file: {dest}")
    try:
        os.replace(str(src), str(dest))
        return
    except OSError as exc:
        # Windows raises WinError 17 (ERROR_NOT_SAME_DEVICE) and POSIX raises errno.EXDEV across drives.
        if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
            raise

    # Cross-drive fallback: stream into a temp file on the destination drive, then atomically replace.
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest.name}.",
        suffix=".partial",
        dir=str(dest.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with src.open("rb") as src_fh, os.fdopen(fd, "wb") as dst_fh:
            shutil.copyfileobj(src_fh, dst_fh, length=1024 * 1024)
            dst_fh.flush()
            try:
                os.fsync(dst_fh.fileno())
            except OSError:
                pass
        try:
            shutil.copystat(str(src), tmp_name)
        except OSError:
            pass
        if not overwrite and dest.exists():
            raise FileExistsError(f"Refusing to overwrite existing file: {dest}")
        os.replace(tmp_name, str(dest))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    try:
        src.unlink(missing_ok=True)
    except OSError:
        pass


# Query available free disk space in bytes (POSIX statvfs with Windows shutil.disk_usage fallback).
# References: download_manager.DownloadManager.execute().
def available_disk_bytes(path: Path) -> Optional[int]:
    try:
        usage = os.statvfs(path if path.exists() else path.parent)
        return usage.f_bavail * usage.f_frsize
    except (AttributeError, FileNotFoundError, OSError):
        # Windows does not expose os.statvfs; fall back to shutil.disk_usage.
        try:
            import shutil

            return shutil.disk_usage(str(path if path.exists() else path.parent)).free
        except OSError:
            return None


# Convenience helper returning True when running on Windows.
def is_windows() -> bool:
    return sys.platform.startswith("win")
