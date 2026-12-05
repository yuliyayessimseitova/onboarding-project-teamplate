"""Risk Intelligence: объяснимые сигналы процесса (SPEC §14), не скоринг «риска увольнения».

Каждый сигнал — правило по фактам из БД: источник, дата, критичность, факты, гипотеза (сначала ресурсы и
организация, не новичок), ответственный, допустимое действие, срок проверки. Не используются здоровье,
частная переписка, ответы анкет, эмоции по голосу. Закрыть сигнал можно только когда правило больше не
срабатывает и записан наблюдаемый эффект — отправка письма эффектом не считается.
"""
from __future__ import annotations

import datetime as dt

from django.db import transaction
from django.utils.translation import gettext as _

from apps.accounts.models import EmploymentEpisode
from apps.agent import clock
from apps.agent import services as agent
from apps.directory.workdays import shift_working_days

from .models import Intervention, RiskCase

ES = EmploymentEpisode.Status


class RiskError(ValueError):
    pass


def _overdue_tasks(episode, as_of, **flt):
    from apps.plans.models import PlanTask

    return list(PlanTask.objects.filter(plan__episode=episode, due_date__lt=as_of, **flt).exclude(
        status__in=["done", "cancelled"]).order_by("due_date"))


def sig_access_blocks_practice(episode, as_of):
    """A31: знания подтверждены тестом, рабочая задача просрочена, критичная заявка на доступ не выполнена."""
    from apps.learning.models import Attempt
    from apps.preboarding.models import ServiceRequest

    passed = Attempt.objects.filter(assignment__episode=episode, passed=True).order_by("-score").first()
    work = _overdue_tasks(episode, as_of, task_type="work")
    access = ServiceRequest.objects.filter(case__episode=episode, kind="it", critical=True).exclude(
        status__in=["done", "cancelled"]).first()
    if not (passed and work and access):
        return None
    return {
        "severity": RiskCase.Severity.HIGH, "owner_role": "hr",
        "source": _("попытки тестов, задачи плана, заявки пребординга"),
        "facts": [
            _("Тест «%(m)s» сдан: %(s)s%%") % {"m": passed.assignment.version.title(), "s": passed.score},
            _("Рабочая задача «%(t)s» просрочена на %(d)s дн.") % {"t": work[0].title,
                                                                   "d": (as_of - work[0].due_date).days},
            _("Заявка «%(r)s»: %(st)s (срок был %(due)s)") % {"r": access.title, "st": access.get_status_display(),
                                                              "due": access.due_date.strftime("%d.%m.%Y")},
        ],
        "hypothesis": _("Практика задерживается из-за отсутствия доступа, а не из-за знаний: тест сдан."),
        "action": _("Проверить заявку на доступ с IT, получить дату выдачи; после выдачи согласовать с "
                    "руководителем новый срок практики с указанием причины переноса."),
    }


def sig_overdue_mandatory(episode, as_of):
    tasks = [t for t in _overdue_tasks(episode, as_of, mandatory=True) if (as_of - t.due_date).days >= 3]
    if not tasks:
        return None
    return {
        "severity": RiskCase.Severity.MEDIUM, "owner_role": "manager", "source": _("задачи плана"),
        "facts": [_("Обязательная задача «%(t)s» просрочена на %(d)s дн.") % {
            "t": t.title, "d": (as_of - t.due_date).days}
                  for t in tasks[:3]],
        "hypothesis": _("Задача может быть недоступна или непонятна (ресурсы, доступ, наставник), а не "
                        "проигнорирована."),
        "action": _("Уточнить с новичком и наставником, что мешает; обеспечить ресурс или перенести срок с причиной "
                    "(исходный срок сохраняется)."),
    }


def sig_open_blocker(episode, as_of):
    from apps.plans.models import PlanTask

    tasks = [t for t in PlanTask.objects.filter(plan__episode=episode).exclude(blocker_text="")
             if t.blocker_at and (as_of - t.blocker_at.date()).days >= 2]
    if not tasks:
        return None
    return {
        "severity": RiskCase.Severity.MEDIUM, "owner_role": "mentor", "source": _("сообщения «что-то мешает»"),
        "facts": [_("Блокер по задаче «%(t)s» открыт %(d)s дн.") % {
            "t": t.title, "d": (as_of - t.blocker_at.date()).days}
                  for t in tasks[:3]],
        "hypothesis": _("Новичок ждёт решения команды; без ответа задача не сдвинется."),
        "action": _("Наставнику или руководителю ответить на блокер и записать решение."),
    }


def sig_no_active_plan(episode, as_of):
    plan = getattr(episode, "plan", None)
    if plan is not None and plan.status == "active":
        return None
    day = (as_of - episode.actual_start_date).days if episode.actual_start_date else 0
    if day < 1:
        return None
    return {
        "severity": RiskCase.Severity.MEDIUM, "owner_role": "hr", "source": _("планы адаптации"),
        "facts": [_("Сотрудник вышел %(d)s дн. назад, активного утверждённого плана нет (%(s)s)") % {
            "d": day, "s": plan.get_status_display() if plan else _("плана нет")}],
        "hypothesis": _("Без утверждённого плана задачи и сроки не определены — это процессный пробел."),
        "action": _("Согласовать план с руководителем; до этого — только памятка первого дня."),
    }


