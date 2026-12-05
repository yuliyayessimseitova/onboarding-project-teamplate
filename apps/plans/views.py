import secrets

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts import policies
from apps.accounts.models import EmploymentEpisode, RoleAssignment
from apps.accounts.views import role_required
from apps.agent import clock
from apps.directory.views import hr_org
from apps.integrations import textai
from apps.knowledge import extraction
from apps.knowledge import services as kb
from apps.knowledge.models import Document

from . import schema, services, xlsx
from .access import get_plan
from .forms import ProfileForm, collect_tasks, editor_rows
from .models import IndividualPlan, PlanTask, PlanTemplate, PlanVersion, RoleSuccessProfile, VersionStatus

Role = RoleAssignment.Role
PS = IndividualPlan.Status


def _fail(request, exc):
    messages.error(request, str(exc))


# --- списки ---------------------------------------------------------------------------------

@role_required(Role.HR)
@never_cache
def hr_list(request):
    org = hr_org(request)
    plans = IndividualPlan.objects.filter(org=org).select_related("episode__employee", "job_profile",
                                                                  "current_version")
    without = (EmploymentEpisode.objects.filter(org=org, status__in=EmploymentEpisode.ACTIVE_STATUSES,
                                                plan__isnull=True)
               .select_related("employee").order_by("planned_start_date"))
    return render(request, "plans/hr_list.html", {"plans": plans, "without": without,
                                                  "ai": textai.status(org)})


@role_required(Role.MANAGER)
@never_cache
def manager_list(request):
    me = request.access.employee
    episodes = policies.visible_episodes(request.access).filter(manager=me)
    plans = IndividualPlan.objects.filter(episode__in=episodes).select_related("episode__employee", "job_profile",
                                                                               "current_version")
    return render(request, "plans/manager_list.html", {
        "waiting": [p for p in plans if p.status == PS.REVIEW], "others": [p for p in plans if p.status != PS.REVIEW]})


@role_required(Role.EMPLOYEE)
@never_cache
def my_plan(request):
    me = request.access.employee
    plan = None
    if me is not None:
        plan = IndividualPlan.objects.filter(episode__employee=me, status__in=(PS.ACTIVE, PS.COMPLETED)).first()
    today = clock.today(plan.org) if plan else None
    tasks = _task_rows(plan, today) if plan else []
    return render(request, "plans/my_plan.html", {"plan": plan, "groups": _group(tasks), "today": today})


@role_required(Role.HR)
@require_POST
def create_for_episode(request, episode_pk):
    org = hr_org(request)
    episode = get_object_or_404(EmploymentEpisode, pk=episode_pk, org=org)
    try:
        plan, _created = services.get_or_create_plan(episode, request.user)
    except services.PlanError as exc:
        _fail(request, exc)
        return redirect("plans:hr_list")
    return redirect("plans:detail", pk=plan.pk)


# --- карточка плана -------------------------------------------------------------------------

def _task_rows(plan, today):
    rows = []
    for task in plan.tasks.all():
        rows.append({"task": task, "t": task.data, "timing": services.task_timing(task, today)})
    return rows


def _group(rows, key=lambda r: r["t"].get("stage")):
    groups = []
    for code, label, *_r in schema.STAGES:
        items = [r for r in rows if key(r) == code]
        if items:
            groups.append({"code": code, "label": label, "items": items})
    return groups


def _issues_by_task(issues):
    by = {}
    for i in issues:
        by.setdefault(i.task_id, []).append(i)
    return by


