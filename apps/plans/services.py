"""Сервисы планов адаптации (SPEC §8). Один слой для интерфейса и будущего агента (этап 11).

Правила: версия неизменяема; каждое редактирование — новая версия с автором и датой. Изменение
со старой вкладки (устаревший lock_version) отклоняется (optimistic concurrency). Утверждает только
руководитель сотрудника, явно и конкретную версию; автоутверждения нет. Активация — только
утверждённая версия и подтверждённый фактический выход; baseline после активации не меняется.
"""
from __future__ import annotations

import datetime as dt

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import EmploymentEpisode
from apps.agent import clock
from apps.agent import services as agent
from apps.directory.models import EmployeeAssignment
from apps.directory.workdays import holidays, shift_working_days

from . import schema
from .models import (IndividualPlan, PlanComment, PlanDecision, PlanTask, PlanTaskChange, PlanTemplate,
                     PlanVersion, RoleSuccessProfile, VersionStatus)

PStatus = IndividualPlan.Status
APPROVAL_WORKING_DAYS = 3  # срок согласования — настраиваемый пример, не норматив


class PlanError(ValueError):
    pass


class StaleEdit(PlanError):
    """План изменён в другой вкладке/другим пользователем после открытия формы."""


# --- справочные выборки ---------------------------------------------------------------------

def job_for_episode(episode):
    case = getattr(episode, "preboarding", None)
    if case is not None and case.job_profile_id:
        return case.job_profile
    assignment = EmployeeAssignment.objects.filter(employee=episode.employee).select_related("job_profile").first()
    return assignment.job_profile if assignment else None


def approved_profile(job):
    return RoleSuccessProfile.objects.filter(job_profile=job, status=VersionStatus.APPROVED).order_by("-number").first()


def approved_templates(org, job=None):
    qs = PlanTemplate.objects.filter(org=org, versions__status=VersionStatus.APPROVED).distinct()
    return qs.filter(job_profile=job) if job else qs


def duration_for(job):
    profile = approved_profile(job) if job else None
    return profile.adaptation_days if profile else 90


def safety_required(plan_or_job):
    job = getattr(plan_or_job, "job_profile", plan_or_job)
    return bool(job and job.safety_clearance_required)


def reference_tasks(plan):
    """Эталон обязательных мероприятий: шаблон версии, иначе последняя утверждённая, иначе первая версия."""
    current = plan.current_version
    if current and current.template_version_id:
        return current.template_version.tasks
    if plan.approved_version_id:
        return plan.approved_version.tasks
    first = plan.versions.order_by("number").first()
    return first.tasks if first else []


def check(plan, tasks=None, duration=None):
    """Проверка правилами («агент принимает diff»): задачи → (нормализованные, issues)."""
    version = plan.current_version
    tasks = version.tasks if tasks is None else tasks
    duration = (version.duration_days if version else duration_for(plan.job_profile)) if duration is None else duration
    allowed = None
    if version and version.origin == PlanVersion.Origin.AI:
        allowed = [s["id"] for s in version.sources]
    return schema.validate(tasks, duration, safety_required=safety_required(plan), reference=reference_tasks(plan),
                           allowed_sources=allowed)


# --- создание -------------------------------------------------------------------------------

@transaction.atomic
def get_or_create_plan(episode, actor):
    plan = IndividualPlan.objects.filter(episode=episode).first()
    if plan:
        return plan, False
    if episode.status in (EmploymentEpisode.Status.WITHDRAWN, EmploymentEpisode.Status.TERMINATED,
                          EmploymentEpisode.Status.COMPLETED):
        raise PlanError("Для этого эпизода план не создаётся: адаптация прекращена или завершена.")
    job = job_for_episode(episode)
    if job is None:
        raise PlanError("У сотрудника не указана должность — план не из чего строить.")
    plan = IndividualPlan.objects.create(org=episode.org, episode=episode, job_profile=job, created_by=actor)
    agent.log(episode.org, "plan_created", f"Создан план адаптации: {episode.employee.full_name}", actor=actor,
              plan=str(plan.pk))
    return plan, True


