"""Persistent application settings and OS-keyring secret management.

Purpose:
    Defines `AppSettings` and `QueueMapping`, persists non-secret configuration
    atomically to `%LOCALAPPDATA%/FlowReviewDownloader/settings.json` (or XDG
    config on Linux/macOS), manages AppData subdirectories (`logs`, `manifests`,
    `staging`, `auth_browser_profile`), and stores/loads/deletes sensitive
    credentials (Flow session tokens, Script API keys) via the OS keyring.

Connections:
    - Read at startup by `main.py` and edited by `ui.SettingsDialog`.
    - Consumed by `flow_client.py`, `review_query.py`, `download_manager.py`,
      and `autodesk_auth.py`.
    - Imports default category aliases from `filters.py` and app directory
      constants from `__init__.py`.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from . import APP_DATA_DIRNAME, APP_NAME
from .filters import DEFAULT_CATEGORY_ALIASES


# Filenames and OS-keyring service identifier shared across secret helpers.
SETTINGS_FILENAME = "settings.json"
KEYRING_SERVICE = "FlowReviewDownloader"


# Configurable ShotGrid/Flow queue schema fields verified against Flow Create.
# References: flow_client.LiveFlowClient.find_review_sources(), ui.SettingsDialog.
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
# References: load_settings(), save_settings(), ui.SettingsDialog.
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
    max_archive_bytes: int = 2 * 1024 * 1024 * 1024  # 2 GiB
    max_archive_members: int = 5000
    max_decompressed_bytes: int = 8 * 1024 * 1024 * 1024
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
        return settings


# Resolve the per-user AppData directory (%LOCALAPPDATA%/FlowReviewDownloader on Windows).
def default_app_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_DATA_DIRNAME
    # Non-Windows (dev / CI): XDG-style
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / APP_DATA_DIRNAME
    return Path.home() / ".config" / APP_DATA_DIRNAME


# Return the full path to settings.json inside the active AppData directory.
def settings_path(app_data_dir: Optional[Path] = None) -> Path:
    return (app_data_dir or default_app_data_dir()) / SETTINGS_FILENAME


# Load settings.json (returning defaults if absent) and normalize legacy demo/live flags.
# References: main.main(), ui.AppController.
def load_settings(app_data_dir: Optional[Path] = None) -> AppSettings:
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
# References: ui.SettingsDialog._save(), ui.AppController.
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
# References: autodesk_auth.sign_in_via_browser_window(), ui.SettingsDialog._on_sign_out_autodesk().
def auth_browser_profile_dir(app_data_dir: Optional[Path] = None) -> Path:
    path = (app_data_dir or default_app_data_dir()) / "auth_browser_profile"
    path.mkdir(parents=True, exist_ok=True)
    return path


# Save a secret (session token or API key) in the OS keyring, with a 0600 file fallback for headless CI.
# References: ui.AutodeskSignInDialog, ui.SettingsDialog._save().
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


# Retrieve a stored secret from the OS keyring (or restricted fallback file).
# References: flow_client.LiveFlowClient.connect(), has_session_token().
def load_secret(key: str) -> Optional[str]:
    try:
        import keyring

        value = keyring.get_password(KEYRING_SERVICE, key)
        if value:
            return value
    except Exception:
        pass
    target = default_app_data_dir() / ".secret_store" / f"{key}.secret"
    if target.exists():
        return target.read_text(encoding="utf-8")
    return None


# Remove a secret from both the OS keyring and any restricted fallback file.
# References: clear_session_token().
def delete_secret(key: str) -> None:
    try:
        import keyring

        try:
            keyring.delete_password(KEYRING_SERVICE, key)
        except keyring.errors.PasswordDeleteError:
            pass
    except Exception:
        pass
    target = default_app_data_dir() / ".secret_store" / f"{key}.secret"
    if target.exists():
        target.unlink()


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
# References: ui.SettingsDialog._refresh_session_status(), ui.AppController.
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
