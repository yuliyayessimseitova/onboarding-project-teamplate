"""Профили успешности, шаблоны и индивидуальные планы адаптации (SPEC §8, §16; этап 04).

Задачи версии хранятся как список словарей (схема — apps.plans.schema). Версия неизменяема после
создания: любое редактирование создаёт новую версию (история и diff). Утверждённая версия, по
которой запущен план, становится baseline; текущие сроки задач живут в PlanTask и не переписывают
baseline (просрочка относительно baseline сохраняется — A28).
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import EmploymentEpisode, Organization
from apps.directory.models import JobProfile

User = settings.AUTH_USER_MODEL


class VersionStatus(models.TextChoices):
    DRAFT = "draft", _("черновик")
    REVIEW = "review", _("на согласовании")
    APPROVED = "approved", _("утверждена")
    SUPERSEDED = "superseded", _("заменена новой")
    REJECTED = "rejected", _("отклонена")


class RoleSuccessProfile(models.Model):
    """Role Success Profile: версия на должность. Утверждённая версия не редактируется."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    job_profile = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name="success_profiles")
    number = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=VersionStatus.choices, default=VersionStatus.DRAFT)
    adaptation_days = models.PositiveIntegerField(_("срок адаптации, дней"), default=90)
    knowledge = models.TextField(_("необходимые знания"), blank=True)
    competencies = models.TextField(_("компетенции"), blank=True)
    allowed_tasks = models.TextField(_("разрешённые рабочие задачи"), blank=True)
    metric_quantity = models.TextField(_("показатель количества"), blank=True)
    metric_quality = models.TextField(_("показатель качества"), blank=True)
    metric_autonomy = models.TextField(_("показатель самостоятельности"), blank=True)
    result_confirmation = models.TextField(_("как подтверждается результат"), blank=True)
    conditions = models.TextField(_("условия и ресурсы"), blank=True)
    criteria_30 = models.TextField(_("критерии 30 дней"), blank=True)
    criteria_60 = models.TextField(_("критерии 60 дней"), blank=True)
    criteria_90 = models.TextField(_("критерии 90 дней"), blank=True)
    sustainability = models.TextField(_("устойчивость результата"), blank=True)
    clearances = models.TextField(_("обязательные допуски и инструктажи"), blank=True)
    demo_norms = models.BooleanField(_("нормы демонстрационные (не утверждённые нормативы компании)"), default=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)

    TEXT_FIELDS = ("knowledge", "competencies", "allowed_tasks", "metric_quantity", "metric_quality",
                   "metric_autonomy", "result_confirmation", "conditions", "criteria_30", "criteria_60",
                   "criteria_90", "sustainability", "clearances")

    class Meta:
        ordering = ["job_profile__title", "-number"]
        constraints = [models.UniqueConstraint(fields=["job_profile", "number"], name="success_profile_unique_number")]

    def __str__(self):
        return f"{self.job_profile.title} v{self.number}"


