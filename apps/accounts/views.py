from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import translation
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.core import status

from . import policies
from .forms import LanguageForm, RateLimitedAuthenticationForm
from .models import Employee, EmploymentEpisode, RoleAssignment, UserProfile

Role = RoleAssignment.Role


def role_required(role):
    """Доступ к разделу роли. Нет действующей роли → 403 (раздел явно запрещён)."""

    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            if not request.access.has_role(role):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


class LoginView(auth_views.LoginView):
    form_class = RateLimitedAuthenticationForm
    template_name = "registration/login.html"
    redirect_authenticated_user = True


@require_GET
@never_cache
def home(request):
    """Корень сайта: стартовая страница по главной роли пользователя."""
    if not request.user.is_authenticated:
        return redirect(settings.LOGIN_URL)
    role = request.access.primary_role
    if role is not None:
        return redirect(policies.HOME_URL_NAMES[role])
    if request.access.is_technical_admin:
        return redirect("accounts:tech_status")
    return render(request, "accounts/no_role.html", status=403)


def _episodes_summary(episodes):
    counts = {row["status"]: row["n"] for row in episodes.order_by().values("status").annotate(n=Count("pk"))}
    return [
        {"status": s, "label": s.label, "count": counts.get(s.value, 0)}
        for s in EmploymentEpisode.Status
    ]


@role_required(Role.HR)
@never_cache
def hr_home(request):
    episodes = policies.visible_episodes(request.access)
    active = episodes.filter(status__in=EmploymentEpisode.ACTIVE_STATUSES).order_by(
        "planned_start_date", "employee__last_name"
    )
    return render(request, "accounts/hr_home.html", {
        "summary": [s for s in _episodes_summary(episodes) if s["status"] in EmploymentEpisode.ACTIVE_STATUSES],
        "active_episodes": active,
        "employees_count": policies.visible_employees(request.access).count(),
        "review": _current_review(request),
    })


def _current_review(request):
    from apps.knowledge.models import KnowledgeReview

    orgs = request.access.orgs_with_role(Role.HR)
    review = KnowledgeReview.objects.filter(org_id__in=orgs, closed_at__isnull=True).first()
    return review if review and review.pending.exists() else None


@role_required(Role.HR)
@never_cache
def hr_people(request):
    employees = policies.visible_employees(request.access).select_related("org", "user")
    return render(request, "accounts/hr_people.html", {"employees": employees})


@role_required(Role.MANAGER)
@never_cache
def manager_home(request):
    from apps.mentoring.views import team_home

    return team_home(request, _("Руководитель"), _("Моя команда в адаптации"), "manager")


@role_required(Role.MENTOR)
@never_cache
def mentor_home(request):
    from apps.mentoring.views import team_home

    return team_home(request, _("Наставник"), _("Мои подопечные"), "mentor")


@role_required(Role.EMPLOYEE)
@never_cache
def employee_home(request):
    me = request.access.employee
    episode = None
    if me is not None:
        episode = (
            policies.visible_episodes(request.access)
            .filter(employee=me)
            .order_by("-created_at")
            .first()
        )
    ctx = {"me": me, "episode": episode, "day": episode.adaptation_day() if episode else None}
    if episode is not None:
        from apps.learning import services as learning
        from apps.learning.views import summary

        ctx.update(mission=learning.mission_of_day(episode), week=learning.upcoming(episode, days=7)[:8],
                   **summary(episode))
    return render(request, "accounts/employee_home.html", ctx)


def _visible_employee_or_404(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    if not policies.can_view_employee(request.access, employee):
        # 404, а не 403: не раскрываем существование чужой карточки.
        raise Http404
    return employee


@login_required
@require_GET
@never_cache
def person_detail(request, pk):
    employee = _visible_employee_or_404(request, pk)
    episodes = list(policies.visible_episodes(request.access).filter(employee=employee).order_by("-created_at"))
    from apps.surveys import services as surveys

    for episode in episodes:
        onboarding = episode.status == EmploymentEpisode.Status.ONBOARDING
        episode.can_complete = onboarding and surveys.can_complete(request.access, episode)
        episode.can_terminate = onboarding and surveys.can_terminate(request.access, episode)
        episode.offboarded = episode.status == EmploymentEpisode.Status.TERMINATED and \
            surveys.can_terminate(request.access, episode)
        episode.can_milestones = episode.actual_start_date is not None and (
            surveys.can_complete(request.access, episode))
    return render(request, "accounts/person_detail.html", {"person": employee, "episodes": episodes})


@require_GET
@never_cache
def api_person(request, pk):
    """JSON-карточка сотрудника в пределах области доступа."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "authentication_required"}, status=401)
    try:
        employee = _visible_employee_or_404(request, pk)
    except Http404:
        return JsonResponse({"error": "not_found"}, status=404)
    episodes = policies.visible_episodes(request.access).filter(employee=employee)
    return JsonResponse({
        "id": str(employee.pk),
        "full_name": employee.full_name,
        "position_title": employee.position_title,
        "episodes": [
            {
                "id": str(e.pk),
                "status": e.status,
                "planned_start_date": e.planned_start_date.isoformat() if e.planned_start_date else None,
                "actual_start_date": e.actual_start_date.isoformat() if e.actual_start_date else None,
            }
            for e in episodes
        ],
    })


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def profile(request):
    profile_obj, _created = UserProfile.objects.get_or_create(user=request.user)
    if request.method == "POST":
        # Форма принимает только поле language; role/org из запроса игнорируются.
        form = LanguageForm(request.POST, instance=profile_obj)
        if form.is_valid():
            form.save()
            translation.activate(profile_obj.language)
            messages.success(request, _("Настройки сохранены."))
            return redirect("accounts:profile")
    else:
        form = LanguageForm(instance=profile_obj)
    return render(request, "accounts/profile.html", {"form": form})


@require_POST
def set_language(request):
    """Переключатель языка: сохраняет выбор в профиле (если вошли) и в cookie."""
    language = request.POST.get("language", "")
    next_url = request.POST.get("next") or "/"
    if not url_has_allowed_host_and_scheme(next_url, {request.get_host()}, request.is_secure()):
        next_url = "/"
    response = redirect(next_url)
    if language in dict(settings.LANGUAGES):
        if request.user.is_authenticated:
            UserProfile.objects.update_or_create(user=request.user, defaults={"language": language})
        response.set_cookie(
            settings.LANGUAGE_COOKIE_NAME, language,
            max_age=settings.LANGUAGE_COOKIE_AGE, samesite="Lax",
            secure=settings.SESSION_COOKIE_SECURE, httponly=True,
        )
    return response


@login_required
@require_GET
@never_cache
def tech_status(request):
    """Состояние системы — только для технического администратора, без HR-данных."""
    if not request.access.is_technical_admin:
        raise PermissionDenied
    return render(request, "accounts/tech_status.html", {
        "db": status.database_status(),
        "runtime": status.runtime(),
        "modes": status.modes(),
        "integrations": status.integrations_status(),
    })
