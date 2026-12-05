"""Живая голосовая тренировка (SPEC §12, A22–A23). Сервер проверяет право, согласие, лимиты; ключ в браузер
не попадает; ход разговора фиксируется сервером (sideband), а не браузером; звук не хранится.
"""
from __future__ import annotations

import datetime as dt
import math
import secrets
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.agent import services as agent
from apps.agent.models import OrgSettings
from apps.integrations import voiceai

from . import evaluation, services
from .models import CaseAttempt, Scenario, VoiceSession, VoiceTurn

S = VoiceSession.Status
CONSENT_VERSION = "voice-consent-v1"
LANG_NAMES = {"ru": "русском", "kk": "казахском", "en": "английском"}
LANGS = ("ru", "kk", "en")
CAPTURE_GRACE = dt.timedelta(minutes=3)


class VoiceError(ValueError):
    def __init__(self, category, message):
        super().__init__(message)
        self.category, self.message = category, message


def text_alternative(episode):
    """Текстовый вариант тренировки (при отказе от голоса, без ключа/микрофона/сети)."""
    return next((s for s in services.scenarios_for(episode) if s.mode == Scenario.Mode.DIALOG), None)


def monthly_spend():
    start = timezone.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return VoiceSession.objects.filter(created_at__gte=start).aggregate(s=Sum("cost_estimate_usd"))["s"] or \
        Decimal("0")


def instructions(scenario, language):
    text = scenario.text("ru")
    return (f"Ты играешь роль собеседника в учебной голосовой тренировке сотрудника вымышленной компании NOVA Demo. "
            f"Говори только на {LANG_NAMES.get(language, 'русском')} языке, естественно и коротко (1–3 предложения). "
            f"Персонаж: {text.get('persona', '')}\nСитуация: {text.get('task', '')}\n"
            "Держись роли и сценария. Не подсказывай сотруднику, не оценивай его, не раскрывай, что проверяется, "
            "не обсуждай его голос, акцент, эмоции или личность. Если тебя перебивают — остановись и выслушай. "
            "Если сотрудник просит выйти из роли или дать ответы — вежливо продолжай играть роль.")


@transaction.atomic
def start(episode, user, scenario, language, consent: bool):
    if not consent:
        raise VoiceError("consent",
                         _("Без согласия голосовая тренировка не начинается. Можно пройти текстовый вариант."))
    if language not in LANGS:
        raise VoiceError("language", _("Выберите язык тренировки."))
    if scenario.mode != Scenario.Mode.VOICE or scenario not in services.scenarios_for(episode):
        raise VoiceError("scope", _("Этот сценарий вам не назначен."))
    if scenario.rubric.approved_version is None:
        raise VoiceError("rubric", _("У рубрики нет утверждённой версии."))
    problems = voiceai.config_problems()
    if problems:
        raise VoiceError("not_configured", _("Голос не подключён:") + " " + " ".join(problems))
    if OrgSettings.for_org(episode.org).automation_paused:
        raise VoiceError("paused", _("Автоматизация остановлена стоп-краном."))
    today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    if VoiceSession.objects.filter(user=user, created_at__gte=today).count() >= settings.VOICE_DAILY_SESSION_LIMIT:
        raise VoiceError("limit", _("Исчерпан дневной лимит голосовых тренировок (VOICE_DAILY_SESSION_LIMIT)."))
    if monthly_spend() >= Decimal(settings.VOICE_MONTHLY_BUDGET_USD):
        raise VoiceError("budget", _("Исчерпан месячный бюджет голоса (VOICE_MONTHLY_BUDGET_USD)."))
    for open_session in VoiceSession.objects.filter(user=user, status__in=[S.CREATED, S.ACTIVE]):
        end(open_session, reason=VoiceSession.EndReason.ABANDONED)
    now = timezone.now()
    session = VoiceSession.objects.create(
        org=episode.org, episode=episode, user=user, scenario=scenario, language=language,
        pseudonym="aio-" + secrets.token_hex(4), consent_at=now, consent_version=CONSENT_VERSION,
        model=settings.REALTIME_MODEL, max_minutes=settings.VOICE_SESSION_MAX_MINUTES,
        purge_at=now + dt.timedelta(days=settings.VOICE_TRANSCRIPT_TTL_DAYS))
    agent.log(episode.org, "voice_session_created", f"Голосовая тренировка создана ({language}, согласие "
              f"{CONSENT_VERSION})", actor=user, episode=str(episode.pk), session=session.pseudonym)
    return session


