from importlib import import_module

from django.db import migrations


FORWARD = """
-- Previous counters could represent projected savings. Keep only actual writes.
UPDATE public.collector_capture_stat AS stat
SET dittos = (integration.capture_evidence->>'stored_dittos')::bigint
FROM public.collector_integration AS integration
WHERE stat.integration_key = integration.integration_key;

UPDATE public.collector_integration
SET capture_evidence = jsonb_strip_nulls(jsonb_build_object(
    'binding', capture_evidence->'binding',
    'datasets', capture_evidence->'datasets'
));

ALTER TABLE public.collector_capture_stat DROP COLUMN dedup_active;
ALTER TABLE public.collector_integration
    DROP COLUMN capture_mode,
    DROP COLUMN capture_pinned,
    DROP COLUMN capture_set_by,
    DROP COLUMN capture_set_kind,
    DROP COLUMN capture_set_at,
    DROP COLUMN capture_reason;
"""


# Restore the prior schema with its defaults. Discarded settings and promotion
# samples cannot be recovered, but the previous collector can read actual counts.
legacy = import_module("apps.commondata.migrations.0009_capture_mode")
REVERSE = legacy.FORWARD.split("CREATE TABLE public.collector_capture_stat", 1)[0] + """
ALTER TABLE public.collector_capture_stat ADD COLUMN dedup_active boolean NOT NULL DEFAULT false;

UPDATE public.collector_integration AS integration
SET capture_evidence = integration.capture_evidence || jsonb_build_object('stored_dittos', stat.dittos)
FROM public.collector_capture_stat AS stat
WHERE stat.integration_key = integration.integration_key AND stat.dittos IS NOT NULL;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0032_websites_watched_sites")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
