"""Published Website facts projected into the frozen query schema."""
import json
import logging
from datetime import timedelta
from django.db import connections
from psycopg import sql

from apps.commondata import services as shared
from apps.core.services import utcnow

from .. import integrations
from ..integrations import query
from ..integrations.schema import Origin, OriginKind
from . import sites as site_table
from .outcomes import empty_read, unavailable
from .sites import CADENCE_SECONDS, LEVELS
from .website_sample import SAMPLE

logger = logging.getLogger(__name__)

KEY = "websites"
STATES = ("up", "responding", "down")
LEVEL_STATES = (*STATES, "unknown")
HISTORY_DAYS = 3
_SITE_ORIGIN = Origin(OriginKind.BOOKKEEPING, "Configured watched-site name, resolved from the staged record slug.")
_JSON_ORIGIN = Origin(OriginKind.DERIVED, "Serialize the staged value as JSON text.")

PROBE_FIELDS = (
    integrations.Field("state", "enum", "Health of this probe level.", values=LEVEL_STATES),
    integrations.Field("latency_ms", "integer", "Probe duration in milliseconds, when measured."),
    integrations.Field("detail", "string", "The probe's one-line account of the result."),
)
ATTEMPT_FIELDS = (
    integrations.Field("initial_attempt", "string", "Initial probe evidence as JSON when a retry ran.", origin=_JSON_ORIGIN),
    integrations.Field("retry_error", "string", "Error class when an unexpected retry failure left the initial result current."),
)
EVIDENCE_FIELDS = {
    "dns": integrations.Field("addresses", "string", "All resolver results as JSON, including address families and socket addresses.", origin=_JSON_ORIGIN),
    "tls": integrations.Field("peer_certificates", "string", "Peer certificates for each HTTPS hop as JSON, including parsed fields and base64 DER.", origin=_JSON_ORIGIN),
    "http": integrations.Field("responses", "string", "HTTP responses in request order as JSON, with URL, status, ordered headers and base64 body bytes.", origin=_JSON_ORIGIN),
}
JSON_FIELDS = {"initial_attempt", *(field.name for field in EVIDENCE_FIELDS.values())}
PROBE_EXTRAS = {
    "dns": (),
    "tls": (integrations.Field("cert_days_left", "integer", "Days remaining on the TLS certificate at probe time."),),
    "app": (integrations.Field("content_length", "integer", "Size in bytes of the HTML response, when supplied."),),
}
# Probe entities map to their own datasets. http backs the snapshot and the history.
PROBE_DATASETS = {f"{level}_status": level for level in PROBE_EXTRAS}
DATASET_OF = {
    **PROBE_DATASETS,
    "http_status": "http",
    "verdict": "verdict",
    "http_latency": "http",
    "http_latency_history": "http",
}

