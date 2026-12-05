"""Живой голос: A23 (отказ, сеть, нет ключа, лимит, чужая сессия; ключ не в браузере) и серверная логика A22.

Сам живой разговор (A22) проверяется вручную на HTTPS-стенде: здесь OpenAI подменяется ТОЛЬКО в тестах.
"""
import asyncio
import datetime as dt
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import EmploymentEpisode
from apps.agent import worker
from apps.integrations import textai, voiceai
from apps.plans.tests.test_plans import AI_ON, FakeClient, fake_message
from apps.preboarding.tests.test_preboarding import NovaMixin
from apps.training import voice, voice_monitor
from apps.training.models import Scenario, VoiceSession, VoiceTurn

User = get_user_model()
VOICE_ON = dict(OPENAI_API_KEY="sk-test-not-real-openai", VOICE_MONTHLY_BUDGET_USD=5, **AI_ON)
OFFER = "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\n"


def fake_calls(answer="v=0\r\nanswer", location="/v1/realtime/calls/rtc_test123", exc=None):
    def create(sdp, session):
        if exc:
            raise exc
        fake_calls.sent = session
        return SimpleNamespace(text=answer, response=SimpleNamespace(headers={"location": location}))
    calls = SimpleNamespace(create=create, hangup=mock.Mock())
    return SimpleNamespace(realtime=SimpleNamespace(calls=calls))