SIGNALS = {
    "access_blocks_practice": sig_access_blocks_practice,
    "overdue_mandatory": sig_overdue_mandatory,
    "open_blocker": sig_open_blocker,
    "no_active_plan": sig_no_active_plan,
}
SIGNAL_LABELS = {
    "access_blocks_practice": _("знания есть, практика просрочена, нет доступа"),
    "overdue_mandatory": _("просрочена обязательная задача"),
    "open_blocker": _("блокер без ответа"),
    "no_active_plan": _("нет утверждённого плана после выхода"),
}


@transaction.atomic
def detect(org, as_of=None, episodes=None):
    """Идемпотентно: один открытый сигнал на (эпизод, правило). Возвращает число новых."""
    as_of = as_of or clock.today(org)
    qs = episodes if episodes is not None else EmploymentEpisode.objects.filter(org=org, status=ES.ONBOARDING)
    created = 0
    for episode in qs.filter(status=ES.ONBOARDING, actual_start_date__isnull=False):
        for code, rule in SIGNALS.items():
            hit = rule(episode, as_of)
            if hit is None or RiskCase.objects.filter(episode=episode, signal=code,
                                                      status__in=RiskCase.OPEN_STATUSES).exists():
                continue
            RiskCase.objects.create(org=org, episode=episode, signal=code, detected_on=as_of,
                                    check_on=shift_working_days(org, as_of, 2), **hit)
            created += 1
    if created:
        agent.log(org, "risk_detected", f"Новых сигналов риска: {created}")
    return created


def still_active(risk, as_of=None):
    return SIGNALS[risk.signal](risk.episode, as_of or clock.today(risk.org)) is not None


@transaction.atomic
def add_intervention(risk, actor, action, due_on, owner=None):
    if risk.status not in RiskCase.OPEN_STATUSES:
        raise RiskError(_("Сигнал уже закрыт."))
    if not (action or "").strip():
        raise RiskError(_("Опишите действие."))
    item = Intervention.objects.create(risk=risk, action=action[:500], owner=owner or actor, due_on=due_on,
                                       created_by=actor)
    risk.status = RiskCase.Status.ACTION
    risk.save(update_fields=["status"])
    agent.log(risk.org, "risk_action", f"Действие по сигналу «{risk.signal}»: {action[:150]}", actor=actor)
    return item


@transaction.atomic
def complete_intervention(item, actor, result):
    if not (result or "").strip():
        raise RiskError(_("Опишите, что сделано."))
    item.done_on, item.result = clock.today(item.risk.org), result[:500]
    item.save(update_fields=["done_on", "result"])
    risk = item.risk
    if not risk.interventions.filter(done_on__isnull=True).exists():
        risk.status = RiskCase.Status.VERIFY
        risk.save(update_fields=["status"])
    return item


@transaction.atomic
def close(risk, actor, effect_note):
    """Закрытие только с подтверждённым эффектом: правило больше не срабатывает + наблюдаемый результат."""
    if risk.status != RiskCase.Status.VERIFY:
        raise RiskError(_("Сначала выполните действие: закрыть можно только после проверки эффекта."))
    if not (effect_note or "").strip():
        raise RiskError(_("Опишите наблюдаемый эффект (что изменилось в фактах)."))
    if still_active(risk):
        raise RiskError(_("Сигнал всё ещё срабатывает по данным — эффект не подтверждён."))
    risk.status, risk.effect_note = RiskCase.Status.CLOSED, effect_note[:1000]
    risk.closed_on, risk.closed_by = clock.today(risk.org), actor
    risk.save(update_fields=["status", "effect_note", "closed_on", "closed_by"])
    agent.log(risk.org, "risk_closed", f"Сигнал «{risk.signal}» закрыт: {effect_note[:150]}", actor=actor)
    return risk


@transaction.atomic
def dismiss(risk, actor, reason):
    if risk.status not in RiskCase.OPEN_STATUSES:
        raise RiskError(_("Сигнал уже закрыт."))
    if not (reason or "").strip():
        raise RiskError(_("Укажите, почему сигнал не подтвердился."))
    risk.status, risk.effect_note = RiskCase.Status.DISMISSED, reason[:1000]
    risk.closed_on, risk.closed_by = clock.today(risk.org), actor
    risk.save(update_fields=["status", "effect_note", "closed_on", "closed_by"])
    return risk


def visible_risks(access, org):
    from apps.accounts.policies import visible_episodes
    from apps.accounts.models import RoleAssignment

    qs = RiskCase.objects.filter(org=org).select_related("episode__employee")
    if org.pk in access.orgs_with_role(RoleAssignment.Role.HR):
        return qs
    me = access.employee
    return qs.filter(episode__in=visible_episodes(access).filter(manager=me)) if me else qs.none()


def lead_time(as_of, days):
    return as_of + dt.timedelta(days=days)
