"""python manage.py run_knowledge_review [--date ГГГГ-ММ-ДД] [--force]

Для каждой активной организации: в первый рабочий день месяца создаёт проверку
(повторный запуск не дублирует), в остальные дни — повторное напоминание по правилам.
Запускается ежедневно (с этапа 03 — фоновым worker'ом; до этого — вручную или по расписанию).
"""
import datetime as dt

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Organization
from apps.knowledge.review import run_monthly


class Command(BaseCommand):
    help = "Ежемесячная проверка актуальности справочников и документов (идемпотентно)."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Дата запуска (для проверки), по умолчанию — сегодня.")
        parser.add_argument("--force", action="store_true",
                            help="Создать проверку месяца, даже если день не первый рабочий.")

    def handle(self, *args, **options):
        today = None
        if options["date"]:
            try:
                today = dt.date.fromisoformat(options["date"])
            except ValueError as exc:
                raise CommandError("Дата в формате ГГГГ-ММ-ДД.") from exc
        for org in Organization.objects.filter(is_active=True):
            review, created, reminded = run_monthly(org, today=today, force=options["force"])
            if created:
                self.stdout.write(f"{org.name}: проверка {review.period} создана, пунктов: {review.items.count()}.")
            elif reminded:
                pending = review.pending.count()
                self.stdout.write(f"{org.name}: напоминание по проверке {review.period}, ожидают: {pending}.")
            elif review:
                self.stdout.write(f"{org.name}: проверка {review.period} уже есть — без изменений.")
            else:
                self.stdout.write(f"{org.name}: сегодня не первый рабочий день месяца — проверка не создаётся.")
