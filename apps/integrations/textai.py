"""TextAI — адаптер текстового ИИ Anthropic (SPEC §3, §11; CLAUDE.md).

Единственная точка вызова модели в приложении. Модель, таймаут, повторы, лимит запросов в день
и месячный бюджет — из настроек (config/settings.py, .env). Ответ запрашивается в формате
JSON по схеме (structured outputs) и затем проверяется на сервере; модельный вывод — недоверенные
данные: он не исполняется и не меняет права, а только становится черновиком для людей.

Состояния: «не настроен» (нет ключа или бюджет 0), «тестовый» (APP_MODE=demo: реальные вызовы на
вымышленных данных), «подключён» (APP_MODE=pilot), «ошибка» (последний реальный вызов не удался).
Без настроенного ключа функция generate_json() всегда поднимает TextAIError — подстановки
шаблона или «заглушки» вместо результата модели нет.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from decimal import Decimal

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import AIRequest

FALLBACK_BETA = "server-side-fallback-2026-07-01"
SENT = [s for s in AIRequest.Status.values if s != AIRequest.Status.BLOCKED]
ERROR_CATEGORIES = {"timeout", "connection", "auth", "api", "rate_limit"}


class TextAIError(Exception):
    """category: not_configured | paused | daily_limit | budget | timeout | connection | auth | rate_limit |
    api | refused | truncated | invalid_output."""

    def __init__(self, category: str, message: str, record: AIRequest | None = None):
        super().__init__(message)
        self.category, self.message, self.record = category, message, record


@dataclass
class Status:
    state: str
    label: str
    model: str
    reasons: list = field(default_factory=list)
    requests_today: int = 0
    daily_limit: int = 0
    spent_month: Decimal = Decimal("0")
    budget: Decimal = Decimal("0")
    last: AIRequest | None = None


STATE_LABELS = {"not_configured": _("не настроен"), "test": _("тестовый"), "connected": _("подключён"),
                "error": _("ошибка")}


def _month_start(now):
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _day_start(now):
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def usage(org):
    now = timezone.localtime()
    sent = AIRequest.objects.filter(org=org, status__in=SENT)
    today = sent.filter(created_at__gte=_day_start(now)).count()
    spent = sent.filter(created_at__gte=_month_start(now)).aggregate(s=Sum("cost_usd"))["s"] or Decimal("0")
    return today, spent


def config_problems() -> list[str]:
    problems = []
    if not settings.ANTHROPIC_API_KEY:
        problems.append(str(_("Не задан ключ Anthropic: переменная AIO_ANTHROPIC_API_KEY (или ANTHROPIC_API_KEY) "
                              "в настройках окружения, не в чате.")))
    if Decimal(settings.AI_MONTHLY_BUDGET_USD) <= 0:
        problems.append(str(_("Месячный бюджет AI_MONTHLY_BUDGET_USD равен 0 — вызовы ИИ запрещены.")))
    if not settings.TEXT_MODEL:
        problems.append(str(_("Не задана модель TEXT_MODEL.")))
    return problems


def status(org) -> Status:
    today, spent = usage(org)
    problems = config_problems()
    last = AIRequest.objects.filter(org=org, status__in=SENT).first()
    if problems:
        state = "not_configured"
    elif last and last.status == AIRequest.Status.ERROR and last.error_category in ERROR_CATEGORIES:
        state = "error"
    else:
        state = "test" if settings.APP_MODE == "demo" else "connected"
    return Status(state=state, label=str(STATE_LABELS[state]), model=settings.TEXT_MODEL, reasons=problems,
                  requests_today=today, daily_limit=settings.AI_DAILY_REQUEST_LIMIT, spent_month=spent,
                  budget=Decimal(settings.AI_MONTHLY_BUDGET_USD), last=last)


def _client():
    import anthropic

    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=float(settings.AI_TIMEOUT_SECONDS),
                               max_retries=settings.AI_MAX_RETRIES)


def _cost(input_tokens, output_tokens) -> Decimal:
    mtok = Decimal(1_000_000)
    return (Decimal(input_tokens) * settings.AI_PRICE_INPUT_PER_MTOK / mtok
            + Decimal(output_tokens) * settings.AI_PRICE_OUTPUT_PER_MTOK / mtok).quantize(Decimal("0.0001"))


def _record(org, purpose, ref, actor, status_, **fields):
    return AIRequest.objects.create(org=org, purpose=purpose, object_ref=ref[:120], actor=actor,
                                    model=settings.TEXT_MODEL, status=status_, **fields)


def _blocked(org, purpose, ref, actor, category, message):
    record = _record(org, purpose, ref, actor, AIRequest.Status.BLOCKED, error_category=category,
                     error_message=message[:300])
    raise TextAIError(category, message, record)


def _preflight(org, purpose, ref, actor):
    from apps.agent.models import OrgSettings

    problems = config_problems()
    if problems:
        _blocked(org, purpose, ref, actor, "not_configured", " ".join(problems))
    if OrgSettings.for_org(org).automation_paused:
        _blocked(org, purpose, ref, actor, "paused", str(_("Автоматизация остановлена стоп-краном.")))
    today, spent = usage(org)
    if today >= settings.AI_DAILY_REQUEST_LIMIT:
        _blocked(org, purpose, ref, actor, "daily_limit",
                 str(_("Исчерпан дневной лимит запросов к ИИ (AI_DAILY_REQUEST_LIMIT).")))
    if spent >= Decimal(settings.AI_MONTHLY_BUDGET_USD):
        _blocked(org, purpose, ref, actor, "budget", str(_("Исчерпан месячный бюджет ИИ (AI_MONTHLY_BUDGET_USD).")))


@dataclass
class Result:
    data: dict
    record: AIRequest


def generate_json(org, *, purpose: str, system: str, prompt: str, schema: dict, actor=None, ref: str = "",
                  max_tokens: int | None = None, effort: str | None = None) -> Result:
    """Один запрос к модели с ответом строго по JSON-схеме. Ошибки — TextAIError с категорией.

    Сетевые повторы выполняет SDK (AI_MAX_RETRIES, экспоненциальная задержка); после них ошибка
    фиксируется и не повторяется вслепую — повтор запускает человек.
    """
    import anthropic

    _preflight(org, purpose, ref, actor)
    kwargs = dict(
        model=settings.TEXT_MODEL, max_tokens=max_tokens or settings.AI_MAX_OUTPUT_TOKENS, system=system,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": effort or settings.AI_EFFORT, "format": {"type": "json_schema", "schema": schema}},
    )
    started = time.monotonic()

    def fail(category, message, status_=AIRequest.Status.ERROR, **extra):
        record = _record(org, purpose, ref, actor, status_, error_category=category, error_message=message[:300],
                         duration_ms=int((time.monotonic() - started) * 1000), **extra)
        raise TextAIError(category, message, record)

    client = _client()
    try:
        if settings.AI_REFUSAL_FALLBACK:
            stream_cm = client.beta.messages.stream(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
        else:
            stream_cm = client.messages.stream(**kwargs)
        with stream_cm as stream:
            message = stream.get_final_message()
            # У потокового ответа ID запроса хранится в объекте потока (заголовок request-id).
            stream_request_id = getattr(stream, "request_id", None) or ""
    except anthropic.APITimeoutError:
        fail("timeout", str(_("Модель не ответила за отведённое время (AI_TIMEOUT_SECONDS).")))
    except anthropic.APIConnectionError:
        fail("connection", str(_("Нет соединения с Anthropic API (сеть или доступ к хосту).")))
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        fail("auth", str(_("Ключ Anthropic отклонён: проверьте ключ в настройках окружения.")))
    except anthropic.RateLimitError:
        fail("rate_limit", str(_("Anthropic API ограничил частоту запросов. Повторите позже.")))
    except anthropic.APIStatusError as exc:
        fail("api", f"Anthropic API: HTTP {exc.status_code}")

    usage_ = message.usage
    extra = dict(input_tokens=usage_.input_tokens or 0, output_tokens=usage_.output_tokens or 0,
                 cost_usd=_cost(usage_.input_tokens or 0, usage_.output_tokens or 0),
                 served_model=getattr(message, "model", "") or "",
                 request_id=stream_request_id or getattr(message, "_request_id", "") or "")
    if message.stop_reason == "refusal":
        fail("refused", str(_("Модель отказалась выполнять запрос.")), AIRequest.Status.REFUSED, **extra)
    if message.stop_reason == "max_tokens":
        fail("truncated", str(_("Ответ модели обрезан по лимиту AI_MAX_OUTPUT_TOKENS.")),
             AIRequest.Status.TRUNCATED, **extra)
    text = next((b.text for b in message.content if getattr(b, "type", "") == "text"), "")
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        fail("invalid_output", str(_("Ответ модели не является корректным JSON.")), AIRequest.Status.INVALID, **extra)
    if not isinstance(data, dict):
        fail("invalid_output", str(_("Ответ модели не соответствует схеме.")), AIRequest.Status.INVALID, **extra)
    record = _record(org, purpose, ref, actor, AIRequest.Status.OK,
                     duration_ms=int((time.monotonic() - started) * 1000), **extra)
    return Result(data=data, record=record)


def mark_invalid(record: AIRequest, message: str):
    """Ответ получен, но не прошёл серверную проверку (схема/правила) — фиксируем в журнале."""
    record.status, record.error_category, record.error_message = AIRequest.Status.INVALID, "invalid_output", \
        message[:300]
    record.save(update_fields=["status", "error_category", "error_message"])
