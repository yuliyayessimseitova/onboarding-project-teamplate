import datetime as dt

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
from apps.accounts.models import Employee, EmploymentEpisode, RoleAssignment
from apps.accounts.views import role_required
from apps.agent import clock
from apps.directory.views import hr_org

from . import absences, meetings as mt, network, queue
from .models import (SCOPES, Absence, Delegation, DepartmentCard, Meeting, NetworkContact, NetworkMap,
                     SubstitutionRule)

Role = RoleAssignment.Role


def _lang():
    lang = (get_language() or "ru")[:2]
    return lang if lang in ("ru", "kk", "en") else "ru"


# --- очередь «Требует действия» --------------------------------------------------------------

def team_home(request, role_title, team_title, field):
    access = request.access
    me = access.employee
    items, overdue = queue.items(request.user, access)
    team = (policies.visible_episodes(access).filter(**{field: me}, status__in=EmploymentEpisode.ACTIVE_STATUSES)
            .order_by("employee__last_name") if me else [])
    acting = Delegation.objects.filter(delegate=me, revoked_at__isnull=True).select_related("principal") if me else []
    acting = [d for d in acting if d.active_on(clock.today(d.org))]
    return render(request, "mentoring/home.html", {
        "role_title": role_title, "team_title": team_title, "items": items, "overdue": overdue, "episodes": team,
        "acting": acting, "scopes": SCOPES})


# --- карта знакомств: руководитель ----------------------------------------------------------

def _manager_episode(request, pk):
    episode = get_object_or_404(EmploymentEpisode, pk=pk)
    access = request.access
    if not policies.visible_episodes(access).filter(pk=episode.pk).exists():
        raise Http404
    is_hr = episode.org_id in access.orgs_with_role(Role.HR)
    me = access.employee
    is_manager = me is not None and (episode.manager_id == me.pk or episode.manager_id in access.acting.get(
        "manager", {}))
    if not (is_hr or is_manager):
        raise Http404
    return episode, is_manager


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def team_network(request, pk):
    episode, is_manager = _manager_episode(request, pk)
    nmap = NetworkMap.objects.filter(episode=episode).first()
    if request.method == "POST":
        if not is_manager:
            raise PermissionDenied
        action = request.POST.get("action")
        try:
            if action == "propose":
                nmap, _created = network.propose(episode, request.user)
            elif action == "add":
                contact = Employee.objects.filter(pk=request.POST.get("contact") or None, org=episode.org).first()
                network.add_contact(nmap, request.user, contact, request.POST.get("topic", ""),
                                    request.POST.get("kind", NetworkContact.Kind.CARD))
            elif action == "remove":
                network.remove_contact(get_object_or_404(NetworkContact, pk=request.POST.get("contact"), map=nmap),
                                       request.user)
            elif action == "approve":
                network.approve(nmap, request.user)
                messages.success(request, _("Карта знакомств утверждена — сотрудник её увидит."))
            elif action == "schedule":
                nc = get_object_or_404(NetworkContact, pk=request.POST.get("contact"), map=nmap)
                meeting = mt.schedule(nc, request.user)
                messages.success(request, _("Встреча запланирована."))
                if meeting.calendar_note:
                    messages.info(request, _("Календарь: %s") % meeting.calendar_note)
        except (network.NetworkError, mt.MeetingError) as exc:
            messages.error(request, str(exc))
        return redirect("mentoring:team_network", pk=episode.pk)
    people = Employee.objects.filter(org=episode.org, is_active=True).exclude(pk=episode.employee_id)
    return render(request, "mentoring/team_network.html", {
        "episode": episode, "map": nmap, "is_manager": is_manager, "people": people,
        "contacts": list(nmap.contacts.select_related("contact", "department")) if nmap else [],
        "meetings": _meeting_rows(episode)})


def _meeting_rows(episode):
    return [{"m": m, "status": Meeting.Status(mt.status(m))} for m in
            Meeting.objects.filter(episode=episode).select_related("contact")]


# --- карта знакомств: новичок --------------------------------------------------------------

def _my_episode(request):
    me = request.access.employee
    if me is None:
        return None
    return policies.visible_episodes(request.access).filter(employee=me).order_by("-created_at").first()


@role_required(Role.EMPLOYEE)
@require_http_methods(["GET", "POST"])
@never_cache
def my_network(request):
    episode = _my_episode(request)
    nmap = NetworkMap.objects.filter(episode=episode, status=NetworkMap.Status.APPROVED).first() if episode else None
    result = None
    if request.method == "POST":
        if nmap is None:
            raise Http404
        action = request.POST.get("action")
        if action == "quiz":
            answers = {k[2:]: v for k, v in request.POST.items() if k.startswith("q-")}
            correct, total, passed = network.grade_quiz(nmap, answers)
            result = {"correct": correct, "total": total, "passed": passed}
        elif action == "schedule":
            nc = get_object_or_404(NetworkContact, pk=request.POST.get("contact"), map=nmap)
            try:
                mt.schedule(nc, request.user)
                messages.success(request, _("Встреча запланирована."))
            except mt.MeetingError as exc:
                messages.error(request, str(exc))
            return redirect("mentoring:my_network")
    lang = _lang()
    cards = []
    contacts = list(nmap.contacts.select_related("contact", "department")) if nmap else []
    for c in contacts:
        card = DepartmentCard.objects.filter(department=c.department).first() if c.department_id else None
        cards.append({"c": c, "card": card, "summary": (card.summary.get(lang) or card.summary.get("ru")) if card
                      else "", "ask": (card.ask_about.get(lang) or card.ask_about.get("ru")) if card else "",
                      "draft": bool(card and card.translations.get(lang) != "approved")})
    return render(request, "mentoring/my_network.html", {
        "episode": episode, "map": nmap, "cards": cards, "meetings": _meeting_rows(episode) if episode else [],
        "quiz": [{k: v for k, v in q.items() if k != "answer"} for q in network.quiz(nmap)] if nmap else [],
        "result": result})


