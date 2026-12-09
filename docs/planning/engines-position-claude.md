# Engines committee: position paper (Claude seat)

**Seat:** Claude · **Date:** Dec 8, 2026 · **Issue:** stemcell-agora #15 (moved from jstem-devops #52) · **Branch:** `plan/engines-claude`

**Vote: A**, specified below, with one commitment the brief's text of A leaves implicit: the engine's serialized state is not the batch record. A separate append-only event table is.

Constraints taken as given: SpiffWorkflow is the workflow engine and ZEN the rules engine (owner ruling, Dec 8); the SpiffWorkflow library is embedded in Django, not SpiffArena; the standing architecture (modular monolith, HTMX-first, `apps.<app>.services` seam, module presence = `INSTALLED_APPS`, grants as the only authorization, per-client stacks, footprint rule); UI direction "like Canopy's". I have not relitigated any of those. Where the research notes' blueprint assumes the rejected service pattern or a generic small-business stack, I treated it as raw material only.

## 1. Facts I checked, and what I could not

From public package pages and repos (Dec 8, 2026), not from the research notes:

- `SpiffWorkflow` 3.2.0 on PyPI, LGPL-3.0, Python >= 3.10.
- `zen-engine` 2.1.8 on PyPI (released Nov 20, 2026), MIT. It is a Rust extension shipped as prebuilt abi3 wheels: Linux x64/arm64 **glibc** (manylinux_2_28), macOS, Windows. **No musl/Alpine wheels.** It takes a `loader` callback (`ZenEngine({"loader": fn})`, "files, REST, S3 or databases") and evaluates `engine.evaluate(key, ctx)`. The PyPI page does not document a trace option or async evaluation for Python.
- The `gorules/zen` GitHub repo is the engine and its bindings (core, bindings, examples). **I could not confirm that it ships a `gorules/zen:latest` container serving `POST /v1/decision/{id}/evaluate`.** That image name and endpoint appear only in the research notes' AI-generated blueprint. GoRules' pricing page describes the decision-serving "Agent" and the BRMS as separate products, and lists **SSO (OIDC) as Enterprise-tier only**. The open-source editor is the separate `jdm-editor` component repo, not a container.

Consequence for the committee: option C as written ("the gorules/zen container, called over HTTP, with the BRMS editor") describes a product shape I cannot verify exists as stated. If C carries, the first spec task is to find out what is actually being deployed (the Agent? the BRMS? under what license and with what identity integration), and that is a cost A does not have. The facts that decide A versus C do not depend on this, but anyone voting C should know the premise is unconfirmed.

Not verified, and so spike items rather than claims: the exact SpiffWorkflow hook for service tasks in 3.2 (`ServiceTask` operator name/params, or a custom task spec), the serializer's cross-version migration behaviour, the SDK's trace output for Python, and whether `evaluate` releases the GIL.

## 2. What the workload demands

Two workloads, and the engines must serve both:

