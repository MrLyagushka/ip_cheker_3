"""Общие фикстуры: временные БД, фабрики моков Message/CommandObject."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "network: реальные ICMP-пинги (whitelist-адреса), пропуск без -m network"
    )
    config.addinivalue_line(
        "filterwarnings",
        'ignore:The configuration option "asyncio_default_fixture_loop_scope" is unset',
    )


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """SQLite во временных файлах; рабочая db/ не трогается."""
    import utils.db as db
    import utils.monitor as monitor
    import utils.users as users

    up = str(tmp_path / "users.db")
    mp = str(tmp_path / "monitor.db")
    monkeypatch.setattr(db, "USERS_DB_PATH", up)
    monkeypatch.setattr(db, "MONITOR_DB_PATH", mp)
    monkeypatch.setattr(users, "USERS_DB_PATH", up)
    monkeypatch.setattr(monitor, "MONITOR_DB_PATH", mp)
    db.init_db()
    return SimpleNamespace(users=up, monitor=mp)


def _progress_message():
    p = Mock()
    p.edit_text = AsyncMock()
    p.delete = AsyncMock()
    return p


@pytest.fixture
def make_message():
    def factory(user_id=42, chat_id=-1001, thread_id=None):
        msg = Mock()
        msg.from_user = SimpleNamespace(id=user_id, username=None)
        msg.chat = SimpleNamespace(id=chat_id)
        msg.message_thread_id = thread_id
        msg.bot = Mock()
        msg.bot.send_message = AsyncMock()
        msg.bot.send_document = AsyncMock()
        msg.answer = AsyncMock(return_value=_progress_message())
        msg.edit_text = AsyncMock()
        msg.delete = AsyncMock()
        return msg

    return factory


@pytest.fixture
def command():
    def factory(args=None):
        return SimpleNamespace(args=args)

    return factory


@pytest.fixture
def scan_mocks(monkeypatch):
    """Моки отправки и движка для handlers.scan (answer_text остаётся реальным)."""
    import handlers.scan as hs
    from utils.ping import ScanResult

    m = SimpleNamespace(
        reply=AsyncMock(),
        edit=AsyncMock(),
        doc=AsyncMock(),
        run=AsyncMock(return_value=ScanResult([], False)),
    )
    monkeypatch.setattr(hs, "reply_text", m.reply)
    monkeypatch.setattr(hs, "edit_text", m.edit)
    monkeypatch.setattr(hs, "reply_document", m.doc)
    monkeypatch.setattr(hs, "run_scan", m.run)
    return m


@pytest.fixture
def mon_mocks(monkeypatch):
    """Моки отправки/движка/алертов для handlers.monitor (БД реальная, tmp_db).

    recheck (ping_triple) по умолчанию подтверждает результат скана для того же IP.
    """
    import handlers.monitor as hm
    from utils.ping import PingResult, ScanResult

    m = SimpleNamespace(reply=AsyncMock(), run=AsyncMock(), alert=AsyncMock())

    async def _default_recheck(host, timeout=2.0, *, interval=0.0):
        scan = m.run.return_value
        if isinstance(scan, ScanResult):
            for r in scan.results:
                if r.host == host:
                    return r
        return PingResult(host, host, 0, None, None)

    m.recheck = AsyncMock(side_effect=_default_recheck)
    monkeypatch.setattr(hm, "reply_text", m.reply)
    monkeypatch.setattr(hm, "run_scan", m.run)
    monkeypatch.setattr(hm, "send_alert", m.alert)
    monkeypatch.setattr(hm, "ping_triple", m.recheck)
    return m
