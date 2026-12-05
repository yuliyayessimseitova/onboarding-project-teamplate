from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts import policies
from apps.accounts.models import EmploymentEpisode, RoleAssignment
from apps.accounts.views import role_required
from apps.agent import clock
from apps.agent import services as agent
from apps.directory.views import hr_org

from . import services
from .forms import CompletionForm, TerminationForm
from .models import Invitation, Kind, Response

Role = RoleAssignment.Role


def _lang():
    return (get_language() or "ru")[:2]


def _questions(invitation, answers=None):
    lang = _lang()
    rows = []
    for q in invitation.version.questions:
        rows.append({**q, "label": q["text"].get(lang) or q["text"]["ru"],
                     "choices": [{"key": o["key"], "label": o["text"].get(lang) or o["text"]["ru"]}
                                 for o in q.get("options", [])],
                     "value": (answers or {}).get(q["key"])})
    return rows


def _draft_note(invitation):
    return _lang() == "kk" and invitation.version.translations.get("kk") != "approved"


# --- сотрудник --------------------------------------------------------------------------------

def _my_invitations(request):
    me = request.access.employee
    if me is None:
        return Invitation.objects.none()
    episodes = policies.visible_episodes(request.access).filter(employee=me)
    return Invitation.objects.filter(episode__in=episodes).exclude(kind=Kind.EXIT).select_related("version")


@role_required(Role.EMPLOYEE)
@never_cache
def my_surveys(request):
    invitations = list(_my_invitations(request).order_by("-available_from"))
    today = clock.today(invitations[0].org) if invitations else None
    for inv in invitations:
        inv.open_now = services.is_open(inv, today)
    return render(request, "surveys/my_list.html", {"invitations": invitations})


@role_required(Role.EMPLOYEE)
@require_http_methods(["GET", "POST"])
@never_cache
def answer(request, pk):
    invitation = _my_invitations(request).filter(pk=pk).first()
    if invitation is None:
        raise Http404
    if request.method == "POST":
        try:
            if request.POST.get("action") == "decline":
                services.decline(invitation)
                messages.info(request, _("Хорошо, анкета закрыта. Напоминаний не будет."))
            else:
                services.submit(invitation, request.POST, _lang(), request.POST.get("contact_request") == "1")
                messages.success(request, _("Спасибо! Ответ сохранён."))
        except services.SurveyError as exc:
            messages.error(request, str(exc))
        return redirect("surveys:my")
    response = Response.objects.filter(invitation=invitation).first()
    return render(request, "surveys/answer.html", {
        "inv": invitation, "questions": _questions(invitation, response.answers if response else None),
        "response": response, "open_now": services.is_open(invitation), "draft_note": _draft_note(invitation),
        "min_group": services.settings.SURVEY_MIN_GROUP})


# --- exit по одноразовой ссылке (без входа: учётная запись уже закрыта) --------------------------

@require_http_methods(["GET", "POST"])
@never_cache
def exit_survey(request, token):
    invitation = services.by_token(token)
    if invitation is None:
        return render(request, "surveys/exit_closed.html", {"reason": "invalid"}, status=404)
    services._expire_if_due(invitation)
    if invitation.status != Invitation.Status.PENDING:
        return render(request, "surveys/exit_closed.html", {"reason": invitation.status}, status=410)
    if request.method == "POST":
        try:
            if request.POST.get("action") == "decline":
                services.decline(invitation)
            else:
                services.submit(invitation, request.POST, _lang())
        except services.SurveyError as exc:
            messages.error(request, str(exc))
            return redirect("surveys:exit", token=token)
        return render(request, "surveys/exit_closed.html", {"reason": "thanks"})
    return render(request, "surveys/exit.html", {"inv": invitation, "questions": _questions(invitation),
                                                 "draft_note": _draft_note(invitation)})


# --- HR ---------------------------------------------------------------------------------------

def _can_read(request, org):
    return org.pk in request.access.orgs_with_role(Role.HR) and request.user.has_perm("surveys.view_responses")


@role_required(Role.HR)
@never_cache
def hr_index(request):
    org = hr_org(request)
    services.ensure_versions(org)
    invitations = Invitation.objects.filter(org=org).select_related("episode__employee", "version").order_by(
        "-available_from")[:200]
    all_inv = Invitation.objects.filter(org=org)
    # Без права на индивидуальные ответы HR видит агрегаты с тем же порогом малой группы, что и руководитель.
    threshold = 1 if _can_read(request, org) else None
    return render(request, "surveys/hr_index.html", {
        "invitations": invitations, "can_read": _can_read(request, org),
        "pulse": services.aggregate(all_inv, Kind.PULSE, min_group=threshold),
        "final": services.aggregate(all_inv, Kind.FINAL, min_group=threshold),
        "exit": services.exit_summary(org) if _can_read(request, org) else None,
        "lang": _lang(), "min_group": services.settings.SURVEY_MIN_GROUP,
        "pulse_days": services.pulse_days(),
    })