class PlanTemplate(models.Model):
    """Шаблон плана для должности. Содержание — в версиях; выбирать можно только утверждённую."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    job_profile = models.ForeignKey(JobProfile, on_delete=models.CASCADE, related_name="plan_templates")
    code = models.SlugField(max_length=60)
    title = models.CharField(_("название"), max_length=200)
    language = models.CharField(max_length=5, default="ru")
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["title"]
        constraints = [models.UniqueConstraint(fields=["org", "code"], name="plan_template_unique_code")]

    def __str__(self):
        return self.title

    @property
    def approved_version(self):
        return self.versions.filter(status=VersionStatus.APPROVED).order_by("-number").first()

    @property
    def latest_version(self):
        return self.versions.order_by("-number").first()


class PlanTemplateVersion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    template = models.ForeignKey(PlanTemplate, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=VersionStatus.choices, default=VersionStatus.DRAFT)
    duration_days = models.PositiveIntegerField(default=90)
    tasks = models.JSONField(default=list)
    note = models.CharField(max_length=300, blank=True)
    source_document = models.ForeignKey("knowledge.Document", null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name="+")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["template", "-number"]
        constraints = [models.UniqueConstraint(fields=["template", "number"], name="plan_template_version_unique")]


class IndividualPlan(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", _("черновик")
        REVIEW = "review", _("на согласовании у руководителя")
        REVISION = "revision_requested", _("возвращён на доработку")
        APPROVED = "approved", _("утверждён, ждёт выхода")
        ACTIVE = "active", _("активен")
        COMPLETED = "completed", _("завершён")
        CLOSED = "closed", _("закрыт")
        REJECTED = "rejected", _("отклонён")

    class Generation(models.TextChoices):
        NONE = "none", _("не запрашивалась")
        QUEUED = "queued", _("в очереди")
        RUNNING = "running", _("выполняется")
        DONE = "done", _("готово")
        FAILED = "failed", _("ошибка")

    EDITABLE = (Status.DRAFT, Status.REVIEW, Status.REVISION, Status.APPROVED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    episode = models.OneToOneField(EmploymentEpisode, on_delete=models.CASCADE, related_name="plan")
    job_profile = models.ForeignKey(JobProfile, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    lock_version = models.PositiveIntegerField(default=0)
    current_version = models.ForeignKey("PlanVersion", null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name="+")
    approved_version = models.ForeignKey("PlanVersion", null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name="+")
    baseline_version = models.ForeignKey("PlanVersion", null=True, blank=True, on_delete=models.PROTECT,
                                         related_name="+")
    generation = models.CharField(max_length=20, choices=Generation.choices, default=Generation.NONE)
    generation_error = models.CharField(max_length=300, blank=True)
    generation_attempt = models.PositiveIntegerField(default=0)
    generation_document = models.ForeignKey("knowledge.Document", null=True, blank=True, on_delete=models.SET_NULL,
                                            related_name="+")
    approval_due = models.DateField(null=True, blank=True)
    reminders_sent = models.PositiveIntegerField(default=0)
    activated_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"План: {self.episode.employee.full_name}"

    @property
    def editable(self):
        return self.status in self.EDITABLE


class PlanVersion(models.Model):
    class Origin(models.TextChoices):
        TEMPLATE = "template", _("из утверждённого шаблона")
        AI = "ai", _("проект ИИ по должностной инструкции")
        EDIT = "edit", _("редактирование в приложении")
        IMPORT = "import", _("импорт XLSX")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    plan = models.ForeignKey(IndividualPlan, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=VersionStatus.choices, default=VersionStatus.DRAFT)
    origin = models.CharField(max_length=20, choices=Origin.choices)
    based_on = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    duration_days = models.PositiveIntegerField(default=90)
    tasks = models.JSONField(default=list)
    summary = models.TextField(blank=True)
    gaps = models.JSONField(default=list, blank=True)
    questions = models.JSONField(default=list, blank=True)
    sources = models.JSONField(default=list, blank=True)
    template_version = models.ForeignKey(PlanTemplateVersion, null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name="+")
    ai_request = models.ForeignKey("integrations.AIRequest", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    note = models.CharField(_("комментарий к версии"), max_length=500, blank=True)
    author = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["plan", "-number"]
        constraints = [models.UniqueConstraint(fields=["plan", "number"], name="plan_version_unique_number")]

    def __str__(self):
        return f"v{self.number}"


class PlanComment(models.Model):
    plan = models.ForeignKey(IndividualPlan, on_delete=models.CASCADE, related_name="comments")
    version = models.ForeignKey(PlanVersion, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    task_id = models.CharField(max_length=40, blank=True)
    author = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    text = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at"]


class PlanDecision(models.Model):
    """Журнал решений по конкретной версии: кто, когда, что (append-only)."""

    class Kind(models.TextChoices):
        SUBMITTED = "submitted", _("отправлен на согласование")
        CHECKED = "checked", _("проверка правилами")
        APPROVED = "approved", _("утверждён")
        REVISION = "revision", _("запрошена доработка")
        REJECTED = "rejected", _("отклонён")
        ACTIVATED = "activated", _("активирован")
        REMINDER = "reminder", _("напоминание о согласовании")
        ESCALATED = "escalated", _("эскалация HR")

    plan = models.ForeignKey(IndividualPlan, on_delete=models.CASCADE, related_name="decisions")
    version = models.ForeignKey(PlanVersion, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    comment = models.TextField(blank=True)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class PlanTask(models.Model):
    """Задача активного плана. baseline_due_date неизменяем; due_date — актуальный срок."""

    class Status(models.TextChoices):
        PLANNED = "planned", _("запланирована")
        IN_PROGRESS = "in_progress", _("в работе")
        SUBMITTED = "submitted", _("ждёт подтверждения")
        DONE = "done", _("выполнена")
        CANCELLED = "cancelled", _("отменена")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    plan = models.ForeignKey(IndividualPlan, on_delete=models.CASCADE, related_name="tasks")
    task_id = models.CharField(max_length=40)
    data = models.JSONField(default=dict)
    title = models.CharField(max_length=300)
    task_type = models.CharField(max_length=20)
    stage = models.CharField(max_length=20)
    mandatory = models.BooleanField(default=False)
    baseline_due_date = models.DateField()
    due_date = models.DateField(db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PLANNED)
    completed_at = models.DateField(null=True, blank=True)
    evidence_text = models.TextField(blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    review_comment = models.TextField(blank=True)
    blocker_text = models.CharField(max_length=500, blank=True)
    blocker_at = models.DateTimeField(null=True, blank=True)
    blocker_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    blocker_resolution = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["due_date", "task_id"]
        constraints = [models.UniqueConstraint(fields=["plan", "task_id"], name="plan_task_unique_id")]

    def __str__(self):
        return self.title


class PlanTaskChange(models.Model):
    task = models.ForeignKey(PlanTask, on_delete=models.CASCADE, related_name="changes")
    old_due = models.DateField()
    new_due = models.DateField()
    reason = models.CharField(max_length=300)
    actor = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
