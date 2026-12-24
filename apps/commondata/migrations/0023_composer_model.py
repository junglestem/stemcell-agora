from django.db import migrations

# The owner-managed composer registry. Seed colors are the measured pairs.
# agora_app is granted in the role map (dbroles.relation_grants), not here.

CREATE = """
CREATE TABLE public.composer_model (
    model_id text PRIMARY KEY
        CHECK (char_length(model_id) BETWEEN 1 AND 200),
    label text NOT NULL
        CHECK (char_length(label) BETWEEN 1 AND 80),
    light_fill text NOT NULL CHECK (light_fill ~ '^#[0-9A-F]{6}$'),
    light_ink text NOT NULL CHECK (light_ink ~ '^#[0-9A-F]{6}$'),
    dark_fill text NOT NULL CHECK (dark_fill ~ '^#[0-9A-F]{6}$'),
    dark_ink text NOT NULL CHECK (dark_ink ~ '^#[0-9A-F]{6}$'),
    added_at timestamptz NOT NULL DEFAULT now()
);
"""

DROP = "DROP TABLE public.composer_model;"


def seed(apps, schema_editor):
    from apps.moab.model_registry import CANDIDATES

    with schema_editor.connection.cursor() as cursor:
        for spec in CANDIDATES:
            cursor.execute("""
                INSERT INTO public.composer_model
                    (model_id, label, light_fill, light_ink, dark_fill, dark_ink)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
            """, (spec.id, spec.label, spec.light_fill, spec.light_ink, spec.dark_fill, spec.dark_ink))


class Migration(migrations.Migration):
    dependencies = [("commondata", "0022_system_heartbeat")]
    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
