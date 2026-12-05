"""Меню по ролям. Формируется на сервере из действующих ролей пользователя.

Пункт без url_name — раздел будущего этапа: показывается с пометкой
«в разработке» и не является ссылкой (не выдаётся за работающий).
"""
from dataclasses import dataclass

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from .models import RoleAssignment
from .policies import ROLE_PRIORITY

Role = RoleAssignment.Role


@dataclass(frozen=True)
class NavItem:
    label: str
    url_name: str | None = None
    stage: str = ""  # номер этапа, на котором появится раздел

    @property
    def url(self):
        return reverse(self.url_name) if self.url_name else None


MENUS = {
    Role.HR: (
        _("HR: управление адаптацией"),
        [
            NavItem(_("Обзор"), "accounts:hr_home"),
            NavItem(_("Сотрудники"), "accounts:hr_people"),
            NavItem(_("Пребординг"), "preboarding:list"),
            NavItem(_("Планы адаптации"), "plans:hr_list"),
            NavItem(_("Профили успешности и шаблоны"), "plans:profiles"),
            NavItem(_("Обучение и мини-LMS"), "learning:hr_modules"),
            NavItem(_("Прогресс обучения"), "learning:hr_people"),
            NavItem(_("Справочники"), "directory:index"),
            NavItem(_("База знаний"), "knowledge:documents"),
            NavItem(_("Ежемесячная проверка"), "knowledge:review"),
            NavItem(_("Отсутствия и замещения"), "mentoring:hr_absences"),
            NavItem(_("Запросы в HR"), "assistant:hr_requests"),
            NavItem(_("Кейсы и рубрики"), "training:hr_training"),
            NavItem(_("ИИ-помощник"), "assistant:chat"),
            NavItem(_("Интеграции"), "integrations:index"),
            NavItem(_("Автоматизация и почта"), "agent:automation"),
            NavItem(_("Анкеты и обратная связь"), "surveys:hr_index"),
            NavItem(_("Аналитика"), "analytics:hr_dashboard"),
            NavItem(_("Сигналы риска"), "analytics:risks"),
            NavItem(_("Лаборатория улучшений"), "analytics:lab"),
            NavItem(_("Журнал действий агента"), "agent:journal"),
        ],
    ),
    Role.MANAGER: (
        _("Руководитель"),
        [
            NavItem(_("Требует действия"), "accounts:manager_home"),
            NavItem(_("Планы на согласовании"), "plans:manager_list"),
            NavItem(_("Практические задания"), "learning:review_queue"),
            NavItem(_("База знаний"), "knowledge:search"),
            NavItem(_("Проверка кейсов"), "training:review_queue"),
            NavItem(_("Итоги анкет команды"), "surveys:manager_summary"),
            NavItem(_("Аналитика команды"), "analytics:team_dashboard"),
            NavItem(_("Сигналы риска команды"), "analytics:risks"),
            NavItem(_("Предложения агента"), "agent:journal"),
            NavItem(_("ИИ-помощник"), "assistant:chat"),
        ],
    ),
    Role.MENTOR: (
        _("Наставник"),
        [
            NavItem(_("Требует действия"), "accounts:mentor_home"),
            NavItem(_("Практические задания"), "learning:review_queue"),
            NavItem(_("Проверка кейсов"), "training:review_queue"),
            NavItem(_("База знаний"), "knowledge:search"),
            NavItem(_("ИИ-помощник"), "assistant:chat"),
        ],
    ),
    Role.EMPLOYEE: (
        _("Мой путь"),
        [
            NavItem(_("Главная"), "accounts:employee_home"),
            NavItem(_("Обучение и мини-LMS"), "learning:my_learning"),
            NavItem(_("Задачи и миссии"), "plans:my_plan"),
            NavItem(_("Календарь"), "learning:calendar"),
            NavItem(_("Коллеги и знакомства"), "mentoring:my_network"),
            NavItem(_("База знаний"), "knowledge:search"),
            NavItem(_("Кейсы и тренировки"), "training:my_training"),
            NavItem(_("ИИ-помощник"), "assistant:chat"),
            NavItem(_("Анкеты"), "surveys:my"),
        ],
    ),
}


def build_menu(access):
    """Список секций меню для действующих ролей, в фиксированном порядке."""
    sections = []
    for role in ROLE_PRIORITY:
        if access.has_role(role):
            title, items = MENUS[role]
            sections.append({"role": role, "title": title, "items": items})
    if access.is_technical_admin:
        sections.append({
            "role": "tech",
            "title": _("Техническое администрирование"),
            "items": [NavItem(_("Состояние системы"), "accounts:tech_status")],
        })
    return sections
