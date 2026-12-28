from django.db import migrations


INDEX = "facts_fact_capture_health"


def create_cover(apps, schema_editor):
    # A cancelled concurrent build leaves an invalid index. Drop it on retry.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            SELECT indisvalid FROM pg_index
            WHERE indexrelid = to_regclass('public.facts_fact_capture_health')
        """)
        existing = cursor.fetchone()
    if existing == (True,):
        return
    if existing is not None:
        drop_cover(apps, schema_editor)
    concurrent = "" if schema_editor.connection.in_atomic_block else "CONCURRENTLY"
    # Key columns allow B-tree deduplication for facts sharing a poll timestamp.
    schema_editor.execute(f"""
        CREATE INDEX {concurrent} {INDEX}
        ON public.facts_fact (endpoint_id, observed_at, state, marker, is_change, retained_anchor)
    """)


def drop_cover(apps, schema_editor):
    concurrent = "" if schema_editor.connection.in_atomic_block else "CONCURRENTLY"
    schema_editor.execute(f"DROP INDEX {concurrent} IF EXISTS public.{INDEX}")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("commondata", "0033_always_on_ditto")]
    operations = [migrations.RunPython(create_cover, drop_cover, atomic=False)]
