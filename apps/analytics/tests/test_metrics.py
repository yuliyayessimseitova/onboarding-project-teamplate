"""Контрольные числа паспорта (SPEC §14) и A26–A28: сверка числителей/знаменателей вручную."""
import datetime as dt

from django.test import TestCase

from apps.accounts.models import Employee, EmploymentEpisode, Organization
from apps.analytics import metrics as m
from apps.analytics.models import Milestone
from apps.directory.models import JobProfile
from apps.plans.models import IndividualPlan, PlanTask

ES = EmploymentEpisode.Status
D = dt.date
AS_OF = D(2026, 6, 30)
START = D(2026, 1, 5)  # +90 = 05.04.2026 ≤ as_of → зрелая когорта


class Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Тест-орг (DEMO)", slug="metrics-test")
        self.job = JobProfile.objects.create(org=self.org, code="job", title="Должность")
        self.n = 0

    def ep(self, start=START, status=ES.COMPLETED, end=None, term="", prod=None, indep=None):
        self.n += 1
        emp = Employee.objects.create(org=self.org, last_name=f"Тестов{self.n}", first_name="Демо")
        e = EmploymentEpisode.objects.create(org=self.org, employee=emp, status=status, actual_start_date=start,
                                             termination_date=end, termination_type=term)
        for kind, day in (("productivity", prod), ("independence", indep)):
            if day is not None:
                Milestone.objects.create(org=self.org, episode=e, kind=kind, achieved_on=start + dt.timedelta(days=day),
                                         confirmed_on=start + dt.timedelta(days=day + 2), evidence="факт (тест)")
        return e

    def facts(self):
        return m.build_facts(EmploymentEpisode.objects.filter(org=self.org))

    def a26(self):
        """Когорта 5, достигли 3 (32, 45, 58), достигший на 45-й день уволился на 70-й (добровольно)."""
        self.ep(prod=32)
        self.ep(prod=45, status=ES.TERMINATED, end=START + dt.timedelta(days=70), term="voluntary")
        self.ep(prod=58)
        self.ep()
        self.ep(status=ES.ONBOARDING)


class A26Tests(Base):
    def test_control_numbers(self):
        self.a26()
        f = self.facts()
        ttp = m.ttp(f, AS_OF)
        self.assertEqual((ttp.value, ttp.n, ttp.missing), (45.0, 3, 2))  # медиана среди достигших, не всей когорты
        a = m.achieved(f, AS_OF, 90)
        self.assertEqual((a.numerator, a.denominator, a.value), (3, 5, 60.0))
        r = m.retention(f, AS_OF, 90)
        self.assertEqual((r.numerator, r.denominator, r.value), (4, 5, 80.0))
        b = m.both(f, AS_OF, 90)
        self.assertEqual((b.numerator, b.value), (2, 40.0))  # пересечение 2/5, а не 4−(5−3)
        t = m.turnover(f, AS_OF, 90)
        self.assertEqual((t.numerator, t.value), (1, 20.0))
        v = m.turnover(f, AS_OF, 90, voluntary=True)
        self.assertEqual((v.numerator, v.value, v.missing), (1, 20.0, 0))

    def test_horizon_rule_d_plus_n_and_confirmation_date(self):
        self.ep(prod=90)  # день 90 включительно
        e = self.ep()
        Milestone.objects.create(org=self.org, episode=e, kind="productivity",
                                 achieved_on=START + dt.timedelta(days=80),
                                 confirmed_on=AS_OF + dt.timedelta(days=1), evidence="подтверждено позже среза")
        a = m.achieved(self.facts(), AS_OF, 90)
        self.assertEqual((a.numerator, a.denominator), (1, 2))
        # На более позднюю дату среза подтверждение уже есть.
        later = m.achieved(self.facts(), AS_OF + dt.timedelta(days=5), 90)
        self.assertEqual(later.numerator, 2)

    def test_zero_denominator_is_na(self):
        self.ep(start=AS_OF - dt.timedelta(days=10), status=ES.ONBOARDING)
        a = m.achieved(self.facts(), AS_OF, 90)
        self.assertIsNone(a.value)
        self.assertEqual((a.denominator, a.immature), (0, 1))
        self.assertIsNone(m.ttp(self.facts(), AS_OF).value)

    def test_unknown_termination_type_separate(self):
        self.ep(status=ES.TERMINATED, end=START + dt.timedelta(days=20), term="unknown")
        self.ep()
        v = m.turnover(self.facts(), AS_OF, 90, voluntary=True)
        self.assertEqual((v.numerator, v.missing, v.denominator), (0, 1, 2))
        self.assertEqual(m.turnover(self.facts(), AS_OF, 90).numerator, 1)


