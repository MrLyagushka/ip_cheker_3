"""Страж интерфейса: только командный режим, никаких кнопок в рабочем коде."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN = [
    "reply_markup",
    "ReplyKeyboard",
    "InlineKeyboard",
    "CallbackData",
    "aiogram.utils.keyboard",
    "keyboards",
]


def _working_files():
    yield ROOT / "main.py"
    yield ROOT / "config.py"
    yield from (ROOT / "handlers").glob("*.py")
    yield from (ROOT / "utils").glob("*.py")


def test_no_keyboard_layer_in_working_code():
    offenders = []
    for path in _working_files():
        src = path.read_text(encoding="utf-8")
        for token in FORBIDDEN:
            if token in src:
                offenders.append(f"{path.name}: {token}")
    assert offenders == [], f"Клавиатурный слой запрещён (struct.md vs FUNCTIONALITY.md): {offenders}"


def test_no_keyboards_package():
    assert not (ROOT / "keyboards").exists()
    assert not (ROOT / "utils" / "menu.py").exists()
    assert not (ROOT / "utils" / "template.py").exists()


def test_plain_text_mode():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "parse_mode=None" in src
