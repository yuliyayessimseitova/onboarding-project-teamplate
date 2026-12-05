"""A01, A04: вход, выход, разные меню, CSRF, ограничение подбора пароля."""
from django.contrib.auth import SESSION_KEY
from django.test import Client, TestCase, override_settings

from apps.accounts.models import LoginAttempt

from .factories import PASSWORD, build_world


def login(client, username, password=PASSWORD):
    return client.post("/accounts/login/", {"username": username, "password": password})


class LoginLogoutTests(TestCase):
    """A01: четыре отдельных логина → разные стартовые страницы и меню; logout завершает сессию."""

    @classmethod
    def setUpTestData(cls):
        cls.w = build_world()

    def test_four_roles_get_distinct_home_and_menu(self):
        expected = {
            "hr": ("/hr/", "HR: управление адаптацией"),
            "manager": ("/manager/", "Руководитель"),
            "mentor": ("/mentor/", "Наставник"),
            "newbie": ("/me/", "Мой путь"),
        }
        clients = {}
        for username, (home, menu_title) in expected.items():
            client = Client()
            response = login(client, username)
            self.assertRedirects(response, "/", fetch_redirect_response=False)
            response = client.get("/")
            self.assertRedirects(response, home)
            page = client.get(home)
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, f'<p class="aio-nav-title">{menu_title}</p>', html=False)
            clients[username] = client
        # Чужих разделов в меню нет.
        self.assertNotContains(clients["newbie"].get("/me/"), "HR: управление адаптацией")
        self.assertNotContains(clients["manager"].get("/manager/"), "HR: управление адаптацией")
        self.assertNotContains(clients["mentor"].get("/mentor/"), 'href="/manager/"')
        # Сессии независимы: у всех четырёх разные ключи пользователя.
        ids = {c.session[SESSION_KEY] for c in clients.values()}
        self.assertEqual(len(ids), 4)

    def test_all_sections_implemented_no_placeholders(self):
        # С этапа 11 все разделы меню работают: пометок «в разработке» нет, журнал агента — ссылка.
        client = Client()
        login(client, "hr")
        page = client.get("/hr/")
        self.assertNotContains(page, "в разработке · этап")
        self.assertNotContains(page, 'aria-disabled="true"')
        self.assertContains(page, 'href="/hr/automation/agent/"')

    def test_logout_requires_post_and_ends_session(self):
        client = Client()
        login(client, "newbie")
        self.assertEqual(client.get("/accounts/logout/").status_code, 405)
        self.assertEqual(client.get("/me/").status_code, 200)
        response = client.post("/accounts/logout/")
        self.assertRedirects(response, "/accounts/login/", fetch_redirect_response=False)
        self.assertNotIn(SESSION_KEY, client.session)
        self.assertRedirects(client.get("/me/"), "/accounts/login/?next=/me/")

    def test_wrong_password_generic_message(self):
        client = Client()
        r1 = login(client, "hr", "wrong-password")
        r2 = login(client, "no-such-user", "wrong-password")
        for r in (r1, r2):
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "Неверный логин или пароль.")

    def test_inactive_user_cannot_log_in(self):
        self.w["newbie2"].is_active = False
        self.w["newbie2"].save()
        response = login(Client(), "newbie2")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SESSION_KEY, response.wsgi_request.session)

    def test_session_key_rotates_on_login(self):
        client = Client()
        client.get("/accounts/login/")
        client.cookies  # noqa: B018
        before = client.session.session_key
        login(client, "hr")
        self.assertNotEqual(before, client.session.session_key)

    def test_password_is_hashed(self):
        self.assertTrue(self.w["hr"].password.startswith("pbkdf2_sha256$"))
        self.assertNotIn(PASSWORD, self.w["hr"].password)

    def test_no_role_user_gets_403_page(self):
        from django.contrib.auth import get_user_model
        get_user_model().objects.create_user(username="nobody", password=PASSWORD)
        client = Client()
        login(client, "nobody")
        response = client.get("/")
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Нет назначенной роли", status_code=403)


class CsrfTests(TestCase):
    """A04: запросы без CSRF-токена отклоняются."""

    @classmethod
    def setUpTestData(cls):
        cls.w = build_world()

    def test_login_without_csrf_rejected(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(login(client, "hr").status_code, 403)

    def test_language_change_without_csrf_rejected(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.w["newbie"])
        self.assertEqual(client.post("/profile/", {"language": "en"}).status_code, 403)
        self.assertEqual(client.post("/language/", {"language": "en"}).status_code, 403)

    def test_logout_without_csrf_rejected(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.w["newbie"])
        self.assertEqual(client.post("/accounts/logout/").status_code, 403)


@override_settings(LOGIN_RATE_LIMIT_PER_USERNAME=3, LOGIN_RATE_LIMIT_PER_IP=5, LOGIN_RATE_LIMIT_WINDOW_MINUTES=15)
class RateLimitTests(TestCase):
    """A04: подбор пароля ограничен; ограничение не раскрывает существование логина."""

    @classmethod
    def setUpTestData(cls):
        cls.w = build_world()

    def test_lock_after_failed_attempts_even_with_correct_password(self):
        client = Client()
        for _ in range(3):
            login(client, "hr", "bad")
        response = login(client, "hr")  # верный пароль, но лимит исчерпан
        self.assertContains(response, "Слишком много неудачных попыток")
        self.assertNotIn(SESSION_KEY, client.session)

    def test_lock_applies_to_unknown_usernames(self):
        client = Client()
        for _ in range(3):
            login(client, "ghost", "bad")
        self.assertContains(login(client, "ghost", "bad"), "Слишком много неудачных попыток")

    def test_ip_limit_across_usernames(self):
        client = Client()
        for i in range(5):
            login(client, f"user{i}", "bad")
        response = login(client, "mentor")
        self.assertContains(response, "Слишком много неудачных попыток")

    def test_attempts_logged_without_password(self):
        login(Client(), "hr", "secret-guess-123")
        attempt = LoginAttempt.objects.get(username="hr")
        self.assertFalse(attempt.succeeded)
        self.assertNotIn("secret", str(attempt.__dict__))

    def test_old_attempts_do_not_block(self):
        from datetime import timedelta

        from django.utils import timezone
        old = timezone.now() - timedelta(minutes=30)
        for _ in range(5):
            LoginAttempt.objects.create(username="hr", ip_address="127.0.0.1", created_at=old)
        response = login(Client(), "hr")
        self.assertRedirects(response, "/", fetch_redirect_response=False)
