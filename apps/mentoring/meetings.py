"""Встречи-знакомства: подбор времени и подтверждение факта (SPEC §8, A21).

Время подбирается детерминированно: рабочие дни, 10:00–17:00, без выходных/праздников, отсутствий
участников и пересечений с их встречами; занятость Google Calendar — только если календарь подключён.
Запись в календаре ≠ проведённая встреча: факт подтверждают участники; расхождение → «уточнить».
"""
from __future__ import annotations

import datetime as dt

from django.db import transaction
from django.utils import timezone

from apps.agent import clock
from apps.agent import services as agent
from apps.directory.workdays import holidays, is_working_day
from apps.integrations import calendar

from .models import Absence, Meeting, MeetingConfirmation, NetworkMap

DURATION_MIN = 15  # настраиваемый пример (10–20 минут по SPEC)
DAY_START, DAY_END = dt.time(10), dt.time(17)
SEARCH_DAYS = 14


class MeetingError(ValueError):
    pass


def absent_on(person, day):
    return Absence.objects.filter(person=person, start_date__lte=day, end_date__gte=day,
                                  returned_at__isnull=True).exists()


def _overlaps(person_ids, start, end):
    qs = Meeting.objects.filter(cancelled=False, starts_at__lt=end, starts_at__gte=start - dt.timedelta(hours=4))
    for m in qs.filter(contact_id__in=person_ids) | qs.filter(episode__employee_id__in=person_ids):
        if m.starts_at < end and m.ends_at > start:
            return True
    return False


def suggest_slot(episode, contact, duration=DURATION_MIN):
    """(start, busy_checked) или MeetingError."""
    org = episode.org
    first = max(clock.today(org) + dt.timedelta(days=1), episode.actual_start_date or episode.planned_start_date
                or clock.today(org))
    cache = holidays(org, first, first + dt.timedelta(days=SEARCH_DAYS))
    tz = timezone.get_current_timezone()
    people = [episode.employee, contact]
    emails = [p.work_email for p in people if p.work_email]
    window_end = timezone.make_aware(dt.datetime.combine(first + dt.timedelta(days=SEARCH_DAYS), DAY_END), tz)
    busy = calendar.busy(org, emails, timezone.make_aware(dt.datetime.combine(first, DAY_START), tz), window_end)
    for offset in range(SEARCH_DAYS):
        day = first + dt.timedelta(days=offset)
        if not is_working_day(org, day, cache) or any(absent_on(p, day) for p in people):
            continue
        slot = timezone.make_aware(dt.datetime.combine(day, DAY_START), tz)
        last = timezone.make_aware(dt.datetime.combine(day, DAY_END), tz)
        while slot + dt.timedelta(minutes=duration) <= last:
            end = slot + dt.timedelta(minutes=duration)
            taken = _overlaps([p.pk for p in people], slot, end)
            if busy:
                taken = taken or any(s < end and e > slot for blocks in busy.values() for s, e in blocks)
            if not taken:
                return slot, busy is not None
            slot += dt.timedelta(minutes=30)
    raise MeetingError("Свободного времени в ближайшие две недели не найдено — согласуйте вручную.")


