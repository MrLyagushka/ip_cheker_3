"""Служебные команды: /start /help /id /cancel. Админ-синтаксис к ним не применяется."""
from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from config import IP_LIMIT, SCAN_LIMIT
from utils import scan_manager
from utils.sender import reply_text

router_basic = Router(name="basic")

_COMMANDS_SHORT = (
    "/scan — проверка IP/хостов (тройной пинг)\n"
    "/new_ip — добавить IP в мониторинг\n"
    "/my_ip — список отслеживаемых IP\n"
    "/remove_ip — удалить IP из мониторинга\n"
    "/check_ip — мгновенная проверка своих IP\n"
    "/help — справка, /id — id чата и темы, /cancel — отмена"
)

_HELP_TEXT = (
    "Справка\n\n"
    "/scan 8.8.8.8 1.1.1.1 — проверка нескольких адресов через пробел\n"
    f"/scan 192.168.0.0/24 10.0.0.0/24 — несколько подсетей через пробел; лимит — {SCAN_LIMIT} адреса за скан\n"
    "/scan 192.168.0.0 — сокращение для целой /24 (256 адресов)\n"
    "Статусы: ✅ 3/3, ⚠️ 1–2/3, ❌ 0/3.\n"
    "Подсети — сводка по каждой: количество и % ✅/⚠️/❌. "
    "Одиночные IP — построчно со средним временем ответа.\n"
    "Большие сканы (от 256 адресов) дополнительно приходят одним txt-файлом "
    "с полными результатами.\n\n"
    f"/new_ip 8.8.8.8 1.1.1.1 — добавить в мониторинг (до {IP_LIMIT} IP)\n"
    "/my_ip — список со статусами\n"
    "/remove_ip 8.8.8.8 — удалить (можно несколько через пробел)\n"
    "/check_ip — мгновенная проверка всех своих IP\n"
    "Фоновый мониторинг раз в час; алерты — при смене ✅↔❌ (с перепроверкой).\n\n"
    "/id — chat_id и id темы для настройки алертов\n"
    "/cancel — сброс ввода и отмена выполняющегося скана\n"
    "/cancel отменяет скан, запущенный вами; скан, запущенный админом за другого "
    "пользователя, отменяется /cancel того пользователя.\n\n"
    "Админ-режим: <команда> <user_id> <аргументы…> для /scan /new_ip /my_ip "
    "/remove_ip /check_ip — выполнение в контексте другого пользователя."
)


@router_basic.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await reply_text(message, "Привет! Я бот проверки IP-адресов (тройной ICMP-пинг).\n\n" + _COMMANDS_SHORT)


@router_basic.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await reply_text(message, _HELP_TEXT)


@router_basic.message(Command("id"))
async def cmd_id(message: Message) -> None:
    thread = message.message_thread_id if message.message_thread_id is not None else "—"
    user_id = message.from_user.id if message.from_user else "—"
    await reply_text(
        message,
        f"chat_id: {message.chat.id}\nthread_id: {thread}\nuser_id: {user_id}",
    )


@router_basic.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    stopped = scan_manager.cancel_scan(message.from_user.id) if message.from_user else False
    if stopped:
        await reply_text(message, "⛔ Скан отменён, ввод сброшен.")
    else:
        await reply_text(message, "Нечего отменять: активных сканов и ввода нет.")
