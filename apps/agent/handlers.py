"""Диспетчер обработчиков событий и заданий (детерминированные правила, без ИИ).

Обработчики регистрируют модули процессов (пребординг и далее). ИИ-агент (этап 11)
будет предлагать действия поверх этих правил, но не заменять их.
"""


class PermanentError(Exception):
    """Ошибка, которую повтор не исправит (данные/правила): событие → «ошибка»."""


EVENT_HANDLERS = {}
JOB_HANDLERS = {}


def on_event(type_):
    def register(fn):
        EVENT_HANDLERS[type_] = fn
        return fn
    return register


def on_job(type_):
    def register(fn):
        JOB_HANDLERS[type_] = fn
        return fn
    return register


def _load():
    from apps.mentoring import workflow as _mentoring  # noqa: F401 — регистрирует обработчики
    from apps.training import workflow as _training  # noqa: F401
    from apps.plans import workflow as _plans  # noqa: F401
    from apps.preboarding import workflow  # noqa: F401
    from apps.surveys import workflow as _surveys  # noqa: F401
    from apps.agent import periodic as _periodic  # noqa: F401


def handle_event(event):
    _load()
    fn = EVENT_HANDLERS.get(event.type)
    if fn is None:
        raise PermanentError(f"Нет обработчика события «{event.type}».")
    return fn(event)


def run_job(job):
    _load()
    fn = JOB_HANDLERS.get(job.type)
    if fn is None:
        raise PermanentError(f"Нет обработчика задания «{job.type}».")
    return fn(job)
