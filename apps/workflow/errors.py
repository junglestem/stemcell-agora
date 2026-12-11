"""The typed errors of the workflow seam. Callers import them from `apps.workflow.services`, which re-exports this module."""


class WorkflowError(Exception):
    """Base of every error the workflow services raise on purpose. A handler's own exception is NOT wrapped: it propagates as raised."""


class UnknownInstance(WorkflowError, LookupError):
    """No process instance has this id."""


class UnknownDefinition(WorkflowError, LookupError):
    """No published process definition has this key (and version)."""


class InvalidDefinition(WorkflowError, ValueError):
    """The pinned definition's BPMN does not parse under the Spiff parser (it also rejects a service task with no operator)."""


class DuplicateBusinessKey(WorkflowError):
    """An active instance already holds this business key."""


class InvalidPin(WorkflowError, ValueError):
    """A formulation pin whose content hash does not match its spec rows (or that is not plain JSON data): the start is refused."""


class StaleTask(WorkflowError):
    """The task occurrence acted on is not actionable any more: a competing completion won, the task was cancelled, or the instance
    has finished. Nothing was changed."""


class StaleRevision(WorkflowError):
    """The caller's expected revision is behind the instance's. Nothing was changed; reload and decide again."""


class NotCompletable(WorkflowError):
    """The task is READY but is the engine's to run (a service task, gateway, ...), not a person's to complete."""


class IdempotencyConflict(WorkflowError):
    """This idempotency key was already used for a different request. It is not replayed."""


class UndeliverableMessage(WorkflowError):
    """A delivered message that nothing can accept. Nothing is buffered and nothing is dropped silently: the adapter gets this error and
    owns the retry. (SpiffWorkflow itself buffers nothing; E0 finding 4.)"""


class UnknownCorrelation(UndeliverableMessage):
    """No active instance holds this business key (never started, already finished, or a wrong key)."""


class MessageNotExpected(UndeliverableMessage):
    """The instance exists but is not waiting for this message name now: it arrived early (the catch event is not reached yet), it is a
    repeat under a different event id, or the name is wrong."""


class HandlerAlreadyRegistered(WorkflowError):
    """A different function is already registered under this handler name."""


class UnregisteredHandler(WorkflowError, LookupError):
    """A service task names a handler no installed app registered. The task goes to ERROR and the advance rolls back."""
