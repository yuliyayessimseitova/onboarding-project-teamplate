"""Версии Role Success Profile: HR ведёт черновик, руководитель подразделения утверждает."""
from django.db import transaction
from django.utils import timezone

from apps.agent import services as agent

from .models import RoleSuccessProfile, VersionStatus
from .services import PlanError


@transaction.atomic
def save_draft(job, data, actor):
    draft = RoleSuccessProfile.objects.select_for_update().filter(job_profile=job, status=VersionStatus.DRAFT).first()
    if draft is None:
        last = RoleSuccessProfile.objects.filter(job_profile=job).order_by("-number").first()
        draft = RoleSuccessProfile(org=job.org, job_profile=job, number=(last.number + 1) if last else 1,
                                   created_by=actor)
    for name in (*RoleSuccessProfile.TEXT_FIELDS, "adaptation_days", "demo_norms"):
        setattr(draft, name, data[name])
    draft.save()
    agent.log(job.org, "success_profile_draft", f"Профиль успешности «{job.title}»: черновик v{draft.number}",
              actor=actor)
    return draft


@transaction.atomic
def approve_profile(draft, actor):
    if draft is None or draft.status != VersionStatus.DRAFT:
        raise PlanError("Нет черновика для утверждения.")
    RoleSuccessProfile.objects.filter(job_profile=draft.job_profile, status=VersionStatus.APPROVED).update(
        status=VersionStatus.SUPERSEDED)
    draft.status, draft.approved_by, draft.approved_at = VersionStatus.APPROVED, actor, timezone.now()
    draft.save(update_fields=["status", "approved_by", "approved_at"])
    agent.log(draft.org, "success_profile_approved",
              f"Профиль успешности «{draft.job_profile.title}» v{draft.number} утверждён", actor=actor)
    return draft
