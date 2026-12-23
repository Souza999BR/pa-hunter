"""SQLite persistence for users, game results, daily limits, and history."""

from __future__ import annotations

import json
import os
import sqlite3
from decimal import Decimal
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


USER_FIELDS = {
    "status",
    "previous_status",
    "approved_at",
    "approved_by",
    "access_code_hash",
    "access_code_expires",
    "platform_login_enc",
    "platform_password_enc",
    "starting_bank",
    "stop_win_percent",
    "stop_loss_percent",
    "martingale_enabled",
    "martingale_multiplier",
    "auto_start_time",
    "auto_enabled",
    "auto_scheduled",
}


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=20)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 20000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA secure_delete = ON")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'approved', 'active', 'blocked')),
                    previous_status TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    approved_at TEXT,
                    approved_by INTEGER,
                    access_code_hash TEXT,
                    access_code_expires TEXT,
                    platform_login_enc TEXT,
                    platform_password_enc TEXT,
                    starting_bank TEXT,
                    stop_win_percent TEXT NOT NULL DEFAULT '10',
                    stop_loss_percent TEXT NOT NULL DEFAULT '5',
                    martingale_enabled INTEGER NOT NULL DEFAULT 0,
                    martingale_multiplier TEXT NOT NULL DEFAULT '1.0',
                    auto_start_time TEXT NOT NULL DEFAULT '08:00',
                    auto_enabled INTEGER NOT NULL DEFAULT 0,
                    auto_scheduled INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS game_results (
                    result_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    external_key TEXT NOT NULL UNIQUE,
                    result_number INTEGER NOT NULL CHECK (result_number BETWEEN 1 AND 12),
                    result_color TEXT NOT NULL CHECK (result_color IN ('AZUL', 'VERMELHO')),
                    result_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_states (
                    user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                    day_key TEXT NOT NULL,
                    starting_bank TEXT NOT NULL,
                    result TEXT NOT NULL DEFAULT '0',
                    stop_reason TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, day_key)
                );

                -- Mantém somente o acumulado do período atual por usuário.
                -- O histórico completo continua nas tabelas operations/game_results.
                CREATE TABLE IF NOT EXISTS period_states (
                    user_id INTEGER PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
                    period_key TEXT NOT NULL,
                    result TEXT NOT NULL DEFAULT '0',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS operations (
                    operation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                    source_result_id INTEGER NOT NULL REFERENCES game_results(result_id),
                    signal_origin INTEGER NOT NULL,
                    predicted_numbers TEXT NOT NULL,
                    predicted_color TEXT NOT NULL CHECK (predicted_color IN ('AZUL', 'VERMELHO')),
                    confidence REAL NOT NULL,
                    stake TEXT NOT NULL,
                    mode TEXT NOT NULL CHECK (mode IN ('simulation', 'real')),
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('placing', 'pending', 'win', 'loss', 'cancelled', 'uncertain')),
                    profit TEXT NOT NULL DEFAULT '0',
                    is_martingale INTEGER NOT NULL DEFAULT 0,
                    martingale_enabled INTEGER NOT NULL DEFAULT 0,
                    martingale_multiplier TEXT NOT NULL DEFAULT '1.0',
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    UNIQUE (user_id, source_result_id)
                );

                CREATE TABLE IF NOT EXISTS system_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS admin_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    admin_id INTEGER NOT NULL,
                    target_user_id INTEGER,
                    action TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_operations_user_created
                    ON operations(user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_results_at
                    ON game_results(result_at DESC);
                """
            )
            # Add the new fields to databases created by earlier versions.
            for table, column, definition in (
                ("users", "martingale_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("users", "martingale_multiplier", "TEXT NOT NULL DEFAULT '1.0'"),
                ("users", "auto_start_time", "TEXT NOT NULL DEFAULT '08:00'"),
                ("operations", "is_martingale", "INTEGER NOT NULL DEFAULT 0"),
                ("operations", "martingale_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("operations", "martingale_multiplier", "TEXT NOT NULL DEFAULT '1.0'"),
            ):
                existing = {
                    row["name"]
                    for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
                }
                if column not in existing:
                    connection.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
                    )
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row else None

    def register_pending(self, user_id: int, username: str | None, first_name: str) -> bool:
        now = self._now()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO users
                    (user_id, username, first_name, status, created_at, updated_at)
                VALUES (?, ?, ?, 'pending', ?, ?)
                """,
                (user_id, username, first_name[:100], now, now),
            )
            if cursor.rowcount:
                return True
            connection.execute(
                "UPDATE users SET username = ?, first_name = ?, updated_at = ? WHERE user_id = ?",
                (username, first_name[:100], now, user_id),
            )
        return False

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._row(connection.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone())

    def list_users(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as connection:
            if status:
                rows = connection.execute(
                    "SELECT user_id, username, first_name, status, created_at FROM users "
                    "WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT user_id, username, first_name, status, created_at FROM users "
                    "ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def update_user(self, user_id: int, **fields: Any) -> None:
        if not fields or not fields.keys() <= USER_FIELDS:
            raise ValueError("Campo de usuário não permitido.")
        assignments = ", ".join(f"{field} = ?" for field in fields)
        values = [fields[field] for field in fields]
        values.extend([self._now(), user_id])
        with self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE users SET {assignments}, updated_at = ? WHERE user_id = ?",
                values,
            )
            if cursor.rowcount != 1:
                raise LookupError("Usuário não encontrado.")

    def remove_user(self, user_id: int) -> bool:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
            return cursor.rowcount == 1

    def add_admin_event(self, admin_id: int, action: str, target_user_id: int | None = None) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO admin_events(admin_id, target_user_id, action, created_at) VALUES (?, ?, ?, ?)",
                (admin_id, target_user_id, action[:80], self._now()),
            )

    def anonymize_admin_events_for_target(self, target_user_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE admin_events SET target_user_id = NULL WHERE target_user_id = ?",
                (target_user_id,),
            )

    def get_setting(self, key: str, default: str) -> str:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT setting_value FROM system_settings WHERE setting_key = ?",
                (key,),
            ).fetchone()
        return str(row["setting_value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO system_settings(setting_key, setting_value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(setting_key) DO UPDATE SET
                    setting_value = excluded.setting_value,
                    updated_at = excluded.updated_at
                """,
                (key, value, self._now()),
            )

    def add_game_result(self, external_key: str, number: int, result_at: str) -> int | None:
        if not 1 <= int(number) <= 12:
            raise ValueError("O resultado precisa estar entre 1 e 12.")
        color = "AZUL" if number % 2 == 0 else "VERMELHO"
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO game_results
                    (external_key, result_number, result_color, result_at, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (external_key[:160], number, color, result_at, self._now()),
            )
            if not cursor.rowcount:
                return None
            return int(cursor.lastrowid)

    def get_recent_results(
        self,
        limit: int = 60,
        after_result_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return the newest results, optionally only those after an analysis reset.

        The underlying game_results table is never cleared by strategy resets.
        """
        with self._connect() as connection:
            if after_result_id is None:
                rows = connection.execute(
                    "SELECT * FROM (SELECT * FROM game_results ORDER BY result_id DESC LIMIT ?) "
                    "ORDER BY result_id ASC",
                    (limit,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM ("
                    "SELECT * FROM game_results WHERE result_id > ? "
                    "ORDER BY result_id DESC LIMIT ?"
                    ") ORDER BY result_id ASC",
                    (int(after_result_id), limit),
                ).fetchall()
        return [dict(row) for row in rows]

    def get_latest_result(self) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._row(
                connection.execute("SELECT * FROM game_results ORDER BY result_id DESC LIMIT 1").fetchone()
            )

    def get_first_result_after(self, result_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._row(
                connection.execute(
                    "SELECT * FROM game_results WHERE result_id > ? ORDER BY result_id ASC LIMIT 1",
                    (result_id,),
                ).fetchone()
            )

    def add_operation(
        self,
        user_id: int,
        source_result_id: int,
        signal_origin: int,
        predicted_numbers: list[int],
        predicted_color: str,
        confidence: float,
        stake: str,
        mode: str,
        status: str = "pending",
        *,
        is_martingale: bool = False,
        martingale_enabled: bool = False,
        martingale_multiplier: str = "1.0",
    ) -> bool:
        if status not in {"placing", "pending"}:
            raise ValueError("Estado inicial da operação inválido.")
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO operations
                    (user_id, source_result_id, signal_origin, predicted_numbers,
                     predicted_color, confidence, stake, mode, status, is_martingale,
                     martingale_enabled, martingale_multiplier, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    source_result_id,
                    signal_origin,
                    json.dumps(predicted_numbers),
                    predicted_color,
                    confidence,
                    stake,
                    mode,
                    status,
                    int(is_martingale),
                    int(martingale_enabled),
                    str(martingale_multiplier),
                    self._now(),
                ),
            )
            return bool(cursor.rowcount)

    def has_operation_for_source(self, user_id: int, source_result_id: int) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM operations WHERE user_id = ? AND source_result_id = ? LIMIT 1",
                (user_id, source_result_id),
            ).fetchone()
        return row is not None

    def set_operation_pending_for_source(self, user_id: int, source_result_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE operations SET status = 'pending' "
                "WHERE user_id = ? AND source_result_id = ? AND status = 'placing'",
                (user_id, source_result_id),
            )

    def cancel_operation_for_source(self, user_id: int, source_result_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE operations SET status = 'cancelled', resolved_at = ? "
                "WHERE user_id = ? AND source_result_id = ? AND status = 'placing'",
                (self._now(), user_id, source_result_id),
            )

    def mark_operation_uncertain_for_source(self, user_id: int, source_result_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE operations SET status = 'uncertain', resolved_at = ? "
                "WHERE user_id = ? AND source_result_id = ? AND status = 'placing'",
                (self._now(), user_id, source_result_id),
            )

    def mark_uncertain_operations(self, user_id: int) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE operations SET status = 'uncertain', resolved_at = ? "
                "WHERE user_id = ? AND status = 'placing'",
                (self._now(), user_id),
            )
            return cursor.rowcount

    def get_pending_operations(self, user_id: int) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM operations WHERE user_id = ? AND status = 'pending' ORDER BY operation_id",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def resolve_operation(self, operation_id: int, status: str, profit: str) -> None:
        if status not in {"win", "loss"}:
            raise ValueError("Resultado de operação inválido.")
        with self._connect() as connection:
            connection.execute(
                "UPDATE operations SET status = ?, profit = ?, resolved_at = ? "
                "WHERE operation_id = ? AND status = 'pending'",
                (status, profit, self._now(), operation_id),
            )

    def get_or_create_daily_state(self, user_id: int, day_key: str, starting_bank: str) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO daily_states(user_id, day_key, starting_bank, result, updated_at)
                VALUES (?, ?, ?, '0', ?)
                """,
                (user_id, day_key, starting_bank, self._now()),
            )
            row = connection.execute(
                "SELECT * FROM daily_states WHERE user_id = ? AND day_key = ?",
                (user_id, day_key),
            ).fetchone()
        return dict(row)

    def get_daily_state(self, user_id: int, day_key: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM daily_states WHERE user_id = ? AND day_key = ?",
                (user_id, day_key),
            ).fetchone()
        return self._row(row)

    def update_daily_state(self, user_id: int, day_key: str, result: str, stop_reason: str | None) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE daily_states SET result = ?, stop_reason = ?, updated_at = ?
                WHERE user_id = ? AND day_key = ?
                """,
                (result, stop_reason, self._now(), user_id, day_key),
            )

    def get_daily_operations(self, user_id: int, day_start_utc: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM operations WHERE user_id = ? AND created_at >= ? "
                "ORDER BY operation_id DESC LIMIT 20",
                (user_id, day_start_utc),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_period_result(self, user_id: int, period_key: str, profit: str) -> str:
        """Accumulate profit only inside the current fixed 2-hour period.

        A new period replaces this small per-user summary; operation history
        and weekly statistics remain in the immutable operations table.
        """
        delta = Decimal(str(profit))
        with self._connect() as connection:
            row = connection.execute(
                "SELECT period_key, result FROM period_states WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row and row["period_key"] == period_key:
                total = Decimal(str(row["result"])) + delta
            else:
                total = delta
            value = str(total)
            connection.execute(
                "INSERT INTO period_states(user_id, period_key, result, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "period_key=excluded.period_key, result=excluded.result, "
                "updated_at=excluded.updated_at",
                (user_id, period_key, value, self._now()),
            )
        return value

    def get_period_result(self, user_id: int, period_key: str) -> str:
        """Return this period's total, lazily resetting at the next 2-hour key."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT period_key, result FROM period_states WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row and row["period_key"] == period_key:
                return str(row["result"])
            connection.execute(
                "INSERT INTO period_states(user_id, period_key, result, updated_at) "
                "VALUES (?, ?, '0', ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "period_key=excluded.period_key, result='0', updated_at=excluded.updated_at",
                (user_id, period_key, self._now()),
            )
        return "0"

    def get_global_statistics(
        self, day_start_utc: str, week_start_utc: str | None = None
    ) -> dict[str, Any]:
        """Retorna usuários, estatísticas do dia e acumulado da semana atual.

        O histórico de operações não é apagado: a semana é calculada por data,
        começando na segunda-feira às 00:00 no fuso configurado pelo chamador.
        """
        if week_start_utc is None:
            week_start_utc = day_start_utc
        with self._connect() as connection:
            users = connection.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END) AS active, "
                "SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending "
                "FROM users"
            ).fetchone()
            today = connection.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN status = 'win' THEN 1 ELSE 0 END) AS wins, "
                "SUM(CASE WHEN status = 'loss' THEN 1 ELSE 0 END) AS losses, "
                "COALESCE(SUM(CAST(profit AS REAL)), 0) AS profit "
                "FROM operations WHERE created_at >= ?",
                (day_start_utc,),
            ).fetchone()
            weekly = connection.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN status = 'win' THEN 1 ELSE 0 END) AS wins, "
                "SUM(CASE WHEN status = 'loss' THEN 1 ELSE 0 END) AS losses, "
                "COALESCE(SUM(CAST(profit AS REAL)), 0) AS profit "
                "FROM operations WHERE created_at >= ?",
                (week_start_utc,),
            ).fetchone()
        return {
            "users": dict(users),
            "today": dict(today),
            "weekly": dict(weekly),
            # Mantém a chave antiga para compatibilidade com integrações existentes.
            "lifetime": dict(weekly),
        }

    def count_active_users(self) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM users WHERE status = 'active' AND auto_enabled = 1"
            ).fetchone()
        return int(row["total"])

    def get_auto_users(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT user_id, auto_scheduled FROM users "
                "WHERE status = 'active' AND auto_enabled = 1"
            ).fetchall()
        return [dict(row) for row in rows]
