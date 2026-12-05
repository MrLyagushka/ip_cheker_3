"""SQLite: WAL, идемпотентная схема, однократная регистрация, CRUD мониторинга."""
import sqlite3

import pytest
from aiogram.types import User
from unittest.mock import AsyncMock

from handlers.middlewares import RegistrationMiddleware
from utils import monitor
from utils.db import connect, init_db
from utils.users import register_user


def test_wal_mode(tmp_db):
    conn = connect(tmp_db.users)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_init_db_idempotent(tmp_db):
    register_user(1, "u1", "First")
    init_db()  # повторный запуск не роняет и не теряет данные
    init_db()
    conn = connect(tmp_db.users)
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    finally:
        conn.close()


def test_register_user_once(tmp_db):
    register_user(1, "first_name", "First")
    register_user(1, "changed", "Changed")
    conn = connect(tmp_db.users)
    try:
        rows = conn.execute("SELECT id, username FROM users").fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    assert rows[0]["username"] == "first_name"  # INSERT OR IGNORE сохраняет первую запись


@pytest.mark.asyncio
async def test_middleware_registers_on_any_update(tmp_db):
    mw = RegistrationMiddleware()
    handler = AsyncMock(return_value="ok")
    user = User(id=10, is_bot=False, first_name="A", username="u")
    data = {"event_from_user": user}
    assert await mw(handler, object(), data) == "ok"
    await mw(handler, object(), data)  # повторный апдейт — без дубля
    conn = connect(tmp_db.users)
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    finally:
        conn.close()
    assert handler.await_count == 2


@pytest.mark.asyncio
async def test_middleware_skips_bots_and_anonymous(tmp_db):
    mw = RegistrationMiddleware()
    handler = AsyncMock()
    await mw(handler, object(), {"event_from_user": User(id=20, is_bot=True, first_name="Bot")})
    await mw(handler, object(), {})
    conn = connect(tmp_db.users)
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    finally:
        conn.close()
    assert handler.await_count == 2


# --- мониторинг: validate_target и CRUD ---

@pytest.mark.parametrize("token,expected", [
    ("8.8.8.8", "8.8.8.8"),
    ("example.com", "example.com"),
    ("192.168.0.0", "192.168.0.0"),  # одиночный IP, без разворота /24
])
def test_validate_target_ok(token, expected):
    assert monitor.validate_target(token) == expected


@pytest.mark.parametrize("bad", ["192.168.0.0/24", "bad!", ""])
def test_validate_target_rejects(bad):
    with pytest.raises(ValueError):
        monitor.validate_target(bad)


def test_validate_target_ip_like_token_accepted_as_host():
    # Наблюдение (не баг по ТЗ): "999.1.1.1" проходит host-regex (RFC 1123 допускает
    # числовые метки), тогда как expand_targets такие токены отклоняет.
    # ТЗ не требует отклонения IP-подобных токенов в мониторинге — фиксируем факт.
    assert monitor.validate_target("999.1.1.1") == "999.1.1.1"


def test_monitor_crud_and_last_status(tmp_db):
    assert monitor.add_ip(1, "8.8.8.8") is True
    assert monitor.add_ip(1, "8.8.8.8") is False  # дубль
    assert monitor.add_ip(1, "1.1.1.1") is True
    rows = monitor.get_user_ips(1)
    assert {r["ip"] for r in rows} == {"8.8.8.8", "1.1.1.1"}
    assert all(r["last_status"] is None for r in rows)

    monitor.set_last_status(1, "8.8.8.8", "✅")
    watched = monitor.get_all_watched()
    by_ip = {r["ip"]: r for r in watched}
    assert by_ip["8.8.8.8"]["last_status"] == "✅"
    assert by_ip["1.1.1.1"]["last_status"] is None

    assert monitor.remove_ip(1, "8.8.8.8") is True
    assert monitor.remove_ip(1, "8.8.8.8") is False
    assert len(monitor.get_user_ips(1)) == 1


def test_set_alert_status_updates_both_fields(tmp_db):
    monitor.add_ip(1, "8.8.8.8")
    monitor.set_alert_status(1, "8.8.8.8", "✅")
    row = monitor.get_user_ips(1)[0]
    assert row["last_status"] == "✅" and row["alert_status"] == "✅"
    monitor.set_last_status(1, "8.8.8.8", "⚠️")
    row = monitor.get_user_ips(1)[0]
    assert row["last_status"] == "⚠️" and row["alert_status"] == "✅"  # ⚠️ базу не меняет


def test_init_db_migrates_alert_status(tmp_db):
    # старая БД без alert_status: колонка добавляется, ✅/❌ переносятся, ⚠️/None — нет
    monitor.add_ip(1, "8.8.8.8")
    monitor.add_ip(1, "1.1.1.1")
    monitor.add_ip(1, "9.9.9.9")
    monitor.set_last_status(1, "8.8.8.8", "✅")
    monitor.set_last_status(1, "1.1.1.1", "⚠️")
    with connect(tmp_db.monitor) as conn:
        conn.execute("ALTER TABLE watched_ips DROP COLUMN alert_status")
    init_db()
    rows = {r["ip"]: r for r in monitor.get_all_watched()}
    assert rows["8.8.8.8"]["alert_status"] == "✅"
    assert rows["1.1.1.1"]["alert_status"] is None
    assert rows["9.9.9.9"]["alert_status"] is None
    init_db()  # идемпотентно
    assert {r["ip"]: r["alert_status"] for r in monitor.get_all_watched()} == {
        "8.8.8.8": "✅", "1.1.1.1": None, "9.9.9.9": None
    }


def test_monitor_isolation_between_users(tmp_db):
    monitor.add_ip(1, "8.8.8.8")
    monitor.add_ip(2, "8.8.8.8")
    assert monitor.remove_ip(1, "8.8.8.8") is True
    assert len(monitor.get_user_ips(2)) == 1


# --- SEE_USERNAME: username в get_all_watched ---

def test_get_username(tmp_db):
    from utils.users import get_username

    register_user(1, "oleg", "Oleg")
    register_user(2, None, "NoName")
    assert get_username(1) == "oleg"
    assert get_username(2) is None
    assert get_username(999) is None  # не зарегистрирован


def test_get_all_watched_with_username(tmp_db, monkeypatch):
    import config

    register_user(1, "oleg", "Oleg")
    register_user(2, None, "NoName")
    monitor.add_ip(1, "8.8.8.8")
    monitor.add_ip(1, "1.1.1.1")
    monitor.add_ip(2, "8.8.8.8")
    monitor.add_ip(3, "8.8.8.8")  # не зарегистрирован

    monkeypatch.setattr(config, "SEE_USERNAME", True)
    by_key = {(r["user_id"], r["ip"]): r for r in monitor.get_all_watched()}
    assert by_key[(1, "8.8.8.8")]["username"] == "oleg"
    assert by_key[(1, "1.1.1.1")]["username"] == "oleg"
    assert by_key[(2, "8.8.8.8")]["username"] is None
    assert by_key[(3, "8.8.8.8")]["username"] is None


def test_get_all_watched_without_flag_has_no_username(tmp_db, monkeypatch):
    import config

    register_user(1, "oleg", "Oleg")
    monitor.add_ip(1, "8.8.8.8")
    monkeypatch.setattr(config, "SEE_USERNAME", False)
    rows = monitor.get_all_watched()
    assert "username" not in rows[0]
