# The workflow app (`apps.workflow`)

Engines step E2 (issue #86); the design is [the execution spec](planning/engines-execution-spec.md) §3, which the E0 spike findings (#15) amend. SpiffWorkflow 3.2.0 is embedded as a library: there is no engine process, and an instance's whole durable state is Postgres rows. A kernel-only stack omits `apps.workflow` from `INSTALLED_APPS` and runs unchanged.

## What exists

| piece | where | notes |
| --- | --- | --- |
| `ProcessDefinition` | `models.py` | `key, version, process_id, bpmn_xml, content_hash, form_specs, status, publisher`. Immutable once published, enforced by a database trigger. The XML is text and `content_hash` is the sha256 of the stored bytes (a database CHECK). |
| `ProcessInstance` | `models.py` | Pinned to one definition version at start. `state` (the serialized engine state) is **text, never jsonb / `JSONField`**: the serialization is key-order dependent and `jsonb` silently corrupts it (E0 finding 1). `pins`, `formulation_pin` (written once, never updated), `version` (the optimistic revision), `next_wake_at`, `status`. One active instance per business key. |
| `AdvanceReceipt` | `models.py` | The recorded outcome of an idempotent `complete` / `deliver_message`, written in the advance's transaction. |
| handler registry | `handlers.py` | Domain apps call `services.register_handler(name, fn)` from `AppConfig.ready()`; a service task names the handler. `fn(ctx, **params) -> JSON`. Synchronous, no network I/O. A raising or unregistered handler fails and rolls back the advance. |
| runner | `runner.py`, `engine.py` | The §3 advance: row lock, expected revision, stale-task, idempotency receipt, deserialize, apply input, engine steps under a step budget, serialize, recompute `next_wake_at`, bump `version`, commit. |
| services | `services.py` | The only cross-app surface (`lint-imports`): `start`, `complete`, `deliver_message`, `tick`, `open_tasks`, `register_handler`, the typed errors. |

Not here yet: the `WorkItem` projection and `WorkflowEvent` (E3), the `Effect` table, drain and Huey worker (E4), lint, publish and re-pin (E5), admin surfaces (E6). `apps.rules` is E1; `start` takes the decision `pins` as the caller resolved them.

## Semantics worth knowing

- **Advance.** One `transaction.atomic()` per call. A restart before commit leaves nothing; after commit the next call deserializes from the row and carries on. Nothing is held in memory between advances.
- **`complete(instance, task_id, data, idempotency_key=, expected_revision=)`.** A repeat of the key returns the original outcome (`replayed=True`). Otherwise: a task that is no longer READY is `StaleTask` (a competing completion lost); an `expected_revision` behind the instance is `StaleRevision`; an engine-run task is `NotCompletable`. The same key used for a different request is `IdempotencyConflict`.
- **`deliver_message(correlation_key, name, payload, event_id)`.** Correlates on the business key of the active instance. Idempotent on `event_id`. `payload` is merged into the data of the catching task before the engine steps run (SpiffWorkflow alone copies it only when the message sets `spiffworkflow:messageVariable`, which the §3 subset does not require; a definition that sets it still gets Spiff's nested variable as well). A message nothing can accept is an explicit error, never dropped and never buffered: `UnknownCorrelation` (no active instance has the key) or `MessageNotExpected` (not waiting for that name: early, wrong name, or already consumed). The adapter owns the retry.
- **Step budget and timers.** After N automatic steps (default 100) an advance stops, sets `status = running` and `next_wake_at = now`; whoever drives the runner (E4's Huey worker, an operator) finds `next_wake_at <= now` and calls `tick(instance_id)`. A due timer fires on a `tick`; `next_wake_at` is the earliest pending timer. The core builds no scheduler assumption.
- **Scripts.** `preScript`, `postScript` and script tasks are refused at runtime. Service tasks are the way BPMN reaches code.

## Tests

`apps/workflow/tests/`: definitions and immutability, storage type, start and pinning, `complete`, messages, step budget, timers (the clock is patched at `SpiffWorkflow.bpmn.specs.event_definitions.timer`), failing steps, and real-commit transaction tests (restart before and after commit, two connections racing for one task).
