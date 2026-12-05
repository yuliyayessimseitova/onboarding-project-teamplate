from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.models import RoleAssignment
from apps.accounts.views import role_required
from apps.integrations import google

from . import importing, services
from .models import DirectoryChange, ImportBatch
from .registry import SPECS, get_spec

Role = RoleAssignment.Role


def hr_org(request):
    """Организация HR из действующих ролей (не из параметров запроса)."""
    orgs = request.access.orgs_with_role(Role.HR)
    from apps.accounts.models import Organization
    return Organization.objects.get(pk=orgs[0])


def _spec_or_404(slug):
    spec = get_spec(slug)
    if spec is None:
        raise Http404
    return spec


def _qs(spec, org):
    return spec.model.objects.filter(org=org)


@role_required(Role.HR)
@never_cache
def index(request):
    org = hr_org(request)
    rows = []
    for spec in SPECS:
        qs = _qs(spec, org)
        rows.append({"spec": spec, "active": qs.filter(is_active=True).count(), "total": qs.count()})
    return render(request, "directory/index.html", {"rows": rows})


@role_required(Role.HR)
@never_cache
def entry_list(request, slug):
    spec = _spec_or_404(slug)
    org = hr_org(request)
    qs = _qs(spec, org)
    show_inactive = request.GET.get("inactive") == "1"
    if not show_inactive:
        qs = qs.filter(is_active=True)
    q = (request.GET.get("q") or "").strip()
    if q:
        text_fields = [f.name for f in spec.fields
                       if f.kind in ("str", "text", "email") and f.name in spec.list_columns]
        cond = Q()
        for name in text_fields:
            cond |= Q(**{f"{name}__icontains": q})
        qs = qs.filter(cond)
    columns = [(name, spec.model._meta.get_field(name).verbose_name) for name in spec.list_columns]
    rows = [{"obj": obj, "cells": [_cell(obj, name) for name, _ in columns]} for obj in qs[:500]]
    return render(request, "directory/list.html", {
        "spec": spec, "columns": columns, "rows": rows, "q": q, "show_inactive": show_inactive,
        "google_ready": google.connection(org).secret_ref != "",
    })


