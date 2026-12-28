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


class Migration(migrations.Migration):
    dependencies = [("commondata", "0031_collector_run_order")]
    operations = [migrations.RunSQL(FORWARD)]
