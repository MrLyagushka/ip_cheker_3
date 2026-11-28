"""Команда /scan: живой прогресс, отмена через /cancel, txt-файл для больших сканов."""
import asyncio
import logging

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from config import PING_THREADS, SCAN_LIMIT
from utils import scan_manager
from utils.admin import resolve_target
from utils.ping import PingResult, TargetError, expand_targets, run_scan, status_icon
from utils.scan_manager import ActiveScan
from utils.sender import answer_text, edit_text, reply_document, reply_text

log = logging.getLogger(__name__)

router_scan = Router(name="scan")

_TXT_THRESHOLD = 256


def format_result_line(result: PingResult) -> str:
    icon = status_icon(result.success)
    addr = result.host
    if result.ip and result.ip != result.host:
        addr = f"{result.host} ({result.ip})"
    parts = [f"{icon} {addr}"]
    if result.avg_ms is not None:
        parts.append(f"{result.avg_ms:.1f} ms")
    if result.error:
        parts.append(result.error)
    return " — ".join(parts)


@router_scan.message(Command("scan"))
async def cmd_scan(message: Message, command: CommandObject) -> None:
    args = (command.args or "").split()
    user_id, args = resolve_target(message, args)
    if not args:
        await reply_text(message, "Использование: /scan 8.8.8.8 1.1.1.1 или /scan 192.168.0.0")
        return

    try:
        targets = expand_targets(args, SCAN_LIMIT)
    except TargetError as e:
        await reply_text(message, str(e))
        return

    if scan_manager.get_scan(user_id) is not None:
        await reply_text(message, "У пользователя уже выполняется скан. Отмена — /cancel.")
        return

    cancel_event = asyncio.Event()
    slot = ActiveScan(None, cancel_event, None)
    # слот резервируется до первого await: два параллельных /scan не пройдут проверку оба
    scan_manager.register_scan(user_id, slot)
    try:
        start_text = f"⏳ Скан: 0/{len(targets)}"
        progress = await answer_text(message, start_text)
        last_text = start_text

        async def progress_cb(done: int, total: int) -> None:
            nonlocal last_text
            text = f"⏳ Скан: {done}/{total}"
            if text == last_text:
                # стартовый вызов progress_cb(0, N): сообщение уже отправлено, edit не нужен
                return
            last_text = text
            try:
                await edit_text(progress, text)
            except TelegramAPIError:
                # прогресс не критичен: сбой редактирования не должен ронять скан
                log.warning("Не удалось обновить сообщение прогресса", exc_info=True)

        task = asyncio.create_task(run_scan(targets, PING_THREADS, progress_cb, cancel_event))
        slot.task = task
        slot.progress_message = progress
        try:
            scan_result = await task
        except Exception:
            log.exception("Скан завершился ошибкой")
            await reply_text(message, "Скан завершился ошибкой, подробности в логах.")
            return
        finally:
            try:
                await progress.delete()
            except TelegramAPIError:
                pass
    finally:
        scan_manager.unregister_scan(user_id)

    header = f"Результаты скана: {len(scan_result.results)}/{len(targets)} адресов"
    if scan_result.cancelled:
        header += "\n⛔ Скан отменён командой /cancel — результаты неполные."
    text = header + "\n\n" + "\n".join(format_result_line(r) for r in scan_result.results)
    await reply_text(message, text)

    if len(targets) >= _TXT_THRESHOLD:
        await reply_document(
            message,
            BufferedInputFile(text.encode("utf-8"), filename="scan_result.txt"),
            caption="Полные результаты скана",
        )
