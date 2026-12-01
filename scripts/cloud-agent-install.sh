#!/usr/bin/env bash
# Idempotent Cloud Agent install for Flow Review Downloader.
set -euo pipefail

[ ! -d '/agent/repos/tmp-d09a50f81a1c309b' ] || cd '/agent/repos/tmp-d09a50f81a1c309b' || exit $?

sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  python3 python3-pip python3-venv python3-dev python3-tk

python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -r requirements.txt
.venv/bin/python -c "import tkinter, shotgun_api3, keyring, flow_review_downloader; print('install-ok', flow_review_downloader.__version__)"
