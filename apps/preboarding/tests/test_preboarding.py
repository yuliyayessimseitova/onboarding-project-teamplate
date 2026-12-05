"""Пребординг: A06–A11."""
import base64
import datetime as dt
import email
import email.policy
import shutil
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Employee, Organization
from apps.agent import clock, worker
from apps.agent.models import Event, Job, OrgSettings, OutboxMessage, TestRecipient
from apps.directory.models import EquipmentPackage, JobProfile, Location
from apps.integrations import gmail
from apps.preboarding import services as pb
from apps.preboarding import workflow
from apps.preboarding.models import PreboardingCase, ServiceRequest

TESTER = "tester@mail.test"


class NovaMixin:
    """Демо-данные NOVA во временном хранилище файлов."""

    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.override = override_settings(PRIVATE_MEDIA_ROOT=Path(self.media))
        self.override.enable()
        call_command("seed_demo", stdout=StringIO())
        self.org = Organization.objects.get(slug="nova-demo")
        self.hr = get_user_model().objects.get(username="hr.demo")
        self.client = Client()
        self.client.force_login(self.hr)
        self.job = JobProfile.objects.get(org=self.org, code="sales-manager")
        self.office = Location.objects.get(org=self.org, code="office-almaty")
        self.mentor = Employee.objects.get(work_email="mentor.sales@example.com")
        self.manager = Employee.objects.get(work_email="manager.sales@example.com")

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)
        super().tearDown()

    def start(self, days=10, hour=9):
        return timezone.make_aware(dt.datetime.combine(clock.today(self.org) + dt.timedelta(days=days), dt.time(hour)))

    def make_case(self, offer=True, confirmed=True, days=10, email="new.person@example.com", language="ru",
                  location=None, packages=("it-base", "it-sales", "workplace-office")):
        data = dict(
            last_name="Тестов", first_name="Новичок", middle_name="", personal_email=email, language=language,
            start_at=self.start(days), offer_accepted=offer, offer_accepted_on=clock.today(self.org) if offer else None,
            date_confirmed=confirmed, job_profile=self.job, new_job_title="", department=self.job.department,
            manager=self.manager, mentor=self.mentor, backup_mentor=None, location=location or self.office,
            work_format="office", schedule=None, greeter=None,
            packages=list(EquipmentPackage.objects.filter(org=self.org, code__in=packages)),
            plan_source="none", plan_status="needs_info", plan_document=None,
        )
        return pb.create_case(self.org, data, self.hr)

    def form_data(self, **extra):
        data = {
            "last_name": "Формова", "first_name": "Анна", "personal_email": "anna.f@example.com", "language": "ru",
            "start_date": (clock.today(self.org) + dt.timedelta(days=14)).isoformat(), "start_time": "09:00",
            "offer_accepted": "on", "date_confirmed": "on", "job_profile": str(self.job.pk),
            "manager": str(self.manager.pk), "location": str(self.office.pk), "work_format": "office",
            "plan_choice": "none",
        }
        data.update(extra)
        return data


