"""Кейсы, рубрики, диалоговая тренировка (SPEC §11; этап 07).

Балл считает код по рубрике (0–4 на критерий, веса → %). Модель даёт только предварительные оценки
по критериям с цитатами из ответа; цитаты проверяются на сервере. Если данных не хватает, критерий
и итог помечаются «недостаточно данных» — не 0. Итоговую оценку подтверждает человек.
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import EmploymentEpisode, Organization
from apps.directory.models import JobProfile

User = settings.AUTH_USER_MODEL


class Rubric(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    code = models.SlugField(max_length=60)
    title = models.CharField(max_length=200)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["org", "code"], name="rubric_unique_code")]

    def __str__(self):
        return self.title

    @property
    def approved_version(self):
        return self.versions.filter(status=RubricVersion.Status.APPROVED).order_by("-number").first()


class RubricVersion(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", _("черновик")
        APPROVED = "approved", _("утверждена")
        SUPERSEDED = "superseded", _("заменена новой")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    rubric = models.ForeignKey(Rubric, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    # [{"key","title","weight","description","levels":{"0": "...", "4": "..."}}]
    criteria = models.JSONField(default=list)
    # [{"label","answer","expected":{"key": score|null}}] — эталонные примеры для калибровки
    examples = models.JSONField(default=list, blank=True)
    pass_percent = models.PositiveIntegerField(default=70)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["rubric", "-number"]
        constraints = [models.UniqueConstraint(fields=["rubric", "number"], name="rubric_version_unique")]


class Scenario(models.Model):
    class Mode(models.TextChoices):
        WRITTEN = "written", _("письменный кейс")
        DIALOG = "dialog", _("диалоговая тренировка")
        VOICE = "voice", _("голосовая тренировка")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    code = models.SlugField(max_length=60)
    mode = models.CharField(max_length=20, choices=Mode.choices)
    job_profiles = models.ManyToManyField(JobProfile, blank=True, related_name="+")
    rubric = models.ForeignKey(Rubric, on_delete=models.PROTECT, related_name="scenarios")
    content = models.JSONField(default=dict)       # {"ru": {"title","task","persona"}, "kk": ..., "en": ...}
    translations = models.JSONField(default=dict)  # {"ru": "approved", "kk": "draft", ...}
    remedial_module = models.ForeignKey("learning.LearningModule", null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name="+")
    max_turns = models.PositiveIntegerField(default=6)
    is_active = models.BooleanField(default=True)
    is_demo = models.BooleanField(default=False)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["org", "code"], name="scenario_unique_code")]

    def text(self, lang="ru"):
        return self.content.get(lang) or self.content.get("ru") or {}


class CaseAttempt(models.Model):
    class Status(models.TextChoices):
        IN_DIALOG = "in_dialog", _("диалог идёт")
        PRELIMINARY = "preliminary", _("предварительная оценка")
        INSUFFICIENT = "insufficient", _("недостаточно данных")
        ERROR = "error", _("оценка не выполнена")
        REVIEWED = "reviewed", _("проверено человеком")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, on_delete=models.CASCADE, related_name="case_attempts")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    scenario = models.ForeignKey(Scenario, on_delete=models.PROTECT, related_name="attempts")
    rubric_version = models.ForeignKey(RubricVersion, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField(default=1)
    answer = models.TextField(blank=True)
    transcript = models.JSONField(default=list, blank=True)  # [{"role": "employee|customer", "text"}]
    status = models.CharField(max_length=20, choices=Status.choices)
    # [{"key","score","evidence":[...],"explanation","insufficient"}]
    scores = models.JSONField(default=list, blank=True)
    total_percent = models.PositiveIntegerField(null=True, blank=True)
    summary = models.TextField(blank=True)
    error = models.CharField(max_length=300, blank=True)
    ai_requests = models.ManyToManyField("integrations.AIRequest", blank=True, related_name="+")
    appeal = models.TextField(blank=True)
    reviewer = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    review_scores = models.JSONField(default=list, blank=True)
    review_percent = models.PositiveIntegerField(null=True, blank=True)
    review_comment = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["episode", "scenario", "number"], name="case_attempt_number")]

    @property
    def final_percent(self):
        return self.review_percent if self.status == self.Status.REVIEWED else self.total_percent


class VoiceSession(models.Model):
    """Живая голосовая тренировка (OpenAI Realtime, WebRTC). Звук не хранится — только текст реплик."""

    class Status(models.TextChoices):
        CREATED = "created", _("создана, микрофон не включён")
        ACTIVE = "active", _("идёт разговор")
        ENDED = "ended", _("завершена")
        ERROR = "error", _("ошибка, сессия закрыта")

    class EndReason(models.TextChoices):
        USER = "user", _("остановлена пользователем")
        TIMEOUT = "timeout", _("истекло время")
        NETWORK = "network", _("ошибка сети/провайдера")
        ABANDONED = "abandoned", _("не начата")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, on_delete=models.CASCADE, related_name="voice_sessions")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    scenario = models.ForeignKey(Scenario, on_delete=models.PROTECT, related_name="voice_sessions")
    language = models.CharField(max_length=5)
    pseudonym = models.CharField(max_length=40)
    consent_at = models.DateTimeField()
    consent_version = models.CharField(max_length=20)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CREATED)
    model = models.CharField(max_length=80)
    provider_call_id = models.CharField(max_length=120, blank=True)
    max_minutes = models.PositiveIntegerField()
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    end_reason = models.CharField(max_length=20, choices=EndReason.choices, blank=True)
    capture_done = models.BooleanField(default=False)
    error = models.CharField(max_length=300, blank=True)
    cost_estimate_usd = models.DecimalField(max_digits=8, decimal_places=3, default=0)
    attempt = models.OneToOneField(CaseAttempt, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="voice_session")
    purge_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    @property
    def duration_seconds(self):
        if self.started_at and self.ended_at:
            return int((self.ended_at - self.started_at).total_seconds())
        return 0


class VoiceTurn(models.Model):
    """Реплика, полученная СЕРВЕРОМ от провайдера (sideband). Субтитры браузера не считаются источником."""

    session = models.ForeignKey(VoiceSession, on_delete=models.CASCADE, related_name="turns")
    role = models.CharField(max_length=20)  # employee | customer
    text = models.TextField()
    item_id = models.CharField(max_length=80, blank=True)
    seconds = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["session", "item_id", "role"], name="voice_turn_unique_item")]
