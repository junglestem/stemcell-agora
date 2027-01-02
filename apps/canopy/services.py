"""Canopy's seam. Callers pass the authenticated user (and the request when a break-glass
session may apply). Scope is taken from the access catalog, never from a caller-supplied
principal. Registry writes hit the Phase A tables. Telemetry is read and never written.
Publishing a command updates the draft row; it does not open a broker connection.
"""
from __future__ import annotations

import json
from collections import defaultdict
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, connections, router, transaction
from django.utils import timezone

from apps.access import services as access
from apps.breakglass import services as breakglass
from apps.locations import services as locations
from apps.notifications import services as notifications
from apps.outbox import services as outbox
from apps.tenancy import services as tenancy

from . import credentials
from .models import (
    ControlCommand,
    ControlCommandAudit,
    ControlEndpoint,
    Device,
    DeviceCredential,
    DeviceType,
    Gateway,
    Metric,
    NotificationRoute,
    NotificationTarget,
    Sensor,
    Twin,
    TwinThreshold,
    WebhookSource,
)
from .validators import (
    DEFAULT_OFFLINE_TIMEOUT_MINUTES,
    DEFAULT_TOPIC_TEMPLATE,
    topic_templates_can_overlap,
    validate_identifier,
    validate_metric_key,
    validate_slug,
    validate_topic_template,
)

CANOPY_TIERS = frozenset({"tenant_owner", "tenant_admin"})
TIER_RANK = {"tenant_admin": 1, "tenant_owner": 2}
SECRET_KEYS = frozenset({"password", "secret", "token"})
TOPIC_TEMPLATE = "canopy/cmd/{identifier}/{endpoint_slug}"
ROLES = frozenset({"gateway", "sensor", "gateway_sensor"})
TRANSPORTS = frozenset({"mqtt", "webhook"})
ZONES = frozenset({"Warehouse", "Shipping"})


class Missing(LookupError):
    """Absent and not-allowed are the same answer."""


class Refused(Exception):
    def __init__(self, error_class: str):
        self.error_class = error_class
        super().__init__(error_class)


def _atomic(model):
    """Canopy writes use the canopy connection. `atomic()` without `using` would open the dummy default."""
    return transaction.atomic(using=router.db_for_write(model))


def _breakglass(request) -> bool:
    return request is not None and breakglass.active_session(request)


def _tier(user) -> str:
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return ""
    tier, _rights = access.access_resolver().access_for(user.pk)
    tier = tier or ""
    return tier if tier in CANOPY_TIERS else ""


def _identity(user, request):
    if _breakglass(request):
        marker = request.session.get("breakglass") or {}
        return f"breakglass:{marker.get('id', '')}", "", "tenant_owner"
    if not getattr(user, "is_authenticated", False):
        return "", "", ""
    return str(user.pk), getattr(user, "email", ""), _tier(user)


def _canopy_tier(held) -> str:
    if "agora.tenant_owner" in held:
        return "tenant_owner"
    if "agora.tenant_admin" in held:
        return "tenant_admin"
    return ""


def _tier_at_node(user, request, node) -> str:
    """The Canopy tier of the grants that reach this node.

    The highest role the actor holds anywhere is the wrong measure. An owner of
    tenant A who is only an administrator of tenant B must not clear an
    owner-only endpoint in B, and an owner of tenant A who is only a site
    manager of tenant B holds no Canopy role at B. Break-glass is the instance
    session and stays the owner tier at every node.
    """
    if _breakglass(request):
        return "tenant_owner"
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return ""
    held = {role.key for role in access.Authority(user).roles_at(node)}
    return _canopy_tier(held)


def _tier_at(user, request, loc) -> str:
    """The Canopy tier effective at this location. A site grant is not a tenant grant."""
    node = loc.node if loc.node_id else tenancy.root_of(loc.tenant)
    return _tier_at_node(user, request, node)


def _tier_at_tenant(user, request, tenant) -> str:
    """The Canopy tier effective at the tenant root. Notification targets hang here."""
    return _tier_at_node(user, request, tenancy.root_of(tenant))


def _ip(request) -> str:
    if request is None:
        return ""
    return request.META.get("REMOTE_ADDR", "") or ""


def _request_id(request) -> str:
    if request is None:
        return ""
    return request.META.get("HTTP_X_REQUEST_ID", "") or ""


def _location_ids(user, request) -> set | None:
    """None means every location (break-glass). An empty set means none.

    A location is in scope only when a Canopy role is effective there. The
    actor's highest role in some other tenant does not open this one, and a
    site-manager grant does not either.
    """
    if _breakglass(request):
        return None
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return set()
    found = set()
    for tenant in access.visible_tenants(user):
        for loc in locations.list_locations(user, tenant, include_archived=True):
            if _tier_at(user, request, loc):
                found.add(loc.pk)
    return found


def _require_location(user, request, location_id, *, write: bool, permission="data.update"):
    if _breakglass(request):
        loc = locations.location_row(location_id)
        if loc is None or (write and loc.archived_at is not None):
            raise Missing
        return loc
    loc = locations.get_location(user, location_id)
    if loc is None or not _tier_at(user, request, loc):
        raise Missing
    if write and loc.archived_at is not None:
        raise Missing
    if write and not access.can(user, loc.tenant, permission, loc.node):
        raise Missing
    return loc


