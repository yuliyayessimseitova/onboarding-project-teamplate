"""Тексты писем пребординга. Только факты из справочников; ничего не выдумываем.

Письма на языке получателя (новичку — язык случая). Пароли в письмах не передаются никогда.
"""
from __future__ import annotations

from django.utils import timezone, translation
from django.utils.translation import gettext as _

from apps.directory.models import ServiceContact

REQUIRED_LOCATION_FIELDS = ("address", "pass_procedure", "documents_to_bring")


def _dt(value):
    # Однозначный формат для всех языков (локальные форматы kk/en в письмах читаются хуже).
    return timezone.localtime(value).strftime("%d.%m.%Y %H:%M")


def _d(value):
    return value.strftime("%d.%m.%Y")


def hr_addresses(case) -> list[str]:
    emails = []
    creator = getattr(case.created_by, "employee", None) if case.created_by_id else None
    if creator and creator.work_email:
        emails.append(creator.work_email)
    emails += list(ServiceContact.objects.filter(org=case.org, service=ServiceContact.Service.HR, is_active=True)
                   .exclude(email="").values_list("email", flat=True))
    return sorted(set(emails))


def request_recipients(req) -> list[str]:
    emails = []
    if req.service_contact and req.service_contact.email:
        emails.append(req.service_contact.email)
    if req.assignee and req.assignee.work_email:
        emails.append(req.assignee.work_email)
    return emails


def service_request(req):
    case = req.case
    with translation.override("ru"):
        subject = _("Заявка к выходу сотрудника: %(title)s") % {"title": req.title}
        lines = [
            _("Здравствуйте!"), "",
            _("Новый сотрудник: %(name)s, %(job)s.") % {"name": case.employee.full_name, "job": case.job_profile.title},
            _("Выход: %(when)s, %(where)s.") % {"when": _dt(case.start_at), "where": case.location.name},
            "", _("Что нужно: %(title)s.") % {"title": req.title},
        ]
        if req.details:
            lines.append(req.details)
        lines += [
            _("Срок: %(due)s%(urgent)s.") % {"due": _d(req.due_date), "urgent": _(" (срочно)") if req.urgent else ""},
            _("Критичность: %(c)s.") % {"c": _("критично для первого дня") if req.critical else _("обычная")},
            "", _("Пожалуйста, подтвердите выполнение HR. Отметку в системе ставит HR после вашего подтверждения."),
        ]
    return subject, "\n".join(lines)


def missing_location_fields(case) -> list[str]:
    loc = case.location
    missing = [name for name in REQUIRED_LOCATION_FIELDS if not getattr(loc, name)]
    if not (case.greeter or loc.greeter):
        missing.append("greeter")
    if not loc.is_active or loc.owner_id is None or loc.is_expired:
        missing.append("profile_not_verified")
    return missing


def welcome(case):
    """Приветственное письмо T-1 из проверенного профиля локации. Возвращает (subject, body)."""
    loc = case.location
    greeter = case.greeter or loc.greeter
    episode = case.episode
    with translation.override(case.language):
        subject = _("Добро пожаловать в команду! Ваш первый рабочий день — %(when)s") % {"when": _dt(case.start_at)}
        lines = [
            _("Здравствуйте, %(name)s!") % {"name": case.employee.first_name}, "",
            _("Ждём вас %(when)s.") % {"when": _dt(case.start_at)},
            _("Адрес: %(address)s.") % {"address": loc.address},
        ]
        if loc.map_url:
            lines.append(_("Карта: %(url)s") % {"url": loc.map_url})
        lines += [
            _("Вас встретит: %(name)s%(position)s.") % {
                "name": greeter.full_name, "position": f", {greeter.position_title}" if greeter.position_title else ""},
            _("Пропуск: %(text)s") % {"text": loc.pass_procedure},
            _("Документы с собой: %(text)s") % {"text": loc.documents_to_bring},
        ]
        if loc.meals:
            lines.append(_("Питание: %(text)s") % {"text": loc.meals})
        if loc.kitchen is not None or loc.microwave is not None:
            parts = []
            if loc.kitchen is not None:
                parts.append(_("кухня — есть") if loc.kitchen else _("кухни нет"))
            if loc.microwave is not None:
                parts.append(_("микроволновка — есть") if loc.microwave else _("микроволновки нет"))
            lines.append(_("Условия: %(text)s.") % {"text": ", ".join(parts)})
        if loc.parking:
            lines.append(_("Парковка: %(text)s") % {"text": loc.parking})
        contacts = []
        if episode.manager:
            contacts.append(_("руководитель — %(name)s") % {"name": episode.manager.full_name})
        if episode.mentor:
            contacts.append(_("наставник — %(name)s") % {"name": episode.mentor.full_name})
        if contacts:
            lines.append(_("Ваши контакты: %(list)s.") % {"list": "; ".join(contacts)})
        lines += [
            "", _("В первый день: знакомство с компанией и командой, рабочее место и первая посильная задача."),
            _("Пароли и доступы вы получите лично в первый день — мы никогда не присылаем пароли по почте."),
        ]
    return subject, "\n".join(lines)


