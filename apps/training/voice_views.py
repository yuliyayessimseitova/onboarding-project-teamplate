from django.contrib import messages
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import get_language
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts import policies
from apps.accounts.models import RoleAssignment
from apps.accounts.views import role_required
from apps.integrations import voiceai

from . import services, voice
from .models import Scenario, VoiceSession

Role = RoleAssignment.Role


def _episode(request):
    me = request.access.employee
    if me is None:
        return None
    return policies.visible_episodes(request.access).filter(employee=me).order_by("-created_at").first()


@role_required(Role.EMPLOYEE)
@require_http_methods(["GET", "POST"])
@never_cache
def consent(request, pk):
    episode = _episode(request)
    scenario = get_object_or_404(Scenario, pk=pk, mode=Scenario.Mode.VOICE)
    if episode is None or scenario not in services.scenarios_for(episode):
        raise Http404
    lang = (get_language() or "ru")[:2]
    if request.method == "POST":
        try:
            session = voice.start(episode, request.user, scenario, request.POST.get("language", ""),
                                  request.POST.get("consent") == "yes")
            return redirect("training:voice_session", pk=session.pk)
        except voice.VoiceError as exc:
            messages.error(request, exc.message)
    return render(request, "training/voice_consent.html", {
        "s": scenario, "text": scenario.text(lang), "lang": lang,
        "langs": [(c, voice.lang_label(c)) for c in voice.LANGS], "status": voiceai.status(),
        "alt": voice.text_alternative(episode), "max_minutes": voice.settings.VOICE_SESSION_MAX_MINUTES,
        "ttl": voice.settings.VOICE_TRANSCRIPT_TTL_DAYS, "rubric": scenario.rubric.approved_version,
        "history": VoiceSession.objects.filter(user=request.user, scenario=scenario)[:10]})


def _own(request, pk):
    session = VoiceSession.objects.filter(pk=pk).select_related("scenario", "attempt").first()
    if session is None or session.user_id != request.user.pk:
        raise Http404  # чужая сессия не раскрывается
    return session


@role_required(Role.EMPLOYEE)
@require_GET
@never_cache
def session_page(request, pk):
    session = _own(request, pk)
    response = render(request, "training/voice_session.html", {
        "v": session, "text": session.scenario.text(session.language), "alt": voice.text_alternative(session.episode),
        "max_seconds": session.max_minutes * 60})
    if session.status == VoiceSession.Status.CREATED:
        response["Permissions-Policy"] = "camera=(), microphone=(self), geolocation=(), payment=(), usb=()"
    return response


@role_required(Role.EMPLOYEE)
@require_POST
def sdp(request, pk):
    session = _own(request, pk)
    if request.content_type != "application/sdp":
        return JsonResponse({"error": "Ожидается SDP."}, status=400)
    try:
        answer = voice.connect(session, request.user, request.body.decode("utf-8", "replace"))
    except voice.VoiceError as exc:
        return JsonResponse({"error": exc.message, "category": exc.category}, status=409 if exc.category == "state"
                            else 502)
    return HttpResponse(answer, content_type="application/sdp")


@role_required(Role.EMPLOYEE)
@require_POST
def end(request, pk):
    session = _own(request, pk)
    voice.end(session, request.user)
    return JsonResponse({"ok": True, "result": reverse("training:voice_result", args=[session.pk])})


@role_required(Role.EMPLOYEE)
@require_GET
@never_cache
def result(request, pk):
    session = _own(request, pk)
    return render(request, "training/voice_result.html", {"v": session, "text": session.scenario.text(session.language),
                                                          "turns": session.turns.all(),
                                                          "alt": voice.text_alternative(session.episode)})