def _require_same_tenant(source, destination):
    """An ordinary edit stays in the tenant that already owns the record.

    Notification routes, device credentials, and command history are not
    rewritten onto the destination. A location in another tenant is refused.
    """
    if source.tenant_id != destination.tenant_id:
        raise Refused("tenant_mismatch")


def _org_node_id(loc) -> str:
    if loc.node_id:
        return str(loc.node_id)
    return str(tenancy.root_of(loc.tenant).pk)


def _require_tenant(user, request, tenant_id):
    """The tenant the actor may attach a notification target to.

    Ownership is a Canopy role at that tenant's root, plus the ordinary update
    right there. A site-manager grant in the tenant does not qualify, even
    when the actor is an owner of a different tenant.
    """
    try:
        tenant_uuid = uuid.UUID(str(tenant_id))
    except (TypeError, ValueError) as exc:
        raise Missing from exc
    tenant = tenancy.get_tenant(id=tenant_uuid)
    if tenant is None or not tenant.is_active:
        raise Missing
    if _breakglass(request):
        return tenant
    if not _tier_at_tenant(user, request, tenant) or not access.can(user, tenant, "data.update"):
        raise Missing
    return tenant


def _clean(validator, value):
    try:
        validator(value)
    except ValidationError as exc:
        raise Refused("invalid") from exc


def _choice(value, allowed):
    text = str(value or "").strip()
    if text not in allowed:
        raise Refused("invalid")
    return text


def _bounded_text(value, limit, *, required=False):
    text = str(value or "").strip()
    if required and not text:
        raise Refused("invalid")
    if len(text) > limit:
        raise Refused("invalid")
    return text


def _minutes(value, *, blank, ceiling=None):
    if value is None or str(value).strip() == "":
        if blank:
            return None
        raise Refused("invalid")
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise Refused("invalid") from exc
    if number < 1 or (ceiling is not None and number > ceiling):
        raise Refused("invalid")
    return number


def _zone(value):
    text = str(value or "").strip()
    if not text:
        return ""
    titled = text.title()
    if titled not in ZONES:
        raise Refused("invalid")
    return titled


def _topic_available(template, *, exclude_pk=None):
    template = str(template or "").strip()
    if len(template) > 255:
        raise Refused("invalid")
    _clean(validate_topic_template, template)
    others = DeviceType.objects.exclude(pk=exclude_pk).values_list("topic_template", flat=True)
    for other in others:
        try:
            validate_topic_template(other)
        except ValidationError:
            continue
        if topic_templates_can_overlap(template, other):
            raise Refused("topic_isolation")
    return template


def _gateways(user, request):
    ids = _location_ids(user, request)
    qs = Gateway.objects.all()
    if ids is None:
        return qs
    return qs.filter(location_id__in=ids)


def _devices(user, request):
    ids = _location_ids(user, request)
    qs = Device.objects.select_related("gateway", "device_type")
    if ids is None:
        return qs
    return qs.filter(gateway__location_id__in=ids)


def _twins(user, request):
    ids = _location_ids(user, request)
    qs = Twin.objects.select_related("location")
    if ids is None:
        return qs
    return qs.filter(location_id__in=ids)


def _device(user, request, device_id) -> Device:
    device = _devices(user, request).filter(pk=device_id).first()
    if device is None:
        raise Missing
    return device


def _twin(user, request, twin_id) -> Twin:
    twin = _twins(user, request).filter(pk=twin_id).first()
    if twin is None:
        raise Missing
    return twin


def list_gateways(user, request=None, *, query=""):
    gateways = _gateways(user, request)
    if query:
        gateways = gateways.filter(identifier__icontains=query)
    return list(gateways.select_related("location"))


def list_devices(user, request=None):
    return list(_devices(user, request))


def list_twins(user, request=None):
    return list(_twins(user, request))


def list_device_types(user, request=None):
    if _location_ids(user, request) == set():
        return []
    return list(DeviceType.objects.all())


def reachable(user, request=None) -> bool:
    """The Canopy door: a tenant owner, a tenant administrator, or the instance break-glass session."""
    return _breakglass(request) or bool(_tier(user))


def actor_locations(user, request=None):
    """Locations the actor may bind. The Canopy role has to be effective at the location."""
    if not reachable(user, request):
        return []
    if _breakglass(request):
        return locations.location_rows()
    found = []
    for tenant in access.visible_tenants(user):
        for loc in locations.list_locations(user, tenant):
            if _tier_at(user, request, loc):
                found.append(loc)
    return found


def actor_tenants(user, request=None):
    """Tenants whose root carries a Canopy role the actor may own a notification target for."""
    if not reachable(user, request):
        return []
    if _breakglass(request):
        return [row for row in tenancy.list_tenants() if row.is_active]
    return [
        tenant for tenant in access.visible_tenants(user)
        if _tier_at_tenant(user, request, tenant) and access.can(user, tenant, "data.update")
    ]


