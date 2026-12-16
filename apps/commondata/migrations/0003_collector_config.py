from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0002_telemetry")]
    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_integration
                DROP CONSTRAINT collector_integration_credential_env_check,
                ALTER COLUMN credential_env TYPE text[]
                    USING CASE WHEN credential_env IS NOT NULL THEN ARRAY[credential_env] END,
                ADD CONSTRAINT collector_integration_credential_env_check CHECK (
                    array_position(credential_env, NULL) IS NULL
                    AND array_to_string(credential_env, ',') ~ '^([A-Z_][A-Z0-9_]*(,[A-Z_][A-Z0-9_]*)*)?$'
                ),
                ADD COLUMN settings jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(settings) = 'object');
            """,
        ),
    ]
