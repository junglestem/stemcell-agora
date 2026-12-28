from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0034_capture_health_cover")]
    operations = [
        migrations.RunSQL(
            """
            CREATE TABLE public.collector_snapshot_schedule (
                singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                daily boolean NOT NULL DEFAULT true,
                weekdays smallint[] NOT NULL DEFAULT ARRAY[0,1,2,3,4,5,6]::smallint[]
                    CHECK (cardinality(weekdays) > 0 AND weekdays <@ ARRAY[0,1,2,3,4,5,6]::smallint[]),
                anchor_utc timestamptz,
                zone_name text,
                next_due timestamptz,
                revision bigint NOT NULL DEFAULT 0,
                CHECK ((anchor_utc IS NULL) = (zone_name IS NULL))
            );
            INSERT INTO public.collector_snapshot_schedule DEFAULT VALUES;
            """,
            "DROP TABLE public.collector_snapshot_schedule;",
        ),
    ]
