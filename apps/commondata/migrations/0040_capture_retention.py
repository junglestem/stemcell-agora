"""Track capture age independently of mutable health freshness."""

from django.db import migrations


def build_capture_age_index(apps, schema_editor):
    concurrently = "" if schema_editor.connection.in_atomic_block else " CONCURRENTLY"
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            SELECT indisvalid FROM pg_catalog.pg_index
            WHERE indexrelid = to_regclass('public.facts_fact_capture_age')
        """)
        existing = cursor.fetchone()
    if existing == (True,):
        return
    if existing is not None:
        schema_editor.execute(f"DROP INDEX{concurrently} public.facts_fact_capture_age")
    schema_editor.execute(
        f"CREATE INDEX{concurrently} facts_fact_capture_age ON public.facts_fact "
        "(COALESCE(captured_at, LEAST(staged_at, observed_at)), endpoint_id)"
    )


def drop_capture_age_index(apps, schema_editor):
    concurrently = "" if schema_editor.connection.in_atomic_block else " CONCURRENTLY"
    schema_editor.execute(f"DROP INDEX{concurrently} IF EXISTS public.facts_fact_capture_age")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("commondata", "0039_capture_binding_reset")]

    operations = [
        migrations.RunSQL(
            # Leave legacy rows null to avoid rewriting the fact heap during
            # deployment. They use their original observation/initial stage clock.
            """
            ALTER TABLE public.facts_fact ADD COLUMN IF NOT EXISTS captured_at timestamptz;
            ALTER TABLE public.facts_fact ALTER COLUMN captured_at SET DEFAULT now();
            """,
            "ALTER TABLE public.facts_fact DROP COLUMN captured_at",
        ),
        migrations.RunPython(build_capture_age_index, drop_capture_age_index, atomic=False),
    ]
