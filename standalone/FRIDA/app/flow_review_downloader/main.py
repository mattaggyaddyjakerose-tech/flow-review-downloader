"""CLI and desktop application entry point for FRIDA (Flow Review Item Download Assistant).

Purpose:
    Configures rotating file and console logging, parses CLI flags (`--demo`,
    `--diagnose`, `--app-data`), loads saved settings, and either prints a
    read-only Flow diagnostic report or launches the Tkinter desktop GUI.

Connections:
    - Called by `__main__.py` (via `python -m flow_review_downloader`) and
      Windows `launch.bat` wrappers.
    - Reads/writes configuration via `settings.py`.
    - Creates live or mock Flow clients via `flow_client.py`.
    - Starts the graphical interface via `ui.run_app()`.
"""

from __future__ import annotations

import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import APP_FULL_NAME


# Initialize rotating log files under AppData/logs and stderr warning output.
# References: settings.default_app_data_dir(), settings.logs_dir().
def _configure_logging(app_data_dir: Path | None = None) -> Path:
    from .settings import default_app_data_dir, logs_dir

    log_directory = logs_dir(app_data_dir or default_app_data_dir())
    log_path = log_directory / "frida.log"

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # Attach a rotating file handler once so repeated main() calls do not duplicate logs.
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        fh = RotatingFileHandler(
            log_path, maxBytes=1_000_000, backupCount=5, encoding="utf-8"
        )
        fh.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )
        root.addHandler(fh)
    # Attach a stderr handler for WARNING+ messages when run from a console.
    if not any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler)
        for h in root.handlers
    ):
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(logging.WARNING)
        sh.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        root.addHandler(sh)
    return log_path


# Parse command-line arguments, handle --diagnose mode, or launch the Tkinter UI.
# References: settings.load_settings(), flow_client.create_client(), ui.run_app().
def main(argv: list[str] | None = None) -> int:
    # Define supported CLI switches for demo testing, schema diagnosis, and portable data dirs.
    parser = argparse.ArgumentParser(description=APP_FULL_NAME)
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Force demo/mock mode for this session",
    )
    parser.add_argument(
        "--first-run",
        action="store_true",
        help="Open the first-run setup wizard even when settings already exist",
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="Print read-only schema/project diagnostics and exit",
    )
    parser.add_argument(
        "--app-data",
        type=str,
        default="",
        help="Override application data directory (tests / portable)",
    )
    args = parser.parse_args(argv)

    # Set up logging first so any early settings or auth issues are captured on disk.
    app_data = Path(args.app_data) if args.app_data else None
    log_path = _configure_logging(app_data)
    logging.getLogger(__name__).info("Starting %s; log=%s", APP_FULL_NAME, log_path)

    from .settings import load_settings, save_settings
    from .flow_client import create_client

    # Load persisted settings and honor --demo override if requested.
    settings = load_settings(app_data)
    if args.demo:
        settings.demo_mode = True
        settings.auth_method = "mock"

    # Headless read-only diagnostic mode: verify connection, projects, and Flow schema.
    if args.diagnose:
        client = create_client(settings)
        try:
            client.connect()
            diag = client.discover_schema()
        except Exception as exc:
            print(f"Diagnostics failed: {exc}", file=sys.stderr)
            return 1
        print(f"Site: {diag.site_url}")
        print(f"Authenticated: {diag.authenticated}")
        print(f"Reviewer: {diag.reviewer}")
        print(f"Projects ({len(diag.projects)}):")
        for p in diag.projects:
            print(f"  - {p.name} [id={p.id}]")
        print(f"Queue mapping OK: {diag.queue_mapping_ok}")
        print("Notes:")
        for n in diag.notes:
            print(f"  - {n}")
        return 0

    # Persist demo flag if forced from CLI so the Settings dialog reflects the active mode.
    if args.demo:
        save_settings(settings, app_data)

    # Launch the desktop Tkinter interface (blocks until main window closes).
    # --first-run opens the setup wizard. A fresh settings file opens it too.
    from .ui import run_app

    run_app(app_data_dir=app_data, force_first_run=bool(args.first_run))
    return 0


# Allow running `python flow_review_downloader/main.py` directly when needed.
if __name__ == "__main__":
    raise SystemExit(main())
