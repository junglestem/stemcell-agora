"""Read one barrier-crossing query from the source without staging its rows."""
import logging
import os
from datetime import date, datetime, timezone
from time import monotonic

from django.conf import settings
from django.db import DatabaseError, connections
from psycopg.errors import QueryCanceled

from apps.commondata.services import (
    NotConfigured,
    PollError,
    quickbooks_credential_names,
    request_quickbooks_source,
    resolve_collector_credentials,
    source_fact,
    source_http,
    source_reader,
)

from .. import integrations
from ..integrations.read_route import asked
from ..query_protection import source_deadline
from .staged import CATALOG_SURFACES, DERIVED_PROJECTIONS, project_records

logger = logging.getLogger(__name__)

PAGE_CAP = 50
# Leave room below the deployed 30-second Gunicorn worker timeout.
_POLL_BUDGET_SECONDS = 20
_GA4_EARLIEST = date(2015, 8, 14)


def read(owner, query, entity, scope, *, now):
    """The source's answer for this query. ``scope`` is unused: the route already passed the viewer."""
    del scope
    key = owner.key
    dataset = CATALOG_SURFACES.get(key, {}).get(query.entity, (query.entity,))[0]
    window = asked(query, entity, now=now)
    start, end, substituted = _prepare(key, window, now.astimezone(timezone.utc).date())
    deadline = monotonic() + _POLL_BUDGET_SECONDS
    if key == "quickbooks" and (query.entity in DERIVED_PROJECTIONS.get(key, {}) or source_fact(key, dataset) is None):
        if start is not None and end is not None and end < start:
            return _answered(owner, dataset, [], True, "", start, end, substituted, _stamp())
        try:
            response = request_quickbooks_source({
                "entity": query.entity, "start": start.isoformat() if start else None,
                "end": end.isoformat() if end else None,
                "substituted": substituted, "now": now.isoformat(),
            }, source_deadline(deadline))
        except DatabaseError as exc:
            if not isinstance(exc.__cause__, QueryCanceled):
                return _stated(owner, dataset, "The QuickBooks collector handoff database is unavailable.")
            response = None
        if response is None:
            return _stated(owner, dataset, "The QuickBooks collector did not return an answer within the source read budget.")
        if response.get("collector_error"):
            return _stated(owner, dataset, "The QuickBooks collector failed while processing the source read.")
        return integrations.EntityRead(**response)
    return _execute(owner, query.entity, start, end, substituted, now, deadline)


def execute_quickbooks(connection, payload, deadline):
    owner = integrations.get("quickbooks")
    start = date.fromisoformat(payload["start"]) if payload["start"] else None
    end = date.fromisoformat(payload["end"]) if payload["end"] else None
    read = _execute(owner, payload["entity"], start, end, payload["substituted"],
                    datetime.fromisoformat(payload["now"]), deadline, connection=connection)
    return {"rows": read.rows, "source": read.source}


def _execute(owner, entity, start, end, substituted, now, deadline, *, connection=None):
    key = owner.key
    dataset = CATALOG_SURFACES.get(key, {}).get(entity, (entity,))[0]
    derived = DERIVED_PROJECTIONS.get(key, {}).get(entity)
    reader = source_reader(key)
    references = ()
    if derived is not None and reader is not None:
        references = tuple(dict.fromkeys(
            lookup.dataset for lookups, _ in derived.documents.values() for _, lookup in lookups
        ))
        datasets = (*references, *derived.documents)
    else:
        datasets = (dataset,)
    for constituent in datasets:
        note = source_fact(key, constituent)
        if note is not None or reader is None:
            if derived is not None and constituent != dataset:
                note = f"Could not read {constituent} from {owner.display_name}. {note}"
            return _stated(owner, dataset, note or "This route does not call a date-bounded form of this source.")
    if start is not None and end is not None and end < start:
        return _answered(owner, dataset, [], True, "", start, end, substituted, _stamp())
    http = Http(timeout=_POLL_BUDGET_SECONDS, deadline=deadline)
    constituent = dataset
    try:
        credentials, source_settings, connection = _load(key, connection) if connection is not None else _load(key)
        records = []
        stop = ""
        for constituent in datasets:
            current = constituent in references
            page_records, finished, reason = reader(
                credentials, source_settings, http=http, now=now, dataset=constituent,
                start=None if current else start, end=None if current else end,
                deadline=deadline, connection=connection, page_cap=PAGE_CAP,
                **({"current": True} if current else {}),
            )
            if not finished and current:
                return _stated(owner, dataset, f"Could not finish reading {constituent} references from "
                               f"{owner.display_name} within the source read caps.")
            records.extend(page_records)
            if not finished:
                stop = reason or "budget"
                if stop == "budget":
                    break
    except NotConfigured:
        return _stated(owner, dataset, f"{owner.display_name} is not configured for a source read.")
    except PollError as exc:
        logger.info("source read failed for %s.%s (%s)", key, dataset, exc.error_class)
        if exc.error_class == "qbo_token_store_failed":
            statement = "The QuickBooks collector could not access its company token store."
        else:
            statement = f"{owner.display_name} could not be read ({exc.error_class})."
        if derived is not None:
            statement = f"Could not read {constituent} from the source. {statement}"
        return _stated(owner, dataset, statement)
    rows = project_records(key, entity, records, now=now)
    return _answered(owner, dataset, rows, not stop, stop, start, end, substituted, _stamp())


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
    source = _source(
        owner, dataset,
        statement=_words(owner.display_name, stamp, start=start, end=end, substituted=substituted, stop=stop),
        observed=stamp, date_bounded=True, outcome="matched" if rows else "zero",
    )
    if stop:
        source["partial"] = True
    return integrations.EntityRead(rows, source)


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


def _load(key, connection=None):
    """Credentials and settings for one integration. No fact is written."""
    if connection is None:
        if key == "quickbooks":
            raise NotConfigured()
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


def Http(timeout, *, deadline):
    """The name tests patch. The client itself stays in the collector."""
    return source_http(timeout, deadline=deadline, clock=monotonic)
