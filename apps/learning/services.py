"""Сервисы мини-LMS: назначение, просмотр, попытки, практика, проверка, освобождение, утверждение версий.

Оценка тестов — по ключу на сервере; ключ в браузер не передаётся. Повторные действия идемпотентны.
"""
from __future__ import annotations

import datetime as dt

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import EmploymentEpisode
from apps.agent import clock
from apps.agent import services as agent

from . import gamification, progress
from .models import Assignment, Attempt, LearningModule, ModuleVersion, PracticeSubmission, StepView

ACTIVE = (EmploymentEpisode.Status.PREBOARDING, EmploymentEpisode.Status.ONBOARDING)
MANDATORY_DAY, OTHER_DAY = 5, 14  # день плана для срока модуля — демо-пример, не норматив


class LearningError(ValueError):
    pass


def _step(assignment, key):
    step = next((s for s in assignment.version.steps() if s["key"] == key), None)
    if step is None:
        raise LearningError("Шаг не найден.")
    return step


def _due(episode, day):
    from apps.plans import schema

    start = episode.actual_start_date or episode.planned_start_date
    return schema.due_date(episode.org, start, day) if start else None


@transaction.atomic
def assign(episode, module, actor=None, source=Assignment.Source.ROLE):
    if episode.status not in ACTIVE:
        raise LearningError("Адаптация не активна — новые задания не назначаются.")
    version = module.approved_version
    if version is None:
        raise LearningError("У модуля нет утверждённой версии.")
    assignment, created = Assignment.objects.get_or_create(
        episode=episode, module=module,
        defaults={"org": episode.org, "version": version, "source": source, "created_by": actor,
                  "due_date": _due(episode, MANDATORY_DAY if module.mandatory else OTHER_DAY)})
    if created:
        agent.log(episode.org, "learning_assigned",
                  f"Назначен модуль «{version.title()}» ({assignment.get_source_display()})",
                  actor=actor, episode=str(episode.pk))
    return assignment, created


def modules_for_job(org, job):
    qs = LearningModule.objects.filter(org=org, versions__status=ModuleVersion.Status.APPROVED).distinct()
    return [m for m in qs.filter(remedial_only=False).prefetch_related("job_profiles")
            if not m.job_profiles.exists() or m.job_profiles.filter(pk=job.pk).exists()]


def assign_for_role(episode, actor=None):
    from apps.plans.services import job_for_episode

    job = job_for_episode(episode)
    if job is None or episode.status not in ACTIVE:
        return 0
    return sum(assign(episode, m, actor)[1] for m in modules_for_job(episode.org, job))


def _guard(assignment):
    if assignment.episode.status not in ACTIVE:
        raise LearningError("Адаптация завершена — задание закрыто.")
    if assignment.waived_at:
        raise LearningError("Модуль снят решением HR.")
    state = progress.compute(assignment)
    if state.state == "locked":
        raise LearningError("Модуль откроется после: " + ", ".join(str(m) for m in state.blocked_by))
    return state


@transaction.atomic
def mark_viewed(assignment, step_key):
    step = _step(assignment, step_key)
    if step["type"] not in ("text", "video"):
        raise LearningError("Этот шаг засчитывается только проверкой, не просмотром.")
    _guard(assignment)
    _view, created = StepView.objects.get_or_create(assignment=assignment, step_key=step_key)
    after(assignment)
    return created


def grade(step, answers):
    """Детерминированная проверка по ключу. answers: {question_key: option_key}."""
    questions = step["questions"]
    results = {}
    for qn in questions:
        results[qn["key"]] = str(answers.get(qn["key"], "")) == qn["answer"]
    correct = sum(results.values())
    score = round(100 * correct / len(questions)) if questions else 0
    return correct, len(questions), score, score >= int(step.get("pass_score", 80)), results


