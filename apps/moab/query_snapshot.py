"""A hidden plan cache for Analytics, hanging off the viewer's question history.

The key is the sha256 of one canonical JSON document:

- ``question``: the submitted text, stripped, with internal whitespace kept
- ``sources``: the selected integration keys, sorted and de-duplicated
- ``config``: for each source, its schema (no sample rows), collector settings,
  ``model_override``, and ``tuned_model``
- ``registry``: the component registry version
- ``policy``: the deployment Smart Board policy version, and whether that policy
  is applied to this viewer

The stored value is the compiled structure only: keys, queries, lang, and summary.
Rows, grants, and usage are never stored. A hit re-executes that structure through
the same reopen path a pinned view uses. Only structures that produced rows are
kept, and a replay without rows is treated as a miss. A date bound counted from today is stored
as ``days_before_today`` and resolved when the query runs, so the window moves
without another model call.
"""
import hashlib
import json

from django.conf import settings
from django.db import DatabaseError, connections, transaction

from . import integrations, query_history
from .components import descriptors
from .models import QueryHistory

_SPEC_KEYS = ("keys", "queries", "lang", "summary")


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _selectors(sources) -> list[str]:
    if isinstance(sources, str):
        sources = [sources]
    if not isinstance(sources, (list, tuple)):
        return []
    return sorted({key for key in sources if isinstance(key, str) and key})


def _object(value) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def registry_version() -> int:
    return int(descriptors.load()["version"])


def policy_binding(user) -> dict:
    """The policy half of the key.

    ``applied`` is part of the binding: a version number alone does not tell an
    assisted compile from a literal one, and turning Smart Board off must miss
    rather than replay the assisted structure.
    """
    from apps.tenancy import services as tenancy

    from . import smart_board

    version = 0
    tenant = tenancy.deployment_tenant()
    if tenant is not None:
        current = tenancy.setting_versions(tenant, tenancy.SMART_BOARD_POLICY).first()
        if current is not None:
            version = current.version
    return {"version": version, "applied": smart_board.generation_policy(user) is not None}


def config_parts(sources) -> list[dict]:
    """Schema and collector config for each selected source, in key order.

    A missing collector row (a document source) still contributes its schema, with
    empty settings, so the source set stays in the key. A database error propagates
    so the caller can skip the cache instead of hashing an unknown config.
    """
    ordered = _selectors(sources)
    schemas = {}
    for key in ordered:
        integration = integrations.get(key)
        schemas[key] = integration.schema.describe() if integration is not None else None
    stored = {}
    alias = settings.AGORA_DB_ALIAS
    if ordered and alias in connections:
        with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
            cursor.execute(
                """SELECT integration_key, settings, model_override, tuned_model
                   FROM public.collector_integration
                   WHERE integration_key = ANY(%s)""",
                (ordered,),
            )
            for key, settings_value, override, tuned in cursor.fetchall():
                stored[key] = (_object(settings_value), override or "", tuned or "")
    parts = []
    for key in ordered:
        settings_value, override, tuned = stored.get(key, ({}, "", ""))
        parts.append({
            "key": key, "schema": schemas[key], "settings": settings_value,
            "model_override": override, "tuned_model": tuned,
        })
    return parts


def binding(user, sources):
    """The versioned half of the key, or None when collector config cannot be read."""
    try:
        config = config_parts(sources)
    except DatabaseError:
        return None
    return {"config": config, "registry": registry_version(), "policy": policy_binding(user)}


def fingerprint(question, sources, bound) -> str | None:
    if not isinstance(question, str) or bound is None:
        return None
    material = {
        "question": question.strip(),
        "sources": _selectors(sources),
        "config": bound["config"],
        "registry": bound["registry"],
        "policy": bound["policy"],
    }
    return hashlib.sha256(_canonical(material).encode()).hexdigest()


def _stored_spec(entry, digest):
    if not isinstance(entry, dict) or entry.get("hash") != digest:
        return None
    snapshot = entry.get("snapshot")
    if not isinstance(snapshot, dict) or not set(_SPEC_KEYS) <= set(snapshot):
        return None
    return {key: snapshot[key] for key in _SPEC_KEYS}


def find(owner_sub, digest):
    """This viewer's snapshot for ``digest``, or None. Another viewer's row is never read."""
    if not owner_sub or not digest:
        return None
    found = None
    rows = QueryHistory.objects.filter(owner_sub=owner_sub).values_list("questions", flat=True)
    for questions in rows:
        if not isinstance(questions, list):
            continue
        for entry in questions:
            snapshot = _stored_spec(entry, digest)
            if snapshot is not None:
                found = snapshot
    return found


def spec_of(keys, generated) -> dict:
    return {
        "keys": keys,
        "queries": [query.compiled() for query in generated.queries],
        "lang": generated.lang,
        "summary": generated.summary,
    }


def execute(snapshot, scope):
    """Re-run the stored structure against current staged rows. No model call."""
    return integrations.reopen(
        snapshot.get("keys"), snapshot.get("queries") or [], snapshot.get("lang") or "",
        snapshot.get("summary") or "", scope, execute=True,
    )


def has_rows(generated) -> bool:
    return generated.ok and any(dataset["rows"] for dataset in generated.datasets.values())


def keep(scope, sources, question, digest, snapshot) -> None:
    if not digest or not getattr(scope, "owner_sub", None) or not isinstance(snapshot, dict):
        return
    query_history.attach(scope, sources, question, digest, {key: snapshot[key] for key in _SPEC_KEYS})
