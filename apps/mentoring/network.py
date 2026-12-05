"""Smart Networking Map (SPEC §8): обязательные личные встречи — только с владельцами непосредственных
рабочих зависимостей (матрица рабочих связей, «ключевая зависимость»); остальное — карточки «к кому по
какому вопросу». Карту предлагает система, утверждает руководитель. Игровая проверка — детерминированная.
"""
from __future__ import annotations

import hashlib

from django.db import transaction
from django.utils import timezone

from apps.agent import services as agent
from apps.directory.models import WorkRelation

from .models import NetworkContact, NetworkMap

Kind = NetworkContact.Kind


class NetworkError(ValueError):
    pass


def _job(episode):
    from apps.plans.services import job_for_episode

    return job_for_episode(episode)


@transaction.atomic
def propose(episode, actor=None):
    """Идемпотентно: карта создаётся один раз по матрице рабочих связей должности."""
    existing = NetworkMap.objects.filter(episode=episode).first()
    if existing:
        return existing, False
    job = _job(episode)
    if job is None:
        raise NetworkError("У сотрудника не указана должность — карту не из чего строить.")
    nmap = NetworkMap.objects.create(episode=episode)
    for rel in WorkRelation.objects.filter(org=episode.org, job_profile=job, is_active=True):
        meeting = rel.is_key_dependency and rel.contact_id and rel.contact_id not in (episode.manager_id,
                                                                                      episode.mentor_id)
        NetworkContact.objects.create(map=nmap, kind=Kind.MEETING if meeting else Kind.CARD, contact=rel.contact,
                                      department=rel.department, topic=rel.name,
                                      relation=rel)
    agent.log(episode.org, "network_proposed", f"Предложена карта знакомств: {episode.employee.full_name}",
              actor=actor, episode=str(episode.pk))
    return nmap, True


def _editable(nmap):
    if nmap.status == NetworkMap.Status.APPROVED:
        raise NetworkError("Карта уже утверждена.")


@transaction.atomic
def add_contact(nmap, actor, contact, topic, kind):
    _editable(nmap)
    if contact is None or contact.org_id != nmap.episode.org_id:
        raise NetworkError("Выберите сотрудника своей организации.")
    if not (topic or "").strip():
        raise NetworkError("Укажите, по какому вопросу.")
    if kind == Kind.MEETING and not WorkRelation.objects.filter(
            org=nmap.episode.org, contact=contact, is_key_dependency=True, is_active=True).exists():
        # Встреча допускается и по решению руководителя, но помечается как добавленная вручную.
        pass
    return NetworkContact.objects.create(map=nmap, kind=kind, contact=contact, topic=topic.strip()[:200],
                                         added_by_manager=True)


@transaction.atomic
def remove_contact(nc, actor):
    _editable(nc.map)
    nc.delete()


@transaction.atomic
def approve(nmap, actor):
    _editable(nmap)
    nmap.status, nmap.approved_by, nmap.approved_at = NetworkMap.Status.APPROVED, actor, timezone.now()
    nmap.save(update_fields=["status", "approved_by", "approved_at"])
    agent.log(nmap.episode.org, "network_approved", f"Карта знакомств утверждена: {nmap.episode.employee.full_name}",
              actor=actor, episode=str(nmap.episode_id))
    return nmap


def quiz(nmap):
    """«К кому обратиться?»: вопрос по каждой теме с персональным контактом. Без ИИ, порядок стабилен."""
    contacts = [c for c in nmap.contacts.select_related("contact") if c.contact_id]
    people = {c.contact_id: c.contact for c in contacts}
    questions = []
    for c in contacts:
        others = [p for pid, p in people.items() if pid != c.contact_id][:2]
        options = [c.contact] + others
        options.sort(key=lambda p: hashlib.sha256(f"{c.pk}:{p.pk}".encode()).hexdigest())
        if len(options) >= 2:
            questions.append({"key": str(c.pk), "topic": c.topic,
                              "options": [{"key": str(p.pk), "text": p.full_name} for p in options],
                              "answer": str(c.contact_id)})
    return questions


def grade_quiz(nmap, answers):
    questions = quiz(nmap)
    correct = sum(1 for q in questions if answers.get(q["key"]) == q["answer"])
    passed = bool(questions) and correct == len(questions)
    if passed:
        from apps.learning import gamification

        gamification.award(nmap.episode, "network:quiz", 15, "Игра «к кому обратиться»: все ответы верны")
    return correct, len(questions), passed
