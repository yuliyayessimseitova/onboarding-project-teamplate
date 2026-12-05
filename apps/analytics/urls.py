from django.urls import path

from . import views

app_name = "analytics"

urlpatterns = [
    path("hr/analytics/", views.dashboard, {"kind": "hr"}, name="hr_dashboard"),
    path("manager/analytics/", views.dashboard, {"kind": "team"}, name="team_dashboard"),
    path("analytics/<str:kind>/metric/<str:key>/", views.drilldown, name="drilldown"),
    path("analytics/<str:kind>/quality/", views.quality, name="quality"),
    path("analytics/<str:kind>/passport/", views.passport_view, name="passport"),
    path("analytics/<str:kind>/briefs/", views.briefs, name="briefs"),
    path("hr/analytics/snapshot/", views.snapshot, {"kind": "hr"}, name="snapshot"),
    path("episodes/<uuid:pk>/milestones/", views.milestones, name="milestones"),
    path("risks/", views.risks, name="risks"),
    path("risks/<uuid:pk>/", views.risk_detail, name="risk_detail"),
    path("hr/lab/", views.lab_index, name="lab"),
    path("hr/lab/<uuid:pk>/", views.lab_detail, name="lab_detail"),
    path("hr/roi/", views.roi_view, name="roi"),
]