@transaction.atomic
def submit_attempt(assignment, step_key, answers):
    assignment = Assignment.objects.select_for_update().get(pk=assignment.pk)
    step = _step(assignment, step_key)
    if step["type"] not in ("quiz", "case"):
        raise LearningError("Это не тест.")
    state = _guard(assignment)
    st = next(s for s in state.steps if s.key == step_key)
    if st.done:
        raise LearningError("Тест уже сдан — повторная попытка не нужна.")
    if st.attempts_left <= 0:
        raise LearningError("Попытки закончились. Пройдите дополнительный материал или обратитесь к наставнику.")
    valid = {qn["key"]: {o["key"] for o in qn["options"]} for qn in step["questions"]}
    clean = {k: str(v) for k, v in answers.items() if k in valid and str(v) in valid[k]}
    if len(clean) != len(valid):
        raise LearningError("Ответьте на все вопросы.")
    correct, total, score, passed, results = grade(step, clean)
    attempt = Attempt.objects.create(assignment=assignment, step_key=step_key, answers=clean, correct=correct,
                                     total=total, score=score, passed=passed)
    if not passed and st.attempts_left - 1 <= 0:
        _assign_remedial(assignment)
    after(assignment)
    return attempt, results


def _assign_remedial(assignment):
    """Пробел → утверждённый необязательный микроурок (уровень 2 автоматизации) → повторная проверка."""
    remedial = assignment.module.remedial
    if remedial is None or remedial.mandatory or remedial.approved_version is None:
        agent.log(assignment.org, "learning_failed", f"Тест «{assignment.version.title()}» не сдан, попытки "
                  "закончились — нужна помощь наставника", episode=str(assignment.episode_id))
        return None
    other, created = assign(assignment.episode, remedial, None, Assignment.Source.REMEDIAL)
    if created:
        agent.log(assignment.org, "learning_remedial", f"Назначен дополнительный микроурок «{other.version.title()}» "
                  f"после теста «{assignment.version.title()}»", episode=str(assignment.episode_id))
    return other


@transaction.atomic
def submit_practice(assignment, step_key, text):
    step = _step(assignment, step_key)
    if step["type"] != "practice":
        raise LearningError("Это не практическое задание.")
    _guard(assignment)
    text = (text or "").strip()
    if len(text) < 20:
        raise LearningError("Опишите результат подробнее (не меньше 20 символов).")
    existing = assignment.submissions.filter(step_key=step_key)
    if existing.filter(status__in=["submitted", "approved"]).exists():
        raise LearningError("Работа уже отправлена или подтверждена.")
    sub = PracticeSubmission.objects.create(assignment=assignment, step_key=step_key, text=text[:5000])
    agent.log(assignment.org, "practice_submitted", f"Практика «{step['title'][:80]}» отправлена на проверку",
              episode=str(assignment.episode_id))
    return sub


def reviewer_user(assignment, step):
    episode = assignment.episode
    person = episode.mentor if step.get("reviewer", "mentor") == "mentor" else episode.manager
    if person is None and step.get("reviewer") == "mentor":
        person = episode.manager  # нет наставника — проверяет руководитель
    return person.user if person and person.user_id else None


def reviewer_person(assignment, step):
    episode = assignment.episode
    role = "mentor" if step.get("reviewer", "mentor") == "mentor" and episode.mentor_id else "manager"
    return (episode.mentor if role == "mentor" else episode.manager), role


def is_reviewer(assignment, step, user):
    """Назначенный проверяющий или его заместитель (scope «практика») в окне отсутствия."""
    from apps.mentoring.delegation import acts_for

    expected = reviewer_user(assignment, step)
    if expected is not None and expected.pk == user.pk:
        return True
    person, role = reviewer_person(assignment, step)
    return acts_for(user, person, role, "practice")


@transaction.atomic
def review_practice(submission, actor, approve: bool, comment=""):
    sub = PracticeSubmission.objects.select_for_update().select_related("assignment").get(pk=submission.pk)
    step = _step(sub.assignment, sub.step_key)
    if not is_reviewer(sub.assignment, step, actor):
        raise PermissionError("Подтверждает назначенный проверяющий.")
    if sub.status != PracticeSubmission.Status.SUBMITTED:
        raise LearningError("Работа уже проверена.")
    if not approve and not (comment or "").strip():
        raise LearningError("Напишите, что доработать.")
    sub.status = PracticeSubmission.Status.APPROVED if approve else PracticeSubmission.Status.REJECTED
    sub.reviewer, sub.review_comment, sub.reviewed_at = actor, comment[:2000], timezone.now()
    sub.save()
    if approve:
        gamification.award(sub.assignment.episode, f"practice:{sub.assignment.module.code}:{sub.step_key}", 10,
                           f"Практика подтверждена: {step['title'][:200]}")
    agent.log(sub.assignment.org, "practice_reviewed", f"Практика «{step['title'][:80]}»: "
              f"{'подтверждена' if approve else 'на доработку'}", actor=actor, episode=str(sub.assignment.episode_id))
    after(sub.assignment)
    return sub


