"""Импорт справочников из CSV / XLSX / Google Sheets: разбор, маппинг, проверка, применение.

Правила (SPEC §6, ACCEPTANCE A05):
- предпросмотр = пробный прогон (dry run): в БД ничего не пишется;
- стабильный ключ (code / external_id) — повторный импорт не создаёт дублей;
- существующие записи меняются только при явном «Разрешить обновление»;
  пустая ячейка НЕ стирает существующее значение;
- ошибки строк (пропуски, неизвестные ссылки, даты, дубли в файле) — в отчёте,
  такие строки не применяются;
- перед применением проверка выполняется заново по текущему состоянию БД.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.db import models, transaction
from django.utils import timezone

from apps.accounts.models import Employee

from .models import DirectoryChange, ImportBatch
from .services import log_change, serialize

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
TRUE_VALUES = {"1", "да", "yes", "true", "y", "+", "иә", "ия"}
FALSE_VALUES = {"0", "нет", "no", "false", "n", "-", "жоқ"}


class ImportFileError(Exception):
    """Файл нельзя разобрать (формат, размер, макросы)."""


# ---------- разбор файла ----------

def _cell_to_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time() else value.isoformat()
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def parse_upload(uploaded) -> tuple[str, list[str], list[list[str]]]:
    name = (uploaded.name or "").lower()
    if uploaded.size > MAX_BYTES:
        raise ImportFileError("Файл больше 2 МБ.")
    data = uploaded.read()
    if name.endswith(".csv"):
        return "csv", *parse_csv_bytes(data)
    if name.endswith(".xlsx"):
        return "xlsx", *parse_xlsx_bytes(data)
    raise ImportFileError("Поддерживаются только файлы .csv и .xlsx (без макросов).")


def parse_csv_bytes(data: bytes):
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ImportFileError("Не удалось определить кодировку CSV (нужна UTF-8 или Windows-1251).")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    table = [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), dialect)]
    return _split_header(table)


def parse_xlsx_bytes(data: bytes):
    from openpyxl import load_workbook

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
    except zipfile.BadZipFile as exc:
        raise ImportFileError("Файл .xlsx повреждён или это не Excel.") from exc
    if any("vbaProject" in n for n in names):
        raise ImportFileError("Файл содержит макросы — такие файлы не принимаются.")
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 — сообщаем пользователю понятную причину
        raise ImportFileError("Не удалось прочитать .xlsx.") from exc
    ws = wb.worksheets[0]
    table = []
    for row in ws.iter_rows(values_only=True):
        table.append([_cell_to_str(v) for v in row])
        if len(table) > MAX_ROWS + 1:
            break
    wb.close()
    return _split_header(table)


def rows_from_values(values: list[list]) -> tuple[list[str], list[list[str]]]:
    """Для Google Sheets: значения диапазона → заголовки и строки."""
    return _split_header([[_cell_to_str(v) for v in row] for row in values])


def _split_header(table):
    table = [row for row in table if any(c for c in row)]
    if not table:
        raise ImportFileError("Файл пустой.")
    headers = [h.strip() for h in table[0]]
    rows = table[1:]
    if len(rows) > MAX_ROWS:
        raise ImportFileError(f"Слишком много строк (больше {MAX_ROWS}).")
    width = len(headers)
    rows = [(r + [""] * width)[:width] for r in rows]
    return headers, rows


# ---------- маппинг ----------

def _norm(text) -> str:
    return re.sub(r"[\s_\-]+", " ", str(text).strip().lower())


def auto_mapping(spec, headers) -> dict:
    normalized = [_norm(h) for h in headers]
    mapping = {}
    for f in spec.fields:
        candidates = {_norm(a) for a in f.aliases} | {_norm(f.name), _norm(f.label)}
        mapping[f.name] = next((i for i, h in enumerate(normalized) if h in candidates), None)
    return mapping


# ---------- проверка ----------

def _model_field(spec, name):
    return spec.model._meta.get_field(name)


def _convert(spec, fspec, raw: str, org, file_keys: set):
    """raw → значение. Возвращает (value, error). Пустое → (None, None)."""
    raw = (raw or "").strip()
    if raw[:1] == "'" and raw[1:2] in ("=", "+", "-", "@"):
        raw = raw[1:]  # снимаем экранирование формул, добавленное при экспорте
    if raw == "":
        return None, None
    kind = fspec.kind
    mf = _model_field(spec, fspec.name)
    try:
        if kind in ("str", "text"):
            max_len = getattr(mf, "max_length", None)
            if max_len and len(raw) > max_len:
                return None, f"длиннее {max_len} символов"
            if fspec.name == "code" and not re.fullmatch(r"[a-z0-9][a-z0-9\-_]*", raw.lower()):
                return None, "код: только латиница, цифры, дефис"
            return (raw.lower() if fspec.name == "code" else raw), None
        if kind == "bool":
            low = raw.lower()
            if low in TRUE_VALUES:
                return True, None
            if low in FALSE_VALUES:
                return False, None
            return None, "ожидается да/нет"
        if kind == "int":
            value = int(raw)
            if value < 0:
                return None, "число не может быть отрицательным"
            return value, None
        if kind == "date":
            for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
                try:
                    return dt.datetime.strptime(raw, fmt).date(), None
                except ValueError:
                    continue
            return None, "дата в формате ГГГГ-ММ-ДД или ДД.ММ.ГГГГ"
        if kind == "time":
            for fmt in ("%H:%M", "%H:%M:%S"):
                try:
                    return dt.datetime.strptime(raw, fmt).time(), None
                except ValueError:
                    continue
            return None, "время в формате ЧЧ:ММ"
        if kind == "email":
            validate_email(raw)
            return raw.lower(), None
        if kind == "url":
            URLValidator(schemes=["http", "https"])(raw)
            return raw, None
        if kind == "choice":
            choices = dict(mf.choices)
            for code, label in choices.items():
                if raw.lower() in (str(code).lower(), str(label).lower()):
                    return code, None
            return None, "допустимые значения: " + ", ".join(str(c) for c in choices)
        if kind == "ref":
            code = raw.lower()
            obj = fspec.ref_model.objects.filter(org=org, code=code).first()
            if obj is not None:
                return obj, None
            if fspec.ref_model is spec.model and code in file_keys:
                return ("__file__", code), None  # создаётся в этом же файле
            return None, f"неизвестный код «{raw}»"
        if kind == "refs":
            result = []
            for part in [p.strip().lower() for p in raw.split(";") if p.strip()]:
                obj = fspec.ref_model.objects.filter(org=org, code=part).first()
                if obj is None:
                    return None, f"неизвестный код «{part}»"
                result.append(obj)
            return result, None
        if kind == "employee":
            qs = Employee.objects.filter(org=org, is_active=True)
            obj = qs.filter(work_email__iexact=raw).first() or qs.filter(external_id=raw).first()
            if obj is None:
                return None, f"сотрудник «{raw}» не найден"
            return obj, None
    except (ValueError, ValidationError):
        return None, "неверный формат"
    return raw, None


def _display(value):
    if isinstance(value, models.Model):
        return str(value)
    if isinstance(value, tuple) and value and value[0] == "__file__":
        return value[1]
    if isinstance(value, list):
        return sorted(str(v) for v in value)
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    return value


def validate(spec, org, headers, rows, mapping, allow_updates):
    """Пробный прогон: результат по каждой строке и сводка. БД не меняется."""
    key = spec.key
    key_idx = mapping.get(key)
    results = []
    summary = {"create": 0, "update": 0, "unchanged": 0, "conflict": 0, "error": 0}
    if key_idx is None:
        return [], summary, [f"Не сопоставлена обязательная колонка ключа «{spec.field_map[key].label}»."]
    global_errors = [
        f"Не сопоставлена обязательная колонка «{f.label}»."
        for f in spec.fields if f.required and mapping.get(f.name) is None
    ]
    if global_errors:
        return [], summary, global_errors

    file_keys = {(r[key_idx] or "").strip().lower() for r in rows if r[key_idx].strip()}
    seen = {}
    for i, row in enumerate(rows):
        line = i + 2  # строка 1 — заголовок
        errors, values = [], {}
        raw_key = (row[key_idx] or "").strip()
        key_value = raw_key.lower() if key == "code" else raw_key
        if not raw_key:
            errors.append(f"пустой ключ «{spec.field_map[key].label}»")
        elif key_value in seen:
            errors.append(f"дубль ключа в файле (уже в строке {seen[key_value]})")
        else:
            seen[key_value] = line
        for f in spec.fields:
            idx = mapping.get(f.name)
            if idx is None:
                continue
            value, err = _convert(spec, f, row[idx], org, file_keys)
            if err:
                errors.append(f"{f.label}: {err}")
            elif value is None and f.required:
                errors.append(f"{f.label}: обязательное поле")
            elif value is not None:
                values[f.name] = value
        existing = spec.model.objects.filter(org=org, **{key: key_value}).first() if raw_key else None
        changes = {}
        if existing is not None and not errors:
            for name, value in values.items():
                if name == key:
                    continue
                mf = _model_field(spec, name)
                if mf.many_to_many:
                    old = sorted(str(o) for o in getattr(existing, name).all())
                else:
                    old = _display(getattr(existing, name))
                new = _display(value)
                if old != new:
                    changes[name] = [old, new]
        if errors:
            action = "error"
        elif existing is None:
            action = "create"
        elif not changes:
            action = "unchanged"
        elif allow_updates:
            action = "update"
        else:
            action = "conflict"
            errors.append("запись уже есть и отличается — включите «Разрешить обновление существующих записей»")
        warnings = []
        if existing is not None and hasattr(existing, "is_active") and not existing.is_active:
            warnings.append("запись деактивирована")
        summary[action] += 1
        results.append({
            "line": line, "key": raw_key, "action": action, "errors": errors, "warnings": warnings,
            "changes": changes, "values": {k: _display(v) for k, v in values.items()},
        })
    return results, summary, []


# ---------- применение ----------

def create_batch(spec, org, source, source_name, headers, rows, actor):
    return ImportBatch.objects.create(
        org=org, kind=spec.slug, source=source, source_name=source_name[:255], headers=headers, rows=rows,
        mapping=auto_mapping(spec, headers), created_by=actor,
    )


@transaction.atomic
def apply_batch(spec, batch, actor):
    """Применяет строки create/update. Повторное применение пакета запрещено."""
    batch = ImportBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.status != ImportBatch.Status.PREVIEW:
        raise ImportFileError("Этот пакет уже применён или отменён.")
    org = batch.org
    mapping = {k: v for k, v in batch.mapping.items() if v is not None}
    results, summary, global_errors = validate(spec, org, batch.headers, batch.rows, mapping, batch.allow_updates)
    if global_errors:
        raise ImportFileError(" ".join(global_errors))
    key = spec.key
    key_idx = mapping[key]
    file_fields = [f for f in spec.fields if f.name in mapping]
    created_objects, deferred_refs = {}, []
    applied = {"created": 0, "updated": 0}
    for res, row in zip(results, batch.rows, strict=True):
        if res["action"] not in ("create", "update"):
            continue
        raw_key = row[key_idx].strip()
        key_value = raw_key.lower() if key == "code" else raw_key
        values = {}
        for f in file_fields:
            value, _err = _convert(spec, f, row[mapping[f.name]], org, set())
            if value is None:
                if f.kind == "ref" and f.ref_model is spec.model and row[mapping[f.name]].strip():
                    deferred_refs.append((key_value, f.name, row[mapping[f.name]].strip().lower()))
                continue
            values[f.name] = value
        if res["action"] == "create":
            obj = spec.model(org=org)
            before = {}
        else:
            obj = spec.model.objects.get(org=org, **{key: key_value})
            before = serialize(obj, [f.name for f in file_fields])
        m2m = {}
        for name, value in values.items():
            if _model_field(spec, name).many_to_many:
                m2m[name] = value
            else:
                setattr(obj, name, value)
        if res["action"] == "update" and hasattr(obj, "version"):
            obj.version += 1
        if hasattr(obj, "updated_by_id"):
            obj.updated_by = actor
        obj.full_clean(exclude=[f.name for f in spec.model._meta.fields if f.name not in values and f.name != key])
        obj.save()
        for name, value in m2m.items():
            getattr(obj, name).set(value)
        created_objects[key_value] = obj
        after = serialize(obj, [f.name for f in file_fields])
        action = (DirectoryChange.Action.IMPORT_CREATE if res["action"] == "create"
                  else DirectoryChange.Action.IMPORT_UPDATE)
        log_change(org, obj, action, before, after, actor, import_batch=batch)
        applied["created" if res["action"] == "create" else "updated"] += 1
    # Ссылки на записи, созданные в этом же файле (например, вышестоящее подразделение).
    for key_value, field_name, ref_code in deferred_refs:
        obj = created_objects.get(key_value)
        target = spec.model.objects.filter(org=org, code=ref_code).first()
        if obj is not None and target is not None:
            setattr(obj, field_name, target)
            obj.save(update_fields=[field_name])
    batch.status = ImportBatch.Status.APPLIED
    batch.applied_at = timezone.now()
    batch.result = {"summary": summary, "applied": applied, "rows": results}
    batch.save(update_fields=["status", "applied_at", "result"])
    return batch


# ---------- экспорт ----------

def export_value(obj, fspec):
    value = getattr(obj, fspec.name, None)
    if fspec.kind == "refs":
        return ";".join(sorted(o.code for o in value.all())) if obj.pk else ""
    if value is None:
        return ""
    if fspec.kind == "ref":
        return value.code
    if fspec.kind == "employee":
        return value.work_email or value.external_id or ""
    if fspec.kind == "bool":
        return "да" if value else "нет"
    if isinstance(value, dt.time):
        return value.strftime("%H:%M")
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def export_table(spec, queryset):
    headers = [f.name for f in spec.fields]
    rows = [[export_value(obj, f) for f in spec.fields] for obj in queryset]
    return headers, rows


def to_xlsx_bytes(headers, rows, title="data") -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append(headers)
    for row in rows:
        # Защита от формул в ячейках (CSV/Excel injection): значения начинаются не с = + - @.
        ws.append([("'" + v) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v for v in row])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
