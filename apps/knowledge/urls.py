from django.urls import path

from . import views

app_name = "knowledge"

urlpatterns = [
    path("kb/", views.search, name="search"),
    path("kb/documents/<uuid:pk>/", views.document_detail, name="document"),
    path("kb/documents/<uuid:pk>/edit/", views.document_edit, name="document_edit"),
    path("kb/documents/<uuid:pk>/reviewed/", views.document_reviewed, name="document_reviewed"),
    path("kb/documents/<uuid:pk>/versions/", views.version_upload, name="version_upload"),
    path("kb/documents/<uuid:pk>/versions/<uuid:version_id>/decide/", views.version_decide, name="version_decide"),
    path("kb/documents/<uuid:pk>/versions/<uuid:version_id>/download/", views.download, name="download"),
    path("kb/documents/<uuid:pk>/dependencies/", views.dependency_add, name="dependency_add"),
    path("kb/documents/<uuid:pk>/dependencies/<uuid:dep_id>/reviewed/", views.dependency_reviewed,
         name="dependency_reviewed"),
    path("hr/kb/", views.documents, name="documents"),
    path("hr/kb/new/", views.document_new, name="document_new"),
    path("hr/kb/review/", views.monthly_review, name="review"),
    path("hr/kb/review/items/<int:item_id>/", views.review_item_action, name="review_item"),
]
