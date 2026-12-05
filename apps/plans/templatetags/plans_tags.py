from django import template

from apps.plans import schema

register = template.Library()
MAPS = {"task_type": schema.TASK_TYPES, "assignee": schema.ROLES, "reviewer": schema.REVIEWERS,
        "criticality": schema.CRITICALITY, "evidence": schema.EVIDENCE, "checkpoint": schema.CHECKPOINTS}


@register.filter
def enum_label(value, kind):
    return MAPS.get(kind, {}).get(value, value)


@register.filter
def stage_label(code):
    return schema.stage_label(code)


@register.filter
def field_label(name):
    from django.utils.translation import gettext as _

    labels = {"title": _("название"), "result": _("результат"), "description": _("описание"),
              "task_type": _("тип"), "assignee": _("исполнитель"), "reviewer": _("проверяющий"),
              "due_day": _("день"), "criticality": _("критичность"), "prerequisites": _("предусловия"),
              "evidence": _("подтверждение"), "criterion": _("критерий"), "duration_min": _("длительность"),
              "resources": _("ресурсы"), "mandatory": _("обязательность"), "checkpoint": _("контрольная точка"),
              "sources": _("источники"), "xp": "XP", "stage": _("этап")}
    return labels.get(name, name)