@login_required
@require_GET
@never_cache
def detail(request, pk):
    plan, rel = get_plan(request, pk)
    version = plan.current_version
    tasks, issues = services.check(plan) if version else ([], [])
    by_task = _issues_by_task(issues)
    rows = [{"t": t, "issues": by_task.get(t["task_id"], [])} for t in tasks]
    today = clock.today(plan.org)
    active_rows = _task_rows(plan, today) if plan.status in (PS.ACTIVE, PS.COMPLETED) else []
    templates = services.approved_templates(plan.org, plan.job_profile) if rel == "hr" else []
    jds = Document.objects.filter(org=plan.org, is_active=True, kind=Document.Kind.JOB_DESCRIPTION) \
        if rel == "hr" else []
    previous = version.based_on if version else None
    change = schema.diff(previous.tasks, version.tasks, previous.duration_days, version.duration_days) \
        if previous else None
    return render(request, "plans/detail.html", {
        "plan": plan, "rel": rel, "version": version, "groups": _group(rows), "plan_issues": by_task.get("", []),
        "errors": [i for i in issues if i.level == "error"], "warnings": [i for i in issues if i.level == "warning"],
        "active_groups": _group(active_rows), "templates": templates, "jds": jds, "today": today,
        "versions": plan.versions.all(), "comments": plan.comments.select_related("author"),
        "decisions": plan.decisions.select_related("actor")[:30], "change": change, "previous": previous,
        "ai": textai.status(plan.org) if rel == "hr" else None,
        "can_edit": plan.editable and rel in ("hr", "manager"),
        "can_decide": rel == "manager" and plan.status == PS.REVIEW,
        "profile": services.approved_profile(plan.job_profile),
    })


@login_required
@require_GET
@never_cache
def version_view(request, pk, number):
    plan, rel = get_plan(request, pk)
    version = get_object_or_404(PlanVersion, plan=plan, number=number)
    compare_to = request.GET.get("compare")
    other = None
    if compare_to and compare_to.isdigit():
        other = PlanVersion.objects.filter(plan=plan, number=int(compare_to)).first()
    other = other or version.based_on
    change = schema.diff(other.tasks, version.tasks, other.duration_days, version.duration_days) if other else None
    rows = [{"t": t, "issues": []} for t in version.tasks]
    return render(request, "plans/version.html", {"plan": plan, "rel": rel, "version": version, "other": other,
                                                  "change": change, "groups": _group(rows),
                                                  "versions": plan.versions.all()})


def _post_lock(request):
    return request.POST.get("lock")


@login_required
@require_POST
def action(request, pk, name):
    plan, rel = get_plan(request, pk)
    lock = _post_lock(request)
    comment = request.POST.get("comment", "")
    try:
        if name == "template" and rel == "hr":
            template = get_object_or_404(PlanTemplate, pk=request.POST.get("template"), org=plan.org)
            services.create_from_template(plan, template, request.user, lock)
            messages.success(request, _("Создана версия плана из утверждённого шаблона."))
        elif name == "generate" and rel == "hr":
            document = _jd_from_request(request, plan)
            services.request_generation(plan, document, request.user)
            messages.info(request, _("Запрос на проект ИИ поставлен в очередь. Обновите страницу через минуту."))
        elif name == "submit" and rel in ("hr", "manager"):
            services.submit(plan, request.user, lock)
            messages.success(request, _("План отправлен руководителю на согласование."))
        elif name == "approve" and rel == "manager":
            services.approve(plan, request.user, request.POST.get("version", "0"), lock, comment)
            messages.success(request, _("Версия утверждена."))
        elif name == "revision" and rel == "manager":
            services.request_revision(plan, request.user, lock, comment)
            messages.success(request, _("План возвращён на доработку."))
        elif name == "reject" and rel == "manager":
            services.reject(plan, request.user, lock, comment)
            messages.success(request, _("План отклонён."))
        elif name == "restart" and rel == "hr":
            services.restart(plan, request.user, lock)
        elif name == "comment" and rel in ("hr", "manager", "mentor"):
            services.add_comment(plan, request.user, comment, request.POST.get("task_id", ""))
            messages.success(request, _("Комментарий добавлен."))
        else:
            raise PermissionDenied
    except services.StaleEdit as exc:
        messages.error(request, str(exc))
    except PermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    except services.PlanError as exc:
        _fail(request, exc)
    return redirect("plans:detail", pk=plan.pk)


