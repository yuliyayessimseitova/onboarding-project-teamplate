"""Этап 12: независимая проверка безопасности — изоляция организаций и ролей (IDOR), XSS, заголовки, секреты.

Вторая организация с собственным HR (с теми же расширенными правами) проходит по всем адресам с ID объектов
первой организации. Ожидание: 403/404/редирект на вход, а если страница 200 — в ней нет данных чужого объекта.
"""
import re
import subprocess
from io import StringIO
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase

from apps.accounts.models import Employee, EmploymentEpisode, Organization, RoleAssignment
from apps.preboarding.tests.test_preboarding import NovaMixin

User = get_user_model()
Role = RoleAssignment.Role


def first(model, **flt):
    return model.objects.filter(**flt).first()


class CrossOrgTests(NovaMixin, TestCase):
    def setUp(self):
        super().setUp()
        call_command("seed_history", stdout=StringIO())
        self.other = Organization.objects.create(name="Другая организация (DEMO)", slug="other-demo")
        self.hr_b = User.objects.create_user("hr.other", password="not-used-in-tests-123")
        RoleAssignment.objects.create(user=self.hr_b, org=self.other, role=Role.HR)
        RoleAssignment.objects.create(user=self.hr_b, org=self.other, role=Role.MANAGER)
        Employee.objects.create(org=self.other, user=self.hr_b, last_name="Чужой", first_name="Кадровик")
        for app, code in (("surveys", "view_responses"), ("assistant", "view_confidential")):
            self.hr_b.user_permissions.add(Permission.objects.get(codename=code, content_type__app_label=app))

    def targets(self):
        from apps.agent.models import ActionProposal, OutboxMessage
        from apps.analytics.models import Improvement, RiskCase
        from apps.knowledge.models import Document, DocumentVersion
        from apps.learning.models import Assignment, LearningModule, PracticeSubmission
        from apps.mentoring.models import Meeting
        from apps.plans.models import IndividualPlan, PlanTemplateVersion
        from apps.preboarding.models import PreboardingCase, ServiceRequest
        from apps.surveys.models import Invitation
        from apps.training.models import CaseAttempt, Scenario, VoiceSession
        from apps.agent import runtime
        org = self.org
        episode = EmploymentEpisode.objects.get(employee__user__username="newbie.sales")
        risk = first(RiskCase, org=org)
        runtime.run_agent(risk.episode, "security_test")
        Improvement.objects.create(org=org, title="СЕКРЕТ-ГИПОТЕЗА", scope="s", facts="f", data_quality="d",
                                   hypothesis="h", action="a", metric="ttp", success_criterion="c")
        case = first(PreboardingCase, org=org)
        plan = IndividualPlan.objects.get(episode=episode)
        doc = first(Document, org=org)
        version = first(DocumentVersion, document=doc)
        t = {
            f"/people/{episode.employee_id}/": episode.employee.last_name,
            f"/api/people/{episode.employee_id}/": episode.employee.last_name,
            f"/hr/preboarding/{case.pk}/": case.episode.employee.last_name,
            f"/hr/preboarding/{case.pk}/requests/{first(ServiceRequest, case=case).pk}/": None,
            f"/hr/automation/outbox/{first(OutboxMessage, org=org).pk}/": None,
            f"/plans/{plan.pk}/": episode.employee.last_name,
            f"/plans/{plan.pk}/v/1/": episode.employee.last_name,
            f"/plans/{plan.pk}/edit/": episode.employee.last_name,
            f"/plans/{plan.pk}/export.xlsx": None,
            f"/hr/plans/new/{episode.pk}/": None,
            f"/hr/plans/templates/{first(PlanTemplateVersion, template__org=org).template_id}/": None,
            f"/plans/profiles/{plan.job_profile_id}/": None,
            f"/me/learning/{first(Assignment, episode=episode).pk}/": None,
            f"/hr/learning/modules/{first(LearningModule, org=org).pk}/": None,
            f"/hr/learning/people/{episode.pk}/": episode.employee.last_name,
            f"/team/network/{episode.pk}/": episode.employee.last_name,
            f"/me/training/{first(Scenario, org=org).pk}/": None,
            f"/my/surveys/{first(Invitation, episode=episode).pk}/": None,
            f"/hr/episodes/{episode.pk}/terminate/": episode.employee.last_name,
            f"/episodes/{episode.pk}/complete/": episode.employee.last_name,
            f"/episodes/{episode.pk}/milestones/": episode.employee.last_name,
            f"/risks/{risk.pk}/": risk.episode.employee.last_name,
            f"/hr/lab/{first(Improvement, org=org).pk}/": "СЕКРЕТ-ГИПОТЕЗА",
            f"/kb/documents/{doc.pk}/": doc.title,
            f"/kb/documents/{doc.pk}/versions/{version.pk}/download/": None,
            f"/hr/confidential/{episode.employee.user_id}/": None,
            f"/hr/automation/agent/proposals/{first(ActionProposal, org=org).pk}/": None,
        }
        for model, url in ((Meeting, "/meetings/{}/"), (PracticeSubmission, "/team/practice/{}/"),
                           (CaseAttempt, "/training/attempts/{}/"), (VoiceSession, "/voice/sessions/{}/result/")):
            obj = model.objects.first()
            if obj is not None:
                t[url.format(obj.pk)] = None
        from apps.surveys.models import Response
        resp = Response.objects.filter(invitation__org=org).first()
        if resp:
            t[f"/hr/surveys/responses/{resp.invitation_id}/"] = None
        return t

    def check(self, client, who):
        leaks = []
        for url, marker in self.targets().items():
            for method in ("get", "post"):
                r = getattr(client, method)(url)
                body = r.content.decode("utf-8", "ignore") if r.status_code == 200 else ""
                if r.status_code == 200 and (marker is None or marker in body):
                    leaks.append(f"{who} {method.upper()} {url} → 200")
                elif r.status_code not in (200, 302, 403, 404, 405, 410):
                    leaks.append(f"{who} {method.upper()} {url} → {r.status_code}")
        return leaks

    def test_hr_of_other_org_sees_nothing(self):
        client = Client()
        client.force_login(self.hr_b)
        self.assertEqual(self.check(client, "HR другой организации"), [])
        # Сводные страницы своей организации не содержат людей первой организации.
        for url in ("/hr/people/", "/hr/analytics/", "/risks/", "/hr/surveys/", "/hr/automation/agent/",
                    "/hr/automation/agent/audit/", "/analytics/hr/metric/ttp/?format=csv", "/hr/lab/"):
            body = client.get(url).content.decode("utf-8", "ignore")
            self.assertNotIn("Касымов", body, url)
            self.assertNotIn("HIST-", body, url)

    def test_targets_are_real_for_own_hr(self):
        """Контроль самого теста: HR своей организации эти страницы открывает (иначе проверка была бы пустой)."""
        ok = [url for url in self.targets() if self.client.get(url).status_code == 200]
        self.assertGreaterEqual(len(ok), 15, ok)

    def test_manager_of_other_team(self):
        """Руководитель IT не видит новичка отдела продаж (A03)."""
        client = Client()
        client.force_login(User.objects.get(username="manager.it"))
        sales = ("/people/", "/api/people/", "/plans/", "/hr/", "/me/", "/team/network/", "/my/surveys/",
                 "/episodes/", "/kb/documents/")
        leaks = [x for x in self.check(client, "manager.it") if any(f" {p}" in x for p in sales)]
        self.assertEqual(leaks, [])

    def test_newbie_full_matrix(self):
        """Новичок IT не видит ничего о новичке продаж (A02) — ни страниц, ни API, ни файлов, ни выгрузок."""
        client = Client()
        client.force_login(User.objects.get(username="newbie.it"))
        self.assertEqual(self.check(client, "newbie.it"), [])


