"""Обработка очередей отдельным процессом (run_worker / run_due_jobs).

- Захват с арендой: на SQLite — один worker, условное обновление статуса;
  на PostgreSQL — select_for_update(skip_locked=True).
- Повтор с задержкой 1/5/15/60 минут, не больше MAX_ATTEMPTS.
- Неоднозначный результат отправки → «нужна ручная сверка», без повтора (A32).
- Стоп-кран (automation_paused) блокирует новые действия (A33).
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import socket

from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.models import Organization
from apps.integrations import gmail, mail

from . import clock, handlers, services
from .models import Event, Job, OrgSettings, OutboxMessage

logger = logging.getLogger("apps.agent.worker")
Status = Event.Status
State = OutboxMessage.State
LEASE = dt.timedelta(minutes=5)
BACKOFF_MINUTES = (1, 5, 15, 60)
MAX_ATTEMPTS = 5
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"


def _claim(model, qs):
    """Атомарно забрать запись: статус → running, аренда. Возвращает объект или None."""
    now = timezone.now()
    with transaction.atomic():
        if connection.vendor == "postgresql":
            obj = qs.select_for_update(skip_locked=True).first()
        else:
            obj = qs.first()
        if obj is None:
            return None
        updated = model.objects.filter(pk=obj.pk, status=obj.status).update(
            status=Status.RUNNING, locked_by=WORKER_ID, lease_until=now + LEASE, attempts=obj.attempts + 1,
        )
        if not updated:
            return None
    obj.refresh_from_db()
    return obj


def _finish(obj, status, error=""):
    obj.status, obj.last_error = status, error[:500]
    obj.locked_by, obj.lease_until = "", None
    if status in (Status.SUCCEEDED, Status.FAILED, Status.MANUAL, Status.CANCELLED):
        obj.finished_at = timezone.now()
    obj.save()


def _retry_or_fail(obj, error):
    if obj.attempts >= MAX_ATTEMPTS:
        _finish(obj, Status.FAILED, error)
        return
    delay = BACKOFF_MINUTES[min(obj.attempts - 1, len(BACKOFF_MINUTES) - 1)]
    obj.available_at = timezone.now() + dt.timedelta(minutes=delay)
    _finish(obj, Status.RETRY, error)


def recover_expired_leases():
    """Задачи упавшего worker'а (истекла аренда) возвращаются в очередь; письма — на ручную сверку."""
    now = timezone.now()
    for model in (Event, Job):
        model.objects.filter(status=Status.RUNNING, lease_until__lt=now).update(
            status=Status.RETRY, locked_by="", lease_until=None, last_error="Аренда истекла — повтор.")
    # Письмо могло уйти до падения: не повторяем вслепую.
    OutboxMessage.objects.filter(status=Status.RUNNING, lease_until__lt=now).update(
        status=Status.MANUAL, state=State.MANUAL, locked_by="", lease_until=None,
        last_error="Обработка прервалась во время отправки — проверьте, ушло ли письмо.")


def _ready(qs):
    return qs.filter(status__in=[Status.PENDING, Status.RETRY], available_at__lte=timezone.now())


def process_events(org, limit=50) -> int:
    done = 0
    while done < limit:
        event = _claim(Event, _ready(Event.objects.filter(org=org)).order_by("created_at"))
        if event is None:
            break
        try:
            handlers.handle_event(event)
        except handlers.PermanentError as exc:
            _finish(event, Status.FAILED, str(exc))
        except Exception as exc:  # noqa: BLE001 — фиксируем и повторяем
            logger.exception("Ошибка обработки события %s", event.pk)
            _retry_or_fail(event, f"{exc.__class__.__name__}: {exc}")
        else:
            _finish(event, Status.SUCCEEDED)
        done += 1
    return done


def process_jobs(org, limit=50) -> int:
    done = 0
    sim_now = clock.now(org)
    while done < limit:
        job = _claim(Job, _ready(Job.objects.filter(org=org, run_at__lte=sim_now)).order_by("run_at"))
        if job is None:
            break
        try:
            result = handlers.run_job(job)
        except handlers.PermanentError as exc:
            _finish(job, Status.FAILED, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Ошибка задания %s", job.pk)
            _retry_or_fail(job, f"{exc.__class__.__name__}: {exc}")
        else:
            job.result = result or {}
            _finish(job, Status.SUCCEEDED)
        done += 1
    return done


def process_outbox(org, limit=20) -> int:
    allowed, reason = services.sends_allowed(org)
    if not allowed:
        return 0
    done = 0
    while done < limit:
        message = _claim(OutboxMessage, _ready(OutboxMessage.objects.filter(org=org, state=State.QUEUED))
                         .order_by("created_at"))
        if message is None:
            break
        send_one(message)
        done += 1
    return done


def send_one(message):
    org = message.org
    try:
        actual = mail.route_test(org)
    except mail.RoutingError as exc:
        message.state, message.error_category = State.MANUAL, "routing"
        _finish(message, Status.MANUAL, str(exc))
        return
    subject, body = mail.test_wrapper(message.subject, message.body, message.logical_to, message.logical_cc,
                                      message.logical_bcc)
    raw = mail.build_raw("", actual, subject, body, {"to": message.logical_to})
    message.actual_to, message.provider = actual, "gmail"
    result = gmail.send_raw(org, raw)
    message.error_category = "" if result.category == "ok" else result.category
    if result.category == "ok":
        message.state, message.accepted_at = State.ACCEPTED, timezone.now()
        message.provider_message_id, message.provider_thread_id = result.message_id, result.thread_id
        _finish(message, Status.SUCCEEDED)
        services.log(org, "mail_accepted", f"Письмо «{message.subject[:100]}» принято Gmail (id {result.message_id})",
                     case=message.case, outbox=str(message.pk))
    elif result.category == "ambiguous":
        message.state = State.MANUAL
        _finish(message, Status.MANUAL, f"Неоднозначный результат: {result.error}. Проверьте папку «Отправленные».")
    elif result.category == "transient":
        _retry_or_fail(message, result.error)
        if message.status == Status.FAILED:
            message.state = State.FAILED
            message.save(update_fields=["state"])
    else:
        message.state = State.FAILED
        _finish(message, Status.FAILED, result.error)


def run_once(org=None, periodic=False) -> dict:
    """Один проход по всем очередям организации(й). Стоп-кран блокирует новые действия."""
    recover_expired_leases()
    stats = {"events": 0, "jobs": 0, "mail": 0, "paused_orgs": 0}
    orgs = [org] if org else list(Organization.objects.filter(is_active=True))
    for o in orgs:
        if OrgSettings.for_org(o).automation_paused:
            stats["paused_orgs"] += 1
            continue
        if periodic:  # фоновый процесс: сегодняшние задания по расписанию (идемпотентно)
            from . import schedule
            schedule.ensure(o)
        stats["events"] += process_events(o)
        stats["jobs"] += process_jobs(o)
        stats["events"] += process_events(o)  # события, порождённые заданиями
        stats["mail"] += process_outbox(o)
    return stats
