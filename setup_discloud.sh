#!/usr/bin/env bash
set -euo pipefail

# Use o Python selecionado por VERSION=3.11 no discloud.config.
PYTHON_BIN="${PYTHON_BIN:-python}"
VENV_DIR=".venv"
export PLAYWRIGHT_BROWSERS_PATH="/home/discloud/.cache/ms-playwright"
export PLAYWRIGHT_SKIP_BROWSER_GC=1

echo "[PA Hunter] Python base selecionado pelo Discloud:"
"$PYTHON_BIN" --version

# O APT=puppeteer do Discloud instala as bibliotecas compartilhadas do Linux
# exigidas pelo Chromium (incluindo libglib2.0-0).
mkdir -p "$PLAYWRIGHT_BROWSERS_PATH" /home/discloud/database /home/discloud/logs

"$PYTHON_BIN" -m venv "$VENV_DIR"
"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/python" -m pip install --no-cache-dir -r requirements.txt

"$VENV_DIR/bin/python" -m playwright install --with-deps chromium

# Valida a inicialização real, não apenas a existência do executável.
# Assim, bibliotecas Linux ausentes fazem o BUILD falhar em vez de
# deixar a aplicação reiniciar continuamente em produção.
"$VENV_DIR/bin/python" - <<'PY'
import os
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

print(f"[PA Hunter] Python do bot: {sys.executable}")
print(f"[PA Hunter] Playwright: {__import__('playwright').__file__}")
print(f"[PA Hunter] PLAYWRIGHT_BROWSERS_PATH: {os.environ['PLAYWRIGHT_BROWSERS_PATH']}")

with sync_playwright() as p:
    executable = Path(p.chromium.executable_path)
    print(f"[PA Hunter] Chromium esperado: {executable}")
    if not executable.is_file():
        raise SystemExit("ERRO: Chromium não foi instalado no caminho esperado.")
    browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
    browser.close()

print("[PA Hunter] Chromium abriu e fechou corretamente. BUILD validado.")
PY
