#!/bin/bash
# Double-click to run DZync. First launch sets everything up (takes a minute).
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "ffmpeg is not installed."
  if command -v brew >/dev/null 2>&1; then
    echo "Installing it with Homebrew…"; brew install ffmpeg || { read -p "Press Enter to close"; exit 1; }
  else
    echo "Install Homebrew from https://brew.sh, then run:  brew install ffmpeg"
    read -p "Press Enter to close"; exit 1
  fi
fi

PY=python3
if command -v brew >/dev/null 2>&1 && [ -x "$(brew --prefix)/bin/python3" ]; then PY="$(brew --prefix)/bin/python3"; fi

if [ ! -x ".venv/bin/python" ]; then
  echo "First run: setting up DZync…"
  "$PY" -m venv .venv || { echo "Python 3 is needed:  brew install python"; read -p "Press Enter to close"; exit 1; }
  .venv/bin/pip install --upgrade pip >/dev/null
  .venv/bin/pip install -r requirements.txt || { read -p "Setup failed. Press Enter to close"; exit 1; }
fi

.venv/bin/python app.py "$@"
