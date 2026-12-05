"""Очереди, worker, почта: A32 (сбои и неоднозначный ответ), A33 (стоп-кран, демо-время)."""
import datetime as dt
from unittest import mock

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.accounts.tests.factories import build_world
from apps.agent import clock, services, worker
from apps.agent.models import ActivityLog, Event, Job, OrgSettings, OutboxMessage, TestRecipient
from apps.integrations import gmail, mail

TESTER = "tester@mail.test"


@override_settings(EXTERNAL_SENDS_ENABLED=True)
class OutboxTests(TestCase):
    def setUp(self):
        self.w = build_world()
        self.org = self.w["org_a"]
        OrgSettings.objects.update_or_create(org=self.org, defaults={"mail_mode": "test"})
        TestRecipient.objects.create(org=self.org, email=TESTER)

    def enqueue(self, key="k1"):
        message, _ = services.enqueue_mail(self.org, "test", key, ["boss@example.com"], "Тема", "Текст",
                                           cc=["hr@example.com"])
        return message

    def run_with(self, *results):
        calls = []

        def fake(org, raw):
            calls.append(raw)
            return results[min(len(calls) - 1, len(results) - 1)]

        with mock.patch.object(gmail, "send_raw", side_effect=fake):
            worker.run_once(self.org)
        return calls

    def test_modes_off_preview_test(self):
        OrgSettings.objects.filter(org=self.org).update(mail_mode="off")
        self.assertEqual(self.enqueue("a").state, "suppressed")
        OrgSettings.objects.filter(org=self.org).update(mail_mode="preview")
        self.assertEqual(self.enqueue("b").state, "preview")
        OrgSettings.objects.filter(org=self.org).update(mail_mode="test")
        self.assertEqual(self.enqueue("c").state, "queued")
        self.assertEqual(self.enqueue("c").pk, OutboxMessage.objects.get(idempotency_key="c").pk)  # без дубля

    def test_success_stores_provider_evidence_and_routing(self):
        m = self.enqueue()
        calls = self.run_with(gmail.SendResult("ok", "msg-1", "th-1"))
        m.refresh_from_db()
        self.assertEqual(len(calls), 1)
        self.assertEqual((m.state, m.provider_message_id, m.actual_to), ("accepted", "msg-1", [TESTER]))
        self.assertEqual(m.logical_to, ["boss@example.com"])
        self.assertNotIn("token", str(m.__dict__).lower())

    def test_transient_error_retries_with_backoff_then_fails(self):  # A32
        m = self.enqueue()
        self.run_with(gmail.SendResult("transient", error="HttpError (HTTP 503)"))
        m.refresh_from_db()
        self.assertEqual((m.status, m.attempts, m.state), ("retry", 1, "queued"))
        self.assertGreater(m.available_at, timezone.now())
        self.assertEqual(len(self.run_with(gmail.SendResult("ok", "x"))), 0)  # до срока не повторяет
        for _ in range(worker.MAX_ATTEMPTS):
            OutboxMessage.objects.filter(pk=m.pk).update(available_at=timezone.now())
            self.run_with(gmail.SendResult("transient", error="HttpError (HTTP 503)"))
        m.refresh_from_db()
        self.assertEqual((m.status, m.state), ("failed", "failed"))
        self.assertEqual(m.attempts, worker.MAX_ATTEMPTS)

    def test_ambiguous_result_goes_to_manual_without_resend(self):  # A32
        m = self.enqueue()
        self.run_with(gmail.SendResult("ambiguous", error="TimeoutError"))
        m.refresh_from_db()
        self.assertEqual((m.state, m.status), ("manual", "manual"))
        self.assertEqual(len(self.run_with(gmail.SendResult("ok", "x"))), 0)  # повтора нет
        hr = Client()
        hr.force_login(self.w["hr"])
        hr.post(f"/hr/automation/outbox/{m.pk}/reconcile/", {"decision": "retry"})
        self.assertEqual(len(self.run_with(gmail.SendResult("ok", "msg-2"))), 1)
        m.refresh_from_db()
        self.assertEqual((m.state, m.provider_message_id), ("accepted", "msg-2"))

    def test_permanent_error_not_retried(self):
        m = self.enqueue()
        self.run_with(gmail.SendResult("permanent", error="HttpError (HTTP 403)"))
        m.refresh_from_db()
        self.assertEqual((m.state, m.status), ("failed", "failed"))

    def test_no_allowlist_means_manual_not_sent(self):
        TestRecipient.objects.all().delete()
        m = self.enqueue()
        self.assertFalse(services.sends_allowed(self.org)[0])
        self.assertEqual(len(self.run_with(gmail.SendResult("ok", "x"))), 0)
        m.refresh_from_db()
        self.assertEqual(m.state, "queued")

    @override_settings(EXTERNAL_SENDS_ENABLED=False)
    def test_server_level_switch_blocks(self):
        self.enqueue()
        self.assertEqual(len(self.run_with(gmail.SendResult("ok", "x"))), 0)
        self.assertIn("уровне сервера", services.sends_allowed(self.org)[1])

    def test_expired_lease_outbox_goes_manual(self):
        m = self.enqueue()
        OutboxMessage.objects.filter(pk=m.pk).update(status="running", lease_until=timezone.now() - dt.timedelta(1))
        worker.recover_expired_leases()
        m.refresh_from_db()
        self.assertEqual(m.state, "manual")

    def test_routing_and_wrapper(self):
        with self.assertRaises(mail.RoutingError):
            TestRecipient.objects.all().delete()
            mail.route_test(self.org)
        subject, body = mail.test_wrapper("Тема", "Текст", ["a@example.com"], ["b@example.com"], [])
        self.assertTrue(subject.startswith("[TEST] "))
        self.assertIn("a@example.com", body)
        self.assertTrue(mail.is_blocked("x@sub.example.com"))
        self.assertFalse(mail.is_blocked("x@example.company"))


