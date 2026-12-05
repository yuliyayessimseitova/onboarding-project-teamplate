"""Планы адаптации и TextAI: A07, A12–A16, A28 + доступы, конкуренция, XLSX, напоминания.

Внешних сетевых вызовов нет: клиент Anthropic подменяется только здесь, в тестах.
"""
import datetime as dt
import json
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from apps.accounts.models import Employee, EmploymentEpisode
from apps.agent import clock, worker
from apps.agent.models import ActivityLog, Job, OrgSettings, OutboxMessage
from apps.directory.models import JobProfile
from apps.integrations import textai
from apps.integrations.models import AIRequest
from apps.knowledge.models import Document
from apps.plans import demo, schema, services, xlsx
from apps.plans.models import (IndividualPlan, PlanTask, PlanTemplate, PlanTemplateVersion, PlanVersion,
                               RoleSuccessProfile, VersionStatus)
from apps.preboarding.tests.test_preboarding import NovaMixin

User = get_user_model()
AI_ON = dict(ANTHROPIC_API_KEY="test-key-not-real", AI_MONTHLY_BUDGET_USD=5, TEXT_MODEL="claude-opus-5-5")


def ai_tasks(job_code="sales-manager", source="S1"):
    tasks = demo.template_tasks(job_code)
    return [{**{k: t[k] for k in schema.FIELDS}, "sources": [source]} for t in tasks]


def fake_message(payload, stop_reason="end_turn"):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)],
                           usage=SimpleNamespace(input_tokens=12000, output_tokens=3000), model="claude-opus-5-5",
                           _request_id="req_test")


class FakeClient:
    """Подмена anthropic.Anthropic: фиксирует аргументы, возвращает заданный ответ или исключение."""

    def __init__(self, result):
        self.result, self.calls = result, []
        stream = self._stream
        self.messages = SimpleNamespace(stream=stream)
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=stream))

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        client = self

        class Ctx:
            def __enter__(self):
                if isinstance(client.result, Exception):
                    raise client.result
                return SimpleNamespace(get_final_message=lambda: client.result, request_id="req_fake_1")

            def __exit__(self, *a):
                return False

        return Ctx()


def plan_payload(tasks=None, **extra):
    return {"summary": "Проект плана", "duration_days": 90, "tasks": tasks if tasks is not None else ai_tasks(),
            "gaps": ["Нет утверждённого норматива по количеству сделок"],
            "questions": ["Какая норма звонков в день считается достаточной?"], **extra}


