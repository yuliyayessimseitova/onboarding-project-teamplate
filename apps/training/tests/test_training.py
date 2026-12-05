"""Кейсы и тренировки: A19 (рубрика, цитаты, предварительная оценка, пропуск ≠ 0), ручной пересмотр, диалог."""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from apps.accounts.models import EmploymentEpisode
from apps.integrations import textai
from apps.learning.models import Assignment
from apps.plans.tests.test_plans import AI_ON, FakeClient, fake_message
from apps.preboarding.tests.test_preboarding import NovaMixin
from apps.training import evaluation, services
from apps.training.models import RubricVersion, Scenario

User = get_user_model()
GOOD = ("Сначала уточню у клиента объём и сроки поставки. По справочнику могу дать скидку до 10 %, а 30 % не "
        "обещаю без руководителя. Договоримся, что согласую и перезвоню завтра до 12:00.")


def scores_payload(**over):
    base = {"needs": (3, "уточню у клиента объём и сроки поставки"), "product": (4, "По справочнику могу дать "
            "скидку до 10 %"), "argument": (2, "согласую и перезвоню"), "objections": (3, "30 % не обещаю"),
            "next_step": (4, "перезвоню завтра до 12:00")}
    base.update(over)
    return {"criteria": [{"key": k, "score": v[0], "evidence": [v[1]] if v[1] else [], "explanation": "ok",
                          "insufficient": v[0] is None} for k, v in base.items()], "summary": "Хорошая структура."}


class Base(NovaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.newbie = User.objects.get(username="newbie.sales")
        self.mentor = User.objects.get(username="mentor.sales")
        self.episode = EmploymentEpisode.objects.get(employee__user=self.newbie)
        self.case = Scenario.objects.get(org=self.org, code="sales-discount")
        self.dialog = Scenario.objects.get(org=self.org, code="sales-first-call")

    def run_case(self, payload, answer=GOOD):
        fake = FakeClient(fake_message(payload))
        with mock.patch.object(textai, "_client", return_value=fake):
            return services.submit_written(self.episode, self.newbie, self.case, answer), fake


@override_settings(**AI_ON)
class CaseTests(Base):
    def test_good_answer_preliminary_with_quotes(self):
        attempt, fake = self.run_case(scores_payload())
        self.assertEqual(attempt.status, "preliminary")
        self.assertEqual(attempt.total_percent, round(100 * 16 / 20))  # код считает %
        self.assertTrue(all(s["evidence"] for s in attempt.scores))
        prompt = fake.calls[0]["messages"][0]["content"]
        self.assertIn("next_step", prompt)
        self.assertIn("неполный ответ", prompt)  # эталонные примеры переданы
        self.assertEqual(attempt.rubric_version.number, 1)

    def test_incomplete_answer_is_insufficient_not_zero(self):
        attempt, fake = self.run_case(scores_payload(), answer="Сначала спрошу, для чего клиенту товар и")
        self.assertEqual(attempt.status, "insufficient")
        self.assertIsNone(attempt.total_percent)
        self.assertEqual(fake.calls, [])  # короткий ответ — без вызова модели
        attempt, _f = self.run_case(scores_payload(objections=(None, "")))
        self.assertEqual(attempt.status, "insufficient")
        self.assertIsNone(attempt.total_percent)
        self.assertNotEqual(attempt.total_percent, 0)

    def test_fabricated_quote_is_not_accepted(self):
        attempt, _f = self.run_case(scores_payload(product=(4, "Предложу бесплатную доставку на год")))
        product = next(s for s in attempt.scores if s["key"] == "product")
        self.assertTrue(product["insufficient"])
        self.assertIsNone(attempt.total_percent)

    def test_out_of_range_scores_rejected(self):
        attempt, _f = self.run_case(scores_payload(needs=(7, "уточню у клиента объём и сроки поставки")))
        self.assertIsNone(next(s for s in attempt.scores if s["key"] == "needs")["score"])

    def test_review_appeal_retraining(self):
        attempt, _f = self.run_case(scores_payload())
        page = Client()
        page.force_login(self.mentor)
        self.assertContains(page.get("/mentor/"), "проверить кейс")
        with self.assertRaises(PermissionError):
            services.review(attempt, self.newbie, {}, "x")
        with self.assertRaises(services.TrainingError):
            services.review(attempt, self.mentor, {"needs": 1}, "x")
        low = {"needs": 1, "product": 1, "argument": 1, "objections": 1, "next_step": 1}
        services.review(attempt, self.mentor, low, "Нужно потренировать выявление потребностей")
        attempt.refresh_from_db()
        self.assertEqual((attempt.status, attempt.review_percent, attempt.final_percent), ("reviewed", 25, 25))
        self.assertTrue(Assignment.objects.filter(episode=self.episode, module__code="sales-deal").exists())
        services.appeal(attempt, self.newbie, "Я указал следующий шаг со сроком")
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "preliminary")
        second, _f = self.run_case(scores_payload())
        self.assertEqual(second.number, 2)
        summary = services.summary_for(self.episode, self.case)
        self.assertEqual((summary["first"].number, summary["latest"].number, summary["count"]), (1, 2, 2))

    def test_new_rubric_version_used_by_new_attempts(self):
        rv1 = self.case.rubric.approved_version
        first, _f = self.run_case(scores_payload())
        rv2 = RubricVersion.objects.create(rubric=self.case.rubric, number=2, criteria=rv1.criteria)
        hc = Client()
        hc.force_login(self.hr)
        hc.post("/hr/training/", {"version": str(rv2.pk)})
        second, _f = self.run_case(scores_payload())
        first.refresh_from_db()
        self.assertEqual((first.rubric_version.number, second.rubric_version.number), (1, 2))

    def test_foreign_attempt_hidden(self):
        attempt, _f = self.run_case(scores_payload())
        other = Client()
        other.force_login(User.objects.get(username="newbie.it"))
        self.assertEqual(other.get(f"/training/attempts/{attempt.pk}/").status_code, 404)
        it_mgr = Client()
        it_mgr.force_login(User.objects.get(username="manager.it"))
        self.assertEqual(it_mgr.get(f"/training/attempts/{attempt.pk}/").status_code, 404)


