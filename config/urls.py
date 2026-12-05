from django.urls import include, path

from apps.core import views as core_views

urlpatterns = [
    path("health/", core_views.health, name="health"),
    path("hr/directories/", include("apps.directory.urls")),
    path("hr/integrations/", include("apps.integrations.urls")),
    path("hr/preboarding/", include("apps.preboarding.urls")),
    path("hr/automation/", include("apps.agent.urls")),
    path("", include("apps.plans.urls")),
    path("", include("apps.learning.urls")),
    path("", include("apps.mentoring.urls")),
    path("", include("apps.assistant.urls")),
    path("", include("apps.training.urls")),
    path("", include("apps.surveys.urls")),
    path("", include("apps.analytics.urls")),
    path("", include("apps.knowledge.urls")),
    path("", include("apps.accounts.urls")),
]
