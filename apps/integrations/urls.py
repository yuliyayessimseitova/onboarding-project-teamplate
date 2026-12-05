from django.urls import path

from . import views

app_name = "integrations"

urlpatterns = [
    path("", views.index, name="index"),
    path("google/connect/", views.connect, name="google_connect"),
    path("google/callback/", views.callback, name="google_callback"),
    path("google/disconnect/", views.disconnect, name="google_disconnect"),
    path("google/folders/", views.folder_add, name="folder_add"),
    path("google/folders/<uuid:pk>/toggle/", views.folder_toggle, name="folder_toggle"),
    path("google/sync/", views.sync, name="sync"),
    path("gmail/connect/", views.gmail_connect, name="gmail_connect"),
    path("gmail/callback/", views.gmail_callback, name="gmail_callback"),
    path("gmail/disconnect/", views.gmail_disconnect, name="gmail_disconnect"),
    path("calendar/connect/", views.gcal_connect, name="gcal_connect"),
    path("calendar/callback/", views.gcal_callback, name="gcal_callback"),
    path("calendar/disconnect/", views.gcal_disconnect, name="gcal_disconnect"),
]
