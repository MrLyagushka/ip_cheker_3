"""Отправка: обрезка >4096, ретраи сетевых ошибок/flood, алерты в ALERT_CHAT_ID с темой."""
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
)

import utils.sender as sender
from utils.sender import MAX_MESSAGE_LEN, edit_text, reply_text, send_alert, send_text, split_text


def _bot():
    bot = Mock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    monkeypatch.setattr(sender.asyncio, "sleep", AsyncMock())


# --- обрезка ---

def test_split_short_text_single_chunk():
    assert split_text("короткий текст") == ["короткий текст"]


def test_split_multiline_chunks_and_content():
    text = "\n".join(f"строка {i}" for i in range(2000))
    chunks = split_text(text)
    assert len(chunks) > 1
    assert all(len(c) <= MAX_MESSAGE_LEN for c in chunks)
    assert "\n".join(chunks) == text  # резка по границам строк, без потерь


def test_split_single_long_line_hard_cut():
    text = "x" * 10000
    chunks = split_text(text)
    assert all(len(c) <= MAX_MESSAGE_LEN for c in chunks)
    assert "".join(chunks) == text


@pytest.mark.asyncio
async def test_send_text_chunks_over_4096():
    bot = _bot()
    await send_text(bot, 1, "x" * 9000)
    assert bot.send_message.await_count == 3
    for call in bot.send_message.await_args_list:
        assert len(call.kwargs["text"]) <= MAX_MESSAGE_LEN


# --- ретраи ---

@pytest.mark.asyncio
async def test_retry_network_error_then_success():
    bot = _bot()
    bot.send_message.side_effect = [TelegramNetworkError(None, "net down"), None]
    await send_text(bot, 1, "hi")
    assert bot.send_message.await_count == 2


@pytest.mark.asyncio
async def test_retry_exhausted_raises():
    bot = _bot()
    bot.send_message.side_effect = TelegramNetworkError(None, "net down")
    with pytest.raises(TelegramNetworkError):
        await send_text(bot, 1, "hi")
    assert bot.send_message.await_count == 3


@pytest.mark.asyncio
async def test_retry_after_flood():
    bot = _bot()
    bot.send_message.side_effect = [TelegramRetryAfter(None, "flood", retry_after=1), None]
    await send_text(bot, 1, "hi")
    assert bot.send_message.await_count == 2


# --- edit_text ---

@pytest.mark.asyncio
async def test_edit_text_truncates(make_message):
    msg = make_message()
    await edit_text(msg, "x" * 5000)
    assert len(msg.edit_text.await_args.kwargs["text"]) == MAX_MESSAGE_LEN


@pytest.mark.asyncio
async def test_edit_text_not_modified_ignored(make_message):
    msg = make_message()
    msg.edit_text.side_effect = TelegramBadRequest(None, "Bad Request: message is not modified")
    await edit_text(msg, "same")  # не должно бросать


@pytest.mark.asyncio
async def test_edit_text_other_bad_request_raises(make_message):
    msg = make_message()
    msg.edit_text.side_effect = TelegramBadRequest(None, "Bad Request: message to edit not found")
    with pytest.raises(TelegramBadRequest):
        await edit_text(msg, "x")


# --- алерты и темы ---

@pytest.mark.asyncio
async def test_send_alert_to_alert_chat_with_thread(monkeypatch):
    monkeypatch.setattr(sender, "ALERT_CHAT_ID", -100123)
    monkeypatch.setattr(sender, "ALERT_THREAD_ID", 7)
    bot = _bot()
    await send_alert(bot, "алерт")
    kwargs = bot.send_message.await_args.kwargs
    assert kwargs["chat_id"] == -100123
    assert kwargs["message_thread_id"] == 7


@pytest.mark.asyncio
async def test_send_alert_skipped_without_chat(monkeypatch):
    monkeypatch.setattr(sender, "ALERT_CHAT_ID", None)
    bot = _bot()
    await send_alert(bot, "алерт")
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_reply_text_keeps_thread(make_message):
    msg = make_message(thread_id=55)
    await reply_text(msg, "ответ")
    kwargs = msg.bot.send_message.await_args.kwargs
    assert kwargs["chat_id"] == msg.chat.id
    assert kwargs["message_thread_id"] == 55
