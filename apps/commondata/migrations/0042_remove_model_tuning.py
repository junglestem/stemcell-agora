from django.db import migrations


def freeze_winners(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("LOCK TABLE public.collector_integration IN ACCESS EXCLUSIVE MODE")
        cursor.execute("""
            SELECT integration_key, model_override, tuned_model
            FROM public.collector_integration
            WHERE tuned_model IS NOT NULL
            ORDER BY integration_key
        """)
        # Manual overrides already had precedence. Use the same whitespace
        # handling as the composer when identifying the effective winners.
        frozen = [
            (winner.strip(), key)
            for key, override, winner in cursor.fetchall()
            if not (override or "").strip() and winner.strip()
        ]
        if frozen:
            cursor.executemany("""
                UPDATE public.collector_integration
                SET model_override = %s
                WHERE integration_key = %s
            """, frozen)
        for model, key in frozen:
            print(f"Frozen composer model for {key}: {model}")


class Migration(migrations.Migration):
    dependencies = [("commondata", "0041_conformance")]

    operations = [
        # A schema rollback keeps the frozen manual choices.
        migrations.RunPython(freeze_winners, migrations.RunPython.noop),
        migrations.RunSQL("""
            ALTER TABLE public.collector_integration
                DROP COLUMN tuned_model,
                DROP COLUMN tune_state,
                DROP COLUMN tuned_at,
                DROP COLUMN tune_due_at,
                DROP COLUMN bakeoff,
                DROP COLUMN tune_generation,
                DROP COLUMN override_generation,
                DROP COLUMN tune_clear_generation;
        """, """
            ALTER TABLE public.collector_integration
                ADD COLUMN tuned_model text
                    CHECK (tuned_model IS NULL OR char_length(tuned_model) BETWEEN 1 AND 200),
                ADD COLUMN tune_state text NOT NULL DEFAULT 'never'
                    CHECK (tune_state IN ('never', 'tuning', 'tuned')),
                ADD COLUMN tuned_at timestamptz,
                ADD COLUMN tune_due_at timestamptz,
                ADD COLUMN bakeoff jsonb
                    CHECK (bakeoff IS NULL OR jsonb_typeof(bakeoff) = 'object'),
                ADD COLUMN tune_generation bigint NOT NULL DEFAULT 0,
                ADD COLUMN override_generation bigint NOT NULL DEFAULT 0,
                ADD COLUMN tune_clear_generation bigint NOT NULL DEFAULT 0;
        """),
    ]
