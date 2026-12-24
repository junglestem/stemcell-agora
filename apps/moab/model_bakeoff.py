"""Per-integration model bakeoff (#345).

A fixed battery of assisted asks, each candidate in the model registry, repeated.
The winner is the stored tuned model. Scoring order is assisted passes, then
repeat-stability, then board richness and relevance. Cost breaks the remaining ties.
A tune counts only when some candidate records an assisted pass. An all-refusal
keeps the previous selection and still stores the scores.

The deployed web process runs one queued tune a minute. That process has the
web database layout: agora_app for the owner and the assisted policy, moab_ro
for staged reads, and the web service's composer settings. Schema is already
applied by migrate_agora as agora_migrate. The collector worker does not run
the battery. The request that enables an integration or presses Auto-tune
only marks the row due.

A completion writes the winner only while the row is still the request that
run claimed. It stores that winner without clearing a manual override saved
after the request. An older completion does not mark a newer Auto-tune tuned
and does not take its due time. When that guarded write matches nothing, the
returned scores stay visible and are not applied.
"""
import math

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from psycopg.types.json import Jsonb

from apps.access import services as access
from apps.moab import composer_client as composer
from apps.moab import integrations, smart_board
from apps.moab.document_views import scope_for
from apps.moab.model_registry import registered_specs

SHOW_DATA = "Show data"
REPEATS = 3
# Allow several provider timeouts between completed generations. The command
# holds the advisory lock throughout the battery.
PROGRESS_LEASE = "5 minutes"
# One specific ask per integration, beside the recertification "Show data".
SPECIFIC = {
    "analytics": "Show sessions and users by day",
    "cpanel": "Show hosted domains and SSL certificate expiry",
    "github": "Show open pull requests and their state",
    "godaddy": "Show domains and whether they renew automatically",
    "homeassistant": "Show entity states and when they last changed",
    "nodered": "Show flow nodes and whether each is disabled",
    "plaid": "Show my account balances and recent transactions",
    "porkbun": "Show domains and their expiry dates",
    "prism": "Show alert states and the latest sensor readings",
    "proxmox": "Show virtual machines and whether they are running",
    "quickbooks": "Show invoices and the balance due",
    "render": "Show services and their latest deploy status",
    "square": "Show payments and their amounts",
    "unifi_home": "Show site health and connected clients",
    "websites": "Show each site's verdict and TLS state",
}
REASON_TEXT = {
    "running": "Auto-tune is running.",
    "composer_not_configured": "The composer is not configured, so this tune has not run.",
    "staged_reads_unavailable": "Staged reads are not available to this process, so this tune has not run.",
    "no_owner": "This deployment has no owner, so this tune has not run.",
    "no_policy": "There is no assisted profile, so this tune has not run.",
    "owner_reads_unavailable": "Owner and assisted-policy reads are not on this process, so this tune has not run.",
    "provider": "The model provider did not answer, so no winner was applied.",
    "no_assisted_pass": "Every candidate recorded zero assisted passes, so the previous selection stays.",
    "superseded": "A newer Auto-tune was queued, so this run's winner was not applied.",
    "winner_removed": "The winning model was removed, so Auto-tune will retry with the current registry.",
}


def questions_for(key):
    """Show data, then one specific ask. Unknown keys still get a specific second ask."""
    return (SHOW_DATA, SPECIFIC.get(key, "Show the latest records for this integration"))


def decide(candidates):
    """The winner and the rank order. Every input is a score already recorded."""
    ordered = sorted(candidates, key=lambda item: (
        -item["passes"],
        -item["stability"],
        -(item["richness"] + item["relevance"]),
        item["cost"] if isinstance(item["cost"], (int, float)) else math.inf,
        item["id"],
    ))
    return ordered[0]["id"], ordered


