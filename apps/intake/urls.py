from django.urls import path

from . import views

app_name = "intake"

urlpatterns = [
    path("client-intake/", views.landing, name="landing"),
    path("client-intake/start/", views.start, name="start"),
    path("client-intake/calendly/", views.calendly, name="calendly"),
    path("client-intake/julia/", views.julia, name="julia"),
    path("client-intake/r/<str:token>/", views.form, name="form"),
    path("client-intake/r/<str:token>/logos/<str:mode>/upload/", views.logo_upload, name="logo_upload"),
    path("client-intake/r/<str:token>/logos/<str:mode>/remove/", views.logo_remove, name="logo_remove"),
    path("client-intake/r/<str:token>/logos/<int:document_id>/", views.logo_preview, name="logo_preview"),
    path("client-intake/r/<str:token>/documents/", views.upload_document, name="upload_document"),
    path("client-intake/r/<str:token>/documents/<int:document_id>/delete/", views.delete_document, name="delete_document"),
    path("client-intake/r/<str:token>/field/", views.field, name="field"),
    path("client-intake/r/<str:token>/save/", views.save, name="save"),
    path("client-intake/r/<str:token>/add/", views.add, name="add"),
    path("client-intake/r/<str:token>/remove/", views.remove, name="remove"),
    path("console/client-intakes/", views.admin_list, name="admin_list"),
    path("console/client-intakes/start/", views.admin_start, name="admin_start"),
    path("console/client-intakes/<uuid:record_id>/", views.admin_detail, name="admin_detail"),
    path("console/client-intakes/<uuid:record_id>/archive/", views.admin_archive, name="admin_archive"),
    path("console/client-intakes/<uuid:record_id>/unarchive/", views.admin_unarchive, name="admin_unarchive"),
    path("console/client-intakes/<uuid:record_id>/delete/", views.admin_delete, name="admin_delete"),
    path("console/client-intakes/<uuid:record_id>/documents/<int:document_id>/", views.admin_document, name="admin_document"),
    path("console/client-intakes/<uuid:record_id>/export/", views.admin_export, name="admin_export"),
]
