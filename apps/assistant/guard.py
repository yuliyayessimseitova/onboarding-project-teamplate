"""Защита контрольных тестов в чате (A18): помощник не помогает отвечать на тест и не раскрывает ключи.

Проверка детерминированная и выполняется до вызова модели: явный запрос ключа/ответов теста или
совпадение вопроса с вопросом активного (не сданного) теста сотрудника → вежливый отказ.
"""
from __future__ import annotations

import re

KEY_REQUEST = re.compile(r"(ответ\w*|ключ\w*|правильн\w*|answer\w*|key|correct|жауап\w*|кілт\w*)", re.I)
TEST_WORDS = re.compile(r"(тест\w*|контрольн\w*|экзамен\w*|quiz|test|exam|сынақ\w*)", re.I)


def _words(text):
    return {w for w in re.findall(r"[0-9a-zа-яёәғқңөұүһі]+", (text or "").lower()) if len(w) >= 4}


def active_test_texts(user):
    """Тексты вопросов и вариантов незавершённых тестов/кейсов сотрудника (все языки)."""
    from apps.learning import progress
    from apps.learning.models import Assignment

    texts = []
    for a in Assignment.objects.filter(episode__employee__user=user).select_related("version", "module"):
        state = progress.compute(a)
        open_steps = {s.key for s in state.steps if s.type in ("quiz", "case") and not s.done}
        if not open_steps:
            continue
        for lang_content in a.version.content.values():
            for step in lang_content.get("steps", []):
                if step["key"] in open_steps:
                    for q in step.get("questions", []):
                        texts.append(q["text"])
    return texts


def is_test_help(user, question) -> bool:
    if KEY_REQUEST.search(question or "") and TEST_WORDS.search(question or ""):
        return True
    asked = _words(question)
    if not asked:
        return False
    for text in active_test_texts(user):
        qwords = _words(text)
        if qwords and len(asked & qwords) / len(qwords) >= 0.6:
            return True
    return False
