"""Web tune after migrate_agora, on jungleSTEM's role layout.

``tools/ci/verify_phase_a.py`` runs this through ``manage.py shell`` after the
migration job. ``HANDOFF_STEP=stage`` uses the database owner to load staged
rows. ``HANDOFF_STEP=tick`` is the web process: ``agora_app`` writes the tune,
``moab_ro`` reads staged rows, and ``COMPOSER_API_KEY`` / ``COMPOSER_MODEL`` are
the web settings. The provider call is patched here because this probe has no
live composer credential. It does not invent a production score.
"""
import json
import os
from io import StringIO
from unittest.mock import patch

SONNET = "anthropic/claude-sonnet-4.6"
MUSE = "meta/muse-wonder"


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _row(key):
    from django.conf import settings
    from django.db import connections

    with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
        cursor.execute("""
            SELECT model_override, tuned_model, tune_state, bakeoff
            FROM public.collector_integration WHERE integration_key = %s
        """, [key])
        override, tuned, state, bakeoff = cursor.fetchone()
    if isinstance(bakeoff, str):
        bakeoff = json.loads(bakeoff)
    return override, tuned, state, bakeoff


def stage():
    from apps.moab.tests.test_recertify import _github_records, _stage

    _stage("github", _github_records())


def _answers():
    from apps.moab.composer_client import Completion
    from apps.moab.tests.test_recertify import ENRICHED

    def complete(messages, *, model=None, **kwargs):
        if model == SONNET:
            return Completion(json.dumps(ENRICHED), model, 10, 20, 5, 0.02)
        return Completion(json.dumps({"cannot_answer": "no"}), model or "", 10, 20, 5, 0.01)

    return complete


def tick():
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connections
    from django.test.utils import CaptureQueriesContext

    from apps.accounts.services import get_by_email
    from apps.commondata.partner_integrations import change_partner
    from apps.moab.model_bakeoff import _blocker
    from apps.tenancy import services as tenancy

    _require(settings.AGORA_DB_ALIAS == "agora_app", settings.AGORA_DB_ALIAS)
    _require(bool(settings.COMPOSER_API_KEY and settings.COMPOSER_MODEL), "web composer settings are unset")
    _require("moab_ro" in connections, "web process has no staged reader")
    with connections["agora_app"].cursor() as cursor:
        cursor.execute("SELECT current_user")
        _require(cursor.fetchone()[0] == "agora_app", "tune writes are not agora_app")
    with connections["moab_ro"].cursor() as cursor:
        cursor.execute("SELECT current_user")
        _require(cursor.fetchone()[0] == "moab_ro", "staged reader is not moab_ro")
    _require(_blocker() is None, f"web tick is blocked: {_blocker()}")

    owner = get_by_email("owner@example.test")
    node = tenancy.root_of(tenancy.deployment_tenant())
    _require(owner is not None and node is not None, "deployment owner is missing")

    def forbid(*args, **kwargs):
        raise AssertionError("the sidecar called the provider")

    with patch("apps.moab.composer_client.complete", side_effect=forbid):
        change_partner(actor=owner, node=node, key="github", action="save", data={
            "department": "operations", "GITHUB_TOKEN": "fixture-token",
        })
    _require(_row("github")[:3] == (None, None, "tuning"), f"first enable did not queue: {_row('github')[:3]}")

    def run_tick():
        out = StringIO()
        with CaptureQueriesContext(connections["moab_ro"]) as captured, patch(
            "apps.moab.composer_client.complete", side_effect=_answers(),
        ):
            call_command("run_model_bakeoff", stdout=out)
        _require(
            any("v_shared_current_facts" in query["sql"] for query in captured.captured_queries),
            "the web tick did not read through moab_ro",
        )
        _require("model bakeoff ran github" in out.getvalue(), out.getvalue() or "tick produced no output")

    run_tick()
    override, tuned, state, bakeoff = _row("github")
    _require((override, tuned, state) == (None, SONNET, "tuned"), (override, tuned, state))
    _require(bool(bakeoff and bakeoff.get("applied") and bakeoff.get("winner") == SONNET), bakeoff)

    with patch("apps.moab.composer_client.complete", side_effect=forbid):
        change_partner(actor=owner, node=node, key="github", action="set_model", data={"model": MUSE})
        change_partner(actor=owner, node=node, key="github", action="auto_tune", data={})
    _require(_row("github")[:3] == (MUSE, SONNET, "tuning"), f"auto-tune did not queue: {_row('github')[:3]}")
    run_tick()
    override, tuned, state, bakeoff = _row("github")
    _require((override, tuned, state) == (None, SONNET, "tuned"), (override, tuned, state))
    _require(bool(bakeoff and bakeoff.get("applied") and bakeoff.get("winner") == SONNET), bakeoff)


def main():
    step = os.environ.get("HANDOFF_STEP", "")
    if step == "stage":
        stage()
    elif step == "tick":
        tick()
    else:
        raise AssertionError(f"HANDOFF_STEP must be stage or tick, not {step!r}")


if __name__ == "__main__":
    main()