@override_settings(**AI_ON)
class DialogTests(Base):
    def test_dialog_flow_and_evaluation(self):
        turns = [fake_message({"reply": "Здравствуйте, я занята, что вы предлагаете?", "end": False}),
                 fake_message({"reply": "Дорого. Что есть дешевле?", "end": False}),
                 fake_message({"reply": "Хорошо, давайте встретимся в четверг.", "end": True}),
                 fake_message(scores_payload(needs=(3, "какой у вас объём"), product=(3, "по справочнику"),
                                             argument=(2, "успеете к открытию"), objections=(3, "есть набор дешевле"),
                                             next_step=(4, "встреча в четверг")))]
        fake = FakeClient(None)
        queue = list(turns)
        original = fake._stream

        def stream(**kwargs):
            fake.result = queue.pop(0)
            return original(**kwargs)

        fake.messages.stream = fake.beta.messages.stream = stream
        with mock.patch.object(textai, "_client", return_value=fake):
            attempt = services.start_dialog(self.episode, self.newbie, self.dialog)
            self.assertEqual(attempt.status, "in_dialog")
            self.assertNotIn("needs", fake.calls[0]["system"])  # рубрика клиенту-модели не передаётся
            self.assertNotIn("Выявление потребностей", fake.calls[0]["messages"][0]["content"])
            services.say(attempt, self.newbie, "Добрый день! Подскажите, какой у вас объём и когда открытие?")
            attempt.refresh_from_db()
            self.assertEqual(attempt.status, "in_dialog")
            services.say(attempt, self.newbie, "По справочнику есть набор дешевле, успеете к открытию. "
                                               "Предлагаю встреча в четверг?")
        attempt.refresh_from_db()
        self.assertEqual(len(attempt.transcript), 5)  # клиент закончил разговор → оценка
        self.assertEqual(attempt.status, "preliminary")
        self.assertEqual(attempt.total_percent, 75)
        self.assertNotIn("Хорошо, давайте", attempt.answer)  # оцениваются только реплики сотрудника

    def test_dialog_without_ai_is_explicit_error(self):
        with override_settings(ANTHROPIC_API_KEY=""):
            attempt = services.start_dialog(self.episode, self.newbie, self.dialog)
        self.assertEqual(attempt.status, "error")
        self.assertEqual(attempt.transcript, [])  # заготовленные реплики не подставляются


class TotalTests(TestCase):
    def test_total_with_weights_and_missing(self):
        criteria = [{"key": "a", "weight": 1}, {"key": "b", "weight": 2}]
        self.assertEqual(evaluation.total([{"key": "a", "score": 4}, {"key": "b", "score": 2}], criteria), 67)
        self.assertIsNone(evaluation.total([{"key": "a", "score": 4}, {"key": "b", "score": None}], criteria))
