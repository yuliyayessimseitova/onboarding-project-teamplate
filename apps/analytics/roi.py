"""Сценарная экономическая модель (SPEC §14). Сценарий — не гарантия и не фактический результат.

Высвобожденные часы и денежная экономия показываются раздельно; часы в ROI включаются, только если пользователь
явно так решил (иначе двойной счёт с ускорением). Нет фактической базы — расчёт помечается как прогноз.
"""
from decimal import Decimal, InvalidOperation

from django.utils.translation import gettext_lazy as _

FIELDS = [
    ("hires", _("Число новичков за период")),
    ("hr_hours_base", _("Часы HR на новичка до (база)")),
    ("hr_hours_pilot", _("Часы HR на новичка в пилоте")),
    ("hour_cost", _("Стоимость часа HR")),
    ("ttp_days_saved", _("Сокращение TTP, дней")),
    ("daily_value", _("Ценность дня продуктивной работы")),
    ("leavers_avoided", _("Предотвращённых ранних уходов")),
    ("replacement_cost", _("Стоимость замены сотрудника")),
    ("cost_api", _("Затраты на API")),
    ("cost_dev", _("Затраты на разработку")),
    ("cost_support", _("Затраты на поддержку")),
]
SCENARIOS = (("pessimistic", Decimal("0.5")), ("base", Decimal("1")), ("optimistic", Decimal("1.5")))


def parse(data):
    values, errors = {}, []
    for key, label in FIELDS:
        raw = (data.get(key) or "").strip().replace(",", ".").replace(" ", "")
        if raw == "":
            values[key] = None
            continue
        try:
            value = Decimal(raw)
        except InvalidOperation:
            errors.append(f"{label}: {_('не число')}")
            continue
        if value < 0:
            errors.append(f"{label}: {_('не может быть отрицательным')}")
            continue
        values[key] = value
    return values, errors


def compute(values, include_hours=False):
    if any(values.get(k) is None for k, _ in FIELDS):
        return None
    v = values
    costs = v["cost_api"] + v["cost_dev"] + v["cost_support"]
    out = {"costs": costs, "scenarios": []}
    hours_per = v["hr_hours_base"] - v["hr_hours_pilot"]
    for name, k in SCENARIOS:
        hours = hours_per * v["hires"] * k
        hours_value = hours * v["hour_cost"]
        acceleration = v["ttp_days_saved"] * k * v["daily_value"] * v["hires"]
        attrition = v["leavers_avoided"] * k * v["replacement_cost"]
        benefit = acceleration + attrition + (hours_value if include_hours else Decimal(0))
        roi = None if costs == 0 else round((benefit - costs) / costs * 100, 1)
        out["scenarios"].append({"name": name, "factor": k, "hours": hours.quantize(Decimal("0.1")),
                                 "hours_value": hours_value.quantize(Decimal("1")),
                                 "acceleration": acceleration.quantize(Decimal("1")),
                                 "attrition": attrition.quantize(Decimal("1")),
                                 "benefit": benefit.quantize(Decimal("1")),
                                 "roi": roi})
    return out
