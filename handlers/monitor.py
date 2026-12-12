"""Мониторинг: /new_ip /my_ip /remove_ip /check_ip."""
import asyncio
import logging

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

import config
from config import IP_LIMIT, PING_THREADS
from utils import monitor, scan_manager, users
from utils.admin import resolve_target
from utils.monitor_loop import RECHECK_INTERVAL
from utils.ping import PingResult, ping_triple, run_scan, status_icon
from utils.scan_manager import ActiveScan
from utils.sender import reply_text, send_alert

log = logging.getLogger(__name__)

router_monitor = Router(name="monitor")


@router_monitor.message(Command("new_ip"))
async def cmd_new_ip(message: Message, command: CommandObject) -> None:
    args = (command.args or "").split()
    user_id, args = resolve_target(message, args)
    if not args:
        await reply_text(message, "Использование: /new_ip 8.8.8.8 1.1.1.1")
        return

    existing = {row["ip"] for row in monitor.get_user_ips(user_id)}
    free = IP_LIMIT - len(existing)
    added: list[str] = []
    duplicates: list[str] = []
    invalid: list[str] = []
    skipped: list[str] = []

    for token in dict.fromkeys(args):
        try:
            ip = monitor.validate_target(token)
        except ValueError as e:
            invalid.append(f"{token}: {e}")
            continue
        if ip in existing or ip in added:
            duplicates.append(ip)
            continue
        if free <= 0:
            skipped.append(ip)
            continue
        monitor.add_ip(user_id, ip)
        added.append(ip)
        free -= 1

    lines = [f"Мониторинг пользователя {user_id}:"]
    if added:
        lines.append("Добавлено: " + ", ".join(added))
    if duplicates:
        lines.append("Уже отслеживаются: " + ", ".join(duplicates))
    if invalid:
        lines.append("Некорректные:\n" + "\n".join(invalid))
    if skipped:
        lines.append(f"Не добавлено (лимит {IP_LIMIT} IP): " + ", ".join(skipped))
    await reply_text(message, "\n".join(lines))


@router_monitor.message(Command("my_ip"))
async def cmd_my_ip(message: Message, command: CommandObject) -> None:
    args = (command.args or "").split()
    user_id, _ = resolve_target(message, args)
    rows = monitor.get_user_ips(user_id)
    if not rows:
        await reply_text(message, "Список мониторинга пуст. Добавление — /new_ip.")
        return
    lines = [f"Мониторинг пользователя {user_id} ({len(rows)}/{IP_LIMIT}):"]
    lines += [f"{row['last_status'] or '—'} {row['ip']}" for row in rows]
    await reply_text(message, "\n".join(lines))


@router_monitor.message(Command("remove_ip"))
async def cmd_remove_ip(message: Message, command: CommandObject) -> None:
    args = (command.args or "").split()
    user_id, args = resolve_target(message, args)
    if not args:
        await reply_text(message, "Использование: /remove_ip 8.8.8.8 1.1.1.1")
        return

    removed: list[str] = []
    not_found: list[str] = []
    for token in dict.fromkeys(args):
        try:
            ip = monitor.validate_target(token)
        except ValueError:
            ip = token
        if monitor.remove_ip(user_id, ip):
            removed.append(ip)
        else:
            not_found.append(ip)

    lines = [f"Мониторинг пользователя {user_id}:"]
    if removed:
        lines.append("Удалено: " + ", ".join(removed))
    if not_found:
        lines.append("Не найдено: " + ", ".join(not_found))
    await reply_text(message, "\n".join(lines))


@router_monitor.message(Command("check_ip"))
async def cmd_check_ip(message: Message, command: CommandObject) -> None:
    args = (command.args or "").split()
    user_id, _ = resolve_target(message, args)
    # SEE_USERNAME: username целевого пользователя из users.db (в админ-режиме — не отправителя)
    owner = (users.get_username(user_id) or user_id) if config.SEE_USERNAME else user_id
    rows = monitor.get_user_ips(user_id)
    if not rows:
        await reply_text(message, "Список мониторинга пуст. Добавление — /new_ip.")
        return
    if scan_manager.get_scan(user_id) is not None:
        await reply_text(message, "У пользователя уже выполняется скан. Отмена — /cancel.")
        return

    cancel_event = asyncio.Event()
    targets = [row["ip"] for row in rows]
    task = asyncio.create_task(run_scan(targets, PING_THREADS, None, cancel_event))
    scan_manager.register_scan(user_id, ActiveScan(task, cancel_event, None))
    try:
        scan_result = await task
    except Exception:
        log.exception("Проверка мониторинга завершилась ошибкой")
        await reply_text(message, "Проверка завершилась ошибкой, подробности в логах.")
        return
    finally:
        scan_manager.unregister_scan(user_id)

    old_status = {row["ip"]: row["last_status"] for row in rows}
    base_status = {row["ip"]: row["alert_status"] for row in rows}
    lines = [f"Проверка мониторинга пользователя {owner}:"]
    rechecked: dict[str, PingResult] = {}
    # паттерн как в utils/monitor_loop.py: алерт до set_alert_status; при сбое отправки
    # база не обновляется (алерт повторится в следующем цикле), сбой одного IP не роняет остальные
    for result in scan_result.results:
        try:
            new = status_icon(result.success)
            old = old_status.get(result.host)
            base = base_status.get(result.host)
            suffix = f" — {result.avg_ms:.1f} ms" if result.avg_ms is not None else ""
            # строка добавляется до обработки: сбой алерта не убирает IP из ответа
            lines.append(f"{new} {result.host}{suffix}")
            if new == "⚠️":
                # ⚠️ базу алертов не меняет — только отображаемый статус
                if old != new:
                    monitor.set_last_status(user_id, result.host, new)
            elif base is None:
                # первая полная проверка — базовая линия без алерта
                monitor.set_alert_status(user_id, result.host, new)
            elif base == new:
                if old != new:
                    monitor.set_last_status(user_id, result.host, new)
            else:
                # смена базы ✅↔❌ — перепроверка с паузами, как в фоновом цикле
                if result.host not in rechecked:
                    rechecked[result.host] = await ping_triple(result.host, interval=RECHECK_INTERVAL)
                if status_icon(rechecked[result.host].success) != new:
                    lines[-1] = f"⚠️ {result.host}{suffix}"
                    if old != "⚠️":
                        monitor.set_last_status(user_id, result.host, "⚠️")
                else:
                    await send_alert(
                        message.bot, f"{new} {result.host}: {base} → {new} (пользователь {owner})"
                    )
                    monitor.set_alert_status(user_id, result.host, new)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("check_ip: ошибка обработки %s (user %s)", result.host, user_id)
    if scan_result.cancelled:
        lines.append("⛔ Проверка отменена командой /cancel — результаты неполные.")
    await reply_text(message, "\n".join(lines))
