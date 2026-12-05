from django import template

register = template.Library()


@register.filter
def lang_text(value, lang):
    """Текст вопроса на языке интерфейса; если перевода нет — русский."""
    if isinstance(value, dict):
        return value.get(lang) or value.get("ru") or ""
    return value
