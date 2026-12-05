"""python manage.py sync_drive — синхронизация разрешённых папок Google Drive для всех организаций."""
from django.core.management.base import BaseCommand

from apps.accounts.models import Organization
from apps.integrations.models import AllowedDriveFolder
from apps.knowledge.drive_sync import sync_drive


class Command(BaseCommand):
    help = "Синхронизирует разрешённые папки Google Drive (только если Google подключён)."

    def handle(self, *args, **options):
        for org in Organization.objects.filter(is_active=True):
            if not AllowedDriveFolder.objects.filter(org=org, is_active=True).exists():
                continue
            run = sync_drive(org)
            self.stdout.write(f"{org.name}: {run.get_status_display()} {run.stats} {run.error}")
