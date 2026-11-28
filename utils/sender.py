"""Единый сервис отправки: обрезка под 4096, ретраи сетевых ошибок и flood-ограничений.

Контракт для utils/monitor_loop.py: send_alert(bot, text).
"""
import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import BufferedInputFile, Message

from config import ALERT_CHAT_ID, ALERT_THREAD_ID

log = logging.getLogger(__name__)

MAX_MESSAGE_LEN = 4096
_RETRIES = 3


def split_text(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    """Режет текст на куски <= limit, стараясь резать по границам строк."""
    chunks: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    if rest:
        chunks.append(rest)
    return chunks


async def _call_with_retry(method, *args, **kwargs):
    for attempt in range(_RETRIES):
        try:
            return await method(*args, **kwargs)
        except TelegramRetryAfter as e:
            if attempt == _RETRIES - 1:
                raise
            await asyncio.sleep(e.retry_after + 0.1)
        except (TelegramNetworkError, TelegramServerError):
            if attempt == _RETRIES - 1:
                raise
            await asyncio.sleep(1 + attempt)


async def send_text(bot: Bot, chat_id: int, text: str, message_thread_id: int | None = None) -> None:
    for chunk in split_text(text):
        await _call_with_retry(
            bot.send_message, chat_id=chat_id, text=chunk, message_thread_id=message_thread_id
        )


async def reply_text(message: Message, text: str) -> None:
    """Ответ в чат вызова, в ту же тему супергруппы."""
    await send_text(message.bot, message.chat.id, text, message.message_thread_id)


async def answer_text(message: Message, text: str) -> Message:
    """Отправка с ретраями и возвратом Message — для сообщений, которые потом редактируются/удаляются."""
    return await _call_with_retry(message.answer, text=text)


async def reply_document(message: Message, document: BufferedInputFile, caption: str | None = None) -> None:
    await _call_with_retry(
        message.bot.send_document,
        chat_id=message.chat.id,
        document=document,
        caption=caption,
        message_thread_id=message.message_thread_id,
    )


async def edit_text(message: Message, text: str) -> None:
    """Редактирование сообщения (живой прогресс); «message is not modified» игнорируется."""
    try:
        await _call_with_retry(message.edit_text, text=text[:MAX_MESSAGE_LEN])
    except TelegramBadRequest as e:
        if "message is not modified" in str(e):
            return
        raise


async def send_alert(bot: Bot, text: str) -> None:
    if ALERT_CHAT_ID is None:
        log.warning("ALERT_CHAT_ID не задан — алерт пропущен: %s", text)
        return
    await send_text(bot, ALERT_CHAT_ID, text, ALERT_THREAD_ID)