SCHEMA = integrations.Schema(
    entities=(
        *(
            integrations.Entity(
                f"{level}_status", f"Latest {level.upper()} probe result per watched website.",
                (integrations.Field("site", "string", "The watched website's public hostname.", origin=_SITE_ORIGIN),
                 *PROBE_FIELDS, *fields, *ATTEMPT_FIELDS,
                 *((EVIDENCE_FIELDS[level],) if level in EVIDENCE_FIELDS else ())),
                dataset=level,
            )
            for level, fields in PROBE_EXTRAS.items()
        ),
        integrations.Entity(
            "http_status", "One row per watched website: the HTTP level of its health, from the most recent probe: does the site answer, with what status and how fast.",
            (
                integrations.Field("site", "string", "The website's public name (its hostname), for example junglestem.com.", origin=_SITE_ORIGIN),
                integrations.Field("state", "enum", "The HTTP level's health: up (answered fast with a status below 400), responding (answered, but with an error status of 400 or more, or slowly), down (no answer), or unknown (timed out or not reached).", values=LEVEL_STATES),
                integrations.Field("up", "boolean", "True when state is up.", origin=Origin(OriginKind.DERIVED, "True when state is up.")),
                integrations.Field("responding", "boolean", "True when the site answered at all, that is state is up or responding.", origin=Origin(OriginKind.DERIVED, "True when state is up or responding.")),
                integrations.Field("latency_ms", "integer", "How long the HTTP probe took, in milliseconds: the answer time, or for a site that did not answer the time the probe waited before it failed (a timeout shows as a long wait); empty only when the HTTP probe was not reached (for example DNS is down)."),
                integrations.Field("detail", "string", "The probe's one-line account of the answer, for example the status it returned."),
                EVIDENCE_FIELDS["http"],
                *ATTEMPT_FIELDS,
                integrations.Field("status_code", "integer", "The HTTP status code the site answered with; empty when it did not answer."),
            ),
            dataset=DATASET_OF["http_status"],
        ),
        integrations.Entity(
            "verdict", "One row per watched website: the overall health of its whole stack (DNS, TLS, HTTP, application) as the adapter judges it from the most recent probe.",
            (
                integrations.Field("site", "string", "The website's public name (its hostname), for example junglestem.com.", plain_label="Website", origin=_SITE_ORIGIN),
                integrations.Field("state", "enum", "Overall health: up, responding (degraded), down, or unknown when the probe could not confirm health.", values=LEVEL_STATES,
                                   plain_label="Overall health",
                                   plain_description="Whether people can reach the website."),
                *ATTEMPT_FIELDS,
                integrations.Field("failing_level", "enum", "The lowest level in the stack (dns, tls, http, app) that is down, else the first that is only responding; empty when no level is down or responding.", values=LEVELS),
                integrations.Field("latency_ms", "integer", "How long the HTTP probe took, in milliseconds: the answer time, or for a site that did not answer the time the probe waited before it failed; empty only when the HTTP probe was not reached (for example DNS is down)."),
                integrations.Field("disagreement", "boolean", "True when a higher level reports healthy while a lower one it depends on reports down: contradictory evidence.", origin=Origin(OriginKind.DERIVED, "Convert staged disagreement to a boolean; missing means false.")),
                integrations.Field("dns_state", "enum", "Health of the DNS level: does the hostname resolve.", values=LEVEL_STATES, origin=Origin(OriginKind.RENAMED, "levels.dns")),
                integrations.Field("tls_state", "enum", "Health of the TLS level: does the handshake complete with a valid, unexpired certificate (responding when the certificate is close to expiring).", values=LEVEL_STATES, origin=Origin(OriginKind.RENAMED, "levels.tls")),
                integrations.Field("http_state", "enum", "Health of the HTTP level: does the site answer, with what status and latency.", values=LEVEL_STATES, origin=Origin(OriginKind.RENAMED, "levels.http")),
                integrations.Field("app_state", "enum", "Health of the application level: does the response body look like a real web page.", values=LEVEL_STATES, origin=Origin(OriginKind.RENAMED, "levels.app")),
            ),
            plain_label="Website health",
            plain_description="The latest health assessment for each watched website.",
            dataset=DATASET_OF["verdict"],
        ),
        integrations.Entity(
            "http_latency", "One row per watched website: how long the most recent HTTP probe took: the answer time, or for a site that did not answer the time the probe waited before it failed. A website with no settled measurement yet has no row. When a later probe does not reach HTTP (for example DNS is down), the row keeps the last measured value from the earlier probe, and the latest attempt shows as failed.",
            (
                integrations.Field("site", "string", "The website's public name (its hostname), for example junglestem.com.", origin=_SITE_ORIGIN),
                integrations.Field("latency_ms", "integer", "Response time of the site in milliseconds."),
            ),
            dataset=DATASET_OF["http_latency"],
        ),
        integrations.Entity(
            "http_latency_history", f"One row per HTTP probe of a watched website over the last {HISTORY_DAYS} days: when it ran, how long it took and the HTTP level's health at that moment. This is the timestamped history of the HTTP level, for questions over time (ping time over the past hours, slow or failing stretches, how often the site was up). A website has many rows here, one per probe, about one every five minutes; the other entities have one row per website.",
            (
                integrations.Field("site", "string", "The website's public name (its hostname), for example junglestem.com.", origin=_SITE_ORIGIN),
                integrations.Field("observed_at", "string", "When the probe ran, an ISO 8601 UTC timestamp such as 2026-12-10T14:05:00+00:00. Order by it for oldest or newest first; it cannot be filtered by hour, so to take the past few hours order newest first and set the limit (about twelve probes an hour).", origin=Origin(OriginKind.BOOKKEEPING, "Staged observation timestamp formatted as ISO 8601 UTC.")),
                integrations.Field("latency_ms", "integer", "How long the HTTP probe took, in milliseconds: the answer time, or for a site that did not answer the time the probe waited before it failed; empty when the probe did not reach HTTP (a gap, not zero)."),
                integrations.Field("state", "enum", "The HTTP level's health at that probe: up, responding (answered with an error status, or slowly), down (no answer) or unknown. The share of a site's rows that are up is its HTTP uptime over the period.", values=LEVEL_STATES),
            ),
            dataset=DATASET_OF["http_latency_history"],
        ),
    ),
    relationships=(
        *(
            integrations.Relationship(f"{level}_status.site", "verdict.site", "The same watched website.")
            for level in PROBE_EXTRAS
        ),
        integrations.Relationship("http_status.site", "verdict.site", "The same website: rows of http_status, verdict, http_latency and http_latency_history with an equal site describe one website."),
        integrations.Relationship("http_status.site", "http_latency.site", "The same website, as above."),
        integrations.Relationship("http_latency.site", "http_latency_history.site", "The same website: http_latency is the latest probe, http_latency_history every probe."),
    ),
    notes=(
        "Staged for each website: a snapshot of its latest probe (dns_status, tls_status, http_status, app_status, verdict, http_latency) and a timestamped history of the HTTP level's probes (http_latency_history: latency and state, one row per probe). The snapshot is not a live check, and each answer shows how old the data is. Sites are probed every five minutes.",
        f"This history read covers the last {HISTORY_DAYS} days: a question reaching back further is answered only from those {HISTORY_DAYS} days, so say so.",
        "Trends, ping time over time and HTTP uptime over a period are answerable from http_latency_history; for a long stretch use the limit and order rather than expecting a row per minute. Use dns_status, tls_status and app_status for the latest standalone probes.",
        "DNS addresses, peer certificates and HTTP responses are available on their status entities. HTTP response bodies are encoded as base64 within the response JSON. On a retry, each status also retains its first observation.",
        "Not staged, so not answerable: a history of the DNS, TLS or application level or of the overall verdict, past incident write-ups, and any website that is not on the watched list.",
    ),
)

