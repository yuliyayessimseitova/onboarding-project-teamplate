"""Правила пребординга для worker'а (SPEC §7, §15). Детерминированный код, без ИИ.

offer_accepted_and_date_confirmed → пакет заявок (один раз), письма службам, расписание проверок.
start_date_changed → новые сроки открытых заявок, отмена устаревших заданий и писем, уведомления.
offer_withdrawn → отмена будущих операций, заявки на отмену/возврат ресурсов.
day_before_start (T-1) → gate + приветственное письмо (не более одного).
"""
from __future__ import annotations

import datetime as dt

from django.db import transaction
from django.utils import timezone

from apps.agent import clock
from apps.agent import services as agent
from apps.agent.handlers import PermanentError, on_event, on_job
from apps.agent.models import OutboxMessage
from apps.directory.models import EquipmentPackage, ServiceContact
from apps.directory.workdays import is_working_day, shift_working_days

from . import emails
from .models import PreboardingCase, ServiceRequest
from .services import readiness

Kind = ServiceRequest.Kind
RStatus = ServiceRequest.Status
CStatus = PreboardingCase.Status
State = OutboxMessage.State
ONSITE = ("office", "hybrid", "production", "rotation")
PACKAGE_KIND = {EquipmentPackage.Kind.IT: Kind.IT, EquipmentPackage.Kind.ADMIN: Kind.WORKPLACE,
                EquipmentPackage.Kind.SAFETY: Kind.SAFETY}
SERVICE_FOR_KIND = {Kind.IT: ServiceContact.Service.IT, Kind.WORKPLACE: ServiceContact.Service.ADMIN,
                    Kind.SAFETY: ServiceContact.Service.ADMIN, Kind.PASS: ServiceContact.Service.SECURITY}


def _case(obj) -> PreboardingCase:
    case_id = (obj.payload or {}).get("case") or getattr(obj, "case_id", None)
    case = PreboardingCase.objects.filter(pk=case_id).select_related("episode", "location").first()
    if case is None:
        raise PermanentError("Случай пребординга не найден.")
    return case


def _at(org, day: dt.date, hour: int) -> dt.datetime:
    local = timezone.make_aware(dt.datetime.combine(day, dt.time(hour)))
    return max(local, clock.now(org))


def _due(case, lead_days: int):
    """Срок = за lead рабочих дней до выхода; если уже прошёл — ближайший рабочий день (сегодня или
    следующий, если сегодня выходной/праздник), «срочно»."""
    start = timezone.localtime(case.start_at).date()
    due = shift_working_days(case.org, start, -max(lead_days, 1))
    today = clock.today(case.org)
    if due < today:
        nearest = today if is_working_day(case.org, today) else shift_working_days(case.org, today, 1)
        return nearest, True
    return due, False


def _contact(org, kind):
    service = SERVICE_FOR_KIND.get(kind)
    if service is None:
        return None
    return ServiceContact.objects.filter(org=org, service=service, is_active=True).first()


def _plan_requests(case):
    """Состав заявок по пакетам должности и формату работы (детерминированно)."""
    episode = case.episode
    items = []
    for package in case.packages.all():
        kind = PACKAGE_KIND.get(package.kind, Kind.EQUIPMENT)
        items.append(dict(kind=kind, title=f"{package.name}", package=package, critical=True,
                          details=f"Состав: {package.items.replace(chr(10), '; ')}" if package.items else "",
                          lead=package.lead_time_days or 2))
    if case.work_format in ONSITE:
        items.append(dict(kind=Kind.PASS, title="Пропуск на первый день", critical=True, lead=3))
    if case.job_profile.safety_clearance_required and not any(i["kind"] == Kind.SAFETY for i in items):
        items.append(dict(kind=Kind.SAFETY, title="Вводный инструктаж и допуск к работе", critical=True, lead=3,
                          assignee=case.department.head if case.department else None))
    mentor = episode.mentor or case.backup_mentor
    items.append(dict(kind=Kind.MENTOR, title="Наставник предупреждён и свободен в первые дни", critical=False,
                      lead=3, assignee=mentor, blocked=None if mentor else "Наставник не назначен"))
    items.append(dict(kind=Kind.FIRST_DAY, title="Программа первого дня согласована с руководителем",
                      critical=False, lead=2, assignee=episode.manager))
    plan_note = None if case.plan_status != PreboardingCase.PlanStatus.NEEDS_INFO else \
        "Нужна информация: нет утверждённого шаблона и должностной инструкции"
    items.append(dict(kind=Kind.PLAN, title="План адаптации подготовлен и утверждён руководителем", critical=False,
                      lead=2, assignee=episode.manager, blocked=plan_note))
    return items


