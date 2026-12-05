from django.urls import path

from . import views

app_name = "mentoring"

urlpatterns = [
    path("team/network/<uuid:pk>/", views.team_network, name="team_network"),
    path("me/network/", views.my_network, name="my_network"),
    path("meetings/<uuid:pk>/", views.meeting_detail, name="meeting"),
    path("hr/absences/", views.hr_absences, name="hr_absences"),
    path("hr/absences/matrix/", views.hr_matrix, name="hr_matrix"),
    path("hr/absences/<uuid:pk>/", views.hr_absence, name="hr_absence"),
]
