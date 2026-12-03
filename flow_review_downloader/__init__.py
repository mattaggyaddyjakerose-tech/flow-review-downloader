"""FRIDA (Flow Review Item Download Assistant) — package metadata and constants.

Purpose:
    Centralizes the application version string, FRIDA branding constants, and
    current + legacy AppData directory names for seamless upgrades from earlier
    Flow Review Downloader builds.

Connections:
    - Imported by `main.py`, `settings.py`, `ui.py`, and `autodesk_auth.py` so
      every window title, log path, keyring namespace, and config folder uses
      the same FRIDA identity.
"""

# Package-wide release version and canonical FRIDA identifiers referenced across the app.
__version__ = "1.0.11"
APP_NAME = "FRIDA"
APP_FULL_NAME = "FRIDA — Flow Review Item Download Assistant"
APP_DATA_DIRNAME = "FRIDA"
LEGACY_APP_DATA_DIRNAME = "FlowReviewDownloader"