@on_event("offer_accepted_and_date_confirmed")
@transaction.atomic
def on_launch(event):
    # Одна транзакция на весь обработчик: при сбое откатывается всё (заявки, письма, задания),
    # и повтор события выполнит работу полностью (идемпотентность без «полузапусков»).
    case = PreboardingCase.objects.select_for_update().get(pk=_case(event).pk)
    if case.status == CStatus.CANCELLED:
        return {"skipped": "cancelled"}
    if case.requests.exists():  # идемпотентность: пакет заявок создаётся один раз (A08)
        return {"skipped": "already_launched"}
    case.status = CStatus.ACTIVE
    case.save(update_fields=["status", "updated_at"])
    episode = case.episode
    episode.status = episode.Status.PREBOARDING
    episode.save(update_fields=["status", "updated_at"])
    created = []
    for item in _plan_requests(case):
        due, urgent = _due(case, item["lead"])
        req = ServiceRequest.objects.create(
            case=case, kind=item["kind"], title=item["title"], details=item.get("details", ""),
            package=item.get("package"), critical=item["critical"], urgent=urgent, due_date=due,
            original_due_date=due, service_contact=_contact(case.org, item["kind"]),
            assignee=item.get("assignee"),
            status=RStatus.BLOCKED if item.get("blocked") else RStatus.NEW, note=item.get("blocked") or "",
        )
        created.append(req)
    agent.log(case.org, "requests_created", f"Создано заявок: {len(created)} (критичных: "
              f"{sum(r.critical for r in created)})", case=case, correlation_id=event.correlation_id)
    for req in created:
        _notify_request(req)
    _schedule(case)
    from apps.plans import services as plans

    plan = plans.prepare_for_case(case)
    return {"requests": len(created), "plan": str(plan.pk) if plan else None}


def _notify_request(req):
    to = emails.request_recipients(req)
    if not to:
        return
    subject, body = emails.service_request(req)
    case = req.case
    message, _ = agent.enqueue_mail(case.org, "service_request", f"req:{req.pk}:v{case.schedule_version}", to,
                                    subject, body, case=case, cc=emails.hr_addresses(case))
    if req.status == RStatus.NEW and message.state in (State.QUEUED, State.PREVIEW, State.SUPPRESSED, State.HELD):
        req.status = RStatus.SENT if message.state == State.QUEUED else req.status
        req.save(update_fields=["status", "updated_at"])


def _schedule(case):
    org, v = case.org, case.schedule_version
    start = timezone.localtime(case.start_at).date()
    agent.schedule(org, "preboarding_t7_check", f"t7:{case.pk}:v{v}", _at(org, start - dt.timedelta(days=7), 10),
                   case=case, payload={"case": str(case.pk)}, version=v)
    t1 = shift_working_days(org, start, -1)
    agent.schedule(org, "day_before_start", f"t1:{case.pk}:v{v}", _at(org, t1, 10), case=case,
                   payload={"case": str(case.pk)}, version=v)
    agent.schedule(org, "start_day_check", f"startcheck:{case.pk}:v{v}", _at(org, start, 18), case=case,
                   payload={"case": str(case.pk)}, version=v)
    for req in case.requests.filter(critical=True).exclude(status__in=[RStatus.DONE, RStatus.CANCELLED]):
        agent.schedule(org, "request_overdue_check", f"overdue:{req.pk}:v{v}:{req.due_date}",
                       _at(org, req.due_date, 18), case=case,
                       payload={"case": str(case.pk), "request": str(req.pk)}, version=v)


