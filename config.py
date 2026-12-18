"""Environment-backed settings for the Telegram bot."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


PROJECT_DIR = Path(__file__).resolve().parent


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "sim", "on"}


def _admin_ids(value: str | None) -> frozenset[int]:
    parsed: set[int] = set()
    for item in (value or "").split(","):
        item = item.strip()
        if item:
            try:
                parsed.add(int(item))
            except ValueError as exc:
                raise ValueError("ADMIN_IDS deve conter apenas IDs numéricos separados por vírgula.") from exc
    return frozenset(parsed)


@dataclass(frozen=True)
class Settings:
    telegram_token: str
    admin_ids: frozenset[int]
    credentials_encryption_key: str
    data_dir: Path
    timezone: ZoneInfo
    real_operations_enabled: bool
    game_api_url: str
    game_login_url: str
    game_url: str
    result_poll_seconds: int = 15
    runner_poll_seconds: int = 2
    api_timeout_seconds: int = 10
    default_start_time: str = "08:00"
    default_end_time: str = "22:59"
    strategy_reset_hours: int = 2
    default_stop_win_percent: str = "10"
    default_stop_loss_percent: str = "5"
    default_confidence: str = "65"
    payout_net_multiplier: str = "0.92"
    strategy_window: int = 60
    min_occurrences: int = 3
    min_tie_occurrences: int = 2
    max_continuity: int = 4

    @property
    def database_path(self) -> Path:
        return self.data_dir / "database" / "bot.db"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(os.getenv("BOT_DATA_DIR", str(PROJECT_DIR))).expanduser().resolve()
        timezone_name = os.getenv("BOT_TIMEZONE", "America/Sao_Paulo").strip()
        return cls(
            telegram_token=os.getenv("TELEGRAM_BOT_TOKEN", "8507335289:AAFtA-i6dEjHyORqTECpyZbMcZzsSUefZzs").strip(),
            admin_ids=_admin_ids(os.getenv("ADMIN_IDS", "1145330816")),
            credentials_encryption_key=os.getenv("CREDENTIALS_ENCRYPTION_KEY", "Gr2QFAwn-kr7NKo8eRbh2KL7d6QtnWxIMRz3ynVJI9k=").strip(),
            data_dir=data_dir,
            timezone=ZoneInfo(timezone_name),
            real_operations_enabled=_truthy(os.getenv("ENABLE_REAL_OPERATIONS","true")),
            game_api_url=os.getenv(
                "GAME_API_URL",
                "https://admin.pa3333.com/api/game/get_game?lang=pt",
            ).strip(),
            game_login_url=os.getenv(
                "GAME_LOGIN_URL",
                "https://www.pa3333.com/pages/my/login",
            ).strip(),
            game_url=os.getenv("GAME_URL", "https://www.pa3333.com/?cur=game").strip(),
            result_poll_seconds=max(10, int(os.getenv("RESULT_POLL_SECONDS", "15"))),
            runner_poll_seconds=max(1, int(os.getenv("RUNNER_POLL_SECONDS", "2"))),
            api_timeout_seconds=max(3, int(os.getenv("API_TIMEOUT_SECONDS", "10"))),
            strategy_reset_hours=max(1, int(os.getenv("STRATEGY_RESET_HOURS", "2"))),
        )

    def validate_for_startup(self) -> None:
        problems = []
        if not self.telegram_token:
            problems.append("TELEGRAM_BOT_TOKEN não foi configurado.")
        if not self.credentials_encryption_key:
            problems.append("CREDENTIALS_ENCRYPTION_KEY não foi configurada.")
        if problems:
            raise RuntimeError("Configuração incompleta: " + " ".join(problems))