@role_required(Role.HR)
@never_cache
def hr_response(request, pk):
    org = hr_org(request)
    invitation = get_object_or_404(Invitation, pk=pk, org=org)
    if not _can_read(request, org):
        raise PermissionDenied
    response = Response.objects.filter(invitation=invitation).first()
    if response is None:
        raise Http404
    agent.log(org, "survey_response_viewed", f"Просмотр ответа анкеты ({invitation.get_kind_display()})",
              actor=request.user, invitation=str(invitation.pk))
    termination = getattr(invitation.episode, "termination", None) if invitation.kind == Kind.EXIT else None
    return render(request, "surveys/hr_response.html", {
        "inv": invitation, "response": response, "questions": _questions(invitation, response.answers),
        "termination": termination})


def _episode_for_hr(request, pk):
    org = hr_org(request)
    return get_object_or_404(EmploymentEpisode.objects.select_related("employee"), pk=pk, org=org)


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def terminate(request, pk):
    episode = _episode_for_hr(request, pk)
    if not services.can_terminate(request.access, episode):
        raise PermissionDenied
    form = TerminationForm(request.POST or None, initial={"date": clock.today(episode.org)})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            _t, token = services.terminate(episode, request.user, d["date"], d["reason"], d["voluntary"], d["note"])
        except services.SurveyError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _("Увольнение оформлено: вход закрыт, будущие задания и письма отменены."))
            from apps.agent.models import OutboxMessage

            mail = OutboxMessage.objects.filter(kind=services.EXIT_MAIL_KIND,
                                                idempotency_key__startswith=f"survey:{episode.pk}:exitmail:").first()
            if mail is None:
                messages.warning(request, _("Письмо со ссылкой на анкету не создано: нет адреса сотрудника."))
            else:  # состояние письма — фактическое (выключено / предпросмотр / в очереди), не обещание отправки
                messages.info(request, _("Письмо со ссылкой на анкету: %(state)s.") % {
                    "state": mail.get_state_display()})
            # Ссылку показываем один раз — на случай, если письмо не дойдёт (почта выключена).
            request.session["exit_link_once"] = services.exit_url(token)
            return redirect("surveys:offboarded", pk=episode.pk)
    return render(request, "surveys/terminate.html", {"episode": episode, "form": form,
                                                      "done": hasattr(episode, "termination")})


@role_required(Role.HR)
@never_cache
def offboarded(request, pk):
    episode = _episode_for_hr(request, pk)
    termination = getattr(episode, "termination", None)
    if termination is None:
        raise Http404
    link = request.session.pop("exit_link_once", None)
    invitation = Invitation.objects.filter(episode=episode, kind=Kind.EXIT).first()
    return render(request, "surveys/offboarded.html", {"episode": episode, "t": termination, "link": link,
                                                       "inv": invitation})


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def complete(request, pk):
    episode = policies.visible_episodes(request.access).filter(pk=pk).first()
    if episode is None:
        raise Http404
    if not services.can_complete(request.access, episode):
        raise PermissionDenied
    form = CompletionForm(request.POST or None, initial={"date": clock.today(episode.org)})
    if request.method == "POST" and form.is_valid():
        try:
            services.complete(episode, request.user, form.cleaned_data["date"], form.cleaned_data["comment"])
        except services.SurveyError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _("Адаптация завершена. Сотруднику открыта итоговая анкета."))
            return redirect("accounts:person_detail", pk=episode.employee_id)
    return render(request, "surveys/complete.html", {"episode": episode, "form": form,
                                                     "day": episode.adaptation_day(clock.today(episode.org))})


# --- руководитель: только агрегаты ------------------------------------------------------------

@role_required(Role.MANAGER)
@never_cache
def manager_summary(request):
    me = request.access.employee
    episodes = policies.visible_episodes(request.access).filter(manager=me) if me else EmploymentEpisode.objects.none()
    invitations = Invitation.objects.filter(episode__in=episodes)
    return render(request, "surveys/manager_summary.html", {
        "pulse": services.aggregate(invitations, Kind.PULSE), "final": services.aggregate(invitations, Kind.FINAL),
        "lang": _lang()})
