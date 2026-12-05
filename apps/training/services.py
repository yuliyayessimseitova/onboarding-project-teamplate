"""Кейсы и тренировки: попытки, предварительная оценка, ручной пересмотр, апелляция, повторное обучение."""
from __future__ import annotations

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from apps.accounts.models import EmploymentEpisode
from apps.agent import services as agent
from apps.integrations import textai

from . import dialog, evaluation
from .models import CaseAttempt, RubricVersion, Scenario

Status = CaseAttempt.Status
ACTIVE = (EmploymentEpisode.Status.PREBOARDING, EmploymentEpisode.Status.ONBOARDING)


class TrainingError(ValueError):
    pass


def scenarios_for(episode):
    from apps.plans.services import job_for_episode

    job = job_for_episode(episode)
    qs = Scenario.objects.filter(org=episode.org, is_active=True, rubric__versions__status="approved").distinct()
    return [s for s in qs.prefetch_related("job_profiles") if not s.job_profiles.exists() or
            (job and s.job_profiles.filter(pk=job.pk).exists())]


def _new_attempt(episode, user, scenario, status):
    if episode.status not in ACTIVE:
        raise TrainingError("Адаптация не активна.")
    if scenario not in scenarios_for(episode):
        raise TrainingError("Этот кейс вам не назначен.")
    rv = scenario.rubric.approved_version
    if rv is None:
        raise TrainingError("У рубрики нет утверждённой версии.")
    if CaseAttempt.objects.filter(episode=episode, scenario=scenario, status=Status.IN_DIALOG).exists():
        raise TrainingError("Предыдущий диалог ещё не завершён.")
    for _try in range(3):
        last = CaseAttempt.objects.filter(episode=episode, scenario=scenario).aggregate(m=Max("number"))["m"]
        number = (last or 0) + 1
        try:
            with transaction.atomic():
                return CaseAttempt.objects.create(org=episode.org, episode=episode, user=user, scenario=scenario,
                                                  rubric_version=rv, number=number, status=status)
        except IntegrityError:
            continue
    raise TrainingError("Не удалось создать попытку, повторите.")


def _evaluate(attempt, answer_text, scenario_text):
    rv = attempt.rubric_version
    try:
        scores, percent, summary, record = evaluation.evaluate(
            attempt.org, scenario_text=scenario_text, criteria=rv.criteria, examples=rv.examples,
            answer_text=answer_text, actor=attempt.user, ref=f"case:{attempt.pk}")
    except textai.TextAIError as exc:
        attempt.status, attempt.error = Status.ERROR, exc.message[:300]
        attempt.save(update_fields=["status", "error"])
        if exc.record:
            attempt.ai_requests.add(exc.record)
        return attempt
    if record:
        attempt.ai_requests.add(record)
    attempt.scores, attempt.total_percent, attempt.summary = scores, percent, summary
    attempt.status = Status.PRELIMINARY if percent is not None else Status.INSUFFICIENT
    attempt.save(update_fields=["scores", "total_percent", "summary", "status"])
    agent.log(attempt.org, "case_evaluated", f"Кейс «{attempt.scenario.text()['title']}»: предварительно "
              f"{percent if percent is not None else 'недостаточно данных'}{'%' if percent is not None else ''}",
              actor=attempt.user, episode=str(attempt.episode_id))
    return attempt


def submit_written(episode, user, scenario, answer):
    if scenario.mode != Scenario.Mode.WRITTEN:
        raise TrainingError("Это диалоговая тренировка.")
    answer = (answer or "").strip()
    if not answer:
        raise TrainingError("Напишите ответ.")
    attempt = _new_attempt(episode, user, scenario, Status.PRELIMINARY)
    attempt.answer = answer[:8000]
    attempt.save(update_fields=["answer"])
    text = scenario.text()
    return _evaluate(attempt, attempt.answer, text.get("task", ""))


