"""Рабочие очереди руководителя и наставника (SPEC §9): что требует действия, с быстрыми действиями.

Состав очереди вычисляется из БД на момент открытия, с учётом действующих замещений (в пределах scope).
"""
from __future__ import annotations

from django.db.models import Q

from apps.accounts import policies
from apps.agent import clock
from apps.plans.models import IndividualPlan, PlanTask

from . import meetings as mt
from .models import Meeting, NetworkMap


def _team(access):
    me = access.employee
    if me is None:
        return policies.visible_episodes(access).none(), set(), set()
    managed = set(access.acting.get("manager", {})) | {me.pk}
    mentored = set(access.acting.get("mentor", {})) | {me.pk}
    eps = policies.visible_episodes(access).filter(Q(manager_id__in=managed) | Q(mentor_id__in=mentored))
    return eps, managed, mentored


def items(user, access):
    from apps.learning.models import PracticeSubmission
    from apps.learning import services as learning
    from apps.plans import services as plans

    eps, managed, mentored = _team(access)
    out = []
    for plan in IndividualPlan.objects.filter(episode__in=eps, status=IndividualPlan.Status.REVIEW):
        try:
            plans._require_manager(plan, user)
        except PermissionError:
            continue
        out.append({"kind": "plan", "obj": plan, "who": plan.episode.employee, "date": plan.approval_due,
                    "title": plan.job_profile.title, "version": plan.current_version.number})
    for task in PlanTask.objects.filter(plan__episode__in=eps, status=PlanTask.Status.SUBMITTED) \
            .select_related("plan__episode__employee"):
        if plans.task_reviewer_ok(task, user):
            out.append({"kind": "task", "obj": task, "who": task.plan.episode.employee, "date": task.due_date,
                        "title": task.title})
    for task in PlanTask.objects.filter(plan__episode__in=eps).exclude(blocker_text="") \
            .select_related("plan__episode__employee"):
        if plans.team_member_ok(task, user):
            out.append({"kind": "blocker", "obj": task, "who": task.plan.episode.employee, "date": task.due_date,
                        "title": task.title})
    for sub in PracticeSubmission.objects.filter(assignment__episode__in=eps, status="submitted") \
            .select_related("assignment__episode__employee", "assignment__version"):
        step = learning._step(sub.assignment, sub.step_key)
        if learning.is_reviewer(sub.assignment, step, user):
            out.append({"kind": "practice", "obj": sub, "who": sub.assignment.episode.employee,
                        "date": sub.created_at.date(), "title": step["title"]})
    from apps.training import services as training
    from apps.training.models import CaseAttempt

    for a in CaseAttempt.objects.filter(episode__in=eps).exclude(status__in=["in_dialog", "error"]) \
            .select_related("episode__employee", "scenario"):
        needs = a.status != CaseAttempt.Status.REVIEWED
        if needs and training.can_review(a, user):
            out.append({"kind": "case", "obj": a, "who": a.episode.employee, "date": a.created_at.date(),
                        "title": a.scenario.text()["title"]})
    for nmap in NetworkMap.objects.filter(episode__in=eps, status=NetworkMap.Status.PROPOSED,
                                          episode__manager_id__in=managed):
        out.append({"kind": "network", "obj": nmap, "who": nmap.episode.employee, "date": None,
                    "title": nmap.contacts.count()})
    now = clock.now(eps.first().org) if eps.exists() else None
    for m in Meeting.objects.filter(Q(episode__in=eps) | Q(contact=access.employee), cancelled=False) \
            .select_related("episode__employee", "contact"):
        state = mt.status(m)
        side = mt.side_for(m, user)
        mine_done = m.confirmations.filter(side=side).exists() if side else True
        if state == Meeting.Status.DISPUTED and m.episode in eps:
            out.append({"kind": "meeting_dispute", "obj": m, "who": m.episode.employee, "date": m.starts_at.date(),
                        "title": m.topic})
        elif side and not mine_done and now and m.starts_at <= now:
            out.append({"kind": "meeting", "obj": m, "who": m.episode.employee, "date": m.starts_at.date(),
                        "title": m.topic})
    today = clock.today(eps.first().org) if eps.exists() else None
    overdue = PlanTask.objects.filter(plan__episode__in=eps, plan__episode__manager_id__in=managed, mandatory=True,
                                      due_date__lt=today) .exclude(status__in=["done", "cancelled"]).count() \
        if today else 0
    order = {"blocker": 0, "meeting_dispute": 1, "plan": 2, "task": 3, "practice": 4, "case": 5, "meeting": 6,
             "network": 7}
    out.sort(key=lambda i: order[i["kind"]])
    return out, overdue
