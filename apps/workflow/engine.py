"""SpiffWorkflow 3.2.0 configuration and the plumbing around it (internal: nothing outside apps.workflow imports this).

Every choice here is an E0 finding (issue #15, report of Dec 10, 2026):

  * `SpiffBpmnParser`, never the plain `BpmnParser`: a service task with no `serviceTaskOperator` is rejected at parse (the plain parser
    leaves it hanging in STARTED forever). `add_bpmn_str` gets BYTES, because the XML may carry an encoding declaration.
  * `PythonScriptEngine.call_service` is ALWAYS overridden: the stock one has an undefined name in its `except` path and masks every
    failure as `NameError: script`. Ours returns the handler's result as a JSON string, which 3.2.0 stores via `json.loads` into the
    result variable. A handler's own exception propagates unchanged.
  * The script environment's `execute` raises: `spiffworkflow:preScript` / `postScript` (valid on any Spiff task) and script tasks run
    arbitrary Python and are refused at runtime. (Publish-lint rejection lands in E5.) Expressions (gateway conditions, service-task
    parameter values, timer durations) are still `eval`'d by the engine: authorship is jungleSTEM-only and E5's lint restricts them.
  * No native step budget: raising from `will_complete_task` BEFORE `task.run()` leaves the task READY and consistent.
  * A fired timer's tasks only become READY at the end of `do_engine_steps`, so the runner loops until no non-manual READY task remains.
  * Timers read the wall clock (`datetime.now(timezone.utc)` inside SpiffWorkflow), and their due time is readable from
    `waiting_events()`, which is how `next_wake_at` is computed. Tests patch the clock at `SpiffWorkflow.bpmn.specs.event_definitions.timer`.
"""
import copy
import json
import uuid
from datetime import datetime

from SpiffWorkflow.bpmn import BpmnEvent, BpmnWorkflow
from SpiffWorkflow.exceptions import TaskNotFoundException
from SpiffWorkflow.bpmn.script_engine import PythonScriptEngine, TaskDataEnvironment
from SpiffWorkflow.bpmn.serializer import BpmnWorkflowSerializer
from SpiffWorkflow.bpmn.specs.event_definitions.timer import TimerEventDefinition
from SpiffWorkflow.bpmn.specs.mixins.events.event_types import CatchingEvent
from SpiffWorkflow.spiff.parser.process import VALIDATOR, SpiffBpmnParser
from SpiffWorkflow.spiff.serializer.config import SPIFF_CONFIG
from SpiffWorkflow.spiff.specs.event_definitions import MessageEventDefinition
from SpiffWorkflow.util.task import TaskState

from . import handlers


class ScriptsDisabled(PermissionError):
    """A script (preScript, postScript, script task) tried to run. They are not part of the allowed BPMN subset."""


class NoScriptEnvironment(TaskDataEnvironment):
    def execute(self, script, context, external_context=None):
        raise ScriptsDisabled("script execution is disabled in Agora workflows")


class AgoraScriptEngine(PythonScriptEngine):
    """Routes service tasks to the handler registry. `base` is the per-advance `HandlerContext` fields (no task yet)."""

    def __init__(self, instance):
        super().__init__(environment=NoScriptEnvironment())
        self.instance = instance

    def call_service(self, task, operation_name, operation_params):
        fn = handlers.resolve(operation_name)
        ctx = handlers.HandlerContext(
            instance_id=str(self.instance.id),
            business_key=self.instance.business_key,
            org_node_id=str(self.instance.org_node_id),
            task_id=str(task.id),
            task_name=task.task_spec.name,
            pins=copy.deepcopy(self.instance.pins),
            formulation_pin=copy.deepcopy(self.instance.formulation_pin),
        )
        params = {name: copy.deepcopy(param["value"]) for name, param in operation_params.items()}
        # 3.2.0 does json.loads(result) into the result variable, so the contract is a JSON *string*.
        return json.dumps(fn(ctx, **params))


_serializer = None


def serializer() -> BpmnWorkflowSerializer:
    global _serializer
    if _serializer is None:
        _serializer = BpmnWorkflowSerializer(registry=BpmnWorkflowSerializer.configure(SPIFF_CONFIG))
    return _serializer


