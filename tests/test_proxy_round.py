"""Регрессии на прокси-раунд: сборка сессии в main, selfcheck через прокси,
шов PingSource. Сети нет — Bot/сессии моки; рабочий код не меняется.
"""
import inspect
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import config
import utils.ping as ping
import utils.selfcheck as selfcheck
from utils.ping import LOCAL_SOURCE, PingResult, ping_triple, run_scan


# --- main: сборка сессии и секретобезопасный лог ---

@pytest.fixture
def main_mocks(monkeypatch):
    import main as main_mod
    import utils.monitor_loop as ml

    bot = Mock()
    bot.session.close = AsyncMock()
    dp = Mock()
    dp.start_polling = AsyncMock()
    session = Mock()
    session.close = AsyncMock()
    m = SimpleNamespace(
        bot=bot,
        dp=dp,
        session=session,
        Bot=Mock(return_value=bot),
        Dispatcher=Mock(return_value=dp),
        Session=Mock(return_value=session),
    )
    monkeypatch.setattr(main_mod, "setup_logging", Mock())
    monkeypatch.setattr(main_mod, "check_icmp_available", lambda: (True, ""))
    monkeypatch.setattr(main_mod, "init_db", Mock())  # рабочую db/ не трогаем
    monkeypatch.setattr(main_mod, "Bot", m.Bot)
    monkeypatch.setattr(main_mod, "Dispatcher", m.Dispatcher)
    monkeypatch.setattr(main_mod, "AiohttpSession", m.Session)
    monkeypatch.setattr(main_mod.config, "BOT_TOKEN", "123:TEST")
    monkeypatch.setattr(ml, "run_monitor_loop", AsyncMock())
    return m


@pytest.mark.asyncio
async def test_main_proxy_session_and_secretless_log(main_mocks, monkeypatch, caplog):
    import main as main_mod

    url = "socks5://user:sup3rsecret@10.0.0.1:1080"
    monkeypatch.setattr(main_mod.config, "PROXY_URL", url)
    with caplog.at_level(logging.INFO):
        await main_mod.main()
    main_mocks.Session.assert_called_once_with(proxy=url)
    assert main_mocks.Bot.call_args.kwargs["session"] is main_mocks.session
    lines = [r.getMessage() for r in caplog.records if "proxy enabled" in r.getMessage()]
    assert lines and "socks5://10.0.0.1:1080" in lines[0]
    assert "sup3rsecret" not in caplog.text  # креды не логируются
    assert "user:" not in caplog.text
    main_mocks.bot.session.close.assert_awaited()


@pytest.mark.asyncio
async def test_main_no_proxy_default_session(main_mocks, monkeypatch, caplog):
    import main as main_mod

    monkeypatch.setattr(main_mod.config, "PROXY_URL", None)
    with caplog.at_level(logging.INFO):
        await main_mod.main()
    main_mocks.Session.assert_not_called()
    assert main_mocks.Bot.call_args.kwargs["session"] is None
    assert "proxy enabled" not in caplog.text


# --- selfcheck: proxy в AiohttpSession, вывод без секретов ---

def _patch_telegram(monkeypatch, exc=None):
    sessions, bots = [], []

    class Sess:
        def __init__(self, proxy=None):
            self.proxy = proxy
            self.close = AsyncMock()
            sessions.append(self)

    class FakeBot:
        def __init__(self, token=None, session=None):
            self.token = token
            self.session = session
            self.get_me = AsyncMock(
                return_value=SimpleNamespace(username="probe_bot"), side_effect=exc
            )
            bots.append(self)

    monkeypatch.setattr("aiogram.Bot", FakeBot)
    monkeypatch.setattr("aiogram.client.session.aiohttp.AiohttpSession", Sess)
    return sessions, bots


@pytest.mark.asyncio
async def test_selfcheck_passes_proxy_to_session(monkeypatch):
    sessions, bots = _patch_telegram(monkeypatch)
    url = "socks5://user:pass@10.0.0.1:1080"
    ok, detail = await selfcheck._check_telegram("123:TEST", url)
    assert ok and detail == "@probe_bot (через прокси)"
    assert sessions[0].proxy == url
    assert bots[0].session is sessions[0]
    sessions[0].close.assert_awaited()


