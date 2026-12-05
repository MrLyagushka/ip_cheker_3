"""Фоновый цикл: алерт только при прямом ✅↔❌; переходы с ⚠️ и первая проверка молчат, но сохраняют."""
from unittest.mock import AsyncMock, Mock

import pytest

import utils.monitor_loop as ml
from utils import monitor, sender
from utils.ping import PingResult, ScanResult


def _setup(monkeypatch, entries, successes):
    """entries: (user_id, ip, last_status) или готовый dict; successes: {ip: success}."""
    watched = [
        e if isinstance(e, dict) else {"user_id": e[0], "ip": e[1], "last_status": e[2]}
        for e in entries
    ]
    results = [PingResult(ip, ip, s, 1.0, None) for ip, s in successes.items()]
    scan = AsyncMock(return_value=ScanResult(results=results, cancelled=False))
    alert = AsyncMock()
    set_status = Mock()
    monkeypatch.setattr(monitor, "get_all_watched", lambda: watched)
    monkeypatch.setattr(monitor, "set_last_status", set_status)
    monkeypatch.setattr(ml, "run_scan", scan)
    monkeypatch.setattr(sender, "send_alert", alert)
    return scan, alert, set_status


@pytest.mark.asyncio
async def test_status_change_sends_alert(monkeypatch):
    scan, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    alert.assert_awaited_once()
    text = alert.await_args.args[1]
    assert "✅ → ❌" in text and "8.8.8.8" in text
    set_status.assert_called_once_with(1, "8.8.8.8", "❌")


@pytest.mark.asyncio
async def test_dead_to_partial_silent_but_saved(monkeypatch):
    # ❌ → ⚠️ — без алерта (алерт только при прямом ✅↔❌), статус сохраняется
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", "❌")], {"8.8.8.8": 1})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "⚠️")


@pytest.mark.asyncio
async def test_partial_to_dead_silent_but_saved(monkeypatch):
    # ⚠️ → ❌ — без алерта, статус сохраняется
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", "⚠️")], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "❌")


@pytest.mark.asyncio
async def test_dead_to_full_alerts(monkeypatch):
    # ❌ → ✅ — прямой переход, алерт
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", "❌")], {"8.8.8.8": 3})
    await ml._run_cycle(Mock())
    alert.assert_awaited_once()
    assert "❌ → ✅" in alert.await_args.args[1]
    set_status.assert_called_once_with(1, "8.8.8.8", "✅")


@pytest.mark.asyncio
async def test_chain_through_partial_never_alerts(monkeypatch):
    # ✅ → ⚠️ → ❌ за два цикла: строго прямые переходы, алерта нет ни разу
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 2})
    await ml._run_cycle(Mock())
    set_status.assert_called_once_with(1, "8.8.8.8", "⚠️")
    _, alert2, set_status2 = _setup(monkeypatch, [(1, "8.8.8.8", "⚠️")], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    alert2.assert_not_awaited()
    set_status2.assert_called_once_with(1, "8.8.8.8", "❌")


@pytest.mark.asyncio
async def test_no_change_no_alert(monkeypatch):
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", "⚠️")], {"8.8.8.8": 2})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_not_called()


@pytest.mark.asyncio
async def test_first_check_dead_silent_but_saved(monkeypatch):
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", None)], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "❌")


@pytest.mark.asyncio
async def test_first_check_alive_silent_but_saved(monkeypatch):
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", None)], {"8.8.8.8": 3})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "✅")


@pytest.mark.asyncio
async def test_alert_failure_keeps_old_status(monkeypatch):
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 0})
    alert.side_effect = RuntimeError("telegram down")
    await ml._run_cycle(Mock())  # цикл не падает
    set_status.assert_not_called()  # алерт повторится в следующем цикле


@pytest.mark.asyncio
async def test_same_ip_two_users_dedup_scan(monkeypatch):
    scan, alert, set_status = _setup(
        monkeypatch, [(1, "8.8.8.8", "✅"), (2, "8.8.8.8", "✅")], {"8.8.8.8": 0}
    )
    await ml._run_cycle(Mock())
    assert scan.await_args.args[0] == ["8.8.8.8"]  # один пинг на уникальный IP
    assert alert.await_count == 2  # алерт каждому пользователю
    assert set_status.call_count == 2


@pytest.mark.asyncio
async def test_empty_watched_no_scan(monkeypatch):
    scan, alert, _ = _setup(monkeypatch, [], {})
    await ml._run_cycle(Mock())
    scan.assert_not_awaited()
    alert.assert_not_awaited()


@pytest.mark.asyncio
async def test_alert_shows_username_when_present(monkeypatch):
    entry = {"user_id": 1, "ip": "8.8.8.8", "last_status": "✅", "username": "oleg"}
    _, alert, set_status = _setup(monkeypatch, [entry], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    text = alert.await_args.args[1]
    assert "Пользователь: @oleg" in text
    assert "Пользователь: 1" not in text
    set_status.assert_called_once_with(1, "8.8.8.8", "❌")


@pytest.mark.asyncio
async def test_full_to_partial_silent_but_saved(monkeypatch):
    # ✅ → ⚠️ (деградация до частичного доступа) — без алерта, статус сохраняется
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 2})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "⚠️")


@pytest.mark.asyncio
async def test_partial_to_full_silent_but_saved(monkeypatch):
    # ⚠️ → ✅ (восстановление до полного доступа) — тоже без алерта, статус сохраняется
    _, alert, set_status = _setup(monkeypatch, [(1, "8.8.8.8", "⚠️")], {"8.8.8.8": 3})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "✅")


@pytest.mark.asyncio
async def test_alert_falls_back_to_id_without_username(monkeypatch):
    # SEE_USERNAME=true, но username не задан/не зарегистрирован → показываем id
    entry = {"user_id": 1, "ip": "8.8.8.8", "last_status": "✅", "username": None}
    _, alert, _ = _setup(monkeypatch, [entry], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    assert "Пользователь: 1" in alert.await_args.args[1]
