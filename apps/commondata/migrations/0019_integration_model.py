from django.db import migrations

from apps.moab.model_registry import backfill_initial_tunes


def forwards(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        backfill_initial_tunes(cursor)


class Migration(migrations.Migration):
    dependencies = [("commondata", "0018_collector_waiting_for_reset")]
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_integration
                ADD COLUMN model_override text
                    CHECK (model_override IS NULL OR char_length(model_override) BETWEEN 1 AND 200),
                ADD COLUMN tuned_model text
                    CHECK (tuned_model IS NULL OR char_length(tuned_model) BETWEEN 1 AND 200),
                ADD COLUMN tune_state text NOT NULL DEFAULT 'never'
                    CHECK (tune_state IN ('never', 'tuning', 'tuned')),
                ADD COLUMN tuned_at timestamptz,
                ADD COLUMN tune_due_at timestamptz,
                ADD COLUMN bakeoff jsonb
                    CHECK (bakeoff IS NULL OR jsonb_typeof(bakeoff) = 'object');
            """,
            """
            ALTER TABLE public.collector_integration
                DROP COLUMN model_override, DROP COLUMN tuned_model, DROP COLUMN tune_state,
                DROP COLUMN tuned_at, DROP COLUMN tune_due_at, DROP COLUMN bakeoff;
            """,
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