def _cell(obj, name):
    value = getattr(obj, name)
    if hasattr(obj, f"get_{name}_display"):
        return getattr(obj, f"get_{name}_display")()
    if value is True:
        return _("да")
    if value is False:
        return _("нет")
    return value if value not in (None, "") else "—"


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def entry_edit(request, slug, pk=None):
    spec = _spec_or_404(slug)
    org = hr_org(request)
    instance = get_object_or_404(_qs(spec, org), pk=pk) if pk else None
    Form = services.form_class_for(spec, org)
    form = Form(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        obj = services.save_from_form(spec, form, org, request.user)
        messages.success(request, _("Сохранено."))
        if pk:
            return redirect("directory:edit", slug=slug, pk=obj.pk)
        return redirect("directory:list", slug=spec.slug)
    history = []
    if instance is not None:
        history = list(DirectoryChange.objects.filter(
            content_type=ContentType.objects.get_for_model(spec.model), object_id=str(instance.pk), org=org
        ).select_related("actor")[:50])
        for ch in history:
            ch.diff = [(k, ch.before.get(k), v) for k, v in ch.after.items() if ch.before.get(k) != v]
    return render(request, "directory/edit.html",
                  {"spec": spec, "form": form, "instance": instance, "history": history})


@role_required(Role.HR)
@require_POST
def entry_toggle(request, slug, pk):
    spec = _spec_or_404(slug)
    org = hr_org(request)
    obj = get_object_or_404(_qs(spec, org), pk=pk)
    services.set_active(spec, obj, not obj.is_active, request.user)
    if obj.is_active:
        messages.success(request, _("Запись активирована."))
    else:
        messages.success(request, _("Запись деактивирована. История сохранена."))
    return redirect("directory:edit", slug=slug, pk=pk)


@role_required(Role.HR)
@never_cache
def export_xlsx(request, slug):
    spec = _spec_or_404(slug)
    org = hr_org(request)
    template_only = request.GET.get("template") == "1"
    qs = _qs(spec, org).none() if template_only else _qs(spec, org).filter(is_active=True)
    headers, rows = importing.export_table(spec, qs)
    data = importing.to_xlsx_bytes(headers, rows, title=spec.slug)
    response = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    name = f"{spec.slug}-{'template' if template_only else 'export'}.xlsx"
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


@role_required(Role.HR)
@require_POST
def export_sheets(request, slug):
    spec = _spec_or_404(slug)
    org = hr_org(request)
    headers, rows = importing.export_table(spec, _qs(spec, org).filter(is_active=True))
    try:
        url = google.create_sheet(org, f"AI Onboarding — {spec.slug}", headers, rows)
    except google.IntegrationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Таблица создана в Google Sheets: %(url)s") % {"url": url})
    return redirect("directory:list", slug=slug)


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def import_start(request, slug):
    spec = _spec_or_404(slug)
    org = hr_org(request)
    conn = google.connection(org)
    if request.method == "POST":
        try:
            if request.POST.get("source") == "sheets":
                sheet_id = (request.POST.get("spreadsheet_id") or "").strip()
                cell_range = (request.POST.get("range") or "A1:Z5000").strip()
                if not sheet_id:
                    raise importing.ImportFileError(_("Укажите ID таблицы Google Sheets."))
                values = google.read_sheet(org, sheet_id, cell_range)
                headers, rows = importing.rows_from_values(values)
                source, name = ImportBatch.Source.SHEETS, f"{sheet_id} {cell_range}"
            else:
                upload = request.FILES.get("file")
                if upload is None:
                    raise importing.ImportFileError(_("Выберите файл."))
                source, headers, rows = importing.parse_upload(upload)
                name = upload.name
        except (importing.ImportFileError, google.IntegrationError) as exc:
            messages.error(request, str(exc))
        else:
            batch = importing.create_batch(spec, org, source, name, headers, rows, request.user)
            return redirect("directory:import_preview", batch_id=batch.pk)
    return render(request, "directory/import_start.html", {"spec": spec, "google_ready": conn.secret_ref != ""})


def _batch_or_404(request, batch_id):
    org = hr_org(request)
    return get_object_or_404(ImportBatch, pk=batch_id, org=org)


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def import_preview(request, batch_id):
    batch = _batch_or_404(request, batch_id)
    spec = _spec_or_404(batch.kind)
    if batch.status != ImportBatch.Status.PREVIEW:
        return redirect("directory:import_report", batch_id=batch.pk)
    if request.method == "POST":
        mapping = {}
        for f in spec.fields:
            raw = request.POST.get(f"map_{f.name}", "")
            mapping[f.name] = int(raw) if raw.isdigit() and int(raw) < len(batch.headers) else None
        batch.mapping = mapping
        batch.allow_updates = request.POST.get("allow_updates") == "1"
        batch.save(update_fields=["mapping", "allow_updates"])
        if request.POST.get("action") == "apply":
            try:
                importing.apply_batch(spec, batch, request.user)
            except importing.ImportFileError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, _("Импорт применён."))
                return redirect("directory:import_report", batch_id=batch.pk)
        elif request.POST.get("action") == "cancel":
            batch.status = ImportBatch.Status.CANCELLED
            batch.save(update_fields=["status"])
            messages.info(request, _("Импорт отменён, данные не изменены."))
            return redirect("directory:list", slug=spec.slug)
    mapping = {k: v for k, v in batch.mapping.items() if v is not None}
    results, summary, global_errors = importing.validate(
        spec, batch.org, batch.headers, batch.rows, mapping, batch.allow_updates
    )
    return render(request, "directory/import_preview.html", {
        "spec": spec, "batch": batch, "results": results, "summary": summary, "global_errors": global_errors,
        "header_options": list(enumerate(batch.headers)),
        "mapping_rows": [(f, batch.mapping.get(f.name)) for f in spec.fields],
    })


@role_required(Role.HR)
@never_cache
def import_report(request, batch_id):
    batch = _batch_or_404(request, batch_id)
    spec = _spec_or_404(batch.kind)
    return render(request, "directory/import_report.html", {"spec": spec, "batch": batch})
