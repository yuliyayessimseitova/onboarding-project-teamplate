"""python manage.py check_env — проверка окружения без вывода секретов."""
import os

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.migrations.executor import MigrationExecutor
from django.db import connection

from apps.core import status
from config.env import SECRET_KEYS


class Command(BaseCommand):
    help = "Показывает состояние окружения AI Onboarding (значения секретов не выводятся)."

    def handle(self, *args, **options):
        rt = status.runtime()
        db = status.database_status()
        md = status.modes()
        problems = 0

        self.stdout.write(self.style.MIGRATE_HEADING("AI Onboarding — проверка окружения"))
        self.stdout.write(f"  Python: {rt['python']}")
        if not rt["python_ok"]:
            problems += 1
            self.stdout.write(self.style.WARNING("    ! Рекомендуется Python 3.12 (допустимо 3.13)."))
        self.stdout.write(f"  Django: {rt['django']}")
        self.stdout.write(f"  ОС: {rt['os']}")
        self.stdout.write(f"  Часовой пояс: {rt['time_zone']}")

        if db["ok"]:
            self.stdout.write(self.style.SUCCESS(f"  База данных ({db['vendor']}): доступна"))
            executor = MigrationExecutor(connection)
            pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
            if pending:
                problems += 1
                self.stdout.write(self.style.WARNING(
                    f"    ! Не применено миграций: {len(pending)}. Выполните: python manage.py migrate"))
            else:
                self.stdout.write("    Миграции применены.")
        else:
            problems += 1
            self.stdout.write(self.style.ERROR(f"  База данных ({db['vendor']}): ошибка {db['error']}"))

        self.stdout.write(
            f"  Режимы: APP_MODE={md['app_mode']}, MAIL_MODE={md['mail_mode']}, "
            f"AGENT_MODE={md['agent_mode']}, внешние отправки="
            f"{'ВКЛЮЧЕНЫ' if md['external_sends_enabled'] else 'выключены'}, DEBUG={md['debug']}"
        )

        self.stdout.write("  Секреты (только факт наличия):")
        for key in sorted(SECRET_KEYS):
            if key == "DATABASE_URL":
                text = "задан" if os.environ.get(key, "").strip() else "не задан — используется локальный SQLite"
            elif key == "DJANGO_SECRET_KEY":
                text = "задан" if settings.SECRET_KEY else "не задан"
            else:
                text = "задан" if getattr(settings, key, "") else "не задан"
            self.stdout.write(f"    {key}: {text}")

        self.stdout.write("  Интеграции:")
        for item in status.integrations_status():
            self.stdout.write(f"    {item['name']}: {item['label']}")
        self.stdout.write("  (Соединения с внешними сервисами этой командой не проверяются.)")

        if problems:
            self.stdout.write(self.style.WARNING(f"Итог: замечаний — {problems}."))
        else:
            self.stdout.write(self.style.SUCCESS("Итог: окружение готово к работе."))
