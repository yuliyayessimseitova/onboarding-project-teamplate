"""Серверные политики доступа (deny by default).

Единственное место, где решается, кто какие данные видит. Используется
представлениями, API и (в будущем) инструментами агента. Роль берётся только
из действующих RoleAssignment; параметры запроса (role, org) никогда не
влияют на права.

Объектная область (scope) для кадровых эпизодов:
- HR — все эпизоды своей организации (организаций, где у него действует роль HR);
- руководитель — эпизоды, где он указан руководителем;
- наставник — эпизоды, где он указан наставником;
- новый сотрудник — только свои эпизоды.
Технический администратор (permission accounts.technical_admin) HR-данных не видит.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from django.db.models import Q, QuerySet
from django.utils import timezone

from .models import Employee, EmploymentEpisode, RoleAssignment

Role = RoleAssignment.Role

# Порядок выбора стартовой страницы при нескольких ролях.
ROLE_PRIORITY = (Role.HR, Role.MANAGER, Role.MENTOR, Role.EMPLOYEE)

HOME_URL_NAMES = {
    Role.HR: "accounts:hr_home",
    Role.MANAGER: "accounts:manager_home",
    Role.MENTOR: "accounts:mentor_home",
    Role.EMPLOYEE: "accounts:employee_home",
}


@dataclass(frozen=True)
class Access:
    """Действующие права пользователя на дату."""

    roles_by_org: dict = field(default_factory=dict)  # org_id -> frozenset(ролей)
    employee: Employee | None = None
    is_technical_admin: bool = False
    acting: dict = field(default_factory=dict)  # действующие замещения: {role: {principal_id: scopes}}

    @property
    def roles(self) -> frozenset:
        result = set()
        for roles in self.roles_by_org.values():
            result |= roles
        return frozenset(result)

    def has_role(self, role) -> bool:
        return role in self.roles

    def orgs_with_role(self, role) -> list:
        return [org_id for org_id, roles in self.roles_by_org.items() if role in roles]

    @property
    def primary_role(self):
        for role in ROLE_PRIORITY:
            if role in self.roles:
                return role
        return None


def get_access(user, on_date=None) -> Access:
    """Собирает действующие роли пользователя. Неактивный/анонимный — без прав."""
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return Access()
    on_date = on_date or timezone.localdate()
    roles_by_org: dict = {}
    assignments = RoleAssignment.objects.filter(RoleAssignment.active_q(on_date), user=user, org__is_active=True)
    for org_id, role in assignments.values_list("org_id", "role"):
        roles_by_org.setdefault(org_id, set()).add(role)
    employee = Employee.objects.filter(user=user).first()
    from apps.mentoring.delegation import acting_map

    return Access(
        roles_by_org={k: frozenset(v) for k, v in roles_by_org.items()},
        employee=employee,
        is_technical_admin=user.has_perm("accounts.technical_admin"),
        acting=acting_map(employee),
    )


def visible_episodes(access: Access) -> QuerySet:
    """Эпизоды, которые пользователь вправе видеть. Пустой набор по умолчанию."""
    condition = Q(pk__in=[])
    hr_orgs = access.orgs_with_role(Role.HR)
    if hr_orgs:
        condition |= Q(org_id__in=hr_orgs)
    me = access.employee
    if me is not None:
        manager_orgs = access.orgs_with_role(Role.MANAGER)
        if manager_orgs:
            condition |= Q(manager=me, org_id__in=manager_orgs)
        mentor_orgs = access.orgs_with_role(Role.MENTOR)
        if mentor_orgs:
            condition |= Q(mentor=me, org_id__in=mentor_orgs)
        # Замещение: только сотрудники замещаемого и только в окне отсутствия (A03, A20).
        if access.acting.get("manager"):
            condition |= Q(manager_id__in=list(access.acting["manager"]))
        if access.acting.get("mentor"):
            condition |= Q(mentor_id__in=list(access.acting["mentor"]))
        employee_orgs = access.orgs_with_role(Role.EMPLOYEE)
        if employee_orgs:
            condition |= Q(employee=me, org_id__in=employee_orgs)
    return EmploymentEpisode.objects.filter(condition).select_related("employee", "manager", "mentor", "org")


def visible_employees(access: Access) -> QuerySet:
    """Карточки сотрудников в пределах области пользователя."""
    hr_orgs = access.orgs_with_role(Role.HR)
    condition = Q(pk__in=[])
    if hr_orgs:
        condition |= Q(org_id__in=hr_orgs)
    episode_employee_ids = visible_episodes(access).values("employee_id")
    condition |= Q(pk__in=episode_employee_ids)
    return Employee.objects.filter(condition)


def can_view_employee(access: Access, employee: Employee) -> bool:
    return visible_employees(access).filter(pk=employee.pk).exists()