def _jd_from_request(request, plan):
    upload = request.FILES.get("jd_file")
    if upload is not None:
        content = upload.read()
        try:
            extraction.validate_upload(upload.name, content)
        except extraction.UploadRejected as exc:
            raise services.PlanError(str(exc)) from exc
        doc = kb.create_document(plan.org, f"Должностная инструкция: {plan.job_profile.title}", upload.name, content,
                                 request.user, kind=Document.Kind.JOB_DESCRIPTION)
        kb.add_dependency(doc, plan.job_profile)
        return doc
    doc = Document.objects.filter(org=plan.org, pk=request.POST.get("document") or None,
                                  kind=Document.Kind.JOB_DESCRIPTION).first()
    if doc is None:
        raise services.PlanError(_("Выберите должностную инструкцию или загрузите файл."))
    return doc


# --- редактор -------------------------------------------------------------------------------

@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def edit(request, pk):
    plan, rel = get_plan(request, pk, allowed=("hr", "manager"))
    if not plan.editable:
        messages.error(request, _("План нельзя редактировать в текущем статусе."))
        return redirect("plans:detail", pk=plan.pk)
    version = plan.current_version
    base_tasks = version.tasks if version else []
    duration = version.duration_days if version else services.duration_for(plan.job_profile)
    issues, lock = [], plan.lock_version
    if request.method == "POST":
        tasks, duration_in, form_errors = collect_tasks(request.POST, base_tasks)
        if form_errors:
            for e in form_errors:
                messages.error(request, e)
        else:
            try:
                new, issues = services.save_edit(plan, tasks, duration_in, request.user, request.POST.get("lock"),
                                                 note=request.POST.get("note", ""))
            except services.StaleEdit as exc:
                messages.error(request, str(exc))
                return redirect("plans:detail", pk=plan.pk)
            except services.PlanError as exc:
                _fail(request, exc)
            else:
                messages.success(request, _("Сохранена версия %(n)s. Результат проверки — на странице плана.") % {
                    "n": new.number})
                return redirect("plans:detail", pk=plan.pk)
        base_tasks, duration, lock = tasks, duration_in, request.POST.get("lock")
    return render(request, "plans/edit.html", {
        "plan": plan, "rel": rel, "version": version, "rows": editor_rows(base_tasks), "duration": duration,
        "lock": lock, "issues": issues, "enums": _enums()})


def _enums():
    return {"task_type": schema.TASK_TYPES, "assignee": schema.ROLES, "reviewer": schema.REVIEWERS,
            "criticality": schema.CRITICALITY, "evidence": schema.EVIDENCE, "checkpoint": schema.CHECKPOINTS}


# --- XLSX -----------------------------------------------------------------------------------

