"""Схема задачи плана, проверка правилами и diff версий (детерминированный код, без ИИ).

Ту же проверку проходят: проект ИИ, шаблон, правка руководителя и импорт XLSX. Ошибки блокируют
отправку и утверждение; предупреждения показываются людям, решение за ними.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

TASK_TYPES = {"learning": gettext_lazy("обучение"), "work": gettext_lazy("рабочая задача"),
              "meeting": gettext_lazy("встреча"), "network": gettext_lazy("знакомство"),
              "safety": gettext_lazy("безопасность")}
ROLES = {"employee": gettext_lazy("сотрудник"), "manager": gettext_lazy("руководитель"),
         "mentor": gettext_lazy("наставник"), "hr": "HR"}
REVIEWERS = {"none": gettext_lazy("не требуется"), **{k: v for k, v in ROLES.items() if k != "employee"}}
CRITICALITY = {"high": gettext_lazy("высокая"), "normal": gettext_lazy("обычная"), "low": gettext_lazy("низкая")}
EVIDENCE = {"none": gettext_lazy("не требуется"), "confirmation": gettext_lazy("подтверждение проверяющего"),
            "document": gettext_lazy("документ/файл"), "demo": gettext_lazy("демонстрация работы"),
            "test": gettext_lazy("тест"), "observation": gettext_lazy("наблюдение в работе")}
CHECKPOINTS = {"": "—", "30": "30", "60": "60", "90": "90"}
# XP — фиксированные значения по типу (код, не модель); не являются кадровой оценкой.
XP_BY_TYPE = {"learning": 10, "work": 20, "meeting": 5, "network": 5, "safety": 15}
STAGES = [("day1", gettext_lazy("День 1"), 1, 1), ("days2_5", gettext_lazy("Дни 2–5"), 2, 5),
          ("weeks2_4", gettext_lazy("Недели 2–4"), 6, 28), ("month2", gettext_lazy("Второй месяц"), 29, 60),
          ("month3", gettext_lazy("Третий месяц и далее"), 61, 10_000)]
DAY_MINUTES_LIMIT = 480
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
FIELDS = ("task_id", "title", "result", "description", "task_type", "assignee", "reviewer", "due_day",
          "criticality", "prerequisites", "evidence", "criterion", "duration_min", "resources", "mandatory",
          "checkpoint", "sources")
TEXT_LIMITS = {"title": 300, "result": 500, "description": 2000, "criterion": 500}


def stage_for(day: int) -> str:
    for code, _label, lo, hi in STAGES:
        if lo <= day <= hi:
            return code
    return STAGES[-1][0]


def stage_label(code):
    return next((label for c, label, *_r in STAGES if c == code), code)


def ai_output_schema() -> dict:
    """JSON-схема ответа модели (structured outputs). Диапазоны проверяет validate()."""
    def s(): return {"type": "string"}
    def arr(): return {"type": "array", "items": {"type": "string"}}
    task = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "task_id": s(), "title": s(), "result": s(), "description": s(),
            "task_type": {"type": "string", "enum": list(TASK_TYPES)},
            "assignee": {"type": "string", "enum": list(ROLES)},
            "reviewer": {"type": "string", "enum": list(REVIEWERS)},
            "due_day": {"type": "integer"},
            "criticality": {"type": "string", "enum": list(CRITICALITY)},
            "prerequisites": arr(),
            "evidence": {"type": "string", "enum": list(EVIDENCE)},
            "criterion": s(), "duration_min": {"type": "integer"}, "resources": arr(),
            "mandatory": {"type": "boolean"},
            "checkpoint": {"type": "string", "enum": list(CHECKPOINTS)},
            "sources": arr(),
        },
        "required": list(FIELDS),
    }
    return {
        "type": "object", "additionalProperties": False,
        "properties": {"summary": s(), "duration_days": {"type": "integer"},
                       "tasks": {"type": "array", "items": task}, "gaps": arr(), "questions": arr()},
        "required": ["summary", "duration_days", "tasks", "gaps", "questions"],
    }


@dataclass
class Issue:
    level: str  # error | warning
    code: str
    message: str
    task_id: str = ""


def normalize(raw: dict) -> dict:
    """Приводит задачу к каноническому виду (строки обрезаны, списки без пустых, XP по типу)."""
    t = {k: raw.get(k) for k in FIELDS}
    for key in ("task_id", "title", "result", "description", "criterion", "checkpoint"):
        t[key] = str(t[key] or "").strip()
    for key in ("prerequisites", "resources", "sources"):
        value = t[key] or []
        if isinstance(value, str):
            value = re.split(r"[;,\n]", value)
        t[key] = [str(v).strip() for v in value if str(v).strip()]
    for key, default in (("task_type", "work"), ("assignee", "employee"), ("reviewer", "none"),
                         ("criticality", "normal"), ("evidence", "none")):
        t[key] = str(t[key] or default).strip()
    t["mandatory"] = bool(t["mandatory"])
    for key in ("due_day", "duration_min"):
        try:
            t[key] = int(t[key])
        except (TypeError, ValueError):
            t[key] = None
    t["xp"] = XP_BY_TYPE.get(t["task_type"], 0)
    t["stage"] = stage_for(t["due_day"]) if isinstance(t["due_day"], int) else ""
    return t


def _structure(tasks, duration):
    issues = []
    ids = [t["task_id"] for t in tasks]
    seen = set()
    for t in tasks:
        tid = t["task_id"]
        if not TASK_ID_RE.match(tid):
            issues.append(Issue("error", "bad_id", _("Некорректный идентификатор задачи «%s».") % tid[:40], tid))
        elif tid in seen:
            issues.append(Issue("error", "dup_id", _("Идентификатор задачи повторяется: %s.") % tid, tid))
        seen.add(tid)
        if not t["title"]:
            issues.append(Issue("error", "no_title", _("У задачи нет названия."), tid))
        for key, limit in TEXT_LIMITS.items():
            if len(t[key]) > limit:
                issues.append(Issue("error", "too_long", _("Поле «%(f)s» длиннее %(n)s символов.") % {
                    "f": key, "n": limit}, tid))
        for key, allowed in (("task_type", TASK_TYPES), ("assignee", ROLES), ("reviewer", REVIEWERS),
                             ("criticality", CRITICALITY), ("evidence", EVIDENCE), ("checkpoint", CHECKPOINTS)):
            if t[key] not in allowed:
                issues.append(Issue("error", "bad_enum", _("Недопустимое значение поля «%(f)s»: %(v)s.") % {
                    "f": key, "v": t[key][:40]}, tid))
        if not isinstance(t["due_day"], int) or not 1 <= t["due_day"] <= duration:
            issues.append(Issue("error", "bad_day", _("День выполнения должен быть от 1 до %s.") % duration, tid))
        if not isinstance(t["duration_min"], int) or not 5 <= t["duration_min"] <= 480:
            issues.append(Issue("error", "bad_duration", _("Длительность — от 5 до 480 минут."), tid))
        for p in t["prerequisites"]:
            if p not in ids:
                issues.append(Issue("error", "bad_prereq", _("Предусловие %s не найдено в плане.") % p[:40], tid))
            elif p == tid:
                issues.append(Issue("error", "self_prereq", _("Задача не может зависеть от самой себя."), tid))
    if not issues:
        by_id = {t["task_id"]: t for t in tasks}
        for t in tasks:
            for p in t["prerequisites"]:
                if by_id[p]["due_day"] > t["due_day"]:
                    issues.append(Issue("error", "prereq_late", _("Предусловие %(p)s запланировано позже задачи.") % {
                        "p": p}, t["task_id"]))
        if _has_cycle(by_id):
            issues.append(Issue("error", "cycle", _("В предусловиях есть цикл.")))
    return issues


def _has_cycle(by_id):
    state = {}

    def visit(tid):
        if state.get(tid) == 1:
            return True
        if state.get(tid) == 2:
            return False
        state[tid] = 1
        if any(visit(p) for p in by_id[tid]["prerequisites"]):
            return True
        state[tid] = 2
        return False

    return any(visit(tid) for tid in by_id)


def _ancestors(by_id, tid, acc=None):
    acc = set() if acc is None else acc
    for p in by_id[tid]["prerequisites"]:
        if p not in acc and p in by_id:
            acc.add(p)
            _ancestors(by_id, p, acc)
    return acc


def _rules(tasks, safety_required):
    issues = []
    by_id = {t["task_id"]: t for t in tasks}
    day1 = [t for t in tasks if t["due_day"] == 1]
    if not any(t["task_type"] in ("learning", "meeting", "network") for t in day1):
        issues.append(Issue("error", "day1_intro", _("В первый день нужно знакомство: компания, продукт, команда, "
                                                     "правила (задача типа «обучение», «встреча» или «знакомство»).")))
    if not any(t["task_type"] == "work" for t in day1):
        issues.append(Issue("error", "day1_work", _("В первый день нужна первая посильная безопасная рабочая задача.")))
    if not any(t["task_type"] == "work" and 2 <= t["due_day"] <= 5 for t in tasks):
        issues.append(Issue("error", "day2_work", _("Со второго дня нужна активная рабочая практика (рабочая задача "
                                                    "в днях 2–5).")))
    if safety_required:
        safety = [t for t in tasks if t["task_type"] == "safety" and t["mandatory"] and t["due_day"] == 1]
        if not safety:
            issues.append(Issue("error", "safety_missing", _("Для должности обязателен инструктаж по безопасности в "
                                                             "первый день (обязательная задача типа «безопасность»).")))
        else:
            safety_ids = {t["task_id"] for t in safety}
            for t in tasks:
                if t["task_type"] == "work" and not (_ancestors(by_id, t["task_id"]) & safety_ids):
                    issues.append(Issue("error", "safety_bypass", _("Рабочая задача без предусловия «инструктаж по "
                                                                    "безопасности»: допуск не может быть обойдён."),
                                        t["task_id"]))
    load = {}
    for t in tasks:
        load[t["due_day"]] = load.get(t["due_day"], 0) + (t["duration_min"] or 0)
    for day, minutes in sorted(load.items()):
        if minutes > DAY_MINUTES_LIMIT:
            issues.append(Issue("warning", "overload", _("День %(d)s перегружен: %(m)s мин при ориентире %(l)s.") % {
                "d": day, "m": minutes, "l": DAY_MINUTES_LIMIT}))
    for t in tasks:
        if t["task_type"] == "work" and t["evidence"] != "none" and t["reviewer"] == "none":
            issues.append(Issue("warning", "no_reviewer", _("Рабочий результат требует подтверждения, но проверяющий "
                                                            "не указан."), t["task_id"]))
    return issues


def _checkpoints(tasks, duration):
    issues = []
    for cp in ("30", "60", "90"):
        if int(cp) <= duration and not any(t["checkpoint"] == cp for t in tasks):
            issues.append(Issue("warning", "no_checkpoint", _("Нет контрольной точки %s дней.") % cp))
    return issues


def _mandatory_kept(tasks, reference):
    """Обязательные мероприятия эталонной версии нельзя удалить или сделать необязательными."""
    issues = []
    current = {t["task_id"]: t for t in tasks}
    for ref in reference or []:
        if not ref.get("mandatory"):
            continue
        new = current.get(ref["task_id"])
        if new is None:
            issues.append(Issue("error", "mandatory_removed", _("Удалено обязательное мероприятие «%s».") %
                                ref.get("title", "")[:120], ref["task_id"]))
        elif not new["mandatory"]:
            issues.append(Issue("error", "mandatory_demoted", _("Обязательное мероприятие нельзя сделать "
                                                                "необязательным."), ref["task_id"]))
        elif (new["duration_min"] or 0) < (ref.get("duration_min") or 0):
            issues.append(Issue("error", "mandatory_shortened", _("Обязательное мероприятие нельзя сократить по "
                                                                  "времени."), ref["task_id"]))
    return issues


def _sources(tasks, allowed_sources):
    issues = []
    for t in tasks:
        unknown = [s for s in t["sources"] if s not in allowed_sources]
        if unknown:
            issues.append(Issue("error", "bad_source", _("Ссылка на несуществующий источник: %s.") %
                                ", ".join(unknown)[:80], t["task_id"]))
        elif not t["sources"]:
            issues.append(Issue("warning", "no_source", _("У задачи нет источника — проверьте её вручную."),
                                t["task_id"]))
    return issues


def validate(tasks_raw, duration, *, safety_required=False, reference=None, allowed_sources=None):
    """Возвращает (нормализованные задачи, список Issue). allowed_sources=None — источники не проверяются."""
    issues = []
    if not isinstance(duration, int) or not 5 <= duration <= 365:
        return [], [Issue("error", "bad_plan_duration", _("Срок адаптации — от 5 до 365 дней."))]
    if not isinstance(tasks_raw, list) or not tasks_raw:
        return [], [Issue("error", "no_tasks", _("В плане нет задач."))]
    if len(tasks_raw) > 300:
        return [], [Issue("error", "too_many", _("Слишком много задач (больше 300)."))]
    tasks = [normalize(t if isinstance(t, dict) else {}) for t in tasks_raw]
    issues += _structure(tasks, duration)
    if not any(i.level == "error" for i in issues):
        issues += _rules(tasks, safety_required)
    issues += _checkpoints(tasks, duration)
    issues += _mandatory_kept(tasks, reference)
    if allowed_sources is not None:
        issues += _sources(tasks, set(allowed_sources))
    tasks.sort(key=lambda t: (t["due_day"] if isinstance(t["due_day"], int) else 0, t["task_id"]))
    return tasks, issues


def has_errors(issues):
    return any(i.level == "error" for i in issues)


COMPARED = [f for f in FIELDS if f != "task_id"]


def diff(old_tasks, new_tasks, old_duration=None, new_duration=None):
    old = {t["task_id"]: t for t in old_tasks or []}
    new = {t["task_id"]: t for t in new_tasks or []}
    result = {"added": [new[k] for k in new if k not in old], "removed": [old[k] for k in old if k not in new],
              "changed": [], "duration": None}
    for key in new:
        if key in old:
            fields = [(f, old[key].get(f), new[key].get(f)) for f in COMPARED if old[key].get(f) != new[key].get(f)]
            if fields:
                result["changed"].append({"task": new[key], "fields": fields})
    if old_duration is not None and old_duration != new_duration:
        result["duration"] = (old_duration, new_duration)
    result["empty"] = not (result["added"] or result["removed"] or result["changed"] or result["duration"])
    return result


def due_date(org, start: dt.date, day: int, _workdays=None) -> dt.date:
    """День N плана = дата выхода + (N−1) календарных дней, перенесённая на ближайший рабочий день."""
    from apps.directory.workdays import holidays, is_working_day

    target = start + dt.timedelta(days=day - 1)
    cache = _workdays if _workdays is not None else holidays(org, target, target + dt.timedelta(days=20))
    while not is_working_day(org, target, cache):
        target += dt.timedelta(days=1)
    return target
