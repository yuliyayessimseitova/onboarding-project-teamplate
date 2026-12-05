"""Демо NOVA Demo: профили успешности и утверждённые шаблоны планов для шести должностей (этап 04).

Все нормы — демонстрационные (не утверждённые нормативы компании). Учебные среды, CRM и базы —
вымышленные; доступ к реальным системам не обещается. Идемпотентно: существующее не перезаписывается.
Seed не вызывает ИИ: проект ИИ по должностной инструкции запускает HR в интерфейсе.
"""
import copy
import datetime as dt

from django.utils import timezone

from apps.accounts.models import EmploymentEpisode
from apps.agent import clock
from apps.directory.models import JobProfile
from apps.directory.workdays import shift_working_days

from . import schema, services
from .models import PlanTask, PlanTemplate, PlanTemplateVersion, RoleSuccessProfile, VersionStatus


def t(tid, day, kind, title, result, criterion="", *, who="employee", rev="none", dur=60, mand=False, pre=(),
      ev="none", cp="", crit="normal", desc="", res=()):
    return {"task_id": tid, "due_day": day, "task_type": kind, "title": title, "result": result,
            "description": desc, "assignee": who, "reviewer": rev, "criticality": crit, "mandatory": mand,
            "prerequisites": list(pre), "evidence": ev, "criterion": criterion, "duration_min": dur,
            "resources": list(res), "checkpoint": cp, "sources": []}


def common_day1():
    return [
        t("C01", 1, "learning", "Знакомство с компанией NOVA Demo: миссия, ценности, структура",
          "Понимает, чем занимается компания и где его подразделение", "Может кратко рассказать о компании",
          who="employee", dur=45, res=["Памятка первого дня (DEMO)"]),
        t("C02", 1, "learning", "Продукты и клиенты NOVA Demo: обзор", "Знает основные продукты и клиентов",
          "Называет основные продуктовые линейки", dur=45, res=["Справочник продуктов NOVA (DEMO)"]),
        t("C03", 1, "network", "Знакомство с командой и наставником", "Знает, к кому обращаться по рабочим вопросам",
          who="mentor", dur=30),
        t("C04", 1, "learning", "Обязательные правила: внутренний распорядок и информационная безопасность",
          "Ознакомлен с обязательными правилами", "Подтверждение ознакомления", dur=30, mand=True, crit="high",
          ev="confirmation", rev="hr"),
        t("C05", 1, "meeting", "Встреча с руководителем: роль, ожидания, критерии 30/60/90",
          "Понятны цели и критерии результата", who="manager", dur=30, mand=True),
    ]


def common_checkpoints():
    return [
        t("C10", 5, "meeting", "Итоги первой недели с наставником", "Зафиксированы успехи и трудности", who="mentor",
          dur=30),
        t("C30", 30, "meeting", "Контрольная точка 30 дней", "Оценка по критериям 30 дней профиля успешности",
          "Решение руководителя по критериям 30 дней", who="manager", rev="manager", dur=45, mand=True,
          cp="30", ev="confirmation"),
        t("C60", 60, "meeting", "Контрольная точка 60 дней", "Оценка по критериям 60 дней", who="manager",
          rev="manager", dur=45, mand=True, cp="60", ev="confirmation"),
        t("C90", 90, "meeting", "Контрольная точка 90 дней: устойчивость результата",
          "Подтверждение выхода на продуктивность или план доработки", who="manager", rev="manager", dur=60,
          mand=True, cp="90", ev="confirmation"),
    ]


