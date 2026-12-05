"""Действующие замещения и проверка полномочий заместителя (deny by default).

Заместитель видит сотрудников замещаемого в своей роли только в окне отсутствия (по демо-часам
организации) и действует только в пределах scope. Отозванное или истёкшее замещение прав не даёт.
"""
from __future__ import annotations


def acting_map(employee) -> dict:
    """{role: {principal_id: frozenset(scopes)}} — действующие сегодня замещения сотрудника."""
    if employee is None:
        return {}
    from apps.agent import clock

    from .models import Delegation

    result: dict = {}
    for d in Delegation.objects.filter(delegate=employee, revoked_at__isnull=True).select_related("org"):
        if d.active_on(clock.today(d.org)):
            scopes = result.setdefault(d.role, {}).setdefault(d.principal_id, set())
            scopes |= set(d.scope)
    return {role: {pid: frozenset(s) for pid, s in m.items()} for role, m in result.items()}


def can_act(access, principal_id, role, scope) -> bool:
    return scope in access.acting.get(role, {}).get(principal_id, frozenset())


def acts_for(user, principal, role, scope) -> bool:
    """То же по пользователю (для сервисов, где Access ещё не собран)."""
    from apps.accounts.policies import get_access

    if principal is None:
        return False
    return can_act(get_access(user), principal.pk, role, scope)