def _lock(plan, expected_lock):
    locked = IndividualPlan.objects.select_for_update().get(pk=plan.pk)
    if expected_lock is not None and int(expected_lock) != locked.lock_version:
        raise StaleEdit("План уже изменён (возможно, в другой вкладке или другим пользователем). Обновите страницу: "
                        "ваши изменения не сохранены, чтобы не перезаписать более новую версию.")
    return locked


def _new_version(plan, *, origin, tasks, duration, actor, note="", **extra):
    number = (plan.versions.order_by("-number").values_list("number", flat=True).first() or 0) + 1
    version = PlanVersion.objects.create(plan=plan, number=number, origin=origin, tasks=tasks, duration_days=duration,
                                         author=actor, note=note[:500], based_on=plan.current_version, **extra)
    plan.current_version = version
    plan.lock_version += 1
    return version


@transaction.atomic
def create_from_template(plan, template, actor, expected_lock=None):
    plan = _lock(plan, expected_lock)
    if not plan.editable:
        raise PlanError("План уже утверждён или активен — шаблон применить нельзя.")
    tv = template.approved_version
    if tv is None:
        raise PlanError("У шаблона нет утверждённой версии.")
    if template.job_profile_id != plan.job_profile_id:
        raise PlanError("Шаблон относится к другой должности.")
    tasks, _issues = schema.validate(tv.tasks, tv.duration_days, safety_required=safety_required(plan))
    version = _new_version(plan, origin=PlanVersion.Origin.TEMPLATE, tasks=tasks, duration=tv.duration_days,
                           actor=actor, template_version=tv,
                           note=f"Из утверждённого шаблона «{template.title}», версия {tv.number}")
    plan.status = PStatus.DRAFT
    plan.save()
    agent.log(plan.org, "plan_version", f"План: версия {version.number} из шаблона «{template.title}»", actor=actor,
              plan=str(plan.pk))
    return version


@transaction.atomic
def request_generation(plan, document, actor):
    """Поставить генерацию проекта ИИ в очередь worker'а. Вызов модели — только в worker'е."""
    plan = IndividualPlan.objects.select_for_update().get(pk=plan.pk)
    if not plan.editable:
        raise PlanError("План уже утверждён или активен.")
    if plan.generation in (IndividualPlan.Generation.QUEUED, IndividualPlan.Generation.RUNNING):
        raise PlanError("Генерация уже в очереди.")
    version = document.latest_version
    if version is None or version.extraction_status != "ok":
        raise PlanError("Текст должностной инструкции не извлечён — ИИ нечего читать. Загрузите DOCX/PDF с текстом.")
    plan.generation, plan.generation_error, plan.generation_document = IndividualPlan.Generation.QUEUED, "", document
    plan.generation_attempt += 1
    plan.save()
    agent.emit(plan.org, "plan_generation_requested", f"plangen:{plan.pk}:{plan.generation_attempt}",
               episode=plan.episode, actor=actor, payload={"plan": str(plan.pk), "document": str(document.pk)})
    agent.log(plan.org, "plan_generation_requested", "Запрошен проект плана ИИ по должностной инструкции",
              actor=actor, plan=str(plan.pk))
    return plan


# --- редактирование, комментарии ------------------------------------------------------------