class PlanBase(NovaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.manager_user = User.objects.get(username="manager.sales")
        self.mentor_user = User.objects.get(username="mentor.sales")
        self.newbie_user = User.objects.get(username="newbie.sales")
        self.template = PlanTemplate.objects.get(org=self.org, code="tpl-sales-manager")
        self.jd = Document.objects.get(org=self.org, title__startswith="Должностная инструкция: менеджер по продажам")

    def new_plan(self, days=10, email="new.person@example.com"):
        case = self.make_case(days=days, email=email)
        worker.run_once(self.org)  # запуск пребординга → план (пустой: нет шаблона и ДИ)
        return IndividualPlan.objects.get(episode=case.episode), case

    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c

    def from_template(self, plan):
        services.create_from_template(plan, self.template, self.hr)
        plan.refresh_from_db()
        return plan

    def submitted(self, plan):
        plan = self.from_template(plan)
        services.submit(plan, self.hr, plan.lock_version)
        plan.refresh_from_db()
        return plan


class TextAITests(PlanBase):
    def test_not_configured_is_explicit_error_and_not_sent(self):
        with override_settings(ANTHROPIC_API_KEY=""):
            self.assertEqual(textai.status(self.org).state, "not_configured")
            with self.assertRaises(textai.TextAIError) as ctx:
                textai.generate_json(self.org, purpose="t", system="s", prompt="p", schema={})
        self.assertEqual(ctx.exception.category, "not_configured")
        self.assertIn("ANTHROPIC_API_KEY", ctx.exception.message)
        record = AIRequest.objects.get()
        self.assertEqual(record.status, "blocked")
        self.assertFalse(record.was_sent)

    def test_zero_budget_blocks(self):
        with override_settings(ANTHROPIC_API_KEY="k", AI_MONTHLY_BUDGET_USD=0):
            with self.assertRaises(textai.TextAIError) as ctx:
                textai.generate_json(self.org, purpose="t", system="s", prompt="p", schema={})
        self.assertEqual(ctx.exception.category, "not_configured")

    @override_settings(**AI_ON)
    def test_kill_switch_daily_limit_and_budget(self):
        OrgSettings.objects.update_or_create(org=self.org, defaults={"automation_paused": True})
        with self.assertRaises(textai.TextAIError) as ctx:
            textai.generate_json(self.org, purpose="t", system="s", prompt="p", schema={})
        self.assertEqual(ctx.exception.category, "paused")
        OrgSettings.objects.filter(org=self.org).update(automation_paused=False)
        AIRequest.objects.create(org=self.org, purpose="x", status="ok", cost_usd=5)
        with self.assertRaises(textai.TextAIError) as ctx:
            textai.generate_json(self.org, purpose="t", system="s", prompt="p", schema={})
        self.assertEqual(ctx.exception.category, "budget")
        with override_settings(AI_DAILY_REQUEST_LIMIT=1):
            with self.assertRaises(textai.TextAIError) as ctx:
                textai.generate_json(self.org, purpose="t", system="s", prompt="p", schema={})
        self.assertEqual(ctx.exception.category, "daily_limit")

    @override_settings(**AI_ON)
    def test_success_records_usage_cost_and_uses_schema(self):
        fake = FakeClient(fake_message({"a": 1}))
        with mock.patch.object(textai, "_client", return_value=fake):
            result = textai.generate_json(self.org, purpose="t", system="s", prompt="p",
                                          schema={"type": "object"}, ref="x")
        self.assertEqual(result.data, {"a": 1})
        call = fake.calls[0]
        self.assertEqual(call["model"], "claude-opus-5-5")
        self.assertEqual(call["output_config"]["format"]["type"], "json_schema")
        self.assertEqual(call["fallbacks"], "default")
        record = result.record
        self.assertEqual((record.status, record.input_tokens, record.output_tokens), ("ok", 12000, 3000))
        self.assertEqual(str(record.cost_usd), "0.1080")  # 12000×4/1e6 + 3000×20/1e6
        self.assertEqual(record.request_id, "req_fake_1")  # ID запроса из потока (для сверки с консолью Anthropic)
        self.assertEqual(textai.status(self.org).state, "test")

    @override_settings(**AI_ON)
    def test_refusal_truncation_invalid_and_network_errors(self):
        import anthropic
        import httpx2

        request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        cases = [(fake_message({}, "refusal"), "refused"), (fake_message("{", "max_tokens"), "truncated"),
                 (fake_message("не json"), "invalid_output"),
                 (anthropic.APITimeoutError(request=request), "timeout"),
                 (anthropic.APIConnectionError(request=request), "connection")]
        for result, category in cases:
            with mock.patch.object(textai, "_client", return_value=FakeClient(result)):
                with self.assertRaises(textai.TextAIError) as ctx:
                    textai.generate_json(self.org, purpose="t", system="s", prompt="p", schema={})
            self.assertEqual(ctx.exception.category, category)
        self.assertEqual(textai.status(self.org).state, "error")


class GenerationTests(PlanBase):
    """A12: проект ИИ по ДИ; без API — явная ошибка, шаблон не подставляется."""

    def request(self, plan):
        r = self.client.post(f"/plans/{plan.pk}/do/generate/", {"document": str(self.jd.pk)})
        self.assertEqual(r.status_code, 302)
        worker.run_once(self.org)
        plan.refresh_from_db()
        return plan

    def test_without_api_explicit_error_no_template_substitution(self):
        plan, _case = self.new_plan()
        with override_settings(ANTHROPIC_API_KEY=""):
            plan = self.request(plan)
        self.assertEqual(plan.generation, "failed")
        self.assertIn("ANTHROPIC_API_KEY", plan.generation_error)
        self.assertEqual(plan.versions.count(), 0)  # ни шаблона, ни «заглушки» вместо ответа ИИ
        page = self.client.get(f"/plans/{plan.pk}/").content.decode()
        self.assertIn("Проект ИИ не создан", page)

    @override_settings(**AI_ON)
    def test_valid_draft_with_sources_gaps_questions_without_personal_data(self):
        plan, case = self.new_plan()
        fake = FakeClient(fake_message(plan_payload()))
        with mock.patch.object(textai, "_client", return_value=fake):
            plan = self.request(plan)
        self.assertEqual(plan.generation, "done")
        version = plan.current_version
        self.assertEqual((version.origin, version.status, version.number), ("ai", "draft", 1))
        ids = [s["id"] for s in version.sources]
        self.assertEqual(ids[:2], ["S1", "S2"])  # ДИ и профиль успешности
        self.assertTrue(version.gaps and version.questions)
        _tasks, issues = services.check(plan)
        self.assertFalse(schema.has_errors(issues))
        prompt = fake.calls[0]["messages"][0]["content"]
        for private in (case.episode.employee.last_name, case.personal_email):
            self.assertNotIn(private, prompt)
        self.assertIn('<source id="S1"', prompt)
        self.assertEqual(plan.status, "draft")  # проект, не утверждение

    @override_settings(**AI_ON)
    def test_invented_source_is_error_and_cannot_be_submitted(self):
        plan, _case = self.new_plan()
        with mock.patch.object(textai, "_client", return_value=FakeClient(fake_message(plan_payload(ai_tasks(
                source="S99"))))):
            plan = self.request(plan)
        _tasks, issues = services.check(plan)
        self.assertTrue(any(i.code == "bad_source" for i in issues))
        with self.assertRaises(services.PlanError):
            services.submit(plan, self.hr, plan.lock_version)

    @override_settings(**AI_ON)
    def test_interrupted_generation_is_not_repeated_blindly(self):
        plan, _case = self.new_plan()
        services.request_generation(plan, self.jd, self.hr)
        IndividualPlan.objects.filter(pk=plan.pk).update(generation="running")
        fake = FakeClient(fake_message(plan_payload()))
        with mock.patch.object(textai, "_client", return_value=fake):
            worker.run_once(self.org)
        plan.refresh_from_db()
        self.assertEqual(plan.generation, "failed")
        self.assertEqual(fake.calls, [])


class TemplateChoiceTests(PlanBase):
    """A07: флаг «готовый план» без утверждённой версии — ошибка, не ложный выбор."""

    def test_template_without_approved_version_rejected(self):
        draft_tpl = PlanTemplate.objects.create(org=self.org, job_profile=self.job, code="tpl-draft", title="Черновик")
        PlanTemplateVersion.objects.create(template=draft_tpl, number=1, tasks=[], status=VersionStatus.DRAFT)
        r = self.client.post("/hr/preboarding/new/", self.form_data(plan_choice="template",
                                                                    plan_template=str(draft_tpl.pk)))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "нет утверждённой версии")

    def test_template_for_other_job_rejected(self):
        other = PlanTemplate.objects.get(org=self.org, code="tpl-recruiter")
        r = self.client.post("/hr/preboarding/new/", self.form_data(plan_choice="template",
                                                                    plan_template=str(other.pk)))
        self.assertContains(r, "другой должности")

    def test_approved_template_creates_plan_on_launch(self):
        r = self.client.post("/hr/preboarding/new/", self.form_data(plan_choice="template",
                                                                    plan_template=str(self.template.pk)))
        self.assertEqual(r.status_code, 302)
        worker.run_once(self.org)
        plan = IndividualPlan.objects.get(episode__employee__last_name="Формова")
        self.assertEqual(plan.current_version.origin, "template")
        self.assertEqual(plan.current_version.template_version, self.template.approved_version)
        self.assertEqual(plan.status, "draft")  # шаблон ≠ утверждённый план сотрудника