class A27Tests(Base):
    def test_immature_missing_cancelled_do_not_change_mature(self):
        self.a26()
        before = [(r["achieved"].value, r["retention"].value, r["turnover"].value) for r in
                  m.cohort_table(self.facts(), AS_OF)]
        self.ep(start=AS_OF - dt.timedelta(days=20), status=ES.ONBOARDING, prod=10)  # незрелая
        self.ep(start=None, status=ES.ONBOARDING)  # пропущенная дата выхода
        self.ep(start=None, status=ES.OFFER)  # оффер не входит в когорту
        after = m.cohort_table(self.facts(), AS_OF)
        self.assertEqual(before, [(r["achieved"].value, r["retention"].value, r["turnover"].value) for r in after])
        row90 = [r for r in after if r["n"] == 90][0]
        self.assertEqual((row90["mature"], row90["immature"]), (5, 1))
        codes = {i["code"]: i for i in m.data_quality(self.facts(), AS_OF)}
        self.assertEqual(codes["no_start"]["count"], 1)
        self.assertIn("immature_90", codes)

    def test_cancelled_task_not_applicable(self):
        e = self.ep(status=ES.ONBOARDING)
        plan = IndividualPlan.objects.create(org=self.org, episode=e, job_profile=self.job, status="active")
        for i, status in enumerate(["done", "planned", "cancelled"]):
            PlanTask.objects.create(plan=plan, task_id=f"T{i}", title="t", task_type="work", stage="day1",
                                    baseline_due_date=START + dt.timedelta(days=5),
                                    due_date=START + dt.timedelta(days=5), status=status,
                                    completed_at=START + dt.timedelta(days=4) if status == "done" else None)
        pm = m.plan_metrics(self.facts(), AS_OF)
        self.assertEqual((pm["plan_done"].numerator, pm["plan_done"].denominator), (1, 2))
        self.assertEqual(pm["overdue"].numerator, 1)


class A28Tests(Base):
    def test_moved_due_keeps_baseline_delay(self):
        e = self.ep(status=ES.ONBOARDING)
        plan = IndividualPlan.objects.create(org=self.org, episode=e, job_profile=self.job, status="active")
        # Исходный срок 10-й день, перенесён на 40-й, выполнена на 30-й: сейчас не просрочена, но не вовремя.
        PlanTask.objects.create(plan=plan, task_id="M1", title="перенесённая", task_type="work", stage="weeks2_4",
                                baseline_due_date=START + dt.timedelta(days=10),
                                due_date=START + dt.timedelta(days=40), status="done",
                                completed_at=START + dt.timedelta(days=30))
        PlanTask.objects.create(plan=plan, task_id="M2", title="вовремя", task_type="work", stage="day1",
                                baseline_due_date=START + dt.timedelta(days=10),
                                due_date=START + dt.timedelta(days=10), status="done",
                                completed_at=START + dt.timedelta(days=9))
        pm = m.plan_metrics(self.facts(), AS_OF)
        self.assertEqual((pm["overdue"].numerator, pm["plan_done"].value), (0, 100.0))
        self.assertEqual((pm["on_time"].numerator, pm["on_time"].denominator, pm["on_time"].value), (1, 2, 50.0))
        # Срез до выполнения: перенесённая задача ещё не просрочена по текущему сроку.
        mid = m.plan_metrics(self.facts(), START + dt.timedelta(days=20))
        self.assertEqual(mid["overdue"].numerator, 0)
        self.assertEqual(mid["on_time"].numerator, 1)


class TimeToTests(Base):
    def test_ttfv_from_confirmed_work_tasks(self):
        from django.utils import timezone

        for day in (8, 12, 15):
            e = self.ep(status=ES.ONBOARDING)
            plan = IndividualPlan.objects.create(org=self.org, episode=e, job_profile=self.job, status="active")
            PlanTask.objects.create(plan=plan, task_id="W", title="w", task_type="work", stage="weeks2_4",
                                    baseline_due_date=START + dt.timedelta(days=20),
                                    due_date=START + dt.timedelta(days=20), status="done",
                                    completed_at=START + dt.timedelta(days=day),
                                    confirmed_at=timezone.make_aware(dt.datetime.combine(
                                        START + dt.timedelta(days=day + 1), dt.time(12))))
        self.assertEqual(m.ttfv(self.facts(), AS_OF).value, 12.0)

    def test_tti_median(self):
        for day in (25, 35, 40):
            self.ep(indep=day)
        self.assertEqual(m.tti(self.facts(), AS_OF).value, 35.0)