@transaction.atomic
def save_edit(plan, tasks, duration, actor, expected_lock, note="", origin=PlanVersion.Origin.EDIT):
    plan = _lock(plan, expected_lock)
    if not plan.editable:
        raise PlanError("План активен или закрыт: структуру меняет только новое согласование (этап 06).")
    normalized, issues = check(plan, tasks, duration)
    if any(i.code in ("bad_id", "dup_id", "bad_enum", "bad_day", "no_tasks", "bad_plan_duration", "too_many")
           for i in issues):
        raise PlanError("Изменения не сохранены: " + "; ".join(i.message for i in issues if i.level == "error")[:900])
    old = plan.current_version
    d = schema.diff(old.tasks if old else [], normalized, old.duration_days if old else None, duration)
    if old and d["empty"]:
        raise PlanError("Изменений нет.")
    version = _new_version(plan, origin=origin, tasks=normalized, duration=duration, actor=actor, note=note,
                           sources=old.sources if old else [], gaps=old.gaps if old else [],
                           questions=old.questions if old else [],
                           template_version=old.template_version if old else None)
    if plan.status == PStatus.APPROVED:
        # Утверждённый, но ещё не активный план изменён — нужно новое утверждение.
        plan.approved_version = None
        plan.status = PStatus.REVIEW
    plan.save()
    agent.log(plan.org, "plan_version", f"План: новая версия {version.number} ({version.get_origin_display()}); "
              f"+{len(d['added'])} −{len(d['removed'])} ~{len(d['changed'])}", actor=actor, plan=str(plan.pk))
    return version, issues


@transaction.atomic
def add_comment(plan, actor, text, task_id=""):
    text = (text or "").strip()
    if not text:
        raise PlanError("Пустой комментарий.")
    return PlanComment.objects.create(plan=plan, version=plan.current_version, author=actor, text=text[:4000],
                                      task_id=task_id[:40])


# --- согласование ---------------------------------------------------------------------------

def manager_user(plan):
    manager = plan.episode.manager
    return manager.user if manager and manager.user_id else None


@transaction.atomic
def submit(plan, actor, expected_lock):
    """HR (или руководитель после правок) отправляет текущую версию на согласование руководителю."""
    from . import emails

    plan = _lock(plan, expected_lock)
    version = plan.current_version
    if version is None:
        raise PlanError("Нет версии для согласования.")
    if plan.status not in (PStatus.DRAFT, PStatus.REVISION, PStatus.REVIEW):
        raise PlanError("План нельзя отправить на согласование в текущем статусе.")
    _tasks, issues = check(plan)
    if schema.has_errors(issues):
        raise PlanError("Сначала исправьте ошибки проверки — план с ошибками не отправляется на согласование.")
    if plan.episode.manager is None:
        raise PlanError("У сотрудника не назначен руководитель — согласовать некому.")
    already = plan.status == PStatus.REVIEW and version.status == VersionStatus.REVIEW
    PlanVersion.objects.filter(plan=plan, status=VersionStatus.REVIEW).exclude(pk=version.pk).update(
        status=VersionStatus.SUPERSEDED)
    version.status = VersionStatus.REVIEW
    version.save(update_fields=["status"])
    plan.status = PStatus.REVIEW
    today = clock.today(plan.org)
    plan.approval_due = shift_working_days(plan.org, today, APPROVAL_WORKING_DAYS)
    plan.reminders_sent = 0
    plan.lock_version += 1
    plan.save()
    PlanDecision.objects.create(plan=plan, version=version, kind=PlanDecision.Kind.SUBMITTED, actor=actor,
                                details={"approval_due": plan.approval_due.isoformat(),
                                         "warnings": [i.message for i in issues if i.level == "warning"][:20]})
    approver = manager_user(plan)
    if not already:
        if approver is None or approver.pk != actor.pk:  # руководителю, правившему план, письмо себе не нужно
            emails.send_approval_request(plan, version)
        run_at = timezone.make_aware(dt.datetime.combine(plan.approval_due + dt.timedelta(days=1), dt.time(10)))
        agent.schedule(plan.org, "plan_approval_reminder", f"plan-remind:{plan.pk}:v{version.number}", run_at,
                       payload={"plan": str(plan.pk), "version": version.number})
    agent.log(plan.org, "plan_submitted", f"План отправлен на согласование: версия {version.number}, срок "
              f"{plan.approval_due:%d.%m.%Y}", actor=actor, plan=str(plan.pk))
    return plan


def _require_manager(plan, actor):
    from apps.mentoring.delegation import acts_for

    if manager_user(plan) is not None and manager_user(plan).pk == actor.pk:
        return
    if acts_for(actor, plan.episode.manager, "manager", "plans"):
        return  # заместитель по утверждённой матрице, в пределах scope «согласование планов»
    raise PermissionError("Решение по плану принимает только руководитель сотрудника.")


