"""Вымышленные тестовые данные: две организации, все роли."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.utils import timezone

from apps.accounts.models import Employee, EmploymentEpisode, Organization, RoleAssignment

Role = RoleAssignment.Role
PASSWORD = "Test-Passw0rd-Long!"


def make_user(username, role=None, org=None, employee_kwargs=None, effective_to=None, effective_from=None):
    user = get_user_model().objects.create_user(username=username, password=PASSWORD)
    employee = None
    if org is not None and employee_kwargs is not None:
        employee = Employee.objects.create(org=org, user=user, **employee_kwargs)
    if role is not None:
        RoleAssignment.objects.create(
            user=user, org=org, role=role,
            effective_from=effective_from or timezone.localdate() - timedelta(days=30),
            effective_to=effective_to,
        )
    return user, employee


def build_world():
    """Org A: HR, 2 руководителя, наставник, 2 новичка. Org B: HR и новичок."""
    w = {}
    a = Organization.objects.create(name="Org A (тест)", slug="org-a", is_demo=True)
    b = Organization.objects.create(name="Org B (тест)", slug="org-b", is_demo=True)
    w["org_a"], w["org_b"] = a, b
    w["hr"], w["hr_emp"] = make_user(
        "hr", Role.HR, a, {"last_name": "Эйчарова", "first_name": "Ана"}
    )
    w["manager"], w["manager_emp"] = make_user(
        "manager", Role.MANAGER, a, {"last_name": "Рукова", "first_name": "Вера"}
    )
    w["manager2"], w["manager2_emp"] = make_user(
        "manager2", Role.MANAGER, a, {"last_name": "Второв", "first_name": "Ян"}
    )
    w["mentor"], w["mentor_emp"] = make_user(
        "mentor", Role.MENTOR, a, {"last_name": "Наставкин", "first_name": "Лев"}
    )
    w["newbie"], w["newbie_emp"] = make_user(
        "newbie", Role.EMPLOYEE, a, {"last_name": "Новиков", "first_name": "Тимур"}
    )
    w["newbie2"], w["newbie2_emp"] = make_user(
        "newbie2", Role.EMPLOYEE, a, {"last_name": "Другова", "first_name": "Ася"}
    )
    w["hr_b"], w["hr_b_emp"] = make_user(
        "hr_b", Role.HR, b, {"last_name": "Бэйчарова", "first_name": "Ида"}
    )
    w["newbie_b"], w["newbie_b_emp"] = make_user(
        "newbie_b", Role.EMPLOYEE, b, {"last_name": "Бэшкин", "first_name": "Ной"}
    )
    today = timezone.localdate()
    w["ep"] = EmploymentEpisode.objects.create(
        org=a, employee=w["newbie_emp"], status=EmploymentEpisode.Status.ONBOARDING,
        manager=w["manager_emp"], mentor=w["mentor_emp"],
        planned_start_date=today - timedelta(days=2), actual_start_date=today - timedelta(days=2),
    )
    w["ep2"] = EmploymentEpisode.objects.create(
        org=a, employee=w["newbie2_emp"], status=EmploymentEpisode.Status.PREBOARDING,
        manager=w["manager2_emp"], planned_start_date=today + timedelta(days=5),
    )
    w["ep_b"] = EmploymentEpisode.objects.create(
        org=b, employee=w["newbie_b_emp"], status=EmploymentEpisode.Status.ONBOARDING,
        planned_start_date=today, actual_start_date=today,
    )
    tech = get_user_model().objects.create_user(username="tech", password=PASSWORD)
    tech.user_permissions.add(Permission.objects.get(codename="technical_admin"))
    w["tech"] = tech
    return w
