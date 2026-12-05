"""python manage.py demo_clock [--advance-days N] [--reset --yes]

Демо-часы: показывает время симуляции, переводит вперёд (с журналом),
сбрасывает только с явным подтверждением --yes (только APP_MODE=demo).
"""
import datetime as dt

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.accounts.models import Organization
from apps.agent import clock
from apps.agent.models import ActivityLog, DemoClock


class Command(BaseCommand):
    help = "Демо-часы организаций: показать, перевести вперёд, сбросить."

    def add_arguments(self, parser):
        parser.add_argument("--advance-days", type=int, default=0)
        parser.add_argument("--reset", action="store_true")
        parser.add_argument("--yes", action="store_true", help="Подтверждение сброса.")

    def handle(self, *args, **options):
        if settings.APP_MODE != "demo":
            raise CommandError("Демо-часы доступны только при APP_MODE=demo.")
        for org in Organization.objects.filter(is_active=True):
            if options["reset"]:
                if not options["yes"]:
                    raise CommandError("Сброс демо-часов: добавьте --yes. Запланированные задания останутся как есть.")
                DemoClock.objects.filter(org=org).update(offset_seconds=0)
                ActivityLog.objects.create(org=org, kind="demo_clock_reset", message="Демо-часы сброшены командой")
            elif options["advance_days"]:
                clock.advance(org, dt.timedelta(days=options["advance_days"]))
            now = timezone.localtime(clock.now(org))
            self.stdout.write(f"{org.name}: демо-время {now:%d.%m.%Y %H:%M} "
                              f"({'симуляция' if clock.is_simulated(org) else 'реальное время'})")
