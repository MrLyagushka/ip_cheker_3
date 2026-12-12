"""Хендлеры: /scan /new_ip /my_ip /remove_ip /check_ip /cancel + реестр сканов.

Движок пинга и отправка — моки; БД — временная (tmp_db).
"""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

import config
import handlers.basic as hb
import handlers.monitor as hm
import handlers.scan as hs
import utils.admin as admin
import utils.scan_manager as sm
from utils import monitor
from utils.ping import PingResult, ScanResult
from utils.scan_manager import ActiveScan
from utils.users import register_user


def _fake_scan():
    task = Mock()
    task.done.return_value = False
    return ActiveScan(task=task, cancel_event=asyncio.Event(), progress_message=None)


def _reply_text(mock):
    return mock.reply.await_args.args[1]


# --- /scan ---

@pytest.mark.asyncio
async def test_scan_no_args_usage(scan_mocks, make_message, command):
    await hs.cmd_scan(make_message(), command(None))
    assert "Использование" in _reply_text(scan_mocks)
    scan_mocks.run.assert_not_awaited()


@pytest.mark.asyncio
async def test_scan_invalid_target(scan_mocks, make_message, command):
    await hs.cmd_scan(make_message(), command("999.9.9.9"))
    assert "Некорректный" in _reply_text(scan_mocks)
    scan_mocks.run.assert_not_awaited()


@pytest.mark.asyncio
async def test_scan_over_1024_rejected(scan_mocks, make_message, command):
    ips = " ".join(f"10.{i // 256}.{i % 256}.1" for i in range(1025))
    await hs.cmd_scan(make_message(), command(ips))
    assert "лимит" in _reply_text(scan_mocks)
    scan_mocks.run.assert_not_awaited()


@pytest.mark.asyncio
async def test_scan_busy_user_rejected(scan_mocks, make_message, command):
    sm.register_scan(42, _fake_scan())
    try:
        await hs.cmd_scan(make_message(), command("8.8.8.8"))
        assert "уже выполняется" in _reply_text(scan_mocks)
        scan_mocks.run.assert_not_awaited()
    finally:
        sm.unregister_scan(42)


@pytest.mark.asyncio
async def test_scan_success_result_and_cleanup(scan_mocks, make_message, command):
    scan_mocks.run.return_value = ScanResult(
        [
            PingResult("8.8.8.8", "8.8.8.8", 3, 12.3, None),
            PingResult("1.1.1.1", "1.1.1.1", 0, None, "Нет ответа на 3 пинга"),
        ],
        False,
    )
    msg = make_message()
    await hs.cmd_scan(msg, command("8.8.8.8 1.1.1.1"))
    text = _reply_text(scan_mocks)
    assert "✅ 8.8.8.8" in text and "12.3 ms" in text
    assert "❌ 1.1.1.1" in text and "2/2" in text
    assert scan_mocks.run.await_args.args[0] == ["8.8.8.8", "1.1.1.1"]
    progress = msg.answer.return_value
    progress.delete.assert_awaited()
    assert sm.get_scan(42) is None
    scan_mocks.doc.assert_not_awaited()  # маленький скан — без txt


@pytest.mark.asyncio
async def test_scan_cancelled_marked(scan_mocks, make_message, command):
    scan_mocks.run.return_value = ScanResult([PingResult("8.8.8.8", "8.8.8.8", 3, 1.0, None)], True)
    await hs.cmd_scan(make_message(), command("8.8.8.8 1.1.1.1"))
    assert "отменён" in _reply_text(scan_mocks)


@pytest.mark.asyncio
async def test_scan_24_gets_txt_file(scan_mocks, make_message, command):
    scan_mocks.run.return_value = ScanResult([PingResult("192.168.0.1", "192.168.0.1", 3, 1.0, None)], False)
    await hs.cmd_scan(make_message(), command("192.168.0.0/24"))
    assert len(scan_mocks.run.await_args.args[0]) == 256
    scan_mocks.doc.assert_awaited_once()


