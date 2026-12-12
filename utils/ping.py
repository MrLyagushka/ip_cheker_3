"""ICMP-движок бота: тройной пинг, разворот целей, скан с прогрессом и отменой.

Подход: системный `ping` через asyncio.create_subprocess_exec (stdlib, без
зависимостей). Кроссплатформенно:
  Windows: ping -n 1 -w <ms> <ip>   (вывод может быть локализован, cp866)
  Linux:   ping -n -c 1 -W <s> <ip> (iputils-ping; нужен root или CAP_NET_RAW,
           либо настроенный net.ipv4.ping_group_range)

Успех = returncode 0 И наличие "TTL=" в выводе (регистронезависимо).
RTT — регекс (time|время)[=<:] ... (ms|мс); fallback — время выполнения
subprocess. Event loop не блокируется.

Модуль НЕ импортирует config: concurrency/limit передаются параметрами.

Точка расширения (будущий мультипрокси-скан «проверка из нескольких мест»):
источник пинга — реализация протокола PingSource
(async ping_once(host, timeout) -> (успех, RTT_ms|None)). LocalPingSource —
текущий локальный subprocess-ping; новый источник (прокси/удалённый пробник)
= новый класс с тем же методом. Мультипрокси-скан = запуск run_scan по
списку источников (keyword-only параметр source) с агрегацией результатов
по источникам на уровне вызывающего кода; поля PingResult/ScanResult для
этого менять не требуется.
"""
from __future__ import annotations

import asyncio
import ipaddress
import math
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol, Sequence

IS_WINDOWS = sys.platform == "win32"

MAX_CONCURRENCY = 256
_PROGRESS_INTERVAL = 2.0  # троттлинг progress_cb, секунд

