"""Статусы, разбор целей, тройной пинг (мок), run_scan: прогресс/троттлинг/отмена.

Реальные пинги — только в тестах с маркером network.
"""
import asyncio
import socket

import pytest

from utils import ping
from utils.ping import (
    PingResult,
    TargetError,
    check_icmp_available,
    expand_targets,
    ping_triple,
    run_scan,
    status_icon,
)


# --- статусы (единая таблица) ---

@pytest.mark.parametrize("success,icon", [(0, "❌"), (1, "⚠️"), (2, "⚠️"), (3, "✅")])
def test_status_icon_boundaries(success, icon):
    assert status_icon(success) == icon


# --- expand_targets ---

def test_expand_list_of_ips():
    assert expand_targets(["8.8.8.8", "1.1.1.1"], 1024) == ["8.8.8.8", "1.1.1.1"]


def test_expand_host_lowercased():
    assert expand_targets(["Example.COM"], 1024) == ["example.com"]


def test_expand_cidr_24_full():
    out = expand_targets(["192.168.0.0/24"], 1024)
    assert len(out) == 256
    assert out[0] == "192.168.0.0" and out[-1] == "192.168.0.255"


def test_expand_bare_dot0_as_24():
    out = expand_targets(["192.168.0.0"], 1024)
    assert len(out) == 256


def test_expand_dedup_keeps_order():
    assert expand_targets(["1.1.1.1", "8.8.8.8", "1.1.1.1"], 1024) == ["1.1.1.1", "8.8.8.8"]


def test_expand_limit_exact_ok():
    ips = [f"10.{i // 256}.{i % 256}.1" for i in range(1024)]
    assert len(expand_targets(ips, 1024)) == 1024


def test_expand_limit_1025_rejected():
    ips = [f"10.{i // 256}.{i % 256}.1" for i in range(1025)]
    with pytest.raises(TargetError, match="лимит"):
        expand_targets(ips, 1024)


def test_expand_network_over_limit_rejected():
    with pytest.raises(TargetError):
        expand_targets(["10.0.0.0/16"], 1024)


@pytest.mark.parametrize("bad", ["999.1.1.1", "10.0.0.0/33", "bad_host!", "1.2.3"])
def test_expand_invalid(bad):
    with pytest.raises(TargetError):
        expand_targets([bad], 1024)


def test_expand_empty_rejected():
    with pytest.raises(TargetError):
        expand_targets([], 1024)


# --- expand_targets_grouped (подсети + одиночные IP) ---

def test_grouped_multiple_subnets():
    groups = ping.expand_targets_grouped(["192.168.0.0/24", "10.0.0.0/24"], 1024)
    assert [g.label for g in groups] == ["192.168.0.0/24", "10.0.0.0/24"]
    assert all(len(g.addresses) == 256 for g in groups)


def test_grouped_mixed_order():
    groups = ping.expand_targets_grouped(["8.8.8.8", "192.168.0.0/24", "1.1.1.1"], 1024)
    assert [g.label for g in groups] == [None, "192.168.0.0/24", None]
    assert groups[0].addresses == ["8.8.8.8"] and groups[2].addresses == ["1.1.1.1"]


def test_grouped_dot0_label():
    groups = ping.expand_targets_grouped(["192.168.0.0"], 1024)
    assert groups[0].label == "192.168.0.0/24" and len(groups[0].addresses) == 256


def test_grouped_dedup_between_subnets():
    groups = ping.expand_targets_grouped(["192.168.0.0/25", "192.168.0.0/24"], 1024)
    assert [len(g.addresses) for g in groups] == [128, 128]
    assert groups[1].addresses[0] == "192.168.0.128"


def test_grouped_fully_duplicate_subnet_dropped():
    groups = ping.expand_targets_grouped(["192.168.0.0/24", "192.168.0.128/25"], 1024)
    assert len(groups) == 1


def test_grouped_limit_shared():
    with pytest.raises(TargetError, match="лимит"):
        ping.expand_targets_grouped([f"10.{i}.0.0/24" for i in range(5)], 1024)


def test_grouped_flatten_matches_expand_targets():
    args = ["8.8.8.8", "192.168.0.0/24", "1.1.1.1", "192.168.0.0"]
    groups = ping.expand_targets_grouped(args, 1024)
    flat = [a for g in groups for a in g.addresses]
    assert flat == expand_targets(args, 1024)


# --- ping_triple (движок мок) ---

