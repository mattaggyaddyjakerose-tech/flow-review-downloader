"""Category and extension eligibility rules.

Canonical allowed asset types: Weapons, Environment, Items, Vehicles.
Character-linked work is always excluded when studio metadata identifies it.
Unknown / ambiguous categories are excluded pending mapping correction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Iterable, Optional

from .models import ExclusionRecord, SourceFile, SourceKind


ALLOWED_EXTENSIONS = frozenset({"mb", "spp"})

# Extensions that must never be retrieved as standalone payloads.
PROHIBITED_STANDALONE_EXTENSIONS = frozenset(
    {
        "png",
        "jpg",
        "jpeg",
        "fbx",
        "ztl",
        "zpr",
        "zbrush",
        "ma",
        "obj",
        "sbs",
        "sbsar",
        "mp4",
        "mov",
        "avi",
        "exe",
        "bat",
        "cmd",
        "ps1",
        "dll",
        "so",
        "dylib",
        "txt",
        "pdf",
        "hip",
        "blend",
        "max",
        "c4d",
    }
)

CANONICAL_ALLOWED = frozenset({"Weapons", "Environment", "Items", "Vehicles"})

# Character-family labels that must always be excluded when identified by metadata.
CHARACTER_LABELS = frozenset(
    {
        "character",
        "characters",
        "npc",
        "creature",
        "creatures",
        "human",
        "humans",
        "character accessories",
        "character_accessories",
        "char",
    }
)

# Default alias map — exact match after normalization. Configurable in settings.
# Do NOT auto-map "Prop"/"Props" to Items unless the studio verifies that alias.
DEFAULT_CATEGORY_ALIASES: dict[str, str] = {
    "weapon": "Weapons",
    "weapons": "Weapons",
    "environment": "Environment",
    "environments": "Environment",
    "env": "Environment",
    "item": "Items",
    "items": "Items",
    "vehicle": "Vehicles",
    "vehicles": "Vehicles",
}


@dataclass
class FilterConfig:
    category_aliases: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_CATEGORY_ALIASES)
    )
    # When True, Prop/Props map to Items (must be verified with studio).
    treat_props_as_items: bool = False


def _normalize_label(value: str) -> str:
    return " ".join(value.strip().lower().replace("_", " ").replace("-", " ").split())


def resolve_category(
    raw_category: Optional[str], config: Optional[FilterConfig] = None
) -> tuple[Optional[str], Optional[str]]:
    """Return (canonical_category, exclusion_reason).

    canonical_category is None when the asset must be excluded.
    """
    config = config or FilterConfig()
    if raw_category is None or not str(raw_category).strip():
        return None, "Missing asset category metadata"

    label = _normalize_label(str(raw_category))
    if label in CHARACTER_LABELS:
        return None, f"Character category excluded: {raw_category}"

    aliases = dict(config.category_aliases)
    if config.treat_props_as_items:
        aliases.setdefault("prop", "Items")
        aliases.setdefault("props", "Items")

    # Exact canonical match (case-insensitive)
    for canonical in CANONICAL_ALLOWED:
        if label == _normalize_label(canonical):
            return canonical, None

    mapped = aliases.get(label)
    if mapped in CANONICAL_ALLOWED:
        return mapped, None

    # Ambiguous / unknown — exclude pending mapping correction
    if label in {"prop", "props"} and not config.treat_props_as_items:
        return None, (
            f"Ambiguous category '{raw_category}': Props are not auto-mapped to Items "
            "unless treat_props_as_items is enabled"
        )

    return None, f"Unknown or unmapped category: {raw_category}"


def extension_of(filename: str) -> str:
    # Use PureWindowsPath so trailing Windows-style names are handled consistently.
    # Reject compound traps like example.mb.exe by requiring the final suffix only.
    name = PureWindowsPath(filename).name
    if not name or name.endswith(".") or name.startswith("."):
        return ""
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


def is_allowed_payload_filename(filename: str) -> bool:
    ext = extension_of(filename)
    if ext not in ALLOWED_EXTENSIONS:
        return False
    # Belt-and-suspenders: reject names that also look like executables etc.
    lower = filename.lower()
    if lower.endswith(".exe") or lower.endswith(".bat") or lower.endswith(".cmd"):
        return False
    return True


def is_zip_filename(filename: str) -> bool:
    return extension_of(filename) == "zip"


def classify_filename(
    filename: str,
) -> tuple[str, Optional[str]]:
    """Return ('payload'|'zip'|'prohibited', reason_if_not_payload_or_zip)."""
    ext = extension_of(filename)
    if ext == "zip":
        return "zip", None
    if ext in ALLOWED_EXTENSIONS and is_allowed_payload_filename(filename):
        return "payload", None
    if ext in PROHIBITED_STANDALONE_EXTENSIONS:
        return "prohibited", f"Prohibited standalone extension .{ext}: {filename}"
    if not ext:
        return "prohibited", f"Missing or invalid extension: {filename}"
    return "prohibited", f"Unapproved extension .{ext}: {filename}"


def filter_source_files(
    candidates: Iterable[SourceFile],
    config: Optional[FilterConfig] = None,
) -> tuple[list[SourceFile], list[ExclusionRecord]]:
    """Apply category then extension filtering. Never promote prohibited rows."""
    config = config or FilterConfig()
    kept: list[SourceFile] = []
    exclusions: list[ExclusionRecord] = []

    for src in candidates:
        canonical, reason = resolve_category(src.asset.category, config)
        if canonical is None:
            exclusions.append(
                ExclusionRecord(
                    reason=reason or "Category excluded",
                    filename=src.filename,
                    asset_code=src.asset.code,
                    category=src.asset.category,
                )
            )
            continue

        # Rebuild with canonical category for downstream consistency
        asset = src.asset
        if asset.category != canonical:
            from .models import AssetRef

            asset = AssetRef(
                id=asset.id,
                code=asset.code,
                name=asset.name,
                category=canonical,
            )
            src = SourceFile(
                source_id=src.source_id,
                asset=asset,
                version=src.version,
                filename=src.filename,
                kind=src.kind,
                size_bytes=src.size_bytes,
                attachment_id=src.attachment_id,
                published_file_id=src.published_file_id,
                download_url=src.download_url,
                local_path=src.local_path,
                archive_source_id=src.archive_source_id,
                archive_filename=src.archive_filename,
                archive_member_name=src.archive_member_name,
                archive_member_index=src.archive_member_index,
                content_hash=src.content_hash,
                content_hash_algo=src.content_hash_algo,
                review_entity_type=src.review_entity_type,
                review_entity_id=src.review_entity_id,
                notes=src.notes,
            )

        if src.kind == SourceKind.UNRESOLVED_ZIP:
            if not is_zip_filename(src.filename):
                exclusions.append(
                    ExclusionRecord(
                        reason="Unresolved archive is not a .zip",
                        filename=src.filename,
                        asset_code=src.asset.code,
                        category=canonical,
                    )
                )
                continue
            kept.append(src)
            continue

        if src.kind == SourceKind.ZIP_MEMBER:
            kind, why = classify_filename(src.filename)
            if kind != "payload":
                exclusions.append(
                    ExclusionRecord(
                        reason=why or "Ineligible ZIP member",
                        filename=src.filename,
                        asset_code=src.asset.code,
                        category=canonical,
                    )
                )
                continue
            kept.append(src)
            continue

        # Direct
        kind, why = classify_filename(src.filename)
        if kind == "zip":
            # Direct ZIP without member list should be expressed as UNRESOLVED_ZIP upstream.
            exclusions.append(
                ExclusionRecord(
                    reason="ZIP without remote member listing must be inspected explicitly",
                    filename=src.filename,
                    asset_code=src.asset.code,
                    category=canonical,
                    details="Promote to UNRESOLVED_ZIP before preview",
                )
            )
            continue
        if kind != "payload":
            exclusions.append(
                ExclusionRecord(
                    reason=why or "Ineligible file",
                    filename=src.filename,
                    asset_code=src.asset.code,
                    category=canonical,
                )
            )
            continue
        kept.append(src)

    return kept, exclusions


def zip_member_safe_name(member_name: str) -> Optional[str]:
    """Return basename if the ZIP member path is safe; else None."""
    # Reject absolute / drive / UNC / traversal before any extraction.
    raw = member_name.replace("\\", "/")
    if not raw or raw.endswith("/"):
        return None
    posix = PurePosixPath(raw)
    if posix.is_absolute():
        return None
    parts = posix.parts
    if any(p in ("..", "") for p in parts):
        return None
    # Windows drive / UNC style sneaking in
    if ":" in raw or raw.startswith("//") or raw.startswith("\\\\"):
        return None
    name = posix.name
    if not name or name in (".", ".."):
        return None
    return name
