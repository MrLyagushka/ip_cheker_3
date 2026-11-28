"""Outer middleware: авто-регистрация пользователя при любом апдейте (однократно)."""
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import User

from utils.users import register_user


class RegistrationMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        # кэш зарегистрированных id: не ходить в SQLite на каждый апдейт;
        # INSERT OR IGNORE идемпотентен, так что кэш в памяти безопасен
        self._registered: set[int] = set()

    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = data.get("event_from_user")
        if user is not None and not user.is_bot and user.id not in self._registered:
            register_user(user.id, user.username, user.first_name)
            self._registered.add(user.id)
        return await handler(event, data)
