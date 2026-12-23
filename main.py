"""Process entry point for the Discloud Telegram bot."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from autenticacao import require_encryption_key
from config import Settings
from database import Database
from telegram_bot import build_application


def configure_logging(settings: Settings) -> None:
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        settings.log_dir / "bot.log",
        maxBytes=4_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(), file_handler],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)


def main() -> None:
    settings = Settings.from_env()
    settings.validate_for_startup()
    require_encryption_key(settings.credentials_encryption_key)
    configure_logging(settings)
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
