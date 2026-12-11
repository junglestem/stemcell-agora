"""The handler registry (spec §2, §3). A domain app registers named handlers from its `AppConfig.ready()` through
`apps.workflow.services.register_handler(name, fn)`; the dependency points from the domain app to the engine, never back, and this
module imports no domain app.

A handler is `fn(ctx: HandlerContext, **params) -> JSON-serializable`. The BPMN service task names it with
`<spiffworkflow:serviceTaskOperator id="<name>" resultVariable="x">` and declares `params`; the returned value is stored (as JSON)
in the task's result variable. It runs INSIDE the advance transaction, so it does no network I/O and is fast (spec §3, synchronous
handler rule): ZEN evaluation and database work through other apps' services qualify; anything external becomes an Effect row (E4).
A handler that raises, or a name nobody registered, fails the advance and rolls it back. Nothing here swallows an error.
"""
import threading
from dataclasses import dataclass
from typing import Any, Callable

from .errors import HandlerAlreadyRegistered, UnregisteredHandler

_lock = threading.Lock()
_handlers: dict[str, Callable[..., Any]] = {}


@dataclass(frozen=True)
class HandlerContext:
    """What a handler may know about the call. Copies, not live engine objects: a handler cannot reach into engine state."""

    instance_id: str
    business_key: str
    org_node_id: str
    task_id: str  # the engine's id of this task occurrence
    task_name: str  # the BPMN id of the service task
    pins: dict
    formulation_pin: dict | None


def register(name: str, fn: Callable[..., Any]) -> None:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("a handler needs a non-empty name")
    if not callable(fn):
        raise TypeError("a handler must be callable")
    with _lock:
        current = _handlers.get(name)
        if current is not None and current is not fn:
            raise HandlerAlreadyRegistered(f"handler {name!r} is already registered to a different function")
        _handlers[name] = fn  # re-registering the same function (ready() running twice) is a no-op


def resolve(name: str) -> Callable[..., Any]:
    try:
        return _handlers[name]
    except KeyError:
        raise UnregisteredHandler(f"no handler is registered as {name!r}") from None


def registered() -> list[str]:
    return sorted(_handlers)


def unregister(name: str) -> None:
    """Test support: take a handler out again."""
    with _lock:
        _handlers.pop(name, None)
