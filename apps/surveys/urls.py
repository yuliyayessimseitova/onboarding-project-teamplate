from django.urls import path

from . import views

app_name = "surveys"

urlpatterns = [
    path("my/surveys/", views.my_surveys, name="my"),
    path("my/surveys/<uuid:pk>/", views.answer, name="answer"),
    path("exit/<str:token>/", views.exit_survey, name="exit"),
    path("hr/surveys/", views.hr_index, name="hr_index"),
    path("hr/surveys/responses/<uuid:pk>/", views.hr_response, name="hr_response"),
    path("hr/episodes/<uuid:pk>/terminate/", views.terminate, name="terminate"),
    path("hr/episodes/<uuid:pk>/offboarded/", views.offboarded, name="offboarded"),
    path("episodes/<uuid:pk>/complete/", views.complete, name="complete"),
    path("manager/surveys/", views.manager_summary, name="manager_summary"),
]
