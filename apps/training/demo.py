"""Демо этапа 07: рубрики (продажи — по SPEC §11), кейсы для шести должностей, диалоговая тренировка.

Рубрики утверждены HR (демо), у общей рубрики есть черновик v2 для примера утверждения. Тексты кейсов:
RU утверждён, KK/EN — черновые переводы. Seed не вызывает ИИ. Идемпотентно.
"""
from django.utils import timezone

from apps.directory.models import JobProfile
from apps.learning.models import LearningModule

from .models import Rubric, RubricVersion, Scenario

TR = {"ru": "approved", "kk": "draft", "en": "draft"}


def T(ru, kk, en):
    return {"ru": ru, "kk": kk, "en": en}


def lv(*texts):
    return {str(i): t for i, t in enumerate(texts)}


SALES = [
    {"key": "needs", "title": "Выявление потребностей", "weight": 1,
     "description": "Задаёт вопросы о задаче клиента, объёме, сроках, а не сразу предлагает цену.",
     "levels": lv("Не выясняет потребности", "Один общий вопрос", "Несколько вопросов без уточнений",
                  "Выясняет задачу, объём и сроки", "Выясняет и подтверждает понимание клиенту")},
    {"key": "product", "title": "Точность по продукту", "weight": 1,
     "description": "Условия и характеристики — только из справочника продуктов (DEMO), без выдуманных обещаний.",
     "levels": lv("Обещает несуществующее", "Неточности", "В целом верно", "Верно и по справочнику",
                  "Верно, со ссылкой на справочник и ограничения")},
    {"key": "argument", "title": "Аргументация", "weight": 1,
     "description": "Связывает предложение с потребностью клиента.",
     "levels": lv("Нет аргументов", "Общие слова", "Аргументы без связи с задачей", "Аргументы по задаче клиента",
                  "Аргументы по задаче с выгодой и примером")},
    {"key": "objections", "title": "Работа с возражениями", "weight": 1,
     "description": "Слышит возражение (цена, сроки), уточняет, предлагает допустимые варианты.",
     "levels": lv("Игнорирует/спорит", "Уступает без условий", "Отвечает шаблонно", "Уточняет и предлагает вариант",
                  "Уточняет, предлагает варианты в рамках правил")},
    {"key": "next_step", "title": "Следующий шаг и правила", "weight": 1,
     "description": "Договаривается о конкретном следующем шаге; скидки сверх лимита — только через руководителя.",
     "levels": lv("Нет следующего шага / нарушает правила", "Размытый шаг", "Шаг без срока",
                  "Конкретный шаг и срок", "Шаг, срок и соблюдение правил согласования")},
]
SALES_EXAMPLES = [
    {"label": "хороший ответ", "answer": "Уточню объём и сроки поставки, предложу до 10% по справочнику, а скидку "
     "больше согласую с руководителем и перезвоню завтра до 12:00.",
     "expected": {"needs": 3, "product": 4, "argument": 2, "objections": 3, "next_step": 4}},
    {"label": "неполный ответ (оборван)", "answer": "Сначала спрошу, для чего клиенту товар и",
     "expected": {"needs": None, "product": None, "argument": None, "objections": None, "next_step": None}},
]
GENERAL = [
    {"key": "understanding", "title": "Понимание ситуации", "weight": 1,
     "description": "Правильно определяет, в чём проблема и что важно.",
     "levels": lv("Не понимает", "Частично", "В целом", "Точно", "Точно, с учётом рисков")},
    {"key": "actions", "title": "Порядок действий", "weight": 1,
     "description": "Предлагает последовательные и выполнимые шаги.",
     "levels": lv("Нет шагов", "Хаотично", "Основные шаги", "Последовательно", "Последовательно и с проверкой")},
    {"key": "rules", "title": "Соблюдение правил", "weight": 2,
     "description": "Действует по регламентам и правилам безопасности, не обходит допуски.",
     "levels": lv("Нарушает", "Риск нарушения", "Частично соблюдает", "Соблюдает", "Соблюдает и объясняет зачем")},
    {"key": "communication", "title": "Коммуникация", "weight": 1,
     "description": "Сообщает нужным людям вовремя и понятно.",
     "levels": lv("Никому", "Поздно/не тем", "Частично", "Вовремя и тем, кому нужно", "Вовремя, ясно, с итогом")},
]


