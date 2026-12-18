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
    sites = link("Sites", "console:sites", active=ctx["nav_current"] == "sites")
    observe_sites = link("Sites", "console:observe_sites")
    canopy_visible = canopy.reachable(user, request)
    if canopy_visible:
        registry = [
            link("Gateways", "admin_gateways_view", active=(match.kwargs.get("section") == "gateways" or match.url_name in {
                "observe_gateway_edit", "observe_gateway_delete",
            })),
            group("Tags & Devices", [
                link("Devices", "canopy_registry", "devices", active=match.kwargs.get("section") == "devices"),
                link("Sensors", "canopy_registry", "sensors", active=match.kwargs.get("section") == "sensors"),
            ]),
            link("Device types", "canopy_registry", "device-types", active=match.kwargs.get("section") == "device-types"),
        ]
        if ctx.get("can_see_sites"):
            registry.append(observe_sites)
        primary.append(group("Observe", [
            group("Registry", registry),
            group("Telemetry", [
                link("Twins", "canopy_registry", "twins", active=match.kwargs.get("section") == "twins"),
                link("Metrics", "canopy_metrics"),
                link("Grafana dashboards", "canopy_grafana"),
            ]),
            group("Health & Events", [link("Thresholds", "canopy_thresholds"), link("Business events", "notifications:events")]),
            group("Notifications", [
                link("Targets", "canopy_targets"),
                link("Routing", "canopy_routing"),
            ]),
            group("Connections", [
                link("Broker configuration", "broker"),
                link("MQTT credentials", "canopy_mqtt"),
                link("Webhooks", "canopy_webhooks"),
            ]),
        ], "observe"))

    if not canopy_visible and ctx.get("can_see_sites"):
        primary.append(group("Observe", [
            group("Registry", [observe_sites]),
            group("Health & Events", [link("Business events", "notifications:events")]),
        ], "observe"))

    moab_visible = moab.entitled(user)
    if moab_visible:
        sources = [link(label, "shell:source", key) for key, label in moab.source_links(user)]
        sources.append(link("Documents", "shell:documents"))
        primary.append(group("Orient", [
            group("Boards", [link("Main board", "shell:index"), link("Pinned views", "shell:pinned")]),
            group("Ask", [
                link("Composer", "shell:composer"),
                link("Document questions", "shell:document_questions"),
            ], "ask"),
            group("Sources", sources),
        ], "explore"))

    if ctx.get("can_see_sites"):
        bottom.append(group("Sites & Companies", [
            sites, link("Companies", "console:companies", active=ctx["nav_current"] == "companies"),
        ], "company"))
    if ctx.get("can_see_people"):
        bottom.append(link("Users & Access", "console:people", active=ctx["nav_current"] == "people", icon="users"))
    bottom.append(link("Settings", "accounts:account_profile_view", active=match.url_name == "change_password", icon="settings"))
    guides = [link("Overview", "core:app_help_view")]
    if canopy_visible:
        guides.append(link("Canopy guide", "canopy_help"))
    if moab_visible:
        guides.extend([
            link("User guide", "moab_help:user_guide_viewer"),
            link("System overview", "moab_help:guide_viewer"),
        ])
    bottom.append(group("Help", guides, "ask") if len(guides) > 1 else link("Help", "core:app_help_view", icon="ask"))

    system = []
    if tier in {"tenant_owner", "tenant_admin"}:
        if ctx.get("can_see_logs"):
            system.append(link("Application logs", "console:logs"))
        if ctx.get("can_see_audit"):
            system.append(link("Audit", "console:tenant_audit"))
    if system:
        bottom.append(group("System", system, "system"))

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