def rationale(candidates):
    """Why the winner won, using only the scores. The same order as ``decide``."""
    winner_id, ordered = decide(candidates)
    winner = ordered[0]
    label = winner["label"]
    if len(ordered) == 1:
        return f"{label} is the only candidate."
    other = ordered[1]
    if winner["passes"] != other["passes"]:
        return f"{label} wins on assisted passes ({winner['passes']} to {other['passes']})."
    if winner["stability"] != other["stability"]:
        return f"{label} wins on repeat-stability ({winner['stability']} to {other['stability']})."
    winner_board = winner["richness"] + winner["relevance"]
    other_board = other["richness"] + other["relevance"]
    if winner_board != other_board:
        return f"{label} wins on board richness and relevance ({winner_board} to {other_board})."
    if winner["cost"] != other["cost"]:
        return f"{label} wins on cost."
    return f"{label} wins the remaining tie on model id."


def summarize(runs, specs=None):
    """Totals per candidate. ``runs`` are one battery, possibly incomplete."""
    specs = tuple(specs) if specs is not None else registered_specs()
    by_model = {}
    for run in runs:
        by_model.setdefault(run["model"], []).append(run)
    summaries = []
    for spec in specs:
        group = by_model.get(spec.id, [])
        questions = {}
        for run in group:
            questions.setdefault(run["question"], []).append(run["passed"])
        costs = [run["cost"] for run in group]
        known = bool(group) and all(isinstance(cost, (int, float)) for cost in costs)
        summaries.append({
            "id": spec.id,
            "label": spec.label,
            "passes": sum(1 for run in group if run["passed"]),
            "stability": sum(1 for outcomes in questions.values() if len(set(outcomes)) == 1),
            "richness": sum(run["richness"] for run in group),
            "relevance": sum(run["richness"] for run in group if run["specific"] and run["passed"]),
            "cost": round(sum(costs), 6) if known else None,
        })
    return summaries


def _owner_alias_ready():
    """Owner and policy rows are reachable only on a real Agora login.

    The collector process sets ``AGORA_DB_ALIAS`` to the dummy default. Adding
    composer settings and ``moab_ro`` there does not move these reads.
    """
    alias = settings.AGORA_DB_ALIAS
    engine = settings.DATABASES.get(alias, {}).get("ENGINE", "")
    return bool(engine) and not engine.endswith("dummy")


def score_document(runs, *, unavailable, reason="", specs=None):
    """The inspectable bakeoff record.

    A winner is applied only when every run finished and some candidate recorded
    an assisted pass. A finished all-refusal keeps its scores and does not pass
    the onboarding gate. A nonempty candidate list is not that pass: the list
    is filled even when every run refuses.
    """
    specs = tuple(specs) if specs is not None else registered_specs()
    candidates = summarize(runs, specs)
    labels = {spec.id: spec.label for spec in specs}
    any_pass = any(item["passes"] > 0 for item in candidates)
    applied = not unavailable and any_pass
    if applied:
        status, stored_reason = "scored", ""
    elif unavailable or not runs:
        status, stored_reason = "pending", (reason or "provider")
    else:
        status, stored_reason = "scored", "no_assisted_pass"
    winner = decide(candidates)[0] if applied else None
    return {
        "status": status,
        "reason": stored_reason,
        "at": timezone.now().isoformat(),
        "repeats": REPEATS,
        "applied": applied,
        "winner": winner,
        "rationale": rationale(candidates) if applied else "",
        "candidates": candidates,
        "runs": [
            {
                "model": run["model"],
                "label": labels.get(run["model"], run["model"]),
                "question": run["question"],
                "repeat": run["repeat"],
                "passed": run["passed"],
                "richness": run["richness"],
                "cost": run["cost"],
                "specific": run["specific"],
                "unavailable": run["unavailable"],
            }
            for run in runs
        ],
    }


def reason_text(code):
    """Sidecar sentence for a bakeoff that did not apply a winner.

    A caught ``_run_one`` stores the exception class name. That run was
    attempted and failed. The row stays tuning for the scheduled retry, so the
    sentence says it failed and will retry. A named blocker still says the
    tune has not run.
    """
    if not code:
        return ""
    known = REASON_TEXT.get(code)
    if known:
        return known
    if isinstance(code, str) and code.isidentifier() and code[0].isupper():
        return f"This tune failed ({code}), so Auto-tune will retry."
    return "This tune has not run."


