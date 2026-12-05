"""Тесты служебных страниц и команды диагностики."""
from io import StringIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings

FAKE_KEY = "sk-FAKE-VALUE-MUST-NOT-LEAK-123"


class HealthTests(TestCase):
    def test_health_ok(self):
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "database": True})

    def test_health_only_get(self):
        self.assertEqual(self.client.post("/health/").status_code, 405)

    def test_security_headers(self):
        response = self.client.get("/health/")
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["Referrer-Policy"], "same-origin")
        csp = response["Content-Security-Policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("microphone=()", response["Permissions-Policy"])


class TechStatusTests(TestCase):
    """Бывшая служебная страница этапа 00 — теперь только для технического администратора."""

    def setUp(self):
        user = get_user_model().objects.create_user(username="tech", password="Tech-Passw0rd-Long!")
        user.user_permissions.add(Permission.objects.get(codename="technical_admin"))
        self.client.force_login(user)

    def test_anonymous_redirected_to_login(self):
        self.client.logout()
        self.assertRedirects(self.client.get("/tech/"), "/accounts/login/?next=/tech/")

    @override_settings(ANTHROPIC_API_KEY=FAKE_KEY, TEXT_MODEL="model-x")
    def test_details_without_secret_values(self):
        response = self.client.get("/tech/")
        self.assertContains(response, "APP_MODE")
        self.assertContains(response, "ключ задан, соединение не проверено")
        self.assertNotContains(response, FAKE_KEY)
        self.assertNotContains(response, settings.SECRET_KEY)

    @override_settings(ANTHROPIC_API_KEY="", OPENAI_API_KEY="", GOOGLE_OAUTH_CLIENT_CONFIG="", DEMO_MAIL_ALLOWLIST=[])
    def test_integrations_not_configured_is_not_claimed_connected(self):
        response = self.client.get("/tech/")
        self.assertContains(response, "не настроен", count=4)
        self.assertNotContains(response, "подключён")

    def test_languages_configured(self):
        self.assertEqual([code for code, _ in settings.LANGUAGES], ["ru", "kk", "en"])


class CheckEnvTests(TestCase):
    @override_settings(OPENAI_API_KEY=FAKE_KEY, REALTIME_MODEL="rt-model")
    def test_check_env_hides_secret_values(self):
        out = StringIO()
        call_command("check_env", stdout=out)
        text = out.getvalue()
        self.assertIn("OPENAI_API_KEY: задан", text)
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn(settings.SECRET_KEY, text)
        self.assertIn(f"База данных ({connection.vendor}): доступна", text)
