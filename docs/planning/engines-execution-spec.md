# Agora engines: execution spec — Approach A (fully embedded)

**Status:** DRAFT for owner approval, filed from the engines committee report (unanimous vote for A, Dec 9, 2026). **Issue:** stemcell-agora #15. **Decided above this spec:** SpiffWorkflow (BPMN) for workflow + GoRules ZEN for rules/QC, embedded-library pattern (owner rulings, Dec 8, 2026). **Pattern:** modular monolith, HTMX-first; cross-app work only through plain functions in `services.py`; DRF only per named consumer (none in this build); module presence = `INSTALLED_APPS` membership, never a flag.

This spec builds the **core only**: the two engine apps, the runner, the evidence model, the publish pipeline, the cron drain, and the admin surfaces. Everything user-facing beyond what a run needs to execute is a later phase (§9).

---

## 1. Scope

**In scope (this build):**

1. `apps.rules` — ZEN hosted in-process via the `zen-engine` Python SDK; decision definitions as immutable, versioned data; a single `evaluate` service function.
2. `apps.workflow` — SpiffWorkflow hosted in-process; process definitions as immutable, versioned data; instances whose entire durable state is Postgres rows; a transactional runner; a handler registry; a task projection; an append-only event table (the batch record substrate).
3. The publish pipeline — import, lint, fixture tests, publish — for both BPMN and JDM, under RBAC-gated admin surfaces (nav + routes), including the two-person rule for QC-bearing definitions and the audited re-pin action.
4. The cron drain — timers and external effects processed by a bounded command on the existing cron service, on the outbox pattern. **No new services.**
5. Two reference definitions proving the design end to end: an order workflow (parallel tracks, join, one timer escalation, one delivered message) and a production run with one QC checkpoint (the BatchMaster shape: pinned formulation version + scale, weigh/add steps, QC decision, disposition).

**Out of scope (explicit — §9 gives the full list):** Huey, Redis, any new service; end-user forms and dashboards; in-app visual editors; SpiffArena; the GoRules BRMS/Agent.

## 2. Module layout

Two new Django apps, both ordinary `INSTALLED_APPS` members. A kernel-only stack omits both and runs unchanged.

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
    tick.py          due-timer + effect drain logic
    management/commands/advance_workflows.py   cron entry point (§5)
  console/           (existing) gains the admin surfaces in §6 — no new app
  production/ orders/ formulation/   (existing/product apps) call services only
