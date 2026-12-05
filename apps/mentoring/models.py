"""Карта знакомств, встречи, отсутствия и замещения (SPEC §8, §9; этап 06).

Отсутствие хранит только даты, доступность и категорию — без диагнозов и медицинских сведений.
Замещение создаётся автоматически только по утверждённой матрице; права заместителя действуют
строго в окне отсутствия и в пределах scope, по возвращении отзываются.
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Employee, EmploymentEpisode, Organization
from apps.directory.models import Department, WorkRelation

User = settings.AUTH_USER_MODEL

SCOPES = {
    "plans": _("согласование планов"),
    "tasks": _("подтверждение задач и блокеры"),
    "practice": _("проверка практики"),
    "meetings": _("встречи"),
}


class DepartmentCard(models.Model):
    """Карточка отдела для знакомства без обязательной встречи. Тексты: {"ru","kk","en"}."""

    department = models.OneToOneField(Department, on_delete=models.CASCADE, related_name="card")
    summary = models.JSONField(default=dict)
    ask_about = models.JSONField(default=dict)
    translations = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)


class NetworkMap(models.Model):
    class Status(models.TextChoices):
        PROPOSED = "proposed", _("предложена, ждёт руководителя")
        APPROVED = "approved", _("утверждена руководителем")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    episode = models.OneToOneField(EmploymentEpisode, on_delete=models.CASCADE, related_name="network_map")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)


class NetworkContact(models.Model):
    class Kind(models.TextChoices):
        MEETING = "meeting", _("короткая личная встреча")
        CARD = "card", _("карточка: к кому по какому вопросу")

    map = models.ForeignKey(NetworkMap, on_delete=models.CASCADE, related_name="contacts")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    contact = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    topic = models.CharField(_("по какому вопросу"), max_length=200)
    relation = models.ForeignKey(WorkRelation, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    added_by_manager = models.BooleanField(default=False)

    class Meta:
        ordering = ["kind", "topic"]


class Meeting(models.Model):
    class Status(models.TextChoices):
        PLANNED = "planned", _("запланирована")
        AWAITING = "awaiting", _("ждёт подтверждения факта")
        HELD = "held", _("проведена (подтверждено)")
        NOT_HELD = "not_held", _("не состоялась")
        DISPUTED = "disputed", _("расхождение — нужно уточнить")
        CANCELLED = "cancelled", _("отменена")

    class Calendar(models.TextChoices):
        NONE = "none", _("в календарь не отправлялась")
        SENT = "sent", _("тестовое приглашение отправлено")
        FAILED = "failed", _("ошибка календаря")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    episode = models.ForeignKey(EmploymentEpisode, on_delete=models.CASCADE, related_name="meetings")
    contact = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="+")
    network_contact = models.ForeignKey(NetworkContact, null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name="meetings")
    topic = models.CharField(max_length=200)
    starts_at = models.DateTimeField(db_index=True)
    duration_min = models.PositiveIntegerField(default=15)
    cancelled = models.BooleanField(default=False)
    calendar_state = models.CharField(max_length=20, choices=Calendar.choices, default=Calendar.NONE)
    calendar_note = models.CharField(max_length=300, blank=True)
    calendar_event_id = models.CharField(max_length=200, blank=True)
    busy_checked = models.BooleanField(default=False)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["starts_at"]

    @property
    def ends_at(self):
        return self.starts_at + timezone.timedelta(minutes=self.duration_min)


class MeetingConfirmation(models.Model):
    """Факт встречи подтверждают участники отдельно от записи в календаре."""

    class Side(models.TextChoices):
        EMPLOYEE = "employee", _("новый сотрудник")
        CONTACT = "contact", _("коллега")

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="confirmations")
    side = models.CharField(max_length=20, choices=Side.choices)
    held = models.BooleanField()
    agreements = models.TextField(blank=True)
    actor = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["meeting", "side"], name="meeting_confirmation_unique")]


class Absence(models.Model):
    class Availability(models.TextChoices):
        UNAVAILABLE = "unavailable", _("недоступен")
        LIMITED = "limited", _("доступен ограниченно")

    class Category(models.TextChoices):  # без диагнозов и причин здоровья
        VACATION = "vacation", _("отпуск")
        LEAVE = "leave", _("временное отсутствие")
        TRIP = "trip", _("командировка")
        OTHER = "other", _("другое")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    person = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="absences")
    start_date = models.DateField()
    end_date = models.DateField()
    availability = models.CharField(max_length=20, choices=Availability.choices, default=Availability.UNAVAILABLE)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.LEAVE)
    note = models.CharField(_("примечание (без медицинских сведений)"), max_length=200, blank=True)
    registered_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    returned_at = models.DateTimeField(null=True, blank=True)
    escalated = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-start_date"]


class SubstitutionRule(models.Model):
    """Утверждённая матрица замещения: кто замещает кого, в какой роли и в каких пределах."""

    class Role(models.TextChoices):
        MANAGER = "manager", _("руководитель")
        MENTOR = "mentor", _("наставник")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    principal = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="+")
    role = models.CharField(max_length=20, choices=Role.choices)
    delegate = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="+")
    scope = models.JSONField(default=list)
    is_active = models.BooleanField(default=True)
    approved_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["principal__last_name", "role"]


class Delegation(models.Model):
    class Source(models.TextChoices):
        MATRIX = "matrix", _("по утверждённой матрице")
        HR = "hr", _("решение HR")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    absence = models.ForeignKey(Absence, on_delete=models.CASCADE, related_name="delegations")
    principal = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="+")
    delegate = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="acting_delegations")
    role = models.CharField(max_length=20, choices=SubstitutionRule.Role.choices)
    scope = models.JSONField(default=list)
    starts = models.DateField()
    ends = models.DateField()
    source = models.CharField(max_length=20, choices=Source.choices)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)
    summary_sent = models.BooleanField(default=False)

    class Meta:
        ordering = ["-starts"]

    def active_on(self, day):
        return self.revoked_at is None and self.starts <= day <= self.ends
