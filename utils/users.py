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
