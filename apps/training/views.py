from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts import policies
from apps.accounts.models import RoleAssignment
from apps.accounts.views import role_required
from apps.directory.views import hr_org

from . import services
from .models import CaseAttempt, Rubric, RubricVersion, Scenario

Role = RoleAssignment.Role


def _lang():
    lang = (get_language() or "ru")[:2]
    return lang if lang in ("ru", "kk", "en") else "ru"


def _my_episode(request):
    me = request.access.employee
    if me is None:
        return None
    return policies.visible_episodes(request.access).filter(employee=me).order_by("-created_at").first()


def _scenario_view(scenario, lang):
    return {"s": scenario, "text": scenario.text(lang), "draft": scenario.translations.get(lang) != "approved"}


@role_required(Role.EMPLOYEE)
@never_cache
def my_training(request):
    episode = _my_episode(request)
    rows = []
    if episode:
        for s in services.scenarios_for(episode):
            rows.append({**_scenario_view(s, _lang()), "sum": services.summary_for(episode, s)})
    return render(request, "training/my_training.html", {"episode": episode, "rows": rows})


@role_required(Role.EMPLOYEE)
@require_http_methods(["GET", "POST"])
@never_cache
def scenario_page(request, pk):
    episode = _my_episode(request)
    scenario = get_object_or_404(Scenario, pk=pk)
    if episode is None or scenario not in services.scenarios_for(episode):
        raise Http404
    if scenario.mode == Scenario.Mode.VOICE:
        return redirect("training:voice_consent", pk=scenario.pk)
    if request.method == "POST":
        try:
            if scenario.mode == Scenario.Mode.WRITTEN:
                attempt = services.submit_written(episode, request.user, scenario, request.POST.get("answer", ""))
            else:
                attempt = services.start_dialog(episode, request.user, scenario)
            return redirect("training:attempt", pk=attempt.pk)
        except services.TrainingError as exc:
            messages.error(request, str(exc))
    rv = scenario.rubric.approved_version
    return render(request, "training/scenario.html", {
        **_scenario_view(scenario, _lang()), "rubric": rv,
        "attempts": CaseAttempt.objects.filter(episode=episode, scenario=scenario).order_by("-number"),
        "open_dialog": CaseAttempt.objects.filter(episode=episode, scenario=scenario,
                                                  status=CaseAttempt.Status.IN_DIALOG).first()})


def _criteria_rows(attempt, use_review=False):
    by = {s["key"]: s for s in (attempt.review_scores if use_review else attempt.scores)}
    return [{"c": c, "s": by.get(c["key"], {})} for c in attempt.rubric_version.criteria]


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def attempt_page(request, pk):
    attempt = get_object_or_404(CaseAttempt.objects.select_related("scenario", "rubric_version", "episode"), pk=pk)
    is_owner = attempt.user_id == request.user.pk
    is_reviewer = services.can_review(attempt, request.user) and \
        policies.visible_episodes(request.access).filter(pk=attempt.episode_id).exists()
    if not (is_owner or is_reviewer):
        raise Http404
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "say" and is_owner:
                services.say(attempt, request.user, request.POST.get("text", ""))
            elif action == "finish" and is_owner:
                services.finish(attempt, request.user)
            elif action == "appeal" and is_owner:
                services.appeal(attempt, request.user, request.POST.get("text", ""))
                messages.success(request, _("Апелляция отправлена наставнику или руководителю."))
            elif action == "review" and is_reviewer:
                scores = {c["key"]: request.POST.get(f"s-{c['key']}") for c in attempt.rubric_version.criteria}
                services.review(attempt, request.user, scores, request.POST.get("comment", ""))
                messages.success(request, _("Итоговая оценка сохранена."))
            else:
                raise PermissionDenied
        except services.TrainingError as exc:
            messages.error(request, str(exc))
        except PermissionError as exc:
            raise PermissionDenied(str(exc)) from exc
        return redirect("training:attempt", pk=attempt.pk)
    return render(request, "training/attempt.html", {
        "a": attempt, "text": attempt.scenario.text(_lang()), "rows": _criteria_rows(attempt),
        "review_rows": _criteria_rows(attempt, True) if attempt.status == CaseAttempt.Status.REVIEWED else [],
        "is_owner": is_owner, "is_reviewer": is_reviewer, "levels": range(5)})


@login_required
@never_cache
def review_queue(request):
    access = request.access
    if not (access.has_role(Role.MENTOR) or access.has_role(Role.MANAGER) or access.acting):
        raise PermissionDenied
    me = access.employee
    acting = [pid for role in ("mentor", "manager") for pid in access.acting.get(role, {})]
    eps = policies.visible_episodes(access).filter(Q(mentor=me) | Q(manager=me) | Q(mentor_id__in=acting) |
                                                   Q(manager_id__in=acting))
    attempts = [a for a in CaseAttempt.objects.filter(episode__in=eps).exclude(status=CaseAttempt.Status.IN_DIALOG)
                .select_related("episode__employee", "scenario") if services.can_review(a, request.user)]
    pending = [a for a in attempts if a.status != CaseAttempt.Status.REVIEWED or a.appeal and not a.reviewed_at]
    return render(request, "training/review_queue.html", {"pending": pending, "lang": _lang(),
                                                          "done": [a for a in attempts if a not in pending][:20]})


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def hr_training(request):
    org = hr_org(request)
    if request.method == "POST":
        version = get_object_or_404(RubricVersion, pk=request.POST.get("version"), rubric__org=org)
        try:
            services.approve_rubric(version, request.user)
            messages.success(request, _("Версия рубрики утверждена. Новые попытки оцениваются по ней."))
        except services.TrainingError as exc:
            messages.error(request, str(exc))
        return redirect("training:hr_training")
    return render(request, "training/hr_training.html", {
        "rubrics": Rubric.objects.filter(org=org).prefetch_related("versions"),
        "scenarios": [_scenario_view(s, _lang()) for s in Scenario.objects.filter(org=org)
                      .select_related("rubric").prefetch_related("job_profiles")]})
