"""Маршрутизация тестовой почты (SPEC §17, CLAUDE.md).

- Фактические получатели в тестовом режиме — ТОЛЬКО подтверждённые адреса (allowlist):
  все логические To/Cc/Bcc заменяются; логический маршрут остаётся в журнале и в шапке письма.
- Домены example.com/.org/.net никогда не становятся фактическими получателями.
- Тема с префиксом [TEST], в тексте — пометка о вымышленных данных.
"""
from __future__ import annotations

import base64
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from django.conf import settings

BLOCKED_DOMAINS = ("example.com", "example.org", "example.net")


class RoutingError(Exception):
    """Отправка невозможна по правилам маршрутизации (не ошибка провайдера)."""


def is_blocked(address: str) -> bool:
    domain = address.rsplit("@", 1)[-1].strip().lower()
    return any(domain == d or domain.endswith("." + d) for d in BLOCKED_DOMAINS)


def allowlist(org) -> list[str]:
    from apps.agent.models import TestRecipient

    addresses = set(a.lower() for a in settings.DEMO_MAIL_ALLOWLIST)
    addresses |= set(TestRecipient.objects.filter(org=org, is_active=True).values_list("email", flat=True))
    return sorted(a for a in addresses if a and not is_blocked(a))


def route_test(org) -> list[str]:
    actual = allowlist(org)
    if not actual:
        raise RoutingError("Нет подтверждённого тестового адреса: добавьте его на экране «Автоматизация и почта».")
    for address in actual:
        if is_blocked(address):  # защита в глубину
            raise RoutingError("Отправка на адреса example.com запрещена.")
    return actual


def test_wrapper(subject: str, body: str, logical_to, logical_cc, logical_bcc) -> tuple[str, str]:
    header = [
        "ТЕСТОВОЕ ПИСЬМО AI Onboarding (DEMO). Все данные вымышлены.",
        "Логические получатели (письмо им НЕ отправлено):",
        f"  To: {', '.join(logical_to) or '—'}",
        f"  Cc: {', '.join(logical_cc) or '—'}",
        f"  Bcc: {', '.join(logical_bcc) or '—'}",
        "-" * 60,
        "",
    ]
    prefix = "" if subject.startswith("[TEST]") else "[TEST] "
    return prefix + subject, "\n".join(header) + body


def build_raw(sender: str, to: list[str], subject: str, body: str, logical: dict) -> str:
    msg = EmailMessage()
    if sender:  # без From Gmail подставит адрес подключённого аккаунта
        msg["From"] = sender
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="ai-onboarding.test")
    msg["X-AI-Onboarding-Test"] = "1"
    msg["X-Logical-To"] = ", ".join(logical.get("to", []))[:900]
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
