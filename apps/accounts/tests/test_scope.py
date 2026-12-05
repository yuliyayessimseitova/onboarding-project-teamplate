"""A02–A04: объектная область доступа, изоляция организаций, подмена role/org."""
from datetime import timedelta

from django.test import Client, TestCase
from django.utils import timezone

from apps.accounts import policies
from apps.accounts.models import RoleAssignment

from .factories import build_world, make_user

Role = RoleAssignment.Role


class ScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = build_world()

    def client_for(self, key):
        client = Client()
        client.force_login(self.w[key])
        return client

    def person_url(self, key):
        return f"/people/{self.w[key].pk}/"

    def api_url(self, key):
        return f"/api/people/{self.w[key].pk}/"

    # --- A02: новичок ---
    def test_employee_cannot_open_hr_sections(self):
        client = self.client_for("newbie")
        for path in ("/hr/", "/hr/people/", "/manager/", "/mentor/", "/tech/"):
            self.assertEqual(client.get(path).status_code, 403, path)
        page = client.get("/me/")
        self.assertNotContains(page, 'href="/hr/')
        self.assertNotContains(page, "HR: управление адаптацией")

    def test_employee_sees_only_own_card_page_and_api(self):
        client = self.client_for("newbie")
        self.assertEqual(client.get(self.person_url("newbie_emp")).status_code, 200)
        self.assertEqual(client.get(self.api_url("newbie_emp")).status_code, 200)
        for other in ("newbie2_emp", "manager_emp", "hr_emp", "newbie_b_emp"):
            self.assertEqual(client.get(self.person_url(other)).status_code, 404, other)
            response = client.get(self.api_url(other))
            self.assertEqual(response.status_code, 404, other)
            self.assertEqual(response.json(), {"error": "not_found"})

    def test_nonexistent_id_same_as_foreign(self):
        client = self.client_for("newbie")
        r = client.get("/people/00000000-0000-0000-0000-000000000000/")
        self.assertEqual(r.status_code, 404)

    def test_api_requires_authentication(self):
        response = Client().get(self.api_url("newbie_emp"))
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("Новиков", response.content.decode())

    # --- A03: руководитель / наставник ---
    def test_manager_sees_only_own_team(self):
        client = self.client_for("manager")
        page = client.get("/manager/")
        self.assertContains(page, "Новиков Тимур")
        self.assertNotContains(page, "Другова")
        self.assertEqual(client.get(self.person_url("newbie_emp")).status_code, 200)
        self.assertEqual(client.get(self.person_url("newbie2_emp")).status_code, 404)
        self.assertEqual(client.get(self.api_url("newbie2_emp")).status_code, 404)

    def test_mentor_sees_only_mentees(self):
        client = self.client_for("mentor")
        self.assertContains(client.get("/mentor/"), "Новиков Тимур")
        self.assertEqual(client.get(self.person_url("newbie_emp")).status_code, 200)
        for other in ("newbie2_emp", "manager_emp", "newbie_b_emp"):
            self.assertEqual(client.get(self.person_url(other)).status_code, 404, other)

    def test_expired_role_assignment_revokes_access(self):
        RoleAssignment.objects.filter(user=self.w["manager"]).update(
            effective_from=timezone.localdate() - timedelta(days=30),
            effective_to=timezone.localdate() - timedelta(days=1),
        )
        client = self.client_for("manager")
        self.assertEqual(client.get("/manager/").status_code, 403)
        self.assertEqual(client.get(self.person_url("newbie_emp")).status_code, 404)

    def test_future_role_assignment_not_yet_active(self):
        user, _ = make_user("future_hr", Role.HR, self.w["org_a"], {"last_name": "Будущая", "first_name": "Ева"},
                            effective_from=timezone.localdate() + timedelta(days=3))
        client = Client()
        client.force_login(user)
        self.assertEqual(client.get("/hr/").status_code, 403)

    # --- изоляция организаций ---
    def test_hr_isolated_by_org(self):
        client = self.client_for("hr")
        self.assertEqual(client.get(self.person_url("newbie_emp")).status_code, 200)
        self.assertEqual(client.get(self.person_url("newbie_b_emp")).status_code, 404)
        page = client.get("/hr/people/")
        self.assertContains(page, "Новиков")
        self.assertNotContains(page, "Бэшкин")
        client_b = self.client_for("hr_b")
        self.assertEqual(client_b.get(self.person_url("newbie_emp")).status_code, 404)

    def test_manager_link_to_other_org_episode_has_no_effect(self):
        # Даже если эпизод чужой организации указывает на руководителя из org A,
        # роль руководителя действует только в своей организации.
        ep_b = self.w["ep_b"]
        ep_b.manager = self.w["manager_emp"]
        ep_b.save()  # прямое сохранение в обход clean() — моделируем ошибку данных
        client = self.client_for("manager")
        self.assertEqual(client.get(self.person_url("newbie_b_emp")).status_code, 404)

    def test_episode_clean_rejects_cross_org_links(self):
        from django.core.exceptions import ValidationError
        ep = self.w["ep_b"]
        ep.manager = self.w["manager_emp"]
        with self.assertRaises(ValidationError):
            ep.full_clean()

    # --- A04: подмена role/org в запросе ---
    def test_role_and_org_in_request_are_ignored(self):
        client = self.client_for("newbie")
        self.assertEqual(client.get("/hr/?role=hr&org=" + str(self.w["org_a"].pk)).status_code, 403)
        response = client.post("/profile/", {"language": "en", "role": "hr", "org": str(self.w["org_b"].pk),
                                             "is_staff": "1", "is_superuser": "1"})
        self.assertEqual(response.status_code, 302)
        user = self.w["newbie"].__class__.objects.get(pk=self.w["newbie"].pk)
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertEqual(set(RoleAssignment.objects.filter(user=user).values_list("role", flat=True)), {"employee"})
        self.assertEqual(client.get("/hr/").status_code, 403)

    # --- технический администратор ---
    def test_technical_admin_has_no_hr_data(self):
        client = self.client_for("tech")
        self.assertRedirects(client.get("/"), "/tech/")
        self.assertEqual(client.get("/tech/").status_code, 200)
        for path in ("/hr/", "/hr/people/", self.person_url("newbie_emp"), self.api_url("newbie_emp")):
            self.assertIn(client.get(path).status_code, (403, 404), path)
        self.assertNotContains(client.get("/tech/"), "Новиков")

    def test_other_roles_cannot_open_tech(self):
        for key in ("hr", "manager", "mentor", "newbie"):
            self.assertEqual(self.client_for(key).get("/tech/").status_code, 403, key)

    def test_policy_functions_default_deny(self):
        access = policies.get_access(self.w["tech"])
        self.assertEqual(policies.visible_episodes(access).count(), 0)
        self.assertEqual(policies.visible_employees(access).count(), 0)
        from django.contrib.auth.models import AnonymousUser
        anon = policies.get_access(AnonymousUser())
        self.assertEqual(policies.visible_employees(anon).count(), 0)
