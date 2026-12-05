"""Реестр справочников: одно описание → форма, таблица, импорт, экспорт.

FieldSpec описывает колонку импорта/экспорта: тип значения, обязательность,
ссылки на другие справочники (по коду) и синонимы заголовков для автосопоставления.
"""
from dataclasses import dataclass, field

from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Employee

from . import models as m


@dataclass(frozen=True)
class FieldSpec:
    name: str
    label: str
    kind: str = "str"  # str, text, bool, int, date, time, email, url, choice, ref, employee, refs
    required: bool = False
    ref_model: type | None = None  # для ref/refs: модель справочника, поиск по code
    aliases: tuple = ()


@dataclass(frozen=True)
class DirectorySpec:
    slug: str
    model: type
    title: str
    key: str  # поле стабильного ключа для импорта
    fields: tuple
    list_columns: tuple
    form_fields: tuple
    importable: bool = True
    help: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def field_map(self):
        return {f.name: f for f in self.fields}


COMMON_TAIL = (
    FieldSpec("owner", _("владелец (email)"), "employee", aliases=("owner", "владелец", "ответственный")),
    FieldSpec("effective_from", _("действует с"), "date", aliases=("effective_from", "действует с", "с")),
    FieldSpec("effective_to", _("действует по"), "date", aliases=("effective_to", "действует по", "по")),
)
CODE = FieldSpec("code", _("код"), "str", required=True, aliases=("code", "код", "id", "идентификатор"))
COMMON_FORM_TAIL = ("owner", "effective_from", "effective_to")