ROLE_TASKS = {
    "sales-manager": [
        t("S01", 1, "work", "Разобрать 3 учебных обращения клиентов и предложить ответы по скрипту",
          "Черновики трёх ответов", "Ответы соответствуют скрипту, наставник подтвердил", rev="mentor", dur=90,
          ev="confirmation", res=["Учебная база обращений (DEMO)"]),
        t("S02", 2, "work", "Первый безопасный диалог: учебный звонок вместе с наставником",
          "Проведён учебный звонок", "Наставник подтвердил по чек-листу", rev="mentor", dur=60, pre=["S01"],
          ev="observation"),
        t("S03", 3, "work", "Квалифицировать 5 учебных лидов по чек-листу", "5 лидов с отметкой квалификации",
          "Не менее 4 из 5 квалифицированы верно (демо-норма)", rev="mentor", dur=120, ev="document"),
        t("S04", 4, "work", "Подготовить коммерческое предложение по справочнику продуктов",
          "Коммерческое предложение", "Цены и условия совпадают со справочником (DEMO)", rev="manager", dur=150,
          pre=["S03"], ev="document"),
        t("S05", 10, "work", "Провести 3 первичных разговора с клиентами, наставник слушает",
          "3 разговора с фиксацией договорённостей", "Наставник подтвердил качество", rev="mentor", dur=180,
          pre=["S02"], ev="observation"),
        t("S06", 20, "work", "Оформить первую сделку по стандарту в учебной среде",
          "Сделка оформлена по стандарту", "Проверка руководителем по стандарту сделки", rev="manager", dur=240,
          pre=["S05"], ev="confirmation", crit="high"),
    ],
    "recruiter": [
        t("R01", 1, "work", "Изучить одну открытую демо-вакансию и составить 5 вопросов к нанимающему руководителю",
          "Список вопросов", "Вопросы покрывают задачи, требования и условия", rev="mentor", dur=90,
          ev="document"),
        t("R02", 2, "work", "Составить профиль вакансии по шаблону", "Профиль вакансии",
          "Наставник подтвердил полноту профиля", rev="mentor", dur=120, pre=["R01"], ev="document"),
        t("R03", 3, "work", "Подготовить план структурированного интервью", "План интервью с вопросами по компетенциям",
          "Вопросы привязаны к профилю вакансии", rev="mentor", dur=120, pre=["R02"], ev="document"),
        t("R04", 4, "work", "Учебное интервью-ролёвка с наставником", "Проведено учебное интервью",
          "Наставник дал обратную связь по чек-листу", rev="mentor", dur=60, pre=["R03"], ev="observation"),
        t("R05", 12, "work", "Провести первое интервью вместе с наставником", "Интервью и заполненная оценочная форма",
          "Форма заполнена по стандарту", rev="mentor", dur=90, pre=["R04"], ev="document"),
        t("R06", 25, "work", "Самостоятельно закрыть этап отбора по одной вакансии",
          "Шорт-лист кандидатов согласован", "Руководитель подтвердил шорт-лист", rev="manager", dur=240,
          pre=["R05"], ev="confirmation", crit="high"),
    ],
    "accountant": [
        t("A01", 1, "work", "Сверить 10 строк учебного банковского реестра", "Сверка с отметками расхождений",
          "Все расхождения найдены (учебный пример)", rev="mentor", dur=90, ev="document",
          res=["Учебный реестр (DEMO)"]),
        t("A02", 2, "work", "Провести учебную операцию по шаблону", "Учебная проводка", "Корреспонденция счетов верна",
          rev="mentor", dur=120, pre=["A01"], ev="confirmation"),
        t("A03", 4, "work", "Учебная сверка взаиморасчётов с контрагентом", "Акт сверки (учебный)",
          "Наставник подтвердил", rev="mentor", dur=150, pre=["A02"], ev="document"),
        t("A04", 15, "work", "Подготовить участок закрытия периода под контролем наставника",
          "Подготовленный участок", "Без ошибок по чек-листу закрытия (демо)", rev="mentor", dur=240, pre=["A03"],
          ev="confirmation"),
        t("A05", 28, "work", "Самостоятельно вести участок учёта одну неделю",
          "Участок без замечаний", "Руководитель подтвердил отсутствие критичных ошибок", rev="manager", dur=240,
          pre=["A04"], ev="confirmation", crit="high"),
    ],
    "department-head": [
        t("H01", 1, "work", "Изучить цели подразделения и сформулировать 3 вопроса к вышестоящему руководителю",
          "Три вопроса и первые наблюдения", "Вопросы обсуждены с руководителем", rev="manager", dur=90,
          ev="confirmation"),
        t("H02", 2, "network", "Встречи-знакомства с владельцами ключевых процессов (до 5)",
          "Список владельцев процессов и договорённостей", dur=150),
        t("H03", 3, "work", "Описать текущие процессы подразделения: что работает, что мешает",
          "Краткая карта процессов", "Согласовано с вышестоящим руководителем", rev="manager", dur=180,
          pre=["H01"], ev="document"),
        t("H04", 5, "work", "Согласовать управленческую задачу на первый месяц", "Задача с критериями и сроком",
          "Задача согласована", rev="manager", dur=60, pre=["H03"], ev="confirmation", crit="high"),
        t("H05", 14, "meeting", "Встречи 1:1 с каждым сотрудником команды", "Записи договорённостей", dur=240),
        t("H06", 28, "work", "Отчёт о ходе управленческой задачи", "Отчёт с результатами",
          "Руководитель подтвердил промежуточный результат", rev="manager", dur=90, pre=["H04"], ev="document"),
    ],
    "production-operator": [
        t("P01", 1, "safety", "Вводный инструктаж по охране труда", "Инструктаж пройден",
          "Отметка в журнале инструктажа", who="employee", rev="manager", dur=120, mand=True, crit="high",
          ev="confirmation", res=["Вводный инструктаж по охране труда (DEMO)"]),
        t("P02", 1, "safety", "Получение и проверка средств индивидуальной защиты", "СИЗ выданы и подобраны по размеру",
          "Подтверждение мастера", rev="manager", dur=30, mand=True, crit="high", pre=["P01"], ev="confirmation"),
        t("P03", 1, "work", "Ознакомительная операция под контролем мастера: подготовка рабочего места",
          "Рабочее место подготовлено по стандарту", "Мастер подтвердил", rev="manager", dur=60, pre=["P01", "P02"],
          ev="observation"),
        t("P04", 2, "safety", "Первичный инструктаж на рабочем месте", "Инструктаж пройден", "Отметка в журнале",
          rev="manager", dur=60, mand=True, crit="high", pre=["P01"], ev="confirmation"),
        t("P05", 3, "work", "Выполнение операции под контролем наставника", "Операции выполнены без нарушений",
          "Наставник подтвердил соблюдение технологии", rev="mentor", dur=240, pre=["P04"], ev="observation"),
        t("P06", 10, "safety", "Стажировка и проверка знаний: допуск к самостоятельной работе",
          "Допуск оформлен", "Решение мастера о допуске", rev="manager", dur=120, mand=True, crit="high",
          pre=["P05"], ev="confirmation"),
        t("P07", 15, "work", "Самостоятельная работа на операции после допуска", "Смены без нарушений",
          "Мастер подтвердил качество и безопасность", rev="manager", dur=240, pre=["P06"], ev="observation"),
    ],
    "it-specialist": [
        t("I01", 1, "work", "Настроить рабочее окружение и выполнить тестовую задачу в учебном репозитории",
          "Окружение работает, тестовая задача сдана", "Наставник проверил результат", rev="mentor", dur=120,
          ev="demo", res=["Регламент выдачи IT-доступов (DEMO)"]),
        t("I02", 2, "work", "Разобрать один учебный тикет с проверкой наставника", "Решение тикета",
          "Решение принято на ревью", rev="mentor", dur=120, pre=["I01"], ev="confirmation"),
        t("I03", 4, "work", "Решить 2 тикета низкой сложности", "Два закрытых тикета", "Приняты на ревью",
          rev="mentor", dur=240, pre=["I02"], ev="confirmation"),
        t("I04", 15, "work", "Самостоятельно закрыть 5 тикетов, ревью наставника", "5 закрытых тикетов",
          "Без возвратов по качеству (демо-норма)", rev="mentor", dur=240, pre=["I03"], ev="confirmation"),
        t("I05", 25, "work", "Выполнить первую задачу из бэклога команды", "Задача в работе продукта",
          "Руководитель подтвердил результат", rev="manager", dur=240, pre=["I04"], ev="confirmation", crit="high"),
    ],
}

