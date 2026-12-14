#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
python_bin="${PYTHON:-python3}"
"$python_bin" - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit('Python 3.10 or newer is required.')
try:
    import tkinter
except ImportError:
    raise SystemExit('Install your distribution\'s Python tkinter package first.')
PY
# Reuse host DBus/GTK bindings without changing SteamOS or system Python.
"$python_bin" -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
printf '\nInstalled. Run ./launch.sh (Steam Deck Desktop Mode).\n'
