"""The workflow seam: the ONLY surface other apps call (`apps.workflow.services`, enforced by lint-imports).

  start            begin a process on a published definition, pinned to that version (and to the caller's decision pins and
                   formulation pin), and run it to its first rest point
  complete         a person completes a user task
  deliver_message  an adapter delivers an external event to the instance holding a business key
  tick             advance with no input: fire due timers and run budgeted continuations. The entry point any driver calls (E4's
                   Huey worker; an operator in a shell). The core assumes no scheduler.
  open_tasks       the user tasks an instance is waiting on (E3's WorkItem projection replaces this read)
  published_runbooks  the latest published version of each process, as steps for the runbooks page
  register_handler a domain app names a function a BPMN service task may call (from its AppConfig.ready())

Every state-changing call is one transaction (runner.py, spec §3). `complete` and `deliver_message` are idempotent: a repeat of the
same key returns the ORIGINAL outcome (`replayed=True`) and acts on nothing. Choices the E0 findings leave to us:

  * complete:  checks run in this order: idempotency receipt, task still actionable (`StaleTask`: a competing completion lost), expected
               revision if the caller passed one (`StaleRevision`). Nothing is changed on any refusal.
  * deliver_message: SpiffWorkflow buffers nothing and raises for early, unknown and duplicate messages, so the semantics are ours.
               A duplicate `event_id` returns the original outcome. A message nothing can accept is an explicit, typed error and is
               never dropped silently: `UnknownCorrelation` (no active instance holds the key) or `MessageNotExpected` (the
               instance is not waiting for that name yet: early, wrong name, or a repeat under another event id). The adapter owns
               the retry; nothing is buffered here.
  * One ACTIVE instance per business key (a partial unique constraint): that is what makes the key a correlation key.
"""
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from lxml import etree
from SpiffWorkflow.exceptions import SpiffWorkflowException, WorkflowException
from SpiffWorkflow.util.task import TaskState

from apps.core.guides import steps_from_bpmn

from . import engine, handlers, runner
from .errors import (  # noqa: F401  (the errors are part of the seam: callers import them from here)
    DuplicateBusinessKey, HandlerAlreadyRegistered, IdempotencyConflict, InvalidDefinition, InvalidPin, MessageNotExpected, NotCompletable,
    StaleRevision, StaleTask, UndeliverableMessage, UnknownCorrelation, UnknownDefinition, UnknownInstance, UnregisteredHandler, WorkflowError,
)
from .handlers import HandlerContext  # noqa: F401
from .models import AdvanceReceipt, ProcessDefinition, ProcessInstance
from .runner import AdvanceResult  # noqa: F401

COMPLETE, MESSAGE = "complete", "message"


@dataclass(frozen=True)
class OpenTask:
    task_id: str  # pass to `complete`
    task_name: str  # the BPMN id of the user task
    title: str  # its BPMN name, or the id when unnamed


def register_handler(name: str, fn: Callable[..., Any]) -> None:
    """Name a function a service task may call: `fn(ctx: HandlerContext, **params) -> JSON-serializable`. Call it from your app's
    `AppConfig.ready()`. Registering the same function twice is a no-op; a different function under a taken name raises
    `HandlerAlreadyRegistered`. See handlers.py for the contract (synchronous, no network I/O)."""
    handlers.register(name, fn)


