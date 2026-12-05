from django.urls import path

from . import views

app_name = "directory"

urlpatterns = [
    path("", views.index, name="index"),
    path("import/<uuid:batch_id>/", views.import_preview, name="import_preview"),
    path("import/<uuid:batch_id>/report/", views.import_report, name="import_report"),
    path("<slug:slug>/", views.entry_list, name="list"),
    path("<slug:slug>/new/", views.entry_edit, name="new"),
    path("<slug:slug>/export.xlsx", views.export_xlsx, name="export_xlsx"),
    path("<slug:slug>/export-sheets/", views.export_sheets, name="export_sheets"),
    path("<slug:slug>/import/", views.import_start, name="import_start"),
    path("<slug:slug>/<uuid:pk>/", views.entry_edit, name="edit"),
    path("<slug:slug>/<uuid:pk>/toggle/", views.entry_toggle, name="toggle"),
]
