"""Module entry point enabling `python -m flow_review_downloader`.

Purpose:
    Forwards package execution directly to `main.main()`.

Connections:
    - Invoked by `launch.bat`, `standalone/FlowReviewDownloader/app/launch.bat`,
      the Windows Desktop shortcut, and developer CLI commands.
    - Delegates startup, CLI parsing, and Tkinter UI launch to `main.py`.
"""

# Delegate package execution to flow_review_downloader.main.main().
from .main import main

raise SystemExit(main())