@pytest.mark.asyncio
async def test_scan_admin_context(monkeypatch, scan_mocks, make_message, command):
    monkeypatch.setattr(admin, "ADMIN_ID", 999)
    seen = {}

    async def fake_run(targets, concurrency, progress_cb=None, cancel_event=None):
        seen["targets"] = targets
        seen["scan_123"] = sm.get_scan(123)
        seen["scan_999"] = sm.get_scan(999)
        return ScanResult([], False)

    monkeypatch.setattr(hs, "run_scan", fake_run)
    await hs.cmd_scan(make_message(user_id=999), command("123 8.8.8.8"))
    assert seen["targets"] == ["8.8.8.8"]
    assert seen["scan_123"] is not None  # скан зарегистрирован на целевого пользователя
    assert seen["scan_999"] is None
    assert sm.get_scan(123) is None


# --- /scan: сводка по подсетям, одиночные IP построчно ---

def _subnet_results(prefix="192.168.0", n=256, full=10, partial=2):
    results = []
    for i in range(n):
        ip = f"{prefix}.{i}"
        s = 3 if i < full else 1 if i < full + partial else 0
        results.append(
            PingResult(ip, ip, s, 1.0 if s else None, None if s else "Нет ответа на 3 пинга")
        )
    return results


@pytest.mark.asyncio
async def test_scan_subnet_summary_instead_of_per_ip(scan_mocks, make_message, command):
    scan_mocks.run.return_value = ScanResult(_subnet_results(), False)
    await hs.cmd_scan(make_message(), command("192.168.0.0/24"))
    text = _reply_text(scan_mocks)
    assert "192.168.0.0/24:" in text
    assert "✅ 10 (3.9%)" in text
    assert "⚠️ 2 (0.8%)" in text
    assert "❌ 244 (95.3%)" in text
    assert "192.168.0.1 —" not in text  # построчных IP в чате нет
    scan_mocks.doc.assert_awaited_once()  # 256 адресов — txt с полными результатами


@pytest.mark.asyncio
async def test_scan_many_singles_still_per_ip(scan_mocks, make_message, command):
    ips = [f"10.0.0.{i}" for i in range(1, 41)]
    scan_mocks.run.return_value = ScanResult(
        [
            PingResult(ip, ip, 3 if i % 2 else 0, 1.0 if i % 2 else None, None if i % 2 else "Нет ответа")
            for i, ip in enumerate(ips)
        ],
        False,
    )
    await hs.cmd_scan(make_message(), command(" ".join(ips)))
    text = _reply_text(scan_mocks)
    for ip in ips:
        assert ip in text
    assert "❌ 10.0.0.1 — Нет ответа" in text
    assert "✅ 10.0.0.2 — 1.0 ms" in text
    assert "%" not in text  # одиночные IP — без сводки, сколько бы их ни было
    scan_mocks.doc.assert_not_awaited()


@pytest.mark.asyncio
async def test_scan_mixed_keeps_input_order(scan_mocks, make_message, command):
    results = (
        [PingResult("8.8.8.8", "8.8.8.8", 3, 12.3, None)]
        + _subnet_results()
        + [PingResult("1.1.1.1", "1.1.1.1", 0, None, "Нет ответа на 3 пинга")]
    )
    scan_mocks.run.return_value = ScanResult(results, False)
    await hs.cmd_scan(make_message(), command("8.8.8.8 192.168.0.0/24 1.1.1.1"))
    text = _reply_text(scan_mocks)
    assert text.index("✅ 8.8.8.8") < text.index("192.168.0.0/24:") < text.index("❌ 1.1.1.1")


@pytest.mark.asyncio
async def test_scan_two_subnets_one_txt(scan_mocks, make_message, command):
    scan_mocks.run.return_value = ScanResult(
        _subnet_results("192.168.0") + _subnet_results("10.0.0"), False
    )
    await hs.cmd_scan(make_message(), command("192.168.0.0/24 10.0.0.0/24"))
    assert len(scan_mocks.run.await_args.args[0]) == 512
    text = _reply_text(scan_mocks)
    assert "192.168.0.0/24:" in text and "10.0.0.0/24:" in text
    scan_mocks.doc.assert_awaited_once()  # несколько подсетей — всё равно один txt
    content = scan_mocks.doc.await_args.args[1].data.decode("utf-8")
    assert "192.168.0.0/24:" in content  # сводка в шапке файла
    assert "✅ 192.168.0.0 — 1.0 ms" in content  # полный построчный список