VOICE = [
    {"key": "accuracy", "title": "Точность", "weight": 1, "description": "Факты и условия верные, без выдуманного.",
     "levels": lv("Ошибки/выдумки", "Неточности", "В целом верно", "Верно", "Верно и с оговорками где нужно")},
    {"key": "clarity", "title": "Ясность", "weight": 1,
     "description": "Говорит понятно, без лишнего, проверяет понимание.",
     "levels": lv("Непонятно", "Сбивчиво", "Понятно частично", "Понятно", "Понятно и сверяет понимание")},
    {"key": "structure", "title": "Структура", "weight": 1,
     "description": "Разговор идёт по шагам: цель, вопросы, решение.",
     "levels": lv("Хаотично", "Слабая", "Есть основные шаги", "Последовательно", "Последовательно и с итогом")},
    {"key": "needs", "title": "Выявление потребностей", "weight": 1, "description": "Задаёт уточняющие вопросы.",
     "levels": lv("Нет вопросов", "Один общий", "Несколько", "Уточняет главное", "Уточняет и подтверждает")},
    {"key": "argument", "title": "Аргументация", "weight": 1, "description": "Доводы связаны с задачей собеседника.",
     "levels": lv("Нет доводов", "Общие слова", "Доводы без связи", "По задаче", "По задаче с примером")},
    {"key": "objections", "title": "Возражения", "weight": 1,
     "description": "Слышит возражение, уточняет, отвечает в рамках правил.",
     "levels": lv("Спорит/игнорирует", "Уступает без условий", "Шаблонно",
                  "Уточняет и отвечает", "Уточняет, варианты в рамках правил")},
    {"key": "next_step", "title": "Следующий шаг", "weight": 1,
     "description": "Договаривается о конкретном шаге и сроке.",
     "levels": lv("Нет", "Размыто", "Шаг без срока", "Шаг и срок", "Шаг, срок и подтверждение")},
]

VOICE_CASES = [
    ("voice-sales-price", ["sales-manager"], T("Голос: возражение о цене", "Дауыс: баға туралы қарсылық",
                                                "Voice: price objection"),
     "Покупатель кафе считает предложение дорогим и хочет уйти к конкуренту. Помогите ему решить, не нарушая "
     "правил скидок (до 10 %, больше — через руководителя).",
     "Айгерим, владелица кафе. Говорит, что у конкурента дешевле на 20 %. Готова остаться, если поймёт выгоду."),
    ("voice-sales-product", ["sales-manager"], T("Голос: подбор продукта", "Дауыс: өнімді таңдау",
                                                  "Voice: choosing a product"),
     "Клиент не знает, какой набор кухонных товаров выбрать для открытия столовой на 40 мест.",
     "Ербол, открывает столовую через месяц. Сомневается, путается в ассортименте, ценит конкретику."),
    ("voice-sales-complaint", ["sales-manager"], T("Голос: жалоба клиента", "Дауыс: клиенттің шағымы",
                                                    "Voice: customer complaint"),
     "Клиент недоволен: поставку задержали на 3 дня. Разберитесь и договоритесь о решении.",
     "Марат, закупщик сети кафе. Раздражён задержкой, ждёт извинений и конкретного решения."),
    ("voice-recruiter-interview", ["recruiter"], T("Голос: интервью с кандидатом", "Дауыс: үміткермен сұхбат",
                                                    "Voice: candidate interview"),
     "Проведите короткое структурированное интервью с кандидатом на должность менеджера по продажам (данные "
     "вымышленные).", "Кандидат Дана, 3 года в продажах, отвечает подробно, иногда уходит от вопроса."),
    ("voice-head-feedback", ["department-head"], T("Голос: обратная связь сотруднику",
                                                    "Дауыс: қызметкерге кері байланыс",
                                                    "Voice: feedback to an employee"),
     "Дайте обратную связь сотруднику, который второй раз сорвал срок отчёта, и договоритесь о плане.",
     "Сотрудник Асель, обычно аккуратна, сейчас перегружена, сначала оправдывается."),
    ("voice-it-request", ["it-specialist"], T("Голос: запрос внутреннего клиента", "Дауыс: ішкі клиенттің сұрауы",
                                               "Voice: internal customer request"),
     "Сотрудник бухгалтерии просит срочно дать доступ к системе без заявки. Помогите в рамках правил.",
     "Гульнара из бухгалтерии, спешит закрыть период, настаивает и ссылается на руководителя."),
]




