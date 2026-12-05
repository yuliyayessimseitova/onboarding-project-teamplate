from django.apps import AppConfig


class AgentConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.agent"
    label = "agent"
    verbose_name = "События, задания, очередь писем"
    # Никаких фоновых потоков здесь: обработка — только в отдельном процессе run_worker.