PROFILES = {
    "sales-manager": dict(
        knowledge="Продукты NOVA Demo, стандарт сделки, скрипты разговоров.",
        competencies="Коммуникация с клиентом, работа с возражениями, планирование.",
        allowed_tasks="Учебные обращения, звонки с наставником, коммерческие предложения по справочнику.",
        metric_quantity="Демо: 10 квалифицированных лидов за месяц.",
        metric_quality="Сделки по стандарту без возврата.",
        metric_autonomy="Самостоятельные первичные разговоры с 3-й недели.",
        result_confirmation="Руководитель подтверждает сделку по стандарту.",
        criteria_30="Первая сделка по стандарту в учебной среде.", criteria_60="Самостоятельная работа с лидами.",
        criteria_90="Стабильный результат в течение месяца (демо-норма)."),
    "recruiter": dict(
        knowledge="Процесс подбора NOVA Demo, профили вакансий.", competencies="Интервьюирование, оценка компетенций.",
        allowed_tasks="Профили вакансий, учебные и совместные интервью.",
        metric_quantity="Демо: 1 закрытый этап отбора за месяц.", metric_quality="Шорт-лист согласован без возврата.",
        metric_autonomy="Самостоятельные интервью с 3-й недели.", criteria_30="Профиль вакансии и первое интервью.",
        criteria_60="Самостоятельное ведение вакансии.", criteria_90="Закрытая вакансия (демо-норма)."),
    "accountant": dict(
        knowledge="Учётная политика (DEMO), план счетов.", competencies="Точность, сверка, соблюдение сроков.",
        allowed_tasks="Учебные операции и сверки, участок под контролем.",
        metric_quality="Без критичных ошибок на участке.", metric_autonomy="Самостоятельный участок с 5-й недели.",
        criteria_30="Учебные операции без ошибок.", criteria_60="Участок закрытия под контролем.",
        criteria_90="Самостоятельный участок (демо-норма)."),
    "department-head": dict(
        knowledge="Цели и процессы подразделения.", competencies="Управление командой, приоритизация.",
        allowed_tasks="Анализ процессов, управленческая задача, встречи 1:1.",
        result_confirmation="Вышестоящий руководитель подтверждает управленческую задачу.",
        criteria_30="Согласованная управленческая задача.", criteria_60="Промежуточный результат задачи.",
        criteria_90="Задача выполнена, команда работает по договорённостям."),
    "production-operator": dict(
        knowledge="Технология операции, правила охраны труда.", competencies="Соблюдение технологии и безопасности.",
        allowed_tasks="Только после инструктажей; работа под контролем до допуска.",
        metric_quality="Без нарушений технологии и безопасности.",
        metric_autonomy="Самостоятельно — только после допуска.",
        clearances="Вводный инструктаж, СИЗ, первичный инструктаж на рабочем месте, стажировка и допуск.",
        criteria_30="Допуск к самостоятельной работе.", criteria_60="Стабильная работа без нарушений.",
        criteria_90="Устойчивый результат смены (демо-норма)."),
    "it-specialist": dict(
        knowledge="Инфраструктура и процессы IT-отдела (DEMO).", competencies="Решение тикетов, код-ревью.",
        allowed_tasks="Учебные и низкоприоритетные тикеты, задачи бэклога под ревью.",
        metric_quantity="Демо: 5 тикетов в неделю к концу месяца.", metric_quality="Без возвратов по качеству.",
        criteria_30="5 закрытых тикетов с ревью.", criteria_60="Задачи бэклога команды.",
        criteria_90="Самостоятельная работа в продукте (демо-норма)."),
}