def list_commands(user, request=None):
    if not reachable(user, request):
        return []
    device_ids = _devices(user, request).values_list("pk", flat=True)
    return list(ControlCommand.objects.filter(device_id__in=device_ids, status="draft").order_by("-created_at"))


def list_sensors(user, request=None):
    device_ids = _devices(user, request).values_list("pk", flat=True)
    return list(
        Sensor.objects.select_related("device", "twin").filter(device_id__in=device_ids).order_by("key", "pk")
    )


def list_metrics(user, request=None):
    if _location_ids(user, request) == set():
        return []
    return list(Metric.objects.select_related("device_type").order_by("key"))


def list_thresholds(user, request=None):
    twin_ids = _twins(user, request).values_list("pk", flat=True)
    return list(
        TwinThreshold.objects.select_related("twin", "metric").filter(twin_id__in=twin_ids).order_by("id")
    )


def list_routes(user, request=None):
    """Routes whose target is owned by the twin's tenant.

    The same check generate_grafana applied before it was retired: a foreign
    address stays stored with its owner and is not listed.
    """
    twin_ids = _twins(user, request).values_list("pk", flat=True)
    routes = NotificationRoute.objects.select_related(
        "target", "threshold__metric", "threshold__twin__location",
    ).filter(threshold__twin_id__in=twin_ids).order_by("id")
    return [
        route for route in routes
        if route.target.tenant_id == route.threshold.twin.location.tenant_id
    ]


def list_notification_targets(user, request=None):
    if not reachable(user, request):
        return []
    if _breakglass(request):
        return list(NotificationTarget.objects.order_by("address"))
    tenant_ids = [tenant.pk for tenant in actor_tenants(user, request)]
    return list(NotificationTarget.objects.filter(tenant_id__in=tenant_ids).order_by("address"))


def _device_type(key):
    row = DeviceType.objects.filter(key=key).first()
    if row is None:
        raise Missing
    return row


def _require_registry_writer(user, request):
    if not (_breakglass(request) or access.deployment_operator_tier(user, tenancy.deployment_tenant())):
        raise Missing


def create_device_type(
    user, *, key, label, role="gateway_sensor", default_transport="mqtt",
    offline_timeout_minutes=DEFAULT_OFFLINE_TIMEOUT_MINUTES,
    topic_template=DEFAULT_TOPIC_TEMPLATE, active=True, request=None,
):
    _require_registry_writer(user, request)
    _clean(validate_slug, key)
    label = _bounded_text(label, 120, required=True)
    role = _choice(role, ROLES)
    transport = _choice(default_transport, TRANSPORTS)
    timeout = _minutes(offline_timeout_minutes, blank=False)
    template = _topic_available(topic_template)
    try:
        with _atomic(DeviceType):
            return DeviceType.objects.create(
                key=key, label=label, role=role, default_transport=transport,
                offline_timeout_minutes=timeout, topic_template=template, active=bool(active),
            )
    except IntegrityError as exc:
        raise Refused("duplicate") from exc


def update_device_type(
    user, pk, *, label, role, default_transport, offline_timeout_minutes, topic_template, active, request=None,
):
    _require_registry_writer(user, request)
    row = DeviceType.objects.filter(pk=pk).first()
    if row is None:
        raise Missing
    role = _choice(role, ROLES)
    if role == "gateway" and Sensor.objects.filter(device__device_type=row).exists():
        raise Refused("role_mismatch")
    transport = _choice(default_transport, TRANSPORTS)
    timeout = _minutes(offline_timeout_minutes, blank=False)
    template = _topic_available(topic_template, exclude_pk=row.pk)
    row.label = _bounded_text(label, 120, required=True)
    row.role = role
    row.default_transport = transport
    row.offline_timeout_minutes = timeout
    row.topic_template = template
    row.active = bool(active)
    row.save()
    return row


def create_gateway(
    user, *, location_id, identifier, hostname="", zone="", name="", active=True,
    offline_timeout_minutes=DEFAULT_OFFLINE_TIMEOUT_MINUTES, status_publish_topic="", request=None,
):
    loc = _require_location(user, request, location_id, write=True)
    _clean(validate_identifier, identifier)
    hostname = _bounded_text(hostname, 255) or identifier
    try:
        with _atomic(Gateway):
            return Gateway.objects.create(
                location=loc, identifier=identifier, hostname=hostname, zone=_zone(zone),
                name=_bounded_text(name, 255), active=bool(active),
                offline_timeout_minutes=_minutes(offline_timeout_minutes, blank=False, ceiling=720),
                status_publish_topic=_bounded_text(status_publish_topic, 255),
            )
    except IntegrityError as exc:
        raise Refused("duplicate") from exc


def gateway_for_write(user, pk, request=None, *, lock=False, delete=False):
    """Observe edit and delete. Canopy keeps this on the operator admin.

    For an Agora user that is the tenant owner at this location. Break-glass
    is that tier. A tenant administrator holds the data verbs and still does not.
    """
    gateways = _gateways(user, request)
    if lock:
        gateways = gateways.select_for_update()
    row = gateways.filter(pk=pk).first()
    if row is None:
        raise Missing
    loc = _require_location(
        user, request, row.location_id, write=True,
        permission="data.delete" if delete else "data.update",
    )
    if _tier_at(user, request, loc) != "tenant_owner":
        raise Missing
    return row