@transaction.atomic
def approve(plan, actor, version_number, expected_lock, comment=""):
    plan = _lock(plan, expected_lock)
    _require_manager(plan, actor)
    version = plan.current_version
    if plan.status != PStatus.REVIEW or version is None or version.status != VersionStatus.REVIEW:
        raise PlanError("Утвердить можно только версию, отправленную на согласование.")
    if int(version_number) != version.number:
        raise StaleEdit(f"Вы утверждаете версию {version_number}, а актуальна версия {version.number}. Откройте план "
                        "заново и проверьте изменения.")
    _tasks, issues = check(plan)
    if schema.has_errors(issues):
        raise PlanError("Версия не проходит проверку правилами — утвердить нельзя.")
    PlanVersion.objects.filter(plan=plan, status=VersionStatus.APPROVED).update(status=VersionStatus.SUPERSEDED)
    version.status = VersionStatus.APPROVED
    version.save(update_fields=["status"])
    plan.approved_version, plan.status = version, PStatus.APPROVED
    plan.lock_version += 1
    plan.save()
    PlanDecision.objects.create(plan=plan, version=version, kind=PlanDecision.Kind.APPROVED, actor=actor,
                                comment=comment[:2000])
    agent.log(plan.org, "plan_approved", f"План утверждён руководителем: версия {version.number}", actor=actor,
              plan=str(plan.pk))
    from . import emails

    emails.send_decision(plan, version, "approved", comment)
    if plan.episode.status == EmploymentEpisode.Status.ONBOARDING and plan.episode.actual_start_date:
        activate(plan, actor)
    return plan


@transaction.atomic
def request_revision(plan, actor, expected_lock, comment):
    plan = _lock(plan, expected_lock)
    _require_manager(plan, actor)
    if plan.status != PStatus.REVIEW:
        raise PlanError("Доработку можно запросить только для плана на согласовании.")
    if not (comment or "").strip():
        raise PlanError("Опишите, что доработать.")
    version = plan.current_version
    version.status = VersionStatus.DRAFT
    version.save(update_fields=["status"])
    plan.status = PStatus.REVISION
    plan.lock_version += 1
    plan.save()
    PlanDecision.objects.create(plan=plan, version=version, kind=PlanDecision.Kind.REVISION, actor=actor,
                                comment=comment[:2000])
    PlanComment.objects.create(plan=plan, version=version, author=actor, text=comment[:4000])
    from . import emails

    emails.send_decision(plan, version, "revision", comment)
    agent.log(plan.org, "plan_revision", f"Руководитель вернул план на доработку (версия {version.number})",
              actor=actor, plan=str(plan.pk))
    return plan


@transaction.atomic
def reject(plan, actor, expected_lock, comment):
    plan = _lock(plan, expected_lock)
    _require_manager(plan, actor)
    if plan.status not in (PStatus.REVIEW, PStatus.REVISION, PStatus.DRAFT):
        raise PlanError("Отклонить можно только неутверждённый план.")
    if not (comment or "").strip():
        raise PlanError("Укажите причину.")
    version = plan.current_version
    if version:
        version.status = VersionStatus.REJECTED
        version.save(update_fields=["status"])
    plan.status = PStatus.REJECTED
    plan.lock_version += 1
    plan.save()
    PlanDecision.objects.create(plan=plan, version=version, kind=PlanDecision.Kind.REJECTED, actor=actor,
                                comment=comment[:2000])
    agent.log(plan.org, "plan_rejected", "Руководитель отклонил проект плана", actor=actor, plan=str(plan.pk))
    return plan


@transaction.atomic
def restart(plan, actor, expected_lock):
    """HR начинает работу над отклонённым планом заново (история сохраняется)."""
    plan = _lock(plan, expected_lock)
    if plan.status != PStatus.REJECTED:
        raise PlanError("Начать заново можно только отклонённый план.")
    plan.status = PStatus.DRAFT
    plan.lock_version += 1
    plan.save()
    return plan


