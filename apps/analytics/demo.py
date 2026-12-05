"""Демо-история NOVA Demo для аналитики (SPEC §18): 100 исторических эпизодов за 12 месяцев и текущие выходы.

Детерминированно (фиксированный генератор по номеру записи), идемпотентно (ключ — табельный номер HIST-/CUR-),
без вызовов ИИ и без писем. Все люди вымышленные, адреса @example.com. Нормативы — демонстрационные.
Распределение задано правилами ниже, а не «подогнано» под красивые итоги: что получилось, то и показывает отчёт.
"""
from __future__ import annotations

import datetime as dt
import random

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Employee, EmploymentEpisode
from apps.agent import clock
from apps.directory.models import Department, JobProfile, Location, WorkSchedule

ES = EmploymentEpisode.Status

LAST = ["Абдрахманов", "Байжанов", "Волков", "Галиев", "Демченко", "Ергалиев", "Жумабаев", "Зайцев", "Искаков",
        "Калиев", "Лебедев", "Муканов", "Нуртазин", "Орлов", "Пак", "Рахимов", "Сагинтаев", "Тихонов", "Утегенов",
        "Фёдоров", "Хасенов", "Шайкенов", "Ярошенко", "Алиев", "Бекетов"]
FIRST_M = ["Аскар", "Данияр", "Ильяс", "Максим", "Нурлан", "Олжас", "Руслан", "Сергей", "Тимур", "Ерболат"]
FIRST_F = ["Айым", "Валерия", "Гаухар", "Жанна", "Камила", "Лаура", "Мария", "Назерке", "Салтанат", "Юлия"]

# должность: (подразделение, локация, формат, график, база TTP, разброс) — демонстрационные нормативы
ROLES = {
    "sales-manager": ("sales", "office-almaty", "office", "office-5-2", 48, 12, 25),
    "production-operator": ("production", "plant-north", "office", "shift-2-2", 35, 8, 22),
    "it-specialist": ("it", "office-almaty", "hybrid", "hybrid", 52, 12, 15),
    "accountant": ("finance", "office-almaty", "office", "office-5-2", 50, 10, 14),
    "recruiter": ("recruiting", "office-almaty", "hybrid", "hybrid", 42, 9, 12),
    "department-head": ("operations", "office-almaty", "office", "office-5-2", 62, 12, 12),
}
MENTORS = {"finance": ("Ахмедова", "Зарина"), "recruiting": ("Соколова", "Анна"), "production": ("Бектуров", "Ринат"),
           "operations": ("Громов", "Павел")}
TASKS = [  # (код, тип, этап, срок-день, исполнитель)
    ("H1", "learning", "day1", 1, "employee"), ("H2", "meeting", "days2_5", 3, "manager"),
    ("H3", "work", "weeks2_4", 12, "employee"), ("H4", "work", "month2", 35, "employee"),
    ("H5", "meeting", "month2", 45, "mentor"), ("H6", "work", "month3", 75, "employee"),
]


def _workday(day):
    while day.weekday() >= 5:
        day += dt.timedelta(days=1)
    return day


def _aware(day, hour=12):
    return timezone.make_aware(dt.datetime.combine(day, dt.time(hour)))


class Ctx:
    def __init__(self, org, hr_user):
        self.org, self.hr = org, hr_user
        self.today = clock.today(org)
        self.jobs = {j.code: j for j in JobProfile.objects.filter(org=org)}
        self.depts = {d.code: d for d in Department.objects.filter(org=org)}
        self.locs = {x.code: x for x in Location.objects.filter(org=org)}
        self.scheds = {x.code: x for x in WorkSchedule.objects.filter(org=org)}
        self.mentors = {"sales": Employee.objects.filter(org=org, work_email="mentor.sales@example.com").first(),
                        "it": Employee.objects.filter(org=org, last_name="Ким").first()}
        for dept, (last, first) in MENTORS.items():
            self.mentors[dept], _ = Employee.objects.get_or_create(
                org=org, external_id=f"MENT-{dept}", defaults={
                    "last_name": last, "first_name": first, "position_title": "Наставник (DEMO)", "is_demo": True,
                    "work_email": f"mentor.{dept}@example.com"})
        from apps.plans.models import PlanTemplateVersion
        self.tpl = {}
        for code in ROLES:
            self.tpl[code] = (PlanTemplateVersion.objects.filter(template__org=org, template__job_profile__code=code,
                                                                 status="approved").order_by("-number").first())


def _person(ctx, key, rng):
    female = rng.random() < 0.5
    last = rng.choice(LAST)
    if female and last[-2:] in ("ов", "ев", "ин"):
        last += "а"
    first = rng.choice(FIRST_F if female else FIRST_M)
    return Employee.objects.create(org=ctx.org, external_id=key, last_name=last, first_name=first, is_demo=True,
                                   work_email=f"{key.lower()}@example.com")


