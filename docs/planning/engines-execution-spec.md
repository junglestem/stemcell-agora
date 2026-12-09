# Agora engines: execution spec — Approach B (embedded engines, Huey + Redis job pattern)

**Status:** DRAFT for owner approval, **revised to Approach B per the owner's ruling of Dec 9, 2026** (issue #15). The committee voted unanimously for Approach A (cron-drained outbox, no Huey/Redis); the owner overruled the async pattern only — Huey + Redis is the stack's job pattern (already Canopy's). The committee report stands as the committee's record, with the ruling appended as an owner addendum. **Issue:** stemcell-agora #15. **Decided above this spec:** SpiffWorkflow (BPMN) for workflow + GoRules ZEN for rules/QC, embedded-library pattern (owner rulings, Dec 8, 2026). **Pattern:** modular monolith, HTMX-first; cross-app work only through plain functions in `services.py`; DRF only per named consumer (none in this build); module presence = `INSTALLED_APPS` membership, never a flag.

This spec builds the **core only**: the two engine apps, the runner, the evidence model, the publish pipeline, the Huey worker that drains the outbox, and the admin surfaces. Everything user-facing beyond what a run needs to execute is a later phase (§9).

**What the Approach B revision changed (everything not listed here is as the committee specified it).** §1 item 4 and the out-of-scope line; §2 (module layout: `tasks.py`/`drain.py` replace the cron entry point); §3 (only where the step budget and `next_wake_at` are picked up); §5 (rewritten: the Huey-drained outbox replaces the cron drain); §8 (E0 gates added; async tests added); §9 (Huey/Redis no longer out of scope; the latency bullet); §10 (E0, E4, E7, E8 changed; E4 now carries the blueprint change; the deploy-impact paragraph rewritten). §4, §6, §7 and the reference definitions are untouched.

---

## 1. Scope

**In scope (this build):**

1. `apps.rules` — ZEN hosted in-process via the `zen-engine` Python SDK; decision definitions as immutable, versioned data; a single `evaluate` service function.
2. `apps.workflow` — SpiffWorkflow hosted in-process; process definitions as immutable, versioned data; instances whose entire durable state is Postgres rows; a transactional runner; a handler registry; a task projection; an append-only event table (the batch record substrate).
3. The publish pipeline — import, lint, fixture tests, publish — for both BPMN and JDM, under RBAC-gated admin surfaces (nav + routes), including the two-person rule for QC-bearing definitions and the audited re-pin action.
4. The Huey worker — timers and external effects drained from the Postgres outbox by Huey workers (batching, bounded backoff, refire from the worker). Redis is the Huey broker and joins the stack blueprint; the Postgres rows stay the committed source of truth (§5). **New on the stack: one Huey worker service and one Redis (Render Key Value) instance.**
5. Two reference definitions proving the design end to end: an order workflow (parallel tracks, join, one timer escalation, one delivered message) and a production run with one QC checkpoint (the BatchMaster shape: pinned formulation version + scale, weigh/add steps, QC decision, disposition).

**Out of scope (explicit — §9 gives the full list):** any job system, broker or service beyond the Huey worker and its Redis; end-user forms and dashboards; in-app visual editors; SpiffArena; the GoRules BRMS/Agent.

## 2. Module layout

Two new Django apps, both ordinary `INSTALLED_APPS` members. A kernel-only stack omits both and its web and kernel behaviour run unchanged; the Blueprint is one file, so the Key Value service and the Huey worker are present, and with no engine app installed the worker registers no tasks and idles (module presence stays `INSTALLED_APPS`, never a flag; whether to strip them from a kernel-only stack is a deploy-time choice).

```
apps/
  rules/
    models.py        DecisionDefinition (key, version, JDM JSON, content hash,
                     status draft|published|superseded, publisher, timestamps)
    services.py      evaluate(key, version, context) -> Decision
                     publish / import_definition / lint (called by workflow lint too)
    loader.py        the ZenEngine loader callback: reads DecisionDefinition rows
  workflow/
    models.py        ProcessDefinition, ProcessInstance, WorkItem,
                     WorkflowEvent, Effect (job rows)
    services.py      start / complete / deliver_message / complete_external /
                     register_handler / re-pin — the ONLY cross-app surface
    runner.py        the transactional advance (internal; not imported cross-app)
    handlers.py      registry assembly from installed apps' AppConfig.ready()
    lint.py          publish-time allow-list and reference checks
    drain.py         due-timer + effect drain logic: plain functions over Postgres, no Huey import (§5)
    tasks.py         the Huey tasks: thin wrappers that call drain.py, refire, and sweep (§5)
    management/commands/advance_workflows.py   runs ONE drain pass in the foreground (operator/test/recovery use; not scheduled)
  console/           (existing) gains the admin surfaces in §6 — no new app
  production/ orders/ formulation/   (existing/product apps) call services only
```

**Contracts (import-linter, added to the existing set):**

- `apps.production`, `apps.orders`, `apps.formulation` → `apps.workflow.services`, `apps.rules.services` only.
- `apps.workflow` → `apps.rules.services` only. The workflow app never imports a domain app.
- `apps.rules` imports no other product app.
- `huey` is imported only by `apps.workflow.tasks` (a forbidden-import contract). The advance path (`runner.py`, `services.py`) and every domain app are Huey-free and never touch Redis.
- Domain behaviour reaches BPMN only through the **handler registry**: each domain app registers named handlers (`production.record_lot`, `production.qc.evaluate`) from its `AppConfig.ready()` via `workflow.services.register_handler(name, fn)`. The dependency points from the domain app to the engine, never back. A definition naming an unregistered handler fails publish lint — module presence = `INSTALLED_APPS`, extended to definitions: a stack without `production` installed cannot publish a production definition.

**Roles (added to `catalog.toml` by PR, as for every role):** `workflow.designer` (import, draft, lint, fixture-test), `workflow.publisher` (publish; for QC-bearing definitions the publisher must differ from the designer — §6), `workflow.operator` (instance recovery actions: retry/cancel a parked instance, re-pin), plus per-module task roles named by definitions (e.g. `production.operator`, `production.qc_analyst`) which are ordinary catalog roles in their owning modules.

## 3. SpiffWorkflow embedding

**Definitions as versioned data.** `ProcessDefinition(key, version, bpmn_xml, form_specs, status, publisher, timestamps)` — immutable once published. Form specs (field, type, unit, required, choices) for each user task ship inside the definition version; they are data, rendered server-side (§6/§9 boundary: the *execution* forms a run needs are core; general form-building is not).

**Instances.** `ProcessInstance` carries: definition key+version (pinned at start), business key (e.g. order id, run id), org node (the site), state blob (serialized engine state, JSONB), `pins` (decision key → version map, §4), `version` (optimistic revision), `next_wake_at` (earliest due timer, recomputed at every advance), status (`running | waiting | needs_attention | completed | cancelled`).

**The advance — every state change is exactly this transaction:**

1. `select_for_update()` the instance row; check the caller's expected revision and that the task occurrence acted on is still actionable (a competing completion gets a stale-task response; a duplicate submission with the same idempotency key returns the original result).
2. Deserialize the engine state (`BpmnWorkflowSerializer`) against the instance's **pinned** definition version.
3. Apply the input — a user-task completion, a delivered message (§3, messages), a timer tick, an external-effect result — and run engine steps under a **step budget**: after N automatic steps the runner checkpoints remaining automatic work as due (`next_wake_at = now`) and returns, so a long chain never holds the row lock or the request. The continuation is a Postgres fact, not a queued job: the Huey worker finds it on its next pass (§5).
4. Serialize back; refresh the `WorkItem` projection; append `WorkflowEvent` rows; write owed effects as `Effect` rows; recompute `next_wake_at`; bump `version`. **Effect intent is committed here, in this transaction, and nowhere else: nothing enqueues a Huey task (or touches Redis) from a web request or from inside the advance.**
5. Commit. A process death before commit means nothing happened; after commit, everything did. **A web-process restart is a non-event** — there is no engine process and no authoritative in-memory state.

**Synchronous handler rule.** A handler that runs inside the advance transaction does no network I/O and must be fast (ZEN evaluation and DB work through registered handlers qualify). Anything external — email beyond the mail outbox, a webhook, a call into another system — is never executed inside the step; it becomes an `Effect` row, executed later by a Huey worker (§5).

**BPMN subset (publish lint allow-list).** Permitted: start/end events; user tasks; service tasks naming registered handlers; exclusive and parallel gateways; timer intermediate/boundary events; message catch events fed only by `deliver_message` (below); sub-process / call activity. **Rejected at publish:** script tasks, Spiff DMN, business-rule tasks, message *send* / publishing constructs, any construct outside the list. Every exclusive gateway fed by a decision must have a default flow, and the house convention routes defaults to a manual-review task. JDM lint likewise rejects function nodes (arbitrary JavaScript as data). Business logic is then only (a) registered handlers — reviewed code — and (b) ZEN expressions and tables.

**Inbound events.** `workflow.services.deliver_message(correlation_key, payload, event_id)` delivers an external event into a running instance (BPMN message correlation on the business key), idempotent on `event_id`. The engine never fetches; adapters deliver. There is no message bus, no topics, no engine-initiated polling.

**Pinning and re-pin.** At start, the runner resolves every decision key the BPMN references to a concrete published version and stores the map on the instance (`pins`). Publishing a newer decision version does not affect running instances. Correcting a defective decision for running instances is the **re-pin**: a first-class action, gated by `workflow.operator`, audited as a `WorkflowEvent`, changing the pin for future evaluations only (past decision events are never rewritten). An admin view lists instances pinned to a superseded decision version.

**Recovery.** An instance whose handler/effect exhausts its attempt cap (§5) becomes `needs_attention`, visible in the admin surfaces with its last error; a `workflow.operator` may retry or cancel, each audited. No infinite retry, no silent parking.

## 4. ZEN integration

**Definitions.** `DecisionDefinition(key, version, jdm_json, content_hash, status, publisher, timestamps)` — immutable once published, exactly as for BPMN. The SDK is constructed with its **loader callback** reading these rows (`apps.rules.loader`), so the exact pinned version's bytes are what evaluate. There is no file store, no container, no second copy of the decisions.

**Evaluation.** `apps.rules.services.evaluate(key, version, context) -> Decision(outcome, output, trace|None)`:

- Called from BPMN service tasks (via a registered handler, conventionally `*.qc.evaluate`) **inside the advance transaction** — the QC decision commits in the same transaction as the workflow step that consumed it. There is no async QC path.
- The input is assembled deterministically from the step's data (the measurement revision, the applicable spec limits — §4, limits-as-inputs) and validated against the decision's expected shape before evaluation.
- **Evidence, written with the step:** a `WorkflowEvent` of type `decision` carrying the decision key, version, content hash, engine version (`zen-engine` package version), the full input, the full output (outcome + reasons + applied limits), and the SDK trace if the spike (§8, step E0) proves trace capture; trace absence does not block — input/output/version/hash are the required reproducibility record.
- **Fail closed.** Missing fields, type mismatches, or an engine fault raise into the advance, which parks the instance `needs_attention` with the error. A decision never defaults to pass.

**Limits are inputs; logic is the graph.** Spec limits (e.g. a pH window) live with the versioned formulation/spec record under its own approval flow and are passed into the decision as inputs; the JDM holds the shape of the judgement (out-of-range → retest → deviation). Most QC "rule changes" are limit changes and never touch decision authoring.

**Formulation-compiled drafts (committee §5.1).** The formulation publish flow may generate a draft `DecisionDefinition` — a decision table compiled from a formulation version's spec rows (test, method, min, max, unit, required sample) — stored as bytes + hash on the definition, rendered from those stored bytes on the version page, and evaluated from the stored bytes. Compilation is an authoring convenience at draft time only; nothing recompiles at evaluation time, and once generated the definition is versioned, published, and pinned like any hand-authored one.

**Pinning.** Decision versions are pinned per instance at start (§3). The decision a batch was judged by is a lookup (`pins` + the decision event), never a reconstruction of what was live that day.

## 5. Timers and effects — the Postgres outbox, drained by Huey workers (Approach B)

*Replaces the committee's cron-drain design on the owner's ruling (Dec 9, 2026): cron draining handles backlog-prone work badly (email can backlog); a worker that batches and refires is the right mechanism, and Huey + Redis is the stack's job pattern, as in Canopy.*

**The split of responsibilities is the whole design.** Postgres holds every fact that must survive; Redis and Huey hold only the means of getting a worker to look.

- **Postgres is the committed source of truth.** Owed effects are `Effect` rows (handler name, payload, idempotency key = effect id, status, `attempts`, `next_attempt_at`, last error) committed inside the advance transaction (§3). Timers are the instance's `next_wake_at`. Retry state (attempts, backoff schedule, the attempt cap, parking) lives on the row. An effect exists if and only if the advance that owed it committed.
- **Huey is the worker.** It runs the drain; it is never the record of what is owed. Huey's own task-retry facility is not the retry policy (a retry held only in Redis would be a second source of truth) — a Huey task is one *pass* over the outbox, and per-effect retry is the row's `attempts`/`next_attempt_at`.
- **Redis is the Huey broker** and nothing else: it carries the drain task and its refires, and holds Huey's schedule. **Losing Redis (flush, restart, outage, eviction) loses no effect and no timer**; the sweep below restarts the drain from Postgres.
- **Nothing enqueues from a web request.** The web process neither imports Huey nor connects to Redis (contract in §2; test in §8). The drain is driven entirely from inside the worker.

**The drain passes** (`drain.py`, plain functions over Postgres so they are testable without Huey or Redis; `tasks.py` wraps them):

1. **Effect pass.** Claim up to a bounded batch (`SKIP LOCKED`, due `next_attempt_at`, grouped by handler) and run it. A handler may register a *batch form* taking a list of effects (the mail-shaped case: one connection, many messages); otherwise effects run one by one. Each effect's outcome (done, retry with bounded exponential backoff and jitter, or parked at the attempt cap) commits per effect or per small group, so a pass never holds a long transaction. A completed effect resumes its waiting task via `workflow.services.complete_external(effect_id, result)` — itself an ordinary advance (§3). Delivery is at-least-once; the handler contract requires idempotency on the key, enforced by a contract test per handler.
2. **Timer pass.** Advance instances whose `next_wake_at` is due (timer events, step-budget continuations) under the same instance-row lock discipline as request-driven advances. Timers are not scheduled as individual Huey tasks: the due time is the Postgres column, found by the pass.

**Batching and refire (the owner's reason for B).** A pass handles at most one batch per resource. If it claimed a full batch (a backlog), it **refires immediately** — the task re-enqueues itself so the worker keeps draining without waiting for any clock, while each pass stays short and releases its locks. If it found nothing more due now, it re-enqueues itself with a delay equal to the nearest due `next_attempt_at`/`next_wake_at`, capped at a poll interval (default 10 s, configurable). The poll interval, not a one-minute cron floor, is the latency floor.

**The sweep (safety net).** A Huey periodic task in the worker's scheduler starts a drain pass every minute regardless. It restarts the chain after a Redis flush, a lost task, or a worker redeploy. Correctness never depends on there being exactly one chain: concurrent passes are safe because rows are claimed with `SKIP LOCKED` and effects are idempotent on their key. Huey's task lock is a politeness to avoid duplicate work, not a correctness mechanism.

**Workflow effects are their own table.** `Effect` lives in `apps.workflow`; the mail `OutboxMessage` remains the only mail path and is not reused for workflow effects. Same pattern, separate table. The identity push worker (it holds the signing key) is untouched: workflow work never enters its loop.

**Wiring (mirror Canopy; verify the specifics at E0).** `huey.contrib.djhuey` in `INSTALLED_APPS`; `HUEY` settings with `huey.RedisHuey`, `REDIS_URL` from the environment, thread workers, `immediate=False` in deployment; the worker service runs `manage.py run_huey`. Tests run the plain drain functions directly and exercise the Huey wrappers in `immediate` mode, plus one test against a real Redis in CI (E4).

**Deployment shape (replaces the cron entry).** The Blueprint gains (a) a Render Key Value service (Redis; private network only, `ipAllowList: []`, the `agora-kv` name) and (b) a Huey worker service (`type: worker`, `startCommand: python manage.py run_huey`, same `agora-shared` env group and `DATABASE_URL`, `REDIS_URL` via `fromService`, no credential value in the file). This is a second worker beside `agora-push`; it does **not** replace it. The web service needs neither `REDIS_URL` nor a Redis connection for any request path. The worker holds whatever credentials the effect handlers it runs need (none in this build's reference definitions).

**The blueprint test must change.** `config/test_render_blueprint.py` currently forbids what B needs, and the engines build (E4) must change it deliberately, not work around it: `test_the_expected_resources_exist` asserts the resource list is exactly `web, worker, cron` and, on the following line, `assertNotRegex(CODE.lower(), r"type: keyvalue|redis")` with the message that the only background jobs are the push worker and the outbox cron. Both assertions are updated: the resource list gains the Key Value service and the second worker, the no-Redis assertion is replaced by positive checks (exactly one `keyvalue`; `ipAllowList: []` on it; the Huey worker's `startCommand` is `run_huey`; `REDIS_URL` is wired `fromService` and never a literal; the web service carries no Redis dependency), and the message is rewritten. The `render.yaml` header comment (which says the only worker is the push worker) and `docs/deploy.md` change with it, and `tools/render/validate_blueprint.py` is run against the new file (E4 confirms its schema accepts `keyvalue`).

**The mail outbox — an owner confirmation, not assumed here.** The ruling's own example is email backlog, which argues for the mail drain (`send_outbox`, today the `agora-outbox` cron) moving onto the same Huey worker and the cron being retired, with SMTP credentials moving from the cron service to the worker. That changes the K1 deploy contract (today SMTP credentials exist on the cron service alone). This spec does **not** move mail: E4 leaves `agora-outbox` as it is, and the drain function is written so moving it is a small follow-up if the owner confirms. Flagged in the report-back for a decision.

**Runbook notes.** Redis is not backed up and does not need to be: after a Redis loss the sweep recovers within a minute. Backup/restore stays one database; after a restore, effects may replay and idempotency keys make that safe.

## 6. Admin-only editing surfaces (owner guidance, Dec 8, 2026)

Workflow/rule **editing is admin-only under Agora's RBAC grants — including the left-panel icon nav entries and the page routes.** Implementation requirements:

- **Surfaces (all inside the existing console, Canopy UI pattern, Agora-specific links/CRUD):** definition registry (BPMN + JDM lists, versions, status, content hashes); import page (upload BPMN/JDM → draft); lint + fixture-test results page; publish action; instance list with a "pinned to a superseded decision version" filter; `needs_attention` list with retry/cancel; the re-pin action.
- **Route gating:** every editing/publishing route checks the relevant grant (`workflow.designer` / `workflow.publisher` / `workflow.operator` as applicable) server-side on every request — not merely by hiding links. A user without the grant gets the console's standard out-of-scope response.
- **Nav gating:** the left-panel entries for these surfaces render only for users holding the corresponding grant at an applicable node — a control the viewer may not use is **absent, not greyed out** (the console's standing rule).
- **Two-person rule:** publishing a QC-bearing definition (one whose decisions feed a QC checkpoint, marked at import) requires a publisher different from the designer who imported/drafted it; enforced in the publish service, audited.
- **Audit:** import, lint override (none — lint failures cannot be overridden), publish, re-pin, retry, and cancel each write audit rows in the same transaction as the action.
- **Authoring itself is external in this build:** BPMN is modelled in an external editor (bpmn.io/Camunda Modeler class), JDM in the GoRules editor tooling; Agora receives finished artifacts by import. Repo-shipped baseline definitions (jungleSTEM standards) may additionally load idempotently at deploy, like `sync_oidc_clients`. Client-specific definitions are data in that client's stack — never client-named code.

## 7. The batch record

`WorkflowEvent` is **append-only, DB-enforced** (the database refuses update/delete/truncate, on the `AuditEntry` pattern), written in the same transaction as the advance it records. Each row: instance, definition version, task id, event type, actor `sub` (or system), UTC timestamp, data snapshot; decision events additionally carry §4's evidence. The event timeline **is** the electronic batch record — retained for years, exportable, and the instance detail page renders it. The serialized engine blob is a resume cursor only: it must live while the instance is active and may be archived at completion; no audit claim is ever made on it. (Retention period and signature semantics depend on owner question 4 in the committee report, §7 — the model above is built to carry either answer.)

## 8. Testing requirements

- **E0 spike gates (before any app code is built on the engines):** (a) the SpiffWorkflow 3.2 service-task hook shape confirmed against the pinned version; (b) `zen-engine` loader callback reading definitions from the database; (c) ZEN trace availability for Python — captured if present, waived if not (§4); (d) serialize → process restart → deserialize → advance round-trip on a realistic definition; (e) advance latency measured on the reference definitions; (f) wheel/platform check: `zen-engine` abi3 glibc wheel installs on the deployed Python/platform and in CI (no musl targets); (g) **Huey wiring (added for B):** `huey` and `redis` pins pass `pip-audit`; a `RedisHuey` consumer against a Render Key Value instance drains a Postgres-held batch, refires under backlog, and recovers after a Redis flush via the sweep; the Key Value plan's eviction policy is confirmed not to drop queue keys (match Canopy's, or set `noeviction`). Spike findings are filed as a short report on #15; a failed gate stops the sequence at E0.
- **Versioning:** a run started on release 1 continues on release 1 after release 2 publishes (process, decision, and formulation pins all exercised); a new run gets release 2. Decision replay: historical decision events re-evaluate to identical outputs against their pinned definitions.
- **Upgrade gate:** a corpus of serialized in-flight instances from every released definition is kept as fixtures; any engine version bump must deserialize-and-advance the corpus and replay the decision fixtures before merge. Incompatible instances require an explicit migration or drain plan in the PR.
- **Transactions & concurrency:** duplicate task submission returns the original result; competing completion gets stale-task; claim-then-revoke (grant revoked after a task is claimed) blocks completion; restart before commit rolls back, after commit resumes.
- **Failure:** handler raising repeatedly parks the instance `needs_attention` after the cap, visibly, with the last error; effect delivery is idempotent under replay (including post-restore replay); evaluation error fails closed (no default pass).
- **Async (Approach B):**
  - *Atomicity:* an advance that rolls back leaves no `Effect` row; one that commits leaves exactly its rows. No code path outside `tasks.py` imports Huey (contract), and an advance, a task completion and a message delivery all succeed with Redis unreachable.
  - *Redis is not state:* flush Redis mid-backlog — no effect or timer is lost and the sweep resumes the drain; kill the worker mid-batch — locks release and unfinished effects replay idempotently.
  - *Backlog:* a backlog larger than the batch size drains fully across refired passes, each pass short; two concurrent passes never run the same effect twice (SKIP LOCKED) and a doubly delivered one is a no-op (idempotency key).
  - *Retry:* backoff is bounded and jittered, state lives on the row, the cap parks the instance `needs_attention`; the batch form of a handler is contract-tested like the single form.
  - *Timers:* a due timer fires after a worker restart and after a Redis flush; step-budget continuations are picked up without any enqueue from the request.
- **Lint:** publish rejects a script task, a JDM function node, an unregistered handler name, a decision-fed gateway without a default flow, and a definition for an uninstalled module.
- **RBAC surfaces:** editing routes refuse non-grant holders server-side; nav entries are absent (not greyed) without the grant; the two-person publish rule refuses a same-person publish of a QC-bearing definition; re-pin without `workflow.operator` is refused and the refusal is not silent in audit.
- **Reference scenarios (acceptance):** the order workflow — adapter-delivered start, parallel production/shipping/billing tracks, a delivered message mid-flight, a join, a stale-milestone timer firing after a process restart (web or worker); the production run — pinned formulation + scale, weigh/add steps, a QC hold and retest (new decision occurrence, original preserved), final disposition, and the batch record read back as the event timeline.

## 9. Out of scope (explicit)

- **Any job system, broker or service beyond the Huey worker and its Redis** — no Celery, no second queue, no per-timer Redis scheduling, no Huey-held state that is not also in Postgres. (Owner ruling, Dec 9, 2026: Huey + Redis is the stack's job pattern; the committee's cron-drain Approach A is overruled on this point only.)
- **ZEN as a service** — no `gorules/zen` / `gorules/agent` container, no BRMS, no HTTP decision calls. (Committee: C rejected.)
- **SpiffArena** in any form.
- **User-facing forms, dashboards, and other end-user elements** beyond the execution-necessary task surfaces — later phase, per the owner's guidance. This build's surfaces are the admin surfaces (§6) plus the minimal task inbox / instance views the runner needs to be operable; designed dashboards, the suite "work waiting" cards, and generated runbooks are planned against this core, not built in it.
- **In-app visual editors** (BPMN modeler, JDM graph editor, an embedded `jdm-editor` island) and the **bpmn-js diagram view** — both wait on the owner's answers to committee-report §7 questions 2–3.
- **The operator-floor surface** (tablet/shared-terminal execution UI) — waits on owner question 1; the core renders task forms server-side in the console pattern.
- **DRF endpoints** — no named consumer exists for the engine tier in this build; product integration is named service calls.
- **Commit-time wake-up of the worker** (e.g. Postgres `NOTIFY`) — the drain's latency floor is the poll interval (§5, default 10 s). A notify-driven wake is a later optimisation if measured latency needs it; it must keep the rule that nothing enqueues from a web request.
- **Moving the mail outbox onto the Huey worker** — pending the owner's confirmation (§5).

## 10. Work breakdown (sequenced, seat-sized)

Each step is one herd seat's dispatch: independently reviewable, merged before the next step depends on it, with the factory work log (`docs/worklog/<session-id>.md`). Steps E1–E2 may run in parallel once E0 reports; the rest are sequential as listed. Steps changed by the Approach B revision are marked **(B)**.

| Step | Seat work | Depends on |
| --- | --- | --- |
| **E0 — Spike (B)** | §8 spike gates (a)–(g) against pinned `SpiffWorkflow`, `zen-engine`, `huey` and `redis` versions (gate (g) is new); short spike report filed on #15; dependency pins proposed for `requirements.txt` (all pass `pip-audit`). No app code. | — |
| **E1 — `apps.rules`** | `DecisionDefinition` model + migrations, loader callback, `evaluate` service with evidence shape (§4, minus the event write, which lands with E3's table), lint for JDM (function nodes refused), unit tests incl. replay determinism. | E0 |
| **E2 — `apps.workflow` core** | `ProcessDefinition`, `ProcessInstance`, handler registry, the transactional runner (advance, step budget, stale/idempotency semantics), `start`/`complete`/`deliver_message` services, import-linter contracts. Unit + transaction tests (§8). | E0 |
| **E3 — Evidence & projection** | `WorkflowEvent` (append-only, DB-enforced), `WorkItem` projection, decision-event writing inside `evaluate`'s call path, batch-record read model (event timeline query). | E1, E2 |
| **E4 — Timers & effects on Huey (B)** | `Effect` table; `drain.py` (effect and timer passes, batching, backoff/cap/parking, `complete_external`); `tasks.py` (drain task, refire, one-minute sweep); `djhuey` + `HUEY` settings; the `advance_workflows` one-pass command; **blueprint change** — Key Value service and Huey worker service in `render.yaml`, `config/test_render_blueprint.py` updated as §5 specifies, `docs/deploy.md` and the `render.yaml` header comment; a Redis service for the CI `tests` job (private network, as Postgres) for one wiring test; the forbidden-import contract. Atomicity, Redis-loss, backlog and retry tests (§8). | E2, E3 |
| **E5 — Publish pipeline** | BPMN/JDM lint (full §3 allow-list), import → draft → fixture-test → publish flow, pin resolution at start, re-pin action + superseded-version listing, formulation-compiled draft generation (§4). Lint and pinning tests. | E1–E4 |
| **E6 — Admin surfaces** | §6 console surfaces with route + nav RBAC gating; roles into `catalog.toml`; two-person publish enforcement; audit wiring. RBAC surface tests (§8). | E5 |
| **E7 — Reference definitions** | The order workflow and the production-run definition (§1.5) authored as data, imported through E5's pipeline, run end to end as the §8 acceptance scenarios in CI-grade tests; deploy doc update for the worker runbook (the Blueprint change itself landed in E4). | E6 |
| **E8 — Hardening (B)** | Upgrade-gate fixture corpus wired into CI (§8), serializer-drift drill, restore/replay drill, **Redis-loss drill** (flush mid-backlog on a staged stack), **backlog drill** (batch size, refire cadence and drain time measured), advance and drain-latency measurement against the reference definitions, runbook notes on post-restore effect replay and Redis loss. | E7 |

**Deploy impact per client stack, total (Approach B):** four Python dependencies (`SpiffWorkflow`, `zen-engine`, `huey`, `redis`), one schema's worth of tables, **one Render Key Value (Redis) instance and one Huey worker service**, and a `REDIS_URL` wired `fromService` (a private-network path from the worker to Redis; no credential value in the repo). This is the footprint the owner chose over the committee's zero-new-service Approach A; it is the same pattern Canopy already runs, so the stack operates its jobs one way.

---

*Filed from the engines committee report (chair's synthesis, Dec 9, 2026) and revised to Approach B per the owner's ruling of the same date (report addendum; issue #15). Owner questions 1–4 in §7 of that report are presented to Charlie separately; steps E0–E6 do not wait on them. E7's production-run definition should not start before the owner answers question 4 (batch-record regulatory posture).*
