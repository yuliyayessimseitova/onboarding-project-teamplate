from django import template
from django.utils.translation import gettext as _

register = template.Library()


@register.filter
def fmt(item):
    """Значение метрики для экрана: N/A при нулевом знаменателе, «скрыто» для малой группы."""
    if item is None:
        return "—"
    if item.get("suppressed"):
        return _("скрыто")
    value = item.get("value")
    if value is None:
        return "N/A"
    unit = item.get("unit")
    number = f"{value:g}".replace(".", ",")
    if unit == "%":
        return f"{number} %"
    if unit == "days":
        return _("%(v)s дн.") % {"v": number}
    return number


@register.filter
def lang_text(value, lang):
    if isinstance(value, dict):
        return value.get(lang) or value.get("ru") or ""
    return value


@register.filter
def get(d, key):
    return d.get(key) if hasattr(d, "get") else None
