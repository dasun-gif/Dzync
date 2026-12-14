#!/bin/bash
# Optional: build a double-clickable "DZync.app" in ./dist (needs the .venv from the first run).
set -e
cd "$(dirname "$0")"
.venv/bin/pip install pyinstaller
.venv/bin/pyinstaller --noconfirm --windowed --name "DZync" app.py
echo "Done: dist/DZync.app  (drag it to Applications). ffmpeg from Homebrew is still required."
