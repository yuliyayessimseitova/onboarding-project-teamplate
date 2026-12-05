import re

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.models import RoleAssignment
from apps.accounts.views import role_required
from apps.directory.views import hr_org

from . import calendar, gmail, google, textai
from .models import AIRequest, AllowedDriveFolder, SyncRun

Role = RoleAssignment.Role
FOLDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")


@role_required(Role.HR)
@never_cache
def index(request):
    org = hr_org(request)
    conn = google.connection(org)
    return render(request, "integrations/index.html", {
        "conn": conn, "configured": google.is_configured(), "redirect_uri": google.redirect_uri(),
        "scopes": google.SCOPES, "folders": AllowedDriveFolder.objects.filter(org=org),
        "runs": SyncRun.objects.filter(org=org)[:10], "ai": textai.status(org),
        "gcal": calendar.connection(org), "gcal_redirect": calendar.redirect_uri(),
        "ai_requests": AIRequest.objects.filter(org=org)[:10],
    })


@role_required(Role.HR)
@require_POST
def connect(request):
    org = hr_org(request)
    try:
        return redirect(google.start_auth(request, org))
    except google.IntegrationError as exc:
        messages.error(request, str(exc))
        return redirect("integrations:index")


@role_required(Role.HR)
@require_GET
def callback(request):
    org = hr_org(request)
    try:
        google.finish_auth(request, org)
    except google.IntegrationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Google подключён. Добавьте разрешённые папки Drive."))
    return redirect("integrations:index")


@role_required(Role.HR)
@require_POST
def disconnect(request):
    google.disconnect(hr_org(request))
    messages.info(request, _("Google отключён, токен удалён со стенда."))
    return redirect("integrations:index")


@role_required(Role.HR)
@require_POST
def gmail_connect(request):
    try:
        return redirect(gmail.start_auth(request, hr_org(request)))
    except google.IntegrationError as exc:
        messages.error(request, str(exc))
        return redirect("agent:automation")


@role_required(Role.HR)
@require_GET
def gmail_callback(request):
    try:
        gmail.finish_auth(request, hr_org(request))
    except google.IntegrationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Gmail подключён (только отправка)."))
    return redirect("agent:automation")


@role_required(Role.HR)
@require_POST
def gmail_disconnect(request):
    gmail.disconnect(hr_org(request))
    messages.info(request, _("Gmail отключён, токен удалён со стенда."))
    return redirect("agent:automation")


@role_required(Role.HR)
@require_POST
def folder_add(request):
    org = hr_org(request)
    raw = (request.POST.get("folder") or "").strip()
    match = re.search(r"folders/([A-Za-z0-9_-]+)", raw)
    folder_id = match.group(1) if match else raw
    name = (request.POST.get("name") or "").strip()[:200]
    if not FOLDER_ID_RE.match(folder_id) or not name:
        messages.error(request, _("Укажите название и ссылку на папку Google Drive (или её ID)."))
    else:
        AllowedDriveFolder.objects.get_or_create(org=org, folder_id=folder_id,
                                                 defaults={"name": name, "added_by": request.user})
        messages.success(request, _("Папка добавлена в разрешённые."))
    return redirect("integrations:index")


@role_required(Role.HR)
@require_POST
def folder_toggle(request, pk):
    folder = get_object_or_404(AllowedDriveFolder, pk=pk, org=hr_org(request))
    folder.is_active = not folder.is_active
    folder.save(update_fields=["is_active"])
    return redirect("integrations:index")


@role_required(Role.HR)
@require_POST
def sync(request):
    from apps.knowledge.drive_sync import sync_drive

    run = sync_drive(hr_org(request), request.user)
    if run.status == SyncRun.Status.OK:
        messages.success(request, _("Синхронизация выполнена."))
    else:
        messages.error(request, _("Синхронизация не выполнена полностью: %(e)s")
                       % {"e": run.error or run.get_status_display()})
    return redirect("integrations:index")


@role_required(Role.HR)
@require_POST
def gcal_connect(request):
    try:
        return redirect(calendar.start_auth(request, hr_org(request)))
    except google.IntegrationError as exc:
        messages.error(request, str(exc))
        return redirect("integrations:index")


@role_required(Role.HR)
@require_GET
def gcal_callback(request):
    try:
        calendar.finish_auth(request, hr_org(request))
    except google.IntegrationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Календарь подключён (занятость и тестовые встречи)."))
    return redirect("integrations:index")


@role_required(Role.HR)
@require_POST
def gcal_disconnect(request):
    calendar.disconnect(hr_org(request))
    messages.info(request, _("Календарь отключён, токен удалён со стенда."))
    return redirect("integrations:index")
