"""Отдельные демо-учётки коллег для показа: без общих логинов и без настоящих ФИО."""
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase

from apps.accounts.models import EmploymentEpisode
from apps.preboarding.tests.test_preboarding import NovaMixin

User = get_user_model()


class ColleagueTests(NovaMixin, TestCase):
    def test_three_roles_login_and_scope(self):
        out = StringIO()
        for role in ("hr", "employee", "manager"):
            call_command("add_colleagues", "--role", role, stdout=out)
        creds = {}
        for line in out.getvalue().splitlines():
            parts = line.split()
            if parts and parts[0].startswith("colleague"):
                creds[parts[0]] = parts[1]
        self.assertEqual(sorted(creds), ["colleague1.hr", "colleague2.employee", "colleague3.manager"])
        homes = {"colleague1.hr": "/hr/", "colleague2.employee": "/me/", "colleague3.manager": "/manager/"}
        for login, password in creds.items():
            client = Client()
            self.assertTrue(client.login(username=login, password=password))
            self.assertEqual(client.get(homes[login]).status_code, 200, login)
        newbie = EmploymentEpisode.objects.get(employee__user__username="colleague2.employee")
        self.assertEqual(newbie.plan.status, "active")
        mgr_newbie = EmploymentEpisode.objects.get(manager__user__username="colleague3.manager")
        self.assertEqual(mgr_newbie.plan.status, "review")  # ждёт согласования коллегой-руководителем
        employee = Client()
        employee.login(username="colleague2.employee", password=creds["colleague2.employee"])
        self.assertEqual(employee.get("/hr/").status_code, 403)
        self.assertEqual(User.objects.get(username="colleague2.employee").last_name, "2 (DEMO)")
