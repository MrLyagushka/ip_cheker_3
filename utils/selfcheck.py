"""Self-check до запуска бота: python -m utils.selfcheck.

Проверяет ICMP (preflight + реальный пинг 8.8.8.8) и Telegram (get_me).
Код выхода: 0 — всё OK, 1 — есть FAIL. Токен никогда не печатается.
"""
from __future__ import annotations

import asyncio
import os
import sys

from utils.ping import check_icmp_available, ping_triple


def _get_token() -> str:
    """BOT_TOKEN из config (если уже есть) или из .env/окружения."""
    try:
        import config

        token = getattr(config, "BOT_TOKEN", "") or ""
        if token:
            return token
    except Exception:
        pass
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:
        pass
    return os.getenv("BOT_TOKEN", "")


async def _check_telegram(token: str) -> tuple[bool, str]:
    from aiogram import Bot

    bot = Bot(token=token)
    try:
        me = await asyncio.wait_for(bot.get_me(), timeout=15)
        return True, f"@{me.username}"
    except Exception as e:
        # Только тип ошибки: текст может содержать URL с токеном.
        return False, f"{type(e).__name__} (проверьте BOT_TOKEN и сеть)"
    finally:
        await bot.session.close()


async def _main() -> int:
    ok_all = True

    icmp_ok, instruction = check_icmp_available()
    if icmp_ok:
        print("[OK]   ICMP: системный ping доступен")
    else:
        ok_all = False
        print(f"[FAIL] ICMP: {instruction}")

    if icmp_ok:
        res = await ping_triple("8.8.8.8")
        if res.success > 0:
            print(
                f"[OK]   Ping 8.8.8.8: {res.success}/3, avg {res.avg_ms} ms"
            )
        else:
            ok_all = False
            print(f"[FAIL] Ping 8.8.8.8: {res.error}")

    token = _get_token()
    if not token:
        ok_all = False
        print("[FAIL] Telegram: BOT_TOKEN не задан (config/.env)")
    else:
        tg_ok, detail = await _check_telegram(token)
        print(f"[{'OK' if tg_ok else 'FAIL'}]   Telegram: {detail}")
        ok_all = ok_all and tg_ok

    print("Итог:", "OK — можно запускать бота" if ok_all else "FAIL — см. выше")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