@transaction.atomic
def schedule(nc, actor):
    nmap = nc.map
    if nmap.status != NetworkMap.Status.APPROVED:
        raise MeetingError("Сначала руководитель утверждает карту знакомств.")
    if nc.kind != nc.Kind.MEETING or nc.contact is None:
        raise MeetingError("Для этой темы встреча не нужна — достаточно карточки.")
    episode = nmap.episode
    if nc.meetings.filter(cancelled=False).exists():
        raise MeetingError("Встреча уже запланирована.")
    start, checked = suggest_slot(episode, nc.contact)
    meeting = Meeting.objects.create(org=episode.org, episode=episode, contact=nc.contact, network_contact=nc,
                                     topic=nc.topic, starts_at=start, duration_min=DURATION_MIN, busy_checked=checked,
                                     created_by=actor)
    logical = [p.work_email for p in (episode.employee, nc.contact) if p.work_email]
    result = calendar.create_test_event(
        episode.org, summary=f"Знакомство: {nc.topic}", description="Короткая встреча-знакомство (AI Onboarding).",
        start=start, end=meeting.ends_at, logical_attendees=logical)
    meeting.calendar_state = {"ok": Meeting.Calendar.SENT, "skipped": Meeting.Calendar.NONE}.get(
        result.category, Meeting.Calendar.FAILED)
    meeting.calendar_event_id, meeting.calendar_note = result.event_id, result.note[:300]
    meeting.save(update_fields=["calendar_state", "calendar_event_id", "calendar_note"])
    agent.log(episode.org, "meeting_planned", f"Встреча «{nc.topic}» с {nc.contact.full_name}: "
              f"{timezone.localtime(start):%d.%m.%Y %H:%M}", actor=actor, episode=str(episode.pk))
    return meeting


def status(meeting) -> str:
    if meeting.cancelled:
        return Meeting.Status.CANCELLED
    confs = {c.side: c.held for c in meeting.confirmations.all()}
    if len(set(confs.values())) > 1:
        return Meeting.Status.DISPUTED
    if confs and all(confs.values()) and len(confs) == 2:
        return Meeting.Status.HELD
    if confs and not any(confs.values()):
        return Meeting.Status.NOT_HELD
    if meeting.ends_at <= clock.now(meeting.org) or confs:
        return Meeting.Status.AWAITING
    return Meeting.Status.PLANNED


def side_for(meeting, user):
    """Какую сторону подтверждает пользователь: сотрудник; коллега или руководитель (за коллегу без учётки)."""
    from apps.accounts.policies import get_access
    from .delegation import can_act

    episode = meeting.episode
    if episode.employee.user_id == user.pk:
        return MeetingConfirmation.Side.EMPLOYEE
    if meeting.contact.user_id == user.pk:
        return MeetingConfirmation.Side.CONTACT
    manager = episode.manager
    if manager and (manager.user_id == user.pk or can_act(get_access(user), manager.pk, "manager", "meetings")):
        return MeetingConfirmation.Side.CONTACT if not meeting.contact.user_id else None
    return None


@transaction.atomic
def confirm(meeting, user, held: bool, agreements=""):
    side = side_for(meeting, user)
    if side is None:
        raise PermissionError("Подтверждают участники встречи.")
    if meeting.cancelled:
        raise MeetingError("Встреча отменена.")
    if meeting.starts_at > clock.now(meeting.org):
        raise MeetingError("Встреча ещё не началась — подтвердить факт нельзя.")
    if held and not (agreements or "").strip() and side == MeetingConfirmation.Side.EMPLOYEE:
        raise MeetingError("Кратко запишите договорённости.")
    conf, created = MeetingConfirmation.objects.get_or_create(
        meeting=meeting, side=side, defaults={"held": held, "agreements": (agreements or "")[:2000], "actor": user})
    if not created:
        raise MeetingError("Вы уже подтвердили эту встречу.")
    new_status = status(meeting)
    agent.log(meeting.org, "meeting_confirmed", f"Встреча «{meeting.topic}»: {conf.get_side_display()} — "
              f"{'состоялась' if held else 'не состоялась'}; статус: {Meeting.Status(new_status).label}", actor=user,
              episode=str(meeting.episode_id))
    if new_status == Meeting.Status.HELD:
        from apps.learning import gamification

        gamification.award(meeting.episode, f"meeting:{meeting.pk}", 5, f"Знакомство состоялось: {meeting.topic}")
    return conf


@transaction.atomic
def cancel(meeting, user):
    if side_for(meeting, user) is None:
        raise PermissionError("Отменить может участник встречи.")
    meeting.cancelled = True
    meeting.save(update_fields=["cancelled"])
    return meeting
