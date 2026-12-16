from django.db import migrations


def require_timescaledb(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'")
        if cursor.fetchone() is None:
            raise RuntimeError(
                "Telemetry requires TimescaleDB in agora-db. Enable the timescaledb extension "
                "with the database provisioning role before running migrations."
            )


class Migration(migrations.Migration):
    dependencies = [("commondata", "0001_structures")]
    operations = [
        migrations.RunPython(require_timescaledb, migrations.RunPython.noop),
        migrations.RunSQL(
            """
            CREATE TABLE telemetry_measurement (
                sensor_id bigint NOT NULL,
                metric varchar(64) NOT NULL CHECK (metric <> ''),
                ts timestamptz NOT NULL,
                twin_id bigint,
                value double precision NOT NULL,
                received_at timestamptz NOT NULL DEFAULT statement_timestamp(),
                PRIMARY KEY (sensor_id, metric, ts)
            );
            SELECT public.create_hypertable('public.telemetry_measurement', 'ts',
                chunk_time_interval => interval '7 days', create_default_indexes => false);
            CREATE INDEX telemetry_meas_twin_metric_ts
                ON telemetry_measurement (twin_id, metric, ts DESC) WHERE twin_id IS NOT NULL;
            """,
            "DROP TABLE telemetry_measurement",
        ),
    ]
