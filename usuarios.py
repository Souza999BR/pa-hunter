"""User-profile helpers shared by command handlers and the automation runner."""

from __future__ import annotations

from typing import Any

from autenticacao import decrypt_value
from database import Database


def user_is_active(database: Database, user_id: int) -> bool:
    user = database.get_user(user_id)
    return bool(user and user["status"] == "active")


def user_credentials(database: Database, user_id: int, encryption_key: str) -> tuple[str, str]:
    user = database.get_user(user_id)
    if not user:
        raise LookupError("Cadastro não encontrado.")
    login = decrypt_value(user.get("platform_login_enc"), encryption_key)
    password = decrypt_value(user.get("platform_password_enc"), encryption_key)
    return login, password


def masked_login(database: Database, user: dict[str, Any], encryption_key: str) -> str:
    encrypted = user.get("platform_login_enc")
    if not encrypted:
        return "não configurado"
    login = decrypt_value(encrypted, encryption_key)
    if len(login) <= 3:
        return "*" * len(login)
    return f"{login[:2]}{'*' * min(8, len(login) - 3)}{login[-1]}"


def has_platform_credentials(user: dict[str, Any]) -> bool:
    return bool(user.get("platform_login_enc") and user.get("platform_password_enc"))
