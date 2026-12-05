"""Анкеты, завершение адаптации и уход (SPEC §13; этап 09).

Ответы добровольные; пропуск, N/A и «предпочитаю не отвечать» — допустимые значения, а не недовольство.
Опрос не анонимный (привязан к случаю), но тексты видит только HR с разрешением `surveys.view_responses`;
руководители видят только агрегаты с подавлением малых групп. Официальная причина увольнения (HR-учёт)
хранится отдельно от ответа exit-анкеты. Exit-токен одноразовый, ограничен сроком, хранится только хеш.
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import EmploymentEpisode, Organization

User = settings.AUTH_USER_MODEL


class Kind(models.TextChoices):
    PULSE = "pulse", _("пульс-опрос")
    FINAL = "final", _("итоговая анкета")
    EXIT = "exit", _("анкета при уходе")


class SurveyVersion(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", _("черновик")
        APPROVED = "approved", _("утверждена")
        SUPERSEDED = "superseded", _("заменена новой")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    # [{"key","type": scale|text|yesno|multi|single, "text": {"ru","kk","en"}, "options": [{"key","text":{...}}]}]
    questions = models.JSONField(default=list)
    translations = models.JSONField(default=dict)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["kind", "-number"]
        constraints = [models.UniqueConstraint(fields=["org", "kind", "number"], name="survey_version_unique")]
        permissions = [("view_responses", "Читает индивидуальные ответы анкет (уполномоченный HR)")]


class Invitation(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", _("ожидает ответа")
        SUBMITTED = "submitted", _("ответ получен")
        DECLINED = "declined", _("отказ отвечать")
        EXPIRED = "expired", _("срок истёк")
        CANCELLED = "cancelled", _("отменена")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, on_delete=models.CASCADE, related_name="survey_invitations")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    day = models.PositiveIntegerField(default=0)  # день адаптации для пульса; 0 — итоговая/exit
    version = models.ForeignKey(SurveyVersion, on_delete=models.PROTECT, related_name="+")
    available_from = models.DateField()
    expires_on = models.DateField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    cancel_reason = models.CharField(max_length=200, blank=True)
    token_hash = models.CharField(max_length=64, blank=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["available_from"]
        constraints = [models.UniqueConstraint(fields=["episode", "kind", "day"], name="invitation_unique_slot")]


class Response(models.Model):
    invitation = models.OneToOneField(Invitation, on_delete=models.CASCADE, related_name="response")
    answers = models.JSONField(default=dict)  # {key: value | "na" | "prefer_not" | None}
    language = models.CharField(max_length=5, default="ru")
    contact_request = models.BooleanField(default=False)  # «хочу поговорить с HR лично»
    submitted_at = models.DateTimeField(default=timezone.now)


class Termination(models.Model):
    """Кадровое событие увольнения — решение уполномоченного человека (HR), не агента."""

    class Reason(models.TextChoices):  # официальная категория из HR-учёта, без подробностей
        OWN = "own_wish", _("по собственному желанию")
        AGREEMENT = "agreement", _("по соглашению сторон")
        PROBATION = "probation", _("не прошёл испытательный срок")
        CONTRACT_END = "contract_end", _("окончание срочного договора")
        OTHER = "other", _("иное")

    class Voluntary(models.TextChoices):
        VOLUNTARY = "voluntary", _("добровольное")
        INVOLUNTARY = "involuntary", _("недобровольное")
        UNKNOWN = "unknown", _("не указано")

    episode = models.OneToOneField(EmploymentEpisode, on_delete=models.CASCADE, related_name="termination")
    date = models.DateField()
    reason = models.CharField(max_length=20, choices=Reason.choices)
    voluntary = models.CharField(max_length=20, choices=Voluntary.choices, default=Voluntary.UNKNOWN)
    note = models.CharField(_("служебное примечание"), max_length=300, blank=True)
    decided_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)


class Completion(models.Model):
    """Завершение адаптации (в т. ч. раннее) — подтверждение руководителя или HR."""

    episode = models.OneToOneField(EmploymentEpisode, on_delete=models.CASCADE, related_name="completion")
    date = models.DateField()
    early = models.BooleanField(default=False)
    comment = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
