"""Регрессии на фикс-раунд по аудиту: check_ip-алерты, резерв скана, progress_cb,
кэш регистрации, /help из config. Рабочий код не меняется.
"""
import asyncio
import importlib
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.types import User

import config
import handlers.basic as hb
import handlers.monitor as hm
import handlers.scan as hs
import utils.scan_manager as sm
from handlers.middlewares import RegistrationMiddleware
from utils import monitor
from utils.ping import PingResult, ScanResult
from utils.scan_manager import ActiveScan


# --- 1. /check_ip: сбой алерта не теряет статус и не роняет остальные IP ---

@pytest.mark.asyncio
async def test_check_ip_alert_failure_keeps_status_and_continues(tmp_db, mon_mocks, make_message, command):
    monitor.add_ip(42, "8.8.8.8")
    monitor.add_ip(42, "1.1.1.1")
    monitor.set_alert_status(42, "8.8.8.8", "✅")
    monitor.set_alert_status(42, "1.1.1.1", "✅")
    mon_mocks.run.return_value = ScanResult(
        [
            PingResult("8.8.8.8", "8.8.8.8", 0, None, "Нет ответа"),
            PingResult("1.1.1.1", "1.1.1.1", 0, None, "Нет ответа"),
        ],
        False,
    )
    mon_mocks.alert.side_effect = [RuntimeError("telegram down"), None]
    await hm.cmd_check_ip(make_message(), command(None))

    assert mon_mocks.alert.await_count == 2  # сбой одного не остановил второй
    statuses = {r["ip"]: r["last_status"] for r in monitor.get_user_ips(42)}
    assert statuses["8.8.8.8"] == "✅"  # статус НЕ обновлён — алерт повторится
    assert statuses["1.1.1.1"] == "❌"  # остальные обработаны
    mon_mocks.reply.assert_awaited_once()  # финальный ответ всегда
    text = mon_mocks.reply.await_args.args[1]
    assert "8.8.8.8" in text and "1.1.1.1" in text


# --- 2. /check_ip: old == new → запись в БД пропускается ---

@pytest.mark.asyncio
async def test_check_ip_unchanged_skips_db_write(tmp_db, monkeypatch, mon_mocks, make_message, command):
    monitor.add_ip(42, "8.8.8.8")
    monitor.add_ip(42, "1.1.1.1")
    monitor.set_alert_status(42, "8.8.8.8", "✅")
    monitor.set_alert_status(42, "1.1.1.1", "✅")
    monitor.set_last_status(42, "1.1.1.1", "⚠️")
    spy = Mock(wraps=monitor.set_last_status)
    spy_alert = Mock(wraps=monitor.set_alert_status)
    monkeypatch.setattr(monitor, "set_last_status", spy)
    monkeypatch.setattr(monitor, "set_alert_status", spy_alert)
    mon_mocks.run.return_value = ScanResult(
        [
            PingResult("8.8.8.8", "8.8.8.8", 3, 1.0, None),  # ✅ == ✅
            PingResult("1.1.1.1", "1.1.1.1", 0, None, "Нет ответа"),  # база ✅, ⚠️ → ❌: алерт
        ],
        False,
    )
    await hm.cmd_check_ip(make_message(), command(None))
    spy.assert_not_called()  # отображаемый статус пишется только через set_alert_status
    spy_alert.assert_called_once_with(42, "1.1.1.1", "❌")
    mon_mocks.alert.assert_awaited_once()


# --- 3. /scan: слот зарезервирован до первого await; /cancel резерва ---

@pytest.mark.asyncio
async def test_scan_slot_reserved_before_first_await(scan_mocks, monkeypatch, make_message, command):
    gate = asyncio.Event()
    progress = Mock()
    progress.delete = AsyncMock()

    async def slow_answer(message, text):
        await gate.wait()  # имитация долгой отправки стартового сообщения
        return progress

    monkeypatch.setattr(hs, "answer_text", slow_answer)
    first = asyncio.create_task(hs.cmd_scan(make_message(), command("8.8.8.8")))
    for _ in range(100):
        if sm.get_scan(42) is not None:
            break
        await asyncio.sleep(0.01)
    slot = sm.get_scan(42)
    assert slot is not None and slot.task is None  # резерв до создания задачи
    try:
        await hs.cmd_scan(make_message(), command("1.1.1.1"))  # параллельный /scan
        assert "уже выполняется" in scan_mocks.reply.await_args.args[1]
        scan_mocks.run.assert_not_awaited()
    finally:
        gate.set()
        await asyncio.wait_for(first, timeout=5)
    assert scan_mocks.run.await_args.args[0] == ["8.8.8.8"]
    assert sm.get_scan(42) is None


