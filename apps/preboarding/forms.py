"""Форма пребординга (SPEC §7) и формы действий по случаю. Все списки — только своей организации."""
import datetime as dt

from django import forms
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Employee
from apps.agent import clock
from apps.directory.models import Department, EquipmentPackage, JobProfile, Location, WorkSchedule
from apps.knowledge import extraction
from apps.knowledge.models import Document

from apps.plans.models import PlanTemplate

from .models import PreboardingCase
from .services import find_duplicates

PLAN_CHOICES = [
    ("template", _("Готовый план есть — выбрать утверждённый шаблон плана")),
    ("jd_upload", _("Плана нет — загрузить должностную инструкцию")),
    ("jd_existing", _("Плана нет — выбрать должностную инструкцию из базы знаний")),
    ("none", _("Пока нет ни плана, ни инструкции (план будет «нужна информация»)")),
]


def _style(form):
    for name, field in form.fields.items():
        widget = field.widget
        if isinstance(widget, forms.CheckboxInput):
            widget.attrs["class"] = "form-check-input"
        elif isinstance(widget, forms.RadioSelect):
            widget.attrs["class"] = "form-check-input"
        elif isinstance(widget, (forms.Select, forms.SelectMultiple)):
            widget.attrs["class"] = "form-select"
            widget.attrs["data-searchable"] = "1"
        else:
            widget.attrs["class"] = "form-control"
        widget.attrs.setdefault("id", f"id_{name}")


