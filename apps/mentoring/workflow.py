"""Обработчики заданий модуля наставничества (регистрируются в apps.agent.handlers)."""
from django.db import transaction

from apps.agent.handlers import on_job

from . import absences
from .models import Absence


@on_job("absence_return")
@transaction.atomic
def absence_return(job):
    absence = Absence.objects.filter(pk=job.payload.get("absence")).first()
    if absence is None:
        return {"skipped": "missing"}
    if absence.returned_at:
        return {"skipped": "already_returned"}
    absences.end(absence)
    return {"revoked": absence.delegations.count()}
