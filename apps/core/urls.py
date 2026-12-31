from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("application/help/view", views.old_help),
    path("help/user-guide/", views.app_help_view, name="app_help_view"),
    path("help/", views.legacy_help),
    path("help/data-dictionary/", views.schema_dictionary, name="schema_dictionary"),
    path("help/schema-maps/", views.schema_maps, name="schema_maps"),
    path("help/schema/", views.legacy_dictionary),
]
