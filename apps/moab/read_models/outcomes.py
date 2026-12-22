"""How an Ask read reports an empty or failed source.

A silent empty and a bare failure are the same defect: the viewer cannot tell an unsupported
question from a source that was not stored, from a read that ran and matched nothing. These
helpers are the one vocabulary the staged readers and the canvas share.
"""
from apps.commondata import services as shared
from apps.core.services import utcnow

from .. import integrations

# The identity the collector requires before it will store a record. This is the publish rule,
# not the Ask schema. An integration absent from this map is not reported as dropped for want
# of a binding. Square is absent on purpose: every returned row is staged, and an empty site
# list is not a reason to call the source empty.
SCOPED_BINDINGS = {
    "github": "account",
    "render": "account",
    "analytics": "account",
    "plaid": "account",
    "cpanel": "account",
    "quickbooks": "account",
    "prism": "project",
    "unifi_home": "site",
}


def source_base(key, dataset):
    return {"ref": f"{key}.{dataset}", "system": key, "mode": "polled"}


def unavailable(key, dataset, cause):
    """A source that was not read. `cause` is words for the viewer, never a payload or a secret."""
    return {
        **source_base(key, dataset),
        "state": "unavailable", "outcome": "unavailable", "error": cause, "stale": False,
    }


def settled_source(key, dataset, *, outcome, observed_at, staged_at, age_seconds, cadence_seconds=0):
    """A read that ran. `outcome` is matched when rows were stored, zero when the collection stored none."""
    cadence = int(cadence_seconds or 0)
    age = max(0, int(age_seconds))
    return {
        **source_base(key, dataset),
        "state": "settled", "outcome": outcome, "error": "",
        "observed_at": observed_at, "staged_at": staged_at, "age_seconds": age,
        "cadence_seconds": cadence,
        "stale": bool(cadence) and age > 2 * cadence,
    }


def empty_read(key, dataset, name):
    """Classify a read that found no rows the viewer can see.

    Order matters. A settled run with nothing stored is not a true zero when the collector
    dropped the records for want of a target scope, or when the last collection is stale.
    """
    if shared.moab_has_settled_facts(key, dataset):
        return integrations.EntityRead([], unavailable(
            key, dataset, f"Staged {name} rows exist, but this read cannot see them.",
        ))
    publication = shared.moab_publication(key)
    outcome = publication["outcome"]
    error_class = publication["error_class"] or ""
    if outcome == "failed":
        cause = error_class or "the last collection failed"
        return integrations.EntityRead([], unavailable(key, dataset, f"{name} is unavailable because {cause}."))
    if outcome == "skipped":
        detail = error_class or "not configured"
        return integrations.EntityRead([], unavailable(
            key, dataset, f"{name} is unavailable because collection was skipped ({detail}).",
        ))
    if outcome is None:
        return integrations.EntityRead([], unavailable(key, dataset, f"{name} has not been collected yet."))
    binding = SCOPED_BINDINGS.get(key)
    if binding and not shared.moab_has_settled_facts(key):
        if binding not in publication["bindings"]:
            return integrations.EntityRead([], unavailable(
                key, dataset,
                f"Its target scope names no {binding}, so the collector drops records before they are stored.",
            ))
        return integrations.EntityRead([], unavailable(
            key, dataset, f"{name} settled, but no rows were stored for its {binding} scope.",
        ))
    finished = publication["finished_at"]
    if finished is None:
        return integrations.EntityRead([], unavailable(key, dataset, f"{name} has not been collected yet."))
    age = max(0, int((utcnow() - finished).total_seconds()))
    cadence = int(publication["cadence_seconds"] or 0)
    if cadence and age > 2 * cadence:
        return integrations.EntityRead([], unavailable(
            key, dataset, f"{name} is unavailable because its last collection is stale.",
        ))
    return integrations.EntityRead([], settled_source(
        key, dataset, outcome="zero", observed_at=finished.isoformat(), staged_at=finished.isoformat(),
        age_seconds=age, cadence_seconds=cadence,
    ))