def new_workflow(bpmn_xml: str, process_id: str, instance) -> BpmnWorkflow:
    parser = SpiffBpmnParser(validator=VALIDATOR)
    parser.add_bpmn_str(bpmn_xml.encode("utf-8"))  # bytes: str with an XML declaration is rejected by lxml
    spec = parser.get_spec(process_id)
    return BpmnWorkflow(spec, parser.get_subprocess_specs(process_id), script_engine=AgoraScriptEngine(instance))


def dump(wf: BpmnWorkflow) -> str:
    return serializer().serialize_json(wf)


def load(state: str, instance) -> BpmnWorkflow:
    """Deserialize a stored blob; the script engine is not serialized, so it is attached here."""
    wf = serializer().deserialize_json(state)
    wf.script_engine = AgoraScriptEngine(instance)
    return wf


class StepBudgetReached(Exception):
    """Raised from `will_complete_task` to stop before the next automatic task runs."""


def run_engine(wf: BpmnWorkflow, budget: int) -> tuple[int, bool]:
    """Run automatic tasks until none is left or `budget` have run. Returns (steps run, budget reached with work still owed).

    Reaching the budget is exact: the callback raises only when it is about to run the (budget+1)th task, so work is owed."""
    steps = 0

    def will_complete(_task):
        nonlocal steps
        if steps >= budget:
            raise StepBudgetReached
        steps += 1

    try:
        while True:
            before = steps
            wf.do_engine_steps(will_complete_task=will_complete)
            # a timer that fired during that pass has its tasks READY only now: go round again
            if steps == before and not _automatic_ready(wf):
                break
    except StepBudgetReached:
        return steps, True
    return steps, False


def _automatic_ready(wf: BpmnWorkflow) -> list:
    return [t for t in wf.get_tasks(state=TaskState.READY) if not t.task_spec.manual]


def next_wake(wf: BpmnWorkflow) -> datetime | None:
    """The earliest due time among the timers the instance is waiting on, from `waiting_events()` (the due time is an ISO string)."""
    due = [
        TimerEventDefinition.get_datetime(ev.value)
        for ev in wf.waiting_events()
        if ev.event_type.endswith("TimerEventDefinition") and isinstance(ev.value, str)
    ]
    return min(due) if due else None


def waiting_for_message(wf: BpmnWorkflow, name: str) -> bool:
    return any(ev.event_type.endswith("MessageEventDefinition") and ev.name == name for ev in wf.waiting_events())


def _message_catchers(wf: BpmnWorkflow, name: str) -> dict:
    """The tasks waiting on message `name` that have not yet fired, keyed by task id."""
    return {
        t.id: t
        for t in wf.get_tasks(state=TaskState.WAITING)
        if isinstance(t.task_spec, CatchingEvent)
        and isinstance(t.task_spec.event_definition, MessageEventDefinition)
        and t.task_spec.event_definition.name == name
        and not t.task_spec.event_definition.has_fired(t)
    }


def send_message(wf: BpmnWorkflow, name: str, payload: dict) -> None:
    """Hand the message to the engine, then merge `payload` into the data of each task that caught it (before the engine steps run).

    SpiffWorkflow 3.2.0 only copies a payload into task data when the message declares `spiffworkflow:messageVariable` (nested under
    that name, which still happens if a definition sets it); the §3 subset does not require it, so the service contract is this merge,
    the same way `complete` applies form data before `task.run()`."""
    candidates = _message_catchers(wf, name)
    wf.send_event(BpmnEvent(MessageEventDefinition(name), payload=payload))
    for task in candidates.values():
        if task.task_spec.event_definition.has_fired(task):
            task.data.update(copy.deepcopy(payload))


def ready_manual_tasks(wf: BpmnWorkflow) -> list:
    return [t for t in wf.get_tasks(state=TaskState.READY) if t.task_spec.manual]


def find_task(wf: BpmnWorkflow, task_id: str):
    """The task occurrence with this id (also inside a sub-process), or None. Ids are the engine's UUIDs, unique per occurrence."""
    try:
        return wf.get_task_from_id(uuid.UUID(task_id))
    except (ValueError, TaskNotFoundException):
        return None
