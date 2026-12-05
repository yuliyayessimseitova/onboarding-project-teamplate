"""python manage.py add_colleagues --role hr|manager|employee [--count N] — отдельные демо-учётки для коллег.

Только APP_MODE=demo. Общих логинов нет: у каждого коллеги свой логин и пароль, действия видны в журналах по
отдельности. Настоящие ФИО не используются: в системе человек называется «Коллега N (DEMO)», соответствие
логина и человека знает только организатор показа. Пароли выводятся один раз и дописываются в
var/colleague_credentials.txt (вне Git, права 600) — передавайте каждому только его пароль, лично.

- hr — HR организации NOVA Demo (видит всё демо, включая анкеты и конфиденциальный канал);
- employee — новый менеджер по продажам: вышел 2 дня назад, план утверждён, обучение назначено;
- manager — руководитель с собственным демо-новичком, чей план ждёт его согласования.
"""
import datetime as dt
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import Employee, EmploymentEpisode, Organization, RoleAssignment, UserProfile

Role = RoleAssignment.Role
ROLES = {"hr": Role.HR, "manager": Role.MANAGER, "employee": Role.EMPLOYEE}


class Command(BaseCommand):
    help = "Отдельные демо-учётки для коллег (без настоящих ФИО)."

    def add_arguments(self, parser):
        parser.add_argument("--role", choices=sorted(ROLES), required=True)
        parser.add_argument("--count", type=int, default=1)

    def handle(self, *args, **opts):
        if settings.APP_MODE != "demo":
            raise CommandError("Команда только для демо-стенда (APP_MODE=demo).")
        if not 1 <= opts["count"] <= 20:
            raise CommandError("За один раз — от 1 до 20 учёток.")
        org = Organization.objects.get(slug="nova-demo")
        made = []
        for _ in range(opts["count"]):
            made.append(self.create(org, opts["role"]))
        path = settings.BASE_DIR / "var" / "colleague_credentials.txt"
        path.parent.mkdir(exist_ok=True)
        new = not path.exists()
        with open(path, "a", encoding="utf-8") as fh:
            if new:
                fh.write("# Демо-учётки коллег (вне Git). Передавайте каждому только его строку.\n")
            for login, password, label in made:
                fh.write(f"{login}  {password}  {label}\n")
        path.chmod(0o600)
        self.stdout.write("Созданы учётки (пароль показан один раз, копия — в var/colleague_credentials.txt):")
        for login, password, label in made:
            self.stdout.write(f"  {login:22} {password:18} {label}")

    @transaction.atomic
    def create(self, org, role):
        User = get_user_model()
        n = 1
        while User.objects.filter(username__startswith=f"colleague{n}.").exists():
            n += 1
        login = f"colleague{n}.{role}"
        password = secrets.token_urlsafe(10)
        user = User.objects.create_user(login, password=password, first_name="Коллега", last_name=f"{n} (DEMO)")
        UserProfile.objects.update_or_create(user=user, defaults={"is_demo": True})
        emp = Employee.objects.create(org=org, user=user, last_name=f"Коллега {n}", first_name="DEMO",
                                      position_title={"hr": "HR (показ)", "manager": "Руководитель (показ)",
                                                      "employee": "Менеджер по продажам (показ)"}[role],
                                      work_email=f"colleague{n}@example.com", is_demo=True,
                                      external_id=f"COLLEAGUE-{n}")
        RoleAssignment.objects.create(user=user, org=org, role=ROLES[role])
        label = f"Коллега {n} — {role}"
        if role == "hr":
            for app, code in (("surveys", "view_responses"), ("assistant", "view_confidential")):
                user.user_permissions.add(Permission.objects.get(codename=code, content_type__app_label=app))
        elif role == "employee":
            self.newbie(org, emp, manager=Employee.objects.get(work_email="manager.sales@example.com"), approve=True)
        else:
            card = Employee.objects.create(org=org, last_name=f"Новичок коллеги {n}", first_name="DEMO",
                                           position_title="Менеджер по продажам", is_demo=True,
                                           work_email=f"colleague{n}.newbie@example.com",
                                           external_id=f"COLLEAGUE-{n}-NEWBIE")
            self.newbie(org, card, manager=emp, approve=False)
        return login, password, label

    def newbie(self, org, emp, manager, approve):
        from apps.agent import clock
        from apps.learning import services as learning
        from apps.plans import services as plans
        from apps.plans.models import PlanTemplate
        from apps.surveys import services as surveys

        from apps.directory.models import Department, EmployeeAssignment, JobProfile, Location

        hr = get_user_model().objects.get(username="hr.demo")
        EmployeeAssignment.objects.update_or_create(employee=emp, defaults={
            "job_profile": JobProfile.objects.get(org=org, code="sales-manager"),
            "department": Department.objects.filter(org=org, code="sales").first(),
            "location": Location.objects.filter(org=org, code="office-almaty").first()})
        start = clock.today(org) - dt.timedelta(days=2)
        episode = EmploymentEpisode.objects.create(
            org=org, employee=emp, status=EmploymentEpisode.Status.ONBOARDING, manager=manager,
            mentor=Employee.objects.get(work_email="mentor.sales@example.com"), planned_start_date=start,
            actual_start_date=start)
        plan, _created = plans.get_or_create_plan(episode, hr)
        plans.create_from_template(plan, PlanTemplate.objects.get(org=org, code="tpl-sales-manager"), hr)
        plan.refresh_from_db()
        plans.submit(plan, hr, plan.lock_version)
        if approve:
            plan.refresh_from_db()
            approver = manager.user or hr
            plans.approve(plan, approver, plan.current_version.number, plan.lock_version, comment="Демо-показ")
            learning.assign_for_role(episode, hr)
            surveys.schedule_for_episode(episode)
        return episode