1. **Orders (the use case on #15).** One process instance per order, parallel tracks (production, shipping, billing) that join, human tasks, and timers/escalation on stale milestones. External order/CRM events are *delivered into* the engine; the engine never fetches.
2. **Production runs (the BatchMaster replacement).** A run starts from a *published formulation version* and a scale factor, walks operators through weigh/add/mix steps, hits QC checkpoints whose pass/fail is a ZEN decision, and ends as an **electronic batch record** that someone may need to produce years later.

Time scale: runs and orders live hours to weeks; users are tens, not thousands. Throughput is not the constraint. **Durability, reproducibility, and auditability are.** That ordering decides the question.

## 3. The design I am voting for (A, specified)

### 3.1 Shape

Two small apps, both ordinary `INSTALLED_APPS` members:

- `apps.rules`: ZEN host. Owns `DecisionDefinition` (key, version, JDM JSON, status, publisher, timestamps; **immutable once published**), `rules.services.evaluate(key, version, context) -> Decision(outcome, output, trace)`, and the publish lint. No dependency on `apps.workflow`.
- `apps.workflow`: SpiffWorkflow host. Owns `ProcessDefinition` (key, version, BPMN XML, per-user-task form specs, status; immutable once published), `ProcessInstance`, `WorkItem`, `WorkflowEvent`, the handler registry, and the engine runner. It calls `rules.services.evaluate`; production and orders call `workflow.services.start/complete/deliver_message`.

Import-linter holds as written: `apps.production -> apps.workflow.services` only, `apps.workflow -> apps.rules.services` only, and the workflow never imports a domain app. Domain apps expose their behaviour to BPMN through a **handler registry** populated in each app's `AppConfig.ready()` (`workflow.services.register_handler("production.record_lot", fn)`), so the dependency points from the domain app to the engine, never back. A definition that names a handler no installed app registered **fails publish lint**. That is module presence = `INSTALLED_APPS` extended to workflow definitions: a client without `production` cannot publish a production definition, and no flag is involved.

### 3.2 How a run executes

Every advance is one database transaction, in this order:

1. `select_for_update()` the `ProcessInstance` row (serializes two people finishing parallel tasks).
2. Deserialize the engine state (`BpmnWorkflowSerializer`, JSON in a `JSONB` column) against the instance's **pinned** definition version.
3. Apply the input (a user-task completion, a delivered message, a timer tick), run `do_engine_steps()`.
4. Serialize back; refresh the `WorkItem` projection (below); append `WorkflowEvent` rows; write any outbound effects to the effect queue (3.5); bump `instance.version`.
5. Commit. If the process dies anywhere before commit, **nothing happened**; if it dies after, everything did.

This is why a web restart is a non-event: the engine has no process of its own and no in-memory state that matters. The only authoritative state is rows in Postgres, committed at step boundaries. Completion is idempotent (the form carries `expected_version`; a double-submit finds the task already done and returns that result).

### 3.3 Versioning and pinning

- **Formulation versions** are immutable, domain data in `apps.formulation`. A production run starts with `(formulation_version_id, scale)` as workflow data, so the run is permanently tied to the exact version used.
- **Process definition** version is pinned on the instance at start. Publishing v4 does not touch instances running v3.
- **Decision versions are pinned per instance at start too.** At start, the runner resolves every decision key the BPMN references to a concrete version and stores the map on the instance (`pins`). A rule edited mid-batch does not change that batch's QC verdict unless an authorized person explicitly re-pins it, which is itself an audited event. This is the single most important reproducibility choice: the answer to "which spec judged this batch?" is a lookup, not a guess about what was live that day.
- **Limits are data; logic is a decision graph.** Spec limits (the 4.5-5.5 pH window for a product) belong with the versioned formulation/spec record, under its existing versioning and approval, and are passed *into* the decision as inputs. The JDM holds the shape of the judgement ("out of range -> retest once -> deviation"). Most real-world "rule changes" in QC are limit changes, so most never touch the rules authoring tool at all. This shrinks the authoring problem that is C's main selling point.

### 3.4 QC decisions in BPMN

A QC checkpoint is: user task (operator records readings) -> service task `rules.evaluate` (decision key from the task's extension, input mapped from task data, output to a named variable) -> exclusive gateway on `decision.outcome` -> {pass, retest, deviation, reject} flows.

- The decision returns a structured result (outcome, reasons, the limits it applied), not a bare boolean.
- The runner **snapshots input, output, decision key, decision version and trace** into a `WorkflowEvent` at evaluation time. Task data mutates later; the event does not.
- **Fail closed.** An evaluation error (missing field, type mismatch, engine fault) puts the instance in `needs_attention` with the error; it never defaults to pass. Publish lint requires every exclusive gateway fed by a decision to have a default flow, and the house convention routes the default to a manual-review task.
- Operators cannot be the authority for their own sign-off: the QC sign-off task is assigned to a role (3.6), and the kernel's existing step-up (`max_age` re-authentication) can gate the sign-off. I would use it; whether it counts as an e-signature for Eagle Bridges' regulatory posture is an owner question (section 8).

### 3.5 Failure and recovery, and the work queue we already have

Background work is the part of A people doubt, so it is specified rather than waved at:

- **Service tasks that are synchronous and local** (ZEN evaluation, DB reads/writes through a registered handler) run inside the advance transaction. Rule: a synchronous handler does no network I/O and must be fast. It runs while holding the instance row lock.
- **Anything external** (email, an event into Canopy, a call to the client's accounting seam, a webhook) is *not* done inside the engine step. The service task writes an **effect row** (`handler`, payload, idempotency key = effect id, attempts, next_attempt_at) in the same transaction as the state change and parks the task as waiting. A drain performs the effect later and calls `workflow.services.complete_external(effect_id, result)`, which is just another advance. This is the transactional-outbox pattern `apps.outbox` already uses: `SKIP LOCKED` batches, exponential backoff, a fixed attempt cap after which the row stays as evidence. Atomicity of "state advanced" and "effect owed" comes free from one Postgres commit.
- **Delivery is at-least-once**, so handlers receive the idempotency key and must be idempotent. Say so in the handler contract and test it.
- **Poison and stuck instances.** After the attempt cap an instance is `needs_attention`, visible on the dashboard with its last error; an authorized user retries or cancels, each audited. No infinite retry.
- **Timers and escalation** (the "stale milestone" requirement). SpiffWorkflow does not run a clock; something must wake the instance. Store `next_wake_at` on the instance (the earliest timer among its waiting tasks, recomputed at each advance). A `run_tick` management command selects due instances (`SKIP LOCKED`), advances them, and drains the effect queue. Cron's one-minute floor is irrelevant to hold-times and "no shipment after 3 days" escalations.
- **Zero new services.** Fold the tick into the existing `agora-outbox` cron: its start command becomes one command that drains mail effects, then workflow effects, then due timers. The push worker already shows the stronger pattern (LISTEN/NOTIFY wake-up, idle timer as the safety net); if sub-minute effect latency is ever required, the tick can move into that worker rather than becoming a third process. The deploy doc already records folding the outbox drain into the push worker as the owner's footprint call; this fits either outcome.
- **Backup/restore** is one database. After a restore, some effects may replay (idempotency keys make this safe) and the runbook says so. There is no second store (Redis, ZEN container) that could disagree with the restored database.

### 3.6 Who sees what: the task UI

- **Assignment resolves through grants, not through a workflow-side user/group store.** A user task names a role-in-module (`production.qc_analyst`) and the instance carries an org node (the site); the inbox shows tasks whose (role, node) the viewer holds *at that node or above*, using the existing `access` resolver. This is a real advantage over any separate service, which would need its own users and groups kept in sync with Agora's master identity.
- **`WorkItem` is a projection table** written in the same transaction as the engine state: instance, task id, role, node, state, claimed_by, due, label. The inbox and dashboards query it with ordinary indexes. They never deserialize engine blobs.
- **Forms** are data: each user task's form spec (field, type, unit, required, choices) is part of the definition version, rendered by Django as a server-side form, validated server-side, posted by HTMX. No JSON-schema-form JavaScript library.
- **Surfaces:** a "work waiting" inbox and instance list (HTMX, polling or on-focus refresh), an instance detail page with the event timeline (this *is* the batch record view), and a needs-attention list. This lines up with the kernel report's "work waiting" framing and its dashboards note.
- **Diagram.** A read-only "where is my batch" diagram would use the bpmn-js viewer: one vendored JS file on one page. Optional; not needed for v1 (see owner question 2).

### 3.7 The batch record is an event table, not the engine blob

The serialized SpiffWorkflow state is mutable engine bookkeeping that is overwritten at each step and whose format is tied to a library version. It is not an audit trail and must not be sold as one. The electronic batch record is `WorkflowEvent`: **append-only**, the same way `AuditEntry` is (the database refuses update, delete and truncate, per rbac.md), written in the same transaction as the advance. Each row carries: instance, definition version, task id, event type, actor `sub` (or system), UTC timestamp, a data snapshot, and for decisions the key, version, input and trace. The event table is the thing retained for years; the state blob only has to live while the instance is active and can be archived at completion. That also removes the main long-term hazard of embedding a library, serializer drift (section 6).

### 3.8 Authoring (v1) and the safety lint

- **Authoring happens outside Agora in v1.** jungleSTEM staff model BPMN in an external editor (the bpmn.io modeler/Camunda Modeler class of tool) and JDM in the GoRules editor tooling, then import through a console page. Import creates a draft version, runs the publish lint, runs fixture tests, and publishing needs the new named role `workflow.designer`; for QC-bearing definitions I would require a second person to publish (two-person rule). All of it is audited. In-app editors are a later, separately costed decision.
- **Publish lint** enforces a small allowed subset: user, service, exclusive/parallel gateway, message/timer events, sub-process/call activity. It **rejects script tasks** and JDM **function nodes** (arbitrary Python or JavaScript authored as data). Business logic is then only (a) registered handlers, reviewed code in the repo, and (b) ZEN expressions and tables. This keeps "definitions as data" from becoming "code as data," keeps the tested surface of SpiffWorkflow small, and keeps the engine exit path open (section 6). Roles go in `catalog.toml` by pull request as for every other role.
- **Repo-shipped baselines** (jungleSTEM's standard definitions) can load idempotently at deploy, like `sync_oidc_clients`; client-specific ones live as data. Never client-named code.

### 3.9 Inbound events (orders)

Order-platform events arrive through the adapter layer and are delivered with `workflow.services.deliver_message(correlation_key, payload)` (BPMN message correlation), idempotent on an event id. The engine never fetches, as #15 requires.

## 4. Evaluation of A, B, C against the brief's criteria

| Criterion | A: fully embedded | B: A + Huey/Redis | C: ZEN as a service |
| --- | --- | --- | --- |
| Fit with standing architecture | Native: modular monolith, `services.py` seams, one database, grants-driven assignment | Native in code, but adds a second source of truth for "work to do" | Adds a second service with its own definitions store and (if the BRMS is used) its own identity surface, against "Agora is the sole writer for auth" |
| Footprint | +2 libraries (SpiffWorkflow, `zen-engine`); **0 new services** | +2 libraries, **+2 services per stack** (Redis, Huey worker) plus `huey` | +1 library (SpiffWorkflow), **+1 service per stack**, +a definitions-sync path; the BRMS would add more |
| Per-client stack cost | Unchanged deploy topology | Redis and worker billed and operated for every client | One more container to size, patch, monitor and version-match for every client |
| Formulation versioning / run execution | Pins process and decision versions on the instance; in-process loader reads exact version rows | Same as A | Same pinning is possible but the version the container serves must be kept in lock-step with Agora's rows: a drift hazard A does not have |
| QC decision binding | Direct function call; input/output/trace/version captured in one transaction | Same as A | Network call inside (or beside) the transaction; "ZEN down" means QC cannot evaluate, so production stops; trace richness depends on the HTTP API |
| Failure / restart survival | One database is the only state; trivially survives restarts | Queue state in Redis plus state in Postgres: dual-write window (enqueue vs commit) unless re-engineered as an outbox, at which point Huey does nothing the outbox doesn't | Workflow survives; but the rules container is a new failure domain; restores can skew the two stores |
| Task UI needs | Projection table + HTMX | Same as A | Same as A (C changes only rules authoring) |
| Rules authoring | Limits as data; external editors for logic; form-over-table editing later | Same as A | Best authoring story, **if** the BRMS is self-hostable and OIDC-integrable. SSO is Enterprise-tier at GoRules; unconfirmed otherwise |

### Why not B

Huey's pitch is retries, scheduling and async steps. We have all three on Postgres: `SKIP LOCKED` workers with backoff (the outbox), a push worker woken by NOTIFY, and BPMN's own timers driven by `next_wake_at`. What Redis adds is a *second durable-ish place* where work lives. The hard problem in a workflow system is atomicity between "state advanced" and "work owed". With a Redis broker you must either enqueue before commit (the job can run against state that does not exist) or after commit (a crash between loses the job), so you rebuild an outbox in front of Huey. We would then be operating Redis (with its persistence settings to get right), a Huey consumer, and the outbox, to do what the outbox does alone. The research notes recommend Huey as a generic small-business default for emails and reports; Agora's mail already goes through the outbox. "Scheduled timers beyond BPMN's own" is a smell: a business timer belongs in the diagram where it is visible and audited.

B becomes right only if a measured need appears that Postgres-backed effects cannot meet (sustained sub-second latency on external effects, or volume that makes polling Postgres a problem). Neither is plausible at tens of users. I would raise the question again if it happens, and I would still try a second Postgres-backed worker first.

### Why not C

- **Premise unconfirmed** (section 1): the container and endpoint are not documented in the open-source engine repo, and the BRMS/Agent are separate commercial products whose OIDC SSO is Enterprise-tier. We would be adopting a product line, not an in-repo container.
- **A new failure domain on the critical path.** QC evaluation is a gate on production. Making it an HTTP call turns "the rules container is down or restarting" into "no batch can pass QC", where today the only dependency is Postgres, which the whole app already needs.
- **A second place that holds decisions.** The container must be fed JDM from somewhere. Either Agora's DB (then why isn't the loader in-process?) or the BRMS (then decision versions live outside Agora's database and outside the backup that includes the batch records that cite them).
- **The loader callback already exists in the SDK.** The thing C's service gives you, the engine loading definitions from a store, is available in-process: `ZenEngine({"loader": fn})` with `fn` reading `DecisionDefinition`. A service is not needed to get decoupled definition storage.
- **Footprint.** One more billed service, image to patch and version to match, for every client stack, in exchange for an editor we can mostly avoid needing (3.3).

C's real advantage is non-technical rule authoring. I treat that as a real requirement to confirm with Charlie (owner question 3), not as a reason to take on the service by default. If it is a hard launch requirement, the escalation path is the open-source `jdm-editor` component embedded on one Agora page, writing `DecisionDefinition` drafts, which adds a vendored JS bundle instead of a service.

### Why not D

None needed. A is right, provided the specification above (event table, pins, effect queue inside the existing cron, lint) is the spec and not a gloss.

## 5. Per-client stack cost, concretely

Net change to a client stack under A: two Python dependencies, one extra Postgres schema's worth of tables, one extended cron command, no new service, no new secret, no new network path. `requirements.txt` gains SpiffWorkflow (pure Python plus `lxml`, to verify in the spike lock) and `zen-engine` (an abi3 glibc wheel; Render's Python runtime and CI runners are glibc, so fine; **do not move to Alpine/musl images**). Both pass through the existing `pip-audit` gate. Per-client variation stays what the standing architecture says: installed modules, definitions as data, config.

## 6. Risks in my own pick

1. **Synchronous advance in the request.** Chains of automatic steps and a slow handler hold the instance row lock and the user's request. Mitigations: the "no I/O in synchronous handlers" rule, a step budget per advance (the runner stops and re-queues via `next_wake_at` after N engine steps), and measuring advance latency from the first real definition. If this bites, the answer is moving effects, not adding a broker.
2. **Serializer and library drift on long-lived instances.** An instance that spans a SpiffWorkflow upgrade must still deserialize. Mitigations: pin versions; keep a corpus of serialized instances from every released definition as a test fixture and run deserialize-and-advance on every version bump; keep the batch record in `WorkflowEvent` so completed blobs are disposable. The library is maintained by a small team (Sartography) and is LGPL-3.0: use it unmodified (subclass or upstream rather than patch), and have whoever owns licensing confirm that per-client deployments we host fit LGPL. Escape hatch: BPMN is a standard, so definitions are portable to another engine; running *instances* are not, which is why the event table matters.
3. **ZEN Python SDK maturity.** Native extension, newly versioned, PyPI metadata blank on license (the repo says MIT), trace and async behaviour undocumented on the PyPI page. The spike must prove: a DB-backed loader, trace capture, error behaviour, memory growth under repeated evaluation, and that a function-node-free graph works. If trace is unavailable, the decision event still records input, output and version, which is the reproducibility that matters; the trace is bonus evidence.
4. **No in-app authoring in v1.** If QC managers must restructure decisions themselves at launch, A under-delivers (owner question 3). Limits-as-data covers most routine change; structural change goes through jungleSTEM at first.
5. **Cron tick resolution.** One-minute wake-ups for timers and external effects. Fine for the stated workloads; wrong if someone later models a sub-minute SLA in BPMN. The upgrade path (move the tick into the NOTIFY-driven worker) is cheap.
6. **Handler discipline.** At-least-once effects only work if every handler is idempotent. That is a review burden, enforced by a contract test per handler and a code-review rule rather than by the platform.
7. **Pinning cuts both ways.** A defective rule stays in force for already-started runs until someone re-pins. The re-pin must be a first-class, audited, role-gated action with a clear dashboard view of "instances on a superseded decision version".

## 7. Where I part from the research notes (raw material, not design)

- The notes' default (SpiffArena as a service, Huey+Redis, `gorules/zen` as a container, Docker Compose with five services) is a **generic small-business stack**. Agora has an identity master, a per-client Render topology and a "reduce the footprint" rule; five of the notes' six services have no place here.
- The notes put business-rule evaluation inside a Huey task. In Agora a QC decision is part of the advance transaction; it is not an async job.
- The notes say workflow "stores process state in Postgres" and leave it there. For production the state blob is not the record; section 3.7.
- The notes' inbox queries the workflow service for the user's tasks. Here it queries our own `WorkItem` projection by grants.

## 8. UI/UX and owner questions (for Charlie; the committee does not settle these)

I accept "Canopy-style" for the management surfaces: inbox, dashboards, definitions, the needs-attention list, the event timeline. Three things the direction does not yet answer:

1. **The operator surface.** Is the production-floor step-by-step batch execution (weigh, scan a lot, enter a reading, one task at a time, possibly on a tablet or shared terminal, possibly with gloves or a scale feed) meant to use the same Canopy-style look and density? I suspect it needs larger touch targets, a one-task-at-a-time layout and scanner/keyboard-wedge input, which is a different surface from a manager's dashboard. I do not know Eagle Bridges' plant environment. This is an owner question, not a committee one.
2. **The diagram island.** A "where is my batch" BPMN diagram needs a vendored JavaScript viewer (bpmn-js, whose license requires keeping its watermark), the first non-HTMX element on any page. Acceptable, or is a timeline-only instance page (no diagram) the rule?
3. **Authoring ambition.** Who is expected to author definitions at launch: jungleSTEM staff (what A assumes), or the client's QC/ops managers, structurally, in an in-app editor? That is the decisive input to A versus C-style tooling, and a UX choice (a visual editor in Agora, or not).

Also an owner/regulatory question that the engine choice depends on but cannot answer: **what compliance posture does the batch record carry for Eagle Bridges** (cGMP-style review and sign-off, FDA 21 CFR Part 11-style e-signatures, retention period)? My design (append-only event table, step-up on sign-off, pinned versions) is a strong base, but retention length and signature semantics change the spec.

## 9. What the execution spec should contain (if A carries)

1. S0 spike gates (small, before anything is built on it): SpiffWorkflow service-task hook, DB-backed ZEN loader and trace, a serialize/restart/advance test, advance latency on a realistic definition.
2. `apps.rules` and `apps.workflow` skeletons, with import-linter contracts and the handler registry.
3. `WorkflowEvent` (append-only, DB-enforced) and `WorkItem` projection.
4. Publish lint, import page, role `workflow.designer` in `catalog.toml`.
5. The tick command folded into the outbox cron; deploy doc and `render.yaml` change.
6. First real definition end to end: an order workflow (parallel tracks, one timer escalation), then a production run with one QC checkpoint.

VOTE: A
