"""Access control and encryption helpers.

Telegram platform-account credentials are encrypted before being written to
SQLite. The encryption key must be supplied through the deployment's secret
manager and is never stored in the database.

Access codes expire after 30 days by default (one month).
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet, InvalidToken


def is_admin(user_id: int | None, admin_ids: frozenset[int]) -> bool:
    return user_id is not None and user_id in admin_ids


def require_encryption_key(key: str) -> Fernet:
    if not key:
        raise RuntimeError("Configure CREDENTIALS_ENCRYPTION_KEY no ambiente.")
    try:
        return Fernet(key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "CREDENTIALS_ENCRYPTION_KEY inválida. Gere uma chave Fernet e configure-a no ambiente."
        ) from exc


def encrypt_value(value: str, key: str) -> str:
    if not value:
        return ""
    return require_encryption_key(key).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_value(value: str | None, key: str) -> str:
    if not value:
        return ""
    try:
        return require_encryption_key(key).decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise RuntimeError(
            "Não foi possível abrir uma credencial. Confira se a chave de criptografia não mudou."
        ) from exc


def generate_access_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(12))


def hash_access_code(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode("utf-8")).hexdigest()


def access_code_expiry(hours: int = 24 * 30) -> str:
    """Return the UTC expiration timestamp (30 days by default).

    The ``hours`` argument is retained for compatibility with existing callers
    that may explicitly request a custom validity period.
    """
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def expiry_has_passed(value: str | None) -> bool:
    if not value:
        return True
    try:
        expires = datetime.fromisoformat(value)
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= expires
    except ValueError:
        return True