@pytest.mark.asyncio
async def test_selfcheck_no_proxy_plain_session(monkeypatch):
    sessions, _ = _patch_telegram(monkeypatch)
    ok, detail = await selfcheck._check_telegram("123:TEST", None)
    assert ok and detail == "@probe_bot"
    assert sessions[0].proxy is None


@pytest.mark.asyncio
async def test_selfcheck_error_hides_token_and_proxy_creds(monkeypatch):
    secret_text = (
        "Cannot connect to https://api.telegram.org/bot123:SECRETTOKEN/getMe "
        "via socks5://proxyuser:proxypass@10.0.0.1:1080"
    )
    sessions, _ = _patch_telegram(monkeypatch, exc=RuntimeError(secret_text))
    ok, detail = await selfcheck._check_telegram("123:SECRETTOKEN", "socks5://proxyuser:proxypass@10.0.0.1:1080")
    assert not ok
    assert detail.startswith("RuntimeError")  # только тип исключения
    for secret in ("SECRETTOKEN", "proxypass", "proxyuser", "10.0.0.1"):
        assert secret not in detail
    sessions[0].close.assert_awaited()


def test_get_proxy_from_config(monkeypatch):
    monkeypatch.setattr(config, "PROXY_URL", "socks5://h:1080")
    assert selfcheck._get_proxy() == "socks5://h:1080"


def test_get_proxy_fallback_env(monkeypatch):
    monkeypatch.setattr(config, "PROXY_URL", None)
    monkeypatch.setenv("PROXY_URL", "  http://h:8080  ")
    assert selfcheck._get_proxy() == "http://h:8080"


# --- шов PingSource ---

