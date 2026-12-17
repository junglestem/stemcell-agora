"""Canopy's URLconf. Mounted only when the request host is CANOPY_HOST.

Sign-on is the accounts login (included by name, not imported). The issuer, the
console, and the break-glass path stay on the Agora host.
"""
from django.urls import include, path

from . import registry, views

handler403 = "apps.canopy.views.closed"
handler404 = "apps.canopy.views.missing"

urlpatterns = [
    path("account/profile", views.my_settings),
    path("", include("apps.accounts.urls")),
    path("application/help/view", views.help_page, name="app_help_view"),
    path("", include("apps.core.urls")),
    path("", views.home, name="home"),
    path("administration/gateways/view", registry.browse, {"section": "gateways"}, name="admin_gateways_view"),
    path("registry/device-types/", views.create_device_type, name="create_device_type"),
    path("registry/device-types/<int:pk>/edit", views.update_device_type, name="update_device_type"),
    path("registry/gateways/", views.create_gateway, name="create_gateway"),
    path("registry/devices/", views.create_device, name="create_device"),
    path("registry/devices/<int:pk>/edit", views.update_device, name="update_device"),
    path("registry/devices/<int:pk>/rebind", views.rebind_sensor, name="rebind_sensor"),
    path("registry/twins/", views.create_twin, name="create_twin"),
    path("registry/twins/<int:pk>/edit", views.update_twin, name="update_twin"),
    path("registry/sensors/", views.create_sensor, name="create_sensor"),
    path("registry/<slug:section>/view", registry.browse, name="canopy_registry"),
    path("registry/<slug:section>/<int:pk>/", registry.browse, name="canopy_registry_detail"),
    path("registry/metrics/", views.create_metric, name="create_metric"),
    path("registry/thresholds/", views.set_threshold, name="set_threshold"),
    path("registry/targets/", views.create_notification_target, name="create_notification_target"),
    path("registry/routes/", views.route_threshold, name="route_threshold"),
    path("registry/credentials/", views.issue_credential, name="issue_credential"),
    path("registry/webhooks/", views.create_webhook, name="create_webhook"),
    path("control/endpoints/", views.declare_endpoint, name="declare_endpoint"),
    path("control/drafts/", views.draft_command, name="draft_command"),
    path("control/publish/", views.publish_command, name="publish_command"),
    path("control/cancel/", views.cancel_command, name="cancel_command"),
    path("grafana/", views.grafana, name="grafana"),
    path("broker/", views.broker, name="broker"),
]