# --- активация и задачи ---------------------------------------------------------------------

@transaction.atomic
def activate(plan, actor=None):
    plan = IndividualPlan.objects.select_for_update().get(pk=plan.pk)
    if plan.status == PStatus.ACTIVE:
        return plan
    episode = plan.episode
    if plan.status != PStatus.APPROVED or plan.approved_version is None:
        raise PlanError("Активировать можно только утверждённый руководителем план.")
    if episode.status != EmploymentEpisode.Status.ONBOARDING or not episode.actual_start_date:
        raise PlanError("План активируется только после подтверждённого фактического выхода.")
    version = plan.approved_version
    start = episode.actual_start_date
    cache = holidays(plan.org, start, start + dt.timedelta(days=version.duration_days + 30))
    for t in version.tasks:
        due = schema.due_date(plan.org, start, t["due_day"], cache)
        PlanTask.objects.create(plan=plan, task_id=t["task_id"], data=t, title=t["title"], task_type=t["task_type"],
                                stage=t["stage"], mandatory=t["mandatory"], baseline_due_date=due, due_date=due)
    plan.baseline_version = version
    plan.status, plan.activated_at = PStatus.ACTIVE, timezone.now()
    plan.lock_version += 1
    plan.save()
    PlanDecision.objects.create(plan=plan, version=version, kind=PlanDecision.Kind.ACTIVATED, actor=actor,
                                details={"start": start.isoformat(), "tasks": len(version.tasks)})
    agent.log(plan.org, "plan_activated", f"План активирован: версия {version.number}, задач {len(version.tasks)}, "
              f"старт {start:%d.%m.%Y}", actor=actor, plan=str(plan.pk))
    from apps.learning import services as learning

    learning.assign_for_role(episode, actor)  # обучение по должности назначается вместе с запуском плана
    return plan


def on_actual_start(episode, correlation_id=None):
    """Выход подтверждён: активируем только утверждённый план; иначе — только welcome (A15)."""
    plan = IndividualPlan.objects.filter(episode=episode).first()
    if plan and plan.status == PStatus.APPROVED:
        activate(plan)
        return "activated"
    state = plan.get_status_display() if plan else "нет плана"
    agent.log(episode.org, "plan_not_activated", f"Сотрудник вышел, но утверждённого плана нет ({state}): "
              "работает только утверждённая памятка первого дня, черновик не активируется.",
              correlation_id=correlation_id)
    return "not_approved"


def _can_move(plan, actor, task):
    from apps.accounts.policies import get_access
    from apps.accounts.models import RoleAssignment

    access = get_access(actor)
    is_hr = plan.org_id in access.orgs_with_role(RoleAssignment.Role.HR)
    from apps.mentoring.delegation import can_act

    is_manager = (manager_user(plan) is not None and manager_user(plan).pk == actor.pk) or \
        can_act(access, plan.episode.manager_id, "manager", "tasks")
    if task.mandatory:
        return is_manager  # обязательные мероприятия переносит только руководитель
    return is_manager or is_hr


@transaction.atomic
def move_task(task, new_due, actor, reason):
    task = PlanTask.objects.select_for_update().select_related("plan").get(pk=task.pk)
    plan = task.plan
    if plan.status != PStatus.ACTIVE:
        raise PlanError("Сроки переносятся только в активном плане.")
    if task.status in (PlanTask.Status.DONE, PlanTask.Status.CANCELLED):
        raise PlanError("Задача уже закрыта.")
    if not (reason or "").strip():
        raise PlanError("Укажите причину переноса.")
    if not _can_move(plan, actor, task):
        raise PermissionError("Перенос этой задачи вам недоступен.")
    if new_due == task.due_date:
        raise PlanError("Срок не изменился.")
    from apps.directory.workdays import is_working_day

    if not is_working_day(plan.org, new_due):
        raise PlanError("Новый срок приходится на выходной или праздничный день.")
    PlanTaskChange.objects.create(task=task, old_due=task.due_date, new_due=new_due, reason=reason[:300], actor=actor)
    old = task.due_date
    task.due_date = new_due  # baseline_due_date не трогаем: факт просрочки относительно baseline сохраняется
    task.save(update_fields=["due_date"])
    agent.log(plan.org, "plan_task_moved", f"Перенос срока «{task.title[:80]}»: {old:%d.%m.%Y} → {new_due:%d.%m.%Y}",
              actor=actor, plan=str(plan.pk), reason=reason[:300])
    return task


