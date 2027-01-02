"""Expire captured source observations independently of polling success."""

import json
import logging
from time import monotonic

from django.db import OperationalError, transaction
from psycopg.errors import LockNotAvailable

from apps.commondata.collector.catalog import RECORD_DATES, record_date_expired
from apps.commondata.collector.compression import retain_compression_window
from apps.commondata.collector.window import cutoff

BATCH_SIZE = 1000

LOGGER = logging.getLogger("collector.retention")


EXPIRED_FACTS = """
    WITH record_expiry AS (SELECT unnest(%s::bigint[]) AS id),
    expired_facts AS (
        SELECT fact.id, fact.endpoint_id, record_expiry.id IS NOT NULL AS record_expired
        FROM public.facts_fact fact JOIN public.facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
        LEFT JOIN record_expiry ON record_expiry.id = fact.id
        WHERE endpoint.integration_key = %s AND endpoint.category = 'source'
          AND (record_expiry.id IS NOT NULL
               OR COALESCE(fact.captured_at, LEAST(fact.staged_at, fact.observed_at)) < %s)
    )
"""


def purge_captures(connection, now):
    from apps.commondata.collector.schedule import _poll_lock

    threshold = cutoff(now)
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT DISTINCT integration_key FROM public.facts_endpoint
            WHERE category = 'source' ORDER BY integration_key
        """)
        keys = [key for key, in cursor.fetchall()]
    deleted = retired = 0
    longest_lock_window = 0.0
    for key in keys:
        # Exclude polls across the autocommit generation read and purge.
        # Commit that read before starting the history scan.
        if not _poll_lock(connection, key):
            continue
        try:
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT capture_generation FROM public.collector_capture_state
                    WHERE integration_key = %s
                """, (key,))
                generation = cursor.fetchone()
            with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
                record_expired_ids = _record_expired_ids(cursor, key, threshold)
                removed, tombstones = _purge_integration(cursor, key, threshold, now, record_expired_ids)
                if not removed and not tombstones:
                    transaction.set_rollback(True, using=connection.alias)
                    continue
                # Validate after fact writes. Give way to queued DDL or a
                # binding reset that may itself be waiting for those writes.
                lock_started = monotonic()
                cursor.execute("LOCK TABLE public.collector_capture_state IN ROW SHARE MODE NOWAIT")
                cursor.execute("""
                    SELECT capture_generation FROM public.collector_capture_state
                    WHERE integration_key = %s FOR UPDATE NOWAIT
                """, (key,))
                if cursor.fetchone() != generation:
                    transaction.set_rollback(True, using=connection.alias)
                    continue
            longest_lock_window = max(longest_lock_window, monotonic() - lock_started)
            deleted += removed
            retired += tombstones
        except OperationalError as exc:
            if not isinstance(exc.__cause__, LockNotAvailable):
                raise
            LOGGER.info("Capture purge deferred for %s due to lock contention", key)
        finally:
            _poll_lock(connection, key, release=True)
    if deleted or retired:
        LOGGER.info(
            "Capture purge (cutoff %s): facts deleted=%d, records retired=%d, longest commit lock window=%.3fs",
            threshold.isoformat(), deleted, retired, longest_lock_window,
        )
    return deleted, retired


def _record_expired_ids(cursor, key, threshold):
    datasets = [dataset for dataset, paths in RECORD_DATES.get(key, {}).items() if paths]
    if not datasets:
        return []

    # Stream in change-run order. Each ditto inherits its anchor's date.
    cursor.execute("""
        DECLARE collector_record_age NO SCROLL CURSOR FOR
        SELECT fact.id, fact.endpoint_id, fact.source_record, endpoint.dataset, fact.marker, fact.payload::text
        FROM public.facts_fact fact JOIN public.facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
        WHERE endpoint.integration_key = %s AND endpoint.category = 'source'
          AND endpoint.dataset = ANY(%s) AND fact.state = 'settled'
        ORDER BY fact.endpoint_id, fact.source_record, fact.observed_at, fact.id
    """, (key, datasets))
    previous = None
    expired = False
    ids = []
    while True:
        cursor.execute("FETCH FORWARD %s FROM collector_record_age", (BATCH_SIZE,))
        rows = cursor.fetchall()
        if not rows:
            break
        for fact_id, endpoint, source, dataset, marker, payload in rows:
            identity = endpoint, source
            if identity != previous or marker != "ditto":
                expired = marker == "" and payload is not None and record_date_expired(
                    key, dataset, json.loads(payload), threshold,
                )
            previous = identity
            if expired:
                ids.append(fact_id)
    cursor.execute("CLOSE collector_record_age")
    return ids


