"""Seed, генерация паролей демо-учёток, языки и локализация."""
import os
import stat
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.accounts.management.commands import demo_passwords as dp
from apps.accounts.models import Employee, EmploymentEpisode, Organization, RoleAssignment, UserProfile

from .factories import build_world


class SeedTests(TestCase):
    def test_seed_is_idempotent_and_fictitious(self):
        call_command("seed_demo", stdout=StringIO())
        counts = (Organization.objects.count(), get_user_model().objects.count(), Employee.objects.count(),
                  RoleAssignment.objects.count(), EmploymentEpisode.objects.count())
        call_command("seed_demo", stdout=StringIO())
        self.assertEqual(counts, (Organization.objects.count(), get_user_model().objects.count(),
                                  Employee.objects.count(), RoleAssignment.objects.count(),
                                  EmploymentEpisode.objects.count()))
        self.assertEqual(counts[0], 1)
        roles = set(RoleAssignment.objects.values_list("role", flat=True))
        self.assertEqual(roles, {"hr", "manager", "mentor", "employee"})
        for email in Employee.objects.exclude(work_email="").values_list("work_email", flat=True):
            self.assertTrue(email.endswith("@example.com"), email)
        from apps.preboarding.models import PreboardingCase
        for email in PreboardingCase.objects.values_list("personal_email", flat=True):
            self.assertTrue(email.endswith("@example.com"), email)
        self.assertTrue(all(e.is_demo for e in Employee.objects.all()))
        # Пароли сидом не задаются.
        self.assertFalse(any(u.has_usable_password() for u in get_user_model().objects.all()))
        # Карточка без учётной записи существует.
        self.assertTrue(Employee.objects.filter(user__isnull=True).exists())

    def test_seed_does_not_overwrite_existing_changes(self):
        call_command("seed_demo", stdout=StringIO())
        emp = Employee.objects.get(work_email="newbie.sales@example.com")
        emp.position_title = "Изменено вручную"
        emp.save()
        call_command("seed_demo", stdout=StringIO())
        emp.refresh_from_db()
        self.assertEqual(emp.position_title, "Изменено вручную")

    @override_settings(APP_MODE="pilot")
    def test_seed_refused_outside_demo(self):
        with self.assertRaises(CommandError):
            call_command("seed_demo", stdout=StringIO())


class DemoPasswordsTests(TestCase):
    def setUp(self):
        call_command("seed_demo", stdout=StringIO())
        self.tmp = tempfile.TemporaryDirectory()
        self.file = Path(self.tmp.name) / "var" / "demo_credentials.txt"
        patcher = mock.patch.object(dp, "CREDENTIALS_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def run_cmd(self, *args):
        out = StringIO()
        with mock.patch.object(dp.settings, "BASE_DIR", Path(self.tmp.name)):
            call_command("demo_passwords", *args, stdout=out)
        return out.getvalue()

    def test_generates_file_with_600_and_quiet_hides_passwords(self):
        output = self.run_cmd("--quiet")
        self.assertTrue(self.file.exists())
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        content = self.file.read_text(encoding="utf-8")
        password = content.splitlines()[-1].split()[1]
        self.assertNotIn(password, output)
        user = get_user_model().objects.get(username=content.splitlines()[-1].split()[0])
        self.assertTrue(user.check_password(password))

    def test_if_missing_keeps_existing_passwords(self):
        self.run_cmd("--quiet")
        before = self.file.read_text(encoding="utf-8")
        self.run_cmd("--if-missing", "--quiet")
        self.assertEqual(before, self.file.read_text(encoding="utf-8"))

    def test_non_demo_users_untouched(self):
        real = get_user_model().objects.create_user(username="real.person", password="Original-Passw0rd!")
        self.run_cmd("--quiet")
        real.refresh_from_db()
        self.assertTrue(real.check_password("Original-Passw0rd!"))
        self.assertNotIn("real.person", self.file.read_text(encoding="utf-8"))

    def test_login_with_generated_password(self):
        self.run_cmd("--quiet")
        lines = self.file.read_text(encoding="utf-8").splitlines()
        line = next(row for row in lines if row.startswith("hr.demo"))
        password = line.split()[1]
        client = Client()
        response = client.post("/accounts/login/", {"username": "hr.demo", "password": password})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertRedirects(client.get("/"), "/hr/")


class LanguageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = build_world()

    def test_login_page_in_three_languages(self):
        expected = {"ru": "Вход в AI Onboarding", "en": "Sign in to AI Onboarding", "kk": "AI Onboarding жүйесіне кіру"}
        for lang, text in expected.items():
            response = Client().get("/accounts/login/", HTTP_ACCEPT_LANGUAGE=lang)
            self.assertContains(response, text)
            self.assertContains(response, f'<html lang="{lang}"')

    def test_language_saved_in_profile_and_applied(self):
        client = Client()
        client.force_login(self.w["newbie"])
        client.post("/language/", {"language": "kk", "next": "/me/"})
        self.assertEqual(UserProfile.objects.get(user=self.w["newbie"]).language, "kk")
        # Новая сессия (другое устройство) — язык берётся из профиля.
        other = Client()
        other.force_login(self.w["newbie"])
        page = other.get("/me/", HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(page, "Менің жолым")
        self.assertContains(page, '<html lang="kk"')

    def test_english_menus(self):
        client = Client()
        client.force_login(self.w["hr"])
        client.post("/profile/", {"language": "en"})
        page = client.get("/hr/")
        self.assertContains(page, "HR: onboarding management")
        self.assertContains(page, "Agent activity log")
        self.assertNotContains(page, "in development · stage")

    def test_invalid_language_ignored(self):
        client = Client()
        client.force_login(self.w["newbie"])
        client.post("/language/", {"language": "xx"})
        self.assertEqual(UserProfile.objects.get(user=self.w["newbie"]).language, "ru")

    def test_language_switch_blocks_open_redirect(self):
        response = Client().post("/language/", {"language": "en", "next": "https://evil.example.com/"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)


class EmployeeHomeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = build_world()

    def test_adaptation_day_counts_start_as_day_one(self):
        ep = self.w["ep"]
        self.assertEqual(ep.adaptation_day(today=ep.actual_start_date), 1)
        self.assertEqual(ep.adaptation_day(today=ep.actual_start_date + timedelta(days=2)), 3)
        self.assertIsNone(ep.adaptation_day(today=ep.actual_start_date - timedelta(days=1)))
        self.assertIsNone(self.w["ep2"].adaptation_day())

    def test_employee_home_shows_day_and_contacts(self):
        client = Client()
        client.force_login(self.w["newbie"])
        page = client.get("/me/")
        day = self.w["ep"].adaptation_day(today=timezone.localdate())
        self.assertContains(page, f"День {day} адаптации")
        self.assertContains(page, "Рукова Вера")
        self.assertContains(page, "Наставкин Лев")

    def test_employee_without_contacts_sees_empty_state(self):
        client = Client()
        client.force_login(self.w["newbie_b"])
        self.assertContains(client.get("/me/"), "Руководитель и наставник пока не назначены")
