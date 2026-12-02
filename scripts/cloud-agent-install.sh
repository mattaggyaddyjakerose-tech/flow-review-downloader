#!/usr/bin/env bash
# ==============================================================================
# FRIDA (Flow Review Item Download Assistant) - Linux Cloud Agent Environment Bootstrap
# Purpose:
#   Idempotently installs Python 3 + Tkinter system packages, builds .venv,
#   installs pinned dependencies from requirements.txt, and smoke-tests imports.
# Connections:
#   - Reads requirements.txt and imports flow_review_downloader to verify setup.
#   - Enables running pytest and packaging Windows standalone releases on Linux.
# ==============================================================================
set -euo pipefail

# Switch into the workspace repository if present.
[ ! -d '/agent/repos/tmp-d09a50f81a1c309b' ] || cd '/agent/repos/tmp-d09a50f81a1c309b' || exit $?

# Install Python 3 runtime, pip, venv, and Tk bindings required by the desktop GUI and tests.
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  python3 python3-pip python3-venv python3-dev python3-tk

# Create or refresh .venv, install pinned requirements, and verify package imports.
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -r requirements.txt
.venv/bin/python -c "import tkinter, shotgun_api3, keyring, flow_review_downloader; print('install-ok', flow_review_downloader.__version__)"