def _case(ctx, episode, code, start, rng, it_late=False):
    from apps.preboarding.models import PreboardingCase, ServiceRequest

    dept, loc, fmt, sched, *_ = ROLES[code]
    case = PreboardingCase.objects.create(
        org=ctx.org, episode=episode, status=PreboardingCase.Status.STARTED if episode.actual_start_date
        else PreboardingCase.Status.ACTIVE, personal_email=f"{episode.employee.external_id.lower()}.home@example.com",
        start_at=_aware(start, 9), offer_accepted=True, offer_accepted_on=start - dt.timedelta(days=21),
        date_confirmed=True, job_profile=ctx.jobs[code], department=ctx.depts.get(dept), location=ctx.locs[loc],
        work_format=fmt, schedule=ctx.scheds.get(sched), plan_source="template", plan_status="ready",
        created_by=ctx.hr)
    for kind, title, critical, lead in (("it", "Учётная запись и доступы (DEMO)", True, 3),
                                        ("workplace", "Рабочее место (DEMO)", True, 2),
                                        ("pass", "Пропуск (DEMO)", False, 1)):
        due = start - dt.timedelta(days=lead)
        done_on = (start + dt.timedelta(days=rng.randint(1, 4))) if (it_late and kind == "it") \
            else due - dt.timedelta(days=rng.randint(0, 2))
        finished = episode.actual_start_date is not None and done_on <= ctx.today
        ServiceRequest.objects.create(case=case, kind=kind, title=title, critical=critical, due_date=due,
                                      original_due_date=due, status="done" if finished else "in_progress",
                                      confirmed_at=_aware(done_on) if finished else None,
                                      confirmed_by=ctx.hr if finished else None)
    return case


def _plan(ctx, episode, code, start, rng, *, end=None, ttfv=None, slow=False, today=None, current=False):
    from apps.plans.models import IndividualPlan, PlanTask, PlanVersion

    today = today or ctx.today
    plan = IndividualPlan.objects.create(org=ctx.org, episode=episode, job_profile=ctx.jobs[code],
                                         status="active", activated_at=_aware(start, 9))
    version = PlanVersion.objects.create(plan=plan, number=1, status="approved", origin="template",
                                         template_version=ctx.tpl.get(code), summary="DEMO")
    plan.approved_version = plan.current_version = plan.baseline_version = version
    plan.save(update_fields=["approved_version", "current_version", "baseline_version"])
    for tid, ttype, stage, day, who in TASKS:
        base = start + dt.timedelta(days=day)
        due = base
        moved = rng.random() < 0.15
        if moved:
            due = base + dt.timedelta(days=rng.choice((7, 10, 14)))
        if tid == "H3" and ttfv is not None:
            completed = start + dt.timedelta(days=ttfv)
        else:
            late = rng.random() < (0.35 if slow else 0.15)
            completed = (due if moved else base) + dt.timedelta(days=rng.randint(1, 9) if late else -rng.randint(0, 2))
        status, confirmed = "done", None
        # Часть задач не выполнена: у текущих — открытые просрочки; у руководителя/наставника — невыполненные
        # обязательства (встречи); у медленных — больше. Значения демонстрационные.
        undone = rng.random() < ((0.3 if slow else 0.12) if current else (0.08 if slow else 0.0))
        if who in ("manager", "mentor") and rng.random() < 0.12:
            undone = True
        if end is not None and base > end:
            status, completed = "cancelled", None
        elif undone and not current:
            # Как в приложении (этап 09): при завершении/уходе открытые задачи отменяются, история хранится.
            status, completed = "cancelled", None
        elif completed > today or undone:
            status, completed = ("planned" if due >= today or rng.random() < 0.5 else "in_progress"), None
        if status == "done" and ttype == "work":
            confirmed = _aware(min(completed + dt.timedelta(days=1), today))
        kind = {"learning": "Обучение", "meeting": "Встреча", "work": "Рабочая задача"}[ttype]
        PlanTask.objects.create(plan=plan, task_id=tid, title=f"{kind} {tid} (DEMO)",
                                task_type=ttype, stage=stage, baseline_due_date=base, due_date=due, status=status,
                                completed_at=completed, confirmed_at=confirmed,
                                data={"assignee": who, "reviewer": "mentor" if ttype == "work" else "none"})
    if end is not None:
        plan.status = "closed"
    elif episode.status == ES.COMPLETED:
        plan.status = "completed"
    plan.save(update_fields=["status"])
    return plan


