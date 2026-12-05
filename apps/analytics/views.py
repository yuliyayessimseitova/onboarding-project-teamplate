import csv
import datetime as dt
import io

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts import policies
from apps.accounts.models import Employee, EmploymentEpisode, Organization, RoleAssignment
from apps.agent import clock
from apps.agent import services as agent

from . import briefs as briefs_mod
from . import lab, metrics as m, passport, risk, roi
from .forms import ImprovementForm, MilestoneForm
from .models import Improvement, Intervention, MetricSnapshot, Milestone, RiskCase

Role = RoleAssignment.Role
SCOPES = ("hr", "team")


# --- область данных --------------------------------------------------------------------------------

class Scope:
    def __init__(self, request, kind):
        access = request.access
        if kind == "hr":
            orgs = access.orgs_with_role(Role.HR)
            if not orgs:
                raise PermissionDenied
            self.org = Organization.objects.get(pk=orgs[0])
            self.episodes = EmploymentEpisode.objects.filter(org=self.org)
            self.min_n = None  # HR видит n и предупреждение о малой группе
        elif kind == "team":
            me = access.employee
            if me is None or not access.orgs_with_role(Role.MANAGER):
                raise PermissionDenied
            self.org = me.org
            self.episodes = policies.visible_episodes(access).filter(manager=me)
            self.min_n = settings.SURVEY_MIN_GROUP  # руководителю малые группы не раскрываются
        else:
            raise Http404
        self.kind, self.is_hr = kind, kind == "hr"


def _date(value, default=None):
    try:
        return dt.date.fromisoformat(value) if value else default
    except ValueError:
        return default


def read_filters(request, org):
    today = clock.today(org)
    g = request.GET
    flt = {"as_of": _date(g.get("as_of"), today),
           "hire_from": _date(g.get("hire_from"), today - dt.timedelta(days=365)),
           "hire_to": _date(g.get("hire_to"))}
    for key in ("dept", "job", "loc", "work_format", "manager", "mentor", "plan_version"):
        flt[key] = (g.get(key) or "").strip()[:100]
    if flt["as_of"] > today:
        flt["as_of"] = today
    return flt


def options(facts):
    def uniq(id_attr, label_attr):
        return sorted({(getattr(f, id_attr), getattr(f, label_attr)) for f in facts if getattr(f, id_attr)},
                      key=lambda x: x[1])
    people = {str(e.pk): e.short_name for e in Employee.objects.filter(
        pk__in={f.manager_id for f in facts if f.manager_id} | {f.mentor_id for f in facts if f.mentor_id})}
    return {"dept": uniq("dept_id", "dept"), "job": uniq("job_id", "job"), "loc": uniq("loc_id", "loc"),
            "work_format": sorted({(f.work_format, f.work_format) for f in facts if f.work_format}),
            "manager": sorted({(f.manager_id, people.get(f.manager_id, "?")) for f in facts if f.manager_id},
                              key=lambda x: x[1]),
            "mentor": sorted({(f.mentor_id, people.get(f.mentor_id, "?")) for f in facts if f.mentor_id},
                             key=lambda x: x[1]),
            "plan_version": sorted({(f.plan_version, f.plan_version) for f in facts if f.plan_version})}


def show(r, min_n=None):
    """Результат для экрана: значение, числитель/знаменатель, пропуски; малые группы — по порогу области."""
    # Размер группы — все люди/записи в расчёте (знаменатель), а не только достигшие: иначе при 0 достигших
    # малая группа раскрылась бы поимённо.
    size = r.denominator if r.denominator is not None else r.n
    suppressed = bool(min_n and size is not None and size < min_n)
    return {"key": r.key, "name": r.passport.get("name", r.key), "value": None if suppressed else r.value,
            "unit": r.unit, "num": r.numerator, "den": r.denominator, "n": r.n, "missing": r.missing,
            "immature": r.immature, "horizon": r.horizon, "suppressed": suppressed, "size": size,
            "small": bool(size and size < settings.SURVEY_MIN_GROUP), "note": r.note, "extra": r.extra}


def bars(items, max_value=None):
    """Данные для SVG-столбцов из тех же результатов, что и таблицы (ширина — атрибут, без inline-стилей)."""
    values = [i["value"] for i in items if i.get("value") is not None]
    top = max_value or (max(values) if values else 1) or 1
    for idx, i in enumerate(items):
        width = 0 if i.get("value") is None else 190 * i["value"] / top
        # Строки с точкой: локализация чисел в шаблоне дала бы «97,3» и сломала бы SVG.
        i["w"], i["tx"] = f"{width:.1f}", f"{width + 156:.1f}"
        i["y"] = idx * 24 + 4
        i["ty"] = idx * 24 + 18
    return {"items": items, "height": len(items) * 24 + 6}


