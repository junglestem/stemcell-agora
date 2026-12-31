from django.apps import apps as django_apps
from django.conf import settings
from django.urls import reverse
from django.utils.functional import lazy

from apps.access import services as access
from apps.accounts import services as accounts
from apps.canopy import services as canopy
from apps.core import services as core
from apps.moab import services as moab
from apps.tenancy import services as tenancy

from .services import section_scope
from .views import base_context, open_tenant


def logo_theme(request):
    """The deployment tenant's theme, and its generated accent family when it has one.

    One resolution for every surface, including Analytics: tenant choice, then the registry, then mode
    (mode is the viewer's, applied in theme.js). SimpleTestCase forbids queries, and this processor runs
    on those pages too. They render the stock theme with no generated accent.
    """
    from django.db import connections

    if core.uses_default_theme(request) or type(connections["default"].cursor).__name__ == "_DatabaseFailure":
        return {
            "logo_theme_css": "", "logo_theme_label": "",
            "tenant_palette": core.resolve_tenant_theme(None), "tenant_logo_palette": False,
        }

    tenant = tenancy.deployment_tenant()
    row = core.logo_theme_for(tenant)
    if row is None:
        css, label = "", ""
    else:
        css, label = core.theme_css(row["light"], row["dark"]), core.theme_label(tenant.name)
    palette, logo_on = core.present_theme(core.resolve_tenant_theme(tenant))
    return {
        "logo_theme_css": css, "logo_theme_label": label,
        "tenant_palette": palette, "tenant_logo_palette": logo_on,
    }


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

    def link(label, route, *args, active=None, icon="file", section_query=False, urlconf="config.urls"):
        url = reverse(route, args=args, urlconf=urlconf)
        return {"label": label, "url": url, "icon": icon,
                "active": current == url or (active is not None and active),
                "section_route": section_query, "section_query": section_query}

    def group(label, children, icon):
        return {"label": label, "children": children, "icon": icon,
                "active": any(child["active"] for child in children)}

    home = {**link("Home", "console:home"), "section_route": True}
    if getattr(request, "urlconf", None):
        home = {**home, "url": settings.AGORA_ISSUER + "/", "active": False}
    primary = [home]
    bottom = []
    canopy_visible = canopy.reachable(user, request)
    moab_visible = moab.entitled(user)
    operator = tier in {"tenant_owner", "tenant_admin"}
    on_shell = (match.view_name or "").startswith("shell:")
    named = match.url_name

    section = match.kwargs.get("section")
    monitor = []
    if moab_visible:
        monitor.extend([
            {**link("Analytics", "shell:index", icon="explore", active=on_shell and named in {
                "index", "composer", "source", "ask", "rerun",
            }), "section_route": True},
        ])
    monitor.extend([
        link("Programs", "console:programs"),
        link("Tasks", "console:tasks"),
        link("Reports", "console:reports"),
    ])
    logs = []
    if operator and ctx.get("can_see_logs"):
        logs.append(link("Workflow events", "console:logs", icon="logs", active=ctx["nav_current"] == "logs"))
    if operator and ctx.get("can_see_audit"):
        logs.append(link("User events", "console:tenant_audit", icon="audit", active=ctx["nav_current"] == "audit"))
    if logs:
        monitor.append(group("Logs", logs, "scroll"))
    if canopy_visible:
        devices_active = section in {"devices", "device-types"} or named in {
            "create_device", "update_device", "legacy_create_device", "legacy_update_device",
            "create_device_type", "update_device_type", "legacy_create_device_type", "legacy_update_device_type",
        }
        monitor.append(group("Endpoint events", [
            link("Twins", "canopy_registry", "twins", section_query=True, icon="twins", active=section == "twins" or named in {
                "create_twin", "update_twin", "legacy_create_twin", "legacy_update_twin",
            }),
            link("Gateways", "admin_gateways_view", section_query=True, icon="radio", active=section == "gateways" or named in {
                "create_gateway", "legacy_create_gateway", "legacy_admin_gateways_view",
                "observe_gateway_edit", "observe_gateway_delete",
            }),
            link("Tags", "console:tags"),
            link("Sensors", "canopy_registry", "sensors", section_query=True, icon="cpu", active=section == "sensors" or named in {
                "create_sensor", "rebind_sensor", "legacy_create_sensor", "legacy_rebind_sensor",
            }),
            link("Devices", "canopy_registry", "devices", section_query=True, icon="cpu", active=devices_active),
        ], "observe"))
    primary.append(group("Monitor & Manage", monitor, "monitor"))

    health = []
    if canopy_visible:
        health.append(link("Thresholds", "canopy_thresholds", section_query=True, icon="slider", active=named in {
            "canopy_thresholds", "set_threshold", "legacy_set_threshold",
        }))
    if canopy_visible or ctx.get("can_see_sites"):
        health.append(link("Business events", "notifications:events", icon="flag", section_query=True))
    if canopy_visible:
        health.append(group("Notifications", [
            link("Targets", "canopy_targets", section_query=True, icon="target", active=named in {
                "canopy_targets", "create_notification_target", "legacy_create_notification_target",
            }),
            link("Routing", "canopy_routing", section_query=True, icon="route", active=named in {
                "canopy_routing", "route_threshold", "legacy_route_threshold",
            }),
        ], "bell"))
    if operator:
        health.append({**link("Integration health", "console:integration_health"), "section_route": True})
    if health:
        primary.append(group("Health & Events", health, "health"))

    configure = []
    if canopy_visible:
        configure.append(group("Telemetry", [
            link("Metrics", "canopy_metrics", active=named in {"create_metric", "legacy_create_metric"}),
        ], "chart"))
        configure.append(
            group("Conduits", [
                link("MQTT", "canopy_mqtt", icon="radio", active=named in {
                    "canopy_mqtt", "issue_credential", "legacy_issue_credential", "broker", "legacy_broker",
                }),
                link("Webhooks", "canopy_webhooks", icon="hook", active=named in {
                    "canopy_webhooks", "create_webhook", "legacy_create_webhook",
                }),
            ], "conduit"),
        )
    automations = []
    if operator:
        automations.extend([
            link("Workflows", "console:workflows"),
            link("Rules", "console:rules"),
        ])
    if ctx.get("can_see_units"):
        automations.append(link("Units & Measures", "console:units", active=ctx["nav_current"] == "units"))
    if automations:
        configure.append(group("Automations", automations, "route"))
    if tier == "tenant_owner":
        configure.append({**link("Integrations", "console:partner_integrations"), "section_route": True})
        configure.append(link("Models", "console:composer_models"))
        if django_apps.is_installed("apps.intake"):
            configure.append(link(
                "Client intakes", "intake:admin_list", section_query=True,
                active=match.view_name in {"intake:admin_detail", "intake:admin_start"},
            ))
    if configure:
        primary.append(group("Configure", configure, "configure"))

    organizations = []
    if ctx.get("can_see_people"):
        organizations.append(link("Users", "console:people", icon="users", active=ctx["nav_current"] == "people"))
        organizations.append(link("Departments", "console:departments", icon="departments", active=ctx["nav_current"] == "departments"))
    if ctx.get("can_see_sites"):
        organizations.append(link("Sites", "console:sites", icon="factory", active=ctx["nav_current"] == "sites"))
        organizations.append(link("Companies", "console:companies", icon="store", active=ctx["nav_current"] == "companies"))
    if organizations:
        primary.append(group("Organizations", organizations, "company"))

    guides = [
        link("User Guide", "core:app_help_view", icon="book"),
        link("Runbooks", "console:runbooks", icon="checklist"),
        {"label": "Privacy Policy", "url": "https://junglestem.com/privacy-policy/", "icon": "file", "active": False, "new_tab": True},
    ]
    if (getattr(request, "urlconf", None) or settings.ROOT_URLCONF) == "config.urls" and access.can_view_wiki(user):
        wiki = link("Wiki", "core:wiki_index", icon="book")
        wiki["active"] = current.startswith(wiki["url"])
        guides.append(wiki)
    bottom.append(group("Get Help", guides, "ask"))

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
    active = paths.get(current) or next((item for item in paths.values() if item["active"]), None)
    if match.view_name == "accounts:change_password":
        active = {"label": "Security", "trail": "Account / Security"}
    return {
        **ctx, "shell_primary": primary, "shell_bottom": bottom,
        "shell_search": list(paths.values()),
        "shell_current": active,
        "shell_section_scope": lazy(section_scope, str)(request),
        "shell_section_ttl": lazy(accounts.session_seconds_remaining, int)(request),
        "shell_tenant": tenant.name if tenant else None,
        "shell_logo": _shell_logo(tenant),
        "shell_logo_variants": tenancy.tenant_logo_variants(tenant),
        "shell_home": home["url"], "shell_has_moab": moab_visible, "shell_has_canopy": canopy_visible,
    }


def _shell_logo(tenant):
    """The sidebar src for this tenant's uploaded logo. None leaves the sidebar markup without a mark.

    `tenant_logo` is #209's read (#211 displays it). A non-URL, or a script or data URL, is treated as no logo.
    """
    if tenant is None:
        return None
    logo = tenancy.tenant_logo(tenant)
    if not isinstance(logo, str):
        return None
    logo = logo.strip()
    if not logo or logo.startswith("//"):
        return None
    scheme = logo.split(":", 1)[0].lower() if ":" in logo else ""
    if scheme and scheme not in {"http", "https"}:
        return None
    return logo
