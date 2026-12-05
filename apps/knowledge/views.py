from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts.models import Employee, RoleAssignment
from apps.accounts.views import role_required
from apps.directory.registry import SPECS, get_spec
from apps.directory.views import hr_org

from . import extraction, review, services
from .forms import DocumentCreateForm, DocumentMetaForm, VersionUploadForm
from .models import Document, DocumentDependency, DocumentVersion, KnowledgeReview, ReviewItem

Role = RoleAssignment.Role


def _document_for(request, pk, manage=False):
    document = get_object_or_404(Document, pk=pk)
    if manage:
        if not services.can_manage(request.access, document):
            raise Http404
    elif not (services.can_manage(request.access, document) or services.can_read(request.access, document)):
        raise Http404
    return document


@login_required
@require_GET
@never_cache
def search(request):
    if not request.access.roles:
        raise PermissionDenied
    q = (request.GET.get("q") or "").strip()
    include_drafts = request.GET.get("drafts") == "1" and request.access.has_role(Role.HR)
    results = services.search(request.access, q, include_drafts=include_drafts) if q else []
    return render(request, "knowledge/search.html", {"q": q, "results": results, "include_drafts": include_drafts})


@role_required(Role.HR)
@never_cache
def documents(request):
    org = hr_org(request)
    docs = Document.objects.filter(org=org).select_related("owner").prefetch_related("versions").order_by("title")
    return render(request, "knowledge/documents.html", {"documents": docs})


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def document_new(request):
    org = hr_org(request)
    form = DocumentCreateForm(request.POST or None, request.FILES or None, org=org)
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        data = upload.read()
        fields = {k: v for k, v in form.cleaned_data.items() if k not in ("file", "title")}
        try:
            document = services.create_document(org, form.cleaned_data["title"], upload.name, data, request.user,
                                                **fields)
        except extraction.UploadRejected as exc:
            form.add_error("file", str(exc))
        else:
            messages.success(request, _("Документ загружен как черновик. Он станет доступен после утверждения."))
            return redirect("knowledge:document", pk=document.pk)
    return render(request, "knowledge/document_form.html", {"form": form, "is_new": True})


@login_required
@require_GET
@never_cache
def document_detail(request, pk):
    document = _document_for(request, pk)
    manage = services.can_manage(request.access, document)
    approved = document.approved_version
    shown = approved
    if manage and request.GET.get("version"):
        shown = document.versions.filter(pk=request.GET["version"]).first() or approved
    context = {
        "document": document, "manage": manage, "approved": approved, "shown": shown,
        "chunks": shown.chunks.all() if shown else [],
        "versions": document.versions.all() if manage else [],
        "dependencies": document.dependencies.all() if manage else [],
        "events": document.events.select_related("actor")[:30] if manage else [],
        "upload_form": VersionUploadForm() if manage else None,
        "dependency_options": _dependency_options(document.org) if manage else [],
        "today": timezone.localdate(),
    }
    return render(request, "knowledge/document_detail.html", context)


def _dependency_options(org):
    options = []
    for spec in SPECS:
        if spec.slug == "employees":
            continue
        for obj in spec.model.objects.filter(org=org, is_active=True):
            options.append((f"{spec.slug}:{obj.pk}", f"{spec.title}: {obj}"))
    return options


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def document_edit(request, pk):
    document = _document_for(request, pk, manage=True)
    form = DocumentMetaForm(request.POST or None, instance=document, org=document.org)
    if request.method == "POST" and form.is_valid():
        form.save()
        services.log(document.org, "metadata_changed", document, request.user, fields=list(form.changed_data))
        messages.success(request, _("Сохранено."))
        return redirect("knowledge:document", pk=document.pk)
    return render(request, "knowledge/document_form.html", {"form": form, "document": document, "is_new": False})


@login_required
@require_POST
def version_upload(request, pk):
    document = _document_for(request, pk, manage=True)
    form = VersionUploadForm(request.POST, request.FILES)
    if form.is_valid():
        upload = form.cleaned_data["file"]
        try:
            version = services.add_version(document, upload.name, upload.read(), request.user)
        except extraction.UploadRejected as exc:
            messages.error(request, str(exc))
        else:
            if version is None:
                messages.info(request, _("Файл совпадает с последней версией — новая версия не создана."))
            else:
                messages.success(request, _("Загружена версия %(n)s (черновик). Действующая версия не изменилась.")
                                 % {"n": version.number})
    return redirect("knowledge:document", pk=document.pk)


