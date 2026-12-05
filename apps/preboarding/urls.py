from django.urls import path

from . import views

app_name = "preboarding"

urlpatterns = [
    path("", views.case_list, name="list"),
    path("new/", views.case_new, name="new"),
    path("suggest/", views.suggest, name="suggest"),
    path("<uuid:pk>/", views.case_detail, name="detail"),
    path("<uuid:pk>/action/<slug:action>/", views.case_action, name="action"),
    path("<uuid:pk>/requests/<uuid:req_id>/", views.request_status, name="request_status"),
]
