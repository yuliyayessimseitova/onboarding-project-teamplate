"""python manage.py seed_history — демо-история для аналитики (100 исторических + текущие выходы, NOVA Demo).

Только при APP_MODE=demo, идемпотентно, без вызовов ИИ и писем. Отдельно от seed_demo, чтобы автотесты
других модулей не создавали сотни записей.
"""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Organization
from apps.analytics.demo import seed_history


class Command(BaseCommand):
    help = "Демо-история для аналитики NOVA Demo (идемпотентно)."

    def handle(self, *args, **options):
        if settings.APP_MODE != "demo":
            raise CommandError("seed_history разрешён только при APP_MODE=demo.")
        org = Organization.objects.get(slug="nova-demo")
        hr = get_user_model().objects.get(username="hr.demo")
        created = seed_history(org, hr)
        self.stdout.write(self.style.SUCCESS(
            f"История NOVA Demo: исторических +{created['historical']}, текущих +{created['current']}."))
