"""Обработчики событий и заданий планов (регистрируются в apps.agent.handlers)."""
from django.db import transaction

from apps.agent import services as agent
from apps.agent.handlers import on_event, on_job

from . import emails, generation
from .models import IndividualPlan, PlanDecision, VersionStatus


@on_event("plan_generation_requested")
def on_generation_requested(event):
    attempt = int(event.idempotency_key.rsplit(":", 1)[-1])
    return generation.run(event.payload["plan"], attempt, event.payload["document"])


@on_job("plan_approval_reminder")
@transaction.atomic
def approval_reminder(job):
    """Нет решения в срок: напоминание руководителю, затем эскалация HR. Никогда не утверждаем сами."""
    plan = IndividualPlan.objects.select_for_update().filter(pk=job.payload.get("plan")).first()
    if plan is None or plan.status != IndividualPlan.Status.REVIEW:
        return {"skipped": "no_review"}
    version = plan.current_version
    if version is None or version.number != job.payload.get("version") or version.status != VersionStatus.REVIEW:
        return {"skipped": "stale_version"}
    escalate = plan.reminders_sent >= 1
    emails.send_reminder(plan, version, escalate=escalate)
    plan.reminders_sent += 1
    plan.save(update_fields=["reminders_sent", "updated_at"])
    PlanDecision.objects.create(plan=plan, version=version,
                                kind=PlanDecision.Kind.ESCALATED if escalate else PlanDecision.Kind.REMINDER)
    agent.log(plan.org, "plan_escalated" if escalate else "plan_reminder",
              "Эскалация HR: план не согласован" if escalate else "Напоминание руководителю о согласовании плана",
              plan=str(plan.pk))
    if not escalate:
        from apps.agent import clock
        from apps.directory.workdays import shift_working_days
        import datetime as dt
        from django.utils import timezone

        nxt = shift_working_days(plan.org, clock.today(plan.org), 2)
        agent.schedule(plan.org, "plan_approval_reminder", f"plan-escalate:{plan.pk}:v{version.number}",
                       timezone.make_aware(dt.datetime.combine(nxt, dt.time(10))),
                       payload={"plan": str(plan.pk), "version": version.number})
    return {"escalated": escalate}