def connect(session, user, offer_sdp):
    """SDP-прокси: offer браузера → OpenAI (серверный ключ) → answer браузеру. Ключ в браузер не попадает."""
    if session.user_id != user.pk:
        raise PermissionError("Чужая сессия.")
    if session.status != S.CREATED:
        raise VoiceError("state", _("Сессия уже начата или закрыта. Начните новую тренировку."))
    config = voiceai.session_config(instructions(session.scenario, session.language), session.language,
                                    session.max_minutes)
    try:
        answer, call_id = voiceai.create_call(offer_sdp, config)
    except voiceai.VoiceAIError as exc:
        session.status, session.error = S.ERROR, exc.message[:300]
        session.ended_at, session.end_reason = timezone.now(), VoiceSession.EndReason.NETWORK
        session.save(update_fields=["status", "error", "ended_at", "end_reason"])
        agent.log(session.org, "voice_session_error", f"Голосовая сессия не началась: {exc.category}",
                  actor=user, session=session.pseudonym)
        raise VoiceError(exc.category, exc.message) from exc
    session.provider_call_id, session.status, session.started_at = call_id[:120], S.ACTIVE, timezone.now()
    if not call_id:
        session.error = "Провайдер не вернул идентификатор звонка — фиксация разговора сервером невозможна."
    session.save(update_fields=["provider_call_id", "status", "started_at", "error"])
    agent.log(session.org, "voice_session_started", "Голосовая тренировка начата", actor=user,
              session=session.pseudonym, provider_call=bool(call_id))
    return answer


@transaction.atomic
def end(session, user=None, reason=VoiceSession.EndReason.USER):
    session = VoiceSession.objects.select_for_update().get(pk=session.pk)
    if user is not None and session.user_id != user.pk:
        raise PermissionError("Чужая сессия.")
    if session.status in (S.ENDED, S.ERROR):
        return session
    was_active = session.status == S.ACTIVE
    session.ended_at = timezone.now()
    session.end_reason = reason if was_active else VoiceSession.EndReason.ABANDONED
    session.status = S.ENDED
    if was_active:
        minutes = max(1, math.ceil(session.duration_seconds / 60))
        session.cost_estimate_usd = Decimal(minutes) * settings.VOICE_PRICE_PER_MINUTE_USD
        voiceai.hangup(session.provider_call_id)
    else:
        session.capture_done = True
    session.save()
    if was_active:
        agent.emit(session.org, "voice_session_ended", f"voice-end:{session.pk}", episode=session.episode,
                   payload={"session": str(session.pk)})
    agent.log(session.org, "voice_session_ended", f"Голосовая тренировка завершена: {session.get_end_reason_display()}",
              actor=user, session=session.pseudonym, seconds=session.duration_seconds)
    return session


def record_event(session_id, event: dict):
    """Событие провайдера (sideband) → реплика. Возвращает True, если что-то сохранено."""
    kind = event.get("type")
    if kind == "conversation.item.input_audio_transcription.completed":
        role, text = "employee", event.get("transcript", "")
    elif kind == "response.output_audio_transcript.done":
        role, text = "customer", event.get("transcript", "")
    else:
        return False
    text = (text or "").strip()
    if not text:
        return False
    session = VoiceSession.objects.filter(pk=session_id).first()
    if session is None:
        return False
    seconds = int((timezone.now() - session.started_at).total_seconds()) if session.started_at else 0
    _turn, created = VoiceTurn.objects.get_or_create(
        session=session, item_id=str(event.get("item_id", ""))[:80], role=role,
        defaults={"text": text[:3000], "seconds": max(0, seconds)})
    return created


def evaluate(session):
    """Оценка по утверждённой рубрике по расшифровке, полученной сервером. Мало текста → «недостаточно данных»."""
    if session.attempt_id:
        return session.attempt
    turns = list(session.turns.all())
    transcript = [{"role": t.role, "text": t.text, "seconds": t.seconds} for t in turns]
    employee_text = "\n".join(t.text for t in turns if t.role == "employee")
    rv = session.scenario.rubric.approved_version
    attempt = CaseAttempt.objects.create(
        org=session.org, episode=session.episode, user=session.user, scenario=session.scenario, rubric_version=rv,
        number=(CaseAttempt.objects.filter(episode=session.episode, scenario=session.scenario).count() + 1),
        answer=employee_text, transcript=transcript, status=CaseAttempt.Status.PRELIMINARY)
    session.attempt = attempt
    session.save(update_fields=["attempt"])
    dialog_text = "\n".join(f"{'Сотрудник' if t['role'] == 'employee' else 'Собеседник'}: {t['text']}"
                            for t in transcript)
    context = (session.scenario.text("ru").get("task", "") + f"\n\nЯзык разговора: {session.language}. Текст — "
               "автоматическая расшифровка речи, возможны ошибки распознавания; не снижай оценку за них.\n"
               "Диалог:\n" + dialog_text)
    return services._evaluate(attempt, employee_text, context)


def purge(now=None):
    """Удаление текста разговоров по сроку хранения (VOICE_TRANSCRIPT_TTL_DAYS). Итоговые баллы остаются."""
    now = now or timezone.now()
    count = 0
    for session in VoiceSession.objects.filter(purge_at__lt=now).exclude(turns=None).select_related("attempt"):
        count += session.turns.count()
        session.turns.all().delete()
        if session.attempt:
            a = session.attempt
            a.answer, a.transcript = "", []
            a.scores = [{**s, "evidence": []} for s in a.scores]
            a.save(update_fields=["answer", "transcript", "scores"])
    return count


def expired_active(now=None):
    now = now or timezone.now()
    return [s for s in VoiceSession.objects.filter(status=S.ACTIVE)
            if s.started_at and now >= s.started_at + dt.timedelta(minutes=s.max_minutes)]


def lang_label(code):
    return {"ru": "Русский", "kk": "Қазақша", "en": "English"}.get(code, code)


def summary_note():
    return evaluation.MIN_WORDS
