from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("", views.home, name="home"),
    path("accounts/login/", views.LoginView.as_view(), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path(
        "accounts/password/",
        auth_views.PasswordChangeView.as_view(success_url="/accounts/password/done/"),
        name="password_change",
    ),
    path("accounts/password/done/", auth_views.PasswordChangeDoneView.as_view(), name="password_change_done"),
    path("profile/", views.profile, name="profile"),
    path("language/", views.set_language, name="set_language"),
    path("hr/", views.hr_home, name="hr_home"),
    path("hr/people/", views.hr_people, name="hr_people"),
    path("manager/", views.manager_home, name="manager_home"),
    path("mentor/", views.mentor_home, name="mentor_home"),
    path("me/", views.employee_home, name="employee_home"),
    path("people/<uuid:pk>/", views.person_detail, name="person_detail"),
    path("api/people/<uuid:pk>/", views.api_person, name="api_person"),
    path("tech/", views.tech_status, name="tech_status"),
]
