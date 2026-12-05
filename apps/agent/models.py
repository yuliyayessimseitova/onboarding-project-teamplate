"""События, задания, очередь исходящих писем, демо-часы и настройки автоматизации (SPEC §15, §17).

Принципы:
- каждое событие/задание/письмо имеет уникальный ключ идемпотентности: повтор не создаёт дубль;
- обработка — только в отдельном процессе (run_worker / run_due_jobs), с арендой (lease);
- повтор с задержкой и лимитом; при неоднозначном результате внешней операции — ручная сверка;
- «принято провайдером» не означает «доставлено/прочитано».
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import EmploymentEpisode, Organization


class OrgSettings(models.Model):
    """Настройки автоматизации организации (меняет HR в интерфейсе, всё журналируется)."""

    class MailMode(models.TextChoices):
        OFF = "off", _("выключена")
        PREVIEW = "preview", _("предпросмотр (письма не отправляются)")
        TEST = "test", _("тест: только на подтверждённые адреса")

    org = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="automation_settings")
    mail_mode = models.CharField(_("режим почты"), max_length=10, choices=MailMode.choices, default=MailMode.OFF)
    automation_paused = models.BooleanField(_("автоматизация остановлена (стоп-кран)"), default=False)
    allow_sends_in_simulation = models.BooleanField(
        _("разрешить отправку писем при ускоренном демо-времени"), default=False
    )

    class AgentMode(models.TextChoices):
        OFF = "off", _("выключен")
        PROPOSE = "propose", _("тест: только предложения, всё выполняет человек")
        AUTONOMOUS = "autonomous", _("автономно: уровни 1–2 сам, уровень 3 — после согласования")

    agent_mode = models.CharField(_("режим агента"), max_length=12, choices=AgentMode.choices,
                                  default=AgentMode.PROPOSE)
    agent_daily_limit = models.PositiveIntegerField(_("лимит запусков агента в день"), default=20)
    # Платные вызовы ИИ агентом — только после явного включения HR (по умолчанию — правила без ИИ).
    agent_use_ai = models.BooleanField(_("агент использует ИИ (платные запросы в пределах бюджета)"), default=False)
    # Расписания: {имя: {"enabled": bool, "hour": int}}; пустое — значения по умолчанию (apps.agent.schedule).
    schedules = models.JSONField(default=dict, blank=True)
    schedule_state = models.JSONField(default=dict, blank=True)  # {имя: последняя дата запуска}
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def for_org(cls, org):
        obj, _created = cls.objects.get_or_create(org=org, defaults={"mail_mode": settings.MAIL_MODE})
        return obj


class TestRecipient(models.Model):
    """Подтверждённый тестовый адрес (allowlist). Все письма в тестовом режиме уходят только сюда."""

    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    email = models.EmailField()
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    confirmed_at = models.DateTimeField(default=timezone.now)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["org", "email"], name="test_recipient_unique")]


class DemoClock(models.Model):
    """Изолированные часы симуляции: системные часы не меняются, хранится только смещение."""

    org = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="demo_clock")
    offset_seconds = models.BigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)


class ActivityLog(models.Model):
    """Журнал действий автоматизации и людей по процессам (только добавление)."""

    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    case = models.ForeignKey("preboarding.PreboardingCase", null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="activity")
    kind = models.CharField(max_length=50)
    message = models.CharField(max_length=500)
    details = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="+")
    real_time = models.DateTimeField(default=timezone.now, db_index=True)
    sim_time = models.DateTimeField(null=True, blank=True)
    correlation_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-real_time", "-id"]


class WorkItem(models.Model):
    """Общие поля обработки: статус, попытки, аренда, ошибки."""

    class Status(models.TextChoices):
        PENDING = "pending", _("ожидает")
        RUNNING = "running", _("выполняется")
        SUCCEEDED = "succeeded", _("выполнено")
        FAILED = "failed", _("ошибка")
        RETRY = "retry", _("повтор")
        MANUAL = "manual", _("нужна ручная проверка")
        CANCELLED = "cancelled", _("отменено")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    available_at = models.DateTimeField(default=timezone.now, db_index=True)
    locked_by = models.CharField(max_length=100, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=200)

    class Meta:
        abstract = True


class Event(WorkItem):
    """Входящее событие (inbox)."""

    TYPE_LABELS = {
        "offer_accepted_and_date_confirmed": _("оффер принят и дата подтверждена"),
        "start_date_changed": _("дата выхода изменена"),
        "offer_withdrawn": _("отказ от выхода"),
        "actual_start_confirmed": _("фактический выход подтверждён"),
        "plan_generation_requested": _("запрошен проект плана ИИ"),
        "voice_session_ended": _("голосовая тренировка завершена: оценка по расшифровке"),
        "employment_ended": _("увольнение подтверждено HR: остановка адаптации"),
    }

    type = models.CharField(max_length=60, db_index=True)
    episode = models.ForeignKey(EmploymentEpisode, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    case = models.ForeignKey("preboarding.PreboardingCase", null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="events")
    occurred_at = models.DateTimeField(default=timezone.now)
    source = models.CharField(max_length=60, default="app")
    payload_version = models.PositiveIntegerField(default=1)
    payload = models.JSONField(default=dict, blank=True)
    correlation_id = models.UUIDField(default=uuid.uuid4)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="+")

    class Meta:
        ordering = ["created_at"]
        constraints = [models.UniqueConstraint(fields=["org", "idempotency_key"], name="event_idempotency")]

    @property
    def label(self):
        return self.TYPE_LABELS.get(self.type, self.type)


class Job(WorkItem):
    """Задание по расписанию (время — по демо-часам организации)."""

    TYPE_LABELS = {
        "preboarding_t7_check": _("проверка готовности за 7 дней"),
        "day_before_start": _("накануне выхода: проверка и приветственное письмо"),
        "request_overdue_check": _("проверка просрочки критичной заявки"),
        "start_day_check": _("напоминание подтвердить выход"),
        "plan_approval_reminder": _("напоминание/эскалация: согласование плана"),
        "absence_return": _("возвращение из отсутствия: отзыв замещения и сводка"),
        "agent_review": _("агент: разбор ситуации и предложение действия"),
        "agent_verify": _("агент: проверка эффекта действия"),
        "periodic": _("задание по расписанию"),
        "survey_open": _("открыть анкету адаптации"),
        "survey_expire": _("закрыть анкету по истечении срока"),
    }

    type = models.CharField(max_length=60, db_index=True)
    case = models.ForeignKey("preboarding.PreboardingCase", null=True, blank=True, on_delete=models.CASCADE,
                             related_name="jobs")
    run_at = models.DateTimeField(db_index=True)
    schedule_version = models.PositiveIntegerField(default=1)
    payload = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["run_at"]
        constraints = [models.UniqueConstraint(fields=["org", "idempotency_key"], name="job_idempotency")]

    @property
    def label(self):
        return self.TYPE_LABELS.get(self.type, self.type)


class OutboxMessage(WorkItem):
    """Исходящее письмо. Логические получатели хранятся отдельно от фактических."""

    class State(models.TextChoices):
        SUPPRESSED = "suppressed", _("не отправлено: почта выключена")
        PREVIEW = "preview", _("предпросмотр")
        HELD = "held", _("задержано: ускоренное демо-время")
        QUEUED = "queued", _("в очереди на отправку")
        ACCEPTED = "accepted", _("принято почтовым сервисом")
        FAILED = "failed", _("не отправлено (ошибка)")
        MANUAL = "manual", _("нужна ручная сверка")
        CANCELLED = "cancelled", _("отменено")

    kind = models.CharField(max_length=60)
    case = models.ForeignKey("preboarding.PreboardingCase", null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="outbox")
    state = models.CharField(max_length=20, choices=State.choices, default=State.QUEUED, db_index=True)
    language = models.CharField(max_length=8, default="ru")
    logical_to = models.JSONField(default=list)
    logical_cc = models.JSONField(default=list, blank=True)
    logical_bcc = models.JSONField(default=list, blank=True)
    actual_to = models.JSONField(default=list, blank=True)
    subject = models.CharField(max_length=300)
    body = models.TextField()
    provider = models.CharField(max_length=40, blank=True)
    provider_message_id = models.CharField(max_length=200, blank=True)
    provider_thread_id = models.CharField(max_length=200, blank=True)
    error_category = models.CharField(max_length=30, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    sim_created_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["org", "idempotency_key"], name="outbox_idempotency")]


class AgentRun(models.Model):
    """Один цикл агента: Observe → Understand → Plan (предложение) → Act/Approval → Verify."""

    class Status(models.TextChoices):
        OK = "ok", _("предложение получено")
        NO_ACTION = "no_action", _("действие не требуется")
        REJECTED = "rejected", _("предложение отклонено проверкой сервера")
        ERROR = "error", _("ошибка (ИИ недоступен или ответ некорректен)")
        SKIPPED = "skipped", _("пропущен (стоп-кран, режим или лимит)")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    trigger = models.CharField(max_length=60)
    trigger_ref = models.CharField(max_length=100, blank=True)
    engine = models.CharField(max_length=20, default="rules")  # rules | ai
    status = models.CharField(max_length=20, choices=Status.choices)
    context_summary = models.JSONField(default=dict)
    output = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=300, blank=True)
    ai_request = models.ForeignKey("integrations.AIRequest", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    correlation_id = models.UUIDField(default=uuid.uuid4)
    created_at = models.DateTimeField(default=timezone.now)
    sim_time = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class ActionProposal(models.Model):
    """Структурированное предложение действия; уровень согласования определяет сервер, не модель."""

    class Status(models.TextChoices):
        AWAITING = "awaiting", _("ждёт решения человека")
        EXECUTED = "executed", _("выполнено")
        APPROVED = "approved", _("согласовано и выполнено")
        DECLINED = "declined", _("отклонено человеком")
        FAILED = "failed", _("ошибка выполнения")
        FORBIDDEN = "forbidden", _("запрещено: только решение человека")

    class Verification(models.TextChoices):
        PENDING = "pending", _("ждёт проверки")
        RESOLVED = "resolved", _("эффект подтверждён данными")
        STILL_OPEN = "still_open", _("проблема сохраняется")
        UNKNOWN = "unknown", _("недостаточно данных")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(AgentRun, on_delete=models.CASCADE, related_name="proposals")
    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    tool = models.CharField(max_length=60)
    arguments = models.JSONField(default=dict)
    level = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices)
    reason = models.TextField(blank=True)
    observed_facts = models.JSONField(default=list)
    hypotheses = models.JSONField(default=list)
    verification_criterion = models.CharField(max_length=500, blank=True)
    review_due = models.DateField(null=True, blank=True)
    user_message = models.CharField(max_length=500, blank=True)
    result = models.JSONField(default=dict, blank=True)  # operation_id, status, source, evidence, error
    verification = models.CharField(max_length=20, choices=Verification.choices, default=Verification.PENDING)
    verified_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class AuditEntry(models.Model):
    """Журнал аудита: только добавление (изменение и удаление запрещены на уровне приложения)."""

    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="+")
    actor_kind = models.CharField(max_length=10, default="human")  # human | agent | system
    action = models.CharField(max_length=60)
    object_type = models.CharField(max_length=40, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    permission = models.CharField(max_length=20)  # allowed | denied | approval | forbidden
    summary = models.CharField(max_length=500)
    correlation_id = models.UUIDField(null=True, blank=True)
    real_time = models.DateTimeField(default=timezone.now, db_index=True)
    sim_time = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-real_time", "-id"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise PermissionError("Журнал аудита только дополняется: изменять записи нельзя.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Журнал аудита только дополняется: удалять записи нельзя.")