def _purge_integration(cursor, key, threshold, now, record_expired_ids):
    expiry_params = (record_expired_ids, key, threshold)
    cursor.execute(EXPIRED_FACTS + "SELECT DISTINCT endpoint_id FROM expired_facts", expiry_params)
    endpoints = [endpoint for endpoint, in cursor.fetchall()]
    if not endpoints:
        return 0, 0

    # Snapshot candidates before promotion and tombstone writes.
    cursor.execute(
        "DECLARE collector_delete_age NO SCROLL CURSOR FOR " + EXPIRED_FACTS + "SELECT id FROM expired_facts",
        expiry_params,
    )

    # A record-expired anchor takes its entire ditto run with it. For a
    # capture-only expiry, move the payload to the first surviving ditto,
    # preserving its encoded clock fields and the current payload hash.
    cursor.execute(EXPIRED_FACTS + """, expired AS MATERIALIZED (
            SELECT base.id AS base_id, base.payload, base.clock_fields, replacement.id AS replacement_id
            FROM expired_facts doomed
            JOIN public.facts_fact base ON base.id = doomed.id
            JOIN LATERAL (
                SELECT ditto.id
                FROM public.facts_fact ditto
                WHERE ditto.endpoint_id = base.endpoint_id AND ditto.source_record = base.source_record
                  AND (ditto.observed_at, ditto.id) > (base.observed_at, base.id)
                  AND ditto.marker = 'ditto' AND COALESCE(ditto.captured_at, LEAST(ditto.staged_at, ditto.observed_at)) >= %s
                  AND NOT EXISTS (
                      SELECT FROM public.facts_fact intervening
                      WHERE intervening.endpoint_id = base.endpoint_id
                        AND intervening.source_record = base.source_record
                        AND intervening.state = 'settled' AND intervening.marker <> 'ditto'
                        AND (intervening.observed_at, intervening.id) > (base.observed_at, base.id)
                        AND (intervening.observed_at, intervening.id) < (ditto.observed_at, ditto.id)
                  )
                ORDER BY ditto.observed_at, ditto.id LIMIT 1
            ) replacement ON true
            WHERE NOT doomed.record_expired
              AND base.marker = '' AND base.state = 'settled'
        ), promoted AS (
            UPDATE public.facts_fact fact
            SET marker = '', payload = public.facts_at(expired.payload, expired.clock_fields, fact.observed_at),
                clock_fields = expired.clock_fields
            FROM expired WHERE fact.id = expired.replacement_id
            RETURNING expired.base_id, fact.id
        )
        UPDATE public.facts_record_current current
        SET fact_id = promoted.id
        FROM promoted
        WHERE current.fact_id = promoted.base_id
    """, (*expiry_params, threshold))

    # The established insert trigger retires the current pointer on a tombstone.
    cursor.execute(EXPIRED_FACTS + """
        INSERT INTO public.facts_fact (endpoint_id, source_record, observed_at, captured_at, state, marker)
        SELECT current.endpoint_id, current.source_record,
               GREATEST(%s, COALESCE(current.last_seen, fact.observed_at) + interval '1 microsecond'),
               %s, 'settled', 'tombstone'
        FROM public.facts_record_current current JOIN public.facts_fact fact ON fact.id = current.fact_id
        JOIN expired_facts expired ON expired.id = fact.id
    """, (*expiry_params, now, now))
    retired = cursor.rowcount

    cursor.execute(EXPIRED_FACTS + """
        UPDATE public.facts_endpoint endpoint
        SET latest_settled_fact_id = (
            SELECT fact.id FROM public.facts_fact fact
            WHERE fact.endpoint_id = endpoint.id
              AND NOT EXISTS (SELECT FROM expired_facts expired WHERE expired.id = fact.id)
              AND fact.state = 'settled' AND fact.marker <> 'tombstone'
            ORDER BY fact.observed_at DESC, fact.id DESC LIMIT 1
        )
        WHERE endpoint.id = ANY(%s)
    """, (*expiry_params, endpoints))
    deleted = 0
    while True:
        cursor.execute("FETCH FORWARD %s FROM collector_delete_age", (BATCH_SIZE,))
        ids = [fact_id for fact_id, in cursor.fetchall()]
        if not ids:
            break
        cursor.execute("DELETE FROM public.facts_fact WHERE id = ANY(%s)", (ids,))
        deleted += cursor.rowcount
    cursor.execute("CLOSE collector_delete_age")
    retain_compression_window(cursor, key)
    return deleted, retired