def formulation_content_hash(spec_rows: list) -> str:
    """The content hash a formulation pin must carry: sha256 over the canonical JSON of its `spec_rows` (keys sorted, no
    whitespace, UTF-8). `start` recomputes it and refuses a pin whose hash does not match."""
    try:
        canonical = json.dumps(spec_rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except TypeError as exc:
        raise InvalidPin(f"spec_rows must be plain JSON data: {exc}") from None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def start(
    definition_key: str, business_key: str, org_node_id, *, version: int | None = None, data: dict | None = None,
    pins: dict | None = None, formulation_pin: dict | None = None, step_budget: int | None = None,
) -> AdvanceResult:
    """Start a process. `version=None` takes the highest PUBLISHED version of `definition_key`; a given version must be published.
    The instance is pinned to it for life. `org_node_id` is the site. `data` seeds the engine variables. `pins` maps decision key ->
    the published version this run evaluates (the caller resolves them through apps.rules.services; the map is stored as given).
    `formulation_pin` (key, version, content_hash, scale, spec_rows) is stored once and never updated; `start` refuses it when its
    hash does not match its rows. Raises UnknownDefinition, InvalidDefinition, DuplicateBusinessKey, InvalidPin."""
    if not isinstance(business_key, str) or not business_key.strip():
        raise ValueError("a process needs a business key")
    pins = _validated_pins(pins)
    formulation_pin = _validated_formulation_pin(formulation_pin)
    definition = _published_definition(definition_key, version)
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        instance = ProcessInstance(
            definition=definition, business_key=business_key, org_node_id=org_node_id, state="", pins=pins, formulation_pin=formulation_pin,
        )
        _insert(instance)
        try:
            wf = engine.new_workflow(definition.bpmn_xml, definition.process_id, instance)
        except (SpiffWorkflowException, etree.XMLSyntaxError) as exc:
            raise InvalidDefinition(f"{definition} does not parse: {exc}") from exc
        if data:
            wf.get_tasks(spec_name="Start")[0].data.update(data)
        return runner.advance(instance, wf, step_budget=step_budget)


def complete(
    instance_id, task_id: str, data: dict | None = None, *, idempotency_key: str, expected_revision: int | None = None,
    step_budget: int | None = None,
) -> AdvanceResult:
    """Complete the user task occurrence `task_id` with form `data`, then advance. A repeat of `idempotency_key` returns the original
    outcome. Raises StaleTask (not actionable any more), StaleRevision (expected_revision is behind), NotCompletable (an engine
    task), IdempotencyConflict (the key was used for a different request), UnknownInstance."""
    data = _plain_dict(data, "data")
    request_hash = _fingerprint(COMPLETE, str(instance_id), task_id, data)
    if (replay := _replay(COMPLETE, idempotency_key, request_hash)) is not None:
        return replay
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        instance = runner.lock(instance_id)
        if (replay := _replay(COMPLETE, idempotency_key, request_hash)) is not None:  # a concurrent duplicate won the lock first
            return replay
        if instance.status not in ProcessInstance.ACTIVE:
            raise StaleTask(f"instance {instance.id} is {instance.status}")
        wf = engine.load(instance.state, instance)
        task = engine.find_task(wf, task_id)
        if task is None or task.state != TaskState.READY:
            raise StaleTask(f"task {task_id} is no longer actionable on instance {instance.id}")
        if not task.task_spec.manual:
            raise NotCompletable(f"task {task_id} ({task.task_spec.name}) is run by the engine, not completed by a person")
        if expected_revision is not None and expected_revision != instance.version:
            raise StaleRevision(f"expected revision {expected_revision}, instance {instance.id} is at {instance.version}")
        task.data.update(data)
        task.run()
        result = runner.advance(instance, wf, step_budget=step_budget)
        _record(COMPLETE, idempotency_key, instance, request_hash, result)
        return result


def deliver_message(correlation_key: str, name: str, payload: dict | None, event_id: str, *, step_budget: int | None = None) -> AdvanceResult:
    """Deliver the external event `name` (the BPMN message name) to the active instance whose business key is `correlation_key`, with
    `payload` merged into the catching task's data. Idempotent on `event_id`: a repeat returns the original outcome. Raises
    UnknownCorrelation / MessageNotExpected (both UndeliverableMessage) when nothing can accept it; nothing is buffered or dropped."""
    payload = _plain_dict(payload, "payload")
    request_hash = _fingerprint(MESSAGE, correlation_key, name, payload)
    if (replay := _replay(MESSAGE, event_id, request_hash)) is not None:
        return replay
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        instance = runner.lock_by_business_key(correlation_key)
        if instance is None:
            # The first delivery may have finished the process between the replay check above and this lookup: the receipt answers.
            if (replay := _replay(MESSAGE, event_id, request_hash)) is not None:
                return replay
            raise UnknownCorrelation(f"no active process instance has business key {correlation_key!r}")
        if (replay := _replay(MESSAGE, event_id, request_hash)) is not None:
            return replay
        wf = engine.load(instance.state, instance)
        if not engine.waiting_for_message(wf, name):
            raise MessageNotExpected(f"instance {instance.id} ({correlation_key!r}) is not waiting for message {name!r}")
        try:
            engine.send_message(wf, name, payload)
        except WorkflowException as exc:  # lost a race with the engine's own view of "waiting"
            raise MessageNotExpected(f"instance {instance.id} did not accept message {name!r}: {exc}") from exc
        result = runner.advance(instance, wf, step_budget=step_budget)
        _record(MESSAGE, event_id, instance, request_hash, result)
        return result


def tick(instance_id, *, step_budget: int | None = None) -> AdvanceResult:
    """Advance with no input: fire timers that are due and run budgeted continuations. The driver's entry point (find due work with
    `next_wake_at <= now`, then call this per instance). A finished or cancelled instance is returned unchanged."""
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        instance = runner.lock(instance_id)
        if instance.status not in ProcessInstance.ACTIVE:
            return AdvanceResult(str(instance.id), instance.status, instance.version, instance.next_wake_at, 0, False)
        wf = engine.load(instance.state, instance)
        return runner.advance(instance, wf, step_budget=step_budget)


def open_tasks(instance_id) -> list[OpenTask]:
    """The user tasks this instance is waiting on right now (a read; takes no lock)."""
    try:
        instance = ProcessInstance.objects.select_related("definition").get(pk=instance_id)
    except (ProcessInstance.DoesNotExist, ValueError, TypeError):
        raise UnknownInstance(f"no process instance {instance_id!r}") from None
    if instance.status not in ProcessInstance.ACTIVE:
        return []
    wf = engine.load(instance.state, instance)
    return [OpenTask(str(t.id), t.task_spec.name, t.task_spec.bpmn_name or t.task_spec.name) for t in engine.ready_manual_tasks(wf)]


def published_runbooks() -> list[dict]:
    """The latest published version of each process, read when the runbooks page renders. Nothing is stored."""
    latest = {}
    published = ProcessDefinition.objects.filter(status=ProcessDefinition.PUBLISHED).order_by("key", "-version")
    for row in published:
        latest.setdefault(row.key, row)
    books = []
    for key in sorted(latest):
        row = latest[key]
        books.append({
            "key": row.key,
            "version": row.version,
            "process_id": row.process_id,
            "steps": steps_from_bpmn(row.bpmn_xml),
            "readable": bool(row.bpmn_xml.strip()),
        })
    return books


# -- internals -------------------------------------------------------------------------------------------------------------------


def _published_definition(key: str, version: int | None) -> ProcessDefinition:
    qs = ProcessDefinition.objects.filter(key=key, status=ProcessDefinition.PUBLISHED)
    definition = (qs.filter(version=version) if version is not None else qs).order_by("-version").first()
    if definition is None:
        which = f"{key} v{version}" if version is not None else key
        raise UnknownDefinition(f"no published process definition {which}")
    return definition


def _insert(instance: ProcessInstance) -> None:
    try:
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):  # a savepoint, so a unique violation does not poison the caller's transaction
            instance.save(force_insert=True)
    except IntegrityError:
        if ProcessInstance.objects.filter(business_key=instance.business_key, status__in=ProcessInstance.ACTIVE).exists():
            raise DuplicateBusinessKey(f"an active process instance already holds business key {instance.business_key!r}") from None
        raise


