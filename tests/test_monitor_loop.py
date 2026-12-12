"""Фоновый цикл: алерт при смене базы ✅↔❌ (в т.ч. через ⚠️); ⚠️ меняет только last_status."""
from unittest.mock import AsyncMock, Mock

import pytest

import utils.monitor_loop as ml
from utils import monitor, sender
from utils.ping import PingResult, ScanResult


def _setup(monkeypatch, entries, successes):
    """entries: (user_id, ip, last_status) или готовый dict; successes: {ip: success}.

    Для 3-кортежа alert_status выводится как при миграции: ✅/❌ переносятся, ⚠️/None → None.
    """
    watched = []
    for e in entries:
        if isinstance(e, dict):
            watched.append(e)
        else:
            last = e[2]
            watched.append(
                {
                    "user_id": e[0],
                    "ip": e[1],
                    "last_status": last,
                    "alert_status": last if last in ("✅", "❌") else None,
                }
            )
    results = [PingResult(ip, ip, s, 1.0, None) for ip, s in successes.items()]
    scan = AsyncMock(return_value=ScanResult(results=results, cancelled=False))
    alert = AsyncMock()
    set_status = Mock()
    set_alert = Mock()

    async def fake_recheck(host, timeout=2.0, *, interval=0.0):
        # по умолчанию перепроверка подтверждает результат скана
        return PingResult(host, host, successes.get(host, 0), 1.0, None)

    monkeypatch.setattr(monitor, "get_all_watched", lambda: watched)
    monkeypatch.setattr(monitor, "set_last_status", set_status)
    monkeypatch.setattr(monitor, "set_alert_status", set_alert)
    monkeypatch.setattr(ml, "run_scan", scan)
    monkeypatch.setattr(ml, "ping_triple", AsyncMock(side_effect=fake_recheck))
    monkeypatch.setattr(sender, "send_alert", alert)
    return scan, alert, set_status, set_alert


@pytest.mark.asyncio
async def test_full_to_dead_alerts(monkeypatch):
    _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    alert.assert_awaited_once()
    text = alert.await_args.args[1]
    assert "✅ → ❌" in text and "8.8.8.8" in text
    set_alert.assert_called_once_with(1, "8.8.8.8", "❌")
    set_status.assert_not_called()


@pytest.mark.asyncio
async def test_dead_to_full_alerts(monkeypatch):
    _, alert, _, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "❌")], {"8.8.8.8": 3})
    await ml._run_cycle(Mock())
    alert.assert_awaited_once()
    assert "❌ → ✅" in alert.await_args.args[1]
    set_alert.assert_called_once_with(1, "8.8.8.8", "✅")


@pytest.mark.asyncio
async def test_partial_updates_display_not_base(monkeypatch):
    # ✅ → ⚠️: только last_status, база алертов не тронута
    _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 2})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "⚠️")
    set_alert.assert_not_called()


@pytest.mark.asyncio
async def test_dead_to_partial_updates_display_not_base(monkeypatch):
    # ❌ → ⚠️: без алерта, база остаётся ❌
    _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "❌")], {"8.8.8.8": 1})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "⚠️")
    set_alert.assert_not_called()


