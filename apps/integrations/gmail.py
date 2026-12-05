"""Адаптер Gmail: только отправка (scope gmail.send), OAuth на стенде пользователя.

Результат отправки классифицируется (ACCEPTANCE A32):
- ok — письмо принято Gmail (id сообщения сохраняется как доказательство, без токенов);
- transient — временная ошибка ДО отправки (сеть недоступна, 429, 5xx) → повтор с задержкой;
- permanent — отказ (400/401/403/404) → повтор бессмыслен, нужна настройка;
- ambiguous — таймаут/обрыв после отправки запроса: письмо МОГЛО уйти → ручная сверка, без повтора.
«Принято Gmail» не означает «доставлено» или «прочитано».
"""
from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from . import google
from .models import IntegrationConnection

SCOPES = ["https://www.googleapis.com/auth/gmail.send"]
Provider = IntegrationConnection.Provider


@dataclass
class SendResult:
    category: str  # ok / transient / permanent / ambiguous
    message_id: str = ""
    thread_id: str = ""
    error: str = ""


def connection(org) -> IntegrationConnection:
    conn, _ = IntegrationConnection.objects.get_or_create(org=org, provider=Provider.GMAIL)
    if not google.is_configured() and conn.status != IntegrationConnection.Status.NOT_CONFIGURED:
        conn.status = IntegrationConnection.Status.NOT_CONFIGURED
        conn.save(update_fields=["status", "updated_at"])
    return conn


def is_connected(org) -> bool:
    conn = connection(org)
    return bool(conn.secret_ref) and conn.status in (IntegrationConnection.Status.TEST,
                                                     IntegrationConnection.Status.CONNECTED,
                                                     IntegrationConnection.Status.ERROR)


def redirect_uri() -> str:
    return settings.APP_BASE_URL.rstrip("/") + reverse("integrations:gmail_callback")


def start_auth(request, org) -> str:
    from google_auth_oauthlib.flow import Flow

    config = google.client_config()
    if config is None:
        raise google.IntegrationError("Google не настроен: нет OAuth-клиента (GOOGLE_OAUTH_CLIENT_CONFIG).")
    flow = Flow.from_client_config(config, scopes=SCOPES, redirect_uri=redirect_uri(), autogenerate_code_verifier=True)
    url, state = flow.authorization_url(access_type="offline", prompt="consent")
    request.session["gmail_oauth"] = {"state": state, "verifier": flow.code_verifier, "org": str(org.pk)}
    return url


def finish_auth(request, org) -> IntegrationConnection:
    from google_auth_oauthlib.flow import Flow

    saved = request.session.pop("gmail_oauth", None)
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
    path = google._write_token(org, creds.to_json(), prefix="gmail")
    conn = connection(org)
    conn.status = (IntegrationConnection.Status.TEST if settings.APP_MODE == "demo"
                   else IntegrationConnection.Status.CONNECTED)
    conn.scopes = list(creds.granted_scopes or creds.scopes or [])
    conn.secret_ref = str(path.relative_to(settings.BASE_DIR))
    conn.connected_at = timezone.now()
    conn.last_error = ""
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
        raise google.IntegrationError("Gmail не подключён.")
    path = Path(settings.BASE_DIR) / conn.secret_ref
    if not path.is_file():
        raise google.IntegrationError("Токен Gmail не найден (стенд пересоздан?) — подключите Gmail заново.")
    creds = Credentials.from_authorized_user_info(json.loads(path.read_text(encoding="utf-8")), SCOPES)
    if not creds.valid:
        creds.refresh(Request())
        google._write_token(org, creds.to_json(), prefix="gmail")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def send_raw(org, raw: str) -> SendResult:
    """Отправка уже собранного MIME (base64url). Никогда не повторяет сама."""
    conn = connection(org)
    try:
        service = _service(org)
    except google.IntegrationError as exc:
        return SendResult("permanent", error=str(exc))
    except Exception as exc:  # noqa: BLE001 — обновление токена не удалось, письмо не отправлялось
        conn.mark_error(f"Токен Gmail: {google._sanitize(exc)}")
        return SendResult("transient", error=google._sanitize(exc))
    try:
        resp = service.users().messages().send(userId="me", body={"raw": raw}).execute()
    except (TimeoutError, socket.timeout, ConnectionResetError, BrokenPipeError) as exc:
        conn.mark_error(f"Неоднозначный результат: {google._sanitize(exc)}")
        return SendResult("ambiguous", error=google._sanitize(exc))
    except Exception as exc:  # noqa: BLE001
        status = getattr(getattr(exc, "resp", None), "status", None)
        message = google._sanitize(exc)
        conn.mark_error(message)
        if status is None or status == 429 or (isinstance(status, int) and status >= 500):
            return SendResult("transient", error=message)
        return SendResult("permanent", error=message)
    conn.mark_success()
    return SendResult("ok", message_id=resp.get("id", ""), thread_id=resp.get("threadId", ""))
