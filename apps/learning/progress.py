"""Вычисление прогресса только из фактов в БД (SPEC §10: «все статусы пересчитываются из БД»).

Просмотр материала засчитывает только шаг «текст/видео». Модуль освоен, когда все шаги выполнены:
материалы просмотрены, тесты и кейсы сданы по ключу, практика подтверждена человеком.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .models import Assignment, PracticeSubmission


@dataclass
class StepState:
    key: str
    type: str
    done: bool
    detail: str = ""          # viewed | passed | failed | approved | submitted | rejected | none
    attempts: int = 0
    attempts_left: int = 0
    best_score: int | None = None


@dataclass
class Progress:
    state: str                # locked | not_started | in_progress | review | completed | waived
    percent: int
    steps: list = field(default_factory=list)
    blocked_by: list = field(default_factory=list)

    @property
    def completed(self):
        return self.state == "completed"


def attempts_allowed(assignment, step, remedial_done=None):
    """Лимит попыток; после пройденного дополнительного микроурока — ещё один полный набор (повторная проверка)."""
    base = int(step.get("max_attempts", 3))
    if remedial_done is None:
        remedial_done = _remedial_completed(assignment)
    return base * (2 if remedial_done else 1)


def _remedial_completed(assignment):
    remedial = assignment.module.remedial
    if remedial is None:
        return False
    other = Assignment.objects.filter(episode=assignment.episode, module=remedial).first()
    return bool(other and compute(other, check_prereq=False).completed)


def step_states(assignment):
    viewed = set(assignment.views.values_list("step_key", flat=True))
    attempts = list(assignment.attempts.all())
    subs = list(assignment.submissions.all())
    remedial_done = None
    states = []
    for step in assignment.version.steps():
        key, kind = step["key"], step["type"]
        if kind in ("text", "video"):
            states.append(StepState(key, kind, key in viewed, "viewed" if key in viewed else "none"))
        elif kind in ("quiz", "case"):
            mine = [a for a in attempts if a.step_key == key]
            passed = any(a.passed for a in mine)
            if remedial_done is None:
                remedial_done = _remedial_completed(assignment)
            allowed = attempts_allowed(assignment, step, remedial_done)
            states.append(StepState(key, kind, passed, "passed" if passed else ("failed" if mine else "none"),
                                    attempts=len(mine), attempts_left=max(0, allowed - len(mine)),
                                    best_score=max((a.score for a in mine), default=None)))
        elif kind == "practice":
            mine = sorted((s for s in subs if s.step_key == key), key=lambda s: s.created_at)
            last = mine[-1] if mine else None
            approved = any(s.status == PracticeSubmission.Status.APPROVED for s in mine)
            detail = "approved" if approved else (last.status if last else "none")
            states.append(StepState(key, kind, approved, detail))
    return states


def blocked_by(assignment):
    """Незавершённые обязательные предшественники (не назначенные тоже блокируют)."""
    missing = []
    for pre in assignment.module.prerequisites.all():
        other = Assignment.objects.filter(episode=assignment.episode, module=pre).first()
        if other is None or not compute(other, check_prereq=False).completed:
            missing.append(pre)
    return missing


def compute(assignment, check_prereq=True) -> Progress:
    steps = step_states(assignment)
    done = sum(1 for s in steps if s.done)
    percent = round(100 * done / len(steps)) if steps else 0
    if assignment.waived_at:
        return Progress("waived", percent, steps)
    if steps and done == len(steps):
        return Progress("completed", 100, steps)
    missing = blocked_by(assignment) if check_prereq else []
    if missing:
        return Progress("locked", percent, steps, blocked_by=missing)
    if any(s.detail == "submitted" for s in steps) and all(s.done or s.detail == "submitted" for s in steps):
        return Progress("review", percent, steps)
    touched = done or any(s.detail != "none" for s in steps)
    return Progress("in_progress" if touched else "not_started", percent, steps)


STATE_ORDER = {"locked": 3, "not_started": 1, "in_progress": 0, "review": 2, "completed": 5, "waived": 6}
