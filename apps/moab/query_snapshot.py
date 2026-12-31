"""Owner-scoped compiled Analytics plans, replayed against current data and grants."""
import hashlib
import json
from dataclasses import asdict

from . import integrations
from .models import QueryPlan


def plan_key(question, sources) -> str:
    if isinstance(sources, str):
        sources = [sources]
    material = json.dumps([question.strip(), sorted(set(sources))], separators=(",", ":"))
    return hashlib.sha256(material.encode()).hexdigest()


def schema_version(sources, scope) -> str | None:
    """Fingerprint the full declarations, independent of source selection order and staged data."""
    shapes = {}
    for key in sorted(set(sources)):
        source = integrations.get(key)
        if source is None or not integrations.readable(source, scope):
            return None
        shapes[key] = asdict(source.schema)
    material = json.dumps(shapes, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode()).hexdigest()


def find(owner_sub, key, version):
    return QueryPlan.objects.filter(
        owner_sub=owner_sub, key=key, schema_version=version,
    ).values_list("spec", flat=True).first()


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


def keep(owner_sub, key, version, snapshot) -> None:
    QueryPlan.objects.update_or_create(
        owner_sub=owner_sub, key=key, defaults={"schema_version": version, "spec": snapshot},
    )