@transaction.atomic
def set_task_status(task, status, actor):
    if status not in PlanTask.Status.values:
        raise PlanError("Неизвестный статус.")
    task = PlanTask.objects.select_for_update().get(pk=task.pk)
    if task.plan.status != PStatus.ACTIVE:
        raise PlanError("План не активен.")
    task.status = status
    task.completed_at = clock.today(task.plan.org) if status == PlanTask.Status.DONE else None
    task.save(update_fields=["status", "completed_at"])
    if status == PlanTask.Status.DONE:
        from apps.learning import gamification

        gamification.on_plan_task_done(task)
    return task


def task_timing(task, today):
    """Детерминированно: просрочка относительно baseline и относительно текущего срока (A28)."""
    end = task.completed_at or today
    done = task.status == PlanTask.Status.DONE
    return {
        "baseline_overdue_days": max(0, (end - task.baseline_due_date).days) if (done or today > task.baseline_due_date)
        else 0,
        "current_overdue": (not done and task.status != PlanTask.Status.CANCELLED and today > task.due_date),
        "moved": task.due_date != task.baseline_due_date,
    }


def prepare_for_case(case):
    """Запуск пребординга → проект плана: из утверждённого шаблона или запрос генерации ИИ по ДИ.

    Если ни шаблона, ни читаемой ДИ нет — план создаётся пустым со статусом «нужна информация».
    """
    try:
        plan, _created = get_or_create_plan(case.episode, case.created_by)
    except PlanError as exc:
        agent.log(case.org, "plan_not_created", f"План не создан: {exc}", case=case)
        return None
    if plan.current_version_id or plan.generation != IndividualPlan.Generation.NONE:
        return plan
    template = case.plan_template
    if template is not None and template.approved_version is not None and \
            template.job_profile_id == plan.job_profile_id:
        create_from_template(plan, template, case.created_by)
    elif case.plan_document is not None and case.plan_status == "source_ready":
        try:
            request_generation(plan, case.plan_document, case.created_by)
        except PlanError as exc:
            agent.log(case.org, "plan_generation_skipped", f"Проект ИИ не запрошен: {exc}", case=case)
    else:
        agent.log(case.org, "plan_needs_info", "План адаптации: нет утверждённого шаблона и должностной инструкции — "
                  "нужна информация от HR/руководителя", case=case)
    return plan


# --- подтверждение задач и блокеры (этап 06) ------------------------------------------------

def task_reviewer_ok(task, user) -> bool:
    """Проверяющий задачи по роли из плана, его заместитель (scope «задачи») или HR (для reviewer=hr)."""
    from apps.accounts.models import RoleAssignment
    from apps.accounts.policies import get_access
    from apps.mentoring.delegation import can_act

    access = get_access(user)
    episode = task.plan.episode
    reviewer = task.data.get("reviewer", "manager")
    if reviewer == "hr":
        return task.plan.org_id in access.orgs_with_role(RoleAssignment.Role.HR)
    role = "mentor" if reviewer == "mentor" and episode.mentor_id else "manager"
    person = episode.mentor if role == "mentor" else episode.manager
    if person is not None and person.user_id == user.pk:
        return True
    return person is not None and can_act(access, person.pk, role, "tasks")


def team_member_ok(task, user) -> bool:
    """Руководитель/наставник сотрудника или их заместитель — для блокеров."""
    from apps.accounts.policies import get_access
    from apps.mentoring.delegation import can_act

    episode = task.plan.episode
    if any(p is not None and p.user_id == user.pk for p in (episode.manager, episode.mentor)):
        return True
    access = get_access(user)
    return can_act(access, episode.manager_id, "manager", "tasks") or \
        can_act(access, episode.mentor_id, "mentor", "tasks")


