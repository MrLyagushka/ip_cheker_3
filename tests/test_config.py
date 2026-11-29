"""Конфиг: дефолты, кламп потоков, лимиты из env.

config.py исполняется в изолированном namespace с подменённым окружением —
рабочий модуль config не перезагружается.
"""
from pathlib import Path

import dotenv
import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "config.py").read_text(encoding="utf-8")
KEYS = [
    "BOT_TOKEN", "ADMIN_ID", "ALERT_CHAT_ID", "ALERT_THREAD_ID",
    "CHECK_INTERVAL", "PING_THREADS", "SCAN_LIMIT", "IP_LIMIT", "PROXY_URL",
]


def _load(monkeypatch, env):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: None)
    ns = {"__name__": "config_isolated"}
    exec(compile(SRC, "config.py", "exec"), ns)
    return ns


def test_defaults(monkeypatch):
    cfg = _load(monkeypatch, {})
    assert cfg["CHECK_INTERVAL"] == 3600
    assert cfg["PING_THREADS"] == 32
    assert cfg["SCAN_LIMIT"] == 1024
    assert cfg["IP_LIMIT"] == 100
    assert cfg["ADMIN_ID"] is None


def test_threads_clamped(monkeypatch):
    assert _load(monkeypatch, {"PING_THREADS": "999"})["PING_THREADS"] == 256
    assert _load(monkeypatch, {"PING_THREADS": "0"})["PING_THREADS"] == 1
    assert _load(monkeypatch, {"PING_THREADS": "abc"})["PING_THREADS"] == 32


def test_limits_from_env(monkeypatch):
    cfg = _load(monkeypatch, {"SCAN_LIMIT": "5", "IP_LIMIT": "7", "CHECK_INTERVAL": "60"})
    assert cfg["SCAN_LIMIT"] == 5
    assert cfg["IP_LIMIT"] == 7
    assert cfg["CHECK_INTERVAL"] == 60


def test_admin_and_alert_ids_from_env(monkeypatch):
    cfg = _load(monkeypatch, {"ADMIN_ID": "999", "ALERT_CHAT_ID": "-100123", "ALERT_THREAD_ID": "7"})
    assert cfg["ADMIN_ID"] == 999
    assert cfg["ALERT_CHAT_ID"] == -100123
    assert cfg["ALERT_THREAD_ID"] == 7


@pytest.mark.parametrize("raw", ["", "   "])
def test_proxy_url_empty_is_none(monkeypatch, raw):
    assert _load(monkeypatch, {"PROXY_URL": raw})["PROXY_URL"] is None


def test_proxy_url_unset_is_none(monkeypatch):
    assert _load(monkeypatch, {})["PROXY_URL"] is None


def test_proxy_url_passthrough(monkeypatch):
    url = "socks5://user:pass@10.0.0.1:1080"
    assert _load(monkeypatch, {"PROXY_URL": url})["PROXY_URL"] == url
    assert _load(monkeypatch, {"PROXY_URL": f"  {url}  "})["PROXY_URL"] == url
