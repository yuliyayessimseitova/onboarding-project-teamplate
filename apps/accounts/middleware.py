from django.conf import settings
from django.utils import translation
from django.utils.functional import SimpleLazyObject

from .policies import get_access


class AccessMiddleware:
    """Добавляет request.access (действующие роли) и язык из профиля пользователя."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.access = SimpleLazyObject(lambda: get_access(request.user))
        user = request.user
        if user.is_authenticated:
            profile = getattr(user, "profile", None)
            language = getattr(profile, "language", None)
            if language in dict(settings.LANGUAGES):
                translation.activate(language)
                request.LANGUAGE_CODE = language
        return self.get_response(request)


class SecurityHeadersMiddleware:
    """Content-Security-Policy и Permissions-Policy.

    Скрипты и стили — только с собственного домена (Bootstrap хранится локально),
    никакого inline-кода. Микрофон пока запрещён: разрешим на этапе 08 только
    для страницы голосового тренажёра.
    """

    CSP = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; "
        "form-action 'self'; frame-ancestors 'none'"
    )
    PERMISSIONS = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.setdefault("Content-Security-Policy", self.CSP)
        response.setdefault("Permissions-Policy", self.PERMISSIONS)
        return response
