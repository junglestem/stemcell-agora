"""Server-rendered Canopy door. Every change goes through apps.canopy.services."""
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from . import services


def closed(request, exception=None):
    return render(request, "canopy/closed.html", status=403)


def missing(request, exception=None):
    return render(request, "canopy/missing.html", status=404)


def _closed(request):
    if not services.reachable(request.user, request):
        return closed(request)
    return None


def _page(request, **extra):
    user = request.user
    return render(request, "canopy/home.html", {
        "gateways": services.list_gateways(user, request),
        "devices": services.list_devices(user, request),
        "twins": services.list_twins(user, request),
        "device_types": services.list_device_types(user, request),
        "commands": services.list_commands(user, request),
        "locations": services.actor_locations(user, request),
        **extra,
    })


@login_required
@require_http_methods(["GET"])
def home(request):
    closed = _closed(request)
    if closed:
        return closed
    return _page(request)


def _act(request, fn):
    closed = _closed(request)
    if closed:
        return closed
    try:
        fn()
    except services.Missing:
        return _page(request, error="That record is not available.")
    except services.Refused as exc:
        return _page(request, error=exc.error_class)
    return redirect("home")


@login_required
@require_POST
def create_gateway(request):
    return _act(request, lambda: services.create_gateway(
        request.user, location_id=request.POST.get("location_id"),
        identifier=request.POST.get("identifier", ""), request=request,
    ))


@login_required
@require_POST
def create_device(request):
    return _act(request, lambda: services.create_device(
        request.user, device_type_key=request.POST.get("device_type", ""),
        gateway_id=request.POST.get("gateway_id"), identifier=request.POST.get("identifier", ""),
        control_enabled=request.POST.get("control_enabled") == "on", request=request,
    ))


@login_required
@require_POST
def create_twin(request):
    return _act(request, lambda: services.create_twin(
        request.user, location_id=request.POST.get("location_id"),
        label=request.POST.get("label", ""), request=request,
    ))


@login_required
@require_POST
def declare_endpoint(request):
    return _act(request, lambda: services.declare_endpoint(
        request.user, device_id=request.POST.get("device_id"),
        endpoint_key=request.POST.get("endpoint_key", ""),
        parameter_schema={"fields": {}}, min_tier=request.POST.get("min_tier", ""),
        ack_timeout_seconds=request.POST.get("ack_timeout_seconds") or 30,
        active=request.POST.get("active") == "on", request=request,
    ))


@login_required
@require_POST
def draft_command(request):
    return _act(request, lambda: services.draft_command(
        request.user, device_id=request.POST.get("device_id"),
        endpoint_key=request.POST.get("endpoint_key", ""), parameters={},
        reason=request.POST.get("reason", ""), request=request,
    ))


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
@require_POST
def grafana(request):
    closed = _closed(request)
    if closed:
        return closed
    try:
        files = services.generate_grafana(request.user, request)
    except services.Missing:
        return closed(request)
    return _page(request, grafana_files=sorted(files))


@login_required
@require_http_methods(["GET"])
def broker(request):
    closed = _closed(request)
    if closed:
        return closed
    return render(request, "canopy/broker.html", services.broker_files(request.user, request))
