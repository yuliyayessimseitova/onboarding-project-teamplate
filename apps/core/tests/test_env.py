"""Тесты разбора конфигурации и безопасных значений по умолчанию."""
import os
import re
import subprocess
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config import env

ROOT = Path(__file__).resolve().parents[3]


def run_settings_probe(extra_env: dict) -> subprocess.CompletedProcess:
    """Импортирует настройки в отдельном процессе с «чистым» окружением (без .env)."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "APP_", "MAIL_", "AGENT_",
                                                                       "EXTERNAL_", "DATABASE_", "ANTHROPIC_",
                                                                       "OPENAI_", "GOOGLE_", "DEMO_", "CODESPACE",
                                                                       "GITHUB_CODESPACES"))}
    clean.update({"AI_ONBOARDING_SKIP_DOTENV": "1", "DJANGO_SETTINGS_MODULE": "config.settings"})
    clean.update(extra_env)
    code = (
        "import django; from django.conf import settings; django.setup();"
        "print(settings.APP_MODE, settings.MAIL_MODE, settings.AGENT_MODE,"
        " settings.EXTERNAL_SENDS_ENABLED, settings.DEBUG, settings.DATABASES['default']['ENGINE']);"
        "print('|'.join(settings.ALLOWED_HOSTS), '|'.join(settings.CSRF_TRUSTED_ORIGINS) or '-',"
        " settings.APP_BASE_URL, getattr(settings, 'SECURE_PROXY_SSL_HEADER', None) is not None)"
    )
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=clean, capture_output=True, text=True,
                          timeout=60)


class SafeDefaultsTests(SimpleTestCase):
    def test_defaults_without_env_are_safe(self):
        result = run_settings_probe({"DJANGO_SECRET_KEY": "x" * 60})
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second = result.stdout.splitlines()
        self.assertEqual(first.split(), ["demo", "off", "off", "False", "False", "django.db.backends.sqlite3"])
        self.assertEqual(second.split(), ["localhost|127.0.0.1", "-", "http://127.0.0.1:8000", "False"])

    def test_codespace_trusts_only_exact_origin(self):
        result = run_settings_probe({"DJANGO_SECRET_KEY": "x" * 60, "CODESPACE_NAME": "demo-space",
                                     "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN": "app.github.dev"})
        self.assertEqual(result.returncode, 0, result.stderr)
        hosts, origins, base_url, proxy_ssl = result.stdout.splitlines()[1].split()
        self.assertEqual(hosts, "localhost|127.0.0.1|demo-space-8000.app.github.dev")
        self.assertEqual(origins, "https://demo-space-8000.app.github.dev")
        self.assertEqual(base_url, "https://demo-space-8000.app.github.dev")
        self.assertEqual(proxy_ssl, "True")
        self.assertNotIn("*", hosts + origins)

    def test_missing_secret_key_fails_with_hint(self):
        result = run_settings_probe({})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("init_env.py", result.stderr)

    def test_short_secret_key_rejected(self):
        result = run_settings_probe({"DJANGO_SECRET_KEY": "short"})
        self.assertNotEqual(result.returncode, 0)

    def test_invalid_mode_rejected(self):
        result = run_settings_probe({"DJANGO_SECRET_KEY": "x" * 60, "MAIL_MODE": "production"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MAIL_MODE", result.stderr)


class EnvExampleTests(SimpleTestCase):
    def test_env_example_has_no_secret_values(self):
        text = (ROOT / ".env.example").read_text(encoding="utf-8")
        for key in env.SECRET_KEYS:
            match = re.search(rf"^{key}=(.*)$", text, flags=re.MULTILINE)
            self.assertIsNotNone(match, f"{key} отсутствует в .env.example")
            self.assertEqual(match.group(1).strip(), "", f"{key} в .env.example должен быть пустым")

    def test_env_example_defaults_are_off(self):
        text = (ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("MAIL_MODE=off", text)
        self.assertIn("AGENT_MODE=off", text)
        self.assertIn("EXTERNAL_SENDS_ENABLED=false", text)
        self.assertNotRegex(text, r"DEMO_MAIL_ALLOWLIST=\S")

    def test_gitignore_excludes_secrets_and_data(self):
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for pattern in (".env", "db.sqlite3", "private_media/", ".venv/", "!.env.example", "var/", "test-artifacts/"):
            self.assertIn(pattern, lines)


class ParseHelpersTests(SimpleTestCase):
    base = Path("/project")

    def test_database_default_is_sqlite(self):
        cfg = env.parse_database_url("", self.base)
        self.assertEqual(cfg["ENGINE"], "django.db.backends.sqlite3")
        self.assertEqual(cfg["NAME"], self.base / "db.sqlite3")

    def test_database_sqlite_relative_and_absolute(self):
        self.assertEqual(env.parse_database_url("sqlite:///demo.sqlite3", self.base)["NAME"],
                         self.base / "demo.sqlite3")
        self.assertEqual(env.parse_database_url("sqlite:////tmp/x.sqlite3", self.base)["NAME"],
                         Path("/tmp/x.sqlite3"))

    def test_database_postgres(self):
        cfg = env.parse_database_url("postgresql://u%40x:p%3Aw@db.local:5433/ai_onb", self.base)
        self.assertEqual(cfg["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual((cfg["NAME"], cfg["USER"], cfg["PASSWORD"], cfg["HOST"], cfg["PORT"]),
                         ("ai_onb", "u@x", "p:w", "db.local", "5433"))

    def test_database_errors(self):
        for bad in ("mysql://u:p@h/db", "postgresql://u:p@h/", "sqlite:///"):
            with self.subTest(bad=bad), self.assertRaises(ImproperlyConfigured):
                env.parse_database_url(bad, self.base)

    def test_bool_and_int_validation(self):
        with self.settings():
            os.environ["AIO_TEST_BOOL"] = "maybe"
            os.environ["AIO_TEST_INT"] = "-1"
            try:
                with self.assertRaises(ImproperlyConfigured):
                    env.get_bool("AIO_TEST_BOOL")
                with self.assertRaises(ImproperlyConfigured):
                    env.get_int("AIO_TEST_INT", 5, minimum=0)
                os.environ["AIO_TEST_BOOL"] = "Да"
                self.assertTrue(env.get_bool("AIO_TEST_BOOL"))
            finally:
                os.environ.pop("AIO_TEST_BOOL", None)
                os.environ.pop("AIO_TEST_INT", None)
