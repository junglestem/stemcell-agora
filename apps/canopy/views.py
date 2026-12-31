"""Server-rendered Canopy door. Every change goes through apps.canopy.services."""
import json

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST
from django.views.decorators.vary import vary_on_headers

from apps.console import services as console
from apps.core.stat_table import count_label, sort_state

from . import registry, services
from .validators import DEFAULT_OFFLINE_TIMEOUT_MINUTES, DEFAULT_TOPIC_TEMPLATE


def closed(request, exception=None):
    return render(request, "canopy/closed.html", status=403)


def missing(request, exception=None):
    return render(request, "canopy/missing.html", status=404)


def _closed(request):
    if not services.reachable(request.user, request):
        return closed(request)
    return None


def _action_name(request):
    """Legacy paths keep these names with a prefix. The view still keys off the Observe name."""
    name = request.resolver_match.url_name or ""
    return name.removeprefix("legacy_")


def _ordered(rows, key, direction, value):
    return sorted(rows, key=value, reverse=direction == "desc")


def _target_table(request, targets):
    columns, key, direction = sort_state(
        request, (("address", "Address", "asc"),), default="address", default_dir="asc", param="target_sort",
    )
    ordered = _ordered(targets, key, direction, lambda row: row.address.lower())
    empty = None if ordered else {
        "icon": "target",
        "heading": "No targets yet",
        "body": "Add an address and an alert can be sent there.",
        "action_url": "#add-target",
        "action_label": "Add target",
    }
    return ordered, {
        "section_title": "Targets",
        "section_info": "Targets are the addresses an alert is sent to.",
        "stats": [{"icon": "target", "label": "Targets", "value": len(ordered)}],
        "count_label": count_label(len(ordered), "Target"),
        "columns": columns,
        "rows_template": "canopy/_target_rows.html",
        "empty": empty,
    }


def _route_table(request, routes, targets, thresholds):
    columns, key, direction = sort_state(
        request,
        (("twin", "Twin", "asc"), ("metric", "Metric", "asc"), ("address", "Target", "asc")),
        default="twin", default_dir="asc", param="route_sort",
    )

    def value(route):
        if key == "metric":
            return route.threshold.metric.key.lower()
        if key == "address":
            return route.target.address.lower()
        return route.threshold.twin.label.lower()

    ordered = _ordered(routes, key, direction, value)
    empty = None if ordered else {
        "icon": "route",
        "heading": "No routes",
        "body": "Bind a threshold to a target to send an alert.",
        "action_url": "#route-threshold" if targets and thresholds else "",
        "action_label": "Route threshold",
    }
    return ordered, {
        "section_title": "Routes",
        "section_info": "Routing binds a threshold to a target.",
        "stats": [
            {"icon": "route", "label": "Routes", "value": len(ordered)},
            {"icon": "target", "label": "Targets", "value": len(targets)},
            {"icon": "slider", "label": "Thresholds", "value": len(thresholds)},
        ],
        "count_label": count_label(len(ordered), "Route"),
        "columns": columns,
        "rows_template": "canopy/_route_rows.html",
        "empty": empty,
    }


