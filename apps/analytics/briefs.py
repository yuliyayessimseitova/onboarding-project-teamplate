"""Сводки HR и руководителя: ежедневная, еженедельная, ежемесячная (только код, без ИИ, в пределах прав)."""
from __future__ import annotations

import datetime as dt
from collections import Counter

from django.utils import timezone

from apps.accounts.models import EmploymentEpisode

from . import metrics as m
from .models import Improvement, Intervention, RiskCase

ES = EmploymentEpisode.Status


def _local_day(value):
    return timezone.localtime(value).date()


def daily(org, as_of, episodes, hr=True):
    from apps.plans.models import IndividualPlan
    from apps.preboarding.models import PreboardingCase, ServiceRequest

    week = as_of + dt.timedelta(days=7)
    cases = PreboardingCase.objects.filter(org=org, episode__in=episodes, status=PreboardingCase.Status.ACTIVE)
    upcoming = [c for c in cases.select_related("episode__employee", "job_profile")
                if as_of <= _local_day(c.start_at) <= week]
    critical = ServiceRequest.objects.filter(case__in=cases, critical=True).exclude(
        status__in=["done", "cancelled"]).select_related("case__episode__employee").order_by("due_date")
    risks = RiskCase.objects.filter(org=org, episode__in=episodes, status__in=RiskCase.OPEN_STATUSES).select_related(
        "episode__employee").order_by("severity", "-detected_on")
    review = IndividualPlan.objects.filter(org=org, episode__in=episodes, status="review").select_related(
        "episode__employee")
    return {"upcoming": upcoming, "critical": list(critical[:20]), "risks": list(risks[:20]),
            "review": list(review), "as_of": as_of}


def weekly(org, as_of, episodes, hr=True):
    from apps.mentoring.models import Meeting
    from apps.plans.models import PlanTask

    since = as_of - dt.timedelta(days=7)
    active = episodes.filter(status=ES.ONBOARDING)
    done = PlanTask.objects.filter(plan__episode__in=active, status="done", completed_at__gt=since,
                                   completed_at__lte=as_of).count()
    overdue = PlanTask.objects.filter(plan__episode__in=active, due_date__lt=as_of).exclude(
        status__in=["done", "cancelled"]).count()
    new_risks = RiskCase.objects.filter(org=org, episode__in=episodes, detected_on__gt=since).count()
    due_actions = Intervention.objects.filter(risk__episode__in=episodes, done_on__isnull=True,
                                              due_on__lte=as_of + dt.timedelta(days=7)).select_related(
        "risk__episode__employee", "owner")
    load = Counter(e.mentor.short_name for e in active.select_related("mentor") if e.mentor)
    meetings = Meeting.objects.filter(episode__in=active, starts_at__date__gt=since, starts_at__date__lte=as_of)
    return {"done": done, "overdue": overdue, "new_risks": new_risks, "due_actions": list(due_actions),
            "mentor_load": sorted(load.items(), key=lambda x: -x[1]), "meetings": meetings.count(),
            "since": since, "as_of": as_of}


def monthly(org, as_of, episodes, hr=True):
    facts = m.build_facts(episodes)
    recent = [f for f in facts if f.prod and as_of - dt.timedelta(days=30) < f.prod[1] <= as_of]
    ttp_recent = m.median([f.day(f.prod[0]) for f in recent])
    survey = m.survey_metrics(facts, as_of)
    out = {"ttp_recent": ttp_recent, "ttp_n": len(recent), "cohort": m.cohort_table(facts, as_of),
           "survey": survey, "as_of": as_of,
           "improvements": {str(Improvement.Status(k).label): n for k, n in Counter(
               Improvement.objects.filter(org=org).values_list("status", flat=True)).items()} if hr else None}
    if hr:
        from apps.surveys import services as surveys
        out["exit"] = surveys.exit_summary(org)
    return out
