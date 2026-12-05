"""Ежемесячная проверка актуальности справочников и документов (SPEC §6, ACCEPTANCE A30).

- Запускается в первый рабочий день месяца (пн–пт, кроме праздничных дней организации).
- Одна проверка на организацию и месяц: повторный запуск ничего не дублирует.
- Повторное напоминание — если пункты не разобраны REMINDER_EVERY_DAYS календарных дней.
- Ошибка или отсутствие синхронизации Drive НЕ считается проверкой: попадает в список.
"""
from __future__ import annotations

import datetime as dt

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone

from apps.directory.models import Holiday
from apps.directory.registry import SPECS
from apps.integrations.models import AllowedDriveFolder, IntegrationConnection

from .models import Document, DocumentDependency, DocumentVersion, KnowledgeReview, ReviewItem
from .services import log, mark_dependency_reviewed, mark_reviewed

REMINDER_EVERY_DAYS = 5
DRIVE_STALE_DAYS = 31
Reason = ReviewItem.Reason


def first_working_day(org, year: int, month: int) -> dt.date:
    holidays = set(Holiday.objects.filter(org=org, date__year=year, date__month=month).values_list("date", flat=True))
    day = dt.date(year, month, 1)
    while day.weekday() >= 5 or day in holidays:
        day += dt.timedelta(days=1)
    return day


def _item(review, obj, reason, label=None):
    ct = ContentType.objects.get_for_model(obj.__class__) if obj is not None else None
    ReviewItem.objects.get_or_create(
        review=review, content_type=ct, object_id=str(obj.pk) if obj is not None else "", reason=reason,
        defaults={"label": (label or str(obj))[:300]},
    )


def collect_items(review, today):
    org = review.org
    for document in Document.objects.filter(org=org, is_active=True).prefetch_related("versions"):
        approved = document.approved_version
        latest = document.latest_version
        if approved is None and latest is not None:
            _item(review, document, Reason.NO_APPROVED)
        elif document.pending_drafts.exists():
            _item(review, document, Reason.NEW_DRAFT)
        if document.next_review_at and document.next_review_at <= today:
            _item(review, document, Reason.OVERDUE)
        if document.owner_id is None:
            _item(review, document, Reason.NO_OWNER)
        if latest is not None and latest.extraction_status != DocumentVersion.Extraction.OK:
            _item(review, document, Reason.NEEDS_OCR)
    for dep in DocumentDependency.objects.filter(document__org=org, needs_review=True).select_related("document"):
        _item(review, dep, Reason.DEPENDENCY, f"{dep.label} ← {dep.document.title}")
    for spec in SPECS:
        if not hasattr(spec.model, "owner"):
            continue
        for entry in spec.model.objects.filter(org=org, is_active=True):
            if entry.effective_to and entry.effective_to < today:
                _item(review, entry, Reason.EXPIRED_ENTRY, f"{spec.title}: {entry}")
            if entry.owner_id is None:
                _item(review, entry, Reason.NO_OWNER, f"{spec.title}: {entry}")
    folders = AllowedDriveFolder.objects.filter(org=org, is_active=True)
    if folders.exists():
        conn = IntegrationConnection.objects.filter(org=org, provider="google").first()
        stale_before = timezone.now() - dt.timedelta(days=DRIVE_STALE_DAYS)
        for folder in folders:
            broken = (conn is None or conn.status in (IntegrationConnection.Status.ERROR,
                                                      IntegrationConnection.Status.NOT_CONFIGURED)
                      or folder.last_success_at is None or folder.last_success_at < stale_before
                      or bool(folder.last_error))
            if broken:
                last = folder.last_success_at.strftime("%d.%m.%Y") if folder.last_success_at else "никогда"
                label = f"Папка Drive «{folder.name}»: последнее успешное обновление — {last}"
                _item(review, folder, Reason.DRIVE_ERROR, label)


@transaction.atomic
def run_monthly(org, today=None, force=False):
    """Создаёт проверку месяца (идемпотентно) и отправляет повторные напоминания.

    Возвращает (review | None, created: bool, reminded: bool).
    """
    today = today or timezone.localdate()
    period = f"{today.year:04d}-{today.month:02d}"
    review = KnowledgeReview.objects.select_for_update().filter(org=org, period=period).first()
    created = False
    if review is None:
        if not force and today != first_working_day(org, today.year, today.month):
            return None, False, False
        review = KnowledgeReview.objects.create(org=org, period=period, run_date=today)
        collect_items(review, today)
        created = True
        log(org, "monthly_review_created", None, None, period=period, items=review.items.count())
        return review, created, False
    reminded = False
    if review.pending.exists() and review.closed_at is None:
        last = review.last_reminded_at or review.run_date
        if (today - last).days >= REMINDER_EVERY_DAYS:
            review.reminder_count += 1
            review.last_reminded_at = today
            review.save(update_fields=["reminder_count", "last_reminded_at"])
            log(org, "monthly_review_reminder", None, None, period=period, pending=review.pending.count())
            reminded = True
    return review, created, reminded


@transaction.atomic
def act_on_item(item, action, actor, assignee=None, comment=""):
    """Кнопки «Проверено», «Обновить», «Назначить владельцу»."""
    target = item.target
    org = item.review.org
    if action == "checked":
        item.status = ReviewItem.Status.CHECKED
        if isinstance(target, Document):
            mark_reviewed(target, actor)
        elif isinstance(target, DocumentDependency) and target.needs_review:
            mark_dependency_reviewed(target, actor)
    elif action == "update":
        item.status = ReviewItem.Status.UPDATE_REQUESTED
    elif action == "assign":
        if assignee is None or assignee.org_id != org.pk:
            raise ValueError("Выберите сотрудника своей организации.")
        item.status = ReviewItem.Status.ASSIGNED
        item.assigned_to = assignee
        if target is not None and hasattr(target, "owner_id") and target.owner_id is None:
            target.owner = assignee
            target.save(update_fields=["owner"])
    else:
        raise ValueError("Неизвестное действие.")
    item.acted_by, item.acted_at, item.comment = actor, timezone.now(), comment[:500]
    item.save()
    log(org, f"review_item_{action}", target if isinstance(target, Document) else None, actor,
        item=item.label, reason=item.reason)
    review = item.review
    if not review.pending.exists() and review.closed_at is None:
        review.closed_at = timezone.now()
        review.save(update_fields=["closed_at"])
    return item
