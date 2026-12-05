"""Демо этапа 09: утверждённые версии анкет, расписание пульса для вышедшего новичка (идемпотентно).

Ответы не создаются: демонстрационные «ответы» исказили бы агрегаты — их даёт пользователь стенда.
"""
from apps.accounts.models import EmploymentEpisode
from apps.agent import clock

from . import services
from .models import Kind


def seed_surveys(org, people):
    services.ensure_versions(org, actor=people["hr"].user)
    opened = 0
    # Только у кого есть учётная запись: демо-история аналитики (без входа) пульс не получает.
    for episode in EmploymentEpisode.objects.filter(org=org, status=EmploymentEpisode.Status.ONBOARDING,
                                                    employee__user__isnull=False):
        services.schedule_for_episode(episode)
        day = episode.adaptation_day(clock.today(org)) or 0
        for pulse_day in services.pulse_days():
            if pulse_day <= day and pulse_day != services.final_day():
                _inv, created = services.open_invitation(episode, Kind.PULSE, pulse_day)
                opened += int(created)
    return opened
