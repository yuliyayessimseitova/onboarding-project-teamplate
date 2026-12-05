"""Мини-LMS и геймификация (SPEC §10; этап 05).

Содержание модуля — в неизменяемой версии (шаги по языкам + ключи ответов). Статусы назначений
не хранятся флагами: они вычисляются из фактов (просмотры, попытки, проверки практики) — progress.py.
XP — журнал событий с уникальным ключом: повторный клик не начисляет второй раз. Рейтинга нет.
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import EmploymentEpisode, Organization
from apps.directory.models import JobProfile

User = settings.AUTH_USER_MODEL


class LearningModule(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    code = models.SlugField(max_length=60)
    job_profiles = models.ManyToManyField(JobProfile, blank=True, related_name="learning_modules",
                                          help_text="Пусто — для всех должностей.")
    mandatory = models.BooleanField(_("обязательный"), default=False)
    waivable = models.BooleanField(_("можно освободить решением HR"), default=True)
    prerequisites = models.ManyToManyField("self", symmetrical=False, blank=True, related_name="+")
    remedial = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                 help_text="Дополнительный микроурок при несданном тесте.")
    remedial_only = models.BooleanField(_("только дополнительный микроурок"), default=False,
                                        help_text="Не назначается по должности; назначается после несданного теста.")
    order = models.PositiveIntegerField(default=100)
    xp = models.PositiveIntegerField(default=30)
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["order", "code"]
        constraints = [models.UniqueConstraint(fields=["org", "code"], name="learning_module_unique_code")]

    def __str__(self):
        version = self.approved_version
        return version.title() if version else self.code

    @property
    def approved_version(self):
        return self.versions.filter(status=ModuleVersion.Status.APPROVED).order_by("-number").first()


class ModuleVersion(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", _("черновик")
        APPROVED = "approved", _("утверждена")
        SUPERSEDED = "superseded", _("заменена новой")
        REJECTED = "rejected", _("отклонена")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    module = models.ForeignKey(LearningModule, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    # {"ru": {"title", "summary", "steps": [...]}, "kk": {...}, "en": {...}}; ключи ответов — в steps (не в браузер)
    content = models.JSONField(default=dict)
    # {"ru": "approved", "kk": "draft", "en": "draft"} — черновой перевод не выдаётся за утверждённый
    translations = models.JSONField(default=dict)
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["module", "-number"]
        constraints = [models.UniqueConstraint(fields=["module", "number"], name="module_version_unique")]

    def title(self, lang="ru"):
        return (self.content.get(lang) or self.content.get("ru") or {}).get("title", self.module.code)

    def steps(self):
        """Структура шагов (ключи, типы) — по утверждённому русскому оригиналу."""
        return (self.content.get("ru") or {}).get("steps", [])


class Assignment(models.Model):
    class Source(models.TextChoices):
        ROLE = "role", _("по должности")
        HR = "hr", _("назначил HR")
        REMEDIAL = "remedial", _("дополнительный микроурок после теста")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, on_delete=models.CASCADE, related_name="learning")
    module = models.ForeignKey(LearningModule, on_delete=models.PROTECT, related_name="assignments")
    version = models.ForeignKey(ModuleVersion, on_delete=models.PROTECT, related_name="+")
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.ROLE)
    due_date = models.DateField(null=True, blank=True)
    waived_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    waived_at = models.DateTimeField(null=True, blank=True)
    waive_reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["module__order"]
        constraints = [models.UniqueConstraint(fields=["episode", "module"], name="assignment_unique_module")]


class StepView(models.Model):
    """Факт просмотра материала. Просмотр ≠ освоение: модуль завершают тесты и подтверждённая практика."""

    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="views")
    step_key = models.CharField(max_length=40)
    viewed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["assignment", "step_key"], name="step_view_unique")]


class Attempt(models.Model):
    """Попытка теста/кейса. Оценка считается кодом по ключу на сервере."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="attempts")
    step_key = models.CharField(max_length=40)
    answers = models.JSONField(default=dict)
    correct = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)
    score = models.PositiveIntegerField(default=0)  # проценты
    passed = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class PracticeSubmission(models.Model):
    class Status(models.TextChoices):
        SUBMITTED = "submitted", _("на проверке")
        APPROVED = "approved", _("подтверждено")
        REJECTED = "rejected", _("нужно доработать")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="submissions")
    step_key = models.CharField(max_length=40)
    text = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED)
    reviewer = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    review_comment = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class XPEvent(models.Model):
    """Начисление XP. Уникальный ключ события на эпизод — повтор не удваивает. Не кадровая оценка."""

    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, on_delete=models.CASCADE, related_name="xp_events")
    key = models.CharField(max_length=120)
    points = models.PositiveIntegerField()
    reason = models.CharField(max_length=300)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["episode", "key"], name="xp_event_unique_key")]


class Badge(models.Model):
    """Полученное личное достижение (правила — achievements.py). Одно на эпизод."""

    episode = models.ForeignKey(EmploymentEpisode, on_delete=models.CASCADE, related_name="badges")
    code = models.SlugField(max_length=40)
    awarded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["awarded_at"]
        constraints = [models.UniqueConstraint(fields=["episode", "code"], name="badge_unique_code")]
