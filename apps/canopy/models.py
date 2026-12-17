"""Phase A registry and control tables, plus the Canopy-local generator ledger.

The shared tables are created by apps.commondata and are unmanaged here. Canopy's
connection (canopy_app) is the author of registry_* and of control drafts. Telemetry
is not a model of this module: the collector is the only writer.
"""
from django.db import models

from .validators import validate_identifier, validate_metric_key, validate_slug


class DeviceType(models.Model):
    """A device family. Role and transport are the legacy registry metadata.

    The consolidated device still points at a gateway row. Role does not collapse
    gateway and sensor onto the device primary key.
    """

    key = models.CharField(max_length=64, unique=True, validators=[validate_slug])
    label = models.CharField(max_length=120)
    role = models.CharField(max_length=16, default="gateway_sensor")
    default_transport = models.CharField(max_length=16, default="mqtt")
    offline_timeout_minutes = models.PositiveIntegerField(default=15)
    topic_template = models.CharField(max_length=255, default="canopy/dev/{identifier}/#")
    active = models.BooleanField(default=True)

    class Meta:
        managed = False
        db_table = "registry_device_type"
        ordering = ["key"]

    def __str__(self):
        return self.key


class Gateway(models.Model):
    """Registry gateway plus the Minew inventory columns the management table shows.

    ``identifier`` stays the registry key. Hostname, zone, name, last seen and status
    are the inventory fields. The API key and the humidity/temperature readings are not
    stored here.
    """

    location = models.ForeignKey("locations.Location", on_delete=models.PROTECT, related_name="+")
    identifier = models.CharField(max_length=64, unique=True, validators=[validate_identifier])
    hostname = models.TextField(blank=True, default="")
    zone = models.TextField(blank=True, default="")
    name = models.TextField(blank=True, default="")
    last_seen_at = models.TextField(blank=True, default="")
    active = models.BooleanField(default=True)
    offline_timeout_minutes = models.PositiveIntegerField(default=15)
    status_publish_topic = models.TextField(blank=True, default="")

    class Meta:
        managed = False
        db_table = "registry_gateway"
        ordering = ["identifier"]

    def __str__(self):
        return self.identifier


class Device(models.Model):
    """One enrolled device. Its gateway row is the relay facet; its sensors are the sensor facets."""

    device_type = models.ForeignKey(DeviceType, on_delete=models.PROTECT, related_name="devices")
    gateway = models.ForeignKey(Gateway, on_delete=models.PROTECT, related_name="devices")
    identifier = models.CharField(max_length=64, unique=True, validators=[validate_identifier])
    name = models.CharField(max_length=120, blank=True, default="")
    transport = models.CharField(max_length=16, default="mqtt")
    offline_timeout_minutes = models.PositiveIntegerField(null=True, blank=True)
    control_enabled = models.BooleanField(default=False)
    active = models.BooleanField(default=True)

    class Meta:
        managed = False
        db_table = "registry_device"
        ordering = ["identifier"]

    def __str__(self):
        return self.identifier


class Twin(models.Model):
    """The observed thing. ``label`` is the display name; ``code`` is unique per location when set."""

    location = models.ForeignKey("locations.Location", on_delete=models.PROTECT, related_name="+")
    label = models.CharField(max_length=120)
    code = models.CharField(max_length=64, blank=True, default="")
    kind = models.CharField(max_length=64, default="generic")
    description = models.TextField(blank=True, default="")
    active = models.BooleanField(default=True)

    class Meta:
        managed = False
        db_table = "registry_twin"
        ordering = ["label"]

    def __str__(self):
        return self.label


class Sensor(models.Model):
    device = models.ForeignKey(Device, on_delete=models.PROTECT, related_name="sensors")
    twin = models.ForeignKey(Twin, null=True, blank=True, on_delete=models.PROTECT, related_name="sensors")
    key = models.CharField(max_length=64, validators=[validate_metric_key])

    class Meta:
        managed = False
        db_table = "registry_sensor"

    def __str__(self):
        return self.key


