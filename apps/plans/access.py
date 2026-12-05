"""Объектная авторизация планов (deny by default). Роль пользователя относительно конкретного плана."""
from django.http import Http404

from apps.accounts import policies
from apps.accounts.models import RoleAssignment

from .models import IndividualPlan

Role = RoleAssignment.Role
HIDDEN_FROM_EMPLOYEE = (IndividualPlan.Status.DRAFT, IndividualPlan.Status.REVIEW, IndividualPlan.Status.REVISION,
                        IndividualPlan.Status.REJECTED, IndividualPlan.Status.APPROVED)


def relation(access, plan) -> str | None:
    """hr | manager | mentor | employee | None. Технический администратор доступа не получает."""
    if plan.org_id in access.orgs_with_role(Role.HR):
        return "hr"
    me = access.employee
    if me is None:
        return None
    episode = plan.episode
    if episode.manager_id == me.pk and plan.org_id in access.orgs_with_role(Role.MANAGER):
        return "manager"
    if episode.manager_id in access.acting.get("manager", {}):  # заместитель руководителя
        return "manager"
    if (episode.mentor_id == me.pk and plan.org_id in access.orgs_with_role(Role.MENTOR)) or \
            episode.mentor_id in access.acting.get("mentor", {}):
        return "mentor" if plan.status not in HIDDEN_FROM_EMPLOYEE else None
    if episode.employee_id == me.pk and plan.org_id in access.orgs_with_role(Role.EMPLOYEE):
        return "employee" if plan.status not in HIDDEN_FROM_EMPLOYEE else None
    return None


def get_plan(request, pk, allowed=("hr", "manager", "mentor")):
    plan = IndividualPlan.objects.select_related("episode__employee", "episode__manager", "job_profile",
                                                 "current_version").filter(pk=pk).first()
    if plan is None:
        raise Http404
    rel = relation(request.access, plan)
    if rel is None or rel not in allowed:
        raise Http404  # чужой объект не раскрываем
    # Эпизод должен быть видим по общим политикам (действующие назначения).
    if rel != "hr" and not policies.visible_episodes(request.access).filter(pk=plan.episode_id).exists():
        raise Http404
    return plan, rel
