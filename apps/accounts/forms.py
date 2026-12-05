from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import LoginAttempt, UserProfile


def client_ip(request) -> str | None:
    # Используем только REMOTE_ADDR: заголовок X-Forwarded-For подделывается клиентом.
    # За доверенным прокси сервера компании это настраивается отдельно (docs/DEPLOYMENT.md).
    return request.META.get("REMOTE_ADDR") if request is not None else None


def is_rate_limited(username: str, ip: str | None) -> bool:
    since = timezone.now() - timedelta(minutes=settings.LOGIN_RATE_LIMIT_WINDOW_MINUTES)
    failed = LoginAttempt.objects.filter(created_at__gte=since, succeeded=False)
    if failed.filter(username=username).count() >= settings.LOGIN_RATE_LIMIT_PER_USERNAME:
        return True
    if ip and failed.filter(ip_address=ip).count() >= settings.LOGIN_RATE_LIMIT_PER_IP:
        return True
    return False


class RateLimitedAuthenticationForm(AuthenticationForm):
    """Вход с ограничением числа неудачных попыток по логину и по IP.

    Ограничение действует и для несуществующих логинов, поэтому не раскрывает,
    какие учётные записи есть в системе.
    """

    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": _("Неверный логин или пароль."),
        "rate_limited": _("Слишком много неудачных попыток входа. Подождите %(minutes)s минут и попробуйте снова."),
    }

    def clean(self):
        username = (self.cleaned_data.get("username") or "").strip().lower()[:150]
        ip = client_ip(self.request)
        if username and is_rate_limited(username, ip):
            raise forms.ValidationError(
                self.error_messages["rate_limited"],
                code="rate_limited",
                params={"minutes": settings.LOGIN_RATE_LIMIT_WINDOW_MINUTES},
            )
        try:
            cleaned = super().clean()
        except forms.ValidationError:
            if username:
                LoginAttempt.objects.create(username=username, ip_address=ip, succeeded=False)
            raise
        LoginAttempt.objects.create(username=username, ip_address=ip, succeeded=True)
        return cleaned


class LanguageForm(forms.ModelForm):
    """Единственное, что пользователь меняет в профиле сам. Роль и организация — нет."""

    class Meta:
        model = UserProfile
        fields = ["language"]
