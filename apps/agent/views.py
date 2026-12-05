import datetime as dt
import time
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.accounts.models import RoleAssignment
from apps.accounts.views import role_required
from apps.directory.views import hr_org
from apps.integrations import gmail, google, mail

from . import clock, services, worker
from .models import Event, Job, OrgSettings, OutboxMessage, TestRecipient

Role = RoleAssignment.Role
HEARTBEAT = Path(settings.BASE_DIR) / "var" / "worker.lock"


def worker_alive() -> bool:
    """Worker держит блокировку var/worker.lock; проверяем, занята ли она."""
    import fcntl
    if not HEARTBEAT.exists():
        return False
    with open(HEARTBEAT) as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fh, fcntl.LOCK_UN)
        return False


@role_required(Role.HR)
@never_cache
def automation(request):
    org = hr_org(request)
    org_settings = OrgSettings.for_org(org)
    allowed, reason = services.sends_allowed(org)
    return render(request, "agent/automation.html", {
        "s": org_settings, "modes": OrgSettings.MailMode.choices,
        "recipients": TestRecipient.objects.filter(org=org, is_active=True),
        "env_allowlist": settings.DEMO_MAIL_ALLOWLIST, "effective_allowlist": mail.allowlist(org),
        "server_sends": settings.EXTERNAL_SENDS_ENABLED, "sends_allowed": allowed, "sends_reason": reason,
        "sim_now": clock.now(org), "simulated": clock.is_simulated(org), "worker_alive": worker_alive(),
        "gmail": gmail.connection(org), "google_configured": google.is_configured(),
        "gmail_redirect": gmail.redirect_uri(),
        "outbox": OutboxMessage.objects.filter(org=org).select_related("case")[:60],
        "manual": OutboxMessage.objects.filter(org=org, state=OutboxMessage.State.MANUAL),
        "events": Event.objects.filter(org=org).order_by("-created_at")[:20],
        "jobs": Job.objects.filter(org=org, status__in=["pending", "retry", "running"]).order_by("run_at")[:20],
    })


@role_required(Role.HR)
@require_POST
def update_settings(request):
    org = hr_org(request)
    s = OrgSettings.for_org(org)
    action = request.POST.get("action")
    if action == "mode":
        mode = request.POST.get("mail_mode")
        if mode in OrgSettings.MailMode.values:
            s.mail_mode = mode
            messages.success(request, _("Режим почты: %(m)s.") % {"m": s.get_mail_mode_display()})
    elif action == "pause":
        s.automation_paused = not s.automation_paused
        messages.warning(request, _("Автоматизация остановлена: новые действия не выполняются.") if s.automation_paused
                         else _("Автоматизация снова работает."))
    elif action == "simulation_sends":
        if request.POST.get("confirm") != "1" and not s.allow_sends_in_simulation:
            messages.error(request, _("Подтвердите галочкой: письма при ускоренном времени могут уйти пачкой."))
            return redirect("agent:automation")
        s.allow_sends_in_simulation = not s.allow_sends_in_simulation
    else:
        messages.error(request, _("Неизвестное действие."))
        return redirect("agent:automation")
    s.updated_by = request.user
    s.save()
    services.log(org, "settings_changed", f"Настройки автоматизации: {action}", actor=request.user,
                 mail_mode=s.mail_mode, paused=s.automation_paused, sim_sends=s.allow_sends_in_simulation)
    return redirect("agent:automation")


@role_required(Role.HR)
@require_POST
def recipient_add(request):
    org = hr_org(request)
    email = (request.POST.get("email") or "").strip().lower()
    try:
        validate_email(email)
    except ValidationError:
        messages.error(request, _("Неверный email."))
        return redirect("agent:automation")
    if mail.is_blocked(email):
        messages.error(request, _("Адреса example.com/.org/.net не могут быть тестовыми получателями."))
    elif request.POST.get("confirm") != "1":
        messages.error(request, _("Подтвердите галочкой, что это ваш адрес и вы согласны получать тестовые письма."))
    else:
        TestRecipient.objects.update_or_create(org=org, email=email, defaults={
            "is_active": True, "confirmed_by": request.user, "confirmed_at": timezone.now()})
        services.log(org, "recipient_confirmed", "Подтверждён тестовый адрес", actor=request.user)
        messages.success(request, _("Тестовый адрес подтверждён."))
    return redirect("agent:automation")


