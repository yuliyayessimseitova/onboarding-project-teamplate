from django.urls import path

from . import agent_views, views

app_name = "agent"

urlpatterns = [
    path("", views.automation, name="automation"),
    path("settings/", views.update_settings, name="update_settings"),
    path("recipients/", views.recipient_add, name="recipient_add"),
    path("recipients/<int:pk>/remove/", views.recipient_remove, name="recipient_remove"),
    path("clock/", views.clock_advance, name="clock_advance"),
    path("smoke/", views.smoke_test, name="smoke_test"),
    path("outbox/<uuid:pk>/", views.outbox_detail, name="outbox_detail"),
    path("outbox/<uuid:pk>/reconcile/", views.outbox_reconcile, name="outbox_reconcile"),
    path("agent/", agent_views.journal, name="journal"),
    path("agent/settings/", agent_views.update_agent, name="update_agent"),
    path("agent/scan/", agent_views.scan_now, name="scan_now"),
    path("agent/audit/", agent_views.audit_log, name="audit"),
    path("agent/proposals/<uuid:pk>/", agent_views.decide, name="decide"),
]