@pytest.mark.asyncio
async def test_scan_cancelled_partial_summary(scan_mocks, make_message, command):
    scan_mocks.run.return_value = ScanResult(_subnet_results(n=100), True)
    await hs.cmd_scan(make_message(), command("192.168.0.0/24"))
    text = _reply_text(scan_mocks)
    assert "отменён" in text
    assert "проверено 100 из 256" in text
    assert "✅ 10 (10.0%)" in text  # проценты от проверенных


@pytest.mark.asyncio
async def test_scan_cancelled_zero_checked_group(scan_mocks, make_message, command):
    scan_mocks.run.return_value = ScanResult([], True)
    await hs.cmd_scan(make_message(), command("192.168.0.0/24"))
    assert "192.168.0.0/24: проверено 0 из 256" in _reply_text(scan_mocks)


# --- /new_ip ---

@pytest.mark.asyncio
async def test_new_ip_adds(tmp_db, mon_mocks, make_message, command):
    await hm.cmd_new_ip(make_message(), command("8.8.8.8 1.1.1.1"))
    assert len(monitor.get_user_ips(42)) == 2
    assert "Добавлено" in _reply_text(mon_mocks)


@pytest.mark.asyncio
async def test_new_ip_duplicate(tmp_db, mon_mocks, make_message, command):
    monitor.add_ip(42, "8.8.8.8")
    await hm.cmd_new_ip(make_message(), command("8.8.8.8"))
    assert "Уже отслеживаются" in _reply_text(mon_mocks)
    assert len(monitor.get_user_ips(42)) == 1


@pytest.mark.asyncio
async def test_new_ip_invalid(tmp_db, mon_mocks, make_message, command):
    await hm.cmd_new_ip(make_message(), command("bad!"))
    assert "Некорректные" in _reply_text(mon_mocks)
    assert monitor.get_user_ips(42) == []


@pytest.mark.asyncio
async def test_new_ip_does_not_expand_cidr(tmp_db, mon_mocks, make_message, command):
    await hm.cmd_new_ip(make_message(), command("192.168.0.0/24"))
    assert "Некорректные" in _reply_text(mon_mocks)
    assert monitor.get_user_ips(42) == []


@pytest.mark.asyncio
async def test_new_ip_101st_rejected(tmp_db, mon_mocks, make_message, command):
    for i in range(1, 101):
        monitor.add_ip(42, f"10.0.0.{i}")
    await hm.cmd_new_ip(make_message(), command("10.0.0.101"))
    assert "лимит 100" in _reply_text(mon_mocks)
    assert len(monitor.get_user_ips(42)) == 100


@pytest.mark.asyncio
async def test_new_ip_admin_context(tmp_db, monkeypatch, mon_mocks, make_message, command):
    monkeypatch.setattr(admin, "ADMIN_ID", 999)
    await hm.cmd_new_ip(make_message(user_id=999), command("123 8.8.8.8"))
    assert len(monitor.get_user_ips(123)) == 1
    assert monitor.get_user_ips(999) == []


# --- /my_ip ---

@pytest.mark.asyncio
async def test_my_ip_empty(tmp_db, mon_mocks, make_message, command):
    await hm.cmd_my_ip(make_message(), command(None))
    assert "пуст" in _reply_text(mon_mocks)


@pytest.mark.asyncio
async def test_my_ip_statuses_and_dash(tmp_db, mon_mocks, make_message, command):
    monitor.add_ip(42, "8.8.8.8")
    monitor.add_ip(42, "1.1.1.1")
    monitor.set_last_status(42, "1.1.1.1", "✅")
    await hm.cmd_my_ip(make_message(), command(None))
    text = _reply_text(mon_mocks)
    assert "— 8.8.8.8" in text  # None → прочерк
    assert "✅ 1.1.1.1" in text


# --- /remove_ip ---

