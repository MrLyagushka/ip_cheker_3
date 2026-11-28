"""Единый helper админ-контекста для /scan /new_ip /my_ip /remove_ip /check_ip."""
from aiogram.types import Message

from config import ADMIN_ID


def resolve_target(message: Message, args: list[str]) -> tuple[int, list[str]]:
    """Админ-синтаксис <команда> <user_id> <аргументы…> — только если отправитель = ADMIN_ID
    и первый аргумент числовой. Иначе контекст — сам отправитель, аргументы не меняются."""
    sender_id = message.from_user.id if message.from_user else 0
    if ADMIN_ID is not None and sender_id == ADMIN_ID and args and args[0].isdigit():
        return int(args[0]), args[1:]
    return sender_id, args
