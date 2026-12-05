"""Отсутствия и замещения (SPEC §9, A20, A03).

При регистрации отсутствия система находит затронутых сотрудников и задачи. Заместитель назначается
автоматически ТОЛЬКО по утверждённой матрице и только если сам доступен; иначе — эскалация HR, решение
принимает человек. Полномочия ограничены scope и окном отсутствия. По возвращении замещение отзывается,
а замещаемый получает сводку действий заместителя. Причины здоровья/диагнозы не хранятся.
"""
from __future__ import annotations

import datetime as dt

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import EmploymentEpisode
from apps.agent import clock
from apps.agent import services as agent
from apps.agent.models import ActivityLog

from .models import Absence, Delegation, SubstitutionRule

ACTIVE = (EmploymentEpisode.Status.PREBOARDING, EmploymentEpisode.Status.ONBOARDING)
ROLE_FIELD = {"manager": "manager", "mentor": "mentor"}
FORBIDDEN_NOTE_WORDS = ("диагноз", "болезн", "больнич", "госпитал", "беремен", "diagnos", "illness")


class AbsenceError(ValueError):
    pass


def affected(absence):
    """{role: [episodes]} — сотрудники в адаптации, у которых отсутствующий руководитель/наставник."""
    result = {}
    for role, fld in ROLE_FIELD.items():
        eps = list(EmploymentEpisode.objects.filter(org=absence.org, status__in=ACTIVE, **{fld: absence.person})
                   .select_related("employee"))
        if eps:
            result[role] = eps
    return result


def affected_items(absence):
    """Задачи плана и встречи, попадающие в окно отсутствия (для HR и заместителя)."""
    from apps.plans.models import PlanTask

    from .models import Meeting

    episodes = [e for eps in affected(absence).values() for e in eps]
    tasks = PlanTask.objects.filter(plan__episode__in=episodes, due_date__gte=absence.start_date,
                                    due_date__lte=absence.end_date).exclude(status__in=["done", "cancelled"])
    meetings = Meeting.objects.filter(contact=absence.person, cancelled=False,
                                      starts_at__date__gte=absence.start_date, starts_at__date__lte=absence.end_date)
    return list(tasks.select_related("plan__episode__employee")), list(meetings.select_related("episode__employee"))


def _delegate_available(delegate, start, end):
    return not Absence.objects.filter(person=delegate, start_date__lte=end, end_date__gte=start,
                                      returned_at__isnull=True).exists()


def _hr_emails(org):
    from apps.directory.models import ServiceContact

    return list(ServiceContact.objects.filter(org=org, service=ServiceContact.Service.HR, is_active=True)
                .exclude(email="").values_list("email", flat=True))


@transaction.atomic
def register(org, person, start, end, actor, availability=Absence.Availability.UNAVAILABLE,
             category=Absence.Category.LEAVE, note=""):
    if end < start:
        raise AbsenceError("Дата окончания раньше даты начала.")
    if any(w in (note or "").lower() for w in FORBIDDEN_NOTE_WORDS):
        raise AbsenceError("Не указывайте медицинские сведения и причины здоровья — достаточно категории.")
    if person.org_id != org.pk:
        raise AbsenceError("Сотрудник другой организации.")
    absence = Absence.objects.create(org=org, person=person, start_date=start, end_date=end, availability=availability,
                                     category=category, note=(note or "")[:200], registered_by=actor)
    agent.log(org, "absence_registered", f"Отсутствие: {person.full_name}, {start:%d.%m.%Y}–{end:%d.%m.%Y} "
              f"({absence.get_category_display()})", actor=actor)
    _substitute(absence, actor)
    run_at = timezone.make_aware(dt.datetime.combine(end + dt.timedelta(days=1), dt.time(9)))
    agent.schedule(org, "absence_return", f"absence-return:{absence.pk}", run_at, payload={"absence": str(absence.pk)})
    return absence


