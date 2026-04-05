#!/usr/bin/env bash
set -euo pipefail

# Build a one-file binary on Linux with PyInstaller.
# Requires Python with Tk and system Tk libraries installed.

PY=${PY:-python3}

$PY -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install "pyinstaller>=6,<7"

pyinstaller --onefile --noconsole --name ffmpeg-join-gui ffmpeg_join_ui.py

echo "Done. Binary at dist/ffmpeg-join-gui"