@pytest.mark.asyncio
async def test_remove_ip_multiple(tmp_db, mon_mocks, make_message, command):
    monitor.add_ip(42, "8.8.8.8")
    monitor.add_ip(42, "1.1.1.1")
    await hm.cmd_remove_ip(make_message(), command("8.8.8.8 1.1.1.1"))
    assert monitor.get_user_ips(42) == []
    assert "Удалено" in _reply_text(mon_mocks)


@pytest.mark.asyncio
async def test_remove_ip_not_found(tmp_db, mon_mocks, make_message, command):
    await hm.cmd_remove_ip(make_message(), command("9.9.9.9"))
    assert "Не найдено" in _reply_text(mon_mocks)


# --- /check_ip ---

@pytest.mark.asyncio
async def test_check_ip_empty(tmp_db, mon_mocks, make_message, command):
    await hm.cmd_check_ip(make_message(), command(None))
    assert "пуст" in _reply_text(mon_mocks)
    mon_mocks.run.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_ip_alert_on_change_only(tmp_db, mon_mocks, make_message, command):
    monitor.add_ip(42, "8.8.8.8")
    monitor.add_ip(42, "1.1.1.1")
    monitor.set_alert_status(42, "8.8.8.8", "✅")  # смена ✅→❌ → алерт
    # 1.1.1.1: alert_status None → первая полная проверка, без алерта
    mon_mocks.run.return_value = ScanResult(
        [
            PingResult("8.8.8.8", "8.8.8.8", 0, None, "Нет ответа"),
            PingResult("1.1.1.1", "1.1.1.1", 3, 5.0, None),
        ],
        False,
    )
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_awaited_once()
    assert "✅ → ❌" in mon_mocks.alert.await_args.args[1]
    statuses = {r["ip"]: r["last_status"] for r in monitor.get_user_ips(42)}
    assert statuses == {"8.8.8.8": "❌", "1.1.1.1": "✅"}
    assert sm.get_scan(42) is None


@pytest.mark.asyncio
async def test_check_ip_no_change_no_alert(tmp_db, mon_mocks, make_message, command):
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "✅")
    mon_mocks.run.return_value = ScanResult([PingResult("8.8.8.8", "8.8.8.8", 3, 1.0, None)], False)
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_ip_busy_rejected(tmp_db, mon_mocks, make_message, command):
    monitor.add_ip(42, "8.8.8.8")
    sm.register_scan(42, _fake_scan())
    try:
        await hm.cmd_check_ip(make_message(), command(None))
        assert "уже выполняется" in _reply_text(mon_mocks)
        mon_mocks.run.assert_not_awaited()
    finally:
        sm.unregister_scan(42)


def _check_ip_down_setup():
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "✅")
    return ScanResult([PingResult("8.8.8.8", "8.8.8.8", 0, None, "Нет ответа")], False)


@pytest.mark.asyncio
async def test_check_ip_alert_username_flag_on(tmp_db, mon_mocks, make_message, command, monkeypatch):
    register_user(42, "oleg", "Oleg")
    mon_mocks.run.return_value = _check_ip_down_setup()
    monkeypatch.setattr(config, "SEE_USERNAME", True)
    await hm.cmd_check_ip(make_message(), command(None))
    text = mon_mocks.alert.await_args.args[1]
    assert "(пользователь oleg)" in text
    assert "(пользователь 42)" not in text
    assert "Проверка мониторинга пользователя oleg:" in _reply_text(mon_mocks)


@pytest.mark.asyncio
async def test_check_ip_alert_username_flag_off(tmp_db, mon_mocks, make_message, command, monkeypatch):
    register_user(42, "oleg", "Oleg")
    mon_mocks.run.return_value = _check_ip_down_setup()
    monkeypatch.setattr(config, "SEE_USERNAME", False)
    await hm.cmd_check_ip(make_message(), command(None))
    assert "(пользователь 42)" in mon_mocks.alert.await_args.args[1]
    assert "Проверка мониторинга пользователя 42:" in _reply_text(mon_mocks)


