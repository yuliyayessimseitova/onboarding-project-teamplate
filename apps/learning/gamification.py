"""XP, уровни, личные достижения (SPEC §10). Детерминированный код, без ИИ.

XP — только за подтверждённые достижения (освоенный модуль, подтверждённая практика, выполненная задача
плана); журнал с уникальным ключом — повторный клик не начисляет. Рейтинга, публичных сравнений и игровых
санкций нет; XP не является кадровой оценкой.
"""
from django.db import IntegrityError, transaction
from django.utils.translation import gettext_lazy as _

from .models import Badge, XPEvent

# Пороги уровней — демонстрационный пример (настраиваемые значения, не норматив).
LEVELS = [(0, _("Старт")), (50, _("Знакомство")), (150, _("Практика")), (300, _("Уверенность")),
          (500, _("Самостоятельность"))]

BADGES = {
    "first_quiz": (_("Первый тест сдан"), _("Вы сдали первый тест — знания закрепляются.")),
    "first_practice": (_("Первая практика"), _("Наставник подтвердил вашу первую практическую работу.")),
    "safety_first": (_("Безопасность прежде всего"), _("Все обязательные курсы без права пропуска освоены.")),
    "first_day": (_("Первый день пройден"), _("Все задачи первого дня выполнены. Хорошее начало!")),
    "first_week": (_("Первая неделя"), _("Все задачи первых пяти дней выполнены.")),
    "mandatory_done": (_("Обязательное обучение освоено"), _("Все обязательные модули освоены.")),
}


def award(episode, key, points, reason):
    """Идемпотентно: второй вызов с тем же ключом ничего не добавляет. Возвращает True, если начислено.

    После завершения адаптации, увольнения или отказа от выхода игровые события не начисляются (этап 09).
    """
    status = type(episode).objects.filter(pk=episode.pk).values_list("status", flat=True).first()
    if status in (episode.Status.COMPLETED, episode.Status.TERMINATED, episode.Status.WITHDRAWN):
        return False
    try:
        with transaction.atomic():
            XPEvent.objects.create(org=episode.org, episode=episode, key=key[:120], points=points, reason=reason[:300])
        return True
    except IntegrityError:
        return False


def total(episode):
    return sum(episode.xp_events.values_list("points", flat=True))


def level(points):
    current = LEVELS[0]
    nxt = None
    for threshold, name in LEVELS:
        if points >= threshold:
            current = (threshold, name)
        elif nxt is None:
            nxt = (threshold, name)
    number = [t for t, _n in LEVELS].index(current[0]) + 1
    return {"number": number, "name": current[1], "next": nxt,
            "to_next": (nxt[0] - points) if nxt else 0,
            "percent": 100 if not nxt else round(100 * (points - current[0]) / (nxt[0] - current[0]))}


def _grant(episode, code):
    try:
        with transaction.atomic():
            Badge.objects.create(episode=episode, code=code)
        return True
    except IntegrityError:
        return False


def evaluate_badges(episode):
    """Проверка правил достижений по фактам в БД. Возвращает список новых кодов."""
    from apps.plans.models import IndividualPlan, PlanTask

    from . import progress
    from .models import Assignment, Attempt, PracticeSubmission

    new = []
    if Attempt.objects.filter(assignment__episode=episode, passed=True).exists() and _grant(episode, "first_quiz"):
        new.append("first_quiz")
    if PracticeSubmission.objects.filter(assignment__episode=episode, status="approved").exists() and \
            _grant(episode, "first_practice"):
        new.append("first_practice")
    assignments = list(Assignment.objects.filter(episode=episode).select_related("module", "version"))
    mandatory = [a for a in assignments if a.module.mandatory]
    strict = [a for a in mandatory if not a.module.waivable]
    if strict and all(progress.compute(a).completed for a in strict) and _grant(episode, "safety_first"):
        new.append("safety_first")
    if mandatory and all(progress.compute(a).state in ("completed", "waived") for a in mandatory) and \
            _grant(episode, "mandatory_done"):
        new.append("mandatory_done")
    plan = IndividualPlan.objects.filter(episode=episode, status=IndividualPlan.Status.ACTIVE).first()
    if plan:
        tasks = list(plan.tasks.exclude(status=PlanTask.Status.CANCELLED))
        day1 = [t for t in tasks if t.data.get("due_day") == 1]
        week = [t for t in tasks if (t.data.get("due_day") or 99) <= 5]
        if day1 and all(t.status == PlanTask.Status.DONE for t in day1) and _grant(episode, "first_day"):
            new.append("first_day")
        if week and all(t.status == PlanTask.Status.DONE for t in week) and _grant(episode, "first_week"):
            new.append("first_week")
    return new


def on_plan_task_done(task):
    """Хук из apps.plans: XP за выполненную задачу плана (по фиксированному значению задачи)."""
    episode = task.plan.episode
    points = int(task.data.get("xp") or 0)
    if points:
        award(episode, f"task:{task.pk}", points, f"Задача плана: {task.title[:200]}")
    evaluate_badges(episode)
