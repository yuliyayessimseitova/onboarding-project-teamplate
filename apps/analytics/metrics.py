"""Расчёт метрик по исходным записям (паспорт — passport.py). Только код/ORM, без ИИ и без захардкоженных чисел.

Порядок: build_facts() собирает по каждому эпизоду факты (даты, вехи, измерения), затем функции метрик считают
числитель, знаменатель, пропуски и незрелые наблюдения. Каждый результат хранит участников для детализации.
"""
from __future__ import annotations

import datetime as dt
import statistics
from collections import defaultdict
from dataclasses import dataclass, field

from django.db.models import Q
from django.utils.translation import gettext as _

from apps.accounts.models import EmploymentEpisode

from . import passport

ES = EmploymentEpisode.Status
STARTED = (ES.ONBOARDING, ES.COMPLETED, ES.TERMINATED)
STAGE_START = {"day1": 1, "days2_5": 2, "weeks2_4": 6, "month2": 29, "month3": 61}


@dataclass
class Fact:
    id: str
    employee_id: str
    name: str
    status: str
    start: dt.date | None
    end: dt.date | None = None
    term_type: str = ""
    job_id: str = ""
    job: str = ""
    dept_id: str = ""
    dept: str = ""
    loc_id: str = ""
    loc: str = ""
    work_format: str = ""
    manager_id: str = ""
    mentor_id: str = ""
    plan_version: str = ""
    prod: tuple | None = None       # (достигнута, подтверждена)
    indep: tuple | None = None
    first_value: tuple | None = None
    first_task: dt.date | None = None

    def day(self, date):
        return (date - self.start).days if (self.start and date) else None

    def reached(self, pair, as_of):
        """Веха засчитывается на as_of, если и достигнута, и подтверждена не позже as_of."""
        return pair is not None and pair[0] <= as_of and pair[1] <= as_of

    def employed_on(self, date):
        return self.end is None or self.end > date


@dataclass
class Result:
    key: str
    value: float | None = None
    numerator: int | None = None
    denominator: int | None = None
    n: int | None = None
    missing: int = 0
    immature: int = 0
    unit: str = "%"
    horizon: int | None = None
    members: dict = field(default_factory=dict)  # id эпизода/записи → роль в расчёте
    note: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def na(self):
        return self.value is None

    @property
    def passport(self):
        return passport.P.get(self.key, {})


def pct(num, den):
    return None if not den else round(100 * num / den, 1)


def median(values):
    return float(statistics.median(values)) if values else None


# --- факты -------------------------------------------------------------------------------------

def build_facts(episodes) -> list[Fact]:
    from apps.plans.models import PlanTask

    episodes = (episodes.select_related("employee", "preboarding__job_profile", "preboarding__department",
                                        "preboarding__location", "plan__job_profile",
                                        "plan__approved_version__template_version__template",
                                        "termination")
                .prefetch_related("milestones"))
    facts, by_id = [], {}
    for e in episodes:
        case = getattr(e, "preboarding", None)
        plan = getattr(e, "plan", None)
        job = case.job_profile if case else (plan.job_profile if plan else None)
        f = Fact(id=str(e.pk), employee_id=str(e.employee_id), name=e.employee.full_name, status=e.status,
                 start=e.actual_start_date, end=e.termination_date if e.status == ES.TERMINATED else None,
                 term_type=e.termination_type or "", job_id=str(job.pk) if job else "", job=job.title if job else "",
                 dept_id=str(case.department_id or "") if case else "",
                 dept=case.department.name if case and case.department else "",
                 loc_id=str(case.location_id) if case else "", loc=case.location.name if case else "",
                 work_format=case.work_format if case else "", manager_id=str(e.manager_id or ""),
                 mentor_id=str(e.mentor_id or ""),
                 plan_version=_plan_version(plan))
        for m in e.milestones.all():
            pair = (m.achieved_on, m.confirmed_on)
            if m.kind == "productivity":
                f.prod = pair
            elif m.kind == "independence":
                f.indep = pair
        if plan and plan.activated_at and f.start:
            f._activated = plan.activated_at.date()
        facts.append(f)
        by_id[f.id] = f
    tasks = PlanTask.objects.filter(plan__episode_id__in=list(by_id), task_type="work").values(
        "plan__episode_id", "status", "stage", "completed_at", "confirmed_at")
    for t in tasks:
        f = by_id[str(t["plan__episode_id"])]
        if not f.start:
            continue
        available = f.start + dt.timedelta(days=STAGE_START.get(t["stage"], 1) - 1)
        activated = getattr(f, "_activated", None)
        if activated and activated > available:
            available = activated
        f.first_task = min(filter(None, [f.first_task, available]))
        if t["status"] == "done" and t["completed_at"] and t["confirmed_at"]:
            pair = (t["completed_at"], t["confirmed_at"].date())
            if f.first_value is None or pair[0] < f.first_value[0]:
                f.first_value = pair
    return facts