STAGED_KEYS = {
    "http_status": {"state": "state", "up": "up", "responding": "responding", "latency_ms": "latency_ms", "detail": "detail", "status_code": "status_code"},
    "verdict": {"state": "state", "failing_level": "failing_level", "latency_ms": "latency_ms", "disagreement": "disagreement", "levels": None},
    "http_latency": {"number": "latency_ms", "unit": None},
}


def _row(entity: str, site: site_table.Site, value: dict) -> dict:
    row = _status_row(entity, site, value)
    fields = {field.name for field in SCHEMA.entity(entity).fields}
    for key in fields & (JSON_FIELDS | {"retry_error"}):
        evidence = value.get(key)
        row[key] = json.dumps(evidence) if key in JSON_FIELDS and evidence is not None else evidence
    return row


def _status_row(entity: str, site: site_table.Site, value: dict) -> dict:
    name = site.name
    if entity in PROBE_DATASETS:
        fields = (*PROBE_FIELDS, *PROBE_EXTRAS[PROBE_DATASETS[entity]])
        row = {"site": name}
        for field in fields:
            scalar = value.get(field.name)
            expected = int if field.type == "integer" else str
            row[field.name] = scalar if type(scalar) is expected else None
        return row
    if entity == "http_status":
        return {"site": name, **{field: value.get(key) for key, field in STAGED_KEYS[entity].items() if field}}
    if entity == "verdict":
        levels = value.get("levels") or {}
        return {
            "site": name, "state": value.get("state"), "failing_level": value.get("failing_level"), "latency_ms": value.get("latency_ms"),
            "disagreement": bool(value.get("disagreement")), **{f"{level}_state": levels.get(level) for level in LEVELS},
        }
    return {"site": name, "latency_ms": value.get("number")}



