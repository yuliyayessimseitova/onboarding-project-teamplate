"""Настройки Django для AI Onboarding.

Все параметры окружения читаются из переменных окружения или локального
файла .env (не хранится в Git). Пример — .env.example, создание — scripts/init_env.py.
"""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy as _
from dotenv import load_dotenv

from config import env

BASE_DIR = Path(__file__).resolve().parent.parent

# Файл .env читается только если он есть; уже заданные переменные окружения
# имеют приоритет (override=False).
# AI_ONBOARDING_SKIP_DOTENV=1 — только для тестов «чистого» окружения.
if os.environ.get("AI_ONBOARDING_SKIP_DOTENV") != "1":
    load_dotenv(BASE_DIR / ".env", override=False)

# --- Базовое -----------------------------------------------------------------

SECRET_KEY = env.get_str("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    raise ImproperlyConfigured(
        "Не задан DJANGO_SECRET_KEY. Выполните `python scripts/init_env.py` — "
        "скрипт создаст локальный файл .env со случайным ключом (см. docs/SETUP.md)."
    )
if len(SECRET_KEY) < 50:
    raise ImproperlyConfigured("DJANGO_SECRET_KEY слишком короткий (нужно не меньше 50 символов).")

DEBUG = env.get_bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.get_list("DJANGO_ALLOWED_HOSTS") or ["localhost", "127.0.0.1"]
CSRF_TRUSTED_ORIGINS = env.get_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# GitHub Codespaces (тестовый стенд): доверяем ТОЛЬКО точному адресу своего
# codespace, а не всем *.app.github.dev. HTTPS там завершает прокси GitHub.
_CODESPACE = os.environ.get("CODESPACE_NAME", "").strip()
_CS_DOMAIN = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "").strip()
CODESPACE_URL = ""
if _CODESPACE and _CS_DOMAIN:
    _cs_host = f"{_CODESPACE}-{env.get_int('APP_PORT', 8000, minimum=1)}.{_CS_DOMAIN}"
    CODESPACE_URL = f"https://{_cs_host}"
    ALLOWED_HOSTS.append(_cs_host)
    CSRF_TRUSTED_ORIGINS.append(CODESPACE_URL)
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Режимы работы. Безопасные значения по умолчанию: всё внешнее выключено.
APP_MODE = env.get_choice("APP_MODE", env.APP_MODES, "demo")
MAIL_MODE = env.get_choice("MAIL_MODE", env.MAIL_MODES, "off")
AGENT_MODE = env.get_choice("AGENT_MODE", env.AGENT_MODES, "off")
EXTERNAL_SENDS_ENABLED = env.get_bool("EXTERNAL_SENDS_ENABLED", default=False)
APP_BASE_URL = env.get_str("APP_BASE_URL") or CODESPACE_URL or "http://127.0.0.1:8000"
DEMO_MAIL_ALLOWLIST = [a.lower() for a in env.get_list("DEMO_MAIL_ALLOWLIST")]

