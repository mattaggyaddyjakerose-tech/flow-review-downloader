"""Autodesk Flow Production Tracking — Daily Review Downloader.

Purpose:
    Package metadata and shared application constants (version string, display
    title, and AppData directory name).

Connections:
    - Imported by `main.py`, `settings.py`, `ui.py`, and `autodesk_auth.py` so
      every window title, log path, and config folder uses the same app identity.
"""

# Package-wide release version and canonical names referenced across the app.
__version__ = "1.0.7"
APP_NAME = "Flow Review Downloader"
APP_DATA_DIRNAME = "FlowReviewDownloader"
