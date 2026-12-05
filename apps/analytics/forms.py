from django import forms
from django.utils.translation import gettext_lazy as _

from .lab import METRICS
from .models import Improvement, Milestone


def _date():
    return forms.DateInput(attrs={"type": "date", "class": "form-control"}, format="%Y-%m-%d")


class MilestoneForm(forms.Form):
    kind = forms.ChoiceField(label=_("Веха"), choices=Milestone.Kind.choices,
                             widget=forms.Select(attrs={"class": "form-select"}))
    achieved_on = forms.DateField(label=_("Дата достижения"), widget=_date())
    scope = forms.CharField(label=_("Объём самостоятельности / какие критерии выполнены"), max_length=300,
                            widget=forms.TextInput(attrs={"class": "form-control"}))
    evidence = forms.CharField(label=_("Факты-подтверждения (что сделано, где проверить)"),
                               widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}))

    def clean(self):
        data = super().clean()
        if data.get("evidence") and len(data["evidence"].strip()) < 10:
            self.add_error("evidence", _("Опишите факты подробнее."))
        return data


class ImprovementForm(forms.ModelForm):
    class Meta:
        model = Improvement
        fields = ["title", "scope", "facts", "data_quality", "alternatives", "hypothesis", "action", "metric",
                  "success_criterion", "baseline_from", "baseline_to", "test_from", "test_to"]
        widgets = {
            **{f: forms.Textarea(attrs={"rows": 2, "class": "form-control"}) for f in
               ("facts", "data_quality", "alternatives", "hypothesis", "action")},
            **{f: _date() for f in ("baseline_from", "baseline_to", "test_from", "test_to")},
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "scope": forms.TextInput(attrs={"class": "form-control"}),
            "success_criterion": forms.TextInput(attrs={"class": "form-control"}),
            "metric": forms.Select(attrs={"class": "form-select"}, choices=list(METRICS.items())),
        }
        labels = {"title": _("Название"), "metric": _("Метрика оценки"), "success_criterion": _("Критерий успеха")}

    def clean(self):
        data = super().clean()
        for a, b in (("baseline_from", "baseline_to"), ("test_from", "test_to")):
            if data.get(a) and data.get(b) and data[a] > data[b]:
                self.add_error(b, _("Конец периода раньше начала."))
        if data.get("baseline_to") and data.get("test_from") and data["test_from"] <= data["baseline_to"]:
            self.add_error("test_from", _("Когорта «после» должна начинаться после когорты «до»."))
        return data