def _milestones(ctx, episode, start, prod_day, indep_day, rng):
    from .models import Milestone

    for kind, day in (("independence", indep_day), ("productivity", prod_day)):
        if day is None:
            continue
        achieved = start + dt.timedelta(days=day)
        Milestone.objects.create(org=ctx.org, episode=episode, kind=kind, achieved_on=achieved,
                                 confirmed_on=achieved + dt.timedelta(days=rng.randint(0, 3)), is_demo=True,
                                 confirmed_by=ctx.hr, evidence="DEMO: подтверждено руководителем по критериям профиля")


def _final_survey(ctx, episode, start, rng, answered):
    from apps.surveys import content, services as surveys
    from apps.surveys.models import Invitation, Response

    version = surveys.current_version(ctx.org, "final")
    opened = start + dt.timedelta(days=89)
    inv = Invitation.objects.create(org=ctx.org, episode=episode, kind="final", day=0, version=version,
                                    available_from=opened, expires_on=opened + dt.timedelta(days=21),
                                    status="submitted" if answered else "expired")
    if answered:
        answers = {}
        for q in content.FINAL:
            if q["type"] == "scale":
                pool = [3, 4, 4, 4, 5, 5, "na"] if q["key"] != "access_timely" else [2, 3, 4, 4, 5]
                answers[q["key"]] = rng.choice(pool)
            elif q["type"] == "yesno":
                answers[q["key"]] = rng.choice(["yes", "yes", "yes", "no"])
            else:
                answers[q["key"]] = None
        Response.objects.create(invitation=inv, answers=answers, submitted_at=_aware(opened + dt.timedelta(days=2)))


def _exit(ctx, episode, end, term_type, rng):
    from apps.surveys import content, services as surveys
    from apps.surveys.models import Invitation, Response, Termination

    reason = {"voluntary": rng.choice(["own_wish", "own_wish", "agreement"]), "involuntary": "probation",
              "unknown": "other"}[term_type]
    Termination.objects.create(episode=episode, date=end, reason=reason,
                               voluntary=term_type if term_type != "" else "unknown", decided_by=ctx.hr,
                               note="DEMO")
    if term_type == "voluntary" and rng.random() < 0.6:
        inv = Invitation.objects.create(org=ctx.org, episode=episode, kind="exit", day=0,
                                        version=surveys.current_version(ctx.org, "exit"), available_from=end,
                                        expires_on=end + dt.timedelta(days=14), status="submitted")
        keys = [o["key"] for o in content.EXIT_REASONS]
        picked = sorted(set(rng.sample(keys[:6], 2)))
        Response.objects.create(invitation=inv, answers={"reasons": picked, "primary_reason": picked[0],
                                                         "difficulty_stage": rng.choice(["first_week", "first_month"])},
                                submitted_at=_aware(end + dt.timedelta(days=3)))


def _role_sequence():
    seq = []
    for code, spec in ROLES.items():
        seq += [code] * spec[6]
    return seq  # 100 записей: продажи 25, производство 22, IT 15, бухгалтерия 14, подбор 12, руководители 12