def start_dialog(episode, user, scenario):
    if scenario.mode != Scenario.Mode.DIALOG:
        raise TrainingError("Это письменный кейс.")
    attempt = _new_attempt(episode, user, scenario, Status.IN_DIALOG)
    text = scenario.text()
    try:
        reply, _end, record = dialog.customer_turn(attempt.org, text.get("persona", ""), text.get("task", ""), [],
                                                   actor=user, ref=f"dialog:{attempt.pk}")
    except textai.TextAIError as exc:
        attempt.status, attempt.error = Status.ERROR, exc.message[:300]
        attempt.save(update_fields=["status", "error"])
        return attempt
    attempt.ai_requests.add(record)
    attempt.transcript = [{"role": "customer", "text": reply}]
    attempt.save(update_fields=["transcript"])
    return attempt


def say(attempt, user, text):
    attempt = CaseAttempt.objects.get(pk=attempt.pk)
    if attempt.status != Status.IN_DIALOG or attempt.user_id != user.pk:
        raise TrainingError("Диалог завершён.")
    text = (text or "").strip()[:1500]
    if not text:
        raise TrainingError("Напишите реплику.")
    transcript = list(attempt.transcript) + [{"role": "employee", "text": text}]
    employee_turns = sum(1 for t in transcript if t["role"] == "employee")
    if employee_turns >= attempt.scenario.max_turns:
        attempt.transcript = transcript
        attempt.save(update_fields=["transcript"])
        return finish(attempt, user)
    scenario_text = attempt.scenario.text()
    try:
        reply, end, record = dialog.customer_turn(attempt.org, scenario_text.get("persona", ""),
                                                  scenario_text.get("task", ""), transcript, actor=user,
                                                  ref=f"dialog:{attempt.pk}")
    except textai.TextAIError as exc:
        attempt.transcript = transcript
        attempt.save(update_fields=["transcript"])
        raise TrainingError(f"ИИ-клиент недоступен: {exc.message} Можно завершить диалог и получить оценку по "
                            "уже сказанному.") from exc
    attempt.ai_requests.add(record)
    attempt.transcript = transcript + [{"role": "customer", "text": reply}]
    attempt.save(update_fields=["transcript"])
    if end:
        return finish(attempt, user)
    return attempt


def finish(attempt, user):
    attempt = CaseAttempt.objects.get(pk=attempt.pk)
    if attempt.status != Status.IN_DIALOG or attempt.user_id != user.pk:
        raise TrainingError("Диалог уже завершён.")
    employee_text = "\n".join(t["text"] for t in attempt.transcript if t["role"] == "employee")
    attempt.answer = employee_text
    attempt.save(update_fields=["answer"])
    scenario_text = attempt.scenario.text()
    dialog_text = "\n".join(f"{'Сотрудник' if t['role'] == 'employee' else 'Клиент'}: {t['text']}"
                            for t in attempt.transcript)
    return _evaluate(attempt, employee_text, scenario_text.get("task", "") + "\n\nДиалог:\n" + dialog_text)


def can_review(attempt, user):
    from apps.accounts.policies import get_access
    from apps.mentoring.delegation import can_act

    episode = attempt.episode
    if any(p is not None and p.user_id == user.pk for p in (episode.mentor, episode.manager)):
        return True
    access = get_access(user)
    return can_act(access, episode.mentor_id, "mentor", "practice") or \
        can_act(access, episode.manager_id, "manager", "practice")


