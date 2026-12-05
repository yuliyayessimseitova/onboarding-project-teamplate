"""Демо этапа 06: карточки отделов (RU утверждён, KK/EN — черновик), матрица замещения, карта знакомств
и встреча Касымова (подтверждена только им — видно, что запись ≠ факт). Идемпотентно.
"""
import datetime as dt

from django.utils import timezone

from apps.accounts.models import EmploymentEpisode
from apps.agent import clock
from apps.directory.models import Department

from . import network
from .models import DepartmentCard, Meeting, MeetingConfirmation, NetworkMap, SubstitutionRule

TR = {"ru": "approved", "kk": "draft", "en": "draft"}
CARDS = {
    "sales": ({"ru": "Продажи: работа с клиентами и сделками.", "kk": "Сату: клиенттермен және мәмілелермен жұмыс.",
               "en": "Sales: customers and deals."},
              {"ru": "скидки, условия сделки, клиентская база", "kk": "жеңілдіктер, мәміле шарттары, клиент базасы",
               "en": "discounts, deal terms, customer base"}),
    "finance": ({"ru": "Бухгалтерия: счета, оплаты, сверки.", "kk": "Бухгалтерия: шоттар, төлемдер, салыстырулар.",
                 "en": "Accounting: invoices, payments, reconciliations."},
                {"ru": "счета клиентам, авансовые отчёты", "kk": "клиенттерге шоттар, аванстық есептер",
                 "en": "customer invoices, expense reports"}),
    "it": ({"ru": "IT-отдел: доступы, оборудование, учебные системы.", "kk": "IT бөлімі: рұқсаттар, жабдық, оқу "
            "жүйелері.", "en": "IT: access, equipment, training systems."},
           {"ru": "доступы, пароли (сброс), учебная CRM", "kk": "рұқсаттар, құпиясөздер (қалпына келтіру), оқу CRM",
            "en": "access, password resets, training CRM"}),
    "recruiting": ({"ru": "Подбор и HR: документы, отпуска, адаптация.", "kk": "Іріктеу және HR: құжаттар, "
                    "демалыстар, бейімделу.", "en": "Recruiting and HR: documents, leave, onboarding."},
                   {"ru": "кадровые документы, справки", "kk": "кадрлық құжаттар, анықтамалар",
                    "en": "HR documents, certificates"}),
    "production": ({"ru": "Производственный участок: выпуск продукции.", "kk": "Өндірістік учаске: өнім шығару.",
                    "en": "Production site: manufacturing."},
                   {"ru": "наличие товара, сроки производства", "kk": "тауардың болуы, өндіріс мерзімдері",
                    "en": "stock availability, production lead times"}),
}


def seed_mentoring(org, people):
    created = 0
    for code, (summary, ask) in CARDS.items():
        dep = Department.objects.filter(org=org, code=code).first()
        if dep and not DepartmentCard.objects.filter(department=dep).exists():
            DepartmentCard.objects.create(department=dep, summary=summary, ask_about=ask, translations=dict(TR))
            created += 1
    hr_user = people["hr"].user
    SubstitutionRule.objects.get_or_create(
        org=org, principal=people["mentor_sales"], role="mentor", delegate=people["manager_sales"],
        defaults={"scope": ["practice", "tasks", "meetings"], "approved_by": hr_user})
    episode = EmploymentEpisode.objects.filter(org=org, employee=people["newbie_sales"]).first()
    if episode and not NetworkMap.objects.filter(episode=episode).exists():
        nmap, _ = network.propose(episode, hr_user)
        network.approve(nmap, people["manager_sales"].user)
        nc = nmap.contacts.filter(kind="meeting").first()
        if nc:  # прошедшая встреча: сотрудник подтвердил, коллега — ещё нет
            start = timezone.make_aware(dt.datetime.combine(clock.today(org) - dt.timedelta(days=1), dt.time(11)))
            m = Meeting.objects.create(org=org, episode=episode, contact=nc.contact, network_contact=nc, topic=nc.topic,
                                       starts_at=start, created_by=hr_user)
            MeetingConfirmation.objects.create(meeting=m, side="employee", held=True, actor=episode.employee.user,
                                               agreements="Счета клиентам — через бухгалтерию, срок 2 дня.")
        created += 1
    return created
