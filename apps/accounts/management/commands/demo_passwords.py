"""python manage.py demo_passwords — пароли ТОЛЬКО для вымышленных демо-учёток.

- Генерирует новый случайный пароль каждой учётной записи с profile.is_demo=True.
- Записывает их в var/demo_credentials.txt (права 600, папка var/ исключена из Git).
- Печатает пароли один раз (без --quiet).
- --if-missing: ничего не делает, если файл есть и у всех демо-учёток пароль задан.
- Реальные (не демо) учётные записи не трогает. Работает только при APP_MODE=demo.
"""
import os
import secrets
import stat
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import RoleAssignment
from apps.accounts.policies import get_access

CREDENTIALS_FILE = Path(settings.BASE_DIR) / "var" / "demo_credentials.txt"


def _role_label(user) -> str:
    access = get_access(user)
    labels = [str(RoleAssignment.Role(r).label) for r in access.roles]
    if access.is_technical_admin:
        labels.append("Технический администратор")
    return ", ".join(sorted(labels)) or "—"


class Command(BaseCommand):
    help = "Генерирует пароли вымышленных демо-учёток и сохраняет их в var/demo_credentials.txt."

    def add_arguments(self, parser):
        parser.add_argument("--if-missing", action="store_true",
                            help="Только если файла нет или у демо-учётки нет пароля.")
        parser.add_argument("--quiet", action="store_true", help="Не печатать пароли, только записать файл.")

    def handle(self, *args, **options):
        if settings.APP_MODE != "demo":
            raise CommandError("demo_passwords разрешён только при APP_MODE=demo.")
        User = get_user_model()
        users = list(User.objects.filter(profile__is_demo=True, is_active=True).order_by("username"))
        if not users:
            self.stdout.write("Демо-учёток нет. Сначала выполните: python manage.py seed_demo")
            return
        if options["if_missing"] and CREDENTIALS_FILE.exists() and all(u.has_usable_password() for u in users):
            self.stdout.write(f"Пароли демо-учёток уже заданы: {CREDENTIALS_FILE.relative_to(settings.BASE_DIR)}")
            return

        rows = []
        with transaction.atomic():
            for user in users:
                password = secrets.token_urlsafe(12)
                user.set_password(password)
                user.save(update_fields=["password"])
                rows.append((user.username, _role_label(user), password))

        CREDENTIALS_FILE.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# AI Onboarding — ВЫМЫШЛЕННЫЕ демо-учётные записи NOVA Demo.",
            "# Файл не хранится в Git. Не используйте эти пароли где-либо ещё.",
            "# Повторная генерация: python manage.py demo_passwords",
            "",
        ]
        width = max(len(u) for u, _, _ in rows)
        lines += [f"{u.ljust(width)}  {p}  ({r})" for u, r, p in rows]
        fd = os.open(CREDENTIALS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        os.chmod(CREDENTIALS_FILE, stat.S_IRUSR | stat.S_IWUSR)

        rel = CREDENTIALS_FILE.relative_to(settings.BASE_DIR)
        if options["quiet"]:
            self.stdout.write(f"Пароли {len(rows)} демо-учёток записаны в {rel} (на экран не выводятся).")
        else:
            self.stdout.write("\n".join(lines[4:]))
            self.stdout.write(f"Сохранено в {rel}.")
