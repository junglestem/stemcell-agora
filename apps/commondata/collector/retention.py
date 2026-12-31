"""Expire captured source observations independently of polling success."""

import logging

from django.db import transaction

from apps.commondata.collector.compression import retain_compression_window
from apps.commondata.collector.window import cutoff

LOGGER = logging.getLogger("collector.retention")


def purge_captures(connection, now):
    from apps.commondata.collector.schedule import POLL_LOCK_NAMESPACE

    threshold = cutoff(now)
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT DISTINCT endpoint.integration_key
            FROM public.facts_fact fact JOIN public.facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
            WHERE COALESCE(fact.captured_at, LEAST(fact.staged_at, fact.observed_at)) < %s AND endpoint.category = 'source'
            ORDER BY endpoint.integration_key
        """, (threshold,))
        keys = [key for key, in cursor.fetchall()]
    deleted = retired = 0
    for key in keys:
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            # Exclude in-flight reads, including QuickBooks' comparison against
            # stored payloads. Binding resets also lock the integration row.
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (POLL_LOCK_NAMESPACE, key))
            if not cursor.fetchone()[0]:
                continue
            cursor.execute("""
                SELECT integration_key FROM public.collector_integration
                WHERE integration_key = %s FOR UPDATE
            """, (key,))
            removed, tombstones = _purge_integration(cursor, key, threshold, now)
            deleted += removed
            retired += tombstones
    if deleted or retired:
        LOGGER.info("Capture purge (cutoff %s): facts deleted=%d, records retired=%d",
                    threshold.isoformat(), deleted, retired)
    return deleted, retired


def _purge_integration(cursor, key, threshold, now):
    cursor.execute("""
        SELECT DISTINCT endpoint.id FROM public.facts_endpoint endpoint
        JOIN public.facts_fact fact ON fact.endpoint_id = endpoint.id
        WHERE endpoint.integration_key = %s AND endpoint.category = 'source'
          AND COALESCE(fact.captured_at, LEAST(fact.staged_at, fact.observed_at)) < %s
    """, (key, threshold))
    endpoints = [endpoint for endpoint, in cursor.fetchall()]
    if not endpoints:
        return 0, 0

    # Move each expired payload forward to the first surviving ditto in its
    # change run. Preserve the encoded clock fields and the current payload hash.
    cursor.execute("""
        WITH expired AS MATERIALIZED (
            SELECT base.id AS base_id, base.payload, base.clock_fields, replacement.id AS replacement_id
            FROM public.facts_fact base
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
            WHERE base.endpoint_id = ANY(%s) AND COALESCE(base.captured_at, LEAST(base.staged_at, base.observed_at)) < %s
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
    """, (threshold, endpoints, threshold))

    # The established insert trigger retires the current pointer on a tombstone.
    cursor.execute("""
        INSERT INTO public.facts_fact (endpoint_id, source_record, observed_at, captured_at, state, marker)
        SELECT current.endpoint_id, current.source_record,
               GREATEST(%s, COALESCE(current.last_seen, fact.observed_at) + interval '1 microsecond'),
               %s, 'settled', 'tombstone'
        FROM public.facts_record_current current JOIN public.facts_fact fact ON fact.id = current.fact_id
        WHERE current.endpoint_id = ANY(%s) AND COALESCE(fact.captured_at, LEAST(fact.staged_at, fact.observed_at)) < %s
    """, (now, now, endpoints, threshold))
    retired = cursor.rowcount

    cursor.execute("""
        UPDATE public.facts_endpoint endpoint
        SET latest_settled_fact_id = (
            SELECT fact.id FROM public.facts_fact fact
            WHERE fact.endpoint_id = endpoint.id AND COALESCE(fact.captured_at, LEAST(fact.staged_at, fact.observed_at)) >= %s
              AND fact.state = 'settled' AND fact.marker <> 'tombstone'
            ORDER BY fact.observed_at DESC, fact.id DESC LIMIT 1
        )
        WHERE endpoint.id = ANY(%s)
    """, (threshold, endpoints))
    cursor.execute("""
        DELETE FROM public.facts_fact WHERE endpoint_id = ANY(%s) AND COALESCE(captured_at, LEAST(staged_at, observed_at)) < %s
    """, (endpoints, threshold))
    deleted = cursor.rowcount
    retain_compression_window(cursor, key)
    return deleted, retired
