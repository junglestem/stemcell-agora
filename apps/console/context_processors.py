from django.conf import settings
from django.urls import reverse

from apps.access import services as access
from apps.canopy import services as canopy
from apps.moab import services as moab
from apps.tenancy import services as tenancy

from .views import base_context, open_tenant


def shell(request):
    user = getattr(request, "user", None)
    match = getattr(request, "resolver_match", None)
    if user is None or not user.is_authenticated or match is None:
        return {}

    if not getattr(request, "tenant", None):
        open_tenant(request)
    ctx = base_context(request)
    tenant = ctx["tenant"] or tenancy.deployment_tenant()
    tier, _ = access.access_resolver().access_for(user.pk)
    current = request.path_info

    def link(label, route, *args, active=None, icon="file"):
        url = reverse(route, args=args, urlconf="config.urls")
        return {"label": label, "url": url, "icon": icon,
                "active": current == url or (active is not None and active)}

    def group(label, children, icon="folder"):
        return {"label": label, "children": children, "icon": icon,
                "active": any(child["active"] for child in children)}

    home = link("Home", "console:home", icon="home")
    if getattr(request, "urlconf", None):
        home = {**home, "url": settings.AGORA_ISSUER + "/", "active": False}
    primary = [home]
    bottom = []
    canopy_visible = canopy.reachable(user, request)
    moab_visible = moab.entitled(user)
    operator = tier in {"tenant_owner", "tenant_admin"}
    on_shell = (match.view_name or "").startswith("shell:")
    named = match.url_name

    monitor = []
    if moab_visible:
        monitor.extend([
            link("Analytics", "shell:index", icon="explore", active=on_shell and named in {
                "index", "composer", "document_questions", "source", "ask", "rerun",
            }),
            link("Pinned views", "shell:pinned", icon="file", active=on_shell and named in {
                "pinned", "pin", "pin_create", "pin_rename", "pin_remove",
            }),
            link("Documents", "shell:documents", icon="file", active=on_shell and named in {
                "documents", "document_upload", "document_remove",
            }),
        ])
    logs = []
    if canopy_visible:
        logs.append(group("Telemetry", [
            link("Twins", "canopy_registry", "twins", active=match.kwargs.get("section") == "twins" or named in {
                "create_twin", "update_twin", "legacy_create_twin", "legacy_update_twin",
            }),
            link("Metrics", "canopy_metrics", active=named in {
                "canopy_metrics", "create_metric", "legacy_create_metric",
            }),
        ], "observe"))
    if operator and ctx.get("can_see_logs"):
        logs.append(link("Application logs", "console:logs", icon="system", active=ctx["nav_current"] == "logs"))
    if logs:
        monitor.append(group("Logs", logs, "system"))
    if monitor:
        primary.append(group("Monitor & Manage", monitor, "monitor"))

    health = []
    if canopy_visible:
        health.append(link("Thresholds", "canopy_thresholds", icon="health", active=named in {
            "canopy_thresholds", "set_threshold", "legacy_set_threshold",
        }))
    if canopy_visible or ctx.get("can_see_sites"):
        health.append(link("Business events", "notifications:events", icon="health"))
    if canopy_visible:
        health.append(group("Notifications", [
            link("Targets", "canopy_targets", active=named in {
                "canopy_targets", "create_notification_target", "legacy_create_notification_target",
            }),
            link("Routing", "canopy_routing", active=named in {
                "canopy_routing", "route_threshold", "legacy_route_threshold",
            }),
        ], "bell"))
    if operator and ctx.get("can_see_audit"):
        health.append(link("Audit", "console:tenant_audit", icon="system", active=ctx["nav_current"] == "audit"))
    if health:
        primary.append(group("Health & Events", health, "health"))

    if canopy_visible:
        primary.append(group("Configure", [
            group("Telemetry", [
                link("Gateways", "admin_gateways_view", active=(
                    match.kwargs.get("section") == "gateways" or named in {
                        "observe_gateway_edit", "observe_gateway_delete", "admin_gateways_view",
                        "create_gateway", "legacy_create_gateway", "legacy_admin_gateways_view",
                    }
                )),
                link("Devices", "canopy_registry", "devices", active=(
                    match.kwargs.get("section") == "devices" or named in {
                        "create_device", "update_device", "legacy_create_device", "legacy_update_device",
                    }
                )),
                link("Sensors", "canopy_registry", "sensors", active=(
                    match.kwargs.get("section") == "sensors" or named in {
                        "create_sensor", "rebind_sensor", "legacy_create_sensor", "legacy_rebind_sensor",
                    }
                )),
                link("Device types", "canopy_registry", "device-types", active=(
                    match.kwargs.get("section") == "device-types" or named in {
                        "create_device_type", "update_device_type",
                        "legacy_create_device_type", "legacy_update_device_type",
                    }
                )),
                group("MQTT broker", [
                    link("Broker configuration", "broker", active=named in {"broker", "legacy_broker"}),
                    link("MQTT credentials", "canopy_mqtt", active=named in {
                        "canopy_mqtt", "issue_credential", "legacy_issue_credential",
                    }),
                ]),
                link("Webhooks", "canopy_webhooks", active=named in {
                    "canopy_webhooks", "create_webhook", "legacy_create_webhook",
                }),
            ], "observe"),
        ], "configure"))

    organizations = []
    if ctx.get("can_see_sites"):
        organizations.append(link("Sites", "console:sites", icon="company", active=ctx["nav_current"] == "sites"))
        organizations.append(link("Companies", "console:companies", icon="company", active=ctx["nav_current"] == "companies"))
    if ctx.get("can_see_people"):
        organizations.append(link("Users", "console:people", icon="users", active=ctx["nav_current"] == "people"))
    if organizations:
        primary.append(group("Organizations", organizations, "company"))

    guides = [link("Overview", "core:app_help_view", icon="ask")]
    if canopy_visible:
        guides.append(link("Canopy guide", "canopy_help", icon="ask"))
    if moab_visible:
        guides.extend([
            link("User guide", "moab_help:user_guide_viewer", icon="ask"),
            link("System overview", "moab_help:guide_viewer", icon="ask"),
        ])
    bottom.append(group("Get Help", guides, "ask") if len(guides) > 1 else link("Get Help", "core:app_help_view", icon="ask"))
    bottom.append(link(
        "Settings", "accounts:account_profile_view", icon="settings",
        active=named in {"account_profile_view", "change_password"},
    ))

    paths = {}

    def collect(nodes, parents=()):
        for item in nodes:
            trail = (*parents, item["label"])
            if "url" in item:
                paths.setdefault(item["url"], {**item, "trail": " / ".join(trail)})
            else:
                collect(item["children"], trail)

    collect(primary)
    collect(bottom)
    teams = reverse("console:companies") if ctx.get("can_see_companies") else None
    active = paths.get(current) or next((item for item in paths.values() if item["active"]), None)
    if match.view_name == "accounts:change_password":
        active = {"label": "Security", "trail": "Settings / Security"}
    return {
        **ctx, "shell_primary": primary, "shell_bottom": bottom,
        "shell_search": list(paths.values()),
        "shell_current": active,
        "shell_tenant": tenant.name if tenant else None,
        "shell_home": home["url"], "shell_teams": teams, "shell_has_moab": moab_visible, "shell_has_canopy": canopy_visible,
    }
