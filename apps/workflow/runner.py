"""The transactional runner: spec §3 "The advance" (internal; callers use `apps.workflow.services`).

Every state change of a process instance is exactly this transaction, in one `transaction.atomic()` the SERVICE opens:

  1. `lock()`: `select_for_update()` the instance row. The service then checks the caller's expected revision, that the task
     occurrence acted on is still actionable (a competing completion gets `StaleTask`) and the idempotency receipt (a duplicate
     returns the original outcome).
  2. `engine.load()`: deserialize the stored state. The blob embeds the process spec the instance started on, so this is the PINNED
     definition version by construction; `advance` also checks the process id still matches the pinned row.
  3. The service applies the input (completes a user task, sends a message, or nothing for a timer tick) and `advance()` runs engine
     steps under the STEP BUDGET: after N automatic steps it stops, records `next_wake_at = now` and returns, so a long chain never
     holds the row lock for long. The continuation is a Postgres fact (`status = running`, `next_wake_at <= now`), not a queued job:
     whoever drives the runner (E4's Huey worker) finds it with a query and calls `services.tick`.
  4. Serialize back, recompute `next_wake_at` from the engine's pending timers, bump `version`.
  (E3 adds the WorkItem refresh and WorkflowEvent append here; E4 adds Effect rows. All in this same transaction.)
  5. Commit. A process death before commit means nothing happened; after commit, everything did. Nothing is held in memory between
     advances, so a restart is a non-event.

A handler that raises, an unregistered handler name, a refused script, or a non-JSON result propagates out of `advance`, the service's
`atomic()` block rolls the whole advance back (the instance row, the receipt and anything a handler wrote), and the caller sees the
original exception.
"""
from dataclasses import asdict, dataclass
from datetime import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connections
from django.utils import timezone

from . import engine
from .errors import UnknownInstance
from .models import ProcessInstance

# Automatic steps one advance may run. Generous for human-paced processes; a runaway chain is cut here, not at the request timeout.
DEFAULT_STEP_BUDGET = 100


@dataclass(frozen=True)
class AdvanceResult:
    """The outcome of one advance, and what a duplicate request gets back (marked `replayed`)."""

    instance_id: str
    status: str
    revision: int  # the instance's `version` after this advance
    next_wake_at: datetime | None
    steps: int  # automatic tasks run
    budget_reached: bool  # automatic work is still owed; the instance is `running` with `next_wake_at` due now
    replayed: bool = False

    def to_json(self) -> dict:
        data = asdict(self)
        data["next_wake_at"] = self.next_wake_at.isoformat() if self.next_wake_at else None
        return data

    @classmethod
    def from_json(cls, data: dict, *, replayed: bool = False) -> "AdvanceResult":
        wake = datetime.fromisoformat(data["next_wake_at"]) if data["next_wake_at"] else None
        return cls(**{**data, "next_wake_at": wake, "replayed": replayed})


def lock(instance_id) -> ProcessInstance:
    """Lock the instance row for the rest of the transaction (step 1). Blocks while another advance holds it."""
    _require_transaction()
    try:
        return ProcessInstance.objects.select_for_update(of=("self",)).select_related("definition").get(pk=instance_id)
    except (ProcessInstance.DoesNotExist, ValidationError, ValueError, TypeError):  # ValidationError: a malformed uuid
        raise UnknownInstance(f"no process instance {instance_id!r}") from None


def lock_by_business_key(business_key: str) -> ProcessInstance | None:
    """Lock the ACTIVE instance holding this business key (at most one: a partial unique constraint)."""
    _require_transaction()
    return (
        ProcessInstance.objects.select_for_update(of=("self",)).select_related("definition")
        .filter(business_key=business_key, status__in=ProcessInstance.ACTIVE).first()
    )


def advance(instance: ProcessInstance, wf, *, step_budget: int | None = None) -> AdvanceResult:
    """Steps 3-4 on a locked instance whose input has already been applied to `wf`: run engine steps under the budget, serialize,
    recompute `next_wake_at`, bump `version`. The caller's transaction commits it (step 5)."""
    _require_transaction()
    budget = DEFAULT_STEP_BUDGET if step_budget is None else step_budget
    if wf.spec.name != instance.definition.process_id:
        raise RuntimeError(f"instance {instance.id} state is process {wf.spec.name!r}, its pinned definition is {instance.definition.process_id!r}")
    steps, budget_reached = engine.run_engine(wf, budget)
    now = timezone.now()
    if wf.is_completed():
        status, wake = ProcessInstance.COMPLETED, None
    elif budget_reached:
        status, wake = ProcessInstance.RUNNING, now
    else:
        status, wake = ProcessInstance.WAITING, engine.next_wake(wf)
    state = engine.dump(wf)
    # The optimistic revision, defence in depth under the row lock: a concurrent writer would match zero rows.
    changed = ProcessInstance.objects.filter(pk=instance.pk, version=instance.version).update(
        state=state, status=status, next_wake_at=wake, version=instance.version + 1, updated_at=now
    )
    if changed != 1:
        raise RuntimeError(f"instance {instance.id} changed under its lock (revision {instance.version})")
    instance.state, instance.status, instance.next_wake_at = state, status, wake
    instance.version += 1
    instance.updated_at = now
    return AdvanceResult(str(instance.id), status, instance.version, wake, steps, budget_reached)


def _require_transaction() -> None:
    if not connections[settings.AGORA_DB_ALIAS].in_atomic_block:
        raise RuntimeError("the runner must be called inside transaction.atomic(): the advance is one transaction")
