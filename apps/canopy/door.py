"""Observe routes and the retained Canopy-host compatibility paths."""
from django.urls import path

from config.route_compat import legacy_path

from . import registry, views

registry_routes = [
    path("registry/device-types/", views.create_device_type, name="create_device_type"),
    path("registry/device-types/<int:pk>/edit", views.update_device_type, name="update_device_type"),
    path("registry/gateways/", views.create_gateway, name="create_gateway"),
    path("registry/devices/", views.create_device, name="create_device"),
    path("registry/devices/<int:pk>/edit", views.update_device, name="update_device"),
    path("registry/devices/<int:pk>/rebind", views.rebind_sensor, name="rebind_sensor"),
    path("registry/twins/", views.create_twin, name="create_twin"),
    path("registry/twins/<int:pk>/edit", views.update_twin, name="update_twin"),
    path("registry/sensors/", views.create_sensor, name="create_sensor"),
    legacy_path("registry/<slug:section>/view", "canopy_registry"),
    legacy_path("registry/<slug:section>/<int:pk>/", "canopy_registry_detail"),
]

# Names that also exist on observe_routes are prefixed. The paths stay. Bare
# reverse() on the Canopy host then resolves the Observe registration.
legacy_routes = [
    path("administration/gateways/view", registry.browse, {"section": "gateways"}, name="legacy_admin_gateways_view"),
    path("registry/device-types/", views.create_device_type, name="legacy_create_device_type"),
    path("registry/device-types/<int:pk>/edit", views.update_device_type, name="legacy_update_device_type"),
    path("registry/gateways/", views.create_gateway, name="legacy_create_gateway"),
    path("registry/devices/", views.create_device, name="legacy_create_device"),
    path("registry/devices/<int:pk>/edit", views.update_device, name="legacy_update_device"),
    path("registry/devices/<int:pk>/rebind", views.rebind_sensor, name="legacy_rebind_sensor"),
    path("registry/twins/", views.create_twin, name="legacy_create_twin"),
    path("registry/twins/<int:pk>/edit", views.update_twin, name="legacy_update_twin"),
    path("registry/sensors/", views.create_sensor, name="legacy_create_sensor"),
    path("registry/<slug:section>/view", registry.browse, name="legacy_canopy_registry"),
    path("registry/<slug:section>/<int:pk>/", registry.browse, name="legacy_canopy_registry_detail"),
    path("registry/metrics/", views.create_metric, name="legacy_create_metric"),
    path("registry/thresholds/", views.set_threshold, name="legacy_set_threshold"),
    path("registry/targets/", views.create_notification_target, name="legacy_create_notification_target"),
    path("registry/routes/", views.route_threshold, name="legacy_route_threshold"),
    path("registry/credentials/", views.issue_credential, name="legacy_issue_credential"),
    path("registry/webhooks/", views.create_webhook, name="legacy_create_webhook"),
    path("control/endpoints/", views.declare_endpoint, name="declare_endpoint"),
    path("control/drafts/", views.draft_command, name="draft_command"),
    path("control/publish/", views.publish_command, name="publish_command"),
    path("control/cancel/", views.cancel_command, name="cancel_command"),
    path("grafana/", views.grafana, name="legacy_grafana"),
    path("broker/", views.broker, name="legacy_broker"),
]

shell_routes = [
    path("monitor/telemetry/gateways/", registry.browse, {"section": "gateways"}, name="admin_gateways_view"),
    path("configure/telemetry/metrics/", views.home, {"panel": "metrics"}, name="canopy_metrics"),
    path("configure/telemetry/metrics/add/", views.create_metric, name="create_metric"),
    legacy_path("monitor/telemetry/metrics/", "canopy_metrics"),
    path("health/thresholds/", views.home, {"panel": "thresholds"}, name="canopy_thresholds"),
    path("health/notifications/targets/", views.home, {"panel": "targets"}, name="canopy_targets"),
    path("health/notifications/routing/", views.home, {"panel": "routing"}, name="canopy_routing"),
    path("configure/conduits/mqtt/", views.home, {"panel": "mqtt"}, name="canopy_mqtt"),
    path("configure/conduits/webhooks/", views.home, {"panel": "webhooks"}, name="canopy_webhooks"),
    path("monitor/telemetry/<slug:section>/", registry.browse, name="canopy_registry"),
    path("monitor/telemetry/<slug:section>/<int:pk>/", registry.browse, name="canopy_registry_detail"),
]

observe_routes = [
    path("", views.home, name="home"),
    legacy_path("registry/gateways/view", "admin_gateways_view"),
    path("registry/gateways/<int:pk>/edit", views.observe_gateway_edit, name="observe_gateway_edit"),
    path("registry/gateways/<int:pk>/delete", views.observe_gateway_delete, name="observe_gateway_delete"),
    *registry_routes,
    legacy_path("telemetry/metrics/", "canopy_metrics"),
    legacy_path("telemetry/metrics/add/", "create_metric"),
    path("telemetry/grafana/", views.home, {"panel": "grafana"}, name="canopy_grafana"),
    path("telemetry/grafana/download/", views.grafana, name="grafana"),
    legacy_path("health/thresholds/", "canopy_thresholds"),
    path("health/thresholds/set/", views.set_threshold, name="set_threshold"),
    legacy_path("notifications/targets/", "canopy_targets"),
    path("notifications/targets/add/", views.create_notification_target, name="create_notification_target"),
    legacy_path("notifications/routing/", "canopy_routing"),
    path("notifications/routing/set/", views.route_threshold, name="route_threshold"),
    path("connections/broker/", views.broker, name="broker"),
    legacy_path("connections/mqtt/", "canopy_mqtt"),
    path("connections/mqtt/issue/", views.issue_credential, name="issue_credential"),
    legacy_path("connections/webhooks/", "canopy_webhooks"),
    path("connections/webhooks/add/", views.create_webhook, name="create_webhook"),
]
