"""Persistent application settings and OS-keyring secret management for FRIDA.

Purpose:
    Defines `AppSettings` and `QueueMapping`, persists non-secret configuration
    atomically to `%LOCALAPPDATA%/FRIDA/settings.json` (or XDG config on
    Linux/macOS), transparently migrates legacy `FlowReviewDownloader` settings
    and keyring secrets on upgrade, manages AppData subdirectories (`logs`,
    `manifests`, `staging`, `auth_browser_profile`), and stores/loads/deletes
    sensitive credentials (Flow session tokens, Script API keys) via the OS
    keyring.

Connections:
    - Read at startup by `main.py` and edited in `ui.AppController`'s inline Settings view.
    - Consumed by `flow_client.py`, `review_query.py`, `download_manager.py`,
      and `autodesk_auth.py`.
    - Imports default category aliases from `filters.py` and app directory
      constants from `__init__.py`.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from . import APP_DATA_DIRNAME, APP_NAME, LEGACY_APP_DATA_DIRNAME
from .filters import DEFAULT_CATEGORY_ALIASES

# Display order for the four asset categories a reviewer can opt into.
CANONICAL_CATEGORY_ORDER = ("Weapons", "Environment", "Items", "Vehicles")

log = logging.getLogger(__name__)

# Filenames and OS-keyring service identifiers (current FRIDA + legacy fallback).
SETTINGS_FILENAME = "settings.json"
KEYRING_SERVICE = "FRIDA"
LEGACY_KEYRING_SERVICE = "FlowReviewDownloader"


# Configurable ShotGrid/Flow queue schema fields verified against Flow Create.
# References: flow_client.LiveFlowClient.find_review_sources(), ui.AppController.
@dataclass
class QueueMapping:
    """Configurable review-queue mapping — verified against Create during setup.

    Field names are candidates until schema discovery confirms them for the site.
    """

    # Entity used as the review work item: Version | Task | Playlist
    primary_entity: str = "Version"
    # Status codes that mean "awaiting this reviewer's review"
    pending_statuses: list[str] = field(default_factory=lambda: ["rev", "pending_review"])
    # Field on the entity linking to the reviewer HumanUser id (Task.task_reviewers for Create)
    reviewer_field: str = "task_reviewers"
    # Optional due-date / timestamp field (created_at matches Flow Create submission date)
    due_date_field: str = "created_at"
    # Whether the authoritative queue includes overdue pending items by default
    include_overdue_default: bool = True
    # Playlist filter name when primary_entity is Playlist
    playlist_name_pattern: str = ""
    notes: str = (
        "Confirm these field names against your Flow site schema before live use."
    )


# Non-secret user preferences persisted in settings.json (never stores tokens or passwords).
# References: load_settings(), save_settings(), ui.AppController.
@dataclass
class AppSettings:
    site_url: str = ""
    auth_method: str = "session"  # session (Autodesk ID) | script | user | mock
    # Script-user login name only — never the API key
    script_name: str = ""
    # Auto-populated login hint from Autodesk ID sign-in — never entered manually
    user_login: str = ""
    # Non-secret display name of the Autodesk ID session owner
    signed_in_user_name: str = ""
    project_id: Optional[int] = None
    project_name: str = ""
    output_root: str = ""
    create_launch_path: str = ""
    timezone: str = "local"  # local | IANA name
    include_overdue: bool = True
    demo_mode: bool = True
    skip_unresolved_zips: bool = False
    # 0 means no archive or file size cap. The old built-in 2 GiB default is not a limit.
    max_archive_bytes: int = 0
    max_archive_members: int = 5000
    # 0 means no uncompressed-size cap. The old 8 GiB default and a leftover 2 GiB value are not limits.
    max_decompressed_bytes: int = 0
    max_compression_ratio: float = 100.0
    transfer_concurrency: int = 2
    trusted_network_roots: list[str] = field(default_factory=list)
    approved_download_hosts: list[str] = field(default_factory=list)
    category_aliases: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_CATEGORY_ALIASES)
    )
    treat_props_as_items: bool = False
    queue: QueueMapping = field(default_factory=QueueMapping)
    # Last authenticated reviewer id (non-secret); revalidated at startup
    reviewer_id: Optional[int] = None
    reviewer_name: str = ""
    # User-chosen avatar copied into AppData. Empty means the bundled FRIDA.png.
    custom_avatar_path: str = ""
    # Payload suffixes included in Preview. Missing keys keep the .mb/.spp default.
    allowed_extensions: list[str] = field(default_factory=lambda: [".mb", ".spp"])
    # Asset categories included in Preview. A missing key on an older settings
    # file means the reviewer has not chosen a Flow list yet, so Preview is not
    # limited to the four historical names.
    enabled_categories: list[str] = field(
        default_factory=lambda: list(CANONICAL_CATEGORY_ORDER)
    )
    # False for a v20 settings file that never stored enabled_categories.
    # True once the wizard or Settings saves an explicit check-grid selection.
    categories_configured: bool = True
    # True after the first-run wizard finishes. Older settings files omit the key.
    first_run_complete: bool = False

    # Serialize settings and nested QueueMapping into a JSON-safe dictionary.
    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return data

    # Rehydrate AppSettings from JSON while ignoring unknown keys for forward compatibility.
    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppSettings":
        queue_data = data.pop("queue", None) or {}
        # Ignore unknown keys for forward compatibility
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        filtered = {k: v for k, v in data.items() if k in known and k != "queue"}
        settings = cls(**filtered)
        if isinstance(queue_data, dict):
            q_known = {f.name for f in QueueMapping.__dataclass_fields__.values()}  # type: ignore[attr-defined]
            settings.queue = QueueMapping(
                **{k: v for k, v in queue_data.items() if k in q_known}
            )
        # Older settings.json files omit this key. An explicit list is normalized.
        if "allowed_extensions" in filtered:
            settings.allowed_extensions = normalize_allowed_extensions(filtered["allowed_extensions"])
        else:
            settings.allowed_extensions = [".mb", ".spp"]
        if "enabled_categories" in filtered:
            settings.enabled_categories = normalize_enabled_categories(filtered["enabled_categories"])
        if "categories_configured" in filtered:
            settings.categories_configured = bool(filtered["categories_configured"])
        elif "enabled_categories" not in filtered:
            # v20 and older never saved a category selection. Do not invent the
            # four built-in names and then hide every other Flow type.
            settings.categories_configured = False
            settings.enabled_categories = []
        else:
            settings.categories_configured = True
        if "first_run_complete" in filtered:
            settings.first_run_complete = bool(filtered["first_run_complete"])
        else:
            settings.first_run_complete = False
        # v24 and earlier saved the built-in 2 GiB cap into every settings file.
        settings.max_archive_bytes = effective_max_archive_bytes(settings.max_archive_bytes)
        # The old uncompressed default was 8 GiB, and some files still carry the 2 GiB leftover.
        settings.max_decompressed_bytes = effective_max_decompressed_bytes(
            settings.max_decompressed_bytes
        )
        return settings


# The cap FRIDA used to write into settings.json without the user choosing it.
LEGACY_MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
# The uncompressed cap FRIDA used to apply without the user choosing it.
LEGACY_MAX_DECOMPRESSED_BYTES = 8 * 1024 * 1024 * 1024


# 0, a negative value, and the old 2 GiB default mean "do not limit file size".
def effective_max_archive_bytes(limit: Optional[int]) -> int:
    if limit is None:
        return 0
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return 0
    if value <= 0 or value == LEGACY_MAX_ARCHIVE_BYTES:
        return 0
    return value


# 0, a negative value, the old 2 GiB leftover, and the old 8 GiB default mean no uncompressed cap.
def effective_max_decompressed_bytes(limit: Optional[int]) -> int:
    if limit is None:
        return 0
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return 0
    if value <= 0 or value in (LEGACY_MAX_ARCHIVE_BYTES, LEGACY_MAX_DECOMPRESSED_BYTES):
        return 0
    return value


# Checkbox rows on Exclusions and in the first-run file-type step.
# Only .mb and .spp start checked. .zip is a final package when it is checked.
FILE_TYPE_GROUPS = (
    ("3D", (".mb", ".ztl", ".spp", ".fbx", ".ma")),
    ("2D", (".jpg", ".png", ".psd", ".tga", ".tiff")),
    ("Final packages", (".zip", ".mp4", ".mov")),
)

# Flat order used when saving the allowlist. Follows the grouped rows above.
COMMON_SEARCH_EXTENSIONS = tuple(ext for _label, exts in FILE_TYPE_GROUPS for ext in exts)

# Executable suffixes are never stored as searchable payloads.
_BLOCKED_EXTENSION_TOKENS = frozenset({"exe", "bat", "cmd", "com", "scr", "ps1", "dll", "so", "dylib"})


# Normalize one token to ".ext" or return "" when it is not a payload suffix.
def normalize_extension_token(token: str) -> str:
    text = str(token).strip().lower()
    if not text:
        return ""
    body = text[1:] if text.startswith(".") else text
    if not body or any(not ch.isalnum() for ch in body):
        return ""
    if body in _BLOCKED_EXTENSION_TOKENS:
        return ""
    return "." + body


# Keep Flow's spelling. None means the historical four names. An empty list stays empty.
def normalize_enabled_categories(values) -> list[str]:
    if values is None:
        return list(CANONICAL_CATEGORY_ORDER)
    items = values if isinstance(values, (list, tuple)) else [values]
    found: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item is None:
            continue
        text = " ".join(str(item).strip().split())
        if not text:
            continue
        key = " ".join(text.lower().replace("_", " ").replace("-", " ").split())
        if not key or key in seen:
            continue
        seen.add(key)
        found.append(text)
    return found


# True when Preview should not be limited to a saved Flow selection yet.
# A v20 file, or the untouched four-name default, still means "check everything
# the site reports" the first time the grid is filled.
def categories_follow_historical_default(settings: AppSettings) -> bool:
    if not settings.categories_configured:
        return True
    if settings.first_run_complete:
        return False
    saved = normalize_enabled_categories(settings.enabled_categories)
    return saved == list(CANONICAL_CATEGORY_ORDER)


# True when a saved file already has a destination, a project, and a reviewer.
# References: should_run_first_run().
def settings_look_configured(settings: AppSettings) -> bool:
    has_project = settings.project_id is not None or bool((settings.project_name or "").strip())
    has_output = bool((settings.output_root or "").strip())
    has_reviewer = settings.reviewer_id is not None or bool((settings.reviewer_name or "").strip())
    if has_output and has_project and has_reviewer:
        return True
    if (not settings.demo_mode) and bool((settings.site_url or "").strip()) and has_project and has_reviewer:
        return True
    return False


# Decide whether startup should open the first-run wizard.
# A forced launch (--first-run) always opens it. A finished wizard does not.
# An older configured settings file (no first_run_complete key, but project,
# reviewer, and destination already saved) is an upgrade and is left alone.
# References: ui.run_app(), main.main().
def should_run_first_run(settings: AppSettings, *, forced: bool = False) -> bool:
    if forced:
        return True
    if settings.first_run_complete:
        return False
    if settings_look_configured(settings):
        return False
    return True


# Normalize a stored list or a comma-separated custom field into unique dotted suffixes.
def normalize_allowed_extensions(values) -> list[str]:
    if values is None:
        return []
    items = values if isinstance(values, (list, tuple)) else [values]
    found: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item is None:
            continue
        for part in str(item).replace(";", ",").split(","):
            ext = normalize_extension_token(part)
            if ext and ext not in seen:
                seen.add(ext)
                found.append(ext)
    return found


# Resolve the per-user AppData base parent directory (%LOCALAPPDATA% on Windows, XDG on POSIX).
def _app_data_base_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base)
    # Non-Windows (dev / CI): XDG-style
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg)
    return Path.home() / ".config"


# Resolve the per-user FRIDA AppData directory (%LOCALAPPDATA%/FRIDA on Windows).
def default_app_data_dir() -> Path:
    return _app_data_base_dir() / APP_DATA_DIRNAME


# Resolve the legacy FlowReviewDownloader AppData directory for seamless upgrade migration.
def legacy_app_data_dir() -> Path:
    return _app_data_base_dir() / LEGACY_APP_DATA_DIRNAME


# Non-destructively copy legacy FlowReviewDownloader settings/profile into FRIDA on first run.
# References: load_settings(), legacy_app_data_dir().
def _migrate_legacy_app_data(target_dir: Path, source_dir: Optional[Path] = None) -> bool:
    legacy_dir = source_dir or legacy_app_data_dir()
    target_settings = target_dir / SETTINGS_FILENAME
    legacy_settings = legacy_dir / SETTINGS_FILENAME
    if target_settings.exists() or not legacy_settings.is_file():
        return False
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy_settings, target_settings)
        legacy_profile = legacy_dir / "auth_browser_profile"
        target_profile = target_dir / "auth_browser_profile"
        if legacy_profile.is_dir() and not target_profile.exists():
            try:
                shutil.copytree(legacy_profile, target_profile, dirs_exist_ok=True)
            except Exception as exc:
                log.debug("Could not copy legacy browser profile (non-fatal): %s", exc)
        log.info("Migrated legacy settings from %s to %s", legacy_settings, target_settings)
        return True
    except Exception as exc:
        log.warning("Legacy settings migration skipped: %s", exc)
        return False


# Return the full path to settings.json inside the active AppData directory.
def settings_path(app_data_dir: Optional[Path] = None) -> Path:
    return (app_data_dir or default_app_data_dir()) / SETTINGS_FILENAME


# Load settings.json (migrating legacy FlowReviewDownloader config if needed) and normalize flags.
# References: main.main(), ui.AppController, _migrate_legacy_app_data().
def load_settings(app_data_dir: Optional[Path] = None) -> AppSettings:
    if app_data_dir is None:
        _migrate_legacy_app_data(default_app_data_dir())
    path = settings_path(app_data_dir)
    if not path.exists():
        return AppSettings()
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Corrupt settings file: {path}")
    settings = AppSettings.from_dict(data)
    # Recover cleanly if an older build saved demo_mode=False with auth_method='mock'.
    if not settings.demo_mode and settings.auth_method == "mock":
        settings.auth_method = "script" if settings.script_name.strip() else "session"
    return settings


# Write settings.json atomically using a temporary file + fsync + os.replace.
# References: ui.AppController._save(), ui.AppController.
def save_settings(settings: AppSettings, app_data_dir: Optional[Path] = None) -> Path:
    """Atomic save of non-secret settings."""
    directory = app_data_dir or default_app_data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / SETTINGS_FILENAME
    payload = json.dumps(settings.to_dict(), indent=2, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings_", suffix=".tmp", dir=str(directory))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


# Ensure and return the rotating log directory under AppData.
# References: main._configure_logging().
def logs_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = (app_data_dir or default_app_data_dir()) / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


# Ensure and return the download manifest history directory under AppData.
# References: download_manager.DownloadManager._write_manifest().
def manifests_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = (app_data_dir or default_app_data_dir()) / "manifests"
    path.mkdir(parents=True, exist_ok=True)
    return path


# Ensure and return the temporary staging directory used during downloads and ZIP extraction.
# References: download_manager.DownloadManager.execute().
def staging_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = (app_data_dir or default_app_data_dir()) / "staging"
    path.mkdir(parents=True, exist_ok=True)
    return path


# Ensure and return the isolated Chromium/Edge profile directory used for Autodesk ID login.
# References: autodesk_auth.sign_in_via_browser_window(), ui.AppController._on_sign_out_autodesk().
def auth_browser_profile_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = (app_data_dir or default_app_data_dir()) / "auth_browser_profile"
    path.mkdir(parents=True, exist_ok=True)
    return path


# Save a secret (session token or API key) in the OS keyring, with a 0600 file fallback for headless CI.
# References: ui.AutodeskSignInDialog, ui.AppController._save().
def store_secret(key: str, value: str) -> None:
    """Store a secret in the OS keyring. Falls back to a restricted file only if keyring fails."""
    try:
        import keyring

        keyring.set_password(KEYRING_SERVICE, key, value)
        return
    except Exception:
        pass
    # Restricted fallback for headless CI / unsupported platforms — not for production secrets.
    fallback = default_app_data_dir() / ".secret_store"
    fallback.mkdir(parents=True, exist_ok=True)
    target = fallback / f"{key}.secret"
    fd, tmp = tempfile.mkstemp(dir=str(fallback), prefix=".sec_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(value)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
        os.chmod(target, 0o600)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# Retrieve a stored secret from the FRIDA OS keyring, transparently migrating legacy FlowReviewDownloader secrets.
# References: flow_client.LiveFlowClient.connect(), has_session_token().
def load_secret(key: str) -> Optional[str]:
    try:
        import keyring

        value = keyring.get_password(KEYRING_SERVICE, key)
        if value:
            return value
        legacy_value = keyring.get_password(LEGACY_KEYRING_SERVICE, key)
        if legacy_value:
            # Mirror legacy credential into the FRIDA namespace so future lookups succeed directly.
            try:
                keyring.set_password(KEYRING_SERVICE, key, legacy_value)
            except Exception:
                pass
            return legacy_value
    except Exception:
        pass
    for base_dir in (default_app_data_dir(), legacy_app_data_dir()):
        target = base_dir / ".secret_store" / f"{key}.secret"
        if target.exists():
            return target.read_text(encoding="utf-8")
    return None


# Remove a secret from both the FRIDA and legacy OS keyring namespaces plus fallback files.
# References: clear_session_token().
def delete_secret(key: str) -> None:
    try:
        import keyring

        for service in (KEYRING_SERVICE, LEGACY_KEYRING_SERVICE):
            try:
                keyring.delete_password(service, key)
            except Exception:
                pass
    except Exception:
        pass
    for base_dir in (default_app_data_dir(), legacy_app_data_dir()):
        target = base_dir / ".secret_store" / f"{key}.secret"
        if target.exists():
            try:
                target.unlink()
            except OSError:
                pass


# Normalize a Flow site URL to scheme://netloc so secret lookup keys match regardless of trailing paths.
def _canonical_site_key(site_url: str) -> str:
    raw = (site_url or "").strip().rstrip("/")
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return raw


# Build the keyring key name for a Flow Script API key.
def script_api_key_secret_name(site_url: str, script_name: str) -> str:
    return f"script_api_key::{_canonical_site_key(site_url)}::{script_name}"


# Build the keyring key name for a legacy Flow user password.
def user_password_secret_name(site_url: str, user_login: str) -> str:
    return f"user_password::{_canonical_site_key(site_url)}::{user_login}"


# Build the keyring key name for an Autodesk ID Flow session token.
def session_token_secret_name(site_url: str) -> str:
    return f"session_token::{_canonical_site_key(site_url)}"


# Return True if a saved Flow session token currently exists for site_url.
# References: ui.AppController._refresh_session_status(), ui.AppController.
def has_session_token(site_url: str) -> bool:
    site = _canonical_site_key(site_url)
    if not site:
        return False
    return bool(load_secret(session_token_secret_name(site)))


# Delete any saved Flow session token for site_url (used on Sign Out and token expiry).
def clear_session_token(site_url: str) -> None:
    site = _canonical_site_key(site_url)
    if not site:
        return
    delete_secret(session_token_secret_name(site))
