"""Вымышленные случаи пребординга NOVA Demo (этап 03). Идемпотентно — по личному email.

Подготовку запускает worker (событие «оффер принят + дата подтверждена»), а не seed:
так демо-данные проходят тот же путь, что и реальные.
"""
import datetime as dt

from django.utils import timezone

from apps.agent import clock
from apps.directory.models import EquipmentPackage, JobProfile, Location

from . import services
from .models import PreboardingCase

CASES = [
    # email, фамилия, имя, должность, пакеты, дней до выхода, оффер, дата подтверждена, язык
    ("daria.k@example.com", "Ковалёва", "Дарья", "sales-manager", ("it-base", "it-sales", "workplace-office"), 8,
     True, True, "ru"),
    ("timur.i@example.com", "Ибраев", "Тимур", "it-specialist", ("it-base", "it-dev", "workplace-office"), 15,
     True, False, "kk"),
]


def seed_preboarding(org, people, actor=None):
    created = 0
    office = Location.objects.get(org=org, code="office-almaty")
    for email, last, first, job_code, packages, days, offer, confirmed, language in CASES:
        if PreboardingCase.objects.filter(org=org, personal_email=email).exists():
            continue
        job = JobProfile.objects.get(org=org, code=job_code)
        start_day = clock.today(org) + dt.timedelta(days=days)
        while start_day.weekday() >= 5:
            start_day += dt.timedelta(days=1)
        mentor = {"sales-manager": people.get("mentor_sales"), "it-specialist": people.get("it_lead")}.get(job_code)
        data = dict(
            last_name=last, first_name=first, middle_name="", personal_email=email, language=language,
            start_at=timezone.make_aware(dt.datetime.combine(start_day, dt.time(9))), offer_accepted=offer,
            offer_accepted_on=clock.today(org) - dt.timedelta(days=3) if offer else None, date_confirmed=confirmed,
            job_profile=job, new_job_title="", department=job.department,
            manager=job.department.head if job.department else None, mentor=mentor,
            backup_mentor=people.get("manager_sales") if job_code == "sales-manager" else None, location=office,
            work_format="office", schedule=None, greeter=None,
            packages=list(EquipmentPackage.objects.filter(org=org, code__in=packages)),
            plan_source="none", plan_status="needs_info", plan_document=None,
        )
        case = services.create_case(org, data, actor)
        employee = case.episode.employee
        employee.is_demo = True
        employee.save(update_fields=["is_demo"])
        created += 1
    return created