def run_queued(connection, *, log=None):
    """Run the next due tune, or record why this process cannot run one yet.

    Returns the integration key that was claimed, or None. One integration per
    cron run: a battery is many model calls.
    """
    due = _due(connection)
    if not due:
        return None
    blocker = _blocker()
    if blocker:
        for key in due:
            claimed = _claim(connection, key)
            if claimed is not None:
                _write_pending(connection, key, blocker, claimed[0])
        if log:
            log(f"model bakeoff waiting {blocker}")
        return None
    for key in due:
        claimed = _claim(connection, key)
        if claimed is None:
            continue
        generation, clear_generation = claimed
        try:
            _run_one(connection, key, generation, clear_generation)
        except Exception as exc:
            _write_pending(connection, key, type(exc).__name__, generation)
            if log:
                log(f"model bakeoff failed {type(exc).__name__}")
            elif log is None:
                raise
        return key
    return None


def _due(connection):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT integration_key FROM public.collector_integration
            WHERE tune_state = 'tuning' AND (tune_due_at IS NULL OR tune_due_at <= now())
            ORDER BY integration_key
        """)
        return [row[0] for row in cursor.fetchall()]


def _claim(connection, key):
    """Lease the due row and return the request this run is allowed to finish.

    ``tune_generation`` is the Auto-tune or first enable this claim observed.
    ``tune_clear_generation`` is the manual-choice generation that request may
    replace. A later save or a later Auto-tune moves those numbers, and this
    run's completion no longer matches.
    """
    document = score_document([], unavailable=True, reason="running", specs=())
    with connection.cursor() as cursor:
        cursor.execute("""
            UPDATE public.collector_integration
            SET tune_due_at = clock_timestamp() + %s::interval,
                bakeoff = CASE
                    WHEN tune_due_at IS NULL THEN '{}'::jsonb
                    WHEN bakeoff->>'reason' = 'running' THEN
                        jsonb_build_object('interruption', (bakeoff - 'interruption')
                            || '{"reason": "interrupted"}'::jsonb)
                    ELSE jsonb_strip_nulls(jsonb_build_object('interruption', bakeoff->'interruption'))
                END || %s
            WHERE integration_key = %s AND tune_state = 'tuning'
              AND (tune_due_at IS NULL OR tune_due_at <= now())
            RETURNING tune_generation, tune_clear_generation
        """, (PROGRESS_LEASE, Jsonb(document), key))
        return cursor.fetchone()


def _blocker():
    if not composer.configured():
        return "composer_not_configured"
    from apps.moab.read_models import staged
    if "moab_ro" not in staged.connections:
        return "staged_reads_unavailable"
    if not _owner_alias_ready():
        return "owner_reads_unavailable"
    try:
        owner = access.deployment_owner()
    except Exception as exc:
        return type(exc).__name__
    if owner is None:
        return "no_owner"
    policy = smart_board.generation_policy(owner, assisted=True)
    if not isinstance(policy, str) or not policy.strip():
        return "no_policy"
    return None


def _write_pending(connection, key, reason, generation):
    with connection.cursor() as cursor:
        cursor.execute("""
            UPDATE public.collector_integration
            SET bakeoff = bakeoff || %s, tune_due_at = clock_timestamp() + interval '15 minutes'
            WHERE integration_key = %s AND tune_state = 'tuning' AND tune_generation = %s
        """, (Jsonb({"reason": reason, "at": timezone.now().isoformat()}), key, generation))


def _write_progress(connection, key, generation, document):
    with connection.cursor() as cursor:
        cursor.execute("""
            UPDATE public.collector_integration
            SET bakeoff = bakeoff || %s, tune_due_at = clock_timestamp() + %s::interval
            WHERE integration_key = %s AND tune_state = 'tuning' AND tune_generation = %s
        """, (Jsonb(document), PROGRESS_LEASE, key, generation))


def _run_one(connection, key, generation, clear_generation):
    owner = access.deployment_owner()
    scope = scope_for(owner)
    policy = smart_board.generation_policy(owner, assisted=True)
    specs = registered_specs()
    runs = []
    unavailable = False
    for spec in specs:
        for question in questions_for(key):
            for repeat in range(1, REPEATS + 1):
                run = _one_run(key, scope, policy, spec.id, question, repeat)
                runs.append(run)
                unavailable = unavailable or run["unavailable"]
                progress = score_document(runs, unavailable=True, reason="running", specs=specs)
                _write_progress(connection, key, generation, progress)
    document = score_document(runs, unavailable=unavailable, specs=specs)
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        if document["applied"]:
            # Take the update's table lock before reading the registry so a
            # concurrent removal finishes first or waits for this write.
            cursor.execute("LOCK TABLE public.collector_integration IN ROW EXCLUSIVE MODE")
            cursor.execute(
                "SELECT 1 FROM public.composer_model WHERE model_id = %s", (document["winner"],),
            )
            if cursor.fetchone() is None:
                document.update(status="pending", reason="winner_removed", applied=False)
        if document["applied"]:
            # The winner is stored either way. The override is cleared only when
            # it is still the one this request was allowed to replace.
            cursor.execute("""
                UPDATE public.collector_integration
                SET tuned_model = %s,
                    model_override = CASE
                        WHEN override_generation = %s THEN NULL
                        ELSE model_override
                    END,
                    tune_state = 'tuned',
                    tuned_at = now(),
                    tune_due_at = NULL,
                    bakeoff = bakeoff || %s
                WHERE integration_key = %s
                  AND tune_state = 'tuning'
                  AND tune_generation = %s
            """, (document["winner"], clear_generation, Jsonb(document), key, generation))
        else:
            # Scores stay visible. The previous override and tuned model stay,
            # and tune_state stays 'tuning', so the onboarding gate is not passed.
            # A newer Auto-tune keeps its own due time.
            cursor.execute("""
                UPDATE public.collector_integration
                SET bakeoff = bakeoff || %s, tune_due_at = now() + interval '15 minutes'
                WHERE integration_key = %s
                  AND tune_state = 'tuning'
                  AND tune_generation = %s
            """, (Jsonb(document), key, generation))
        if cursor.rowcount:
            return document
    # The pre-write scores were not stored. A newer request owns the row.
    reported = dict(document)
    reported["applied"] = False
    reported["status"] = "superseded"
    reported["reason"] = "superseded"
    return reported


def _one_run(key, scope, policy, model, question, repeat):
    generated = integrations.generate(question, key, scope, policy=policy, model=model)
    rows = _datasets_with_rows(generated)
    unavailable = not generated.ok and generated.outcome == "unavailable"
    passed = bool(generated.ok and generated.assist_applied and rows and not unavailable)
    return {
        "model": model,
        "question": question,
        "repeat": repeat,
        "specific": question != SHOW_DATA,
        "passed": passed,
        "richness": (len(generated.queries or ()) + rows) if passed else 0,
        "cost": _generation_cost(generated),
        "unavailable": unavailable,
    }


def _generation_cost(generated):
    """The cost on this generation's usage record, or None when it is unknown.

    Only the completions that generation recorded are included. A foreground
    completion on the same worker has its own record.
    """
    usage = getattr(generated, "usage", None) or {}
    calls = usage.get("calls") or 0
    cost = usage.get("cost")
    if not calls or not usage.get("cost_known") or not isinstance(cost, (int, float)) or isinstance(cost, bool):
        return None
    return round(float(cost), 6)


def _datasets_with_rows(generated):
    count = 0
    for dataset in (generated.datasets or {}).values():
        rows = dataset.get("rows") if isinstance(dataset, dict) else None
        if rows:
            count += 1
    return count
