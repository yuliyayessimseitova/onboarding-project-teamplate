"""Сервисы базы знаний: версии, утверждение, ACL, поиск, зависимости, синхронизация Drive.

Все решения о доступе — через can_read/can_manage; org берётся из доверенного контекста.
"""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import os
import re
from pathlib import Path

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import RoleAssignment
from apps.directory.models import EmployeeAssignment

from . import extraction
from .models import AUDIENCE_FIELDS, Document, DocumentChunk, DocumentDependency, DocumentVersion, KnowledgeEvent

Role = RoleAssignment.Role
VStatus = DocumentVersion.Status


def add_months(day: dt.date, months: int) -> dt.date:
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    return dt.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def log(org, action, document=None, actor=None, **details):
    KnowledgeEvent.objects.create(org=org, document=document, action=action, details=details, actor=actor)


# ---------- доступ ----------

def can_manage(access, document) -> bool:
    """HR организации или владелец документа."""
    if document.org_id in access.orgs_with_role(Role.HR):
        return True
    return bool(access.employee and document.owner_id == access.employee.pk)


def readable_documents(access):
    """Документы, которые пользователь может читать (утверждённая версия + ACL)."""
    hr_orgs = access.orgs_with_role(Role.HR)
    condition = Q(org_id__in=hr_orgs)
    my_job = None
    if access.employee is not None:
        my_job = (EmployeeAssignment.objects.filter(employee=access.employee)
                  .values_list("job_profile_id", flat=True).first())
    for org_id, roles in access.roles_by_org.items():
        for role in roles:
            if role == Role.HR:
                continue
            audience_field = AUDIENCE_FIELDS.get(role)
            if audience_field is None:
                continue
            role_q = Q(org_id=org_id, is_active=True, versions__status=VStatus.APPROVED, **{audience_field: True})
            if role == Role.EMPLOYEE:
                role_q &= Q(audience_job_profiles__isnull=True) | Q(audience_job_profiles=my_job)
            condition |= role_q
    if access.employee is not None:
        condition |= Q(owner=access.employee)
    return Document.objects.filter(condition).distinct()


def can_read(access, document) -> bool:
    return readable_documents(access).filter(pk=document.pk).exists()


# ---------- файлы и версии ----------

def _storage_root() -> Path:
    return Path(settings.PRIVATE_MEDIA_ROOT)


def _store(document, number, ext, data) -> str:
    rel = Path(str(document.org_id)) / str(document.pk) / f"v{number}-{hashlib.sha256(data).hexdigest()[:12]}{ext}"
    path = _storage_root() / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    os.chmod(path, 0o600)
    return str(rel)


def file_path(version) -> Path:
    path = (_storage_root() / version.file_path).resolve()
    if _storage_root().resolve() not in path.parents:
        raise ValueError("Недопустимый путь файла.")
    return path


@transaction.atomic
def add_version(document, file_name, data, actor=None, source_modified_at=None, source_revision=""):
    """Новая версия всегда черновик. Повтор того же содержимого не создаёт версию (возвращает None)."""
    ext, mime = extraction.validate_upload(file_name, data)
    checksum = hashlib.sha256(data).hexdigest()
    latest = document.versions.select_for_update().order_by("-number").first()
    if latest is not None and latest.checksum == checksum:
        return None
    number = (latest.number + 1) if latest else 1
    result = extraction.extract(ext, data)
    version = DocumentVersion.objects.create(
        document=document, number=number, status=VStatus.DRAFT, file_name=file_name[:255],
        file_path=_store(document, number, ext, data), mime_type=mime, size=len(data), checksum=checksum,
        extraction_status=result.status, extraction_note=result.note[:300], page_count=result.page_count,
        uploaded_by=actor, source_modified_at=source_modified_at, source_revision=source_revision[:200],
    )
    flagged = False
    DocumentChunk.objects.bulk_create([
        DocumentChunk(version=version, seq=i, page=page, section=section, text=text,
                      instruction_like=extraction.looks_like_instruction(text))
        for i, (page, section, text) in enumerate(result.chunks)
    ])
    flagged = version.chunks.filter(instruction_like=True).exists()
    if flagged:
        version.has_instruction_like_text = True
        version.save(update_fields=["has_instruction_like_text"])
    log(document.org, "version_added", document, actor, version=number, extraction=result.status,
        instruction_like=flagged)
    if number > 1:
        flag_dependencies(document, f"новая версия v{number} ожидает решения", actor)
    return version


@transaction.atomic
def create_document(org, title, file_name, data, actor=None, **fields):
    audience_job_profiles = fields.pop("audience_job_profiles", None)
    document = Document.objects.create(org=org, title=title[:300], **fields)
    if audience_job_profiles:
        document.audience_job_profiles.set(audience_job_profiles)
    add_version(document, file_name, data, actor)
    log(org, "document_created", document, actor)
    return document


