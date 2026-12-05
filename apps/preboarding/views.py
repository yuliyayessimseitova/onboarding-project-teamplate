from django.contrib import messages
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts.models import RoleAssignment
from apps.accounts.views import role_required
from apps.agent import clock
from apps.agent.models import Job
from apps.directory.models import EquipmentPackage, JobProfile, Location, MentorProfile
from apps.directory.views import hr_org
from apps.knowledge import services as kb
from apps.knowledge.models import Document

from . import services
from .forms import ChangeDateForm, FlagsForm, PreboardingForm, StartForm, WithdrawForm
from .models import PreboardingCase, ServiceRequest

Role = RoleAssignment.Role


@role_required(Role.HR)
@never_cache
def case_list(request):
    org = hr_org(request)
    cases = PreboardingCase.objects.filter(org=org).select_related("episode__employee", "job_profile", "location")
    show = request.GET.get("show", "active")
    if show == "active":
        cases = cases.exclude(status__in=[PreboardingCase.Status.CANCELLED, PreboardingCase.Status.STARTED])
    rows = [{"case": c, "ready": services.readiness(c)} for c in cases.prefetch_related("requests")]
    return render(request, "preboarding/list.html", {"rows": rows, "show": show, "today": clock.today(org)})


@role_required(Role.HR)
@require_http_methods(["GET", "POST"])
@never_cache
def case_new(request):
    org = hr_org(request)
    form = PreboardingForm(request.POST or None, request.FILES or None, org=org)
    if request.method == "POST" and form.is_valid():
        data = dict(form.cleaned_data)
        if data.get("plan_source") == "jd_upload":
            job_title = data["job_profile"].title if data["job_profile"] else data["new_job_title"]
            doc = kb.create_document(org, f"Должностная инструкция: {job_title}", data["jd_file"].name,
                                     data["jd_content"], request.user, kind=Document.Kind.JOB_DESCRIPTION)
            data["plan_document"] = doc
            if doc.latest_version.extraction_status != "ok":
                data["plan_status"] = PreboardingCase.PlanStatus.NEEDS_INFO
        case = services.create_case(org, data, request.user)
        if data.get("plan_document") and case.job_profile:
            kb.add_dependency(data["plan_document"], case.job_profile)
        if case.is_launched:
            messages.success(request, _("Случай создан. Оффер принят и дата подтверждена — заявки службам будут "
                                        "созданы автоматически в течение минуты."))
        else:
            messages.info(request, _("Случай создан. Подготовка начнётся, когда будут отмечены оба пункта: "
                                     "«оффер принят» и «дата подтверждена»."))
        return redirect("preboarding:detail", pk=case.pk)
    return render(request, "preboarding/form.html", {"form": form})


@role_required(Role.HR)
@require_GET
def suggest(request):
    """Подсказки для формы по должности и локации — только из справочников своей организации."""
    org = hr_org(request)
    result = {}
    job = JobProfile.objects.filter(org=org, pk=request.GET.get("job") or None).select_related(
        "department__head").first()
    if job:
        dept = job.department
        if dept:
            result["department"] = str(dept.pk)
            if dept.head:
                result["manager"] = str(dept.head.pk)
        mentors = MentorProfile.objects.filter(org=org, is_active=True, job_profiles=job).select_related("employee")
        main = mentors.filter(is_backup=False).first()
        backup = mentors.filter(is_backup=True).first()
        if main:
            result["mentor"] = str(main.employee.pk)
        if backup:
            result["backup_mentor"] = str(backup.employee.pk)
        packages = EquipmentPackage.objects.filter(org=org, is_active=True).filter(Q(job_profile=job) |
                                                                                   Q(job_profile__isnull=True))
        result["packages"] = [str(p.pk) for p in packages]
        result["safety_required"] = job.safety_clearance_required
    location = Location.objects.filter(org=org, pk=request.GET.get("location") or None).first()
    if location and location.greeter:
        result["greeter"] = str(location.greeter.pk)
    return JsonResponse(result)


def _case_or_404(request, pk):
    return get_object_or_404(PreboardingCase.objects.select_related("episode__employee", "episode__manager",
                                                                    "episode__mentor", "location", "job_profile"),
                             pk=pk, org=hr_org(request))


@role_required(Role.HR)
@never_cache
def case_detail(request, pk):
    case = _case_or_404(request, pk)
    org = case.org
    return render(request, "preboarding/detail.html", {
        "case": case, "ready": services.readiness(case),
        "requests": case.requests.select_related("service_contact", "assignee"),
        "outbox": case.outbox.all()[:50], "activity": case.activity.select_related("actor")[:60],
        "jobs": case.jobs.order_by("run_at")[:40],
        "flags_form": FlagsForm(initial={"offer_accepted": case.offer_accepted, "date_confirmed": case.date_confirmed}),
        "date_form": ChangeDateForm(org=org), "withdraw_form": WithdrawForm(),
        "start_form": StartForm(initial={"actual_date": clock.today(org)}),
        "request_statuses": ServiceRequest.Status.choices, "sim_now": clock.now(org),
        "simulated": clock.is_simulated(org), "job_statuses": Job.Status,
    })


@role_required(Role.HR)
@require_POST
def case_action(request, pk, action):
    case = _case_or_404(request, pk)
    try:
        if action == "flags":
            form = FlagsForm(request.POST)
            form.is_valid()
            services.set_flags(case, form.cleaned_data["offer_accepted"], form.cleaned_data["date_confirmed"],
                               request.user)
            messages.success(request, _("Статусы оффера и даты сохранены."))
        elif action == "date":
            form = ChangeDateForm(request.POST, org=case.org)
            if not form.is_valid():
                for errors in form.errors.values():
                    messages.error(request, "; ".join(errors))
            else:
                services.change_start(case, form.cleaned_data["start_at"], request.user, form.cleaned_data["reason"])
                messages.success(request, _("Дата выхода изменена. Сроки заявок и проверки будут пересчитаны."))
        elif action == "withdraw":
            form = WithdrawForm(request.POST)
            if not form.is_valid():
                messages.error(request, _("Укажите причину и подтвердите отказ."))
            else:
                services.withdraw(case, request.user, form.cleaned_data["reason"])
                messages.success(request, _("Подготовка остановлена. Будущие письма и задания отменены."))
        elif action == "start":
            form = StartForm(request.POST)
            if form.is_valid():
                services.confirm_actual_start(case, form.cleaned_data["actual_date"], request.user)
                messages.success(request, _("Фактический выход подтверждён."))
        else:
            messages.error(request, _("Неизвестное действие."))
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("preboarding:detail", pk=case.pk)


@role_required(Role.HR)
@require_POST
def request_status(request, pk, req_id):
    case = _case_or_404(request, pk)
    req = get_object_or_404(ServiceRequest, pk=req_id, case=case)
    try:
        services.set_request_status(req, request.POST.get("status", ""), request.user,
                                    (request.POST.get("note") or "").strip())
    except ValueError as exc:
        messages.error(request, str(exc))
    from django.urls import reverse
    return redirect(reverse("preboarding:detail", kwargs={"pk": case.pk}) + "#requests")