def _page(request, **extra):
    user = request.user
    panels = {
        "create_metric": "metrics", "set_threshold": "thresholds",
        "create_notification_target": "targets", "route_threshold": "routing",
        "issue_credential": "mqtt", "create_webhook": "webhooks",
    }
    if "panel" not in extra:
        extra["panel"] = panels.get(_action_name(request))
    extra.setdefault("legacy_commands", request.path_info.startswith("/control/"))
    if extra.get("panel") == "mqtt":
        extra.update(services.broker_files(user, request))
    thresholds = services.list_thresholds(user, request)
    targets, target_table = _target_table(request, services.list_notification_targets(user, request))
    # Routes are listed only where the table card is rendered. Other panels do not query them.
    routes, route_table = (), None
    if extra.get("panel") == "routing" or extra.get("legacy_commands"):
        routes, route_table = _route_table(request, services.list_routes(user, request), targets, thresholds)
    context = {
        "canopy_navigation": True,
        "registry_navigation": registry.navigation(),
        "gateways": services.list_gateways(user, request),
        "devices": services.list_devices(user, request),
        "device_types": services.list_device_types(user, request),
        "sensors": services.list_sensors(user, request),
        "metrics": services.list_metrics(user, request),
        "twins": services.list_twins(user, request),
        "thresholds": thresholds,
        "targets": targets,
        "routes": routes,
        "target_table": target_table,
        "route_table": route_table,
        "tenants": services.actor_tenants(user, request),
        "commands": services.list_commands(user, request) if extra["legacy_commands"] else (),
        "locations": services.actor_locations(user, request),
        **extra,
    }
    if request.method == "GET" and not extra["legacy_commands"] and extra["panel"] in {"thresholds", "targets", "routing"}:
        return console.render_section(request, "canopy/home.html", "canopy/_home_section.html", context)
    response = render(request, "canopy/home.html", context)
    if extra.get("issued_secret"):
        response["Cache-Control"] = "no-store"
    return response


def _object(raw, error):
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise services.Refused(error) from exc
    if not isinstance(value, dict):
        raise services.Refused(error)
    return value


@login_required
@require_http_methods(["GET"])
@never_cache
@vary_on_headers("HX-Request", "X-ABOS-Section")
def home(request, panel=None, legacy_commands=False):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    if panel == "grafana":
        return redirect("canopy_metrics")
    return _page(request, panel=panel, legacy_commands=legacy_commands)


@login_required
@require_http_methods(["GET"])
def help_page(request):
    return render(request, "canopy/help.html", {"canopy_navigation": services.reachable(request.user, request)})


def _flag(data, name, default):
    """A checkbox is absent when cleared. Forms that own the field send ``name_present``."""
    if f"{name}_present" not in data and name not in data:
        return default
    return data.get(name) == "on"


def _detail_pk(request):
    if request.POST.get("return_detail") != "1":
        return None
    raw = request.POST.get("detail_pk") or request.POST.get("twin_id")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _act(request, fn, *, section=None):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    registry_page = section and request.POST.get("registry_page") == "1"
    detail_pk = _detail_pk(request) if section else None
    try:
        fn()
    except services.Missing:
        error = "That record is not available."
    except services.Refused as exc:
        error = exc.error_class
    else:
        if detail_pk is not None:
            return redirect("canopy_registry_detail", section, detail_pk)
        if request.path_info.startswith("/control/"):
            return redirect("/")
        destination = {
            "create_metric": "canopy_metrics", "set_threshold": "canopy_thresholds",
            "create_notification_target": "canopy_targets", "route_threshold": "canopy_routing",
        }.get(_action_name(request), "home")
        return redirect(registry.list_url(section) if registry_page else destination)
    if detail_pk is not None:
        return registry.page(request, section, detail_pk, error=error)
    if registry_page:
        return registry.page(request, section, error=error)
    return _page(request, error=error)


def _save(request, section, pk, fn):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    try:
        fn()
    except services.Missing:
        return registry.page(request, section, pk, error="That record is not available.")
    except services.Refused as exc:
        return registry.page(request, section, pk, error=exc.error_class)
    return redirect("canopy_registry_detail", section, pk)


@login_required
@require_POST
def create_device_type(request):
    data = request.POST
    return _act(request, lambda: services.create_device_type(
        request.user, key=data.get("key", ""), label=data.get("label", ""),
        role=data.get("role") or "gateway_sensor",
        default_transport=data.get("default_transport") or "mqtt",
        offline_timeout_minutes=data.get("offline_timeout_minutes") or DEFAULT_OFFLINE_TIMEOUT_MINUTES,
        topic_template=data.get("topic_template") or DEFAULT_TOPIC_TEMPLATE,
        active=_flag(data, "active", True), request=request,
    ), section="device-types")


@login_required
@require_POST
def update_device_type(request, pk):
    data = request.POST
    return _save(request, "device-types", pk, lambda: services.update_device_type(
        request.user, pk, label=data.get("label", ""), role=data.get("role", ""),
        default_transport=data.get("default_transport", ""),
        offline_timeout_minutes=data.get("offline_timeout_minutes", ""),
        topic_template=data.get("topic_template", ""), active=_flag(data, "active", False), request=request,
    ))


