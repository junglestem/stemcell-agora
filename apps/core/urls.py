from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("application/help/view", views.app_help_view, name="app_help_view"),  # Canopy's path and URL name (apps/pages/urls.py)
    path(".well-known/stemcell-suite.json", views.suite_registry, name="suite_registry"),
]
