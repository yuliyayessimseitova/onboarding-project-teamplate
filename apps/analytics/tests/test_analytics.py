"""Этап 10: демо-история, A31 (риск → действие → эффект), права, выгрузки, вехи, лаборатория, ROI."""
import datetime as dt
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase

from apps.accounts.models import Employee, EmploymentEpisode
from apps.agent import clock
from apps.analytics import metrics as m, risk, roi
from apps.analytics.models import Improvement, Milestone, RiskCase
from apps.preboarding.tests.test_preboarding import NovaMixin

User = get_user_model()


class Base(NovaMixin, TestCase):
    def setUp(self):
        super().setUp()
        call_command("seed_history", stdout=StringIO())
        self.u = {n: User.objects.get(username=n) for n in ("manager.sales", "manager.it", "newbie.sales",
                                                            "mentor.sales")}

    def c(self, name):
        client = Client()
        client.force_login(self.u[name])
        return client


class HistoryTests(Base):
    def test_volume_idempotent_and_consistent(self):
        hist = EmploymentEpisode.objects.filter(employee__external_id__startswith="HIST-")
        self.assertEqual(hist.count(), 100)
        self.assertEqual(EmploymentEpisode.objects.filter(employee__external_id__startswith="CUR-").count(), 13)
        call_command("seed_history", stdout=StringIO())
        self.assertEqual(hist.count(), 100)  # повтор без дублей
        today = clock.today(self.org)
        for e in hist:
            self.assertTrue(today - dt.timedelta(days=366) <= e.actual_start_date <= today - dt.timedelta(days=99))
            if e.status == "terminated":
                self.assertGreater(e.termination_date, e.actual_start_date)
        # Достигшие и потом ушедшие есть — проверяем независимость показателей на реальной демо-истории.
        left_after = [e for e in hist.filter(status="terminated") if e.milestones.filter(kind="productivity").exists()]
        self.assertTrue(left_after)
        f = m.build_facts(hist)
        a, r, b = m.achieved(f, today, 90), m.retention(f, today, 90), m.both(f, today, 90)
        self.assertEqual(a.denominator, 100)
        manual_both = sum(1 for x in f if x.reached(x.prod, today) and x.day(x.prod[0]) <= 90
                          and x.employed_on(x.start + dt.timedelta(days=90)))
        self.assertEqual(b.numerator, manual_both)
        self.assertLess(b.numerator, min(a.numerator, r.numerator) + 1)
        # Никаких писем и вызовов ИИ при генерации истории.
        from apps.agent.models import OutboxMessage
        from apps.integrations.models import AIRequest
        self.assertFalse(OutboxMessage.objects.filter(logical_to__icontains="hist-").exists())
        self.assertFalse(AIRequest.objects.exists())

    def test_control_rows_match_records(self):
        """Сверка 3 контрольных строк: дни TTP в детализации = дата вехи − дата выхода."""
        hist = EmploymentEpisode.objects.filter(employee__external_id__startswith="HIST-")
        f = {x.id: x for x in m.build_facts(hist)}
        r = m.ttp(list(f.values()), clock.today(self.org))
        checked = 0
        for ms in Milestone.objects.filter(episode__in=hist, kind="productivity")[:3]:
            self.assertEqual(r.members[str(ms.episode_id)], (ms.achieved_on - ms.episode.actual_start_date).days)
            checked += 1
        self.assertEqual(checked, 3)


