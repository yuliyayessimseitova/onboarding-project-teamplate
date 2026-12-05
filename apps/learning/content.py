"""Учебное содержание NOVA Demo для шести должностей (этап 05). Всё вымышлено, нормы демонстрационные.

Каждый текст — тройка (ru, kk, en). Русский — утверждённый оригинал; казахский и английский — черновые
переводы Claude, в версии помечены как «draft» и показываются с предупреждением.
Структура шагов и ключи ответов одинаковы для всех языков; ключи в браузер не передаются.
"""
LANGS = ("ru", "kk", "en")


def T(ru, kk, en):
    return {"ru": ru, "kk": kk, "en": en}


def video(key, title):
    return {"key": key, "type": "video", "title": title, "src": "learning/welcome", "minutes": 1}


def text(key, title, *paragraphs, minutes=5):
    return {"key": key, "type": "text", "title": title, "body": list(paragraphs), "minutes": minutes}


def q(key, question, options, answer, explain=None):
    """options: список троек T(); answer — номер верного варианта (с 1)."""
    return {"key": key, "text": question, "options": [{"key": str(i + 1), "text": o} for i, o in enumerate(options)],
            "answer": str(answer), "explain": explain}


def quiz(key, title, *questions, pass_score=80, attempts=3, kind="quiz", scenario=None):
    step = {"key": key, "type": kind, "title": title, "questions": list(questions), "pass_score": pass_score,
            "max_attempts": attempts, "minutes": 5}
    if scenario:
        step["scenario"] = scenario
    return step


def practice(key, title, task, criteria, reviewer="mentor"):
    return {"key": key, "type": "practice", "title": title, "task": task, "criteria": criteria, "reviewer": reviewer,
            "minutes": 30}


