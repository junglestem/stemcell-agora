from django.db import migrations

# Capture mode is stored beside cadence_seconds. The collector dispatch does not
# read it. #198's promotion worker will. A manual choice from Integration health
# sets capture_pinned; Automatic clears it. Dedup counters live on
# collector_capture_stat and stay inactive (dedup_active false, counts null)
# until that engine writes them.

FORWARD = """
ALTER TABLE public.collector_integration
    ADD COLUMN capture_mode text NOT NULL DEFAULT 'off',
    ADD COLUMN capture_pinned boolean NOT NULL DEFAULT false,
    ADD COLUMN capture_set_by text NOT NULL DEFAULT '',
    ADD COLUMN capture_set_kind text NOT NULL DEFAULT '',
    ADD COLUMN capture_set_at timestamptz,
    ADD COLUMN capture_reason text NOT NULL DEFAULT '',
    ADD CONSTRAINT collector_integration_capture_mode_check
        CHECK (capture_mode IN ('off', 'shadow', 'on')),
    ADD CONSTRAINT collector_integration_capture_set_kind_check
        CHECK (capture_set_kind IN ('', 'manual', 'worker')),
    ADD CONSTRAINT collector_integration_capture_reason_check
        CHECK (char_length(capture_reason) <= 200),
    ADD CONSTRAINT collector_integration_capture_set_by_check
        CHECK (char_length(capture_set_by) <= 320),
    ADD CONSTRAINT collector_integration_capture_provenance_check
        CHECK (
            (capture_set_at IS NULL AND capture_set_kind = '' AND capture_set_by = ''
                AND capture_reason = '' AND NOT capture_pinned)
            OR
            (capture_set_at IS NOT NULL AND capture_set_kind IN ('manual', 'worker')
                AND capture_set_by <> '' AND capture_reason <> '')
        );

CREATE TABLE public.collector_capture_stat (
    integration_key text PRIMARY KEY
        REFERENCES public.collector_integration (integration_key) ON DELETE CASCADE,
    measured_at timestamptz,
    captures bigint CHECK (captures >= 0),
    changes bigint CHECK (changes >= 0),
    records bigint CHECK (records >= 0),
    history_rows bigint CHECK (history_rows >= 0),
    read_latency_ms integer CHECK (read_latency_ms >= 0),
    read_measured_at timestamptz,
    dedup_active boolean NOT NULL DEFAULT false,
    dittos bigint CHECK (dittos >= 0),
    volatile_fields bigint CHECK (volatile_fields >= 0)
);
"""

REVERSE = """
DROP TABLE IF EXISTS public.collector_capture_stat;
ALTER TABLE public.collector_integration
    DROP CONSTRAINT collector_integration_capture_provenance_check,
    DROP CONSTRAINT collector_integration_capture_set_by_check,
    DROP CONSTRAINT collector_integration_capture_reason_check,
    DROP CONSTRAINT collector_integration_capture_set_kind_check,
    DROP CONSTRAINT collector_integration_capture_mode_check,
    DROP COLUMN capture_reason,
    DROP COLUMN capture_set_at,
    DROP COLUMN capture_set_kind,
    DROP COLUMN capture_set_by,
    DROP COLUMN capture_pinned,
    DROP COLUMN capture_mode;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0008_facts_record_current")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