class FormTests(NovaMixin, TestCase):
    def test_suggest_fills_contacts_from_directory(self):  # A06
        r = self.client.get("/hr/preboarding/suggest/", {"job": self.job.pk, "location": self.office.pk}).json()
        self.assertEqual(r["manager"], str(self.manager.pk))
        self.assertEqual(r["mentor"], str(self.mentor.pk))
        self.assertEqual(r["backup_mentor"], str(self.manager.pk))
        self.assertEqual(r["greeter"], str(self.office.greeter.pk))
        codes = set(EquipmentPackage.objects.filter(pk__in=r["packages"]).values_list("code", flat=True))
        self.assertTrue({"it-base", "it-sales", "workplace-office"} <= codes)
        self.assertNotIn("it-dev", codes)

    def test_suggest_and_pages_scoped_to_hr(self):
        newbie = Client()
        newbie.force_login(get_user_model().objects.get(username="newbie.sales"))
        for path in ("/hr/preboarding/", "/hr/preboarding/new/", "/hr/preboarding/suggest/", "/hr/automation/"):
            self.assertEqual(newbie.get(path).status_code, 403, path)

    def test_new_job_typed_becomes_draft(self):  # A06
        r = self.client.post("/hr/preboarding/new/", self.form_data(job_profile="", new_job_title="Аналитик данных"))
        self.assertEqual(r.status_code, 302)
        jp = JobProfile.objects.get(org=self.org, title="Аналитик данных")
        self.assertEqual(jp.status, "draft")
        self.assertEqual(PreboardingCase.objects.get(personal_email="anna.f@example.com").job_profile, jp)

    def test_plan_flag_without_approved_template_rejected(self):  # A07
        from apps.plans.models import PlanTemplate, PlanTemplateVersion

        tpl = PlanTemplate.objects.create(org=self.org, job_profile=self.job, code="tpl-new", title="Шаблон продаж")
        version = PlanTemplateVersion.objects.create(template=tpl, number=1, tasks=[], status="draft")
        r = self.client.post("/hr/preboarding/new/", self.form_data(plan_choice="template", plan_template=str(tpl.pk)))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "нет утверждённой версии")
        self.assertFalse(PreboardingCase.objects.filter(personal_email="anna.f@example.com").exists())
        version.status = "approved"
        version.save()
        r = self.client.post("/hr/preboarding/new/", self.form_data(plan_choice="template", plan_template=str(tpl.pk)))
        self.assertEqual(r.status_code, 302)
        case = PreboardingCase.objects.get(personal_email="anna.f@example.com")
        self.assertEqual((case.plan_source, case.plan_status, case.plan_template), ("template", "ready", tpl))

    def test_jd_upload_from_form(self):
        upload = SimpleUploadedFile("jd.txt", "# Обязанности\nПродажи по стандарту".encode())
        r = self.client.post("/hr/preboarding/new/", {**self.form_data(plan_choice="jd_upload"), "jd_file": upload})
        self.assertEqual(r.status_code, 302)
        case = PreboardingCase.objects.get(personal_email="anna.f@example.com")
        self.assertEqual((case.plan_source, case.plan_status), ("jd_upload", "source_ready"))
        self.assertEqual(case.plan_document.kind, "job_description")
        bad = {**self.form_data(plan_choice="jd_upload", personal_email="x@example.com"),
               "jd_file": SimpleUploadedFile("jd.pdf", b"not pdf")}
        r = self.client.post("/hr/preboarding/new/", bad)
        self.assertContains(r, "не является PDF")

    def test_duplicate_requires_confirmation(self):
        self.client.post("/hr/preboarding/new/", self.form_data())
        r = self.client.post("/hr/preboarding/new/", self.form_data())
        self.assertContains(r, "Похоже на дубль")
        self.assertEqual(PreboardingCase.objects.filter(personal_email="anna.f@example.com").count(), 1)
        r = self.client.post("/hr/preboarding/new/", self.form_data(confirm_not_duplicate="on"))
        self.assertEqual(PreboardingCase.objects.filter(personal_email="anna.f@example.com").count(), 2)

    def test_past_start_rejected(self):
        r = self.client.post("/hr/preboarding/new/", self.form_data(
            start_date=(clock.today(self.org) - dt.timedelta(days=1)).isoformat()))
        self.assertContains(r, "не может быть в прошлом")


