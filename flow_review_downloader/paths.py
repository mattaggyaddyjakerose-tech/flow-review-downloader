"""Date formatting, destination safety, and collision handling.

Review folders use Review_<DDMonYYYY> with fixed English month abbreviations
and zero-padded days (e.g. Review_01Dec2026). No spaces, slashes, or dashes
in the date token. Underscores are preferred for generated suffixes.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path, PureWindowsPath
from typing import Iterable, Optional

# Fixed English abbreviations — never depend on system locale.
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

_INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def format_review_date(d: date | datetime) -> str:
    """Return DDMonYYYY (e.g. 01Dec2026, 12Dec2026)."""
    if isinstance(d, datetime):
        d = d.date()
    return f"{d.day:02d}{_MONTHS[d.month - 1]}{d.year:04d}"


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


def review_folder_name(d: date | datetime | str) -> str:
    if isinstance(d, str):
        label = d
        # Validate
        parse_review_date_label(label)
    else:
        label = format_review_date(d)
    return f"Review_{label}"


def resolve_review_destination(output_root: Path | str, review_date: date | datetime | str) -> Path:
    root = Path(output_root).expanduser().resolve()
    return root / review_folder_name(review_date)


def sanitize_filename(name: str, replacement: str = "_") -> str:
    """Sanitize a filename for Windows while preserving the original when safe."""
    # Operate on the basename only.
    base = PureWindowsPath(name).name
    base = _INVALID_WIN_CHARS.sub(replacement, base)
    base = base.rstrip(" .")
    if not base:
        base = "unnamed"
    stem, dot, ext = base.partition(".")
    # Reserved device names (compare stem without extension)
    check = stem.upper()
    if check in _WINDOWS_RESERVED:
        stem = f"{stem}_file"
        base = f"{stem}{dot}{ext}" if dot else stem
    # Cap excessive lengths (Windows MAX_PATH concerns handled at full-path level)
    if len(base) > 180:
        if dot and ext:
            keep = 180 - len(ext) - 1
            base = f"{stem[: max(1, keep)]}.{ext}"
        else:
            base = base[:180]
    return base


def _casefold_key(name: str) -> str:
    return name.casefold()


def collision_suffix(source_id: str, asset_code: str, version_code: str) -> str:
    """Deterministic short suffix from asset/version/source-id."""
    digest = hashlib.sha1(
        f"{asset_code}|{version_code}|{source_id}".encode("utf-8")
    ).hexdigest()[:8]
    safe_asset = re.sub(r"[^A-Za-z0-9]+", "_", asset_code).strip("_") or "asset"
    safe_ver = re.sub(r"[^A-Za-z0-9]+", "_", version_code).strip("_") or "ver"
    return f"{safe_asset}_{safe_ver}_{digest}"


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
        # Extremely unlikely hash collision — append counter.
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


def atomic_replace(src: Path, dest: Path) -> None:
    """Atomically move src into dest without overwriting an existing different file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise FileExistsError(f"Refusing to overwrite existing file: {dest}")
    os.replace(str(src), str(dest))


def available_disk_bytes(path: Path) -> Optional[int]:
    try:
        usage = os.statvfs(path if path.exists() else path.parent)
        return usage.f_bavail * usage.f_frsize
    except (AttributeError, FileNotFoundError, OSError):
        # Windows: shutil.disk_usage
        try:
            import shutil

            return shutil.disk_usage(str(path if path.exists() else path.parent)).free
        except OSError:
            return None


def is_windows() -> bool:
    return sys.platform.startswith("win")
