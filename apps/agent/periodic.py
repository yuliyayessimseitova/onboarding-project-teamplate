"""Обработчики периодических заданий и заданий агента (регистрируются в apps.agent.handlers)."""
from __future__ import annotations

from apps.accounts.models import EmploymentEpisode

from . import clock, runtime, tools
from . import services as agent
from .handlers import PermanentError, on_job
from .models import ActionProposal, OrgSettings

ES = EmploymentEpisode.Status


@on_job("agent_review")
def agent_review(job):
    episode = EmploymentEpisode.objects.filter(pk=job.payload.get("episode")).select_related("org").first()
    if episode is None:
        return {"skipped": "missing"}
    run = runtime.run_agent(episode, job.payload.get("trigger", "scheduled"), ref=job.payload.get("ref", ""))
    return {"run": str(run.pk), "status": run.status, "engine": run.engine}


@on_job("agent_verify")
def agent_verify(job):
    prop = ActionProposal.objects.filter(pk=job.payload.get("proposal")).select_related("run", "episode").first()
    if prop is None:
        return {"skipped": "missing"}
    return {"verification": runtime.verify(prop)}


@on_job("periodic")
def periodic(job):
    name = job.payload.get("name")
    fn = PERIODIC.get(name)
    if fn is None:
        raise PermanentError(f"Неизвестное расписание «{name}».")
    return fn(job.org) or {}


def _review_job(org, episode, trigger, ref=""):
    today = clock.today(org)
    return agent.schedule(org, "agent_review", f"agent:{trigger}:{episode.pk}:{today.isoformat()}",
                          clock.now(org), payload={"episode": str(episode.pk), "trigger": trigger, "ref": str(ref)})


def p_knowledge_review(org):
    from apps.knowledge.review import run_monthly
    review, created, reminded = run_monthly(org, today=clock.today(org))
    return {"review": str(review.pk) if review else None, "created": created, "reminded": reminded}


def p_risk_scan(org):
    from apps.analytics import risk
    from apps.analytics.models import RiskCase
    created = risk.detect(org)
    queued = 0
    if OrgSettings.for_org(org).agent_mode != OrgSettings.AgentMode.OFF:
        for r in RiskCase.objects.filter(org=org, status=RiskCase.Status.OPEN, interventions__isnull=True,
                                         episode__status=ES.ONBOARDING).select_related("episode"):
            _job, new = _review_job(org, r.episode, "risk_detected", r.pk)
            queued += int(new)
    return {"new_risks": created, "agent_jobs": queued}


def p_agent_scan(org):
    """Ситуации, где агенту есть что предложить: открытые сигналы, блокеры, наступившие проверки."""
    from apps.analytics.models import Intervention, RiskCase
    from apps.plans.models import PlanTask
    cfg = OrgSettings.for_org(org)
    if cfg.agent_mode == OrgSettings.AgentMode.OFF:
        return {"skipped": "агент выключен"}
    today = clock.today(org)
    queued = 0
    for e in EmploymentEpisode.objects.filter(org=org, status=ES.ONBOARDING):
        has_work = (RiskCase.objects.filter(episode=e, status__in=RiskCase.OPEN_STATUSES).exists()
                    or PlanTask.objects.filter(plan__episode=e).exclude(blocker_text="").exists()
                    or Intervention.objects.filter(risk__episode=e, done_on__isnull=True, due_on__lte=today).exists())
        if has_work and queued < cfg.agent_daily_limit:
            _job, new = _review_job(org, e, "daily_scan")
            queued += int(new)
    return {"agent_jobs": queued}


def p_intervention_check(org):
    """intervention_due: сверить исходный сигнал — resolved / still_open / unknown (запись в аудит)."""
    from apps.analytics.models import Intervention
    today = clock.today(org)
    out = {"resolved": 0, "still_open": 0, "unknown": 0}
    for iv in Intervention.objects.filter(risk__org=org, due_on__lte=today, risk__status__in=["open", "action",
                                                                                              "verify"]):
        outcome = tools.verify_signal(iv.risk)
        out[outcome] += 1
        runtime.audit(org, "intervention_check", f"Проверка действия «{iv.action[:120]}»: {outcome}",
                      actor_kind="system", obj=iv, after={"outcome": outcome})
    return out


def p_milestone_check(org):
    """Контрольные дни 30/60/90: запрос подтверждения руководителю; отсутствие вехи фиксируется как пропуск."""
    from apps.analytics.models import Milestone
    today = clock.today(org)
    sent = 0
    for e in EmploymentEpisode.objects.filter(org=org, status=ES.ONBOARDING, actual_start_date__isnull=False):
        day = (today - e.actual_start_date).days
        if day not in (30, 60, 90):
            continue
        has = set(Milestone.objects.filter(episode=e).values_list("kind", flat=True))
        agent.log(org, "milestone_due", f"Контрольный день {day}: вехи — {', '.join(sorted(has)) or 'не отмечены'}",
                  episode=str(e.pk))
        if e.manager and e.manager.work_email and "productivity" not in has:
            agent.enqueue_mail(org, "milestone_request", f"milestone:{e.pk}:{day}", [e.manager.work_email],
                               "Контрольная точка адаптации",
                               f"Сегодня {day}-й день адаптации сотрудника вашей команды. Если критерии достигнуты — "
                               "подтвердите вехи в портале с фактами. Если нет — ничего делать не нужно: пропуск "
                               "зафиксирован, это не оценка.", case=getattr(e, "preboarding", None))
            sent += 1
    return {"requests": sent}


def _brief_mail(org, kind, subject, lines):
    to = tools._hr_emails(org)
    if not to:
        return {"skipped": "нет адреса HR"}
    today = clock.today(org)
    message, created = agent.enqueue_mail(org, kind, f"{kind}:{today.isoformat()}", to, subject,
                                          "\n".join(lines) + "\n\nПодробно — в портале: Аналитика → Сводки.")
    return {"mail": str(message.pk), "created": created, "state": message.state}


def p_brief_daily(org):
    from apps.analytics import briefs
    b = briefs.daily(org, clock.today(org), EmploymentEpisode.objects.filter(org=org))
    return _brief_mail(org, "brief_daily", "Ежедневная сводка адаптации", [
        f"Выходы в ближайшие 7 дней: {len(b['upcoming'])}", f"Критичные заявки не выполнены: {len(b['critical'])}",
        f"Открытые сигналы риска: {len(b['risks'])}", f"Планы ждут согласования: {len(b['review'])}"])


def p_brief_weekly(org):
    from apps.analytics import briefs
    b = briefs.weekly(org, clock.today(org), EmploymentEpisode.objects.filter(org=org))
    return _brief_mail(org, "brief_weekly", "Еженедельная сводка адаптации", [
        f"Задач выполнено за 7 дней: {b['done']}", f"Просрочено сейчас: {b['overdue']}",
        f"Новых сигналов риска: {b['new_risks']}", f"Действий с ближайшим сроком: {len(b['due_actions'])}"])


def p_report_monthly(org):
    """report_due: метрики считает код (срез сохраняется); интерпретация ИИ — только если включена HR."""
    from apps.analytics import report
    snap = report.monthly_snapshot(org)
    return {"snapshot": str(snap.pk), "interpretation": bool(snap.values.get("interpretation"))}


PERIODIC = {
    "knowledge_review": p_knowledge_review, "risk_scan": p_risk_scan, "agent_scan": p_agent_scan,
    "intervention_check": p_intervention_check, "milestone_check": p_milestone_check,
    "brief_daily": p_brief_daily, "brief_weekly": p_brief_weekly, "report_monthly": p_report_monthly,
}