```

**Contracts (import-linter, added to the existing set):**

- `apps.production`, `apps.orders`, `apps.formulation` → `apps.workflow.services`, `apps.rules.services` only.
- `apps.workflow` → `apps.rules.services` only. The workflow app never imports a domain app.
- `apps.rules` imports no other product app.
- Domain behaviour reaches BPMN only through the **handler registry**: each domain app registers named handlers (`production.record_lot`, `production.qc.evaluate`) from its `AppConfig.ready()` via `workflow.services.register_handler(name, fn)`. The dependency points from the domain app to the engine, never back. A definition naming an unregistered handler fails publish lint — module presence = `INSTALLED_APPS`, extended to definitions: a stack without `production` installed cannot publish a production definition.

**Roles (added to `catalog.toml` by PR, as for every role):** `workflow.designer` (import, draft, lint, fixture-test), `workflow.publisher` (publish; for QC-bearing definitions the publisher must differ from the designer — §6), `workflow.operator` (instance recovery actions: retry/cancel a parked instance, re-pin), plus per-module task roles named by definitions (e.g. `production.operator`, `production.qc_analyst`) which are ordinary catalog roles in their owning modules.

## 3. SpiffWorkflow embedding

**Definitions as versioned data.** `ProcessDefinition(key, version, bpmn_xml, form_specs, status, publisher, timestamps)` — immutable once published. Form specs (field, type, unit, required, choices) for each user task ship inside the definition version; they are data, rendered server-side (§6/§9 boundary: the *execution* forms a run needs are core; general form-building is not).

**Instances.** `ProcessInstance` carries: definition key+version (pinned at start), business key (e.g. order id, run id), org node (the site), state blob (serialized engine state, JSONB), `pins` (decision key → version map, §4), `version` (optimistic revision), `next_wake_at` (earliest due timer, recomputed at every advance), status (`running | waiting | needs_attention | completed | cancelled`).

**The advance — every state change is exactly this transaction:**

1. `select_for_update()` the instance row; check the caller's expected revision and that the task occurrence acted on is still actionable (a competing completion gets a stale-task response; a duplicate submission with the same idempotency key returns the original result).
2. Deserialize the engine state (`BpmnWorkflowSerializer`) against the instance's **pinned** definition version.
3. Apply the input — a user-task completion, a delivered message (§3, messages), a timer tick, an external-effect result — and run engine steps under a **step budget**: after N automatic steps the runner checkpoints remaining automatic work as due (`next_wake_at = now`) and returns, so a long chain never holds the row lock or the request.
4. Serialize back; refresh the `WorkItem` projection; append `WorkflowEvent` rows; write owed effects as `Effect` rows; recompute `next_wake_at`; bump `version`.
5. Commit. A process death before commit means nothing happened; after commit, everything did. **A web-process restart is a non-event** — there is no engine process and no authoritative in-memory state.

**Synchronous handler rule.** A handler that runs inside the advance transaction does no network I/O and must be fast (ZEN evaluation and DB work through registered handlers qualify). Anything external — email beyond the mail outbox, a webhook, a call into another system — is never executed inside the step; it becomes an `Effect` row (§5).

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

## 5. Timers and effects — the existing outbox/cron, no new services

**One drain command.** `advance_workflows` runs on the existing cron service (the `agora-outbox` cron's command is extended, or a sibling cron entry on the same service — deploy detail, one service either way). Each run:

1. Drains due **effects** (`Effect` rows: handler name, payload, idempotency key = effect id, attempts, `next_attempt_at`) with `SKIP LOCKED` batching, exponential backoff, and the outbox's fixed attempt cap; a completed effect resumes its waiting task via `workflow.services.complete_external(effect_id, result)` — itself an ordinary advance. Delivery is at-least-once; the handler contract requires idempotency on the key, enforced by a contract test per handler.
2. Advances instances whose `next_wake_at` is due (timer events, step-budget continuations), under the same instance-row lock discipline as request-driven advances.

**Workflow effects are their own table.** `Effect` lives in `apps.workflow`; the mail `OutboxMessage` remains the only mail path and is not reused for workflow effects. Same pattern, separate table.

**Explicitly not used:** the identity push worker (it holds the signing key; workflow work never enters its loop), Huey, Redis, Celery, or any new process or service on any client stack. If effect latency ever outgrows a one-minute cron floor, the escalation is a second process running the same `advance_workflows` command against the same tables — still this design, still no broker. Backup/restore stays one database; after a restore, effects may replay and idempotency keys make that safe (runbook notes it).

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

- **E0 spike gates (before any app code is built on the engines):** (a) the SpiffWorkflow 3.2 service-task hook shape confirmed against the pinned version; (b) `zen-engine` loader callback reading definitions from the database; (c) ZEN trace availability for Python — captured if present, waived if not (§4); (d) serialize → process restart → deserialize → advance round-trip on a realistic definition; (e) advance latency measured on the reference definitions; (f) wheel/platform check: `zen-engine` abi3 glibc wheel installs on the deployed Python/platform and in CI (no musl targets). Spike findings are filed as a short report on #15; a failed gate stops the sequence at E0.
- **Versioning:** a run started on release 1 continues on release 1 after release 2 publishes (process, decision, and formulation pins all exercised); a new run gets release 2. Decision replay: historical decision events re-evaluate to identical outputs against their pinned definitions.
- **Upgrade gate:** a corpus of serialized in-flight instances from every released definition is kept as fixtures; any engine version bump must deserialize-and-advance the corpus and replay the decision fixtures before merge. Incompatible instances require an explicit migration or drain plan in the PR.
- **Transactions & concurrency:** duplicate task submission returns the original result; competing completion gets stale-task; claim-then-revoke (grant revoked after a task is claimed) blocks completion; restart before commit rolls back, after commit resumes.
- **Failure:** handler raising repeatedly parks the instance `needs_attention` after the cap, visibly, with the last error; effect delivery is idempotent under replay (including post-restore replay); evaluation error fails closed (no default pass).
- **Lint:** publish rejects a script task, a JDM function node, an unregistered handler name, a decision-fed gateway without a default flow, and a definition for an uninstalled module.
- **RBAC surfaces:** editing routes refuse non-grant holders server-side; nav entries are absent (not greyed) without the grant; the two-person publish rule refuses a same-person publish of a QC-bearing definition; re-pin without `workflow.operator` is refused and the refusal is not silent in audit.
- **Reference scenarios (acceptance):** the order workflow — adapter-delivered start, parallel production/shipping/billing tracks, a delivered message mid-flight, a join, a stale-milestone timer firing after a process restart; the production run — pinned formulation + scale, weigh/add steps, a QC hold and retest (new decision occurrence, original preserved), final disposition, and the batch record read back as the event timeline.

## 9. Out of scope (explicit)

- **Huey, Redis, Celery — and any new service, process, or broker on any client stack.** (Committee: B rejected; revisit only on measured latency/volume the Postgres drain cannot meet.)
- **ZEN as a service** — no `gorules/zen` / `gorules/agent` container, no BRMS, no HTTP decision calls. (Committee: C rejected.)
- **SpiffArena** in any form.
- **User-facing forms, dashboards, and other end-user elements** beyond the execution-necessary task surfaces — later phase, per the owner's guidance. This build's surfaces are the admin surfaces (§6) plus the minimal task inbox / instance views the runner needs to be operable; designed dashboards, the suite "work waiting" cards, and generated runbooks are planned against this core, not built in it.
- **In-app visual editors** (BPMN modeler, JDM graph editor, an embedded `jdm-editor` island) and the **bpmn-js diagram view** — both wait on the owner's answers to committee-report §7 questions 2–3.
- **The operator-floor surface** (tablet/shared-terminal execution UI) — waits on owner question 1; the core renders task forms server-side in the console pattern.
- **DRF endpoints** — no named consumer exists for the engine tier in this build; product integration is named service calls.
- **Sub-minute timer/effect latency** — the cron floor is one minute by design; the escalation path is documented in §5, not built.

## 10. Work breakdown (sequenced, seat-sized)

Each step is one herd seat's dispatch: independently reviewable, merged before the next step depends on it, with the factory work log (`docs/worklog/<session-id>.md`). Steps E1–E2 may run in parallel once E0 reports; the rest are sequential as listed.

| Step | Seat work | Depends on |
| --- | --- | --- |
| **E0 — Spike** | §8 spike gates (a)–(f) against pinned `SpiffWorkflow` and `zen-engine` versions; short spike report filed on #15; dependency pins proposed for `requirements.txt` (both engines pass `pip-audit`). No app code. | — |
| **E1 — `apps.rules`** | `DecisionDefinition` model + migrations, loader callback, `evaluate` service with evidence shape (§4, minus the event write, which lands with E3's table), lint for JDM (function nodes refused), unit tests incl. replay determinism. | E0 |
| **E2 — `apps.workflow` core** | `ProcessDefinition`, `ProcessInstance`, handler registry, the transactional runner (advance, step budget, stale/idempotency semantics), `start`/`complete`/`deliver_message` services, import-linter contracts. Unit + transaction tests (§8). | E0 |
| **E3 — Evidence & projection** | `WorkflowEvent` (append-only, DB-enforced), `WorkItem` projection, decision-event writing inside `evaluate`'s call path, batch-record read model (event timeline query). | E1, E2 |
| **E4 — Timers & effects** | `Effect` table, `advance_workflows` command, cron wiring (extend the outbox cron), backoff/cap/parking, `complete_external`. Restart and replay tests. | E2, E3 |
| **E5 — Publish pipeline** | BPMN/JDM lint (full §3 allow-list), import → draft → fixture-test → publish flow, pin resolution at start, re-pin action + superseded-version listing, formulation-compiled draft generation (§4). Lint and pinning tests. | E1–E4 |
| **E6 — Admin surfaces** | §6 console surfaces with route + nav RBAC gating; roles into `catalog.toml`; two-person publish enforcement; audit wiring. RBAC surface tests (§8). | E5 |
| **E7 — Reference definitions** | The order workflow and the production-run definition (§1.5) authored as data, imported through E5's pipeline, run end to end as the §8 acceptance scenarios in CI-grade tests; deploy doc + `render.yaml` note (cron command change only — no new services). | E6 |
| **E8 — Hardening** | Upgrade-gate fixture corpus wired into CI (§8), serializer-drift drill, restore/replay drill, advance-latency measurement against the reference definitions, runbook note on post-restore effect replay. | E7 |

**Deploy impact per client stack, total:** two Python dependencies, one schema's worth of tables, one extended cron command. No new service, secret, or network path — the property the committee's unanimous vote was cast for.

---

*Filed from the engines committee report (chair's synthesis, Dec 9, 2026). Owner questions 1–4 in §7 of that report are presented to Charlie separately; steps E0–E6 do not wait on them. E7's production-run definition should not start before the owner answers question 4 (batch-record regulatory posture).*