@on_event("start_date_changed")
@transaction.atomic
def on_date_changed(event):
    case = _case(event)
    if case.status != CStatus.ACTIVE:
        return {"skipped": case.status}
    version = event.payload.get("version", case.schedule_version)
    if version != case.schedule_version:
        return {"skipped": "stale_version"}  # был ещё один перенос — его событие всё сделает
    old_start = dt.datetime.fromisoformat(event.payload["old"])
    cancelled_jobs = agent.cancel_jobs(case, "Дата выхода изменена", older_than_version=version)
    stale = OutboxMessage.objects.filter(case=case, state__in=[State.QUEUED, State.HELD, State.PREVIEW],
                                         kind__in=["welcome", "hr_gate_alert", "overdue"])
    cancelled_mail = stale.update(state=State.CANCELLED, status=OutboxMessage.Status.CANCELLED,
                                  last_error="Дата выхода изменена")
    moved = []
    for req in case.requests.filter(status__in=ServiceRequest.OPEN_STATUSES):
        lead = (req.package.lead_time_days if req.package and req.package.lead_time_days else
                {Kind.PASS: 3, Kind.SAFETY: 3, Kind.MENTOR: 3}.get(req.kind, 2))
        due, urgent = _due(case, lead)
        if due != req.due_date:
            agent.log(case.org, "request_rescheduled", f"«{req.title}»: срок {req.due_date} → {due}", case=case,
                      request=str(req.pk))
            req.due_date, req.urgent = due, urgent
            req.save(update_fields=["due_date", "urgent", "updated_at"])
        moved.append(req)
        if emails.request_recipients(req):
            subject, body = emails.services_date_changed(req, old_start)
            agent.enqueue_mail(case.org, "service_date_changed", f"reqdate:{req.pk}:v{version}",
                               emails.request_recipients(req), subject, body, case=case,
                               cc=emails.hr_addresses(case))
    # Если приветствие уже ушло — второе не шлём, а сообщаем о переносе (A10).
    if OutboxMessage.objects.filter(case=case, kind="welcome", state=State.ACCEPTED).exists():
        subject, body = emails.date_changed(case, old_start)
        agent.enqueue_mail(case.org, "date_changed", f"datechange:{case.pk}:v{version}", [case.personal_email],
                           subject, body, case=case, cc=emails.hr_addresses(case), language=case.language)
    _schedule(case)
    agent.log(case.org, "start_change_processed", f"Перенос обработан: отменено заданий {cancelled_jobs}, писем "
              f"{cancelled_mail}; пересчитано заявок {len(moved)}", case=case, correlation_id=event.correlation_id)
    return {"cancelled_jobs": cancelled_jobs, "rescheduled": len(moved)}


@on_event("offer_withdrawn")
@transaction.atomic
def on_withdrawn(event):
    case = _case(event)
    agent.cancel_jobs(case, "Отказ от выхода")
    agent.cancel_mail(case, "Отказ от выхода")
    returns = 0
    today = clock.today(case.org)
    for req in case.requests.exclude(kind=Kind.RETURN):
        if req.status in (RStatus.NEW, RStatus.BLOCKED):
            req.status, req.note = RStatus.CANCELLED, "Отказ от выхода"
            req.save(update_fields=["status", "note", "updated_at"])
        elif req.status in (RStatus.SENT, RStatus.IN_PROGRESS, RStatus.DONE):
            previous = req.status
            req.status, req.note = RStatus.CANCELLED, f"Отказ от выхода (было: {previous})"
            req.save(update_fields=["status", "note", "updated_at"])
            ret, created = ServiceRequest.objects.get_or_create(
                case=case, kind=Kind.RETURN, package=req.package, title=f"Отмена / возврат: {req.title}",
                defaults=dict(service_contact=req.service_contact, assignee=req.assignee, critical=False,
                              due_date=shift_working_days(case.org, today, 2),
                              original_due_date=shift_working_days(case.org, today, 2)),
            )
            if created:
                returns += 1
                if emails.request_recipients(ret):
                    subject, body = emails.cancellation(ret)
                    message, _ = agent.enqueue_mail(case.org, "cancellation", f"return:{ret.pk}",
                                                    emails.request_recipients(ret), subject, body, case=case,
                                                    cc=emails.hr_addresses(case))
    agent.log(case.org, "withdraw_processed", f"Отказ обработан: заявок на отмену/возврат — {returns}", case=case,
              correlation_id=event.correlation_id)
    return {"returns": returns}