def _xlsx_response(content, filename):
    response = HttpResponse(content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@login_required
@require_GET
def export_xlsx(request, pk):
    plan, _rel = get_plan(request, pk, allowed=("hr", "manager"))
    version = plan.current_version
    if version is None:
        raise Http404
    title = f"{plan.job_profile.title}, версия {version.number}"
    return _xlsx_response(xlsx.export(version.tasks, version.duration_days, title),
                          f"plan-v{version.number}.xlsx")


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def import_xlsx(request, pk):
    plan, rel = get_plan(request, pk, allowed=("hr", "manager"))
    if not plan.editable:
        messages.error(request, _("План нельзя изменить в текущем статусе."))
        return redirect("plans:detail", pk=plan.pk)
    key = f"plan_import:{plan.pk}"
    ctx = {"plan": plan, "rel": rel}
    if request.method == "POST" and request.POST.get("confirm"):
        stored = request.session.get(key)
        if not stored or stored.get("token") != request.POST.get("token"):
            messages.error(request, _("Предпросмотр устарел — загрузите файл ещё раз."))
            return redirect("plans:import", pk=plan.pk)
        try:
            new, _issues = services.save_edit(plan, stored["tasks"], stored["duration"], request.user, stored["lock"],
                                              note=_("Импорт XLSX: %s") % stored["name"][:100],
                                              origin=PlanVersion.Origin.IMPORT)
        except services.PlanError as exc:
            _fail(request, exc)
            return redirect("plans:detail", pk=plan.pk)
        request.session.pop(key, None)
        messages.success(request, _("Импортирована версия %(n)s. Она требует нового согласования.") % {
            "n": new.number})
        return redirect("plans:detail", pk=plan.pk)
    if request.method == "POST":
        upload = request.FILES.get("file")
        try:
            if upload is None:
                raise xlsx.ImportFailed(_("Выберите файл XLSX."))
            duration, raw, row_errors = xlsx.parse(upload.read())
        except xlsx.ImportFailed as exc:
            messages.error(request, str(exc))
            return render(request, "plans/import.html", ctx)
        tasks, issues = services.check(plan, raw, duration)
        old = plan.current_version
        change = schema.diff(old.tasks if old else [], tasks, old.duration_days if old else None, duration)
        token = secrets.token_urlsafe(16)
        blocking = row_errors or any(i.code in ("bad_id", "dup_id", "bad_enum", "bad_day", "no_tasks",
                                                "bad_plan_duration", "too_many") for i in issues)
        if not blocking:
            request.session[key] = {"token": token, "tasks": tasks, "duration": duration, "lock": plan.lock_version,
                                    "name": upload.name}
        ctx.update(preview=True, change=change, row_errors=row_errors, token=token, blocking=blocking,
                   errors=[i for i in issues if i.level == "error"],
                   warnings=[i for i in issues if i.level == "warning"], count=len(tasks), duration=duration)
    return render(request, "plans/import.html", ctx)


# --- задачи активного плана -----------------------------------------------------------------

@login_required
@require_POST
def task_move(request, pk, task_pk):
    plan, rel = get_plan(request, pk, allowed=("hr", "manager"))
    task = get_object_or_404(PlanTask, pk=task_pk, plan=plan)
    import datetime as dt

    try:
        new_due = dt.date.fromisoformat(request.POST.get("due", ""))
        services.move_task(task, new_due, request.user, request.POST.get("reason", ""))
        messages.success(request, _("Срок перенесён. Исходный срок (baseline) сохранён."))
    except ValueError as exc:
        _fail(request, exc if isinstance(exc, services.PlanError) else _("Укажите корректную дату."))
    except PermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    return redirect(reverse("plans:detail", args=[plan.pk]) + "#active")


@login_required
@require_POST
def task_status(request, task_pk):
    task = get_object_or_404(PlanTask.objects.select_related("plan"), pk=task_pk)
    plan, rel = get_plan(request, task.plan_id, allowed=("hr", "manager", "employee"))
    status = request.POST.get("status", "")
    if rel == "employee" and not (status in (PlanTask.Status.IN_PROGRESS, PlanTask.Status.DONE)
                                  and task.data.get("evidence") == "none"):
        raise PermissionDenied  # подтверждаемые результаты отмечает проверяющий
    try:
        services.set_task_status(task, status, request.user)
    except services.PlanError as exc:
        _fail(request, exc)
    return redirect("plans:my_plan" if rel == "employee" else "plans:detail", **({} if rel == "employee"
                                                                                  else {"pk": plan.pk}))


# --- профили успешности и шаблоны (HR) ------------------------------------------------------

@role_required(Role.HR)
@never_cache
def profiles(request):
    org = hr_org(request)
    jobs = list(org_jobs(org))
    rows = []
    for job in jobs:
        rows.append({"job": job, "approved": services.approved_profile(job),
                     "draft": RoleSuccessProfile.objects.filter(job_profile=job, status=VersionStatus.DRAFT).first(),
                     "template": PlanTemplate.objects.filter(job_profile=job).first()})
    return render(request, "plans/profiles.html", {"rows": rows})


def org_jobs(org):
    from apps.directory.models import JobProfile

    return JobProfile.objects.filter(org=org, is_active=True).order_by("title")


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def profile_edit(request, job_pk):
    from apps.directory.models import JobProfile

    access = request.access
    job = get_object_or_404(JobProfile, pk=job_pk)
    is_hr = job.org_id in access.orgs_with_role(Role.HR)
    head = job.department.head if job.department else None
    is_head = bool(head and access.employee and head.pk == access.employee.pk
                   and job.org_id in access.orgs_with_role(Role.MANAGER))
    if not (is_hr or is_head):
        raise Http404
    approved = services.approved_profile(job)
    draft = RoleSuccessProfile.objects.filter(job_profile=job, status=VersionStatus.DRAFT).order_by("-number").first()
    if request.method == "POST" and request.POST.get("approve"):
        if not is_head:
            raise PermissionDenied  # критерии продуктивности утверждает руководитель
        from .profiles import approve_profile

        try:
            approve_profile(draft, request.user)
            messages.success(request, _("Профиль успешности утверждён."))
        except services.PlanError as exc:
            _fail(request, exc)
        return redirect("plans:profile_edit", job_pk=job.pk)
    base = draft or approved
    form = ProfileForm(request.POST or None, initial=_profile_initial(base))
    if request.method == "POST" and form.is_valid():
        from .profiles import save_draft

        save_draft(job, form.cleaned_data, request.user)
        messages.success(request, _("Черновик профиля сохранён. Утверждает руководитель подразделения."))
        return redirect("plans:profile_edit", job_pk=job.pk)
    return render(request, "plans/profile_edit.html", {"job": job, "form": form, "approved": approved,
                                                       "draft": draft, "is_head": is_head, "is_hr": is_hr,
                                                       "history": RoleSuccessProfile.objects.filter(job_profile=job)})


def _profile_initial(profile):
    if profile is None:
        return {"adaptation_days": 90, "demo_norms": True}
    data = {f: getattr(profile, f) for f in RoleSuccessProfile.TEXT_FIELDS}
    data.update(adaptation_days=profile.adaptation_days, demo_norms=profile.demo_norms)
    return data


@role_required(Role.HR)
@never_cache
def templates_list(request):
    org = hr_org(request)
    return render(request, "plans/templates.html", {
        "templates": PlanTemplate.objects.filter(org=org).select_related("job_profile")})


@role_required(Role.HR)
@never_cache
def template_detail(request, pk):
    org = hr_org(request)
    template = get_object_or_404(PlanTemplate, pk=pk, org=org)
    version = template.approved_version or template.latest_version
    rows = [{"t": t, "issues": []} for t in (version.tasks if version else [])]
    if request.GET.get("format") == "xlsx" and version:
        return _xlsx_response(xlsx.export(version.tasks, version.duration_days, template.title),
                              f"template-{template.code}-v{version.number}.xlsx")
    return render(request, "plans/template_detail.html", {"template": template, "version": version,
                                                          "groups": _group(rows)})


# --- этап 06: подтверждение результата и блокеры --------------------------------------------

def _task_for(request, task_pk):
    task = get_object_or_404(PlanTask.objects.select_related("plan__episode"), pk=task_pk)
    from apps.accounts import policies

    if not policies.visible_episodes(request.access).filter(pk=task.plan.episode_id).exists():
        raise Http404
    return task


def _back(request, fallback):
    nxt = request.POST.get("next", "")
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else fallback)


