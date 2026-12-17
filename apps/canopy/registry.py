"""Presentation of the Canopy registry on the consolidated schema."""
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe
from django.views.decorators.vary import vary_on_headers

from . import services

# Column accessors use the relationships provided by the registry service.
SECTIONS = {
    "device-types": ("Device types", services.list_device_types, (
        ("Key", "key"), ("Name", "label"),
    )),
    "gateways": ("Gateways", services.list_gateways, (
        ("Identifier", "identifier"), ("Location", "location.name"),
    )),
    "devices": ("Devices", services.list_devices, (
        ("Identifier", "identifier"), ("Device type", "device_type.label"),
        ("Gateway", "gateway.identifier"), ("Control enabled", "control_enabled"),
    )),
    "twins": ("Twins", services.list_twins, (
        ("Name", "label"), ("Location", "location.name"),
    )),
    "sensors": ("Sensors", services.list_sensors, (
        ("Key", "key"), ("Device", "device.identifier"), ("Twin", "twin.label"),
    )),
}


def list_url(section):
    if section == "gateways":
        return reverse("admin_gateways_view")
    return reverse("canopy_registry", args=[section])


def navigation():
    return [(title, list_url(section)) for section, (title, *_) in SECTIONS.items()]


def _cells(record, columns):
    for _, accessor in columns:
        value = record
        for attr in accessor.split("."):
            value = getattr(value, attr, None)
        yield {True: "Yes", False: "No", None: "—"}.get(value, value)


def _choices(request, section):
    loaders = {
        "gateways": {"locations": services.actor_locations},
        "devices": {"gateways": services.list_gateways, "device_types": services.list_device_types},
        "twins": {"locations": services.actor_locations},
        "sensors": {"devices": services.list_devices, "twins": services.list_twins},
    }
    return {name: load(request.user, request) for name, load in loaders.get(section, {}).items()}


def page(request, section, pk=None, *, error=None):
    if not services.reachable(request.user, request):
        return render(request, "canopy/closed.html", status=403)
    if section not in SECTIONS:
        return render(request, "canopy/missing.html", status=404)
    title, load, columns = SECTIONS[section]
    records = load(request.user, request)
    context = {
        "canopy_navigation": True, "registry_navigation": navigation(),
        "title": title, "list_url": list_url(section),
        "columns": [label for label, _ in columns], "error": error,
    }
    if pk is not None:
        record = next((record for record in records if record.pk == pk), None)
        if record is None:
            return render(request, "canopy/missing.html", status=404)
        context["fields"] = zip(context["columns"], _cells(record, columns), strict=True)
        if section == "twins":
            context["sensors"] = [
                (sensor, reverse("canopy_registry_detail", args=["sensors", sensor.pk]))
                for sensor in services.list_sensors(request.user, request) if sensor.twin_id == pk
            ]
            context["thresholds"] = [
                threshold for threshold in services.list_thresholds(request.user, request)
                if threshold.twin_id == pk
            ]
        return render(request, "canopy/registry_detail.html", context)

    query = request.GET.get("q", "").strip()
    rows = []
    for record in records:
        cells = list(_cells(record, columns))
        if not query or any(query.casefold() in str(cell).casefold() for cell in cells):
            rows.append((reverse("canopy_registry_detail", args=[section, record.pk]), cells))
    context.update(query=query, results=Paginator(rows, 25).get_page(request.GET.get("page")))
    if request.headers.get("HX-Request") == "true" and error is None:
        return render(request, "canopy/registry_results.html", context)
    context.update(add_template=f"canopy/add_{section}.html", **_choices(request, section))
    return render(request, "canopy/registry_list.html", context, status=400 if error else 200)


@login_required
@require_safe
@vary_on_headers("HX-Request")
def browse(request, section, pk=None):
    return page(request, section, pk)