@login_required
@require_POST
def create_gateway(request):
    data = request.POST
    return _act(request, lambda: services.create_gateway(
        request.user, location_id=data.get("location_id"), identifier=data.get("identifier", ""),
        hostname=data.get("hostname", ""), zone=data.get("zone", ""), name=data.get("name", ""),
        active=_flag(data, "active", True),
        offline_timeout_minutes=data.get("offline_timeout_minutes") or DEFAULT_OFFLINE_TIMEOUT_MINUTES,
        status_publish_topic=data.get("status_publish_topic", ""), request=request,
    ), section="gateways")


@login_required
@require_POST
def create_device(request):
    data = request.POST
    return _act(request, lambda: services.create_device(
        request.user, device_type_key=data.get("device_type", ""),
        gateway_id=data.get("gateway_id"), identifier=data.get("identifier", ""),
        name=data.get("name", ""), transport=data.get("transport", ""),
        offline_timeout_minutes=data.get("offline_timeout_minutes") or None,
        control_enabled=_flag(data, "control_enabled", False), active=_flag(data, "active", True),
        request=request,
    ), section="devices")


@login_required
@require_POST
def update_device(request, pk):
    data = request.POST
    return _save(request, "devices", pk, lambda: services.update_device(
        request.user, pk, name=data.get("name", ""), device_type_key=data.get("device_type", ""),
        gateway_id=data.get("gateway_id"), transport=data.get("transport", ""),
        offline_timeout_minutes=data.get("offline_timeout_minutes") or None,
        control_enabled=_flag(data, "control_enabled", False), active=_flag(data, "active", False),
        request=request,
    ))


@login_required
@require_POST
def create_twin(request):
    data = request.POST
    return _act(request, lambda: services.create_twin(
        request.user, location_id=data.get("location_id"), label=data.get("label", ""),
        code=data.get("code", ""), kind=data.get("kind") or "generic",
        description=data.get("description", ""), active=_flag(data, "active", True), request=request,
    ), section="twins")


@login_required
@require_POST
def update_twin(request, pk):
    data = request.POST
    return _save(request, "twins", pk, lambda: services.update_twin(
        request.user, pk, location_id=data.get("location_id"), label=data.get("label", ""),
        code=data.get("code", ""), kind=data.get("kind") or "generic",
        description=data.get("description", ""), active=_flag(data, "active", False), request=request,
    ))


@login_required
@require_POST
def create_sensor(request):
    data = request.POST
    section = "devices" if data.get("return_detail") == "1" else "sensors"
    return _act(request, lambda: services.create_sensor(
        request.user, device_id=data.get("device_id"), key=data.get("key", ""),
        twin_id=data.get("twin_id") or None, request=request,
    ), section=section)


@login_required
@require_POST
def rebind_sensor(request, pk):
    data = request.POST
    return _save(request, "devices", pk, lambda: services.rebind_sensor(
        request.user, data.get("sensor_id"), device_id=pk, twin_id=data.get("twin_id") or None,
        request=request,
    ))


@login_required
@require_POST
def create_metric(request):
    return _act(request, lambda: services.create_metric(
        request.user, device_type_key=request.POST.get("device_type", ""),
        key=request.POST.get("key", ""), unit=request.POST.get("unit", ""), request=request,
    ))


@login_required
@require_POST
def set_threshold(request):
    section = "twins" if request.POST.get("return_detail") == "1" else None
    return _act(request, lambda: services.set_threshold(
        request.user, twin_id=request.POST.get("twin_id"), metric_key=request.POST.get("metric_key", ""),
        lower=request.POST.get("lower") or None, upper=request.POST.get("upper") or None, request=request,
    ), section=section)


@login_required
@require_POST
def create_notification_target(request):
    return _act(request, lambda: services.create_notification_target(
        request.user, tenant_id=request.POST.get("tenant_id"), address=request.POST.get("address", ""),
        request=request,
    ))


