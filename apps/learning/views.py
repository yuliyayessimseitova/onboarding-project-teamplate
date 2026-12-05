from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts import policies
from apps.accounts.models import EmploymentEpisode, RoleAssignment
from apps.accounts.views import role_required
from apps.agent import clock
from apps.directory.views import hr_org

from . import gamification, progress, services
from .models import Assignment, LearningModule, ModuleVersion, PracticeSubmission

Role = RoleAssignment.Role
LANGS = ("ru", "kk", "en")


def _lang(request):
    lang = (get_language() or "ru")[:2]
    return lang if lang in LANGS else "ru"


def localized(version, lang, original=False):
    """(content, is_draft_translation, shown_lang). Черновой перевод помечается, оригинал доступен всегда."""
    use = "ru" if original or lang not in version.content else lang
    return version.content[use], version.translations.get(use) != "approved", use


def public_steps(content_steps, states):
    """Шаги для шаблона без ключей ответов."""
    by_key = {s.key: s for s in states}
    out = []
    for step in content_steps:
        clean = {k: v for k, v in step.items() if k != "questions"}
        if "questions" in step:
            clean["questions"] = [{"key": q["key"], "text": q["text"], "options": q["options"]}
                                  for q in step["questions"]]
        out.append({"step": clean, "state": by_key.get(step["key"])})
    return out


def _my_episode(request):
    me = request.access.employee
    if me is None:
        return None
    return policies.visible_episodes(request.access).filter(employee=me).order_by("-created_at").first()


def summary(episode):
    points = gamification.total(episode)
    badges = list(episode.badges.all())
    return {"xp": points, "level": gamification.level(points),
            "badges": [{"code": b.code, "title": gamification.BADGES.get(b.code, (b.code, ""))[0],
                        "text": gamification.BADGES.get(b.code, ("", ""))[1], "at": b.awarded_at} for b in badges],
            "recent_xp": list(episode.xp_events.all()[:5])}


def rows_for(episode, lang):
    rows = []
    for a in Assignment.objects.filter(episode=episode).select_related("module", "version"):
        content, _draft, _use = localized(a.version, lang)
        rows.append({"a": a, "title": content["title"], "summary": content["summary"],
                     "p": progress.compute(a)})
    rows.sort(key=lambda r: (not r["a"].module.mandatory, progress.STATE_ORDER[r["p"].state], r["a"].module.order))
    return rows


# --- новичок ---------------------------------------------------------------------------------

@role_required(Role.EMPLOYEE)
@never_cache
def my_learning(request):
    episode = _my_episode(request)
    ctx = {"episode": episode}
    if episode:
        ctx.update(rows=rows_for(episode, _lang(request)), **summary(episode))
    return render(request, "learning/my_learning.html", ctx)


def _my_assignment(request, pk):
    episode = _my_episode(request)
    a = Assignment.objects.select_related("module", "version", "episode").filter(pk=pk).first()
    if a is None or episode is None or a.episode_id != episode.pk:
        raise Http404
    return a


@role_required(Role.EMPLOYEE)
@require_GET
@never_cache
def module_page(request, pk):
    a = _my_assignment(request, pk)
    original = request.GET.get("orig") == "1"
    content, draft, shown = localized(a.version, _lang(request), original)
    state = progress.compute(a)
    last = {}
    for attempt in a.attempts.all():
        last.setdefault(attempt.step_key, attempt)
    explain = {}
    for step in content["steps"]:
        att = last.get(step["key"])
        if step["type"] == "case" and att:
            explain[step["key"]] = [{"text": q["text"], "ok": att.answers.get(q["key"]) == q["answer"],
                                     "explain": q.get("explain")} for q in step["questions"]]
    subs = {}
    for s in a.submissions.all():
        subs.setdefault(s.step_key, s)
    return render(request, "learning/module.html", {
        "a": a, "content": content, "draft": draft, "shown": shown, "lang": _lang(request), "p": state,
        "steps": public_steps(content["steps"], state.steps), "last": last, "explain": explain, "subs": subs,
        "video_lang": shown})


