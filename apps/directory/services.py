"""Сервисный слой справочников: формы, сохранение с журналом, деактивация.

Все операции получают org из доверенного контекста (policies), а не из запроса.
"""
from __future__ import annotations

import datetime as dt

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.db import models, transaction
from django.forms import modelform_factory

from apps.accounts.models import Employee

from .models import DirectoryChange

Action = DirectoryChange.Action


def serialize(obj, field_names) -> dict:
    """Значения полей для журнала: строки, без секретов и бинарных данных."""
    data = {}
    for name in field_names:
        field = obj._meta.get_field(name)
        if field.many_to_many:
            if obj.pk is None:
                data[name] = []
            else:
                data[name] = sorted(str(o) for o in getattr(obj, name).all())
            continue
        value = getattr(obj, name, None)
        if isinstance(value, models.Model):
            value = str(value)
        elif isinstance(value, (dt.date, dt.time)):
            value = value.isoformat()
        data[name] = value
    return data


def _scope_field(field, org):
    """Выпадающие списки — только записи своей организации."""
    if isinstance(field, forms.ModelChoiceField):
        model = field.queryset.model
        if any(f.name == "org" for f in model._meta.fields):
            field.queryset = field.queryset.filter(org=org)
        if model is Employee:
            field.queryset = field.queryset.filter(is_active=True)
        field.widget.attrs["data-searchable"] = "1"


def form_class_for(spec, org):
    base = modelform_factory(spec.model, fields=list(spec.form_fields))

    class ScopedForm(base):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            for name, f in self.fields.items():
                _scope_field(f, org)
                if isinstance(f.widget, (forms.DateInput,)) or isinstance(
                    spec.model._meta.get_field(name), models.DateField
                ):
                    f.widget = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
                elif isinstance(spec.model._meta.get_field(name), models.TimeField):
                    f.widget = forms.TimeInput(attrs={"type": "time"}, format="%H:%M")
                if isinstance(f.widget, forms.CheckboxInput):
                    f.widget.attrs.setdefault("class", "form-check-input")
                elif isinstance(f.widget, forms.SelectMultiple):
                    f.widget.attrs.setdefault("class", "form-select")
                    f.widget.attrs["data-searchable"] = "1"
                elif isinstance(f.widget, forms.Select):
                    f.widget.attrs.setdefault("class", "form-select")
                else:
                    f.widget.attrs.setdefault("class", "form-control")
            if "external_id" in self.fields:
                self.fields["external_id"].required = True

        def clean(self):
            cleaned = super().clean()
            key = spec.key
            value = cleaned.get(key)
            if value:
                qs = spec.model.objects.filter(org=org, **{key: value})
                if self.instance.pk:
                    qs = qs.exclude(pk=self.instance.pk)
                if qs.exists():
                    self.add_error(key, "Запись с таким значением уже есть в этой организации.")
            start, end = cleaned.get("effective_from"), cleaned.get("effective_to")
            if start and end and end < start:
                self.add_error("effective_to", "Дата окончания раньше даты начала.")
            return cleaned

    return ScopedForm


def log_change(org, obj, action, before, after, actor, import_batch=None):
    DirectoryChange.objects.create(
        org=org,
        content_type=ContentType.objects.get_for_model(obj.__class__),
        object_id=str(obj.pk),
        object_label=str(obj)[:300],
        action=action,
        version=getattr(obj, "version", 1),
        before=before,
        after=after,
        actor=actor,
        import_batch=import_batch,
    )


@transaction.atomic
def save_from_form(spec, form, org, actor):
    """Создать/изменить запись: версия +1 при изменении, запись в журнал."""
    obj = form.instance
    is_new = obj.pk is None or obj._state.adding
    before = {} if is_new else serialize(spec.model.objects.get(pk=obj.pk), spec.form_fields)
    obj = form.save(commit=False)
    obj.org = org
    if hasattr(obj, "external_id") and not obj.external_id:
        obj.external_id = None
    if hasattr(obj, "updated_by_id"):
        obj.updated_by = actor
    if not is_new and hasattr(obj, "version"):
        obj.version += 1
    obj.save()
    form.save_m2m()
    after = serialize(obj, spec.form_fields)
    if is_new or before != after:
        log_change(org, obj, Action.CREATE if is_new else Action.UPDATE, before, after, actor)
    return obj


@transaction.atomic
def set_active(spec, obj, active: bool, actor):
    """Деактивация вместо удаления: история и ссылки сохраняются."""
    if obj.is_active == active:
        return obj
    before = {"is_active": obj.is_active}
    obj.is_active = active
    fields = ["is_active"]
    if hasattr(obj, "version"):
        obj.version += 1
        fields.append("version")
    if hasattr(obj, "updated_by_id"):
        obj.updated_by = actor
        fields.append("updated_by")
    obj.save(update_fields=fields + (["updated_at"] if hasattr(obj, "updated_at") else []))
    log_change(obj.org, obj, Action.ACTIVATE if active else Action.DEACTIVATE, before, {"is_active": active}, actor)
    return obj
