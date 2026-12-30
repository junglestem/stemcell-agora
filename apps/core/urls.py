from django.urls import path
from django.views.generic import RedirectView

from config.route_compat import legacy_path

from . import views

app_name = "core"


def build_patterns(*, owner_check=None, integration_catalog=None):
    guide_options = {"owner_check": owner_check, "system_references": integration_catalog is not None}
    dictionary_options = {"owner_check": owner_check, "integration_catalog": integration_catalog}
    dictionary_redirect = (
        path("help/schema/", views.bundle_dictionary_redirect)
        if integration_catalog is not None else legacy_path("help/schema/", "core:schema_dictionary")
    )
    return [
        path("healthz", views.healthz, name="healthz"),
        path("application/help/view", RedirectView.as_view(pattern_name="core:app_help_view", permanent=True)),
        path("help/user-guide/", views.app_help_view, guide_options, name="app_help_view"),
        legacy_path("help/", "core:app_help_view"),
        path("help/data-dictionary/", views.schema_dictionary, dictionary_options, name="schema_dictionary"),
        dictionary_redirect,
    ]


urlpatterns = build_patterns()
