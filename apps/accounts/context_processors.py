from django.conf import settings

from .navigation import build_menu


def navigation(request):
    """Меню и список языков для шаблонов. Для анонимных — без меню."""
    context = {"available_languages": settings.LANGUAGES, "app_mode": settings.APP_MODE}
    user = getattr(request, "user", None)
    access = getattr(request, "access", None)
    if user is not None and user.is_authenticated and access is not None:
        context["menu_sections"] = build_menu(access)
        context["current_employee"] = access.employee
    return context