@transaction.atomic
def seed_history(org, hr_user):
    if Employee.objects.filter(org=org, external_id="HIST-001").exists():
        return {"historical": 0, "current": 0}
    ctx = Ctx(org, hr_user)
    from apps.surveys.models import Completion

    roles = _role_sequence()
    created = {"historical": 0, "current": 0}
    terminated_seen = 0
    for i, code in enumerate(roles):
        rng = random.Random(f"nova-hist-{i}")
        dept, _loc, _f, _s, base, spread, _w = ROLES[code]
        start = _workday(ctx.today - dt.timedelta(days=100 + (i * 263) // len(roles)))  # 12 месяцев, равномерно
        emp = _person(ctx, f"HIST-{i + 1:03d}", rng)
        manager = ctx.depts[dept].head
        terminated = i % 25 in (3, 11, 19)  # 12 из 100
        end = term_type = None
        prod = indep = None
        if terminated:
            terminated_seen += 1
            end = start + dt.timedelta(days=rng.randint(12, 85))
            if terminated_seen % 4 != 0:
                term_type = "voluntary"
            else:
                term_type = "involuntary" if terminated_seen != 12 else "unknown"
            if rng.random() < 0.4:  # достиг продуктивности, но потом ушёл (проверка независимости показателей)
                candidate = int(rng.gauss(base, spread))
                if 15 <= candidate < (end - start).days:
                    prod = candidate
        elif rng.random() < 0.9:
            prod = max(18, int(rng.gauss(base, spread)))
        if prod:
            indep = max(10, prod - rng.randint(5, 15))
        status = ES.TERMINATED if terminated else ES.COMPLETED
        episode = EmploymentEpisode.objects.create(
            org=org, employee=emp, status=status, manager=manager, mentor=ctx.mentors.get(dept),
            offer_accepted_at=start - dt.timedelta(days=21), planned_start_date=start, actual_start_date=start,
            termination_date=end, termination_type=term_type or "")
        _case(ctx, episode, code, start, rng, it_late=(code == "it-specialist" and rng.random() < 0.35))
        _plan(ctx, episode, code, start, rng, end=end, ttfv=rng.randint(6, 20), slow=prod is None or prod > 70)
        _milestones(ctx, episode, start, prod, indep, rng)
        if terminated:
            _exit(ctx, episode, end, term_type, rng)
        else:
            Completion.objects.create(episode=episode, date=start + dt.timedelta(days=min(prod or 90, 90)),
                                      early=bool(prod and prod < 90), decided_by=hr_user, comment="DEMO")
            _final_survey(ctx, episode, start, rng, answered=rng.random() < 0.7)
        created["historical"] += 1
    created["current"] = _seed_current(ctx)
    from . import risk
    created["risks"] = risk.detect(org)  # объяснимые сигналы по фактам демо-данных (A31 и др.)
    return created


def _learning(ctx, episode, day, rng):
    """Назначение по должности и демо-прохождение обязательных модулей (просмотр + тест; практика — нет)."""
    from apps.learning import services as learning
    from apps.learning.models import Assignment, Attempt, StepView

    learning.assign_for_role(episode, ctx.hr)
    if day < 6:
        return
    for a in Assignment.objects.filter(episode=episode, module__mandatory=True).select_related("version"):
        steps = (a.version.content.get("ru") or {}).get("steps", [])
        if any(st.get("type") == "practice" for st in steps) or rng.random() < 0.25:
            continue  # модуль с практикой или ещё не начат — остаётся незавершённым
        for st in steps:
            if st.get("type") in ("text", "video"):
                StepView.objects.get_or_create(assignment=a, step_key=st["key"])
            elif st.get("type") == "quiz":
                first_ok = rng.random() < 0.75
                Attempt.objects.create(assignment=a, step_key=st["key"], correct=4 if first_ok else 2, total=5,
                                       score=80 if first_ok else 40, passed=first_ok)
                if not first_ok:
                    Attempt.objects.create(assignment=a, step_key=st["key"], correct=5, total=5, score=100,
                                           passed=True)


CURRENT = [  # должность, день адаптации сегодня, особенность
    ("sales-manager", 70, "independent"), ("sales-manager", 40, ""), ("sales-manager", 12, ""),
    ("production-operator", 55, "independent"), ("production-operator", 20, ""), ("production-operator", 5, ""),
    ("it-specialist", 25, "access_blocked"), ("it-specialist", 9, ""), ("accountant", 33, ""),
    ("accountant", 80, "productive"), ("recruiter", 15, ""), ("department-head", 45, "slow"),
    ("recruiter", 3, ""),
]


def _seed_current(ctx):
    from apps.learning import services as learning
    from apps.learning.models import Attempt, LearningModule

    n = 0
    for i, (code, day, flag) in enumerate(CURRENT):
        rng = random.Random(f"nova-cur-{i}")
        dept, *_rest = ROLES[code]
        base = ROLES[code][4]
        start = ctx.today - dt.timedelta(days=day - 1)
        emp = _person(ctx, f"CUR-{i + 1:03d}", rng)
        episode = EmploymentEpisode.objects.create(
            org=ctx.org, employee=emp, status=ES.ONBOARDING, manager=ctx.depts[dept].head,
            mentor=ctx.mentors.get(dept), offer_accepted_at=start - dt.timedelta(days=21), planned_start_date=start,
            actual_start_date=start)
        _case(ctx, episode, code, start, rng, it_late=flag == "access_blocked")
        if flag == "access_blocked":  # A31: знания есть, практика просрочена, доступа нет
            from apps.preboarding.models import ServiceRequest
            ServiceRequest.objects.filter(case__episode=episode, kind="it").update(
                status="in_progress", confirmed_at=None, confirmed_by=None, note="DEMO: ждём доступ к тестовой среде")
        _plan(ctx, episode, code, start, rng, ttfv=(8 if day > 10 and flag != "access_blocked" else None),
              slow=flag in ("slow", "access_blocked"), current=True)
        _learning(ctx, episode, day, rng)
        if flag == "access_blocked":
            from apps.plans.models import PlanTask
            PlanTask.objects.filter(plan__episode=episode, task_id="H3").update(status="in_progress", completed_at=None,
                                                                                confirmed_at=None)
            module = LearningModule.objects.filter(org=ctx.org, code="it-tickets").first()
            if module:
                assignment, _c = learning.assign(episode, module)
                Attempt.objects.create(assignment=assignment, step_key="q1", correct=5, total=5, score=100, passed=True)
        if flag in ("independent", "productive"):
            _milestones(ctx, episode, start, base if flag == "productive" and base < day else None,
                        min(day - 3, base - 10), rng)
        n += 1
    return n
