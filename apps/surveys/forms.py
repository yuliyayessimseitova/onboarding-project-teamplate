from django import forms
from django.utils.translation import gettext_lazy as _

from .models import Termination


class TerminationForm(forms.Form):
    date = forms.DateField(label=_("Дата увольнения (подтверждённая)"),
                           widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}, format="%Y-%m-%d"))
    reason = forms.ChoiceField(label=_("Официальная причина (из кадрового учёта)"), choices=Termination.Reason.choices,
                               widget=forms.Select(attrs={"class": "form-select"}))
    voluntary = forms.ChoiceField(label=_("Характер увольнения"), choices=Termination.Voluntary.choices,
                                  widget=forms.Select(attrs={"class": "form-select"}))
    note = forms.CharField(label=_("Служебное примечание (без подробностей о здоровье и личной жизни)"),
                           required=False, max_length=300, widget=forms.TextInput(attrs={"class": "form-control"}))
    confirm = forms.BooleanField(label=_("Подтверждаю: решение принято уполномоченным лицом, вход сотрудника будет "
                                         "закрыт, будущие задания и письма — отменены"),
                                 widget=forms.CheckboxInput(attrs={"class": "form-check-input"}))


class CompletionForm(forms.Form):
    date = forms.DateField(label=_("Дата завершения адаптации"),
                           widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}, format="%Y-%m-%d"))
    comment = forms.CharField(label=_("Комментарий (критерии продуктивности достигнуты)"), required=False,
                              max_length=500, widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}))
    confirm = forms.BooleanField(label=_("Подтверждаю завершение: оставшиеся задачи плана будут закрыты, "
                                         "сотруднику откроется итоговая анкета"),
                                 widget=forms.CheckboxInput(attrs={"class": "form-check-input"}))
