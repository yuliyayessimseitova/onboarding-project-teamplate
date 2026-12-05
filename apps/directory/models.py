"""Справочники организации (SPEC §6).

Общие правила для каждого справочника:
- org — организация; code — стабильный идентификатор для импорта (уникален в org);
- owner — ответственный за актуальность; is_active — деактивация вместо удаления;
- version — растёт при каждом изменении; effective_from/to — срок действия;
- каждое изменение пишется в DirectoryChange (кто, когда, что было и что стало).
"""
import uuid

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Employee, Organization


class DirectoryEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    code = models.SlugField(_("код"), max_length=64, help_text=_("Стабильный код для импорта: латиница, цифры, дефис."))
    owner = models.ForeignKey(
        Employee, verbose_name=_("владелец"), null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    is_active = models.BooleanField(_("активен"), default=True)
    version = models.PositiveIntegerField(default=1, editable=False)
    effective_from = models.DateField(_("действует с"), null=True, blank=True)
    effective_to = models.DateField(_("действует по"), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False, on_delete=models.SET_NULL, related_name="+"
    )

    # Поля, которые показываются в таблице и выгружаются/загружаются при импорте.
    LIST_FIELDS: tuple = ("code", "name")

    class Meta:
        abstract = True

    def __str__(self):
        return getattr(self, "name", None) or getattr(self, "title", None) or self.code

    @property
    def is_expired(self) -> bool:
        return bool(self.effective_to and self.effective_to < timezone.localdate())


def _unique_code(model_name: str):
    return [models.UniqueConstraint(fields=["org", "code"], name=f"{model_name}_unique_code_per_org")]


class Department(DirectoryEntry):
    name = models.CharField(_("название"), max_length=200)
    parent = models.ForeignKey(
        "self", verbose_name=_("вышестоящее подразделение"), null=True, blank=True, on_delete=models.PROTECT,
        related_name="children",
    )
    head = models.ForeignKey(
        Employee, verbose_name=_("руководитель"), null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    is_production = models.BooleanField(_("производственное"), default=False)

    class Meta:
        verbose_name = _("подразделение")
        verbose_name_plural = _("подразделения")
        ordering = ["name"]
        constraints = _unique_code("department")


class JobProfile(DirectoryEntry):
    class Status(models.TextChoices):
        DRAFT = "draft", _("черновик")
        APPROVED = "approved", _("утверждена")

    title = models.CharField(_("название должности"), max_length=200)
    department = models.ForeignKey(
        Department, verbose_name=_("подразделение"), null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    status = models.CharField(_("статус"), max_length=20, choices=Status.choices, default=Status.DRAFT)
    description = models.TextField(_("краткое описание"), blank=True)
    safety_clearance_required = models.BooleanField(
        _("нужны допуски и инструктажи по безопасности"), default=False
    )

    class Meta:
        verbose_name = _("должность")
        verbose_name_plural = _("должности")
        ordering = ["title"]
        constraints = _unique_code("jobprofile")


class Location(DirectoryEntry):
    name = models.CharField(_("название"), max_length=200)
    address = models.CharField(_("адрес"), max_length=300, blank=True)
    map_url = models.URLField(_("ссылка на карту"), blank=True)
    pass_procedure = models.TextField(_("пропуск"), blank=True)
    meals = models.TextField(_("питание"), blank=True)
    kitchen = models.BooleanField(_("есть кухня"), null=True, blank=True)
    microwave = models.BooleanField(_("есть микроволновка"), null=True, blank=True)
    parking = models.TextField(_("парковка"), blank=True)
    documents_to_bring = models.TextField(_("документы в первый день"), blank=True)
    greeter = models.ForeignKey(
        Employee, verbose_name=_("встречающий"), null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    language = models.CharField(_("основной язык"), max_length=8, choices=settings.LANGUAGES, default="ru")

    class Meta:
        verbose_name = _("локация")
        verbose_name_plural = _("локации")
        ordering = ["name"]
        constraints = _unique_code("location")


class WorkSchedule(DirectoryEntry):
    class Format(models.TextChoices):
        OFFICE = "office", _("офис")
        HYBRID = "hybrid", _("гибрид")
        REMOTE = "remote", _("удалённо")
        PRODUCTION = "production", _("производство")
        ROTATION = "rotation", _("вахта")

    name = models.CharField(_("название"), max_length=200)
    work_format = models.CharField(_("формат работы"), max_length=20, choices=Format.choices, default=Format.OFFICE)
    workdays = models.CharField(_("рабочие дни недели"), max_length=20, blank=True, help_text=_("Например: 1,2,3,4,5"))
    start_time = models.TimeField(_("начало"), null=True, blank=True)
    end_time = models.TimeField(_("окончание"), null=True, blank=True)
    description = models.TextField(_("описание смен"), blank=True)

    class Meta:
        verbose_name = _("график работы")
        verbose_name_plural = _("графики работы")
        ordering = ["name"]
        constraints = _unique_code("workschedule")


class EquipmentPackage(DirectoryEntry):
    class Kind(models.TextChoices):
        IT = "it", _("IT: техника и доступы")
        ADMIN = "admin", _("АХО: рабочее место")
        SAFETY = "safety", _("СИЗ и безопасность")

    name = models.CharField(_("название"), max_length=200)
    kind = models.CharField(_("тип"), max_length=20, choices=Kind.choices, default=Kind.IT)
    job_profile = models.ForeignKey(
        JobProfile, verbose_name=_("должность"), null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    items = models.TextField(_("состав"), blank=True, help_text=_("По одному пункту в строке."))
    lead_time_days = models.PositiveIntegerField(_("срок подготовки, рабочих дней"), null=True, blank=True)

    class Meta:
        verbose_name = _("пакет оборудования и доступов")
        verbose_name_plural = _("пакеты оборудования и доступов")
        ordering = ["name"]
        constraints = _unique_code("equipmentpackage")


class ServiceContact(DirectoryEntry):
    class Service(models.TextChoices):
        IT = "it", _("IT")
        ADMIN = "admin", _("АХО")
        SECURITY = "security", _("служба безопасности / пропуск")
        HR = "hr", _("HR")
        FINANCE = "finance", _("финансы")
        OTHER = "other", _("другое")

    name = models.CharField(_("название"), max_length=200)
    service = models.CharField(_("служба"), max_length=20, choices=Service.choices, default=Service.OTHER)
    email = models.EmailField(_("email"), blank=True)
    phone = models.CharField(_("телефон"), max_length=50, blank=True)
    hours = models.CharField(_("часы работы"), max_length=100, blank=True)

    class Meta:
        verbose_name = _("контакт службы")
        verbose_name_plural = _("контакты служб")
        ordering = ["name"]
        constraints = _unique_code("servicecontact")


class WorkRelation(DirectoryEntry):
    """Матрица рабочих связей: к кому по какому вопросу обращаться новичку в должности."""

    name = models.CharField(_("вопрос / тема"), max_length=200)
    job_profile = models.ForeignKey(
        JobProfile, verbose_name=_("для должности"), on_delete=models.PROTECT, related_name="+"
    )
    contact = models.ForeignKey(
        Employee, verbose_name=_("к кому обращаться"), null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+",
    )
    department = models.ForeignKey(
        Department, verbose_name=_("или подразделение"), null=True, blank=True, on_delete=models.PROTECT,
        related_name="+",
    )
    is_key_dependency = models.BooleanField(
        _("ключевая рабочая зависимость (личная встреча)"), default=False
    )

    class Meta:
        verbose_name = _("рабочая связь")
        verbose_name_plural = _("матрица рабочих связей")
        ordering = ["name"]
        constraints = _unique_code("workrelation")


class MentorProfile(DirectoryEntry):
    """Кто может быть наставником и для каких должностей."""

    name = models.CharField(_("примечание"), max_length=200, blank=True)
    employee = models.ForeignKey(Employee, verbose_name=_("сотрудник"), on_delete=models.PROTECT, related_name="+")
    job_profiles = models.ManyToManyField(JobProfile, verbose_name=_("для должностей"), blank=True, related_name="+")
    max_mentees = models.PositiveIntegerField(_("максимум подопечных одновременно"), default=2)
    is_backup = models.BooleanField(_("резервный наставник"), default=False)

    class Meta:
        verbose_name = _("наставник")
        verbose_name_plural = _("наставники")
        constraints = _unique_code("mentorprofile")

    def __str__(self):
        return self.employee.full_name if self.employee_id else self.code


class EmployeeAssignment(models.Model):
    """Должность, подразделение, локация и график сотрудника (для доступа к документам и плана)."""

    employee = models.OneToOneField(Employee, on_delete=models.CASCADE, related_name="assignment")
    job_profile = models.ForeignKey(JobProfile, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    schedule = models.ForeignKey(WorkSchedule, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("назначение сотрудника")
        verbose_name_plural = _("назначения сотрудников")


class Holiday(models.Model):
    """Нерабочие праздничные дни организации (вводит HR; в демо-данных не заполняются)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    date = models.DateField(_("дата"))
    name = models.CharField(_("название"), max_length=200)

    class Meta:
        verbose_name = _("праздничный день")
        verbose_name_plural = _("праздничные дни")
        constraints = [models.UniqueConstraint(fields=["org", "date"], name="holiday_unique_date_per_org")]
        ordering = ["date"]


class DirectoryChange(models.Model):
    """Журнал изменений справочников (только добавление записей)."""

    class Action(models.TextChoices):
        CREATE = "create", _("создание")
        UPDATE = "update", _("изменение")
        DEACTIVATE = "deactivate", _("деактивация")
        ACTIVATE = "activate", _("активация")
        IMPORT_CREATE = "import_create", _("создание при импорте")
        IMPORT_UPDATE = "import_update", _("изменение при импорте")

    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    content_type = models.ForeignKey(ContentType, on_delete=models.PROTECT)
    object_id = models.CharField(max_length=64)
    target = GenericForeignKey("content_type", "object_id")
    object_label = models.CharField(max_length=300)
    action = models.CharField(max_length=20, choices=Action.choices)
    version = models.PositiveIntegerField()
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    import_batch = models.ForeignKey("directory.ImportBatch", null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["content_type", "object_id"])]


class ImportBatch(models.Model):
    """Пакет импорта: разобранные строки, маппинг, проверка и результат применения."""

    class Status(models.TextChoices):
        PREVIEW = "preview", _("предпросмотр")
        APPLIED = "applied", _("применён")
        CANCELLED = "cancelled", _("отменён")

    class Source(models.TextChoices):
        CSV = "csv", "CSV"
        XLSX = "xlsx", "XLSX"
        SHEETS = "sheets", "Google Sheets"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=40)
    source = models.CharField(max_length=10, choices=Source.choices)
    source_name = models.CharField(max_length=255)
    headers = models.JSONField(default=list)
    rows = models.JSONField(default=list)
    mapping = models.JSONField(default=dict)
    allow_updates = models.BooleanField(default=False)
    result = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PREVIEW)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


def active_q(on_date=None) -> Q:
    on_date = on_date or timezone.localdate()
    return Q(is_active=True) & (Q(effective_to__isnull=True) | Q(effective_to__gte=on_date))
