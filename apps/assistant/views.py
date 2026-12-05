from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts.models import Organization, RoleAssignment
from apps.accounts.views import role_required
from apps.agent import services as agent
from apps.directory.views import hr_org

from . import chat
from .models import ChatMessage, ConfidentialMessage, HelpRequest

Role = RoleAssignment.Role


def _org(request):
    orgs = list(request.access.roles_by_org)
    if not orgs:
        raise PermissionDenied
    return Organization.objects.get(pk=orgs[0])


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def chat_page(request):
    if chat.role_of(request.access) is None:
        raise PermissionDenied
    org = _org(request)
    if request.method == "POST":
        try:
            chat.ask(org, request.user, request.access, request.POST.get("question", ""),
                     (get_language() or "ru")[:2])
        except ValueError as exc:
            messages.error(request, str(exc))
        return redirect("assistant:chat")
    history = list(ChatMessage.objects.filter(owner=request.user).order_by("-created_at")[:30])[::-1]
    return render(request, "assistant/chat.html", {
        "history": history, "is_employee": request.access.has_role(Role.EMPLOYEE)})


@login_required
@never_cache
def my_requests(request):
    return render(request, "assistant/my_requests.html", {
        "requests": HelpRequest.objects.filter(author=request.user)})


# --- конфиденциальный канал -----------------------------------------------------------------

def _can_read_confidential(request, org):
    return org.pk in request.access.orgs_with_role(Role.HR) and request.user.has_perm("assistant.view_confidential")


@role_required(Role.EMPLOYEE)
@require_http_methods(["GET", "POST"])
@never_cache
def confidential(request):
    org = _org(request)
    if request.method == "POST":
        text = request.POST.get("text", "").strip()
        if text:
            ConfidentialMessage.objects.create(org=org, employee_user=request.user, author=request.user,
                                               text=text[:4000])
            agent.log(org, "confidential_message", "Новое сообщение в конфиденциальном канале HR")  # без текста
            messages.success(request, _("Сообщение отправлено уполномоченному HR."))
        return redirect("assistant:confidential")
    return render(request, "assistant/confidential.html", {
        "thread": ConfidentialMessage.objects.filter(employee_user=request.user)})


@role_required(Role.HR)
@never_cache
def hr_confidential(request):
    org = hr_org(request)
    if not _can_read_confidential(request, org):
        raise PermissionDenied
    users = get_user_model().objects.filter(confidential_threads__org=org).distinct()
    rows = [{"u": u, "last": ConfidentialMessage.objects.filter(employee_user=u).last()} for u in users]
    return render(request, "assistant/hr_confidential.html", {"rows": rows})


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def hr_confidential_thread(request, user_id):
    org = hr_org(request)
    if not _can_read_confidential(request, org):
        raise PermissionDenied
    employee_user = get_user_model().objects.filter(pk=user_id, confidential_threads__org=org).distinct().first()
    if employee_user is None:
        raise Http404
    if request.method == "POST":
        text = request.POST.get("text", "").strip()
        if text:
            ConfidentialMessage.objects.create(org=org, employee_user=employee_user, author=request.user, from_hr=True,
                                               text=text[:4000])
        return redirect("assistant:hr_confidential_thread", user_id=employee_user.pk)
    return render(request, "assistant/hr_thread.html", {
        "employee_user": employee_user, "thread": ConfidentialMessage.objects.filter(employee_user=employee_user,
                                                                                      org=org)})


# --- запросы в HR ---------------------------------------------------------------------------

@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def hr_requests(request):
    org = hr_org(request)
    if request.method == "POST":
        req = get_object_or_404(HelpRequest, pk=request.POST.get("request"), org=org)
        answer = request.POST.get("answer", "").strip()
        if not answer:
            messages.error(request, _("Напишите ответ."))
        else:
            req.answer, req.answered_by, req.answered_at = answer[:4000], request.user, timezone.now()
            req.status = HelpRequest.Status.ANSWERED
            req.save()
            messages.success(request, _("Ответ отправлен сотруднику."))
        return redirect("assistant:hr_requests")
    return render(request, "assistant/hr_requests.html", {
        "open": HelpRequest.objects.filter(org=org, status=HelpRequest.Status.OPEN).select_related("author"),
        "done": HelpRequest.objects.filter(org=org).exclude(status=HelpRequest.Status.OPEN)
        .select_related("author")[:20]})