_TTL_RE = re.compile(r"ttl\s*[=:]", re.IGNORECASE)
_RTT_RE = re.compile(
    r"(?:time|время)\s*[=<:]\s*([\d.,]+)\s*(?:ms|мс)", re.IGNORECASE
)
_HOST_RE = re.compile(
    r"^(?=.{1,253}$)[a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?"
    r"(\.[a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?)*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PingResult:
    host: str
    ip: str | None
    success: int  # 0..3
    avg_ms: float | None
    error: str | None


def status_icon(success: int) -> str:
    """Единая таблица статусов на весь бот: 3→✅, 1–2→⚠️, 0→❌."""
    if success >= 3:
        return "✅"
    if success >= 1:
        return "⚠️"
    return "❌"


class TargetError(ValueError):
    """Некорректные цели/лимит; str(e) — сообщение для пользователя."""


@dataclass(frozen=True)
class TargetGroup:
    """Группа целей скана: label — подсеть (CIDR), None — одиночные IP/хосты."""

    label: str | None
    addresses: list[str]


def expand_targets_grouped(args: Sequence[str], limit: int) -> list[TargetGroup]:
    """Разворачивает аргументы в группы целей (дедуп глобальный, порядок ввода).

    - IP/хосты через пробел (несколько элементов args) — группы без метки.
    - CIDR-сеть разворачивается целиком (для /24 — все 256 адресов) — группа
      с меткой сети; несколько подсетей через пробел поддерживаются.
    - IPv4 без маски, оканчивающийся на ".0" (например 192.168.0.0) → /24.
    - Прочие одиночные IP — как есть; хосты валидируются, DNS — в ping_triple.
    - Повтор адреса (в т.ч. между подсетями) отбрасывается; группа, целиком
      состоящая из дублей, не создаётся.
    - Невалидный адрес или превышение limit → TargetError (до запуска пингов).
    """
    groups: list[TargetGroup] = []
    seen: set[str] = set()

    def add(addr: str, bucket: list[str]) -> None:
        if addr in seen:
            return
        if len(seen) >= limit:
            raise TargetError(
                f"Слишком много адресов: лимит за скан — {limit}."
            )
        seen.add(addr)
        bucket.append(addr)

    for raw in args:
        token = raw.strip()
        if not token:
            continue
        if "/" in token:
            try:
                net = ipaddress.ip_network(token, strict=False)
            except ValueError:
                raise TargetError(f"Некорректная сеть: {token}") from None
            if net.num_addresses > limit:
                raise TargetError(
                    f"Сеть {token} содержит {net.num_addresses} адресов — "
                    f"больше лимита {limit}. Укажите сеть поменьше (например /24)."
                )
            bucket: list[str] = []
            for a in net:
                add(str(a), bucket)
            if bucket:
                groups.append(TargetGroup(str(net), bucket))
            continue
        try:
            addr = ipaddress.ip_address(token)
        except ValueError:
            # Похоже на IP, но не парсится (или IPv6-подобная запись) — ошибка.
            if re.fullmatch(r"[0-9.]+", token) or ":" in token:
                raise TargetError(f"Некорректный IP-адрес: {token}") from None
            if not _HOST_RE.match(token):
                raise TargetError(f"Некорректный адрес/хост: {token}")
            bucket = []
            add(token.lower(), bucket)
            if bucket:
                groups.append(TargetGroup(None, bucket))
            continue
        if isinstance(addr, ipaddress.IPv4Address) and token.endswith(".0"):
            net = ipaddress.ip_network(f"{token}/24", strict=False)
            bucket = []
            for a in net:
                add(str(a), bucket)
            if bucket:
                groups.append(TargetGroup(str(net), bucket))
        else:
            bucket = []
            add(str(addr), bucket)
            if bucket:
                groups.append(TargetGroup(None, bucket))

    if not seen:
        raise TargetError("Не указано ни одного адреса.")
    return groups


def expand_targets(args: Sequence[str], limit: int) -> list[str]:
    """Плоский список адресов (обёртка над expand_targets_grouped)."""
    return [a for g in expand_targets_grouped(args, limit) for a in g.addresses]


def _decode(raw: bytes) -> str:
    if IS_WINDOWS:
        # Русская локаль консоли: OEM cp866; английский вывод — ASCII.
        try:
            return raw.decode("cp866")
        except UnicodeDecodeError:
            return raw.decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _ping_cmd(ip: str, timeout: float) -> list[str]:
    if IS_WINDOWS:
        return ["ping", "-n", "1", "-w", str(max(1, int(timeout * 1000))), ip]
    return ["ping", "-n", "-c", "1", "-W", str(max(1, math.ceil(timeout))), ip]


async def _ping_once(ip: str, timeout: float) -> float | None:
    """Один пинг. Возвращает RTT в мс при успехе, иначе None.

    При отмене/таймауте subprocess убивается — висящих процессов нет.
    """
    loop = asyncio.get_running_loop()
    started = loop.time()
    proc = await asyncio.create_subprocess_exec(
        *_ping_cmd(ip, timeout),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout + 2.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return None
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    elapsed_ms = (loop.time() - started) * 1000.0
    text = _decode(out)
    if proc.returncode != 0 or not _TTL_RE.search(text):
        return None
    m = _RTT_RE.search(text)
    if m:
        try:
            return float(m.group(1).replace(",", "."))
        except ValueError:
            pass
    return elapsed_ms  # fallback: время выполнения subprocess


class PingSource(Protocol):
    """Источник проверки доступности (шов под мультипрокси-скан).

    Реализация возвращает (успех, RTT в мс либо None, если время неизвестно).
    Новые источники (прокси, удалённый пробник) реализуют этот метод;
    см. описание точки расширения в docstring модуля.

    ВНИМАНИЕ (DNS): ping_triple резолвит хосты ЛОКАЛЬНО до вызова
    source.ping_once(ip) — при удалённом источнике имя разрешается
    «отсюда», не «оттуда». При реализации мультипрокси/удалённых
    пробников резолв нужно переносить внутрь источника или передавать
    имя как есть (и разрешать его на удалённой стороне).
    """

    async def ping_once(self, host: str, timeout: float) -> tuple[bool, float | None]:
        ...


class LocalPingSource:
    """Локальный системный ping (текущее поведение без изменений).

    Делегирует модульной _ping_once — она остаётся точкой мока в тестах.
    """

    async def ping_once(self, host: str, timeout: float) -> tuple[bool, float | None]:
        rtt = await _ping_once(host, timeout)
        return rtt is not None, rtt


LOCAL_SOURCE = LocalPingSource()


async def ping_triple(
    host: str,
    timeout: float = 2.0,
    *,
    source: PingSource = LOCAL_SOURCE,
    interval: float = 0.0,
) -> PingResult:
    """Тройной пинг одного IP/хоста; avg_ms — по успешным ответам.

    source — keyword-only источник пинга (по умолчанию локальный).
    interval — пауза между пингами в секундах (0 — подряд, как в скане);
    перепроверка мониторинга использует ~1 с, чтобы не попадать в ICMP
    rate limit бёрстов.
    """
    try:
        ip: str | None = str(ipaddress.ip_address(host))
    except ValueError:
        ip = None
        loop = asyncio.get_running_loop()
        try:
            infos = await asyncio.wait_for(
                loop.getaddrinfo(host, None, family=socket.AF_INET),
                timeout=max(timeout, 3.0),
            )
            ip = infos[0][4][0]
        except asyncio.TimeoutError:
            return PingResult(host, None, 0, None, "DNS: таймаут резолва")
        except (socket.gaierror, OSError):
            return PingResult(
                host, None, 0, None, f"DNS: хост {host} не разрешается"
            )

    rtts: list[float] = []
    success = 0
    try:
        for i in range(3):
            if i and interval > 0:
                await asyncio.sleep(interval)
            ok, rtt = await source.ping_once(ip, timeout)
            if ok:
                success += 1
                if rtt is not None:
                    rtts.append(rtt)
    except FileNotFoundError:
        return PingResult(host, ip, 0, None, "Системный ping не найден")

    avg = round(sum(rtts) / len(rtts), 1) if rtts else None
    error = None if success else "Нет ответа на 3 пинга"
    return PingResult(host, ip, success, avg, error)


@dataclass
class ScanResult:
    results: list[PingResult]
    cancelled: bool


async def run_scan(
    targets: Sequence[str],
    concurrency: int,
    progress_cb: Callable[[int, int], Awaitable[None]] | None = None,
    cancel_event: asyncio.Event | None = None,
    *,
    source: PingSource = LOCAL_SOURCE,
) -> ScanResult:
    """Параллельный скан (семафор), живой прогресс, кооперативная отмена.

    progress_cb(done, total) — не чаще ~1 раза в 2 с + обязательный финальный
    вызов. При cancel_event.set() ожидающие задачи снимаются, выполняющиеся
    пинги убиваются; результаты уже завершённых сохраняются (порядок целей).
    source — keyword-only источник пинга; для мультипрокси-скана вызывающий
    код запускает run_scan по каждому источнику и агрегирует результаты.
    """
    targets = list(targets)
    total = len(targets)
    concurrency = max(1, min(int(concurrency), MAX_CONCURRENCY))
    sem = asyncio.Semaphore(concurrency)
    slots: list[PingResult | None] = [None] * total
    done = 0
    loop = asyncio.get_running_loop()
    last_report = 0.0
    report_lock = asyncio.Lock()

    async def report(final: bool = False) -> None:
        nonlocal last_report
        if progress_cb is None:
            return
        async with report_lock:
            now = loop.time()
            if final or now - last_report >= _PROGRESS_INTERVAL:
                last_report = now
                await progress_cb(done, total)

    def _cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    async def worker(i: int, target: str) -> None:
        nonlocal done
        if _cancelled():
            return
        async with sem:
            if _cancelled():
                return
            if source is LOCAL_SOURCE:
                # Дефолтный путь без kwargs — совместимость с моками/хендлерами.
                slots[i] = await ping_triple(target)
            else:
                slots[i] = await ping_triple(target, source=source)
            done += 1
            await report()

    tasks = [asyncio.create_task(worker(i, t)) for i, t in enumerate(targets)]
    watcher: asyncio.Task | None = None
    if cancel_event is not None:

        async def watch() -> None:
            await cancel_event.wait()
            for t in tasks:
                if not t.done():
                    t.cancel()

        watcher = asyncio.create_task(watch())

    await report(final=True)  # стартовый прогресс 0/total
    try:
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        if watcher is not None:
            watcher.cancel()
        for t in tasks:
            if not t.done():
                t.cancel()
        # Дожать отменённые задачи — без висящих задач и процессов.
        await asyncio.gather(*tasks, return_exceptions=True)
        if watcher is not None:
            await asyncio.gather(watcher, return_exceptions=True)

    await report(final=True)
    return ScanResult(
        results=[r for r in slots if r is not None],
        cancelled=_cancelled(),
    )


_ICMP_INSTALL_HINT = (
    "Системный ping не найден. Установите его: "
    "Debian/Ubuntu/Docker — apt-get install -y iputils-ping; "
    "Windows — ping.exe входит в систему, проверьте PATH."
)
_ICMP_PERM_HINT = (
    "ICMP недоступен. Linux/Docker: raw ICMP требует root или CAP_NET_RAW "
    "(docker run --cap-add=NET_RAW / compose: cap_add: [NET_RAW]); "
    "альтернатива — sysctl net.ipv4.ping_group_range. "
    "Убедитесь, что установлен iputils-ping. "
    "Windows: попробуйте запуск от администратора."
)


def check_icmp_available() -> tuple[bool, str]:
    """Preflight (синхронно, до старта event loop): пинг 127.0.0.1.

    Возвращает (доступен, инструкция при недоступности).
    """
    try:
        p = subprocess.run(
            _ping_cmd("127.0.0.1", 1.0), capture_output=True, timeout=5
        )
    except FileNotFoundError:
        return False, _ICMP_INSTALL_HINT
    except subprocess.TimeoutExpired:
        return False, _ICMP_PERM_HINT
    if p.returncode == 0 and _TTL_RE.search(_decode(p.stdout)):
        return True, ""
    return False, _ICMP_PERM_HINT