class Metric(models.Model):
    device_type = models.ForeignKey(DeviceType, on_delete=models.PROTECT, related_name="metrics")
    key = models.CharField(max_length=64, validators=[validate_metric_key])
    unit = models.CharField(max_length=32)

    class Meta:
        managed = False
        db_table = "registry_metric"

    def __str__(self):
        return self.key


class TwinThreshold(models.Model):
    twin = models.ForeignKey(Twin, on_delete=models.PROTECT, related_name="thresholds")
    metric = models.ForeignKey(Metric, on_delete=models.PROTECT, related_name="thresholds")
    lower_bound = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    upper_bound = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)

    class Meta:
        managed = False
        db_table = "registry_twin_threshold"


class DeviceCredential(models.Model):
    device = models.OneToOneField(Device, primary_key=True, on_delete=models.PROTECT, related_name="credential")
    credential_digest = models.TextField()

    class Meta:
        managed = False
        db_table = "registry_device_credential"


class WebhookSource(models.Model):
    device = models.ForeignKey(Device, on_delete=models.PROTECT, related_name="webhooks")
    source_key = models.CharField(max_length=64, unique=True, validators=[validate_slug])
    verification_digest = models.TextField()

    class Meta:
        managed = False
        db_table = "registry_webhook_source"


class NotificationTarget(models.Model):
    """An alert address owned by one tenant. The column is the tenant boundary for binding and for the Grafana bundle."""

    address = models.CharField(max_length=200)
    tenant_id = models.UUIDField()

    class Meta:
        managed = False
        db_table = "registry_notification_target"


class NotificationRoute(models.Model):
    threshold = models.ForeignKey(TwinThreshold, on_delete=models.PROTECT, related_name="routes")
    target = models.ForeignKey(NotificationTarget, on_delete=models.PROTECT, related_name="routes")

    class Meta:
        managed = False
        db_table = "registry_notification_route"


class ControlEndpoint(models.Model):
    device = models.ForeignKey(Device, on_delete=models.PROTECT, related_name="endpoints")
    endpoint_key = models.CharField(max_length=64, validators=[validate_slug])
    parameter_schema = models.JSONField()
    topic_template = models.CharField(max_length=255, default="canopy/cmd/{identifier}/{endpoint_slug}")
    active = models.BooleanField(default=False)
    min_tier = models.CharField(max_length=32)
    step_up_required = models.BooleanField(default=False)
    ack_timeout_seconds = models.PositiveIntegerField()

    class Meta:
        managed = False
        db_table = "control_endpoint"


class ControlCommand(models.Model):
    id = models.UUIDField(primary_key=True)
    device_id = models.BigIntegerField()
    endpoint_key = models.CharField(max_length=64)
    actor_sub = models.TextField()
    topic = models.TextField()
    parameters = models.JSONField()
    pre_state_snapshot = models.JSONField()
    reason = models.TextField()
    status = models.CharField(max_length=32, default="draft")
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    published_at = models.DateTimeField(null=True)
    cancelled_at = models.DateTimeField(null=True)
    dispatched_at = models.DateTimeField(null=True)
    broker_acked_at = models.DateTimeField(null=True)
    device_acked_at = models.DateTimeField(null=True)
    last_error_class = models.TextField(null=True)
    retry_count = models.IntegerField(default=0)

    class Meta:
        managed = False
        db_table = "control_command"


class ControlCommandAudit(models.Model):
    command_id = models.UUIDField()
    event = models.CharField(max_length=32)
    occurred_at = models.DateTimeField(auto_now_add=True)
    actor_sub = models.TextField(null=True)
    authority_snapshot = models.JSONField(default=dict)
    target_snapshot = models.JSONField(default=dict)
    command_snapshot = models.JSONField(default=dict)
    outcome = models.JSONField(default=dict)
    error_class = models.TextField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "control_command_audit"


class GeneratedDashboard(models.Model):
    """Canopy-local ledger of dashboard uids the generator last emitted, so a removed twin becomes a delete tombstone.

    location_id keeps the tombstone inside the locations the actor can see.
    """

    twin_id = models.BigIntegerField(unique=True)
    location_id = models.UUIDField()
    uid = models.CharField(max_length=64)

    class Meta:
        db_table = '"canopy_local"."canopy_generated_dashboard"'
