"""Рабочие дни организации: пн–пт, кроме праздничных дней (Holiday). Детерминированный код."""
import datetime as dt

from .models import Holiday


def holidays(org, start: dt.date, end: dt.date) -> set:
    if start > end:
        start, end = end, start
    return set(Holiday.objects.filter(org=org, date__gte=start, date__lte=end).values_list("date", flat=True))


def is_working_day(org, day: dt.date, _cache=None) -> bool:
    cache = _cache if _cache is not None else holidays(org, day, day)
    return day.weekday() < 5 and day not in cache


def shift_working_days(org, day: dt.date, n: int) -> dt.date:
    """Сдвиг на n рабочих дней (n < 0 — назад). n = 0 → ближайший рабочий день не позже day."""
    span = abs(n) * 2 + 14
    cache = holidays(org, day - dt.timedelta(days=span), day + dt.timedelta(days=span))
    step = 1 if n > 0 else -1
    current = day
    if n == 0:
        while not is_working_day(org, current, cache):
            current -= dt.timedelta(days=1)
        return current
    remaining = abs(n)
    while remaining:
        current += dt.timedelta(days=step)
        if is_working_day(org, current, cache):
            remaining -= 1
    return current
