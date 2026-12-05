"""python manage.py run_due_jobs — один проход по очередям (для тестов и демонстрации)."""
from django.core.management.base import BaseCommand

from apps.agent.worker import run_once


class Command(BaseCommand):
    help = "Один проход: события, задания с наступившим сроком (по демо-часам), исходящие письма."

    def handle(self, *args, **options):
        stats = run_once(periodic=True)
        self.stdout.write(f"Обработано событий: {stats['events']}, заданий: {stats['jobs']}, писем: {stats['mail']}; "
                          f"организаций на стоп-кране: {stats['paused_orgs']}.")