@on_event("actual_start_confirmed")
@transaction.atomic
def on_started(event):
    from apps.plans import services as plans

    from apps.surveys import services as surveys

    case = _case(event)
    return {"plan": plans.on_actual_start(case.episode, correlation_id=event.correlation_id),
            "surveys": surveys.schedule_for_episode(case.episode)}


def _job_case_active(job):
    case = _case(job)
    if case.status != CStatus.ACTIVE or job.schedule_version != case.schedule_version:
        return None
    return case


@on_job("preboarding_t7_check")
@transaction.atomic
def t7_check(job):
    case = _job_case_active(job)
    if case is None:
        return {"skipped": True}
    ready = readiness(case)
    if not ready.gate_ready or ready.percent < 100:
        subject, body = emails.hr_gate_alert(case, ready)
        agent.enqueue_mail(case.org, "hr_gate_alert", f"t7alert:{case.pk}:v{case.schedule_version}",
                           emails.hr_addresses(case), subject, body, case=case)
    agent.log(case.org, "t7_check", f"Проверка готовности T-7: {ready.percent}%, gate "
              f"{'готов' if ready.gate_ready else 'не готов'}", case=case)
    return {"percent": ready.percent, "gate_ready": ready.gate_ready}


@on_job("day_before_start")
@transaction.atomic
def day_before(job):
    case = _job_case_active(job)
    if case is None:
        return {"skipped": True}
    ready = readiness(case)
    missing = emails.missing_location_fields(case)
    result = {"percent": ready.percent, "gate_ready": ready.gate_ready, "missing": missing}
    if not ready.gate_ready or missing:
        subject, body = emails.hr_gate_alert(case, ready, missing)
        agent.enqueue_mail(case.org, "hr_gate_alert", f"t1alert:{case.pk}:v{case.schedule_version}",
                           emails.hr_addresses(case), subject, body, case=case)
    if missing:
        agent.log(case.org, "welcome_blocked",
                  f"Приветствие не сформировано: нет данных локации ({', '.join(missing)})", case=case)
        return result
    result["welcome"] = send_welcome(case)
    return result


def send_welcome(case):
    """Одно приветствие на случай (A10): если уже принято провайдером — не повторяем."""
    if OutboxMessage.objects.filter(case=case, kind="welcome", state=State.ACCEPTED).exists():
        return "already_sent"
    subject, body = emails.welcome(case)
    cc = [e.work_email for e in (case.episode.manager,) if e and e.work_email]
    message, created = agent.enqueue_mail(case.org, "welcome", f"welcome:{case.pk}:v{case.schedule_version}",
                                          [case.personal_email], subject, body, case=case, cc=cc,
                                          language=case.language)
    return message.state if created else "exists"


@on_job("request_overdue_check")
@transaction.atomic
def overdue_check(job):
    case = _job_case_active(job)
    if case is None:
        return {"skipped": True}
    req = case.requests.filter(pk=job.payload.get("request")).first()
    if req is None or not req.is_open:
        return {"skipped": "closed"}
    subject, body = emails.overdue(req)
    agent.enqueue_mail(case.org, "overdue", f"overdue:{req.pk}:{clock.today(case.org)}",
                       emails.request_recipients(req) or emails.hr_addresses(case), subject, body, case=case,
                       cc=emails.hr_addresses(case))
    agent.log(case.org, "critical_overdue", f"Просрочена критичная заявка «{req.title}»", case=case,
              request=str(req.pk))
    start = timezone.localtime(case.start_at).date()
    nxt = shift_working_days(case.org, clock.today(case.org), 1)
    if nxt <= start:  # следующая проверка — на следующий рабочий день, но не позже выхода
        agent.schedule(case.org, "request_overdue_check", f"overdue:{req.pk}:v{case.schedule_version}:{nxt}",
                       _at(case.org, nxt, 18), case=case, payload=job.payload, version=case.schedule_version)
    return {"overdue": req.title}


@on_job("start_day_check")
@transaction.atomic
def start_day_check(job):
    case = _job_case_active(job)
    if case is None:
        return {"skipped": True}
    subject, body = emails.hr_start_reminder(case)
    agent.enqueue_mail(case.org, "hr_start_reminder", f"startrem:{case.pk}:v{case.schedule_version}",
                       emails.hr_addresses(case), subject, body, case=case)
    return {"reminded": True}
