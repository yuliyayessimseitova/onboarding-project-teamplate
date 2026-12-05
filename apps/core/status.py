"""Сводка состояния окружения без раскрытия секретов.

Используется страницей статуса, /health/ и командой check_env.
На этапе 00 соединения с внешними сервисами НЕ проверяются, поэтому
наличие ключа даёт статус «задан, не проверен», а не «подключён».
"""
from __future__ import annotations

import platform
import sys

import django
from django.conf import settings
from django.db import connection
from django.utils.translation import gettext_lazy as _

NOT_CONFIGURED = "not_configured"
CONFIGURED_UNVERIFIED = "configured_unverified"

STATE_LABELS = {
    NOT_CONFIGURED: _("не настроен"),
    CONFIGURED_UNVERIFIED: _("ключ задан, соединение не проверено"),
}


def database_status() -> dict:
    vendor = connection.vendor
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        ok = True
        error = ""
    except Exception as exc:  # noqa: BLE001 — показываем только категорию ошибки
        ok = False
        error = exc.__class__.__name__
    return {"vendor": vendor, "ok": ok, "error": error}


def _state(*values: str) -> str:
    return CONFIGURED_UNVERIFIED if all(values) else NOT_CONFIGURED


def integrations_status() -> list[dict]:
    items = [
        ("anthropic", _("Текстовый ИИ (Anthropic)"), _state(settings.ANTHROPIC_API_KEY, settings.TEXT_MODEL)),
        ("openai_realtime", _("Голос (OpenAI Realtime)"), _state(settings.OPENAI_API_KEY, settings.REALTIME_MODEL)),
        ("google", _("Google (Drive/Sheets/Gmail/Calendar)"), _state(settings.GOOGLE_OAUTH_CLIENT_CONFIG)),
        ("mail_allowlist", _("Тестовый адрес почты (allowlist)"), _state(",".join(settings.DEMO_MAIL_ALLOWLIST))),
    ]
    return [{"code": code, "name": name, "state": state, "label": STATE_LABELS[state]} for code, name, state in items]


def modes() -> dict:
    return {
        "app_mode": settings.APP_MODE,
        "mail_mode": settings.MAIL_MODE,
        "agent_mode": settings.AGENT_MODE,
        "external_sends_enabled": settings.EXTERNAL_SENDS_ENABLED,
        "debug": settings.DEBUG,
    }


def runtime() -> dict:
    return {
        "python": platform.python_version(),
        "python_ok": sys.version_info[:2] in {(3, 12), (3, 13)},
        "django": django.get_version(),
        "os": f"{platform.system()} {platform.release()}",
        "time_zone": settings.TIME_ZONE,
    }
