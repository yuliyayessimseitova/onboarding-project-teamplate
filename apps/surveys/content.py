"""Вопросы анкет v1 (SPEC §13) на RU/KK/EN.

Казахский текст — черновой перевод, отмечен в версии как неутверждённый (`translations.kk = "draft"`);
интерфейс показывает пометку. Тексты вопросов вымышленной организации-примера, без персональных данных.
"""


def T(ru, kk, en):
    return {"ru": ru, "kk": kk, "en": en}


def scale(key, ru, kk, en):
    return {"key": key, "type": "scale", "text": T(ru, kk, en)}


def text(key, ru, kk, en):
    return {"key": key, "type": "text", "text": T(ru, kk, en)}


def opt(key, ru, kk, en):
    return {"key": key, "text": T(ru, kk, en)}


PULSE = [
    scale("expectations", "Мне понятно, чего от меня ждут", "Менен не күтетіні маған түсінікті",
          "I understand what is expected of me"),
    scale("equipment", "Оборудование и доступы работают", "Жабдық пен қолжетімділік жұмыс істейді",
          "My equipment and access work"),
    scale("mentor_help", "Наставник помогает, когда нужно", "Тәлімгер қажет кезде көмектеседі",
          "My mentor helps when I need it"),
    scale("manager_available", "Руководитель доступен для вопросов", "Басшы сұрақтар үшін қолжетімді",
          "My manager is available for questions"),
    scale("training_enough", "Обучения достаточно для моих задач", "Оқыту менің тапсырмаларыма жеткілікті",
          "Training is sufficient for my tasks"),
    scale("pace", "Темп адаптации мне комфортен", "Бейімделу қарқыны маған ыңғайлы",
          "The pace of onboarding is comfortable"),
    text("blockers", "Что мешает?", "Не кедергі келтіреді?", "What gets in the way?"),
    text("help_needed", "Какая помощь нужна?", "Қандай көмек керек?", "What help do you need?"),
]

FINAL = [
    scale("first_day", "Готовность первого дня (рабочее место, доступы, встреча)",
          "Бірінші күнге дайындық (жұмыс орны, қолжетімділік, кездесу)",
          "First-day readiness (workplace, access, welcome)"),
    scale("company_intro", "Знакомство с компанией и продуктом", "Компаниямен және өніммен танысу",
          "Introduction to the company and product"),
    scale("training_useful", "Полезность обучения", "Оқытудың пайдалылығы", "Usefulness of training"),
    scale("role_clarity", "Понятность моей роли", "Рөлімнің түсініктілігі", "Clarity of my role"),
    scale("manager_support", "Поддержка руководителя", "Басшының қолдауы", "Support from my manager"),
    scale("mentor_support", "Поддержка наставника", "Тәлімгердің қолдауы", "Support from my mentor"),
    scale("team_support", "Поддержка коллег", "Әріптестердің қолдауы", "Support from colleagues"),
    scale("access_timely", "Доступы выданы вовремя", "Қолжетімділік уақытында берілді", "Access was granted on time"),
    scale("portal_useful", "Портал адаптации был удобен", "Бейімделу порталы ыңғайлы болды",
          "The onboarding portal was convenient"),
    scale("self_readiness", "Насколько я готов(а) к работе (самооценка)", "Жұмысқа дайындығым (өзін-өзі бағалау)",
          "How ready I feel for the job (self-assessment)"),
    {"key": "can_work_independently", "type": "yesno",
     "text": T("Могу самостоятельно выполнять согласованные задачи?",
               "Келісілген тапсырмаларды өз бетімше орындай аламын ба?",
               "Can I perform the agreed tasks independently?")},
    text("best", "Что было самым полезным?", "Ең пайдалысы не болды?", "What was most useful?"),
    text("improve", "Что улучшить для следующих новичков?", "Келесі жаңа қызметкерлер үшін нені жақсарту керек?",
         "What should we improve for future newcomers?"),
]

EXIT_REASONS = [
    opt("role_mismatch", "Работа не совпала с ожиданиями", "Жұмыс күткенге сәйкес келмеді",
        "The job did not match expectations"),
    opt("workload", "Нагрузка или темп", "Жүктеме немесе қарқын", "Workload or pace"),
    opt("support", "Не хватало поддержки", "Қолдау жетіспеді", "Not enough support"),
    opt("team", "Отношения в команде", "Ұжымдағы қарым-қатынас", "Team relationships"),
    opt("pay", "Условия оплаты", "Еңбекақы шарттары", "Pay conditions"),
    opt("schedule", "График или формат работы", "Жұмыс кестесі немесе форматы", "Schedule or work format"),
    opt("other_offer", "Другое предложение", "Басқа ұсыныс", "Another offer"),
    opt("personal", "Личные обстоятельства", "Жеке жағдайлар", "Personal circumstances"),
    opt("other", "Другое", "Басқа", "Other"),
]

EXIT_STAGES = [
    opt("preboarding", "До выхода", "Жұмысқа шыққанға дейін", "Before the first day"),
    opt("first_week", "Первая неделя", "Бірінші апта", "First week"),
    opt("first_month", "Первый месяц", "Бірінші ай", "First month"),
    opt("later", "Позже", "Кейінірек", "Later"),
    opt("none", "Трудностей не было", "Қиындық болған жоқ", "No difficulties"),
]

EXIT = [
    {"key": "reasons", "type": "multi", "options": EXIT_REASONS,
     "text": T("Что повлияло на решение? (можно несколько)", "Шешімге не әсер етті? (бірнешеуін таңдауға болады)",
               "What influenced the decision? (choose any)")},
    {"key": "primary_reason", "type": "single", "options": EXIT_REASONS,
     "text": T("Главная причина (необязательно)", "Басты себеп (міндетті емес)", "Main reason (optional)")},
    {"key": "difficulty_stage", "type": "single", "options": EXIT_STAGES,
     "text": T("Когда начались трудности?", "Қиындықтар қашан басталды?", "When did difficulties start?")},
    text("improvements", "Что могло бы помочь остаться или адаптироваться?",
         "Қалуға немесе бейімделуге не көмектесер еді?", "What could have helped you stay or adapt?"),
    text("resources", "Каких ресурсов или информации не хватало?", "Қандай ресурстар немесе ақпарат жетіспеді?",
         "What resources or information were missing?"),
    text("change", "Что изменить в процессе адаптации?", "Бейімделу процесінде нені өзгерту керек?",
         "What should change in onboarding?"),
]

QUESTIONS = {"pulse": PULSE, "final": FINAL, "exit": EXIT}