class ApprovalTests(PlanBase):
    """A13, A14: письмо руководителю (HR в копии), правки, проверка, явное утверждение версии."""

    def test_approval_mail_logical_route_and_login_link(self):
        plan, _case = self.new_plan()
        plan = self.submitted(plan)
        mail = OutboxMessage.objects.get(kind="plan_approval", idempotency_key__endswith=f"{plan.pk}:v1")
        self.assertEqual(mail.logical_to, [self.manager.work_email])
        self.assertIn("hr.demo@example.com", mail.logical_cc)
        link = f"/plans/{plan.pk}/"
        self.assertIn(link, mail.body)
        self.assertIn("версия 1", mail.subject)
        self.assertIn("Срок согласования", mail.body)
        self.assertNotIn("Тестов", link)
        anon = Client().get(link)
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/accounts/login/", anon["Location"])
        self.assertEqual(self.client_for(self.manager_user).get(link).status_code, 200)

    def test_manager_edit_check_and_approve_exact_version(self):
        plan, _case = self.new_plan()
        plan = self.submitted(plan)
        mc = self.client_for(self.manager_user)
        tasks = [dict(t) for t in plan.current_version.tasks]
        target = next(t for t in tasks if t["task_id"] == "S03")
        target["due_day"] = 4
        version, _issues = services.save_edit(plan, tasks, 90, self.manager_user, plan.lock_version, note="правка")
        plan.refresh_from_db()
        self.assertEqual((version.number, version.author, version.origin), (2, self.manager_user, "edit"))
        change = schema.diff(version.based_on.tasks, version.tasks)
        self.assertEqual([c["task"]["task_id"] for c in change["changed"]], ["S03"])
        # Утвердить можно только отправленную версию: сначала проверка/отправка.
        r = mc.post(f"/plans/{plan.pk}/do/approve/", {"lock": plan.lock_version, "version": 2})
        plan.refresh_from_db()
        self.assertNotEqual(plan.status, "approved")
        mc.post(f"/plans/{plan.pk}/do/submit/", {"lock": plan.lock_version})
        plan.refresh_from_db()
        # Старая версия в форме — отказ.
        mc.post(f"/plans/{plan.pk}/do/approve/", {"lock": plan.lock_version, "version": 1})
        plan.refresh_from_db()
        self.assertEqual(plan.status, "review")
        r = mc.post(f"/plans/{plan.pk}/do/approve/", {"lock": plan.lock_version, "version": 2})
        self.assertEqual(r.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual((plan.status, plan.approved_version.number), ("approved", 2))
        decision = plan.decisions.get(kind="approved")
        self.assertEqual((decision.actor, decision.version.number), (self.manager_user, 2))
        self.assertEqual(PlanVersion.objects.get(plan=plan, number=1).status, "superseded")

    def test_stale_tab_edit_rejected(self):
        plan, _case = self.new_plan()
        plan = self.from_template(plan)
        old_lock = plan.lock_version
        tasks = [dict(t) for t in plan.current_version.tasks]
        tasks[-1]["title"] = "Первая правка"
        services.save_edit(plan, tasks, 90, self.hr, old_lock)
        tasks[-1]["title"] = "Правка со старой вкладки"
        r = self.client.post(f"/plans/{plan.pk}/edit/", {**self._form(tasks), "lock": old_lock})
        self.assertEqual(r.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.versions.count(), 2)
        self.assertEqual(plan.current_version.tasks[-1]["title"], "Первая правка")
        msgs = [str(m) for m in r.wsgi_request._messages]
        self.assertTrue(any("уже изменён" in m for m in msgs))

    def _form(self, tasks):
        data = {"rows": str(len(tasks)), "duration": "90"}
        for i, t in enumerate(tasks):
            for f in ("task_id", "title", "due_day", "task_type", "result", "criterion", "assignee", "reviewer",
                      "evidence", "duration_min", "checkpoint", "criticality"):
                data[f"t{i}-{f}"] = str(t[f])
            data[f"t{i}-prerequisites"] = ", ".join(t["prerequisites"])
            if t["mandatory"]:
                data[f"t{i}-mandatory"] = "on"
        return data

    def test_editor_view_creates_version_and_blocks_mandatory_removal(self):
        plan, _case = self.new_plan()
        plan = self.from_template(plan)
        tasks = [dict(t) for t in plan.current_version.tasks]
        data = self._form(tasks)
        idx = next(i for i, t in enumerate(tasks) if t["task_id"] == "C04")  # обязательное
        data[f"t{idx}-delete"] = "on"
        self.client.post(f"/plans/{plan.pk}/edit/", {**data, "lock": plan.lock_version})
        plan.refresh_from_db()
        self.assertEqual(plan.versions.count(), 1)  # не сохранено
        data.pop(f"t{idx}-delete")
        n = len(tasks)
        data.update({"rows": str(n + 1), f"t{n}-title": "Новая встреча", f"t{n}-due_day": "3", f"t{n}-task_type":
                     "meeting", f"t{n}-duration_min": "30", f"t{n}-assignee": "employee", f"t{n}-reviewer": "none",
                     f"t{n}-evidence": "none", f"t{n}-criticality": "normal", f"t{n}-checkpoint": ""})
        r = self.client.post(f"/plans/{plan.pk}/edit/", {**data, "lock": plan.lock_version})
        self.assertEqual(r.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.current_version.number, 2)
        self.assertTrue(any(t["title"] == "Новая встреча" for t in plan.current_version.tasks))

    def test_mandatory_demotion_and_shortening_are_errors(self):
        reference = ai_tasks()
        tasks = [dict(t) for t in reference]
        c04 = next(t for t in tasks if t["task_id"] == "C04")
        c04["mandatory"] = False
        _t, issues = schema.validate(tasks, 90, reference=reference)
        self.assertTrue(any(i.code == "mandatory_demoted" for i in issues))
        c04["mandatory"], c04["duration_min"] = True, 10
        _t, issues = schema.validate(tasks, 90, reference=reference)
        self.assertTrue(any(i.code == "mandatory_shortened" for i in issues))

    def test_only_employee_manager_decides(self):
        plan, _case = self.new_plan()
        plan = self.submitted(plan)
        r = self.client.post(f"/plans/{plan.pk}/do/approve/", {"lock": plan.lock_version, "version": 1})
        self.assertEqual(r.status_code, 403)  # HR не утверждает
        it_manager = User.objects.get(username="manager.it")
        r = self.client_for(it_manager).post(f"/plans/{plan.pk}/do/approve/", {"lock": plan.lock_version,
                                                                              "version": 1})
        self.assertEqual(r.status_code, 404)  # чужой руководитель не видит план
        with self.assertRaises(PermissionError):
            services.approve(plan, self.hr, 1, plan.lock_version)

    def test_revision_requires_comment_and_returns_to_hr(self):
        plan, _case = self.new_plan()
        plan = self.submitted(plan)
        with self.assertRaises(services.PlanError):
            services.request_revision(plan, self.manager_user, plan.lock_version, "")
        services.request_revision(plan, self.manager_user, plan.lock_version, "Добавьте встречу с логистикой")
        plan.refresh_from_db()
        self.assertEqual(plan.status, "revision_requested")
        self.assertTrue(plan.comments.filter(text__contains="логистикой").exists())
        self.assertTrue(OutboxMessage.objects.filter(kind="plan_revision").exists())

    def test_silence_reminder_then_escalation_never_auto_approve(self):
        plan, _case = self.new_plan()
        plan = self.submitted(plan)
        # Переводим демо-часы точно ко времени запланированных заданий: фиксированное число дней
        # давало ложный сбой при запуске в выходные (эскалация — через 2 рабочих дня, в 10:00).
        for key in (f"plan-remind:{plan.pk}:", f"plan-escalate:{plan.pk}:"):
            job = Job.objects.get(type="plan_approval_reminder", idempotency_key__startswith=key)
            clock.advance(self.org, job.run_at - clock.now(self.org) + dt.timedelta(minutes=1))
            worker.run_once(self.org)
        plan.refresh_from_db()
        self.assertEqual(plan.status, "review")
        self.assertIsNone(plan.approved_version)
        self.assertTrue(OutboxMessage.objects.filter(kind="plan_reminder",
                                                     idempotency_key__contains=str(plan.pk)).exists())
        esc = OutboxMessage.objects.get(kind="plan_escalation", idempotency_key__contains=str(plan.pk))
        self.assertIn("hr.demo@example.com", esc.logical_to)
        self.assertEqual(Job.objects.filter(type="plan_approval_reminder", payload__plan=str(plan.pk)).count(), 2)


class ActivationTests(PlanBase):
    """A15: без утверждённого плана — только welcome; A28: перенос срока и baseline."""

    def test_start_without_approved_plan_not_activated(self):
        plan, case = self.new_plan(days=2)
        plan = self.submitted(plan)  # на согласовании, не утверждён
        clock.advance(self.org, dt.timedelta(days=2))
        worker.run_once(self.org)
        from apps.preboarding import services as pb

        pb.confirm_actual_start(case, clock.today(self.org), self.hr)
        worker.run_once(self.org)
        plan.refresh_from_db()
        self.assertEqual(plan.status, "review")
        self.assertEqual(plan.tasks.count(), 0)
        self.assertTrue(ActivityLog.objects.filter(kind="plan_not_activated").exists())
        with self.assertRaises(services.PlanError):
            services.activate(plan)

    def test_approved_plan_activates_on_actual_start_baseline_fixed(self):
        plan, case = self.new_plan(days=2)
        plan = self.submitted(plan)
        services.approve(plan, self.manager_user, 1, plan.lock_version)
        plan.refresh_from_db()
        self.assertEqual(plan.status, "approved")
        self.assertEqual(plan.tasks.count(), 0)  # ещё не вышел
        clock.advance(self.org, dt.timedelta(days=2))
        from apps.preboarding import services as pb

        pb.confirm_actual_start(case, clock.today(self.org), self.hr)
        worker.run_once(self.org)
        plan.refresh_from_db()
        self.assertEqual(plan.status, "active")
        self.assertEqual(plan.baseline_version, plan.approved_version)
        self.assertEqual(plan.tasks.count(), len(plan.approved_version.tasks))
        first = plan.tasks.filter(task_id="C01").get()
        self.assertEqual(first.due_date, schema.due_date(self.org, clock.today(self.org), 1))
        with self.assertRaises(services.PlanError):  # активный план не редактируется напрямую
            services.save_edit(plan, plan.approved_version.tasks, 90, self.hr, plan.lock_version)

    def test_move_task_keeps_baseline_overdue(self):
        plan = IndividualPlan.objects.get(episode__employee__user=self.newbie_user)
        task = plan.tasks.get(task_id="S04")
        today = clock.today(self.org)
        baseline = task.baseline_due_date
        mc = self.client_for(self.manager_user)
        new_due = baseline + dt.timedelta(days=7)
        while new_due.weekday() >= 5:
            new_due += dt.timedelta(days=1)
        r = mc.post(f"/plans/{plan.pk}/tasks/{task.pk}/move/", {"due": new_due.isoformat(), "reason": "Ждём данные"})
        self.assertEqual(r.status_code, 302)
        task.refresh_from_db()
        self.assertEqual((task.baseline_due_date, task.due_date), (baseline, new_due))
        self.assertEqual(task.changes.get().reason, "Ждём данные")
        later = baseline + dt.timedelta(days=3)
        timing = services.task_timing(task, later)
        self.assertEqual(timing["baseline_overdue_days"], 3)  # просрочка к baseline видна
        self.assertFalse(timing["current_overdue"])  # текущий статус пересчитан по новому сроку
        PlanTask.objects.filter(pk=task.pk).update(status="done", completed_at=later)
        task.refresh_from_db()
        self.assertEqual(services.task_timing(task, later + dt.timedelta(days=30))["baseline_overdue_days"], 3)
        self.assertGreaterEqual(today, plan.episode.actual_start_date)

    def test_move_rules(self):
        plan = IndividualPlan.objects.get(episode__employee__user=self.newbie_user)
        mandatory = plan.tasks.get(task_id="C30")
        r = self.client.post(f"/plans/{plan.pk}/tasks/{mandatory.pk}/move/",
                             {"due": (mandatory.due_date + dt.timedelta(days=7)).isoformat(), "reason": "x"})
        self.assertEqual(r.status_code, 403)  # обязательное переносит только руководитель
        task = plan.tasks.get(task_id="S05")
        saturday = task.due_date + dt.timedelta(days=(5 - task.due_date.weekday()) % 7 or 7)
        with self.assertRaises(services.PlanError):
            services.move_task(task, saturday, self.manager_user, "выходной")
        with self.assertRaises(services.PlanError):
            services.move_task(task, task.due_date + dt.timedelta(days=1), self.manager_user, "")


class RoleRulesTests(PlanBase):
    """A16: первые дни по шести должностям; безопасность не обходится."""

    def test_six_templates_pass_rules(self):
        self.assertEqual(PlanTemplate.objects.filter(org=self.org, is_demo=True).count(), 6)
        for template in PlanTemplate.objects.filter(org=self.org):
            version = template.approved_version
            tasks, issues = schema.validate(version.tasks, version.duration_days,
                                            safety_required=template.job_profile.safety_clearance_required)
            self.assertFalse(schema.has_errors(issues), (template.code, [i.message for i in issues]))
            day1 = [t for t in tasks if t["due_day"] == 1]
            self.assertTrue(any(t["task_type"] == "work" for t in day1), template.code)
            self.assertTrue(any(t["task_type"] == "work" and 2 <= t["due_day"] <= 5 for t in tasks), template.code)
            self.assertTrue({"30", "60", "90"} <= {t["checkpoint"] for t in tasks}, template.code)
        self.assertEqual(RoleSuccessProfile.objects.filter(org=self.org, status="approved").count(), 6)

    def test_production_safety_cannot_be_bypassed(self):
        job = JobProfile.objects.get(org=self.org, code="production-operator")
        self.assertTrue(job.safety_clearance_required)
        tasks = demo.template_tasks("production-operator")
        _t, issues = schema.validate(tasks, 90, safety_required=True)
        self.assertFalse(schema.has_errors(issues))
        bypass = [dict(t) for t in tasks]
        next(t for t in bypass if t["task_id"] == "P03")["prerequisites"] = []
        _t, issues = schema.validate(bypass, 90, safety_required=True)
        self.assertTrue(any(i.code == "safety_bypass" and i.task_id == "P03" for i in issues))
        no_safety = [t for t in tasks if t["task_type"] != "safety"]
        for t in no_safety:
            t["prerequisites"] = [p for p in t["prerequisites"] if not p.startswith("P0") or p in
                                  {x["task_id"] for x in no_safety}]
        _t, issues = schema.validate(no_safety, 90, safety_required=True)
        self.assertTrue(any(i.code == "safety_missing" for i in issues))

    def test_day_rules_and_structure(self):
        tasks = ai_tasks("recruiter")
        no_day1_work = [t for t in tasks if not (t["task_type"] == "work" and t["due_day"] == 1)]
        removed = {t["task_id"] for t in tasks} - {t["task_id"] for t in no_day1_work}
        for t in no_day1_work:
            t["prerequisites"] = [p for p in t["prerequisites"] if p not in removed]
        _t, issues = schema.validate(no_day1_work, 90)
        self.assertTrue(any(i.code == "day1_work" for i in issues))
        cyc = [dict(t) for t in tasks]
        cyc[0]["prerequisites"] = [cyc[1]["task_id"]]
        cyc[1]["prerequisites"] = [cyc[0]["task_id"]]
        _t, issues = schema.validate(cyc, 90)
        self.assertTrue(schema.has_errors(issues))
        over = [dict(t) for t in tasks] + [{**tasks[0], "task_id": "X1", "duration_min": 480}]
        _t, issues = schema.validate(over, 90)
        self.assertTrue(any(i.code == "overload" for i in issues))
        _t, issues = schema.validate([{**tasks[0], "due_day": 120}], 90)
        self.assertTrue(any(i.code == "bad_day" for i in issues))


class XlsxTests(PlanBase):
    def test_roundtrip_preview_and_confirm(self):
        plan, _case = self.new_plan()
        plan = self.from_template(plan)
        content = self.client.get(f"/plans/{plan.pk}/export.xlsx").content
        duration, raw, errors = xlsx.parse(content)
        self.assertEqual((duration, errors), (90, []))
        normalized, _i = schema.validate(raw, duration)
        self.assertTrue(schema.diff(plan.current_version.tasks, normalized)["empty"])
        raw[0]["title"] = "=HYPERLINK(\"http://x\")"
        changed = self._xlsx(raw, duration)
        r = self.client.post(f"/plans/{plan.pk}/import/", {"file": SimpleUploadedFile("p.xlsx", changed)})
        self.assertContains(r, "Предпросмотр")
        plan.refresh_from_db()
        self.assertEqual(plan.versions.count(), 1)  # до подтверждения ничего не меняется
        token = r.context["token"]
        r = self.client.post(f"/plans/{plan.pk}/import/", {"confirm": "1", "token": token})
        plan.refresh_from_db()
        self.assertEqual((plan.current_version.number, plan.current_version.origin), (2, "import"))
        self.assertTrue(plan.current_version.tasks[0]["title"].startswith("=HYPERLINK") or
                        any(t["title"].startswith("=HYPERLINK") for t in plan.current_version.tasks))
        exported = xlsx.export(plan.current_version.tasks, 90, "t")
        from openpyxl import load_workbook
        import io

        ws = load_workbook(io.BytesIO(exported))["Задачи"]
        titles = [c.value for c in ws["D"]]
        self.assertTrue(any(str(v).startswith("'=") for v in titles))  # формула экранирована

    def _xlsx(self, tasks, duration):
        return xlsx.export(tasks, duration, "t")

    def test_bad_files_rejected(self):
        plan, _case = self.new_plan()
        plan = self.from_template(plan)
        r = self.client.post(f"/plans/{plan.pk}/import/", {"file": SimpleUploadedFile("p.xlsx", b"not xlsx")})
        self.assertContains(r, "не читается")
        from openpyxl import Workbook
        import io

        wb = Workbook()
        buf = io.BytesIO()
        wb.save(buf)
        r = self.client.post(f"/plans/{plan.pk}/import/", {"file": SimpleUploadedFile("p.xlsx", buf.getvalue())})
        self.assertContains(r, "Нет листов")

    def test_stale_import_confirm_rejected(self):
        plan, _case = self.new_plan()
        plan = self.from_template(plan)
        raw = [dict(t) for t in plan.current_version.tasks]
        raw[-1]["title"] = "Из файла"
        r = self.client.post(f"/plans/{plan.pk}/import/", {"file": SimpleUploadedFile("p.xlsx", xlsx.export(raw, 90,
                                                                                                         "t"))})
        token = r.context["token"]
        other = [dict(t) for t in plan.current_version.tasks]
        other[0]["title"] = "Параллельная правка"
        services.save_edit(plan, other, 90, self.manager_user, plan.lock_version)
        self.client.post(f"/plans/{plan.pk}/import/", {"confirm": "1", "token": token})
        plan.refresh_from_db()
        self.assertEqual(plan.current_version.tasks[0]["title"], "Параллельная правка")
        self.assertEqual(plan.versions.count(), 2)


class AccessTests(PlanBase):
    def test_employee_sees_only_own_active_plan(self):
        own = IndividualPlan.objects.get(episode__employee__user=self.newbie_user)
        ec = self.client_for(self.newbie_user)
        r = ec.get("/me/plan/")
        self.assertContains(r, "Задачи и миссии")
        self.assertContains(r, own.tasks.first().title)
        self.assertEqual(ec.get(f"/plans/{own.pk}/").status_code, 404)  # карточка — для HR/руководителя/наставника
        draft = IndividualPlan.objects.get(episode__employee__last_name="Ковалёва")
        self.assertEqual(ec.get(f"/plans/{draft.pk}/").status_code, 404)
        it = User.objects.get(username="newbie.it")
        self.assertNotContains(self.client_for(it).get("/me/plan/"), own.tasks.first().title)
        self.assertEqual(ec.get("/hr/plans/").status_code, 403)

    def test_employee_cannot_mark_confirmed_result(self):
        own = IndividualPlan.objects.get(episode__employee__user=self.newbie_user)
        ec = self.client_for(self.newbie_user)
        confirmed = own.tasks.filter(status="planned").exclude(data__evidence="none").first()
        self.assertEqual(ec.post(f"/plans/tasks/{confirmed.pk}/status/", {"status": "done"}).status_code, 403)

    def test_mentor_reads_active_mentee_plan_only(self):
        own = IndividualPlan.objects.get(episode__employee__user=self.newbie_user)
        mc = self.client_for(self.mentor_user)
        self.assertEqual(mc.get(f"/plans/{own.pk}/").status_code, 200)
        self.assertEqual(mc.post(f"/plans/{own.pk}/edit/", {}).status_code, 404)
        draft = IndividualPlan.objects.get(episode__employee__last_name="Ковалёва")
        self.assertEqual(mc.get(f"/plans/{draft.pk}/").status_code, 404)  # черновик наставнику не показываем

    def test_tech_admin_has_no_plan_access(self):
        tech = User.objects.get(username="tech.admin")
        plan = IndividualPlan.objects.first()
        tc = self.client_for(tech)
        self.assertIn(tc.get(f"/plans/{plan.pk}/").status_code, (403, 404))
        self.assertIn(tc.get("/hr/plans/").status_code, (403,))


class ProfileTests(PlanBase):
    def test_hr_drafts_head_approves(self):
        job = self.job
        approved = services.approved_profile(job)
        data = {f: "" for f in RoleSuccessProfile.TEXT_FIELDS}
        data.update(adaptation_days="60", demo_norms="on", criteria_30="Новый критерий")
        r = self.client.post(f"/plans/profiles/{job.pk}/", data)
        self.assertEqual(r.status_code, 302)
        draft = RoleSuccessProfile.objects.get(job_profile=job, status="draft")
        approved.refresh_from_db()
        self.assertEqual(approved.status, "approved")  # утверждённая версия не изменилась
        self.assertEqual(self.client.post(f"/plans/profiles/{job.pk}/", {"approve": "1"}).status_code, 403)
        self.client_for(self.manager_user).post(f"/plans/profiles/{job.pk}/", {"approve": "1"})
        draft.refresh_from_db()
        approved.refresh_from_db()
        self.assertEqual((draft.status, approved.status), ("approved", "superseded"))
        self.assertEqual(services.duration_for(job), 60)
        other = JobProfile.objects.get(org=self.org, code="it-specialist")
        self.assertEqual(self.client_for(self.manager_user).get(f"/plans/profiles/{other.pk}/").status_code, 404)


class SeedTests(PlanBase):
    def test_seed_idempotent_and_demo_states(self):
        from io import StringIO

        from django.core.management import call_command

        before = (IndividualPlan.objects.count(), PlanVersion.objects.count(), PlanTask.objects.count())
        call_command("seed_demo", stdout=StringIO())
        self.assertEqual(before, (IndividualPlan.objects.count(), PlanVersion.objects.count(),
                                  PlanTask.objects.count()))
        active = IndividualPlan.objects.get(episode__employee__user=self.newbie_user)
        self.assertEqual(active.status, "active")
        self.assertEqual(IndividualPlan.objects.get(episode__employee__last_name="Ковалёва").status, "review")
        self.assertFalse(AIRequest.objects.exists())  # seed не вызывает ИИ
        self.assertTrue(EmploymentEpisode.objects.filter(plan__isnull=True).exists())
        self.assertTrue(Employee.objects.filter(is_demo=True).exists())


class KeyAliasTests(TestCase):
    """В облаке Claude Code Web ANTHROPIC_API_KEY не попадает в сессию — принимается AIO_ANTHROPIC_API_KEY."""

    def test_alias_and_priority(self):
        from config import env

        with mock.patch.dict("os.environ", {"AIO_ANTHROPIC_API_KEY": "alias-not-real", "ANTHROPIC_API_KEY": ""}):
            self.assertEqual(env.anthropic_key(), "alias-not-real")
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "plain-not-real"}, clear=False):
            with mock.patch.dict("os.environ", {"AIO_ANTHROPIC_API_KEY": ""}):
                self.assertEqual(env.anthropic_key(), "plain-not-real")
        self.assertIn("AIO_ANTHROPIC_API_KEY", env.SECRET_KEYS)
