"""Self-check до запуска бота: python -m utils.selfcheck.

Проверяет ICMP (preflight + реальный пинг 8.8.8.8) и Telegram (get_me).
Telegram-проверка идёт через config.PROXY_URL (socks5/socks4/http), если
задан — тем же механизмом AiohttpSession(proxy=...), что и в боте.
Код выхода: 0 — всё OK, 1 — есть FAIL. Токен и прокси-URL (пароли) не печатаются.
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


def _get_proxy() -> str | None:
    """PROXY_URL из config (если уже есть) или из .env/окружения."""
    try:
        import config

        proxy = getattr(config, "PROXY_URL", None)
        if proxy:
            return proxy
    except Exception:
        pass
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:
        pass
    return os.getenv("PROXY_URL", "").strip() or None


async def _check_telegram(token: str, proxy: str | None) -> tuple[bool, str]:
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession

    session = AiohttpSession(proxy=proxy) if proxy else AiohttpSession()
    bot = Bot(token=token, session=session)
    try:
        me = await asyncio.wait_for(bot.get_me(), timeout=15)
        via = " (через прокси)" if proxy else ""
        return True, f"@{me.username}{via}"
    except Exception as e:
        # Только тип ошибки: текст может содержать URL с токеном/паролем прокси.
        hint = "проверьте BOT_TOKEN и сеть"
        if proxy:
            hint = "проверьте BOT_TOKEN, PROXY_URL и доступность прокси"
        return False, f"{type(e).__name__} ({hint})"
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
        tg_ok, detail = await _check_telegram(token, _get_proxy())
        print(f"[{'OK' if tg_ok else 'FAIL'}]   Telegram: {detail}")
        ok_all = ok_all and tg_ok

    print("Итог:", "OK — можно запускать бота" if ok_all else "FAIL — см. выше")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