class XSSTests(NovaMixin, TestCase):
    def test_user_supplied_text_is_escaped(self):
        payload = '<script>alert("x")</script><img src=x onerror=alert(1)>'
        emp = Employee.objects.get(user__username="newbie.sales")
        emp.last_name = payload
        emp.save(update_fields=["last_name"])
        from apps.assistant.models import HelpRequest
        HelpRequest.objects.create(org=self.org, author=emp.user, question=payload)
        for url in ("/hr/people/", f"/people/{emp.pk}/", "/hr/help/", "/hr/surveys/", "/hr/preboarding/",
                    "/hr/analytics/", "/analytics/hr/metric/ttp/"):
            body = self.client.get(url).content.decode()
            self.assertNotIn("<script>alert", body, url)
            self.assertNotIn("<img src=x onerror", body, url)


class HeadersSecretsTests(TestCase):
    def test_security_headers_and_cookies(self):
        r = Client().get("/accounts/login/")
        self.assertIn("default-src 'self'", r["Content-Security-Policy"])
        self.assertIn("script-src 'self'", r["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", r["Content-Security-Policy"])
        self.assertIn("microphone=()", r["Permissions-Policy"])
        self.assertEqual(r["X-Frame-Options"], "DENY")
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertEqual(settings.SESSION_COOKIE_SAMESITE, "Lax")

    def test_no_secrets_in_tracked_files(self):
        root = Path(settings.BASE_DIR)
        files = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True).stdout.split()
        patterns = [re.compile(p) for p in (
            r"sk-ant-[A-Za-z0-9_-]{20,}", r"sk-(proj-)?[A-Za-z0-9]{32,}", r"AIza[0-9A-Za-z_-]{30,}",
            r"ghp_[0-9A-Za-z]{30,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"xox[baprs]-[0-9A-Za-z-]{10,}",
            r"GOCSPX-[0-9A-Za-z_-]{20,}")]
        found = []
        for name in files:
            path = root / name
            if path.suffix in (".png", ".mp4", ".webm", ".mo", ".pdf", ".xlsx", ".docx", ".ico") or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            found += [f"{name}: {p.pattern}" for p in patterns if p.search(text)]
        self.assertEqual(found, [])
        self.assertNotIn(".env", files)
        self.assertNotIn("db.sqlite3", files)
        env_example = (root / ".env.example").read_text()
        for line in env_example.splitlines():
            if "KEY" in line or "SECRET" in line or "PASSWORD" in line:
                self.assertRegex(line, r"^\s*#|=\s*$", line)  # в примере — только пустые значения