def template_tasks(job_code):
    """Новая копия задач шаблона (общие данные модуля не изменяются вызывающим кодом)."""
    tasks = copy.deepcopy(common_day1() + ROLE_TASKS[job_code] + common_checkpoints())
    if job_code == "production-operator":
        for task in tasks:  # всё общее содержание первого дня — после вводного инструктажа
            if task["task_id"] in ("C02", "C03"):
                task["prerequisites"] = ["P01"]
    return tasks


def _approver(job, fallback):
    head = job.department.head if job.department else None
    return head.user if head and head.user_id else fallback


def seed_plans(org, people):
    hr_user = people["hr"].user
    created = {"profiles": 0, "templates": 0, "plans": 0}
    now = timezone.now()
    for code in ROLE_TASKS:
        job = JobProfile.objects.get(org=org, code=code)
        if not RoleSuccessProfile.objects.filter(job_profile=job).exists():
            RoleSuccessProfile.objects.create(org=org, job_profile=job, status=VersionStatus.APPROVED,
                                              created_by=hr_user, approved_by=_approver(job, hr_user),
                                              approved_at=now, **PROFILES[code])
            created["profiles"] += 1
        template, made = PlanTemplate.objects.get_or_create(
            org=org, code=f"tpl-{code}", defaults={"job_profile": job, "title": f"План адаптации: {job.title} (DEMO)",
                                                   "is_demo": True})
        if made:
            tasks, issues = schema.validate(template_tasks(code), 90, safety_required=job.safety_clearance_required)
            assert not schema.has_errors(issues), (code, [i.message for i in issues if i.level == "error"])
            PlanTemplateVersion.objects.create(template=template, number=1, status=VersionStatus.APPROVED,
                                               duration_days=90, tasks=tasks, created_by=hr_user,
                                               approved_by=hr_user, approved_at=now, note="Демо-шаблон NOVA Demo")
            created["templates"] += 1
    created["plans"] = _seed_individual(org, people)
    return created


