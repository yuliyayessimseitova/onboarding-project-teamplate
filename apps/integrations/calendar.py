"""Адаптер Google Calendar (этап 06): занятость (free/busy) и тестовые встречи.

- free/busy: scope calendar.freebusy — только интервалы «занято», без названий и участников событий.
  Занятость не подтверждает отпуск и его причину (SPEC §9).
- Создание встречи: scope calendar.events, только в режиме почты «тест» при разрешённых внешних
  отправках; ВСЕ участники заменяются адресами из allowlist, логические участники — в описании.
  Адреса @example.com никогда не становятся участниками. В ускоренном демо-времени не отправляется.
Без подключения — состояние «не настроен»: занятость не проверяется (это показывается людям).
"""
from __future__ import annotations

import datetime as dt
import json
import socket
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from . import google, mail
from .models import IntegrationConnection

SCOPES = ["https://www.googleapis.com/auth/calendar.freebusy", "https://www.googleapis.com/auth/calendar.events"]
Provider = IntegrationConnection.Provider
SESSION_KEY = "gcal_oauth"


@dataclass
class EventResult:
    category: str  # ok / skipped / transient / permanent / ambiguous
    event_id: str = ""
    note: str = ""


def connection(org) -> IntegrationConnection:
    conn, _ = IntegrationConnection.objects.get_or_create(org=org, provider=Provider.CALENDAR)
    if not google.is_configured() and conn.status != IntegrationConnection.Status.NOT_CONFIGURED:
        conn.status = IntegrationConnection.Status.NOT_CONFIGURED
        conn.save(update_fields=["status", "updated_at"])
    return conn


def is_connected(org) -> bool:
    conn = connection(org)
    return bool(conn.secret_ref) and conn.status != IntegrationConnection.Status.NOT_CONFIGURED


def redirect_uri() -> str:
    return settings.APP_BASE_URL.rstrip("/") + reverse("integrations:gcal_callback")


def start_auth(request, org) -> str:
    from google_auth_oauthlib.flow import Flow

    config = google.client_config()
    if config is None:
        raise google.IntegrationError("Google не настроен: нет OAuth-клиента (GOOGLE_OAUTH_CLIENT_CONFIG).")
    flow = Flow.from_client_config(config, scopes=SCOPES, redirect_uri=redirect_uri(), autogenerate_code_verifier=True)
    url, state = flow.authorization_url(access_type="offline", prompt="consent")
    request.session[SESSION_KEY] = {"state": state, "verifier": flow.code_verifier, "org": str(org.pk)}
    return url


def finish_auth(request, org) -> IntegrationConnection:
    from google_auth_oauthlib.flow import Flow

    saved = request.session.pop(SESSION_KEY, None)
    if not saved or saved.get("org") != str(org.pk) or request.GET.get("state") != saved.get("state"):
        raise google.IntegrationError("Неверный или устаревший ответ авторизации. Начните подключение заново.")
    if request.GET.get("error"):
        raise google.IntegrationError("Доступ не предоставлен в окне Google.")
    config = google.client_config()
    if config is None:
        raise google.IntegrationError("Google не настроен.")
    flow = Flow.from_client_config(config, scopes=SCOPES, redirect_uri=redirect_uri(), state=saved["state"])
    flow.code_verifier = saved["verifier"]
    try:
        flow.fetch_token(code=request.GET.get("code", ""))
    except Exception as exc:  # noqa: BLE001
        raise google.IntegrationError(f"Google отклонил запрос токена: {google._sanitize(exc)}") from exc
    creds = flow.credentials
    path = google._write_token(org, creds.to_json(), prefix="gcal")
    conn = connection(org)
    conn.status = (IntegrationConnection.Status.TEST if settings.APP_MODE == "demo"
                   else IntegrationConnection.Status.CONNECTED)
    conn.scopes = list(creds.granted_scopes or creds.scopes or [])
    conn.secret_ref = str(path.relative_to(settings.BASE_DIR))
    conn.connected_at, conn.last_error = timezone.now(), ""
    conn.save()
    return conn


def disconnect(org):
    conn = connection(org)
    if conn.secret_ref:
        path = Path(settings.BASE_DIR) / conn.secret_ref
        if path.is_file():
            path.unlink()
    conn.secret_ref, conn.scopes = "", []
    conn.status = IntegrationConnection.Status.NOT_CONFIGURED
    conn.save()


def _service(org):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    conn = connection(org)
    if not conn.secret_ref:
        raise google.IntegrationError("Календарь не подключён.")
    path = Path(settings.BASE_DIR) / conn.secret_ref
    if not path.is_file():
        raise google.IntegrationError("Токен календаря не найден — подключите календарь заново.")
    creds = Credentials.from_authorized_user_info(json.loads(path.read_text(encoding="utf-8")), SCOPES)
    if not creds.valid:
        creds.refresh(Request())
        google._write_token(org, creds.to_json(), prefix="gcal")
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def busy(org, calendar_ids, start: dt.datetime, end: dt.datetime):
    """{calendar_id: [(start, end), ...]} или None, если календарь не подключён/недоступен (не «свободно»!)."""
    if not is_connected(org) or not calendar_ids:
        return None
    conn = connection(org)
    try:
        resp = _service(org).freebusy().query(body={
            "timeMin": start.isoformat(), "timeMax": end.isoformat(),
            "items": [{"id": c} for c in calendar_ids]}).execute()
    except Exception as exc:  # noqa: BLE001
        conn.mark_error(f"free/busy: {google._sanitize(exc)}")
        return None
    conn.mark_success()
    result = {}
    for cal_id, data in (resp.get("calendars") or {}).items():
        if data.get("errors"):
            continue  # нет доступа к этому календарю — неизвестно, а не «свободен»
        result[cal_id] = [(dt.datetime.fromisoformat(b["start"].replace("Z", "+00:00")),
                           dt.datetime.fromisoformat(b["end"].replace("Z", "+00:00"))) for b in data.get("busy", [])]
    return result


def create_test_event(org, *, summary, description, start, end, logical_attendees) -> EventResult:
    """Тестовое приглашение: фактические участники — только allowlist. Никогда не повторяет само."""
    from apps.agent import services as agent

    allowed, reason = agent.sends_allowed(org)
    if not allowed:
        return EventResult("skipped", note=reason)
    if not is_connected(org):
        return EventResult("skipped", note="Календарь не подключён.")
    try:
        actual = mail.route_test(org)
    except mail.RoutingError as exc:
        return EventResult("skipped", note=str(exc))
    body = {
        "summary": f"[TEST] {summary}",
        "description": (f"ТЕСТОВАЯ ВСТРЕЧА AI Onboarding (DEMO). Данные вымышлены.\n"
                        f"Логические участники (им приглашение НЕ отправлено): {', '.join(logical_attendees)}\n\n"
                        f"{description}"),
        "start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()},
        "attendees": [{"email": a} for a in actual],
    }
    conn = connection(org)
    try:
        resp = _service(org).events().insert(calendarId="primary", body=body, sendUpdates="all").execute()
    except (TimeoutError, socket.timeout, ConnectionResetError, BrokenPipeError) as exc:
        conn.mark_error(f"Неоднозначный результат: {google._sanitize(exc)}")
        return EventResult("ambiguous", note=google._sanitize(exc))
    except Exception as exc:  # noqa: BLE001
        conn.mark_error(google._sanitize(exc))
        return EventResult("permanent", note=google._sanitize(exc))
    conn.mark_success()
    return EventResult("ok", event_id=resp.get("id", ""))
