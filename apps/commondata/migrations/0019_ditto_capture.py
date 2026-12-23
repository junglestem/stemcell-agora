from importlib import import_module

from django.db import migrations


reads = import_module("apps.commondata.migrations.0014_department_fact_reads")
history = reads.department_view(reads.history)
current = reads.department_view(reads.current)

FORWARD = """
ALTER TABLE public.collector_integration ADD COLUMN capture_evidence jsonb NOT NULL DEFAULT '{}';
ALTER TABLE public.facts_fact
    ADD COLUMN marker text NOT NULL DEFAULT '',
    ADD COLUMN clock_fields text[] NOT NULL DEFAULT ARRAY[]::text[],
    ADD COLUMN retained_anchor boolean NOT NULL DEFAULT false,
    ADD COLUMN is_change boolean NOT NULL DEFAULT true,
    DROP CONSTRAINT facts_fact_check,
    ADD CHECK (
        (state = 'failed' AND marker = '' AND payload IS NULL AND error_class IS NOT NULL)
        OR (state = 'settled' AND error_class IS NULL AND (
            (marker = '' AND payload IS NOT NULL)
            OR (marker IN ('ditto', 'tombstone') AND payload IS NULL AND cardinality(clock_fields) = 0)
        ))
    );
ALTER TABLE public.facts_record_current
    ADD COLUMN payload_hash text,
    ADD COLUMN last_observation_id bigint,
    ADD COLUMN last_seen timestamptz,
    ADD COLUMN last_staged_at timestamptz;

CREATE INDEX facts_fact_change_stream
    ON public.facts_fact (endpoint_id, source_record, observed_at DESC, id DESC)
    WHERE state = 'settled' AND marker <> 'ditto';
CREATE INDEX facts_fact_tombstones
    ON public.facts_fact (endpoint_id, source_record, observed_at DESC)
    WHERE marker = 'tombstone';

CREATE OR REPLACE FUNCTION public.facts_point_current() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF NEW.state <> 'settled' THEN
        RETURN NEW;
    END IF;
    IF NEW.marker = 'ditto' THEN
        UPDATE facts_record_current
        SET last_observation_id = NEW.id, last_seen = NEW.observed_at, last_staged_at = NEW.staged_at
        WHERE endpoint_id = NEW.endpoint_id AND source_record = NEW.source_record
          AND last_seen < NEW.observed_at AND payload_hash IS NOT NULL;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'A ditto requires a current payload and a later observation';
        END IF;
    ELSIF NEW.marker = 'tombstone' THEN
        DELETE FROM facts_record_current
        WHERE endpoint_id = NEW.endpoint_id AND source_record = NEW.source_record
          AND COALESCE(last_seen, (SELECT observed_at FROM facts_fact WHERE id = fact_id)) < NEW.observed_at;
    ELSIF NOT EXISTS (
        SELECT FROM facts_fact WHERE endpoint_id = NEW.endpoint_id AND source_record = NEW.source_record
          AND marker = 'tombstone' AND observed_at >= NEW.observed_at
    ) THEN
        INSERT INTO facts_record_current AS cur
            (endpoint_id, source_record, fact_id, last_observation_id, last_seen, last_staged_at)
        VALUES (NEW.endpoint_id, NEW.source_record, NEW.id, NEW.id, NEW.observed_at, NEW.staged_at)
        ON CONFLICT (endpoint_id, source_record) DO UPDATE
        SET fact_id = EXCLUDED.fact_id,
            last_observation_id = CASE WHEN cur.last_seen > EXCLUDED.last_seen THEN cur.last_observation_id
                                       ELSE EXCLUDED.last_observation_id END,
            last_seen = GREATEST(cur.last_seen, EXCLUDED.last_seen),
            last_staged_at = CASE WHEN cur.last_seen > EXCLUDED.last_seen THEN cur.last_staged_at
                                  ELSE EXCLUDED.last_staged_at END,
            payload_hash = NULL
        WHERE (SELECT ROW(f.observed_at, f.id) FROM facts_fact f WHERE f.id = cur.fact_id)
            < ROW(NEW.observed_at, NEW.id);
    END IF;
    RETURN NEW;
END;
$$;

-- An omitted field is reconstructed only when staging verified the exact
-- captured string against the observation timestamp and its encoding.
CREATE FUNCTION public.facts_at(payload jsonb, clock_fields text[], observed timestamptz)
RETURNS jsonb LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    SELECT CASE WHEN cardinality(clock_fields) = 0 THEN payload ELSE payload || (
        SELECT jsonb_object_agg(field, to_char(observed AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'))
        FROM unnest(clock_fields) AS field
    ) END
$$;
"""

