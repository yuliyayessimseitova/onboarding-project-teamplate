"""Демо мини-LMS NOVA Demo: 10 модулей для шести должностей, черновик новой версии, назначения (этап 05).

Идемпотентно. Демо-прогресс Касымова создаётся теми же сервисами, что и в интерфейсе.
"""
import copy

from django.utils import timezone

from apps.accounts.models import EmploymentEpisode
from apps.directory.models import JobProfile

from . import content, services
from .models import LearningModule, ModuleVersion

TRANSLATIONS = {"ru": "approved", "kk": "draft", "en": "draft"}


def seed_learning(org, people):
    hr_user = people["hr"].user
    now = timezone.now()
    created = 0
    modules = {}
    for spec in content.MODULES:
        module, made = LearningModule.objects.get_or_create(
            org=org, code=spec["code"],
            defaults=dict(mandatory=spec["mandatory"], waivable=spec["waivable"], order=spec["order"], xp=spec["xp"],
                          remedial_only=spec.get("remedial_only", False), is_demo=True))
        modules[spec["code"]] = module
        if made:
            module.job_profiles.set(JobProfile.objects.filter(org=org, code__in=spec["jobs"]))
            ModuleVersion.objects.create(module=module, number=1, status=ModuleVersion.Status.APPROVED,
                                         content=content.build_content(spec), translations=dict(TRANSLATIONS),
                                         created_by=hr_user, approved_by=hr_user, approved_at=now,
                                         note="Демо-содержание NOVA Demo")
            created += 1
    for spec in content.MODULES:
        module = modules[spec["code"]]
        if spec.get("remedial") and module.remedial_id is None:
            module.remedial = modules[spec["remedial"]]
            module.save(update_fields=["remedial"])
        for pre in spec.get("prerequisites", []):
            module.prerequisites.add(modules[pre])
    _draft_v2(modules["it-tickets"], hr_user)
    for episode in EmploymentEpisode.objects.filter(org=org, status=EmploymentEpisode.Status.ONBOARDING):
        services.assign_for_role(episode, hr_user)
    _demo_progress(org, people)
    _backfill_task_xp(org)
    return created


def _backfill_task_xp(org):
    """XP за задачи плана, выполненные до появления мини-LMS (идемпотентно — ключ события)."""
    from apps.plans.models import PlanTask

    from . import gamification

    for task in PlanTask.objects.filter(plan__org=org, status=PlanTask.Status.DONE).select_related("plan__episode"):
        gamification.on_plan_task_done(task)


def _draft_v2(module, actor):
    """Черновик новой версии (изменён тест) — пример утверждения HR; начатые назначения его не получают."""
    if module.versions.filter(number=2).exists():
        return
    v1 = module.versions.get(number=1)
    data = copy.deepcopy(v1.content)
    for lang, extra in (("ru", "Что делать, если ревью не пройдено?"), ("kk", "Ревьюден өтпесе не істеу керек?"),
                        ("en", "What if the review fails?")):
        quiz = next(s for s in data[lang]["steps"] if s["key"] == "q1")
        options = {"ru": ("Закрыть тикет", "Исправить замечания и отправить на ревью снова"),
                   "kk": ("Тикетті жабу", "Ескертулерді түзетіп, қайта ревьюге жіберу"),
                   "en": ("Close the ticket", "Fix the comments and resubmit for review")}[lang]
        quiz["questions"].append({"key": "c", "text": extra, "options": [{"key": "1", "text": options[0]},
                                                                         {"key": "2", "text": options[1]}],
                                  "answer": "2", "explain": None})
    ModuleVersion.objects.create(module=module, number=2, status=ModuleVersion.Status.DRAFT, content=data,
                                 translations=dict(TRANSLATIONS), created_by=actor,
                                 note="Добавлен вопрос о повторном ревью — ждёт утверждения HR")


def _demo_progress(org, people):
    """Касымов: курс о компании пройден, тест по безопасности сдан, практика по продажам на проверке."""
    episode = EmploymentEpisode.objects.filter(org=org, employee=people["newbie_sales"]).first()
    if episode is None or episode.learning.filter(views__isnull=False).exists():
        return
    company = episode.learning.filter(module__code="company").first()
    if company:
        services.mark_viewed(company, "v1")
        services.mark_viewed(company, "t1")
        services.submit_attempt(company, "q1", {"a": "1", "b": "2", "c": "2"})
    infosec = episode.learning.filter(module__code="infosec").first()
    if infosec:
        services.mark_viewed(infosec, "t1")
        services.submit_attempt(infosec, "q1", {"a": "2", "b": "2", "c": "1"})  # первая попытка — ошибка
    sales = episode.learning.filter(module__code="sales-deal").first()
    if sales:
        services.mark_viewed(sales, "t1")
        services.submit_attempt(sales, "c1", {"a": "2"})
        services.submit_practice(sales, "p1", "Провёл учебный звонок с наставником: квалификация, потребность, "
                                              "предложение по справочнику, договорились о следующем шаге.")
