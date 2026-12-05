"""Письма по планам. Логический To — руководитель, Cc — HR (SPEC §8, §17; A13).

Фактический адресат определяется режимом почты (off/preview/test) и allowlist в apps.integrations.mail:
в тесте все To/Cc уходят только на подтверждённый тестовый адрес. Ссылка ведёт на страницу плана в
приложении и открывается только после входа; в ссылке нет персональных данных (только UUID плана).
"""
from __future__ import annotations

from django.conf import settings
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext as _

from apps.accounts.models import Employee, RoleAssignment
from apps.agent import services as agent
from apps.directory.models import ServiceContact


def plan_link(plan):
    return settings.APP_BASE_URL.rstrip("/") + reverse("plans:detail", args=[plan.pk])


def hr_addresses(plan) -> list[str]:
    emails = []
    case = getattr(plan.episode, "preboarding", None)
    creator = plan.created_by or (case.created_by if case else None)
    employee = Employee.objects.filter(user=creator).first() if creator else None
    if employee and employee.work_email:
        emails.append(employee.work_email)
    if not emails:
        hr_users = RoleAssignment.objects.filter(RoleAssignment.active_q(), org=plan.org,
                                                 role=RoleAssignment.Role.HR)
        for ra in hr_users.select_related("user"):
            emp = Employee.objects.filter(user=ra.user).first()
            if emp and emp.work_email:
                emails.append(emp.work_email)
    emails += list(ServiceContact.objects.filter(org=plan.org, service=ServiceContact.Service.HR, is_active=True)
                   .exclude(email="").values_list("email", flat=True))
    return sorted(set(emails))


def manager_address(plan) -> list[str]:
    manager = plan.episode.manager
    return [manager.work_email] if manager and manager.work_email else []


def _send(plan, kind, key, to, subject, body, cc=None):
    if not to:
        agent.log(plan.org, "mail_skipped", f"Письмо «{subject[:100]}» не поставлено: у адресата нет рабочего email",
                  plan=str(plan.pk))
        return None
    message, _created = agent.enqueue_mail(plan.org, kind, key, to, subject, body, cc=cc)
    return message


def send_approval_request(plan, version):
    with translation.override("ru"):
        subject = _("Согласование плана адаптации: %(job)s, версия %(v)s") % {
            "job": plan.job_profile.title, "v": version.number}
        lines = [
            _("Здравствуйте!"), "",
            _("Подготовлен план адаптации нового сотрудника (%(job)s). Пожалуйста, проверьте и утвердите его или "
              "верните на доработку.") % {"job": plan.job_profile.title},
            _("Версия на согласовании: %(v)s (%(origin)s).") % {"v": version.number,
                                                                "origin": version.get_origin_display()},
            _("Срок согласования: %(d)s.") % {"d": plan.approval_due.strftime("%d.%m.%Y")},
            "", _("Открыть план (нужен вход в AI Onboarding): %(url)s") % {"url": plan_link(plan)}, "",
            _("Без вашего явного решения план не утверждается и не запускается."),
        ]
    return _send(plan, "plan_approval", f"plan-approval:{plan.pk}:v{version.number}", manager_address(plan),
                 subject, "\n".join(lines), cc=hr_addresses(plan))


def send_reminder(plan, version, escalate=False):
    with translation.override("ru"):
        if escalate:
            subject = _("Эскалация: план адаптации не согласован (версия %(v)s)") % {"v": version.number}
            to, cc = hr_addresses(plan), manager_address(plan)
            text = _("Руководитель не принял решение по плану в срок. План не утверждён автоматически — нужно "
                     "связаться с руководителем.")
        else:
            subject = _("Напоминание: согласуйте план адаптации (версия %(v)s)") % {"v": version.number}
            to, cc = manager_address(plan), hr_addresses(plan)
            text = _("Срок согласования прошёл (%(d)s). Пожалуйста, утвердите план или верните на доработку.") % {
                "d": plan.approval_due.strftime("%d.%m.%Y")}
        body = "\n".join([_("Здравствуйте!"), "", text, "",
                          _("Открыть план (нужен вход в AI Onboarding): %(url)s") % {"url": plan_link(plan)}])
    kind = "plan_escalation" if escalate else "plan_reminder"
    return _send(plan, kind, f"{kind}:{plan.pk}:v{version.number}", to, subject, body, cc=cc)


def send_decision(plan, version, decision, comment=""):
    with translation.override("ru"):
        if decision == "approved":
            subject = _("План адаптации утверждён: %(job)s, версия %(v)s") % {"job": plan.job_profile.title,
                                                                             "v": version.number}
            text = _("Руководитель утвердил версию %(v)s. План запустится после подтверждённого выхода сотрудника.") % {
                "v": version.number}
        else:
            subject = _("План адаптации возвращён на доработку: версия %(v)s") % {"v": version.number}
            text = _("Руководитель вернул версию %(v)s на доработку.") % {"v": version.number}
        lines = [_("Здравствуйте!"), "", text]
        if comment:
            lines += ["", _("Комментарий: %(c)s") % {"c": comment[:1000]}]
        lines += ["", _("Открыть план (нужен вход в AI Onboarding): %(url)s") % {"url": plan_link(plan)}]
    return _send(plan, f"plan_{decision}", f"plan-{decision}:{plan.pk}:v{version.number}", hr_addresses(plan),
                 subject, "\n".join(lines), cc=manager_address(plan))
