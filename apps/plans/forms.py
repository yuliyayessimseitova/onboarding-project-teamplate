"""Формы: редактор задач плана (строки таблицы) и профиль успешности."""
from django import forms
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from .models import RoleSuccessProfile

EDITABLE = ("due_day", "task_type", "title", "result", "criterion", "assignee", "reviewer", "evidence",
            "duration_min", "prerequisites", "checkpoint", "criticality")
BLANK_ROWS = 3
MAX_ROWS = 300


def editor_rows(tasks):
    rows = []
    for t in tasks:
        rows.append({"new": False, **t, "prerequisites": ", ".join(t.get("prerequisites") or [])})
    for _i in range(BLANK_ROWS):
        rows.append({"new": True, "task_id": "", "due_day": "", "task_type": "work", "title": "", "result": "",
                     "criterion": "", "assignee": "employee", "reviewer": "none", "evidence": "none",
                     "duration_min": 60, "prerequisites": "", "checkpoint": "", "criticality": "normal",
                     "mandatory": False})
    return rows


def collect_tasks(post, base_tasks):
    """POST редактора → (tasks, duration, errors). Поля, которых нет в редакторе, берутся из базовой версии."""
    errors = []
    base = {t["task_id"]: t for t in base_tasks}
    try:
        count = min(int(post.get("rows", "0")), MAX_ROWS + BLANK_ROWS)
    except ValueError:
        count = 0
    try:
        duration = int(post.get("duration", "90"))
    except ValueError:
        duration = 0
        errors.append(_("Срок адаптации должен быть числом."))
    tasks, used = [], set(base)
    for i in range(count):
        p = f"t{i}-"
        tid = (post.get(p + "task_id") or "").strip()
        original = base.get(tid)
        if post.get(p + "delete"):
            if original is None:
                continue
            if original.get("mandatory"):
                errors.append(_("Обязательное мероприятие «%s» нельзя удалить.") % original["title"][:80])
                tasks.append(original)
            continue
        title = (post.get(p + "title") or "").strip()
        if original is None and not title:
            continue  # пустая строка для новой задачи
        task = dict(original or {"description": "", "resources": [], "sources": [], "mandatory": False})
        if original is None:
            n = 1
            while f"N{n:02d}" in used:
                n += 1
            tid = tid or f"N{n:02d}"
            used.add(tid)
            task["mandatory"] = bool(post.get(p + "mandatory"))
        elif not original.get("mandatory"):
            task["mandatory"] = bool(post.get(p + "mandatory"))
        task["task_id"] = tid
        for field in EDITABLE:
            task[field] = post.get(p + field, task.get(field, ""))
        tasks.append(task)
    return tasks, duration, errors


class ProfileForm(forms.Form):
    adaptation_days = forms.IntegerField(label=gettext_lazy("Срок адаптации, дней"), min_value=5, max_value=365)
    demo_norms = forms.BooleanField(label=gettext_lazy("Нормы демонстрационные (не утверждённые нормативы компании)"),
                                    required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in RoleSuccessProfile.TEXT_FIELDS:
            label = RoleSuccessProfile._meta.get_field(name).verbose_name
            self.fields[name] = forms.CharField(label=label, required=False, max_length=4000,
                                                widget=forms.Textarea(attrs={"rows": 2}))
        for field in self.fields.values():
            css = "form-check-input" if isinstance(field.widget, forms.CheckboxInput) else "form-control"
            field.widget.attrs.setdefault("class", css)