@login_required
@require_POST
def task_submit(request, task_pk):
    task = _task_for(request, task_pk)
    try:
        services.submit_task(task, request.user, request.POST.get("text", ""))
        messages.success(request, _("Результат отправлен проверяющему."))
    except services.PlanError as exc:
        _fail(request, exc)
    except PermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    return _back(request, reverse("plans:my_plan"))


@login_required
@require_POST
def task_confirm(request, task_pk):
    task = _task_for(request, task_pk)
    try:
        services.confirm_task(task, request.user, request.POST.get("decision") == "approve",
                              request.POST.get("comment", ""))
        messages.success(request, _("Решение сохранено."))
    except services.PlanError as exc:
        _fail(request, exc)
    except PermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    return _back(request, "/")


@login_required
@require_POST
def task_blocker(request, task_pk):
    task = _task_for(request, task_pk)
    try:
        if request.POST.get("action") == "resolve":
            services.resolve_blocker(task, request.user, request.POST.get("comment", ""))
            messages.success(request, _("Блокер снят."))
        else:
            services.flag_blocker(task, request.user, request.POST.get("text", ""))
            messages.success(request, _("Сообщение о блокере отправлено руководителю и наставнику."))
    except services.PlanError as exc:
        _fail(request, exc)
    except PermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    return _back(request, reverse("plans:my_plan"))
