"""Организации, сотрудники, кадровые эпизоды, роли и профиль пользователя.

Принципы (SPEC §4, §16):
- Employee (HR-карточка) и User (учётная запись) раздельны: карточка может
  существовать до учётной записи.
- Роль даёт только RoleAssignment с организацией и сроком действия.
  Пользователь не может назначить себе роль: в интерфейсе нет такой формы.
- Объектный доступ (кто чьи данные видит) вычисляется в apps/accounts/policies.py.
"""
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class TimeStamped(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Organization(TimeStamped):
    name = models.CharField(_("название"), max_length=200)
    slug = models.SlugField(unique=True)
    is_demo = models.BooleanField(_("демонстрационная"), default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = _("организация")
        verbose_name_plural = _("организации")

    def __str__(self):
        return self.name


class Employee(TimeStamped):
    """HR-карточка человека в организации."""

    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="employees")
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="employee"
    )
    last_name = models.CharField(_("фамилия"), max_length=100)
    first_name = models.CharField(_("имя"), max_length=100)
    middle_name = models.CharField(_("отчество"), max_length=100, blank=True)
    position_title = models.CharField(_("должность"), max_length=200, blank=True)
    work_email = models.EmailField(_("рабочий email"), blank=True)
    external_id = models.CharField(
        _("табельный / внешний ID"), max_length=64, null=True, blank=True,
        help_text=_("Стабильный идентификатор для импорта из кадровой системы."),
    )
    is_active = models.BooleanField(_("активна"), default=True)
    is_demo = models.BooleanField(default=False)

    class Meta:
        verbose_name = _("сотрудник")
        verbose_name_plural = _("сотрудники")
        ordering = ["last_name", "first_name"]
        indexes = [models.Index(fields=["org", "last_name"])]
        constraints = [
            models.UniqueConstraint(fields=["org", "external_id"], name="employee_unique_external_id_per_org"),
        ]

    def __str__(self):
        return self.full_name

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.last_name, self.first_name, self.middle_name) if p)

    @property
    def short_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


class EmploymentEpisode(TimeStamped):
    """Эпизод занятости: от оффера до завершения адаптации или увольнения.

    Повторный найм — новый эпизод. Руководитель и наставник — ссылки на карточки
    сотрудников той же организации (замещения — этап 06).
    """

    class Status(models.TextChoices):
        OFFER = "offer", _("оффер")
        PREBOARDING = "preboarding", _("подготовка к выходу")
        ONBOARDING = "onboarding", _("адаптация")
        COMPLETED = "completed", _("адаптация завершена")
        TERMINATED = "terminated", _("уволен")
        WITHDRAWN = "withdrawn", _("отказ от выхода")

    class TerminationType(models.TextChoices):
        VOLUNTARY = "voluntary", _("добровольное")
        INVOLUNTARY = "involuntary", _("недобровольное")
        UNKNOWN = "unknown", _("неизвестно")

    ACTIVE_STATUSES = (Status.OFFER, Status.PREBOARDING, Status.ONBOARDING)

    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="episodes")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="episodes")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OFFER, db_index=True)
    manager = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.PROTECT, related_name="managed_episodes"
    )
    mentor = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.PROTECT, related_name="mentored_episodes"
    )
    offer_accepted_at = models.DateField(null=True, blank=True)
    planned_start_date = models.DateField(null=True, blank=True)
    actual_start_date = models.DateField(null=True, blank=True)
    termination_date = models.DateField(null=True, blank=True)
    termination_type = models.CharField(max_length=20, choices=TerminationType.choices, blank=True)

    class Meta:
        verbose_name = _("кадровый эпизод")
        verbose_name_plural = _("кадровые эпизоды")
        indexes = [models.Index(fields=["org", "status"])]

    def clean(self):
        errors = {}
        for field in ("employee", "manager", "mentor"):
            person = getattr(self, field, None)
            if person is not None and person.org_id != self.org_id:
                errors[field] = _("Сотрудник из другой организации.")
        if self.manager_id and self.manager_id == self.employee_id:
            errors["manager"] = _("Сотрудник не может быть своим руководителем.")
        if self.mentor_id and self.mentor_id == self.employee_id:
            errors["mentor"] = _("Сотрудник не может быть своим наставником.")
        if errors:
            raise ValidationError(errors)

    def adaptation_day(self, today=None):
        """День адаптации для интерфейса: день выхода = день 1 (SPEC §14).

        Возвращает None, если фактический выход не подтверждён или эпизод не активен.
        """
        if not self.actual_start_date or self.status != self.Status.ONBOARDING:
            return None
        today = today or timezone.localdate()
        delta = (today - self.actual_start_date).days
        return delta + 1 if delta >= 0 else None


class RoleAssignment(TimeStamped):
    """Назначение роли пользователю в организации на период."""

    class Role(models.TextChoices):
        HR = "hr", _("HR")
        MANAGER = "manager", _("Руководитель")
        MENTOR = "mentor", _("Наставник")
        EMPLOYEE = "employee", _("Новый сотрудник")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="role_assignments")
    org = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="role_assignments")
    role = models.CharField(max_length=20, choices=Role.choices)
    effective_from = models.DateField(default=timezone.localdate)
    effective_to = models.DateField(null=True, blank=True)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name = _("назначение роли")
        verbose_name_plural = _("назначения ролей")
        constraints = [
            models.CheckConstraint(
                condition=Q(effective_to__isnull=True) | Q(effective_to__gte=models.F("effective_from")),
                name="role_assignment_dates_valid",
            ),
        ]
        indexes = [models.Index(fields=["user", "org", "role"])]

    def __str__(self):
        return f"{self.user} — {self.get_role_display()} ({self.org})"

    @classmethod
    def active_q(cls, on_date=None) -> Q:
        on_date = on_date or timezone.localdate()
        return Q(effective_from__lte=on_date) & (Q(effective_to__isnull=True) | Q(effective_to__gte=on_date))


class UserProfile(models.Model):
    """Настройки пользователя, не относящиеся к HR-данным."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    language = models.CharField(_("язык интерфейса"), max_length=8, choices=settings.LANGUAGES, default="ru")
    is_demo = models.BooleanField(default=False)

    class Meta:
        verbose_name = _("профиль пользователя")
        verbose_name_plural = _("профили пользователей")
        permissions = [("technical_admin", "Технический администратор (без доступа к HR-данным)")]


class LoginAttempt(models.Model):
    """Журнал попыток входа для ограничения подбора пароля (без паролей)."""

    username = models.CharField(max_length=150, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True, db_index=True)
    succeeded = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name = _("попытка входа")
        verbose_name_plural = _("попытки входа")
