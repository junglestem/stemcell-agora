"""Server-rendered Canopy door. Every change goes through apps.canopy.services."""
import io
import json
import zipfile

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST
from django.views.decorators.vary import vary_on_headers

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
    response = render(request, "canopy/home.html", {
        "canopy_navigation": True,
        "gateways": services.list_gateways(user, request),
        "devices": services.list_devices(user, request),
        "device_types": services.list_device_types(user, request),
        "sensors": services.list_sensors(user, request),
        "metrics": services.list_metrics(user, request),
        "twins": services.list_twins(user, request),
        "thresholds": services.list_thresholds(user, request),
        "targets": services.list_notification_targets(user, request),
        "tenants": services.actor_tenants(user, request),
        "commands": services.list_commands(user, request),
        "locations": services.actor_locations(user, request),
        **extra,
    })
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
def home(request):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    return _page(request)


@login_required
@require_http_methods(["GET"])
def my_settings(request):
    return redirect(f"{settings.AGORA_ISSUER}/account/profile")


@login_required
@require_http_methods(["GET"])
def help_page(request):
    return render(request, "canopy/help.html", {"canopy_navigation": services.reachable(request.user, request)})


@login_required
@require_http_methods(["GET"])
@vary_on_headers("HX-Request")
def manage_gateways(request):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    query = request.GET.get("q", "").strip()
    gateways = services.list_gateways(request.user, request, query=query)
    context = {"gateways": gateways, "query": query, "canopy_navigation": True}
    template = "canopy/gateway_rows.html" if request.headers.get("HX-Request") == "true" else "canopy/gateways.html"
    return render(request, template, context)


def _act(request, fn):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    try:
        fn()
    except services.Missing:
        return _page(request, error="That record is not available.")
    except services.Refused as exc:
        return _page(request, error=exc.error_class)
    return redirect("home")


@login_required
@require_POST
def create_device_type(request):
    return _act(request, lambda: services.create_device_type(
        request.user, key=request.POST.get("key", ""), label=request.POST.get("label", ""), request=request,
    ))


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
def create_sensor(request):
    twin_id = request.POST.get("twin_id") or None
    return _act(request, lambda: services.create_sensor(
        request.user, device_id=request.POST.get("device_id"), key=request.POST.get("key", ""),
        twin_id=twin_id, request=request,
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
    return _act(request, lambda: services.set_threshold(
        request.user, twin_id=request.POST.get("twin_id"), metric_key=request.POST.get("metric_key", ""),
        lower=request.POST.get("lower") or None, upper=request.POST.get("upper") or None, request=request,
    ))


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
    return _act(request, lambda: services.route_threshold(
        request.user, threshold_id=request.POST.get("threshold_id"),
        target_id=request.POST.get("target_id"), request=request,
    ))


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
@require_POST
def grafana(request):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    try:
        files = services.generate_grafana(request.user, request)
    except services.Missing:
        return closed(request)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in sorted(files):
            archive.writestr(name, files[name])
    response = HttpResponse(buffer.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = 'attachment; filename="canopy-grafana.zip"'
    return response


@login_required
@require_http_methods(["GET"])
def broker(request):
    closed_page = _closed(request)
    if closed_page:
        return closed_page
    return render(request, "canopy/broker.html", services.broker_files(request.user, request))
