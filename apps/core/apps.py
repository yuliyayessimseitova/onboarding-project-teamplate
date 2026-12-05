from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    label = "core"
    # Важно: здесь НЕ запускаются фоновые задачи (см. docs/adr/0002-worker.md).