def _plan_version(plan):
    """Версия плана для фильтра: шаблон и его версия (или версия индивидуального плана)."""
    version = plan.approved_version if plan else None
    if version is None:
        return ""
    tv = version.template_version
    return f"{tv.template.code} v{tv.number}" if tv else f"v{version.number}"


FILTERS = ("hire_from", "hire_to", "dept", "job", "loc", "work_format", "manager", "mentor", "plan_version")


def apply_filters(facts, flt):
    out = []
    for f in facts:
        if flt.get("hire_from") and (not f.start or f.start < flt["hire_from"]):
            continue
        if flt.get("hire_to") and (not f.start or f.start > flt["hire_to"]):
            continue
        if any(flt.get(k) and getattr(f, attr) != flt[k] for k, attr in (
                ("dept", "dept_id"), ("job", "job_id"), ("loc", "loc_id"), ("work_format", "work_format"),
                ("manager", "manager_id"), ("mentor", "mentor_id"), ("plan_version", "plan_version"))):
            continue
        out.append(f)
    return out


# --- когорты ------------------------------------------------------------------------------------

def started(facts, as_of):
    return [f for f in facts if f.status in STARTED and f.start and f.start <= as_of]


def cohort(facts, as_of, n):
    s = started(facts, as_of)
    mature = [f for f in s if f.start + dt.timedelta(days=n) <= as_of]
    return mature, len(s) - len(mature)


def achieved(facts, as_of, n=90):
    mature, immature = cohort(facts, as_of, n)
    members = {}
    for f in mature:
        ok = f.reached(f.prod, as_of) and f.day(f.prod[0]) <= n
        members[f.id] = "numerator" if ok else "denominator"
    num = sum(v == "numerator" for v in members.values())
    return Result("achieved", pct(num, len(mature)), num, len(mature), immature=immature, horizon=n, members=members)


def retention(facts, as_of, n=90):
    mature, immature = cohort(facts, as_of, n)
    members = {f.id: ("numerator" if f.employed_on(f.start + dt.timedelta(days=n)) else "denominator")
               for f in mature}
    num = sum(v == "numerator" for v in members.values())
    return Result("retention", pct(num, len(mature)), num, len(mature), immature=immature, horizon=n, members=members)


def both(facts, as_of, n=90):
    mature, immature = cohort(facts, as_of, n)
    members = {}
    for f in mature:
        ok = f.reached(f.prod, as_of) and f.day(f.prod[0]) <= n and f.employed_on(f.start + dt.timedelta(days=n))
        members[f.id] = "numerator" if ok else "denominator"
    num = sum(v == "numerator" for v in members.values())
    return Result("both", pct(num, len(mature)), num, len(mature), immature=immature, horizon=n, members=members)


def turnover(facts, as_of, n=90, voluntary=False):
    mature, immature = cohort(facts, as_of, n)
    members, unknown = {}, 0
    for f in mature:
        left = f.end is not None and f.end <= f.start + dt.timedelta(days=n)
        if voluntary and left and f.term_type in ("", "unknown"):
            unknown += 1
            members[f.id] = "unknown"
            continue
        hit = left and (not voluntary or f.term_type == "voluntary")
        members[f.id] = "numerator" if hit else "denominator"
    num = sum(v == "numerator" for v in members.values())
    return Result("vol_turnover" if voluntary else "turnover", pct(num, len(mature)), num, len(mature),
                  missing=unknown, immature=immature, horizon=n, members=members)


