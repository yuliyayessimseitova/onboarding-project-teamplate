"""Адаптер Google Drive / Sheets (OAuth 2.0, ограниченные scopes).

- Конфигурация OAuth-клиента — переменная GOOGLE_OAUTH_CLIENT_CONFIG: путь к JSON-файлу
  вне репозитория или само JSON-содержимое (удобно для Codespaces secrets).
- Токен пользователя — файл var/secrets/google_<org>.json (права 600, вне Git);
  в БД хранится только путь (IntegrationConnection.secret_ref).
- Scopes: drive.readonly (чтение файлов; приложение синхронизирует ТОЛЬКО папки
  из AllowedDriveFolder), spreadsheets.readonly (импорт), drive.file (создание
  собственных таблиц экспорта). Почта и календарь — отдельные этапы.
- Без настройки адаптер не делает сетевых вызовов и возвращает «не настроен».
- Сообщения об ошибках очищаются: без токенов и тел ответов.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from .models import IntegrationConnection

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/drive.file",
]
SECRETS_DIR = Path(settings.BASE_DIR) / "var" / "secrets"
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
GOOGLE_EXPORTS = {
    "application/vnd.google-apps.document": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
    "application/vnd.google-apps.spreadsheet": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
}
SUPPORTED_MIME = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "text/plain": ".txt",
}


class IntegrationError(Exception):
    """Понятная ошибка интеграции без секретов."""


def client_config() -> dict | None:
    raw = (settings.GOOGLE_OAUTH_CLIENT_CONFIG or "").strip()
    if not raw:
        return None
    try:
        if raw.startswith("{"):
            data = json.loads(raw)
        else:
            path = Path(raw).expanduser()
            if not path.is_file():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not ({"web", "installed"} & set(data)):
        return None
    return data


def is_configured() -> bool:
    return client_config() is not None


def connection(org) -> IntegrationConnection:
    conn, _ = IntegrationConnection.objects.get_or_create(org=org, provider=IntegrationConnection.Provider.GOOGLE)
    if not is_configured() and conn.status != IntegrationConnection.Status.NOT_CONFIGURED:
        conn.status = IntegrationConnection.Status.NOT_CONFIGURED
        conn.save(update_fields=["status", "updated_at"])
    return conn


def redirect_uri() -> str:
    return settings.APP_BASE_URL.rstrip("/") + reverse("integrations:google_callback")


def _sanitize(exc: Exception) -> str:
    name = exc.__class__.__name__
    status = getattr(getattr(exc, "resp", None), "status", None)
    return f"{name}{f' (HTTP {status})' if status else ''}"


# ---------- OAuth ----------

def start_auth(request, org) -> str:
    from google_auth_oauthlib.flow import Flow

    config = client_config()
    if config is None:
        raise IntegrationError("Google не настроен: нет OAuth-клиента (GOOGLE_OAUTH_CLIENT_CONFIG).")
    flow = Flow.from_client_config(config, scopes=SCOPES, redirect_uri=redirect_uri(), autogenerate_code_verifier=True)
    url, state = flow.authorization_url(access_type="offline", include_granted_scopes="true", prompt="consent")
    request.session["google_oauth"] = {"state": state, "verifier": flow.code_verifier, "org": str(org.pk)}
    return url


def finish_auth(request, org) -> IntegrationConnection:
    from google_auth_oauthlib.flow import Flow

    saved = request.session.pop("google_oauth", None)
    if not saved or saved.get("org") != str(org.pk) or request.GET.get("state") != saved.get("state"):
        raise IntegrationError("Неверный или устаревший ответ авторизации. Начните подключение заново.")
    if request.GET.get("error"):
        raise IntegrationError("Доступ не предоставлен в окне Google.")
    config = client_config()
    if config is None:
        raise IntegrationError("Google не настроен.")
    flow = Flow.from_client_config(config, scopes=SCOPES, redirect_uri=redirect_uri(), state=saved["state"])
    flow.code_verifier = saved["verifier"]
    try:
        flow.fetch_token(code=request.GET.get("code", ""))
    except Exception as exc:  # noqa: BLE001
        raise IntegrationError(f"Google отклонил запрос токена: {_sanitize(exc)}") from exc
    creds = flow.credentials
    granted = list(creds.granted_scopes or creds.scopes or [])
    path = _write_token(org, creds.to_json())
    conn = connection(org)
    conn.status = (IntegrationConnection.Status.TEST if settings.APP_MODE == "demo"
                   else IntegrationConnection.Status.CONNECTED)
    conn.scopes = granted
    conn.secret_ref = str(path.relative_to(settings.BASE_DIR))
    conn.connected_at = timezone.now()
    conn.last_error = ""
    conn.save()
    return conn


def _write_token(org, data: str, prefix: str = "google") -> Path:
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(SECRETS_DIR, stat.S_IRWXU)
    path = SECRETS_DIR / f"{prefix}_{org.pk}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(data)
    return path


def disconnect(org):
    conn = connection(org)
    if conn.secret_ref:
        path = Path(settings.BASE_DIR) / conn.secret_ref
        if path.is_file():
            path.unlink()
    conn.secret_ref = ""
    conn.scopes = []
    conn.status = IntegrationConnection.Status.NOT_CONFIGURED
    conn.save()


def _credentials(org):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    conn = connection(org)
    if conn.status == IntegrationConnection.Status.NOT_CONFIGURED and not is_configured():
        raise IntegrationError("Google не настроен.")
    if not conn.secret_ref:
        raise IntegrationError("Google не подключён: выполните авторизацию на экране «Интеграции».")
    path = Path(settings.BASE_DIR) / conn.secret_ref
    if not path.is_file():
        raise IntegrationError("Токен Google не найден (стенд пересоздан?) — подключите Google заново.")
    creds = Credentials.from_authorized_user_info(json.loads(path.read_text(encoding="utf-8")), SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except Exception as exc:  # noqa: BLE001
            conn.mark_error(f"Не удалось обновить токен: {_sanitize(exc)}")
            raise IntegrationError("Срок доступа Google истёк — подключите Google заново.") from exc
        _write_token(org, creds.to_json())
    return creds


def _service(org, name, version):
    from googleapiclient.discovery import build

    return build(name, version, credentials=_credentials(org), cache_discovery=False)


def _call(org, fn):
    """Выполнить запрос; при ошибке — статус «ошибка», понятное сообщение."""
    conn = connection(org)
    try:
        result = fn()
    except IntegrationError:
        raise
    except Exception as exc:  # noqa: BLE001
        message = _sanitize(exc)
        conn.mark_error(message)
        raise IntegrationError(f"Ошибка Google API: {message}") from exc
    conn.mark_success()
    return result


# ---------- Drive ----------

def list_folder(org, folder_id: str) -> list[dict]:
    service = _service(org, "drive", "v3")

    def run():
        files, token = [], None
        while True:
            resp = service.files().list(
                q=f"'{folder_id}' in parents and trashed = false",
                fields="nextPageToken, files(id, name, mimeType, modifiedTime, md5Checksum, size, headRevisionId)",
                pageSize=100, pageToken=token, supportsAllDrives=True, includeItemsFromAllDrives=True,
            ).execute()
            files.extend(resp.get("files", []))
            token = resp.get("nextPageToken")
            if not token:
                return files

    return _call(org, run)


def download(org, file: dict) -> tuple[bytes, str]:
    """Скачивает поддерживаемый файл. Возвращает (данные, расширение)."""
    service = _service(org, "drive", "v3")
    mime = file.get("mimeType", "")
    if mime in GOOGLE_EXPORTS:
        export_mime, ext = GOOGLE_EXPORTS[mime]
        request = service.files().export_media(fileId=file["id"], mimeType=export_mime)
    elif mime in SUPPORTED_MIME:
        ext = SUPPORTED_MIME[mime]
        if int(file.get("size") or 0) > MAX_DOWNLOAD_BYTES:
            raise IntegrationError("Файл больше 10 МБ.")
        request = service.files().get_media(fileId=file["id"], supportsAllDrives=True)
    else:
        raise IntegrationError("Тип файла не поддерживается.")
    data = _call(org, request.execute)
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise IntegrationError("Файл больше 10 МБ.")
    return data, ext


# ---------- Sheets ----------

def read_sheet(org, spreadsheet_id: str, cell_range: str) -> list[list]:
    service = _service(org, "sheets", "v4")
    resp = _call(org, service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range=cell_range, valueRenderOption="FORMATTED_VALUE").execute)
    return resp.get("values", [])


def create_sheet(org, title: str, headers: list, rows: list) -> str:
    service = _service(org, "sheets", "v4")
    created = _call(org, service.spreadsheets().create(
        body={"properties": {"title": title}}, fields="spreadsheetId,spreadsheetUrl").execute)
    _call(org, service.spreadsheets().values().update(
        spreadsheetId=created["spreadsheetId"], range="A1", valueInputOption="RAW",
        body={"values": [headers] + rows}).execute)
    return created["spreadsheetUrl"]
