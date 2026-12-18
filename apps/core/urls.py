from django.urls import path
from django.views.generic import RedirectView

from . import views

app_name = "core"

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("application/help/view", RedirectView.as_view(pattern_name="core:app_help_view", permanent=True)),
    path("help/", views.app_help_view, name="app_help_view"),
    path("help/schema/", views.schema_dictionary, name="schema_dictionary"),
    path("help/runbooks/", views.runbooks, name="runbooks"),
]
