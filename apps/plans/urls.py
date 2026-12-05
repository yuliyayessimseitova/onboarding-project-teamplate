from django.urls import path

from . import views

app_name = "plans"

urlpatterns = [
    path("hr/plans/", views.hr_list, name="hr_list"),
    path("hr/plans/new/<uuid:episode_pk>/", views.create_for_episode, name="create"),
    path("hr/plans/profiles/", views.profiles, name="profiles"),
    path("plans/profiles/<uuid:job_pk>/", views.profile_edit, name="profile_edit"),
    path("hr/plans/templates/", views.templates_list, name="templates"),
    path("hr/plans/templates/<uuid:pk>/", views.template_detail, name="template_detail"),
    path("manager/plans/", views.manager_list, name="manager_list"),
    path("me/plan/", views.my_plan, name="my_plan"),
    path("plans/<uuid:pk>/", views.detail, name="detail"),
    path("plans/<uuid:pk>/v/<int:number>/", views.version_view, name="version"),
    path("plans/<uuid:pk>/edit/", views.edit, name="edit"),
    path("plans/<uuid:pk>/export.xlsx", views.export_xlsx, name="export"),
    path("plans/<uuid:pk>/import/", views.import_xlsx, name="import"),
    path("plans/<uuid:pk>/do/<slug:name>/", views.action, name="action"),
    path("plans/<uuid:pk>/tasks/<uuid:task_pk>/move/", views.task_move, name="task_move"),
    path("plans/tasks/<uuid:task_pk>/status/", views.task_status, name="task_status"),
    path("plans/tasks/<uuid:task_pk>/submit/", views.task_submit, name="task_submit"),
    path("plans/tasks/<uuid:task_pk>/confirm/", views.task_confirm, name="task_confirm"),
    path("plans/tasks/<uuid:task_pk>/blocker/", views.task_blocker, name="task_blocker"),
]