class LaunchTests(NovaMixin, TestCase):
    def test_incomplete_offer_does_not_launch_and_repeat_is_idempotent(self):  # A08
        case = self.make_case(offer=True, confirmed=False)
        worker.run_once(self.org)
        self.assertEqual(case.requests.count(), 0)
        self.assertFalse(Event.objects.filter(case=case).exists())
        pb.set_flags(case, True, True, self.hr)
        pb.set_flags(case, True, True, self.hr)  # повтор
        self.assertEqual(Event.objects.filter(case=case, type="offer_accepted_and_date_confirmed").count(), 1)
        worker.run_once(self.org)
        count = case.requests.count()
        self.assertGreaterEqual(count, 6)
        event = Event.objects.get(case=case)
        self.assertEqual(workflow.on_launch(event), {"skipped": "already_launched"})  # повторная обработка
        self.assertEqual(case.requests.count(), count)
        self.assertEqual(PreboardingCase.objects.filter(episode=case.episode).count(), 1)
        case.refresh_from_db()
        self.assertEqual(case.status, "active")
        self.assertTrue(Job.objects.filter(case=case, type="day_before_start").exists())

    def test_handler_failure_rolls_back_whole_launch(self):
        case = self.make_case()
        with mock.patch.object(workflow, "_schedule", side_effect=RuntimeError("сбой")):
            worker.run_once(self.org)
        self.assertEqual(case.requests.count(), 0)  # всё откатилось, «полузапуска» нет
        Event.objects.filter(case=case).update(available_at=timezone.now())
        worker.run_once(self.org)
        self.assertGreater(case.requests.count(), 0)
        self.assertTrue(Job.objects.filter(case=case).exists())

    def test_readiness_90_percent_but_gate_not_ready(self):  # A09
        case = self.make_case(offer=False, confirmed=False)
        today = clock.today(self.org)
        for i in range(10):
            ServiceRequest.objects.create(case=case, kind="it", title=f"Пункт {i}", critical=(i == 9), due_date=today,
                                          original_due_date=today, status="done" if i < 9 else "in_progress")
        r = pb.readiness(case)
        self.assertEqual((r.done, r.applicable, r.percent, r.gate_ready), (9, 10, 90, False))
        self.assertEqual([x.title for x in r.critical_missing], ["Пункт 9"])
        page = self.client.get(f"/hr/preboarding/{case.pk}/")
        self.assertContains(page, "90%")
        self.assertContains(page, "сотрудник не готов к выходу")

    def test_requests_due_in_working_days_and_urgent(self):
        case = self.make_case(days=1)  # выход завтра: сроки уже прошли → сегодня, «срочно»
        worker.run_once(self.org)
        reqs = list(case.requests.all())
        self.assertTrue(all(r.due_date >= clock.today(self.org) for r in reqs))
        self.assertTrue(any(r.urgent for r in reqs))
        for r in reqs:
            self.assertLess(r.due_date.weekday(), 5)

    def test_overdue_due_on_weekend_moves_to_next_working_day(self):
        # Выходные: просроченная заявка получает ближайший рабочий день, а не субботу.
        saturday = clock.today(self.org) + dt.timedelta(days=(5 - clock.today(self.org).weekday()) % 7)
        if saturday > clock.today(self.org):  # если сегодня суббота — часы не трогаем
            clock.advance(self.org, saturday - clock.today(self.org))
        self.assertEqual(clock.today(self.org).weekday(), 5)
        case = self.make_case(days=2)
        worker.run_once(self.org)
        for r in case.requests.all():
            self.assertLess(r.due_date.weekday(), 5)
            self.assertGreaterEqual(r.due_date, clock.today(self.org))


class DateChangeWithdrawTests(NovaMixin, TestCase):
    def launch(self, **kw):
        case = self.make_case(**kw)
        worker.run_once(self.org)
        case.refresh_from_db()
        return case

    def test_date_change_cancels_old_jobs_and_no_duplicate_welcome(self):  # A10
        case = self.launch()
        old_jobs = set(Job.objects.filter(case=case, status="pending").values_list("pk", flat=True))
        req = case.requests.filter(status__in=["new", "sent"]).first()
        old_due = req.due_date
        OutboxMessage.objects.create(org=self.org, kind="welcome", case=case, idempotency_key="welcome:sent",
                                     state="accepted", status="succeeded", logical_to=[case.personal_email],
                                     subject="Добро пожаловать", body="...")
        pb.change_start(case, self.start(days=17), self.hr, "перенос по просьбе кандидата")
        worker.run_once(self.org)
        self.assertFalse(Job.objects.filter(pk__in=old_jobs, status="pending").exists())
        self.assertTrue(Job.objects.filter(pk__in=old_jobs, status="cancelled").exists())
        self.assertTrue(Job.objects.filter(case=case, schedule_version=2, status="pending").exists())
        req.refresh_from_db()
        self.assertGreater(req.due_date, old_due)
        self.assertEqual(req.original_due_date, old_due)  # история сохранена
        self.assertTrue(OutboxMessage.objects.filter(case=case, kind="date_changed").exists())
        case.refresh_from_db()
        self.assertEqual(workflow.send_welcome(case), "already_sent")
        self.assertEqual(OutboxMessage.objects.filter(case=case, kind="welcome").count(), 1)

    def test_withdraw_stops_future_and_creates_returns(self):  # A10
        case = self.launch()
        done = case.requests.filter(critical=True).first()
        pb.set_request_status(done, "done", self.hr, "выдан ноутбук")
        pb.withdraw(case, self.hr, "кандидат отказался")
        worker.run_once(self.org)
        self.assertFalse(Job.objects.filter(case=case, status__in=["pending", "retry"]).exists())
        returns = case.requests.filter(kind="return")
        self.assertEqual(returns.count(), 1)
        self.assertIn(done.title, returns.first().title)
        still_open = case.requests.filter(status__in=["new", "sent", "in_progress"]).exclude(kind="return")
        self.assertFalse(still_open.exists())
        before = OutboxMessage.objects.filter(case=case).count()
        clock.advance(self.org, dt.timedelta(days=30))
        worker.run_once(self.org)
        self.assertEqual(OutboxMessage.objects.filter(case=case).count(), before)
        self.assertFalse(OutboxMessage.objects.filter(case=case, kind="welcome").exists())
        case.refresh_from_db()
        self.assertEqual((case.status, case.episode.status), ("cancelled", "withdrawn"))


