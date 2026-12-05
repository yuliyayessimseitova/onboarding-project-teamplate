from django.urls import path

from . import views

app_name = "assistant"

urlpatterns = [
    path("assistant/", views.chat_page, name="chat"),
    path("assistant/requests/", views.my_requests, name="my_requests"),
    path("assistant/confidential/", views.confidential, name="confidential"),
    path("hr/help/", views.hr_requests, name="hr_requests"),
    path("hr/confidential/", views.hr_confidential, name="hr_confidential"),
    path("hr/confidential/<int:user_id>/", views.hr_confidential_thread, name="hr_confidential_thread"),
]
