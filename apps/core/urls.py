from django.urls import path
from django.views.generic import RedirectView

from config.route_compat import legacy_path

from . import views

app_name = "core"

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("application/help/view", RedirectView.as_view(pattern_name="core:app_help_view", permanent=True)),
    path("help/user-guide/", views.app_help_view, name="app_help_view"),
    legacy_path("help/", "core:app_help_view"),
    path("help/data-dictionary/", views.schema_dictionary, name="schema_dictionary"),
    legacy_path("help/schema/", "core:schema_dictionary"),
]