def _validated_pins(pins: dict | None) -> dict:
    pins = {} if pins is None else pins
    if not isinstance(pins, dict) or not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in pins.items()):
        raise InvalidPin("pins must map a decision key to an integer version")
    return dict(pins)


FORMULATION_PIN_FIELDS = {"key", "version", "content_hash", "scale", "spec_rows"}


def _validated_formulation_pin(pin: dict | None) -> dict | None:
    if pin is None:
        return None
    if not isinstance(pin, dict) or set(pin) != FORMULATION_PIN_FIELDS:
        raise InvalidPin(f"a formulation pin has exactly these fields: {sorted(FORMULATION_PIN_FIELDS)}")
    scale = pin["scale"]
    if not isinstance(scale, dict) or set(scale) != {"quantity", "unit"}:
        raise InvalidPin("scale is {quantity, unit}")
    if not isinstance(pin["spec_rows"], list):
        raise InvalidPin("spec_rows must be a list")
    if pin["content_hash"] != formulation_content_hash(pin["spec_rows"]):
        raise InvalidPin("the formulation pin's content_hash does not match its spec_rows")
    try:
        json.dumps(pin)
    except TypeError as exc:
        raise InvalidPin(f"a formulation pin must be plain JSON data: {exc}") from None
    return json.loads(json.dumps(pin))


def _plain_dict(value: dict | None, what: str) -> dict:
    value = {} if value is None else value
    if not isinstance(value, dict):
        raise TypeError(f"{what} must be a dict")
    return value


def _fingerprint(*parts) -> str:
    try:
        canonical = json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except TypeError as exc:
        raise ValueError(f"the request must be plain JSON data: {exc}") from None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _replay(scope: str, key: str, request_hash: str) -> AdvanceResult | None:
    if not isinstance(key, str) or not key.strip():
        raise ValueError("an idempotency key / event id is required")
    receipt = AdvanceReceipt.objects.filter(scope=scope, key=key).first()
    if receipt is None:
        return None
    if receipt.request_hash != request_hash:
        raise IdempotencyConflict(f"{scope} key {key!r} was already used for a different request")
    return AdvanceResult.from_json(receipt.outcome, replayed=True)


def _record(scope: str, key: str, instance: ProcessInstance, request_hash: str, result: AdvanceResult) -> None:
    try:
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):
            AdvanceReceipt.objects.create(scope=scope, key=key, instance=instance, request_hash=request_hash, outcome=result.to_json())
    except IntegrityError:  # the same key committed first through another instance's lock
        raise IdempotencyConflict(f"{scope} key {key!r} was already used for a different request") from None
