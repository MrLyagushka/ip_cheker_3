"""Фоновый цикл мониторинга: раз в CHECK_INTERVAL пингует все watched IP.

Алерт — при смене базы алертов alert_status (только ✅/❌): полный доступ ↔
полностью недоступен, даже через промежуточный ⚠️ (цепочка ✅→⚠️→❌ даёт
алерт «✅ → ❌»). ⚠️ обновляет только отображаемый last_status (для /my_ip)
и базу не меняет. Первая полная проверка (alert_status=None) молчит.
База сохраняется после успешной отправки алерта; если send_alert упал —
alert_status не обновляется, алерт повторится в следующем цикле.
"""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import config
from utils import monitor, sender
from utils.ping import run_scan, status_icon

if TYPE_CHECKING:
    from aiogram import Bot

log = logging.getLogger(__name__)


async def _run_cycle(bot: "Bot") -> None:
    watched = await asyncio.to_thread(monitor.get_all_watched)
    if not watched:
        return

    ips = list(dict.fromkeys(entry["ip"] for entry in watched))
    scan = await run_scan(ips, config.PING_THREADS)
    by_ip = {r.host: r for r in scan.results}

    for entry in watched:
        user_id, ip = entry["user_id"], entry["ip"]
        try:
            res = by_ip.get(ip)
            if res is None:
                log.warning("monitor: нет результата для %s", ip)
                continue
            new = status_icon(res.success)
            old = entry.get("last_status")
            base = entry.get("alert_status")
            if new == "⚠️":
                # ⚠️ базу алертов не меняет — только отображаемый статус.
                if old != new:
                    await asyncio.to_thread(monitor.set_last_status, user_id, ip, new)
                continue
            if base is None:
                # Первая полная проверка — базовая линия без алерта.
                await asyncio.to_thread(monitor.set_alert_status, user_id, ip, new)
                continue
            if base == new:
                if old != new:
                    await asyncio.to_thread(monitor.set_last_status, user_id, ip, new)
                continue
            # username появляется в entry только при SEE_USERNAME=True; без username — id
            owner = f"@{entry['username']}" if entry.get("username") else user_id
            text = (
                f"Мониторинг: {ip}\n"
                f"Пользователь: {owner}\n"
                f"Статус: {base} → {new}"
            )
            await sender.send_alert(bot, text)
            await asyncio.to_thread(monitor.set_alert_status, user_id, ip, new)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("monitor: ошибка обработки %s (user %s)", ip, user_id)


async def run_monitor_loop(bot: "Bot") -> None:
    """Бесконечный цикл; отмена задачи корректная (CancelledError наружу)."""
    while True:
        try:
            await _run_cycle(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("monitor: цикл упал, продолжаем")
        await asyncio.sleep(config.CHECK_INTERVAL)


# Совместимость со старым именем контракта.
monitor_loop = run_monitor_loop