CASES = [
    ("sales-discount", "written", ["sales-manager"], "sales", "sales-deal",
     T("Клиент просит скидку 30 %", "Клиент 30 % жеңілдік сұрайды", "A customer asks for 30% off"),
     T("Постоянный клиент в конце месяца хочет крупный заказ и просит скидку 30 %. По справочнику (DEMO) "
       "менеджер может дать до 10 %. Опишите, как вы проведёте разговор: что спросите, что предложите и о чём "
       "договоритесь.",
       "Тұрақты клиент ай соңында ірі тапсырыс бергісі келеді және 30 % жеңілдік сұрайды. Анықтамалық (DEMO) "
       "бойынша менеджер 10 %-ға дейін бере алады. Әңгімені қалай жүргізетініңізді сипаттаңыз.",
       "A regular customer wants a large order at month end and asks for 30% off. Per the catalogue (DEMO) a "
       "manager may give up to 10%. Describe how you will run the conversation."), ""),
    ("sales-first-call", "dialog", ["sales-manager"], "sales", "sales-deal",
     T("Тренировка: первый звонок клиенту", "Жаттығу: клиентке алғашқы қоңырау", "Training: first customer call"),
     T("Вы звоните клиенту, который оставил заявку на сайте: интересуется товарами для кухни для небольшого кафе.",
       "Сіз сайтта өтінім қалдырған клиентке қоңырау шаласыз: шағын кафеге ас үй тауарлары қажет.",
       "You call a customer who left a request on the website: kitchen goods for a small cafe."),
     "Айгерим, владелица небольшого кафе. Занята, говорит коротко. Бюджет ограничен, боится сорвать сроки "
     "открытия через 3 недели. Сначала сомневается в цене, но готова к встрече, если поймёт выгоду."),
    ("recruiter-late", "written", ["recruiter"], "general", None,
     T("Кандидат опаздывает на интервью", "Үміткер сұхбатқа кешігеді", "A candidate is late for an interview"),
     T("Кандидат пишет, что опоздает на 40 минут, а нанимающий руководитель свободен только 30 минут. Ваши действия?",
       "Үміткер 40 минутқа кешігетінін жазады, ал басшы тек 30 минут бос. Әрекеттеріңіз?",
       "The candidate will be 40 minutes late; the hiring manager has only 30 minutes free. What do you do?"), ""),
    ("accountant-mismatch", "written", ["accountant"], "general", None,
     T("Расхождение в акте сверки", "Салыстыру актісіндегі сәйкессіздік", "A mismatch in a reconciliation"),
     T("Контрагент прислал акт сверки, сальдо расходится на 12 000 ₸, закрытие периода завтра. Ваши действия?",
       "Контрагент салыстыру актісін жіберді, сальдо 12 000 ₸-ға сәйкес келмейді, кезең ертең жабылады.",
       "A counterparty's statement differs by 12,000 ₸; the period closes tomorrow. What do you do?"), ""),
    ("head-missed-deadline", "written", ["department-head"], "general", None,
     T("Срыв срока в команде", "Командадағы мерзімнің бұзылуы", "A missed deadline in the team"),
     T("Сотрудник второй раз сорвал срок отчёта для смежного отдела. Как вы поступите?",
       "Қызметкер аралас бөлімге есеп мерзімін екінші рет бұзды. Не істейсіз?",
       "An employee missed a report deadline for another department for the second time. What do you do?"), ""),
    ("production-noise", "written", ["production-operator"], "general", "production-safety",
     T("Посторонний шум станка", "Станоктың бөгде шуы", "An odd machine noise"),
     T("Во время смены станок начал издавать посторонний шум, план выпуска горит. Ваши действия?",
       "Ауысым кезінде станок бөгде шу шығара бастады, өндіріс жоспары кешігіп жатыр. Әрекеттеріңіз?",
       "During a shift the machine starts making an odd noise and the output plan is at risk. What do you do?"), ""),
    ("it-urgent-ticket", "written", ["it-specialist"], "general", "it-tickets",
     T("Срочный тикет от руководителя", "Басшыдан шұғыл тикет", "An urgent ticket from a manager"),
     T("Руководитель другого отдела просит срочно дать доступ к системе без заявки. Ваши действия?",
       "Басқа бөлімнің басшысы өтінімсіз жүйеге шұғыл рұқсат беруді сұрайды. Әрекеттеріңіз?",
       "Another department's head asks for urgent system access without a ticket. What do you do?"), ""),
]


