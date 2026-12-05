"""Поиск фрагментов для ИИ-помощника. ACL и статус «утверждено» применяются ДО отбора и до вызова модели.

Фрагменты, похожие на инструкции для ИИ (A34), в контекст не попадают. Учебные модули и банки
вопросов тестов — не документы базы знаний и в поиск не входят (ключи ответов недоступны модели).
"""
from __future__ import annotations

import re

from django.db.models import Q

from apps.knowledge.models import DocumentChunk, DocumentVersion
from apps.knowledge.services import readable_documents

STOP = {"когда", "какой", "какая", "какие", "каких", "который", "которая", "что", "чтобы", "можно", "нужно", "надо",
        "этот", "этой", "этого", "если", "есть", "будет", "меня", "мне", "мой", "моя", "мои", "свой", "своя",
        "где", "как", "куда", "кому", "кто", "почему", "зачем", "или", "для", "это", "the", "what", "where", "when",
        "how", "which", "with", "have", "should", "does", "қашан", "қайда", "қандай", "кімге", "маған", "менің"}


def terms(question: str) -> list[str]:
    words = re.findall(r"[0-9a-zа-яёәғқңөұүһі]+", (question or "").lower())
    out = []
    for w in words:
        if len(w) < 4 or w in STOP:
            continue
        stem = w[:6] if len(w) > 6 else w
        if stem not in out:
            out.append(stem)
    return out[:8]


def retrieve(access, question: str, k: int = 5):
    found = terms(question)
    if not found:
        return []
    docs = readable_documents(access)
    cond = Q()
    for t in found:
        cond |= Q(text__icontains=t) | Q(version__document__title__icontains=t)
    chunks = (DocumentChunk.objects.filter(version__document__in=docs, version__status=DocumentVersion.Status.APPROVED,
                                           instruction_like=False)
              .filter(cond).select_related("version__document")[:300])
    need = 1 if len(found) == 1 else 2
    scored = []
    for chunk in chunks:
        lower = (chunk.version.document.title + "\n" + chunk.text).lower()
        matched = [t for t in found if t in lower]
        if len(matched) >= need and any(t in chunk.text.lower() for t in found):
            scored.append((len(matched) * 10 + sum(lower.count(t) for t in matched), chunk))
    scored.sort(key=lambda s: -s[0])
    seen, result = set(), []
    for _score, chunk in scored:
        if chunk.pk in seen:
            continue
        seen.add(chunk.pk)
        result.append(chunk)
        if len(result) >= k:
            break
    return result
