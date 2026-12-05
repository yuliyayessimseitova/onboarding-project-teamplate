"""Анкеты, завершение адаптации и увольнение (SPEC §13; A24–A25).

Правила детерминированные: расписание, окна, статусы, доступ и агрегаты считает код, не ИИ.
Решение об увольнении или завершении принимает уполномоченный человек; система только исполняет
последствия: закрывает вход и сессии, останавливает будущие задания и письма, сохраняет историю.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import secrets

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import EmploymentEpisode, RoleAssignment
from apps.agent import clock
from apps.agent import services as agent
from apps.agent.models import Event, Job, OutboxMessage

from . import content
from .models import Completion, Invitation, Kind, Response, SurveyVersion, Termination

EStatus = EmploymentEpisode.Status
IStatus = Invitation.Status
SPECIAL = ("na", "prefer_not")
TEXT_MAX = 2000
EXIT_MAIL_KIND = "exit_survey"


class SurveyError(ValueError):
    pass


# --- настройки и версии -----------------------------------------------------------------------

def pulse_days() -> list[int]:
    days = set()
    for part in str(settings.SURVEY_PULSE_DAYS).split(","):
        part = part.strip()
        if part.isdigit() and int(part) > 0:
            days.add(int(part))
    return sorted(days) or [3, 7, 14, 30, 60, 90]


def final_day() -> int:
    """Последний день пульса совпадает с итоговой анкетой (одна анкета вместо двух)."""
    return pulse_days()[-1]


def ensure_versions(org, actor=None):
    """Утверждённая версия v1 каждого вида анкеты (идемпотентно, рабочие версии не трогает)."""
    result = {}
    for kind, questions in content.QUESTIONS.items():
        version = SurveyVersion.objects.filter(org=org, kind=kind, status=SurveyVersion.Status.APPROVED).first()
        if version is None:
            version, _new = SurveyVersion.objects.get_or_create(
                org=org, kind=kind, number=1,
                defaults={"status": SurveyVersion.Status.APPROVED, "questions": questions,
                          "translations": {"ru": "approved", "en": "approved", "kk": "draft"},
                          "approved_by": actor, "approved_at": timezone.now()},
            )
        result[kind] = version
    return result


def current_version(org, kind) -> SurveyVersion:
    version = (SurveyVersion.objects.filter(org=org, kind=kind, status=SurveyVersion.Status.APPROVED)
               .order_by("-number").first())
    return version or ensure_versions(org)[kind]


def _at(day: dt.date, hour=9) -> dt.datetime:
    return timezone.make_aware(dt.datetime.combine(day, dt.time(hour)))


def _key(episode, *parts) -> str:
    return ":".join(["survey", str(episode.pk), *[str(p) for p in parts]])


def _case(episode):
    return getattr(episode, "preboarding", None)  # RelatedObjectDoesNotExist — подкласс AttributeError


# --- расписание и приглашения ---------------------------------------------------------------

def schedule_for_episode(episode) -> int:
    """После подтверждённого выхода: пульс в дни 3/7/14/30/60, итоговая — в последний день (90)."""
    if episode.status != EStatus.ONBOARDING or not episode.actual_start_date:
        return 0
    created = 0
    last = final_day()
    for day in pulse_days():
        kind = Kind.FINAL if day == last else Kind.PULSE
        run_at = _at(episode.actual_start_date + dt.timedelta(days=day - 1))
        _job, new = agent.schedule(episode.org, "survey_open", _key(episode, "open", kind, day), run_at,
                                   case=_case(episode),
                                   payload={"episode": str(episode.pk), "kind": kind, "day": day})
        created += int(new)
    return created


def _window(kind) -> int:
    return {Kind.PULSE: settings.SURVEY_PULSE_WINDOW_DAYS, Kind.FINAL: settings.SURVEY_FINAL_WINDOW_DAYS,
            Kind.EXIT: settings.SURVEY_EXIT_TOKEN_DAYS}[kind]


ALLOWED_STATUS = {
    Kind.PULSE: (EStatus.ONBOARDING,),
    Kind.FINAL: (EStatus.ONBOARDING, EStatus.COMPLETED),
    Kind.EXIT: (EStatus.TERMINATED,),
}


@transaction.atomic
def open_invitation(episode, kind, day=0, token_hash=""):
    """Одно приглашение на слот (эпизод, вид, день): повтор не создаёт дубль. Итоговая — всегда день 0."""
    episode = EmploymentEpisode.objects.select_for_update().get(pk=episode.pk)
    if episode.status not in ALLOWED_STATUS[kind]:
        return None, False
    slot = day if kind == Kind.PULSE else 0
    today = clock.today(episode.org)
    invitation, created = Invitation.objects.get_or_create(
        episode=episode, kind=kind, day=slot,
        defaults={"org": episode.org, "version": current_version(episode.org, kind), "available_from": today,
                  "expires_on": today + dt.timedelta(days=_window(kind)), "token_hash": token_hash},
    )
    if not created:
        return invitation, False
    agent.schedule(episode.org, "survey_expire", _key(episode, "expire", invitation.pk),
                   _at(invitation.expires_on + dt.timedelta(days=1), 1), case=_case(episode),
                   payload={"invitation": str(invitation.pk)})
    agent.log(episode.org, "survey_opened", f"Открыта анкета: {invitation.get_kind_display()}"
              + (f", день {slot}" if slot else ""), case=_case(episode), invitation=str(invitation.pk))
    if kind != Kind.EXIT:
        _notify_employee(invitation)
    return invitation, True


def _notify_employee(invitation):
    """Одно уведомление на анкету. Напоминаний нет: отсутствие ответа ≠ недовольство."""
    employee = invitation.episode.employee
    if not employee.work_email:
        return
    url = settings.APP_BASE_URL.rstrip("/") + reverse("surveys:answer", args=[invitation.pk])
    subject = "Короткая анкета об адаптации" if invitation.kind == Kind.PULSE else "Итоговая анкета адаптации"
    body = (f"Здравствуйте, {employee.first_name}!\n\nОтветьте, пожалуйста, на несколько вопросов — это займёт "
            f"пару минут. Любой вопрос можно пропустить.\n{url}\n\nДо {invitation.expires_on:%d.%m.%Y}.\n"
            "Ответы видит только уполномоченный HR; руководитель видит только обобщённые итоги группы.")
    agent.enqueue_mail(invitation.org, "survey_invite", _key(invitation.episode, "mail", invitation.pk),
                       [employee.work_email], subject, body, case=_case(invitation.episode))


def is_open(invitation, today=None) -> bool:
    today = today or clock.today(invitation.org)
    return invitation.status == IStatus.PENDING and invitation.available_from <= today <= invitation.expires_on


# --- ответы ----------------------------------------------------------------------------------

def _get(data, key):
    value = data.get(key)
    if isinstance(value, (list, tuple)):
        value = value[-1] if value else None
    return value


def _getlist(data, key):
    if hasattr(data, "getlist"):
        return data.getlist(key)
    value = data.get(key)
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def clean_answers(version, data) -> dict:
    """Проверка ответов по схеме версии. Пустое = пропуск (None), а не «плохо»."""
    answers = {}
    for q in version.questions:
        key, kind = q["key"], q["type"]
        raw = _get(data, key)
        raw = raw.strip() if isinstance(raw, str) else raw
        if kind == "multi":
            options = {o["key"] for o in q["options"]}
            values = [v for v in _getlist(data, key) if v]
            if any(v not in options for v in values):
                raise SurveyError(_("Недопустимый вариант ответа."))
            answers[key] = sorted(set(values)) or None
            continue
        if raw in (None, ""):
            answers[key] = None
        elif raw in SPECIAL:
            answers[key] = raw
        elif kind == "scale":
            if raw not in {"1", "2", "3", "4", "5"}:
                raise SurveyError(_("Оценка — от 1 до 5."))
            answers[key] = int(raw)
        elif kind == "yesno":
            if raw not in ("yes", "no"):
                raise SurveyError(_("Недопустимый ответ."))
            answers[key] = raw
        elif kind == "single":
            if raw not in {o["key"] for o in q["options"]}:
                raise SurveyError(_("Недопустимый вариант ответа."))
            answers[key] = raw
        elif kind == "text":
            answers[key] = str(raw)[:TEXT_MAX]
        else:
            raise SurveyError(_("Неизвестный тип вопроса."))
    return answers


@transaction.atomic
def submit(invitation, data, language="ru", contact_request=False):
    invitation = Invitation.objects.select_for_update().select_related("version").get(pk=invitation.pk)
    if invitation.status == IStatus.SUBMITTED:
        raise SurveyError(_("Ответ уже отправлен — повторная отправка не принимается."))
    if not is_open(invitation):
        _expire_if_due(invitation)
        raise SurveyError(_("Анкета закрыта."))
    answers = clean_answers(invitation.version, data)
    Response.objects.create(invitation=invitation, answers=answers, language=language[:5],
                            contact_request=bool(contact_request) and invitation.kind != Kind.EXIT)
    invitation.status, invitation.closed_at = IStatus.SUBMITTED, timezone.now()
    invitation.save(update_fields=["status", "closed_at"])
    _close_jobs(invitation)
    # В журнал — только факт, без содержания ответов.
    agent.log(invitation.org, "survey_submitted", f"Получен ответ: {invitation.get_kind_display()}",
              case=_case(invitation.episode), invitation=str(invitation.pk))
    return invitation


@transaction.atomic
def decline(invitation):
    invitation = Invitation.objects.select_for_update().get(pk=invitation.pk)
    if invitation.status != IStatus.PENDING:
        raise SurveyError(_("Анкета уже закрыта."))
    invitation.status, invitation.closed_at = IStatus.DECLINED, timezone.now()
    invitation.save(update_fields=["status", "closed_at"])
    _close_jobs(invitation)
    agent.log(invitation.org, "survey_declined", f"Отказ отвечать: {invitation.get_kind_display()}",
              case=_case(invitation.episode), invitation=str(invitation.pk))
    return invitation


def _close_jobs(invitation):
    Job.objects.filter(org=invitation.org, idempotency_key=_key(invitation.episode, "expire", invitation.pk),
                       status__in=[Event.Status.PENDING, Event.Status.RETRY]).update(
        status=Event.Status.CANCELLED, last_error="Анкета закрыта")


def _expire_if_due(invitation):
    if invitation.status == IStatus.PENDING and clock.today(invitation.org) > invitation.expires_on:
        invitation.status, invitation.closed_at = IStatus.EXPIRED, timezone.now()
        invitation.save(update_fields=["status", "closed_at"])
        return True
    return False


# --- exit-токен ------------------------------------------------------------------------------

def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def by_token(token: str):
    if not token or len(token) > 100:
        return None
    return Invitation.objects.filter(kind=Kind.EXIT, token_hash=hash_token(token)).select_related(
        "version", "episode__employee").first()


def exit_url(token: str) -> str:
    return settings.APP_BASE_URL.rstrip("/") + reverse("surveys:exit", args=[token])


def mask_tokens(text: str) -> str:
    """Скрыть токен в просмотре письма HR (ссылка предназначена только сотруднику)."""
    import re

    return re.sub(r"(/exit/)[A-Za-z0-9_\-]{10,}", r"\1•••", text or "")


# --- остановка активности -------------------------------------------------------------------

def stop_activity(episode, reason, completed=False) -> dict:
    """Остановить будущее: задания, письма, анкеты, задачи, встречи, голос, открытые обращения.

    История (выполненные задачи, ответы, XP, журнал) сохраняется. Повторный вызов ничего не дублирует.
    """
    from apps.assistant.models import HelpRequest
    from apps.mentoring.models import Meeting
    from apps.plans.models import IndividualPlan, PlanTask
    from apps.training.models import VoiceSession

    org, case = episode.org, _case(episode)
    active = [Event.Status.PENDING, Event.Status.RETRY]
    jobs_q = Q(idempotency_key__startswith=_key(episode, ""))
    if case is not None:
        jobs_q |= Q(case=case)
    exit_ids = Invitation.objects.filter(episode=episode, kind=Kind.EXIT).values_list("pk", flat=True)
    jobs = Job.objects.filter(jobs_q, org=org, status__in=active).exclude(
        idempotency_key__in=[_key(episode, "expire", pk) for pk in exit_ids])
    if completed:  # итоговая анкета после завершения ещё нужна — не отменяем её открытие/окно
        jobs = jobs.exclude(type__in=["survey_expire"])
    counts = {"jobs": jobs.update(status=Event.Status.CANCELLED, last_error=reason[:500])}

    pending = [OutboxMessage.State.QUEUED, OutboxMessage.State.HELD, OutboxMessage.State.PREVIEW]
    mail_q = Q(idempotency_key__startswith=_key(episode, ""))
    if case is not None:
        mail_q |= Q(case=case)
    counts["mail"] = (OutboxMessage.objects.filter(mail_q, org=org, state__in=pending)
                      .exclude(kind=EXIT_MAIL_KIND)
                      .update(state=OutboxMessage.State.CANCELLED, status=Event.Status.CANCELLED,
                              last_error=reason[:500]))

    invitations = Invitation.objects.filter(episode=episode, status=IStatus.PENDING).exclude(kind=Kind.EXIT)
    if completed:
        invitations = invitations.exclude(kind=Kind.FINAL)
    counts["surveys"] = invitations.update(status=IStatus.CANCELLED, cancel_reason=reason[:200],
                                           closed_at=timezone.now())

    open_tasks = PlanTask.objects.filter(plan__episode=episode, status__in=[
        PlanTask.Status.PLANNED, PlanTask.Status.IN_PROGRESS, PlanTask.Status.SUBMITTED])
    counts["tasks"] = open_tasks.update(status=PlanTask.Status.CANCELLED, review_comment=reason[:500])
    plan_status = IndividualPlan.Status.COMPLETED if completed else IndividualPlan.Status.CLOSED
    IndividualPlan.objects.filter(episode=episode).exclude(
        status__in=[IndividualPlan.Status.COMPLETED, IndividualPlan.Status.CLOSED, IndividualPlan.Status.REJECTED]
    ).update(status=plan_status)

    now = clock.now(org)
    counts["meetings"] = Meeting.objects.filter(episode=episode, cancelled=False, starts_at__gt=now).update(
        cancelled=True, calendar_note=reason[:300])
    counts["voice"] = VoiceSession.objects.filter(
        episode=episode, status__in=[VoiceSession.Status.CREATED, VoiceSession.Status.ACTIVE]).update(
        status=VoiceSession.Status.ENDED, end_reason=VoiceSession.EndReason.ABANDONED, ended_at=timezone.now(),
        error=reason[:300])
    user = episode.employee.user
    counts["help"] = 0
    if user is not None and not completed:
        counts["help"] = HelpRequest.objects.filter(org=org, author=user, status=HelpRequest.Status.OPEN).update(
            status=HelpRequest.Status.CLOSED, answer=f"Закрыт автоматически: {reason}"[:1000])
    return counts


def deactivate_account(user, org, date) -> int:
    """Закрыть вход: учётная запись неактивна, роли в организации завершены, сессии удалены."""
    if user is None:
        return 0
    user.is_active = False
    user.save(update_fields=["is_active"])
    for ra in RoleAssignment.objects.filter(RoleAssignment.active_q(date), user=user, org=org):
        ra.effective_to = max(date, ra.effective_from)
        ra.save(update_fields=["effective_to", "updated_at"])
    killed = 0
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        if session.get_decoded().get("_auth_user_id") == str(user.pk):
            session.delete()
            killed += 1
    return killed


# --- кадровые события --------------------------------------------------------------------------

def can_terminate(access, episode) -> bool:
    return episode.org_id in access.orgs_with_role(RoleAssignment.Role.HR)


def can_complete(access, episode) -> bool:
    if can_terminate(access, episode):
        return True
    from apps.mentoring.delegation import can_act

    me = access.employee
    is_manager = me is not None and episode.manager_id == me.pk and \
        episode.org_id in access.orgs_with_role(RoleAssignment.Role.MANAGER)
    return is_manager or can_act(access, episode.manager_id, "manager", "plans")


@transaction.atomic
def terminate(episode, actor, date, reason, voluntary, note=""):
    """Подтверждённое HR увольнение в период адаптации. Возвращает (termination, exit_token | None)."""
    episode = EmploymentEpisode.objects.select_for_update().select_related("employee", "org").get(pk=episode.pk)
    if Termination.objects.filter(episode=episode).exists():
        raise SurveyError(_("Увольнение уже оформлено — повтор ничего не меняет."))
    if episode.status != EStatus.ONBOARDING:
        raise SurveyError(_("Оформить уход здесь можно только в период адаптации (до выхода — «отказ от выхода»)."))
    today = clock.today(episode.org)
    if date > today:
        raise SurveyError(_("Дата увольнения не может быть в будущем: фиксируется подтверждённое событие."))
    if episode.actual_start_date and date < episode.actual_start_date:
        raise SurveyError(_("Дата увольнения раньше даты выхода."))
    if reason not in Termination.Reason.values or voluntary not in Termination.Voluntary.values:
        raise SurveyError(_("Укажите официальную причину и характер увольнения."))
    termination = Termination.objects.create(episode=episode, date=date, reason=reason, voluntary=voluntary,
                                             note=note[:300], decided_by=actor)
    episode.status, episode.termination_date, episode.termination_type = EStatus.TERMINATED, date, voluntary
    episode.save(update_fields=["status", "termination_date", "termination_type", "updated_at"])
    reason_text = "Адаптация прекращена: увольнение"
    counts = stop_activity(episode, reason_text)
    counts["sessions"] = deactivate_account(episode.employee.user, episode.org, date)
    token = secrets.token_urlsafe(32)
    invitation, _created = open_invitation(episode, Kind.EXIT, token_hash=hash_token(token))
    _send_exit_link(invitation, token)
    agent.log(episode.org, "employment_ended", f"Увольнение оформлено ({termination.get_reason_display()}): "
              f"вход закрыт, отменено заданий {counts['jobs']}, писем {counts['mail']}, задач {counts['tasks']}",
              case=_case(episode), actor=actor, **{k: v for k, v in counts.items()})
    agent.emit(episode.org, "employment_ended", f"ended:{episode.pk}", case=_case(episode), episode=episode,
               actor=actor, payload={"episode": str(episode.pk), "date": date.isoformat()})
    return termination, token


def _send_exit_link(invitation, token):
    episode = invitation.episode
    case = _case(episode)
    address = (case.personal_email if case is not None else "") or episode.employee.work_email
    if not address:
        return None
    subject = "Анкета при уходе (по желанию)"
    body = (f"Здравствуйте, {episode.employee.first_name}!\n\nЕсли захотите, поделитесь, что можно улучшить в "
            f"адаптации. Анкета добровольная, на любой вопрос можно не отвечать.\n{exit_url(token)}\n\n"
            f"Ссылка одноразовая и действует до {invitation.expires_on:%d.%m.%Y}. Напоминаний не будет.\n"
            "Ответы видит только уполномоченный HR; на официальное оформление они не влияют.")
    message, _created = agent.enqueue_mail(invitation.org, EXIT_MAIL_KIND, _key(episode, "exitmail", invitation.pk),
                                    [address], subject, body, case=case)
    return message


@transaction.atomic
def complete(episode, actor, date, comment=""):
    """Завершение адаптации (в т. ч. раннее) решением руководителя/HR → итоговая анкета, без дублей."""
    episode = EmploymentEpisode.objects.select_for_update().select_related("employee", "org").get(pk=episode.pk)
    if Completion.objects.filter(episode=episode).exists() or episode.status == EStatus.COMPLETED:
        raise SurveyError(_("Адаптация уже завершена."))
    if episode.status != EStatus.ONBOARDING:
        raise SurveyError(_("Завершить можно только идущую адаптацию."))
    if date > clock.today(episode.org) or (episode.actual_start_date and date < episode.actual_start_date):
        raise SurveyError(_("Недопустимая дата завершения."))
    day = (date - episode.actual_start_date).days + 1 if episode.actual_start_date else 0
    completion = Completion.objects.create(episode=episode, date=date, early=day < final_day(),
                                           comment=comment[:500], decided_by=actor)
    episode.status = EStatus.COMPLETED
    episode.save(update_fields=["status", "updated_at"])
    counts = stop_activity(episode, "Адаптация завершена", completed=True)
    open_invitation(episode, Kind.FINAL)
    agent.log(episode.org, "onboarding_completed", f"Адаптация завершена{' досрочно' if completion.early else ''} "
              f"(день {day}): отменено заданий {counts['jobs']}, задач {counts['tasks']}", case=_case(episode),
              actor=actor)
    return completion


# --- агрегаты -------------------------------------------------------------------------------

def aggregate(invitations, kind, min_group=None):
    """Средние и распределения по шкалам; при числе ответов меньше порога — скрыто (malая группа)."""
    min_group = settings.SURVEY_MIN_GROUP if min_group is None else min_group
    responses = list(Response.objects.filter(invitation__in=invitations.filter(kind=kind)).select_related(
        "invitation__version"))
    total = len(responses)
    result = {"responses": total, "suppressed": 0 < total < min_group, "min_group": min_group, "rows": []}
    if result["suppressed"] or not responses:
        return result
    version = responses[-1].invitation.version
    for q in version.questions:
        if q["type"] not in ("scale", "yesno"):
            continue
        values = [r.answers.get(q["key"]) for r in responses]
        numbers = [v for v in values if isinstance(v, int)]
        row = {"key": q["key"], "text": q["text"], "type": q["type"],
               "answered": len(numbers) if q["type"] == "scale" else sum(v in ("yes", "no") for v in values),
               "na": values.count("na"), "prefer_not": values.count("prefer_not"),
               "skipped": sum(v is None for v in values)}
        if q["type"] == "scale":
            row["avg"] = round(sum(numbers) / len(numbers), 1) if numbers else None
            row["dist"] = [numbers.count(i) for i in range(1, 6)]
        else:
            row["yes"], row["no"] = values.count("yes"), values.count("no")
        result["rows"].append(row)
    return result


def exit_summary(org):
    """Для HR: самоотчёт (exit-анкета) и официальная причина — отдельными таблицами, не смешиваются."""
    official = {}
    for t in Termination.objects.filter(episode__org=org):
        official[t.get_reason_display()] = official.get(t.get_reason_display(), 0) + 1
    reported = {}
    for r in Response.objects.filter(invitation__org=org, invitation__kind=Kind.EXIT):
        for key in r.answers.get("reasons") or []:
            reported[key] = reported.get(key, 0) + 1
    labels = {o["key"]: o["text"] for o in content.EXIT_REASONS}
    return {"official": sorted(official.items()),
            "reported": [(labels.get(k, {"ru": k}), n) for k, n in sorted(reported.items(), key=lambda x: -x[1])]}