@login_required
@require_POST
def version_decide(request, pk, version_id):
    document = _document_for(request, pk, manage=True)
    version = get_object_or_404(DocumentVersion, pk=version_id, document=document)
    comment = (request.POST.get("comment") or "").strip()
    try:
        if request.POST.get("decision") == "approve":
            services.approve(version, request.user, comment)
            messages.success(request, _("Версия %(n)s утверждена.") % {"n": version.number})
        elif request.POST.get("decision") == "reject":
            services.reject(version, request.user, comment)
            messages.info(request, _("Версия %(n)s отклонена.") % {"n": version.number})
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("knowledge:document", pk=document.pk)


@login_required
@require_POST
def document_reviewed(request, pk):
    document = _document_for(request, pk, manage=True)
    services.mark_reviewed(document, request.user)
    messages.success(request, _("Отмечено как проверенное. Следующая проверка: %(d)s.")
                     % {"d": document.next_review_at})
    return redirect("knowledge:document", pk=document.pk)


@login_required
@require_POST
def dependency_add(request, pk):
    document = _document_for(request, pk, manage=True)
    raw = request.POST.get("target", "")
    slug, _sep, obj_id = raw.partition(":")
    spec = get_spec(slug)
    if spec is None or slug == "employees":
        raise Http404
    obj = get_object_or_404(spec.model, pk=obj_id, org=document.org)
    services.add_dependency(document, obj, f"{spec.title}: {obj}")
    services.log(document.org, "dependency_added", document, request.user, label=str(obj))
    return redirect("knowledge:document", pk=document.pk)


@login_required
@require_POST
def dependency_reviewed(request, pk, dep_id):
    document = _document_for(request, pk, manage=True)
    dependency = get_object_or_404(DocumentDependency, pk=dep_id, document=document)
    services.mark_dependency_reviewed(dependency, request.user)
    return redirect("knowledge:document", pk=document.pk)


@login_required
@require_GET
def download(request, pk, version_id):
    document = _document_for(request, pk)
    version = get_object_or_404(DocumentVersion, pk=version_id, document=document)
    if not services.can_manage(request.access, document) and version.status != DocumentVersion.Status.APPROVED:
        raise Http404
    try:
        path = services.file_path(version)
    except ValueError as exc:
        raise Http404 from exc
    if not path.is_file():
        raise Http404
    response = FileResponse(open(path, "rb"), as_attachment=True, filename=version.file_name,
                            content_type=version.mime_type)
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def monthly_review(request):
    org = hr_org(request)
    if request.method == "POST" and request.POST.get("action") == "run":
        rv, created, _reminded = review.run_monthly(org, force=True)
        if created:
            messages.success(request, _("Проверка за %(p)s сформирована.") % {"p": rv.period})
        else:
            messages.info(request, _("Проверка за этот месяц уже есть — повторно не создаётся."))
        return redirect("knowledge:review")
    reviews = KnowledgeReview.objects.filter(org=org)
    current = reviews.first()
    return render(request, "knowledge/review.html", {
        "current": current, "items": current.items.select_related("assigned_to") if current else [],
        "history": reviews[1:13], "employees": Employee.objects.filter(org=org, is_active=True),
        "first_day": review.first_working_day(org, timezone.localdate().year, timezone.localdate().month),
    })


@role_required(Role.HR)
@require_POST
def review_item_action(request, item_id):
    org = hr_org(request)
    item = get_object_or_404(ReviewItem, pk=item_id, review__org=org)
    assignee = None
    if request.POST.get("action") == "assign":
        assignee = Employee.objects.filter(org=org, pk=request.POST.get("assignee") or None).first()
    try:
        review.act_on_item(item, request.POST.get("action"), request.user, assignee,
                           (request.POST.get("comment") or "").strip())
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("knowledge:review")
