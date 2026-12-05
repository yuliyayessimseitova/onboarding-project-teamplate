"""Вымышленные справочники NOVA Demo (этап 02). Все данные — DEMO, адреса и условия выдуманы.

Идемпотентно: get_or_create по стабильному коду; существующие записи не перезаписываются.
Нормативы (сроки подготовки, лимиты наставников) — демонстрационные, не утверждённые.
"""
import datetime as dt

from django.utils import timezone

from apps.accounts.models import Employee

from . import models as m

EXTRA_PEOPLE = [
    # key, фамилия, имя, отчество, должность
    ("head_recruiting", "Абенова", "Динара", "Канатовна", "Руководитель отдела подбора"),
    ("chief_accountant", "Литвинова", "Марина", "Сергеевна", "Главный бухгалтер"),
    ("production_master", "Оспанов", "Нуржан", "Айдарович", "Мастер производственного участка"),
    ("ops_director", "Белов", "Игорь", "Павлович", "Директор по операциям"),
    ("it_lead", "Ким", "Алексей", "Вячеславович", "Ведущий IT-специалист"),
    ("admin_officer", "Сарсенова", "Айгуль", "Маратовна", "Специалист АХО"),
]


def _get(model, org, code, **defaults):
    obj, _ = model.objects.get_or_create(org=org, code=code, defaults=defaults)
    return obj


def seed_people(org, people):
    """Дополнительные карточки (без учётных записей) и табельные номера для всех демо-сотрудников."""
    for key, last, first, middle, position in EXTRA_PEOPLE:
        emp, _ = Employee.objects.get_or_create(
            org=org, work_email=f"{key.replace('_', '.')}@example.com",
            defaults={"last_name": last, "first_name": first, "middle_name": middle, "position_title": position,
                      "is_demo": True},
        )
        people[key] = emp
    # Табельные номера: уже выданные не меняются, недостающим — следующий свободный номер.
    used = set(Employee.objects.filter(org=org).exclude(external_id=None).values_list("external_id", flat=True))
    number = 0
    missing = Employee.objects.filter(org=org, is_demo=True, external_id=None).order_by("work_email", "last_name")
    for emp in missing:
        number += 1
        while f"NOVA-{number:04d}" in used:
            number += 1
        emp.external_id = f"NOVA-{number:04d}"
        used.add(emp.external_id)
        emp.save(update_fields=["external_id"])
    return people


