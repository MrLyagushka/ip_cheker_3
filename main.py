"""Сборка бота: Bot, Dispatcher, роутеры, middleware, фоновые задачи, long polling."""
import asyncio
import contextlib
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

import config
from handlers.basic import router_basic
from handlers.middlewares import RegistrationMiddleware
from handlers.monitor import router_monitor
from handlers.scan import router_scan
from utils.db import init_db
from utils.logging_setup import setup_logging
from utils.ping import check_icmp_available

log = logging.getLogger(__name__)


async def main() -> None:
    setup_logging()

    if not config.BOT_TOKEN:
        log.error("BOT_TOKEN не задан. Заполни .env (образец — .env.example).")
        sys.exit(1)

    ok, reason = check_icmp_available()
    if not ok:
        log.error("Preflight ICMP провален: %s", reason)
        print(f"ICMP недоступен: {reason}")
        sys.exit(1)

    init_db()

    bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=None))
    dp = Dispatcher()
    dp.update.outer_middleware(RegistrationMiddleware())
    dp.include_routers(router_basic, router_scan, router_monitor)

    loop_task: asyncio.Task | None = None
    try:
        # контракт для ping-engine-dev: async run_monitor_loop(bot: Bot) -> None
        from utils.monitor_loop import run_monitor_loop

        loop_task = asyncio.create_task(run_monitor_loop(bot))
    except ImportError:
        log.warning("utils/monitor_loop.py отсутствует — фоновый мониторинг не запущен")

    try:
        await dp.start_polling(bot)
    finally:
        if loop_task is not None:
            loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await loop_task
        await bot.session.close()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt, SystemExit):
        asyncio.run(main())