class StubSource:
    """Стаб-источник: очередь ответов (успех, RTT|None)."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def ping_once(self, host, timeout):
        self.calls.append((host, timeout))
        return self.responses.pop(0)


class ConstSource:
    def __init__(self):
        self.calls = []

    async def ping_once(self, host, timeout):
        self.calls.append(host)
        return True, 1.0


@pytest.mark.asyncio
async def test_ping_triple_custom_source_success_and_avg():
    src = StubSource([(True, 10.0), (True, 20.0), (False, None)])
    res = await ping_triple("8.8.8.8", source=src)
    assert res.success == 2 and res.avg_ms == 15.0 and res.error is None
    assert [h for h, _ in src.calls] == ["8.8.8.8"] * 3


@pytest.mark.asyncio
async def test_ping_triple_success_without_rtt():
    res = await ping_triple("8.8.8.8", source=StubSource([(True, None)] * 3))
    assert res.success == 3 and res.avg_ms is None and res.error is None
    # успех без RTT учитывается, среднее — только по известным временам
    res = await ping_triple("8.8.8.8", source=StubSource([(True, None), (True, 5.0), (False, None)]))
    assert res.success == 2 and res.avg_ms == 5.0


@pytest.mark.asyncio
async def test_ping_triple_custom_source_all_fail():
    res = await ping_triple("8.8.8.8", source=StubSource([(False, None)] * 3))
    assert res.success == 0 and res.avg_ms is None and res.error


@pytest.mark.asyncio
async def test_run_scan_custom_source_end_to_end():
    src = ConstSource()
    res = await run_scan(["10.0.0.1", "10.0.0.2"], 2, source=src)
    assert not res.cancelled and len(res.results) == 2
    assert all(r.success == 3 and r.avg_ms == 1.0 for r in res.results)
    assert len(src.calls) == 6  # 3 пинга на цель через кастомный источник


@pytest.mark.asyncio
async def test_run_scan_custom_source_passed_as_kwarg(monkeypatch):
    seen = []

    async def spy(host, *args, **kwargs):
        seen.append((host, args, kwargs))
        return PingResult(host, host, 3, 1.0, None)

    monkeypatch.setattr(ping, "ping_triple", spy)
    src = ConstSource()
    await run_scan(["10.0.0.1"], 1, source=src)
    assert seen == [("10.0.0.1", (), {"source": src})]


@pytest.mark.asyncio
async def test_run_scan_default_positional_call_unchanged(monkeypatch):
    seen = []

    async def spy(host, *args, **kwargs):
        seen.append((host, args, kwargs))
        return PingResult(host, host, 3, 1.0, None)

    monkeypatch.setattr(ping, "ping_triple", spy)
    await run_scan(["10.0.0.1"], 1)
    assert seen == [("10.0.0.1", (), {})]  # дефолтный путь — без kwargs


@pytest.mark.asyncio
async def test_local_source_delegates_module_ping_once(monkeypatch):
    once = AsyncMock(return_value=7.5)
    monkeypatch.setattr(ping, "_ping_once", once)
    assert await LOCAL_SOURCE.ping_once("8.8.8.8", 2.0) == (True, 7.5)
    once.return_value = None
    assert await LOCAL_SOURCE.ping_once("8.8.8.8", 2.0) == (False, None)
    assert once.await_args.args == ("8.8.8.8", 2.0)


def test_source_keyword_only_with_local_default():
    for fn in (ping_triple, run_scan):
        param = inspect.signature(fn).parameters["source"]
        assert param.kind is inspect.Parameter.KEYWORD_ONLY
        assert param.default is LOCAL_SOURCE


# --- микро-фикс: _validate_proxy_url ---

@pytest.mark.parametrize("bad", [
    "socks5://host:abc",      # нечисловой порт
    "host:1080",              # без схемы
    "ftp://host:21",          # недопустимая схема
    "socks5://:1080",         # пустой хост
    "socks5://",              # хоста нет
    "socks5://host:70000",    # порт > 65535
])
def test_validate_proxy_url_rejects(bad):
    import main as main_mod

    with pytest.raises(ValueError) as exc:
        main_mod._validate_proxy_url(bad)
    assert bad not in str(exc.value)  # сам URL в ошибке не фигурирует


@pytest.mark.parametrize("url,expected", [
    ("socks5://user:pass@host:1080", ("socks5", "host", 1080)),
    ("http://host:8080", ("http", "host", 8080)),
    ("socks4://host", ("socks4", "host", None)),
    ("https://host:443", ("https", "host", 443)),
])
def test_validate_proxy_url_accepts(url, expected):
    import main as main_mod

    assert main_mod._validate_proxy_url(url) == expected


def test_validate_proxy_url_error_hides_creds():
    import main as main_mod

    url = "socks5://loginuser:sup3rsecret@host:abc"
    with pytest.raises(ValueError) as exc:
        main_mod._validate_proxy_url(url)
    text = str(exc.value)
    for secret in (url, "loginuser", "sup3rsecret", "host"):
        assert secret not in text


@pytest.mark.asyncio
async def test_main_invalid_proxy_exits_before_session(main_mocks, monkeypatch, caplog):
    import main as main_mod

    url = "socks5://user:sup3rsecret@host:99999"
    monkeypatch.setattr(main_mod.config, "PROXY_URL", url)
    with caplog.at_level(logging.INFO):
        with pytest.raises(SystemExit) as exc:
            await main_mod.main()
    assert exc.value.code == 1
    main_mocks.Session.assert_not_called()  # выход до сборки сессии
    main_mocks.Bot.assert_not_called()
    assert "Некорректный PROXY_URL" in caplog.text
    for secret in (url, "sup3rsecret", "user:", "99999"):
        assert secret not in caplog.text  # ошибка без URL и кредов


@pytest.mark.asyncio
async def test_main_no_proxy_skips_validation(main_mocks, monkeypatch):
    import main as main_mod

    monkeypatch.setattr(main_mod.config, "PROXY_URL", None)
    spy = Mock(wraps=main_mod._validate_proxy_url)
    monkeypatch.setattr(main_mod, "_validate_proxy_url", spy)
    await main_mod.main()
    spy.assert_not_called()
    assert main_mod.Bot.call_args.kwargs["session"] is None

