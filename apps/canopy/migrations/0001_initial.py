# Phase A already created the registry and control tables. This migration records
# them for the ORM and creates only the Canopy-local generator ledger.

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

_slug = django.core.validators.RegexValidator(
    "\\A[a-z][a-z0-9_-]{0,63}\\Z",
    "Use lower-case letters, digits, '_' or '-' (starting with a letter), at most 64 characters.",
    code="registry.slug",
)
_identifier = django.core.validators.RegexValidator(
    "\\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\\Z",
    "Use letters, digits, '.', '_' or '-' (starting with a letter or digit), at most 64 characters. "
    "No colons, slashes, spaces or MQTT wildcards.",
    code="registry.identifier",
)
_metric = django.core.validators.RegexValidator(
    "\\A[a-z][a-z0-9_]{0,63}\\Z",
    "Use lower-case letters, digits or '_' (starting with a letter), at most 64 characters.",
    code="registry.metric_key",
)


def _fk(model, related_name):
    return models.ForeignKey(
        on_delete=django.db.models.deletion.PROTECT, related_name=related_name, to=model,
    )


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("commondata", "0003_collector_config"),
        ("locations", "0003_client_sites"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="DeviceType",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("key", models.CharField(max_length=64, unique=True, validators=[_slug])),
                        ("label", models.CharField(max_length=120)),
                    ],
                    options={"db_table": "registry_device_type", "ordering": ["key"], "managed": False},
                ),
                migrations.CreateModel(
                    name="Gateway",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("location", _fk("locations.location", "+")),
                        ("identifier", models.CharField(max_length=64, unique=True, validators=[_identifier])),
                    ],
                    options={"db_table": "registry_gateway", "ordering": ["identifier"], "managed": False},
                ),
                migrations.CreateModel(
                    name="Device",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("device_type", _fk("canopy_registry.devicetype", "devices")),
                        ("gateway", _fk("canopy_registry.gateway", "devices")),
                        ("identifier", models.CharField(max_length=64, unique=True, validators=[_identifier])),
                        ("control_enabled", models.BooleanField(default=False)),
                    ],
                    options={"db_table": "registry_device", "ordering": ["identifier"], "managed": False},
                ),
                migrations.CreateModel(
                    name="Twin",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("location", _fk("locations.location", "+")),
                        ("label", models.CharField(max_length=120)),
                    ],
                    options={"db_table": "registry_twin", "ordering": ["label"], "managed": False},
                ),
                migrations.CreateModel(
                    name="Sensor",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("device", _fk("canopy_registry.device", "sensors")),
                        ("twin", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="sensors", to="canopy_registry.twin")),
                        ("key", models.CharField(max_length=64, validators=[_metric])),
                    ],
                    options={"db_table": "registry_sensor", "managed": False},
                ),
                migrations.CreateModel(
                    name="Metric",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("device_type", _fk("canopy_registry.devicetype", "metrics")),
                        ("key", models.CharField(max_length=64, validators=[_metric])),
                        ("unit", models.CharField(max_length=32)),
                    ],
                    options={"db_table": "registry_metric", "managed": False},
                ),
                migrations.CreateModel(
                    name="TwinThreshold",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("twin", _fk("canopy_registry.twin", "thresholds")),
                        ("metric", _fk("canopy_registry.metric", "thresholds")),
                        ("lower_bound", models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True)),
                        ("upper_bound", models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True)),
                    ],
                    options={"db_table": "registry_twin_threshold", "managed": False},
                ),
                migrations.CreateModel(
                    name="DeviceCredential",
                    fields=[
                        ("device", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True, related_name="credential", serialize=False, to="canopy_registry.device")),
                        ("credential_digest", models.TextField()),
                    ],
                    options={"db_table": "registry_device_credential", "managed": False},
                ),
                migrations.CreateModel(
                    name="WebhookSource",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("device", _fk("canopy_registry.device", "webhooks")),
                        ("source_key", models.CharField(max_length=64, unique=True, validators=[_slug])),
                        ("verification_digest", models.TextField()),
                    ],
                    options={"db_table": "registry_webhook_source", "managed": False},
                ),
                migrations.CreateModel(
                    name="NotificationTarget",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("address", models.CharField(max_length=200)),
                    ],
                    options={"db_table": "registry_notification_target", "managed": False},
                ),
                migrations.CreateModel(
                    name="NotificationRoute",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("threshold", _fk("canopy_registry.twinthreshold", "routes")),
                        ("target", _fk("canopy_registry.notificationtarget", "routes")),
                    ],
                    options={"db_table": "registry_notification_route", "managed": False},
                ),
                migrations.CreateModel(
                    name="ControlEndpoint",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("device", _fk("canopy_registry.device", "endpoints")),
                        ("endpoint_key", models.CharField(max_length=64, validators=[_slug])),
                        ("parameter_schema", models.JSONField()),
                        ("topic_template", models.CharField(default="canopy/cmd/{identifier}/{endpoint_slug}", max_length=255)),
                        ("active", models.BooleanField(default=False)),
                        ("min_tier", models.CharField(max_length=32)),
                        ("step_up_required", models.BooleanField(default=False)),
                        ("ack_timeout_seconds", models.PositiveIntegerField()),
                    ],
                    options={"db_table": "control_endpoint", "managed": False},
                ),
                migrations.CreateModel(
                    name="ControlCommand",
                    fields=[
                        ("id", models.UUIDField(primary_key=True, serialize=False)),
                        ("device_id", models.BigIntegerField()),
                        ("endpoint_key", models.CharField(max_length=64)),
                        ("actor_sub", models.TextField()),
                        ("topic", models.TextField()),
                        ("parameters", models.JSONField()),
                        ("pre_state_snapshot", models.JSONField()),
                        ("reason", models.TextField()),
                        ("status", models.CharField(default="draft", max_length=32)),
                        ("created_at", models.DateTimeField()),
                        ("expires_at", models.DateTimeField()),
                        ("published_at", models.DateTimeField(null=True)),
                        ("cancelled_at", models.DateTimeField(null=True)),
                        ("dispatched_at", models.DateTimeField(null=True)),
                        ("broker_acked_at", models.DateTimeField(null=True)),
                        ("device_acked_at", models.DateTimeField(null=True)),
                        ("last_error_class", models.TextField(null=True)),
                        ("retry_count", models.IntegerField(default=0)),
                    ],
                    options={"db_table": "control_command", "managed": False},
                ),
                migrations.CreateModel(
                    name="ControlCommandAudit",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("command_id", models.UUIDField()),
                        ("event", models.CharField(max_length=32)),
                        ("occurred_at", models.DateTimeField(auto_now_add=True)),
                        ("actor_sub", models.TextField(null=True)),
                        ("authority_snapshot", models.JSONField(default=dict)),
                        ("target_snapshot", models.JSONField(default=dict)),
                        ("command_snapshot", models.JSONField(default=dict)),
                        ("outcome", models.JSONField(default=dict)),
                        ("error_class", models.TextField(blank=True, null=True)),
                    ],
                    options={"db_table": "control_command_audit", "managed": False},
                ),
            ],
            database_operations=[],
        ),
        migrations.CreateModel(
            name="GeneratedDashboard",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("twin_id", models.BigIntegerField(unique=True)),
                ("location_id", models.UUIDField()),
                ("uid", models.CharField(max_length=64)),
            ],
            options={"db_table": '"canopy_local"."canopy_generated_dashboard"'},
        ),
    ]
