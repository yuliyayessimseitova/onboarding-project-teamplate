"""report_due: ежемесячный срез метрик (код) и необязательная интерпретация ИИ (гипотезы, не факты)."""
from __future__ import annotations

import json

from apps.accounts.models import EmploymentEpisode
from apps.agent import clock

from . import metrics as m
from . import passport
from .models import MetricSnapshot

INTERPRETATION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"summary": {"type": "string"}, "hypotheses": {"type": "array", "items": {"type": "string"}},
                   "recommendations": {"type": "array", "items": {"type": "string"}},
                   "data_limitations": {"type": "array", "items": {"type": "string"}}},
    "required": ["summary", "hypotheses", "recommendations", "data_limitations"],
}


def compute_values(org, as_of):
    facts = m.build_facts(EmploymentEpisode.objects.filter(org=org))
    values = {"cohort": [], "times": {}, "plan": {}}
    for row in m.cohort_table(facts, as_of):
        values["cohort"].append({"n": row["n"], "mature": row["mature"], "immature": row["immature"],
                                 **{k: {"value": row[k].value, "num": row[k].numerator, "den": row[k].denominator}
                                    for k in ("achieved", "retention", "both", "turnover", "vol_turnover")}})
    for key in ("ttft", "ttfv", "tti", "ttp"):
        r = getattr(m, key)(facts, as_of)
        values["times"][key] = {"value": r.value, "n": r.n, "missing": r.missing}
    for key, r in m.plan_metrics(facts, as_of).items():
        values["plan"][key] = {"value": r.value, "num": r.numerator, "den": r.denominator}
    return values


def monthly_snapshot(org, interpret=None):
    from apps.agent.models import OrgSettings
    as_of = clock.today(org)
    values = compute_values(org, as_of)
    values["interpretation"] = None
    cfg = OrgSettings.for_org(org)
    if interpret is None:
        interpret = cfg.agent_use_ai and cfg.agent_mode != OrgSettings.AgentMode.OFF
    if interpret:
        values["interpretation"] = _interpret(org, values)
    return MetricSnapshot.objects.create(org=org, passport_version=passport.VERSION, as_of=as_of,
                                         filters={"auto": "monthly"}, values=values)


def _interpret(org, values):
    """ИИ получает только посчитанные кодом числа; не придумывает цифр, отделяет гипотезы от фактов."""
    from apps.integrations import textai
    system = ("Ты помогаешь HR читать метрики адаптации. Используй только переданные числа, не придумывай новых. "
              "Отделяй факты от гипотез, не утверждай причинность по корреляции, учитывай размер выборки, "
              "незрелые наблюдения и пропуски. Не делай выводов о конкретных людях.")
    try:
        result = textai.generate_json(org, purpose="report_interpretation", system=system,
                                      prompt="Метрики (паспорт " + passport.VERSION + "):\n" +
                                      json.dumps(values, ensure_ascii=False), schema=INTERPRETATION_SCHEMA,
                                      max_tokens=1500)
    except textai.TextAIError as exc:
        return {"error": exc.message}
    return {**result.data, "source": "ИИ: интерпретация чисел среза; не является фактом",
            "ai_request": str(result.record.pk)}
