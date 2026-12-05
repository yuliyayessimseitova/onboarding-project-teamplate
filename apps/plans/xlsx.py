"""Стандартизированный XLSX плана: экспорт и разбор импорта (до применения — предпросмотр и diff).

Лист «Параметры»: формат и срок адаптации. Лист «Задачи»: одна строка — одна задача, заголовки
фиксированы. Значения перечислений принимаются кодом или русской подписью. Формулы не исполняются:
при экспорте значения, похожие на формулы, экранируются; при импорте читаются как текст.
"""
from __future__ import annotations

import io

from django.utils.translation import gettext as _

from . import schema

FORMAT = "aio-plan-v1"
MAX_ROWS = 300
MAX_BYTES = 2 * 1024 * 1024

COLUMNS = [  # (поле, заголовок)
    ("task_id", "ID задачи"), ("due_day", "День"), ("task_type", "Тип"), ("title", "Название"),
    ("result", "Результат"), ("description", "Описание"), ("assignee", "Исполнитель"), ("reviewer", "Проверяющий"),
    ("criticality", "Критичность"), ("mandatory", "Обязательно"), ("prerequisites", "Предусловия"),
    ("evidence", "Подтверждение"), ("criterion", "Критерий"), ("duration_min", "Длительность, мин"),
    ("resources", "Ресурсы"), ("checkpoint", "Контрольная точка"), ("sources", "Источники"),
]
ENUMS = {"task_type": schema.TASK_TYPES, "assignee": schema.ROLES, "reviewer": schema.REVIEWERS,
         "criticality": schema.CRITICALITY, "evidence": schema.EVIDENCE}


def _safe(value):
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def _ru(mapping, code):
    from django.utils import translation

    with translation.override("ru"):
        return str(mapping.get(code, code))


def export(tasks, duration, title) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    params = wb.active
    params.title = "Параметры"
    params.append(["Формат", FORMAT])
    params.append(["Срок адаптации, дней", duration])
    params.append(["План", _safe(title)])
    params.append(["Подсказка", "Меняйте строки на листе «Задачи». Значения перечислений — как в выгрузке."])
    ws = wb.create_sheet("Задачи")
    ws.append([h for _f, h in COLUMNS])
    for t in tasks:
        row = []
        for field, _h in COLUMNS:
            value = t.get(field)
            if field in ENUMS:
                value = _ru(ENUMS[field], value)
            elif field == "mandatory":
                value = "да" if value else "нет"
            elif field in ("prerequisites", "sources"):
                value = ", ".join(value or [])
            elif field == "resources":
                value = "; ".join(value or [])
            row.append(_safe(value))
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class ImportFailed(ValueError):
    pass


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text[1:] if text.startswith("'") else text


def _enum(field, raw):
    if not raw:
        return ""
    low = raw.lower()
    for code in ENUMS[field]:
        if low == code or low == _ru(ENUMS[field], code).lower():
            return code
    return raw  # validate() сообщит о недопустимом значении


def parse(content: bytes):
    """Возвращает (duration, tasks_raw, row_errors). Ошибки формата — ImportFailed."""
    from openpyxl import load_workbook

    if len(content) > MAX_BYTES:
        raise ImportFailed(_("Файл больше 2 МБ."))
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001 — любой нечитаемый файл
        raise ImportFailed(_("Файл не читается как XLSX.")) from None
    if "Параметры" not in wb.sheetnames or "Задачи" not in wb.sheetnames:
        raise ImportFailed(_("Нет листов «Параметры» и «Задачи» — используйте выгрузку плана как шаблон."))
    params = {_cell(r[0]): r[1] for r in wb["Параметры"].iter_rows(values_only=True) if r and r[0]}
    if _cell(params.get("Формат")) != FORMAT:
        raise ImportFailed(_("Неизвестный формат файла (ожидается %s).") % FORMAT)
    try:
        duration = int(_cell(params.get("Срок адаптации, дней")))
    except ValueError:
        raise ImportFailed(_("Срок адаптации должен быть целым числом.")) from None
    rows = list(wb["Задачи"].iter_rows(values_only=True))
    if not rows:
        raise ImportFailed(_("Лист «Задачи» пуст."))
    header = [_cell(h) for h in rows[0]]
    expected = [h for _f, h in COLUMNS]
    missing = [h for h in expected if h not in header]
    if missing:
        raise ImportFailed(_("Нет колонок: %s.") % ", ".join(missing))
    index = {h: header.index(h) for h in expected}
    body = [r for r in rows[1:] if any(_cell(v) for v in r)]
    if len(body) > MAX_ROWS:
        raise ImportFailed(_("Слишком много строк (больше %s).") % MAX_ROWS)
    tasks, errors = [], []
    for n, row in enumerate(body, start=2):
        raw = {}
        for field, h in COLUMNS:
            value = _cell(row[index[h]]) if index[h] < len(row) else ""
            if field in ENUMS:
                value = _enum(field, value)
            elif field == "mandatory":
                if value.lower() not in ("да", "нет", "yes", "no", "true", "false", "1", "0", ""):
                    errors.append(_("Строка %(n)s: «Обязательно» — да или нет.") % {"n": n})
                value = value.lower() in ("да", "yes", "true", "1")
            elif field == "checkpoint":
                value = value.replace(".0", "")
            raw[field] = value
        tasks.append(raw)
    return duration, tasks, errors
