#!/usr/bin/env bash
set -euo pipefail

# Build isolado: não instala pacotes no Python global do container.
PYTHON_BIN="${PYTHON_BIN:-python}"
VENV_DIR=".venv"
export PLAYWRIGHT_BROWSERS_PATH="/tmp/pa-hunter-playwright"
export PLAYWRIGHT_SKIP_BROWSER_GC=1

echo "[PA Hunter] Python do ambiente base:"
"$PYTHON_BIN" --version

"$PYTHON_BIN" -m venv "$VENV_DIR"
"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/python" -m pip install --no-cache-dir -r requirements.txt

mkdir -p "$PLAYWRIGHT_BROWSERS_PATH"
"$VENV_DIR/bin/python" -m playwright install chromium

"$VENV_DIR/bin/python" - <<'PY'
import os
from pathlib import Path
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    executable = Path(p.chromium.executable_path)
    print(f"[PA Hunter] Chromium esperado: {executable}")
    if not executable.is_file():
        raise SystemExit("ERRO: Chromium não foi instalado no caminho esperado.")
print("[PA Hunter] Ambiente virtual e Chromium preparados com sucesso.")
PY