@override_settings(EXTERNAL_SENDS_ENABLED=True)
class WelcomeTests(NovaMixin, TestCase):
    """A11: T-1 welcome — корректные поля, только тестовый адрес, ни одного письма на example.com."""

    def setUp(self):
        super().setUp()
        OrgSettings.objects.update_or_create(org=self.org, defaults={"mail_mode": "test",
                                                                     "allow_sends_in_simulation": True})
        TestRecipient.objects.create(org=self.org, email=TESTER, confirmed_by=self.hr)
        self.sent = []
        patcher = mock.patch.object(gmail, "send_raw", side_effect=self._fake_send)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _fake_send(self, org, raw):
        self.sent.append(email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=email.policy.default))
        return gmail.SendResult("ok", message_id=f"gm-{len(self.sent)}", thread_id="t1")

    def test_t1_welcome_routed_to_test_address_only(self):
        case = self.make_case(days=3, language="ru")
        worker.run_once(self.org)
        clock.advance(self.org, dt.timedelta(days=3))
        worker.run_once(self.org)
        welcome = OutboxMessage.objects.get(case=case, kind="welcome")
        self.assertEqual(welcome.state, "accepted")
        self.assertEqual(welcome.actual_to, [TESTER])
        self.assertEqual(welcome.provider_message_id[:3], "gm-")
        self.assertIn(case.personal_email, welcome.logical_to)
        for msg in self.sent:
            self.assertEqual(msg["To"], TESTER)
            self.assertTrue(msg["Subject"].startswith("[TEST]"))
            self.assertNotIn("example.com", msg["To"])
        wm = next(m for m in self.sent if "первый рабочий день" in m["Subject"])
        body = wm.get_content()
        for text in (self.office.address, self.office.pass_procedure, self.office.greeter.full_name,
                     self.office.documents_to_bring, "Логические получатели", case.personal_email):
            self.assertIn(text, body)
        self.assertNotIn("парол", body.split("Пароли")[0].lower())  # пароли не передаются
        self.assertTrue(all(not a.endswith("example.com") for m in OutboxMessage.objects.all() for a in m.actual_to))

    def test_missing_location_data_blocks_welcome(self):
        loc = Location.objects.create(org=self.org, code="no-data", name="Без данных", owner=self.manager)
        case = self.make_case(days=2, location=loc)
        worker.run_once(self.org)
        clock.advance(self.org, dt.timedelta(days=2))
        worker.run_once(self.org)
        self.assertFalse(OutboxMessage.objects.filter(case=case, kind="welcome").exists())
        alert = OutboxMessage.objects.filter(case=case, kind="hr_gate_alert").latest("created_at")
        self.assertIn("не хватает данных", alert.body)
        self.assertTrue(case.activity.filter(kind="welcome_blocked").exists())

    def test_example_com_never_actual_recipient(self):
        r = self.client.post("/hr/automation/recipients/", {"email": "someone@example.com", "confirm": "1"},
                             follow=True)
        self.assertContains(r, "не могут быть тестовыми получателями")
        with override_settings(DEMO_MAIL_ALLOWLIST=["boss@example.com", "ok@mail.test"]):
            from apps.integrations import mail
            self.assertEqual(mail.allowlist(self.org), ["ok@mail.test", TESTER])
