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
import argparse
import json
import os
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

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
        totals[currency] = totals.get(currency, Decimal(0)) + Decimal(str(row["signed_amount"]))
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


def _figure_sums(dataset):
    return {part["currency"]: Decimal(part["scaled"]) / 10**6
            for part in dataset.get("figures", {}).get("sum|signed_amount", [])}


def _report_template(scope):
    path = Path(__file__).resolve().parents[1] / "apps/moab/qbo-01-template.json"
    spec = json.loads(path.read_text())["spec"]
    result = integrations.reopen(spec["keys"], spec["queries"], spec["lang"], spec["summary"], scope)
    if not result.ok:
        print(f"QBO-01 unavailable: {result.refusal}")
        return False
    profit = next(item for item in result.queries if item.id == "profit")
    expected_rows = _signed(_run_query(result.integration, scope, replace(profit, limit=None)))
    dataset = result.datasets["profit"]
    observed = _figure_sums(dataset)
    expected = _sums(expected_rows)
    matches = bool(expected_rows) and observed == expected and dataset["total"] == len(expected_rows)
    print(f"QBO-01 signed_rows {len(expected_rows)} detail_rows {len(dataset['rows'])}")
    print(f"  staged {expected} rendered {observed} matches {matches}")
    return matches and len(dataset["rows"]) <= QBO_LIMIT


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
    observed = _figure_sums(generated.datasets.get(query_id, {}))
    same_total = bool(signed) and observed == _sums(signed)
    print(f"  emitted_sums {observed}")
    print(f"  acceptance {ok and same_total} label {label!r}")
    return ok and same_total


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template-only", action="store_true", help="Tie out QBO-01 without calling a composer.")
    args = parser.parse_args()
    owner = deployment_owner()
    if owner is None:
        print("no deployment owner")
        return 1
    scope = document_views.scope_for(owner)
    ok = _report_template(scope)
    if args.template_only:
        return 0 if ok else 1
    print(f"QUESTION {QUESTION}")
    for key in KEYS:
        ok = _report_key(scope, key) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