def compute(scope, flt):
    facts_all = m.build_facts(scope.episodes)
    facts = m.apply_filters(facts_all, flt)
    as_of = flt["as_of"]
    ids = [f.id for f in facts]
    current = [f for f in facts_all if f.status == EmploymentEpisode.Status.ONBOARDING]
    current = m.apply_filters(current, {k: v for k, v in flt.items() if k not in ("hire_from", "hire_to", "as_of")})
    plan_now = m.plan_metrics(current, as_of)
    plan_period = m.plan_metrics(facts, as_of)
    cohort = m.cohort_table(facts, as_of)
    times = {k: getattr(m, k)(facts, as_of) for k in ("ttft", "ttfv", "tti", "ttp")}
    learning = m.learning_metrics(current)
    readiness = m.readiness_metrics(scope.org, as_of, episode_ids=[e.pk for e in scope.episodes])
    survey = m.survey_metrics(facts, as_of)
    ttp_values = times["ttp"].extra.get("values", [])
    buckets = [("≤30", lambda d: d <= 30), ("31–45", lambda d: 31 <= d <= 45), ("46–60", lambda d: 46 <= d <= 60),
               ("61–90", lambda d: 61 <= d <= 90), (">90", lambda d: d > 90)]
    hist = [{"label": label, "value": sum(1 for d in ttp_values if fn(d))} for label, fn in buckets]
    cohort_rows = []
    for row in cohort:
        cohort_rows.append({"n": row["n"], "mature": row["mature"], "immature": row["immature"],
                            **{k: show(row[k], scope.min_n) for k in ("achieved", "retention", "both", "turnover",
                                                                       "vol_turnover")}})
    row90 = [r for r in cohort_rows if r["n"] == 90][0]
    cohort_chart = bars([{"label": _("Достигли"), "value": row90["achieved"]["value"]},
                         {"label": _("Работают"), "value": row90["retention"]["value"]},
                         {"label": _("Достигли и работают"), "value": row90["both"]["value"]},
                         {"label": _("Ушли"), "value": row90["turnover"]["value"]}], max_value=100)
    by_job = []
    for job_id, job in options(facts)["job"]:
        sub = [f for f in facts if f.job_id == job_id]
        by_job.append({"job": job, **show(m.ttp(sub, as_of), scope.min_n or settings.SURVEY_MIN_GROUP)})
    started = m.started(facts, as_of)
    funnel = [
        {"label": _("Оффер / подготовка"), "value": sum(1 for f in facts_all if f.status in ("offer", "preboarding"))},
        {"label": _("Вышли за период"), "value": len(m.started(facts, as_of))},
        {"label": _("Достигли продуктивности"), "value": sum(1 for f in started if f.reached(f.prod, as_of))},
        {"label": _("Работают на дату среза"), "value": sum(1 for f in started if f.employed_on(as_of))},
    ]
    active = [f for f in current if f.start and f.start <= as_of]
    from collections import Counter
    mentor_load = Counter(f.mentor_id for f in active if f.mentor_id)
    names = {str(e.pk): e.short_name for e in Employee.objects.filter(pk__in=list(mentor_load))}
    return {
        "facts": facts, "as_of": as_of, "ids": ids,
        "cards": {"current": len(active), "pre": funnel[0]["value"],
                  "critical": readiness["readiness"].extra.get("critical_open", 0),
                  "review": scope.episodes.filter(plan__status="review").count(),
                  "risks": RiskCase.objects.filter(episode__in=scope.episodes,
                                                   status__in=RiskCase.OPEN_STATUSES).count()},
        "cohort": cohort_rows, "cohort_chart": cohort_chart,
        "times": {k: show(v, scope.min_n) for k, v in times.items()},
        "ttp_hist": bars(hist), "by_job": by_job, "funnel": bars(funnel),
        "plan_now": {k: show(v, scope.min_n) for k, v in plan_now.items()},
        "plan_period": {k: show(v, scope.min_n) for k, v in plan_period.items()},
        "learning": {k: show(v, scope.min_n) for k, v in learning.items()},
        "readiness": {k: show(v, scope.min_n) for k, v in readiness.items()},
        "response_rate": show(survey["response_rate"], scope.min_n or settings.SURVEY_MIN_GROUP),
        "experience": survey["experience_rows"] if (survey["responses"] >= (scope.min_n or settings.SURVEY_MIN_GROUP))
        else None, "responses": survey["responses"],
        "blocker_time": show(m.blocker_time(scope.org, as_of, [e.pk for e in scope.episodes]), scope.min_n),
        "mentor_load": sorted(((names.get(k, "?"), v) for k, v in mentor_load.items()), key=lambda x: -x[1]),
        "quality": m.data_quality(facts, as_of),
    }