def readable(scope):
    return "moab_ro" in connections and "websites" in scope.integration_keys


def read(entity, scope, query_spec=None):
    dataset = DATASET_OF.get(entity, "http")
    if not readable(scope):
        return integrations.EntityRead([], unavailable("websites", dataset, "Websites is not available."))
    try:
        if query_spec is None:
            return _project(entity, scope, dataset)
        if entity == "http_latency_history":
            return _history(query_spec, scope)
        fields = set(query_spec.select) | {c.field for c in query_spec.where} | {f for f, _ in query_spec.order_by}
        return _project(entity, scope, dataset, fields)
    except Exception as exc:
        logger.exception("websites read failed for %s", entity)
        return integrations.EntityRead([], unavailable(
            "websites", dataset, f"Websites could not be read ({type(exc).__name__}).",
        ))


def _project(entity, scope, dataset, fields=None):
    payload_fields = None
    if fields is not None:
        dependencies = {"up": "state", "responding": "state"}
        payload_fields = sorted({
            f"levels.{field.removesuffix('_state')}" if entity == "verdict" and field.endswith("_state")
            else dependencies.get(field, field)
            for field in fields if field != "site"
        } | ({"latency_ms"} if entity == "http_latency" else set()))
    now = utcnow()
    records = shared.moab_website_facts(
        dataset=dataset, since=now - timedelta(days=HISTORY_DAYS),
        grants=scope.fact_grants, latency_only=entity in {"http_latency", "http_latency_history"},
        history=entity == "http_latency_history", fields=payload_fields,
    )
    watched = site_table.watched_sites()
    by_slug = {site.slug: site for site in watched}
    rows = []
    latest = {}
    for slug, observed, staged, payload in records:
        if slug not in by_slug:
            continue
        site = by_slug[slug]
        if entity == "http_latency_history":
            rows.append({"site": site.name, "observed_at": observed.isoformat(),
                         "latency_ms": payload.get("latency_ms"), "state": payload.get("state")})
        if entity != "http_latency" or payload.get("latency_ms") is not None:
            latest[slug] = observed, staged, payload
    if not latest:
        return empty_read("websites", dataset, "Websites")
    if entity != "http_latency_history":
        for site in watched:
            if site.slug in latest:
                data = dict(latest[site.slug][2])
                if entity == "verdict" and fields is not None:
                    data["levels"] = {level: data.get(f"levels.{level}") for level in LEVELS}
                if entity == "http_status":
                    data.update(up=data.get("state") == "up", responding=data.get("state") in ("up", "responding"))
                if entity == "http_latency":
                    data["number"] = data.get("latency_ms")
                rows.append(_row(entity, site, data))
    oldest, staged, _ = min(latest.values(), key=lambda record: record[0])
    return integrations.EntityRead(rows, _source(entity, now, oldest, staged))


def _source(entity, now, oldest, staged):
    age = max(0, int((now - oldest).total_seconds()))
    return {
        "ref": f"devops.websites.{entity}", "system": "websites", "mode": "polled", "state": "settled",
        "outcome": "matched", "error": "",
        "observed_at": oldest.isoformat(), "staged_at": staged.isoformat(), "age_seconds": age,
        "cadence_seconds": CADENCE_SECONDS, "stale": bool(CADENCE_SECONDS) and age > 2 * CADENCE_SECONDS,
    }


_HISTORY_FIELDS = {
    "site": sql.SQL('site COLLATE "C"'),
    "observed_at": sql.SQL("""
        to_char(observed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS')
        || CASE WHEN mod(extract(microseconds FROM observed_at)::bigint, 1000000) = 0 THEN ''
                ELSE to_char(observed_at AT TIME ZONE 'UTC', '.US') END || '+00:00'
    """),
    "state": sql.Identifier("state_key"),
    "latency_ms": sql.Identifier("latency_key"),
}
_HISTORY_PAYLOAD_KEYS = {
    "state": sql.SQL("(payload->>'state') COLLATE \"C\""),
    "latency_ms": sql.SQL(r"""
        CASE WHEN payload->>'latency_ms' ~ '^[[:space:]]*[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?[[:space:]]*$'
             THEN (payload->>'latency_ms')::numeric END
    """),
}
_COMPARISONS = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