# --- встречи --------------------------------------------------------------------------------

@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def meeting_detail(request, pk):
    meeting = get_object_or_404(Meeting.objects.select_related("episode__employee", "contact"), pk=pk)
    side = mt.side_for(meeting, request.user)
    visible = policies.visible_episodes(request.access).filter(pk=meeting.episode_id).exists()
    if side is None and not visible:
        raise Http404
    if request.method == "POST":
        try:
            if request.POST.get("action") == "cancel":
                mt.cancel(meeting, request.user)
            else:
                mt.confirm(meeting, request.user, request.POST.get("held") == "yes", request.POST.get("agreements", ""))
            messages.success(request, _("Сохранено."))
        except mt.MeetingError as exc:
            messages.error(request, str(exc))
        except PermissionError as exc:
            raise PermissionDenied(str(exc)) from exc
        return redirect("mentoring:meeting", pk=meeting.pk)
    return render(request, "mentoring/meeting.html", {
        "m": meeting, "status": Meeting.Status(mt.status(meeting)), "side": side,
        "confirmations": meeting.confirmations.select_related("actor"),
        "mine": meeting.confirmations.filter(side=side).first() if side else None,
        "started": meeting.starts_at <= clock.now(meeting.org)})


# --- отсутствия и матрица замещения (HR) ----------------------------------------------------

@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def hr_absences(request):
    org = hr_org(request)
    people = Employee.objects.filter(org=org, is_active=True, user__isnull=False).order_by("last_name")
    if request.method == "POST":
        try:
            person = get_object_or_404(Employee, pk=request.POST.get("person"), org=org)
            start = dt.date.fromisoformat(request.POST.get("start", ""))
            end = dt.date.fromisoformat(request.POST.get("end", ""))
            absence = absences.register(org, person, start, end, request.user,
                                        availability=request.POST.get("availability", "unavailable"),
                                        category=request.POST.get("category", "leave"),
                                        note=request.POST.get("note", ""))
            messages.success(request, _("Отсутствие зарегистрировано."))
            return redirect("mentoring:hr_absence", pk=absence.pk)
        except absences.AbsenceError as exc:
            messages.error(request, str(exc))
        except ValueError:
            messages.error(request, _("Укажите даты."))
    rows = []
    for a in Absence.objects.filter(org=org).select_related("person"):
        rows.append({"a": a, "delegations": list(a.delegations.select_related("delegate"))})
    return render(request, "mentoring/hr_absences.html", {
        "rows": rows, "people": people, "categories": Absence.Category.choices,
        "availability": Absence.Availability.choices, "today": clock.today(org)})


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def hr_absence(request, pk):
    org = hr_org(request)
    absence = get_object_or_404(Absence, pk=pk, org=org)
    if request.method == "POST":
        try:
            if request.POST.get("action") == "end":
                absences.end(absence, request.user)
                messages.success(request, _("Возвращение отмечено, замещения отозваны, сводка отправлена."))
            else:
                delegate = get_object_or_404(Employee, pk=request.POST.get("delegate"), org=org)
                absences.assign_manually(absence, request.POST.get("role", ""), delegate,
                                         request.POST.getlist("scope"), request.user)
                messages.success(request, _("Заместитель назначен решением HR."))
        except absences.AbsenceError as exc:
            messages.error(request, str(exc))
        return redirect("mentoring:hr_absence", pk=absence.pk)
    tasks, meetings_ = absences.affected_items(absence)
    return render(request, "mentoring/hr_absence.html", {
        "a": absence, "affected": absences.affected(absence), "tasks": tasks, "meetings": meetings_,
        "delegations": absence.delegations.select_related("delegate"), "scopes": SCOPES,
        "people": Employee.objects.filter(org=org, is_active=True, user__isnull=False).exclude(pk=absence.person_id)})


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def hr_matrix(request):
    org = hr_org(request)
    if request.method == "POST":
        if request.POST.get("action") == "deactivate":
            rule = get_object_or_404(SubstitutionRule, pk=request.POST.get("rule"), org=org)
            rule.is_active = False
            rule.save(update_fields=["is_active"])
            messages.success(request, _("Правило выключено."))
        else:
            principal = get_object_or_404(Employee, pk=request.POST.get("principal"), org=org)
            delegate = get_object_or_404(Employee, pk=request.POST.get("delegate"), org=org)
            scope = [s for s in request.POST.getlist("scope") if s in SCOPES]
            role = request.POST.get("role")
            if principal.pk == delegate.pk or not scope or role not in SubstitutionRule.Role.values:
                messages.error(request, _("Проверьте: разные сотрудники, роль и хотя бы одно полномочие."))
            else:
                SubstitutionRule.objects.create(org=org, principal=principal, role=role, delegate=delegate,
                                                scope=scope, approved_by=request.user)
                messages.success(request, _("Правило добавлено в утверждённую матрицу."))
        return redirect("mentoring:hr_matrix")
    return render(request, "mentoring/hr_matrix.html", {
        "rules": SubstitutionRule.objects.filter(org=org).select_related("principal", "delegate", "approved_by"),
        "people": Employee.objects.filter(org=org, is_active=True, user__isnull=False).order_by("last_name"),
        "roles": SubstitutionRule.Role.choices, "scopes": SCOPES})