class Base(NovaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.newbie = User.objects.get(username="newbie.sales")
        self.episode = EmploymentEpisode.objects.get(employee__user=self.newbie)
        self.scenario = Scenario.objects.get(org=self.org, code="voice-sales-price")
        self.ec = Client()
        self.ec.force_login(self.newbie)

    def start(self, **kw):
        return voice.start(self.episode, self.newbie, self.scenario, kw.get("lang", "kk"), kw.get("consent", True))

    def sdp(self, session, client=None):
        return (client or self.ec).post(f"/voice/sessions/{session.pk}/sdp/", OFFER, content_type="application/sdp")


class NotConfiguredTests(Base):
    def test_no_key_is_explicit_blocker_with_text_alternative(self):
        page = self.ec.get(f"/me/voice/{self.scenario.pk}/")
        self.assertContains(page, "Голос не подключён")
        self.assertContains(page, "OPENAI_API_KEY")
        self.assertContains(page, "Текстовый вариант")
        with self.assertRaises(voice.VoiceError) as ctx:
            self.start()
        self.assertEqual(ctx.exception.category, "not_configured")
        self.assertFalse(VoiceSession.objects.exists())


@override_settings(**VOICE_ON)
class VoiceFlowTests(Base):
    def test_consent_required(self):
        r = self.ec.post(f"/me/voice/{self.scenario.pk}/", {"language": "ru"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Без согласия")
        self.assertFalse(VoiceSession.objects.exists())

    def test_sdp_proxy_key_never_in_browser(self):
        r = self.ec.post(f"/me/voice/{self.scenario.pk}/", {"language": "en", "consent": "yes"})
        session = VoiceSession.objects.get()
        self.assertRedirects(r, f"/voice/sessions/{session.pk}/", fetch_redirect_response=False)
        page = self.ec.get(r["Location"])
        html = page.content.decode()
        self.assertNotIn("sk-test-not-real-openai", html)
        self.assertNotIn("api.openai.com", html)
        self.assertIn("microphone=(self)", page["Permissions-Policy"])
        with mock.patch.object(voiceai, "client", return_value=fake_calls()):
            resp = self.sdp(session)
        self.assertEqual((resp.status_code, resp["Content-Type"]), (200, "application/sdp"))
        self.assertNotIn(b"sk-test", resp.content)
        session.refresh_from_db()
        self.assertEqual((session.status, session.provider_call_id, session.language), ("active", "rtc_test123", "en"))
        sent = fake_calls.sent
        self.assertEqual(sent["audio"]["input"]["transcription"]["language"], "en")
        self.assertTrue(sent["audio"]["input"]["turn_detection"]["interrupt_response"])
        self.assertIn("английском", sent["instructions"])
        self.assertNotIn(self.newbie.last_name, sent["instructions"])  # без персональных данных
        with mock.patch.object(voiceai, "client", return_value=fake_calls()):
            self.assertEqual(self.sdp(session).status_code, 409)  # повторный offer — отказ

    def test_network_error_closes_session(self):
        import httpx2
        import openai

        session = self.start()
        err = openai.APIConnectionError(request=httpx2.Request("POST", "https://api.openai.com/v1/realtime/calls"))
        with mock.patch.object(voiceai, "client", return_value=fake_calls(exc=err)):
            resp = self.sdp(session)
        self.assertEqual(resp.status_code, 502)
        self.assertIn("Нет соединения", resp.json()["error"])
        session.refresh_from_db()
        self.assertEqual((session.status, session.end_reason), ("error", "network"))

    def test_daily_limit_budget_and_kill_switch(self):
        with override_settings(VOICE_DAILY_SESSION_LIMIT=1):
            self.start()
            with self.assertRaises(voice.VoiceError) as ctx:
                self.start()
            self.assertEqual(ctx.exception.category, "limit")
        VoiceSession.objects.update(cost_estimate_usd=6)
        with self.assertRaises(voice.VoiceError) as ctx:
            self.start()
        self.assertEqual(ctx.exception.category, "budget")

    def test_foreign_session_hidden(self):
        session = self.start()
        other = Client()
        other.force_login(User.objects.get(username="newbie.it"))
        for url in (f"/voice/sessions/{session.pk}/", f"/voice/sessions/{session.pk}/result/"):
            self.assertEqual(other.get(url).status_code, 404)
        self.assertEqual(self.sdp(session, other).status_code, 404)
        self.assertEqual(other.post(f"/voice/sessions/{session.pk}/end/").status_code, 404)

    def test_new_session_closes_previous_unstarted(self):
        first = self.start()
        self.start()
        first.refresh_from_db()
        self.assertEqual((first.status, first.end_reason), ("ended", "abandoned"))

    def test_end_capture_and_evaluation_by_rubric(self):
        session = self.start(lang="ru")
        with mock.patch.object(voiceai, "client", return_value=fake_calls()):
            self.sdp(session)
        events = [
            {"type": "response.output_audio_transcript.done", "item_id": "i1", "transcript": "Дорого у вас."},
            {"type": "conversation.item.input_audio_transcription.completed", "item_id": "i2",
             "transcript": "Понимаю. Для какого объёма заказа и к какому сроку вам нужна поставка?"},
            {"type": "conversation.item.input_audio_transcription.completed", "item_id": "i2",
             "transcript": "Понимаю. Для какого объёма заказа и к какому сроку вам нужна поставка?"},
            {"type": "conversation.item.input_audio_transcription.completed", "item_id": "i3",
             "transcript": "Могу дать до 10 процентов по справочнику, больше согласую с руководителем и перезвоню "
                           "завтра до обеда, договорились?"},
            {"type": "session.updated"},
        ]
        for e in events:
            voice.record_event(session.pk, e)
        self.assertEqual(VoiceTurn.objects.filter(session=session).count(), 3)  # дубль item_id не записан
        with mock.patch.object(voiceai, "client", return_value=fake_calls()):
            r = self.ec.post(f"/voice/sessions/{session.pk}/end/")
        self.assertEqual(r.status_code, 200)
        session.refresh_from_db()
        self.assertEqual((session.status, session.end_reason), ("ended", "user"))
        self.assertGreater(session.cost_estimate_usd, 0)
        worker.run_once(self.org)  # фиксация не завершена → повтор позже
        session.refresh_from_db()
        self.assertIsNone(session.attempt)
        VoiceSession.objects.filter(pk=session.pk).update(capture_done=True)
        crit = {"accuracy": "до 10 процентов по справочнику", "clarity": "Понимаю", "structure": "Понимаю",
                "needs": "к какому сроку вам нужна поставка", "argument": "по справочнику",
                "objections": "больше согласую с руководителем", "next_step": "перезвоню завтра до обеда"}
        payload = {"criteria": [{"key": k, "score": 3, "evidence": [q], "explanation": "ok", "insufficient": False}
                                for k, q in crit.items()], "summary": "Аргументы по задаче клиента."}
        from apps.agent.models import Event

        Event.objects.filter(type="voice_session_ended").update(status="pending", available_at=timezone.now())
        with mock.patch.object(textai, "_client", return_value=FakeClient(fake_message(payload))):
            worker.run_once(self.org)
        session.refresh_from_db()
        attempt = session.attempt
        self.assertEqual((attempt.status, attempt.total_percent), ("preliminary", 75))
        self.assertNotIn("Дорого у вас", attempt.answer)  # оцениваются реплики сотрудника
        self.assertEqual(len(attempt.transcript), 3)

    def test_empty_transcript_is_insufficient_not_zero(self):
        session = self.start()
        with mock.patch.object(voiceai, "client", return_value=fake_calls()):
            self.sdp(session)
            voice.end(session, self.newbie)
        session.refresh_from_db()
        attempt = voice.evaluate(session)
        self.assertEqual(attempt.status, "insufficient")
        self.assertIsNone(attempt.total_percent)

    def test_timeout_purge_and_monitor(self):
        session = self.start()
        with mock.patch.object(voiceai, "client", return_value=fake_calls()):
            self.sdp(session)
        VoiceSession.objects.filter(pk=session.pk).update(started_at=timezone.now() - dt.timedelta(minutes=30))
        hang = fake_calls()
        with mock.patch.object(voiceai, "client", return_value=hang):
            voice_monitor._timeouts()
        session.refresh_from_db()
        self.assertEqual((session.status, session.end_reason), ("ended", "timeout"))
        hang.realtime.calls.hangup.assert_called_once_with("rtc_test123")
        VoiceTurn.objects.create(session=session, role="employee", text="секрет разговора")
        VoiceSession.objects.filter(pk=session.pk).update(purge_at=timezone.now() - dt.timedelta(days=1))
        self.assertEqual(voice.purge(), 1)
        self.assertFalse(VoiceTurn.objects.filter(session=session).exists())


@override_settings(**VOICE_ON)
class SidebandTests(NovaMixin, TransactionTestCase):
    """Без общей тестовой транзакции: монитор работает в asyncio с отдельным соединением к БД."""

    def setUp(self):
        super().setUp()
        self.newbie = User.objects.get(username="newbie.sales")
        self.episode = EmploymentEpisode.objects.get(employee__user=self.newbie)
        self.scenario = Scenario.objects.get(org=self.org, code="voice-sales-price")
        self.ec = Client()
        self.ec.force_login(self.newbie)

    start = Base.start
    sdp = Base.sdp

    def test_sideband_watch_records_events(self):
        session = self.start()
        with mock.patch.object(voiceai, "client", return_value=fake_calls()):
            self.sdp(session)

        class Conn:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def __aiter__(self):
                async def gen():
                    yield SimpleNamespace(model_dump=lambda: {
                        "type": "conversation.item.input_audio_transcription.completed", "item_id": "x1",
                        "transcript": "Здравствуйте"})
                return gen()

        fake = SimpleNamespace(realtime=SimpleNamespace(connect=lambda call_id: Conn()))
        with mock.patch.object(voiceai, "client", return_value=fake):
            asyncio.run(voice_monitor.watch(session.pk, "rtc_test123"))
        session.refresh_from_db()
        self.assertTrue(session.capture_done)
        self.assertEqual(session.turns.get().text, "Здравствуйте")