# Внешние ИИ-сервисы: модели конфигурируемые, ключи только из окружения.
# Облачная среда Claude Code Web не передаёт сессиям переменную ANTHROPIC_API_KEY (проверено 27.11.2026:
# сохранённая в окружении, она отсутствует в сессии), поэтому ключ приложения можно задать как AIO_ANTHROPIC_API_KEY.
ANTHROPIC_API_KEY = env.anthropic_key()
# Модель по умолчанию сверена с документацией Anthropic 27.11.2026; меняется переменной TEXT_MODEL.
TEXT_MODEL = env.get_str("TEXT_MODEL") or "claude-opus-5-5"
AI_TIMEOUT_SECONDS = env.get_int("AI_TIMEOUT_SECONDS", 300, minimum=10)
AI_MAX_RETRIES = env.get_int("AI_MAX_RETRIES", 2)
AI_MAX_OUTPUT_TOKENS = env.get_int("AI_MAX_OUTPUT_TOKENS", 32000, minimum=1000)
AI_EFFORT = env.get_choice("AI_EFFORT", ("low", "medium", "high", "xhigh", "max"), "medium")
# Резервная модель при отказе классификатора безопасности (server-side fallback). false — выключить.
AI_REFUSAL_FALLBACK = env.get_bool("AI_REFUSAL_FALLBACK", default=True)
AI_CHAT_MAX_TOKENS = env.get_int("AI_CHAT_MAX_TOKENS", 4000, minimum=500)
AI_CHAT_EFFORT = env.get_choice("AI_CHAT_EFFORT", ("low", "medium", "high", "xhigh", "max"), "low")
# Цены для оценки расходов (USD за 1 млн токенов). Сверять с официальной страницей цен Anthropic.
AI_PRICE_INPUT_PER_MTOK = env.get_decimal("AI_PRICE_INPUT_PER_MTOK", "4")
AI_PRICE_OUTPUT_PER_MTOK = env.get_decimal("AI_PRICE_OUTPUT_PER_MTOK", "20")
OPENAI_API_KEY = env.get_str("OPENAI_API_KEY")
# Модель Realtime сверена с типами SDK openai 3.50.0 (27.11.2026): gpt-realtime помечена устаревшей.
REALTIME_MODEL = env.get_str("REALTIME_MODEL") or "gpt-realtime-2.1"
VOICE_TRANSCRIBE_MODEL = env.get_str("VOICE_TRANSCRIBE_MODEL") or "gpt-transcribe"
VOICE_VOICE = env.get_str("VOICE_VOICE") or "marin"
# Бюджет голоса отдельно от текстового ИИ: 0 = голос запрещён. Цена минуты — оценка для лимита.
VOICE_MONTHLY_BUDGET_USD = env.get_int("VOICE_MONTHLY_BUDGET_USD", 0)
VOICE_PRICE_PER_MINUTE_USD = env.get_decimal("VOICE_PRICE_PER_MINUTE_USD", "0.30")
VOICE_TRANSCRIPT_TTL_DAYS = env.get_int("VOICE_TRANSCRIPT_TTL_DAYS", 30, minimum=1)
GOOGLE_OAUTH_CLIENT_CONFIG = env.get_str("GOOGLE_OAUTH_CLIENT_CONFIG")

# Анкеты (SPEC §13). Дни пульса — дни адаптации (день выхода = день 1); последний совпадает с итоговой.
SURVEY_PULSE_DAYS = env.get_str("SURVEY_PULSE_DAYS") or "3,7,14,30,60,90"
SURVEY_PULSE_WINDOW_DAYS = env.get_int("SURVEY_PULSE_WINDOW_DAYS", 7, minimum=1)
SURVEY_FINAL_WINDOW_DAYS = env.get_int("SURVEY_FINAL_WINDOW_DAYS", 21, minimum=1)
SURVEY_EXIT_TOKEN_DAYS = env.get_int("SURVEY_EXIT_TOKEN_DAYS", 14, minimum=1)
# Минимальный размер группы для показа агрегатов руководителю (меньше — данные скрыты).
SURVEY_MIN_GROUP = env.get_int("SURVEY_MIN_GROUP", 5, minimum=2)

# Лимиты расходов/нагрузки (числа — настраиваемые примеры, не утверждённые нормативы).
AI_DAILY_REQUEST_LIMIT = env.get_int("AI_DAILY_REQUEST_LIMIT", 200)
AI_MONTHLY_BUDGET_USD = env.get_int("AI_MONTHLY_BUDGET_USD", 0)
VOICE_SESSION_MAX_MINUTES = env.get_int("VOICE_SESSION_MAX_MINUTES", 10, minimum=1)
VOICE_DAILY_SESSION_LIMIT = env.get_int("VOICE_DAILY_SESSION_LIMIT", 5)

# --- Приложения ----------------------------------------------------------------

# django.contrib.admin не подключён: штатная админка дала бы техническому
# администратору доступ к HR-данным (SPEC §4). Технические функции — /tech/.
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "apps.core",
    "apps.accounts",
    "apps.directory",
    "apps.integrations",
    "apps.knowledge",
    "apps.agent",
    "apps.preboarding",
    "apps.plans",
    "apps.learning",
    "apps.mentoring",
    "apps.assistant",
    "apps.training",
    "apps.surveys",
    "apps.analytics",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "apps.accounts.middleware.SecurityHeadersMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.accounts.middleware.AccessMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "django.template.context_processors.i18n",
                "apps.accounts.context_processors.navigation",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# --- База данных -------------------------------------------------------------
