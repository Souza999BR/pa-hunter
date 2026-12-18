"""Process entry point for the Telegram bot."""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from autenticacao import require_encryption_key
from config import Settings
from database import Database
from telegram_bot import build_application


def load_env_file(project_dir: Path) -> None:
    """Load simple KEY=VALUE entries from .env without overriding OS variables."""
    env_path = project_dir / ".env"
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        logging.exception("Não foi possível ler o arquivo .env.")
        return

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or key in os.environ:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"\\\"", "'"}:
            value = value[1:-1]
        os.environ[key] = value


class EvenHourClearFileHandler(logging.FileHandler):
    """Keeps bot.log in place and clears it at fixed even-hour boundaries."""

    def clear_file(self) -> None:
        self.acquire()
        try:
            if self.stream:
                self.flush()
                self.stream.close()
                self.stream = None
            # Trunca o arquivo mantendo o mesmo caminho e depois reabre em append.
            with open(self.baseFilename, "w", encoding=self.encoding or "utf-8"):
                pass
            self.stream = self._open()
        finally:
            self.release()


def _next_even_hour(now: datetime) -> datetime:
    target = now.replace(minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(hours=1)
    if target.hour % 2:
        target += timedelta(hours=1)
    return target


def _log_clear_scheduler(handler: EvenHourClearFileHandler, timezone: ZoneInfo) -> None:
    last_cleared: str | None = None
    while True:
        now = datetime.now(timezone)
        boundary = now.replace(minute=0, second=0, microsecond=0)
        if boundary.hour % 2 == 0 and now.minute == 0 and now.second == 0:
            key = boundary.isoformat()
            if key != last_cleared:
                try:
                    handler.clear_file()
                    last_cleared = key
                    logging.getLogger(__name__).info(
                        "Arquivo logs/bot.log limpo no horário programado (%s).",
                        boundary.strftime("%H:%M"),
                    )
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Falha ao limpar logs/bot.log no horário programado."
                    )
        next_boundary = _next_even_hour(datetime.now(timezone))
        delay = max(0.2, min(1.0, (next_boundary - datetime.now(timezone)).total_seconds()))
        time.sleep(delay)


def configure_logging(settings: Settings) -> EvenHourClearFileHandler:
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = EvenHourClearFileHandler(
        settings.log_dir / "bot.log",
        mode="a",
        encoding="utf-8",
        delay=False,
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(), file_handler],
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    return file_handler


def main() -> None:
    project_dir = Path(__file__).resolve().parent
    load_env_file(project_dir)
    settings = Settings.from_env()
    settings.validate_for_startup()
    require_encryption_key(settings.credentials_encryption_key)
    file_handler = configure_logging(settings)

    threading.Thread(
        target=_log_clear_scheduler,
        args=(file_handler, settings.timezone),
        name="log-clear-scheduler",
        daemon=True,
    ).start()

    if not settings.admin_ids:
        logging.warning(
            "ADMIN_IDS está vazio. O bot aceita /meuid para concluir a configuração inicial."
        )

    database = Database(settings.database_path)
    database.initialize()
    app = build_application(settings, database)
    app.run_polling(
        allowed_updates=["message", "callback_query"],
        drop_pending_updates=False,
    )


if __name__ == "__main__":
    main()
