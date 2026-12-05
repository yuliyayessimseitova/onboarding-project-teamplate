import asyncio

from django.core.management.base import BaseCommand

from apps.training import voice_monitor


class Command(BaseCommand):
    help = "Фиксация хода голосовых тренировок сервером (sideband) и контроль длительности. Отдельный процесс."

    def handle(self, *args, **options):
        self.stdout.write("Монитор голосовых тренировок запущен.")
        asyncio.run(voice_monitor.run())
