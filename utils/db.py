"""Подключения к SQLite (WAL) и создание схемы. Схема создаётся install.sh (init_db идемпотентен)."""
import os
import sqlite3
from contextlib import contextmanager

from config import MONITOR_DB_PATH, USERS_DB_PATH

_USERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
)
"""

_MONITOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS watched_ips (
    user_id INTEGER NOT NULL,
    ip TEXT NOT NULL,
    last_status TEXT,
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, ip)
)
"""


def connect(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def get_conn(path: str):
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with get_conn(USERS_DB_PATH) as conn:
        conn.execute(_USERS_SCHEMA)
    with get_conn(MONITOR_DB_PATH) as conn:
        conn.execute(_MONITOR_SCHEMA)
