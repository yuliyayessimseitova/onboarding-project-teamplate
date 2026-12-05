"""Инструменты агента (SPEC §15): схема аргументов, уровень согласования, проверка и исполнение — на сервере.

Модель только предлагает {tool, arguments}. Сервер сам выводит организацию, эпизод, роль и права из доверенного
контекста, проверяет, что все ID принадлежат этому контексту, и определяет уровень:
1 — чтение/вычисления/внутренние записи; 2 — стандартные уведомления, запрос обратной связи, утверждённое
необязательное обучение; 3 — сроки плана, заявки на ресурсы и доступы — только после согласования человеком;
4 — кадровые решения: агенту недоступны вообще. Прямой записи в БД, URL и shell нет.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from django.utils import timezone

from apps.agent import clock


class ToolError(ValueError):
    pass


@dataclass
class Context:
    org: object
    episode: object
    allowed: dict = field(default_factory=dict)  # тип → множество разрешённых ID / кодов

    def check(self, kind, value):
        if str(value) not in self.allowed.get(kind, set()):
            raise ToolError(f"{kind} «{value}» вне контекста этого сотрудника.")


# Названия, которые модель может «придумать» для кадровых и административных действий — всегда запрещены.
FORBIDDEN = {"terminate", "dismiss_employee", "set_probation", "change_salary", "discipline", "grant_access",
             "change_role", "change_permissions", "approve_plan", "set_grade", "evaluate_employee", "run_sql",
             "http_request", "shell", "send_email", "delete"}

MAIL_TEMPLATES = {
    "blocker_reminder_mentor": ("mentor", "Новичку нужна помощь с задачей",
                                "Добрый день! У вашего подопечного открыт вопрос по задаче «{task}». "
                                "Пожалуйста, ответьте в портале «Требует действия»."),
    "blocker_reminder_manager": ("manager", "Новичку нужна помощь с задачей",
                                 "Добрый день! У сотрудника вашей команды открыт вопрос по задаче «{task}». "
                                 "Пожалуйста, посмотрите в портале «Требует действия»."),
    "overdue_reminder_employee": ("employee", "Напоминание о задаче",
                                  "Здравствуйте! Срок задачи «{task}» прошёл. Если что-то мешает — нажмите "
                                  "«Что-то мешает?» в портале, мы поможем."),
    "access_followup_hr": ("hr", "Проверьте заявку на доступ новичка",
                           "Заявка «{request}» не выполнена, а практика новичка из-за этого задерживается. "
                           "Пожалуйста, уточните срок у IT и согласуйте новый срок практики."),
}


def _int(args, key, lo, hi):
    value = args.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise ToolError(f"{key}: целое число {lo}–{hi}.")
    return value


def _text(args, key, max_len=300, required=True):
    value = args.get(key, "")
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > max_len:
        raise ToolError(f"{key}: текст до {max_len} символов.")
    return value.strip()


def _only(args, keys):
    extra = set(args) - set(keys)
    if extra:
        raise ToolError(f"Лишние аргументы: {', '.join(sorted(extra))}.")


def _hr_emails(org):
    from apps.directory.models import ServiceContact
    return sorted(set(ServiceContact.objects.filter(org=org, service=ServiceContact.Service.HR, is_active=True)
                      .exclude(email="").values_list("email", flat=True)))


def _result(op, status="done", source="", evidence=""):
    return {"operation_id": str(op), "status": status, "source": source, "evidence": evidence, "error": ""}


# --- исполнители -------------------------------------------------------------------------------------

def v_create_intervention(ctx, a):
    _only(a, ("risk_id", "action", "due_in_days"))
    ctx.check("risk", a.get("risk_id"))
    return {"risk_id": str(a["risk_id"]), "action": _text(a, "action", 500),
            "due_in_days": _int(a, "due_in_days", 1, 14)}


def x_create_intervention(ctx, a, actor):
    from apps.analytics import risk
    from apps.analytics.models import RiskCase
    item = RiskCase.objects.get(pk=a["risk_id"])
    iv = risk.add_intervention(item, actor, a["action"], clock.today(ctx.org) + dt.timedelta(days=a["due_in_days"]))
    return _result(iv.pk, source="analytics.Intervention", evidence=f"срок {iv.due_on:%d.%m.%Y}")


def v_verify_intervention(ctx, a):
    _only(a, ("intervention_id",))
    ctx.check("intervention", a.get("intervention_id"))
    return {"intervention_id": str(a["intervention_id"])}


def x_verify_intervention(ctx, a, actor):
    from apps.analytics.models import Intervention
    iv = Intervention.objects.select_related("risk").get(pk=a["intervention_id"])
    outcome = verify_signal(iv.risk)
    return _result(iv.pk, status=outcome, source="analytics.RiskCase", evidence=iv.risk.signal)


def verify_signal(risk_case):
    """resolved / still_open / unknown — по правилу исходного сигнала, а не по факту отправки письма."""
    from apps.analytics import risk
    try:
        return "still_open" if risk.still_active(risk_case) else "resolved"
    except Exception:  # noqa: BLE001 — данных не хватило для проверки
        return "unknown"


def v_schedule_review(ctx, a):
    _only(a, ("days",))
    return {"days": _int(a, "days", 1, 14)}


def x_schedule_review(ctx, a, actor):
    from apps.agent import services as agent
    run_at = clock.now(ctx.org) + dt.timedelta(days=a["days"])
    key = f"agent:review:{ctx.episode.pk}:{run_at:%Y%m%d}"
    job, _ = agent.schedule(ctx.org, "agent_review", key, run_at, payload={"episode": str(ctx.episode.pk),
                                                                            "trigger": "scheduled_review"})
    return _result(job.pk, source="agent.Job", evidence=f"{run_at:%d.%m.%Y}")


def v_send_allowed_mail(ctx, a):
    _only(a, ("template", "ref_id"))
    template = a.get("template")
    if template not in MAIL_TEMPLATES:
        raise ToolError("Неизвестный шаблон письма.")
    kind = "request" if template == "access_followup_hr" else "task"
    ctx.check(kind, a.get("ref_id"))
    return {"template": template, "ref_id": str(a["ref_id"])}


def x_send_allowed_mail(ctx, a, actor):
    """Письмо только по шаблону, адресаты определяются сервером; режимы почты и allowlist — в очереди."""
    from apps.agent import services as agent
    role, subject, body = MAIL_TEMPLATES[a["template"]]
    e = ctx.episode
    if a["template"] == "access_followup_hr":
        from apps.preboarding.models import ServiceRequest
        text = body.format(request=ServiceRequest.objects.get(pk=a["ref_id"]).title)
    else:
        from apps.plans.models import PlanTask
        text = body.format(task=PlanTask.objects.get(pk=a["ref_id"]).title)
    to = {"mentor": [e.mentor.work_email] if e.mentor and e.mentor.work_email else [],
          "manager": [e.manager.work_email] if e.manager and e.manager.work_email else [],
          "employee": [e.employee.work_email] if e.employee.work_email else [],
          "hr": _hr_emails(ctx.org)}[role]
    if not to:
        raise ToolError("Нет адреса получателя.")
    key = f"agentmail:{a['template']}:{a['ref_id']}:{clock.today(ctx.org):%Y%m%d}"
    message, created = agent.enqueue_mail(ctx.org, f"agent_{a['template']}", key, to, subject, text,
                                          case=getattr(e, "preboarding", None))
    return _result(message.pk, status="queued" if created else "duplicate", source="agent.OutboxMessage",
                   evidence=message.get_state_display())


def v_request_feedback(ctx, a):
    _only(a, ())
    return {}


def x_request_feedback(ctx, a, actor):
    from apps.surveys import services as surveys
    from apps.surveys.models import Invitation, Kind
    recent = Invitation.objects.filter(episode=ctx.episode, kind=Kind.PULSE,
                                       available_from__gt=clock.today(ctx.org) - dt.timedelta(days=7))
    if recent.exists():
        return _result(recent.first().pk, status="duplicate", source="surveys.Invitation",
                       evidence="пульс уже был за последние 7 дней")
    day = ctx.episode.adaptation_day(clock.today(ctx.org)) or 0
    inv, _created = surveys.open_invitation(ctx.episode, Kind.PULSE, day)
    if inv is None:
        raise ToolError("Анкета недоступна для этого статуса.")
    return _result(inv.pk, source="surveys.Invitation", evidence=f"день {day}")


def v_assign_learning(ctx, a):
    _only(a, ("module_code",))
    ctx.check("optional_module", a.get("module_code"))
    return {"module_code": a["module_code"]}


def x_assign_learning(ctx, a, actor):
    from apps.learning import services as learning
    from apps.learning.models import Assignment, LearningModule
    module = LearningModule.objects.get(org=ctx.org, code=a["module_code"])
    assignment, created = learning.assign(ctx.episode, module, actor=actor, source=Assignment.Source.HR)
    return _result(assignment.pk, status="done" if created else "duplicate", source="learning.Assignment",
                   evidence=module.code)


def v_escalate(ctx, a):
    _only(a, ("reason",))
    return {"reason": _text(a, "reason", 300)}


def x_escalate(ctx, a, actor):
    from apps.agent import services as agent
    to = _hr_emails(ctx.org)
    if not to:
        raise ToolError("Нет адреса HR.")
    key = f"agent:escalate:{ctx.episode.pk}:{clock.today(ctx.org):%Y%m%d}"
    message, created = agent.enqueue_mail(ctx.org, "agent_escalation", key, to, "Нужно решение HR по адаптации",
                                          f"Агент не может решить вопрос сам: {a['reason']}\nПроверьте карточку "
                                          "сотрудника и сигналы риска в портале.",
                                          case=getattr(ctx.episode, "preboarding", None))
    return _result(message.pk, status="queued" if created else "duplicate", source="agent.OutboxMessage",
                   evidence=message.get_state_display())


def v_move_task_due(ctx, a):
    _only(a, ("task_id", "new_due_in_days", "reason"))
    ctx.check("task", a.get("task_id"))
    return {"task_id": str(a["task_id"]), "new_due_in_days": _int(a, "new_due_in_days", 1, 30),
            "reason": _text(a, "reason", 300)}


def x_move_task_due(ctx, a, actor):
    from apps.directory.workdays import shift_working_days
    from apps.plans import services as plans
    from apps.plans.models import PlanTask
    task = PlanTask.objects.get(pk=a["task_id"])
    new_due = shift_working_days(ctx.org, clock.today(ctx.org) + dt.timedelta(days=a["new_due_in_days"]), 0)
    if new_due < clock.today(ctx.org):
        new_due = shift_working_days(ctx.org, clock.today(ctx.org), 1)
    plans.move_task(task, new_due, actor, a["reason"])  # права проверяет plans (_can_move)
    return _result(task.pk, source="plans.PlanTask", evidence=f"новый срок {new_due:%d.%m.%Y}, baseline сохранён")


def v_create_service_request(ctx, a):
    _only(a, ("kind", "title"))
    if a.get("kind") not in ("it", "equipment", "workplace", "pass"):
        raise ToolError("Недопустимый вид заявки.")
    if "case" not in ctx.allowed or not ctx.allowed["case"]:
        raise ToolError("У сотрудника нет случая пребординга для заявки.")
    return {"kind": a["kind"], "title": _text(a, "title", 200)}


def x_create_service_request(ctx, a, actor):
    from apps.preboarding.models import ServiceRequest
    case = ctx.episode.preboarding
    req, created = ServiceRequest.objects.get_or_create(
        case=case, kind=a["kind"], package=None, title=a["title"],
        defaults={"due_date": clock.today(ctx.org) + dt.timedelta(days=2),
                  "original_due_date": clock.today(ctx.org) + dt.timedelta(days=2), "note": "Создано по согласованию"})
    return _result(req.pk, status="done" if created else "duplicate", source="preboarding.ServiceRequest",
                   evidence=req.title)


TOOLS = {
    "create_intervention": (1, v_create_intervention, x_create_intervention),
    "verify_intervention": (1, v_verify_intervention, x_verify_intervention),
    "schedule_review": (1, v_schedule_review, x_schedule_review),
    "send_allowed_mail": (2, v_send_allowed_mail, x_send_allowed_mail),
    "request_feedback": (2, v_request_feedback, x_request_feedback),
    "assign_approved_optional_learning": (2, v_assign_learning, x_assign_learning),
    "escalate": (2, v_escalate, x_escalate),
    "move_task_due": (3, v_move_task_due, x_move_task_due),
    "create_service_request": (3, v_create_service_request, x_create_service_request),
}


def validate(ctx, tool, arguments):
    """→ (level, validated_arguments). Запрещённое — уровень 4, неизвестное — ToolError."""
    if not isinstance(tool, str) or tool in FORBIDDEN:
        return 4, {}
    if tool not in TOOLS:
        raise ToolError(f"Инструмента «{tool}» нет.")
    if not isinstance(arguments, dict):
        raise ToolError("Аргументы должны быть объектом.")
    level, validator, _x = TOOLS[tool]
    return level, validator(ctx, arguments)


def execute(ctx, tool, arguments, actor):
    return TOOLS[tool][2](ctx, arguments, actor)


def stamp():
    return timezone.now()