@role_required(Role.HR)
@require_POST
def recipient_remove(request, pk):
    org = hr_org(request)
    TestRecipient.objects.filter(org=org, pk=pk).update(is_active=False)
    services.log(org, "recipient_removed", "Тестовый адрес отключён", actor=request.user)
    return redirect("agent:automation")


@role_required(Role.HR)
@require_POST
def clock_advance(request):
    org = hr_org(request)
    days = {"day": 1, "week": 7, "month": 30}.get(request.POST.get("step"))
    if not days or request.POST.get("confirm") != "1":
        messages.error(request, _("Подтвердите перевод демо-времени галочкой."))
        return redirect("agent:automation")
    after = clock.advance(org, dt.timedelta(days=days), request.user)
    messages.success(request, _("Демо-время: %(t)s. Задания с наступившим сроком worker обработает по порядку.")
                     % {"t": timezone.localtime(after).strftime("%d.%m.%Y %H:%M")})
    return redirect("agent:automation")


@role_required(Role.HR)
@require_POST
def smoke_test(request):
    """Тестовое письмо — только после явного подтверждения владельца адреса."""
    org = hr_org(request)
    allowed, reason = services.sends_allowed(org)
    if not allowed:
        messages.error(request, reason)
        return redirect("agent:automation")
    if not gmail.is_connected(org):
        messages.error(request, _("Gmail не подключён."))
        return redirect("agent:automation")
    if request.POST.get("confirm") != "1":
        messages.error(request, _("Подтвердите отправку тестового письма галочкой."))
        return redirect("agent:automation")
    body = "Проверка отправки AI Onboarding. Если вы видите это письмо, тестовая почта настроена.\n"
    message, _created = services.enqueue_mail(org, "smoke", f"smoke:{int(time.time())}", mail.allowlist(org),
                                              "Проверка тестовой почты AI Onboarding", body)
    claimed = worker._claim(OutboxMessage, OutboxMessage.objects.filter(pk=message.pk, status="pending"))
    if claimed:
        worker.send_one(claimed)
        claimed.refresh_from_db()
        if claimed.state == OutboxMessage.State.ACCEPTED:
            messages.success(request, _("Письмо принято Gmail (id %(id)s). Проверьте входящие.")
                             % {"id": claimed.provider_message_id})
        else:
            messages.error(request, _("Письмо не отправлено: %(e)s") % {"e": claimed.last_error})
    return redirect("agent:automation")


@role_required(Role.HR)
@never_cache
def outbox_detail(request, pk):
    message = get_object_or_404(OutboxMessage, pk=pk, org=hr_org(request))
    preview_subject, preview_body = mail.test_wrapper(message.subject, message.body, message.logical_to,
                                                      message.logical_cc, message.logical_bcc)
    from apps.surveys.services import mask_tokens

    # Одноразовая exit-ссылка предназначена сотруднику: в просмотре HR токен скрыт.
    return render(request, "agent/outbox_detail.html", {"m": message, "preview_subject": preview_subject,
                                                        "preview_body": mask_tokens(preview_body)})


@role_required(Role.HR)
@require_POST
def outbox_reconcile(request, pk):
    """Ручная сверка письма с неоднозначным результатом (A32): без слепого повтора."""
    org = hr_org(request)
    message = get_object_or_404(OutboxMessage, pk=pk, org=org, state=OutboxMessage.State.MANUAL)
    decision = request.POST.get("decision")
    if decision == "sent":
        message.state, message.status = OutboxMessage.State.ACCEPTED, OutboxMessage.Status.SUCCEEDED
        message.last_error = "Отправка подтверждена вручную по папке «Отправленные»."
    elif decision == "retry":
        message.state, message.status = OutboxMessage.State.QUEUED, OutboxMessage.Status.PENDING
        message.available_at = timezone.now()
        message.last_error = "Повтор после ручной проверки: письмо не найдено в «Отправленных»."
    elif decision == "cancel":
        message.state, message.status = OutboxMessage.State.CANCELLED, OutboxMessage.Status.CANCELLED
    else:
        messages.error(request, _("Неизвестное решение."))
        return redirect("agent:outbox_detail", pk=pk)
    message.save()
    services.log(org, "outbox_reconciled", f"Ручная сверка письма: {decision}", case=message.case,
                 actor=request.user, outbox=str(message.pk))
    return redirect("agent:outbox_detail", pk=pk)
