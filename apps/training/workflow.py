"""Обработчики событий модуля тренировок (регистрируются в apps.agent.handlers)."""
from django.utils import timezone

from apps.agent.handlers import on_event

from . import voice
from .models import VoiceSession


class CaptureNotReady(Exception):
    """Сервер ещё получает последние реплики — повтор позже (обычный retry worker'а)."""


@on_event("voice_session_ended")
def voice_ended(event):
    session = VoiceSession.objects.filter(pk=event.payload.get("session")).first()
    if session is None:
        return {"skipped": "missing"}
    if session.attempt_id:
        return {"skipped": "evaluated"}
    if not session.capture_done and session.ended_at and timezone.now() < session.ended_at + voice.CAPTURE_GRACE:
        raise CaptureNotReady("Ждём завершения фиксации разговора")
    attempt = voice.evaluate(session)
    return {"attempt": str(attempt.pk), "status": attempt.status}
