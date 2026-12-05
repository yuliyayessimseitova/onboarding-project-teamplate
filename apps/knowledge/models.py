"""База знаний (SPEC §6): документы, версии, фрагменты с источником, ACL, зависимости, проверки.

- Новая версия = draft и НЕ заменяет утверждённую автоматически; утверждает человек.
- Текст документа — недоверенные данные: фразы-«инструкции» помечаются, но не исполняются.
- Файлы лежат в PRIVATE_MEDIA_ROOT и выдаются только через авторизованный endpoint.
"""
import uuid

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Employee, Organization, RoleAssignment
from apps.directory.models import JobProfile


class Document(models.Model):
    class Kind(models.TextChoices):
        REGULATION = "regulation", _("регламент")
        JOB_DESCRIPTION = "job_description", _("должностная инструкция")
        PLAN_TEMPLATE = "plan_template", _("шаблон плана адаптации")
        LEARNING = "learning", _("учебный материал")
        FIRST_DAY = "first_day", _("памятка первого дня")
        REFERENCE = "reference", _("справочный материал")
        OTHER = "other", _("другое")

    class Source(models.TextChoices):
        LOCAL = "local", _("загружен в приложение")
        GDRIVE = "gdrive", _("Google Drive")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    title = models.CharField(_("название"), max_length=300)
    kind = models.CharField(_("тип"), max_length=30, choices=Kind.choices, default=Kind.OTHER)
    language = models.CharField(_("язык"), max_length=8, choices=settings.LANGUAGES, default="ru")
    owner = models.ForeignKey(
        Employee, verbose_name=_("владелец"), null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.LOCAL)
    source_ref = models.CharField(_("источник (ID файла Drive)"), max_length=300, blank=True)
    drive_folder = models.ForeignKey(
        "integrations.AllowedDriveFolder", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # ACL: кто кроме HR может читать утверждённую версию (по умолчанию — только HR).
    for_managers = models.BooleanField(_("доступно руководителям"), default=False)
    for_mentors = models.BooleanField(_("доступно наставникам"), default=False)
    for_employees = models.BooleanField(_("доступно новым сотрудникам"), default=False)
    audience_job_profiles = models.ManyToManyField(
        JobProfile, verbose_name=_("только для должностей"), blank=True, related_name="+"
    )
    review_interval_months = models.PositiveIntegerField(_("проверять каждые, мес."), default=12)
    next_review_at = models.DateField(_("следующая проверка"), null=True, blank=True)
    last_reviewed_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]
        constraints = [
            models.UniqueConstraint(
                fields=["org", "source_ref"], condition=~models.Q(source_ref=""), name="document_unique_source_per_org"
            ),
        ]

    def __str__(self):
        return self.title

    @property
    def approved_version(self):
        return self.versions.filter(status=DocumentVersion.Status.APPROVED).order_by("-number").first()

    @property
    def latest_version(self):
        return self.versions.order_by("-number").first()

    @property
    def pending_drafts(self):
        approved = self.approved_version
        qs = self.versions.filter(status=DocumentVersion.Status.DRAFT)
        if approved:
            qs = qs.filter(number__gt=approved.number)
        return qs


