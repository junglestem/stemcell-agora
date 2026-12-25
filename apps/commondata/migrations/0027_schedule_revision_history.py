from django.db import migrations


# A boundary is classified from the schedule revision in effect when its
# window closes. Each save, dispatch observation, mark, and settlement appends
# one interval at the moment that schedule takes effect. The single snapshot
# and its latest timestamp could not keep a change that landed between
# dispatcher passes, and a settlement stamped with the poll's start could
# govern a boundary the new deadline had not reached.
FORWARD = """
CREATE TABLE public.collector_schedule_revision (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    integration_key text NOT NULL
        REFERENCES public.collector_integration (integration_key) ON DELETE CASCADE,
    effective_at timestamptz NOT NULL,
    mode text NOT NULL,
    cadence_seconds integer NOT NULL,
    due_at timestamptz,
    last_fire_mark timestamptz,
    partial_retries integer NOT NULL DEFAULT 0,
    server_wait boolean NOT NULL DEFAULT false,
    CONSTRAINT collector_schedule_revision_cadence_check CHECK (cadence_seconds >= 1),
    CONSTRAINT collector_schedule_revision_partials_check CHECK (partial_retries >= 0)
);

CREATE INDEX collector_schedule_revision_governing
    ON public.collector_schedule_revision (integration_key, effective_at DESC, id DESC);

INSERT INTO public.collector_schedule_revision
    (integration_key, effective_at, mode, cadence_seconds, due_at,
     last_fire_mark, partial_retries, server_wait)
SELECT s.integration_key, s.compression_boundary,
       coalesce(s.compression_mode, 'auto'), s.compression_cadence, s.compression_due,
       s.compression_mark, coalesce(s.compression_partials, 0),
       coalesce(s.compression_server_wait, false)
FROM public.collector_state s
WHERE s.compression_boundary IS NOT NULL
  AND s.compression_cadence IS NOT NULL;

INSERT INTO public.collector_schedule_revision
    (integration_key, effective_at, mode, cadence_seconds, due_at,
     last_fire_mark, partial_retries, server_wait)
SELECT i.integration_key, coalesce(s.schedule_revised_at, now()),
       coalesce(i.cadence_mode, 'auto'), i.cadence_seconds, s.due_at,
       s.last_fire_mark, coalesce(s.partial_retries, 0),
       coalesce(s.throttle_streak > 0 OR s.paced_continuation, false)
FROM public.collector_state s
JOIN public.collector_integration i ON i.integration_key = s.integration_key
WHERE i.cadence_seconds >= 1
  AND NOT EXISTS (
      SELECT 1
      FROM public.collector_schedule_revision AS revision
      WHERE revision.integration_key = s.integration_key
        AND revision.mode = coalesce(i.cadence_mode, 'auto')
        AND revision.cadence_seconds = i.cadence_seconds
        AND revision.due_at IS NOT DISTINCT FROM s.due_at
        AND revision.last_fire_mark IS NOT DISTINCT FROM s.last_fire_mark
        AND revision.partial_retries = coalesce(s.partial_retries, 0)
        AND revision.server_wait
            = coalesce(s.throttle_streak > 0 OR s.paced_continuation, false)
  );

ALTER TABLE public.collector_state
    DROP COLUMN compression_server_wait,
    DROP COLUMN compression_partials,
    DROP COLUMN compression_mark,
    DROP COLUMN compression_due,
    DROP COLUMN compression_cadence,
    DROP COLUMN compression_mode,
    DROP COLUMN compression_boundary,
    DROP COLUMN schedule_revised_at;
"""

REVERSE = """
ALTER TABLE public.collector_state
    ADD COLUMN schedule_revised_at timestamptz,
    ADD COLUMN compression_boundary timestamptz,
    ADD COLUMN compression_mode text,
    ADD COLUMN compression_cadence integer,
    ADD COLUMN compression_due timestamptz,
    ADD COLUMN compression_mark timestamptz,
    ADD COLUMN compression_partials integer,
    ADD COLUMN compression_server_wait boolean;

DROP TABLE public.collector_schedule_revision;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0026_compression_governing_schedule")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