@login_required
@require_POST
def route_threshold(request):
    section = "twins" if request.POST.get("return_detail") == "1" else None
    return _act(request, lambda: services.route_threshold(
        request.user, threshold_id=request.POST.get("threshold_id"),
        target_id=request.POST.get("target_id"), request=request,
    ), section=section)


@login_required
@require_POST
@never_cache
def issue_credential(request):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    try:
        password = services.issue_device_credential(
            request.user, request.POST.get("device_id"), request=request,
        )
    except services.Missing:
        return _page(request, error="That record is not available.")
    except services.Refused as exc:
        return _page(request, error=exc.error_class)
    return _page(request, issued_secret=password)


@login_required
@require_POST
@never_cache
def create_webhook(request):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    try:
        token = services.create_webhook_source(
            request.user, device_id=request.POST.get("device_id"),
            source_key=request.POST.get("source_key", ""), request=request,
        )
    except services.Missing:
        return _page(request, error="That record is not available.")
    except services.Refused as exc:
        return _page(request, error=exc.error_class)
    return _page(request, issued_secret=token)


@login_required
@require_POST
def declare_endpoint(request):
    def act():
        raw = request.POST.get("parameter_schema", "")
        if not str(raw).strip():
            raise services.Refused("parameter_schema")
        services.declare_endpoint(
            request.user, device_id=request.POST.get("device_id"),
            endpoint_key=request.POST.get("endpoint_key", ""),
            parameter_schema=_object(raw, "parameter_schema"),
            min_tier=request.POST.get("min_tier", ""),
            ack_timeout_seconds=request.POST.get("ack_timeout_seconds") or 30,
            active=request.POST.get("active") == "on", request=request,
        )
    return _act(request, act)


@login_required
@require_POST
def draft_command(request):
    def act():
        raw = request.POST.get("parameters", "")
        parameters = {} if not str(raw).strip() else _object(raw, "parameters")
        services.draft_command(
            request.user, device_id=request.POST.get("device_id"),
            endpoint_key=request.POST.get("endpoint_key", ""), parameters=parameters,
            reason=request.POST.get("reason", ""), request=request,
        )
    return _act(request, act)


@login_required
@require_POST
def publish_command(request):
    return _act(request, lambda: services.publish_command(
        request.user, request.POST.get("command_id"), request=request,
    ))


@login_required
@require_POST
def cancel_command(request):
    return _act(request, lambda: services.cancel_command(
        request.user, request.POST.get("command_id"), request=request,
    ))


@login_required
@require_http_methods(["GET", "POST"])
def grafana(request):
    """Retired with the Canopy dashboard bundle. The old URL redirects to metrics."""
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    return redirect("canopy_metrics")


@login_required
@require_http_methods(["GET"])
def broker(request):
    """The broker address renders the same MQTT screen as credentials. One page, two bookmarks."""
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    return _page(request, panel="mqtt")


@login_required
@require_http_methods(["GET", "POST"])
def observe_gateway_edit(request, pk):
    return _observe_gateway_action(request, pk, delete=False)


@login_required
@require_http_methods(["GET", "POST"])
def observe_gateway_delete(request, pk):
    return _observe_gateway_action(request, pk, delete=True)


def _observe_gateway_action(request, pk, *, delete):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    error = None
    try:
        gateway = services.gateway_for_write(request.user, pk, request, delete=delete)
        if request.method == "POST":
            if delete:
                services.delete_gateway(request.user, pk, request)
                return redirect("admin_gateways_view")
            services.update_gateway(
                request.user, pk, name=request.POST.get("name", ""),
                hostname=request.POST.get("hostname", ""), zone=request.POST.get("zone", ""),
                request=request,
            )
            return redirect("canopy_registry_detail", "gateways", pk)
    except services.Missing:
        return missing(request)
    except services.Refused as exc:
        error = exc.error_class
    return render(request, "canopy/observe_gateway_action.html", {
        "gateway": gateway, "delete": delete, "error": error,
        "fields": request.POST if error else gateway,
    }, status=400 if error else 200)
