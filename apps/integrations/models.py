"""Состояние внешних интеграций. Секреты (токены) в БД не хранятся — только ссылка на файл."""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Organization


class IntegrationConnection(models.Model):
    class Provider(models.TextChoices):
        GOOGLE = "google", "Google (Drive, Sheets)"
        GMAIL = "gmail", "Gmail (только отправка)"
        CALENDAR = "gcal", "Google Calendar (занятость, тестовые встречи)"

    class Status(models.TextChoices):
        NOT_CONFIGURED = "not_configured", _("не настроен")
        TEST = "test", _("тестовый")
        CONNECTED = "connected", _("подключён")
        ERROR = "error", _("ошибка")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    provider = models.CharField(max_length=20, choices=Provider.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NOT_CONFIGURED)
    scopes = models.JSONField(default=list, blank=True)
    account_label = models.CharField(max_length=200, blank=True)
    secret_ref = models.CharField(max_length=300, blank=True, help_text="Путь к файлу токена вне Git, не сам токен.")
    connected_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=500, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["org", "provider"], name="integration_unique_provider_per_org")]

    def mark_success(self):
        self.last_success_at = timezone.now()
        self.save(update_fields=["last_success_at", "updated_at"])

    def mark_error(self, message: str):
        self.status = self.Status.ERROR
        self.last_error = message[:500]
        self.last_error_at = timezone.now()
        self.save(update_fields=["status", "last_error", "last_error_at", "updated_at"])


class AllowedDriveFolder(models.Model):
    """Разрешённые папки Google Drive: синхронизируются только они."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    folder_id = models.CharField(_("ID папки Google Drive"), max_length=200)
    name = models.CharField(_("название"), max_length=200)
    is_active = models.BooleanField(default=True)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["org", "folder_id"], name="drive_folder_unique_per_org")]


class SyncRun(models.Model):
    """Журнал синхронизаций (успех и ошибки)."""

    class Status(models.TextChoices):
        OK = "ok", _("успешно")
        PARTIAL = "partial", _("частично")
        ERROR = "error", _("ошибка")

    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    provider = models.CharField(max_length=20)
    kind = models.CharField(max_length=40)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ERROR)
    stats = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=500, blank=True)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-started_at"]


class AIRequest(models.Model):
    """Журнал вызовов текстового ИИ: лимиты, расходы, ошибки. Без текста запроса и без секретов."""

    class Status(models.TextChoices):
        OK = "ok", _("успешно")
        BLOCKED = "blocked", _("не отправлен (настройки/лимит)")
        ERROR = "error", _("ошибка")
        REFUSED = "refused", _("отказ модели")
        TRUNCATED = "truncated", _("ответ обрезан")
        INVALID = "invalid", _("ответ не прошёл проверку")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    purpose = models.CharField(max_length=60)
    object_ref = models.CharField(max_length=120, blank=True)
    model = models.CharField(max_length=80, blank=True)
    served_model = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices)
    error_category = models.CharField(max_length=30, blank=True)
    error_message = models.CharField(max_length=300, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    duration_ms = models.PositiveIntegerField(default=0)
    request_id = models.CharField(max_length=120, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="+")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["org", "created_at"])]

    @property
    def was_sent(self):
        return self.status != self.Status.BLOCKED
