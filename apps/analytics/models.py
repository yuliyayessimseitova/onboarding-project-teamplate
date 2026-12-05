"""Аналитика и совершенствование (SPEC §14; этап 10).

Метрики считает код по исходным записям (эпизоды, вехи, задачи, попытки, анкеты), а не хранит готовые числа.
Здесь — только то, чего нет в других модулях: подтверждённые вехи, сохранённые срезы, риски и вмешательства,
улучшения и сценарии ROI.
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import EmploymentEpisode, Organization

User = settings.AUTH_USER_MODEL


class Milestone(models.Model):
    """Подтверждённая веха: дата достижения и дата подтверждения хранятся раздельно."""

    class Kind(models.TextChoices):
        INDEPENDENCE = "independence", _("самостоятельность в согласованном объёме")
        PRODUCTIVITY = "productivity", _("все утверждённые критерии продуктивности")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, on_delete=models.CASCADE, related_name="milestones")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    achieved_on = models.DateField(_("дата достижения"))
    confirmed_on = models.DateField(_("дата подтверждения"))
    confirmed_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    evidence = models.TextField(_("подтверждение (факты)"))
    scope = models.CharField(_("объём самостоятельности / критерии"), max_length=300, blank=True)
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["episode", "kind"]
        constraints = [models.UniqueConstraint(fields=["episode", "kind"], name="milestone_unique_kind")]


class MetricSnapshot(models.Model):
    """Зафиксированный срез: версия паспорта, дата as_of, фильтры и рассчитанные значения."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    passport_version = models.CharField(max_length=20)
    as_of = models.DateField()
    filters = models.JSONField(default=dict)
    values = models.JSONField(default=dict)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class RiskCase(models.Model):
    """Объяснимый сигнал процесса (не скоринг человека): факты → гипотеза → действие → проверка эффекта."""

    class Status(models.TextChoices):
        OPEN = "open", _("открыт")
        ACTION = "action", _("действие назначено")
        VERIFY = "verify", _("ждёт проверки эффекта")
        CLOSED = "closed", _("закрыт: эффект подтверждён")
        DISMISSED = "dismissed", _("снят: сигнал не подтвердился")

    class Severity(models.TextChoices):
        HIGH = "high", _("высокая")
        MEDIUM = "medium", _("средняя")
        LOW = "low", _("низкая")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, on_delete=models.CASCADE, related_name="risk_cases")
    signal = models.CharField(max_length=40)
    source = models.CharField(max_length=200)
    detected_on = models.DateField()
    severity = models.CharField(max_length=10, choices=Severity.choices)
    facts = models.JSONField(default=list)
    hypothesis = models.TextField()
    owner_role = models.CharField(max_length=20)  # hr / manager / mentor / it
    action = models.TextField()
    check_on = models.DateField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    effect_note = models.TextField(blank=True)
    closed_on = models.DateField(null=True, blank=True)
    closed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    OPEN_STATUSES = (Status.OPEN, Status.ACTION, Status.VERIFY)

    class Meta:
        ordering = ["status", "-detected_on"]


class Intervention(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    risk = models.ForeignKey(RiskCase, on_delete=models.CASCADE, related_name="interventions")
    action = models.CharField(max_length=500)
    owner = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    due_on = models.DateField()
    done_on = models.DateField(null=True, blank=True)
    result = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["due_on"]


class Improvement(models.Model):
    """Improvement Lab: факты и качество данных → гипотеза → эксперимент → сравнение когорт → решение."""

    class Status(models.TextChoices):
        DRAFT = "draft", _("черновик гипотезы")
        APPROVED = "approved", _("эксперимент согласован")
        RUNNING = "running", _("эксперимент идёт")
        EVALUATED = "evaluated", _("оценён")
        REJECTED = "rejected", _("отклонён")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    title = models.CharField(max_length=200)
    scope = models.CharField(_("область (план/версия/группа)"), max_length=200)
    facts = models.TextField(_("факты (из данных)"))
    data_quality = models.TextField(_("качество данных и размер выборки"))
    alternatives = models.TextField(_("альтернативные объяснения"), blank=True)
    hypothesis = models.TextField(_("гипотеза"))
    action = models.TextField(_("изменение / действие"))
    owner = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    metric = models.CharField(_("метрика оценки"), max_length=40)
    success_criterion = models.CharField(_("критерий успеха"), max_length=300)
    baseline_from = models.DateField(_("когорта «до»: выход с"), null=True, blank=True)
    baseline_to = models.DateField(_("когорта «до»: выход по"), null=True, blank=True)
    test_from = models.DateField(_("когорта «после»: выход с"), null=True, blank=True)
    test_to = models.DateField(_("когорта «после»: выход по"), null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    result = models.JSONField(default=dict, blank=True)
    conclusion = models.TextField(blank=True)
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