def _time_to(key, facts, as_of, getter):
    s = started(facts, as_of)
    days, members = [], {}
    for f in s:
        pair = getter(f)
        if pair is not None and f.reached(pair, as_of):
            days.append(f.day(pair[0]))
            members[f.id] = f.day(pair[0])
        else:
            members[f.id] = "not_reached"
    not_reached = len(s) - len(days)
    return Result(key, median(days), n=len(days), denominator=len(s), missing=not_reached, unit="days",
                  members=members, extra={"values": sorted(days)})


def ttp(facts, as_of):
    return _time_to("ttp", facts, as_of, lambda f: f.prod)


def tti(facts, as_of):
    return _time_to("tti", facts, as_of, lambda f: f.indep)


def ttfv(facts, as_of):
    return _time_to("ttfv", facts, as_of, lambda f: f.first_value)


def ttft(facts, as_of):
    return _time_to("ttft", facts, as_of, lambda f: (f.first_task, f.first_task) if f.first_task else None)


def cohort_table(facts, as_of):
    rows = []
    for n in passport.HORIZONS:
        a, r, b, t, v = (achieved(facts, as_of, n), retention(facts, as_of, n), both(facts, as_of, n),
                         turnover(facts, as_of, n), turnover(facts, as_of, n, voluntary=True))
        rows.append({"n": n, "mature": a.denominator, "immature": a.immature, "achieved": a, "retention": r,
                     "both": b, "turnover": t, "vol_turnover": v})
    return rows


# --- задачи плана -------------------------------------------------------------------------------

def _tasks(facts):
    from apps.plans.models import PlanTask

    ids = [f.id for f in facts if f.start]
    return list(PlanTask.objects.filter(plan__episode_id__in=ids).exclude(status="cancelled").values(
        "id", "plan__episode_id", "status", "due_date", "baseline_due_date", "completed_at", "data", "title"))


def _done_by(t, date):
    return t["status"] == "done" and t["completed_at"] is not None and t["completed_at"] <= date


def plan_metrics(facts, as_of, tasks=None):
    tasks = _tasks(facts) if tasks is None else tasks
    due = [t for t in tasks if t["due_date"] < as_of]
    done = {str(t["id"]): "numerator" if _done_by(t, as_of) else "denominator" for t in due}
    over = {str(t["id"]): "numerator" if not _done_by(t, as_of) else "denominator" for t in due}
    base = [t for t in tasks if t["baseline_due_date"] < as_of]
    on_time = {str(t["id"]): "numerator" if _done_by(t, t["baseline_due_date"]) else "denominator" for t in base}
    n_done = sum(v == "numerator" for v in done.values())
    n_over = sum(v == "numerator" for v in over.values())
    n_on = sum(v == "numerator" for v in on_time.values())
    missing = sum(1 for t in tasks if t["status"] == "done" and not t["completed_at"])
    mgmt = [t for t in due if (t["data"] or {}).get("assignee") in ("manager", "mentor")]
    commit = {str(t["id"]): "numerator" if _done_by(t, as_of) else "denominator" for t in mgmt}
    n_commit = sum(v == "numerator" for v in commit.values())
    return {
        "plan_done": Result("plan_done", pct(n_done, len(due)), n_done, len(due), missing=missing, members=done),
        "overdue": Result("overdue", pct(n_over, len(due)), n_over, len(due), members=over),
        "on_time": Result("on_time", pct(n_on, len(base)), n_on, len(base), members=on_time),
        "commitment": Result("commitment", pct(n_commit, len(mgmt)), n_commit, len(mgmt), members=commit),
    }


# --- обучение -----------------------------------------------------------------------------------

