"""Asset category and file extension eligibility rules.

Purpose:
    Enforces the reviewer's strict allowlist:
    - With no enabled_categories list, the historical allowlist is Weapons,
      Environment, Items, and Vehicles. Character-family names stay excluded.
    - When enabled_categories is set, every checked Flow name is allowed under
      that exact spelling, including Character or a studio-specific type.
      Unchecked names are excluded as "Category not selected".
    - Ambiguous categories (such as Props unless explicitly enabled or checked)
      are excluded.
    - Allowed payload extensions come from Settings (`allowed_extensions`).
      The default is `.mb` and `.spp`. A reviewer can add other extensions;
      those choices are not rejected by an older media denylist.
    - Executable suffixes (`.exe`, `.bat`, `.cmd`, and similar) stay blocked.
    - `.zip` is a container unless the reviewer checked it as a final package.
      A checked `.zip` is downloaded as the archive itself. An unchecked `.zip`
      is still opened so the allowed files inside can be fetched.
    - Prohibits compound executable traps (e.g. `example.mb.exe`) and unsafe ZIP
      member paths (absolute paths, `..` traversal, Windows drives/UNC).

Connections:
    - Called by `review_query.py` during preview construction.
    - Called by `archive_service.py` to filter ZIP members safely before extraction.
    - Configured from `settings.AppSettings` (`treat_props_as_items`, `category_aliases`).
    - Verified by `tests/test_filters.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Iterable, Optional

from .models import ExclusionRecord, SourceFile, SourceKind


# Default payload suffixes when Settings has not stored an allowlist yet.
DEFAULT_ALLOWED_EXTENSIONS = frozenset({"mb", "spp"})

# Executable suffixes stay blocked even if someone types them into Custom extensions.
BLOCKED_EXECUTABLE_EXTENSIONS = frozenset(
    {"exe", "bat", "cmd", "com", "scr", "ps1", "dll", "so", "dylib"}
)

# Canonical category names displayed in the Preview table and accepted for download.
CANONICAL_ALLOWED = frozenset({"Weapons", "Environment", "Items", "Vehicles"})

# Character-family labels that are always excluded regardless of alias settings.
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

# Default normalized alias map; "Prop"/"Props" is omitted unless treat_props_as_items is enabled.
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


# Runtime filter policy built from AppSettings and passed into resolve_category/filter_source_files.
@dataclass
class FilterConfig:
    category_aliases: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_CATEGORY_ALIASES)
    )
    # When True, Prop/Props map to Items (opt-in via Settings).
    treat_props_as_items: bool = False
    # Payload suffixes from Settings. Dotted or bare forms both work. None uses the default.
    allowed_extensions: Optional[tuple[str, ...]] = None
    # Canonical categories the reviewer opted into. None keeps every canonical category.
    enabled_categories: Optional[tuple[str, ...]] = None


# Lowercase and collapse underscores/dashes/whitespace for consistent category lookup.
def _normalize_label(value: str) -> str:
    return " ".join(value.strip().lower().replace("_", " ").replace("-", " ").split())


# Flow sometimes returns sg_asset_type as a string and sometimes as a small dict.
def category_label(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        for key in ("name", "value", "code"):
            item = value.get(key)
            if item is not None and not isinstance(item, dict) and str(item).strip():
                return " ".join(str(item).strip().split())
        return ""
    return " ".join(str(value).strip().split())


# "weapons" and "weapon" are the same category. Short words stay whole.
def _singular_label(label: str) -> str:
    if len(label) > 4 and label.endswith("es"):
        return label[:-2]
    if len(label) > 3 and label.endswith("s"):
        return label[:-1]
    return label


# Alias targets (weapon -> Weapons) plus the label itself, for comparison.
def _category_bucket(label: str, aliases: dict[str, str]) -> str:
    mapped = aliases.get(label) or aliases.get(_singular_label(label))
    if mapped:
        return _normalize_label(str(mapped))
    return label


# True when two Flow spellings are the same category, including singular/plural and aliases.
def categories_match(left: str, right: str, aliases: Optional[dict[str, str]] = None) -> bool:
    first = _normalize_label(category_label(left))
    second = _normalize_label(category_label(right))
    if not first or not second:
        return False
    if first == second or _singular_label(first) == _singular_label(second):
        return True
    table = aliases or {}
    return _category_bucket(first, table) == _category_bucket(second, table)


# Alias map used by both the legacy allowlist and an explicit Flow selection.
def _alias_map(config: FilterConfig) -> dict[str, str]:
    aliases = dict(config.category_aliases)
    if config.treat_props_as_items:
        aliases.setdefault("prop", "Items")
        aliases.setdefault("props", "Items")
    return aliases


# Historical rules: four canonical categories, character hard-exclude, prop warning.
def _resolve_legacy_category(
    raw_category: str, label: str, config: FilterConfig
) -> tuple[Optional[str], Optional[str]]:
    if label in CHARACTER_LABELS:
        return None, f"Character category excluded: {raw_category}"

    aliases = _alias_map(config)
    for canonical in CANONICAL_ALLOWED:
        if label == _normalize_label(canonical):
            return canonical, None

    mapped = aliases.get(label)
    if mapped in CANONICAL_ALLOWED:
        return mapped, None

    if label in {"prop", "props"} and not config.treat_props_as_items:
        return None, (
            f"Ambiguous category '{raw_category}': Props are not auto-mapped to Items "
            "unless treat_props_as_items is enabled"
        )
    return None, f"Unknown or unmapped category: {raw_category}"


# Checked Flow names pass through with the site's spelling. An empty selection does not wipe Preview.
def _resolve_selected_category(
    raw_category: str, label: str, config: FilterConfig
) -> tuple[Optional[str], Optional[str]]:
    enabled = tuple(config.enabled_categories or ())
    if not enabled:
        return raw_category, None
    aliases = _alias_map(config)
    for item in enabled:
        text = category_label(item)
        if text and categories_match(label, text, aliases):
            return text, None
    return None, f"Category not selected: {raw_category}"


# Map a raw Flow sg_asset_type value to an allowed category or an exclusion reason.
# References: review_query.ReviewQueryService, filter_source_files().
def resolve_category(
    raw_category: Optional[str], config: Optional[FilterConfig] = None
) -> tuple[Optional[str], Optional[str]]:
    """Return (category_name, exclusion_reason).

    category_name is None when the asset must be excluded. With enabled_categories
    set, the returned name is the checked Flow spelling, not a renamed bucket.
    """
    config = config or FilterConfig()
    if raw_category is None or not str(raw_category).strip():
        return None, "Missing asset category metadata"

    label = _normalize_label(str(raw_category))
    raw = " ".join(str(raw_category).strip().split())
    if config.enabled_categories is None:
        return _resolve_legacy_category(raw, label, config)
    return _resolve_selected_category(raw, label, config)


# Extract only the final lowercase extension (rejects compound traps like example.mb.exe).
def extension_of(filename: str) -> str:
    name = PureWindowsPath(filename).name
    if not name or name.endswith(".") or name.startswith("."):
        return ""
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


# Turn Settings values into a set of bare lowercase suffixes. None means the default .mb/.spp list.
def allowed_extension_set(allowed: Optional[Iterable[str]] = None) -> frozenset[str]:
    if allowed is None:
        return DEFAULT_ALLOWED_EXTENSIONS
    found: set[str] = set()
    for item in allowed:
        token = str(item).strip().lower()
        if token.startswith("."):
            token = token[1:]
        if token and token not in BLOCKED_EXECUTABLE_EXTENSIONS:
            found.add(token)
    return frozenset(found)


# Human-readable allowlist for exclusion lines, e.g. ".mb, .png".
def describe_allowed_extensions(allowed: Optional[Iterable[str]] = None) -> str:
    names = sorted("." + ext for ext in allowed_extension_set(allowed))
    return ", ".join(names) if names else "(none)"


# Return True when the final suffix is in the allowlist and is not an executable trap.
def is_allowed_payload_filename(filename: str, allowed: Optional[Iterable[str]] = None) -> bool:
    ext = extension_of(filename)
    if ext in BLOCKED_EXECUTABLE_EXTENSIONS:
        return False
    if ext not in allowed_extension_set(allowed):
        return False
    return True


# Return True when filename ends in .zip (case-insensitive).
def is_zip_filename(filename: str) -> bool:
    return extension_of(filename) == "zip"


# Classify a filename as 'payload', 'zip', or 'prohibited' using the active allowlist.
# References: review_query.ReviewQueryService, filter_source_files().
def classify_filename(
    filename: str,
    allowed: Optional[Iterable[str]] = None,
) -> tuple[str, Optional[str]]:
    """Return ('payload'|'zip'|'prohibited', reason_if_not_payload_or_zip)."""
    ext = extension_of(filename)
    # A checked .zip is the package. An unchecked .zip stays a container.
    if ext == "zip":
        if "zip" in allowed_extension_set(allowed):
            return "payload", None
        return "zip", None
    if ext in BLOCKED_EXECUTABLE_EXTENSIONS:
        return "prohibited", f"Executable extension is not allowed: {filename}"
    if is_allowed_payload_filename(filename, allowed):
        return "payload", None
    shown = describe_allowed_extensions(allowed)
    if not ext:
        return "prohibited", f"Missing or invalid extension: {filename} (allowed: {shown})"
    return "prohibited", f"Extension .{ext} is not allowed ({shown}): {filename}"


# Filter candidate SourceFiles by category first, then extension/kind, returning (kept, exclusions).
# References: review_query.ReviewQueryService.run().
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

        # Normalize the asset category label on the SourceFile for consistent UI grouping/sorting.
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
                archive_size_bytes=src.archive_size_bytes,
                content_hash=src.content_hash,
                content_hash_algo=src.content_hash_algo,
                review_entity_type=src.review_entity_type,
                review_entity_id=src.review_entity_id,
                notes=src.notes,
            )

        # Unresolved ZIP rows are inspected unless .zip itself is an allowed package.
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
            if "zip" in allowed_extension_set(config.allowed_extensions):
                from .models import with_source_updates

                kept.append(with_source_updates(src, kind=SourceKind.DIRECT))
                continue
            kept.append(src)
            continue

        # ZIP member rows must match the reviewer's allowed extensions.
        # A .zip packed inside another archive is not a separate final package.
        if src.kind == SourceKind.ZIP_MEMBER:
            if is_zip_filename(src.filename):
                exclusions.append(
                    ExclusionRecord(
                        reason="Nested ZIP stays inside its archive",
                        filename=src.filename,
                        asset_code=src.asset.code,
                        category=canonical,
                    )
                )
                continue
            kind, why = classify_filename(src.filename, config.allowed_extensions)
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

        # Direct standalone files must be approved payloads (never uninspected ZIPs or prohibited media).
        kind, why = classify_filename(src.filename, config.allowed_extensions)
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


# Validate a ZIP entry's internal path against zip-slip/traversal/UNC/drive injection and return its basename.
# References: archive_service.list_zip_members(), archive_service.eligible_payload_members().
def zip_member_safe_name(member_name: str) -> Optional[str]:
    """Return basename if the ZIP member path is safe; else None."""
    # Reject absolute paths, Windows drives, UNC paths, and '..' segments before extraction.
    raw = member_name.replace("\\", "/")
    if not raw or raw.endswith("/"):
        return None
    posix = PurePosixPath(raw)
    if posix.is_absolute():
        return None
    parts = posix.parts
    if any(p in ("..", "") for p in parts):
        return None
    if ":" in raw or raw.startswith("//") or raw.startswith("\\\\"):
        return None
    name = posix.name
    if not name or name in (".", ".."):
        return None
    return name