def _role_for(kind):
    return Role.HR if kind == "hr" else Role.MANAGER


@login_required
@never_cache
def dashboard(request, kind):
    scope = Scope(request, kind)
    flt = read_filters(request, scope.org)
    data = compute(scope, flt)
    exit_summary = None
    if scope.is_hr:
        from apps.surveys import services as surveys
        exit_summary = surveys.exit_summary(scope.org)
    return render(request, "analytics/dashboard.html", {
        "scope": scope, "flt": flt, "opts": options(m.build_facts(scope.episodes)), "d": data,
        "version": passport.VERSION, "query": request.GET.urlencode(), "exit": exit_summary,
        "min_group": settings.SURVEY_MIN_GROUP, "horizons": passport.HORIZONS,
        "snapshots": MetricSnapshot.objects.filter(org=scope.org)[:5] if scope.is_hr else None})


# --- детализация и выгрузка ----------------------------------------------------------------------

EPISODE_METRICS = {"achieved", "retention", "both", "turnover", "vol_turnover", "ttp", "tti", "ttfv", "ttft", "k2p_gap"}
TASK_METRICS = {"plan_done", "overdue", "on_time", "commitment"}


def drill_rows(scope, flt, key, horizon, current_only):
    facts_all = m.build_facts(scope.episodes)
    facts = m.apply_filters(facts_all, flt)
    if current_only:
        no_period = {k: v for k, v in flt.items() if k not in ("hire_from", "hire_to")}
        facts = [f for f in m.apply_filters(facts_all, no_period)
                 if f.status == EmploymentEpisode.Status.ONBOARDING]
    as_of = flt["as_of"]
    by_id = {f.id: f for f in facts}
    if key in ("achieved", "retention", "both"):
        r = getattr(m, key)(facts, as_of, horizon)
    elif key in ("turnover", "vol_turnover"):
        r = m.turnover(facts, as_of, horizon, voluntary=key == "vol_turnover")
    elif key in ("ttp", "tti", "ttfv", "ttft"):
        r = getattr(m, key)(facts, as_of)
    elif key in TASK_METRICS:
        r = m.plan_metrics(facts, as_of)[key]
    elif key in ("learning", "first_try", "k2p_gap"):
        r = m.learning_metrics(facts)[key]
    elif key in ("readiness", "day_one"):
        r = m.readiness_metrics(scope.org, as_of, episode_ids=[e.pk for e in scope.episodes])[key]
    else:
        raise Http404
    rows = []
    if key in EPISODE_METRICS or key == "day_one":
        for eid, role in r.members.items():
            f = by_id.get(eid)
            if f is None:
                ep = scope.episodes.filter(pk=eid).select_related("employee").first()
                if ep is None:
                    continue
                f = m.Fact(id=eid, employee_id=str(ep.employee_id), name=ep.employee.full_name, status=ep.status,
                           start=ep.actual_start_date)
            rows.append({"id": eid, "employee_id": f.employee_id, "name": f.name, "role": role, "start": f.start,
                         "status": f.status, "job": f.job, "dept": f.dept, "end": f.end})
    elif key in TASK_METRICS:
        from apps.plans.models import PlanTask
        tasks = PlanTask.objects.filter(pk__in=list(r.members)).select_related("plan__episode__employee")
        for t in tasks:
            rows.append({"id": str(t.pk), "employee_id": str(t.plan.episode.employee_id),
                         "name": t.plan.episode.employee.full_name, "role": r.members[str(t.pk)], "title": t.title,
                         "baseline": t.baseline_due_date, "due": t.due_date, "done": t.completed_at,
                         "status": t.get_status_display()})
    elif key in ("learning", "first_try"):
        from apps.learning.models import Assignment, Attempt
        if key == "learning":
            objs = Assignment.objects.filter(pk__in=list(r.members)).select_related("episode__employee", "version")
            for a in objs:
                rows.append({"id": str(a.pk), "employee_id": str(a.episode.employee_id),
                             "name": a.episode.employee.full_name, "role": r.members[str(a.pk)],
                             "title": a.version.title()})
        else:
            objs = Attempt.objects.filter(pk__in=list(r.members)).select_related(
                "assignment__episode__employee", "assignment__version")
            for a in objs:
                rows.append({"id": str(a.pk), "employee_id": str(a.assignment.episode.employee_id),
                             "name": a.assignment.episode.employee.full_name, "role": r.members[str(a.pk)],
                             "title": f"{a.assignment.version.title()} · {a.step_key} · {a.score}%"})
    elif key == "readiness":
        from apps.preboarding.models import ServiceRequest
        for q in ServiceRequest.objects.filter(pk__in=list(r.members)).select_related("case__episode__employee"):
            rows.append({"id": str(q.pk), "employee_id": str(q.case.episode.employee_id),
                         "name": q.case.episode.employee.full_name, "role": r.members[str(q.pk)], "title": q.title,
                         "due": q.due_date, "status": q.get_status_display()})
    keys = ("title", "job", "dept", "start", "end", "status", "baseline", "due", "done")
    rows = [{**dict.fromkeys(keys), **x} for x in rows]  # одинаковый набор полей для шаблона и выгрузки
    rows.sort(key=lambda x: (str(x["role"]), x["name"]))
    return r, rows