@pytest.mark.asyncio
async def test_partial_to_dead_alerts_from_base(monkeypatch):
    # база ✅, last ⚠️, новый ❌ → алерт «✅ → ❌» (падение через частичную доступность)
    entry = {"user_id": 1, "ip": "8.8.8.8", "last_status": "⚠️", "alert_status": "✅"}
    _, alert, set_status, set_alert = _setup(monkeypatch, [entry], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    alert.assert_awaited_once()
    assert "✅ → ❌" in alert.await_args.args[1]
    set_alert.assert_called_once_with(1, "8.8.8.8", "❌")
    set_status.assert_not_called()


@pytest.mark.asyncio
async def test_partial_to_full_alerts_from_base(monkeypatch):
    # база ❌, last ⚠️, новый ✅ → алерт «❌ → ✅» (восстановление через частичную)
    entry = {"user_id": 1, "ip": "8.8.8.8", "last_status": "⚠️", "alert_status": "❌"}
    _, alert, _, set_alert = _setup(monkeypatch, [entry], {"8.8.8.8": 3})
    await ml._run_cycle(Mock())
    alert.assert_awaited_once()
    assert "❌ → ✅" in alert.await_args.args[1]
    set_alert.assert_called_once_with(1, "8.8.8.8", "✅")


@pytest.mark.asyncio
async def test_partial_back_to_base_silent(monkeypatch):
    # база ✅, last ⚠️, новый ✅ — болтанка, алерта нет, отображаемый статус обновлён
    entry = {"user_id": 1, "ip": "8.8.8.8", "last_status": "⚠️", "alert_status": "✅"}
    _, alert, set_status, set_alert = _setup(monkeypatch, [entry], {"8.8.8.8": 3})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "✅")
    set_alert.assert_not_called()


@pytest.mark.asyncio
async def test_chain_through_partial_alerts_on_full_down(monkeypatch):
    # ✅ → ⚠️ (цикл 1, молча) → ❌ (цикл 2, алерт «✅ → ❌»)
    _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 2})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "⚠️")
    set_alert.assert_not_called()
    entry = {"user_id": 1, "ip": "8.8.8.8", "last_status": "⚠️", "alert_status": "✅"}
    _, alert2, _, set_alert2 = _setup(monkeypatch, [entry], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    alert2.assert_awaited_once()
    assert "✅ → ❌" in alert2.await_args.args[1]
    set_alert2.assert_called_once_with(1, "8.8.8.8", "❌")


@pytest.mark.asyncio
async def test_no_change_no_alert_no_write(monkeypatch):
    _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "⚠️")], {"8.8.8.8": 2})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_not_called()
    set_alert.assert_not_called()


@pytest.mark.asyncio
async def test_first_full_check_silent_but_saved(monkeypatch):
    for success, icon in ((0, "❌"), (3, "✅")):
        _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", None)], {"8.8.8.8": success})
        await ml._run_cycle(Mock())
        alert.assert_not_awaited()
        set_alert.assert_called_once_with(1, "8.8.8.8", icon)
        set_status.assert_not_called()


@pytest.mark.asyncio
async def test_first_check_partial_display_only(monkeypatch):
    # первая проверка ⚠️ — только last_status, база остаётся None
    _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", None)], {"8.8.8.8": 1})
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_status.assert_called_once_with(1, "8.8.8.8", "⚠️")
    set_alert.assert_not_called()


@pytest.mark.asyncio
async def test_alert_failure_keeps_base(monkeypatch):
    _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 0})
    alert.side_effect = RuntimeError("telegram down")
    await ml._run_cycle(Mock())  # цикл не падает
    set_alert.assert_not_called()  # база не обновлена — алерт повторится в следующем цикле
    set_status.assert_not_called()


@pytest.mark.asyncio
async def test_same_ip_two_users_dedup_scan(monkeypatch):
    scan, alert, _, set_alert = _setup(
        monkeypatch, [(1, "8.8.8.8", "✅"), (2, "8.8.8.8", "✅")], {"8.8.8.8": 0}
    )
    await ml._run_cycle(Mock())
    assert scan.await_args.args[0] == ["8.8.8.8"]  # один пинг на уникальный IP
    assert alert.await_count == 2  # алерт каждому пользователю
    assert set_alert.call_count == 2


@pytest.mark.asyncio
async def test_empty_watched_no_scan(monkeypatch):
    scan, alert, _, _ = _setup(monkeypatch, [], {})
    await ml._run_cycle(Mock())
    scan.assert_not_awaited()
    alert.assert_not_awaited()


