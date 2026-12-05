"""Демо-часы организации (SPEC §3, §18): изолированное время симуляции.

Системные часы не меняются. now(org) = реальное время + смещение организации.
Каждое перемещение времени пишется в журнал; назад время не переводится.
"""
import datetime as dt

from django.db import transaction
from django.utils import timezone

from .models import ActivityLog, DemoClock


def offset(org) -> dt.timedelta:
    value = DemoClock.objects.filter(org=org).values_list("offset_seconds", flat=True).first() or 0
    return dt.timedelta(seconds=value)


def now(org) -> dt.datetime:
    return timezone.now() + offset(org)


def today(org) -> dt.date:
    return timezone.localtime(now(org)).date()


def is_simulated(org) -> bool:
    return offset(org) != dt.timedelta(0)


@transaction.atomic
def advance(org, delta: dt.timedelta, actor=None) -> dt.datetime:
    if delta <= dt.timedelta(0):
        raise ValueError("Демо-время можно только перевести вперёд.")
    if delta > dt.timedelta(days=120):
        raise ValueError("За один шаг — не больше 120 дней.")
    clock, _ = DemoClock.objects.select_for_update().get_or_create(org=org)
    before = timezone.now() + dt.timedelta(seconds=clock.offset_seconds)
    clock.offset_seconds += int(delta.total_seconds())
    clock.save(update_fields=["offset_seconds", "updated_at"])
    after = before + delta
    ActivityLog.objects.create(
        org=org, kind="demo_clock_advanced", actor=actor, sim_time=after,
        message=f"Демо-время переведено вперёд на {delta.days} дн.",
        details={"from": before.isoformat(), "to": after.isoformat()},
    )
    return after