ROLE_LABELS = {"numerator": "в числителе", "denominator": "только в знаменателе", "unknown": "неизвестно (отдельно)",
               "not_reached": "не достиг на дату среза"}


@login_required
@never_cache
def drilldown(request, kind, key):
    scope = Scope(request, kind)
    if key not in passport.P:
        raise Http404
    flt = read_filters(request, scope.org)
    horizon = int(request.GET.get("h") or 90) if (request.GET.get("h") or "90").isdigit() else 90
    if horizon not in passport.HORIZONS:
        horizon = 90
    current_only = request.GET.get("current") == "1"
    r, rows = drill_rows(scope, flt, key, horizon, current_only)
    size = r.denominator if r.denominator is not None else r.n
    if scope.min_n and size is not None and size < scope.min_n:
        rows = []  # руководителю малую группу не детализируем
    fmt = request.GET.get("format")
    if fmt in ("csv", "xlsx"):
        return export(request, scope, flt, key, r, rows, fmt)
    return render(request, "analytics/drilldown.html", {
        "scope": scope, "r": show(r, scope.min_n), "p": passport.P[key], "rows": rows, "flt": flt,
        "horizon": horizon, "roles": ROLE_LABELS, "query": request.GET.urlencode(), "version": passport.VERSION,
        "current_only": current_only})