def update_gateway(user, pk, *, name, hostname, zone, request=None):
    try:
        with _atomic(Gateway):
            row = gateway_for_write(user, pk, request, lock=True)
            row.name = _bounded_text(name, 255)
            row.hostname = _bounded_text(hostname, 255) or row.identifier
            row.zone = _zone(zone)
            row.save(update_fields=["name", "hostname", "zone"])
    except IntegrityError as exc:
        raise Refused("duplicate") from exc
    return row


def delete_gateway(user, pk, request=None):
    try:
        with _atomic(Gateway):
            gateway_for_write(user, pk, request, lock=True, delete=True).delete()
    except IntegrityError as exc:
        raise Refused("This gateway has dependent records.") from exc


def create_device(
    user, *, device_type_key, gateway_id, identifier, control_enabled=False, name="", transport="",
    offline_timeout_minutes=None, active=True, request=None,
):
    gateway = _gateways(user, request).filter(pk=gateway_id).first()
    if gateway is None:
        raise Missing
    _require_location(user, request, gateway.location_id, write=True)
    device_type = _device_type(device_type_key)
    _clean(validate_identifier, identifier)
    transport = _choice(str(transport or "").strip() or device_type.default_transport, TRANSPORTS)
    try:
        with _atomic(Device):
            return Device.objects.create(
                device_type=device_type, gateway=gateway, identifier=identifier,
                name=_bounded_text(name, 120), transport=transport,
                offline_timeout_minutes=_minutes(offline_timeout_minutes, blank=True),
                control_enabled=bool(control_enabled), active=bool(active),
            )
    except IntegrityError as exc:
        raise Refused("duplicate") from exc


def update_device(
    user, device_id, *, name, device_type_key, gateway_id, transport, offline_timeout_minutes,
    control_enabled, active, request=None,
):
    device = _device(user, request, device_id)
    source = _require_location(user, request, device.gateway.location_id, write=True)
    gateway = _gateways(user, request).filter(pk=gateway_id).first()
    if gateway is None:
        raise Missing
    destination = _require_location(user, request, gateway.location_id, write=True)
    _require_same_tenant(source, destination)
    device_type = _device_type(device_type_key)
    if device_type.role == "gateway" and device.sensors.exists():
        raise Refused("role_mismatch")
    for sensor in device.sensors.select_related("twin"):
        if sensor.twin_id and sensor.twin.location_id != gateway.location_id:
            raise Refused("location_mismatch")
    transport = _choice(str(transport or "").strip() or device_type.default_transport, TRANSPORTS)
    device.device_type = device_type
    device.gateway = gateway
    device.name = _bounded_text(name, 120)
    device.transport = transport
    device.offline_timeout_minutes = _minutes(offline_timeout_minutes, blank=True)
    device.control_enabled = bool(control_enabled)
    device.active = bool(active)
    device.save()
    return device


def _twin_fields(*, label, code, kind, description):
    code = _bounded_text(code, 64)
    if code:
        _clean(validate_slug, code)
    kind = _bounded_text(kind, 64) or "generic"
    _clean(validate_slug, kind)
    return _bounded_text(label, 120, required=True), code, kind, _bounded_text(description, 4000)


def create_twin(user, *, location_id, label, code="", kind="generic", description="", active=True, request=None):
    loc = _require_location(user, request, location_id, write=True)
    label, code, kind, description = _twin_fields(label=label, code=code, kind=kind, description=description)
    try:
        with _atomic(Twin):
            return Twin.objects.create(
                location=loc, label=label, code=code, kind=kind, description=description, active=bool(active),
            )
    except IntegrityError as exc:
        raise Refused("duplicate") from exc


def update_twin(
    user, twin_id, *, location_id, label, code="", kind="generic", description="", active=True, request=None,
):
    twin = _twin(user, request, twin_id)
    source = _require_location(user, request, twin.location_id, write=True)
    destination = _require_location(user, request, location_id, write=True)
    _require_same_tenant(source, destination)
    if twin.location_id != destination.pk:
        for sensor in Sensor.objects.select_related("device__gateway").filter(twin=twin):
            if sensor.device.gateway.location_id != destination.pk:
                raise Refused("location_mismatch")
    label, code, kind, description = _twin_fields(label=label, code=code, kind=kind, description=description)
    twin.location = destination
    twin.label = label
    twin.code = code
    twin.kind = kind
    twin.description = description
    twin.active = bool(active)
    try:
        with _atomic(Twin):
            twin.save()
    except IntegrityError as exc:
        raise Refused("duplicate") from exc
    return twin