@pytest.mark.asyncio
async def test_check_ip_full_to_partial_no_alert(tmp_db, mon_mocks, make_message, command):
    # ✅ → ⚠️ — без алерта, отображаемый статус обновлён, база алертов не тронута
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "✅")
    mon_mocks.run.return_value = ScanResult([PingResult("8.8.8.8", "8.8.8.8", 2, 3.0, None)], False)
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_not_awaited()
    row = monitor.get_user_ips(42)[0]
    assert row["last_status"] == "⚠️" and row["alert_status"] == "✅"
    assert "⚠️ 8.8.8.8" in _reply_text(mon_mocks)


@pytest.mark.asyncio
async def test_check_ip_partial_to_full_no_alert(tmp_db, mon_mocks, make_message, command):
    # база ✅, last ⚠️, новый ✅ — болтанка без алерта, отображаемый статус обновлён
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "✅")
    monitor.set_last_status(42, "8.8.8.8", "⚠️")
    mon_mocks.run.return_value = ScanResult([PingResult("8.8.8.8", "8.8.8.8", 3, 1.0, None)], False)
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_not_awaited()
    assert monitor.get_user_ips(42)[0]["last_status"] == "✅"
    assert "✅ 8.8.8.8" in _reply_text(mon_mocks)


@pytest.mark.asyncio
async def test_check_ip_dead_to_partial_no_alert(tmp_db, mon_mocks, make_message, command):
    # ❌ → ⚠️ — без алерта, база остаётся ❌
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "❌")
    mon_mocks.run.return_value = ScanResult([PingResult("8.8.8.8", "8.8.8.8", 1, 3.0, None)], False)
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_not_awaited()
    row = monitor.get_user_ips(42)[0]
    assert row["last_status"] == "⚠️" and row["alert_status"] == "❌"


@pytest.mark.asyncio
async def test_check_ip_partial_to_dead_alerts_from_base(tmp_db, mon_mocks, make_message, command):
    # база ✅, last ⚠️, новый ❌ — падение через частичную доступность, алерт «✅ → ❌»
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "✅")
    monitor.set_last_status(42, "8.8.8.8", "⚠️")
    mon_mocks.run.return_value = ScanResult([PingResult("8.8.8.8", "8.8.8.8", 0, None, "Нет ответа")], False)
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_awaited_once()
    assert "✅ → ❌" in mon_mocks.alert.await_args.args[1]
    row = monitor.get_user_ips(42)[0]
    assert row["last_status"] == "❌" and row["alert_status"] == "❌"


@pytest.mark.asyncio
async def test_check_ip_partial_to_full_alerts_from_base(tmp_db, mon_mocks, make_message, command):
    # база ❌, last ⚠️, новый ✅ — восстановление через частичную доступность, алерт «❌ → ✅»
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "❌")
    monitor.set_last_status(42, "8.8.8.8", "⚠️")
    mon_mocks.run.return_value = ScanResult([PingResult("8.8.8.8", "8.8.8.8", 3, 1.0, None)], False)
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_awaited_once()
    assert "❌ → ✅" in mon_mocks.alert.await_args.args[1]
    row = monitor.get_user_ips(42)[0]
    assert row["last_status"] == "✅" and row["alert_status"] == "✅"


@pytest.mark.asyncio
async def test_check_ip_dead_to_full_alerts(tmp_db, mon_mocks, make_message, command):
    # ❌ → ✅ — прямой переход, алерт
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "❌")
    mon_mocks.run.return_value = ScanResult([PingResult("8.8.8.8", "8.8.8.8", 3, 1.0, None)], False)
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_awaited_once()
    assert "❌ → ✅" in mon_mocks.alert.await_args.args[1]
    assert monitor.get_user_ips(42)[0]["last_status"] == "✅"


@pytest.mark.asyncio
async def test_check_ip_alert_username_unknown_falls_back_to_id(tmp_db, mon_mocks, make_message, command, monkeypatch):
    mon_mocks.run.return_value = _check_ip_down_setup()  # пользователь 42 не зарегистрирован
    monkeypatch.setattr(config, "SEE_USERNAME", True)
    await hm.cmd_check_ip(make_message(), command(None))
    assert "(пользователь 42)" in mon_mocks.alert.await_args.args[1]


