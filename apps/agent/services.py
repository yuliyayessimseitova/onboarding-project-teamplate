"""Сервисы автоматизации: события, задания, очередь писем, журнал (SPEC §15).

Все функции идемпотентны по ключу: повторный вызов возвращает существующую запись.
Время — по демо-часам организации (apps.agent.clock).
"""
from __future__ import annotations

from django.conf import settings
from django.db import IntegrityError, transaction

from apps.integrations import mail

from . import clock
from .models import ActivityLog, Event, Job, OrgSettings, OutboxMessage

Status = Event.Status
State = OutboxMessage.State


def log(org, kind, message, case=None, actor=None, correlation_id=None, **details):
    return ActivityLog.objects.create(
        org=org, case=case, kind=kind, message=message[:500], details=details, actor=actor,
        sim_time=clock.now(org), correlation_id=correlation_id,
    )


def emit(org, type_, key, case=None, episode=None, payload=None, actor=None, source="app"):
    """Записать событие во входящую очередь. Повтор с тем же ключом → то же событие (created=False)."""
    try:
        with transaction.atomic():
            event = Event.objects.create(
                org=org, type=type_, idempotency_key=key[:200], case=case,
                episode=episode or getattr(case, "episode", None),
                payload=payload or {}, actor=actor, source=source, occurred_at=clock.now(org),
            )
            return event, True
    except IntegrityError:
        return Event.objects.get(org=org, idempotency_key=key[:200]), False


def schedule(org, type_, key, run_at, case=None, payload=None, version=1):
    job, created = Job.objects.get_or_create(
        org=org, idempotency_key=key[:200],
        defaults={"type": type_, "run_at": run_at, "case": case, "payload": payload or {}, "schedule_version": version},
    )
    return job, created


def cancel_jobs(case, reason, older_than_version=None):
    qs = Job.objects.filter(case=case, status__in=[Status.PENDING, Status.RETRY])
    if older_than_version is not None:
        qs = qs.filter(schedule_version__lt=older_than_version)
    count = 0
    for job in qs:
        job.status, job.last_error = Status.CANCELLED, reason[:500]
        job.save(update_fields=["status", "last_error"])
        count += 1
    return count


def enqueue_mail(org, kind, key, to, subject, body, case=None, cc=None, bcc=None, language="ru"):
    """Поставить письмо в очередь. Состояние зависит от режима почты организации.

    off → «не отправлено: почта выключена»; preview → «предпросмотр»; test → в очередь
    (при ускоренном демо-времени без разрешения — «задержано»).
    """
    org_settings = OrgSettings.for_org(org)
    mode = org_settings.mail_mode
    if mode == OrgSettings.MailMode.OFF:
        state, status = State.SUPPRESSED, Status.CANCELLED
    elif mode == OrgSettings.MailMode.PREVIEW:
        state, status = State.PREVIEW, Status.CANCELLED
    elif clock.is_simulated(org) and not org_settings.allow_sends_in_simulation:
        state, status = State.HELD, Status.CANCELLED
    else:
        state, status = State.QUEUED, Status.PENDING
    message, created = OutboxMessage.objects.get_or_create(
        org=org, idempotency_key=key[:200],
        defaults={
            "kind": kind, "case": case, "logical_to": list(to), "logical_cc": list(cc or []),
            "logical_bcc": list(bcc or []), "subject": subject[:300], "body": body, "state": state,
            "status": status, "language": language, "sim_created_at": clock.now(org),
        },
    )
    if created:
        log(org, "mail_enqueued", f"Письмо «{subject[:120]}»: {message.get_state_display()}", case=case,
            outbox=str(message.pk), mail_kind=kind)
    return message, created


def cancel_mail(case, reason, kinds=None):
    qs = OutboxMessage.objects.filter(case=case, state__in=[State.QUEUED, State.HELD, State.PREVIEW])
    if kinds:
        qs = qs.filter(kind__in=kinds)
    count = qs.update(state=State.CANCELLED, status=Status.CANCELLED, last_error=reason[:500])
    return count


def sends_allowed(org) -> tuple[bool, str]:
    """Можно ли сейчас реально отправлять письма (двойное разрешение: сервер + интерфейс)."""
    org_settings = OrgSettings.for_org(org)
    if not settings.EXTERNAL_SENDS_ENABLED:
        return False, "Внешние отправки запрещены на уровне сервера (EXTERNAL_SENDS_ENABLED=false)."
    if org_settings.automation_paused:
        return False, "Автоматизация остановлена (стоп-кран)."
    if org_settings.mail_mode != OrgSettings.MailMode.TEST:
        return False, "Режим почты не «тест»."
    if not mail.allowlist(org):
        return False, "Нет подтверждённого тестового адреса."
    if clock.is_simulated(org) and not org_settings.allow_sends_in_simulation:
        return False, "Демо-время ускорено, отправка при симуляции не разрешена."
    return True, ""
