"""Improvement Lab: повторяющиеся проблемы → гипотеза → согласованный эксперимент → сравнение когорт.

Сначала качество данных и размер выборки, затем выводы. Сравнение «до/после» — по сопоставимым когортам
(та же область, зрелые наблюдения); при малой выборке результат помечается как неубедительный.
"""
from __future__ import annotations

from collections import defaultdict

from django.conf import settings
from django.db import transaction
from django.utils.translation import gettext as _

from apps.accounts.models import EmploymentEpisode
from apps.agent import clock
from apps.agent import services as agent

from . import metrics as m
from .models import Improvement

METRICS = {
    "ttp": _("TTP, медиана дней (меньше — лучше)"),
    "achieved": _("Достижение продуктивности к 90 дню, %"),
    "retention": _("Удержание 90 дней, %"),
    "on_time": _("Своевременность задач, %"),
    "ttfv": _("TTFV, медиана дней (меньше — лучше)"),
}
LOWER_IS_BETTER = {"ttp", "ttfv"}


class LabError(ValueError):
    pass


def recurring_problems(facts, as_of, min_n=None):
    """Задачи шаблона, которые чаще всего не выполняются к исходному сроку (по версии плана)."""
    from apps.plans.models import PlanTask

    min_n = min_n or settings.SURVEY_MIN_GROUP
    by_id = {f.id: f for f in facts if f.start}
    groups = defaultdict(lambda: [0, 0])
    for t in PlanTask.objects.filter(plan__episode_id__in=list(by_id), baseline_due_date__lt=as_of).exclude(
            status="cancelled").values("plan__episode_id", "task_id", "title", "status", "completed_at",
                                       "baseline_due_date"):
        f = by_id[str(t["plan__episode_id"])]
        key = (f.plan_version or "—", f.job or "—", t["task_id"], t["title"])
        groups[key][1] += 1
        if not (t["status"] == "done" and t["completed_at"] and t["completed_at"] <= t["baseline_due_date"]):
            groups[key][0] += 1
    rows = [{"plan_version": k[0], "job": k[1], "task_id": k[2], "title": k[3], "late": late, "n": n,
             "rate": round(100 * late / n, 1)} for k, (late, n) in groups.items() if n >= min_n]
    return sorted(rows, key=lambda r: (-r["rate"], -r["n"]))[:10]


def day_one_gaps(facts, org, as_of):
    """Неготовность первого дня по должностям — для гипотез о процессе подготовки."""
    out = []
    jobs = sorted({(f.job_id, f.job) for f in facts if f.job_id})
    for job_id, job in jobs:
        ids = [f.id for f in facts if f.job_id == job_id]
        r = m.readiness_metrics(org, as_of, episode_ids=ids)["day_one"]
        if r.denominator:
            out.append({"job": job, "value": r.value, "num": r.numerator, "den": r.denominator, "unknown": r.missing})
    return sorted(out, key=lambda r: (r["value"] if r["value"] is not None else 101))


def _value(metric, facts, as_of):
    if metric == "ttp":
        r = m.ttp(facts, as_of)
    elif metric == "ttfv":
        r = m.ttfv(facts, as_of)
    elif metric == "achieved":
        r = m.achieved(facts, as_of, 90)
    elif metric == "retention":
        r = m.retention(facts, as_of, 90)
    else:
        r = m.plan_metrics(facts, as_of)["on_time"]
    n = r.n if r.unit == "days" else r.denominator
    return {"value": r.value, "n": n or 0, "immature": r.immature, "missing": r.missing}


def scope_facts(improvement, filters):
    facts = m.build_facts(EmploymentEpisode.objects.filter(org=improvement.org))
    return m.apply_filters(facts, filters)


@transaction.atomic
def approve(improvement, actor):
    if improvement.status != Improvement.Status.DRAFT:
        raise LabError(_("Согласовать можно только черновик."))
    if not (improvement.baseline_from and improvement.baseline_to and improvement.test_from and improvement.test_to):
        raise LabError(_("Задайте периоды когорт «до» и «после» для сравнения."))
    improvement.status, improvement.approved_by = Improvement.Status.APPROVED, actor
    improvement.save(update_fields=["status", "approved_by"])
    agent.log(improvement.org, "improvement_approved", f"Эксперимент согласован: {improvement.title[:120]}",
              actor=actor)
    return improvement


@transaction.atomic
def evaluate(improvement, actor, filters=None):
    """Сравнение зрелых когорт «до» и «после» по выбранной метрике. Вывод пишет человек."""
    if improvement.status not in (Improvement.Status.APPROVED, Improvement.Status.RUNNING,
                                  Improvement.Status.EVALUATED):
        raise LabError(_("Оценивать можно только согласованный эксперимент."))
    as_of = clock.today(improvement.org)
    base_filters = dict(filters or {})
    facts = scope_facts(improvement, base_filters)
    before = m.apply_filters(facts, {"hire_from": improvement.baseline_from, "hire_to": improvement.baseline_to})
    after = m.apply_filters(facts, {"hire_from": improvement.test_from, "hire_to": improvement.test_to})
    b, a = _value(improvement.metric, before, as_of), _value(improvement.metric, after, as_of)
    min_n = settings.SURVEY_MIN_GROUP
    warnings = []
    if min(b["n"], a["n"]) < min_n:
        warnings.append(_("Выборка меньше %(n)s — вывод неубедителен.") % {"n": min_n})
    if a["immature"] or b["immature"]:
        warnings.append(_("Есть незрелые наблюдения: они не входят в расчёт, сравнение может измениться."))
    delta = None
    if a["value"] is not None and b["value"] is not None:
        delta = round(a["value"] - b["value"], 1)
    improvement.result = {"as_of": as_of.isoformat(), "metric": improvement.metric, "before": b, "after": a,
                          "delta": delta, "lower_is_better": improvement.metric in LOWER_IS_BETTER,
                          "warnings": [str(w) for w in warnings]}
    improvement.status = Improvement.Status.EVALUATED
    improvement.save(update_fields=["result", "status"])
    agent.log(improvement.org, "improvement_evaluated", f"Оценён эксперимент: {improvement.title[:120]}",
              actor=actor)
    return improvement