class A31Tests(Base):
    def test_signal_action_effect(self):
        item = RiskCase.objects.get(signal="access_blocks_practice")
        self.assertEqual(item.severity, "high")
        text = " ".join(item.facts) + item.hypothesis + item.action
        self.assertIn("Тест", text)
        self.assertIn("доступ", text)
        for word in ("мотивац", "лен", "характер", "личност"):
            self.assertNotIn(word, text.lower())  # не вывод о личности
        self.assertEqual(risk.detect(self.org), 0)  # повтор не дублирует
        with self.assertRaises(risk.RiskError):
            risk.close(item, self.hr, "письмо отправлено")  # без действия нельзя
        iv = risk.add_intervention(item, self.hr, "Проверить заявку на доступ с IT", clock.today(self.org))
        risk.complete_intervention(iv, self.hr, "Письмо в IT отправлено")
        item.refresh_from_db()
        self.assertEqual(item.status, "verify")
        with self.assertRaises(risk.RiskError):  # отправка письма — не эффект: правило ещё срабатывает
            risk.close(item, self.hr, "Письмо отправлено")
        from apps.preboarding.models import ServiceRequest
        ServiceRequest.objects.filter(case__episode=item.episode, kind="it").update(status="done")
        risk.close(item, self.hr, "Доступ выдан, практика согласована на новый срок")
        item.refresh_from_db()
        self.assertEqual(item.status, "closed")
        self.assertIsNotNone(item.closed_on)

    def test_risk_access(self):
        item = RiskCase.objects.get(signal="access_blocks_practice")
        mgr_it = "manager.it"  # подразделение IT — его руководитель Карпенко
        self.assertEqual(self.c(mgr_it).get(f"/risks/{item.pk}/").status_code, 200)
        self.assertEqual(self.c("manager.sales").get(f"/risks/{item.pk}/").status_code, 404)
        self.assertEqual(self.c("newbie.sales").get("/risks/").status_code, 403)


class AccessExportTests(Base):
    def test_roles(self):
        self.assertEqual(self.client.get("/hr/analytics/").status_code, 200)
        self.assertEqual(self.c("manager.sales").get("/hr/analytics/").status_code, 403)
        self.assertEqual(self.c("manager.sales").get("/manager/analytics/").status_code, 200)
        for path in ("/hr/analytics/", "/manager/analytics/", "/analytics/hr/metric/ttp/?format=csv",
                     "/analytics/team/metric/ttp/", "/hr/lab/", "/hr/roi/"):
            self.assertIn(self.c("newbie.sales").get(path).status_code, (403, 404), path)

    def test_export_csv_xlsx_scoped(self):
        r = self.client.get("/analytics/hr/metric/ttp/?format=csv")
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        body = r.content.decode("utf-8-sig")
        self.assertIn("passport_version", body.splitlines()[0])
        self.assertGreater(len(body.splitlines()), 50)
        x = self.client.get("/analytics/hr/metric/on_time/?format=xlsx")
        self.assertEqual(x.content[:2], b"PK")
        from apps.agent.models import ActivityLog
        self.assertEqual(ActivityLog.objects.filter(kind="analytics_export").count(), 2)
        # Руководитель выгружает только свою команду: чужих сотрудников в файле нет.
        team = self.c("manager.sales").get("/analytics/team/metric/ttp/?format=csv").content.decode("utf-8-sig")
        sales_mgr = Employee.objects.get(user=self.u["manager.sales"])
        others = EmploymentEpisode.objects.exclude(manager=sales_mgr).filter(
            employee__external_id__startswith="HIST-")
        for e in others:  # по ID записи: ФИО в вымышленной истории могут совпадать
            self.assertNotIn(str(e.pk), team)
        self.assertTrue(EmploymentEpisode.objects.filter(manager=sales_mgr, employee__external_id__startswith="HIST-")
                        .filter(pk__in=[line.split(",")[4] for line in team.splitlines()[1:]]).exists())

    def test_manager_small_group_suppressed(self):
        page = self.c("manager.it").get("/manager/analytics/?hire_from=2026-11-01")
        self.assertEqual(page.status_code, 200)
        r = self.c("manager.it").get("/analytics/team/metric/ttp/?hire_from=2026-11-01")
        self.assertNotContains(r, "/people/")  # малая группа — без поимённой детализации

    def test_filters_change_numbers(self):
        flt = {"as_of": clock.today(self.org), "hire_from": None, "hire_to": None}
        facts = m.build_facts(EmploymentEpisode.objects.filter(org=self.org))
        job = [x for x in facts if x.job][0]
        sub = m.apply_filters(facts, {**flt, "job": job.job_id})
        self.assertTrue(sub)
        self.assertTrue(all(x.job_id == job.job_id for x in sub))
        self.assertLess(len(sub), len(facts))

    def test_snapshot_saved_with_version(self):
        self.client.post("/hr/analytics/snapshot/?as_of=" + clock.today(self.org).isoformat())
        from apps.analytics.models import MetricSnapshot
        snap = MetricSnapshot.objects.get()
        self.assertEqual(snap.passport_version, "2026.11-1")
        self.assertEqual(len(snap.values["cohort"]), 3)


