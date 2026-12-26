from django.db import migrations
from django.db.utils import NotSupportedError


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
#
# Build it with CREATE INDEX CONCURRENTLY. A plain CREATE INDEX holds SHARE on
# public.facts_fact until the migration commits, and collector INSERT, UPDATE,
# and DELETE queue behind the scan. agora_migrate sets neither statement_timeout
# nor lock_timeout. ShareUpdateExclusiveLock, which CONCURRENTLY takes, does not
# make those writes wait.
#
# CONCURRENTLY cannot run inside a transaction, so this migration is non-atomic.
# migrate_agora calls migrate before the grant transaction, so the deploy build
# takes ShareUpdateExclusiveLock. An interrupted build leaves the name behind
# as an invalid index, and Django does not record the migration when the
# statement fails. The next migrate runs this operation again: a valid index
# with this definition stays, and an invalid one is dropped and built again.
# A caller that already holds a transaction, including a TestCase that replays
# this migration, gets plain CREATE INDEX and DROP INDEX. CONCURRENTLY is
# illegal there, and that DDL rolls back with the caller. facts_fact is not a
# Django model, so this is RunPython rather than AddIndexConcurrently.
INDEX_NAME = "facts_fact_latest_cycle"
# pg_get_indexdef form. CONCURRENTLY is how the index is built, not part of its definition.
DEFINITION = (
    "CREATE INDEX facts_fact_latest_cycle ON public.facts_fact "
    "USING btree (endpoint_id, staged_at DESC, state)"
)


def _use_concurrently(schema_editor):
    """Concurrent DDL only when this migration did not open a transaction.

    atomic = False keeps the deploy build out of a transaction. An outer
    transaction, such as Django TestCase replaying history, cannot run
    CREATE INDEX CONCURRENTLY, so that caller gets plain index DDL.
    """
    if schema_editor.atomic_migration:
        raise NotSupportedError(
            "facts_fact_latest_cycle is built with CREATE INDEX CONCURRENTLY. "
            "Keep atomic = False on this migration."
        )
    return not schema_editor.connection.in_atomic_block


def _existing(schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            SELECT i.indisvalid, pg_get_indexdef(i.indexrelid)
            FROM pg_catalog.pg_index AS i
            JOIN pg_catalog.pg_class AS idx ON idx.oid = i.indexrelid
            JOIN pg_catalog.pg_namespace AS nsp ON nsp.oid = idx.relnamespace
            JOIN pg_catalog.pg_class AS tbl ON tbl.oid = i.indrelid
            WHERE nsp.nspname = 'public'
              AND idx.relname = %s
              AND tbl.relname = 'facts_fact'
        """, [INDEX_NAME])
        return cursor.fetchone()


def _drop_sql(concurrent):
    if concurrent:
        return f"DROP INDEX CONCURRENTLY IF EXISTS public.{INDEX_NAME}"
    return f"DROP INDEX IF EXISTS public.{INDEX_NAME}"


def _create_sql(concurrent):
    if concurrent:
        return (
            "CREATE INDEX CONCURRENTLY facts_fact_latest_cycle "
            "ON public.facts_fact (endpoint_id, staged_at DESC, state)"
        )
    return (
        "CREATE INDEX facts_fact_latest_cycle "
        "ON public.facts_fact (endpoint_id, staged_at DESC, state)"
    )


def create_facts_fact_latest_cycle(apps, schema_editor):
    concurrent = _use_concurrently(schema_editor)
    existing = _existing(schema_editor)
    if existing is not None:
        valid, definition = existing
        if valid and definition == DEFINITION:
            return
        if valid:
            raise RuntimeError(
                f"public.{INDEX_NAME} is already valid with definition {definition!r}."
            )
        schema_editor.execute(_drop_sql(concurrent), params=None)
    schema_editor.execute(_create_sql(concurrent), params=None)


def drop_facts_fact_latest_cycle(apps, schema_editor):
    schema_editor.execute(_drop_sql(_use_concurrently(schema_editor)), params=None)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("commondata", "0028_compression_measurement_window")]
    operations = [
        migrations.RunPython(
            create_facts_fact_latest_cycle,
            drop_facts_fact_latest_cycle,
            atomic=False,
        ),
    ]