def create_sensor(user, *, device_id, key, twin_id=None, request=None):
    device = _device(user, request, device_id)
    _require_location(user, request, device.gateway.location_id, write=True)
    if device.device_type.role == "gateway":
        raise Refused("role_mismatch")
    twin = None
    if twin_id is not None:
        twin = _twin(user, request, twin_id)
        if twin.location_id != device.gateway.location_id:
            raise Refused("location_mismatch")
    _clean(validate_metric_key, key)
    try:
        with _atomic(Sensor):
            return Sensor.objects.create(device=device, twin=twin, key=key)
    except IntegrityError as exc:
        raise Refused("duplicate") from exc


def rebind_sensor(user, sensor_id, *, device_id, twin_id=None, request=None):
    device = _device(user, request, device_id)
    _require_location(user, request, device.gateway.location_id, write=True)
    sensor = Sensor.objects.filter(pk=sensor_id, device=device).first()
    if sensor is None:
        raise Missing
    if device.device_type.role == "gateway":
        raise Refused("role_mismatch")
    twin = None
    if twin_id not in (None, ""):
        twin = _twin(user, request, twin_id)
        if twin.location_id != device.gateway.location_id:
            raise Refused("location_mismatch")
    sensor.twin = twin
    sensor.save(update_fields=["twin"])
    return sensor


def create_metric(user, *, device_type_key, key, unit, request=None):
    _require_registry_writer(user, request)
    device_type = DeviceType.objects.filter(key=device_type_key).first()
    if device_type is None:
        raise Missing
    _clean(validate_metric_key, key)
    if not str(unit).strip():
        raise Refused("invalid")
    try:
        with _atomic(Metric):
            return Metric.objects.create(device_type=device_type, key=key, unit=str(unit).strip())
    except IntegrityError as exc:
        raise Refused("duplicate") from exc


def set_threshold(user, *, twin_id, metric_key, lower=None, upper=None, request=None):
    twin = _twin(user, request, twin_id)
    _require_location(user, request, twin.location_id, write=True)
    metric = Metric.objects.filter(key=metric_key).first()
    if metric is None:
        raise Missing
    lower_n = _bound(lower)
    upper_n = _bound(upper)
    if lower_n is None and upper_n is None:
        raise Refused("invalid")
    if lower_n is not None and upper_n is not None and lower_n > upper_n:
        raise Refused("invalid")
    row, _created = TwinThreshold.objects.update_or_create(
        twin=twin, metric=metric, defaults={"lower_bound": lower_n, "upper_bound": upper_n},
    )
    return row


def _bound(value):
    if value is None or value == "":
        return None
    number = _decimal(value)
    if number is None:
        raise Refused("invalid")
    return number


def create_notification_target(user, *, tenant_id, address, request=None):
    tenant = _require_tenant(user, request, tenant_id)
    address = str(address).strip()
    _clean(validate_email, address)
    if len(address) > 200:
        raise Refused("invalid")
    return NotificationTarget.objects.create(address=address, tenant_id=tenant.pk)


def route_threshold(user, *, threshold_id, target_id, request=None):
    threshold = (
        TwinThreshold.objects.select_related("twin__location").filter(pk=threshold_id).first()
    )
    if threshold is None or _twin(user, request, threshold.twin_id) is None:
        raise Missing
    _require_location(user, request, threshold.twin.location_id, write=True)
    # The target is resolved only inside the threshold's tenant. A foreign address
    # is the same answer as a missing one, and it is not bound.
    target = NotificationTarget.objects.filter(
        pk=target_id, tenant_id=threshold.twin.location.tenant_id,
    ).first()
    if target is None:
        raise Missing
    row, _created = NotificationRoute.objects.get_or_create(threshold=threshold, target=target)
    return row


def issue_device_credential(user, device_id, request=None) -> str:
    device = _device(user, request, device_id)
    _require_location(user, request, device.gateway.location_id, write=True)
    password = credentials.new_mqtt_password()
    digest = credentials.hash_mqtt_password(password)
    DeviceCredential.objects.update_or_create(device=device, defaults={"credential_digest": digest})
    return password


def create_webhook_source(user, *, device_id, source_key, request=None) -> str:
    device = _device(user, request, device_id)
    _require_location(user, request, device.gateway.location_id, write=True)
    _clean(validate_slug, source_key)
    token = credentials.new_webhook_token()
    try:
        with _atomic(WebhookSource):
            WebhookSource.objects.create(
                device=device, source_key=source_key, verification_digest=credentials.hash_webhook_token(token),
            )
    except IntegrityError as exc:
        raise Refused("duplicate") from exc
    return token


