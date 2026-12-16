"""Canopy's URLconf. Mounted only when the request host is CANOPY_HOST.

Sign-on is the accounts login (included by name, not imported). The issuer, the
console, and the break-glass path stay on the Agora host.
"""
from django.urls import include, path

from apps.core import views as core_views

from . import views

handler403 = "apps.canopy.views.closed"
handler404 = "apps.canopy.views.missing"

urlpatterns = [
    path("healthz", core_views.healthz, name="healthz"),
    path("", include("apps.accounts.urls")),
    path("", views.home, name="home"),
    path("registry/gateways/", views.create_gateway, name="create_gateway"),
    path("registry/devices/", views.create_device, name="create_device"),
    path("registry/twins/", views.create_twin, name="create_twin"),
    path("control/endpoints/", views.declare_endpoint, name="declare_endpoint"),
    path("control/drafts/", views.draft_command, name="draft_command"),
    path("control/publish/", views.publish_command, name="publish_command"),
    path("control/cancel/", views.cancel_command, name="cancel_command"),
    path("grafana/", views.grafana, name="grafana"),
    path("broker/", views.broker, name="broker"),
]