@transaction.atomic
def approve(version, actor, comment=""):
    if version.status != VStatus.DRAFT:
        raise ValueError("Утвердить можно только черновик.")
    document = version.document
    document.versions.filter(status=VStatus.APPROVED).update(status=VStatus.SUPERSEDED)
    version.status = VStatus.APPROVED
    version.decided_by, version.decided_at, version.decision_comment = actor, timezone.now(), comment[:500]
    version.save(update_fields=["status", "decided_by", "decided_at", "decision_comment"])
    # Более старые черновики, которые обогнала утверждённая версия, — заменены.
    document.versions.filter(status=VStatus.DRAFT, number__lt=version.number).update(status=VStatus.SUPERSEDED)
    mark_reviewed(document, actor, event="version_approved", version=version.number)
    return version


@transaction.atomic
def reject(version, actor, comment=""):
    if version.status != VStatus.DRAFT:
        raise ValueError("Отклонить можно только черновик.")
    version.status = VStatus.REJECTED
    version.decided_by, version.decided_at, version.decision_comment = actor, timezone.now(), comment[:500]
    version.save(update_fields=["status", "decided_by", "decided_at", "decision_comment"])
    log(version.document.org, "version_rejected", version.document, actor, version=version.number)
    return version


def mark_reviewed(document, actor, event="document_reviewed", **details):
    today = timezone.localdate()
    document.last_reviewed_at = timezone.now()
    document.next_review_at = add_months(today, document.review_interval_months or 12)
    document.save(update_fields=["last_reviewed_at", "next_review_at", "updated_at"])
    log(document.org, event, document, actor, next_review_at=document.next_review_at.isoformat(), **details)


# ---------- зависимости ----------

def add_dependency(document, obj, label=None):
    dep, _ = DocumentDependency.objects.get_or_create(
        document=document, content_type=ContentType.objects.get_for_model(obj.__class__), object_id=str(obj.pk),
        defaults={"label": (label or str(obj))[:300]},
    )
    return dep


def flag_dependencies(document, reason, actor=None):
    count = document.dependencies.update(needs_review=True, flagged_at=timezone.now(), flag_reason=reason[:300],
                                         reviewed_at=None, reviewed_by=None)
    if count:
        log(document.org, "dependencies_flagged", document, actor, count=count, reason=reason)
    return count


def mark_dependency_reviewed(dependency, actor):
    dependency.needs_review = False
    dependency.reviewed_at = timezone.now()
    dependency.reviewed_by = actor
    dependency.save(update_fields=["needs_review", "reviewed_at", "reviewed_by"])
    log(dependency.document.org, "dependency_reviewed", dependency.document, actor, label=dependency.label)


# ---------- поиск ----------

def search(access, query: str, include_drafts=False, limit=30):
    """Полнотекстовый поиск по фрагментам. ACL применяется ДО отбора фрагментов."""
    terms = [t for t in re.split(r"\s+", (query or "").strip()) if len(t) >= 2][:6]
    if not terms:
        return []
    docs = readable_documents(access)
    statuses = [VStatus.APPROVED]
    hr_orgs = access.orgs_with_role(Role.HR)
    chunks = DocumentChunk.objects.filter(version__document__in=docs, version__status__in=statuses)
    if include_drafts and hr_orgs:
        chunks = DocumentChunk.objects.filter(
            Q(version__document__in=docs, version__status=VStatus.APPROVED)
            | Q(version__document__org_id__in=hr_orgs, version__status=VStatus.DRAFT)
        )
    for term in terms:
        chunks = chunks.filter(text__icontains=term)
    results = []
    for chunk in chunks.select_related("version__document")[:200]:
        lower = chunk.text.lower()
        score = sum(lower.count(t.lower()) for t in terms)
        results.append((score, chunk))
    results.sort(key=lambda r: (-r[0], r[1].version.document.title))
    return [{"chunk": c, "score": s, "snippet": snippet(c.text, terms[0])} for s, c in results[:limit]]


def snippet(text: str, term: str, width=160):
    """Фрагмент вокруг совпадения: (до, совпадение, после) — экранируется шаблоном."""
    idx = text.lower().find(term.lower())
    if idx < 0:
        return (text[:width], "", "")
    start = max(0, idx - width // 2)
    end = min(len(text), idx + len(term) + width // 2)
    return (("…" if start else "") + text[start:idx], text[idx:idx + len(term)],
            text[idx + len(term):end] + ("…" if end < len(text) else ""))