def _seed_individual(org, people):
    """Касымов (вышел): план утверждён и активен; Ковалёва (подготовка): план на согласовании."""
    count = 0
    hr_user = people["hr"].user
    newbie = EmploymentEpisode.objects.filter(org=org, employee=people["newbie_sales"]).first()
    if newbie and not hasattr(newbie, "plan"):
        plan, _created = services.get_or_create_plan(newbie, hr_user)
        services.create_from_template(plan, PlanTemplate.objects.get(org=org, code="tpl-sales-manager"), hr_user)
        plan.refresh_from_db()
        services.submit(plan, hr_user, plan.lock_version)
        plan.refresh_from_db()
        services.approve(plan, people["manager_sales"].user, plan.current_version.number, plan.lock_version,
                         comment="Демо: утверждено руководителем")
        plan.refresh_from_db()
        today = clock.today(org)
        for task in plan.tasks.filter(due_date__lt=today):
            services.set_task_status(task, PlanTask.Status.DONE, newbie.employee.user)
            PlanTask.objects.filter(pk=task.pk).update(completed_at=task.due_date)  # выполнено в срок
        moved = plan.tasks.filter(task_id="S03").first()
        if moved and moved.due_date >= today - dt.timedelta(days=1):
            services.move_task(moved, shift_working_days(org, moved.due_date, 2), people["manager_sales"].user,
                               "Демо: учебные лиды выдаются позже")
        count += 1
    from apps.preboarding.models import PreboardingCase

    case = PreboardingCase.objects.filter(org=org, personal_email="daria.k@example.com").first()
    if case and not hasattr(case.episode, "plan"):
        plan, _created = services.get_or_create_plan(case.episode, hr_user)
        services.create_from_template(plan, PlanTemplate.objects.get(org=org, code="tpl-sales-manager"), hr_user)
        plan.refresh_from_db()
        services.submit(plan, hr_user, plan.lock_version)
        count += 1
    return count
