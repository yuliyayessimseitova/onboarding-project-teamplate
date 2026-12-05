"""Мини-LMS и геймификация: A16 (обязательная безопасность), A17 (урок, тест, кейс, практика, повтор), доступы."""
import datetime as dt

from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.test import Client, TestCase

from apps.accounts.models import Employee, EmploymentEpisode
from apps.learning import gamification, progress, services
from apps.learning.models import Assignment, LearningModule, ModuleVersion, PracticeSubmission, StepView, XPEvent
from apps.preboarding.tests.test_preboarding import NovaMixin

User = get_user_model()
INFOSEC_OK = {"a": "2", "b": "2", "c": "2"}


class LmsBase(NovaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.newbie = User.objects.get(username="newbie.sales")
        self.mentor_user = User.objects.get(username="mentor.sales")
        self.manager_user = User.objects.get(username="manager.sales")
        self.episode = EmploymentEpisode.objects.get(employee__user=self.newbie)
        self.ec = Client()
        self.ec.force_login(self.newbie)

    def a(self, code):
        return Assignment.objects.get(episode=self.episode, module__code=code)

    def module(self, code):
        return LearningModule.objects.get(org=self.org, code=code)

    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c


class LessonQuizTests(LmsBase):
    """A17: просмотр ≠ освоение, оценка по ключу, повторный клик, ключ не в браузере."""

    def test_view_is_not_mastery_and_repeat_click_idempotent(self):
        a = self.a("infosec")
        self.ec.post(f"/me/learning/{a.pk}/view/t1/")
        self.ec.post(f"/me/learning/{a.pk}/view/t1/")
        self.assertEqual(StepView.objects.filter(assignment=a, step_key="t1").count(), 1)
        p = progress.compute(a)
        self.assertNotEqual(p.state, "completed")  # тест не сдан
        self.assertEqual(p.percent, 50)
        with self.assertRaises(services.LearningError):
            services.mark_viewed(a, "q1")  # тест «просмотром» не засчитывается

    def test_quiz_scored_by_key_and_passed_once(self):
        a = self.a("infosec")
        before = a.attempts.count()  # в демо одна неудачная попытка
        r = self.ec.post(f"/me/learning/{a.pk}/quiz/q1/", {"q-a": "2", "q-b": "1", "q-c": "2"})
        self.assertEqual(r.status_code, 302)
        last = a.attempts.first()
        self.assertEqual((last.correct, last.total, last.score, last.passed), (2, 3, 67, False))
        self.ec.post(f"/me/learning/{a.pk}/quiz/q1/", {f"q-{k}": v for k, v in INFOSEC_OK.items()})
        self.assertTrue(a.attempts.first().passed)
        self.assertEqual(progress.compute(a).state, "completed")
        xp = gamification.total(self.episode)
        self.ec.post(f"/me/learning/{a.pk}/quiz/q1/", {f"q-{k}": v for k, v in INFOSEC_OK.items()})
        self.ec.post(f"/me/learning/{a.pk}/view/t1/")
        self.assertEqual(a.attempts.count(), before + 2)  # после сдачи новые попытки не принимаются
        self.assertEqual(gamification.total(self.episode), xp)  # XP не удваивается
        self.assertEqual(XPEvent.objects.filter(episode=self.episode, key="module:infosec").count(), 1)

    def test_answer_key_not_sent_to_browser(self):
        a = self.a("company")
        a.attempts.all().delete()
        html = self.ec.get(f"/me/learning/{a.pk}/").content.decode()
        self.assertIn('name="q-a"', html)
        self.assertNotIn('"answer"', html)
        self.assertNotIn("✓", html)

    def test_incomplete_answers_and_foreign_options_rejected(self):
        a = self.a("infosec")
        with self.assertRaises(services.LearningError):
            services.submit_attempt(a, "q1", {"a": "2"})
        with self.assertRaises(services.LearningError):
            services.submit_attempt(a, "q1", {"a": "9", "b": "2", "c": "2"})

    def test_exhausted_attempts_assign_remedial_then_recheck(self):
        a = self.a("infosec")
        while progress.compute(a).steps[1].attempts_left:
            services.submit_attempt(a, "q1", {"a": "1", "b": "1", "c": "1"})
        with self.assertRaises(services.LearningError):
            services.submit_attempt(a, "q1", INFOSEC_OK)
        remedial = self.a("infosec-refresher")
        self.assertEqual(remedial.source, "remedial")
        services.mark_viewed(remedial, "t1")
        services.submit_attempt(remedial, "q1", {"a": "1"})
        self.assertTrue(progress.compute(remedial).completed)
        self.assertGreater(progress.compute(a).steps[1].attempts_left, 0)  # повторная проверка
        services.submit_attempt(a, "q1", INFOSEC_OK)
        self.assertTrue(progress.compute(a).completed)

    def test_case_explanations_after_attempt(self):
        a = self.a("sales-deal")
        html = self.ec.get(f"/me/learning/{a.pk}/").content.decode()
        self.assertIn("Условия вне справочника согласует руководитель", html)

    def test_status_recomputed_from_db(self):
        a = self.a("company")
        self.assertTrue(progress.compute(a).completed)
        StepView.objects.filter(assignment=a, step_key="v1").delete()
        self.assertEqual(progress.compute(a).state, "in_progress")


class PracticeTests(LmsBase):
    """A17: практика подтверждается человеком; XP за подтверждённое, один раз."""

    def test_review_flow(self):
        a = self.a("sales-deal")
        sub = a.submissions.get()
        self.assertEqual(progress.compute(a).state, "review")
        with self.assertRaises(services.LearningError):
            services.submit_practice(a, "p1", "Повторная отправка той же работы, длинный текст")
        with self.assertRaises(PermissionError):
            services.review_practice(sub, self.manager_user, True)  # проверяет наставник
        with self.assertRaises(PermissionError):
            services.review_practice(sub, self.newbie, True)
        mc = self.client_for(self.mentor_user)
        page = mc.get("/team/practice/")
        self.assertContains(page, "Касымов")
        r = mc.post(f"/team/practice/{sub.pk}/", {"decision": "reject", "comment": ""})
        sub.refresh_from_db()
        self.assertEqual(sub.status, "submitted")  # без комментария вернуть нельзя
        mc.post(f"/team/practice/{sub.pk}/", {"decision": "approve"})
        sub.refresh_from_db()
        self.assertEqual((sub.status, sub.reviewer), ("approved", self.mentor_user))
        self.assertTrue(progress.compute(a).completed)
        self.assertTrue(self.episode.badges.filter(code="first_practice").exists())
        xp = gamification.total(self.episode)
        services.after(a)
        services.after(a)
        self.assertEqual(gamification.total(self.episode), xp)
        self.assertEqual(r.status_code, 302)

    def test_other_mentor_cannot_see_or_review(self):
        sub = PracticeSubmission.objects.get(assignment__episode=self.episode)
        it_manager = User.objects.get(username="manager.it")
        c = self.client_for(it_manager)
        self.assertNotContains(c.get("/team/practice/"), "Касымов")
        self.assertEqual(c.post(f"/team/practice/{sub.pk}/", {"decision": "approve"}).status_code, 404)
        self.assertEqual(self.ec.get("/team/practice/").status_code, 403)

    def test_rejected_can_be_resubmitted(self):
        a = self.a("sales-deal")
        sub = a.submissions.get()
        services.review_practice(sub, self.mentor_user, False, "Добавьте этап согласования")
        services.submit_practice(a, "p1", "Дополнил описание: этап согласования условий с руководителем.")
        self.assertEqual(a.submissions.count(), 2)
        self.assertEqual(progress.compute(a).state, "review")


class MandatoryAndPrereqTests(LmsBase):
    """A16: обязательная безопасность не обходится; пропуск запрещён правилами."""

    def test_prerequisite_locks_until_safety_completed(self):
        safety, _ = services.assign(self.episode, self.module("production-safety"))
        ops, _ = services.assign(self.episode, self.module("production-operations"))
        self.assertEqual(progress.compute(ops).state, "locked")
        with self.assertRaises(services.LearningError):
            services.mark_viewed(ops, "t1")
        self.assertEqual(self.ec.get(f"/me/learning/{ops.pk}/").status_code, 200)
        services.mark_viewed(safety, "t1")
        services.submit_attempt(safety, "q1", {"a": "2", "b": "2"})
        self.assertEqual(progress.compute(ops).state, "locked")  # практика ещё не подтверждена
        services.submit_practice(safety, "p1", "Подготовил рабочее место под наблюдением мастера, проверил СИЗ.")
        sub = safety.submissions.get()
        services.review_practice(sub, self.manager_user, True)
        self.assertNotEqual(progress.compute(ops).state, "locked")

    def test_waiver_rules(self):
        infosec = self.a("infosec")
        with self.assertRaises(services.LearningError):
            services.waive(infosec, self.hr, "Опыт работы")  # пропуск запрещён правилами
        sales = self.a("sales-deal")
        with self.assertRaises(services.LearningError):
            services.waive(sales, self.hr, "")
        services.waive(sales, self.hr, "Прошёл аналогичный курс у прошлого работодателя")
        self.assertEqual(progress.compute(sales).state, "waived")
        r = self.client.post(f"/hr/learning/people/{self.episode.pk}/", {"action": "waive", "assignment":
                                                                        str(infosec.pk), "reason": "x"})
        self.assertEqual(r.status_code, 302)
        infosec.refresh_from_db()
        self.assertIsNone(infosec.waived_at)

    def test_no_assignments_after_termination(self):
        self.episode.status = EmploymentEpisode.Status.TERMINATED
        self.episode.save()
        with self.assertRaises(services.LearningError):
            services.assign(self.episode, self.module("it-tickets"))
        with self.assertRaises(services.LearningError):
            services.mark_viewed(self.a("infosec"), "t1")

    def test_plan_activation_assigns_role_modules(self):
        from apps.plans import services as plans
        from apps.plans.models import PlanTemplate
        from apps.preboarding import services as pb
        from apps.agent import clock, worker

        case = self.make_case(days=1, email="lms.new@example.com")
        worker.run_once(self.org)
        plan = case.episode.plan
        plans.create_from_template(plan, PlanTemplate.objects.get(org=self.org, code="tpl-sales-manager"), self.hr)
        plan.refresh_from_db()
        plans.submit(plan, self.hr, plan.lock_version)
        plan.refresh_from_db()
        plans.approve(plan, self.manager_user, plan.current_version.number, plan.lock_version)
        clock.advance(self.org, dt.timedelta(days=1))
        pb.confirm_actual_start(case, clock.today(self.org), self.hr)
        worker.run_once(self.org)
        codes = set(Assignment.objects.filter(episode=case.episode).values_list("module__code", flat=True))
        self.assertEqual(codes, {"company", "infosec", "sales-deal"})  # микроурок — только после теста


class VersionTests(LmsBase):
    def test_draft_version_needs_hr_approval_and_keeps_started(self):
        module = self.module("it-tickets")
        self.assertEqual(module.approved_version.number, 1)
        draft = module.versions.get(number=2)
        it_episode = EmploymentEpisode.objects.get(employee__user__username="newbie.it")
        it_episode.status = EmploymentEpisode.Status.ONBOARDING
        it_episode.save()
        old, _ = services.assign(it_episode, module)
        self.assertEqual(old.version.number, 1)
        r = self.ec.post(f"/hr/learning/modules/{module.pk}/", {"number": 2, "decision": "approve"})
        self.assertEqual(r.status_code, 403)
        self.client.post(f"/hr/learning/modules/{module.pk}/", {"number": 2, "decision": "approve"})
        draft.refresh_from_db()
        self.assertEqual(draft.status, "approved")
        self.assertEqual(module.versions.get(number=1).status, "superseded")
        old.refresh_from_db()
        self.assertEqual(old.version.number, 1)  # начатое назначение продолжает свою версию
        new, _ = services.assign(self.episode, module)
        self.assertEqual(new.version.number, 2)

    def test_module_without_approved_version_cannot_be_assigned(self):
        m = LearningModule.objects.create(org=self.org, code="empty")
        ModuleVersion.objects.create(module=m, number=1, content={"ru": {"title": "x", "steps": []}})
        with self.assertRaises(services.LearningError):
            services.assign(self.episode, m)


class UiTests(LmsBase):
    def test_pages_render_and_no_rating(self):
        for url in ("/me/learning/", "/me/calendar/", "/me/"):
            r = self.ec.get(url)
            self.assertEqual(r.status_code, 200, url)
            text = r.content.decode().lower()
            self.assertNotIn("рейтинг", text)
            self.assertNotIn("leaderboard", text)
        home = self.ec.get("/me/").content.decode()
        self.assertIn("Миссия дня", home)
        self.assertIn("XP", home)
        for url in ("/hr/learning/", "/hr/learning/people/"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("рейтинг", r.content.decode().lower())
        self.assertNotContains(self.client.get("/hr/learning/people/"), " XP")  # без сравнения по XP

    def test_draft_translation_marked_and_original_available(self):
        a = self.a("company")
        self.ec.post("/profile/", {"language": "kk"})
        html = self.ec.get(f"/me/learning/{a.pk}/").content.decode()
        self.assertIn("NOVA Demo компаниясы", html)
        self.assertIn("?orig=1", html)
        orig = self.ec.get(f"/me/learning/{a.pk}/?orig=1").content.decode()
        self.assertIn("Компания NOVA Demo", orig)
        self.ec.post("/profile/", {"language": "ru"})

    def test_media_files_exist(self):
        for name in ("welcome.mp4", "welcome.webm", "welcome.ru.vtt", "welcome.kk.vtt", "welcome.en.vtt"):
            self.assertIsNotNone(finders.find(f"learning/{name}"), name)

    def test_foreign_assignment_hidden(self):
        other = Employee.objects.get(user__username="newbie.it")
        ep = EmploymentEpisode.objects.get(employee=other)
        ep.status = EmploymentEpisode.Status.ONBOARDING
        ep.save()
        foreign, _ = services.assign(ep, self.module("company"))
        self.assertEqual(self.ec.get(f"/me/learning/{foreign.pk}/").status_code, 404)
        self.assertEqual(self.ec.post(f"/me/learning/{foreign.pk}/view/t1/").status_code, 404)
        self.assertEqual(self.ec.get("/hr/learning/").status_code, 403)

    def test_seed_progress_and_xp_ledger(self):
        self.assertTrue(self.episode.badges.filter(code="first_quiz").exists())
        keys = list(XPEvent.objects.filter(episode=self.episode).values_list("key", flat=True))
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(gamification.award(self.episode, "test:x", 5, "t"))
        self.assertFalse(gamification.award(self.episode, "test:x", 5, "t"))
        self.assertEqual(gamification.level(0)["number"], 1)
        self.assertEqual(gamification.level(150)["number"], 3)
