# Engines position — Grok seat

**Seat:** Grok · **Date:** Dec 8, 2026 · **Issue:** [stemcell-agora #15](https://github.com/junglestem/stemcell-agora/issues/15) · **Branch:** `plan/engines-grok`

**Vote: A.** SpiffWorkflow and the ZEN engine both run inside the Agora process. BPMN diagrams and JDM decision documents are versioned rows in Postgres. A web-process restart loses nothing that has committed: the resume cursor and the electronic batch record are rows in Postgres, and external side effects are job rows the existing cron drains. Huey, Redis, and a per-stack ZEN container are refused.

This paper does not reopen the owner rulings. SpiffWorkflow is the workflow engine and GoRules ZEN is the rules/QC engine. The SpiffWorkflow library is embedded in Django. SpiffArena is not a service. An interface in Canopy's style is the UI direction. Per-client full stacks, the modular monolith, `INSTALLED_APPS` as the only presence switch, grants as the only authorization, Agora as the sole identity writer, and the footprint rule are the box the design has to fit.

---

## 1. What the research notes got right

Charlie's Dec 8 notes are right about the division of labor, and wrong about the packaging.

SpiffWorkflow is the conductor. It holds a process instance across hours and days: order of steps, human tasks, parallel tracks, joins, timers. ZEN is the brain. It evaluates one decision document and returns an answer. It has no process state. Spiff's own DMN tables and script tasks are not a rules product. ZEN has no inbox. Using both is the ruling, and it is the right ruling for a BatchMaster replacement: the production run is a long-lived process, and a QC disposition is a versioned decision inside one step of it.

The starter blueprint pasted around that truth is a different product. It stands up SpiffArena's backend and frontend, Redis, Huey, and `gorules/zen` beside Django. The owner has already thrown out SpiffArena. The same footprint rule throws out the rest of that compose file. The notes also treat the ZEN container as if it brought the rule editor with it. It does not. GoRules splits management from execution (their current architecture page): the ZEN engine executes, the open-source Python package is `zen-engine` (MIT, in-process, the host supplies the JSON), and the HTTP sidecar shipped today is the Agent image `gorules/agent`. The editor, the collaboration model, and the release workflow are the BRMS, a separate application with its own Postgres and a license check out to `portal.gorules.io`. Approach C, as written, buys the sidecar and describes the BRMS.

---

## 2. The workload these engines have to run

From [docs/index.md](../index.md) and issue #15, the first consumer is Eagle Bridges.

- A formulation version is immutable once published. A production run pins that version. QC checkpoints evaluate measurements against the pinned spec. The workflow instance's audit trail is the electronic batch record.
- Orders arrive through an adapter. The engines consume the event. They do not call the CRM.
- One process instance per order. Production, shipping, and billing run as parallel tracks and join. Human tasks sit on those tracks. Stale milestones escalate on timers.
- Financials stay in the client's accounting system. The billing track is a handoff, not a ledger.
- A production site is a location type. Workflows attach to the run and the site; they do not grow columns on the location.
- Scale is a process manufacturer: tens of users, runs and orders across shifts, not a message-per-request SaaS. Every extra process is paid once per client stack (ruling 1).

The kernel already supplies the pieces the engine tier has to use rather than replace: named grants resolved downward from an org node (`docs/rbac.md`), a stable `sub` that is never deleted, step-up via `prompt=login` / `max_age`, the append-only audit habit, the transactional outbox, and a one-minute cron. Identity push stays on its own worker (`docs/sync-push.md`). Suite clients never learn about workflow state; the consumer contract is identity only.

---

## 3. Evaluation

### 3.1 Fit with the standing architecture

**A fits.** Two libraries sit behind `apps.rules.services` and `apps.workflow.services`. Product apps (formulation, production, orders) call those functions. A kernel-only stack leaves both apps out of `INSTALLED_APPS`. There is no second user directory, so Spiff never authenticates anyone. The signed-in console user is the actor, and assignment is a catalog role held at the run's org node.

**B fits the Python and breaks the deploy.** Huey would be another `INSTALLED_APPS` entry and a worker process, and Redis would be a service the blueprint currently forbids. `config/test_render_blueprint.py` asserts the blueprint has no Redis. The kernel report already refused Celery and Redis for work that has to survive a restart, and used a Postgres outbox instead. The engine tier has the same survival problem and the same answer.

**C fits the "Spiff is embedded" half and breaks the rest.** A QC release would depend on another process being up, reachable, and loaded with the same decision bytes Postgres already holds. That is a second runtime for data Agora is the system of record for. The identity rule is the analogy: one writer, one store. Formulation versions are that store for specs.

### 3.2 Footprint and per-client cost

| | What each client stack gains | What it costs on every stack |
| --- | --- | --- |
| **A** | `SpiffWorkflow` (pure Python, LGPL-3.0, depends on `lxml`) and `zen-engine` (Rust wheel, MIT) | Nothing beyond the web process and the cron service we already run. One new management command on that cron. |
| **B** | A, plus Huey and Redis | A broker to patch, back up, and secure, and a worker to supervise. Huey's SQLite broker is a second database file next to Postgres, which is a worse outbox. |
| **C** | Spiff as in A, ZEN over HTTP | The Agent container (GoRules' own minimums: Docker, 512MB). The editor people cite as the reason for C is extra again: BRMS, its own Postgres, 1GB, egress to `portal.gorules.io` for licensing. |

Ruling 1 multiplies the row. A library is paid when the image is built. A container is paid in RAM and on-call on every client.

GoRules' own sizing, on the same architecture page, puts same-network Agent latency at 10–20ms and the in-process SDK under 1ms, and it points product teams who already store and version their rules at the standalone engine. Agora is that team. Postgres, formulation versions, and the append-only audit are the storage and the version control.

### 3.3 How a formulation version and a production run actually execute

Publishing a formulation version compiles its spec rows (test, method, min, max, unit, required sample) into one JDM decision table and stores the JSON bytes and their hash on that version. The chemist edits the spec, which is an Agora screen. The chemist does not edit a graph in another product. The page shows the compiled table that will run, so the batch record cites bytes, not a recompile done later from memory.

Starting a run pins three things: the formulation version, the workflow definition version, and the decision hash. A newer spec does not move a run that has started. A newer BPMN does not move it either.

The QC step is a BPMN service task whose name is a handler in product code, `production.qc.evaluate`. The handler calls `apps.rules.services.evaluate` with the pinned bytes and the measurements. ZEN runs in the process. The outputs (`disposition` of pass / fail / hold, the failing tests, the reason) become the task's result data, and an exclusive gateway routes on those fields only. The gateway contains no rule.

The same transaction writes three things: the decision row (inputs, outputs, decision hash, formulation version, actor `sub`, UTC time), the append-only workflow event, and the serialized Spiff state. The decision row is what an auditor reads. The serialized state is the cursor the engine needs in order to resume. Written together, they cannot diverge. Split across an HTTP call, they can.

An order is the same machine one level up. The adapter's ingest transaction calls `apps.workflow.services.start` with the order id as the business key. One instance, one parallel gateway, three tracks, one join. The production track is a call activity on the production definition, so production BPMN can be published on its own cadence and the order skeleton stays put. Both versions are pinned on the instance. The billing track enqueues a handoff job for the accounting system. It does not post a journal entry, and it does not reach out itself during the request.

### 3.4 Failure and recovery

SpiffWorkflow does not keep its own database. The host serializes the workflow (its `BpmnWorkflowSerializer`) onto the instance row after every committed transition. Gunicorn dying mid-request rolls the transaction back. The operator submits again. Anything that committed is still there.

Three clocks, all Postgres:

1. **The request.** Completing a human task, and any ZEN evaluation that happens inside that completion, run in one transaction with `select_for_update` on the instance row. QC is in this clock. It is sub-millisecond work. Putting it on a queue would add a window in which the batch record says nothing and the engine says pass.
2. **The job row.** A service task with a side effect outside the database (mail we already send, a shipping-label request, the accounting handoff) inserts a job row in the same transaction that leaves the task waiting, and performs the effect later. The mail outbox is not that table. `OutboxMessage` is email, scrubs its body, and is the only mail path. Workflow jobs are their own table with the same drain rules: skip-locked, exponential backoff, a bounded attempt count, the row kept after it parks.
3. **The cron.** The existing one-minute cron service also runs `advance_workflows`. It loads instances whose `next_timer_at` is due, and it applies jobs that have succeeded back onto the waiting task. Escalations in the #15 use case are stale milestones, measured in hours and days. A one-minute floor is finer than the business event. The identity push worker does not take this job. That worker holds the signing key and exists so revocations are not stuck behind a minute cron. A wedged QC handler must not sit in that loop.

A handler that keeps raising parks the instance on a human task ("engine fault") after the bounded attempts, with the last error on the event log. The run stays visible. It is not retried forever and it is not dropped.

Concurrent drains take `SKIP LOCKED`, the same way `send_outbox` does. Completing a task that has already moved is a no-op against the serialized state, and the job carries an idempotency key so the external effect is not applied twice.

**B does not improve this.** Redis durability is a second system to configure (AOF, the worker, restarts) in order to regain the property the database already has. A lost Redis loses jobs. A lost Postgres is a restore we already drill. Huey is the research notes' answer to "Django has no background tasks." Agora has background tasks: the outbox and the cron.

**C makes the QC commit a saga.** The container can accept the evaluation and the web process can die before the serialize, or the reverse. Recovery is then a reconciliation job between two stores, which is the failure mode A is built to avoid. Version drift is the quiet form of the same bug: the container's loaded release is "current," and the run's formulation version is not.

### 3.5 What the task UI needs

I agree with the owner's UI direction. Canopy's style, on this codebase, means the console we have: server-rendered templates, HTMX partials, a control the viewer may not use left off the page rather than greyed out (`apps/console`).

The engine UI is three surfaces in that console, and no fourth application.

- **Work waiting.** The inbox is the queue half of the "work waiting" substrate the kernel report already named. A row is a ready user task whose candidate role the current user holds at the run's org node, expanded by the existing resolver. Spiff's lane or candidate group stores a catalog role key (`production.operator`, `production.qc`). It does not store a Spiff user, and we do not add one.
- **The task.** The form is rendered from a field schema shipped with the definition version (data, next to the BPMN). HTMX posts the completion. The service re-checks the grant before it writes. Release signatures that need a fresh login use the step-up K1 already honors. The event stores `sub`, and ruling 6 applies: the user is deactivated, never deleted, and the name on the record stays.
- **The run.** Status of each parallel track, the pinned formulation version, and the decision rows in order. That page is the electronic batch record. It reads the event log and the decision rows. It does not pretty-print the serializer blob.

v1 ships those surfaces with definitions and form schemas that jungleSTEM publishes as data. It does not ship a BPMN modeler, a React JDM editor, or the GoRules BRMS. Spec rows on the formulation version are the authoring surface chemists actually need; the compiler turns them into the JDM the engine runs.

---

## 4. The shape of A, so "minimal" is not read as "only in the request"

A, in the brief, already includes the outbox and cron. This section writes that down so a later spec does not "simplify" it into work done only inside Gunicorn, and does not treat a missing queue as a reason to reopen B.

**Apps.** `apps.rules` stores decision versions and exposes `evaluate`. `apps.workflow` stores definition versions and instances, serializes Spiff, exposes `start` and `complete`, registers handlers, and owns `advance_workflows`. Formulation, production, and orders call those services and register handlers. They do not import each other's models. A cross-app call is a function in `services.py`. No DRF consumer appears for this.

**Publish-time allow-list.** A definition is rejected at publish if it uses anything outside this set: start and end, user task, service task, exclusive gateway, parallel gateway, timer intermediate or boundary event, call activity. Script tasks are refused. Spiff DMN is refused. A service-task name that is not in the handler registry is refused. That is what "per-client variation is data" means. A script task is client-named code with the filename `diagram.bpmn`.

**Handlers** are functions in product apps, registered under a stable name. The registry is assembled from installed apps. A client does not add a handler by configuring a string of Python.

**Timers** denormalize `next_timer_at` onto the instance at every save, so the cron does not deserialize every open run to find one that is due.

**Messages.** v1 has no BPMN message bus. Ingest starts a workflow by calling `start`. Escalation is a timer. Correlation can be designed when a real second message source exists.

**Identity.** Nothing in this tier writes a user, a grant, or a password, and nothing in it is pushed on the identity feed.

I do not propose a variant D. The brief's A is the right approach once the runner, the pin, and the bans above are part of it.

---

## 5. Risks in this pick

These are the costs of A. They are not reasons to switch.

1. **We build the runner and the inbox.** That is the work SpiffArena would have bundled, and it is the work the owner already chose when he rejected the service. The closed BPMN subset in §4 is what keeps that work finite. Spiff's BPMN coverage beyond the allow-list is not a promise.
2. **Serializer compatibility.** A Spiff upgrade can refuse to load a blob written by the previous version. Pin the dependency. An upgrade is a migration that loads a fixture of real serialized instances, not a casual bump. Ship Spiff unmodified from the package index (LGPL-3.0). Do not vendor it and do not fork it. `zen-engine` is MIT; the risk there is the native wheel matching the image architecture, which the execution spec proves in CI before the app is installable.
3. **The cron is coarse and single-threaded.** It is enough for shift-scale timers and a handful of external handoffs. If a later client outgrows it, the next step is a second process running the same `advance_workflows` command against the same Postgres table. That is still A. Redis is not the upgrade path.
4. **The compiler can lie.** If spec rows compile to JDM that is not the table the chemist was shown, the batch record is wrong while looking precise. Store the compiled bytes on the version, render those bytes on the version page, and evaluate the stored bytes. Never recompile at QC time.
5. **A handler with an external effect that is not idempotent will double-apply** the moment someone calls it inside the request "just this once." The execution spec should make the job-row path the only path for effects that leave Postgres, and a test should fail a service task that touches the network on the request clock.
6. **Parking is a human process.** A run that parks on engine fault needs an operator and a way to retry after the handler is fixed. The row and the log have to make the failure obvious on the run page. A silent backoff loop would hide a stuck batch.

---

## 6. UI direction

I do not disagree with a Canopy-style interface. Section 3.5 is that interface, built as console surfaces.

**Owner question, only if the sentence above is the wrong reading of "like Canopy."** This paper does not put the GoRules BRMS, the open-source JDM React editor, or a BPMN modeler on the client stack. If the intended interface was a third-party visual rule studio, that is a UI overruling for Charlie, and the committee should not vote on it. It would not change my engine vote. A studio, if he later wants one, would publish JDM bytes into an Agora formulation version. ZEN would still evaluate those bytes in-process. Buying the HTTP sidecar in order to obtain an editor is the mistake in C: the sidecar is not the editor, and the editor is not the runtime.

---

VOTE: A