@pytest.mark.asyncio
async def test_ping_triple_partial_avg(monkeypatch):
    calls = iter([10.0, 20.0, None])

    async def fake_once(ip, timeout):
        return next(calls)

    monkeypatch.setattr(ping, "_ping_once", fake_once)
    res = await ping_triple("8.8.8.8")
    assert res.success == 2
    assert res.avg_ms == 15.0  # среднее только по успешным
    assert res.error is None
    assert status_icon(res.success) == "⚠️"


@pytest.mark.asyncio
async def test_ping_triple_all_fail(monkeypatch):
    async def fake_once(ip, timeout):
        return None

    monkeypatch.setattr(ping, "_ping_once", fake_once)
    res = await ping_triple("8.8.8.8")
    assert res.success == 0 and res.avg_ms is None and res.error


@pytest.mark.asyncio
async def test_ping_triple_dns_failure(monkeypatch):
    async def fail(*a, **k):
        raise socket.gaierror()

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fail)
    res = await ping_triple("nonexistent.invalid")
    assert res.success == 0 and res.ip is None and "DNS" in res.error


@pytest.mark.asyncio
async def test_ping_triple_interval_pauses_between_pings(monkeypatch):
    async def fake_once(ip, timeout):
        return 10.0

    monkeypatch.setattr(ping, "_ping_once", fake_once)
    loop = asyncio.get_running_loop()
    started = loop.time()
    res = await ping_triple("8.8.8.8", interval=0.05)
    assert res.success == 3
    assert loop.time() - started >= 0.09  # 2 паузы между 3 пингами


# --- run_scan (движок мок) ---

def _ok_result(host):
    return PingResult(host, host, 3, 1.0, None)


@pytest.mark.asyncio
async def test_run_scan_progress_start_throttle_final(monkeypatch):
    async def fast(host, timeout=2.0):
        return _ok_result(host)

    monkeypatch.setattr(ping, "ping_triple", fast)
    calls = []

    async def cb(done, total):
        calls.append((done, total))

    targets = [f"10.0.0.{i}" for i in range(1, 6)]
    res = await run_scan(targets, 2, cb)
    assert not res.cancelled
    assert [r.host for r in res.results] == targets  # порядок целей сохранён
    assert calls[0] == (0, 5)  # стартовый вызов
    assert calls[-1] == (5, 5)  # финальный вызов
    assert len(calls) == 2  # быстрый скан < 2 с — промежуточные троттлятся


@pytest.mark.asyncio
async def test_run_scan_cancel_no_hanging_tasks(monkeypatch):
    async def slow(host, timeout=2.0):
        await asyncio.sleep(0.05)
        return _ok_result(host)

    monkeypatch.setattr(ping, "ping_triple", slow)
    ev = asyncio.Event()
    targets = [f"10.0.0.{i}" for i in range(1, 11)]
    task = asyncio.create_task(run_scan(targets, 2, None, ev))
    await asyncio.sleep(0.02)
    ev.set()
    res = await asyncio.wait_for(task, timeout=5)
    assert res.cancelled
    assert len(res.results) < 10
    assert asyncio.all_tasks() == {asyncio.current_task()}  # висящих задач нет


@pytest.mark.asyncio
async def test_run_scan_precancelled(monkeypatch):
    async def fast(host, timeout=2.0):
        return _ok_result(host)

    monkeypatch.setattr(ping, "ping_triple", fast)
    ev = asyncio.Event()
    ev.set()
    res = await run_scan(["10.0.0.1", "10.0.0.2"], 2, None, ev)
    assert res.cancelled and res.results == []


# --- интеграционные: реальные ICMP (маркер network) ---

@pytest.mark.network
@pytest.mark.asyncio
async def test_net_ping_loopback_alive():
    res = await ping_triple("127.0.0.1")
    assert res.success == 3 and res.avg_ms is not None and res.avg_ms >= 0


@pytest.mark.network
@pytest.mark.asyncio
async def test_net_ping_link_local_dead():
    # 192.0.2.x на этой машине отвечает (перехват ICMP), мёртвый — link-local
    res = await ping_triple("169.254.123.45", timeout=1.0)
    assert res.success == 0 and res.error


@pytest.mark.network
@pytest.mark.asyncio
async def test_net_run_scan_whitelist():
    res = await run_scan(["127.0.0.1", "8.8.8.8", "1.1.1.1"], 3)
    assert not res.cancelled and len(res.results) == 3
    by_host = {r.host: r for r in res.results}
    assert by_host["127.0.0.1"].success == 3


@pytest.mark.network
def test_net_check_icmp_available():
    ok, reason = check_icmp_available()
    assert ok and reason == ""
