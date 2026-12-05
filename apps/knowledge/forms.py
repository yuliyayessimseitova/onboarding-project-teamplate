from django import forms
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Employee
from apps.directory.models import JobProfile

from .models import Document


class DocumentMetaForm(forms.ModelForm):
    class Meta:
        model = Document
        fields = ["title", "kind", "language", "owner", "for_managers", "for_mentors", "for_employees",
                  "audience_job_profiles", "review_interval_months"]

    def __init__(self, *args, org=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = Employee.objects.filter(org=org, is_active=True)
        self.fields["audience_job_profiles"].queryset = JobProfile.objects.filter(org=org, is_active=True)
        self.fields["audience_job_profiles"].help_text = _(
            "Только для новых сотрудников этих должностей. Пусто — для всех новых сотрудников (если доступ включён)."
        )
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = "form-check-input"
            elif isinstance(field.widget, (forms.Select, forms.SelectMultiple)):
                field.widget.attrs["class"] = "form-select"
                field.widget.attrs["data-searchable"] = "1"
            else:
                field.widget.attrs["class"] = "form-control"


class DocumentCreateForm(DocumentMetaForm):
    file = forms.FileField(label=_("Файл (PDF, DOCX, XLSX, TXT; до 10 МБ; без макросов)"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["file"].widget.attrs.update({"class": "form-control", "accept": ".pdf,.docx,.xlsx,.txt"})


class VersionUploadForm(forms.Form):
    file = forms.FileField(label=_("Новая версия файла"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["file"].widget.attrs.update({"class": "form-control", "accept": ".pdf,.docx,.xlsx,.txt"})