def _substitute(absence, actor):
    missing = []
    for role, episodes in affected(absence).items():
        if absence.availability == Absence.Availability.LIMITED:
            continue  # ограниченно доступен — замещение не требуется автоматически
        rule = SubstitutionRule.objects.filter(org=absence.org, principal=absence.person, role=role,
                                               is_active=True).first()
        if rule and _delegate_available(rule.delegate, absence.start_date, absence.end_date):
            d = Delegation.objects.create(org=absence.org, absence=absence, principal=absence.person,
                                          delegate=rule.delegate, role=role, scope=list(rule.scope),
                                          starts=absence.start_date, ends=absence.end_date,
                                          source=Delegation.Source.MATRIX, created_by=actor)
            agent.log(absence.org, "delegation_created", f"Замещение по матрице: {rule.delegate.full_name} за "
                      f"{absence.person.full_name} ({role}), {d.starts:%d.%m}–{d.ends:%d.%m}, сотрудников: "
                      f"{len(episodes)}", actor=actor)
            to = [rule.delegate.work_email] if rule.delegate.work_email else []
            if to:
                agent.enqueue_mail(absence.org, "delegation", f"delegation:{d.pk}", to,
                                   f"Замещение: {absence.person.full_name}, {d.starts:%d.%m.%Y}–{d.ends:%d.%m.%Y}",
                                   _delegation_text(d, episodes), cc=_hr_emails(absence.org))
        else:
            missing.append((role, episodes, "заместитель отсутствует в те же даты" if rule else "нет правила в "
                                                                                                "утверждённой матрице"))
    if missing:
        absence.escalated = True
        absence.save(update_fields=["escalated"])
        lines = [f"{role}: сотрудников {len(eps)} — {why}" for role, eps, why in missing]
        agent.log(absence.org, "absence_escalated", "Нет утверждённого заместителя — решение за HR: " +
                  "; ".join(lines), actor=actor)
        to = _hr_emails(absence.org)
        if to:
            agent.enqueue_mail(absence.org, "absence_escalation", f"absence-esc:{absence.pk}", to,
                               f"Нужен заместитель: {absence.person.full_name}",
                               "Отсутствие зарегистрировано, но автоматическое замещение невозможно:\n" +
                               "\n".join(lines) + "\n\nНазначьте заместителя вручную или решите с вышестоящим "
                               "руководителем.")


def _delegation_text(d, episodes):
    from .models import SCOPES

    scopes = ", ".join(str(SCOPES.get(s, s)) for s in d.scope)
    names = ", ".join(e.employee.full_name for e in episodes)
    return (f"Вы замещаете {d.principal.full_name} ({d.get_role_display()}) с {d.starts:%d.%m.%Y} по "
            f"{d.ends:%d.%m.%Y}.\nПолномочия: {scopes}.\nСотрудники: {names}.\n"
            "После возвращения полномочия будут отозваны автоматически.")


@transaction.atomic
def assign_manually(absence, role, delegate, scope, actor):
    """Решение HR, когда матрицы нет. Scope — только из допустимого списка."""
    from .models import SCOPES

    scope = [s for s in scope if s in SCOPES]
    if not scope:
        raise AbsenceError("Выберите полномочия.")
    if delegate.pk == absence.person_id:
        raise AbsenceError("Нельзя замещать самого себя.")
    if not _delegate_available(delegate, absence.start_date, absence.end_date):
        raise AbsenceError("Заместитель сам отсутствует в эти даты.")
    if role not in affected(absence):
        raise AbsenceError("В этой роли у сотрудника нет подопечных в адаптации.")
    d = Delegation.objects.create(org=absence.org, absence=absence, principal=absence.person, delegate=delegate,
                                  role=role, scope=scope, starts=max(absence.start_date, clock.today(absence.org)),
                                  ends=absence.end_date, source=Delegation.Source.HR, created_by=actor)
    agent.log(absence.org, "delegation_created", f"Замещение по решению HR: {delegate.full_name} за "
              f"{absence.person.full_name} ({role})", actor=actor)
    return d


@transaction.atomic
def end(absence, actor=None):
    """Возвращение: отзыв полномочий и сводка действий заместителя замещаемому. Идемпотентно."""
    absence = Absence.objects.select_for_update().get(pk=absence.pk)
    now = timezone.now()
    if absence.returned_at is None:
        absence.returned_at = now
        absence.save(update_fields=["returned_at"])
    for d in absence.delegations.filter(revoked_at__isnull=True):
        d.revoked_at = now
        d.save(update_fields=["revoked_at"])
        _summary(d)
    agent.log(absence.org, "absence_ended", f"{absence.person.full_name} вернулся(лась): замещения отозваны",
              actor=actor)
    return absence


def _summary(d):
    if d.summary_sent:
        return
    actions = []
    if d.delegate.user_id:
        actions = list(ActivityLog.objects.filter(org=d.org, actor_id=d.delegate.user_id, real_time__gte=d.created_at)
                       .order_by("real_time").values_list("message", flat=True)[:50])
    body = (f"За время отсутствия ({d.starts:%d.%m.%Y}–{d.ends:%d.%m.%Y}) вас замещал(а) {d.delegate.full_name}.\n"
            + ("Действия заместителя:\n- " + "\n- ".join(actions) if actions else "Действий в системе не было.")
            + "\n\nПолномочия заместителя отозваны.")
    to = [d.principal.work_email] if d.principal.work_email else []
    if to:
        agent.enqueue_mail(d.org, "delegation_summary", f"delegation-summary:{d.pk}", to,
                           f"Сводка за время отсутствия: {d.get_role_display()}", body)
    d.summary_sent = True
    d.save(update_fields=["summary_sent"])
