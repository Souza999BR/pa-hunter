FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    BOT_DATA_DIR=/home/discloud \
    PLAYWRIGHT_SKIP_BROWSER_GC=1

RUN useradd --create-home --uid 1000 botuser \
    && mkdir -p /app /home/discloud/database /home/discloud/logs \
    && chown -R 1000:1000 /app /home/discloud

WORKDIR /app

# Instalar libatomic1 antes de iniciar o driver Node.js do Playwright.
# Esta biblioteca está ausente na imagem python:3.12-slim.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium

COPY --chown=1000:1000 . /app
RUN chown -R 1000:1000 /app /home/discloud /ms-playwright

USER 1000:1000

CMD ["python", "main.py"]