def learning_metrics(facts):
    from apps.learning import progress
    from apps.learning.models import Assignment, Attempt, PracticeSubmission

    ids = [f.id for f in facts if f.start]
    assignments = list(Assignment.objects.filter(episode_id__in=ids, module__mandatory=True, waived_at__isnull=True)
                       .select_related("module", "version"))
    members = {str(a.pk): "numerator" if progress.compute(a, check_prereq=False).completed else "denominator"
               for a in assignments}
    num = sum(v == "numerator" for v in members.values())
    learning = Result("learning", pct(num, len(assignments)), num, len(assignments), members=members,
                      note=str(passport.P["learning"]["note"]))
    firsts = {}
    for at in Attempt.objects.filter(assignment__episode_id__in=ids).order_by("created_at").values(
            "assignment_id", "step_key", "passed", "id"):
        firsts.setdefault((at["assignment_id"], at["step_key"]), at)
    ft_members = {str(a["id"]): "numerator" if a["passed"] else "denominator" for a in firsts.values()}
    n_ft = sum(v == "numerator" for v in ft_members.values())
    first_try = Result("first_try", pct(n_ft, len(firsts)), n_ft, len(firsts), members=ft_members)

    passed = set(str(x) for x in Attempt.objects.filter(assignment__episode_id__in=ids, passed=True)
                 .values_list("assignment__episode_id", flat=True))
    practice = defaultdict(set)
    for ep, status in PracticeSubmission.objects.filter(assignment__episode_id__in=ids).values_list(
            "assignment__episode_id", "status"):
        practice[str(ep)].add(status)
    gap_members, unknown = {}, 0
    for ep in passed:
        if ep not in practice:
            unknown += 1
            gap_members[ep] = "unknown"
        else:
            gap_members[ep] = "denominator" if "approved" in practice[ep] else "numerator"
    measured = [v for v in gap_members.values() if v != "unknown"]
    n_gap = sum(v == "numerator" for v in measured)
    gap = Result("k2p_gap", pct(n_gap, len(measured)), n_gap, len(measured), missing=unknown, members=gap_members)
    return {"learning": learning, "first_try": first_try, "k2p_gap": gap}


# --- пребординг ---------------------------------------------------------------------------------

def readiness_metrics(org, as_of, episode_ids=None):
    from apps.preboarding.models import PreboardingCase, ServiceRequest

    cases = PreboardingCase.objects.filter(org=org)
    if episode_ids is not None:
        cases = cases.filter(episode_id__in=episode_ids)
    active = cases.filter(status=PreboardingCase.Status.ACTIVE)
    reqs = list(ServiceRequest.objects.filter(case__in=active).exclude(kind=ServiceRequest.Kind.RETURN)
                .exclude(status=ServiceRequest.Status.CANCELLED).values("id", "status", "critical", "case_id"))
    members = {str(r["id"]): "numerator" if r["status"] == "done" else "denominator" for r in reqs}
    num = sum(v == "numerator" for v in members.values())
    critical_open = sum(1 for r in reqs if r["critical"] and r["status"] != "done")
    readiness = Result("readiness", pct(num, len(reqs)), num, len(reqs), members=members,
                       extra={"critical_open": critical_open, "cases": active.count()})
    day_members, unknown = {}, 0
    for case in cases.filter(status=PreboardingCase.Status.STARTED).select_related("episode"):
        start = case.episode.actual_start_date
        if not start or start > as_of:
            continue
        crit = [r for r in case.requests.all() if r.critical and r.kind != ServiceRequest.Kind.RETURN
                and r.status != ServiceRequest.Status.CANCELLED]
        if not crit:
            unknown += 1
            day_members[str(case.episode_id)] = "unknown"
            continue
        ok = all(r.status == "done" and r.confirmed_at and r.confirmed_at.date() <= start for r in crit)
        day_members[str(case.episode_id)] = "numerator" if ok else "denominator"
    known = [v for v in day_members.values() if v != "unknown"]
    n_ok = sum(v == "numerator" for v in known)
    day_one = Result("day_one", pct(n_ok, len(known)), n_ok, len(known), missing=unknown, members=day_members)
    return {"readiness": readiness, "day_one": day_one}


# --- анкеты, риски ------------------------------------------------------------------------------

def survey_metrics(facts, as_of):
    from apps.surveys.models import Invitation, Response

    ids = [f.id for f in facts]
    inv = Invitation.objects.filter(episode_id__in=ids, kind="final", available_from__lte=as_of).exclude(
        status="cancelled")
    total = inv.count()
    answered = Response.objects.filter(invitation__in=inv, submitted_at__date__lte=as_of)
    rate = Result("response_rate", pct(answered.count(), total), answered.count(), total)
    per_q = defaultdict(list)
    excluded = defaultdict(int)
    questions = {}
    for r in answered.select_related("invitation__version"):
        for q in r.invitation.version.questions:
            if q["type"] != "scale":
                continue
            questions[q["key"]] = q["text"]
            v = r.answers.get(q["key"])
            if isinstance(v, int):
                per_q[q["key"]].append(v)
            else:
                excluded[q["key"]] += 1
    rows = [{"key": k, "text": questions[k], "avg": round(sum(v) / len(v), 2) if v else None, "n": len(v),
             "excluded": excluded[k]} for k in questions for v in [per_q[k]]]
    return {"response_rate": rate, "experience_rows": rows, "responses": answered.count()}


