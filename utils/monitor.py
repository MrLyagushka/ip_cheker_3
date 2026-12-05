"""Доступ к данным мониторинга (monitor.db).

Контракт для utils/monitor_loop.py:
- get_all_watched() -> list[dict] с ключами user_id, ip, last_status, alert_status;
  при config.SEE_USERNAME=True добавляется username (str | None, из users.db)
- set_last_status(user_id, ip, status) — только отображаемый статус (для /my_ip)
- set_alert_status(user_id, ip, status) — база алертов + отображаемый статус
last_status хранится как значок статуса: "✅" / "⚠️" / "❌" (status_icon из utils.ping),
None — ещё не проверялся. alert_status — только "✅" / "❌" (база алертов),
None — полной доступности ещё не было; ⚠️ её не меняет.
"""
import ipaddress
import re

import config
from config import MONITOR_DB_PATH
from utils import users
from utils.db import get_conn

_HOST_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def validate_target(token: str) -> str:
    """Одиночный IP/хост для мониторинга (без раскрытия подсетей). ValueError — не адрес."""
    try:
        return str(ipaddress.ip_address(token))
    except ValueError:
        pass
    if _HOST_RE.match(token):
        return token
    raise ValueError("не IP-адрес и не хост")


def get_user_ips(user_id: int) -> list[dict]:
    with get_conn(MONITOR_DB_PATH) as conn:
        rows = conn.execute(
            "SELECT ip, last_status, alert_status FROM watched_ips WHERE user_id = ? ORDER BY added_at, ip",
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def add_ip(user_id: int, ip: str) -> bool:
    with get_conn(MONITOR_DB_PATH) as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO watched_ips (user_id, ip) VALUES (?, ?)",
            (user_id, ip),
        )
    return cur.rowcount > 0


def remove_ip(user_id: int, ip: str) -> bool:
    with get_conn(MONITOR_DB_PATH) as conn:
        cur = conn.execute(
            "DELETE FROM watched_ips WHERE user_id = ? AND ip = ?",
            (user_id, ip),
        )
    return cur.rowcount > 0


def get_all_watched() -> list[dict]:
    with get_conn(MONITOR_DB_PATH) as conn:
        rows = conn.execute("SELECT user_id, ip, last_status, alert_status FROM watched_ips").fetchall()
    entries = [dict(row) for row in rows]
    if config.SEE_USERNAME:
        names: dict[int, str | None] = {}
        for entry in entries:
            uid = entry["user_id"]
            if uid not in names:
                names[uid] = users.get_username(uid)
            entry["username"] = names[uid]
    return entries


def set_last_status(user_id: int, ip: str, status: str) -> None:
    with get_conn(MONITOR_DB_PATH) as conn:
        conn.execute(
            "UPDATE watched_ips SET last_status = ? WHERE user_id = ? AND ip = ?",
            (status, user_id, ip),
        )


def set_alert_status(user_id: int, ip: str, status: str) -> None:
    with get_conn(MONITOR_DB_PATH) as conn:
        conn.execute(
            "UPDATE watched_ips SET alert_status = ?, last_status = ? WHERE user_id = ? AND ip = ?",
            (status, status, user_id, ip),
        )