def seed_training(org, people):
    hr_user = people["hr"].user
    now = timezone.now()
    rubrics = {}
    for code, title, criteria, examples in (("sales", "Кейс продаж (SPEC §11)", SALES, SALES_EXAMPLES),
                                            ("general", "Рабочая ситуация", GENERAL, [])):
        rubric, made = Rubric.objects.get_or_create(org=org, code=code, defaults={"title": title})
        if made:
            RubricVersion.objects.create(rubric=rubric, number=1, status=RubricVersion.Status.APPROVED,
                                         criteria=criteria, examples=examples, approved_by=hr_user, approved_at=now)
        rubrics[code] = rubric
    voice_rubric, made = Rubric.objects.get_or_create(org=org, code="voice", defaults={"title": "Голосовой разговор"})
    if made:
        RubricVersion.objects.create(rubric=voice_rubric, number=1, status=RubricVersion.Status.APPROVED,
                                     criteria=VOICE, approved_by=hr_user, approved_at=now)
    for code, jobs, title, task, persona in VOICE_CASES:
        if Scenario.objects.filter(org=org, code=code).exists():
            continue
        content = {lang: {"title": title[lang], "task": task, "persona": persona} for lang in ("ru", "kk", "en")}
        s = Scenario.objects.create(org=org, code=code, mode=Scenario.Mode.VOICE, rubric=voice_rubric,
                                    content=content, translations=dict(TR), is_demo=True)
        s.job_profiles.set(JobProfile.objects.filter(org=org, code__in=jobs))
    general = rubrics["general"]
    if not general.versions.filter(number=2).exists():
        criteria = [dict(c) for c in GENERAL]
        criteria[3] = {**criteria[3], "weight": 2}
        RubricVersion.objects.create(rubric=general, number=2, criteria=criteria, pass_percent=75)
    created = 0
    for code, mode, jobs, rubric_code, remedial, title, task, persona in CASES:
        if Scenario.objects.filter(org=org, code=code).exists():
            continue
        content = {lang: {"title": title[lang], "task": task[lang], "persona": persona} for lang in ("ru", "kk", "en")}
        s = Scenario.objects.create(org=org, code=code, mode=mode, rubric=rubrics[rubric_code], content=content,
                                    translations=dict(TR), is_demo=True,
                                    remedial_module=LearningModule.objects.filter(org=org, code=remedial).first()
                                    if remedial else None)
        s.job_profiles.set(JobProfile.objects.filter(org=org, code__in=jobs))
        created += 1
    return created