@pytest.mark.asyncio
async def test_cancel_reserved_scan_without_task(monkeypatch, make_message):
    reply = AsyncMock()
    monkeypatch.setattr(hb, "reply_text", reply)
    state = Mock()
    state.clear = AsyncMock()
    slot = ActiveScan()  # task=None — зарезервирован, но не стартовал
    assert slot.task is None
    sm.register_scan(42, slot)
    try:
        await hb.cmd_cancel(make_message(), state)
        assert slot.cancel_event.is_set()
        assert "отменён" in reply.await_args.args[1]
    finally:
        sm.unregister_scan(42)


def test_scan_manager_reserved_slot_lifecycle():
    slot = ActiveScan()
    sm.register_scan(7, slot)
    assert sm.get_scan(7) is slot  # task=None не считается завершённым
    assert sm.cancel_scan(7) is True
    assert slot.cancel_event.is_set()
    sm.unregister_scan(7)
    assert sm.get_scan(7) is None


# --- 4. progress_cb: edit пропускается при неизменившемся тексте ---

@pytest.mark.asyncio
async def test_progress_cb_skips_unchanged_text(scan_mocks, monkeypatch, make_message, command):
    captured = {}

    async def fake_run(targets, concurrency, progress_cb=None, cancel_event=None):
        captured["cb"] = progress_cb
        return ScanResult([], False)

    monkeypatch.setattr(hs, "run_scan", fake_run)
    msg = make_message()
    await hs.cmd_scan(msg, command("8.8.8.8"))
    assert msg.answer.await_args.kwargs["text"] == "⏳ Скан: 0/1"  # стартовое сообщение

    cb = captured["cb"]
    await cb(0, 1)  # стартовый вызов progress_cb(0, N) — edit не нужен
    scan_mocks.edit.assert_not_awaited()
    await cb(1, 1)
    scan_mocks.edit.assert_awaited_once()
    assert scan_mocks.edit.await_args.args[1] == "⏳ Скан: 1/1"
    await cb(1, 1)  # повтор того же текста — edit пропускается
    scan_mocks.edit.assert_awaited_once()


# --- 5. middleware: кэш зарегистрированных id ---

@pytest.mark.asyncio
async def test_middleware_cache_skips_db_on_repeat(monkeypatch):
    import handlers.middlewares as mw_mod

    register = Mock()
    monkeypatch.setattr(mw_mod, "register_user", register)
    mw = RegistrationMiddleware()
    handler = AsyncMock()
    user = User(id=10, is_bot=False, first_name="A", username="u")
    data = {"event_from_user": user}
    for _ in range(3):
        await mw(handler, object(), data)
    assert register.call_count == 1  # повторные апдейты не дёргают БД
    await mw(handler, object(), {"event_from_user": User(id=11, is_bot=False, first_name="B")})
    assert register.call_count == 2
    await mw(handler, object(), {"event_from_user": User(id=12, is_bot=True, first_name="Bot")})
    assert register.call_count == 2  # боты не регистрируются
    assert handler.await_count == 5


# --- 6. /help: лимиты следуют за config ---

@pytest.mark.asyncio
async def test_help_limits_follow_config(monkeypatch, make_message):
    orig = (config.SCAN_LIMIT, config.IP_LIMIT)
    monkeypatch.setattr(config, "SCAN_LIMIT", 555)
    monkeypatch.setattr(config, "IP_LIMIT", 77)
    try:
        importlib.reload(hb)  # _HELP_TEXT строится при импорте из config
        reply = AsyncMock()
        monkeypatch.setattr(hb, "reply_text", reply)
        await hb.cmd_help(make_message())
        text = reply.await_args.args[1]
        assert "555" in text and "77" in text
        assert "отменяется /cancel того пользователя" in text  # строка про админ-сканы
    finally:
        config.SCAN_LIMIT, config.IP_LIMIT = orig
        importlib.reload(hb)  # вернуть модуль с реальными лимитами