MODULES = [
    dict(code="company", order=10, xp=20, jobs=[], mandatory=False, waivable=True,
         title=T("Компания NOVA Demo", "NOVA Demo компаниясы", "NOVA Demo company"),
         summary=T("Кто мы, что производим и как устроена работа.", "Біз кімбіз, не шығарамыз және жұмыс қалай "
                   "ұйымдастырылған.", "Who we are, what we make and how work is organised."),
         steps=[
             video("v1", T("Видео: добро пожаловать", "Бейне: қош келдіңіз", "Video: welcome")),
             text("t1", T("Миссия и продукты", "Миссия және өнімдер", "Mission and products"),
                  T("NOVA Demo — вымышленная компания: производит и продаёт товары для дома.",
                    "NOVA Demo — ойдан шығарылған компания: үйге арналған тауарлар шығарып, сатады.",
                    "NOVA Demo is a fictional company that makes and sells household goods."),
                  T("Наша миссия — делать удобные вещи для дома и честно говорить с клиентом.",
                    "Біздің миссиямыз — үйге ыңғайлы заттар жасау және клиентпен адал сөйлесу.",
                    "Our mission is to make convenient home products and be honest with customers."),
                  T("Подразделения: продажи, подбор и HR, бухгалтерия, производственный участок, IT.",
                    "Бөлімшелер: сату, іріктеу және HR, бухгалтерия, өндірістік учаске, IT.",
                    "Departments: sales, recruiting and HR, accounting, production site, IT.")),
             quiz("q1", T("Проверка: о компании", "Тексеру: компания туралы", "Check: about the company"),
                  q("a", T("Чем занимается NOVA Demo?", "NOVA Demo немен айналысады?", "What does NOVA Demo do?"),
                    [T("Производит и продаёт товары для дома", "Үйге арналған тауарлар шығарып, сатады",
                       "Makes and sells household goods"),
                     T("Оказывает банковские услуги", "Банк қызметтерін көрсетеді", "Provides banking services"),
                     T("Строит дороги", "Жол салады", "Builds roads")], 1),
                  q("b", T("Есть ли в компании производственный участок?", "Компанияда өндірістік учаске бар ма?",
                           "Does the company have a production site?"),
                    [T("Нет", "Жоқ", "No"), T("Да", "Иә", "Yes")], 2),
                  q("c", T("Что входит в миссию?", "Миссияға не кіреді?", "What is part of the mission?"),
                    [T("Скрывать недостатки товара", "Тауардың кемшіліктерін жасыру", "Hide product flaws"),
                     T("Честно говорить с клиентом", "Клиентпен адал сөйлесу", "Be honest with customers"),
                     T("Продавать любой ценой", "Кез келген жолмен сату", "Sell at any cost")], 2),
                  pass_score=60)]),
    dict(code="infosec", order=20, xp=30, jobs=[], mandatory=True, waivable=False, remedial="infosec-refresher",
         title=T("Информационная безопасность (обязательно)", "Ақпараттық қауіпсіздік (міндетті)",
                 "Information security (mandatory)"),
         summary=T("Пароли, фишинг, персональные данные.", "Құпиясөздер, фишинг, дербес деректер.",
                   "Passwords, phishing, personal data."),
         steps=[
             text("t1", T("Три правила", "Үш ереже", "Three rules"),
                  T("1. Пароль не передаётся никому, даже руководителю и IT.",
                    "1. Құпиясөз ешкімге берілмейді, тіпті басшыға да, IT-ға да.",
                    "1. Never share your password, not even with your manager or IT."),
                  T("2. Письмо со срочной просьбой перейти по ссылке и ввести пароль — признак фишинга.",
                    "2. Сілтемеге өтіп, құпиясөз енгізу туралы шұғыл өтініші бар хат — фишинг белгісі.",
                    "2. An urgent email asking you to click a link and enter a password is a sign of phishing."),
                  T("3. Персональные данные клиентов и коллег — только в рабочих системах.",
                    "3. Клиенттер мен әріптестердің дербес деректері — тек жұмыс жүйелерінде.",
                    "3. Customer and colleague personal data stays in work systems only.")),
             quiz("q1", T("Тест по безопасности", "Қауіпсіздік бойынша тест", "Security test"),
                  q("a", T("IT просит прислать пароль в чат. Что делать?", "IT чатқа құпиясөз жіберуді сұрайды. Не "
                           "істеу керек?", "IT asks you to send your password in chat. What do you do?"),
                    [T("Прислать", "Жіберу", "Send it"), T("Отказать и сообщить в IT по официальному каналу",
                                                           "Бас тартып, IT-ға ресми арна арқылы хабарлау",
                                                           "Refuse and report via the official channel")], 2),
                  q("b", T("Признак фишинга:", "Фишинг белгісі:", "A sign of phishing:"),
                    [T("Письмо от коллеги с повесткой встречи", "Әріптестен кездесу күн тәртібі бар хат",
                       "A colleague's meeting agenda"),
                     T("Срочная просьба ввести пароль по ссылке", "Сілтеме арқылы құпиясөз енгізу туралы шұғыл "
                       "өтініш", "An urgent request to enter a password via a link")], 2),
                  q("c", T("Где хранить данные клиентов?", "Клиент деректерін қайда сақтау керек?",
                           "Where do customer data belong?"),
                    [T("В личной почте", "Жеке поштада", "In personal email"),
                     T("Только в рабочих системах", "Тек жұмыс жүйелерінде", "Only in work systems")], 2),
                  pass_score=100)]),
    dict(code="infosec-refresher", order=21, xp=10, jobs=[], mandatory=False, waivable=True, remedial_only=True,
         title=T("Микроурок: как распознать фишинг", "Микросабақ: фишингті қалай тануға болады",
                 "Micro-lesson: spotting phishing"),
         summary=T("Дополнительный материал после несданного теста.", "Тесттен өтпегеннен кейінгі қосымша "
                   "материал.", "Extra material after a failed test."),
         steps=[
             text("t1", T("Пять признаков", "Бес белгі", "Five signs"),
                  T("Срочность, просьба пароля, незнакомый адрес, ошибки в тексте, вложение «счёт» без причины.",
                    "Шұғылдық, құпиясөз сұрау, бейтаныс мекенжай, мәтіндегі қателер, себепсіз «шот» тіркемесі.",
                    "Urgency, a password request, an unknown sender, typos, an unexpected “invoice” attachment.")),
             quiz("q1", T("Короткая проверка", "Қысқа тексеру", "Quick check"),
                  q("a", T("Сколько признаков фишинга нужно, чтобы насторожиться?", "Сақтану үшін фишингтің қанша "
                           "белгісі керек?", "How many phishing signs should make you cautious?"),
                    [T("Достаточно одного", "Біреуі жеткілікті", "One is enough"),
                     T("Не меньше пяти", "Кемінде бесеу", "At least five")], 1), pass_score=100)]),
    dict(code="sales-deal", order=30, xp=40, jobs=["sales-manager"], mandatory=False, waivable=True,
         title=T("Стандарт сделки", "Мәміле стандарты", "Deal standard"),
         summary=T("Этапы сделки и первый разговор с клиентом.", "Мәміле кезеңдері және клиентпен алғашқы "
                   "әңгіме.", "Deal stages and the first customer conversation."),
         steps=[
             text("t1", T("Этапы сделки", "Мәміле кезеңдері", "Deal stages"),
                  T("Квалификация → потребность → предложение → согласование → оформление.",
                    "Біліктілік → қажеттілік → ұсыныс → келісу → рәсімдеу.",
                    "Qualification → need → offer → agreement → paperwork."),
                  T("Цены и условия — только из справочника продуктов (DEMO).",
                    "Бағалар мен шарттар — тек өнімдер анықтамалығынан (DEMO).",
                    "Prices and terms come only from the product catalogue (DEMO).")),
             quiz("c1", T("Кейс: клиент просит скидку", "Кейс: клиент жеңілдік сұрайды", "Case: a discount request"),
                  q("a", T("Клиент просит скидку 30 %, в справочнике максимум 10 %. Ваш ответ?",
                           "Клиент 30 % жеңілдік сұрайды, анықтамалықта ең көбі 10 %. Сіздің жауабыңыз?",
                           "The customer asks for 30% off; the catalogue allows 10% max. Your answer?"),
                    [T("Пообещать 30 %", "30 % уәде беру", "Promise 30%"),
                     T("Предложить до 10 % и уточнить у руководителя исключение",
                       "10 %-ға дейін ұсынып, басшыдан ерекшелікті нақтылау",
                       "Offer up to 10% and ask the manager about an exception")], 2,
                    explain=T("Условия вне справочника согласует руководитель.",
                              "Анықтамалықтан тыс шарттарды басшы келіседі.",
                              "Terms outside the catalogue need the manager's approval.")),
                  kind="case", pass_score=100, attempts=3,
                  scenario=T("Постоянный клиент звонит в конце месяца и хочет крупный заказ.",
                             "Тұрақты клиент ай соңында қоңырау шалып, ірі тапсырыс бергісі келеді.",
                             "A regular customer calls at month end wanting a large order.")),
             practice("p1", T("Практика: учебный звонок", "Практика: оқу қоңырауы", "Practice: training call"),
                      T("Проведите учебный звонок с наставником и опишите, как прошли этапы сделки.",
                        "Тәлімгермен оқу қоңырауын жүргізіп, мәміле кезеңдері қалай өткенін сипаттаңыз.",
                        "Hold a training call with your mentor and describe how the deal stages went."),
                      T("Все этапы названы, условия из справочника.", "Барлық кезеңдер аталған, шарттар "
                        "анықтамалықтан.", "All stages covered, terms from the catalogue."))]),
    dict(code="recruiting-interview", order=30, xp=40, jobs=["recruiter"], mandatory=False, waivable=True,
         title=T("Структурированное интервью", "Құрылымдалған сұхбат", "Structured interview"),
         summary=T("Вопросы по компетенциям и честная оценка.", "Құзыреттер бойынша сұрақтар және әділ бағалау.",
                   "Competency questions and fair assessment."),
         steps=[
             text("t1", T("Принципы", "Қағидалар", "Principles"),
                  T("Одинаковые вопросы для всех кандидатов, оценка по заранее заданной шкале.",
                    "Барлық үміткерлерге бірдей сұрақтар, алдын ала берілген шкала бойынша бағалау.",
                    "Same questions for every candidate, scoring on a predefined scale."),
                  T("Не задаём вопросов о семье, здоровье, религии.", "Отбасы, денсаулық, дін туралы сұрамаймыз.",
                    "No questions about family, health or religion.")),
             quiz("c1", T("Кейс: вопрос на интервью", "Кейс: сұхбаттағы сұрақ", "Case: an interview question"),
                  q("a", T("Какой вопрос допустим?", "Қай сұрақ рұқсат етілген?", "Which question is acceptable?"),
                    [T("Планируете ли вы детей?", "Балалы болуды жоспарлайсыз ба?", "Are you planning children?"),
                     T("Расскажите о случае, когда вы закрыли сложную вакансию",
                       "Күрделі бос орынды жапқан жағдай туралы айтыңыз",
                       "Tell me about a time you filled a hard vacancy")], 2,
                    explain=T("Вопросы о личной жизни недопустимы.", "Жеке өмір туралы сұрақтарға жол берілмейді.",
                              "Personal-life questions are not acceptable.")),
                  kind="case", pass_score=100),
             practice("p1", T("Практика: план интервью", "Практика: сұхбат жоспары", "Practice: interview plan"),
                      T("Составьте 5 вопросов по компетенциям для демо-вакансии.", "Демо-бос орынға құзыреттер "
                        "бойынша 5 сұрақ құрастырыңыз.", "Write 5 competency questions for a demo vacancy."),
                      T("Вопросы проверяют компетенции и не касаются личной жизни.", "Сұрақтар құзыреттерді "
                        "тексереді және жеке өмірге қатысты емес.", "Questions test competencies, nothing "
                        "personal."))]),
    dict(code="accounting-reconciliation", order=30, xp=40, jobs=["accountant"], mandatory=False, waivable=True,
         title=T("Сверка взаиморасчётов", "Өзара есеп айырысуды салыстыру", "Account reconciliation"),
         summary=T("Учебная сверка и типичные расхождения.", "Оқу салыстыруы және типтік сәйкессіздіктер.",
                   "A training reconciliation and typical mismatches."),
         steps=[
             text("t1", T("Как сверять", "Қалай салыстыру керек", "How to reconcile"),
                  T("Сравните сальдо, затем каждую операцию по дате и сумме.", "Сальдоны, содан кейін әр "
                    "операцияны күні мен сомасы бойынша салыстырыңыз.", "Compare balances, then each entry by date "
                    "and amount."),
                  T("Расхождение фиксируйте, не исправляйте молча.", "Сәйкессіздікті тіркеңіз, үнсіз түзетпеңіз.",
                    "Record a mismatch; never fix it silently.")),
             quiz("q1", T("Тест: сверка", "Тест: салыстыру", "Test: reconciliation"),
                  q("a", T("Нашли расхождение 100 ₸. Что делать?", "100 ₸ сәйкессіздік таптыңыз. Не істеу керек?",
                           "You found a 100 ₸ mismatch. What do you do?"),
                    [T("Исправить сумму без записи", "Сомасын жазбасыз түзету", "Fix the amount unrecorded"),
                     T("Зафиксировать и выяснить причину", "Тіркеп, себебін анықтау", "Record it and find the cause")],
                    2),
                  q("b", T("С чего начинают сверку?", "Салыстыру неден басталады?", "Where does reconciliation start?"),
                    [T("Со сравнения сальдо", "Сальдоны салыстырудан", "Comparing balances"),
                     T("С печати акта", "Актіні басып шығарудан", "Printing the statement")], 1)),
             practice("p1", T("Практика: учебная сверка", "Практика: оқу салыстыруы", "Practice: training "
                              "reconciliation"),
                      T("Сверьте учебный реестр и опишите найденные расхождения.", "Оқу тізілімін салыстырып, "
                        "табылған сәйкессіздіктерді сипаттаңыз.", "Reconcile the training register and describe the "
                        "mismatches."),
                      T("Все расхождения найдены и описаны.", "Барлық сәйкессіздіктер табылып, сипатталды.",
                        "All mismatches found and described."))]),
    dict(code="head-management", order=30, xp=40, jobs=["department-head"], mandatory=False, waivable=True,
         title=T("Управленческий цикл", "Басқару циклі", "Management cycle"),
         summary=T("Цели, договорённости, обратная связь.", "Мақсаттар, келісімдер, кері байланыс.",
                   "Goals, agreements, feedback."),
         steps=[
             text("t1", T("Цикл", "Цикл", "The cycle"),
                  T("Цель → договорённость с исполнителем → контрольная точка → обратная связь.",
                    "Мақсат → орындаушымен келісім → бақылау нүктесі → кері байланыс.",
                    "Goal → agreement with the owner → checkpoint → feedback.")),
             quiz("c1", T("Кейс: срыв срока", "Кейс: мерзімнің бұзылуы", "Case: a missed deadline"),
                  q("a", T("Сотрудник сорвал срок. Первый шаг?", "Қызметкер мерзімді бұзды. Алғашқы қадам?",
                           "An employee missed a deadline. First step?"),
                    [T("Публично отчитать", "Жария түрде сөгу", "Reprimand publicly"),
                     T("Разобрать причины один на один", "Себептерін жеке талдау", "Discuss causes one-to-one")], 2,
                    explain=T("Сначала причины, без публичных санкций.", "Алдымен себептер, жария жазасыз.",
                              "Causes first, no public sanctions.")),
                  kind="case", pass_score=100),
             practice("p1", T("Практика: управленческая задача", "Практика: басқару міндеті", "Practice: management "
                              "task"),
                      T("Опишите согласованную управленческую задачу на месяц: цель, критерий, срок.",
                        "Айға келісілген басқару міндетін сипаттаңыз: мақсат, критерий, мерзім.",
                        "Describe the agreed management task for the month: goal, criterion, deadline."),
                      T("Есть цель, измеримый критерий и срок.", "Мақсат, өлшенетін критерий және мерзім бар.",
                        "Goal, measurable criterion and deadline present."), reviewer="manager")]),
    dict(code="production-safety", order=15, xp=40, jobs=["production-operator"], mandatory=True, waivable=False,
         title=T("Охрана труда на участке (обязательно)", "Учаскедегі еңбекті қорғау (міндетті)",
                 "Site occupational safety (mandatory)"),
         summary=T("Вводный курс: СИЗ, опасные зоны, остановка оборудования.", "Кіріспе курс: ЖҚҚ, қауіпті "
                   "аймақтар, жабдықты тоқтату.", "Intro course: PPE, danger zones, stopping equipment."),
         steps=[
             text("t1", T("Основные правила", "Негізгі ережелер", "Core rules"),
                  T("Без СИЗ на участок не входим. Опасные зоны обозначены жёлтой разметкой.",
                    "ЖҚҚ-сыз учаскеге кірмейміз. Қауіпті аймақтар сары таңбамен белгіленген.",
                    "No entry without PPE. Danger zones are marked in yellow."),
                  T("При любой неисправности — кнопка аварийной остановки и сообщение мастеру.",
                    "Кез келген ақауда — апаттық тоқтату батырмасы және шеберге хабарлау.",
                    "For any fault: press the emergency stop and tell the supervisor.")),
             quiz("q1", T("Тест по охране труда", "Еңбекті қорғау бойынша тест", "Safety test"),
                  q("a", T("Можно ли зайти на участок без СИЗ «на минуту»?", "Учаскеге ЖҚҚ-сыз «бір минутқа» кіруге "
                           "бола ма?", "May you enter the site without PPE “for a minute”?"),
                    [T("Да", "Иә", "Yes"), T("Нет", "Жоқ", "No")], 2),
                  q("b", T("Станок издаёт посторонний шум. Действия?", "Станок бөгде шу шығарады. Әрекеттер?",
                           "A machine makes an odd noise. What do you do?"),
                    [T("Работать дальше", "Жұмысты жалғастыру", "Keep working"),
                     T("Аварийная остановка и сообщить мастеру", "Апаттық тоқтату және шеберге хабарлау",
                       "Emergency stop and tell the supervisor")], 2),
                  pass_score=100),
             practice("p1", T("Практика: рабочее место", "Практика: жұмыс орны", "Practice: workstation"),
                      T("Под наблюдением мастера подготовьте рабочее место и опишите проверки.",
                        "Шебердің бақылауымен жұмыс орнын дайындап, тексерулерді сипаттаңыз.",
                        "Prepare your workstation under supervision and describe the checks."),
                      T("Мастер подтвердил подготовку по стандарту.", "Шебер стандарт бойынша дайындықты растады.",
                        "The supervisor confirmed the preparation."), reviewer="manager")]),
    dict(code="production-operations", order=35, xp=40, jobs=["production-operator"], mandatory=False,
         waivable=True, prerequisites=["production-safety"],
         title=T("Технология операции", "Операция технологиясы", "Operation procedure"),
         summary=T("Доступен только после курса по охране труда.", "Еңбекті қорғау курсынан кейін ғана қолжетімді.",
                   "Available only after the safety course."),
         steps=[
             text("t1", T("Порядок операции", "Операция тәртібі", "Operation steps"),
                  T("Подготовка → пробный цикл под контролем → рабочий цикл → самоконтроль качества.",
                    "Дайындық → бақылаумен сынақ циклі → жұмыс циклі → сапаны өзін-өзі бақылау.",
                    "Preparation → supervised trial run → work cycle → quality self-check.")),
             quiz("q1", T("Тест: порядок", "Тест: тәртіп", "Test: order"),
                  q("a", T("Что идёт перед рабочим циклом?", "Жұмыс циклінің алдында не болады?",
                           "What comes before the work cycle?"),
                    [T("Пробный цикл под контролем", "Бақылаумен сынақ циклі", "A supervised trial run"),
                     T("Самоконтроль качества", "Сапаны өзін-өзі бақылау", "Quality self-check")], 1))]),
    dict(code="it-tickets", order=30, xp=40, jobs=["it-specialist"], mandatory=False, waivable=True,
         title=T("Работа с тикетами", "Тикеттермен жұмыс", "Working with tickets"),
         summary=T("Приоритеты, ревью, закрытие.", "Басымдықтар, ревью, жабу.", "Priorities, review, closing."),
         steps=[
             text("t1", T("Жизненный цикл тикета", "Тикеттің өмірлік циклі", "Ticket lifecycle"),
                  T("Новый → в работе → на ревью → закрыт. Закрывает автор после ревью.",
                    "Жаңа → жұмыста → ревьюде → жабық. Ревьюден кейін авторы жабады.",
                    "New → in progress → in review → closed. The author closes it after review.")),
             quiz("q1", T("Тест: тикеты", "Тест: тикеттер", "Test: tickets"),
                  q("a", T("Когда закрывают тикет?", "Тикет қашан жабылады?", "When is a ticket closed?"),
                    [T("Сразу после кода", "Кодтан кейін бірден", "Right after coding"),
                     T("После ревью", "Ревьюден кейін", "After review")], 2),
                  q("b", T("Кто закрывает тикет?", "Тикетті кім жабады?", "Who closes the ticket?"),
                    [T("Автор после ревью", "Ревьюден кейін авторы", "The author after review"),
                     T("Любой коллега", "Кез келген әріптес", "Any colleague")], 1)),
             practice("p1", T("Практика: учебный тикет", "Практика: оқу тикеті", "Practice: training ticket"),
                      T("Решите учебный тикет и опишите решение для ревью.", "Оқу тикетін шешіп, ревьюге шешімді "
                        "сипаттаңыз.", "Solve a training ticket and describe the fix for review."),
                      T("Решение принято наставником на ревью.", "Шешімді тәлімгер ревьюде қабылдады.",
                        "The mentor accepted the fix in review."))]),
]


def localize(value, lang):
    """Рекурсивно выбирает язык из троек T()."""
    if isinstance(value, dict) and set(value) == set(LANGS):
        return value[lang]
    if isinstance(value, dict):
        return {k: localize(v, lang) for k, v in value.items()}
    if isinstance(value, list):
        return [localize(v, lang) for v in value]
    return value


def build_content(spec):
    """{lang: {title, summary, steps}} — ключи ответов присутствуют, но наружу отдаются только через views."""
    return {lang: {"title": localize(spec["title"], lang), "summary": localize(spec["summary"], lang),
                   "steps": localize(spec["steps"], lang)} for lang in LANGS}
