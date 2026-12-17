"""Legacy twin, transport and Minew columns on the unmanaged registry tables.

The Phase A tables stay in place. These columns are the explicit mapping for the
surfaces tranche 1 deferred: twin code/kind/description, device-type transport
metadata, device transport metadata, and the Minew inventory fields on a gateway.
Gateway and sensor rows keep their own primary keys.
"""
from django.db import migrations, models


SQL = [
    """
    ALTER TABLE registry_device_type
        ADD COLUMN IF NOT EXISTS role text NOT NULL DEFAULT 'gateway_sensor',
        ADD COLUMN IF NOT EXISTS default_transport text NOT NULL DEFAULT 'mqtt',
        ADD COLUMN IF NOT EXISTS offline_timeout_minutes integer NOT NULL DEFAULT 15,
        ADD COLUMN IF NOT EXISTS topic_template text NOT NULL DEFAULT 'canopy/dev/{identifier}/#',
        ADD COLUMN IF NOT EXISTS active boolean NOT NULL DEFAULT true
    """,
    """
    ALTER TABLE registry_device_type DROP CONSTRAINT IF EXISTS registry_devtype_role
    """,
    """
    ALTER TABLE registry_device_type ADD CONSTRAINT registry_devtype_role
        CHECK (role IN ('gateway', 'sensor', 'gateway_sensor'))
    """,
    """
    ALTER TABLE registry_device_type DROP CONSTRAINT IF EXISTS registry_devtype_transport
    """,
    """
    ALTER TABLE registry_device_type ADD CONSTRAINT registry_devtype_transport
        CHECK (default_transport IN ('mqtt', 'webhook'))
    """,
    """
    ALTER TABLE registry_device_type DROP CONSTRAINT IF EXISTS registry_devtype_timeout_positive
    """,
    """
    ALTER TABLE registry_device_type ADD CONSTRAINT registry_devtype_timeout_positive
        CHECK (offline_timeout_minutes >= 1)
    """,
    """
    ALTER TABLE registry_device
        ADD COLUMN IF NOT EXISTS name text NOT NULL DEFAULT '',
        ADD COLUMN IF NOT EXISTS transport text NOT NULL DEFAULT 'mqtt',
        ADD COLUMN IF NOT EXISTS offline_timeout_minutes integer,
        ADD COLUMN IF NOT EXISTS active boolean NOT NULL DEFAULT true
    """,
    """
    ALTER TABLE registry_device DROP CONSTRAINT IF EXISTS registry_device_transport
    """,
    """
    ALTER TABLE registry_device ADD CONSTRAINT registry_device_transport
        CHECK (transport IN ('mqtt', 'webhook'))
    """,
    """
    ALTER TABLE registry_device DROP CONSTRAINT IF EXISTS registry_device_timeout_positive
    """,
    """
    ALTER TABLE registry_device ADD CONSTRAINT registry_device_timeout_positive
        CHECK (offline_timeout_minutes IS NULL OR offline_timeout_minutes >= 1)
    """,
    """
    ALTER TABLE registry_gateway
        ADD COLUMN IF NOT EXISTS hostname text NOT NULL DEFAULT '',
        ADD COLUMN IF NOT EXISTS zone text NOT NULL DEFAULT '',
        ADD COLUMN IF NOT EXISTS name text NOT NULL DEFAULT '',
        ADD COLUMN IF NOT EXISTS last_seen_at text NOT NULL DEFAULT '',
        ADD COLUMN IF NOT EXISTS active boolean NOT NULL DEFAULT true,
        ADD COLUMN IF NOT EXISTS offline_timeout_minutes integer NOT NULL DEFAULT 15,
        ADD COLUMN IF NOT EXISTS status_publish_topic text NOT NULL DEFAULT ''
    """,
    """
    ALTER TABLE registry_gateway DROP CONSTRAINT IF EXISTS registry_gateway_timeout_positive
    """,
    """
    ALTER TABLE registry_gateway ADD CONSTRAINT registry_gateway_timeout_positive
        CHECK (offline_timeout_minutes >= 1 AND offline_timeout_minutes <= 720)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS registry_gateway_hostname_unique
        ON registry_gateway (hostname) WHERE hostname <> ''
    """,
    """
    ALTER TABLE registry_twin
        ADD COLUMN IF NOT EXISTS code text NOT NULL DEFAULT '',
        ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'generic',
        ADD COLUMN IF NOT EXISTS description text NOT NULL DEFAULT '',
        ADD COLUMN IF NOT EXISTS active boolean NOT NULL DEFAULT true
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS registry_twin_location_code_unique
        ON registry_twin (location_id, code) WHERE code <> ''
    """,
]

