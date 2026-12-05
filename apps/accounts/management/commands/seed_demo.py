"""python manage.py seed_demo — вымышленная организация NOVA Demo (этап 01).

Идемпотентно: повторный запуск не создаёт дублей и не перезаписывает
существующие записи (только get_or_create). Пароли не задаются — их генерирует
отдельная команда demo_passwords. Все ФИО вымышлены, адреса — @example.com.
Даты выхода задаются относительно дня первого запуска (до появления демо-часов
на этапе 03) и при повторном запуске не меняются.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Employee, EmploymentEpisode, Organization, RoleAssignment, UserProfile

Role = RoleAssignment.Role
Status = EmploymentEpisode.Status

ORG = {"slug": "nova-demo", "name": "NOVA Demo"}

# key, username, роль, фамилия, имя, отчество, должность
PEOPLE = [
    ("hr", "hr.demo", Role.HR, "Тлеубаева", "Сауле", "Нурлановна", "HR бизнес-партнёр"),
    ("manager_sales", "manager.sales", Role.MANAGER, "Жаксылыков", "Ерлан", "Маратович", "Руководитель отдела продаж"),
    ("mentor_sales", "mentor.sales", Role.MENTOR, "Седова", "Ольга", "Викторовна", "Ведущий менеджер по продажам"),
    ("newbie_sales", "newbie.sales", Role.EMPLOYEE, "Касымов", "Арман", "Бекович", "Менеджер по продажам"),
    ("manager_it", "manager.it", Role.MANAGER, "Карпенко", "Дмитрий", "Олегович", "Руководитель IT-отдела"),
    ("newbie_it", "newbie.it", Role.EMPLOYEE, "Ахметова", "Мадина", "Ерболовна", "IT-специалист"),
    # Карточка без учётной записи: оффер принят, аккаунт ещё не создан.
    ("offer_accountant", None, None, "Омарова", "Гульнара", "Сериковна", "Бухгалтер"),
]

# key новичка, статус, смещение планового выхода (дни), фактический выход?, руководитель, наставник
EPISODES = [
    ("newbie_sales", Status.ONBOARDING, -2, True, "manager_sales", "mentor_sales"),
    ("newbie_it", Status.PREBOARDING, 5, False, "manager_it", None),
    ("offer_accountant", Status.OFFER, 12, False, "manager_sales", None),
]

TECH_ADMIN_USERNAME = "tech.admin"


class Command(BaseCommand):
    help = "Создаёт вымышленные демо-данные NOVA Demo (идемпотентно, без паролей)."

    def handle(self, *args, **options):
        if settings.APP_MODE != "demo":
            raise CommandError("seed_demo разрешён только при APP_MODE=demo.")
        created = {"org": 0, "users": 0, "employees": 0, "roles": 0, "episodes": 0, "documents": 0, "preboarding": 0}
        with transaction.atomic():
            org, was = Organization.objects.get_or_create(
                slug=ORG["slug"], defaults={"name": ORG["name"], "is_demo": True}
            )
            created["org"] += was
            today = timezone.localdate()
            User = get_user_model()
            people = {}
            for key, username, role, last, first, middle, position in PEOPLE:
                user = None
                if username:
                    user, was = User.objects.get_or_create(
                        username=username,
                        defaults={"email": f"{username}@example.com", "first_name": first, "last_name": last},
                    )
                    if was:
                        user.set_unusable_password()
                        user.save(update_fields=["password"])
                        created["users"] += 1
                    UserProfile.objects.update_or_create(user=user, defaults={"is_demo": True})
                employee, was = Employee.objects.get_or_create(
                    org=org,
                    work_email=f"{username or key.replace('_', '.')}@example.com",
                    defaults={
                        "user": user, "last_name": last, "first_name": first, "middle_name": middle,
                        "position_title": position, "is_demo": True,
                    },
                )
                created["employees"] += was
                people[key] = employee
                if user and role:
                    _, was = RoleAssignment.objects.get_or_create(
                        user=user, org=org, role=role,
                        defaults={"effective_from": today - timedelta(days=365)},
                    )
                    created["roles"] += was

            for key, status, offset, started, manager_key, mentor_key in EPISODES:
                employee = people[key]
                if employee.episodes.exists():
                    continue
                planned = today + timedelta(days=offset)
                episode = EmploymentEpisode(
                    org=org, employee=employee, status=status,
                    manager=people.get(manager_key), mentor=people.get(mentor_key) if mentor_key else None,
                    offer_accepted_at=today - timedelta(days=20),
                    planned_start_date=planned,
                    actual_start_date=planned if started else None,
                )
                episode.full_clean()
                episode.save()
                created["episodes"] += 1

            # Этап 02: справочники и база знаний NOVA Demo.
            from apps.directory.demo import seed_directory, seed_people
            from apps.knowledge.demo import seed_knowledge

            seed_people(org, people)
            refs = seed_directory(org, people)
            created["documents"] = seed_knowledge(org, people, refs)

            # Этап 03: случаи пребординга (подготовку запускает worker).
            from apps.preboarding.demo import seed_preboarding

            created["preboarding"] = seed_preboarding(org, people)

            # Этап 04: профили успешности, утверждённые шаблоны, планы (без вызовов ИИ).
            from apps.plans.demo import seed_plans

            created["plans"] = sum(seed_plans(org, people).values())

            # Этап 05: мини-LMS (модули, версии, назначения, демо-прогресс).
            from apps.learning.demo import seed_learning

            created["modules"] = seed_learning(org, people)

            # Этап 06: карточки отделов, матрица замещения, карта знакомств.
            from apps.mentoring.demo import seed_mentoring

            created["mentoring"] = seed_mentoring(org, people)

            # Этап 07: рубрики и кейсы, разрешение конфиденциального канала для HR.
            from apps.training.demo import seed_training

            created["cases"] = seed_training(org, people)
            hr_perm = Permission.objects.get(codename="view_confidential", content_type__app_label="assistant")
            people["hr"].user.user_permissions.add(hr_perm)

            # Этап 09: версии анкет и пульс; HR-партнёр уполномочен читать индивидуальные ответы.
            from apps.surveys.demo import seed_surveys

            created["surveys"] = seed_surveys(org, people)
            people["hr"].user.user_permissions.add(
                Permission.objects.get(codename="view_responses", content_type__app_label="surveys"))

            tech, was = User.objects.get_or_create(
                username=TECH_ADMIN_USERNAME, defaults={"email": f"{TECH_ADMIN_USERNAME}@example.com"}
            )
            if was:
                tech.set_unusable_password()
                tech.save(update_fields=["password"])
                created["users"] += 1
            UserProfile.objects.update_or_create(user=tech, defaults={"is_demo": True})
            perm = Permission.objects.get(codename="technical_admin", content_type__app_label="accounts")
            tech.user_permissions.add(perm)

        summary = ", ".join(f"{k}: +{v}" for k, v in created.items())
        self.stdout.write(self.style.SUCCESS(f"NOVA Demo готова ({summary})."))
        if any(created.values()):
            self.stdout.write("Пароли демо-учёток: python manage.py demo_passwords")