class KillSwitchAndClockTests(TestCase):  # A33
    def setUp(self):
        self.w = build_world()
        self.org = self.w["org_a"]

    def test_kill_switch_blocks_new_actions(self):
        OrgSettings.objects.update_or_create(org=self.org, defaults={"automation_paused": True})
        event, _ = services.emit(self.org, "unknown_type", "evt-1")
        services.schedule(self.org, "unknown_job", "job-1", timezone.now() - dt.timedelta(minutes=1))
        stats = worker.run_once(self.org)
        self.assertEqual(stats["paused_orgs"], 1)
        event.refresh_from_db()
        self.assertEqual(event.status, "pending")
        OrgSettings.objects.filter(org=self.org).update(automation_paused=False)
        worker.run_once(self.org)
        event.refresh_from_db()
        self.assertEqual(event.status, "failed")  # нет обработчика — честная ошибка, а не «успех»

    def test_kill_switch_via_ui(self):
        hr = Client()
        hr.force_login(self.w["hr"])
        hr.post("/hr/automation/settings/", {"action": "pause"})
        self.assertTrue(OrgSettings.for_org(self.org).automation_paused)
        self.assertTrue(ActivityLog.objects.filter(kind="settings_changed").exists())

    @override_settings(EXTERNAL_SENDS_ENABLED=True)
    def test_simulation_holds_mail_without_consent(self):
        OrgSettings.objects.update_or_create(org=self.org, defaults={"mail_mode": "test"})
        TestRecipient.objects.create(org=self.org, email=TESTER)
        clock.advance(self.org, dt.timedelta(days=3))
        message, _ = services.enqueue_mail(self.org, "t", "sim-1", ["a@example.com"], "S", "B")
        self.assertEqual(message.state, "held")
        self.assertFalse(services.sends_allowed(self.org)[0])
        OrgSettings.objects.filter(org=self.org).update(allow_sends_in_simulation=True)
        message2, _ = services.enqueue_mail(self.org, "t", "sim-2", ["a@example.com"], "S", "B")
        self.assertEqual(message2.state, "queued")

    def test_clock_only_forward_and_logged(self):
        before = clock.now(self.org)
        clock.advance(self.org, dt.timedelta(days=7), self.w["hr"])
        self.assertGreaterEqual(clock.now(self.org) - before, dt.timedelta(days=7))
        self.assertTrue(clock.is_simulated(self.org))
        with self.assertRaises(ValueError):
            clock.advance(self.org, dt.timedelta(days=-1))
        self.assertTrue(ActivityLog.objects.filter(kind="demo_clock_advanced").exists())
        hr = Client()
        hr.force_login(self.w["hr"])
        r = hr.post("/hr/automation/clock/", {"step": "week"}, follow=True)
        self.assertContains(r, "Подтвердите перевод")

    def test_jobs_run_by_demo_time_in_order(self):
        services.schedule(self.org, "unknown_a", "a", timezone.now() + dt.timedelta(days=2))
        services.schedule(self.org, "unknown_b", "b", timezone.now() + dt.timedelta(days=1))
        worker.run_once(self.org)
        self.assertEqual(Job.objects.filter(status="pending").count(), 2)  # срок не наступил
        clock.advance(self.org, dt.timedelta(days=3))
        worker.run_once(self.org)
        jobs = list(Job.objects.order_by("finished_at"))
        self.assertEqual([j.idempotency_key for j in jobs], ["b", "a"])

    def test_event_idempotency(self):
        e1, created1 = services.emit(self.org, "x", "same-key")
        e2, created2 = services.emit(self.org, "x", "same-key")
        self.assertEqual((e1.pk, created1, created2), (e2.pk, True, False))
        self.assertEqual(Event.objects.count(), 1)


class GmailClassificationTests(TestCase):
    def setUp(self):
        self.w = build_world()
        self.org = self.w["org_a"]

    def _send_with(self, exc=None, resp=None):
        service = mock.MagicMock()
        call = service.users.return_value.messages.return_value.send.return_value
        if exc:
            call.execute.side_effect = exc
        else:
            call.execute.return_value = resp
        with mock.patch.object(gmail, "_service", return_value=service):
            return gmail.send_raw(self.org, "cmF3")

    def test_categories(self):
        class HttpErr(Exception):
            def __init__(self, status):
                self.resp = mock.Mock(status=status)

        self.assertEqual(self._send_with(resp={"id": "1", "threadId": "2"}).category, "ok")
        self.assertEqual(self._send_with(HttpErr(503)).category, "transient")
        self.assertEqual(self._send_with(HttpErr(429)).category, "transient")
        self.assertEqual(self._send_with(HttpErr(400)).category, "permanent")
        self.assertEqual(self._send_with(TimeoutError()).category, "ambiguous")
        self.assertEqual(self._send_with(ConnectionResetError()).category, "ambiguous")