REVERSE = [
    "DROP INDEX IF EXISTS registry_twin_location_code_unique",
    """
    ALTER TABLE registry_twin
        DROP COLUMN IF EXISTS code, DROP COLUMN IF EXISTS kind,
        DROP COLUMN IF EXISTS description, DROP COLUMN IF EXISTS active
    """,
    "DROP INDEX IF EXISTS registry_gateway_hostname_unique",
    """
    ALTER TABLE registry_gateway
        DROP CONSTRAINT IF EXISTS registry_gateway_timeout_positive,
        DROP COLUMN IF EXISTS hostname, DROP COLUMN IF EXISTS zone, DROP COLUMN IF EXISTS name,
        DROP COLUMN IF EXISTS last_seen_at, DROP COLUMN IF EXISTS active,
        DROP COLUMN IF EXISTS offline_timeout_minutes, DROP COLUMN IF EXISTS status_publish_topic
    """,
    """
    ALTER TABLE registry_device
        DROP CONSTRAINT IF EXISTS registry_device_transport,
        DROP CONSTRAINT IF EXISTS registry_device_timeout_positive,
        DROP COLUMN IF EXISTS name, DROP COLUMN IF EXISTS transport,
        DROP COLUMN IF EXISTS offline_timeout_minutes, DROP COLUMN IF EXISTS active
    """,
    """
    ALTER TABLE registry_device_type
        DROP CONSTRAINT IF EXISTS registry_devtype_role,
        DROP CONSTRAINT IF EXISTS registry_devtype_transport,
        DROP CONSTRAINT IF EXISTS registry_devtype_timeout_positive,
        DROP COLUMN IF EXISTS role, DROP COLUMN IF EXISTS default_transport,
        DROP COLUMN IF EXISTS offline_timeout_minutes, DROP COLUMN IF EXISTS topic_template,
        DROP COLUMN IF EXISTS active
    """,
]


def _text(default=""):
    return models.TextField(blank=True, default=default)


class Migration(migrations.Migration):
    dependencies = [
        ("canopy_registry", "0002_notification_target_tenant"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(model_name="devicetype", name="role", field=models.CharField(default="gateway_sensor", max_length=16)),
                migrations.AddField(model_name="devicetype", name="default_transport", field=models.CharField(default="mqtt", max_length=16)),
                migrations.AddField(model_name="devicetype", name="offline_timeout_minutes", field=models.PositiveIntegerField(default=15)),
                migrations.AddField(model_name="devicetype", name="topic_template", field=models.CharField(default="canopy/dev/{identifier}/#", max_length=255)),
                migrations.AddField(model_name="devicetype", name="active", field=models.BooleanField(default=True)),
                migrations.AddField(model_name="device", name="name", field=models.CharField(blank=True, default="", max_length=120)),
                migrations.AddField(model_name="device", name="transport", field=models.CharField(default="mqtt", max_length=16)),
                migrations.AddField(model_name="device", name="offline_timeout_minutes", field=models.PositiveIntegerField(blank=True, null=True)),
                migrations.AddField(model_name="device", name="active", field=models.BooleanField(default=True)),
                migrations.AddField(model_name="gateway", name="hostname", field=_text()),
                migrations.AddField(model_name="gateway", name="zone", field=_text()),
                migrations.AddField(model_name="gateway", name="name", field=_text()),
                migrations.AddField(model_name="gateway", name="last_seen_at", field=_text()),
                migrations.AddField(model_name="gateway", name="active", field=models.BooleanField(default=True)),
                migrations.AddField(model_name="gateway", name="offline_timeout_minutes", field=models.PositiveIntegerField(default=15)),
                migrations.AddField(model_name="gateway", name="status_publish_topic", field=_text()),
                migrations.AddField(model_name="twin", name="code", field=models.CharField(blank=True, default="", max_length=64)),
                migrations.AddField(model_name="twin", name="kind", field=models.CharField(default="generic", max_length=64)),
                migrations.AddField(model_name="twin", name="description", field=models.TextField(blank=True, default="")),
                migrations.AddField(model_name="twin", name="active", field=models.BooleanField(default=True)),
            ],
            database_operations=[
                migrations.RunSQL(SQL, REVERSE),
            ],
        ),
    ]
