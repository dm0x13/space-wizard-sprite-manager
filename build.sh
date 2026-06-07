#!/usr/bin/env bash
# Build the Space Wizard Sprite Manager standalone app (macOS / Linux).
# Mirrors build.ps1. Produces dist/sprite-manager/ via PyInstaller.
set -euo pipefail

cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
VENV=".venv"

if [ ! -d "$VENV" ]; then
  echo "==> Creating venv..."
  "$PY" -m venv "$VENV"
fi

VENV_PY="$VENV/bin/python"

echo "==> Installing project + build deps..."
"$VENV_PY" -m pip install --upgrade pip >/dev/null
"$VENV_PY" -m pip install -e ".[dev]"

echo "==> Building (one-folder, --clean --noconfirm)..."
"$VENV_PY" -m PyInstaller sprite-manager.spec --noconfirm --clean

echo "==> Build succeeded."
echo "Output: $(pwd)/dist/sprite-manager/"