@transaction.atomic
def waive(assignment, actor, reason):
    if not (reason or "").strip():
        raise LearningError("Укажите основание решения.")
    if not assignment.module.waivable:
        raise LearningError("Этот курс нельзя пропустить даже по решению: так установлено правилами.")
    if progress.compute(assignment).completed:
        raise LearningError("Модуль уже освоен.")
    assignment.waived_by, assignment.waived_at, assignment.waive_reason = actor, timezone.now(), reason[:300]
    assignment.save(update_fields=["waived_by", "waived_at", "waive_reason"])
    agent.log(assignment.org, "learning_waived", f"Модуль «{assignment.version.title()}» снят: {reason[:200]}",
              actor=actor, episode=str(assignment.episode_id))
    return assignment


def after(assignment):
    """После любого факта: XP за освоенный модуль (один раз) и проверка достижений."""
    if progress.compute(assignment, check_prereq=False).completed:
        gamification.award(assignment.episode, f"module:{assignment.module.code}", assignment.module.xp,
                           f"Модуль освоен: {assignment.version.title()}")
    gamification.evaluate_badges(assignment.episode)


@transaction.atomic
def approve_version(version, actor):
    if version.status != ModuleVersion.Status.DRAFT:
        raise LearningError("Утвердить можно только черновик.")
    ModuleVersion.objects.filter(module=version.module, status=ModuleVersion.Status.APPROVED).update(
        status=ModuleVersion.Status.SUPERSEDED)
    version.status, version.approved_by, version.approved_at = ModuleVersion.Status.APPROVED, actor, timezone.now()
    version.save(update_fields=["status", "approved_by", "approved_at"])
    agent.log(version.module.org, "module_version_approved", f"Модуль «{version.title()}»: утверждена версия "
              f"{version.number}. Новые назначения получат её; начатые — продолжают свою версию.", actor=actor)
    return version


@transaction.atomic
def reject_version(version, actor):
    if version.status != ModuleVersion.Status.DRAFT:
        raise LearningError("Отклонить можно только черновик.")
    version.status = ModuleVersion.Status.REJECTED
    version.save(update_fields=["status"])
    return version


def upcoming(episode, days=7):
    """Ближайшие сроки: задачи плана (свои) и модули — для «плана недели» и календаря."""
    from apps.plans.models import IndividualPlan, PlanTask

    today = clock.today(episode.org)
    horizon = today + dt.timedelta(days=days)
    items = []
    plan = IndividualPlan.objects.filter(episode=episode, status=IndividualPlan.Status.ACTIVE).first()
    if plan:
        for task in plan.tasks.filter(due_date__lte=horizon).exclude(status__in=[PlanTask.Status.DONE,
                                                                               PlanTask.Status.CANCELLED]):
            items.append({"date": task.due_date, "kind": "task", "title": task.title, "obj": task,
                          "overdue": task.due_date < today, "mandatory": task.mandatory})
    for a in Assignment.objects.filter(episode=episode, due_date__isnull=False, due_date__lte=horizon,
                                       waived_at__isnull=True).select_related("module", "version"):
        state = progress.compute(a)
        if not state.completed:
            items.append({"date": a.due_date, "kind": "learning", "title": a.version.title(), "obj": a,
                          "overdue": a.due_date < today, "mandatory": a.module.mandatory, "state": state.state})
    items.sort(key=lambda i: (i["date"], not i["mandatory"]))
    return items


def mission_of_day(episode):
    """Одна главная задача на сегодня: просроченное/сегодняшнее обязательное, затем ближайшее."""
    items = upcoming(episode, days=7)
    open_items = [i for i in items if i.get("state") != "locked"]
    return open_items[0] if open_items else None