def _history_condition(condition, names, params):
    name, op, value = condition.field, condition.op, condition.value
    if name == "site":
        # Site names are configured text. Evaluate their Unicode case folding
        # with the same matcher used by the in-memory query engine.
        entity = SCHEMA.entity("http_latency_history")
        matches = [site for site in names if query._matches({"site": site}, entity, condition)]
        params.append(matches)
        return sql.SQL('site COLLATE "C" = ANY(%s::text[])')
    field = _HISTORY_FIELDS[name]
    if op in ("is_null", "not_null"):
        return sql.SQL("{} IS {}NULL").format(field, sql.SQL("NOT " if op == "not_null" else ""))
    if op == "contains":
        # The ISO timestamp contains only digits, punctuation and an uppercase T.
        params.append(value.casefold())
        return sql.SQL("strpos(lower({}), %s) > 0").format(field)
    if op == "in":
        kind = "numeric" if name == "latency_ms" else "text"
        params.append(value)
        return sql.SQL("{} = ANY(%s::{}[])").format(field, sql.SQL(kind))
    params.append(value)
    return sql.SQL("{} {} %s").format(field, sql.SQL(_COMPARISONS[op]))


def _history(query_spec, scope):
    now = utcnow()
    sites = {site.slug: site.name for site in site_table.watched_sites()}
    params = []
    names = set(sites.values())
    predicates = [_history_condition(cond, names, params) for cond in query_spec.where]
    order = [
        sql.SQL("{} {} NULLS LAST").format(
            sql.SQL("observed_at") if field == "observed_at" else _HISTORY_FIELDS[field],
            sql.SQL("DESC" if direction == "desc" else "ASC"),
        )
        for field, direction in query_spec.order_by
    ]
    needed_keys = ({condition.field for condition in query_spec.where} |
                   {field for field, _ in query_spec.order_by}) & _HISTORY_PAYLOAD_KEYS.keys()
    keys = sql.SQL("").join(
        sql.SQL(", {} AS {}").format(_HISTORY_PAYLOAD_KEYS[field], _HISTORY_FIELDS[field])
        for field in sorted(needed_keys)
    )
    fields = [
        sql.SQL("selected_fact.payload->{}").format(sql.Literal(field)) if field in ("state", "latency_ms")
        else _HISTORY_FIELDS[field]
        for field in query_spec.select
    ]
    rows, total, freshness = shared.moab_website_history(
        sites=sites, since=now - timedelta(days=HISTORY_DAYS), grants=scope.fact_grants,
        select=sql.SQL("jsonb_build_array({})").format(sql.SQL(", ").join(fields)),
        keys=keys, payload_needed=bool(set(query_spec.select) & _HISTORY_PAYLOAD_KEYS.keys()),
        predicate=sql.SQL(" AND ").join(predicates) if predicates else sql.SQL("true"), params=params,
        order_by=sql.SQL(", ").join([*order, sql.SQL("page.observed_at, page.id")]),
        limit=query_spec.limit,
    )
    if freshness is None:
        return empty_read("websites", "http", "Websites")
    projected = [dict(zip(query_spec.select, json.loads(row) if isinstance(row, str) else row))
                 for (row,) in rows]
    return integrations.EntityRead(projected, _source(query_spec.entity, now, *freshness), total)


def read_query(query_spec, scope):
    return read(query_spec.entity, scope, query_spec)


def register():
    integrations.register(integrations.Integration(
        key=KEY, display_name="Websites", domain="devops", schema=SCHEMA, read=read,
        sample=SAMPLE, can_read=readable, self_serve=True, read_query=read_query,
        description="Whether each watched website is up, how fast it answers, and where in its stack a problem is.",
    ))