def seed_directory(org, people):
    p = people
    today = timezone.localdate()
    since = today - dt.timedelta(days=365)
    hr = p["hr"]

    d_ops = _get(m.Department, org, "operations", name="Операционная дирекция", head=p["ops_director"], owner=hr,
                 effective_from=since)
    d_sales = _get(m.Department, org, "sales", name="Отдел продаж", parent=d_ops, head=p["manager_sales"], owner=hr,
                   effective_from=since)
    d_hr = _get(m.Department, org, "recruiting", name="Отдел подбора и HR", parent=d_ops, head=p["head_recruiting"],
                owner=hr, effective_from=since)
    d_fin = _get(m.Department, org, "finance", name="Бухгалтерия", parent=d_ops, head=p["chief_accountant"], owner=hr,
                 effective_from=since)
    d_prod = _get(m.Department, org, "production", name="Производственный участок", parent=d_ops,
                  head=p["production_master"], is_production=True, owner=hr, effective_from=since)
    d_it = _get(m.Department, org, "it", name="IT-отдел", parent=d_ops, head=p["manager_it"], owner=hr,
                effective_from=since)

    approved = m.JobProfile.Status.APPROVED
    jobs = {
        "sales-manager": _get(m.JobProfile, org, "sales-manager", title="Менеджер по продажам", department=d_sales,
                              status=approved, owner=p["manager_sales"],
                              description="Работа с входящими обращениями и сделками по стандарту продаж (DEMO)."),
        "recruiter": _get(m.JobProfile, org, "recruiter", title="Рекрутер", department=d_hr, status=approved,
                          owner=p["head_recruiting"],
                          description="Профиль вакансии, интервью, воронка подбора (DEMO)."),
        "accountant": _get(m.JobProfile, org, "accountant", title="Бухгалтер", department=d_fin, status=approved,
                           owner=p["chief_accountant"],
                           description="Учебные операции, сверка, закрытие периода (DEMO)."),
        "department-head": _get(m.JobProfile, org, "department-head", title="Руководитель подразделения",
                                department=d_ops, status=approved, owner=p["ops_director"],
                                description="Знакомство с владельцами процессов, управленческие задачи (DEMO)."),
        "production-operator": _get(m.JobProfile, org, "production-operator", title="Производственный сотрудник",
                                    department=d_prod, status=approved, owner=p["production_master"],
                                    safety_clearance_required=True,
                                    description="Работа на участке только после инструктажа и допуска (DEMO)."),
        "it-specialist": _get(m.JobProfile, org, "it-specialist", title="IT-специалист", department=d_it,
                              status=approved, owner=p["manager_it"],
                              description="Обработка заявок внутренних клиентов, тестовые задачи (DEMO)."),
    }
    # Черновик новой должности — как если бы HR ввёл её вручную в форме пребординга.
    _get(m.JobProfile, org, "logistics-coordinator", title="Координатор логистики (черновик)", department=d_ops,
         status=m.JobProfile.Status.DRAFT)

    office = _get(
        m.Location, org, "office-almaty", name="Офис NOVA Demo (Алматы)", owner=p["admin_officer"],
        address="г. Алматы, ул. Демонстрационная, 1 (DEMO, адрес вымышлен)",
        pass_procedure="Временный пропуск на ресепшн по удостоверению личности (DEMO).",
        meals="Кафе на 1 этаже, обед 13:00–14:00 (DEMO).", kitchen=True, microwave=True,
        parking="Гостевая парковка ограничена — лучше общественный транспорт (DEMO).",
        documents_to_bring="Удостоверение личности (DEMO).", greeter=p["admin_officer"], language="ru",
        effective_from=since,
    )
    plant = _get(
        m.Location, org, "plant-north", name="Производственная площадка «Север» (DEMO)", owner=p["production_master"],
        address="Промзона «Север», корпус 3 (DEMO, адрес вымышлен)",
        pass_procedure="Пропуск оформляет служба безопасности до выхода (DEMO).",
        meals="Столовая для смен (DEMO).", kitchen=False, microwave=True, parking="Парковка у КПП (DEMO).",
        documents_to_bring="Удостоверение личности, медицинская справка (DEMO).", greeter=p["production_master"],
        language="ru", effective_from=since,
    )
    # Пример неполной записи для ежемесячной проверки: нет владельца, срок действия истёк.
    _get(m.Location, org, "coworking-old", name="Коворкинг (старый адрес, DEMO)", address="Не используется (DEMO)",
         effective_from=since, effective_to=today - dt.timedelta(days=15))

    _get(m.WorkSchedule, org, "office-5-2", name="Офис 5/2, 9:00–18:00", work_format=m.WorkSchedule.Format.OFFICE,
         workdays="1,2,3,4,5", start_time=dt.time(9), end_time=dt.time(18), owner=hr)
    _get(m.WorkSchedule, org, "hybrid", name="Гибрид: 3 дня офис / 2 удалённо",
         work_format=m.WorkSchedule.Format.HYBRID,
         workdays="1,2,3,4,5", start_time=dt.time(9), end_time=dt.time(18), owner=hr)
    _get(m.WorkSchedule, org, "shift-2-2", name="Смены 2/2, 8:00–20:00", work_format=m.WorkSchedule.Format.PRODUCTION,
         start_time=dt.time(8), end_time=dt.time(20), description="Два дня работы, два дня отдыха (DEMO).",
         owner=p["production_master"])

    K = m.EquipmentPackage.Kind
    it_base = _get(m.EquipmentPackage, org, "it-base", name="Базовый IT-пакет", kind=K.IT, owner=p["manager_it"],
                   items="Ноутбук\nУчётная запись и почта\nМессенджер\nДоступ к порталу адаптации", lead_time_days=3)
    _get(m.EquipmentPackage, org, "it-sales", name="IT-пакет продаж", kind=K.IT, job_profile=jobs["sales-manager"],
         items="Доступ к учебной CRM (DEMO)\nГарнитура", lead_time_days=5, owner=p["manager_it"])
    _get(m.EquipmentPackage, org, "it-dev", name="IT-пакет IT-специалиста", kind=K.IT,
         job_profile=jobs["it-specialist"],
         items="Доступ к тестовому стенду\nТрекер заявок\nVPN", lead_time_days=5, owner=p["manager_it"])
    _get(m.EquipmentPackage, org, "workplace-office", name="Рабочее место в офисе", kind=K.ADMIN,
         items="Стол и кресло\nПропуск\nКанцелярия", lead_time_days=2, owner=p["admin_officer"])
    _get(m.EquipmentPackage, org, "ppe-production", name="СИЗ производственного сотрудника", kind=K.SAFETY,
         job_profile=jobs["production-operator"], items="Каска\nОчки\nПерчатки\nЗащитная обувь", lead_time_days=3,
         owner=p["production_master"])

    S = m.ServiceContact.Service
    _get(m.ServiceContact, org, "it-helpdesk", name="IT-поддержка", service=S.IT, email="it.helpdesk@example.com",
         phone="+7 000 000-00-01 (DEMO)", hours="пн–пт 9:00–18:00", owner=p["manager_it"])
    _get(m.ServiceContact, org, "admin-desk", name="АХО", service=S.ADMIN, email="admin.desk@example.com",
         phone="+7 000 000-00-02 (DEMO)", hours="пн–пт 9:00–18:00", owner=p["admin_officer"])
    _get(m.ServiceContact, org, "security", name="Служба безопасности (пропуска)", service=S.SECURITY,
         email="security@example.com", phone="+7 000 000-00-03 (DEMO)", hours="круглосуточно", owner=hr)
    _get(m.ServiceContact, org, "hr-desk", name="HR", service=S.HR, email="hr.desk@example.com",
         phone="+7 000 000-00-04 (DEMO)", hours="пн–пт 9:00–18:00", owner=hr)

    _get(m.WorkRelation, org, "sales-discounts", name="Согласование скидок", job_profile=jobs["sales-manager"],
         contact=p["manager_sales"], is_key_dependency=True, owner=p["manager_sales"])
    _get(m.WorkRelation, org, "sales-crm", name="Доступ и вопросы по учебной CRM", job_profile=jobs["sales-manager"],
         department=d_it, owner=p["manager_sales"])
    _get(m.WorkRelation, org, "sales-invoices", name="Счета и оплаты клиентов", job_profile=jobs["sales-manager"],
         contact=p["chief_accountant"], is_key_dependency=True, owner=p["manager_sales"])
    _get(m.WorkRelation, org, "it-tickets", name="Приоритеты заявок", job_profile=jobs["it-specialist"],
         contact=p["it_lead"], is_key_dependency=True, owner=p["manager_it"])
    _get(m.WorkRelation, org, "prod-safety", name="Допуск к оборудованию", job_profile=jobs["production-operator"],
         contact=p["production_master"], is_key_dependency=True, owner=p["production_master"])

    mentor_sales = _get(m.MentorProfile, org, "mentor-sales-1", employee=p["mentor_sales"], max_mentees=2, owner=hr)
    mentor_sales.job_profiles.add(jobs["sales-manager"])
    mentor_it = _get(m.MentorProfile, org, "mentor-it-1", employee=p["it_lead"], max_mentees=2, owner=hr)
    mentor_it.job_profiles.add(jobs["it-specialist"])
    backup = _get(m.MentorProfile, org, "mentor-sales-backup", employee=p["manager_sales"], max_mentees=1,
                  is_backup=True, owner=hr, name="Резервный наставник продаж")
    backup.job_profiles.add(jobs["sales-manager"])

    for key, job, dept, loc in (
        ("newbie_sales", "sales-manager", d_sales, office), ("newbie_it", "it-specialist", d_it, office),
        ("offer_accountant", "accountant", d_fin, office), ("mentor_sales", "sales-manager", d_sales, office),
        ("manager_sales", "department-head", d_sales, office), ("production_master", None, d_prod, plant),
    ):
        m.EmployeeAssignment.objects.get_or_create(
            employee=p[key], defaults={"job_profile": jobs.get(job), "department": dept, "location": loc},
        )
    return {"jobs": jobs, "office": office, "plant": plant, "it_base": it_base, "departments": {
        "sales": d_sales, "it": d_it, "production": d_prod}}
