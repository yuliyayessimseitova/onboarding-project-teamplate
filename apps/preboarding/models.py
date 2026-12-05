"""Пребординг (SPEC §7): карточка случая и заявки службам.

- Статусы оффера и подтверждения даты — раздельные поля; запуск только при обоих.
- Один case на эпизод занятости (OneToOne), пакет заявок создаётся один раз.
- Заявки — внутренние задачи прототипа. Отметка «выполнено» означает «служба подтвердила»,
  а не фактическую выдачу доступов системой (система доступы не выдаёт).
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Employee, EmploymentEpisode, Organization
from apps.directory.models import Department, EquipmentPackage, JobProfile, Location, ServiceContact, WorkSchedule


class PreboardingCase(models.Model):
    class Status(models.TextChoices):
        WAITING = "waiting", _("ожидает подтверждения оффера и даты")
        ACTIVE = "active", _("подготовка к выходу")
        STARTED = "started", _("сотрудник вышел")
        CANCELLED = "cancelled", _("отменён (отказ от выхода)")

    class PlanSource(models.TextChoices):
        TEMPLATE = "template", _("утверждённый план из базы знаний")
        JD_UPLOAD = "jd_upload", _("загружена должностная инструкция")
        JD_EXISTING = "jd_existing", _("выбрана существующая должностная инструкция")
        NONE = "none", _("нет данных для плана")

    class PlanStatus(models.TextChoices):
        READY = "ready", _("шаблон плана есть")
        SOURCE_READY = "source_ready", _("есть источник для проекта плана (этап 04)")
        NEEDS_INFO = "needs_info", _("нужна информация")

    WORK_FORMATS = WorkSchedule.Format.choices

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    episode = models.OneToOneField(EmploymentEpisode, on_delete=models.PROTECT, related_name="preboarding")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.WAITING, db_index=True)
    personal_email = models.EmailField(_("личная почта для приветственного письма"))
    language = models.CharField(_("язык общения"), max_length=8, choices=settings.LANGUAGES, default="ru")
    start_at = models.DateTimeField(_("дата и время выхода"))
    offer_accepted = models.BooleanField(_("оффер принят"), default=False)
    offer_accepted_on = models.DateField(_("дата принятия оффера"), null=True, blank=True)
    date_confirmed = models.BooleanField(_("дата выхода подтверждена"), default=False)
    job_profile = models.ForeignKey(JobProfile, verbose_name=_("должность"), on_delete=models.PROTECT,
                                    related_name="+")
    department = models.ForeignKey(Department, verbose_name=_("подразделение"), null=True, blank=True,
                                   on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey(Location, verbose_name=_("локация"), on_delete=models.PROTECT, related_name="+")
    work_format = models.CharField(_("формат работы"), max_length=20, choices=WORK_FORMATS)
    schedule = models.ForeignKey(WorkSchedule, verbose_name=_("график"), null=True, blank=True,
                                 on_delete=models.PROTECT, related_name="+")
    greeter = models.ForeignKey(Employee, verbose_name=_("встречающий"), null=True, blank=True,
                                on_delete=models.PROTECT, related_name="+")
    backup_mentor = models.ForeignKey(Employee, verbose_name=_("резервный наставник"), null=True, blank=True,
                                      on_delete=models.PROTECT, related_name="+")
    packages = models.ManyToManyField(EquipmentPackage, verbose_name=_("пакеты оборудования и доступов"),
                                      blank=True, related_name="+")
    plan_source = models.CharField(max_length=20, choices=PlanSource.choices, default=PlanSource.NONE)
    plan_document = models.ForeignKey("knowledge.Document", null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="+")
    plan_template = models.ForeignKey("plans.PlanTemplate", null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="+")
    plan_status = models.CharField(max_length=20, choices=PlanStatus.choices, default=PlanStatus.NEEDS_INFO)
    schedule_version = models.PositiveIntegerField(default=1)
    cancel_reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["start_at"]

    def __str__(self):
        return f"{self.employee.full_name} — {self.start_at:%d.%m.%Y}"

    @property
    def employee(self):
        return self.episode.employee

    @property
    def is_launched(self) -> bool:
        return self.offer_accepted and self.date_confirmed


class ServiceRequest(models.Model):
    class Kind(models.TextChoices):
        IT = "it", _("IT: учётная запись, почта, доступы")
        EQUIPMENT = "equipment", _("оборудование")
        WORKPLACE = "workplace", _("рабочее место (АХО)")
        PASS = "pass", _("пропуск")
        SAFETY = "safety", _("СИЗ и инструктаж по безопасности")
        MENTOR = "mentor", _("наставник предупреждён")
        FIRST_DAY = "first_day", _("программа первого дня")
        PLAN = "plan", _("план адаптации")
        RETURN = "return", _("отмена / возврат ресурсов")

    class Status(models.TextChoices):
        NEW = "new", _("создана")
        SENT = "sent", _("направлена службе")
        IN_PROGRESS = "in_progress", _("в работе")
        DONE = "done", _("подтверждено службой")
        BLOCKED = "blocked", _("заблокирована")
        CANCELLED = "cancelled", _("отменена")

    OPEN_STATUSES = (Status.NEW, Status.SENT, Status.IN_PROGRESS, Status.BLOCKED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    case = models.ForeignKey(PreboardingCase, on_delete=models.CASCADE, related_name="requests")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    title = models.CharField(max_length=300)
    details = models.TextField(blank=True)
    service_contact = models.ForeignKey(ServiceContact, null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name="+")
    assignee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    package = models.ForeignKey(EquipmentPackage, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    critical = models.BooleanField(default=False)
    urgent = models.BooleanField(default=False)
    due_date = models.DateField()
    original_due_date = models.DateField()
    depends_on = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW, db_index=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["due_date", "-critical", "title"]
        constraints = [
            # Один пакет заявок на case: ключ — вид + пакет (+ признак возврата).
            models.UniqueConstraint(fields=["case", "kind", "package", "title"], name="service_request_unique"),
        ]

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES
