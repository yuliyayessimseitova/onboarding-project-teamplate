"""Настраиваемые расписания (SPEC §15): задания создаются worker'ом по демо-часам, идемпотентно по ключу.

Ключ «periodic:<имя>:<дата>» — повторный запуск в тот же день не создаёт дубль. Если демо-часы перевели вперёд,
пропущенные дни не «догоняются» молча: в журнал пишется, сколько дней пропущено.
"""
from __future__ import annotations

import datetime as dt

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import clock
from . import services as agent
from .models import OrgSettings

DEFAULTS = {
    "knowledge_review": {"enabled": True, "hour": 7,
                         "label": _("ежемесячная проверка базы знаний (первый рабочий день)")},
    "risk_scan": {"enabled": True, "hour": 8, "label": _("поиск сигналов риска по правилам")},
    "brief_daily": {"enabled": True, "hour": 8, "label": _("ежедневная сводка HR")},
    "brief_weekly": {"enabled": True, "hour": 8, "weekday": 0, "label": _("еженедельная сводка HR (понедельник)")},
    "agent_scan": {"enabled": True, "hour": 9, "label": _("агент: разбор ситуаций по сотрудникам")},
    "milestone_check": {"enabled": True, "hour": 9, "label": _("контрольные дни 30/60/90")},
    "intervention_check": {"enabled": True, "hour": 10, "label": _("проверка эффекта вмешательств")},
    "report_monthly": {"enabled": True, "hour": 9, "monthly": True, "label": _("ежемесячный отчёт: срез метрик")},
}


def config(org):
    cfg = OrgSettings.for_org(org)
    out = {}
    for name, default in DEFAULTS.items():
        custom = (cfg.schedules or {}).get(name, {})
        hour = custom.get("hour", default["hour"])
        out[name] = {**default, "enabled": bool(custom.get("enabled", default["enabled"])),
                     "hour": hour if isinstance(hour, int) and 0 <= hour <= 23 else default["hour"]}
    return out


def _first_working_of_month(org, day):
    from apps.directory.workdays import is_working_day
    current = day.replace(day=1)
    while not is_working_day(org, current):
        current += dt.timedelta(days=1)
    return current


def ensure(org):
    """Создать сегодняшние периодические задания. → число созданных."""
    cfg = OrgSettings.for_org(org)
    today = clock.today(org)
    state = dict(cfg.schedule_state or {})
    created = 0
    for name, c in config(org).items():
        if not c["enabled"]:
            continue
        if "weekday" in c and today.weekday() != c["weekday"]:
            continue
        if c.get("monthly") and today != _first_working_of_month(org, today):
            continue
        last = state.get(name)
        if last == today.isoformat():
            continue
        if last:
            gap = (today - dt.date.fromisoformat(last)).days
            step = 7 if "weekday" in c else (28 if c.get("monthly") else 1)
            if gap > step:
                agent.log(org, "schedule_gap", f"Расписание «{name}»: пропущено {gap - 1} дн. (демо-время переведено "
                          "вперёд) — пропущенные запуски не выполнялись задним числом")
        run_at = timezone.make_aware(dt.datetime.combine(today, dt.time(c["hour"])))
        _job, new = agent.schedule(org, "periodic", f"periodic:{name}:{today.isoformat()}", run_at,
                                   payload={"name": name, "date": today.isoformat()})
        created += int(new)
        state[name] = today.isoformat()
    if state != (cfg.schedule_state or {}):
        OrgSettings.objects.filter(pk=cfg.pk).update(schedule_state=state)
    return created
