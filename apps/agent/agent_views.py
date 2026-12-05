"""Журнал действий агента: настройки, предложения на согласование, запуски, аудит."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.accounts import policies
from apps.accounts.models import Organization, RoleAssignment
from apps.accounts.views import role_required
from apps.directory.views import hr_org

from . import clock, runtime, schedule
from . import services as agent
from .models import ActionProposal, AgentRun, AuditEntry, OrgSettings

Role = RoleAssignment.Role

TOOL_LABELS = {
    "create_intervention": gettext_lazy("записать действие по сигналу риска"),
    "verify_intervention": gettext_lazy("проверить эффект действия"),
    "schedule_review": gettext_lazy("назначить повторную проверку"),
    "send_allowed_mail": gettext_lazy("отправить стандартное письмо-напоминание"),
    "request_feedback": gettext_lazy("запросить короткую обратную связь"),
    "assign_approved_optional_learning": gettext_lazy("назначить утверждённый необязательный модуль"),
    "escalate": gettext_lazy("передать вопрос HR"),
    "move_task_due": gettext_lazy("перенести срок задачи (исходный срок сохраняется)"),
    "create_service_request": gettext_lazy("создать заявку на ресурс или доступ"),
}
TRIGGER_LABELS = {
    "daily_scan": gettext_lazy("ежедневный разбор"), "risk_detected": gettext_lazy("новый сигнал риска"),
    "scheduled_review": gettext_lazy("повторная проверка"),
    "verification_still_open": gettext_lazy("проблема не решена после действия"),
}


def _label(items):
    for p in items:
        p.label = TOOL_LABELS.get(p.tool, p.tool)
    return items


def _scope(request):
    """HR — вся организация; руководитель — предложения по своей команде."""
    access = request.access
    if access.orgs_with_role(Role.HR):
        org = Organization.objects.get(pk=access.orgs_with_role(Role.HR)[0])
        return org, True, ActionProposal.objects.filter(org=org)
    me = access.employee
    if me is None or not access.orgs_with_role(Role.MANAGER):
        raise PermissionDenied
    episodes = policies.visible_episodes(access).filter(manager=me)
    return me.org, False, ActionProposal.objects.filter(episode__in=episodes)


@login_required
@never_cache
def journal(request):
    org, is_hr, proposals = _scope(request)
    cfg = OrgSettings.for_org(org)
    from apps.integrations import textai
    runs = list(AgentRun.objects.filter(org=org)[:40]) if is_hr else None
    for r in runs or []:
        r.label = TRIGGER_LABELS.get(r.trigger, r.trigger)
    return render(request, "agent/journal.html", {
        "is_hr": is_hr, "cfg": cfg, "awaiting": _label(list(proposals.filter(status=ActionProposal.Status.AWAITING)
                                                            .select_related("episode__employee", "run")[:50])),
        "recent": _label(list(proposals.exclude(status=ActionProposal.Status.AWAITING)
                              .select_related("episode__employee")[:40])),
        "runs": runs, "schedules": schedule.config(org) if is_hr else None, "modes": OrgSettings.AgentMode.choices,
        "ai": textai.status(org), "today": clock.today(org)})


@login_required
@require_POST
def decide(request, pk):
    org, _is_hr, proposals = _scope(request)
    prop = get_object_or_404(proposals, pk=pk)
    try:
        runtime.decide(prop, request.user, request.POST.get("decision") == "approve", request.POST.get("note", ""))
    except PermissionError as exc:
        raise PermissionDenied from exc
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        prop.refresh_from_db()
        messages.info(request, _("Решение записано: %(s)s.") % {"s": prop.get_status_display()})
    return redirect("agent:journal")


@role_required(Role.HR)
@require_POST
def update_agent(request):
    org = hr_org(request)
    cfg = OrgSettings.for_org(org)
    before = {"mode": cfg.agent_mode, "limit": cfg.agent_daily_limit, "ai": cfg.agent_use_ai,
              "schedules": cfg.schedules}
    mode = request.POST.get("agent_mode")
    if mode in OrgSettings.AgentMode.values:
        cfg.agent_mode = mode
    try:
        cfg.agent_daily_limit = max(0, min(200, int(request.POST.get("agent_daily_limit", cfg.agent_daily_limit))))
    except ValueError:
        messages.error(request, _("Лимит — целое число."))
    cfg.agent_use_ai = request.POST.get("agent_use_ai") == "1"
    schedules = {}
    for name in schedule.DEFAULTS:
        hour = request.POST.get(f"hour_{name}", "")
        valid = hour.isdigit() and 0 <= int(hour) <= 23
        schedules[name] = {"enabled": request.POST.get(f"on_{name}") == "1",
                           "hour": int(hour) if valid else schedule.DEFAULTS[name]["hour"]}
    cfg.schedules = schedules
    cfg.updated_by = request.user
    cfg.save()
    after = {"mode": cfg.agent_mode, "limit": cfg.agent_daily_limit, "ai": cfg.agent_use_ai, "schedules": schedules}
    runtime.audit(org, "agent_settings", "Настройки агента изменены", actor=request.user, actor_kind="human",
                  obj=cfg, before=before, after=after)
    messages.success(request, _("Настройки агента сохранены."))
    return redirect("agent:journal")


@role_required(Role.HR)
@require_POST
def scan_now(request):
    """Поставить разбор ситуаций в очередь: выполнит отдельный процесс worker, не веб-сервер."""
    org = hr_org(request)
    now = clock.now(org)
    job, created = agent.schedule(org, "periodic", f"periodic:agent_scan:manual:{now:%Y%m%d%H%M}", now,
                                  payload={"name": "agent_scan", "date": now.date().isoformat()})
    messages.info(request, _("Разбор поставлен в очередь — его выполнит фоновый процесс в течение минуты.")
                  if created else _("Разбор уже в очереди."))
    return redirect("agent:journal")


@role_required(Role.HR)
@never_cache
def audit_log(request):
    org = hr_org(request)
    items = AuditEntry.objects.filter(org=org).select_related("actor")
    kind = request.GET.get("kind")
    if kind in ("human", "agent", "system"):
        items = items.filter(actor_kind=kind)
    return render(request, "agent/audit.html", {"items": items[:200], "kind": kind})
