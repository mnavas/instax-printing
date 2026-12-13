#!/usr/bin/env bash
# Launch instax-printing. Builds .venv on first run, rebuilds it if a system
# Python upgrade broke it, and reinstalls deps only when requirements.txt changes.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

STAMP=.venv/.requirements-installed
if ! .venv/bin/python -c "import PyQt6.QtWidgets, cv2, PIL" >/dev/null 2>&1; then
    command -v notify-send >/dev/null && notify-send -i io.github.mnavas.InstaxPrinting \
        "instax-printing" "Setting up the Python environment (one-time, about a minute)…" || true
    ./setup-venv.sh
elif [ requirements.txt -nt "$STAMP" ]; then
    .venv/bin/pip install -q -r requirements.txt && touch "$STAMP"
fi

exec .venv/bin/python main.py "$@"