@pytest.mark.asyncio
async def test_alert_shows_username_when_present(monkeypatch):
    entry = {"user_id": 1, "ip": "8.8.8.8", "last_status": "✅", "alert_status": "✅", "username": "oleg"}
    _, alert, _, set_alert = _setup(monkeypatch, [entry], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    text = alert.await_args.args[1]
    assert "Пользователь: @oleg" in text
    assert "Пользователь: 1" not in text
    set_alert.assert_called_once_with(1, "8.8.8.8", "❌")


@pytest.mark.asyncio
async def test_alert_falls_back_to_id_without_username(monkeypatch):
    # SEE_USERNAME=true, но username не задан/не зарегистрирован → показываем id
    entry = {"user_id": 1, "ip": "8.8.8.8", "last_status": "✅", "alert_status": "✅", "username": None}
    _, alert, _, _ = _setup(monkeypatch, [entry], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    assert "Пользователь: 1" in alert.await_args.args[1]


# --- перепроверка смены базы ✅↔❌ (против мигания алертов) ---

@pytest.mark.asyncio
async def test_recheck_confirms_alert_with_interval(monkeypatch):
    _, alert, _, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 0})
    await ml._run_cycle(Mock())
    alert.assert_awaited_once()
    set_alert.assert_called_once_with(1, "8.8.8.8", "❌")
    ml.ping_triple.assert_awaited_once()
    assert ml.ping_triple.await_args.kwargs["interval"] == ml.RECHECK_INTERVAL


@pytest.mark.asyncio
async def test_recheck_refutes_no_alert_base_kept(monkeypatch):
    # скан ❌, перепроверка ✅ — разовый сбой: без алерта, база ✅, отображаемый ⚠️
    _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 0})
    monkeypatch.setattr(
        ml, "ping_triple", AsyncMock(return_value=PingResult("8.8.8.8", "8.8.8.8", 3, 1.0, None))
    )
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_alert.assert_not_called()
    set_status.assert_called_once_with(1, "8.8.8.8", "⚠️")


@pytest.mark.asyncio
async def test_recheck_partial_refutes(monkeypatch):
    # перепроверка ⚠️ — не подтверждение полного статуса, алерта нет
    _, alert, set_status, set_alert = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 0})
    monkeypatch.setattr(
        ml, "ping_triple", AsyncMock(return_value=PingResult("8.8.8.8", "8.8.8.8", 1, 1.0, None))
    )
    await ml._run_cycle(Mock())
    alert.assert_not_awaited()
    set_alert.assert_not_called()
    set_status.assert_called_once_with(1, "8.8.8.8", "⚠️")


@pytest.mark.asyncio
async def test_recheck_cached_per_cycle(monkeypatch):
    # один IP у двух пользователей — одна перепроверка на цикл, алерт каждому
    _, alert, _, set_alert = _setup(
        monkeypatch, [(1, "8.8.8.8", "✅"), (2, "8.8.8.8", "✅")], {"8.8.8.8": 0}
    )
    await ml._run_cycle(Mock())
    ml.ping_triple.assert_awaited_once()
    assert alert.await_count == 2
    assert set_alert.call_count == 2


@pytest.mark.asyncio
async def test_no_recheck_without_base_change(monkeypatch):
    _, alert, _, _ = _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 3})
    await ml._run_cycle(Mock())
    ml.ping_triple.assert_not_awaited()
    alert.assert_not_awaited()


@pytest.mark.asyncio
async def test_monitor_checks_logged(monkeypatch, caplog):
    import logging

    _setup(monkeypatch, [(1, "8.8.8.8", "✅")], {"8.8.8.8": 0})
    with caplog.at_level(logging.INFO, logger="utils.monitor_loop"):
        await ml._run_cycle(Mock())
    messages = [r.getMessage() for r in caplog.records]
    assert any("8.8.8.8 success=0/3" in m for m in messages)
    assert any("перепроверка" in m for m in messages)