def _active_task(task):
    task = PlanTask.objects.select_for_update().select_related("plan__episode").get(pk=task.pk)
    if task.plan.status != PStatus.ACTIVE:
        raise PlanError("План не активен.")
    return task


@transaction.atomic
def submit_task(task, user, text):
    task = _active_task(task)
    if task.plan.episode.employee.user_id != user.pk:
        raise PermissionError("Результат отправляет сам сотрудник.")
    if task.status not in (PlanTask.Status.PLANNED, PlanTask.Status.IN_PROGRESS):
        raise PlanError("Задача уже отправлена или закрыта.")
    if task.data.get("evidence", "none") == "none":
        raise PlanError("Эта задача не требует подтверждения — отметьте её выполненной.")
    text = (text or "").strip()
    if len(text) < 10:
        raise PlanError("Опишите результат (не меньше 10 символов).")
    task.status, task.evidence_text, task.submitted_at = PlanTask.Status.SUBMITTED, text[:4000], timezone.now()
    task.save(update_fields=["status", "evidence_text", "submitted_at"])
    agent.log(task.plan.org, "task_submitted", f"Результат задачи «{task.title[:80]}» отправлен на подтверждение",
              actor=user, plan=str(task.plan_id))
    return task


@transaction.atomic
def confirm_task(task, actor, approve: bool, comment=""):
    task = _active_task(task)
    if not task_reviewer_ok(task, actor):
        raise PermissionError("Подтверждает назначенный проверяющий.")
    if task.status != PlanTask.Status.SUBMITTED:
        raise PlanError("Задача не ждёт подтверждения.")
    if not approve and not (comment or "").strip():
        raise PlanError("Напишите, что доработать.")
    task.review_comment = (comment or "")[:2000]
    if approve:
        task.status, task.completed_at = PlanTask.Status.DONE, clock.today(task.plan.org)
        task.confirmed_by, task.confirmed_at = actor, timezone.now()
    else:
        task.status = PlanTask.Status.IN_PROGRESS
    task.save()
    agent.log(task.plan.org, "task_confirmed" if approve else "task_returned",
              f"Задача «{task.title[:80]}»: {'подтверждена' if approve else 'возвращена на доработку'}", actor=actor,
              plan=str(task.plan_id))
    if approve:
        from apps.learning import gamification

        gamification.on_plan_task_done(task)
    return task


@transaction.atomic
def flag_blocker(task, user, text):
    task = _active_task(task)
    if task.plan.episode.employee.user_id != user.pk and not team_member_ok(task, user):
        raise PermissionError("Блокер может отметить сотрудник, его руководитель или наставник.")
    text = (text or "").strip()
    if not text:
        raise PlanError("Опишите, что мешает.")
    task.blocker_text, task.blocker_at, task.blocker_by, task.blocker_resolution = text[:500], timezone.now(), \
        user, ""
    task.save(update_fields=["blocker_text", "blocker_at", "blocker_by", "blocker_resolution"])
    agent.log(task.plan.org, "task_blocked", f"Блокер по задаче «{task.title[:80]}»: {text[:200]}", actor=user,
              plan=str(task.plan_id))
    return task


@transaction.atomic
def resolve_blocker(task, actor, comment):
    task = _active_task(task)
    if not team_member_ok(task, actor):
        raise PermissionError("Блокер снимает руководитель, наставник или их заместитель.")
    if not task.blocker_text:
        raise PlanError("Блокера нет.")
    if not (comment or "").strip():
        raise PlanError("Напишите, как решено.")
    agent.log(task.plan.org, "task_unblocked", f"Блокер снят «{task.title[:80]}»: {comment[:200]}", actor=actor,
              plan=str(task.plan_id))
    task.blocker_resolution, task.blocker_text, task.blocker_at = comment[:500], "", None
    task.save(update_fields=["blocker_resolution", "blocker_text", "blocker_at"])
    return task
