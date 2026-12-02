#!/usr/bin/env bash
# Setup script for Seconded
# Creates a Python venv and installs deps. Models download on first run
# (HuggingFace cache) — see README for choosing ASR/summary models.
set -euo pipefail

cd "$(dirname "$0")"

VENV="${VENV:-.venv}"

# Find a usable interpreter: prefer 3.12/3.13, fall back to any python3 >= 3.10
pick_python() {
    for cand in python3.12 python3.13 python3.11 python3.10 python3; do
        if command -v "$cand" >/dev/null 2>&1; then
            if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
                echo "$cand"; return 0
            fi
        fi
    done
    return 1
}

# A half-created or stale venv (moved machine, removed interpreter) fails
# later with a confusing "bad interpreter" — detect and offer to recreate.
if [ -d "$VENV" ]; then
    if ! "$VENV/bin/python" -c '' >/dev/null 2>&1; then
        echo "Existing $VENV/ is broken (interpreter missing or venv moved)."
        echo "Remove it and re-run:  rm -rf $VENV && ./setup.sh"
        exit 1
    fi
    echo "Using existing virtualenv at $VENV/"
else
    PY=$(pick_python) || {
        echo "ERROR: no Python >= 3.10 found. Install one first:"
        echo "  macOS:  brew install python@3.12"
        echo "  Debian: sudo apt install python3-venv python3-pip"
        echo "  or see https://www.python.org/downloads/"
        exit 1
    }
    echo "Creating virtual environment at $VENV (using $PY)..."
    "$PY" -m venv "$VENV"
fi

echo "Installing dependencies (several GB with torch — be patient)..."
"$VENV/bin/pip" install --upgrade pip
"$VENV/bin/pip" install -r requirements.txt

echo ""
echo "Setup complete."
echo "Quick test:  ./$VENV/bin/python server.py --file samples/sample_meeting_mixed.wav"
echo "Run server:  ./$VENV/bin/python server.py --https-port 8766"
echo "  then open http://localhost:8765  (mic capture: the printed https:// URL)"
echo "Model choice: --asr-backend/--asr-model/--summary-url/--summary-model"
echo "              (see README 'Choosing models')"
