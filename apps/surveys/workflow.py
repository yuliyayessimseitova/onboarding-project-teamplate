"""Обработчики анкет и кадровых событий (регистрируются в apps.agent.handlers)."""
from django.db import transaction

from apps.accounts.models import EmploymentEpisode
from apps.agent.handlers import on_event, on_job

from . import services
from .models import Invitation


@on_job("survey_open")
def survey_open(job):
    episode = EmploymentEpisode.objects.filter(pk=job.payload.get("episode")).first()
    if episode is None:
        return {"skipped": "missing"}
    invitation, created = services.open_invitation(episode, job.payload.get("kind"), int(job.payload.get("day", 0)))
    if invitation is None:
        return {"skipped": f"episode {episode.status}"}
    return {"invitation": str(invitation.pk), "created": created}


@on_job("survey_expire")
@transaction.atomic
def survey_expire(job):
    invitation = Invitation.objects.select_for_update().filter(pk=job.payload.get("invitation")).first()
    if invitation is None:
        return {"skipped": "missing"}
    return {"expired": services._expire_if_due(invitation)}


@on_event("employment_ended")
@transaction.atomic
def employment_ended(event):
    """Контрольный проход worker'а: всё, что успели поставить после увольнения, тоже остановить."""
    episode = EmploymentEpisode.objects.filter(pk=event.payload.get("episode")).first()
    if episode is None or episode.status != EmploymentEpisode.Status.TERMINATED:
        return {"skipped": "not terminated"}
    counts = services.stop_activity(episode, "Адаптация прекращена: увольнение")
    return counts
