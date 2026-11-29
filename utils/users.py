"""Доступ к данным пользователей (users.db)."""
from utils.db import get_conn
from config import USERS_DB_PATH


def register_user(user_id: int, username: str | None, first_name: str | None) -> None:
    """Однократная регистрация: повторные апдейты того же пользователя игнорируются."""
    with get_conn(USERS_DB_PATH) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users (id, username, first_name) VALUES (?, ?, ?)",
            (user_id, username, first_name),
        )


def get_username(user_id: int) -> str | None:
    """Username пользователя; None — не зарегистрирован или username не задан."""
    with get_conn(USERS_DB_PATH) as conn:
        row = conn.execute(
            "SELECT username FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    return row["username"] if row else None
