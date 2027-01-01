"""Process-wide outbound budget and per-host connection shaping.

One gate is shared by every poll in the collector process. A poll binds its
integration for the call. ``Http.request`` and the websites probe claim through
that binding. A poller test that never binds a scope is not limited.

Each claim spends one unit of the integration's rolling window, then claims the
destination host. Calls to one resolved host run one at a time, and each
connection starts at least ``host_interval`` seconds after the previous start.
Calls to different hosts do not wait on each other. A retry is another claim.
"""
import contextvars
import socket
import threading
import time
from collections import deque
from contextlib import contextmanager
from urllib.parse import urlsplit

from apps.commondata.collector.errors import BudgetExhausted

WINDOW_SECONDS = 60.0
DEFAULT_BUDGET = 60
DEFAULT_HOST_INTERVAL = 1.0

_scope = contextvars.ContextVar("collector_budget_scope", default=None)
_records = contextvars.ContextVar("collector_budget_records", default=None)
_learned_secrets = contextvars.ContextVar("collector_budget_secrets", default=None)
_gate = None


def _resolve(hostname):
    infos = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


class _Lane:
    def __init__(self):
        self.lock = threading.Lock()
        self.next_start = 0.0


class RequestBudget:
    """The in-process window and the host lanes. Tests pass the clock and the sleep."""

    def __init__(self, *, clock=None, sleep=None, resolver=None, host_interval=DEFAULT_HOST_INTERVAL,
                 window=WINDOW_SECONDS):
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.resolver = resolver or _resolve
        self.host_interval = float(host_interval)
        self.window = float(window)
        self._lock = threading.Lock()
        self._windows = {}
        self._hosts = {}

    def clear(self):
        with self._lock:
            self._windows.clear()
            self._hosts.clear()

    def bind(self, integration, budget):
        try:
            limit = int(budget)
        except (TypeError, ValueError):
            limit = DEFAULT_BUDGET
        if limit < 1:
            limit = DEFAULT_BUDGET
        return _scope.set(_Scope(self, str(integration), limit))

    def unbind(self, token):
        _scope.reset(token)

    def spend(self, integration, budget):
        """Take one unit of this integration's rolling window, or refuse."""
        now = self.clock()
        with self._lock:
            window = self._windows.setdefault(integration, deque())
            cutoff = now - self.window
            while window and window[0] <= cutoff:
                window.popleft()
            if len(window) >= budget:
                raise BudgetExhausted(integration)
            window.append(now)

    def host_key(self, hostname):
        """The resolved address set, or the name when it does not resolve."""
        host = (hostname or "").lower().rstrip(".")
        if not host:
            return ("name", "")
        try:
            addresses = self.resolver(host)
        except Exception:
            return ("name", host)
        found = tuple(sorted({str(item) for item in addresses if item}))
        if not found:
            return ("name", host)
        return ("ip", found)

    def lane_for(self, hostname):
        key = self.host_key(hostname)
        with self._lock:
            lane = self._hosts.get(key)
            if lane is None:
                lane = _Lane()
                self._hosts[key] = lane
            return lane


class _Scope:
    def __init__(self, gate, integration, budget):
        self.gate = gate
        self.integration = integration
        self.budget = budget

    @contextmanager
    def claim(self, url):
        # The budget is spent before the host lock, so a full window does not
        # occupy the destination while it waits.
        self.gate.spend(self.integration, self.budget)
        lane = self.gate.lane_for(_hostname(url))
        lane.lock.acquire()
        try:
            now = self.gate.clock()
            wait = lane.next_start - now
            if wait > 0:
                self.gate.sleep(wait)
                now = self.gate.clock()
            lane.next_start = now + self.gate.host_interval
            yield
        finally:
            lane.lock.release()


def get_gate():
    global _gate
    if _gate is None:
        _gate = RequestBudget()
    return _gate


def reset_request_budget():
    """Drop the process window. Tests call this so one run does not spend the next run's budget.

    The host gap is also cleared. A real one-second sleep between every test
    request would stall the suite. Shaping tests build their own gate.
    """
    gate = get_gate()
    gate.clear()
    gate.host_interval = 0.0


@contextmanager
def using_budget(gate):
    """Install ``gate`` for the enclosed polls. The previous gate is restored."""
    global _gate
    previous = _gate
    _gate = gate
    try:
        yield gate
    finally:
        _gate = previous


def note_record(record):
    """Keep a record built during the open poll, so a budget stop can stage it."""
    bucket = _records.get()
    if isinstance(bucket, list):
        bucket.append(record)
    elif bucket is not None:
        record._construction_seq = bucket.append(record)
        record._spool = bucket
        del record.payload


def record_spool():
    bucket = _records.get()
    return None if isinstance(bucket, list) else bucket


@contextmanager
def collecting_records(spool=None):
    bucket = [] if spool is None else spool
    token = _records.set(bucket)
    try:
        yield bucket
    finally:
        _records.reset(token)


def note_secrets(*values):
    """Keep issued credentials in memory if a later request exhausts the budget."""
    secrets = _learned_secrets.get()
    if secrets is not None:
        secrets.update(value for value in values if isinstance(value, str) and value.strip())


@contextmanager
def collecting_secrets():
    secrets = set()
    token = _learned_secrets.set(secrets)
    try:
        yield secrets
    finally:
        _learned_secrets.reset(token)


@contextmanager
def outbound(url):
    """Claim one call and hold its destination host. A missing scope does nothing."""
    scope = _scope.get()
    if scope is None:
        yield
        return
    with scope.claim(url):
        yield


def _hostname(url):
    return urlsplit(str(url)).hostname or ""
