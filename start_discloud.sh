#!/usr/bin/env bash
set -euo pipefail

export PLAYWRIGHT_BROWSERS_PATH="/home/discloud/.cache/ms-playwright"
export PLAYWRIGHT_SKIP_BROWSER_GC=1
export BOT_DATA_DIR="/home/discloud"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "[PA Hunter] ERRO: .venv/bin/python não existe. O BUILD não preparou o ambiente."
  exit 1
fi

echo "[PA Hunter] Inicializando com o interpretador do ambiente virtual:"
.venv/bin/python --version
.venv/bin/python - <<'PY'
import os
import sys
from playwright.sync_api import sync_playwright

print(f"[PA Hunter] Interpretador: {sys.executable}")
print(f"[PA Hunter] PLAYWRIGHT_BROWSERS_PATH: {os.environ['PLAYWRIGHT_BROWSERS_PATH']}")
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
    browser.close()
print("[PA Hunter] Pré-verificação do Chromium concluída.")
PY

exec .venv/bin/python main.py
