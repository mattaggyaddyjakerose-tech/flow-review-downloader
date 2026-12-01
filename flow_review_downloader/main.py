"""Entry point for Flow Review Downloader."""

from __future__ import annotations

import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def _configure_logging(app_data_dir: Path | None = None) -> Path:
    from .settings import default_app_data_dir, logs_dir

    log_directory = logs_dir(app_data_dir or default_app_data_dir())
    log_path = log_directory / "flow_review_downloader.log"

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # Avoid duplicate handlers on re-entry
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        fh = RotatingFileHandler(
            log_path, maxBytes=1_000_000, backupCount=5, encoding="utf-8"
        )
        fh.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )
        root.addHandler(fh)
    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler) for h in root.handlers):
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(logging.WARNING)
        sh.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        root.addHandler(sh)
    return log_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Autodesk Flow Daily Review Downloader")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Force demo/mock mode for this session",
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

    app_data = Path(args.app_data) if args.app_data else None
    log_path = _configure_logging(app_data)
    logging.getLogger(__name__).info("Starting Flow Review Downloader; log=%s", log_path)

    from .settings import load_settings, save_settings
    from .flow_client import create_client

    settings = load_settings(app_data)
    if args.demo:
        settings.demo_mode = True
        settings.auth_method = "mock"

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

    # Persist demo flag if forced from CLI so UI matches
    if args.demo:
        save_settings(settings, app_data)

    from .ui import run_app

    run_app(app_data_dir=app_data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
