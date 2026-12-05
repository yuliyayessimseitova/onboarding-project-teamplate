"""Этап 09: анкеты (A24), увольнение в период адаптации и exit-токен (A25)."""
import datetime as dt

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import Client, TestCase, override_settings

from apps.accounts.models import Employee, EmploymentEpisode, RoleAssignment
from apps.agent import clock, worker
from apps.agent.models import Event, Job, OutboxMessage
from apps.assistant.models import HelpRequest
from apps.learning import gamification
from apps.plans.models import IndividualPlan, PlanTask
from apps.preboarding.tests.test_preboarding import NovaMixin
from apps.surveys import services
from apps.surveys.models import Completion, Invitation, Kind, Response, Termination

User = get_user_model()


class Base(NovaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.u = {n: User.objects.get(username=n) for n in ("newbie.sales", "manager.sales", "manager.it",
                                                            "newbie.it", "mentor.sales")}
        self.episode = EmploymentEpisode.objects.get(employee__user=self.u["newbie.sales"])

    def c(self, name):
        client = Client()
        client.force_login(self.u[name])
        return client

    def pulse(self, day=3):
        return Invitation.objects.get(episode=self.episode, kind=Kind.PULSE, day=day)


class ScheduleTests(Base):
    def test_pulse_schedule_unique_and_last_day_is_final(self):
        jobs = Job.objects.filter(type="survey_open", idempotency_key__startswith=f"survey:{self.episode.pk}:")
        self.assertEqual(jobs.count(), 6)
        self.assertEqual(sorted(j.payload["day"] for j in jobs), [3, 7, 14, 30, 60, 90])
        self.assertEqual({j.payload["kind"] for j in jobs if j.payload["day"] == 90}, {"final"})
        self.assertEqual(services.schedule_for_episode(self.episode), 0)  # повтор — без дублей
        # Выход 2 дня назад → сегодня день 3: пульс уже открыт seed'ом, повтор job не дублирует.
        _inv, created = services.open_invitation(self.episode, Kind.PULSE, 3)
        self.assertFalse(created)
        self.assertEqual(Invitation.objects.filter(episode=self.episode).count(), 1)

    @override_settings(SURVEY_PULSE_DAYS="5,20")
    def test_configurable_days(self):
        self.assertEqual(services.pulse_days(), [5, 20])
        self.assertEqual(services.final_day(), 20)

    def test_worker_opens_on_day_and_one_notification(self):
        clock.advance(self.org, dt.timedelta(days=5))  # день 8 → открывается пульс дня 7
        worker.run_once(self.org)
        self.assertTrue(Invitation.objects.filter(episode=self.episode, kind=Kind.PULSE, day=7).exists())
        worker.run_once(self.org)
        inv7 = self.pulse(7)
        self.assertEqual(OutboxMessage.objects.filter(idempotency_key__startswith=f"survey:{self.episode.pk}:mail:"
                                                      f"{inv7.pk}").count(), 1)

    def test_expiry_closes_without_reminder(self):
        inv = self.pulse()
        clock.advance(self.org, dt.timedelta(days=9))
        worker.run_once(self.org)
        inv.refresh_from_db()
        self.assertEqual(inv.status, Invitation.Status.EXPIRED)
        mails = OutboxMessage.objects.filter(kind="survey_invite", idempotency_key__contains=str(inv.pk))
        self.assertLessEqual(mails.count(), 1)
        with self.assertRaises(services.SurveyError):
            services.submit(inv, {"expectations": "4"})


class AnswerTests(Base):
    def test_skip_na_prefer_not_and_no_resubmit(self):
        inv = self.pulse()
        ec = self.c("newbie.sales")
        self.assertContains(ec.get(f"/my/surveys/{inv.pk}/"), "Кто увидит ответы")
        ec.post(f"/my/surveys/{inv.pk}/", {"action": "submit", "expectations": "4", "equipment": "na",
                                           "mentor_help": "prefer_not", "blockers": "Жду доступ к CRM-DEMO"})
        response = Response.objects.get(invitation=inv)
        self.assertEqual(response.answers["expectations"], 4)
        self.assertEqual(response.answers["equipment"], "na")
        self.assertEqual(response.answers["mentor_help"], "prefer_not")
        self.assertIsNone(response.answers["pace"])  # пропуск ≠ низкая оценка
        ec.post(f"/my/surveys/{inv.pk}/", {"action": "submit", "expectations": "1"})
        self.assertEqual(Response.objects.filter(invitation=inv).count(), 1)
        response.refresh_from_db()
        self.assertEqual(response.answers["expectations"], 4)

    def test_invalid_values_rejected(self):
        inv = self.pulse()
        for bad in ({"expectations": "7"}, {"expectations": "0"}, {"pace": "<script>"}):
            with self.assertRaises(services.SurveyError):
                services.submit(inv, bad)
        self.assertFalse(Response.objects.filter(invitation=inv).exists())

    def test_decline_closes(self):
        inv = self.pulse()
        self.c("newbie.sales").post(f"/my/surveys/{inv.pk}/", {"action": "decline"})
        inv.refresh_from_db()
        self.assertEqual(inv.status, Invitation.Status.DECLINED)
        self.assertFalse(Response.objects.filter(invitation=inv).exists())

    def test_other_employee_cannot_open(self):
        inv = self.pulse()
        self.assertEqual(self.c("newbie.it").get(f"/my/surveys/{inv.pk}/").status_code, 404)
        self.assertEqual(self.c("manager.sales").get(f"/my/surveys/{inv.pk}/").status_code, 403)


class ConfidentialityTests(Base):
    """A24: ответы видит уполномоченный HR, менеджер не видит тексты; один запрос итоговой."""

    def setUp(self):
        super().setUp()
        self.inv = self.pulse()
        services.submit(self.inv, {"expectations": "3", "blockers": "СЕКРЕТНЫЙ-ТЕКСТ-НОВИЧКА"},
                        contact_request=True)

    def test_hr_with_permission_reads_and_view_is_logged(self):
        page = self.client.get(f"/hr/surveys/responses/{self.inv.pk}/")
        self.assertContains(page, "СЕКРЕТНЫЙ-ТЕКСТ-НОВИЧКА")
        from apps.agent.models import ActivityLog

        self.assertTrue(ActivityLog.objects.filter(kind="survey_response_viewed", actor=self.hr).exists())
        self.assertContains(self.client.get("/hr/surveys/"), "просит связаться")

    def test_hr_without_permission_denied(self):
        self.hr.user_permissions.clear()
        hr = User.objects.get(pk=self.hr.pk)
        client = Client()
        client.force_login(hr)
        self.assertEqual(client.get(f"/hr/surveys/responses/{self.inv.pk}/").status_code, 403)
        page = client.get("/hr/surveys/")
        self.assertNotContains(page, "СЕКРЕТНЫЙ-ТЕКСТ-НОВИЧКА")
        self.assertContains(page, "Итоги скрыты")

    def test_manager_sees_only_aggregate(self):
        mc = self.c("manager.sales")
        self.assertEqual(mc.get(f"/hr/surveys/responses/{self.inv.pk}/").status_code, 403)
        self.assertEqual(mc.get("/hr/surveys/").status_code, 403)
        page = mc.get("/manager/surveys/")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "СЕКРЕТНЫЙ-ТЕКСТ-НОВИЧКА")
        self.assertContains(page, "Итоги скрыты")  # 1 ответ < порога 5
        with override_settings(SURVEY_MIN_GROUP=1):
            page = mc.get("/manager/surveys/")
        self.assertContains(page, "<td>3,0</td>", html=False)
        self.assertNotContains(page, "СЕКРЕТНЫЙ-ТЕКСТ-НОВИЧКА")

    def test_other_manager_aggregate_is_empty(self):
        with override_settings(SURVEY_MIN_GROUP=1):
            page = self.c("manager.it").get("/manager/surveys/")
        self.assertContains(page, "Ответов пока нет")

    def test_final_once_early_completion_and_day90(self):
        mc = self.c("manager.sales")
        mc.post(f"/episodes/{self.episode.pk}/complete/", {"date": clock.today(self.org).isoformat(),
                                                           "comment": "Критерии достигнуты", "confirm": "on"})
        self.episode.refresh_from_db()
        self.assertEqual(self.episode.status, EmploymentEpisode.Status.COMPLETED)
        self.assertTrue(Completion.objects.get(episode=self.episode).early)
        self.assertEqual(Invitation.objects.filter(episode=self.episode, kind=Kind.FINAL).count(), 1)
        # Задание дня 90 отменено, а даже прямой вызов не создаёт второй итоговой.
        services.open_invitation(self.episode, Kind.FINAL, 90)
        self.assertEqual(Invitation.objects.filter(episode=self.episode, kind=Kind.FINAL).count(), 1)
        self.assertFalse(Job.objects.filter(type="survey_open", status=Event.Status.PENDING,
                                            idempotency_key__startswith=f"survey:{self.episode.pk}:").exists())
        self.assertFalse(PlanTask.objects.filter(plan__episode=self.episode, status="planned").exists())
        # Итоговая с N/A и «самостоятельно выполнять задачи».
        final = Invitation.objects.get(episode=self.episode, kind=Kind.FINAL)
        self.c("newbie.sales").post(f"/my/surveys/{final.pk}/", {
            "action": "submit", "first_day": "5", "portal_useful": "na", "can_work_independently": "yes"})
        answers = Response.objects.get(invitation=final).answers
        self.assertEqual((answers["first_day"], answers["portal_useful"], answers["can_work_independently"]),
                         (5, "na", "yes"))
        # Повторное завершение — ошибка, без дублей.
        with self.assertRaises(services.SurveyError):
            services.complete(self.episode, self.u["manager.sales"], clock.today(self.org))

    def test_foreign_manager_cannot_complete(self):
        r = self.c("manager.it").post(f"/episodes/{self.episode.pk}/complete/",
                                      {"date": clock.today(self.org).isoformat(), "confirm": "on"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.c("mentor.sales").post(f"/episodes/{self.episode.pk}/complete/", {}).status_code, 403)


class TerminationTests(Base):
    """A25: увольнение до 90 дня."""

    def setUp(self):
        super().setUp()
        self.user = self.u["newbie.sales"]
        self.session_client = Client()
        self.session_client.force_login(self.user)
        HelpRequest.objects.create(org=self.org, author=self.user, question="Где взять пропуск?")

    def terminate(self, client=None):
        client = client or self.client
        return client.post(f"/hr/episodes/{self.episode.pk}/terminate/", {
            "date": clock.today(self.org).isoformat(), "reason": "own_wish", "voluntary": "voluntary",
            "note": "", "confirm": "on"})

    def token_from_mail(self):
        message = OutboxMessage.objects.get(kind=services.EXIT_MAIL_KIND)
        return message.body.split("/exit/")[1].split("/")[0], message

    def test_access_sessions_jobs_stopped(self):
        pending_before = Job.objects.filter(status=Event.Status.PENDING,
                                            idempotency_key__startswith=f"survey:{self.episode.pk}:").count()
        self.assertGreater(pending_before, 0)
        r = self.terminate()
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.url, f"/hr/episodes/{self.episode.pk}/offboarded/")
        # Почта в демо выключена → честно пишем «не отправлено», а не «отправлена».
        self.assertContains(self.client.get(r.url), "Письмо со ссылкой на анкету: не отправлено")
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertFalse(any(s.get_decoded().get("_auth_user_id") == str(self.user.pk)
                             for s in Session.objects.all()))
        self.assertEqual(self.session_client.get("/me/").status_code, 302)  # сессия закрыта → на вход
        self.assertFalse(RoleAssignment.objects.filter(RoleAssignment.active_q(clock.today(self.org) +
                                                                              dt.timedelta(days=1)),
                                                       user=self.user).exists())
        # Будущие задания анкет остановлены (кроме срока exit-анкеты).
        exit_inv = Invitation.objects.get(episode=self.episode, kind=Kind.EXIT)
        pending = Job.objects.filter(status=Event.Status.PENDING,
                                     idempotency_key__startswith=f"survey:{self.episode.pk}:")
        self.assertEqual([j.idempotency_key for j in pending], [f"survey:{self.episode.pk}:expire:{exit_inv.pk}"])
        self.assertEqual(self.pulse().status, Invitation.Status.CANCELLED)
        self.assertFalse(PlanTask.objects.filter(plan__episode=self.episode,
                                                 status__in=["planned", "in_progress", "submitted"]).exists())
        self.assertEqual(IndividualPlan.objects.get(episode=self.episode).status, "closed")
        self.assertEqual(HelpRequest.objects.get(author=self.user).status, "closed")
        self.assertFalse(gamification.award(self.episode, "after-termination", 10, "test"))
        # Контрольный проход worker'а по событию не трогает exit-письмо и срок exit-анкеты.
        worker.run_once(self.org)
        self.assertEqual(Event.objects.get(type="employment_ended").status, Event.Status.SUCCEEDED)
        self.assertTrue(pending.exists())
        _token, message = self.token_from_mail()
        self.assertNotEqual(message.state, OutboxMessage.State.CANCELLED)
        # Официальная причина отдельно от ответа.
        self.assertEqual(Termination.objects.get(episode=self.episode).reason, "own_wish")

    def test_repeat_does_not_duplicate(self):
        self.terminate()
        r = self.terminate()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Termination.objects.filter(episode=self.episode).count(), 1)
        self.assertEqual(Invitation.objects.filter(episode=self.episode, kind=Kind.EXIT).count(), 1)
        self.assertEqual(OutboxMessage.objects.filter(kind=services.EXIT_MAIL_KIND).count(), 1)
        self.assertEqual(Event.objects.filter(type="employment_ended").count(), 1)

    def test_exit_token_one_time(self):
        self.terminate()
        token, _m = self.token_from_mail()
        inv = Invitation.objects.get(episode=self.episode, kind=Kind.EXIT)
        self.assertNotIn(token, inv.token_hash)
        self.assertEqual(inv.token_hash, services.hash_token(token))
        anon = Client()
        self.assertContains(anon.get(f"/exit/{token}/"), "Анкета при уходе")
        anon.post(f"/exit/{token}/", {"action": "submit", "reasons": ["workload", "support"],
                                      "primary_reason": "workload", "change": "Больше практики"})
        again = anon.post(f"/exit/{token}/", {"action": "submit", "reasons": ["pay"]})
        self.assertEqual(again.status_code, 410)
        self.assertEqual(Response.objects.filter(invitation=inv).count(), 1)
        self.assertEqual(Response.objects.get(invitation=inv).answers["reasons"], ["support", "workload"])
        self.assertEqual(anon.get("/exit/not-a-real-token-123456/").status_code, 404)
        summary = services.exit_summary(self.org)
        self.assertEqual(summary["official"], [("по собственному желанию", 1)])
        self.assertEqual(len(summary["reported"]), 2)

    def test_exit_token_expires(self):
        self.terminate()
        token, _m = self.token_from_mail()
        clock.advance(self.org, dt.timedelta(days=15))
        r = Client().get(f"/exit/{token}/")
        self.assertEqual(r.status_code, 410)
        self.assertEqual(Invitation.objects.get(episode=self.episode, kind=Kind.EXIT).status, "expired")

    def test_exit_link_masked_for_hr_and_shown_once(self):
        r = self.terminate()
        token, message = self.token_from_mail()
        page = self.client.get(r.url)
        self.assertContains(page, token)
        self.assertNotContains(self.client.get(r.url), token)  # второй раз не показывается
        detail = self.client.get(f"/hr/automation/outbox/{message.pk}/")
        self.assertNotContains(detail, token)

    def test_only_hr_can_terminate(self):
        r = self.terminate(self.c("manager.sales"))
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Termination.objects.exists())

    def test_rules(self):
        today = clock.today(self.org)
        with self.assertRaises(services.SurveyError):
            services.terminate(self.episode, self.hr, today + dt.timedelta(days=1), "own_wish", "voluntary")
        it = EmploymentEpisode.objects.get(employee__user=self.u["newbie.it"])
        with self.assertRaises(services.SurveyError):  # до выхода — это отказ от выхода, не увольнение
            services.terminate(it, self.hr, today, "own_wish", "voluntary")
        self.assertTrue(Employee.objects.get(user=self.u["newbie.it"]).user.is_active)

    def test_date_field_prefilled_in_iso(self):
        # Поле type=date понимает только ГГГГ-ММ-ДД; локальный формат дал бы пустое поле.
        page = self.client.get(f"/hr/episodes/{self.episode.pk}/terminate/")
        self.assertContains(page, f'value="{clock.today(self.org).isoformat()}"')
        page = self.client.get(f"/episodes/{self.episode.pk}/complete/")
        self.assertContains(page, f'value="{clock.today(self.org).isoformat()}"')