def declare_endpoint(user, *, device_id, endpoint_key, parameter_schema, min_tier, ack_timeout_seconds,
                     step_up_required=False, active=False, topic_template=TOPIC_TEMPLATE, request=None):
    device = _device(user, request, device_id)
    _require_location(user, request, device.gateway.location_id, write=True)
    _clean(validate_slug, endpoint_key)
    if min_tier not in TIER_RANK:
        raise Refused("invalid")
    try:
        timeout = int(ack_timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise Refused("invalid") from exc
    if timeout <= 0:
        raise Refused("invalid")
    schema = _schema(parameter_schema)
    if "{identifier}" not in topic_template or "{endpoint_slug}" not in topic_template:
        raise Refused("topic_template")
    try:
        with _atomic(ControlEndpoint):
            return ControlEndpoint.objects.create(
                device=device, endpoint_key=endpoint_key, parameter_schema=schema,
                topic_template=topic_template, active=bool(active), min_tier=min_tier,
                step_up_required=bool(step_up_required), ack_timeout_seconds=timeout,
            )
    except IntegrityError as exc:
        raise Refused("duplicate") from exc


def evaluate_thresholds():
    """Read the latest staged value per twin/metric and keep one open breach episode.

    Run on the mail cron's Agora connection so the event, audit and queued email
    commit together. Another evaluator skips a run that is already in progress.
    """
    alias = settings.AGORA_DB_ALIAS
    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(133, 1)")
        if not cursor.fetchone()[0]:
            return 0
        tenant = tenancy.deployment_tenant()
        if tenant is None:
            return 0
        cursor.execute(
            """
            SELECT threshold.id, threshold.lower_bound, threshold.upper_bound,
                   twin.label, metric.key, metric.unit, location.node_id, reading.value
            FROM registry_twin_threshold threshold
            JOIN registry_twin twin ON twin.id = threshold.twin_id
            JOIN registry_metric metric ON metric.id = threshold.metric_id
            JOIN locations_location location ON location.id = twin.location_id
            JOIN tenancy_orgnode node ON node.id = location.node_id AND node.tenant_id = location.tenant_id
            LEFT JOIN LATERAL (
                SELECT value FROM telemetry_measurement
                WHERE twin_id = twin.id AND telemetry_measurement.metric = metric.key
                      AND ts <= statement_timestamp()
                ORDER BY ts DESC, sensor_id
                LIMIT 1
            ) reading ON true
            WHERE location.tenant_id = %s AND location.archived_at IS NULL AND node.is_active
            """,
            [tenant.pk],
        )
        readings = cursor.fetchall()
        routes = defaultdict(set)
        for threshold_id, address in NotificationRoute.objects.using(alias).filter(
            target__tenant_id=tenant.pk,
        ).values_list("threshold_id", "target__address"):
            try:
                validate_email(address)
            except ValidationError:
                continue
            routes[threshold_id].add(address)
        open_events = notifications.open_threshold_events(tenant)
        raised = 0
        for threshold_id, lower, upper, twin, metric, unit, node_id, raw_value in readings:
            event = open_events.pop(str(threshold_id), None)
            value = _decimal(str(raw_value))
            if value is None:
                continue  # Missing or invalid readings don't clear a breach.
            below = lower is not None and value < lower
            above = upper is not None and value > upper
            if not (below or above):
                if event is not None:
                    notifications.clear_event(event)
                continue
            if event is not None:
                continue
            title = f"{twin} · {metric} outside threshold"[:200]
            breach, bound = ("below", lower) if below else ("above", upper)
            detail = f"{value} {unit} is {breach} the limit of {bound} {unit}."
            event = notifications.record_threshold_breach(tenant, node_id, threshold_id, title, detail)
            for address in sorted(routes[threshold_id]):
                # Registry labels may contain line breaks. SMTP subjects may not.
                outbox.enqueue(address, " ".join(title.split()), detail, kind=notifications.threshold_mail_kind(event.pk))
            raised += 1
        for event in open_events.values():
            notifications.clear_event(event)
        return raised


def measurements(user, twin_id, request=None):
    twin = _twin(user, request, twin_id)
    alias = router.db_for_read(Twin)
    with connections[alias].cursor() as cursor:
        cursor.execute(
            """
            SELECT metric, value, ts FROM telemetry_measurement
            WHERE twin_id = %s ORDER BY ts DESC LIMIT 50
            """,
            [twin.pk],
        )
        rows = cursor.fetchall()
    return [{"metric": metric, "value": value, "ts": ts} for metric, value, ts in rows]


def draft_command(user, *, device_id, endpoint_key, parameters, reason, request=None) -> ControlCommand:
    device = _device(user, request, device_id)
    endpoint = ControlEndpoint.objects.filter(device=device, endpoint_key=endpoint_key).first()
    if endpoint is None:
        raise Missing
    loc = _require_location(user, request, device.gateway.location_id, write=True)
    if not str(reason).strip():
        raise Refused("invalid")
    error, validated = _command_gate(user, request, device, endpoint, loc, parameters, status="draft", expires_at=None)
    command_id = uuid.uuid4()
    target = _target_snapshot(device, endpoint, loc)
    if error:
        _audit(command_id=command_id, event="denied", user=user, request=request, error_class=error,
               target_snapshot=target, command_snapshot=_safe_snapshot(error, endpoint_key, validated))
        raise Refused(error)
    now = timezone.now()
    snapshot = _pre_state(device)
    with _atomic(ControlCommand):
        command = ControlCommand.objects.create(
            id=command_id, device_id=device.pk, endpoint_key=endpoint.endpoint_key,
            actor_sub=_identity(user, request)[0], topic=_topic(device, endpoint),
            parameters=validated, pre_state_snapshot=snapshot, reason=str(reason).strip(),
            status="draft", created_at=now, expires_at=now + timedelta(minutes=15),
            published_at=None, cancelled_at=None, dispatched_at=None, broker_acked_at=None,
            device_acked_at=None, last_error_class=None, retry_count=0,
        )
        _audit(command_id=command.id, event="drafted", user=user, request=request,
               target_snapshot=target, command_snapshot={"endpoint_key": endpoint.endpoint_key, "parameters": validated})
    return command


def publish_command(user, command_id, request=None) -> ControlCommand:
    return _transition(user, command_id, request, published=True)


def cancel_command(user, command_id, request=None) -> ControlCommand:
    return _transition(user, command_id, request, published=False)


def broker_files(user, request=None) -> dict:
    """Mosquitto passwd and acl rendered from the registry. Nothing here dials the broker.

    agora-collector is the only writer on canopy/cmd/#. A device reads its own command
    topics only when control is enabled. Phase A stores one digest per device, which is
    generation 1, so the username is the one frozen Canopy issued first:
    ``<identifier>~<generation>``. The ACL user is that same username.
    """
    if _location_ids(user, request) == set():
        return {"passwd": "", "acl": ""}
    passwd = []
    acl = ["user agora-collector", "topic write canopy/cmd/#", ""]
    for device in _devices(user, request).order_by("identifier"):
        cred = DeviceCredential.objects.filter(device=device).first()
        username = credentials.mqtt_username(device.identifier, 1)
        if cred is not None:
            passwd.append(f"{username}:{cred.credential_digest}")
        if device.control_enabled:
            acl.append(f"user {username}")
            acl.append(f"topic read canopy/cmd/{device.identifier}/#")
            acl.append("")
    return {"passwd": "\n".join(passwd) + ("\n" if passwd else ""), "acl": "\n".join(acl)}


def _transition(user, command_id, request, *, published: bool) -> ControlCommand:
    try:
        command_uuid = uuid.UUID(str(command_id))
    except (TypeError, ValueError) as exc:
        raise Missing from exc
    command = ControlCommand.objects.filter(pk=command_uuid).first()
    if command is None:
        raise Missing
    device = _devices(user, request).filter(pk=command.device_id).first()
    if device is None:
        raise Missing
    endpoint = ControlEndpoint.objects.filter(device=device, endpoint_key=command.endpoint_key).first()
    if endpoint is None:
        raise Missing
    loc = _require_location(user, request, device.gateway.location_id, write=True)
    if not published:
        error = None if command.status == "draft" and command.expires_at > timezone.now() else "draft_expired"
    else:
        error, _validated = _command_gate(
            user, request, device, endpoint, loc, command.parameters,
            status=command.status, expires_at=command.expires_at,
        )
    target = _target_snapshot(device, endpoint, loc)
    if error:
        _audit(command_id=command.id, event="denied", user=user, request=request, error_class=error,
               target_snapshot=target, command_snapshot={"endpoint_key": command.endpoint_key})
        raise Refused(error)
    now = timezone.now()
    status = "published" if published else "cancelled"
    alias = router.db_for_write(ControlCommand)
    try:
        with transaction.atomic(using=alias):
            _audit(
                command_id=command.id, event=status if published else "cancelled", user=user, request=request,
                target_snapshot=target, command_snapshot={"endpoint_key": command.endpoint_key, "topic": command.topic},
            )
            with connections[alias].cursor() as cursor:
                cursor.execute("SELECT current_user")
                switched = cursor.fetchone()[0] != "canopy_app"
                if switched:
                    cursor.execute("SET LOCAL ROLE canopy_app")
                if published:
                    cursor.execute(
                        """UPDATE control_command SET status = 'published', published_at = %s
                           WHERE id = %s AND status = 'draft'""",
                        [now, command.id],
                    )
                else:
                    cursor.execute(
                        """UPDATE control_command SET status = 'cancelled', cancelled_at = %s
                           WHERE id = %s AND status = 'draft'""",
                        [now, command.id],
                    )
                if cursor.rowcount != 1:
                    raise Refused("draft_expired")
                if switched:
                    cursor.execute("RESET ROLE")
    except Refused as exc:
        _audit(command_id=command.id, event="denied", user=user, request=request, error_class=exc.error_class,
               target_snapshot=target, command_snapshot={"endpoint_key": command.endpoint_key})
        raise
    except IntegrityError as exc:
        _audit(command_id=command.id, event="denied", user=user, request=request, error_class="draft_expired",
               target_snapshot=target, command_snapshot={"endpoint_key": command.endpoint_key})
        raise Refused("draft_expired") from exc
    command.refresh_from_db()
    return command


def _command_gate(user, request, device, endpoint, loc, parameters, *, status, expires_at):
    if _secret_keys(parameters):
        return "credential_in_body", None
    try:
        validated = _parameters(endpoint.parameter_schema, parameters)
    except Refused as exc:
        return exc.error_class, None
    if status not in {"draft", None}:
        return "draft_expired", validated
    if expires_at is not None and expires_at <= timezone.now():
        return "draft_expired", validated
    if not endpoint.active or not device.control_enabled or not (endpoint.topic_template or "").strip():
        return "control_disabled", validated
    tier = _tier_at(user, request, loc)
    if TIER_RANK.get(tier, 0) < TIER_RANK[endpoint.min_tier]:
        return "tier_insufficient", validated
    node_id = _org_node_id(loc)
    if not _breakglass(request):
        _tier_name, rights = access.access_resolver().access_for(user.pk)
        if node_id not in set(rights.get("update") or []):
            return "domain_write_denied", validated
    if endpoint.step_up_required:
        return "step_up_required", validated
    try:
        _topic(device, endpoint)
    except Refused as exc:
        return exc.error_class, validated
    return None, validated


def _topic(device, endpoint) -> str:
    topic = (endpoint.topic_template or "").replace("{identifier}", device.identifier).replace(
        "{endpoint_slug}", endpoint.endpoint_key)
    if not topic.startswith("canopy/cmd/") or any(mark in topic for mark in "+# \t"):
        raise Refused("topic_template")
    return topic


def _schema(schema):
    if not isinstance(schema, dict) or set(schema) - {"fields"}:
        raise Refused("parameter_schema")
    fields = schema.get("fields") or {}
    if not isinstance(fields, dict):
        raise Refused("parameter_schema")
    cleaned = {}
    for name, spec in fields.items():
        if _bad_key(name) or not isinstance(spec, dict) or spec.get("type") not in {"decimal", "integer", "enum"}:
            raise Refused("parameter_schema")
        if spec["type"] == "enum" and not [value for value in spec.get("values") or [] if isinstance(value, str)]:
            raise Refused("parameter_schema")
        cleaned[name] = spec
    return {"fields": cleaned}


def _parameters(schema, parameters):
    if not isinstance(parameters, dict):
        raise Refused("parameter_schema")
    fields = (schema or {}).get("fields") or {}
    if set(parameters) != set(fields):
        raise Refused("parameter_schema")
    validated = {}
    for name, spec in fields.items():
        value = parameters[name]
        kind = spec["type"]
        if kind == "decimal":
            number = _decimal(value)
            if number is None or not _in_range(number, spec):
                raise Refused("parameter_schema")
            validated[name] = format(number, "f")
        elif kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int) or not _in_range(Decimal(value), spec):
                raise Refused("parameter_schema")
            validated[name] = value
        else:
            if not isinstance(value, str) or value not in spec.get("values", []):
                raise Refused("parameter_schema")
            validated[name] = value
    return validated


