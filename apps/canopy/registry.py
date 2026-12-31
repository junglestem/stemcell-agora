"""Presentation of the Canopy registry on the consolidated schema.

List and detail follow the tranche-1 registry screens. Gateways use the legacy
Minew table's columns, search, sort, page size, and shared state. Device types,
devices and twins open an editor. Gateway edit and export stay off this page.
"""
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from django.views.decorators.vary import vary_on_headers

from apps.console import services as console

from . import services

CACHED_SECTIONS = {"twins", "gateways", "sensors", "devices"}

SECTIONS = {
    "device-types": ("Device types", services.list_device_types, (
        ("Key", "key"), ("Name", "label"), ("Role", "role"), ("Transport", "default_transport"),
        ("Timeout", "offline_timeout_minutes"), ("Topic", "topic_template"), ("Active", "active"),
    )),
    "gateways": ("Gateways", services.list_gateways, (
        ("Name", "name"), ("Hostname", "hostname"), ("Site", "location.name"),
        ("Zone", "zone"), ("Last seen", "last_seen_at"), ("Status", "active"),
    )),
    "devices": ("Devices", services.list_devices, (
        ("Identifier", "identifier"), ("Name", "name"), ("Device type", "device_type.label"),
        ("Transport", "transport"), ("Gateway", "gateway.identifier"),
        ("Control enabled", "control_enabled"), ("Active", "active"),
    )),
    "twins": ("Twins", services.list_twins, (
        ("Code", "code"), ("Name", "label"), ("Kind", "kind"),
        ("Location", "location.name"), ("Active", "active"),
    )),
    "sensors": ("Sensors", services.list_sensors, (
        ("Key", "key"), ("Device", "device.identifier"), ("Twin", "twin.label"),
    )),
}
GATEWAY_SORTS = ("name", "hostname", "location", "zone", "last_seen_at", "active")
PAGE_SIZES = (25, 50, 100)


def list_url(section):
    if section == "gateways":
        return reverse("admin_gateways_view")
    return reverse("canopy_registry", args=[section])


def results_url(section):
    if section == "gateways":
        return reverse("admin_gateways_refresh")
    return reverse("canopy_registry_refresh", args=[section])


def navigation():
    return [(title, list_url(section)) for section, (title, *_) in SECTIONS.items()]


def _blank(value):
    if value is None:
        return ""
    return str(value).strip()


_LABELS = {
    "gateway": "Gateway",
    "sensor": "Sensor",
    "gateway_sensor": "Sensor and gateway",
    "mqtt": "MQTT",
    "webhook": "Webhook",
}


def _display(value):
    if value is True:
        return "Yes"
    if value is False:
        return "No"
    if value in _LABELS:
        return _LABELS[value]
    text = _blank(value)
    return text or "—"


def _cells(record, columns, *, section):
    cells = []
    for _label, accessor in columns:
        if section == "gateways" and accessor == "hostname":
            cells.append(_display(_blank(record.hostname) or record.identifier))
            continue
        if section == "gateways" and accessor == "active":
            cells.append("Enabled" if record.active else "Disabled")
            continue
        value = record
        for attr in accessor.split("."):
            value = getattr(value, attr, None)
        cells.append(_display(value))
    return cells


def _choices(request, section):
    loaders = {
        "gateways": {"locations": services.actor_locations},
        "devices": {"gateways": services.list_gateways, "device_types": services.list_device_types},
        "twins": {"locations": services.actor_locations},
        "sensors": {"devices": services.list_devices, "twins": services.list_twins},
    }
    return {name: load(request.user, request) for name, load in loaders.get(section, {}).items()}


def _page_size(section, raw):
    if section != "gateways":
        return 25
    try:
        size = int(raw or PAGE_SIZES[0])
    except (TypeError, ValueError):
        size = PAGE_SIZES[0]
    return size if size in PAGE_SIZES else PAGE_SIZES[0]


def _gateway_key(record, sort):
    if sort == "location":
        return record.location.name.casefold()
    if sort == "active":
        return record.active
    return _blank(getattr(record, sort)).casefold()


def _query(request, **updates):
    params = request.GET.copy()
    for key, value in updates.items():
        if value is None:
            params.pop(key, None)
        else:
            params[key] = str(value)
    encoded = params.urlencode()
    return f"?{encoded}" if encoded else ""


