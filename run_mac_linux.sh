#!/usr/bin/env bash
# One-click setup + end-to-end demo for macOS / Linux (no Docker needed)
set -e
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/src" PYTHONUTF8=1
[ -x .venv/bin/python ] || python3 -m venv .venv
source .venv/bin/activate
python -m pip install -q -r requirements-dev.lock
python -m pytest -q
python -m vasafe demo
(open out/report.html 2>/dev/null || xdg-open out/report.html 2>/dev/null || echo "Open out/report.html in your browser")