def _decimal(value):
    if isinstance(value, bool) or isinstance(value, float):
        return None
    try:
        number = Decimal(value if isinstance(value, str) else str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return number


def _in_range(number: Decimal, spec: dict) -> bool:
    if "min" in spec and number < Decimal(str(spec["min"])):
        return False
    if "max" in spec and number > Decimal(str(spec["max"])):
        return False
    return True


def _bad_key(name) -> bool:
    return str(name).lower() in SECRET_KEYS


def _secret_keys(value) -> bool:
    if isinstance(value, dict):
        return any(_bad_key(key) or _secret_keys(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_secret_keys(item) for item in value)
    return False


def _safe_snapshot(error, endpoint_key, validated):
    if error == "credential_in_body":
        return {"endpoint_key": endpoint_key}
    return {"endpoint_key": endpoint_key, "parameters": validated}


def _target_snapshot(device, endpoint, loc) -> dict:
    return {
        "location_id": str(loc.pk),
        "org_node_id": _org_node_id(loc),
        "device_id": device.pk,
        "identifier": device.identifier,
        "endpoint_key": endpoint.endpoint_key,
    }


def _pre_state(device) -> dict:
    """Latest reading of each metric on this device's sensors.

    ``telemetry_measurement.sensor_id`` is the registry sensor's own id. Device
    and sensor identities are separate sequences, so a device primary key is
    not a sensor id and is not queried.
    """
    sensor_ids = list(device.sensors.values_list("id", flat=True))
    if not sensor_ids:
        return {}
    alias = router.db_for_read(Device)
    with connections[alias].cursor() as cursor:
        cursor.execute(
            """
            SELECT DISTINCT ON (metric) metric, value, ts
            FROM telemetry_measurement
            WHERE sensor_id = ANY(%s)
            ORDER BY metric, ts DESC
            """,
            [sensor_ids],
        )
        rows = cursor.fetchall()
    return {metric: {"value": value, "ts": ts.isoformat()} for metric, value, ts in rows}


def _audit(*, command_id, event, user, request, error_class="", target_snapshot=None, command_snapshot=None, outcome=None):
    """Insert an audit row without RETURNING. canopy_app may insert the audit and may not read it."""
    sub, email, tier = _identity(user, request)
    alias = router.db_for_write(ControlCommandAudit)
    with connections[alias].cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO control_command_audit (
                command_id, event, actor_sub, authority_snapshot, target_snapshot,
                command_snapshot, outcome, error_class
            ) VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s)
            """,
            [
                command_id, event, sub or None,
                json.dumps({"email": email, "tier": tier, "source_ip": _ip(request), "request_id": _request_id(request)}),
                json.dumps(target_snapshot or {}),
                json.dumps(command_snapshot or {}, default=str),
                json.dumps(outcome or {}, default=str),
                error_class or None,
            ],
        )