class PreboardingForm(forms.Form):
    last_name = forms.CharField(label=_("Фамилия"), max_length=100)
    first_name = forms.CharField(label=_("Имя"), max_length=100)
    middle_name = forms.CharField(label=_("Отчество"), max_length=100, required=False)
    personal_email = forms.EmailField(
        label=_("Личная почта для приветственного письма"),
        help_text=_("В демо-версии — только вымышленные адреса @example.com. Реальные письма уходят лишь на "
                    "подтверждённый тестовый адрес."))
    language = forms.ChoiceField(label=_("Язык общения"), choices=settings.LANGUAGES)
    start_date = forms.DateField(label=_("Дата выхода"), widget=forms.DateInput(attrs={"type": "date"}))
    start_time = forms.TimeField(label=_("Время выхода"), initial=dt.time(9),
                                 widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    offer_accepted = forms.BooleanField(label=_("Оффер принят"), required=False)
    offer_accepted_on = forms.DateField(label=_("Дата принятия оффера"), required=False,
                                        widget=forms.DateInput(attrs={"type": "date"}))
    date_confirmed = forms.BooleanField(label=_("Дата выхода подтверждена"), required=False)
    job_profile = forms.ModelChoiceField(label=_("Должность"), queryset=JobProfile.objects.none(), required=False)
    new_job_title = forms.CharField(
        label=_("…или новая должность (ввести вручную)"), max_length=200, required=False,
        help_text=_("Будет создан черновик должности в справочнике — HR дополнит профиль."))
    department = forms.ModelChoiceField(label=_("Подразделение"), queryset=Department.objects.none(), required=False)
    manager = forms.ModelChoiceField(label=_("Руководитель"), queryset=Employee.objects.none())
    mentor = forms.ModelChoiceField(label=_("Наставник"), queryset=Employee.objects.none(), required=False)
    backup_mentor = forms.ModelChoiceField(label=_("Резервный наставник"), queryset=Employee.objects.none(),
                                           required=False)
    location = forms.ModelChoiceField(label=_("Локация"), queryset=Location.objects.none())
    work_format = forms.ChoiceField(label=_("Формат работы"), choices=WorkSchedule.Format.choices)
    schedule = forms.ModelChoiceField(label=_("График"), queryset=WorkSchedule.objects.none(), required=False)
    greeter = forms.ModelChoiceField(label=_("Встречающий в первый день"), queryset=Employee.objects.none(),
                                     required=False)
    packages = forms.ModelMultipleChoiceField(label=_("Пакеты оборудования и доступов"),
                                              queryset=EquipmentPackage.objects.none(), required=False)
    plan_choice = forms.ChoiceField(label=_("План адаптации"), choices=PLAN_CHOICES, widget=forms.RadioSelect,
                                    initial="none")
    plan_template = forms.ModelChoiceField(label=_("Утверждённый шаблон плана"), queryset=PlanTemplate.objects.none(),
                                           required=False)
    jd_existing = forms.ModelChoiceField(label=_("Должностная инструкция из базы знаний"),
                                         queryset=Document.objects.none(), required=False)
    jd_file = forms.FileField(label=_("Файл должностной инструкции (PDF, DOCX, TXT)"), required=False)
    confirm_not_duplicate = forms.BooleanField(
        label=_("Я проверил(а): это другой человек, не дубль"), required=False)

    def __init__(self, *args, org=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.org = org
        people = Employee.objects.filter(org=org, is_active=True)
        self.fields["job_profile"].queryset = JobProfile.objects.filter(org=org, is_active=True)
        self.fields["department"].queryset = Department.objects.filter(org=org, is_active=True)
        for name in ("manager", "mentor", "backup_mentor", "greeter"):
            self.fields[name].queryset = people
        self.fields["location"].queryset = Location.objects.filter(org=org, is_active=True)
        self.fields["schedule"].queryset = WorkSchedule.objects.filter(org=org, is_active=True)
        self.fields["packages"].queryset = EquipmentPackage.objects.filter(org=org, is_active=True)
        docs = Document.objects.filter(org=org, is_active=True)
        self.fields["plan_template"].queryset = PlanTemplate.objects.filter(org=org).select_related("job_profile")
        self.fields["jd_existing"].queryset = docs.filter(kind=Document.Kind.JOB_DESCRIPTION)
        self.duplicates = []
        _style(self)

    def clean(self):
        data = super().clean()
        job, new_title = data.get("job_profile"), (data.get("new_job_title") or "").strip()
        if not job and not new_title:
            self.add_error("job_profile", _("Выберите должность или введите новую."))
        if job and new_title:
            self.add_error("new_job_title", _("Либо выбор из списка, либо новая должность — не оба сразу."))
        data["new_job_title"] = new_title
        if data.get("start_date") and data.get("start_time"):
            start_at = timezone.make_aware(dt.datetime.combine(data["start_date"], data["start_time"]))
            if data["start_date"] < clock.today(self.org):
                self.add_error("start_date", _("Дата выхода не может быть в прошлом."))
            data["start_at"] = start_at
        if data.get("offer_accepted") and not data.get("offer_accepted_on"):
            data["offer_accepted_on"] = clock.today(self.org)
        mentor, backup = data.get("mentor"), data.get("backup_mentor")
        if mentor and backup and mentor == backup:
            self.add_error("backup_mentor", _("Резервный наставник должен отличаться от основного."))
        self._clean_plan(data)
        if not self.errors and data.get("start_at"):
            self.duplicates = find_duplicates(self.org, data["last_name"], data["first_name"], data["personal_email"],
                                              data["start_date"])
            if self.duplicates and not data.get("confirm_not_duplicate"):
                self.add_error("confirm_not_duplicate",
                               _("Похоже на дубль уже созданного выхода (тот же email или ФИО и дата). Проверьте "
                                 "список ниже и подтвердите, что это другой человек."))
        return data

    def _clean_plan(self, data):
        choice = data.get("plan_choice")
        data["plan_document"] = None
        if choice == "template":
            doc = data.get("plan_template")
            if doc is None:
                self.add_error("plan_template", _("Выберите утверждённый шаблон плана."))
            elif doc.approved_version is None:
                self.add_error("plan_template", _("У этого шаблона нет утверждённой версии — отметить «готовый план» "
                                                  "нельзя. Выберите другой вариант."))
            elif data.get("job_profile") is None or doc.job_profile_id != data["job_profile"].pk:
                self.add_error("plan_template", _("Шаблон относится к другой должности."))
            else:
                data.update(plan_source="template", plan_status="ready", plan_template_obj=doc)
        elif choice == "jd_existing":
            doc = data.get("jd_existing")
            if doc is None:
                self.add_error("jd_existing", _("Выберите должностную инструкцию."))
            else:
                readable = doc.latest_version and doc.latest_version.extraction_status == "ok"
                data.update(plan_source="jd_existing", plan_document=doc,
                            plan_status="source_ready" if readable else "needs_info")
        elif choice == "jd_upload":
            upload = data.get("jd_file")
            if upload is None:
                self.add_error("jd_file", _("Загрузите файл должностной инструкции."))
            else:
                content = upload.read()
                try:
                    ext, _mime = extraction.validate_upload(upload.name, content)
                except extraction.UploadRejected as exc:
                    self.add_error("jd_file", str(exc))
                else:
                    data["jd_content"] = content
                    data.update(plan_source="jd_upload", plan_status="source_ready")
        else:
            data.update(plan_source="none", plan_status="needs_info")


class FlagsForm(forms.Form):
    offer_accepted = forms.BooleanField(label=_("Оффер принят"), required=False)
    date_confirmed = forms.BooleanField(label=_("Дата выхода подтверждена"), required=False)


class ChangeDateForm(forms.Form):
    start_date = forms.DateField(label=_("Новая дата выхода"), widget=forms.DateInput(attrs={"type": "date"}))
    start_time = forms.TimeField(label=_("Время"), widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    reason = forms.CharField(label=_("Причина"), max_length=300)

    def __init__(self, *args, org=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.org = org
        _style(self)

    def clean(self):
        data = super().clean()
        if data.get("start_date") and data.get("start_time"):
            if data["start_date"] < clock.today(self.org):
                self.add_error("start_date", _("Дата выхода не может быть в прошлом."))
            data["start_at"] = timezone.make_aware(dt.datetime.combine(data["start_date"], data["start_time"]))
        return data


class WithdrawForm(forms.Form):
    reason = forms.CharField(label=_("Причина отказа"), max_length=300)
    confirm = forms.BooleanField(label=_("Подтверждаю: остановить подготовку и создать заявки на отмену/возврат"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


class StartForm(forms.Form):
    actual_date = forms.DateField(label=_("Фактическая дата выхода"), widget=forms.DateInput(attrs={"type": "date"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


CASE_STATUSES = PreboardingCase.Status