def _act(request, pk, fn):
    a = _my_assignment(request, pk)
    try:
        fn(a)
    except services.LearningError as exc:
        messages.error(request, str(exc))
    return redirect("learning:module", pk=a.pk)


@role_required(Role.EMPLOYEE)
@require_POST
def view_step(request, pk, key):
    def go(a):
        if services.mark_viewed(a, key):
            messages.success(request, _("Отмечено как просмотренное. Освоение подтверждают тест и практика."))
    return _act(request, pk, go)


@role_required(Role.EMPLOYEE)
@require_POST
def quiz(request, pk, key):
    def go(a):
        answers = {k[2:]: v for k, v in request.POST.items() if k.startswith("q-")}
        attempt, _r = services.submit_attempt(a, key, answers)
        if attempt.passed:
            messages.success(request, _("Тест сдан: %(s)s%%. Отличная работа!") % {"s": attempt.score})
        else:
            messages.warning(request, _("Результат %(s)s%% — пока ниже порога. Повторите материал и попробуйте "
                                        "ещё раз.") % {"s": attempt.score})
    return _act(request, pk, go)


@role_required(Role.EMPLOYEE)
@require_POST
def practice(request, pk, key):
    def go(a):
        services.submit_practice(a, key, request.POST.get("text", ""))
        messages.success(request, _("Работа отправлена проверяющему."))
    return _act(request, pk, go)


@role_required(Role.EMPLOYEE)
@never_cache
def calendar(request):
    episode = _my_episode(request)
    days = []
    if episode:
        items = services.upcoming(episode, days=21)
        for item in items:
            if not days or days[-1]["date"] != item["date"]:
                days.append({"date": item["date"], "items": []})
            days[-1]["items"].append(item)
    return render(request, "learning/calendar.html", {"episode": episode, "days": days,
                                                      "today": clock.today(episode.org) if episode else None})


# --- проверка практики (наставник/руководитель) ---------------------------------------------

def _review_queue(request):
    me = request.access.employee
    if me is None:
        return PracticeSubmission.objects.none()
    acting = [pid for role in ("mentor", "manager") for pid in request.access.acting.get(role, {})]
    episodes = policies.visible_episodes(request.access).filter(
        Q(mentor=me) | Q(manager=me) | Q(mentor_id__in=acting) | Q(manager_id__in=acting))
    subs = PracticeSubmission.objects.filter(assignment__episode__in=episodes).select_related(
        "assignment__episode__employee", "assignment__version", "assignment__module")
    return [s for s in subs if services.is_reviewer(s.assignment, services._step(s.assignment, s.step_key),
                                                    request.user)]



def _reviewer_access(request):
    if not (request.access.has_role(Role.MENTOR) or request.access.has_role(Role.MANAGER) or request.access.acting):
        raise PermissionDenied


@login_required
@never_cache
def review_queue(request):
    _reviewer_access(request)
    subs = _review_queue(request)
    lang = _lang(request)
    rows = []
    for s in subs:
        content, _d, _u = localized(s.assignment.version, lang)
        step = next((x for x in content["steps"] if x["key"] == s.step_key), {})
        rows.append({"s": s, "step": step, "module": content["title"]})
    return render(request, "learning/review_queue.html", {
        "pending": [r for r in rows if r["s"].status == "submitted"],
        "done": [r for r in rows if r["s"].status != "submitted"][:20]})


@login_required
@require_POST
def review(request, pk):
    _reviewer_access(request)
    sub = next((s for s in _review_queue(request) if str(s.pk) == str(pk)), None)
    if sub is None:
        raise Http404
    try:
        services.review_practice(sub, request.user, request.POST.get("decision") == "approve",
                                 request.POST.get("comment", ""))
        messages.success(request, _("Решение сохранено."))
    except services.LearningError as exc:
        messages.error(request, str(exc))
    except PermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    return redirect("learning:review_queue")


