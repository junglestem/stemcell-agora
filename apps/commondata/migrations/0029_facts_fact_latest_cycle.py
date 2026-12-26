from django.db import migrations


# dataset_health reads one latest fact per endpoint: ORDER BY staged_at DESC, state ASC
# LIMIT 1. facts_fact_history is (endpoint_id, staged_at) and can walk staged_at
# backward, but the state tie-break is not in that order. When a poll stamps one
# staged_at on the whole endpoint, PostgreSQL sorts that history. ExchangeRate is
# hundreds of thousands of rows in a bloated heap, and that sort exceeds the web
# role's statement timeout (#474).
#
# This index matches the probe. LIMIT 1 stops on the first entry. state ASC keeps
# the existing tie-break: a failed row sorts before a settled row that shares
# staged_at. latest_settled_fact_id is not that row. It points at the latest
# non-tombstone settled fact by observed_at.
FORWARD = """
CREATE INDEX facts_fact_latest_cycle
    ON public.facts_fact (endpoint_id, staged_at DESC, state);
"""

REVERSE = """
DROP INDEX IF EXISTS public.facts_fact_latest_cycle;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0028_compression_measurement_window")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