def date_changed(case, old_start):
    with translation.override(case.language):
        subject = _("Изменилась дата вашего первого рабочего дня")
        body = "\n".join([
            _("Здравствуйте, %(name)s!") % {"name": case.employee.first_name}, "",
            _("Дата выхода изменена: было %(old)s, теперь %(new)s.") % {
                "old": _dt(old_start), "new": _dt(case.start_at)},
            _("Подробности первого дня пришлём накануне."),
        ])
    return subject, body


def services_date_changed(req, old_start):
    with translation.override("ru"):
        subject = _("Перенос выхода сотрудника: %(title)s") % {"title": req.title}
        body = "\n".join([
            _("Дата выхода %(name)s изменена: %(old)s → %(new)s.") % {
                "name": req.case.employee.full_name, "old": _dt(old_start), "new": _dt(req.case.start_at)},
            _("Новый срок по заявке «%(title)s»: %(due)s.") % {"title": req.title, "due": _d(req.due_date)},
        ])
    return subject, body


def cancellation(req):
    with translation.override("ru"):
        subject = _("Отмена выхода сотрудника: %(title)s") % {"title": req.title}
        body = "\n".join([
            _("Выход сотрудника %(name)s отменён.") % {"name": req.case.employee.full_name},
            _("Требуется: %(title)s. Срок: %(due)s.") % {"title": req.title, "due": _d(req.due_date)},
        ])
    return subject, body


def overdue(req):
    with translation.override("ru"):
        subject = _("Просрочена критичная заявка: %(title)s") % {"title": req.title}
        body = "\n".join([
            _("Заявка «%(title)s» для %(name)s не подтверждена в срок (%(due)s).") % {
                "title": req.title, "name": req.case.employee.full_name, "due": _d(req.due_date)},
            _("Выход: %(when)s. Сообщите HR статус или препятствие.") % {"when": _dt(req.case.start_at)},
        ])
    return subject, body


def hr_gate_alert(case, ready, missing_fields=None):
    with translation.override("ru"):
        subject = _("Пребординг %(name)s: не всё готово к выходу") % {"name": case.employee.full_name}
        lines = [
            _("Выход: %(when)s.") % {"when": _dt(case.start_at)},
            _("Готовность: %(p)s%% (%(d)s из %(a)s).") % {"p": ready.percent, "d": ready.done, "a": ready.applicable},
        ]
        if ready.critical_missing:
            lines.append(_("Не готовы критичные пункты: %(list)s.") % {
                "list": "; ".join(r.title for r in ready.critical_missing)})
            lines.append(_("Дату выхода система не переносит — решение за HR. "
                           "Подготовьте безопасный альтернативный план первого дня."))
        if missing_fields:
            lines.append(_("Приветственное письмо НЕ отправлено: в профиле локации не хватает данных (%(list)s). "
                           "Заполните справочник «Локации».") % {"list": ", ".join(missing_fields)})
    return subject, "\n".join(lines)


def hr_start_reminder(case):
    with translation.override("ru"):
        subject = _("Подтвердите фактический выход: %(name)s") % {"name": case.employee.full_name}
        body = _("Плановый выход был %(when)s. Подтвердите в карточке пребординга, вышел ли сотрудник.") % {
            "when": _dt(case.start_at)}
    return subject, body