class MilestoneTests(Base):
    def test_manager_confirms_productivity_hr_cannot(self):
        episode = EmploymentEpisode.objects.get(employee__user=self.u["newbie.sales"])
        data = {"kind": "productivity", "achieved_on": clock.today(self.org).isoformat(),
                "scope": "Все критерии профиля", "evidence": "Первая подтверждённая сделка по стандарту (DEMO)"}
        r = self.client.post(f"/episodes/{episode.pk}/milestones/", data)
        self.assertFalse(Milestone.objects.filter(episode=episode, kind="productivity").exists())
        self.assertIn(r.status_code, (200, 302))
        self.c("manager.sales").post(f"/episodes/{episode.pk}/milestones/", data)
        ms = Milestone.objects.get(episode=episode, kind="productivity")
        self.assertEqual(ms.confirmed_by, self.u["manager.sales"])
        self.c("manager.sales").post(f"/episodes/{episode.pk}/milestones/", data)  # повтор
        self.assertEqual(Milestone.objects.filter(episode=episode, kind="productivity").count(), 1)
        bad = {**data, "kind": "independence", "achieved_on": "2020-01-01"}
        self.c("manager.sales").post(f"/episodes/{episode.pk}/milestones/", bad)
        self.assertFalse(Milestone.objects.filter(episode=episode, kind="independence").exists())
        self.assertEqual(self.c("manager.it").get(f"/episodes/{episode.pk}/milestones/").status_code, 404)
        self.assertEqual(self.c("mentor.sales").get(f"/episodes/{episode.pk}/milestones/").status_code, 403)


class LabRoiTests(Base):
    def test_lab_flow_with_small_sample_warning(self):
        today = clock.today(self.org)
        data = {"title": "Доступы IT заранее", "scope": "IT-специалист", "facts": "Первый день не готов у части IT",
                "data_quality": "n мал", "alternatives": "сезонность", "hypothesis": "Ранний запуск заявки",
                "action": "Заявка за 7 дней", "metric": "ttp", "success_criterion": "TTP −5 дней",
                "baseline_from": (today - dt.timedelta(days=360)).isoformat(),
                "baseline_to": (today - dt.timedelta(days=200)).isoformat(),
                "test_from": (today - dt.timedelta(days=199)).isoformat(),
                "test_to": (today - dt.timedelta(days=100)).isoformat()}
        r = self.client.post("/hr/lab/", data)
        item = Improvement.objects.get()
        self.assertRedirects(r, f"/hr/lab/{item.pk}/")
        self.client.post(f"/hr/lab/{item.pk}/", {"action": "evaluate"})
        item.refresh_from_db()
        self.assertEqual(item.status, "draft")  # без согласования оценка не выполняется
        self.client.post(f"/hr/lab/{item.pk}/", {"action": "approve"})
        self.client.post(f"/hr/lab/{item.pk}/", {"action": "evaluate"})
        item.refresh_from_db()
        self.assertEqual(item.status, "evaluated")
        self.assertGreater(item.result["before"]["n"], 0)
        self.assertGreater(item.result["after"]["n"], 0)
        self.assertIn("delta", item.result)

    def test_roi_scenarios_and_double_count(self):
        values, errors = roi.parse({"hires": "20", "hr_hours_base": "5", "hr_hours_pilot": "3", "hour_cost": "10",
                                    "ttp_days_saved": "0", "daily_value": "0", "leavers_avoided": "0",
                                    "replacement_cost": "0", "cost_api": "100", "cost_dev": "0", "cost_support": "0"})
        self.assertFalse(errors)
        base = [s for s in roi.compute(values)["scenarios"] if s["name"] == "base"][0]
        self.assertEqual(str(base["hours"]), "40.0")  # (5−3)×20 — контрольное число паспорта
        self.assertEqual(base["roi"], -100.0)  # часы не входят в выгоду без явного выбора
        with_hours = [s for s in roi.compute(values, include_hours=True)["scenarios"] if s["name"] == "base"][0]
        self.assertEqual(with_hours["roi"], 300.0)  # (400 − 100) / 100
        _v, errs = roi.parse({"hires": "-1"})
        self.assertTrue(errs)
        self.assertIsNone(roi.compute(roi.parse({"hires": "1"})[0]))  # не всё заполнено — нет расчёта
