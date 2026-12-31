"""Read one barrier-crossing query from the source. Nothing here is staged.

The poll's clock is ``SOURCE_READ_TIMEOUT_SECONDS``. That budget is not
gunicorn's worker timeout, and this path does not raise the worker timeout.
"""
import logging
import os
from datetime import date, datetime, timezone
from time import monotonic

from django.conf import settings
from django.db import connections

from apps.commondata.services import (
    NotConfigured,
    PollError,
    quickbooks_credential_names,
    resolve_collector_credentials,
    source_fact,
    source_http,
    source_reader,
)

from .. import integrations
from ..integrations.read_route import asked
from .staged import CATALOG_SURFACES, project_records

logger = logging.getLogger(__name__)

PAGE_CAP = 50
_GA4_EARLIEST = date(2015, 8, 14)
_TOKEN_FACT = (
    "QuickBooks accepts a date-bounded query on this record. "
    "The company token is held by the collector, and this process cannot open it."
)


def read(owner, query, entity, scope, *, now):
    """The source's answer for this query. ``scope`` is unused: the route already passed the viewer."""
    del scope
    key = owner.key
    dataset = CATALOG_SURFACES.get(key, {}).get(query.entity, (query.entity,))[0]
    note = source_fact(key, dataset)
    if note is not None or source_reader(key) is None:
        return _stated(owner, dataset, note or "This route does not call a date-bounded form of this source.")
    window = asked(query, entity, now=now)
    start, end, substituted = _prepare(key, window, now.astimezone(timezone.utc).date())
    if start is not None and end is not None and end < start:
        return _answered(owner, dataset, [], True, "", start, end, substituted, _stamp())
    budget = int(settings.SOURCE_READ_TIMEOUT_SECONDS)
    # This is the poll's own clock. It does not change the shed read or the worker timeout.
    http = Http(timeout=budget)
    deadline = monotonic() + budget
    try:
        credentials, source_settings, connection = _load(key)
        records, finished, stop = source_reader(key)(
            credentials, source_settings, http=http, now=now, dataset=dataset,
            start=start, end=end, deadline=deadline, connection=connection,
            page_cap=PAGE_CAP,
        )
    except NotConfigured:
        return _stated(owner, dataset, f"{owner.display_name} is not configured for a source read.")
    except PollError as exc:
        logger.info("source read failed for %s.%s (%s)", key, dataset, exc.error_class)
        if exc.error_class == "qbo_token_store_failed":
            return _stated(owner, dataset, _TOKEN_FACT)
        return _stated(owner, dataset, f"{owner.display_name} could not be read ({exc.error_class}).")
    rows = project_records(key, query.entity, records, now=now)
    return _answered(owner, dataset, rows, finished, stop, start, end, substituted, _stamp())


def _prepare(key, window, today):
    start, end = window.start, window.end
    substituted = False
    if key == "analytics":
        if start is None:
            start = _GA4_EARLIEST
            substituted = True
        if end is None:
            end = today
            substituted = True
    elif end is None:
        end = today
        substituted = True
    return start, end, substituted


def _stamp():
    return datetime.now(timezone.utc).isoformat()


def _stated(owner, dataset, statement):
    return integrations.EntityRead([], _source(
        owner, dataset, statement=statement, observed=_stamp(), date_bounded=False, outcome="stated",
    ))


def _answered(owner, dataset, rows, finished, stop, start, end, substituted, stamp):
    stop = "" if finished else (stop or "budget")
    return integrations.EntityRead(rows, _source(
        owner, dataset,
        statement=_words(owner.display_name, stamp, start=start, end=end, substituted=substituted, stop=stop),
        observed=stamp, date_bounded=True, outcome="matched" if rows else "zero",
    ))


def _words(name, stamp, *, start, end, substituted, stop):
    if substituted and start is not None and end is not None:
        text = f"Read from {name} for {start.isoformat()} through {end.isoformat()} as of {stamp}."
    else:
        text = f"Read from {name} as of {stamp}."
    if stop == "budget":
        text += " The read stopped when its time budget ended."
    elif stop == "pages":
        text += f" The read stopped after {PAGE_CAP} pages."
    return text


def _source(owner, dataset, *, statement, observed, date_bounded, outcome):
    return {
        "ref": f"{owner.key}.{dataset}",
        "system": owner.key,
        "mode": "source",
        "state": "settled",
        "outcome": outcome,
        "error": "",
        "observed_at": observed,
        "staged_at": None,
        "age_seconds": 0,
        "cadence_seconds": 0,
        "stale": False,
        "date_bounded": date_bounded,
        "statement": statement,
    }


def _load(key):
    """Credentials and settings for one integration. No fact is written."""
    connection = connections[settings.AGORA_DB_ALIAS]
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT credential_env, settings
            FROM public.collector_integration
            WHERE integration_key = %s
            """,
            (key,),
        )
        row = cursor.fetchone()
    if row is None:
        raise NotConfigured()
    names = list(row[0] or [])
    raw = row[1]
    if isinstance(raw, str):
        import json
        raw = json.loads(raw)
    source_settings = raw if isinstance(raw, dict) else {}
    if key == "quickbooks":
        names = quickbooks_credential_names(names)
    return resolve_collector_credentials(connection, key, names, os.environ), source_settings, connection


def Http(timeout):
    """The name tests patch. The client itself stays in the collector."""
    return source_http(timeout)