def export(request, scope, flt, key, r, rows, fmt):
    header = ["metric", "passport_version", "as_of", "horizon", "row_id", "employee", "role_or_days", "start",
              "status", "title", "baseline_due", "due", "done", "job", "department"]
    data = [[key, passport.VERSION, flt["as_of"].isoformat(), r.horizon or "", x["id"], x["name"], x["role"],
             x.get("start") or "", x.get("status") or "", x.get("title") or "", x.get("baseline") or "",
             x.get("due") or "", x.get("done") or "", x.get("job") or "", x.get("dept") or ""] for x in rows]
    agent.log(scope.org, "analytics_export", f"Выгрузка метрики {key} ({fmt}, строк {len(rows)}, область {scope.kind})",
              actor=request.user, filters={k: str(v) for k, v in flt.items() if v})
    name = f"aio_{key}_{flt['as_of']:%Y%m%d}"
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(header)
        writer.writerows([[str(c) for c in row] for row in data])
        response = HttpResponse(buf.getvalue().encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
        return response
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = key[:30]
    ws.append(header)
    for row in data:
        ws.append([c if isinstance(c, (int, float, dt.date)) else str(c) for c in row])
    buf = io.BytesIO()
    wb.save(buf)
    response = HttpResponse(buf.getvalue(),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
    return response


@login_required
@never_cache
def quality(request, kind):
    scope = Scope(request, kind)
    flt = read_filters(request, scope.org)
    facts = m.apply_filters(m.build_facts(scope.episodes), flt)
    names = {f.id: (f.name, f.employee_id) for f in facts}
    issues = m.data_quality(facts, flt["as_of"])
    for i in issues:
        i["people"] = [names[x] for x in i["ids"][:30] if x in names]
    return render(request, "analytics/quality.html", {"scope": scope, "issues": issues, "flt": flt,
                                                      "query": request.GET.urlencode()})


@login_required
@never_cache
def passport_view(request, kind):
    Scope(request, kind)
    return render(request, "analytics/passport.html", {"metrics": passport.P.values(), "version": passport.VERSION,
                                                       "horizons": passport.HORIZONS, "kind": kind})


@login_required
@require_POST
def snapshot(request, kind):
    scope = Scope(request, kind)
    if not scope.is_hr:
        raise PermissionDenied
    flt = read_filters(request, scope.org)
    data = compute(scope, flt)
    values = {"cohort": [{"n": r["n"], "mature": r["mature"], "immature": r["immature"],
                          **{k: {"value": r[k]["value"], "num": r[k]["num"], "den": r[k]["den"]}
                             for k in ("achieved", "retention", "both", "turnover", "vol_turnover")}}
                         for r in data["cohort"]],
              "times": {k: {"value": v["value"], "n": v["n"], "missing": v["missing"]}
                        for k, v in data["times"].items()},
              "plan_period": {k: {"value": v["value"], "num": v["num"], "den": v["den"]}
                              for k, v in data["plan_period"].items()}}
    MetricSnapshot.objects.create(org=scope.org, passport_version=passport.VERSION, as_of=flt["as_of"],
                                  filters={k: str(v) for k, v in flt.items() if v}, values=values,
                                  created_by=request.user)
    messages.success(request, _("Срез сохранён: версия паспорта %(v)s, дата %(d)s.") % {
        "v": passport.VERSION, "d": flt["as_of"].strftime("%d.%m.%Y")})
    return redirect(f"/hr/analytics/?{request.META.get('QUERY_STRING', '')}")


# --- вехи ------------------------------------------------------------------------------------------

def _can_record(access, episode, kind):
    from apps.mentoring.delegation import can_act
    me = access.employee
    is_manager = me is not None and episode.manager_id == me.pk and \
        episode.org_id in access.orgs_with_role(Role.MANAGER)
    if is_manager or can_act(access, episode.manager_id, "manager", "plans"):
        return True
    # Критерии продуктивности утверждает руководитель; самостоятельность может отметить и HR.
    return kind == Milestone.Kind.INDEPENDENCE and episode.org_id in access.orgs_with_role(Role.HR)


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def milestones(request, pk):
    episode = policies.visible_episodes(request.access).filter(pk=pk).first()
    if episode is None:
        raise Http404
    allowed = [k for k in Milestone.Kind.values if _can_record(request.access, episode, k)]
    if not allowed:
        raise PermissionDenied
    form = MilestoneForm(request.POST or None, initial={"achieved_on": clock.today(episode.org)})
    form.fields["kind"].choices = [c for c in Milestone.Kind.choices if c[0] in allowed]
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        today = clock.today(episode.org)
        error = None
        if not episode.actual_start_date or d["achieved_on"] < episode.actual_start_date:
            error = _("Дата достижения раньше выхода сотрудника.")
        elif d["achieved_on"] > today:
            error = _("Дата достижения не может быть в будущем.")
        elif episode.termination_date and d["achieved_on"] > episode.termination_date:
            error = _("Дата достижения позже увольнения.")
        elif Milestone.objects.filter(episode=episode, kind=d["kind"]).exists():
            error = _("Эта веха уже подтверждена; исправление — через HR с указанием причины.")
        if error:
            messages.error(request, error)
        else:
            Milestone.objects.create(org=episode.org, episode=episode, kind=d["kind"], achieved_on=d["achieved_on"],
                                     confirmed_on=today, confirmed_by=request.user, evidence=d["evidence"],
                                     scope=d["scope"])
            agent.log(episode.org, "milestone_confirmed", f"Подтверждена веха «{d['kind']}» "
                      f"({d['achieved_on']:%d.%m.%Y})", actor=request.user, episode=str(episode.pk))
            messages.success(request, _("Веха подтверждена."))
            return redirect("analytics:milestones", pk=episode.pk)
    return render(request, "analytics/milestones.html", {
        "episode": episode, "form": form, "items": Milestone.objects.filter(episode=episode)})


# --- риски -----------------------------------------------------------------------------------------

def _risk_scope(request):
    access = request.access
    if access.orgs_with_role(Role.HR):
        return Scope(request, "hr")
    return Scope(request, "team")


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def risks(request):
    scope = _risk_scope(request)
    if request.method == "POST":
        created = risk.detect(scope.org, episodes=scope.episodes)
        messages.info(request, _("Проверка правил выполнена: новых сигналов — %(n)s.") % {"n": created})
        return redirect("analytics:risks")
    items = risk.visible_risks(request.access, scope.org) if scope.is_hr else \
        RiskCase.objects.filter(episode__in=scope.episodes).select_related("episode__employee")
    return render(request, "analytics/risks.html", {"scope": scope, "open": items.filter(
        status__in=RiskCase.OPEN_STATUSES), "closed": items.exclude(status__in=RiskCase.OPEN_STATUSES)[:30],
        "labels": risk.SIGNAL_LABELS})


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def risk_detail(request, pk):
    scope = _risk_scope(request)
    item = get_object_or_404(RiskCase.objects.select_related("episode__employee"), pk=pk,
                             episode__in=scope.episodes)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "intervene":
                risk.add_intervention(item, request.user, request.POST.get("text", ""),
                                      _date(request.POST.get("due_on"), clock.today(scope.org)))
            elif action == "done":
                iv = get_object_or_404(Intervention, pk=request.POST.get("intervention"), risk=item)
                risk.complete_intervention(iv, request.user, request.POST.get("text", ""))
            elif action == "close":
                risk.close(item, request.user, request.POST.get("text", ""))
            elif action == "dismiss":
                risk.dismiss(item, request.user, request.POST.get("text", ""))
        except risk.RiskError as exc:
            messages.error(request, str(exc))
        return redirect("analytics:risk_detail", pk=item.pk)
    return render(request, "analytics/risk_detail.html", {
        "r": item, "label": risk.SIGNAL_LABELS.get(item.signal, item.signal), "active": risk.still_active(item)
        if item.status in RiskCase.OPEN_STATUSES else None, "today": clock.today(scope.org)})


# --- лаборатория, сводки, ROI ----------------------------------------------------------------------

def _hr(request):
    return Scope(request, "hr")


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def lab_index(request):
    scope = _hr(request)
    form = ImprovementForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.org, item.owner = scope.org, request.user
        item.save()
        messages.success(request, _("Гипотеза сохранена как черновик. Эксперимент — после согласования."))
        return redirect("analytics:lab_detail", pk=item.pk)
    as_of = clock.today(scope.org)
    facts = m.build_facts(scope.episodes)
    return render(request, "analytics/lab.html", {
        "items": Improvement.objects.filter(org=scope.org), "form": form,
        "problems": lab.recurring_problems(facts, as_of), "day_one": lab.day_one_gaps(facts, scope.org, as_of),
        "min_n": settings.SURVEY_MIN_GROUP})


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def lab_detail(request, pk):
    scope = _hr(request)
    item = get_object_or_404(Improvement, pk=pk, org=scope.org)
    if request.method == "POST":
        try:
            action = request.POST.get("action")
            if action == "approve":
                lab.approve(item, request.user)
            elif action == "evaluate":
                lab.evaluate(item, request.user)
            elif action == "conclude":
                item.conclusion = request.POST.get("text", "")[:3000]
                item.save(update_fields=["conclusion"])
            elif action == "reject":
                item.status = Improvement.Status.REJECTED
                item.save(update_fields=["status"])
        except lab.LabError as exc:
            messages.error(request, str(exc))
        return redirect("analytics:lab_detail", pk=item.pk)
    return render(request, "analytics/lab_detail.html", {"i": item, "metric_label": lab.METRICS.get(item.metric)})


@login_required
@never_cache
def briefs(request, kind):
    scope = Scope(request, kind)
    period = request.GET.get("period", "daily")
    if period not in ("daily", "weekly", "monthly"):
        period = "daily"
    as_of = clock.today(scope.org)
    data = getattr(briefs_mod, period)(scope.org, as_of, scope.episodes, hr=scope.is_hr)
    return render(request, "analytics/briefs.html", {"scope": scope, "period": period, "b": data,
                                                     "min_group": settings.SURVEY_MIN_GROUP})


@login_required
@never_cache
def roi_view(request):
    scope = _hr(request)
    values, errors = roi.parse(request.GET)
    result = roi.compute(values, include_hours=request.GET.get("include_hours") == "1") if not errors else None
    from django.db.models import Sum
    from apps.integrations.models import AIRequest
    api_spent = AIRequest.objects.filter(org=scope.org).aggregate(s=Sum("cost_usd"))["s"] or 0
    fields = [(k, label, request.GET.get(k, "")) for k, label in roi.FIELDS]
    return render(request, "analytics/roi.html", {"fields": fields,
                                                  "result": result, "errors": errors, "api_spent": api_spent,
                                                  "include_hours": request.GET.get("include_hours") == "1"})
