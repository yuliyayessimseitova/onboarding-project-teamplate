"""Синхронизация разрешённых папок Google Drive (ACCEPTANCE A29).

- Читаются только папки из AllowedDriveFolder.
- Новый файл → документ с версией-черновиком (доступ только HR до утверждения).
- Изменённый файл → новая версия-черновик; утверждённая версия остаётся действующей;
  зависимые материалы помечаются на пересмотр.
- Ошибка Drive → SyncRun «ошибка», статус подключения «ошибка», время последнего
  успешного обновления не меняется. Ничего не считается проверенным.
- Файл исчез из папки → документ не удаляется, событие в журнале.
"""
from __future__ import annotations

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.integrations import google
from apps.integrations.models import AllowedDriveFolder, SyncRun

from . import extraction
from .models import Document
from .services import add_version, create_document, log


def sync_drive(org, actor=None) -> SyncRun:
    run = SyncRun.objects.create(org=org, provider="google", kind="drive_sync", started_by=actor)
    stats = {"folders": 0, "new_documents": 0, "new_versions": 0, "unchanged": 0, "skipped": 0,
             "missing": 0, "file_errors": 0}
    errors = []
    folders = list(AllowedDriveFolder.objects.filter(org=org, is_active=True))
    if not folders:
        run.status, run.error = SyncRun.Status.ERROR, "Нет разрешённых папок."
        run.finished_at = timezone.now()
        run.save()
        return run
    for folder in folders:
        folder.last_sync_at = timezone.now()
        try:
            files = google.list_folder(org, folder.folder_id)
        except google.IntegrationError as exc:
            folder.last_error = str(exc)[:500]
            folder.save(update_fields=["last_sync_at", "last_error"])
            errors.append(f"{folder.name}: {exc}")
            continue
        stats["folders"] += 1
        seen = set()
        for meta in files:
            seen.add(meta["id"])
            mime = meta.get("mimeType", "")
            if mime not in google.SUPPORTED_MIME and mime not in google.GOOGLE_EXPORTS:
                stats["skipped"] += 1
                continue
            document = Document.objects.filter(org=org, source_ref=meta["id"]).first()
            revision = meta.get("headRevisionId") or meta.get("md5Checksum") or meta.get("modifiedTime", "")
            if document is not None:
                latest = document.latest_version
                if latest is not None and latest.source_revision == revision[:200]:
                    stats["unchanged"] += 1
                    continue
            try:
                data, ext = google.download(org, meta)
                name = meta["name"] if meta["name"].lower().endswith(ext) else meta["name"] + ext
                modified = parse_datetime(meta.get("modifiedTime") or "")
                if document is None:
                    document = create_document(
                        org, meta["name"], name, data, actor, source=Document.Source.GDRIVE,
                        source_ref=meta["id"], drive_folder=folder,
                    )
                    latest = document.latest_version
                    latest.source_revision, latest.source_modified_at = revision[:200], modified
                    latest.save(update_fields=["source_revision", "source_modified_at"])
                    stats["new_documents"] += 1
                else:
                    version = add_version(document, name, data, actor, source_modified_at=modified,
                                          source_revision=revision)
                    if version is None and latest is not None:
                        # Ревизия в Drive сменилась, а содержимое — нет: запоминаем ревизию.
                        latest.source_revision = revision[:200]
                        latest.save(update_fields=["source_revision"])
                    stats["new_versions" if version else "unchanged"] += 1
            except (google.IntegrationError, extraction.UploadRejected) as exc:
                stats["file_errors"] += 1
                errors.append(f"{meta.get('name', '?')}: {exc}")
        gone = Document.objects.filter(org=org, drive_folder=folder, is_active=True).exclude(source_ref__in=seen)
        for document in gone:
            stats["missing"] += 1
            log(org, "drive_file_missing", document, actor, folder=folder.name)
        folder.last_success_at = timezone.now()
        folder.last_error = ""
        folder.save(update_fields=["last_sync_at", "last_success_at", "last_error"])
    run.stats = stats
    run.error = "; ".join(errors)[:500]
    if stats["folders"] == 0:
        run.status = SyncRun.Status.ERROR
    elif errors:
        run.status = SyncRun.Status.PARTIAL
    else:
        run.status = SyncRun.Status.OK
    run.finished_at = timezone.now()
    run.save()
    log(org, "drive_sync", None, actor, status=run.status, **stats)
    return run
