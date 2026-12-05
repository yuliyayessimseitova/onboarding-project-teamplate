"""python manage.py db_fingerprint [--as-of ГГГГ-ММ-ДД] — «отпечаток» базы для сверки переноса (A36).

Выводит JSON: число строк по каждой модели, проверку целостности связей, контрольную сумму логинов
(имя + хеш пароля, без самих хешей в выводе) и ключевые метрики аналитики на фиксированную дату.
Одинаковый отпечаток двух баз = перенос без потерь. Ничего не меняет в базе.
"""
import datetime as dt
import hashlib
import json

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import connection


class Command(BaseCommand):
    help = "Отпечаток базы: строки, связи, логины, метрики (только чтение)."

    def add_arguments(self, parser):
        parser.add_argument("--as-of", default="2026-11-28")

    def handle(self, *args, **opts):
        counts = {}
        for model in apps.get_models():
            if model._meta.proxy or not model._meta.managed:
                continue
            counts[model._meta.label] = model._default_manager.count()
        # Служебные типы/права считаем только для действующих моделей: «осиротевшие» записи отключённых
        # приложений (например, админки Django) не переносятся и не являются данными.
        from django.contrib.auth.models import Permission
        from django.contrib.contenttypes.models import ContentType
        live = [c.pk for c in ContentType.objects.all() if c.model_class() is not None]
        counts["contenttypes.ContentType"] = len(live)
        counts["auth.Permission"] = Permission.objects.filter(content_type_id__in=live).count()
        try:
            connection.check_constraints()
            integrity = "ok"
        except Exception as exc:  # noqa: BLE001
            integrity = f"error: {exc}"[:300]
        users = sorted(get_user_model().objects.values_list("username", "password", "is_active"))
        logins = hashlib.sha256(json.dumps(users).encode()).hexdigest()
        from apps.accounts.models import Organization
        from apps.analytics.report import compute_values
        as_of = dt.date.fromisoformat(opts["as_of"])
        metrics = {org.slug: compute_values(org, as_of) for org in Organization.objects.order_by("slug")}
        out = {"vendor": connection.vendor, "rows": counts, "total_rows": sum(counts.values()),
               "integrity": integrity, "users": len(users), "logins_sha256": logins,
               "metrics_sha256": hashlib.sha256(json.dumps(metrics, sort_keys=True, default=str).encode()).hexdigest()}
        self.stdout.write(json.dumps(out, ensure_ascii=False, sort_keys=True, indent=1))