# Локально SQLite, целевая — PostgreSQL (см. docs/adr/0001-database.md).

DATABASES = {"default": env.parse_database_url(env.get_str("DATABASE_URL"), BASE_DIR)}
if DATABASES["default"]["ENGINE"].endswith("sqlite3"):
    # Параллельная запись (несколько сессий, web + worker) без «database is locked»:
    # - IMMEDIATE: транзакция берёт блокировку на запись сразу и ждёт (timeout),
    #   а не падает при повышении блокировки чтения до записи;
    # - WAL: чтение не блокируется записью.
    DATABASES["default"]["OPTIONS"] = {
        "timeout": 20,
        "transaction_mode": "IMMEDIATE",
        "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Пароли и сессии ---------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "accounts:home"
LOGOUT_REDIRECT_URL = "accounts:login"

# Ограничение подбора пароля (значения — настраиваемые примеры).
LOGIN_RATE_LIMIT_WINDOW_MINUTES = env.get_int("LOGIN_RATE_LIMIT_WINDOW_MINUTES", 15, minimum=1)
LOGIN_RATE_LIMIT_PER_USERNAME = env.get_int("LOGIN_RATE_LIMIT_PER_USERNAME", 5, minimum=1)
LOGIN_RATE_LIMIT_PER_IP = env.get_int("LOGIN_RATE_LIMIT_PER_IP", 20, minimum=1)

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 60 * 60 * 8  # рабочий день
CSRF_COOKIE_SAMESITE = "Lax"
_HTTPS = APP_BASE_URL.startswith("https://")
SESSION_COOKIE_SECURE = _HTTPS
CSRF_COOKIE_SECURE = _HTTPS

# --- Заголовки безопасности --------------------------------------------------

# Сервер компании за HTTPS-прокси (nginx и т. п.): включаются переменными окружения, по умолчанию выключены
# (в облаке разработки и на стенде Codespaces HTTPS обеспечивает платформа). HSTS включать осознанно.
if env.get_bool("DJANGO_BEHIND_PROXY", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.get_bool("DJANGO_SECURE_SSL_REDIRECT", default=False)
SECURE_HSTS_SECONDS = env.get_int("DJANGO_HSTS_SECONDS", 0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# --- Языки и время -----------------------------------------------------------

LANGUAGE_CODE = "ru"
LANGUAGES = [
    ("ru", _("Русский")),
    ("kk", _("Қазақша")),
    ("en", _("English")),
]
LOCALE_PATHS = [BASE_DIR / "locale"]
USE_I18N = True
LANGUAGE_COOKIE_AGE = 60 * 60 * 24 * 365
LANGUAGE_COOKIE_SAMESITE = "Lax"
LANGUAGE_COOKIE_HTTPONLY = True

TIME_ZONE = "Asia/Almaty"  # локаль по умолчанию; в БД хранится UTC
USE_TZ = True

# --- Статика и файлы ---------------------------------------------------------

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
# Закрытые загрузки — вне публичной статики, выдаются только через авторизованный endpoint.
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
# Документы базы знаний — до 10 МБ (проверяется в apps/knowledge/extraction.py).
PRIVATE_MEDIA_ROOT = Path(env.get_str("PRIVATE_MEDIA_ROOT") or (BASE_DIR / "private_media"))

# --- Журналирование ----------------------------------------------------------

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "filters": {"no_4xx_traceback": {"()": "config.logging_filters.StripClientErrorTraceback"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain", "filters": ["no_4xx_traceback"]}},
    "root": {"handlers": ["console"], "level": env.get_str("LOG_LEVEL", "INFO").upper()},
    # Журнал Django — через тот же обработчик с фильтром (без дублей и трассировок 4xx).
    "loggers": {"django": {"handlers": ["console"], "level": "INFO", "propagate": False}},
}
