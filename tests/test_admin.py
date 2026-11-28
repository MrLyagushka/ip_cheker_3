"""Админ-синтаксис resolve_target: 4 кейса из ТЗ + страж служебных команд."""
from pathlib import Path

import utils.admin as admin
from utils.admin import resolve_target

ROOT = Path(__file__).resolve().parents[1]


def test_admin_numeric_first_arg_switches_context(monkeypatch, make_message):
    monkeypatch.setattr(admin, "ADMIN_ID", 999)
    msg = make_message(user_id=999)
    assert resolve_target(msg, ["123", "8.8.8.8"]) == (123, ["8.8.8.8"])


def test_admin_non_numeric_first_arg_normal_mode(monkeypatch, make_message):
    monkeypatch.setattr(admin, "ADMIN_ID", 999)
    msg = make_message(user_id=999)
    assert resolve_target(msg, ["example.com"]) == (999, ["example.com"])
    assert resolve_target(msg, []) == (999, [])


def test_regular_user_numeric_arg_is_address(monkeypatch, make_message):
    monkeypatch.setattr(admin, "ADMIN_ID", 999)
    msg = make_message(user_id=42)
    assert resolve_target(msg, ["123", "8.8.8.8"]) == (42, ["123", "8.8.8.8"])


def test_admin_not_configured(monkeypatch, make_message):
    monkeypatch.setattr(admin, "ADMIN_ID", None)
    msg = make_message(user_id=999)
    assert resolve_target(msg, ["123"]) == (999, ["123"])


def test_service_commands_do_not_use_admin_syntax():
    """/start /help /id /cancel не применяют resolve_target (страж по исходнику)."""
    src = (ROOT / "handlers" / "basic.py").read_text(encoding="utf-8")
    assert "resolve_target" not in src