@pytest.mark.asyncio
async def test_check_ip_alert_admin_mode_uses_target_username(tmp_db, mon_mocks, make_message, command, monkeypatch):
    register_user(42, "admin_user", "Admin")
    register_user(7, "target_user", "Target")
    monitor.add_ip(7, "8.8.8.8")
    monitor.set_alert_status(7, "8.8.8.8", "✅")
    mon_mocks.run.return_value = ScanResult(
        [PingResult("8.8.8.8", "8.8.8.8", 0, None, "Нет ответа")], False
    )
    monkeypatch.setattr(config, "SEE_USERNAME", True)
    monkeypatch.setattr(admin, "ADMIN_ID", 42)
    await hm.cmd_check_ip(make_message(user_id=42), command("7"))
    text = mon_mocks.alert.await_args.args[1]
    assert "(пользователь target_user)" in text
    assert "admin_user" not in text and "(пользователь 7)" not in text


@pytest.mark.asyncio
async def test_check_ip_recheck_confirms_alert(tmp_db, mon_mocks, make_message, command):
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "✅")
    mon_mocks.run.return_value = ScanResult(
        [PingResult("8.8.8.8", "8.8.8.8", 0, None, "Нет ответа")], False
    )
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_awaited_once()
    mon_mocks.recheck.assert_awaited_once()
    assert mon_mocks.recheck.await_args.kwargs["interval"] > 0
    assert monitor.get_user_ips(42)[0]["alert_status"] == "❌"


@pytest.mark.asyncio
async def test_check_ip_recheck_refutes_no_alert(tmp_db, mon_mocks, make_message, command):
    # скан ❌, перепроверка ✅ — без алерта, база ✅, отображаемый ⚠️
    monitor.add_ip(42, "8.8.8.8")
    monitor.set_alert_status(42, "8.8.8.8", "✅")
    mon_mocks.run.return_value = ScanResult(
        [PingResult("8.8.8.8", "8.8.8.8", 0, None, "Нет ответа")], False
    )
    mon_mocks.recheck.side_effect = None
    mon_mocks.recheck.return_value = PingResult("8.8.8.8", "8.8.8.8", 3, 1.0, None)
    await hm.cmd_check_ip(make_message(), command(None))
    mon_mocks.alert.assert_not_awaited()
    row = monitor.get_user_ips(42)[0]
    assert row["last_status"] == "⚠️" and row["alert_status"] == "✅"
    assert "⚠️ 8.8.8.8" in _reply_text(mon_mocks)


# --- /cancel и реестр сканов ---

@pytest.mark.asyncio
async def test_cancel_clears_fsm_no_scan(monkeypatch, make_message):
    reply = AsyncMock()
    monkeypatch.setattr(hb, "reply_text", reply)
    state = Mock()
    state.clear = AsyncMock()
    await hb.cmd_cancel(make_message(), state)
    state.clear.assert_awaited_once()
    assert "Нечего отменять" in reply.await_args.args[1]


@pytest.mark.asyncio
async def test_cancel_stops_active_scan(monkeypatch, make_message):
    reply = AsyncMock()
    monkeypatch.setattr(hb, "reply_text", reply)
    state = Mock()
    state.clear = AsyncMock()
    scan = _fake_scan()
    sm.register_scan(42, scan)
    try:
        await hb.cmd_cancel(make_message(), state)
        state.clear.assert_awaited_once()
        assert scan.cancel_event.is_set()
        assert "отменён" in reply.await_args.args[1]
    finally:
        sm.unregister_scan(42)


def test_scan_manager_register_cancel_cleanup():
    assert sm.get_scan(7) is None
    assert sm.cancel_scan(7) is False
    scan = _fake_scan()
    sm.register_scan(7, scan)
    assert sm.get_scan(7) is scan
    assert sm.cancel_scan(7) is True
    assert scan.cancel_event.is_set()
    sm.unregister_scan(7)
    assert sm.get_scan(7) is None


def test_scan_manager_done_task_auto_cleanup():
    scan = _fake_scan()
    scan.task.done.return_value = True
    sm.register_scan(8, scan)
    assert sm.get_scan(8) is None
    assert sm.cancel_scan(8) is False
