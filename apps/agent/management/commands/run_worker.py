"""python manage.py run_worker — фоновый обработчик событий, заданий и писем (отдельный процесс).

На SQLite допускается только один worker (файл блокировки var/worker.lock).
Останавливается по Ctrl+C / SIGTERM. Стоп-кран организации проверяется на каждом проходе.
"""
import fcntl
import signal
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from apps.agent.worker import run_once


class Command(BaseCommand):
    help = "Запускает фоновый обработчик (события, задания по демо-часам, исходящие письма)."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=float, default=5.0, help="Пауза между проходами, сек.")
        parser.add_argument("--max-loops", type=int, default=0, help="Для проверки: остановиться после N проходов.")

    def handle(self, *args, **options):
        lock_file = None
        if connection.vendor == "sqlite":
            path = Path(settings.BASE_DIR) / "var" / "worker.lock"
            path.parent.mkdir(parents=True, exist_ok=True)
            lock_file = open(path, "w")  # noqa: SIM115 — держим открытым всё время работы
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise CommandError("Worker уже запущен (на SQLite допускается только один).") from exc
        stop = {"flag": False}

        def _stop(*_args):
            stop["flag"] = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        self.stdout.write("Worker запущен.")
        loops = 0
        while not stop["flag"]:
            stats = run_once(periodic=True)
            if any(stats[k] for k in ("events", "jobs", "mail")):
                self.stdout.write(f"Обработано: {stats}")
            loops += 1
            if options["max_loops"] and loops >= options["max_loops"]:
                break
            time.sleep(options["interval"])
        self.stdout.write("Worker остановлен.")
        if lock_file:
            lock_file.close()