def page(request, section, pk=None, *, error=None, fragment=False):
    if not services.reachable(request.user, request):
        return render(request, "canopy/closed.html", status=403)
    if section not in SECTIONS:
        return render(request, "canopy/missing.html", status=404)
    title, load, columns = SECTIONS[section]
    records = load(request.user, request)
    context = {
        "canopy_navigation": True, "registry_navigation": navigation(),
        "title": title, "list_url": list_url(section), "results_url": results_url(section), "section": section,
        "columns": [label for label, _ in columns], "error": error,
    }
    if pk is not None:
        record = next((record for record in records if record.pk == pk), None)
        if record is None:
            return render(request, "canopy/missing.html", status=404)
        context["record"] = record
        context["fields"] = zip(context["columns"], _cells(record, columns, section=section), strict=True)
        if section == "gateways" and request.resolver_match.url_name == "canopy_registry_detail":
            for action in ("edit", "delete"):
                try:
                    services.gateway_for_write(request.user, pk, request, delete=action == "delete")
                except services.Missing:
                    continue
                context[f"gateway_{action}_url"] = reverse(f"observe_gateway_{action}", args=[pk])
        if section == "devices":
            context["facets"] = [
                sensor for sensor in services.list_sensors(request.user, request) if sensor.device_id == pk
            ]
            context["device_topic"] = record.device_type.topic_template.replace("{identifier}", record.identifier)
            context.update(
                device_types=services.list_device_types(request.user, request),
                gateways=services.list_gateways(request.user, request),
                twins=services.list_twins(request.user, request),
            )
        if section == "twins":
            context["sensors"] = [
                (sensor, reverse("canopy_registry_detail", args=["sensors", sensor.pk]))
                for sensor in services.list_sensors(request.user, request) if sensor.twin_id == pk
            ]
            context["thresholds"] = [
                threshold for threshold in services.list_thresholds(request.user, request)
                if threshold.twin_id == pk
            ]
            context["routes"] = [
                route for route in services.list_routes(request.user, request) if route.threshold.twin_id == pk
            ]
            context.update(
                locations=services.actor_locations(request.user, request),
                metrics=services.list_metrics(request.user, request),
                targets=services.list_notification_targets(request.user, request),
            )
        response = render(request, "canopy/registry_detail.html", context, status=400 if error else 200)
        response["X-ABOS-Section-Scope"] = console.section_scope(request)
        return response

    query = request.GET.get("q", "").strip()
    sort = request.GET.get("sort", "").strip()
    direction = "desc" if request.GET.get("dir") == "desc" else "asc"
    page_size = _page_size(section, request.GET.get("per_page"))
    if section == "gateways":
        sort = sort if sort in GATEWAY_SORTS else "name"
        records = sorted(records, key=lambda record: _gateway_key(record, sort), reverse=direction == "desc")
    else:
        sort = ""
    rows = []
    for record in records:
        cells = _cells(record, columns, section=section)
        haystack = cells if section != "gateways" else [*cells, record.identifier]
        if not query or any(query.casefold() in str(cell).casefold() for cell in haystack):
            status_chips = {
                accessor: "ok" if getattr(record, accessor) else "off"
                for _, accessor in columns if accessor in {"active", "control_enabled"}
            }
            display_cells = [
                (value, "role" if accessor == "role" else status_chips.get(accessor, ""))
                for (_, accessor), value in zip(columns, cells, strict=True)
            ]
            rows.append((reverse("canopy_registry_detail", args=[section, record.pk]), display_cells))
    headers = []
    for label, accessor in columns:
        key = accessor.split(".")[0]
        if section == "gateways" and key in GATEWAY_SORTS:
            flipped = "desc" if sort == key and direction == "asc" else "asc"
            headers.append({
                "label": label, "active": sort == key, "direction": direction if sort == key else "",
                "query": _query(request, sort=key, dir=flipped, page=None),
            })
        else:
            headers.append({"label": label, "query": ""})
    context.update(
        query=query, sort=sort, direction=direction, per_page=page_size,
        page_sizes=PAGE_SIZES if section == "gateways" else (),
        headers=headers, results=Paginator(rows, page_size).get_page(request.GET.get("page")),
    )
    section_request = request.headers.get("X-ABOS-Section") == "true" and section in CACHED_SECTIONS
    if not section_request and (fragment or (request.headers.get("HX-Request") == "true" and error is None)):
        response = render(request, "canopy/registry_results.html", context)
        response["X-ABOS-Section-Scope"] = console.section_scope(request)
        return response
    context.update(add_template=f"canopy/add_{section}.html", **_choices(request, section))
    if section in CACHED_SECTIONS:
        context["section_title"] = f"Manage {title} · Canopy"
        response = console.render_section(request, "canopy/registry_list.html", "canopy/_registry_section.html", context)
        response.status_code = 400 if error else 200
        return response
    return render(request, "canopy/registry_list.html", context, status=400 if error else 200)


@login_required
@require_safe
@never_cache
@vary_on_headers("HX-Request", "X-ABOS-Section")
def browse(request, section, pk=None):
    return page(request, section, pk)


@login_required
@require_safe
@never_cache
@vary_on_headers("HX-Request", "X-ABOS-Section")
def results(request, section):
    """The registry rows. The list polls this; search and sort still address the list URL."""
    return page(request, section, fragment=True)
