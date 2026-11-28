"""Реестр активных сканов: {user_id: (task, cancel_event, progress_message)}.

Один активный скан на пользователя (ключ — target_user_id с учётом админ-режима).
"""
import asyncio
from dataclasses import dataclass, field

from aiogram.types import Message


@dataclass
class ActiveScan:
    # task=None — слот зарезервирован, задача ещё не создана (защита от гонки двух /scan)
    task: asyncio.Task | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    progress_message: Message | None = None


_active: dict[int, ActiveScan] = {}


def get_scan(user_id: int) -> ActiveScan | None:
    scan = _active.get(user_id)
    if scan is not None and scan.task is not None and scan.task.done():
        _active.pop(user_id, None)
        return None
    return scan


def register_scan(user_id: int, scan: ActiveScan) -> None:
    _active[user_id] = scan


def unregister_scan(user_id: int) -> None:
    _active.pop(user_id, None)


def cancel_scan(user_id: int) -> bool:
    scan = get_scan(user_id)
    if scan is None:
        return False
    scan.cancel_event.set()
    return True