# --- HR -------------------------------------------------------------------------------------

@role_required(Role.HR)
@never_cache
def hr_modules(request):
    org = hr_org(request)
    modules = LearningModule.objects.filter(org=org).prefetch_related("versions", "job_profiles")
    lang = _lang(request)
    rows = []
    for m in modules:
        current = m.approved_version or m.versions.order_by("-number").first()
        rows.append({"m": m, "title": localized(current, lang)[0]["title"] if current else m.code,
                     "approved": m.approved_version, "drafts": [v for v in m.versions.all() if v.status == "draft"],
                     "assigned": m.assignments.count(), "translations": current.translations if current else {}})
    return render(request, "learning/hr_modules.html", {"rows": rows})


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def hr_module(request, pk):
    org = hr_org(request)
    module = get_object_or_404(LearningModule, pk=pk, org=org)
    versions = list(module.versions.all())
    number = request.GET.get("v")
    version = next((v for v in versions if str(v.number) == number), None) or module.approved_version or versions[0]
    lang = request.GET.get("lang") if request.GET.get("lang") in LANGS else _lang(request)
    content = version.content.get(lang) or version.content["ru"]
    if request.method == "POST":
        target = get_object_or_404(ModuleVersion, module=module, number=request.POST.get("number"))
        try:
            if request.POST.get("decision") == "approve":
                services.approve_version(target, request.user)
                messages.success(request, _("Версия утверждена. Начатые назначения продолжают свою версию."))
            else:
                services.reject_version(target, request.user)
                messages.success(request, _("Черновик отклонён."))
        except services.LearningError as exc:
            messages.error(request, str(exc))
        return redirect("learning:hr_module", pk=module.pk)
    return render(request, "learning/hr_module.html", {
        "module": module, "versions": versions, "version": version, "content": content, "lang": lang,
        "langs": LANGS, "draft_translation": version.translations.get(lang) != "approved"})


@role_required(Role.HR)
@never_cache
def hr_people(request):
    org = hr_org(request)
    episodes = EmploymentEpisode.objects.filter(org=org, status__in=services.ACTIVE).select_related("employee") \
        .order_by("employee__last_name")
    rows = []
    for e in episodes:
        assigned = list(Assignment.objects.filter(episode=e).select_related("module", "version"))
        mandatory = [a for a in assigned if a.module.mandatory]
        rows.append({"e": e, "assigned": len(assigned),
                     "done": sum(progress.compute(a).completed for a in assigned),
                     "mandatory": len(mandatory),
                     "mandatory_done": sum(progress.compute(a).state in ("completed", "waived") for a in mandatory)})
    return render(request, "learning/hr_people.html", {"rows": rows})


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def hr_person(request, pk):
    org = hr_org(request)
    episode = get_object_or_404(EmploymentEpisode, pk=pk, org=org)
    if request.method == "POST":
        try:
            if request.POST.get("action") == "assign":
                module = get_object_or_404(LearningModule, pk=request.POST.get("module"), org=org)
                services.assign(episode, module, request.user, Assignment.Source.HR)
                messages.success(request, _("Модуль назначен."))
            elif request.POST.get("action") == "waive":
                a = get_object_or_404(Assignment, pk=request.POST.get("assignment"), episode=episode)
                services.waive(a, request.user, request.POST.get("reason", ""))
                messages.success(request, _("Модуль снят решением HR (основание записано)."))
        except services.LearningError as exc:
            messages.error(request, str(exc))
        return redirect("learning:hr_person", pk=episode.pk)
    assigned_ids = Assignment.objects.filter(episode=episode).values_list("module_id", flat=True)
    available = LearningModule.objects.filter(org=org, versions__status="approved").exclude(pk__in=assigned_ids) \
        .distinct()
    lang = _lang(request)
    return render(request, "learning/hr_person.html", {
        "episode": episode, "rows": rows_for(episode, lang),
        "available": [(m, localized(m.approved_version, lang)[0]["title"]) for m in available]})
