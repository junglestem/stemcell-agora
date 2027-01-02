"""Short-lived request/reply transport for QuickBooks bypass reads."""
import json
import logging
from multiprocessing import parent_process
from time import monotonic, sleep
from uuid import uuid4

import django
from django.db import DatabaseError, connections, transaction

logger = logging.getLogger(__name__)
POLL_INTERVAL_SECONDS = 0.1
MAX_READ_SECONDS = 20


def _exchange(connection, deadline, sql, params, *, fetch=False):
    milliseconds = int((deadline - monotonic()) * 1000)
    if milliseconds <= 0:
        return None
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        cursor.execute("SELECT set_config('statement_timeout', %s, true)", (str(milliseconds),))
        cursor.execute(sql, params)
        return cursor.fetchone() if fetch else None


def request(connection, payload, deadline):
    request_id = uuid4()
    # The collector needs an expiry it can compare on a different machine.
    # Compute it using the shared database clock and the web's remaining budget.
    remaining = max(0, deadline - monotonic())
    _exchange(connection, deadline, """
        INSERT INTO public.quickbooks_source_request (id, expires_at, request)
        VALUES (%s, statement_timestamp() + %s * interval '1 second', %s::jsonb)
    """, (request_id, remaining, json.dumps(payload)))
    while monotonic() < deadline:
        row = _exchange(connection, deadline, """
            DELETE FROM public.quickbooks_source_request
            WHERE id = %s AND response IS NOT NULL
            RETURNING response::text
        """, (request_id,), fetch=True)
        if row is not None and monotonic() < deadline:
            return json.loads(row[0])
        sleep(min(POLL_INTERVAL_SECONDS, max(0, deadline - monotonic())))
    # The collector sweeps expired requests, including replies abandoned by a web worker.
    return None


def serve_one(connection, execute):
    """Claim in autocommit so a network read holds no lock on the handoff."""
    started = monotonic()
    with connection.cursor() as cursor:
        cursor.execute("""
            WITH next_request AS (
                SELECT id FROM public.quickbooks_source_request
                WHERE NOT claimed AND expires_at > statement_timestamp()
                ORDER BY expires_at
                LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            UPDATE public.quickbooks_source_request AS r SET claimed = true
            FROM next_request WHERE r.id = next_request.id
            RETURNING r.id, r.request::text, extract(epoch FROM r.expires_at - statement_timestamp())
        """)
        row = cursor.fetchone()
    if row is None:
        return False
    request_id, payload, remaining = row
    deadline = started + min(MAX_READ_SECONDS, float(remaining))
    if deadline <= monotonic():
        return True
    try:
        response = json.dumps(execute(connection, json.loads(payload), deadline), allow_nan=False)
    except Exception as exc:
        logger.error("QuickBooks source request failed in the collector (%s)", type(exc).__name__)
        response = '{"collector_error": true}'
    with connection.cursor() as cursor:
        cursor.execute("""
            UPDATE public.quickbooks_source_request SET response = %s::jsonb
            WHERE id = %s AND expires_at > statement_timestamp()
        """, (response, request_id))
    return True


def serve(stop):
    """Run as the collector's child so the source HTTP deadline can interrupt I/O."""
    django.setup()
    from apps.moab.services import execute_quickbooks_source

    parent = parent_process()
    connection = connections["agora_collector"]
    next_sweep = 0
    try:
        while parent.is_alive() and not stop.is_set():
            try:
                if connection.connection is None:
                    with connection.cursor() as cursor:
                        cursor.execute("SET statement_timeout = '2s'")
                if monotonic() >= next_sweep:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "DELETE FROM public.quickbooks_source_request WHERE expires_at <= statement_timestamp()"
                        )
                    next_sweep = monotonic() + 1
                if serve_one(connection, execute_quickbooks_source):
                    continue
            except DatabaseError:
                logger.warning("QuickBooks source handoff database is unavailable")
                connection.close()
                stop.wait(1)
            stop.wait(POLL_INTERVAL_SECONDS)
    finally:
        connection.close()