@transaction.atomic
def review(attempt, user, scores: dict, comment):
    """Ручной пересмотр экспертом: финальные баллы 0–4 по каждому критерию, итог считает код."""
    attempt = CaseAttempt.objects.select_for_update().get(pk=attempt.pk)
    if not can_review(attempt, user):
        raise PermissionError("Пересмотр выполняет наставник или руководитель сотрудника.")
    if attempt.status in (Status.IN_DIALOG,):
        raise TrainingError("Диалог ещё не завершён.")
    criteria = attempt.rubric_version.criteria
    final = []
    for c in criteria:
        try:
            value = int(scores.get(c["key"]))
        except (TypeError, ValueError):
            raise TrainingError("Поставьте балл 0–4 по каждому критерию.") from None
        if not 0 <= value <= 4:
            raise TrainingError("Баллы — от 0 до 4.")
        final.append({"key": c["key"], "score": value})
    if not (comment or "").strip():
        raise TrainingError("Добавьте комментарий для сотрудника.")
    attempt.review_scores, attempt.review_percent = final, evaluation.total(final, criteria)
    attempt.review_comment, attempt.reviewer, attempt.reviewed_at = comment[:3000], user, timezone.now()
    attempt.status = Status.REVIEWED
    attempt.save()
    agent.log(attempt.org, "case_reviewed", f"Кейс пересмотрен экспертом: {attempt.review_percent}%", actor=user,
              episode=str(attempt.episode_id))
    if attempt.review_percent >= attempt.rubric_version.pass_percent:
        from apps.learning import gamification

        gamification.award(attempt.episode, f"case:{attempt.scenario.code}", 20,
                           f"Кейс подтверждён экспертом: {attempt.scenario.text()['title']}")
    else:
        _assign_retraining(attempt)
    return attempt


def _assign_retraining(attempt):
    """Повторное обучение: утверждённый необязательный модуль сценария (уровень 2), затем новая попытка."""
    module = attempt.scenario.remedial_module
    if module is None or module.mandatory:
        return None
    from apps.learning import services as learning
    from apps.learning.models import Assignment

    try:
        assignment, created = learning.assign(attempt.episode, module, None, Assignment.Source.REMEDIAL)
    except learning.LearningError:
        return None
    if created:
        agent.log(attempt.org, "case_retraining", f"Назначено повторное обучение после кейса: {module.code}",
                  episode=str(attempt.episode_id))
    return assignment


@transaction.atomic
def appeal(attempt, user, text):
    attempt = CaseAttempt.objects.select_for_update().get(pk=attempt.pk)
    if attempt.user_id != user.pk:
        raise PermissionError("Апелляцию подаёт автор попытки.")
    if attempt.status not in (Status.PRELIMINARY, Status.INSUFFICIENT, Status.REVIEWED):
        raise TrainingError("Апелляция возможна после оценки.")
    if not (text or "").strip():
        raise TrainingError("Опишите, с чем не согласны.")
    attempt.appeal = text[:3000]
    if attempt.status == Status.REVIEWED:
        attempt.status = Status.PRELIMINARY if attempt.total_percent is not None else Status.INSUFFICIENT
    attempt.save(update_fields=["appeal", "status"])
    agent.log(attempt.org, "case_appeal", "Сотрудник оспорил оценку кейса", actor=user, episode=str(attempt.episode_id))
    return attempt


def summary_for(episode, scenario):
    """Первая, лучшая (по итоговой/предварительной оценке) и последняя попытки."""
    attempts = list(CaseAttempt.objects.filter(episode=episode, scenario=scenario).order_by("number"))
    scored = [a for a in attempts if a.final_percent is not None]
    return {"first": attempts[0] if attempts else None, "latest": attempts[-1] if attempts else None,
            "best": max(scored, key=lambda a: a.final_percent) if scored else None, "count": len(attempts)}


@transaction.atomic
def approve_rubric(version, user):
    if version.status != RubricVersion.Status.DRAFT:
        raise TrainingError("Утвердить можно только черновик.")
    RubricVersion.objects.filter(rubric=version.rubric, status=RubricVersion.Status.APPROVED).update(
        status=RubricVersion.Status.SUPERSEDED)
    version.status, version.approved_by, version.approved_at = RubricVersion.Status.APPROVED, user, timezone.now()
    version.save(update_fields=["status", "approved_by", "approved_at"])
    return version
