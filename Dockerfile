FROM python:3.12-slim

# Playwright 1.65+ precisa de libatomic.so.1 para iniciar o driver Node.js.
# Instalar antes de executar "playwright install".
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    BOT_DATA_DIR=/home/discloud \
    PLAYWRIGHT_SKIP_BROWSER_GC=1

RUN useradd --create-home --uid 1000 botuser \
    && mkdir -p /app /home/discloud/database /home/discloud/logs \
    && chown -R 1000:1000 /app /home/discloud

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium \
    && python -c "from playwright.sync_api import sync_playwright; import os; p=sync_playwright().start(); exe=p.chromium.executable_path; print('Playwright Chromium:', exe); assert os.path.isfile(exe), 'Chromium não foi instalado no caminho esperado'; p.stop()"

COPY --chown=1000:1000 . /app
RUN chown -R 1000:1000 /app /home/discloud /ms-playwright

USER 1000:1000

CMD ["python", "main.py"]