class DocumentVersion(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", _("черновик")
        APPROVED = "approved", _("утверждена")
        SUPERSEDED = "superseded", _("заменена")
        REJECTED = "rejected", _("отклонена")

    class Extraction(models.TextChoices):
        OK = "ok", _("текст извлечён")
        NEEDS_OCR = "needs_ocr", _("нужен OCR / ручной ввод")
        FAILED = "failed", _("ошибка извлечения")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    file_name = models.CharField(max_length=255)
    file_path = models.CharField(max_length=500, help_text="Путь относительно PRIVATE_MEDIA_ROOT.")
    mime_type = models.CharField(max_length=120)
    size = models.PositiveIntegerField()
    checksum = models.CharField(max_length=64, db_index=True)
    extraction_status = models.CharField(max_length=20, choices=Extraction.choices)
    extraction_note = models.CharField(max_length=300, blank=True)
    page_count = models.PositiveIntegerField(null=True, blank=True)
    has_instruction_like_text = models.BooleanField(default=False)
    source_modified_at = models.DateTimeField(null=True, blank=True)
    source_revision = models.CharField(max_length=200, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_comment = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-number"]
        constraints = [models.UniqueConstraint(fields=["document", "number"], name="version_unique_number")]


class DocumentChunk(models.Model):
    version = models.ForeignKey(DocumentVersion, on_delete=models.CASCADE, related_name="chunks")
    seq = models.PositiveIntegerField()
    page = models.PositiveIntegerField(null=True, blank=True)
    section = models.CharField(max_length=300, blank=True)
    text = models.TextField()
    instruction_like = models.BooleanField(default=False)

    class Meta:
        ordering = ["seq"]


class DocumentDependency(models.Model):
    """Материал, зависящий от документа (должность, пакет, локация; позже — планы, модули, вопросы)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="dependencies")
    content_type = models.ForeignKey(ContentType, on_delete=models.PROTECT)
    object_id = models.CharField(max_length=64)
    target = GenericForeignKey("content_type", "object_id")
    label = models.CharField(max_length=300)
    needs_review = models.BooleanField(default=False)
    flagged_at = models.DateTimeField(null=True, blank=True)
    flag_reason = models.CharField(max_length=300, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["document", "content_type", "object_id"], name="dependency_unique"),
        ]


class KnowledgeEvent(models.Model):
    """Журнал событий базы знаний (загрузка, решения, синхронизация, проверки)."""

    ACTION_LABELS = {
        "document_created": _("документ создан"),
        "version_added": _("загружена версия"),
        "version_approved": _("версия утверждена"),
        "version_rejected": _("версия отклонена"),
        "document_reviewed": _("отмечен как актуальный"),
        "metadata_changed": _("изменены свойства или доступ"),
        "dependencies_flagged": _("зависимые материалы отправлены на пересмотр"),
        "dependency_added": _("добавлен зависимый материал"),
        "dependency_reviewed": _("зависимый материал пересмотрен"),
        "drive_file_missing": _("файл не найден в папке Google Drive"),
        "drive_sync": _("синхронизация Google Drive"),
        "monthly_review_created": _("сформирована ежемесячная проверка"),
        "monthly_review_reminder": _("напоминание о ежемесячной проверке"),
        "review_item_checked": _("пункт проверки: проверено"),
        "review_item_update": _("пункт проверки: запрошено обновление"),
        "review_item_assign": _("пункт проверки: назначен владелец"),
    }

    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    document = models.ForeignKey(Document, null=True, blank=True, on_delete=models.SET_NULL, related_name="events")
    action = models.CharField(max_length=40)
    details = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def label(self):
        return self.ACTION_LABELS.get(self.action, self.action)


class KnowledgeReview(models.Model):
    """Ежемесячная проверка актуальности (первый рабочий день месяца). Одна на организацию и месяц."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="+")
    period = models.CharField(max_length=7)  # YYYY-MM
    run_date = models.DateField()
    created_at = models.DateTimeField(default=timezone.now)
    reminder_count = models.PositiveIntegerField(default=0)
    last_reminded_at = models.DateField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-period"]
        constraints = [models.UniqueConstraint(fields=["org", "period"], name="review_unique_period")]

    @property
    def pending(self):
        return self.items.filter(status=ReviewItem.Status.PENDING)


class ReviewItem(models.Model):
    class Reason(models.TextChoices):
        NEW_DRAFT = "new_draft", _("новая версия ждёт решения")
        OVERDUE = "overdue", _("срок проверки истёк")
        NEEDS_OCR = "needs_ocr", _("нет извлекаемого текста — нужен OCR / ручной ввод")
        NO_OWNER = "no_owner", _("не назначен владелец")
        NO_APPROVED = "no_approved", _("нет утверждённой версии")
        EXPIRED_ENTRY = "expired_entry", _("истёк срок действия записи справочника")
        DEPENDENCY = "dependency", _("зависимый материал требует пересмотра")
        DRIVE_ERROR = "drive_error", _("синхронизация Google Drive не подтверждена")

    class Status(models.TextChoices):
        PENDING = "pending", _("ожидает")
        CHECKED = "checked", _("проверено")
        UPDATE_REQUESTED = "update_requested", _("запрошено обновление")
        ASSIGNED = "assigned", _("назначено владельцу")

    review = models.ForeignKey(KnowledgeReview, on_delete=models.CASCADE, related_name="items")
    content_type = models.ForeignKey(ContentType, null=True, blank=True, on_delete=models.PROTECT)
    object_id = models.CharField(max_length=64, blank=True)
    target = GenericForeignKey("content_type", "object_id")
    label = models.CharField(max_length=300)
    reason = models.CharField(max_length=30, choices=Reason.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    assigned_to = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    acted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="+")
    acted_at = models.DateTimeField(null=True, blank=True)
    comment = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["reason", "label"]
        constraints = [
            models.UniqueConstraint(fields=["review", "content_type", "object_id", "reason"],
                                    name="review_item_unique"),
        ]


AUDIENCE_FIELDS = {
    RoleAssignment.Role.MANAGER: "for_managers",
    RoleAssignment.Role.MENTOR: "for_mentors",
    RoleAssignment.Role.EMPLOYEE: "for_employees",
}