def blocker_time(org, as_of, episode_ids):
    from .models import RiskCase

    closed = RiskCase.objects.filter(org=org, episode_id__in=episode_ids, status="closed", closed_on__lte=as_of)
    days = [(r.closed_on - r.detected_on).days for r in closed]
    open_ = RiskCase.objects.filter(org=org, episode_id__in=episode_ids, status__in=RiskCase.OPEN_STATUSES,
                                    detected_on__lte=as_of)
    ages = [(as_of - r.detected_on).days for r in open_]
    return Result("blocker_time", median(days), n=len(days), unit="days",
                  extra={"open": len(ages), "open_median_age": median(ages)})


# --- качество данных ----------------------------------------------------------------------------

def data_quality(facts, as_of):
    issues = []

    def add(level, code, message, ids):
        if ids:
            issues.append({"level": level, "code": code, "message": message, "count": len(ids), "ids": ids})

    add("error", "no_start", _("Адаптация начата/завершена, но нет даты фактического выхода"),
        [f.id for f in facts if f.status in STARTED and not f.start])
    add("error", "end_before_start", _("Дата увольнения раньше даты выхода"),
        [f.id for f in facts if f.start and f.end and f.end < f.start])
    add("warning", "term_type_unknown", _("Увольнение без типа (добровольное/нет) — в добровольной текучести отдельно"),
        [f.id for f in facts if f.status == ES.TERMINATED and f.term_type in ("", "unknown")])
    add("error", "terminated_no_date", _("Статус «уволен» без даты увольнения"),
        [f.id for f in facts if f.status == ES.TERMINATED and not f.end])
    add("error", "milestone_order", _("Веха подтверждена раньше достижения или достигнута до выхода"),
        [f.id for f in facts for p in (f.prod, f.indep) if p and f.start and (p[1] < p[0] or p[0] < f.start)])
    add("warning", "milestone_after_end", _("Веха достигнута после даты увольнения"),
        [f.id for f in facts for p in (f.prod,) if p and f.end and p[0] > f.end])
    add("warning", "completed_no_ttp", _("Адаптация завершена без подтверждённой вехи продуктивности (TTP неизвестен)"),
        [f.id for f in facts if f.status == ES.COMPLETED and f.prod is None])
    add("info", "no_job", _("Нет должности/подразделения — эпизод не попадёт в фильтры по ним"),
        [f.id for f in facts if f.start and not f.job_id])
    by_employee = defaultdict(list)
    for f in facts:
        if f.status in (ES.OFFER, ES.PREBOARDING, ES.ONBOARDING):
            by_employee[f.employee_id].append(f.id)
    add("error", "duplicate_active", _("У сотрудника несколько активных эпизодов одновременно"),
        [i for ids in by_employee.values() if len(ids) > 1 for i in ids])
    from apps.plans.models import PlanTask

    done_no_date = list(PlanTask.objects.filter(plan__episode_id__in=[f.id for f in facts], status="done",
                                                completed_at__isnull=True).values_list("plan__episode_id", flat=True))
    add("warning", "task_done_no_date", _("Задача выполнена без даты выполнения — не участвует в своевременности"),
        sorted({str(x) for x in done_no_date}))
    for n in passport.HORIZONS:
        _mature, immature = cohort(facts, as_of, n)
        if immature:
            issues.append({"level": "info", "code": f"immature_{n}", "count": immature, "ids": [],
                           "message": _("Незрелые наблюдения для горизонта %(n)s дн.: показываются отдельно, не нули")
                           % {"n": n}})
    return issues


def scope_episodes(org, manager=None):
    qs = EmploymentEpisode.objects.filter(org=org)
    if manager is not None:
        qs = qs.filter(Q(manager=manager))
    return qs
