#!/usr/bin/env python
"""Read-only #709 acceptance for both QuickBooks twins.

Runs the deployment composer on "What is net profit?" and reads staged
``profit_line`` rows. It does not write to the books or to staged facts.

Required environment: ``AGORA_APP_DATABASE_URL``, ``MOAB_RO_DATABASE_URL``,
``COMPOSER_API_KEY``, and ``DJANGO_SECRET_KEY``. ``COMPOSER_MODEL`` is the
fallback when an integration has no stored model. ``DJANGO_DEBUG=1`` lets a
local issuer stay unset.

The report is counts, sums, the emitted query, and the KPI. It does not print
credentials or staged payloads.
"""
import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from apps.access.services import deployment_owner  # noqa: E402
from apps.moab import document_views, integrations  # noqa: E402
from apps.moab.components import lang  # noqa: E402
from apps.moab.composer_client import configured  # noqa: E402
from apps.moab.integrations import generation, query  # noqa: E402

QUESTION = "What is net profit?"
KEYS = ("quickbooks", "quickbooks_demo")
QBO_LIMIT = query.MAX_LIMIT


def _signed(rows):
    return [row for row in rows if row.get("signed_amount") is not None]


def _sums(rows):
    totals = {}
    for row in _signed(rows):
        currency = row.get("currency") or ""
        totals[currency] = totals.get(currency, 0.0) + float(row["signed_amount"])
    return {currency: round(amount, 2) for currency, amount in totals.items()}


def _kpis(source):
    program = lang.parse(source if source.endswith("\n") else source + "\n")
    found = []
    for statement in program.statements:
        expr = statement.expr
        if isinstance(expr, lang.Call) and expr.name == "Kpi":
            found.append(expr)
    return found


def _text(arg):
    if isinstance(arg, lang.Str):
        return arg.value
    if isinstance(arg, lang.Ref):
        return arg.name
    return None


def _profit_query():
    return query.Query(
        "profit", "profit_line", ("signed_amount", "currency"),
        (query.Condition("signed_amount", "not_null"),), (), QBO_LIMIT,
    )


def _run_query(integration, scope, spec):
    read = integration.read_query(spec, scope)
    if read.total is None:
        rows, _total = query.run(spec, integration.schema.entity(spec.entity), read.rows)
        return rows
    return read.rows


def _report_key(owner_scope, key):
    integration = integrations.get(key)
    if integration is None or key not in owner_scope.integration_keys:
        print(f"KEY {key} unavailable")
        return False
    full = integration.read("profit_line", owner_scope)
    if full.source.get("outcome") == "unavailable":
        print(f"KEY {key} read unavailable: {full.source.get('error', '')}")
        return False
    signed = _signed(full.rows)
    print(f"KEY {key}")
    print(f"  full_rows {len(full.rows)} signed_rows {len(signed)} cap {QBO_LIMIT}")
    print(f"  full_sums {dict(sorted(_sums(full.rows).items()))}")
    capped = _run_query(integration, owner_scope, _profit_query())
    capped_signed = _signed(capped)
    print(f"  qbo01_profit_rows {len(capped_signed)} qbo01_limit {QBO_LIMIT}")
    print(f"  qbo01_sums {dict(sorted(_sums(capped).items()))}")
    covered = len(signed) <= QBO_LIMIT and len(capped_signed) == len(signed) and _sums(capped) == _sums(full.rows)
    print(f"  qbo01_cap_covers_signed {covered}")

    model = generation.composer.model_for_integration(key)
    if not configured(model):
        print(f"  composer configured false model_set {bool(model)}")
        return False
    generated = generation.generate(QUESTION, key, owner_scope)
    usage = generated.usage or {}
    print(f"  ask {QUESTION!r}")
    print(f"  model {usage.get('model') or model} calls {usage.get('calls')}")
    if not generated.ok:
        print(f"  outcome refused {generated.outcome or 'unsupported'}")
        return False
    kpis = _kpis(generated.lang)
    described = [item.describe() for item in generated.queries]
    print(f"  emitted_queries {described}")
    print(f"  kpi_count {len(kpis)}")
    for expr in kpis:
        print(f"  kpi {[_text(arg) for arg in expr.args]}")
    if len(kpis) != 1:
        print("  acceptance false: expected one KPI")
        return False
    texts = [_text(arg) for arg in kpis[0].args]
    label = texts[0] if texts else None
    query_id = texts[1] if len(texts) > 1 else None
    aggregation = texts[2] if len(texts) > 2 else None
    field = texts[3] if len(texts) > 3 else None
    match = next((item for item in generated.queries if item.id == query_id), None)
    ok = (
        aggregation == "sum" and field == "signed_amount" and match is not None
        and match.entity == "profit_line" and "signed_amount" in match.select
    )
    emitted_rows = []
    if match is not None:
        emitted_rows = _signed(_run_query(integration, owner_scope, match))
        print(f"  emitted_signed_rows {len(emitted_rows)}")
        print(f"  emitted_sums {dict(sorted(_sums(emitted_rows).items()))}")
    same_total = _sums(emitted_rows) == _sums(full.rows)
    print(f"  emitted_matches_full_sum {same_total}")
    print(f"  acceptance {ok and same_total and covered} label {label!r}")
    return ok and same_total and covered


def main():
    owner = deployment_owner()
    if owner is None:
        print("no deployment owner")
        return 1
    scope = document_views.scope_for(owner)
    print(f"QUESTION {QUESTION}")
    ok = True
    for key in KEYS:
        ok = _report_key(scope, key) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