HISTORY = history.replace(
    "f.staged_at, f.payload,",
    """f.staged_at,
                   CASE WHEN f.marker = 'ditto' THEN
                       public.facts_at(anchor.payload, anchor.clock_fields, f.observed_at)
                   ELSE f.payload END AS payload,""",
).replace(
    "WHERE f.state = 'settled'",
    """LEFT JOIN LATERAL (
                SELECT base.payload, base.clock_fields
                FROM public.facts_fact base
                WHERE f.marker = 'ditto' AND base.state = 'settled' AND base.marker <> 'ditto'
                  AND base.endpoint_id = f.endpoint_id AND base.source_record = f.source_record
                  AND (base.observed_at, base.id) < (f.observed_at, f.id)
                ORDER BY base.observed_at DESC, base.id DESC LIMIT 1
            ) anchor ON true
            WHERE f.state = 'settled' AND f.marker <> 'tombstone' AND NOT f.retained_anchor
              AND (f.marker <> 'ditto' OR anchor.payload IS NOT NULL)""",
)
CURRENT = current.replace(
    "SELECT f.id,", "SELECT COALESCE(c.last_observation_id, f.id) AS id,",
).replace(
    "f.observed_at, f.staged_at, f.payload,",
    """COALESCE(c.last_seen, f.observed_at) AS observed_at,
                   COALESCE(c.last_staged_at, f.staged_at) AS staged_at,
                   CASE WHEN c.last_seen > f.observed_at THEN
                       public.facts_at(f.payload, f.clock_fields, c.last_seen)
                   ELSE f.payload END AS payload,""",
)

REVERSE = """
-- Materialize existing observations before restoring the original payload constraint.
UPDATE public.facts_fact f SET payload = v.payload, marker = ''
FROM (
    SELECT mark.id, public.facts_at(anchor.payload, anchor.clock_fields, mark.observed_at) AS payload
    FROM public.facts_fact mark
    CROSS JOIN LATERAL (
        SELECT base.payload, base.clock_fields
        FROM public.facts_fact base
        WHERE base.endpoint_id = mark.endpoint_id AND base.source_record = mark.source_record
          AND base.state = 'settled' AND base.marker <> 'ditto'
          AND (base.observed_at, base.id) < (mark.observed_at, mark.id)
        ORDER BY base.observed_at DESC, base.id DESC LIMIT 1
    ) anchor
    WHERE mark.marker = 'ditto'
) v WHERE f.id = v.id AND v.payload IS NOT NULL;
UPDATE public.facts_record_current c SET fact_id = (
    SELECT f.id FROM public.facts_fact f
    WHERE f.endpoint_id = c.endpoint_id AND f.source_record = c.source_record
      AND f.observed_at = c.last_seen AND f.state = 'settled' AND f.marker = ''
    ORDER BY f.id DESC LIMIT 1
)
WHERE c.last_seen > (SELECT observed_at FROM public.facts_fact WHERE id = c.fact_id);
UPDATE public.facts_endpoint e SET latest_settled_fact_id = (
    SELECT f.id FROM public.facts_fact f WHERE f.endpoint_id = e.id AND f.state = 'settled' AND f.marker = '' AND NOT f.retained_anchor
    ORDER BY f.observed_at DESC, f.id DESC LIMIT 1
);
DELETE FROM public.facts_fact WHERE marker <> '' OR retained_anchor;
DROP FUNCTION public.facts_at(jsonb, text[], timestamptz);
ALTER TABLE public.facts_fact DROP COLUMN marker, DROP COLUMN clock_fields, DROP COLUMN retained_anchor, DROP COLUMN is_change;
ALTER TABLE public.facts_fact ADD CHECK (
    (state = 'settled' AND payload IS NOT NULL AND error_class IS NULL)
    OR (state = 'failed' AND payload IS NULL AND error_class IS NOT NULL)
);
ALTER TABLE public.facts_record_current
    DROP COLUMN payload_hash, DROP COLUMN last_observation_id, DROP COLUMN last_seen, DROP COLUMN last_staged_at;
ALTER TABLE public.collector_integration DROP COLUMN capture_evidence;
"""


ORIGINAL_TRIGGER = "CREATE OR REPLACE FUNCTION facts_point_current()" + reads.current_module.FORWARD.split(
    "CREATE FUNCTION facts_point_current()", 1
)[1].split("CREATE TRIGGER", 1)[0]


class Migration(migrations.Migration):
    dependencies = [("commondata", "0018_collector_waiting_for_reset")]
    operations = [migrations.RunSQL(
        FORWARD + HISTORY + CURRENT,
        history + current + REVERSE + ORIGINAL_TRIGGER,
    )]