SPECS = [
    DirectorySpec(
        slug="departments", model=m.Department, title=_("Подразделения"), key="code",
        fields=(CODE,
                FieldSpec("name", _("название"), required=True, aliases=("name", "название", "подразделение")),
                FieldSpec("parent", _("код вышестоящего"), "ref", ref_model=m.Department,
                          aliases=("parent", "parent_code", "вышестоящее", "код вышестоящего")),
                FieldSpec("head", _("руководитель (email)"), "employee", aliases=("head", "руководитель")),
                FieldSpec("is_production", _("производственное"), "bool",
                          aliases=("is_production", "производственное")),
                ) + COMMON_TAIL,
        list_columns=("code", "name", "parent", "head", "owner"),
        form_fields=("code", "name", "parent", "head", "is_production") + COMMON_FORM_TAIL,
    ),
    DirectorySpec(
        slug="job-profiles", model=m.JobProfile, title=_("Должности"), key="code",
        fields=(CODE,
                FieldSpec("title", _("название должности"), required=True, aliases=("title", "должность", "название")),
                FieldSpec("department", _("код подразделения"), "ref", ref_model=m.Department,
                          aliases=("department", "подразделение", "код подразделения")),
                FieldSpec("status", _("статус (draft/approved)"), "choice", aliases=("status", "статус")),
                FieldSpec("description", _("описание"), "text", aliases=("description", "описание")),
                FieldSpec("safety_clearance_required", _("нужны допуски"), "bool",
                          aliases=("safety", "допуски", "safety_clearance_required")),
                ) + COMMON_TAIL,
        list_columns=("code", "title", "department", "status", "owner"),
        form_fields=("code", "title", "department", "status", "description", "safety_clearance_required")
        + COMMON_FORM_TAIL,
    ),
    DirectorySpec(
        slug="locations", model=m.Location, title=_("Локации"), key="code",
        fields=(CODE,
                FieldSpec("name", _("название"), required=True, aliases=("name", "название", "локация")),
                FieldSpec("address", _("адрес"), aliases=("address", "адрес")),
                FieldSpec("map_url", _("ссылка на карту"), "url", aliases=("map", "map_url", "карта")),
                FieldSpec("pass_procedure", _("пропуск"), "text", aliases=("pass", "пропуск")),
                FieldSpec("meals", _("питание"), "text", aliases=("meals", "питание")),
                FieldSpec("kitchen", _("кухня"), "bool", aliases=("kitchen", "кухня")),
                FieldSpec("microwave", _("микроволновка"), "bool", aliases=("microwave", "микроволновка")),
                FieldSpec("parking", _("парковка"), "text", aliases=("parking", "парковка")),
                FieldSpec("documents_to_bring", _("документы"), "text", aliases=("documents", "документы")),
                FieldSpec("greeter", _("встречающий (email)"), "employee", aliases=("greeter", "встречающий")),
                FieldSpec("language", _("язык (ru/kk/en)"), "choice", aliases=("language", "язык")),
                ) + COMMON_TAIL,
        list_columns=("code", "name", "address", "greeter", "owner"),
        form_fields=("code", "name", "address", "map_url", "pass_procedure", "meals", "kitchen", "microwave",
                     "parking", "documents_to_bring", "greeter", "language") + COMMON_FORM_TAIL,
    ),
    DirectorySpec(
        slug="schedules", model=m.WorkSchedule, title=_("Графики и смены"), key="code",
        fields=(CODE,
                FieldSpec("name", _("название"), required=True, aliases=("name", "название", "график")),
                FieldSpec("work_format", _("формат"), "choice", aliases=("format", "формат", "work_format")),
                FieldSpec("workdays", _("рабочие дни"), aliases=("workdays", "рабочие дни")),
                FieldSpec("start_time", _("начало"), "time", aliases=("start", "начало", "start_time")),
                FieldSpec("end_time", _("окончание"), "time", aliases=("end", "окончание", "end_time")),
                FieldSpec("description", _("описание"), "text", aliases=("description", "описание")),
                ) + COMMON_TAIL,
        list_columns=("code", "name", "work_format", "start_time", "end_time"),
        form_fields=("code", "name", "work_format", "workdays", "start_time", "end_time", "description")
        + COMMON_FORM_TAIL,
    ),
    DirectorySpec(
        slug="packages", model=m.EquipmentPackage, title=_("Пакеты IT/АХО"), key="code",
        fields=(CODE,
                FieldSpec("name", _("название"), required=True, aliases=("name", "название", "пакет")),
                FieldSpec("kind", _("тип (it/admin/safety)"), "choice", aliases=("kind", "тип")),
                FieldSpec("job_profile", _("код должности"), "ref", ref_model=m.JobProfile,
                          aliases=("job_profile", "должность", "код должности")),
                FieldSpec("items", _("состав"), "text", aliases=("items", "состав")),
                FieldSpec("lead_time_days", _("срок подготовки, дней"), "int",
                          aliases=("lead_time", "lead_time_days", "срок")),
                ) + COMMON_TAIL,
        list_columns=("code", "name", "kind", "job_profile", "lead_time_days"),
        form_fields=("code", "name", "kind", "job_profile", "items", "lead_time_days") + COMMON_FORM_TAIL,
    ),
    DirectorySpec(
        slug="service-contacts", model=m.ServiceContact, title=_("Контакты служб"), key="code",
        fields=(CODE,
                FieldSpec("name", _("название"), required=True, aliases=("name", "название")),
                FieldSpec("service", _("служба"), "choice", aliases=("service", "служба")),
                FieldSpec("email", _("email"), "email", aliases=("email", "почта")),
                FieldSpec("phone", _("телефон"), aliases=("phone", "телефон")),
                FieldSpec("hours", _("часы работы"), aliases=("hours", "часы", "часы работы")),
                ) + COMMON_TAIL,
        list_columns=("code", "name", "service", "email", "phone"),
        form_fields=("code", "name", "service", "email", "phone", "hours") + COMMON_FORM_TAIL,
    ),
    DirectorySpec(
        slug="work-relations", model=m.WorkRelation, title=_("Матрица рабочих связей"), key="code",
        fields=(CODE,
                FieldSpec("name", _("вопрос / тема"), required=True, aliases=("name", "вопрос", "тема")),
                FieldSpec("job_profile", _("код должности"), "ref", required=True, ref_model=m.JobProfile,
                          aliases=("job_profile", "должность", "код должности")),
                FieldSpec("contact", _("к кому (email)"), "employee", aliases=("contact", "к кому")),
                FieldSpec("department", _("код подразделения"), "ref", ref_model=m.Department,
                          aliases=("department", "подразделение")),
                FieldSpec("is_key_dependency", _("ключевая зависимость"), "bool",
                          aliases=("key", "ключевая", "is_key_dependency")),
                ) + COMMON_TAIL,
        list_columns=("code", "name", "job_profile", "contact", "department", "is_key_dependency"),
        form_fields=("code", "name", "job_profile", "contact", "department", "is_key_dependency")
        + COMMON_FORM_TAIL,
    ),
    DirectorySpec(
        slug="mentors", model=m.MentorProfile, title=_("Наставники"), key="code",
        fields=(CODE,
                FieldSpec("employee", _("сотрудник (email)"), "employee", required=True,
                          aliases=("employee", "сотрудник", "наставник")),
                FieldSpec("job_profiles", _("коды должностей через ;"), "refs", ref_model=m.JobProfile,
                          aliases=("job_profiles", "должности")),
                FieldSpec("max_mentees", _("максимум подопечных"), "int", aliases=("max_mentees", "максимум")),
                FieldSpec("is_backup", _("резервный"), "bool", aliases=("is_backup", "резервный")),
                FieldSpec("name", _("примечание"), aliases=("note", "примечание")),
                ) + COMMON_TAIL,
        list_columns=("code", "employee", "max_mentees", "is_backup"),
        form_fields=("code", "employee", "job_profiles", "max_mentees", "is_backup", "name") + COMMON_FORM_TAIL,
    ),
    DirectorySpec(
        slug="employees", model=Employee, title=_("Сотрудники (карточки)"), key="external_id",
        fields=(FieldSpec("external_id", _("табельный / внешний ID"), required=True,
                          aliases=("external_id", "табельный", "табельный номер", "id")),
                FieldSpec("last_name", _("фамилия"), required=True, aliases=("last_name", "фамилия")),
                FieldSpec("first_name", _("имя"), required=True, aliases=("first_name", "имя")),
                FieldSpec("middle_name", _("отчество"), aliases=("middle_name", "отчество")),
                FieldSpec("position_title", _("должность"), aliases=("position", "position_title", "должность")),
                FieldSpec("work_email", _("рабочий email"), "email", aliases=("email", "work_email", "рабочий email")),
                ),
        list_columns=("external_id", "last_name", "first_name", "position_title", "work_email"),
        form_fields=("external_id", "last_name", "first_name", "middle_name", "position_title", "work_email"),
        help=_("Карточки создаются без учётной записи. Учётную запись и роль назначает уполномоченный HR отдельно."),
    ),
]

BY_SLUG = {s.slug: s for s in SPECS}


def get_spec(slug):
    return BY_SLUG.get(slug)
