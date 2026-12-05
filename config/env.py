"""Чтение конфигурации из переменных окружения / файла .env.

Значения секретов никогда не логируются и не выводятся: наружу отдаётся
только признак «задано / не задано».
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import unquote, urlparse

from decimal import Decimal, InvalidOperation

from django.core.exceptions import ImproperlyConfigured

# Ключи, значения которых являются секретами. Используется, чтобы
# диагностика (check_env) показывала только факт наличия.
SECRET_KEYS = frozenset(
    {
        "DJANGO_SECRET_KEY",
        "ANTHROPIC_API_KEY",
        "AIO_ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GOOGLE_OAUTH_CLIENT_CONFIG",
        "DATABASE_URL",
    }
)

APP_MODES = ("demo", "pilot")
MAIL_MODES = ("off", "preview", "test")
AGENT_MODES = ("off", "test", "autonomous")

_TRUE = {"1", "true", "yes", "on", "да"}
_FALSE = {"0", "false", "no", "off", "нет", ""}


def get_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def get_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ImproperlyConfigured(f"{name}: ожидается true/false, получено недопустимое значение.")


def get_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ImproperlyConfigured(f"{name}: ожидается целое число.") from exc
    if value < minimum:
        raise ImproperlyConfigured(f"{name}: значение должно быть не меньше {minimum}.")
    return value


def anthropic_key() -> str:
    """Ключ приложения: AIO_ANTHROPIC_API_KEY (облако Claude Code Web) или ANTHROPIC_API_KEY."""
    return get_str("AIO_ANTHROPIC_API_KEY") or get_str("ANTHROPIC_API_KEY")


def get_decimal(name: str, default: str) -> Decimal:
    """Неотрицательное десятичное число (цены, бюджеты). Ошибка — понятное сообщение."""
    raw = get_str(name, default) or default
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ImproperlyConfigured(f"{name}: ожидается число, получено «{raw}».") from None
    if value < 0:
        raise ImproperlyConfigured(f"{name}: значение не может быть отрицательным.")
    return value


def get_choice(name: str, choices: tuple[str, ...], default: str) -> str:
    value = get_str(name, default).lower() or default
    if value not in choices:
        raise ImproperlyConfigured(f"{name}: допустимые значения — {', '.join(choices)}.")
    return value


def get_list(name: str) -> list[str]:
    return [item.strip() for item in get_str(name).split(",") if item.strip()]


def parse_database_url(url: str, base_dir: Path) -> dict:
    """Минимальный разбор DATABASE_URL без сторонних пакетов.

    Поддерживаются: пусто (SQLite по умолчанию), sqlite:///путь,
    postgres:// и postgresql://.
    """
    if not url:
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": base_dir / "db.sqlite3"}

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()

    if scheme == "sqlite":
        # sqlite:///db.sqlite3 -> относительный путь, sqlite:////abs/path -> абсолютный
        raw_path = unquote(parsed.path)
        if raw_path.startswith("//"):
            path = Path(raw_path[1:])
        else:
            path = base_dir / raw_path.lstrip("/")
        if not raw_path.strip("/"):
            raise ImproperlyConfigured("DATABASE_URL: для sqlite не указан путь к файлу.")
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": path}

    if scheme in {"postgres", "postgresql"}:
        name = unquote(parsed.path.lstrip("/"))
        if not name:
            raise ImproperlyConfigured("DATABASE_URL: для PostgreSQL не указано имя базы.")
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": name,
            "USER": unquote(parsed.username or ""),
            "PASSWORD": unquote(parsed.password or ""),
            "HOST": parsed.hostname or "",
            "PORT": str(parsed.port or ""),
            "CONN_MAX_AGE": 60,
        }

    raise ImproperlyConfigured("DATABASE_URL: поддерживаются только sqlite и postgresql.")
