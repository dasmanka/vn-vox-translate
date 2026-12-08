#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PORT="${VNVOX_PORT:-17420}"
HOST="${VNVOX_HOST:-127.0.0.1}"
URL="http://${HOST}:${PORT}"
VENV_DIR="${SCRIPT_DIR}/.venv"
STAMP_FILE="${VENV_DIR}/.deps_installed_v1"

if command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
    PYTHON_BIN="python"
else
    echo "[ERROR] Python 3.10+ is required. Install python3 via your package manager."
    exit 1
fi

if [ ! -x "${VENV_DIR}/bin/python" ]; then
    echo "[VN-Vox] Creating portable virtual environment..."
    "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

VENV_PY="${VENV_DIR}/bin/python"

if [ ! -f "$STAMP_FILE" ]; then
    echo "[VN-Vox] Installing dependencies into .venv (first launch only)..."
    "$VENV_PY" -m pip install --upgrade pip --quiet
    "$VENV_PY" -m pip install -r "${SCRIPT_DIR}/requirements.txt"
    echo "installed" > "$STAMP_FILE"
fi

echo "============================================================"
echo "  VN-Vox & Translate starting on ${URL}"
echo "  Works on Linux Desktop & Steam Deck (Desktop Mode)"
echo "  Press Ctrl+C to stop."
echo "============================================================"

exec "$VENV_PY" -m vnvox --host "$HOST" --port "$PORT" --open-browser
