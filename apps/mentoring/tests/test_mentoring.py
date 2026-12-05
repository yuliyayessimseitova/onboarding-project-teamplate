"""Этап 06: очереди, подтверждения, карта знакомств и встречи (A21), замещения (A20), доступ (A03)."""
import datetime as dt
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from apps.accounts.models import Employee, EmploymentEpisode
from apps.accounts.policies import get_access, visible_episodes
from apps.agent import clock, worker
from apps.agent.models import OrgSettings, OutboxMessage, TestRecipient
from apps.integrations import calendar
from apps.mentoring import absences, meetings as mt, network
from apps.mentoring.models import (Absence, Delegation, Meeting, NetworkContact, NetworkMap,
                                   SubstitutionRule)
from apps.plans import services as plans
from apps.plans.models import IndividualPlan
from apps.preboarding.tests.test_preboarding import NovaMixin

User = get_user_model()


class Base(NovaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.u = {n: User.objects.get(username=n) for n in ("newbie.sales", "mentor.sales", "manager.sales",
                                                            "manager.it", "newbie.it")}
        self.episode = EmploymentEpisode.objects.get(employee__user=self.u["newbie.sales"])
        self.plan = IndividualPlan.objects.get(episode=self.episode)
        self.mentor_emp = Employee.objects.get(user=self.u["mentor.sales"])
        self.manager_emp = Employee.objects.get(user=self.u["manager.sales"])

    def c(self, name):
        client = Client()
        client.force_login(self.u[name])
        return client

    def open_task(self, reviewer):
        return self.plan.tasks.filter(status="planned").exclude(data__evidence="none") \
            .filter(data__reviewer=reviewer).first()


class TaskConfirmationTests(Base):
    def test_submit_confirm_return_and_queue(self):
        task = self.open_task("mentor")
        ec = self.c("newbie.sales")
        ec.post(f"/plans/tasks/{task.pk}/submit/", {"text": "Сделал учебные звонки по чек-листу"})
        task.refresh_from_db()
        self.assertEqual(task.status, "submitted")
        page = self.c("mentor.sales").get("/mentor/")
        self.assertContains(page, "подтвердить результат")
        self.assertContains(page, "Сделал учебные звонки")
        with self.assertRaises(PermissionError):
            plans.confirm_task(task, self.u["manager.it"], True)
        with self.assertRaises(plans.PlanError):
            plans.confirm_task(task, self.u["mentor.sales"], False, "")
        plans.confirm_task(task, self.u["mentor.sales"], False, "Добавьте итог звонка")
        task.refresh_from_db()
        self.assertEqual((task.status, task.review_comment), ("in_progress", "Добавьте итог звонка"))
        ec.post(f"/plans/tasks/{task.pk}/submit/", {"text": "Добавил итоги звонков и договорённости"})
        r = self.c("mentor.sales").post(f"/plans/tasks/{task.pk}/confirm/", {"decision": "approve", "next": "/mentor/"})
        self.assertEqual(r.status_code, 302)
        task.refresh_from_db()
        self.assertEqual((task.status, task.confirmed_by), ("done", self.u["mentor.sales"]))
        self.assertTrue(self.episode.xp_events.filter(key=f"task:{task.pk}").exists())

    def test_employee_cannot_self_confirm_and_blockers(self):
        task = self.open_task("mentor")
        plans.submit_task(task, self.u["newbie.sales"], "Готово, всё сделано")
        with self.assertRaises(PermissionError):
            plans.confirm_task(task, self.u["newbie.sales"], True)
        other = self.plan.tasks.filter(status="planned").first()
        self.c("newbie.sales").post(f"/plans/tasks/{other.pk}/blocker/", {"text": "Нет доступа к учебной CRM"})
        other.refresh_from_db()
        self.assertEqual(other.blocker_text, "Нет доступа к учебной CRM")
        self.assertContains(self.c("manager.sales").get("/manager/"), "устранить блокер")
        with self.assertRaises(PermissionError):
            plans.resolve_blocker(other, self.u["manager.it"], "x")
        plans.resolve_blocker(other, self.u["manager.sales"], "Доступ выдан")
        other.refresh_from_db()
        self.assertEqual((other.blocker_text, other.blocker_resolution), ("", "Доступ выдан"))


class NetworkTests(Base):
    """A21: только релевантные встречи; факт встречи отдельно от записи."""

    def test_map_only_key_dependencies_are_meetings(self):
        nmap = NetworkMap.objects.get(episode=self.episode)
        meetings = nmap.contacts.filter(kind="meeting")
        self.assertEqual([c.contact.last_name for c in meetings], ["Литвинова"])  # ключевая зависимость
        self.assertFalse(meetings.filter(contact__in=[self.manager_emp, self.mentor_emp]).exists())
        self.assertTrue(nmap.contacts.filter(kind="card", department__code="it").exists())

    def test_employee_sees_only_approved_map(self):
        case = self.make_case(days=1, email="net.new@example.com")
        nmap, created = network.propose(case.episode)
        self.assertTrue(created)
        self.assertEqual(network.propose(case.episode)[1], False)  # идемпотентно
        with self.assertRaises(mt.MeetingError):
            mt.schedule(nmap.contacts.filter(kind="meeting").first(), self.u["manager.sales"])
        self.assertContains(self.c("newbie.sales").get("/me/network/"), "Счета и оплаты клиентов")

    def test_slot_avoids_weekend_absence_and_overlaps(self):
        nc = NetworkContact.objects.get(map__episode=self.episode, kind="meeting")
        Meeting.objects.filter(network_contact=nc).delete()
        tomorrow = clock.today(self.org) + dt.timedelta(days=1)
        Absence.objects.create(org=self.org, person=nc.contact, start_date=tomorrow,
                               end_date=tomorrow + dt.timedelta(days=2))
        start, checked = mt.suggest_slot(self.episode, nc.contact)
        self.assertFalse(checked)  # календарь не подключён — занятость не проверялась
        self.assertLess(start.weekday(), 5)
        self.assertGreater(start.date(), tomorrow + dt.timedelta(days=2))
        m = mt.schedule(nc, self.u["manager.sales"])
        self.assertEqual(m.calendar_state, "none")
        self.assertIn("EXTERNAL_SENDS_ENABLED", m.calendar_note)
        start2, _c = mt.suggest_slot(self.episode, nc.contact)
        self.assertGreaterEqual(start2, m.ends_at)  # без пересечений

    def test_calendar_record_is_not_a_held_meeting(self):
        m = Meeting.objects.get(episode=self.episode)
        self.assertEqual(mt.status(m), "awaiting")  # сотрудник подтвердил, коллега — нет
        contact_user = m.contact.user
        side = mt.side_for(m, self.u["manager.sales"])
        if contact_user is None:
            self.assertEqual(side, "contact")  # за коллегу без учётки подтверждает руководитель
        mt.confirm(m, self.u["manager.sales"], False, "")
        self.assertEqual(mt.status(m), "disputed")
        self.assertContains(self.c("manager.sales").get("/manager/"), "расхождение по встрече")
        with self.assertRaises(mt.MeetingError):
            mt.confirm(m, self.u["newbie.sales"], True, "повтор")

    def test_held_when_both_confirm_and_xp_once(self):
        nc = NetworkContact.objects.get(map__episode=self.episode, kind="meeting")
        m = Meeting.objects.get(network_contact=nc)
        mt.confirm(m, self.u["manager.sales"], True, "")
        self.assertEqual(mt.status(m), "held")
        self.assertEqual(self.episode.xp_events.filter(key=f"meeting:{m.pk}").count(), 1)

    def test_future_meeting_cannot_be_confirmed(self):
        nc = NetworkContact.objects.get(map__episode=self.episode, kind="meeting")
        Meeting.objects.filter(network_contact=nc).delete()
        m = mt.schedule(nc, self.u["manager.sales"])
        with self.assertRaises(mt.MeetingError):
            mt.confirm(m, self.u["newbie.sales"], True, "x")

    def test_quiz_awards_once(self):
        nmap = NetworkMap.objects.get(episode=self.episode)
        q = network.quiz(nmap)
        self.assertTrue(q)
        page = self.c("newbie.sales").get("/me/network/").content.decode()
        self.assertNotIn('"answer"', page)
        wrong = {x["key"]: next(o["key"] for o in x["options"] if o["key"] != x["answer"]) for x in q}
        self.assertFalse(network.grade_quiz(nmap, wrong)[2])
        right = {x["key"]: x["answer"] for x in q}
        self.c("newbie.sales").post("/me/network/", {"action": "quiz", **{f"q-{k}": v for k, v in right.items()}})
        network.grade_quiz(nmap, right)
        self.assertEqual(self.episode.xp_events.filter(key="network:quiz").count(), 1)

    def test_manager_network_page_access(self):
        self.assertEqual(self.c("manager.sales").get(f"/team/network/{self.episode.pk}/").status_code, 200)
        self.assertEqual(self.c("manager.it").get(f"/team/network/{self.episode.pk}/").status_code, 404)
        self.assertEqual(self.c("mentor.sales").post(f"/team/network/{self.episode.pk}/",
                                                     {"action": "approve"}).status_code, 404)


@override_settings(EXTERNAL_SENDS_ENABLED=True)
class CalendarTests(Base):
    def test_test_event_attendees_only_allowlist(self):
        OrgSettings.objects.update_or_create(org=self.org, defaults={"mail_mode": "test"})
        TestRecipient.objects.create(org=self.org, email="tester@mail.test", confirmed_by=self.hr)
        captured = {}

        class Events:
            def insert(self, calendarId, body, sendUpdates):
                captured["body"] = body
                return SimpleNamespace(execute=lambda: {"id": "ev-1"})

        service = SimpleNamespace(events=lambda: Events())
        with mock.patch.object(calendar, "is_connected", return_value=True), \
                mock.patch.object(calendar, "_service", return_value=service):
            res = calendar.create_test_event(self.org, summary="Знакомство", description="d",
                                             start=clock.now(self.org), end=clock.now(self.org),
                                             logical_attendees=["newbie.sales@example.com"])
        self.assertEqual((res.category, res.event_id), ("ok", "ev-1"))
        self.assertEqual(captured["body"]["attendees"], [{"email": "tester@mail.test"}])
        self.assertTrue(captured["body"]["summary"].startswith("[TEST]"))
        self.assertIn("newbie.sales@example.com", captured["body"]["description"])

    def test_unconnected_calendar_busy_is_unknown_not_free(self):
        self.assertIsNone(calendar.busy(self.org, ["a@x.test"], clock.now(self.org), clock.now(self.org)))


class AbsenceTests(Base):
    """A20 и A03: замещение только по матрице; нет заместителя → HR; возврат отзывает права."""

    def register(self, person, days=3, **kw):
        today = clock.today(self.org)
        return absences.register(self.org, person, today, today + dt.timedelta(days=days), self.hr, **kw)

    def test_matrix_delegation_access_and_revocation(self):
        mc = self.c("manager.sales")
        self.assertFalse(get_access(self.u["manager.sales"]).acting)
        absence = self.register(self.mentor_emp)
        d = Delegation.objects.get(absence=absence)
        self.assertEqual((d.delegate, d.source, d.role), (self.manager_emp, "matrix", "mentor"))
        self.assertTrue(OutboxMessage.objects.filter(kind="delegation").exists())
        # заместитель проверяет практику в пределах scope
        from apps.learning.models import PracticeSubmission
        from apps.learning import services as learning

        sub = PracticeSubmission.objects.get(assignment__episode=self.episode)
        self.assertContains(mc.get("/team/practice/"), "Касымов")
        learning.review_practice(sub, self.u["manager.sales"], True)
        # возврат: права отозваны, сводка отправлена
        absences.end(absence, self.hr)
        d.refresh_from_db()
        self.assertIsNotNone(d.revoked_at)
        self.assertTrue(d.summary_sent)
        summary = OutboxMessage.objects.get(kind="delegation_summary")
        self.assertIn("Практика", summary.body)
        self.assertFalse(get_access(self.u["manager.sales"]).acting)

    def test_no_matrix_escalates_to_hr_and_manual_delegate_scope(self):
        it_manager = Employee.objects.get(user=self.u["manager.it"])
        it_ep = EmploymentEpisode.objects.get(employee__user=self.u["newbie.it"])
        absence = self.register(it_manager)
        self.assertTrue(absence.escalated)
        self.assertFalse(absence.delegations.exists())
        self.assertTrue(OutboxMessage.objects.filter(kind="absence_escalation").exists())
        # A03: до назначения manager.sales не видит IT-сотрудника
        self.assertFalse(visible_episodes(get_access(self.u["manager.sales"])).filter(pk=it_ep.pk).exists())
        absences.assign_manually(absence, "manager", self.manager_emp, ["meetings"], self.hr)
        self.assertTrue(visible_episodes(get_access(self.u["manager.sales"])).filter(pk=it_ep.pk).exists())
        # scope «встречи» не даёт права утверждать планы
        from apps.mentoring.delegation import acts_for

        self.assertFalse(acts_for(self.u["manager.sales"], it_manager, "manager", "plans"))
        absences.end(absence, self.hr)
        self.assertFalse(visible_episodes(get_access(self.u["manager.sales"])).filter(pk=it_ep.pk).exists())

    def test_delegation_expires_by_date_and_return_job(self):
        absence = self.register(self.mentor_emp, days=1)
        self.assertTrue(get_access(self.u["manager.sales"]).acting)
        clock.advance(self.org, dt.timedelta(days=3))
        self.assertFalse(get_access(self.u["manager.sales"]).acting)  # окно закончилось
        worker.run_once(self.org)
        absence.refresh_from_db()
        self.assertIsNotNone(absence.returned_at)
        self.assertTrue(absence.delegations.get().revoked_at)

    def test_unavailable_delegate_and_no_diagnosis(self):
        today = clock.today(self.org)
        Absence.objects.create(org=self.org, person=self.manager_emp, start_date=today,
                               end_date=today + dt.timedelta(days=5))
        absence = self.register(self.mentor_emp)
        self.assertTrue(absence.escalated)
        self.assertFalse(absence.delegations.exists())
        with self.assertRaises(absences.AbsenceError):
            self.register(self.mentor_emp, note="больничный, диагноз ОРВИ")
        with self.assertRaises(absences.AbsenceError):
            absences.register(self.org, self.mentor_emp, today, today - dt.timedelta(days=1), self.hr)

    def test_hr_pages_and_access(self):
        self.assertEqual(self.client.get("/hr/absences/").status_code, 200)
        self.assertEqual(self.client.get("/hr/absences/matrix/").status_code, 200)
        r = self.client.post("/hr/absences/", {"person": str(self.mentor_emp.pk),
                                               "start": clock.today(self.org).isoformat(),
                                               "end": (clock.today(self.org) + dt.timedelta(days=2)).isoformat(),
                                               "category": "vacation", "availability": "unavailable"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c("manager.sales").get("/hr/absences/").status_code, 403)
        self.assertTrue(SubstitutionRule.objects.filter(org=self.org).exists())

    def test_absent_contact_meeting_flagged(self):
        m = Meeting.objects.get(episode=self.episode)
        absence = absences.register(self.org, m.contact, m.starts_at.date(), m.starts_at.date(), self.hr)
        _tasks, meetings_ = absences.affected_items(absence)
        self.assertIn(m, meetings_)


class QueueAccessTests(Base):
    def test_home_queue_lists_only_own_items(self):
        page = self.c("manager.sales").get("/manager/")
        self.assertContains(page, "Требует действия")
        self.assertContains(page, "Ковалёва")  # план на согласовании
        it_page = self.c("manager.it").get("/manager/").content.decode()
        self.assertNotIn("Ковалёва", it_page)
        self.assertNotIn("Касымов", it_page)

    def test_menus(self):
        self.assertContains(self.c("newbie.sales").get("/me/"), "/me/network/")
        self.assertContains(self.client.get("/hr/"), "/hr/absences/")
