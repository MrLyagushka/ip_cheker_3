"""Настройки бота: секреты из .env, пути к БД — константы."""
import os

from dotenv import load_dotenv

load_dotenv()


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _opt_int_env(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
# Прокси для Telegram API (socks5/socks4/http/https); пустой/отсутствует → прямое соединение
PROXY_URL: str | None = os.getenv("PROXY_URL", "").strip() or None
ADMIN_ID: int | None = _opt_int_env("ADMIN_ID")
ALERT_CHAT_ID: int | None = _opt_int_env("ALERT_CHAT_ID")
ALERT_THREAD_ID: int | None = _opt_int_env("ALERT_THREAD_ID")

# В алертах мониторинга показывать username вместо user_id (если username известен)
SEE_USERNAME: bool = os.getenv("SEE_USERNAME", "").strip().lower() == "true"

CHECK_INTERVAL: int = _int_env("CHECK_INTERVAL", 3600)
PING_THREADS: int = max(1, min(256, _int_env("PING_THREADS", 32)))
SCAN_LIMIT: int = _int_env("SCAN_LIMIT", 1024)
IP_LIMIT: int = _int_env("IP_LIMIT", 100)

USERS_DB_PATH = "db/users.db"
MONITOR_DB_PATH = "db/monitor.db"
