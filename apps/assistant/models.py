"""ИИ-помощник, запросы в HR и конфиденциальный канал (SPEC §11; этап 07).

История чата личная: её видит только владелец (не руководитель, не наставник). Конфиденциальные
сообщения видят только сотрудник и HR с отдельным разрешением; в ИИ они не передаются.
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Organization

User = settings.AUTH_USER_MODEL


class ChatMessage(models.Model):
    class Role(models.TextChoices):
        USER = "user", _("вопрос")
        ASSISTANT = "assistant", _("ответ")

    class Outcome(models.TextChoices):
        ANSWERED = "answered", _("ответ по источникам")
        UNKNOWN = "unknown", _("ответа нет в базе знаний")
        REFUSED = "refused", _("отказ (контрольный тест)")
        ERROR = "error", _("ИИ недоступен")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="chat_messages")
    role = models.CharField(max_length=20, choices=Role.choices)
    text = models.TextField()
    outcome = models.CharField(max_length=20, choices=Outcome.choices, blank=True)
    sources = models.JSONField(default=list, blank=True)  # [{"id","document","title","version","page"}]
    ai_request = models.ForeignKey("integrations.AIRequest", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    help_request = models.ForeignKey("HelpRequest", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at"]


class HelpRequest(models.Model):
    """Запрос на помощь (тикет HR): вопрос, на который нет ответа в утверждённых документах."""

    class Status(models.TextChoices):
        OPEN = "open", _("открыт")
        ANSWERED = "answered", _("отвечен")
        CLOSED = "closed", _("закрыт")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    author = models.ForeignKey(User, on_delete=models.CASCADE, related_name="help_requests")
    question = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    answer = models.TextField(blank=True)
    answered_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    answered_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class ConfidentialMessage(models.Model):
    """Конфиденциальный канал: сотрудник ↔ уполномоченный HR. Без ИИ, без пересылки руководителю."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    employee_user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="confidential_threads")
    author = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    from_hr = models.BooleanField(default=False)
    text = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at"]
        permissions = [("view_confidential", "Читает конфиденциальный канал (уполномоченный HR)")]
