import logging


class StripClientErrorTraceback(logging.Filter):
    """Для ответов 4xx (законные отказы 403/404) — без трассировки: одна строка в журнале."""

    def filter(self, record):
        status = getattr(record, "status_code", None)
        if status is not None and status < 500:
            record.exc_info = None
            record.exc_text = None
        return True
