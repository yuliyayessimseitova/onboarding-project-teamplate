"""VoiceAI — адаптер OpenAI Realtime через WebRTC (этап 08; SPEC §12).

Схема без передачи ключа в браузер: браузер создаёт SDP-offer и отправляет его НАШЕМУ серверу; сервер
пересылает его в OpenAI (`POST /v1/realtime/calls`, multipart sdp + session) с серверным ключом и
возвращает браузеру SDP-answer. Аудио идёт напрямую браузер ↔ OpenAI (WebRTC); сервер звук не получает и
не хранит. Ход разговора сервер получает отдельным подключением к звонку (sideband, `call_id`) —
см. apps.training.voice_monitor. Вызовы сверены с исходным кодом официального SDK openai 3.50.0.

Состояния: «не настроен» (нет ключа или бюджет голоса 0), «тестовый» (demo), «подключён» (pilot), «ошибка».
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.conf import settings
from django.utils.translation import gettext_lazy as _

STATE_LABELS = {"not_configured": _("не настроен"), "test": _("тестовый"), "connected": _("подключён"),
                "error": _("ошибка")}


class VoiceAIError(Exception):
    """category: not_configured | network | auth | rate_limit | api | bad_offer"""

    def __init__(self, category, message):
        super().__init__(message)
        self.category, self.message = category, message


def config_problems() -> list[str]:
    problems = []
    if not settings.OPENAI_API_KEY:
        problems.append(str(_("Не задан ключ OPENAI_API_KEY (только в настройках окружения стенда/сервера).")))
    if Decimal(settings.VOICE_MONTHLY_BUDGET_USD) <= 0:
        problems.append(str(_("Бюджет голоса VOICE_MONTHLY_BUDGET_USD равен 0 — голосовые сессии запрещены.")))
    return problems


@dataclass
class Status:
    state: str
    label: str
    model: str
    reasons: list


def status(last_error=False) -> Status:
    problems = config_problems()
    if problems:
        state = "not_configured"
    elif last_error:
        state = "error"
    else:
        state = "test" if settings.APP_MODE == "demo" else "connected"
    return Status(state, str(STATE_LABELS[state]), settings.REALTIME_MODEL, problems)


def client(async_=False):
    import openai

    cls = openai.AsyncOpenAI if async_ else openai.OpenAI
    return cls(api_key=settings.OPENAI_API_KEY, timeout=20.0, max_retries=0)


def session_config(instructions, language, max_minutes):
    """Конфигурация сессии Realtime. Голос и субтитры; автоматическое определение реплик с перебиванием."""
    return {
        "type": "realtime",
        "model": settings.REALTIME_MODEL,
        "instructions": instructions,
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "transcription": {"model": settings.VOICE_TRANSCRIBE_MODEL, "language": language},
                "turn_detection": {"type": "server_vad", "create_response": True, "interrupt_response": True},
            },
            "output": {"voice": settings.VOICE_VOICE},
        },
        "max_output_tokens": 600,
    }


def create_call(offer_sdp: str, config: dict) -> tuple[str, str]:
    """Переслать SDP-offer в OpenAI. Возвращает (answer_sdp, call_id). call_id — из заголовка Location."""
    import openai

    if config_problems():
        raise VoiceAIError("not_configured", " ".join(config_problems()))
    if not offer_sdp.startswith("v=0") or len(offer_sdp) > 20000:
        raise VoiceAIError("bad_offer", str(_("Некорректный SDP-offer браузера.")))
    try:
        resp = client().realtime.calls.create(sdp=offer_sdp, session=config)
    except openai.APITimeoutError:
        raise VoiceAIError("network", str(_("OpenAI не ответил вовремя."))) from None
    except openai.APIConnectionError:
        raise VoiceAIError("network", str(_("Нет соединения с OpenAI (сеть или доступ к api.openai.com)."))) from None
    except (openai.AuthenticationError, openai.PermissionDeniedError):
        raise VoiceAIError("auth", str(_("Ключ OpenAI отклонён: проверьте его в настройках окружения."))) from None
    except openai.RateLimitError:
        raise VoiceAIError("rate_limit", str(_("OpenAI ограничил частоту запросов или квоту."))) from None
    except openai.APIStatusError as exc:
        raise VoiceAIError("api", f"OpenAI Realtime: HTTP {exc.status_code}") from None
    location = resp.response.headers.get("location", "")
    call_id = location.rstrip("/").rsplit("/", 1)[-1] if location else ""
    return resp.text, call_id


def hangup(call_id: str) -> bool:
    if not call_id or config_problems():
        return False
    try:
        client().realtime.calls.hangup(call_id)
        return True
    except Exception:  # noqa: BLE001 — звонок мог уже завершиться; фиксируем как «не подтверждено»
        return False
