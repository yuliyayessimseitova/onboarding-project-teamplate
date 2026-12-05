"""Сервисы пребординга: создание случая, флаги оффера и даты, перенос, отказ, выход, заявки.

Расчёты (сроки, готовность, gate) — детерминированный код. События — через входящую очередь,
обработка — worker'ом (apps.preboarding.workflow).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Employee, EmploymentEpisode
from apps.agent import clock
from apps.agent import services as agent
from apps.directory.models import EmployeeAssignment, JobProfile

from .models import PreboardingCase, ServiceRequest

RStatus = ServiceRequest.Status
CStatus = PreboardingCase.Status


@dataclass
class Readiness:
    done: int
    applicable: int
    critical_missing: list

    @property
    def percent(self) -> int:
        return round(100 * self.done / self.applicable) if self.applicable else 0

    @property
    def gate_ready(self) -> bool:
        return self.applicable > 0 and not self.critical_missing


def readiness(case) -> Readiness:
    """Готовность = подтверждённые применимые заявки / все применимые; отдельно — критические (A09)."""
    reqs = [r for r in case.requests.all() if r.status != RStatus.CANCELLED and r.kind != ServiceRequest.Kind.RETURN]
    done = sum(1 for r in reqs if r.status == RStatus.DONE)
    critical_missing = [r for r in reqs if r.critical and r.status != RStatus.DONE]
    return Readiness(done=done, applicable=len(reqs), critical_missing=critical_missing)


def find_duplicates(org, last_name, first_name, personal_email, start_date):
    """Возможные дубли: тот же личный email или то же ФИО с той же датой выхода (активные случаи)."""
    active = PreboardingCase.objects.filter(org=org).exclude(status=CStatus.CANCELLED)
    by_email = active.filter(personal_email__iexact=personal_email)
    by_name = active.filter(episode__employee__last_name__iexact=last_name,
                            episode__employee__first_name__iexact=first_name, start_at__date=start_date)
    return list((by_email | by_name).distinct())


@transaction.atomic
def create_case(org, data: dict, actor) -> PreboardingCase:
    """data — очищенные данные формы. Создаёт карточку, эпизод, назначение и случай."""
    job = data["job_profile"]
    if job is None:
        job = JobProfile.objects.create(org=org, code=_draft_code(org, data["new_job_title"]),
                                        title=data["new_job_title"], status=JobProfile.Status.DRAFT,
                                        department=data.get("department"))
        agent.log(org, "job_profile_draft", f"Создан черновик должности «{job.title}» — нужен профиль от HR",
                  actor=actor)
    employee = Employee.objects.create(
        org=org, last_name=data["last_name"], first_name=data["first_name"], middle_name=data.get("middle_name", ""),
        position_title=job.title,
    )
    episode = EmploymentEpisode(
        org=org, employee=employee, status=EmploymentEpisode.Status.OFFER, manager=data.get("manager"),
        mentor=data.get("mentor"), offer_accepted_at=data.get("offer_accepted_on"),
        planned_start_date=timezone.localtime(data["start_at"]).date(),
    )
    episode.full_clean()
    episode.save()
    EmployeeAssignment.objects.create(employee=employee, job_profile=job, department=data.get("department"),
                                      location=data["location"], schedule=data.get("schedule"))
    case = PreboardingCase.objects.create(
        org=org, episode=episode, personal_email=data["personal_email"], language=data["language"],
        start_at=data["start_at"], offer_accepted=data["offer_accepted"],
        offer_accepted_on=data.get("offer_accepted_on"),
        date_confirmed=data["date_confirmed"], job_profile=job, department=data.get("department"),
        location=data["location"], work_format=data["work_format"], schedule=data.get("schedule"),
        greeter=data.get("greeter"), backup_mentor=data.get("backup_mentor"), plan_source=data["plan_source"],
        plan_document=data.get("plan_document"), plan_template=data.get("plan_template_obj"),
        plan_status=data["plan_status"], created_by=actor,
    )
    case.packages.set(data.get("packages") or [])
    agent.log(org, "case_created", f"Создан случай пребординга: {employee.full_name}", case=case, actor=actor)
    _maybe_launch(case, actor)
    return case


def _draft_code(org, title):
    import re
    base = re.sub(r"[^a-z0-9]+", "-", title.lower().encode("ascii", "ignore").decode()).strip("-") or "new-job"
    code, n = f"draft-{base}"[:60], 1
    while JobProfile.objects.filter(org=org, code=code).exists():
        n += 1
        code = f"draft-{base}"[:56] + f"-{n}"
    return code


def _maybe_launch(case, actor):
    """Запуск только при «оффер принят» И «дата подтверждена» (A08)."""
    if case.is_launched and case.status == CStatus.WAITING:
        agent.emit(case.org, "offer_accepted_and_date_confirmed", f"launch:{case.episode_id}", case=case,
                   actor=actor, payload={"case": str(case.pk)})


@transaction.atomic
def set_flags(case, offer_accepted: bool, date_confirmed: bool, actor, offer_accepted_on=None):
    case = PreboardingCase.objects.select_for_update().get(pk=case.pk)
    if case.status == CStatus.CANCELLED:
        raise ValueError("Случай отменён.")
    changes = []
    if case.offer_accepted != offer_accepted:
        changes.append(f"оффер принят: {'да' if offer_accepted else 'нет'}")
    if case.date_confirmed != date_confirmed:
        changes.append(f"дата подтверждена: {'да' if date_confirmed else 'нет'}")
    if case.status != CStatus.WAITING and not (offer_accepted and date_confirmed):
        raise ValueError("Подготовка уже запущена: для отмены используйте «Отказ от выхода», для даты — «Перенести».")
    case.offer_accepted, case.date_confirmed = offer_accepted, date_confirmed
    if offer_accepted_on:
        case.offer_accepted_on = offer_accepted_on
    case.save()
    if changes:
        agent.log(case.org, "case_flags", "; ".join(changes), case=case, actor=actor)
    _maybe_launch(case, actor)
    return case


@transaction.atomic
def change_start(case, new_start_at, actor, reason=""):
    case = PreboardingCase.objects.select_for_update().get(pk=case.pk)
    if case.status in (CStatus.CANCELLED, CStatus.STARTED):
        raise ValueError("Дату нельзя изменить: случай закрыт.")
    old = case.start_at
    if old == new_start_at:
        return case
    case.start_at = new_start_at
    case.schedule_version += 1
    case.save(update_fields=["start_at", "schedule_version", "updated_at"])
    episode = case.episode
    episode.planned_start_date = timezone.localtime(new_start_at).date()
    episode.save(update_fields=["planned_start_date", "updated_at"])
    old_local, new_local = timezone.localtime(old), timezone.localtime(new_start_at)
    agent.log(case.org, "start_changed",
              f"Дата выхода изменена: {old_local:%d.%m.%Y %H:%M} → {new_local:%d.%m.%Y %H:%M}",
              case=case, actor=actor, reason=reason, version=case.schedule_version)
    if case.status == CStatus.ACTIVE:
        agent.emit(case.org, "start_date_changed", f"date:{case.pk}:v{case.schedule_version}", case=case, actor=actor,
                   payload={"case": str(case.pk), "old": old.isoformat(), "new": new_start_at.isoformat(),
                            "version": case.schedule_version})
    return case


@transaction.atomic
def withdraw(case, actor, reason):
    case = PreboardingCase.objects.select_for_update().get(pk=case.pk)
    if case.status in (CStatus.CANCELLED, CStatus.STARTED):
        raise ValueError("Случай уже закрыт.")
    was_active = case.status == CStatus.ACTIVE
    case.status, case.cancel_reason = CStatus.CANCELLED, reason[:300]
    case.save(update_fields=["status", "cancel_reason", "updated_at"])
    episode = case.episode
    episode.status = EmploymentEpisode.Status.WITHDRAWN
    episode.save(update_fields=["status", "updated_at"])
    agent.log(case.org, "offer_withdrawn", f"Отказ от выхода: {reason}", case=case, actor=actor)
    # Сразу останавливаем будущие операции (не ждём worker'а).
    agent.cancel_jobs(case, "Отказ от выхода")
    agent.cancel_mail(case, "Отказ от выхода")
    agent.emit(case.org, "offer_withdrawn", f"withdraw:{case.pk}", case=case, actor=actor,
               payload={"case": str(case.pk), "was_active": was_active})
    return case


@transaction.atomic
def confirm_actual_start(case, start_date: dt.date, actor):
    case = PreboardingCase.objects.select_for_update().get(pk=case.pk)
    if case.status != CStatus.ACTIVE:
        raise ValueError("Подтвердить выход можно только для случая в подготовке.")
    if start_date > clock.today(case.org):
        raise ValueError("Фактический выход не может быть в будущем.")
    case.status = CStatus.STARTED
    case.save(update_fields=["status", "updated_at"])
    episode = case.episode
    episode.status = EmploymentEpisode.Status.ONBOARDING
    episode.actual_start_date = start_date
    episode.save(update_fields=["status", "actual_start_date", "updated_at"])
    agent.cancel_jobs(case, "Сотрудник вышел — подготовка завершена")
    agent.log(case.org, "actual_start_confirmed", f"Фактический выход подтверждён: {start_date:%d.%m.%Y}", case=case,
              actor=actor)
    agent.emit(case.org, "actual_start_confirmed", f"started:{case.episode_id}", case=case, actor=actor,
               payload={"case": str(case.pk), "date": start_date.isoformat()})
    return case


@transaction.atomic
def set_request_status(req, status, actor, note=""):
    """HR фиксирует статус заявки (система доступы не выдаёт — это подтверждение службы)."""
    if status not in RStatus.values:
        raise ValueError("Неизвестный статус.")
    old = req.status
    req.status = status
    if note:
        req.note = note[:500]
    if status == RStatus.DONE:
        req.confirmed_by, req.confirmed_at = actor, timezone.now()
    req.save()
    agent.log(req.case.org, "request_status", f"«{req.title}»: {old} → {status}", case=req.case, actor=actor,
              request=str(req.pk), note=note)
    return req
